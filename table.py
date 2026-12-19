"""Single-table session state and commands."""
import secrets
from decimal import Decimal, InvalidOperation

from holdem import DEFAULT_TURN_SECONDS, clockwise, legal_actions, open_hand, play

MAX_CHIPS = 1_000_000_000


def new_id():
    return secrets.token_urlsafe(24)


def new_player(name):
    return {"name": name, "seat": None, "stack": 0, "away": False, "leave": False,
            "pending_away": None, "approved": False}


def new_table(name, now):
    host, invite = new_id(), new_id()
    return {
        "id": new_id(), "host": host, "invite": invite, "started": now, "status": "lobby",
        "players": {host: new_player(name)}, "requests": {}, "ledger": [], "history": [], "showdown_seats": {},
        "settings": {"small": 10, "big": 20, "straddle": "2", "straddle_on": True, "rebuy": True,
                     "turn_seconds": DEFAULT_TURN_SECONDS},
        "hand": None, "offer": None, "due": None, "pause": False, "end": False,
        "count": 0, "dealer": 0, "last_big": None, "last_size": 0, "commands": {},
    }


def nickname(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 24 or not value.strip().isprintable():
        raise ValueError("Enter a nickname of 1 to 24 characters.")
    return value.strip()


def integer(value, minimum, maximum, label):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be a whole number from {minimum:,} to {maximum:,}.")
    return value


def money_in_cents(value, minimum, label):
    if type(value) is not int or not minimum <= value <= MAX_CHIPS:
        raise ValueError(f"{label} must be from ${minimum / 100:,.2f} to ${MAX_CHIPS / 100:,.2f}.")
    return value


def straddle_size(settings):
    return int(Decimal(settings["straddle"]) * settings["big"])


def update_settings(table, data):
    small = money_in_cents(data.get("small"), 1, "Small blind")
    big = money_in_cents(data.get("big"), small, "Big blind")
    current_timer = table["settings"].get("turn_seconds", DEFAULT_TURN_SECONDS)
    turn_seconds = integer(data.get("turn_seconds", current_timer), 1, 300, "Turn timer in seconds")
    straddle_on, rebuy = data.get("straddle_on"), data.get("rebuy")
    if type(straddle_on) is not bool or type(rebuy) is not bool:
        raise ValueError("Select whether to allow straddles and rebuys.")
    raw = data.get("straddle")
    try:
        multiple = Decimal(raw) if isinstance(raw, str) and len(raw) <= 20 else Decimal("NaN")
        if not multiple.is_finite() or not 2 <= multiple <= MAX_CHIPS:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError(f"Use a straddle multiplier from 2× to {MAX_CHIPS:,}×.") from None
    if straddle_on:
        amount = multiple * big
        if amount > MAX_CHIPS or amount != amount.to_integral_value():
            raise ValueError("Set a straddle that yields a supported whole number of cents.")
    table["settings"] = {"small": small, "big": big, "straddle": format(multiple.normalize(), "f"),
                         "straddle_on": straddle_on, "rebuy": rebuy, "turn_seconds": turn_seconds}


def transaction(table, pid, kind, amount, now):
    table["ledger"].append({"player": pid, "kind": kind, "amount": amount, "time": now})


def request_adjustment(table, pid, data, now, is_seat):
    player = table["players"][pid]
    if any(r["player"] == pid for r in table["requests"].values()):
        raise ValueError("You already have a pending request.")
    amount = money_in_cents(data.get("amount"), 1, "Amount")
    seat = None
    if is_seat:
        if player["seat"] is not None:
            raise ValueError("Leave your current seat before selecting another.")
        seat = integer(data.get("seat"), 1, 10, "Seat")
        if any(p["seat"] == seat for p in table["players"].values()) or any(
            r["approved"] and r["seat"] == seat for r in table["requests"].values()
        ):
            raise ValueError("That seat is taken or reserved.")
        kind = "Buy-in"
    else:
        if not table["settings"]["rebuy"] or player["seat"] is None or player["leave"]:
            raise ValueError("Chip requests are unavailable right now.")
        kind = "Add chips"
    table["requests"][new_id()] = {
        "player": pid, "kind": kind, "amount": amount, "seat": seat,
        "approved": pid == table["host"], "time": now,
    }


def apply_adjustments(table, now):
    if table["hand"] or table["offer"]:
        return
    players = table["players"]
    for pid, player in players.items():
        if player["leave"]:
            if player["stack"]:
                transaction(table, pid, "Cash-out", player["stack"], now)
            player.update(seat=None, stack=0, away=False, leave=False, pending_away=None)
            table["requests"] = {rid: r for rid, r in table["requests"].items() if r["player"] != pid}
        elif player["pending_away"] is not None:
            player["away"] = player["pending_away"]
            player["pending_away"] = None
    for rid, request in list(table["requests"].items()):
        if not request["approved"]:
            continue
        pid, amount = request["player"], request["amount"]
        player = players[pid]
        seat = request["seat"]
        if seat is not None:
            if any(p["seat"] == seat for p in players.values()):
                request["approved"] = False
                continue
            player.update(seat=seat, away=False, approved=True)
            kind = "Buy-in"
        else:
            kind = "Top-up" if player["stack"] else "Rebuy"
        player["stack"] += amount
        transaction(table, pid, kind, amount, now)
        del table["requests"][rid]


def funded_seats(table):
    return {p["seat"]: p for p in table["players"].values()
            if p["seat"] is not None and p["stack"] > 0 and not p["away"]}


def close_table(table, now):
    table["offer"] = None
    table["requests"] = {}
    for player in table["players"].values():
        player["leave"] = player["seat"] is not None
    apply_adjustments(table, now)
    table.update(status="ended", due=None, end=False, pause=False)


def reconcile_hand(table, now):
    hand = table["hand"]
    if not hand or hand["result"] is None:
        return
    showdown_seats = {}
    for pid, player in table["players"].items():
        seat = str(player["seat"])
        in_hand = hand["players"].get(seat)
        if in_hand is not None:
            player["stack"] = in_hand["stack"]
            showdown_seats[seat] = pid
    table["showdown_seats"] = showdown_seats
    table["history"].insert(0, hand["result"])
    table["hand"] = None
    apply_adjustments(table, now)
    if table["end"]:
        close_table(table, now)
    elif table["pause"]:
        table.update(status="paused", due=None, pause=False)
    else:
        table["due"] = now + 6


def maybe_prepare_hand(table, now):
    if table["status"] != "running" or table["hand"] or table["offer"]:
        return
    if table["due"] is not None and now < table["due"]:
        return
    seats = funded_seats(table)
    if len(seats) < 2:
        table["due"] = None
        return
    dealer = clockwise(seats, table["dealer"])[0]
    if len(seats) == 2 and table["last_size"] > 2 and table["last_big"] in seats:
        dealer = table["last_big"]
    following = clockwise(seats, dealer)
    small, big = (dealer, following[0]) if len(seats) == 2 else following[:2]
    settings = table["settings"]
    table["offer"] = {"dealer": dealer, "small": small, "big": big, "seats": list(seats),
                      "small_amount": settings["small"], "big_amount": settings["big"],
                      "eligible": None, "amount": None, "deadline": None}
    table["due"] = None
    if settings["straddle_on"] and len(seats) >= 3:
        utg = clockwise(seats, big)[0]
        amount = straddle_size(settings)
        if seats[utg]["stack"] >= amount:
            table["offer"].update(id=new_id(), eligible=utg, amount=amount, deadline=now + 5)
            return
    deal(table, now, False)


def deal(table, now, with_straddle):
    offer = table["offer"]
    seats = {seat: p for seat, p in funded_seats(table).items() if seat in offer["seats"]}
    straddle = [offer["eligible"], offer["amount"]] if with_straddle else None
    table["count"] += 1
    table["dealer"] = offer["dealer"]
    table["last_big"] = offer["big"]
    table["last_size"] = len(seats)
    table["offer"] = None
    table["hand"] = open_hand(table["count"], seats, offer["dealer"], offer["small"], offer["big"],
                              offer["small_amount"], offer["big_amount"], straddle, now,
                              turn_seconds=table["settings"].get("turn_seconds", DEFAULT_TURN_SECONDS))
    reconcile_hand(table, now)


def tick(table, now):
    if table["status"] != "running":
        return
    offer = table["offer"]
    hand = table["hand"]
    if offer and now >= offer["deadline"]:
        deal(table, now, False)
    elif hand and now >= hand["deadline"]:
        seat = hand["actor"]
        legal = legal_actions(hand, seat)
        play(hand, seat, "fold" if legal["call"] else "check", None, now)
        reconcile_hand(table, now)
    else:
        maybe_prepare_hand(table, now)


def apply_command(table, pid, data, now):
    operation = data.get("type")
    if not isinstance(operation, str):
        raise ValueError("Choose a table action.")
    if table["status"] == "ended":
        raise ValueError("This game has ended.")
    player = table["players"][pid]
    host = pid == table["host"]
    if operation in {"start", "pause", "resume", "end", "settings", "review"} and not host:
        raise ValueError("This action is reserved for the host.")
    if operation == "seat":
        request_adjustment(table, pid, data, now, True)
    elif operation == "chips":
        request_adjustment(table, pid, data, now, False)
    elif operation == "cancel":
        table["requests"] = {rid: r for rid, r in table["requests"].items()
                             if r["player"] != pid or r["approved"]}
    elif operation == "review":
        rid = data.get("request")
        request = table["requests"].get(rid) if isinstance(rid, str) else None
        if not request or request["approved"]:
            raise ValueError("That request has already been handled.")
        if data.get("approve") is True:
            seat = request["seat"]
            taken = any(p["seat"] == seat for p in table["players"].values()) if seat is not None else False
            reserved = any(r["approved"] and r["seat"] == seat for r in table["requests"].values()) if seat is not None else False
            if taken or reserved:
                raise ValueError("That seat is already taken or reserved.")
            request["approved"] = True
        else:
            del table["requests"][rid]
    elif operation == "settings":
        update_settings(table, data)
    elif operation == "start" and table["status"] == "lobby":
        if len(funded_seats(table)) < 2:
            raise ValueError("Two funded players are required to start.")
        table.update(status="running", due=now)
    elif operation == "pause" and table["status"] == "running":
        if table["hand"]:
            table["pause"] = True
        else:
            table.update(status="paused", due=None, offer=None)
    elif operation == "resume" and table["status"] == "paused":
        table.update(status="running", due=now)
    elif operation == "end":
        if table["hand"]:
            table["end"] = True
        else:
            close_table(table, now)
    elif operation == "away" and player["seat"] is not None:
        away = player["pending_away"] if player["pending_away"] is not None else player["away"]
        player["pending_away"] = not away
    elif operation == "leave" and player["seat"] is not None:
        player["leave"] = True
    elif operation == "straddle":
        offer = table["offer"]
        if (not offer or player["seat"] != offer["eligible"] or data.get("number") != table["count"] + 1
                or data.get("offer") != offer.get("id")):
            raise ValueError("The straddle offer has expired.")
        deal(table, now, data.get("accept") is True)
    elif operation == "act":
        hand = table["hand"]
        if not hand or data.get("number") != hand["number"] or data.get("turn") != hand["turn"]:
            raise ValueError("That turn has already passed.")
        play(hand, player["seat"], data.get("action"), data.get("amount"), now)
        reconcile_hand(table, now)
    else:
        raise ValueError("That action is unavailable.")
    apply_adjustments(table, now)
    if table["due"] is None and table["status"] == "running" and not table["hand"] and not table["offer"]:
        table["due"] = now
    tick(table, now)


def ledger_view(table):
    totals = {}
    for entry in table["ledger"]:
        pid = entry["player"]
        row = totals.setdefault(pid, {"name": table["players"][pid]["name"], "in": 0, "out": 0,
                                      "stack": table["players"][pid]["stack"], "entries": []})
        key = "out" if entry["kind"] == "Cash-out" else "in"
        row[key] += entry["amount"]
        row["entries"].append({**{k: v for k, v in entry.items() if k != "player"},
                                "in": row["in"], "out": row["out"]})
    for row in totals.values():
        row["net"] = row["out"] + row["stack"] - row["in"]
    return list(totals.values())


def snapshot(table, pid):
    viewer = table["players"].get(pid)
    host = pid == table["host"]
    seat = viewer["seat"] if viewer else None
    hand = table["hand"]
    offer = table["offer"]
    # Preview forced bets during the straddle choice. Deal commits the chips.
    blind_amounts = {offer["small"]: offer["small_amount"], offer["big"]: offer["big_amount"]} if offer else {}
    last = table["history"][0] if table["history"] else None
    at_showdown = last and last["number"] == table["count"] and not hand and not offer
    showdown_seats = table.get("showdown_seats", {})
    players = {}
    for player_id, player in table["players"].items():
        position = player["seat"]
        if position is None:
            continue
        in_hand = hand["players"].get(str(position)) if hand else None
        pending_blind = min(player["stack"], blind_amounts.get(position, 0))
        cards = []
        if in_hand:
            if position == seat:
                cards = in_hand["cards"]
            elif not in_hand["folded"]:
                cards = ["?", "?"]
        elif at_showdown and showdown_seats.get(str(position)) == player_id:
            cards = last["shown"].get(str(position), [])
        players[position] = {
            "name": player["name"], "away": player["away"],
            "stack": in_hand["stack"] if in_hand else player["stack"] - pending_blind,
            "bet": in_hand["bet"] if in_hand else pending_blind, "folded": in_hand["folded"] if in_hand else False,
            "cards": cards,
        }
    public_offer = None
    if offer:
        public_offer = {key: offer.get(key) for key in ("id", "eligible", "amount", "deadline", "small", "big", "dealer")}
        public_offer["pot"] = sum(player["bet"] for player in players.values())
    own_request = next((r for r in table["requests"].values() if r["player"] == pid), None)
    result = {
        "id": table["id"], "started": table["started"], "status": table["status"],
        "host": host, "self": {**viewer} if viewer else None, "request": own_request["approved"] if own_request else None,
        "settings": {"turn_seconds": DEFAULT_TURN_SECONDS, **table["settings"]}, "players": players,
        "pause": table["pause"], "end": table["end"],
        "offer": public_offer,
        "next": table["due"], "count": table["count"], "history": table["history"][:12],
        "ledger": ledger_view(table) if host or (viewer and viewer["approved"]) else None,
        "hand": {
            "number": hand["number"], "turn": hand["turn"], "street": hand["street"], "board": hand["board"],
            "dealer": hand["dealer"], "actor": hand["actor"], "deadline": hand["deadline"],
            "turn_seconds": hand.get("turn_seconds", DEFAULT_TURN_SECONDS),
            "action_count": len(hand["actions"]), "recent_actions": hand["actions"][-2:],
            "pot": sum(p["paid"] for p in hand["players"].values()), "legal": legal_actions(hand, seat),
        } if hand else None,
    }
    if host:
        result["invite"] = table["invite"]
        result["requests"] = [{"id": rid, "name": table["players"][r["player"]]["name"],
                               **{k: v for k, v in r.items() if k != "player"}}
                              for rid, r in table["requests"].items()]
    return result

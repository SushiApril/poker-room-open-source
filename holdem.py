"""Server-side no-limit Hold'em hand rules."""
from collections import Counter
from itertools import combinations
from random import SystemRandom

RANKS = "23456789TJQKA"
SUITS = "cdhs"
STREETS = ("preflop", "flop", "turn", "river")
RNG = SystemRandom()
DEFAULT_TURN_SECONDS = 30


def clockwise(seats, after):
    return sorted(seats, key=lambda seat: ((seat - after - 1) % 10))


def five_card_rank(cards):
    values = sorted((RANKS.index(card[0]) + 2 for card in cards), reverse=True)
    counts = Counter(values)
    groups = sorted(((count, value) for value, count in counts.items()), reverse=True)
    straight = 0
    if len(counts) == 5:
        if values[0] - values[-1] == 4:
            straight = values[0]
        elif values == [14, 5, 4, 3, 2]:
            straight = 5
    flush = len({card[1] for card in cards}) == 1
    if flush and straight:
        return (8, straight)
    if groups[0][0] == 4:
        return (7, groups[0][1], groups[1][1])
    if groups[0][0] == 3 and groups[1][0] == 2:
        return (6, groups[0][1], groups[1][1])
    if flush:
        return (5, *values)
    if straight:
        return (4, straight)
    if groups[0][0] == 3:
        return (3, *(value for _, value in groups))
    if groups[0][0] == 2 and groups[1][0] == 2:
        return (2, *(value for _, value in groups))
    if groups[0][0] == 2:
        return (1, *(value for _, value in groups))
    return (0, *values)


def best_rank(cards):
    return max(five_card_rank(combo) for combo in combinations(cards, 5))


def move_chips(player, amount):
    amount = min(amount, player["stack"])
    player["stack"] -= amount
    player["bet"] += amount
    player["paid"] += amount
    return amount


def open_hand(number, seats, dealer, small_seat, big_seat, small_blind, big_blind, straddle, now,
              *, turn_seconds=DEFAULT_TURN_SECONDS):
    deck = [rank + suit for rank in RANKS for suit in SUITS]
    RNG.shuffle(deck)
    players = {
        str(seat): {
            "name": player["name"], "stack": player["stack"], "cards": [],
            "bet": 0, "paid": 0, "folded": False, "acted_at": None,
        }
        for seat, player in seats.items()
    }
    hand = {
        "number": number, "players": players, "dealer": dealer, "small": small_seat,
        "big": big_seat, "straddle": straddle, "deck": deck, "board": [],
        "street": 0, "price": big_blind, "raise_by": big_blind,
        "big_blind": big_blind, "turn": 0, "actor": None, "deadline": None,
        "turn_seconds": turn_seconds, "actions": [], "result": None,
    }
    deal_order = clockwise(seats, dealer)
    for _ in range(2):
        for seat in deal_order:
            players[str(seat)]["cards"].append(deck.pop())
    for seat, amount, label in [(small_seat, small_blind, "small blind"), (big_seat, big_blind, "big blind")]:
        posted = move_chips(players[str(seat)], amount)
        hand["actions"].append([seat, label, posted])
    last = big_seat
    if straddle:
        last, amount = straddle
        move_chips(players[str(last)], amount)
        hand["price"] = amount
        hand["raise_by"] = amount
        hand["actions"].append([last, "straddle", amount])
    advance(hand, last, now)
    return hand


def live_players(hand):
    return {int(seat): p for seat, p in hand["players"].items() if not p["folded"]}


def call_price(hand, seat, can_raise):
    if can_raise:
        return hand["price"]
    return max((p["bet"] for s, p in hand["players"].items() if int(s) != seat), default=0)


def legal_actions(hand, seat):
    if seat != hand["actor"] or hand["result"] is not None:
        return None
    player = hand["players"][str(seat)]
    opponents_have_chips = any(p["stack"] for s, p in live_players(hand).items() if s != seat)
    price = call_price(hand, seat, opponents_have_chips)
    call = min(max(price - player["bet"], 0), player["stack"])
    maximum = player["bet"] + player["stack"]
    minimum = price + hand["raise_by"]
    acted_at = player["acted_at"]
    can_raise = (
        opponents_have_chips and maximum > price
        and (acted_at is None or price - acted_at >= hand["raise_by"])
    )
    return {"call": call, "min": min(minimum, maximum) if can_raise else None,
            "max": maximum if can_raise else None, "price": price}


def play(hand, seat, action, amount, now):
    legal = legal_actions(hand, seat)
    if legal is None:
        raise ValueError("It is not your turn.")
    player = hand["players"][str(seat)]
    if action == "fold":
        player["folded"] = True
        placed = 0
    elif action == "check" and legal["call"] == 0:
        placed = 0
    elif action == "call" and legal["call"]:
        placed = move_chips(player, legal["call"])
    elif action == "raise" and legal["min"] is not None and type(amount) is int and legal["min"] <= amount <= legal["max"]:
        old_price = hand["price"]
        placed = move_chips(player, amount - player["bet"])
        hand["price"] = amount
        hand["raise_by"] = max(hand["raise_by"], amount - old_price)
        action = "raise" if old_price else "bet"
    else:
        raise ValueError("Choose an available action or a valid bet amount.")
    player["acted_at"] = hand["price"]
    hand["actions"].append([seat, action, placed])
    advance(hand, seat, now)


def deal_street(hand):
    hand["street"] += 1
    hand["deck"].pop()
    for _ in range(3 if hand["street"] == 1 else 1):
        hand["board"].append(hand["deck"].pop())
    hand["actions"].append([None, STREETS[hand["street"]], None])


def advance(hand, after, now):
    live = live_players(hand)
    if len(live) == 1:
        settle(hand)
        return
    able = {seat: p for seat, p in live.items() if p["stack"]}
    if len(able) == 1:
        seat, player = next(iter(able.items()))
        pending = [seat] if player["bet"] < call_price(hand, seat, False) else []
    else:
        pending = [seat for seat, p in able.items() if p["acted_at"] is None or p["bet"] < hand["price"]]
    if pending:
        hand["actor"] = clockwise(pending, after)[0]
        hand["turn"] += 1
        hand["deadline"] = now + hand.get("turn_seconds", DEFAULT_TURN_SECONDS)
        return
    if len(able) <= 1 or hand["street"] == 3:
        while hand["street"] < 3:
            deal_street(hand)
        settle(hand)
        return
    deal_street(hand)
    hand["price"] = 0
    hand["raise_by"] = hand["big_blind"]
    for player in hand["players"].values():
        player["bet"] = 0
        player["acted_at"] = None
    advance(hand, hand["dealer"], now)


def settle(hand):
    players = {int(seat): p for seat, p in hand["players"].items()}
    live = live_players(hand)
    totals = sorted(((p["paid"], seat) for seat, p in players.items()), reverse=True)
    top, top_seat = totals[0]
    refund = top - totals[1][0]
    if refund:
        players[top_seat]["paid"] -= refund
        players[top_seat]["stack"] += refund
        hand["actions"].append([top_seat, "uncalled returned", refund])
    ranked = {seat: best_rank(p["cards"] + hand["board"]) for seat, p in live.items()} if len(live) > 1 else {}
    pots = Counter()
    last = 0
    for limit in sorted({p["paid"] for p in players.values()} - {0}):
        contributors = [seat for seat, p in players.items() if p["paid"] >= limit]
        eligible = tuple(seat for seat in contributors if seat in live) if ranked else tuple(live)
        # Folded contributions do not create a separate pot when eligibility is unchanged.
        pots[eligible] += (limit - last) * len(contributors)
        last = limit
    payouts = Counter()
    for eligible, amount in pots.items():
        winners = eligible
        if ranked:
            rank = max(ranked[seat] for seat in eligible)
            winners = [seat for seat in eligible if ranked[seat] == rank]
        award, extra = divmod(amount, len(winners))
        for index, seat in enumerate(clockwise(winners, hand["dealer"])):
            payouts[seat] += award + int(index < extra)
    for seat, amount in payouts.items():
        players[seat]["stack"] += amount
    hand["actor"] = None
    hand["deadline"] = None
    hand["result"] = {
        "number": hand["number"], "board": hand["board"], "payouts": dict(payouts),
        "shown": {str(seat): p["cards"] for seat, p in live.items()} if ranked else {},
        "actions": hand["actions"], "names": {seat: p["name"] for seat, p in players.items()},
    }

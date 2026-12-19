"""Session mechanics exercised through table commands and player snapshots."""
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from table import apply_command, new_player, new_table, snapshot, tick


class TableMechanicsTests(unittest.TestCase):
    def setUp(self):
        self.new_session()

    def new_session(self, now=100):
        self.now = now
        self.table = new_table("Host", now)
        self.host = self.table["host"]

    def command(self, player, operation, **fields):
        apply_command(self.table, player, {"type": operation, **fields}, self.now)

    def add_guest(self, guest):
        self.table["players"][guest] = new_player(guest)

    def request_id(self, player):
        return next(rid for rid, request in self.table["requests"].items() if request["player"] == player)

    def seat(self, player, position, amount=2000):
        if player != self.host and player not in self.table["players"]:
            self.add_guest(player)
        self.command(player, "seat", seat=position, amount=amount)
        if player != self.host:
            self.command(self.host, "review", request=self.request_id(player), approve=True)

    def start(self, *, straddle_on=False):
        self.command(self.host, "settings", **{**self.table["settings"], "straddle_on": straddle_on})
        self.command(self.host, "start")

    def advance_to(self, now):
        self.now = now
        tick(self.table, self.now)

    def act(self, player, action, **fields):
        hand = snapshot(self.table, player)["hand"]
        self.command(player, "act", number=hand["number"], turn=hand["turn"], action=action, **fields)

    def ledger_row(self, name):
        return next(row for row in snapshot(self.table, self.host)["ledger"] if row["name"] == name)

    def test_declined_and_cancelled_seat_requests_do_not_move_chips(self):
        self.add_guest("Ada")
        self.command("Ada", "seat", seat=8, amount=1750)
        guest = snapshot(self.table, "Ada")
        self.assertIs(guest["request"], False)
        self.assertIsNone(guest["self"]["seat"])
        self.assertIsNone(guest["ledger"])
        request = snapshot(self.table, self.host)["requests"][0]
        self.assertEqual((request["kind"], request["name"], request["seat"], request["amount"]),
                         ("Buy-in", "Ada", 8, 1750))
        self.command(self.host, "review", request=request["id"], approve=False)
        self.assertIsNone(snapshot(self.table, "Ada")["request"])

        self.command("Ada", "seat", seat=8, amount=1750)
        with self.assertRaisesRegex(ValueError, "already have a pending request"):
            self.command("Ada", "seat", seat=9, amount=2000)
        self.command("Ada", "cancel")
        self.assertEqual(snapshot(self.table, self.host)["requests"], [])
        self.assertEqual(snapshot(self.table, self.host)["ledger"], [])
        self.assertEqual(snapshot(self.table, self.host)["players"], {})

    def test_approved_seat_is_reserved_and_applies_at_the_hand_boundary(self):
        self.seat(self.host, 1)
        self.seat("Ada", 2)
        self.start()
        for guest in ("Bea", "Cy"):
            self.add_guest(guest)
            self.command(guest, "seat", seat=4, amount=1300)

        self.command(self.host, "review", request=self.request_id("Bea"), approve=True)
        with self.assertRaisesRegex(ValueError, "taken or reserved"):
            self.command(self.host, "review", request=self.request_id("Cy"), approve=True)
        self.command("Bea", "cancel")
        queued = snapshot(self.table, "Bea")
        self.assertTrue(queued["request"])
        self.assertIsNone(queued["self"]["seat"])
        self.assertNotIn(4, queued["players"])
        self.assertEqual(len(snapshot(self.table, self.host)["ledger"]), 2)

        self.act(self.host, "fold")
        seated = snapshot(self.table, "Bea")
        self.assertIsNone(seated["request"])
        self.assertEqual(seated["self"]["seat"], 4)
        self.assertEqual(seated["players"][4]["stack"], 1300)
        self.assertEqual(self.ledger_row("Bea")["in"], 1300)
        self.advance_to(seated["next"])
        self.assertEqual(len(snapshot(self.table, "Bea")["players"][4]["cards"]), 2)

    def test_seating_rejects_invalid_positions_and_fixed_precision_amounts(self):
        self.add_guest("Ada")
        for position in (0, 11, True, 1.5, "1"):
            with self.subTest(position=position), self.assertRaisesRegex(ValueError, "Seat"):
                self.command("Ada", "seat", seat=position, amount=2000)
        for amount in (0, -1, True, 20.01, "2000", 1_000_000_001):
            with self.subTest(amount=amount), self.assertRaisesRegex(ValueError, "Amount"):
                self.command("Ada", "seat", seat=1, amount=amount)
        self.assertEqual(snapshot(self.table, self.host)["requests"], [])
        self.seat("Ada", 10, 1)
        self.assertEqual(snapshot(self.table, "Ada")["players"][10]["stack"], 1)

    def test_full_ten_seat_table_tracks_every_participant(self):
        for position in range(1, 11):
            self.seat(self.host if position == 1 else f"Guest {position}", position)
        self.add_guest("Extra")
        with self.assertRaisesRegex(ValueError, "taken or reserved"):
            self.command("Extra", "seat", seat=10, amount=2000)
        self.start()
        view = snapshot(self.table, "Guest 10")
        self.assertEqual(set(view["players"]), set(range(1, 11)))
        self.assertEqual(view["hand"]["pot"], 30)
        self.assertEqual(sum(row["in"] for row in view["ledger"]), 20_000)
        self.assertEqual(len(view["players"][10]["cards"]), 2)
        self.assertEqual(view["players"][1]["cards"], ["?", "?"])

    def test_unseated_host_can_start_only_after_two_available_buy_ins(self):
        self.seat("Ada", 2)
        self.add_guest("Bea")
        self.command("Bea", "seat", seat=7, amount=2000)
        with self.assertRaisesRegex(ValueError, "Two funded players"):
            self.command(self.host, "start")
        self.command(self.host, "review", request=self.request_id("Bea"), approve=True)
        self.command("Bea", "away")
        with self.assertRaisesRegex(ValueError, "Two funded players"):
            self.command(self.host, "start")
        self.command("Bea", "away")
        self.command(self.host, "start")
        view = snapshot(self.table, self.host)
        self.assertIsNone(view["self"]["seat"])
        self.assertEqual((view["hand"]["dealer"], view["hand"]["actor"]), (2, 2))
        self.assertIsNone(view["hand"]["legal"])

    def test_sit_out_waits_for_settlement_and_return_deals_next_hand(self):
        self.seat(self.host, 1)
        self.seat("Ada", 5)
        self.start()
        cards = snapshot(self.table, "Ada")["players"][5]["cards"]
        self.command("Ada", "away")
        pending = snapshot(self.table, "Ada")
        self.assertTrue(pending["self"]["pending_away"])
        self.assertFalse(pending["players"][5]["away"])
        self.assertEqual(pending["players"][5]["cards"], cards)

        self.act(self.host, "fold")
        settled = snapshot(self.table, "Ada")
        self.assertTrue(settled["players"][5]["away"])
        self.assertIsNone(settled["self"]["pending_away"])
        self.advance_to(settled["next"])
        waiting = snapshot(self.table, self.host)
        self.assertEqual(waiting["status"], "running")
        self.assertIsNone(waiting["hand"])
        self.assertIsNone(waiting["next"])

        self.command("Ada", "away")
        resumed = snapshot(self.table, "Ada")
        self.assertFalse(resumed["players"][5]["away"])
        self.assertEqual((resumed["hand"]["number"], resumed["hand"]["dealer"]), (2, 5))

    def test_sit_out_can_be_toggled_back_before_it_takes_effect(self):
        self.seat(self.host, 1)
        self.seat("Ada", 5)
        self.start()
        self.command("Ada", "away")
        self.command("Ada", "away")
        self.assertFalse(snapshot(self.table, "Ada")["self"]["pending_away"])
        self.act(self.host, "fold")
        next_deal = snapshot(self.table, "Ada")["next"]
        self.advance_to(next_deal)
        view = snapshot(self.table, "Ada")
        self.assertEqual(view["hand"]["number"], 2)
        self.assertEqual(len(view["players"][5]["cards"]), 2)

    def test_player_leaving_midhand_still_plays_and_cashes_out_once(self):
        self.seat(self.host, 1)
        self.seat("Ada", 3)
        self.start()
        self.command("Ada", "leave")
        view = snapshot(self.table, "Ada")
        self.assertTrue(view["self"]["leave"])
        self.assertEqual(view["self"]["seat"], 3)
        self.assertEqual(self.ledger_row("Ada")["out"], 0)
        self.act(self.host, "fold")
        self.assertIsNone(snapshot(self.table, "Ada")["self"]["seat"])
        self.advance_to(self.now + 6)
        self.assertEqual(self.ledger_row("Ada")["out"], 2010)
        self.assertEqual([entry["kind"] for entry in self.ledger_row("Ada")["entries"]], ["Buy-in", "Cash-out"])

    def test_short_big_blind_can_queue_a_rebuy_while_other_players_finish(self):
        # Seat 2 gets aces, seat 3 gets a deuce and trey, and seat 1 gets kings.
        # The board runs 9s 7d 4h Js Qd, with one burn card before each street.
        draw_order = "Ac 2c Kd Ad 3c Kh Tc 9s 7d 4h Jh Js Th Qd".split()

        def arrange_deck(deck):
            deck[:] = [card for card in deck if card not in draw_order] + draw_order[::-1]

        self.seat(self.host, 1)
        self.seat("Ada", 2)
        self.seat("Bea", 3, 20)
        with patch("holdem.RNG.shuffle", side_effect=arrange_deck):
            self.start()
        self.act(self.host, "call")
        self.act("Ada", "call")
        self.assertEqual(snapshot(self.table, "Bea")["players"][3]["stack"], 0)
        self.command("Bea", "chips", amount=375)
        self.command(self.host, "review", request=self.request_id("Bea"), approve=True)
        in_hand = snapshot(self.table, "Bea")
        self.assertTrue(in_hand["request"])
        self.assertEqual(in_hand["players"][3]["stack"], 0)
        self.assertEqual(self.ledger_row("Bea")["in"], 20)

        for _ in range(3):
            self.act("Ada", "check")
            self.act(self.host, "check")
        showdown = snapshot(self.table, "Bea")
        self.assertEqual(showdown["history"][0]["payouts"], {2: 60})
        self.assertEqual(showdown["players"][3]["stack"], 375)
        rebuy = self.ledger_row("Bea")["entries"][-1]
        self.assertEqual((rebuy["kind"], rebuy["amount"], rebuy["in"]), ("Rebuy", 375, 395))

    def test_disabling_rebuys_rejects_new_guest_and_host_topups(self):
        self.seat(self.host, 1)
        self.seat("Ada", 2)
        self.command(self.host, "settings", **{**self.table["settings"], "rebuy": False})
        for player in (self.host, "Ada"):
            with self.subTest(player=player), self.assertRaisesRegex(ValueError, "Chip requests are unavailable"):
                self.command(player, "chips", amount=300)
        self.assertEqual(snapshot(self.table, self.host)["requests"], [])
        self.assertEqual([row["in"] for row in snapshot(self.table, self.host)["ledger"]], [2000, 2000])

    def test_straddle_decline_and_exact_timeout_restore_regular_blinds(self):
        for way in ("decline", "timeout"):
            with self.subTest(way=way):
                self.new_session()
                self.seat(self.host, 1)
                self.seat("Ada", 4)
                self.seat("Bea", 9)
                self.start(straddle_on=True)
                offer = snapshot(self.table, self.host)["offer"]
                self.assertEqual((offer["eligible"], offer["amount"], offer["deadline"]), (1, 40, 105))
                self.advance_to(104.99)
                self.assertIsNone(snapshot(self.table, self.host)["hand"])
                if way == "decline":
                    self.command(self.host, "straddle", number=1, offer=offer["id"], accept=False)
                else:
                    self.advance_to(105)
                view = snapshot(self.table, self.host)
                self.assertIsNone(view["offer"])
                self.assertEqual((view["hand"]["actor"], view["hand"]["pot"]), (1, 30))
                self.assertEqual(view["hand"]["legal"]["call"], 20)
                self.assertEqual([action[1] for action in view["hand"]["recent_actions"]], ["small blind", "big blind"])

    def test_straddle_eligibility_uses_whole_amount_and_active_seats(self):
        for stack, away, expected_offer in ((39, False, False), (40, False, True), (60, True, False)):
            with self.subTest(stack=stack, away=away):
                self.new_session()
                self.seat(self.host, 1, stack)
                self.seat("Ada", 4)
                self.seat("Bea", 9)
                if away:
                    self.command(self.host, "away")
                self.start(straddle_on=True)
                view = snapshot(self.table, self.host)
                self.assertEqual(view["offer"] is not None, expected_offer)
                if expected_offer:
                    self.command(self.host, "straddle", number=1, offer=view["offer"]["id"], accept=True)
                    posted = snapshot(self.table, self.host)
                    self.assertEqual((posted["players"][1]["bet"], posted["players"][1]["stack"]), (40, 0))
                    self.assertEqual((posted["hand"]["actor"], posted["hand"]["pot"]), (4, 70))
                    self.assertIsNone(posted["hand"]["legal"])

    def test_dealer_rotates_across_sparse_seats_and_wraps_around(self):
        self.seat(self.host, 3)
        self.seat("Ada", 7)
        self.seat("Bea", 10)
        self.start()
        cycle = ((3, self.host, "Ada"), (7, "Ada", "Bea"), (10, "Bea", self.host), (3, self.host, "Ada"))
        for number, (dealer, first_fold, next_fold) in enumerate(cycle, 1):
            with self.subTest(number=number):
                view = snapshot(self.table, self.host)
                self.assertEqual((view["hand"]["number"], view["hand"]["dealer"], view["hand"]["actor"]),
                                 (number, dealer, dealer))
                self.act(first_fold, "fold")
                self.act(next_fold, "fold")
                self.advance_to(snapshot(self.table, self.host)["next"])

    def test_transition_to_heads_up_does_not_repeat_the_previous_big_blind(self):
        self.seat(self.host, 1)
        self.seat("Ada", 4)
        self.seat("Bea", 9)
        self.start()
        self.command("Ada", "leave")
        self.act(self.host, "fold")
        self.act("Ada", "fold")
        self.advance_to(snapshot(self.table, self.host)["next"])
        view = snapshot(self.table, self.host)
        self.assertEqual(set(view["players"]), {1, 9})
        self.assertEqual((view["hand"]["dealer"], view["hand"]["actor"]), (9, 9))
        self.assertEqual(view["hand"]["recent_actions"], [[9, "small blind", 10], [1, "big blind", 20]])

    def test_timeout_checks_when_no_chips_are_owed_and_keeps_player_in_hand(self):
        self.seat(self.host, 1)
        self.seat("Ada", 2)
        self.start()
        self.act(self.host, "call")
        view = snapshot(self.table, "Ada")
        self.assertEqual(view["hand"]["legal"]["call"], 0)
        deadline = view["hand"]["deadline"]
        self.advance_to(deadline)
        flop = snapshot(self.table, "Ada")
        self.assertEqual(flop["hand"]["street"], 1)
        self.assertEqual(len(flop["hand"]["board"]), 3)
        self.assertEqual(flop["hand"]["recent_actions"], [[2, "check", 0], [None, "flop", None]])
        self.assertFalse(flop["players"][2]["folded"])
        self.advance_to(deadline)
        self.assertEqual(snapshot(self.table, "Ada")["hand"], flop["hand"])

    def test_end_after_hand_finishes_and_only_cashouts_of_funded_players_are_logged(self):
        self.seat(self.host, 1)
        self.seat("Ada", 2)
        self.start()
        self.add_guest("Bea")
        self.command("Bea", "seat", seat=3, amount=2000)
        self.command(self.host, "end")
        flagged = snapshot(self.table, self.host)
        self.assertTrue(flagged["end"])
        self.assertEqual(flagged["status"], "running")
        self.assertIsNotNone(flagged["hand"])
        self.act(self.host, "fold")
        archived = snapshot(self.table, self.host)
        self.assertEqual(archived["status"], "ended")
        self.assertIsNone(archived["hand"])
        self.assertIsNone(archived["next"])
        self.assertEqual(archived["requests"], [])
        self.assertEqual(archived["players"], {})
        self.assertEqual({row["name"]: row["net"] for row in archived["ledger"]}, {"Host": -10, "Ada": 10})
        self.advance_to(self.now + 100)
        self.assertEqual(snapshot(self.table, "Ada")["ledger"], archived["ledger"])

    def test_ledger_tracks_reseat_and_cumulative_cashouts_across_midnight(self):
        new_york_est = timezone(timedelta(hours=-5))
        before_midnight = datetime(2026, 12, 7, 23, 59, 59, tzinfo=new_york_est).timestamp()
        self.new_session(before_midnight)
        self.seat(self.host, 1)
        self.seat("Ada", 2)
        self.start()
        table_id = snapshot(self.table, "Ada")["id"]
        self.advance_to(self.now + 2)
        self.act(self.host, "fold")
        self.command("Ada", "leave")
        self.seat("Ada", 5, 1750)
        self.advance_to(snapshot(self.table, "Ada")["next"])
        self.act("Ada", "fold")
        self.command(self.host, "end")

        self.table = json.loads(json.dumps(self.table))
        view = snapshot(self.table, "Ada")
        self.assertEqual(view["id"], table_id)
        self.assertEqual(view["started"], before_midnight)
        self.assertEqual(view["count"], 2)
        entries = self.ledger_row("Ada")["entries"]
        self.assertEqual([(entry["kind"], entry["amount"], entry["in"], entry["out"]) for entry in entries],
                         [("Buy-in", 2000, 2000, 0), ("Cash-out", 2010, 2000, 2010),
                          ("Buy-in", 1750, 3750, 2010), ("Cash-out", 1740, 3750, 3750)])
        self.assertEqual(self.ledger_row("Ada")["net"], 0)

    def test_public_view_sees_board_and_showdown_without_folded_hole_cards(self):
        self.seat(self.host, 1)
        self.seat("Ada", 2)
        self.seat("Bea", 3)
        self.start()
        self.act(self.host, "fold")
        self.act("Ada", "call")
        self.act("Bea", "check")
        guest = snapshot(self.table, None)
        self.assertIsNone(guest["self"])
        self.assertIsNone(guest["ledger"])
        self.assertIsNone(guest["hand"]["legal"])
        self.assertEqual(len(guest["hand"]["board"]), 3)
        self.assertEqual([guest["players"][seat]["cards"] for seat in (1, 2, 3)], [[], ["?", "?"], ["?", "?"]])
        folded = snapshot(self.table, self.host)
        self.assertTrue(folded["players"][1]["folded"])
        self.assertEqual(len(folded["players"][1]["cards"]), 2)
        for _ in range(3):
            self.act("Ada", "check")
            self.act("Bea", "check")
        complete = snapshot(self.table, None)
        self.assertEqual(set(complete["history"][0]["shown"]), {"2", "3"})
        self.assertEqual(complete["players"][1]["cards"], [])
        self.assertEqual(len(complete["players"][2]["cards"]), 2)

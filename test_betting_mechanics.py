"""Deterministic no-limit decisions and dealing through public hand actions."""

import random
import unittest
from copy import deepcopy
from itertools import combinations
from unittest.mock import patch

from holdem import RNG, legal_actions, open_hand, play


def make_hand(stacks, *, dealer=1, small=2, big=3, straddle=None, shuffle=True):
    seats = {seat: {"name": f"Player {seat}", "stack": chips} for seat, chips in stacks.items()}
    shuffle_deck = random.Random(2026).shuffle if shuffle else lambda deck: None
    with patch.object(RNG, "shuffle", shuffle_deck):
        return open_hand(1, seats, dealer, small, big, 10, 20, straddle, 100)


class BettingMechanics(unittest.TestCase):
    def act(self, hand, seat, action, amount=None):
        self.assertEqual(hand["actor"], seat)
        play(hand, seat, action, amount, 100)

    def test_heads_up_button_is_small_blind_and_acts_first_only_preflop(self):
        hand = make_hand({2: 200, 8: 200}, dealer=8, small=8, big=2)
        self.assertEqual(hand["actions"], [[8, "small blind", 10], [2, "big blind", 20]])
        self.assertEqual(legal_actions(hand, 8), {"call": 10, "min": 40, "max": 200, "price": 20})

        self.act(hand, 8, "call")
        self.assertEqual(hand["street"], 0)
        self.assertEqual(legal_actions(hand, 2)["call"], 0)
        self.assertEqual(legal_actions(hand, 2)["min"], 40)
        self.act(hand, 2, "check")

        for street, cards in ((1, 3), (2, 4), (3, 5)):
            self.assertEqual((hand["street"], len(hand["board"])), (street, cards))
            self.assertEqual(legal_actions(hand, 2)["min"], 20)
            self.act(hand, 2, "check")
            self.act(hand, 8, "check")
        self.assertIsNone(hand["actor"])
        self.assertIsNone(hand["deadline"])
        self.assertEqual(sum(hand["result"]["payouts"].values()), 40)

    def test_sparse_multiway_order_wraps_over_empty_seats(self):
        hand = make_hand({2: 200, 4: 200, 7: 200, 10: 200}, dealer=7, small=10, big=2)
        self.act(hand, 4, "call")
        self.act(hand, 7, "call")
        self.act(hand, 10, "call")
        self.act(hand, 2, "check")
        self.assertEqual(hand["street"], 1)

        for seat in (10, 2, 4, 7):
            self.act(hand, seat, "check")
        self.assertEqual((hand["street"], hand["actor"]), (2, 10))

    def test_preflop_and_flop_order_across_all_seat_and_button_layouts(self):
        layouts_checked = 0
        with patch.object(RNG, "shuffle", lambda deck: None):
            for count in range(2, 11):
                for occupied in combinations(range(1, 11), count):
                    players = {seat: {"name": f"Player {seat}", "stack": 200} for seat in occupied}
                    for index, dealer in enumerate(occupied):
                        around = occupied[index + 1:] + occupied[:index + 1]
                        small, big = (dealer, around[0]) if count == 2 else around[:2]
                        flop_actor = around[0]
                        normal_order = (small, big) if count == 2 else around[2:] + around[:2]
                        scenarios = [(None, 20, normal_order)]
                        if count > 2:
                            scenarios.append(((around[2], 40), 40, around[3:] + around[:3]))
                        for straddle, price, order in scenarios:
                            with self.subTest(seats=occupied, dealer=dealer, straddle=straddle):
                                hand = open_hand(1, players, dealer, small, big, 10, 20, straddle, 100)
                                forced = {small: 10, big: 20}
                                if straddle is not None:
                                    forced[straddle[0]] = 40
                                for seat in order:
                                    self.assertEqual(hand["actor"], seat)
                                    call = price - forced.get(seat, 0)
                                    self.assertEqual(legal_actions(hand, seat)["call"], call)
                                    self.act(hand, seat, "call" if call else "check")
                                self.assertEqual((hand["street"], hand["actor"]), (1, flop_actor))
                                self.assertEqual(sum(player["paid"] for player in hand["players"].values()),
                                                 count * price)
                                layouts_checked += 1
        self.assertEqual(layouts_checked, 10_130)

    def test_ten_players_draw_two_rounds_and_burn_once_before_every_street(self):
        hand = make_hand({seat: 200 for seat in range(1, 11)}, shuffle=False)
        expected_holes = {
            1: ["Qh", "Tc"], 2: ["As", "Qd"], 3: ["Ah", "Qc"], 4: ["Ad", "Js"],
            5: ["Ac", "Jh"], 6: ["Ks", "Jd"], 7: ["Kh", "Jc"], 8: ["Kd", "Ts"],
            9: ["Kc", "Th"], 10: ["Qs", "Td"],
        }
        self.assertEqual({int(seat): player["cards"] for seat, player in hand["players"].items()},
                         expected_holes)
        for seat in (4, 5, 6, 7, 8, 9, 10, 1, 2, 3):
            self.act(hand, seat, "check" if seat == 3 else "call")
        self.assertEqual(hand["board"], ["9h", "9d", "9c"])

        for expected_board in (
            ["9h", "9d", "9c", "8h"],
            ["9h", "9d", "9c", "8h", "8c"],
            ["9h", "9d", "9c", "8h", "8c"],
        ):
            for seat in range(2, 11):
                self.act(hand, seat, "check")
            self.act(hand, 1, "check")
            self.assertEqual(hand["board"], expected_board)

        hole_cards = [card for cards in expected_holes.values() for card in cards]
        cards = hole_cards + hand["board"] + hand["deck"]
        self.assertEqual((len(cards), len(set(cards))), (49, 49))
        full_deck = {rank + suit for rank in "23456789TJQKA" for suit in "cdhs"}
        self.assertEqual(full_deck - set(cards), {"9s", "8s", "8d"})

    def test_illegal_actions_reject_without_mutating_the_hand(self):
        hand = make_hand({1: 200, 2: 200}, small=1, big=2)
        self.assertIsNone(legal_actions(hand, 2))
        for seat, action, amount in (
            (2, "fold", None), (3, "fold", None), (1, "check", None), (1, "bet", 40),
            (1, "raise", 39), (1, "raise", 201), (1, "raise", 40.0),
            (1, "raise", "40"), (1, "raise", True), (1, "raise", None),
        ):
            with self.subTest(seat=seat, action=action, amount=amount):
                before = deepcopy(hand)
                with self.assertRaises(ValueError):
                    play(hand, seat, action, amount, 100)
                self.assertEqual(hand, before)

        self.act(hand, 1, "call")
        before = deepcopy(hand)
        with self.assertRaises(ValueError):
            play(hand, 2, "call", None, 100)
        self.assertEqual(hand, before)

    def test_raise_targets_are_street_totals_and_increment_can_increase(self):
        hand = make_hand({1: 200, 2: 200}, small=1, big=2)
        self.act(hand, 1, "raise", 45)
        self.assertEqual(hand["actions"][-1], [1, "raise", 35])
        self.assertEqual(legal_actions(hand, 2), {"call": 25, "min": 70, "max": 200, "price": 45})
        self.act(hand, 2, "raise", 80)
        self.assertEqual(hand["actions"][-1], [2, "raise", 60])
        self.assertEqual(legal_actions(hand, 1), {"call": 35, "min": 115, "max": 200, "price": 80})
        self.act(hand, 1, "call")
        self.assertEqual(legal_actions(hand, 2), {"call": 0, "min": 20, "max": 120, "price": 0})
        self.assertEqual([(p["bet"], p["paid"]) for p in hand["players"].values()], [(0, 80), (0, 80)])

    def test_raises_have_no_fixed_count_limit(self):
        hand = make_hand({1: 2_000, 2: 2_000}, small=1, big=2)
        for index in range(16):
            seat = 1 if index % 2 == 0 else 2
            amount = 40 + 20 * index
            self.assertEqual(legal_actions(hand, seat)["min"], amount)
            self.act(hand, seat, "raise", amount)
        self.assertEqual((hand["street"], hand["actor"], hand["price"]), (0, 1, 340))
        self.act(hand, 1, "call")
        self.assertEqual(hand["street"], 1)

    def test_live_straddler_gets_the_last_option_when_everyone_calls(self):
        for action in ("check", "raise"):
            with self.subTest(action=action):
                hand = make_hand({2: 500, 5: 500, 8: 500, 10: 500},
                                 dealer=8, small=10, big=2, straddle=(5, 60))
                self.assertEqual(hand["actions"][:3], [
                    [10, "small blind", 10], [2, "big blind", 20], [5, "straddle", 60],
                ])
                self.assertEqual(legal_actions(hand, 8), {"call": 60, "min": 120, "max": 500, "price": 60})
                for seat, call in ((8, 60), (10, 50), (2, 40)):
                    self.assertEqual(legal_actions(hand, seat)["call"], call)
                    self.act(hand, seat, "call")
                self.assertEqual(hand["street"], 0)
                self.assertEqual(legal_actions(hand, 5)["call"], 0)
                self.assertEqual(legal_actions(hand, 5)["min"], 120)
                self.act(hand, 5, action, 120 if action == "raise" else None)
                if action == "raise":
                    self.assertEqual(legal_actions(hand, 8)["call"], 60)
                    for seat in (8, 10, 2):
                        self.act(hand, seat, "call")
                self.assertEqual((hand["street"], hand["actor"]), (1, 10))

    def test_straddler_with_exactly_the_forced_amount_gets_no_further_turn(self):
        hand = make_hand({1: 200, 2: 200, 3: 200, 4: 40}, straddle=(4, 40))
        self.assertEqual(hand["actions"][2], [4, "straddle", 40])
        self.assertEqual(hand["players"]["4"]["stack"], 0)
        for seat in (1, 2, 3):
            self.act(hand, seat, "call")
        self.assertEqual((hand["street"], hand["actor"]), (1, 2))
        self.assertIsNone(legal_actions(hand, 4))

    def test_short_small_blind_is_all_in_and_skipped_in_betting_order(self):
        hand = make_hand({1: 200, 2: 4, 3: 200})
        self.assertEqual(hand["actions"][0], [2, "small blind", 4])
        self.assertEqual(hand["players"]["2"]["stack"], 0)
        self.act(hand, 1, "call")
        self.act(hand, 3, "check")
        self.assertEqual((hand["street"], hand["actor"]), (1, 3))
        self.assertIsNone(legal_actions(hand, 2))
        self.act(hand, 3, "check")
        self.act(hand, 1, "check")
        self.assertEqual(hand["actor"], 3)

    def test_short_big_blind_keeps_nominal_bring_in_when_two_can_bet(self):
        hand = make_hand({1: 200, 2: 200, 3: 14})
        self.assertEqual(hand["actions"][1], [3, "big blind", 14])
        self.assertEqual(legal_actions(hand, 1), {"call": 20, "min": 40, "max": 200, "price": 20})
        self.act(hand, 1, "call")
        self.assertEqual(legal_actions(hand, 2)["call"], 10)
        self.act(hand, 2, "call")
        self.assertEqual((hand["street"], hand["actor"]), (1, 2))
        self.assertEqual([hand["players"][str(seat)]["paid"] for seat in (1, 2, 3)], [20, 20, 14])

    def test_only_remaining_player_can_call_the_actual_short_big_blind_or_fold(self):
        for response in ("call", "fold"):
            with self.subTest(response=response):
                hand = make_hand({1: 200, 2: 14}, small=1, big=2)
                self.assertEqual(legal_actions(hand, 1), {"call": 4, "min": None, "max": None, "price": 14})
                self.act(hand, 1, response)
                self.assertIsNone(hand["actor"])
                total = sum(hand["result"]["payouts"].values())
                self.assertEqual((len(hand["board"]), total), (5, 28) if response == "call" else (0, 20))

    def test_short_big_blind_at_or_below_small_blind_runs_out_without_action(self):
        for big_blind in (1, 8, 10):
            with self.subTest(big_blind=big_blind):
                hand = make_hand({1: 200, 2: big_blind}, small=1, big=2)
                self.assertIsNone(hand["actor"])
                self.assertEqual(len(hand["board"]), 5)
                self.assertEqual(sum(hand["result"]["payouts"].values()), 2 * big_blind)
                self.assertEqual(sum(p["stack"] for p in hand["players"].values()), 200 + big_blind)

    def test_both_blinds_all_in_runs_out_without_a_command(self):
        hand = make_hand({1: 10, 2: 15}, small=1, big=2)
        self.assertIsNotNone(hand["result"])
        self.assertIsNone(hand["actor"])
        actions = [item[1] for item in hand["actions"]]
        self.assertEqual(actions, ["small blind", "big blind", "flop", "turn", "river", "uncalled returned"])
        self.assertEqual(hand["actions"][-1], [2, "uncalled returned", 5])
        self.assertEqual(set(hand["result"]["shown"]), {"1", "2"})
        self.assertEqual(sum(hand["result"]["payouts"].values()), 20)

    def test_call_with_less_than_amount_facing_uses_only_remaining_chips(self):
        hand = make_hand({1: 14, 2: 200}, small=1, big=2)
        self.assertEqual(legal_actions(hand, 1), {"call": 4, "min": None, "max": None, "price": 20})
        self.act(hand, 1, "call")
        self.assertIn([1, "call", 4], hand["actions"])
        self.assertIn([2, "uncalled returned", 6], hand["actions"])
        self.assertEqual(len(hand["board"]), 5)
        self.assertEqual(sum(hand["result"]["payouts"].values()), 28)

    def test_short_opening_all_in_does_not_lower_full_raise_or_reopen_checker(self):
        hand = make_hand({1: 200, 2: 200, 3: 27, 4: 200})
        for seat in (4, 1, 2, 3):
            self.act(hand, seat, "check" if seat == 3 else "call")
        self.act(hand, 2, "check")
        self.assertEqual(legal_actions(hand, 3)["min"], 7)
        self.act(hand, 3, "raise", 7)
        self.assertEqual(hand["actions"][-1], [3, "bet", 7])
        self.assertEqual(legal_actions(hand, 4), {"call": 7, "min": 27, "max": 180, "price": 7})
        self.act(hand, 4, "call")
        self.act(hand, 1, "call")
        self.assertEqual(legal_actions(hand, 2), {"call": 7, "min": None, "max": None, "price": 7})
        self.act(hand, 2, "call")
        self.assertEqual((hand["street"], hand["actor"]), (2, 2))

    def test_full_opening_bet_reopens_a_previous_checker(self):
        hand = make_hand({1: 200, 2: 200}, small=1, big=2)
        self.act(hand, 1, "call")
        self.act(hand, 2, "check")
        self.act(hand, 2, "check")
        self.act(hand, 1, "raise", 20)
        self.assertEqual(hand["actions"][-1], [1, "bet", 20])
        self.assertEqual(legal_actions(hand, 2), {"call": 20, "min": 40, "max": 180, "price": 20})

    def test_cumulative_all_ins_reopen_exactly_at_a_full_raise(self):
        for final_all_in in (99, 100):
            with self.subTest(final_all_in=final_all_in):
                hand = make_hand({1: 200, 2: 200, 3: 200, 4: 200, 5: 75, 6: final_all_in})
                self.act(hand, 4, "raise", 60)
                self.act(hand, 5, "raise", 75)
                self.act(hand, 6, "raise", final_all_in)
                self.assertEqual(legal_actions(hand, 1)["min"], final_all_in + 40)
                self.act(hand, 1, "call")
                self.act(hand, 2, "fold")
                self.act(hand, 3, "fold")
                self.assertEqual(hand["actor"], 4)
                options = legal_actions(hand, 4)
                self.assertEqual(options["call"], final_all_in - 60)
                self.assertEqual(options["min"], 140 if final_all_in == 100 else None)
                if final_all_in == 100:
                    self.act(hand, 4, "raise", 140)
                    self.assertEqual(legal_actions(hand, 1)["min"], 180)
                else:
                    with self.assertRaises(ValueError):
                        play(hand, 4, "raise", 139, 100)
                    self.act(hand, 4, "call")
                    self.assertEqual(hand["street"], 1)

    def test_short_raises_reopen_for_earlier_bettor_but_not_for_later_caller(self):
        hand = make_hand({1: 200, 2: 200, 3: 200, 4: 200, 5: 75, 6: 200, 7: 100})
        self.act(hand, 4, "raise", 60)
        self.act(hand, 5, "raise", 75)
        self.act(hand, 6, "call")
        self.act(hand, 7, "raise", 100)
        self.act(hand, 1, "call")
        self.act(hand, 2, "fold")
        self.act(hand, 3, "fold")
        self.assertEqual(legal_actions(hand, 4)["min"], 140)
        self.act(hand, 4, "call")
        self.assertEqual(legal_actions(hand, 6), {"call": 25, "min": None, "max": None, "price": 100})
        self.act(hand, 6, "call")
        self.assertEqual(hand["street"], 1)

    def test_uncontested_fold_returns_excess_without_drawing_or_showing_cards(self):
        hand = make_hand({1: 200, 2: 200}, small=1, big=2)
        self.act(hand, 1, "fold")
        self.assertEqual(hand["result"]["board"], [])
        self.assertEqual(hand["result"]["shown"], {})
        self.assertEqual(hand["result"]["payouts"], {2: 20})
        self.assertIn([2, "uncalled returned", 10], hand["actions"])
        self.assertEqual(len(hand["deck"]), 48)
        self.assertIsNone(legal_actions(hand, 1))
        with self.assertRaises(ValueError):
            play(hand, 1, "fold", None, 100)

    def test_folding_an_option_when_check_is_available_is_binding(self):
        hand = make_hand({1: 200, 2: 200}, small=1, big=2)
        self.act(hand, 1, "call")
        self.assertEqual(legal_actions(hand, 2)["call"], 0)
        self.act(hand, 2, "fold")
        self.assertEqual(hand["result"]["payouts"], {1: 40})
        self.assertFalse(hand["result"]["board"])
        self.assertFalse(hand["result"]["shown"])

    def test_river_all_in_uses_existing_board_and_consumes_no_extra_cards(self):
        hand = make_hand({1: 200, 2: 200}, small=1, big=2)
        self.act(hand, 1, "call")
        self.act(hand, 2, "check")
        for _ in range(2):
            self.act(hand, 2, "check")
            self.act(hand, 1, "check")
        self.assertEqual((hand["street"], len(hand["board"])), (3, 5))
        deck = hand["deck"].copy()
        board = hand["board"].copy()

        self.act(hand, 2, "raise", 180)
        self.assertEqual(legal_actions(hand, 1)["call"], 180)
        self.act(hand, 1, "call")
        self.assertEqual(hand["deck"], deck)
        self.assertEqual(hand["result"]["board"], board)
        self.assertEqual(set(hand["result"]["shown"]), {"1", "2"})
        self.assertEqual(sum(hand["result"]["payouts"].values()), 400)

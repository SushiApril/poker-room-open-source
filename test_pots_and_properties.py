import random
import unittest
from collections import Counter
from unittest.mock import patch

from holdem import best_rank, legal_actions, open_hand, play


def seats_after(seats, button):
    return [seat for seat in (*range(button + 1, 11), *range(1, button + 1)) if seat in seats]


def start_hand(stacks, dealer=1, *, blinds=(10, 20), straddle=None):
    seats = {number: {"name": str(number), "stack": stack} for number, stack in stacks.items()}
    order = seats_after(seats, dealer)
    small, big = (dealer, order[0]) if len(seats) == 2 else order[:2]
    return open_hand(1, seats, dealer, small, big, *blinds, straddle, 0)


def fixed_hand(stacks, hole, board, dealer=1):
    order = seats_after(stacks, dealer)
    dealt = [hole[seat][card] for card in range(2) for seat in order]
    burns = iter(card for card in (f"{rank}{suit}" for rank in "23456789TJQKA" for suit in "cdhs")
                 if card not in dealt and card not in board)
    draw_order = dealt + [next(burns), *board[:3], next(burns), board[3], next(burns), board[4]]

    def load_deck(deck):
        deck[:] = [card for card in deck if card not in draw_order] + draw_order[::-1]

    with patch("holdem.RNG.shuffle", side_effect=load_deck):
        return start_hand(stacks, dealer)


def act(hand, *actions):
    for seat, action, *amount in actions:
        play(hand, seat, action, amount[0] if amount else None, 0)


def reference_awards(hand):
    """Rebuild wagers from the action log and allocate each contributed cent."""
    paid = Counter()
    hand_seats = {int(seat) for seat in hand["players"]}
    clockwise = seats_after(hand_seats, hand["dealer"])
    folded = set()
    for seat, action, amount in hand["actions"]:
        if action in {"small blind", "big blind", "straddle", "bet", "raise", "call"}:
            paid[seat] += amount
        elif action == "fold":
            folded.add(seat)

    live = [seat for seat in clockwise if seat not in folded]
    ranks = {seat: best_rank(hand["board"] + hand["players"][str(seat)]["cards"])
             for seat in live} if len(live) > 1 else {}
    side_pots = Counter()
    returned = Counter()
    for cent in range(1, max(paid.values()) + 1):
        contributors = [seat for seat in clockwise if paid[seat] >= cent]
        if len(contributors) == 1:
            returned[contributors[0]] += 1
        else:
            eligible = tuple(seat for seat in live if paid[seat] >= cent) if ranks else tuple(live)
            side_pots[eligible] += len(contributors)

    winnings = Counter()
    for eligible, cents in side_pots.items():
        winners = live
        if ranks:
            high_rank = max(ranks[seat] for seat in eligible)
            winners = [seat for seat in eligible if ranks[seat] == high_rank]
        for cent in range(cents):
            winnings[winners[cent % len(winners)]] += 1
    return dict(winnings), dict(returned), dict(paid)


class PotSettlementTest(unittest.TestCase):
    def test_short_stack_wins_main_pot_and_second_best_wins_side_pot(self):
        stacks = {1: 30, 2: 90, 3: 90}
        hole = {1: ("Js", "Jd"), 2: ("9h", "9d"), 3: ("Kh", "Kd")}
        board = "2c 5d 7h 9s Jc".split()
        hand = fixed_hand(stacks, hole, board)
        act(hand, (1, "raise", 30), (2, "raise", 90), (3, "call"))
        self.assertEqual(hand["result"]["board"], board)
        self.assertEqual(hand["result"]["payouts"], {1: 90, 2: 120})
        self.assertEqual(hand["result"]["shown"], {str(seat): list(cards) for seat, cards in hole.items()})
        self.assertIsNone(hand["deadline"])

    def test_four_nested_pots_are_awarded_to_four_different_players(self):
        stacks = {1: 35, 2: 73, 3: 151, 4: 211, 5: 211}
        hole = {1: ("Js", "Jd"), 2: ("9h", "9d"), 3: ("7c", "7d"), 4: ("5c", "5h"), 5: ("Ah", "Ad")}
        hand = fixed_hand(stacks, hole, "2c 5d 7h 9s Jc".split())
        act(hand, (4, "raise", 211), (5, "call"), (1, "call"), (2, "call"), (3, "call"))
        self.assertEqual(hand["result"]["payouts"], {1: 175, 2: 152, 3: 234, 4: 120})
        self.assertEqual(hand["players"]["5"]["stack"], 0)

    def test_two_deep_players_keep_betting_while_a_short_stack_is_all_in(self):
        stacks = {1: 30, 2: 100, 3: 150}
        hole = {1: ("Js", "Jd"), 2: ("9h", "9d"), 3: ("Kh", "Kd")}
        board = "2c 5d 7h 9s Jc".split()
        hand = fixed_hand(stacks, hole, board)
        act(hand, (1, "raise", 30), (2, "call"), (3, "call"))
        self.assertEqual((hand["board"], hand["actor"]), (board[:3], 2))
        self.assertEqual(hand["players"]["1"]["stack"], 0)
        self.assertIsNone(hand["result"])

        act(hand, (2, "check"), (3, "raise", 70), (2, "call"))
        self.assertEqual(hand["result"]["board"], board)
        self.assertEqual(hand["result"]["payouts"], {1: 90, 2: 140})
        self.assertEqual(hand["players"]["3"]["stack"], 50)

    def test_odd_cents_are_split_in_each_pot_in_button_order(self):
        stacks = {5: 62, 1: 21, 4: 62, 2: 41, 3: 62}
        hole = {1: ("2d", "3h"), 2: ("Ad", "9d"), 3: ("Ts", "8d"), 4: ("Th", "7d"), 5: ("9s", "8s")}
        hand = fixed_hand(stacks, hole, "Ac Kd Qs Jh 2c".split(), dealer=3)
        act(hand, (1, "raise", 21), (2, "raise", 41), (3, "raise", 62), (4, "call"), (5, "call"))
        # The two straights tie. Seat 4 takes the remainder of both the 105c and 63c pots.
        self.assertEqual(hand["result"]["payouts"], {3: 123, 4: 125})

    def test_folded_player_contributes_dead_money_even_with_the_best_cards(self):
        stacks = {1: 300, 2: 300, 3: 300}
        hole = {1: ("Ts", "9c"), 2: ("Ad", "9d"), 3: ("Kh", "8d")}
        hand = fixed_hand(stacks, hole, "Ac Kd Qs Jh 2c".split())
        act(hand, (1, "call"), (2, "call"), (3, "check"))
        act(hand, (2, "raise", 40), (3, "call"), (1, "fold"))
        act(hand, (2, "check"), (3, "check"), (2, "check"), (3, "check"))
        self.assertEqual(hand["result"]["payouts"], {2: 140})
        self.assertEqual(set(hand["result"]["shown"]), {"2", "3"})
        self.assertEqual(hand["players"]["1"]["stack"], 280)

    def test_short_call_gets_only_the_matched_chips_and_overbet_returns(self):
        stacks = {1: 300, 2: 100}
        hole = {1: ("Kh", "8d"), 2: ("Ts", "9c")}
        hand = fixed_hand(stacks, hole, "Ac Kd Qs Jh 2c".split())
        act(hand, (1, "raise", 300), (2, "call"))
        self.assertEqual(hand["result"]["payouts"], {2: 200})
        self.assertIn([1, "uncalled returned", 200], hand["result"]["actions"])
        self.assertEqual([p["stack"] for p in hand["players"].values()], [200, 200])

    def test_unmatched_river_bet_returns_when_opponent_folds(self):
        stacks = {1: 300, 2: 300}
        hole = {1: ("Ts", "9c"), 2: ("Ad", "9d")}
        board = "Ac Kd Qs Jh 2c".split()
        hand = fixed_hand(stacks, hole, board)
        act(hand, (1, "call"), (2, "check"), (2, "check"), (1, "raise", 50), (2, "call"))
        act(hand, (2, "check"), (1, "check"), (2, "raise", 80), (1, "fold"))
        self.assertEqual(hand["result"]["board"], board)
        self.assertEqual(hand["result"]["payouts"], {2: 140})
        self.assertIn([2, "uncalled returned", 80], hand["result"]["actions"])
        self.assertEqual(hand["result"]["shown"], {})

    def test_both_blinds_all_in_run_out_the_board_without_requiring_a_turn(self):
        stacks = {1: 5, 2: 12}
        hole = {1: ("Ts", "9c"), 2: ("Ad", "9d")}
        board = "Ac Kd Qs Jh 2c".split()
        hand = fixed_hand(stacks, hole, board)
        self.assertEqual(hand["result"]["board"], board)
        self.assertEqual(hand["result"]["payouts"], {1: 10})
        self.assertIn([2, "uncalled returned", 7], hand["result"]["actions"])
        self.assertEqual([entry[1] for entry in hand["actions"] if entry[0] is None], ["flop", "turn", "river"])
        self.assertEqual(hand["turn"], 0)

    def test_last_player_with_chips_can_fold_instead_of_matching_an_all_in_blind(self):
        stacks = {1: 300, 2: 300, 3: 15}
        hole = {1: ("Ts", "9c"), 2: ("Ad", "9d"), 3: ("Kh", "8d")}
        hand = fixed_hand(stacks, hole, "Ac Kd Qs Jh 2c".split())
        act(hand, (1, "fold"))
        self.assertEqual(hand["actor"], 2)
        self.assertEqual(legal_actions(hand, 2)["call"], 5)
        self.assertIsNone(legal_actions(hand, 2)["min"])
        act(hand, (2, "fold"))
        self.assertIn([3, "uncalled returned", 5], hand["actions"])
        self.assertEqual(hand["result"]["payouts"], {3: 20})
        self.assertEqual(hand["result"]["board"], [])
        self.assertEqual(hand["result"]["shown"], {})


class SettlementPropertiesTest(unittest.TestCase):
    def test_seeded_hands_match_cent_by_cent_accounting_and_consume_unique_cards(self):
        choices = random.Random(20261208)
        card_order = random.Random(107923)
        with patch("holdem.RNG.shuffle", side_effect=card_order.shuffle):
            for case in range(1800):
                population = choices.sample(range(1, 11), 2 + case % 9)
                stacks = {seat: choices.randint(1, 250) for seat in population}
                dealer = choices.choice(population)
                big = choices.randint(6, 32)
                small = choices.randint(1, big)
                straddle = None
                if len(population) >= 3 and case % 4 == 0:
                    utg = seats_after(population, dealer)[2]
                    amount = big * choices.choice((2, 3))
                    if stacks[utg] >= amount:
                        straddle = (utg, amount)
                hand = start_hand(stacks, dealer, blinds=(small, big), straddle=straddle)
                with self.subTest(case=case):
                    for _ in range(120):
                        if hand["result"] is not None:
                            break
                        self.assertEqual(sum(p["stack"] + p["paid"] for p in hand["players"].values()), sum(stacks.values()))
                        seat = hand["actor"]
                        legal = legal_actions(hand, seat)
                        roll = choices.random()
                        if roll < 0.17:
                            act(hand, (seat, "fold"))
                        elif roll < 0.52 and legal["min"] is not None:
                            amount = choices.choice((legal["min"], (legal["min"] + legal["max"]) // 2, legal["max"]))
                            act(hand, (seat, "raise", amount))
                        else:
                            act(hand, (seat, "call" if legal["call"] else "check"))
                    self.assertIsNotNone(hand["result"])
                    awards, refunds, wagered = reference_awards(hand)
                    self.assertEqual(hand["result"]["payouts"], awards)
                    self.assertEqual({seat: amount for seat, action, amount in hand["actions"]
                                      if action == "uncalled returned"}, refunds)
                    self.assertEqual({int(seat): p["stack"] for seat, p in hand["players"].items()},
                                     {seat: stack - wagered.get(seat, 0) + refunds.get(seat, 0) + awards.get(seat, 0)
                                      for seat, stack in stacks.items()})
                    board = hand["board"]
                    visible_deck = board + hand["deck"] + [c for p in hand["players"].values() for c in p["cards"]]
                    burns = {0: 0, 3: 1, 4: 2, 5: 3}[len(board)]
                    self.assertEqual(len(set(visible_deck)), len(visible_deck))
                    self.assertEqual(len(visible_deck) + burns, 52)

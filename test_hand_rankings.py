import os
import random
import unittest
from collections import Counter, defaultdict
from itertools import combinations, permutations, product
from math import comb

from holdem import best_rank, five_card_rank


VALUES = {rank: value for value, rank in enumerate("23456789TJQKA", 2)}
STANDARD_DECK = tuple(rank + suit for rank, suit in product(VALUES, "cdhs"))


def straight_high(ranks):
    if 14 in ranks:
        ranks = ranks | {1}
    return next((high for high in range(14, 4, -1)
                 if set(range(high - 4, high + 1)) <= ranks), 0)


def reference_best_rank(cards):
    """Rank the whole hand directly, without enumerating five-card subsets."""
    groups = defaultdict(set)
    suits = defaultdict(set)
    for rank, suit in cards:
        groups[VALUES[rank]].add(suit)
        suits[suit].add(VALUES[rank])

    ranks = sorted(groups, reverse=True)
    flushes = [values for values in suits.values() if len(values) >= 5]
    straight_flush = max(map(straight_high, flushes), default=0)
    if straight_flush:
        return (8, straight_flush)
    quads = next((rank for rank in ranks if len(groups[rank]) == 4), None)
    if quads:
        return (7, quads, next(rank for rank in ranks if rank != quads))
    trips = next((rank for rank in ranks if len(groups[rank]) >= 3), None)
    pairs = [rank for rank in ranks if len(groups[rank]) >= 2]
    house_pair = next((rank for rank in pairs if rank != trips), None)
    if trips and house_pair:
        return (6, trips, house_pair)
    if flushes:
        return (5, *max(sorted(values, reverse=True)[:5] for values in flushes))
    straight = straight_high(set(ranks))
    if straight:
        return (4, straight)
    if trips:
        return (3, trips, *[rank for rank in ranks if rank != trips][:2])
    if len(pairs) >= 2:
        high, low = pairs[:2]
        return (2, high, low, next(rank for rank in ranks if rank not in (high, low)))
    if pairs:
        return (1, pairs[0], *[rank for rank in ranks if rank != pairs[0]][:3])
    return (0, *ranks[:5])


class HandRankingTest(unittest.TestCase):
    def test_each_five_card_category_and_exact_rank_fields(self):
        cases = [
            ("high card", "Ac Jd 9h 6s 3c", (0, 14, 11, 9, 6, 3)),
            ("pair", "Ac Ad Jh 6s 3c", (1, 14, 11, 6, 3)),
            ("two pair", "Ac Ad Jh Js 3c", (2, 14, 11, 3)),
            ("trips", "Ac Ad Ah 6s 3c", (3, 14, 6, 3)),
            ("straight", "6c 7d 8h 9s Tc", (4, 10)),
            ("flush", "Ac Jc 9c 6c 3c", (5, 14, 11, 9, 6, 3)),
            ("full house", "Ac Ad Ah Js Jc", (6, 14, 11)),
            ("quads", "Ac Ad Ah As Jc", (7, 14, 11)),
            ("straight flush", "6c 7c 8c 9c Tc", (8, 10)),
            ("royal flush", "Tc Jc Qc Kc Ac", (8, 14)),
        ]
        actual = []
        for label, hand, rank in cases:
            with self.subTest(category=label):
                score = five_card_rank(hand.split())
                self.assertEqual(score, rank)
                actual.append(score)
        self.assertEqual(actual, sorted(set(actual)))

    def test_all_tiebreak_slots_are_compared_in_order(self):
        comparisons = [
            ("straight flush high card", "2s 3s 4s 5s 6s", "As 2s 3s 4s 5s"),
            ("quads rank", "Kc Kd Kh Ks 2d", "Qc Qd Qh Qs Ad"),
            ("quads kicker", "Kc Kd Kh Ks Ad", "Kc Kd Kh Ks Qd"),
            ("full house trips before pair", "Ac Ad Ah 2c 2d", "Kc Kd Kh Qc Qd"),
            ("full house pair", "Ac Ad Ah 4c 4d", "Ac Ad Ah 3c 3d"),
            ("straight high card", "Tc Jd Qs Kh Ac", "9c Td Js Qh Kc"),
            ("trips rank", "Ac Ad Ah 7s 4c", "Kc Kd Kh Qs Jc"),
            ("trips first kicker", "Ac Ad Ah Ts 4c", "Ac Ad Ah 9s 8c"),
            ("trips second kicker", "Ac Ad Ah Ts 5c", "Ac Ad Ah Ts 4c"),
            ("two pair high", "Ac Ad 2h 2s 4c", "Kc Kd Qh Qs Jc"),
            ("two pair low", "Ac Ad Jh Js 2c", "Ac Ad Th Ts Kc"),
            ("two pair kicker", "Ac Ad Jh Js Kc", "Ac Ad Jh Js Qc"),
            ("pair rank", "Ac Ad 9h 8s 7c", "Kc Kd Qh Js Tc"),
            ("pair first kicker", "Ac Ad Qh 8s 6c", "Ac Ad Jh Ts 9c"),
            ("pair second kicker", "Ac Ad Qh Ts 6c", "Ac Ad Qh 9s 8c"),
            ("pair third kicker", "Ac Ad Qh Ts 7c", "Ac Ad Qh Ts 6c"),
        ]
        # Use the same rank comparisons with matching or mixed suits to test all
        # five kicker positions in both flushes and high-card hands.
        strong = "A J 9 6 4".split()
        weak = "K T 8 5 3".split()
        for label, suits in [("flush", "ccccc"), ("high card", "cdhsc")]:
            for index, rank in enumerate(weak):
                weaker_hand = strong.copy()
                weaker_hand[index] = rank
                comparisons.append((f"{label} kicker {index + 1}",
                                    " ".join(rank + suit for rank, suit in zip(strong, suits)),
                                    " ".join(rank + suit for rank, suit in zip(weaker_hand, suits))))
        for label, higher, lower in comparisons:
            with self.subTest(field=label):
                self.assertGreater(five_card_rank(higher.split()), five_card_rank(lower.split()))

    def test_ace_low_straights_still_rank_below_six_high(self):
        wheel = five_card_rank("Ac 2d 3h 4s 5c".split())
        self.assertEqual(wheel, (4, 5))
        self.assertGreater(five_card_rank("2c 3d 4h 5s 6c".split()), wheel)
        self.assertEqual(five_card_rank("As 2s 3s 4s 5s".split()), (8, 5))
        self.assertEqual(five_card_rank("Qc Kd Ah 2s 3c".split()), (0, 14, 13, 12, 3, 2))
        self.assertEqual(best_rank("Ac 2d 3h 4s 5c 6d 7h".split()), (4, 7))
        self.assertEqual(best_rank("As 2s 3s 4s 5s 6s 7h".split()), (8, 6))

    def test_best_five_chosen_from_seven_cards(self):
        cases = [
            ("two trips", "Kh Kc Kd Ah Ac Ad 2d", (6, 14, 13)),
            ("trips plus two pairs", "Qh Qc Qd Ah Ac Kd Kh", (6, 12, 14)),
            ("three pairs", "Ah Ac Kh Kc Qh Qc 2d", (2, 14, 13, 12)),
            ("three pairs with overcard", "Kh Kc Qh Qc Jh Jc Ad", (2, 13, 12, 14)),
            ("six suited cards", "Ah Kh Jh 9h 6h 2h Ks", (5, 14, 13, 11, 9, 6)),
            ("seven suited cards", "Ah Kh Jh 9h 6h 3h 2h", (5, 14, 13, 11, 9, 6)),
            ("straight and flush do not make a straight flush", "2h 3h 4h 8h Ah 5c 6d", (5, 14, 8, 4, 3, 2)),
            ("straights ignore duplicate ranks", "4h 5c 5h 6c 7d 8s 9c", (4, 9)),
            ("quads with multiple kickers", "2h 2c 2d 2s Ac Kc Qs", (7, 2, 14)),
            ("best five high cards", "2h 4c 6d 8s Jc Kc As", (0, 14, 13, 11, 8, 6)),
        ]
        for label, hand, rank in cases:
            with self.subTest(case=label):
                self.assertEqual(best_rank(hand.split()), rank)

    def test_board_play_and_equal_rank_different_suits(self):
        # A royal-flush board beats the strongest two-card pocket hand.
        board = "Th Jh Qh Kh Ah".split()
        for player in ["As Ad", "2c 3d", "9h 8h"]:
            with self.subTest(player=player):
                self.assertEqual(best_rank(board + player.split()), best_rank(board))

        board = "8h 8d 8c 8s Qh".split()
        self.assertEqual(best_rank(board + "2c 3d".split()), best_rank(board + "Jc Tc".split()))
        self.assertGreater(best_rank(board + "As Jd".split()), best_rank(board))

        board = "Ac Jd 9s 6h 3c".split()
        self.assertEqual(best_rank(board + "As Kc".split()), best_rank(board + "Ad Kh".split()))
        self.assertGreater(best_rank(board + "As Kc".split()), best_rank(board + "Ad Qh".split()))

    def test_card_order_and_suit_order_do_not_break_ties(self):
        cards = "As 2s 3s 4s 5s 6s 7h".split()
        for ordering in permutations(cards):
            self.assertEqual(best_rank(ordering), (8, 6), ordering)
        for suits in permutations("cdhs"):
            remap = dict(zip("cdhs", suits))
            self.assertEqual(best_rank([rank + remap[suit] for rank, suit in cards]), (8, 6))

    def test_seeded_hands_match_an_independent_direct_evaluator(self):
        rng = random.Random(41_787)
        for card_count in (5, 6, 7):
            for _ in range(1_000):
                cards = rng.sample(STANDARD_DECK, card_count)
                self.assertEqual(best_rank(cards), reference_best_rank(cards), cards)

    @unittest.skipUnless(os.environ.get("POKER_EXHAUSTIVE_RANKS") == "1",
                         "set POKER_EXHAUSTIVE_RANKS=1 to enumerate the full deck")
    def test_every_five_card_deal_has_the_expected_rank_frequencies(self):
        frequencies = Counter(five_card_rank(cards) for cards in combinations(STANDARD_DECK, 5))
        self.assertEqual(sum(frequencies.values()), comb(52, 5))

        # The number of rank patterns and physical suit assignments per pattern
        # in a standard deck. A royal counts as an ace-high straight flush.
        patterns_and_suits = {
            0: (comb(13, 5) - 10, 4**5 - 4),
            1: (13 * comb(12, 3), comb(4, 2) * 4**3),
            2: (comb(13, 2) * 11, comb(4, 2)**2 * 4),
            3: (13 * comb(12, 2), comb(4, 3) * 4**2),
            4: (10, 4**5 - 4),
            5: (comb(13, 5) - 10, 4),
            6: (13 * 12, comb(4, 3) * comb(4, 2)),
            7: (13 * 12, 4),
            8: (10, 4),
        }
        rank_pattern_counts = Counter(rank[0] for rank in frequencies)
        self.assertEqual(rank_pattern_counts, {kind: patterns for kind, (patterns, _) in patterns_and_suits.items()})
        for rank, count in frequencies.items():
            self.assertEqual(count, patterns_and_suits[rank[0]][1], rank)

import json
import unittest
from unittest.mock import patch

from holdem import open_hand, play
from table import apply_command, new_player, new_table, snapshot, tick


def command(table, player, operation, *, now=0, **fields):
    apply_command(table, player, {"type": operation, **fields}, now)


def funded_table(*guests, guest_buy_ins=None):
    table = new_table("Host", 0)
    host = table["host"]
    command(table, host, "seat", seat=1, amount=2000)
    guest_buy_ins = guest_buy_ins or {}
    for seat, guest in enumerate(guests, 2):
        table["players"][guest] = new_player(guest)
        command(table, guest, "seat", seat=seat, amount=guest_buy_ins.get(guest, 2000))
        request = next(iter(table["requests"]))
        command(table, host, "review", request=request, approve=True)
    return table


class RulesRegressions(unittest.TestCase):
    def test_folded_amounts_do_not_split_an_even_main_pot_into_odd_pots(self):
        seats = {seat: {"name": str(seat), "stack": 2000} for seat in range(1, 6)}
        hand = open_hand(1, seats, 1, 2, 3, 5, 11, None, 0)
        for seat in (4, 5, 1, 2, 3):
            play(hand, seat, "check" if seat == 3 else "call", None, 0)

        with patch("holdem.best_rank", return_value=(0, 14, 13, 12, 11, 10)):
            for folded_seat, remaining in ((4, (3, 4, 5, 1)), (5, (3, 5, 1)), (1, (3, 1))):
                play(hand, 2, "raise", 11, 0)
                for seat in remaining:
                    action = "fold" if seat == folded_seat else "call"
                    play(hand, seat, action, None, 0)

        self.assertEqual(hand["result"]["payouts"], {2: 77, 3: 77})

    def test_straddle_offer_shows_capped_blinds_before_deal(self):
        table = funded_table("Guest A", "Guest B", "Guest C", guest_buy_ins={"Guest A": 4, "Guest B": 13})
        host = table["host"]
        command(table, host, "start")
        # Persisted offers already contain these positions and amounts.
        table = json.loads(json.dumps(table))
        view = snapshot(table, "Guest B")
        offer = view["offer"]
        self.assertEqual((offer["dealer"], offer["small"], offer["big"], offer["eligible"], offer["pot"]), (1, 2, 3, 4, 17))
        self.assertEqual([(view["players"][seat]["bet"], view["players"][seat]["stack"]) for seat in (2, 3)],
                         [(4, 0), (13, 0)])
        self.assertIsNone(view["hand"])
        self.assertTrue(all(not player["cards"] for player in view["players"].values()))
        self.assertEqual(table["players"]["Guest A"]["stack"], 4)
        self.assertEqual(table["players"]["Guest B"]["stack"], 13)

        with self.assertRaisesRegex(ValueError, "offer has expired"):
            command(table, "Guest B", "straddle", number=1, offer=offer["id"], accept=True)
        command(table, "Guest C", "straddle", number=1, offer=offer["id"], accept=True)
        after = snapshot(table, "Guest B")
        self.assertIsNone(after["offer"])
        self.assertEqual((after["hand"]["actor"], after["hand"]["pot"]), (1, 57))
        self.assertEqual([after["players"][seat]["bet"] for seat in (2, 3, 4)], [4, 13, 40])
        self.assertEqual(after["players"][2]["cards"], ["?", "?"])
        self.assertEqual(len(after["players"][3]["cards"]), 2)
        self.assertNotIn("?", after["players"][3]["cards"])

    def test_pause_and_end_cancel_an_undealt_straddle_offer(self):
        for operation, status in (("pause", "paused"), ("end", "ended")):
            with self.subTest(operation=operation):
                table = funded_table("Guest A", "Guest B")
                host = table["host"]
                command(table, host, "start")
                self.assertIsNotNone(table["offer"])

                command(table, host, operation)
                tick(table, 6)

                self.assertEqual(table["status"], status)
                self.assertEqual(table["count"], 0)
                self.assertIsNone(table["offer"])
                self.assertIsNone(table["hand"])
                view = snapshot(table, host)
                self.assertTrue(all(player["bet"] == 0 for player in view["players"].values()))
                self.assertTrue(all(entry["net"] == 0 for entry in view["ledger"]))
                if operation == "pause":
                    command(table, host, "resume")
                    self.assertIsNotNone(table["offer"])

    def test_previous_straddle_choice_cannot_act_on_reopened_offer(self):
        table = funded_table("Guest A", "Guest B")
        host = table["host"]
        command(table, host, "start")
        original = snapshot(table, host)["offer"]
        command(table, host, "pause")
        command(table, host, "resume")
        current = snapshot(table, host)["offer"]
        self.assertEqual(original["eligible"], current["eligible"])
        with self.assertRaisesRegex(ValueError, "offer has expired"):
            command(table, host, "straddle", number=1, offer=original["id"], accept=True)
        self.assertIsNone(table["hand"])
        command(table, host, "straddle", number=1, offer=current["id"], accept=True)
        self.assertEqual(table["hand"]["straddle"], [current["eligible"], current["amount"]])

    def test_showdown_cards_stay_with_their_original_players(self):
        table = funded_table("Guest A")
        host = table["host"]
        command(table, host, "start")
        command(table, host, "act", number=1, turn=table["hand"]["turn"], action="raise", amount=2000)
        with patch("holdem.best_rank", side_effect=[(1, 14, 13, 10, 8), (0, 13, 12, 11, 8, 4)]):
            command(table, "Guest A", "act", number=1, turn=table["hand"]["turn"], action="call")
        table = json.loads(json.dumps(table))
        shown = snapshot(table, host)
        self.assertEqual(len(shown["players"][2]["cards"]), 2)
        self.assertNotIn("showdown_seats", shown)
        self.assertNotIn(host, json.dumps(shown))

        command(table, "Guest A", "leave")
        table["players"]["Guest B"] = new_player("Guest B")
        command(table, "Guest B", "seat", seat=2, amount=2000)
        request = next(iter(table["requests"]))
        command(table, host, "review", request=request, approve=True)
        replaced = snapshot(table, host)
        self.assertEqual(replaced["players"][2]["name"], "Guest B")
        self.assertEqual(replaced["players"][2]["cards"], [])

        del table["showdown_seats"]
        self.assertEqual(snapshot(table, host)["players"][2]["cards"], [])
        self.assertEqual(snapshot(table, host)["history"], shown["history"])

    def test_inactive_straddle_does_not_limit_blinds(self):
        table = funded_table()
        host = table["host"]
        command(table, host, "settings", **{**table["settings"], "straddle": "2.5"})

        settings = {**table["settings"], "big": 25, "straddle_on": False}
        command(table, host, "settings", **settings)
        self.assertEqual(table["settings"], settings)

        with self.assertRaisesRegex(ValueError, "whole number of cents"):
            command(table, host, "settings", **{**settings, "straddle_on": True})
        self.assertEqual(table["settings"], settings)

    def test_turn_clock_restarts_for_each_decision_and_applies_settings_next_hand(self):
        table = funded_table("Guest A")
        host = table["host"]
        settings = table["settings"]
        self.assertEqual(settings["turn_seconds"], 30)
        command(table, host, "settings", **{**settings, "turn_seconds": 11})
        command(table, host, "start", now=100)
        self.assertEqual(snapshot(table, "Guest A")["hand"]["deadline"], 111)

        command(table, host, "settings", now=102, **{**settings, "turn_seconds": 45})
        self.assertEqual(table["hand"]["deadline"], 111)
        command(table, host, "act", now=105, number=1, turn=1, action="call")
        hand = snapshot(table, "Guest A")["hand"]
        self.assertEqual((hand["actor"], hand["turn_seconds"], hand["deadline"]), (2, 11, 116))

        command(table, "Guest A", "act", now=107, number=1, turn=2, action="fold")
        tick(table, table["due"])
        next_hand = snapshot(table, host)["hand"]
        self.assertEqual((next_hand["number"], next_hand["turn_seconds"], next_hand["deadline"]), (2, 45, 158))

    def test_turn_timer_preserves_settings_for_old_clients_and_validates_owner_input(self):
        table = funded_table("Guest A")
        host = table["host"]
        old_payload = {key: value for key, value in table["settings"].items() if key != "turn_seconds"}
        command(table, host, "settings", **old_payload, turn_seconds=50)
        command(table, host, "settings", **{**old_payload, "rebuy": False})
        self.assertEqual(table["settings"]["turn_seconds"], 50)

        with self.assertRaisesRegex(ValueError, "reserved for the host"):
            command(table, "Guest A", "settings", **old_payload, turn_seconds=20)
        for invalid in (None, True, 0, 301, 2.5, "30"):
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, "Turn timer in seconds"):
                command(table, host, "settings", **old_payload, turn_seconds=invalid)
        self.assertEqual(table["settings"]["turn_seconds"], 50)

    def test_legacy_saved_hand_keeps_existing_deadline_then_uses_default(self):
        table = funded_table("Guest A")
        host = table["host"]
        del table["settings"]["turn_seconds"]
        command(table, host, "start", now=100)
        self.assertEqual(table["hand"]["deadline"], 130)
        del table["hand"]["turn_seconds"]
        table["hand"]["deadline"] = 120
        restored = json.loads(json.dumps(table))

        viewer = snapshot(restored, "Guest A")
        self.assertEqual(viewer["settings"]["turn_seconds"], 30)
        self.assertEqual((viewer["hand"]["turn_seconds"], viewer["hand"]["deadline"]), (30, 120))
        command(restored, host, "act", now=105, number=1, turn=1, action="call")
        self.assertEqual(restored["hand"]["deadline"], 135)

    def test_expired_configured_turn_folds_at_its_deadline(self):
        table = funded_table("Guest A")
        host = table["host"]
        command(table, host, "settings", **{**table["settings"], "turn_seconds": 3})
        command(table, host, "start", now=100)
        tick(table, 102.99)
        self.assertEqual(table["hand"]["actor"], 1)
        tick(table, 103)
        self.assertIsNone(table["hand"])
        self.assertIn([1, "fold", 0], table["history"][0]["actions"])

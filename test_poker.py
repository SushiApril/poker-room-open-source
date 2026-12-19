import random
import unittest

from holdem import best_rank, legal_actions, open_hand, play
from table import apply_command, ledger_view, new_player, new_table, snapshot


class HoldemTest(unittest.TestCase):
    def test_hand_ranking(self):
        self.assertEqual(best_rank("Ac 2s 3d 4h 5s 6c 6h".split()), (4, 6))
        self.assertEqual(best_rank("Ah Kh Qh Jh Th 3s 2d".split()), (8, 14))
        self.assertEqual(best_rank("Ah Ac Ad Kc Ks Kh 2d".split()), (6, 14, 13))

    def test_straddle_and_short_all_ins(self):
        seats = {seat: {"name": str(seat), "stack": stack}
                 for seat, stack in enumerate([100, 220, 150, 500], 1)}
        hand = open_hand(1, seats, 1, 2, 3, 10, 20, (4, 60), 0)
        self.assertEqual(hand["actor"], 1)
        self.assertEqual(legal_actions(hand, 1)["min"], 100)
        play(hand, 1, "raise", 100, 0)
        self.assertEqual(hand["raise_by"], 60)
        play(hand, 2, "call", None, 0)
        play(hand, 3, "raise", 150, 0)
        play(hand, 4, "call", None, 0)
        self.assertEqual(hand["actor"], 2)
        self.assertIsNone(legal_actions(hand, 2)["min"])
        play(hand, 2, "call", None, 0)
        self.assertEqual(hand["street"], 1)
        self.assertEqual(hand["actor"], 2)
        play(hand, 2, "raise", 70, 0)
        play(hand, 4, "call", None, 0)
        self.assertEqual(sum(hand["result"]["payouts"].values()), 690)
        self.assertEqual(sum(p["stack"] for p in hand["players"].values()), 970)

    def test_chip_conservation_across_varied_hands(self):
        randomizer = random.Random(12)
        for _ in range(1200):
            count = randomizer.randint(2, 10)
            stacks = {seat: randomizer.randint(1, 400) for seat in range(1, count + 1)}
            seats = {seat: {"name": str(seat), "stack": stack} for seat, stack in stacks.items()}
            dealer, small, big = (1, 1, 2) if count == 2 else (1, 2, 3)
            straddle = (4, 40) if count >= 4 and stacks[4] >= 40 else None
            hand = open_hand(1, seats, dealer, small, big, 10, 20, straddle, 0)
            for _ in range(100):
                if hand["result"] is not None:
                    break
                seat = hand["actor"]
                legal = legal_actions(hand, seat)
                choices = ["call" if legal["call"] else "check", "fold"]
                if legal["min"] is not None:
                    choices += ["raise", "raise"]
                action = randomizer.choice(choices)
                amount = randomizer.randint(legal["min"], legal["max"]) if action == "raise" else None
                play(hand, seat, action, amount, 0)
            self.assertIsNotNone(hand["result"])
            self.assertEqual(sum(stacks.values()), sum(p["stack"] for p in hand["players"].values()))


class TableTest(unittest.TestCase):
    def test_approved_chip_amount_and_private_cards(self):
        table = new_table("Host", 0)
        host = table["host"]
        table["players"]["a"] = new_player("A")
        table["players"]["b"] = new_player("B")

        def command(pid, operation, **kwargs):
            apply_command(table, pid, {"type": operation, **kwargs}, 0)

        command(host, "settings", small=10, big=20, straddle="3.5", straddle_on=True, rebuy=True)
        command(host, "seat", seat=1, amount=2000)
        for pid, seat in [("a", 2), ("b", 3)]:
            command(pid, "seat", seat=seat, amount=2000)
            command(host, "review", request=next(iter(table["requests"])), approve=True)
        command(host, "start")
        self.assertEqual(table["offer"]["amount"], 70)
        command(host, "straddle", number=1, offer=table["offer"]["id"], accept=True)
        self.assertEqual(table["hand"]["price"], 70)
        self.assertEqual(snapshot(table, "a")["players"][1]["cards"], ["?", "?"])
        self.assertNotEqual(snapshot(table, host)["players"][1]["cards"], ["?", "?"])
        command("a", "chips", amount=375)
        request = next(iter(table["requests"]))
        with self.assertRaises(ValueError):
            command("a", "review", request=request, approve=True)
        command(host, "review", request=request, approve=True)
        self.assertEqual(table["players"]["a"]["stack"], 2000)
        self.assertEqual(len(table["ledger"]), 3)
        command(host, "pause")
        for pid in ("a", "b"):
            hand = table["hand"]
            command(pid, "act", number=1, turn=hand["turn"], action="fold")
        self.assertEqual(table["status"], "paused")
        self.assertEqual(table["ledger"][-1]["amount"], 375)
        self.assertEqual(table["ledger"][-1]["kind"], "Top-up")
        command(host, "end")
        self.assertEqual(table["status"], "ended")
        self.assertEqual(sum(row["net"] for row in ledger_view(table)), 0)


class HttpFlowTest(unittest.TestCase):
    def test_invites_dual_browser_buy_in_rebuy_and_archive(self):
        import io
        import json
        import tempfile
        from http.cookies import SimpleCookie
        from pathlib import Path
        from unittest.mock import patch
        from uuid import uuid4

        import server

        class InMemorySocket:
            def __init__(self, data):
                self.input = io.BytesIO(data)
                self.output = bytearray()

            def settimeout(self, _timeout):
                pass

            def makefile(self, _mode, _size):
                return self.input

            def sendall(self, data):
                self.output.extend(data)

        with tempfile.TemporaryDirectory() as directory:
            server.DB_PATH = str(Path(directory) / "poker.sqlite3")
            server.PREFIX = "/poker"
            server.HOST_KEY = "local-test-key-only"
            server.PUBLIC_ORIGIN = "https://example.test"
            server.initialize()

            def http(path, data=None, jar=None, status=200):
                body = json.dumps(data).encode() if data is not None else b""
                headers = [f'{"GET" if data is None else "POST"} {path} HTTP/1.1',
                           "Host: example.test", "Origin: https://example.test"]
                if data is not None:
                    headers.extend(["Content-Type: application/json", f"Content-Length: {len(body)}"])
                if jar:
                    headers.append("Cookie: " + "; ".join(f"{k}={v}" for k, v in jar.items()))
                stream = InMemorySocket(("\r\n".join(headers) + "\r\n\r\n").encode() + body)
                server.Handler(stream, ("127.0.0.1", 1), None)
                raw_headers, payload = bytes(stream.output).split(b"\r\n\r\n", 1)
                self.assertEqual(int(raw_headers.split()[1]), status, payload)
                if jar is not None:
                    for header in raw_headers.decode().split("\r\n"):
                        if header.startswith("Set-Cookie: "):
                            cookies = SimpleCookie()
                            cookies.load(header.removeprefix("Set-Cookie: "))
                            for key, cookie in cookies.items():
                                self.assertTrue(cookie["secure"])
                                jar[key] = cookie.value
                return json.loads(payload) if payload.startswith(b"{") else payload

            host_jar, guest_jar = {}, {}
            base = "/poker/api/"
            self.assertIn(b"Poker Room", http("/poker/"))
            self.assertEqual(http("/poker", status=308), b"")
            host_table = http(base + "host", {"name": "Host", "key": server.HOST_KEY}, host_jar)["table"]
            table_id, invite = host_table["id"], host_table["invite"]

            def command(jar, operation, **fields):
                body = {"table": table_id, "id": str(uuid4()), "type": operation, **fields}
                return http(base + "command", body, jar)["table"]

            guest_view = http(base + "state?invite=" + invite)["table"]
            self.assertNotIn("invite", guest_view)
            self.assertIsNone(guest_view["ledger"])
            http(base + "state?table=" + table_id, status=403)
            command(host_jar, "seat", seat=1, amount=100)
            pending = http(base + "join", {"name": "Friend", "invite": invite, "seat": 2, "amount": 100},
                           guest_jar)["table"]
            self.assertIs(pending["request"], False)
            queue = http(base + "state?table=" + table_id, jar=host_jar)["table"]["requests"]
            command(host_jar, "review", request=queue[0]["id"], approve=True)
            game = command(host_jar, "start")
            self.assertEqual(game["hand"]["actor"], 1)
            self.assertEqual(game["players"]["2"]["cards"], ["?", "?"])
            command(host_jar, "pause")
            game = command(host_jar, "act", action="raise", amount=100, number=1, turn=game["hand"]["turn"])
            with patch("holdem.best_rank", side_effect=[(1, 14, 13, 10, 8), (0, 13, 12, 11, 8, 4)]):
                game = command(guest_jar, "act", action="call", number=1, turn=game["hand"]["turn"])
            self.assertEqual(game["status"], "paused")
            self.assertEqual(game["history"][0]["payouts"], {"1": 200})

            pending = command(guest_jar, "chips", amount=137)
            self.assertEqual(pending["self"]["stack"], 0)
            queue = http(base + "state?table=" + table_id, jar=host_jar)["table"]["requests"]
            body = {"type": "review", "table": table_id, "id": str(uuid4()),
                    "request": queue[0]["id"], "approve": True}
            http(base + "command", body, host_jar)
            http(base + "command", body, host_jar)
            server.initialize()
            recovered = http(base + "state?table=" + table_id, jar=guest_jar)["table"]
            self.assertEqual(recovered["self"]["stack"], 137)
            self.assertEqual(sum(entry["kind"] == "Rebuy" for row in recovered["ledger"]
                                 for entry in row["entries"]), 1)
            closed = command(host_jar, "end")
            self.assertEqual(closed["status"], "ended")
            self.assertEqual(sum(row["net"] for row in closed["ledger"]), 0)
            http(base + "state?invite=" + invite, status=404)
            http(base + "state?table=" + table_id, jar=guest_jar)
            replacement = http(base + "host", {"name": "Host", "key": server.HOST_KEY}, host_jar)["table"]
            self.assertNotEqual(replacement["id"], table_id)

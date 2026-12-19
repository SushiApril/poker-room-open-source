"""A complete five-position hand through the HTTP API and SQLite store."""

import json
import tempfile
import unittest
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import server
from test_server_regressions import MemoryConnection


class MultiplayerHandTest(unittest.TestCase):
    def test_live_straddle_short_stack_side_pot_and_exact_cashouts(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.multiple(
            server,
            DB_PATH=str(Path(directory) / "poker.sqlite3"),
            PREFIX="/poker",
            HOST_KEY="local-test-host-key",
            PUBLIC_ORIGIN="https://example.test",
        ))
        # The HTTP handlers use wall time for deadlines. Freeze it so that the
        # transcript is independent of the machine executing the test.
        self.enterContext(patch("server.time.time", return_value=1000))
        server.initialize()
        cookies = {seat: {} for seat in range(1, 6)}

        def request(seat, route, data=None):
            jar = cookies[seat]
            body = b"" if data is None else json.dumps(data).encode()
            method = "GET" if data is None else "POST"
            headers = [f"{method} /poker/api/{route} HTTP/1.1", "Host: example.test"]
            if data is not None:
                headers += ["Content-Type: application/json", f"Content-Length: {len(body)}"]
            if jar:
                headers.append("Cookie: " + "; ".join(f"{name}={value}" for name, value in jar.items()))
            connection = MemoryConnection(("\r\n".join(headers) + "\r\n\r\n").encode() + body)
            server.Handler(connection, ("127.0.0.1", 1), None)
            response, payload = bytes(connection.response).split(b"\r\n\r\n", 1)
            self.assertEqual(int(response.split()[1]), 200, payload.decode())
            for header in response.decode().split("\r\n"):
                if header.startswith("Set-Cookie: "):
                    saved = SimpleCookie(header.removeprefix("Set-Cookie: "))
                    jar.update({key: morsel.value for key, morsel in saved.items()})
            return json.loads(payload)["table"]

        session = request(1, "host", {"name": "Dealer", "key": server.HOST_KEY})
        table_id, invite = session["id"], session["invite"]

        def command_data(operation, **fields):
            return {"table": table_id, "id": str(uuid4()), "type": operation, **fields}

        def command(viewer, operation, **fields):
            return request(viewer, "command", command_data(operation, **fields))

        def state(seat):
            return request(seat, "state?" + urlencode({"table": table_id}))

        buy_ins = {1: 2000, 2: 2000, 3: 2000, 4: 150, 5: 300}
        command(1, "seat", seat=1, amount=buy_ins[1])
        for seat in (2, 3, 4, 5):
            request(seat, "state?" + urlencode({"invite": invite}))
            request(seat, "join", {
                "name": f"Seat {seat}", "invite": invite, "seat": seat, "amount": buy_ins[seat],
            })
            pending = state(1)["requests"]
            self.assertEqual([(r["seat"], r["amount"]) for r in pending], [(seat, buy_ins[seat])])
            command(1, "review", request=pending[0]["id"], approve=True)

        waiting = command(1, "start")
        self.assertIsNone(waiting["hand"])
        self.assertEqual((waiting["offer"]["eligible"], waiting["offer"]["pot"]), (4, 30))
        self.assertEqual(waiting["offer"]["amount"], 40)

        # Clockwise hole-card order is 2, 3, 4, 5, 1. Seats 4 and 5 beat
        # the dealer with jacks and aces respectively on the scripted board.
        draws = "5s 6h Js As Ks Qh 3d Jd Ad Kd Tc 2c 7d Jh 8h 9s Qc 4c".split()
        board = ["2c", "7d", "Jh", "9s", "4c"]

        def shuffle(deck):
            deck[:] = [card for card in deck if card not in draws] + draws[::-1]

        with patch("holdem.RNG.shuffle", side_effect=shuffle):
            dealt = command(4, "straddle", accept=True, number=1, offer=waiting["offer"]["id"])
        self.assertEqual((dealt["hand"]["pot"], dealt["hand"]["actor"]), (70, 5))

        own_cards = {1: ["Ks", "Kd"], 2: ["5s", "Qh"], 3: ["6h", "3d"],
                     4: ["Js", "Jd"], 5: ["As", "Ad"]}
        for seat, cards in own_cards.items():
            with self.subTest(viewer=seat):
                view = state(seat)
                self.assertEqual(view["players"][str(seat)]["cards"], cards)
                self.assertTrue(all(p["cards"] == ["?", "?"]
                                    for other, p in view["players"].items() if other != str(seat)))
                self.assertEqual(view["hand"]["legal"] is not None, seat == 5)

        all_in = command_data("act", number=1, turn=dealt["hand"]["turn"], action="raise", amount=300)
        after_raise = request(5, "command", all_in)
        self.assertEqual(request(5, "command", all_in), after_raise)
        self.assertEqual(after_raise["hand"]["actor"], 1)
        self.assertEqual(after_raise["hand"]["pot"], 370)

        server.initialize()
        self.assertEqual(state(5), after_raise)
        self.assertTrue(command(1, "pause")["pause"])

        for seat, action in [(1, "call"), (2, "fold"), (3, "fold"), (4, "call")]:
            hand = state(seat)["hand"]
            self.assertEqual(hand["actor"], seat)
            current = command(seat, "act", number=1, turn=hand["turn"], action=action)

        self.assertIsNone(current["hand"])
        self.assertEqual(current["status"], "paused")
        result = current["history"][0]
        self.assertEqual(result["board"], board)
        self.assertEqual(result["payouts"], {"4": 480, "5": 300})
        self.assertEqual(result["shown"], {str(seat): own_cards[seat] for seat in (1, 4, 5)})
        self.assertEqual({seat: p["cards"] for seat, p in current["players"].items() if p["cards"]},
                         result["shown"])
        self.assertEqual(
            {int(seat): player["stack"] for seat, player in current["players"].items()},
            {1: 1700, 2: 1990, 3: 1980, 4: 480, 5: 300},
        )

        archive = command(1, "end")
        self.assertEqual(archive["status"], "ended")
        ledger = {player["name"]: player for player in archive["ledger"]}
        self.assertEqual(
            {name: row["net"] for name, row in ledger.items()},
            {"Dealer": -300, "Seat 2": -10, "Seat 3": -20, "Seat 4": 330, "Seat 5": 0},
        )
        self.assertEqual(sum(player["out"] for player in ledger.values()), sum(buy_ins.values()))
        for seat in buy_ins:
            self.assertEqual(state(seat)["history"][0], result)
            self.assertEqual(state(seat)["ledger"], archive["ledger"])

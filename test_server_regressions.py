import io
import json
import tempfile
import threading
import time
import unittest
from http.cookies import SimpleCookie
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import server
from table import apply_command, new_player, new_table


class MemoryConnection:
    def __init__(self, request):
        self.reader = io.BytesIO(request)
        self.response = bytearray()

    def settimeout(self, _seconds):
        pass

    def makefile(self, _mode, _size):
        return self.reader

    def sendall(self, data):
        self.response.extend(data)


class ServerRegressionsTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.multiple(
            server, DB_PATH=str(Path(directory) / "poker.sqlite3"), PREFIX="/poker",
            HOST_KEY="test-host-key-local-only", PUBLIC_ORIGIN="https://example.test",
        ))
        server.initialize()
        self.host_cookie = {}
        self.table = self.http("host", {"key": server.HOST_KEY, "name": "Host"}, self.host_cookie)["table"]

    def http(self, path, data=None, jar=None, status=200):
        method = "GET" if data is None else "POST"
        headers = [f"{method} /poker/api/{path} HTTP/1.1", "Host: example.test", "Origin: https://example.test"]
        payload = b""
        if data is not None:
            payload = json.dumps(data).encode()
            headers += ["Content-Type: application/json", f"Content-Length: {len(payload)}"]
        if jar:
            headers.append("Cookie: " + "; ".join(f"{key}={value}" for key, value in jar.items()))
        connection = MemoryConnection(("\r\n".join(headers) + "\r\n\r\n").encode() + payload)
        server.Handler(connection, ("127.0.0.1", 1), None)
        response_headers, response_body = bytes(connection.response).split(b"\r\n\r\n", 1)
        actual_status = int(response_headers.split()[1])
        if isinstance(status, tuple):
            self.assertIn(actual_status, status, response_body)
        else:
            self.assertEqual(actual_status, status, response_body)
        if jar is not None:
            for header in response_headers.decode().split("\r\n"):
                if header.startswith("Set-Cookie: "):
                    cookies = SimpleCookie(header.removeprefix("Set-Cookie: "))
                    jar.update({key: cookie.value for key, cookie in cookies.items()})
        return json.loads(response_body)

    def state(self, jar=None, status=200, **args):
        return self.http("state?" + urlencode(args), jar=jar, status=status)

    def command(self, command, jar=None, status=200, **fields):
        body = {"id": str(uuid4()), "table": self.table["id"], "type": command, **fields}
        return self.http("command", body, self.host_cookie if jar is None else jar, status)

    def test_retrying_join_after_lost_response_uses_existing_player(self):
        guest_cookie = {}
        invite = self.table["invite"]
        public = self.state(guest_cookie, invite=invite)
        self.assertTrue(guest_cookie)
        self.assertIsNone(public["table"]["self"])
        join = {"invite": invite, "name": "Friend", "seat": 2, "amount": 2000}
        # Discard the first join response. Only the pre-join cookie is retained.
        self.http("join", join, guest_cookie.copy())
        retried = self.http("join", join, guest_cookie)
        self.assertIs(retried["table"]["request"], False)
        host = self.state(self.host_cookie, table=self.table["id"])["table"]
        self.assertEqual(len(host["requests"]), 1)

    def test_concurrent_approvals_for_one_seat_create_only_one_buy_in(self):
        invite, table_id = self.table["invite"], self.table["id"]
        candidates = {"First": 1100, "Second": 2200}
        for name, amount in candidates.items():
            jar = {}
            self.state(jar, invite=invite)
            self.http("join", {"invite": invite, "name": name, "seat": 2, "amount": amount}, jar)
        requests = self.state(self.host_cookie, table=table_id)["table"]["requests"]
        self.assertEqual(len(requests), 2)

        barrier = threading.Barrier(2, timeout=5)

        def approve(request):
            barrier.wait()
            return self.command("review", self.host_cookie.copy(), status=(200, 400),
                                request=request["id"], approve=True)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(approve, requests))
        winners = [response["table"]["players"]["2"] for response in responses if "table" in response]
        self.assertEqual(len(winners), 1)
        self.assertEqual([response["error"] for response in responses if "error" in response],
                         ["That seat is already taken or reserved."])

        accepted = winners[0]["name"]
        final = self.state(self.host_cookie, table=table_id)["table"]
        self.assertEqual(final["players"]["2"]["stack"], candidates[accepted])
        self.assertEqual([(entry["name"], entry["in"]) for entry in final["ledger"]],
                         [(accepted, candidates[accepted])])

    def test_unchanged_revision_is_authorized_and_viewer_specific(self):
        invite, table_id = self.table["invite"], self.table["id"]
        host = self.state(self.host_cookie, table=table_id)
        revision = host["revision"]
        with patch("server.snapshot", side_effect=AssertionError("Unchanged state was rebuilt")):
            unchanged = self.state(self.host_cookie, table=table_id, revision=revision)
        self.assertEqual(set(unchanged), {"unchanged", "now", "revision"})
        self.assertTrue(unchanged["unchanged"])
        self.state(table=table_id, revision=revision, status=403)

        guest_cookie = {}
        public = self.state(guest_cookie, invite=invite, revision=revision)
        self.assertIsNone(public["table"]["self"])
        self.assertNotIn("invite", public["table"])
        self.assertNotEqual(public["revision"], revision)
        update = self.command("seat", seat=1, amount=2000)
        changed = self.state(self.host_cookie, table=table_id, revision=revision)
        self.assertEqual(changed["revision"], update["revision"])
        self.assertEqual(changed["table"]["self"]["seat"], 1)

    def test_invalid_late_action_keeps_committed_automatic_timeout(self):
        self.command("seat", seat=1, amount=2000)
        guest_cookie = {}
        self.state(guest_cookie, invite=self.table["invite"])
        self.http("join", {"invite": self.table["invite"], "name": "Friend", "seat": 2, "amount": 2000},
                  guest_cookie)
        requests = self.state(self.host_cookie, table=self.table["id"])["table"]["requests"]
        self.command("review", request=requests[0]["id"], approve=True)
        active = self.command("start")["table"]["hand"]
        with patch("server.time.time", return_value=active["deadline"] + 1):
            error = self.command("act", status=400, action="call", number=active["number"], turn=active["turn"])
        self.assertIn("turn has already passed", error["error"])
        current = self.state(self.host_cookie, table=self.table["id"])["table"]
        self.assertIsNone(current["hand"])
        self.assertIn([1, "fold", 0], current["history"][0]["actions"])

    def test_clock_waits_idle_then_wakes_on_committed_deadline(self):
        waits = Queue()

        class RecordingEvent(threading.Event):
            def wait(self, timeout=None):
                waits.put(timeout)
                return super().wait(timeout)

        event = RecordingEvent()
        clock = SimpleNamespace(done=threading.Event())
        self.command("end")
        table = new_table("Host", 0)
        host = table["host"]
        table["players"]["guest"] = new_player("Friend")
        for pid, position in [(host, 1), ("guest", 2)]:
            table["players"][pid].update(seat=position, stack=2000)
        apply_command(table, host, {"type": "start"}, time.time() - table["settings"]["turn_seconds"] - 5)

        with patch("server.CLOCK_CHANGED", event):
            worker = threading.Thread(target=server.live_clock, args=(clock,), daemon=True)
            worker.start()
            try:
                self.assertIsNone(waits.get(timeout=2))
                with server.transaction(write=True) as db:
                    server.save(db, table)
                self.assertGreater(waits.get(timeout=2), 0)
                with server.transaction() as db:
                    recovered = server.lookup(db, table_id=table["id"])
                self.assertIsNone(recovered["hand"])
                self.assertEqual(recovered["history"][0]["payouts"], {"2": 20})
            finally:
                clock.done.set()
                event.set()
                worker.join(timeout=2)
            self.assertFalse(worker.is_alive())

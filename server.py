"""HTTP entry point and durable session storage for the poker table."""
import argparse
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from table import apply_command, new_id, new_player, new_table, nickname, snapshot, tick

STATIC = Path(__file__).parent / "static"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    **{f"/sounds/{cue}.wav": (f"sounds/{cue}.wav", "audio/wav")
       for cue in ("deal", "chip", "check", "fold", "turn", "payout")},
}
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{32}")
COMMAND_ID = re.compile(r"[A-Za-z0-9-]{12,64}")
PREFIX = ""
PUBLIC_ORIGIN = ""
HOST_KEY = ""
DB_PATH = ""
CLOCK_CHANGED = threading.Event()


class RequestError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@contextmanager
def transaction(write=False):
    db = sqlite3.connect(DB_PATH, timeout=5)
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
        if write and db.total_changes:
            CLOCK_CHANGED.set()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def initialize():
    with transaction() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(
            "CREATE TABLE IF NOT EXISTS sessions "
            "(id TEXT PRIMARY KEY, invite TEXT UNIQUE, active INTEGER NOT NULL, state TEXT NOT NULL)"
        )
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_live_table ON sessions(active) WHERE active = 1")


def save(db, table):
    table["revision"] = new_id()
    db.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET active = excluded.active, state = excluded.state",
        (table["id"], table["invite"], int(table["status"] != "ended"), json.dumps(table)),
    )


def lookup(db, table_id=None, invite=None):
    if table_id:
        row = db.execute("SELECT state FROM sessions WHERE id = ?", (table_id,)).fetchone()
    elif invite:
        row = db.execute("SELECT state FROM sessions WHERE invite = ? AND active = 1", (invite,)).fetchone()
    else:
        row = db.execute("SELECT state FROM sessions WHERE active = 1").fetchone()
    return json.loads(row[0]) if row else None


def identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def next_deadline(table):
    if not table or table["status"] != "running":
        return None
    event = table["hand"] or table["offer"]
    return event["deadline"] if event else table["due"]


def tick_if_due(table, now):
    deadline = next_deadline(table)
    if deadline is None or deadline > now:
        return False
    tick(table, now)
    return True


def live_clock(server):
    while True:
        CLOCK_CHANGED.clear()
        if server.done.is_set():
            return
        try:
            with transaction() as db:
                table = lookup(db)
            deadline = next_deadline(table)
            delay = deadline - time.time() if deadline is not None else None
            if delay is None or delay > 0:
                CLOCK_CHANGED.wait(delay)
                continue
            with transaction(write=True) as db:
                current = lookup(db, table_id=table["id"])
                if tick_if_due(current, time.time()):
                    save(db, current)
        except sqlite3.OperationalError as exc:
            print(f"Poker clock storage error: {exc}", flush=True)
            server.done.wait(0.25)


def table_response(table, pid, known_revision=None):
    # The viewer changes what can be shown even when the stored table did not change.
    viewer = pid if pid in table["players"] else ""
    identity = f"{table['id']}:{table.get('revision', '')}:{viewer}"
    revision = hashlib.sha256(identity.encode()).hexdigest()
    if known_revision == revision:
        return {"unchanged": True, "revision": revision, "now": time.time()}
    return {"table": snapshot(table, pid), "revision": revision, "now": time.time()}


class Handler(BaseHTTPRequestHandler):
    server_version = "PokerTable"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_):
        # Invitation credentials appear in query strings.
        pass

    def end_headers(self):
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        super().end_headers()

    def cookie_value(self, table_id):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        value = cookie.get("poker_" + table_id)
        return value.value if value and identifier(value.value) else None

    def reply(self, body, status=200, cookie=None, mime="application/json; charset=utf-8"):
        if mime.startswith("application/json"):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            table_id, token = cookie
            secure = "; Secure" if PUBLIC_ORIGIN.startswith("https://") else ""
            self.send_header("Set-Cookie", f"poker_{table_id}={token}; Path={PREFIX}/; "
                             f"HttpOnly; SameSite=Lax; Max-Age=2592000{secure}")
        self.end_headers()
        self.wfile.write(body)

    def invitation_data(self, data):
        invite = data.get("invite")
        if not identifier(invite):
            raise RequestError("This invite is invalid or the session has ended.", 404)
        return invite

    def do_GET(self):
        url = urlsplit(self.path)
        if PREFIX and url.path == PREFIX:
            self.send_response(308)
            self.send_header("Location", PREFIX + "/" + ("?" + url.query if url.query else ""))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        route = url.path.removeprefix(PREFIX) if url.path.startswith(PREFIX + "/") else None
        try:
            if route in ASSETS:
                filename, mime = ASSETS[route]
                self.reply((STATIC / filename).read_bytes(), mime=mime)
            elif route == "/api/state":
                args = {key: values[0] for key, values in parse_qs(url.query).items()}
                result, cookie = self.state(args)
                self.reply(result, cookie=cookie)
            else:
                raise RequestError("Page not found.", 404)
        except RequestError as exc:
            self.reply({"error": str(exc)}, exc.status)
        except sqlite3.OperationalError:
            self.reply({"error": "Table storage is temporarily unavailable."}, 503)

    def state(self, args):
        table_id = args.get("table")
        invite = args.get("invite")
        cookie = None
        with transaction() as db:
            if table_id:
                if not identifier(table_id):
                    raise RequestError("This session is invalid.", 404)
                pid = self.cookie_value(table_id)
                table = lookup(db, table_id=table_id)
                if not table or pid not in table["players"]:
                    raise RequestError("Open your invitation or sign in as host.", 403)
            elif invite:
                table = lookup(db, invite=self.invitation_data(args))
                if not table:
                    raise RequestError("This invite is invalid or the session has ended.", 404)
                pid = self.cookie_value(table["id"])
                if pid is None:
                    # Have the browser hold a stable ID before any seat request can commit.
                    pid = new_id()
                    cookie = (table["id"], pid)
            else:
                table = lookup(db)
                pid = self.cookie_value(table["id"]) if table else None
                if not table or pid not in table["players"]:
                    return {"table": None, "active": bool(table), "now": time.time()}, None
        return table_response(table, pid, args.get("revision")), cookie

    def read_request(self):
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if origin and origin not in ({PUBLIC_ORIGIN} if PUBLIC_ORIGIN else {f"http://{host}", f"https://{host}"}):
            raise RequestError("Request origin is invalid.", 403)
        if self.headers.get_content_type() != "application/json":
            raise RequestError("Send a JSON request.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 8192:
                raise RequestError("Request size is invalid.", 400)
            data = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            raise RequestError("Request JSON is invalid.") from None
        if not isinstance(data, dict):
            raise RequestError("Request JSON is invalid.")
        return data

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            data = self.read_request()
            if path == PREFIX + "/api/host":
                table, pid = self.host_table(data)
            elif path == PREFIX + "/api/join":
                table, pid = self.join_table(data)
            elif path == PREFIX + "/api/command":
                table, pid = self.table_command(data)
            else:
                raise RequestError("Page not found.", 404)
            self.reply(table_response(table, pid), cookie=(table["id"], pid))
        except ValueError as exc:
            self.reply({"error": str(exc)}, getattr(exc, "status", 400))
        except sqlite3.OperationalError:
            self.reply({"error": "Table storage is temporarily unavailable."}, 503)

    def host_table(self, data):
        key = data.get("key")
        if not isinstance(key, str) or not hmac.compare_digest(key.encode(), HOST_KEY.encode()):
            raise RequestError("The host key is incorrect.", 403)
        with transaction(write=True) as db:
            table = lookup(db)
            if not table:
                table = new_table(nickname(data.get("name")), time.time())
                save(db, table)
        return table, table["host"]

    def join_table(self, data):
        invite = self.invitation_data(data)
        with transaction(write=True) as db:
            table = lookup(db, invite=invite)
            if not table:
                raise RequestError("This invite is invalid or the session has ended.", 404)
            pid = self.cookie_value(table["id"])
            if pid in table["players"]:
                return table, pid
            pid = pid or new_id()
            table["players"][pid] = new_player(nickname(data.get("name")))
            apply_command(table, pid, {"type": "seat", "seat": data.get("seat"), "amount": data.get("amount")},
                          time.time())
            save(db, table)
        return table, pid

    def table_command(self, data):
        table_id, command_id = data.get("table"), data.get("id")
        if not identifier(table_id) or not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id):
            raise RequestError("Invalid table command.")
        pid = self.cookie_value(table_id)
        rejected = None
        with transaction(write=True) as db:
            table = lookup(db, table_id=table_id)
            if not table or pid not in table["players"]:
                raise RequestError("You do not have access to this table.", 403)
            dedupe_key = f"{pid}:{command_id}"
            if dedupe_key not in table["commands"]:
                now = time.time()
                if tick_if_due(table, now):
                    save(db, table)
                try:
                    apply_command(table, pid, data, now)
                except ValueError as exc:
                    rejected = exc
                else:
                    table["commands"][dedupe_key] = True
                    save(db, table)
        if rejected is not None:
            raise rejected
        return table, pid


def main():
    global PREFIX, PUBLIC_ORIGIN, HOST_KEY, DB_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "8766"))
    options = parser.parse_args()
    HOST_KEY = os.environ.get("POKER_HOST_KEY", "")
    if len(HOST_KEY) < 16:
        parser.error("Set POKER_HOST_KEY to a secret of at least 16 characters.")
    base = os.environ.get("BASE_PATH", "").strip("/")
    if base and not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", base):
        parser.error("BASE_PATH must be a URL path such as /poker.")
    PREFIX = "/" + base if base else ""
    PUBLIC_ORIGIN = os.environ.get("PUBLIC_ORIGIN", "").rstrip("/")
    root = Path(os.environ.get("DATA_DIR", Path(__file__).parent / "data"))
    root.mkdir(parents=True, exist_ok=True)
    DB_PATH = root / "poker.sqlite3"
    initialize()
    with ThreadingHTTPServer((options.host, options.port), Handler) as server:
        server.done = threading.Event()
        worker = threading.Thread(target=live_clock, args=(server,), daemon=True)
        worker.start()
        print(f"Poker server running at http://{options.host}:{options.port}{PREFIX}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.done.set()
            CLOCK_CHANGED.set()
            worker.join(timeout=2)


if __name__ == "__main__":
    main()

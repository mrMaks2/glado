"""Loopback HTTP proxy pool for the GlaDO WB simulator only.

Run python -m wb_simulator.proxy_pool. No system proxy, DNS, external targets,
credentials or network configuration are needed.
"""

import argparse
from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from selectors import DefaultSelector, EVENT_READ
import socket
from socketserver import TCPServer
import tempfile
import threading
import time
from urllib.parse import urlsplit

from .server import Handler, create_server


LOCAL = "127.0.0.1"
ADDRESSES = tuple(f"127.77.0.{i}" for i in range(1, 101))
SEARCH = "/wb/search.wb.ru/exactmatch/ru/common/v18/search"
STORE = "/wb/www.wildberries.ru/seller/"
ROUTES = {SEARCH, STORE + "9001", STORE + "9002", "/health/"}
PEER = "X-Glado-Fixture-Peer"
DEFAULT_PORT = 44980
DEFAULT_ORIGIN = 44981


class Fixture(Handler):
    """Report the peer as seen by the receiving TCP socket, never a user header."""

    timeout = 5

    def end_headers(self):
        self.send_header(PEER, self.client_address[0])
        super().end_headers()

    def do_GET(self):
        if self.path.split("?", 1)[0] not in ROUTES:
            return self.send_error(403)
        super().do_GET()

    def denied(self):
        self.send_error(405)

    do_POST = do_PATCH = do_PUT = do_DELETE = do_CONNECT = denied


class Rotation:
    def __init__(self):
        self.lock = threading.Lock()
        self.next_index = 0
        self.blocked = {}

    def fetch(self, fixed_ip, origin_port, target):
        route = target.split("?", 1)[0]
        group = STORE if route.startswith(STORE) else route
        with self.lock:
            status, until = self.blocked.get(group, (0, 0))
            if status in (401, 403):
                return status, {}, b"Fixture access denied"
            if until > time.monotonic():
                wait = max(1, int(until - time.monotonic() + 0.999))
                return 429, {"Retry-After": str(wait)}, b"Fixture cooldown"
            address = fixed_ip or ADDRESSES[self.next_index]
            conn = HTTPConnection(LOCAL, origin_port, timeout=5, source_address=(address, 0))
            try:
                conn.request("GET", target, headers={"Accept": "*/*", "Connection": "close"})
                response = conn.getresponse()
                body = response.read(2_000_001)
                if len(body) > 2_000_000 or response.getheader(PEER) != address:
                    raise HTTPException("Invalid fixture response")
                status = response.status
                headers = {key: response.getheader(key) for key in ("Content-Type", PEER, "Retry-After")
                           if response.getheader(key)}
            finally:
                conn.close()
            if status in (401, 403):
                self.blocked[group] = (status, 0)
            elif status == 429:
                wait = headers.get("Retry-After", "")
                self.blocked[group] = (status, time.monotonic() + (max(1, int(wait)) if wait.isdigit() else 60))
            elif status == 200 and not fixed_ip and route != "/health/":
                self.next_index = (self.next_index + 1) % len(ADDRESSES)
            return status, headers, body


class Front(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_):
        pass

    def do_GET(self):
        if any(self.headers.get(k) is not None for k in (
                "Authorization", "Proxy-Authorization", "Cookie", "Content-Length", "Transfer-Encoding")):
            return self.send_error(403)
        try:
            url = urlsplit(self.path)
        except ValueError:
            return self.send_error(400)
        origin = f"{LOCAL}:{self.server.origin_port}"
        local = f"{self.server.server_address[0]}:{self.server.server_port}"
        # Accept either regular HTTP proxy syntax targeting the fixture, or a
        # direct request from WB_SIMULATOR_URL. Never resolve a supplied host.
        absolute = bool(url.scheme or url.netloc)
        if (url.path not in ROUTES or url.fragment or len(url.query) > 2048
                or (absolute and (url.scheme != "http" or url.netloc != origin))
                or self.headers.get("Host") != (origin if absolute else local)):
            return self.send_error(403)
        target = url.path + ("?" + url.query if url.query else "")
        try:
            status, headers, body = self.server.rotation.fetch(
                self.server.fixed_ip, self.server.origin_port, target)
        except (OSError, HTTPException, UnicodeError):
            return self.send_error(502)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def denied(self):
        self.send_error(405)

    do_CONNECT = do_POST = do_PUT = do_PATCH = do_DELETE = denied


class Listener(ThreadingHTTPServer):
    allow_reuse_address = False
    request_queue_size = 128

    def server_bind(self):
        # HTTPServer normally queries the machine's DNS name here.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


@contextmanager
def pool(port, origin_port):
    with ExitStack() as stack:
        tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="glado-proxy-"))
        origin = stack.enter_context(create_server(
            LOCAL, origin_port, state_path=Path(tmp) / "fixture.sqlite3", control_key=secrets.token_urlsafe(24)))
        origin.RequestHandlerClass = Fixture
        selector = stack.enter_context(DefaultSelector())
        selector.register(origin, EVENT_READ, origin)
        rotation = Rotation()
        for address in (LOCAL, *ADDRESSES):
            listener = stack.enter_context(Listener((address, port), Front))
            port = listener.server_port
            listener.origin_port = origin.server_port
            listener.rotation = rotation
            listener.fixed_ip = None if address == LOCAL else address
            selector.register(listener, EVENT_READ, listener)
        stop = threading.Event()

        def dispatch():
            while not stop.is_set():
                for key, _ in selector.select(0.25):
                    key.data.handle_request()

        thread = threading.Thread(target=dispatch, daemon=True)
        thread.start()
        try:
            yield port, origin
        finally:
            stop.set()
            thread.join(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--origin-port", type=int, default=DEFAULT_ORIGIN)
    parser.add_argument("--output", type=Path, default=Path(".wb-sim/local-pool"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with pool(args.port, args.origin_port) as (port, origin):
        summary = {"scope": "loopback-only", "count": len(ADDRESSES), "external_ips": 0,
                   "WB_SIMULATOR_URL": f"http://{LOCAL}:{port}", "fixture": f"http://{LOCAL}:{origin.server_port}"}
        (args.output / "pool.txt").write_text(
            "".join(f"http://{address}:{port}\n" for address in ADDRESSES), encoding="utf-8")
        (args.output / "pool.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary), flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

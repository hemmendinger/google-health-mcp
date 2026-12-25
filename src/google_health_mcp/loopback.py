"""Waits on this machine until the browser brings Google's answer to a sign-in.

google-auth-oauthlib has a function for this (`run_local_server`), but it takes the first connection for the
answer, while browsers open connections ahead of time and ask for an icon. On Windows its one long wait also
cannot be ended with Ctrl+C.
"""

from __future__ import annotations

import socket
import sys
import time
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

HOST = "127.0.0.1"

_ANSWERED = "Google has answered. Go back to the terminal to see whether it worked."
_NOT_THE_ANSWER = (
    "This does not belong to the sign-in that is waiting. Use the address that the terminal shows."
)


class _Handler(BaseHTTPRequestHandler):
    server: Listener
    timeout = 2.0
    """How long a connection may stay silent. Browsers open some that they do not use."""

    def do_GET(self) -> None:
        query = urlsplit(self.path).query
        values = parse_qs(query)
        is_answer = values.get("state") == [self.server.state] and ("code" in values or "error" in values)
        if is_answer:
            self.server.answer = query
        body = (_ANSWERED if is_answer else _NOT_THE_ANSWER).encode()
        self.send_response(200 if is_answer else 404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """The default prints the request, and the request holds the code that Google sent."""


class Listener(TCPServer):
    """Listens on a port of this machine. Used in a `with` statement, which closes the port.

    Raises `OSError` when the port cannot be used.
    """

    timeout = 0.5
    """The length of one wait. Windows notices Ctrl+C only between two of them."""
    # On Linux this makes the port usable again right after the last sign-in. On Windows it would let another
    # program listen on the same port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, port: int) -> None:
        self.state = ""
        self.answer: str | None = None
        super().__init__((HOST, port), _Handler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def wait(self, state: str, seconds: float) -> str | None:
        """The arguments of the address that the browser ends on, or None when the time is up.

        `state` is the random value in the address of the consent page. Google sends it back, so an answer
        without it belongs to another sign-in.
        """
        self.state = state
        end = time.monotonic() + seconds
        while self.answer is None and time.monotonic() < end:
            self.handle_request()
        return self.answer

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A connection that breaks off is not the answer. The default prints a traceback."""

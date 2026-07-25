"""The CLI's short-lived loopback HTTP listener for the admin-login redirect.

Owner-flagged security gate (BINDING): this listener binds ONLY to
``127.0.0.1`` -- never ``0.0.0.0`` or any other interface -- and always on a
randomly assigned OS port (bind port ``0``), never a fixed port. The host is
a module-level constant, not a caller-configurable parameter, so nothing
downstream can ever widen the bind address.
"""
from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit, parse_qs

# Hard-coded, never configurable: the loopback listener must never bind any
# interface other than the IPv4 loopback address.
LOOPBACK_HOST = "127.0.0.1"


@dataclass
class CallbackResult:
    code: str | None = None
    error: str | None = None


class _CallbackHandler(BaseHTTPRequestHandler):
    result: CallbackResult
    callback_path: str

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
        # Silence the default stderr access log -- it would otherwise echo
        # the full request line, including the exchange `code` query
        # parameter, to the terminal/log stream.
        return

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == self.callback_path and "code" in query:
            self.result.code = query["code"][0]
            body = b"Login received. You may close this tab."
        else:
            self.result.error = "unexpected callback request"
            body = b"Login failed."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LoopbackServer(HTTPServer):
    """A ``HTTPServer`` bound exclusively to ``127.0.0.1`` on a random port."""

    def __init__(self, callback_path: str) -> None:
        self.result = CallbackResult()
        handler = type(
            "_BoundCallbackHandler",
            (_CallbackHandler,),
            {"result": self.result, "callback_path": "/" + callback_path.strip("/")},
        )
        # Port 0 => the OS assigns a free ephemeral port; never a fixed one.
        super().__init__((LOOPBACK_HOST, 0), handler)

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def redirect_uri(self) -> str:
        return f"http://{LOOPBACK_HOST}:{self.port}{self.RequestHandlerClass.callback_path}"

    def wait_for_callback(self) -> CallbackResult:
        """Block for exactly one request, then return the parsed result."""
        self.handle_request()
        return self.result


def start_loopback_listener(callback_path: str) -> LoopbackServer:
    """Start (bind + listen, not yet serving) the one-shot callback listener.

    Always binds ``127.0.0.1`` with a randomly assigned port -- see the
    module docstring.
    """
    return LoopbackServer(callback_path)

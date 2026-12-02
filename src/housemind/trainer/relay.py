"""The metrics of the home server, for Prometheus on this PC (HOUSE-142).

Prometheus runs beside the trainer (deploy/trainer.compose.yaml, profile ``monitoring``) and asks this relay, on
the internal network of compose only; the relay asks the home server with the token of the pairing, so neither
the token nor the address of the server has to be given to Prometheus. With the PC off nothing is read: the
history has gaps, the counters still say how much happened meanwhile, and every decision stays on the server.
"""

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError

from housemind.common.settings import SERVICES

log = logging.getLogger(__name__)


def handler_for(server):
    class Handler(BaseHTTPRequestHandler):
        server_version = "HouseMind"
        sys_version = ""

        def log_message(self, fmt, *args):
            log.debug("relay %s", self.path)

        def send(self, status, data, kind="text/plain; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            service = self.path.removeprefix("/metrics/")
            if not self.path.startswith("/metrics/") or service not in SERVICES:
                return self.send(404, b"not found\n")
            try:
                data, kind = server.metrics(service)
            except (URLError, OSError) as e:  # the server or that service is off: Prometheus marks it down
                return self.send(502, f"{service}: {e}\n".encode())
            return self.send(200, data, kind)

    return Handler


def serve(port, server, host="0.0.0.0"):  # noqa: S104 - the internal network of compose, never published
    """Start the relay in a background thread; return the HTTP server (port 0 picks a free one, for tests)."""
    relay = ThreadingHTTPServer((host, port), handler_for(server))
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    log.info("metrics of the home server relayed on port %d", relay.server_port)
    return relay

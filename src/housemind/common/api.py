"""Small JSON API a service offers to the web service, on the internal network only (D-47).

The data a service needs to work travel in the events; this API is only for the pages: the web service asks
the other services what to show and sends what the user changed. Every request carries a key shared by the
services (``api`` in the secrets folder), so nothing else on the network can call it. Bodies are limited in
size; a CSV upload has its own, larger limit.

    api = Api(key)
    api.route("GET", "/entities", lambda request: {"entities": [...]})
    server = api.serve(port)
"""

import hmac
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)
KEY_HEADER = "X-HouseMind-Key"
MAX_BODY = 1024 * 1024
MAX_UPLOAD = 100 * 1024 * 1024  # same limit as a CSV file (D-52)


class ApiError(Exception):
    """An answer other than 200, with a message the page can show."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass
class ApiRequest:
    path: str
    params: dict
    query: dict
    body: object = None
    raw: bytes = b""
    headers: dict = field(default_factory=dict)  # names in lower case
    peer: str = ""
    user: dict | None = None

    def arg(self, name, default=None):
        return self.query.get(name, [default])[0]


@dataclass
class Raw:
    """An answer that is not JSON, such as a CSV export."""

    data: bytes
    content_type: str
    filename: str | None = None
    headers: dict | None = None
    status: int = 200  # 302 with a Location header sends the browser to another page (HOUSE-149)


def pattern(path):
    """/imports/{id} -> a regular expression with a named group per parameter."""
    return re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path) + "$")


class Api:
    def __init__(self, key, uploads=()):
        self.key = key
        self.routes = []
        self.uploads = set(uploads)  # paths that accept a raw body up to MAX_UPLOAD

    def route(self, method, path, handler):
        self.routes.append((method, pattern(path), handler))

    def authorize(self, request):
        """Refuse a request (raise ApiError) whose caller is not allowed; the pages have their own rule."""
        if not self.key or not hmac.compare_digest(request.headers.get(KEY_HEADER.lower(), ""), self.key):
            raise ApiError(401, "unknown caller")

    def find(self, method, path):
        for m, regex, handler in self.routes:
            found = regex.match(path)
            if found and m == method:
                return handler, found.groupdict()
        return None, None

    def handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "HouseMind"
            sys_version = ""

            def log_message(self, fmt, *args):
                log.debug("api %s %s", self.command, urlparse(self.path).path)

            def reply(self, status, body):
                if isinstance(body, Raw):
                    data, content_type = body.data, body.content_type
                else:
                    data, content_type = json.dumps(body, default=str).encode(), "application/json"
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                if isinstance(body, Raw):  # pages and exports: asked again each time, never an old copy after an update
                    self.send_header("Cache-Control", "no-cache")
                for name, value in ((body.headers or {}) if isinstance(body, Raw) else {}).items():
                    self.send_header(name, value)
                if isinstance(body, Raw) and body.filename:
                    self.send_header("Content-Disposition", f'attachment; filename="{body.filename}"')
                self.end_headers()
                self.wfile.write(data)

            def serve(self):
                url = urlparse(self.path)
                headers = {k.lower(): v for k, v in self.headers.items()}
                request = ApiRequest(url.path, {}, parse_qs(url.query, keep_blank_values=True), headers=headers)
                request.peer = self.client_address[0]
                try:
                    api.authorize(request)
                except ApiError as e:
                    return self.reply(e.status, {"error": str(e)})
                except Exception:  # who is asking could not be checked: refused
                    log.exception("api %s %s: caller not checked", self.command, url.path)
                    return self.reply(503, {"error": "caller not checked"})
                handler, request.params = api.find(self.command, url.path)
                if handler is None:
                    return self.reply(404, {"error": "not found"})
                length = int(self.headers.get("Content-Length") or 0)
                limit = MAX_UPLOAD if url.path in api.uploads else MAX_BODY
                if length > limit:
                    return self.reply(413, {"error": f"body larger than {limit // 2**20} MB"})
                request.raw = self.rfile.read(length) if length else b""
                if request.raw and url.path not in api.uploads:
                    try:
                        request.body = json.loads(request.raw)
                    except json.JSONDecodeError:
                        return self.reply(400, {"error": "body is not JSON"})
                try:
                    result = handler(request)
                    return self.reply(result.status if isinstance(result, Raw) else 200, result)
                except ApiError as e:
                    return self.reply(e.status, {"error": str(e)})
                except (ValueError, KeyError, TypeError) as e:
                    return self.reply(400, {"error": str(e)})
                except Exception as e:  # the page shows the error; the service keeps going
                    log.exception("api %s %s failed", self.command, url.path)
                    return self.reply(500, {"error": str(e)})

            do_GET = do_POST = do_PUT = do_DELETE = serve  # noqa: N815 - names required by BaseHTTPRequestHandler

        return Handler

    def serve(self, port, host="0.0.0.0"):  # noqa: S104 - internal network of the add-on
        """Start in a background thread; return the server (port 0 picks a free one, for tests)."""
        server = ThreadingHTTPServer((host, port), self.handler())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


class Client:
    """Calls the API of another service."""

    def __init__(self, base_url, key, opener=urlopen, timeout_s=60):
        self.base_url = base_url.rstrip("/") if base_url else None
        self.key = key
        self.opener = opener
        self.timeout_s = timeout_s

    def call(self, method, path, body=None, raw=None, content_type="application/json"):
        if not self.base_url:
            raise ApiError(503, "service not configured")
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request = Request(  # noqa: S310 - internal address from the settings, http only
            self.base_url + path,
            data=data,
            headers={KEY_HEADER: self.key or "", "Content-Type": content_type},
            method=method,
        )
        if not request.full_url.startswith(("http://", "https://")):
            raise ValueError("service address must be http or https")
        try:
            with self.opener(request, timeout=self.timeout_s) as response:
                payload = response.read()
                if response.headers.get("Content-Type", "").startswith("application/json"):
                    return json.loads(payload or b"null")
                return Raw(payload, response.headers.get("Content-Type", ""))
        except OSError as e:
            status = getattr(e, "code", 503)
            # a refused connection: the service starts once the setup is saved, or it is restarting
            message = str(e) if hasattr(e, "code") else "the service is not running yet: try again in a minute"
            if hasattr(e, "read"):
                try:
                    message = json.loads(e.read()).get("error", message)
                except (ValueError, AttributeError):
                    pass
            raise ApiError(status, message) from None

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body)

    def put(self, path, body=None):
        return self.call("PUT", path, body)

    def delete(self, path):
        return self.call("DELETE", path)

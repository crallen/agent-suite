"""Entry point: load config, wire the stores, and serve."""

import json
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from config import load_config
from links import LinkStore
from sessions import InMemorySessionStore

COOKIE_NAME = "shortlink_session"


def make_handler(links: LinkStore, sessions: InMemorySessionStore):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            target = links.follow(self.path.lstrip("/"))
            if target is None:
                self.send_error(404)
                return
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()

        def do_POST(self):
            if self.path != "/links":
                self.send_error(404)
                return
            user_id = self._signed_in_user()
            if user_id is None:
                self.send_error(401)
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            link = links.create(body["target"], user_id)
            self._send_json(201, {"slug": link.slug, "target": link.target})

        def do_DELETE(self):
            user_id = self._signed_in_user()
            if user_id is None:
                self.send_error(401)
                return
            slug = self.path.removeprefix("/links/")
            self.send_response(204 if links.delete(slug, user_id) else 404)
            self.end_headers()

        def _signed_in_user(self) -> int | None:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE_NAME)
            return sessions.user_for(cookie.value) if cookie else None

        def _send_json(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main():
    config = load_config()
    links = LinkStore.from_url(config.database_url)
    sessions = InMemorySessionStore(config.session_secret, config.session_ttl_seconds)
    server = ThreadingHTTPServer(("0.0.0.0", config.port), make_handler(links, sessions))
    server.serve_forever()


if __name__ == "__main__":
    main()

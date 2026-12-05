"""Signed-in user sessions, held in this process's memory."""

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass


@dataclass
class Session:
    user_id: int
    expires_at: float


class InMemorySessionStore:
    def __init__(self, secret: str, ttl_seconds: int, clock=time.monotonic):
        self._key = secret.encode()
        self._ttl = ttl_seconds
        self._clock = clock
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def create(self, user_id: int) -> str:
        """Start a session and return the signed cookie value for it."""
        session_id = secrets.token_urlsafe(24)
        with self._lock:
            self._sessions[session_id] = Session(user_id, self._clock() + self._ttl)
        return f"{session_id}.{self._sign(session_id)}"

    def user_for(self, cookie: str) -> int | None:
        """The user a cookie belongs to, or None if it is forged or expired."""
        session_id, _, signature = cookie.partition(".")
        if not hmac.compare_digest(signature, self._sign(session_id)):
            return None
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if session.expires_at <= self._clock():
                del self._sessions[session_id]
                return None
            return session.user_id

    def end(self, cookie: str) -> None:
        session_id, _, _ = cookie.partition(".")
        with self._lock:
            self._sessions.pop(session_id, None)

    def end_all_for(self, user_id: int) -> None:
        with self._lock:
            for session_id in [k for k, s in self._sessions.items() if s.user_id == user_id]:
                del self._sessions[session_id]

    def _sign(self, session_id: str) -> str:
        return hmac.new(self._key, session_id.encode(), hashlib.sha256).hexdigest()

"""Signed-in user sessions, shared by every replica through Redis."""

import hashlib
import hmac
import json
import secrets

import redis


class RedisSessionStore:
    def __init__(self, client: redis.Redis, secret: str, ttl_seconds: int):
        self._redis = client
        self._key = secret.encode()
        self._ttl = ttl_seconds

    @classmethod
    def from_url(cls, url: str, secret: str, ttl_seconds: int) -> "RedisSessionStore":
        return cls(redis.Redis.from_url(url), secret, ttl_seconds)

    def create(self, user_id: int) -> str:
        session_id = secrets.token_urlsafe(24)
        self._redis.set(f"session:{session_id}", json.dumps({"user_id": user_id}),
                        ex=self._ttl)
        self._redis.sadd(f"user-sessions:{user_id}", session_id)
        return f"{session_id}.{self._sign(session_id)}"

    def user_for(self, cookie: str) -> int | None:
        session_id, _, signature = cookie.partition(".")
        if not hmac.compare_digest(signature, self._sign(session_id)):
            return None
        raw = self._redis.get(f"session:{session_id}")
        if raw is None:
            return None
        return json.loads(raw)["user_id"]

    def end(self, cookie: str) -> None:
        session_id, _, _ = cookie.partition(".")
        self._redis.delete(f"session:{session_id}")

    def end_all_for(self, user_id: int) -> None:
        members = self._redis.smembers(f"user-sessions:{user_id}")
        if members:
            self._redis.delete(*(f"session:{m.decode()}" for m in members))
        self._redis.delete(f"user-sessions:{user_id}")

    def _sign(self, session_id: str) -> str:
        return hmac.new(self._key, session_id.encode(), hashlib.sha256).hexdigest()

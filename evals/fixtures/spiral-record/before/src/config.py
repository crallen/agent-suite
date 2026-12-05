"""Service configuration, read once at startup."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from env import integer, required


@dataclass(frozen=True)
class Config:
    port: int
    session_ttl_seconds: int
    session_secret: str
    database_url: str


def load_config(environ: Mapping[str, str] = os.environ) -> Config:
    return Config(
        port=integer("PORT", environ.get("PORT", "8080")),
        session_ttl_seconds=integer(
            "SESSION_TTL_SECONDS", environ.get("SESSION_TTL_SECONDS", "3600")
        ),
        session_secret=required("SESSION_SECRET", environ.get("SESSION_SECRET", "")),
        database_url=required("DATABASE_URL", environ.get("DATABASE_URL", "")),
    )

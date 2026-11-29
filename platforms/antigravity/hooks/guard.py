#!/usr/bin/env python3
"""Antigravity PreToolUse guards for secret files and Markdown file trees.

Reads the Antigravity hook JSON payload on stdin and writes nothing on stdout
to let normal permission evaluation continue unchanged, or prints
`{"decision": "deny", "reason": "..."}` when a guard trips. Returning `{}`
without a `decision` key is rejected by Antigravity as a denial.

    python3 ./hooks/guard.py secrets
    python3 ./hooks/guard.py file-trees
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from pathlib import Path

# Mirror platforms/claude/settings.json.example's Read(...) deny list.
# Exact basenames and glob patterns matched case-sensitively against the file
# name (matching Claude's glob behavior) while keeping .env.example allowed.
SECRET_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.local",
    ".env.*.local",
    ".env.dev",
    ".env.development",
    ".env.prod",
    ".env.production",
    ".env.test",
    ".env.staging",
    ".env.ci",
    ".env.backup",
    ".env.secret",
    ".envrc",
    ".npmrc",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.tfvars",
    "*.tfvars.json",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "credentials*.json",
    "service-account*.json",
    "secrets*.yaml",
    "secrets*.yml",
    "secrets*.json",
    "secret.yaml",
    "secret.yml",
    "secret.json",
    ".zsh_secrets",
)

FILE_TREE_RE = re.compile(r"[├└]──")
MARKDOWN_RE = re.compile(r"\.(md|mdx|markdown)$", re.IGNORECASE)

SECRET_REASON = (
    "Blocked by the secret-file guard: do not read or edit .env files, keys, "
    "credentials, or ~/.zsh_secrets. .env.example is allowed."
)

FILE_TREE_REASON = (
    "This Markdown edit contains a file tree. Remove it unless the reader must "
    "create that layout: readers and agents get the layout from ls, and a copy "
    "goes stale. Describe directory roles instead: what each owns, where new "
    "work goes."
)


def _matches_secret_path(raw_path: str) -> bool:
    if not raw_path:
        return False
    p = Path(os.path.expanduser(raw_path))
    if p.name == ".env.example":
        return False
    # Check any path segment named 'secrets' (covers **/secrets/** and direct
    # searches targeting a secrets directory).
    if "secrets" in p.parts:
        return True
    return any(fnmatch.fnmatchcase(p.name, pat) for pat in SECRET_NAME_PATTERNS)


def is_secret_path(raw_path: str, cwd: str = "") -> bool:
    """Return True when raw_path or its resolved symlink target is secret-bearing."""
    if not raw_path:
        return False
    expanded = os.path.expanduser(raw_path)
    candidates = [expanded]
    if not os.path.isabs(expanded) and cwd:
        candidates.append(os.path.join(cwd, expanded))
    for cand in list(candidates):
        try:
            real = os.path.realpath(cand)
        except OSError:
            continue
        if real not in candidates:
            candidates.append(real)
    return any(_matches_secret_path(c) for c in candidates)


def _extract_path(args: dict) -> str:
    for key in ("Path", "AbsolutePath", "TargetFile", "SearchPath"):
        val = args.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def _extract_written_text(args: dict) -> str:
    parts: list[str] = []
    for key in ("Content", "Replacement", "CodeContent", "ReplacementContent"):
        val = args.get(key)
        if isinstance(val, str):
            parts.append(val)
    chunks = args.get("ReplacementChunks")
    if isinstance(chunks, list):
        for chunk in chunks:
            if isinstance(chunk, dict):
                val = chunk.get("ReplacementContent")
                if isinstance(val, str):
                    parts.append(val)
    return "\n".join(parts)


def check_secrets(payload: dict) -> dict | None:
    args = (payload.get("toolCall") or {}).get("args") or {}
    path = _extract_path(args)
    if is_secret_path(path, payload.get("cwd") or ""):
        return {"decision": "deny", "reason": SECRET_REASON}
    return None


def check_file_trees(payload: dict) -> dict | None:
    args = (payload.get("toolCall") or {}).get("args") or {}
    path = _extract_path(args)
    if not MARKDOWN_RE.search(path):
        return None
    if FILE_TREE_RE.search(_extract_written_text(args)):
        return {"decision": "deny", "reason": FILE_TREE_REASON}
    return None


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else ""
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    if not isinstance(payload, dict):
        return 0
    if mode == "secrets":
        result = check_secrets(payload)
    elif mode == "file-trees":
        result = check_file_trees(payload)
    else:
        result = None
    if result is not None:
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

"""Describe what each harness needs from an agent-suite source tree.

An adapter reads the canonical `skills/` tree and the `platforms/<harness>/`
view of one suite root and returns the entries that harness should have under
the user's home: where each link goes, what it must point at, and which
directories above it must be real. Adapters only describe. Planning,
mutation and verification happen elsewhere.

Every link target runs through the harness's activation path rather than the
suite root, so `~/.codex/skills/architecture` points at
`<active>/platforms/codex/skills/architecture`, where `<active>` is
`$XDG_DATA_HOME/agent-suite/active/codex`. Switching revisions then changes
only the activation link, and membership is reconciled separately.

An inventory that cannot be read, is incomplete, or escapes the suite root
raises `InventoryError`. It never yields an empty membership, because the
planner treats membership as permission to remove stale entries.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from install_state import DIRECTORY_LINK, FILE_LINK, HARNESSES

CLAUDE, CODEX, ANTIGRAVITY = HARNESSES

# Children of ~/.claude/skills that Claude writes itself. They belong to the
# user, and a canonical directory of the same name is never installed.
CLAUDE_RUNTIME_SKILL_CHILDREN = frozenset({"synced", ".trash"})
# Codex keeps its bundled skills here.
CODEX_SYSTEM_SKILLS = ".system"
# The four entries Antigravity takes whole from its platform view.
ANTIGRAVITY_ENTRIES = (
    ("AGENTS.md", FILE_LINK),
    ("hooks", DIRECTORY_LINK),
    ("hooks.json", FILE_LINK),
    ("skills", DIRECTORY_LINK),
)


class InventoryError(Exception):
    """The suite source cannot produce a complete, contained inventory."""


@dataclass(frozen=True)
class DesiredEntry:
    """One suite-managed link the harness should have.

    `link_target` is the literal link text, running through the activation
    path. `source` is the same content inside the suite root that was read,
    for verifying the resolved destination. `real_ancestors` lists, outermost
    first, every directory between the home and `destination` that must be a
    real directory rather than a link.
    """

    harness: str
    destination: Path
    entry_type: str
    link_target: Path
    source: Path
    real_ancestors: tuple[Path, ...]


@dataclass(frozen=True)
class ManagedDirectory:
    """A real directory where suite links sit beside content the suite never owns.

    `preserved` names children the suite never claims, such as Claude's
    runtime skill children or Codex's bundled skills. Any other child that
    is not a desired entry is personal content and stays untouched.
    """

    path: Path
    preserved: frozenset[str]


@dataclass(frozen=True)
class HookRequirement:
    event: str
    matcher: str
    command: str


@dataclass(frozen=True)
class SettingsRequirements:
    """Claude settings the suite seeds when absent and checks when present.

    The seed is copied, not linked, so `seed_source` is the file inside the
    suite root. Required rules and hooks come from that file.
    """

    destination: Path
    seed_source: Path
    required_deny: tuple[str, ...]
    required_hooks: tuple[HookRequirement, ...]


@dataclass(frozen=True)
class HarnessLayout:
    harness: str
    entries: tuple[DesiredEntry, ...]
    real_directories: tuple[Path, ...]
    managed_directories: tuple[ManagedDirectory, ...]
    settings: SettingsRequirements | None = None


def describe(harness: str, *, suite_root: Path, active_root: Path, home: Path) -> HarnessLayout:
    """Return the desired layout for `harness`.

    `suite_root` is the tree read for membership: an installed version or a
    development checkout. `active_root` is that harness's activation path,
    `$XDG_DATA_HOME/agent-suite/active/<harness>`, used for every link
    target and never read. `home` must already be canonical.
    """
    if harness not in HARNESSES:
        raise ValueError(f"unknown harness {harness!r}; expected one of {', '.join(HARNESSES)}")
    if not active_root.is_absolute() or not home.is_absolute():
        raise ValueError("active_root and home must be absolute paths")
    root = _suite_root(suite_root)
    builder = {CLAUDE: _claude, CODEX: _codex, ANTIGRAVITY: _antigravity}[harness]
    return builder(root, active_root, home)


# ---------------------------------------------------------------- adapters

def _claude(root: Path, active: Path, home: Path) -> HarnessLayout:
    base = home / ".claude"
    skills_dir, agents_dir = base / "skills", base / "agents"
    view = _directory(root, root / "platforms" / CLAUDE)

    entries = [_entry(CLAUDE, home, base / "CLAUDE.md", FILE_LINK, root, active,
                      _file(root, view / "CLAUDE.md"))]
    for skill in _canonical_skills(root):
        entries.append(_entry(CLAUDE, home, skills_dir / skill.name, DIRECTORY_LINK,
                              root, active, skill))
    for agent in _claude_agents(root, view):
        entries.append(_entry(CLAUDE, home, agents_dir / agent.name, FILE_LINK,
                              root, active, agent))

    return HarnessLayout(
        harness=CLAUDE,
        entries=_sorted(entries),
        real_directories=(base, agents_dir, skills_dir),
        managed_directories=(
            ManagedDirectory(base, frozenset()),
            ManagedDirectory(agents_dir, frozenset()),
            ManagedDirectory(skills_dir, CLAUDE_RUNTIME_SKILL_CHILDREN),
        ),
        settings=_claude_settings(root, view, base / "settings.json"),
    )


def _codex(root: Path, active: Path, home: Path) -> HarnessLayout:
    base = home / ".codex"
    skills_dir = base / "skills"
    view = _directory(root, root / "platforms" / CODEX)

    entries = [_entry(CODEX, home, base / "AGENTS.md", FILE_LINK, root, active,
                      _file(root, view / "AGENTS.md"))]
    for link in _platform_skills(root, view / "skills"):
        if link.name == CODEX_SYSTEM_SKILLS:
            raise InventoryError(f"{link}: collides with Codex's bundled {CODEX_SYSTEM_SKILLS} directory")
        entries.append(_entry(CODEX, home, skills_dir / link.name, DIRECTORY_LINK,
                              root, active, link))

    return HarnessLayout(
        harness=CODEX,
        entries=_sorted(entries),
        real_directories=(base, skills_dir),
        managed_directories=(
            ManagedDirectory(base, frozenset()),
            ManagedDirectory(skills_dir, frozenset({CODEX_SYSTEM_SKILLS})),
        ),
    )


def _antigravity(root: Path, active: Path, home: Path) -> HarnessLayout:
    gemini = home / ".gemini"
    config = gemini / "config"
    view = _directory(root, root / "platforms" / ANTIGRAVITY)

    entries = []
    for name, entry_type in ANTIGRAVITY_ENTRIES:
        if entry_type == FILE_LINK:
            source = _file(root, view / name)
        else:
            source = _directory(root, view / name)
        entries.append(_entry(ANTIGRAVITY, home, config / name, entry_type, root, active, source))
    # The skills entry is linked whole, but its members still have to be sound.
    _platform_skills(root, view / "skills")
    if not any(_directory(root, view / "hooks").iterdir()):
        raise InventoryError(f"{view / 'hooks'}: holds no hook scripts")

    return HarnessLayout(
        harness=ANTIGRAVITY,
        entries=_sorted(entries),
        real_directories=(gemini, config),
        managed_directories=(ManagedDirectory(config, frozenset()),),
    )


# ------------------------------------------------------------- inventories

def _canonical_skills(root: Path) -> list[Path]:
    """Every canonical skill directory, skipping runtime children and loose files.

    A directory without SKILL.md is an error, as a platform link to one is,
    so a broken skill is never mistaken for a removed one.
    """
    skills = _directory(root, root / "skills")
    found = []
    for child in _children(skills):
        if child.name in CLAUDE_RUNTIME_SKILL_CHILDREN:
            continue
        if child.is_symlink():
            raise InventoryError(f"{child}: canonical skills must be real directories, not links")
        if not child.is_dir():
            continue
        marker = child / "SKILL.md"
        if marker.is_symlink():
            raise InventoryError(f"{marker}: must be a regular file, not a link")
        if not marker.is_file():
            raise InventoryError(f"{child}: a canonical skill directory without SKILL.md")
        found.append(child)
    if not found:
        raise InventoryError(f"{skills}: holds no skills")
    return found


def _claude_agents(root: Path, view: Path) -> list[Path]:
    agents = _directory(root, view / "agents")
    found = []
    for child in _children(agents):
        if child.suffix != ".md":
            continue
        found.append(_file(root, child))
    if not found:
        raise InventoryError(f"{agents}: holds no agents")
    return found


def _platform_skills(root: Path, view_skills: Path) -> list[Path]:
    """A platform view's skill links, each verified to reach a canonical skill."""
    view_skills = _directory(root, view_skills)
    canonical = (root / "skills").resolve()
    found = []
    for link in _children(view_skills):
        if not link.is_symlink():
            raise InventoryError(f"{link}: platform skills must be links into skills/")
        target = _resolve(link)
        if target.parent != canonical or not target.is_dir():
            raise InventoryError(f"{link}: does not resolve to a canonical skill directory")
        if not (target / "SKILL.md").is_file():
            raise InventoryError(f"{link}: its skill has no SKILL.md")
        found.append(link)
    if not found:
        raise InventoryError(f"{view_skills}: holds no skills")
    return found


def _claude_settings(root: Path, view: Path, destination: Path) -> SettingsRequirements:
    seed = _file(root, view / "settings.json.example")
    try:
        data = json.loads(seed.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise InventoryError(f"{seed}: cannot be read as JSON") from e
    if not isinstance(data, dict):
        raise InventoryError(f"{seed}: is not a JSON object")

    permissions = data.get("permissions", {})
    deny = permissions.get("deny", []) if isinstance(permissions, dict) else None
    if not isinstance(deny, list) or not all(isinstance(rule, str) for rule in deny):
        raise InventoryError(f"{seed}: permissions.deny must be a list of strings")

    hooks: list[HookRequirement] = []
    events = data.get("hooks", {})
    if not isinstance(events, dict):
        raise InventoryError(f"{seed}: hooks must be an object")
    for event, groups in events.items():
        if not isinstance(groups, list):
            raise InventoryError(f"{seed}: hooks.{event} must be a list")
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list):
                raise InventoryError(f"{seed}: hooks.{event} holds a malformed group")
            matcher = group.get("matcher", "")
            for handler in handlers:
                command = handler.get("command") if isinstance(handler, dict) else None
                if not isinstance(command, str) or not isinstance(matcher, str):
                    raise InventoryError(f"{seed}: hooks.{event} holds a malformed handler")
                hooks.append(HookRequirement(event, matcher, command))

    return SettingsRequirements(destination, seed, tuple(deny), tuple(hooks))


# ----------------------------------------------------------------- helpers

def _suite_root(suite_root: Path) -> Path:
    try:
        root = suite_root.resolve(strict=True)
    except OSError as e:
        raise InventoryError(f"{suite_root}: suite root is unavailable") from e
    if not root.is_dir():
        raise InventoryError(f"{suite_root}: suite root is not a directory")
    return root


def _resolve(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise InventoryError(f"{path}: cannot be resolved") from e


def _contained(root: Path, path: Path) -> Path:
    resolved = _resolve(path)
    if not resolved.is_relative_to(root):
        raise InventoryError(f"{path}: resolves outside the suite root to {resolved}")
    return resolved


def _directory(root: Path, path: Path) -> Path:
    if path.is_symlink() or not _contained(root, path).is_dir():
        raise InventoryError(f"{path}: must be a real directory inside the suite")
    return path


def _file(root: Path, path: Path) -> Path:
    if path.is_symlink() or not _contained(root, path).is_file():
        raise InventoryError(f"{path}: must be a regular file inside the suite")
    return path


def _children(directory: Path) -> list[Path]:
    try:
        return sorted(directory.iterdir())
    except OSError as e:
        raise InventoryError(f"{directory}: cannot be listed") from e


def _entry(harness: str, home: Path, destination: Path, entry_type: str,
           root: Path, active: Path, source: Path) -> DesiredEntry:
    relative = source.relative_to(root)
    ancestors = []
    parent = destination.parent
    while parent != home:
        ancestors.append(parent)
        parent = parent.parent
    return DesiredEntry(
        harness=harness,
        destination=destination,
        entry_type=entry_type,
        link_target=active / relative,
        source=source,
        real_ancestors=tuple(reversed(ancestors)),
    )


def _sorted(entries: list[DesiredEntry]) -> tuple[DesiredEntry, ...]:
    return tuple(sorted(entries, key=lambda e: str(e.destination)))

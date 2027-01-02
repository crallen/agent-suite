"""Recognize what the legacy dotfiles arrangement left in each harness destination.

    found = install_migration.recognize(paths.home, dotfiles_root, selected=("claude", "codex"),
                                        manifest=manifest, membership=membership)
    if found.blocked:
        ...report found.blockers with their instructions and stop before any change...
    plan = install_plan.plan(paths, manifest, request, recognizers=(found.recognizer,),
                             directory_recognizers=(found.directory_recognizer,),
                             stale_links=found.stale_links)

Before the standalone installer, dotfiles Stow packages linked each harness
entry through a package link into the `agent-suite` submodule:

    ~/.claude/skills -> ../dotfiles/claude/.claude/skills -> ../../agent-suite/skills

A legacy link is proven only by that chain, starting from the explicit
dotfiles root: the home link's literal text must be the relative path Stow
writes to the package path, and the package link, when it still exists, must
hold the relative text the dotfiles repository tracked. A filename, or a
target that happens to be missing, proves nothing. When the package link is
gone (a skipped transition) the first hop alone is checked, and the entry is
adoptable except for Claude's skills and agents directories, which stay
unverifiable. Any other redirect along the chain is ambiguous and never
adopted.

A folded harness root, a link where `~/.claude`, `~/.codex`, `~/.codex/skills`,
`~/.gemini` or `~/.gemini/config` must be a real directory, is refused before
anything beneath it is inspected.

Claude's `skills` and `agents` links reach a directory the user's Claude also
writes into. A child there is managed only when the legacy checkout's
committed `HEAD` tree holds it; every other child is personal, and any
personal child, or an unavailable commit, stops the whole selected plan.

Claude's settings were never a suite entry: Stow linked
`~/.claude/settings.json` to the gitignored, machine-local package file
`<dotfiles>/claude/.claude/settings.json`. When that link is verified, or the
destination is absent while the package file exists, `Recognition.settings`
describes the file a migration must preserve locally.

Recognition only inspects. It never mutates, and it reads nothing below a
folded root. Standard library only, Python 3.12+.
"""

from __future__ import annotations

import os
import stat
import subprocess
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import install_git
from install_harnesses import CODEX_SYSTEM_SKILLS, DesiredEntry
from install_plan import Adoptable, Observed, StaleLink
from install_state import HARNESSES, Manifest

CLAUDE, CODEX, ANTIGRAVITY = HARNESSES

# The submodule directory inside the dotfiles root.
LEGACY_SUITE = "agent-suite"
# The Stow package holding each harness's links.
PACKAGES = {CLAUDE: "claude", CODEX: "codex", ANTIGRAVITY: "antigravity"}

# Home-relative legacy links and the suite path each package link reached.
# Codex's per-skill links are found by listing ~/.codex/skills.
FIXED_LINKS: Mapping[str, tuple[tuple[str, str], ...]] = {
    CLAUDE: (
        (".claude/CLAUDE.md", "platforms/claude/CLAUDE.md"),
        (".claude/agents", "platforms/claude/agents"),
        (".claude/skills", "skills"),
    ),
    CODEX: ((".codex/AGENTS.md", "platforms/codex/AGENTS.md"),),
    ANTIGRAVITY: tuple(
        (f".gemini/config/{name}", f"platforms/antigravity/{name}")
        for name in ("AGENTS.md", "hooks", "hooks.json", "skills")
    ),
}
CODEX_SKILLS = ".codex/skills"
CODEX_SKILL_SOURCE = "platforms/codex/skills"
# Claude links whose children are checked against the committed tree.
CLAUDE_DIRECTORIES = {".claude/skills": "skills", ".claude/agents": "agents"}

# The machine-local settings file the Claude package held, gitignored by dotfiles.
CLAUDE_SETTINGS = ".claude/settings.json"

# Directories that must be real before anything below them is inspected, outermost first.
ROOTS: Mapping[str, tuple[str, ...]] = {
    CLAUDE: (".claude",),
    CODEX: (".codex", CODEX_SKILLS),
    ANTIGRAVITY: (".gemini", ".gemini/config"),
}

# Verdicts on one legacy link.
VERIFIED = "verified"                      # every hop matches the legacy mapping
SKIPPED_TRANSITION = "skipped-transition"  # the first hop matches; the package link is gone
AMBIGUOUS = "ambiguous"                    # a link at a legacy path the chain does not prove

# Harness states.
FRESH = "fresh"          # no legacy link and nothing recorded
COMPLETE = "complete"    # every expected legacy link, nothing recorded
PARTIAL = "partial"      # some legacy links, or legacy links beside recorded entries
MIGRATED = "migrated"    # recorded entries and no legacy link
FOLDED = "folded"        # refused before inspection

# Blocker kinds.
FOLDED_ROOT = "folded-root"
UNMANAGED_CHILDREN = "unmanaged-children"
UNVERIFIED_CHILDREN = "unverified-children"

FOLDED_RECOVERY = (
    "Recover by hand, then retry with a dry run: quit {app}; privately back up the local "
    "state under {path}; replace only the link {path} with a real directory and restore your "
    "personal entries there, leaving suite entries for the installer to create; move the "
    "preserved runtime files out of the dotfiles package, keeping the private copy, so Stow "
    "cannot reinstall them. The installer never reads or moves anything inside a folded root."
)
RELOCATION = (
    "Relocate by hand, then retry with a dry run: quit Claude; privately back up {children}; "
    "move only the link {path} aside; create a real directory at {path} and restore the "
    "backed-up children there, leaving suite entries for the installer; verify the restored "
    "data. If the old data cannot be located, recover it first."
)
APPS = {CLAUDE: "Claude Code", CODEX: "Codex", ANTIGRAVITY: "Antigravity"}


class MigrationError(Exception):
    """The dotfiles root cannot serve as evidence; recognize nothing."""


@dataclass(frozen=True)
class LegacyLink:
    """One link at a legacy destination and what its chain proves.

    `intermediate` is the package link the chain must pass through and
    `suite_path` the legacy checkout path the package link reached. For
    Claude's skills and agents, `unmanaged` names the children the committed
    tree does not hold, and `children_verified` is False when that tree could
    not be read or the chain cannot reach it.
    """

    harness: str
    destination: Path
    link_text: str
    verdict: str
    detail: str
    intermediate: Path
    suite_path: Path
    dangling: bool
    children_verified: bool | None = None  # None: not a Claude skills or agents link
    unmanaged: tuple[str, ...] = ()

    @property
    def proven(self) -> bool:
        """The chain proves the legacy arrangement created this link."""
        return self.verdict in (VERIFIED, SKIPPED_TRANSITION)

    @property
    def adoptable(self) -> bool:
        return self.proven and self.children_verified is not False and not self.unmanaged

    def to_json(self) -> dict[str, Any]:
        return {
            "harness": self.harness, "destination": str(self.destination),
            "link_text": self.link_text, "verdict": self.verdict, "detail": self.detail,
            "dangling": self.dangling, "adoptable": self.adoptable,
            "unmanaged": list(self.unmanaged),
        }


@dataclass(frozen=True)
class Blocker:
    """A finding that stops the whole selected plan, with what the user must do."""

    kind: str
    harness: str
    path: Path
    detail: str
    instructions: str

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "harness": self.harness, "path": str(self.path),
                "detail": self.detail, "instructions": self.instructions}


@dataclass(frozen=True)
class LegacySettings:
    """Claude settings held in the dotfiles package, to be preserved as a local file.

    `prior` is the destination's state before migration: "missing", or
    "link" with `link_text` the verified Stow link to `package`.
    """

    destination: Path
    package: Path
    prior: str
    link_text: str | None

    def to_json(self) -> dict[str, Any]:
        return {"destination": str(self.destination), "package": str(self.package),
                "prior": self.prior, "link_text": self.link_text}


@dataclass(frozen=True)
class HarnessRecognition:
    harness: str
    selected: bool
    state: str
    links: tuple[LegacyLink, ...]   # every link found at a legacy path, current members and stale
    stale: tuple[LegacyLink, ...]   # Codex skill links absent from current membership
    folded: Blocker | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "harness": self.harness, "selected": self.selected, "state": self.state,
            "links": [link.to_json() for link in self.links],
            "stale": [str(link.destination) for link in self.stale],
            "folded": None if self.folded is None else self.folded.to_json(),
        }


@dataclass(frozen=True)
class Recognition:
    dotfiles: Path
    harnesses: Mapping[str, HarnessRecognition]
    blockers: tuple[Blocker, ...] = field(default=())  # only for selected harnesses
    settings: LegacySettings | None = None  # only when Claude is selected

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    @property
    def stale_links(self) -> tuple[StaleLink, ...]:
        """Stale links to hand the plan: proven ones to remove, unproven ones claiming the dotfiles root.

        An unproven stale link that does not even point into the dotfiles
        root is personal content and stays out of the plan entirely.
        """
        found = [StaleLink(link.harness, link.destination, link.link_text, True, _evidence(link))
                 for link in self.removable]
        for link in self.unproven_stale:
            target = os.path.normpath(link.destination.parent / link.link_text)
            if Path(target).is_relative_to(self.dotfiles):
                found.append(StaleLink(link.harness, link.destination, link.link_text, False, link.detail))
        return tuple(found)

    @property
    def removable(self) -> tuple[LegacyLink, ...]:
        """Stale legacy links in selected harnesses whose chain proves them legacy."""
        return tuple(link for h in self.harnesses.values() if h.selected
                     for link in h.stale if link.proven)

    @property
    def unproven_stale(self) -> tuple[LegacyLink, ...]:
        """Stale links in selected harnesses the chain does not prove; leave and report them."""
        return tuple(link for h in self.harnesses.values() if h.selected
                     for link in h.stale if not link.proven)

    @property
    def unselected_dangling(self) -> tuple[LegacyLink, ...]:
        """Dangling legacy links of unselected harnesses: reported, never adopted."""
        return tuple(link for h in self.harnesses.values() if not h.selected
                     for link in h.links if link.dangling)

    def recognizer(self, desired: DesiredEntry, observed: Observed) -> Adoptable | None:
        """`install_plan.Recognizer`: vouch for a proven legacy link at a desired path."""
        return self._vouch(desired.harness, desired.destination, observed)

    def directory_recognizer(self, harness: str, directory: Path, observed: Observed) -> Adoptable | None:
        """`install_plan.DirectoryRecognizer`: vouch for a verified Claude skills or agents link."""
        return self._vouch(harness, directory, observed)

    def _vouch(self, harness: str, path: Path, observed: Observed) -> Adoptable | None:
        if self.blocked:
            return None
        recognized = self.harnesses.get(harness)
        if recognized is None or not recognized.selected:
            return None
        for link in recognized.links:
            if (link.destination == path and link.adoptable
                    and observed.kind == "link" and observed.link_text == link.link_text):
                return Adoptable(_evidence(link))
        return None

    def to_json(self) -> dict[str, Any]:
        return {
            "dotfiles": str(self.dotfiles),
            "blocked": self.blocked,
            "blockers": [b.to_json() for b in self.blockers],
            "harnesses": {name: h.to_json() for name, h in self.harnesses.items()},
            "settings": None if self.settings is None else self.settings.to_json(),
        }


def recognize(home: Path, dotfiles: Path, *, selected: Iterable[str],
              manifest: Manifest | None = None,
              membership: Mapping[str, Collection[Path]] | None = None) -> Recognition:
    """Inspect every harness destination under `home` for legacy links.

    `home` must be canonical, as `install_state.resolve_paths` returns it.
    `dotfiles` is the explicit dotfiles root and must be a canonical real
    directory. `membership` maps a harness to the destinations it should have
    (`DesiredEntry.destination`); without it, no Codex link is called stale
    and completeness counts only the links present. Only selected harnesses
    contribute blockers, have Claude children checked, or are vouched for.
    """
    selected = frozenset(selected)
    unknown = selected - set(HARNESSES)
    if unknown:
        raise ValueError(f"unknown harness {', '.join(sorted(unknown))}; expected one of {', '.join(HARNESSES)}")
    root = _dotfiles_root(dotfiles)
    manifest = manifest or Manifest()
    membership = membership or {}

    harnesses: dict[str, HarnessRecognition] = {}
    blockers: list[Blocker] = []
    for harness in HARNESSES:
        chosen = harness in selected
        found = _recognize_harness(home, root, harness, chosen, manifest, membership.get(harness))
        harnesses[harness] = found
        if chosen:
            if found.folded is not None:
                blockers.append(found.folded)
            blockers.extend(_claude_blockers(found, root))
    settings = None
    if CLAUDE in selected and harnesses[CLAUDE].folded is None:
        settings = _legacy_settings(home, root)
    return Recognition(root, harnesses, tuple(blockers), settings)


def _legacy_settings(home: Path, root: Path) -> LegacySettings | None:
    """The package settings file to migrate, when the destination is its verified link or absent."""
    destination = home / CLAUDE_SETTINGS
    package = root / PACKAGES[CLAUDE] / CLAUDE_SETTINGS
    if _real_ancestors(root, package.parent) is not None or _observe(package).kind != "file":
        return None
    observed = _observe(destination)
    if observed.kind == "missing":
        return LegacySettings(destination, package, "missing", None)
    if observed.kind == "link" and observed.link_text == os.path.relpath(package, destination.parent):
        return LegacySettings(destination, package, "link", observed.link_text)
    return None  # a local file, or a link the chain does not prove: never migrated


# -------------------------------------------------------------- harnesses

def _recognize_harness(home: Path, root: Path, harness: str, selected: bool, manifest: Manifest,
                       members: Collection[Path] | None) -> HarnessRecognition:
    recorded = harness in manifest.harnesses or any(e.harness == harness for e in manifest.entries)
    folded = _folded_root(home, root, harness)
    if folded is not None:
        return HarnessRecognition(harness, selected, FOLDED, (), (), folded)

    candidates = [(home / rel, suite_rel) for rel, suite_rel in FIXED_LINKS[harness]]
    if harness == CODEX:
        candidates += [(path, f"{CODEX_SKILL_SOURCE}/{path.name}")
                       for path in _links_in(home / CODEX_SKILLS) if path.name != CODEX_SYSTEM_SKILLS]

    links = []
    for destination, suite_rel in candidates:
        observed = _observe(destination)
        if observed.kind != "link":
            continue
        link = _chain(home, root, harness, destination, observed.link_text, suite_rel)
        rel = str(destination.relative_to(home))
        if selected and harness == CLAUDE and rel in CLAUDE_DIRECTORIES:
            link = _check_children(root, link, CLAUDE_DIRECTORIES[rel])
        links.append(link)

    stale = ()
    if harness == CODEX and members is not None:
        skills = home / CODEX_SKILLS
        stale = tuple(link for link in links
                      if link.destination.parent == skills and link.destination not in members)

    return HarnessRecognition(harness, selected, _state(home, harness, links, stale, recorded, members),
                              tuple(links), stale)


def _state(home: Path, harness: str, links: list[LegacyLink], stale: tuple[LegacyLink, ...],
           recorded: bool, members: Collection[Path] | None) -> str:
    legacy = {link.destination for link in links if link.proven and link not in stale}
    if not legacy:
        return MIGRATED if recorded else FRESH
    expected = {home / rel for rel, _ in FIXED_LINKS[harness]}
    if harness == CODEX:
        skills = home / CODEX_SKILLS
        if members is not None:
            expected |= {path for path in members if path.parent == skills}
        else:
            expected |= {link.destination for link in links if link.destination.parent == skills}
    return COMPLETE if expected <= legacy and not recorded else PARTIAL


def _folded_root(home: Path, root: Path, harness: str) -> Blocker | None:
    """The first of the harness's roots that is a link, checked outermost first without following."""
    for rel in ROOTS[harness]:
        path = home / rel
        observed = _observe(path)
        if observed.kind == "directory":
            continue
        if observed.kind != "link":
            return None  # missing or not a directory: nothing legacy below it; planning reports the rest
        resolved = Path(os.path.normpath(path.parent / observed.link_text))
        into = (f"a folded Stow package at {resolved}" if resolved.is_relative_to(root)
                else f"{observed.link_text}")
        return Blocker(FOLDED_ROOT, harness, path,
                       f"{path} must be a real directory but links to {into}",
                       FOLDED_RECOVERY.format(app=APPS[harness], path=path))
    return None


# ------------------------------------------------------------------ chains

def _chain(home: Path, root: Path, harness: str, destination: Path, text: str, suite_rel: str) -> LegacyLink:
    intermediate = root / PACKAGES[harness] / destination.relative_to(home)
    suite_path = root / LEGACY_SUITE / suite_rel
    dangling = not os.path.exists(destination)

    def verdict(kind: str, detail: str) -> LegacyLink:
        return LegacyLink(harness, destination, text, kind, detail, intermediate, suite_path, dangling)

    first = os.path.relpath(intermediate, destination.parent)
    if text != first:
        return verdict(AMBIGUOUS, f"links to {text}, not the legacy package path {first}")

    blocked = _real_ancestors(root, intermediate.parent)
    if blocked == "missing":
        return verdict(SKIPPED_TRANSITION, f"the package link {intermediate} is gone")
    if blocked is not None:
        return verdict(AMBIGUOUS, blocked)
    observed = _observe(intermediate)
    if observed.kind == "missing":
        return verdict(SKIPPED_TRANSITION, f"the package link {intermediate} is gone")
    if observed.kind != "link":
        return verdict(AMBIGUOUS, f"the package path {intermediate} is a {observed.kind}, not the legacy link")
    second = os.path.relpath(suite_path, intermediate.parent)
    if observed.link_text != second:
        return verdict(AMBIGUOUS, f"the package link {intermediate} points at {observed.link_text}, "
                                  f"not the legacy suite path {second}")
    blocked = _real_ancestors(root, suite_path.parent)
    if blocked is not None and blocked != "missing":
        return verdict(AMBIGUOUS, blocked)
    return verdict(VERIFIED, f"{text} -> {intermediate} -> {suite_path}")


def _real_ancestors(root: Path, directory: Path) -> str | None:
    """None when every directory from `root` down to `directory` is real,
    "missing" when one is absent, or the reason one is redirected."""
    path = root
    for part in directory.relative_to(root).parts:
        path = path / part
        observed = _observe(path)
        if observed.kind == "missing":
            return "missing"
        if observed.kind == "link":
            return f"{path} is redirected to {observed.link_text}"
        if observed.kind != "directory":
            return f"{path} is a {observed.kind}, not a directory"
    return None


# ------------------------------------------------------------ claude children

def _check_children(root: Path, link: LegacyLink, kind: str) -> LegacyLink:
    """Inventory the children a verified Claude skills or agents link reaches."""
    if link.verdict != VERIFIED:
        return _with_children(link, False)
    checkout = root / LEGACY_SUITE
    if _observe(checkout).kind != "directory" or _real_ancestors(root, link.suite_path) is not None:
        return _with_children(link, False)
    try:
        present = {entry.name for entry in os.scandir(link.suite_path)}
    except OSError:
        return _with_children(link, False)
    tracked = _tracked_children(checkout, link.suite_path.relative_to(checkout).as_posix(), kind)
    if tracked is None:
        return _with_children(link, False)
    return _with_children(link, True, tuple(sorted(present - tracked)))


def _with_children(link: LegacyLink, verified: bool, unmanaged: tuple[str, ...] = ()) -> LegacyLink:
    return LegacyLink(link.harness, link.destination, link.link_text, link.verdict, link.detail,
                      link.intermediate, link.suite_path, link.dangling, verified, unmanaged)


def _tracked_children(checkout: Path, directory: str, kind: str) -> set[str] | None:
    """Children of `directory` the checkout's committed HEAD holds, or None when unavailable.

    A skill counts by its tracked `SKILL.md`, an agent by its tracked file.
    The index and the working tree are never consulted.
    """
    found = _git(checkout, "rev-parse", "--show-toplevel", "--absolute-git-dir")
    lines = found.splitlines() if found is not None else []
    if len(lines) != 2 or lines[0] != str(checkout):
        return None  # not its own repository; never fall back to the dotfiles repository
    if install_git.unsafe_config(Path(lines[1])):
        return None  # configuration that would run a program or fetch: ownership stays unverified
    listing = _git(checkout, "ls-tree", "-r", "-z", "--full-tree", "HEAD", "--", f"{directory}/")
    if listing is None:
        return None
    tracked = set()
    for record in filter(None, listing.split("\0")):
        meta, _, path = record.partition("\t")
        if meta.split(" ")[1:2] != ["blob"]:
            continue
        parts = path.split("/")[len(directory.split("/")):]
        if kind == "skills" and len(parts) == 2 and parts[1] == "SKILL.md":
            tracked.add(parts[0])
        elif kind == "agents" and len(parts) == 1:
            tracked.add(parts[0])
    return tracked


def _git(checkout: Path, *args: str) -> str | None:
    """A local, read-only Git command in `checkout` under the installer's Git policy; None on failure."""
    try:
        result = install_git.run(args, work_tree=checkout, timeout=60,
                                 environ={"GIT_CEILING_DIRECTORIES": str(checkout.parent)})
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.decode(errors="replace") if result.returncode == 0 else None


def _claude_blockers(found: HarnessRecognition, root: Path) -> list[Blocker]:
    blockers = []
    for link in found.links:
        if link.children_verified is None or link.adoptable:
            continue
        if link.unmanaged:
            children = ", ".join(str(link.suite_path / name) for name in link.unmanaged)
            blockers.append(Blocker(
                UNMANAGED_CHILDREN, link.harness, link.destination,
                f"{link.destination} reaches children the legacy checkout never committed: "
                f"{', '.join(link.unmanaged)}",
                RELOCATION.format(children=children, path=link.destination)))
        elif link.verdict != AMBIGUOUS:
            residual = [str(p) for p in (root / LEGACY_SUITE / "skills",
                                         root / LEGACY_SUITE / "platforms/claude/agents")
                        if os.path.lexists(p)]
            where = (f"the residual {' and '.join(residual)}" if residual
                     else "the old contents, wherever they now are")
            reason = ("the package link is gone, so its contents cannot be verified"
                      if link.verdict == SKIPPED_TRANSITION
                      else "the legacy checkout's committed tree cannot be read")
            blockers.append(Blocker(
                UNVERIFIED_CHILDREN, link.harness, link.destination,
                f"{link.destination}: {reason}",
                RELOCATION.format(children=f"any personal entries from {where}", path=link.destination)))
    return blockers


# ------------------------------------------------------------------ helpers

def _dotfiles_root(dotfiles: Path) -> Path:
    text = str(dotfiles)
    if not os.path.isabs(text) or os.path.normpath(text) != text:
        raise MigrationError(f"dotfiles root must be an absolute, normalized path, got {text!r}")
    if os.path.realpath(text) != text:
        raise MigrationError(f"dotfiles root {text} is reached through a link; give its real path "
                             f"{os.path.realpath(text)}")
    if _observe(dotfiles).kind != "directory":
        raise MigrationError(f"dotfiles root {text} is not a directory")
    return dotfiles


def _links_in(directory: Path) -> list[Path]:
    try:
        entries = sorted(os.scandir(directory), key=lambda e: e.name)
    except OSError:
        return []
    return [Path(entry.path) for entry in entries if entry.is_symlink()]


def _observe(path: Path) -> Observed:
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return Observed("missing")
    except OSError:
        return Observed("unreadable")
    if stat.S_ISLNK(mode):
        try:
            return Observed("link", os.readlink(path))
        except OSError:
            return Observed("unreadable")
    if stat.S_ISDIR(mode):
        return Observed("directory")
    if stat.S_ISREG(mode):
        return Observed("file")
    return Observed("other")


def _evidence(link: LegacyLink) -> str:
    if link.verdict == SKIPPED_TRANSITION:
        return f"legacy link {link.link_text}; {link.detail} (skipped transition)"
    return f"legacy link {link.detail}"

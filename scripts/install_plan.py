"""Compare desired, owned and actual harness entries and produce a deterministic plan.

    plan = install_plan.plan(paths, manifest, Request(install=("codex",), revision=sha))
    if plan.blocked:
        ...report plan.conflicts and stop...

Desired entries come from `install_harnesses.describe`, owned entries from the
`install_state` manifest, and actual entries from the filesystem. The actual
side is inspected with `lstat` and `readlink` only: a link is resolved only when
its text is the suite's own activation path, and nothing below a redirected
ancestor is inspected at all. Planning never mutates anything, so a dry run is
`plan()` followed by reporting it.

Each `Action` carries what was observed, so the transaction can recheck the
path before touching it, and the manifest `Entry` the path should hold
afterward (`record`, None when the suite owns nothing there). A blocked plan
has at least one `Conflict`; every conflict is collected before returning, and
a conflict in any planned harness blocks the whole plan.

Legacy adoption is not decided here. A `Recognizer` may declare an unowned
entry at a required path `Adoptable`; without one, an unknown link, file or
directory at a required path is a conflict. A `DirectoryRecognizer` may
likewise vouch for a link where the layout needs a real directory, such as a
legacy `~/.claude/skills` package link; the plan then replaces it with a real
directory and treats everything below as missing. Without one, that link is a
redirected ancestor and nothing below it is inspected.

`stale_links` names links outside the desired layout that legacy recognition
judged: a proven one is removed like a managed link no longer desired, and
an unproven one is a `LEGACY_LINK` conflict, left where it is.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from install_harnesses import DesiredEntry, InventoryError, SettingsRequirements, describe
from install_state import (
    DIRECTORY, DIRECTORY_LINK, FILE_LINK, HARNESSES, LINK_TYPES, Entry, HarnessRecord, Manifest,
    Paths, Source,
)

# Action kinds.
KEEP = "keep"                          # correct as it is; the record may still gain a new source
CREATE_DIRECTORY = "create-directory"  # a required real directory is missing
CREATE_LINK = "create-link"            # an expected entry is missing
REPLACE_LINK = "replace-link"          # a verified managed link whose target is outdated
REPAIR_LINK = "repair-link"            # a verified managed link that no longer resolves
ADOPT = "adopt"                        # an unowned entry a recognizer vouched for
ADOPT_DIRECTORY = "adopt-directory"    # replace a vouched-for link with a real directory
REMOVE_LINK = "remove-link"            # a verified managed link no longer desired
REMOVE_DIRECTORY = "remove-directory"  # a suite-created directory, removed only if empty
RELEASE = "release"                    # drop the ownership record and leave the path alone
SET_ACTIVATION = "set-activation"      # point active/<harness> at its source
REMOVE_ACTIVATION = "remove-activation"

# Conflict kinds.
INVENTORY = "inventory"                  # the source cannot produce a complete inventory
NO_REVISION = "no-revision"              # a stable harness with no revision to activate
UNSAFE_PATH = "unsafe-path"              # a recorded or storage path the suite must not touch
REDIRECTED_ANCESTOR = "redirected-ancestor"
NOT_A_DIRECTORY = "not-a-directory"      # a required directory is a file or other non-directory
UNKNOWN_LINK = "unknown-link"
REDIRECTED_LINK = "redirected-link"      # a managed link someone pointed elsewhere
REAL_ENTRY = "real-entry"                # a real file or directory at a required path
UNREADABLE = "unreadable"
LEGACY_LINK = "legacy-link"              # a stale link claiming legacy ownership it cannot prove

ObservedKind = Literal["missing", "link", "directory", "file", "other", "unreadable"]


@dataclass(frozen=True)
class Observed:
    """What `lstat` found at a path, with the literal text when it is a link."""

    kind: ObservedKind
    link_text: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "link_text": self.link_text}


MISSING = Observed("missing")


@dataclass(frozen=True)
class Adoptable:
    """A recognizer's verdict that an unowned entry is provably the suite's to replace."""

    evidence: str


# Consulted in order for an unowned, unexpected entry at a required path.
# Return Adoptable to plan adoption, or None to leave it a conflict.
Recognizer = Callable[[DesiredEntry, Observed], Adoptable | None]

# Consulted with (harness, directory, observed) when a directory the layout
# requires to be real is an unowned link. Return Adoptable to replace the link.
DirectoryRecognizer = Callable[[str, Path, Observed], Adoptable | None]


@dataclass(frozen=True)
class StaleLink:
    """A link outside the desired layout, and whether legacy recognition proved it the suite's."""

    harness: str
    path: Path
    link_text: str
    proven: bool
    evidence: str


@dataclass(frozen=True)
class Action:
    kind: str
    harness: str
    path: Path
    observed: Observed
    entry_type: str | None = None
    link_target: str | None = None  # the link text to write, for link and activation actions
    record: Entry | None = None     # the ownership record for `path` after the action
    reason: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "harness": self.harness,
            "path": str(self.path),
            "observed": self.observed.to_json(),
            "entry_type": self.entry_type,
            "link_target": self.link_target,
            "owned_after": self.record is not None,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Conflict:
    kind: str
    harness: str
    path: Path | None
    detail: str

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "harness": self.harness,
                "path": None if self.path is None else str(self.path), "detail": self.detail}


@dataclass(frozen=True)
class Request:
    """What the operation asks for.

    `install` installs or repairs harnesses, `uninstall` removes them, and
    `revision` is the stable revision `current` selects afterward (None keeps
    the recorded one). When `revision` changes `current`, every installed
    stable harness is planned too, so stable harnesses never diverge.
    `modes` switches a planned harness between stable and development; the
    plan's `harness_records` carry the new mode to the commit.
    """

    install: tuple[str, ...] = ()
    uninstall: tuple[str, ...] = ()
    revision: str | None = None
    # Harness records to plan with in place of the recorded ones, to enter or
    # leave development; every harness named here must also be in `install`.
    modes: Mapping[str, HarnessRecord] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    harnesses: tuple[str, ...]  # every planned harness, in HARNESSES order
    current_before: str | None
    current_after: str | None
    actions: tuple[Action, ...]
    conflicts: tuple[Conflict, ...]
    harness_records: Mapping[str, HarnessRecord | None]  # None: the harness is uninstalled
    settings: Mapping[str, SettingsRequirements] = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return bool(self.conflicts)

    @property
    def changes(self) -> tuple[Action, ...]:
        return tuple(a for a in self.actions if a.kind != KEEP)

    @property
    def changes_current(self) -> bool:
        return self.current_after != self.current_before

    def to_json(self) -> dict[str, Any]:
        return {
            "harnesses": list(self.harnesses),
            "current": {"before": self.current_before, "after": self.current_after},
            "blocked": self.blocked,
            "actions": [a.to_json() for a in self.actions],
            "conflicts": [c.to_json() for c in self.conflicts],
        }


def plan(paths: Paths, manifest: Manifest, request: Request,
         recognizers: Sequence[Recognizer] = (),
         directory_recognizers: Sequence[DirectoryRecognizer] = (),
         stale_links: Sequence[StaleLink] = ()) -> Plan:
    """Plan `request` against `manifest` and the filesystem under `paths`. Never mutates."""
    install, uninstall = _validate(request)
    current_after = request.revision or manifest.current
    if request.revision is not None and request.revision != manifest.current:
        install |= {h for h, r in manifest.harnesses.items() if r.mode == "stable"} - uninstall

    planner = _Planner(paths, manifest, tuple(recognizers), tuple(directory_recognizers))
    records: dict[str, HarnessRecord | None] = {}
    for harness in HARNESSES:
        if harness in install:
            records[harness] = planner.install(harness, current_after, request.modes.get(harness))
        elif harness in uninstall:
            records[harness] = None
            planner.uninstall(harness)
    for stale in stale_links:
        if records.get(stale.harness) is not None:
            planner.legacy(stale)
    if current_after is not None:
        planner.current(tuple(records) or HARNESSES[:1])

    return Plan(
        harnesses=tuple(records),
        current_before=manifest.current,
        current_after=current_after,
        actions=tuple(sorted(planner.actions, key=_action_order)),
        conflicts=tuple(sorted(planner.conflicts, key=_conflict_order)),
        harness_records=records,
        settings=planner.settings,
    )


def _validate(request: Request) -> tuple[set[str], set[str]]:
    install, uninstall = set(request.install), set(request.uninstall)
    unknown = (install | uninstall) - set(HARNESSES)
    if unknown:
        raise ValueError(f"unknown harness {', '.join(sorted(unknown))}; "
                         f"expected one of {', '.join(HARNESSES)}")
    if install & uninstall:
        raise ValueError(f"cannot install and uninstall {', '.join(sorted(install & uninstall))} at once")
    unplanned = set(request.modes) - install
    if unplanned:
        raise ValueError(f"a mode change needs the harness installed too: {', '.join(sorted(unplanned))}")
    for harness, record in request.modes.items():
        if (record.mode == "development") != (record.source is not None):
            raise ValueError(f"{harness}: a development mode carries a source and a stable mode none")
        if record.source is not None and (not os.path.isabs(record.source)
                                          or os.path.normpath(record.source) != record.source):
            raise ValueError(f"{harness}: development source must be a normalized absolute path")
    if request.revision is not None:
        if len(request.revision) != 40 or any(c not in "0123456789abcdef" for c in request.revision):
            raise ValueError(f"revision must be a full 40-character lowercase commit ID, got {request.revision!r}")
    return install, uninstall


class _Planner:
    def __init__(self, paths: Paths, manifest: Manifest, recognizers: tuple[Recognizer, ...],
                 directory_recognizers: tuple[DirectoryRecognizer, ...]) -> None:
        self.paths = paths
        self.home = paths.home
        self.recognizers = recognizers
        self.directory_recognizers = directory_recognizers
        self.owned: dict[Path, Entry] = {Path(e.destination): e for e in manifest.entries}
        self.harness_records = manifest.harnesses
        self.actions: list[Action] = []
        self.conflicts: list[Conflict] = []
        self.settings: dict[str, SettingsRequirements] = {}
        # Directory status below home: "ok", "missing", "blocked", or "adopt"
        # for a link a directory recognizer vouched for, with its verdict.
        self._directories: dict[Path, str] = {self.home: "ok"}
        self._adoptions: dict[Path, tuple[Observed, Adoptable]] = {}

    # ------------------------------------------------------------ harnesses

    def install(self, harness: str, revision: str | None, mode: HarnessRecord | None = None) -> HarnessRecord | None:
        record = mode or self.harness_records.get(harness) or HarnessRecord("stable")
        if record.mode == "development":
            source, root, active_text = Source("development", record.source), Path(record.source), record.source
        elif revision is None:
            self._conflict(NO_REVISION, harness, None, "no stable revision is installed or requested")
            return record
        else:
            source, root, active_text = Source("revision", revision), self.paths.version(revision), str(self.paths.current)

        try:
            layout = describe(harness, suite_root=root, active_root=self.paths.active_link(harness), home=self.home)
        except InventoryError as error:
            # An unavailable inventory never implies zero members: plan nothing, remove nothing.
            self._conflict(INVENTORY, harness, root, str(error))
            return record

        if layout.settings is not None:
            self.settings[harness] = layout.settings
        self._activation(harness, active_text)

        desired_directories = set(layout.real_directories)
        for entry in layout.entries:
            desired_directories.update(entry.real_ancestors)
        for directory in sorted(desired_directories, key=_depth_first):
            self._desired_directory(harness, directory, source)

        desired = {entry.destination for entry in layout.entries}
        for entry in layout.entries:
            self._desired_entry(entry, source)

        for owned in self._owned_by(harness):
            destination = Path(owned.destination)
            if destination in desired or (owned.entry_type == DIRECTORY and destination in desired_directories):
                continue
            self._stale(owned, reason="no longer in the source's membership")
        return record

    def uninstall(self, harness: str) -> None:
        active = self.paths.active_link(harness)
        observed = _observe(active)
        if observed.kind == "link":
            self._act(REMOVE_ACTIVATION, harness, active, observed)
        elif observed.kind != "missing":
            self._conflict(UNSAFE_PATH, harness, active, f"activation path holds a {observed.kind}, not a link")
        for owned in self._owned_by(harness):
            self._stale(owned, reason="harness uninstalled")

    def legacy(self, stale: StaleLink) -> None:
        """Remove a proven stale legacy link; report an unproven one and leave it."""
        harness, path = stale.harness, stale.path
        if path in self.owned or any(a.path == path for a in self.actions):
            return  # managed or desired: planned already
        parent = self._directory_status(harness, path.parent)
        if parent == "blocked":
            return
        observed = _observe(path)
        if not stale.proven:
            self._conflict(LEGACY_LINK, harness, path, f"left in place: {stale.evidence}")
        elif observed.kind != "link" or observed.link_text != stale.link_text:
            self._conflict(LEGACY_LINK, harness, path, "changed since legacy recognition; left in place")
        else:
            self._act(REMOVE_LINK, harness, path, observed, entry_type=None,
                      link_target=stale.link_text, reason=f"stale legacy link: {stale.evidence}")

    def current(self, harnesses: Sequence[str]) -> None:
        """`current` is replaced only while it is a link or absent; anything else is never touched."""
        observed = _observe(self.paths.current)
        if observed.kind not in ("missing", "link"):
            for harness in harnesses:
                self._conflict(UNSAFE_PATH, harness, self.paths.current,
                               f"the stable content link holds a {observed.kind}, not a link")

    # ------------------------------------------------------------- entries

    def _activation(self, harness: str, text: str) -> None:
        active = self.paths.active_link(harness)
        observed = _observe(active)
        if observed.kind == "link" and observed.link_text == text:
            self._act(KEEP, harness, active, observed, link_target=text)
        elif observed.kind in ("missing", "link"):
            self._act(SET_ACTIVATION, harness, active, observed, link_target=text)
        else:
            self._conflict(UNSAFE_PATH, harness, active, f"activation path holds a {observed.kind}, not a link")

    def _desired_directory(self, harness: str, directory: Path, source: Source) -> None:
        status = self._directory_status(harness, directory)
        owned = self.owned.get(directory)
        if status == "missing":
            record = Entry(str(directory), harness, DIRECTORY, None, None, source, "created")
            self._act(CREATE_DIRECTORY, harness, directory, MISSING, entry_type=DIRECTORY, record=record)
        elif status == "adopt":
            observed, verdict = self._adoptions[directory]
            record = Entry(str(directory), harness, DIRECTORY, None, None, source, "adopted")
            self._act(ADOPT_DIRECTORY, harness, directory, observed, entry_type=DIRECTORY,
                      record=record, reason=verdict.evidence)
        elif status == "ok":
            record = None
            if owned is not None and owned.entry_type == DIRECTORY:
                record = Entry(str(directory), harness, DIRECTORY, None, None, source, owned.origin)
            self._act(KEEP, harness, directory, Observed("directory"), entry_type=DIRECTORY, record=record)

    def _desired_entry(self, entry: DesiredEntry, source: Source) -> None:
        harness, path, text = entry.harness, entry.destination, str(entry.link_target)
        parent = self._directory_status(harness, path.parent)
        if parent == "blocked":
            return  # the ancestor's conflict covers it; nothing below a redirect is inspected
        observed = MISSING if parent in ("missing", "adopt") else _observe(path)
        owned = self.owned.get(path)

        def act(kind: str, origin: str, reason: str = "") -> None:
            record = Entry(str(path), harness, entry.entry_type, text, str(entry.source), source, origin)
            self._act(kind, harness, path, observed, entry_type=entry.entry_type,
                      link_target=text, record=record, reason=reason)

        origin = owned.origin if owned is not None else "created"
        if observed.kind == "missing":
            act(CREATE_LINK, origin)
        elif observed.kind == "unreadable":
            self._conflict(UNREADABLE, harness, path, "cannot be inspected")
        elif owned is not None and owned.entry_type in LINK_TYPES and observed.kind == "link":
            if observed.link_text == text:
                if _resolved_kind(path) == entry.entry_type:
                    act(KEEP, origin)
                else:
                    act(REPAIR_LINK, origin, "managed link does not resolve to its source")
            elif observed.link_text == owned.link_target:
                act(REPLACE_LINK, origin, f"managed link points at its recorded target {owned.link_target}")
            else:
                self._conflict(REDIRECTED_LINK, harness, path,
                               f"managed link was redirected to {observed.link_text}; "
                               f"expected {text} as recorded")
        else:
            verdict = self._recognize(entry, observed)
            if verdict is not None:
                act(ADOPT, "adopted", verdict.evidence)
            elif observed.kind == "link":
                detail = (f"link points at {observed.link_text} but is not recorded as suite-owned"
                          if observed.link_text != text else
                          "link matches the expected target but is not recorded as suite-owned")
                self._conflict(UNKNOWN_LINK, harness, path, detail)
            else:
                self._conflict(REAL_ENTRY, harness, path, f"a real {observed.kind} occupies a required path")

    def _stale(self, owned: Entry, reason: str) -> None:
        """An owned entry no longer desired: remove it only when it is verifiably still ours."""
        harness, path = owned.harness, Path(owned.destination)
        if not _is_below(path, self.home):
            self._conflict(UNSAFE_PATH, harness, path, "recorded destination is outside the home directory")
            return
        parent = self._directory_status(harness, path.parent)
        if parent == "blocked":
            return
        observed = MISSING if parent in ("missing", "adopt") else _observe(path)
        if observed.kind == "unreadable":
            self._conflict(UNREADABLE, harness, path, "cannot be inspected")
        elif observed.kind == "missing":
            self._act(RELEASE, harness, path, observed, entry_type=owned.entry_type, reason="already absent")
        elif owned.entry_type == DIRECTORY and observed.kind == "directory":
            self._act(REMOVE_DIRECTORY, harness, path, observed, entry_type=DIRECTORY,
                      reason=f"{reason}; kept if not empty")
        elif owned.entry_type in LINK_TYPES and observed.kind == "link" and observed.link_text == owned.link_target:
            self._act(REMOVE_LINK, harness, path, observed, entry_type=owned.entry_type,
                      link_target=owned.link_target, reason=reason)
        else:
            self._act(RELEASE, harness, path, observed, entry_type=owned.entry_type,
                      reason="changed since the suite wrote it; left in place")

    # ------------------------------------------------------------- helpers

    def _directory_status(self, harness: str, directory: Path) -> str:
        """Whether `directory` and every ancestor below home is a real directory.

        Inspects outermost first and stops at the first link or non-directory,
        so it never looks through a redirected ancestor.
        """
        if directory in self._directories:
            return self._directories[directory]
        if not _is_below(directory, self.home):
            self._conflict(UNSAFE_PATH, harness, directory, "is outside the home directory")
            self._directories[directory] = "blocked"
            return "blocked"
        parent = self._directory_status(harness, directory.parent)
        if parent != "ok":
            status = "blocked" if parent == "blocked" else "missing"
        else:
            observed = _observe(directory)
            if observed.kind == "directory":
                status = "ok"
            elif observed.kind == "missing":
                status = "missing"
            else:
                status = "blocked"
                verdict = self._recognize_directory(harness, directory, observed)
                if verdict is not None:
                    status = "adopt"
                    self._adoptions[directory] = (observed, verdict)
                elif observed.kind == "link":
                    self._conflict(REDIRECTED_ANCESTOR, harness, directory,
                                   f"must be a real directory but links to {observed.link_text}")
                elif observed.kind == "unreadable":
                    self._conflict(UNREADABLE, harness, directory, "cannot be inspected")
                else:
                    self._conflict(NOT_A_DIRECTORY, harness, directory,
                                   f"must be a real directory but is a {observed.kind}")
        self._directories[directory] = status
        return status

    def _recognize(self, entry: DesiredEntry, observed: Observed) -> Adoptable | None:
        for recognizer in self.recognizers:
            verdict = recognizer(entry, observed)
            if verdict is not None:
                return verdict
        return None

    def _recognize_directory(self, harness: str, directory: Path, observed: Observed) -> Adoptable | None:
        if observed.kind != "link" or directory in self.owned:
            return None
        for recognizer in self.directory_recognizers:
            verdict = recognizer(harness, directory, observed)
            if verdict is not None:
                return verdict
        return None

    def _owned_by(self, harness: str) -> list[Entry]:
        return sorted((e for e in self.owned.values() if e.harness == harness), key=lambda e: e.destination)

    def _act(self, kind: str, harness: str, path: Path, observed: Observed, **details: Any) -> None:
        self.actions.append(Action(kind, harness, path, observed, **details))

    def _conflict(self, kind: str, harness: str, path: Path | None, detail: str) -> None:
        conflict = Conflict(kind, harness, path, detail)
        if conflict not in self.conflicts:
            self.conflicts.append(conflict)


def _observe(path: Path) -> Observed:
    """`lstat` the path without following it; read the text of a link."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return MISSING
    except NotADirectoryError:
        return MISSING  # a parent is a file; the ancestor check reports it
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


def _resolved_kind(path: Path) -> str | None:
    """The entry type a suite link currently resolves to, or None when it dangles.

    Called only for links whose text is the suite's own activation path.
    """
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return None
    if stat.S_ISDIR(mode):
        return DIRECTORY_LINK
    if stat.S_ISREG(mode):
        return FILE_LINK
    return None


def _is_below(path: Path, home: Path) -> bool:
    return path != home and path.is_relative_to(home) and os.path.normpath(path) == str(path)


def _depth_first(path: Path) -> tuple[int, str]:
    return len(path.parts), str(path)


_PHASES = {
    SET_ACTIVATION: 0, REMOVE_ACTIVATION: 0, KEEP: 1,
    CREATE_DIRECTORY: 1, ADOPT_DIRECTORY: 1, REMOVE_LINK: 2, RELEASE: 2, REPLACE_LINK: 3, REPAIR_LINK: 3,
    ADOPT: 3, CREATE_LINK: 3, REMOVE_DIRECTORY: 4,
}


def _action_order(action: Action) -> tuple[Any, ...]:
    """Harness, then phase: activation, directories outermost first, removals,
    link writes, and finally directory removals deepest first."""
    depth = len(action.path.parts)
    if action.kind == REMOVE_DIRECTORY:
        depth = -depth
    phase = _PHASES[action.kind]
    if action.kind == KEEP and action.entry_type in LINK_TYPES:
        phase = 3
    elif action.kind == KEEP and action.entry_type is None:
        phase = 0
    return HARNESSES.index(action.harness), phase, depth if phase in (1, 4) else 0, str(action.path)


def _conflict_order(conflict: Conflict) -> tuple[Any, ...]:
    return HARNESSES.index(conflict.harness), str(conflict.path or ""), conflict.kind


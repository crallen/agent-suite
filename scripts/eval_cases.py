"""Eval cases: YAML loading, per-harness overrides, prompt adaptation,
filtering and case ids."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Sequence
from math import isfinite
from pathlib import Path
from typing import get_args

import yaml

from eval_assertions import assertion_problem
from eval_fixtures import named_fixture, reject_symlinks
from eval_harness import BehaviorCase, Case, Permission, RoutingCase
from eval_results import DEFAULT_BEHAVIOR_TIMEOUT, HARNESSES, SetupError

COMMON_KEYS = {"prompt", "fixture", "harnesses", "permissions", "overrides"}
CASE_KEYS = COMMON_KEYS | {"allowed_tools", "timeout", "stage", "assert"}
ROUTING_KEYS = COMMON_KEYS | {"expect", "any_of"}


def _native_prompt(prompt: str, harness: str, root: Path) -> str:
    """Translate standalone workflow tokens using the case suite's frontmatter."""
    source, target = ("/", "$") if harness == "codex" else ("$", "/")

    def translate(match: re.Match) -> str:
        name = match[1]
        path = root / "skills" / name / "SKILL.md"
        if path.is_file():
            parts = path.read_text().split("---", 2)
            if len(parts) == 3 and not parts[0].strip():
                metadata = yaml.safe_load(parts[1])
                if isinstance(metadata, dict) and metadata.get("disable-model-invocation") is True:
                    return target + name
        return match[0]

    token = re.escape(source) + r"([a-z][a-z0-9-]*)(?=$|\s|[.,!?;:)](?=\s|$))"
    return re.sub(r"(?<!\S)" + token, translate, prompt)


def _effective(data: dict, harness: str, where: str, root: Path, *, behavior: bool) -> dict | None:
    """Validate all applicable variants even when requesting just one."""
    names = data.get("harnesses", list(HARNESSES))
    if harness not in HARNESSES or not isinstance(names, list) or not names or not all(
            name in HARNESSES for name in names) or len(set(names)) != len(names):
        raise SetupError(f"{where}: invalid harnesses {names!r} for {harness}")
    overrides = data.get("overrides", {})
    if not isinstance(overrides, dict) or set(overrides) - set(names):
        raise SetupError(f"{where}: overrides must name applicable harnesses")
    profiles = get_args(Permission)
    profile = data.get("permissions", "read-only")
    if profile not in profiles:
        raise SetupError(f"{where}: invalid permissions {profile!r}")
    base_tools = data.get("allowed_tools", [])
    if not isinstance(base_tools, list) or not all(isinstance(t, str) and t for t in base_tools):
        raise SetupError(f"{where}: allowed_tools is a list of tool rules")
    selected = None
    for name in names:
        override = overrides.get(name, {})
        keys = {"prompt", "permissions"}
        if behavior:
            keys.add("assert")
            if name == "claude":
                keys.add("allowed_tools")
        if not isinstance(override, dict) or set(override) - keys:
            raise SetupError(f"{where}: invalid {name} override, expected keys {sorted(keys)}")
        permissions = override.get("permissions", profile)
        if permissions not in profiles or profiles.index(permissions) > profiles.index(profile):
            raise SetupError(f"{where}: invalid or expanded {name} permissions")
        prompt = override.get("prompt", data["prompt"])
        if not isinstance(prompt, str) or not prompt.strip():
            raise SetupError(f"{where}: needs a {name} prompt")
        effective = dict(prompt=prompt, permissions=permissions)
        if behavior:
            shared, extra = data.get("assert", []), override.get("assert", [])
            if not isinstance(shared, list) or not isinstance(extra, list) or not (shared or extra):
                raise SetupError(f"{where}: assert needs at least one assertion for {name}")
            for assertion in shared + extra:
                if problem := assertion_problem(assertion):
                    raise SetupError(f"{where}: {problem} ({name})")
            tools = override.get("allowed_tools", base_tools)
            if not isinstance(tools, list) or not all(isinstance(t, str) and t for t in tools):
                raise SetupError(f"{where}: allowed_tools is a list of tool rules")
            if "allowed_tools" in data and set(tools) - set(base_tools):
                raise SetupError(f"{where}: {name} override expands allowed_tools")
            grants = tuple(tools) if name == "claude" else ()
            if name == "claude" and "allowed_tools" not in data and "allowed_tools" not in override:
                grants = None
            effective.update(asserts=tuple(shared + extra), allowed_tools=grants)
        if name == harness:
            if "prompt" not in override:
                effective["prompt"] = _native_prompt(prompt, harness, root)
            selected = effective
    return selected


def _load_yaml(path: Path, where: str) -> object:
    try:
        return yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as err:
        raise SetupError(f"{where}: cannot load {path}: {err}") from None


def routing_ids(keys: Sequence[str]) -> list[str]:
    """`routing/<key>` per entry; a key used more than once is numbered on
    every use, in file order (`routing/none-1`, `routing/none-2`)."""
    total = {key: keys.count(key) for key in keys}
    seen: dict[str, int] = {}
    ids = []
    for key in keys:
        if total[key] == 1:
            ids.append(f"routing/{key}")
        else:
            seen[key] = seen.get(key, 0) + 1
            ids.append(f"routing/{key}-{seen[key]}")
    return ids


def load_routing(path: Path, harness: str = "claude") -> list[RoutingCase]:
    """Load applicable routing cases. Number duplicate targets before filtering."""
    if harness not in HARNESSES:
        raise SetupError(f"unknown harness {harness!r}")
    entries = _load_yaml(path, "evals/routing.yaml")
    if not isinstance(entries, list):
        raise SetupError("evals/routing.yaml: expected a list of entries")
    parsed = []
    fixtures = []
    variants = []
    for n, entry in enumerate(entries, 1):
        where = f"evals/routing.yaml entry {n}"
        if not isinstance(entry, dict) or not isinstance(entry.get("prompt"), str):
            raise SetupError(f"{where}: needs a prompt")
        if unknown := sorted(set(entry) - ROUTING_KEYS, key=str):
            raise SetupError(f"{where}: unknown keys {unknown}")
        if ("expect" in entry) == ("any_of" in entry):
            raise SetupError(f"{where}: needs exactly one of expect or any_of")
        if "expect" in entry:
            expect = entry["expect"]
            if not isinstance(expect, str) or not expect:
                raise SetupError(f"{where}: expect names a skill, an agent, or none")
            parsed.append((expect, frozenset() if expect == "none" else frozenset({expect})))
        else:
            members = entry["any_of"]
            if not isinstance(members, list) or not members or not all(
                isinstance(m, str) and m for m in members
            ):
                raise SetupError(f"{where}: any_of is a non-empty list of names")
            parsed.append((members[0], frozenset(members)))
        variants.append(_effective(entry, harness, where, path.parent.parent, behavior=False))
        fixtures.append(named_fixture(path.parent, entry["fixture"], where)
                        if "fixture" in entry else None)
    ids = routing_ids([key for key, _ in parsed])
    return [
        RoutingCase(id=case_id, targets=targets, fixture=fixture, **variant)
        for case_id, variant, (_, targets), fixture in zip(ids, variants, parsed, fixtures)
        if variant is not None
    ]


def load_behavior(case_dir: Path, harness: str = "claude") -> BehaviorCase | None:
    """Return the effective behavior case, or None for an excluded harness."""
    case_id = f"behavior/{case_dir.name}"
    data = _load_yaml(case_dir / "case.yaml", case_id)
    if not isinstance(data, dict) or not isinstance(data.get("prompt"), str):
        raise SetupError(f"{case_id}: case.yaml needs a prompt")
    if unknown := sorted(set(data) - CASE_KEYS, key=str):
        raise SetupError(f"{case_id}: unknown case.yaml keys {unknown}")
    variant = _effective(data, harness, case_id, case_dir.parents[2], behavior=True)
    timeout = data.get("timeout", DEFAULT_BEHAVIOR_TIMEOUT)
    if type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0:
        raise SetupError(f"{case_id}: timeout must be a positive number")
    if not isinstance(data.get("stage", False), bool):
        raise SetupError(f"{case_id}: stage must be a boolean")
    fixture = case_dir / "fixture"
    if fixture.is_symlink():
        raise SetupError(f"{case_id}: fixture/ is a symlink")
    if "fixture" in data:
        if fixture.exists():
            raise SetupError(f"{case_id}: takes a fixture: key or a fixture/ directory, not both")
        fixture = named_fixture(case_dir.parent.parent, data["fixture"], case_id)
    elif fixture.exists() and not (fixture / "before").is_dir():
        raise SetupError(f"{case_id}: fixture/ needs a before/ directory")
    elif fixture.is_dir():
        reject_symlinks(fixture, case_id)
    if variant is None:
        return None
    return BehaviorCase(
        id=case_id,
        **variant,
        timeout=float(timeout),
        stage=data.get("stage", False),
        fixture=fixture if fixture.is_dir() else None,
    )


def load_cases(root: Path, harness: str = "claude") -> list[Case]:
    """Load effective cases for one harness, omitting exclusions after numbering.
    Call once per harness and join by id for coverage. Shared assertions precede
    override assertions. Only Claude receives allowed_tools. Overrides may narrow
    permissions and tool lists. An explicit prompt override is used verbatim."""
    evals = root / "evals"
    cases: list[Case] = list(load_routing(evals / "routing.yaml", harness))
    behavior = evals / "behavior"
    if behavior.is_dir():
        for directory in sorted(behavior.iterdir()):
            if (directory / "case.yaml").is_file():
                case = load_behavior(directory, harness)
                if case is not None:
                    cases.append(case)
    return cases


def select(cases: Sequence[Case], pattern: str | None) -> list[Case]:
    """The cases whose id matches the --only glob; all of them for None."""
    if pattern is None:
        return list(cases)
    chosen = [c for c in cases if fnmatch.fnmatchcase(c.id, pattern)]
    if not chosen:
        raise SetupError(
            f"--only {pattern!r} matches no case. Ids look like routing/why, "
            "routing/none-1, or behavior/commit-conventions."
        )
    return chosen

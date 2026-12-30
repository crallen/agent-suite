"""Compare the checked-in coverage decisions with both effective case sets."""

import warnings
from pathlib import Path
from typing import get_args

import yaml

from eval_claude import ClaudeHarness
from eval_codex import CodexHarness
from eval_harness import (
    ActionKind, BehaviorCase, Case, Configuration, Harness, Options, RoutingCase,
    UnsupportedAssertion,
)


class _InventoryLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"coverage.yaml: duplicate decision at {node.start_mark}")
        return mapping


def _check_support(root: Path, adapter: Harness, case: Case) -> None:
    # Check permissions offline, without resolving installed executables or credentials.
    if isinstance(adapter, ClaudeHarness):
        adapter.check_permissions(case)
    else:
        adapter.command(case, Configuration(root, root, root),
                        Options(auth={"CODEX_API_KEY": "offline"}))
    caps = adapter.capabilities
    if isinstance(case, RoutingCase):
        if not case.targets:
            caps.require_negative_routing()
        elif any((root / "skills" / name / "SKILL.md").is_file() for name in case.targets):
            caps.require("skill_load")
        else:
            caps.require("agent_start")
        return

    for assertion in case.asserts:
        [(kind, spec)] = assertion.items()
        if kind == "final_text" or (kind == "prose" and spec["source"] == "final_text"):
            caps.require("final_response")
        elif kind == "action_called":
            caps.require(spec.partition(":")[0])
        elif kind == "action_not_called":
            caps.require(*(matcher.partition(":")[0] for matcher in spec))
        elif kind == "order" and spec["first"].partition(":")[0] in get_args(ActionKind):
            caps.require(*(matcher.partition(":")[0] for matcher in spec.values()))
        elif kind in ("order", "tool_not_called") and not caps.native_tools:
            raise UnsupportedAssertion(f"{kind} requires native tool evidence")


def _classification(variants: dict[str, Case]) -> str:
    if len(variants) == 1:
        return "harness-specific"
    first, second = variants.values()
    if first.prompt != second.prompt or first.permissions != second.permissions:
        return "adapted"
    if isinstance(first, BehaviorCase) and first.asserts != second.asserts:
        return "adapted"
    return "portable"


def _reason(decision: object, expected: str, where: str) -> str:
    if not isinstance(decision, dict) or set(decision) != {expected}:
        raise ValueError(f"{where}: expected {expected} with a reason")
    reason = decision[expected]
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"{where}: {expected} requires a reason")
    return reason


def validate_coverage(root: Path, cases: dict[str, list[Case]]) -> dict[str, dict[str, str]]:
    """Return excluded and unsupported IDs with reasons, indexed by harness."""
    path = root / "evals/coverage.yaml"
    try:
        inventory = yaml.load(path.read_text(), Loader=_InventoryLoader)
    except (OSError, yaml.YAMLError) as err:
        raise ValueError(f"Cannot load {path}: {err}") from err
    adapters = {"claude": ClaudeHarness(), "codex": CodexHarness()}
    if cases.keys() != adapters.keys() or not isinstance(inventory, dict):
        raise ValueError("coverage.yaml requires case decisions for claude and codex")
    by_id: dict[str, dict[str, Case]] = {}
    for name, effective in cases.items():
        for case in effective:
            variants = by_id.setdefault(case.id, {})
            if name in variants:
                raise ValueError(f"Duplicate {name} case {case.id}")
            variants[name] = case
    if inventory.keys() != by_id.keys():
        raise ValueError(f"coverage.yaml missing or stale IDs: {inventory.keys() ^ by_id.keys()}")

    gaps = {name: {} for name in adapters}
    for key, variants in by_id.items():
        row = inventory[key]
        if not isinstance(row, dict) or row.keys() != adapters.keys():
            raise ValueError(f"coverage.yaml {key}: expected claude and codex")
        for name, adapter in adapters.items():
            where = f"coverage.yaml {key} {name}"
            decision = row[name]
            if name not in variants:
                gaps[name][key] = _reason(decision, "n/a", where)
                continue
            try:
                _check_support(root, adapter, variants[name])
            except UnsupportedAssertion as err:
                if not isinstance(decision, dict) or "unsupported" not in decision:
                    raise ValueError(f"{where}: unexpected coverage loss: {err}") from err
                gaps[name][key] = _reason(decision, "unsupported", where)
                continue
            expected = _classification(variants)
            if isinstance(decision, dict) and "unsupported" in decision:
                _reason(decision, "unsupported", where)
                warnings.warn(f"{where}: coverage improved, now {expected}")
            elif decision != expected:
                raise ValueError(f"{where}: supported, expected {expected}")
    return gaps

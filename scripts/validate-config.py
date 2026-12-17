#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Validate the suite and its three platform views for integrity and parity.

Checks that identifiers match filenames, that every cross-reference resolves
(agent -> skill, skill -> agent, skill -> reference file), that the index
documents (one per platform under platforms/) neither name
artifacts that don't exist nor omit ones that do, and that the shared skills
are symlinked to their canonical top-level source.

    scripts/validate-config.py          list every check and what it covered
    scripts/validate-config.py -q       print only failures and the summary

Runs under uv, which supplies PyYAML from the inline script metadata above.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(
    subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
)

# The repo root holds the skills every platform draws from. Each platform under
# platforms/ contributes its own index document, its own agent roster, and
# whatever else that harness needs in its own shape.
CORE = ROOT
CLAUDE = ROOT / "platforms/claude"
CODEX = ROOT / "platforms/codex"
ANTIGRAVITY = ROOT / "platforms/antigravity"

# Agent identifiers provided by the harness, so no file backs them.
BUILTIN_AGENTS = {"Explore", "general-purpose", "Plan"}

# Tool names from the Claude Code tools reference, checked 2026-09-22. MCP tools
# are matched by their mcp__ prefix instead.
KNOWN_TOOLS = {
    "Agent", "Artifact", "AskUserQuestion", "Bash", "CronCreate", "CronDelete",
    "CronList", "Edit", "EndConversation", "EnterPlanMode", "EnterWorktree",
    "ExitPlanMode", "ExitWorktree", "Glob", "Grep", "ListAgents",
    "ListMcpResourcesTool", "LSP", "Monitor", "NotebookEdit", "PowerShell",
    "PushNotification", "Read", "ReadMcpResourceTool", "RemoteTrigger",
    "ReportFindings", "ScheduleWakeup", "SendFeedback", "SendMessage",
    "SendUserFile", "ShareOnboardingGuide", "Skill", "SubagentHandback",
    "TaskCreate", "TaskGet", "TaskList", "TaskOutput", "TaskStop", "TaskUpdate",
    "TodoWrite", "ToolSearch", "WaitForMcpServers", "WebFetch", "WebSearch",
    "Workflow", "Write",
}

# Claude Code accepts only these names for an agent's color; hex is rejected.
CLAUDE_COLORS = {"red", "blue", "green", "yellow", "purple", "orange", "pink", "cyan"}

# Frontmatter keys each artifact type may carry, from the harness references.
ALLOWED_KEYS = {
    "claude agent": {
        "name", "description", "tools", "disallowedTools", "model", "permissionMode",
        "maxTurns", "skills", "mcpServers", "hooks", "memory", "background",
        "omitClaudeMd", "effort", "isolation", "color", "initialPrompt", "experimental",
    },
    "skill": {
        "name", "description", "argument-hint", "disable-model-invocation",
        "user-invocable", "allowed-tools", "model", "effort", "context", "agent",
        "hooks", "license", "metadata",
    },
}

problems: list[str] = []


def fail(msg: str) -> None:
    problems.append(msg)


def rel(p: Path) -> str:
    return str(p.relative_to(ROOT))


def split_frontmatter(path: Path) -> tuple[str | None, str]:
    text = path.read_text()
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---", 4)
    if end == -1:
        return None, text
    return text[4:end], text[end + 4:]


def parse_frontmatter(path: Path) -> dict | None:
    """Return the frontmatter as a dict, or None when it can't be parsed."""
    raw, _ = split_frontmatter(path)
    if raw is None:
        fail(f"{rel(path)}: no frontmatter block")
        return None
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        fail(f"{rel(path)}: invalid YAML frontmatter — {str(e).splitlines()[0]}")
        return None
    if not isinstance(data, dict):
        fail(f"{rel(path)}: frontmatter parsed as {type(data).__name__}, not a mapping")
        return None
    return data


# ---------------------------------------------------------------- inventories

def skill_dirs(root: Path) -> dict[str, dict]:
    out = {}
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        f = d / "SKILL.md"
        if d.is_dir() and f.is_file():
            out[d.name] = parse_frontmatter(f) or {}
    return out


def md_files(directory: Path) -> dict[str, dict]:
    out = {}
    if directory.is_dir():
        for f in sorted(directory.glob("*.md")):
            out[f.stem] = parse_frontmatter(f) or {}
    return out


C_SKILLS = skill_dirs(CORE / "skills")
X_SKILLS = skill_dirs(CODEX / "skills")
A_SKILLS = skill_dirs(ANTIGRAVITY / "skills")
C_AGENTS = md_files(CLAUDE / "agents")


# -------------------------------------------------------------------- checks

def check_descriptions() -> str:
    n = 0
    for label, inv in (("claude skill", C_SKILLS), ("claude agent", C_AGENTS)):
        for name, fm in inv.items():
            n += 1
            if not fm.get("description"):
                fail(f"{label} '{name}': missing a description")
    return f"{n} artifacts carry a description"


def check_identifiers() -> str:
    for name, fm in C_AGENTS.items():
        if fm.get("name") and fm["name"] != name:
            fail(f"claude agent '{name}.md': name: is '{fm['name']}', must match the filename")
        if not fm.get("name"):
            fail(f"claude agent '{name}.md': missing required name: key")
    for label, inv in (("skill", C_SKILLS), ("codex skill", X_SKILLS),
                       ("antigravity skill", A_SKILLS)):
        for name, fm in inv.items():
            if fm.get("name") != name:
                fail(f"{label} '{name}': name: is {fm.get('name')!r}, "
                     f"must match the directory")
    return (f"{len(C_AGENTS)} agent files, {len(C_SKILLS)} skill dirs, "
            f"{len(X_SKILLS)} codex + {len(A_SKILLS)} antigravity dirs match their identifiers")


def check_agent_skill_refs() -> str:
    n = 0
    for name, fm in C_AGENTS.items():
        for s in fm.get("skills") or []:
            n += 1
            if s not in C_SKILLS:
                fail(f"claude agent '{name}' preloads unknown skill '{s}'")
            elif C_SKILLS[s].get("disable-model-invocation") is True:
                fail(f"claude agent '{name}' preloads '{s}', which sets "
                     f"disable-model-invocation — workflow skills cannot be preloaded")
    return f"{n} preload refs across {len(C_AGENTS)} claude agents resolve and are preloadable"


def check_skill_agent_refs() -> str:
    """Every skill that routes with agent: names a real Claude agent."""
    routed = 0
    for name, fm in C_SKILLS.items():
        a = fm.get("agent")
        if not a:
            continue
        routed += 1
        if a not in C_AGENTS and a not in BUILTIN_AGENTS:
            fail(f"skill '{name}' routes to unknown agent '{a}'")
    return f"{routed} skills name an agent, all resolving"


def check_explicit_only() -> str:
    """A skill is explicit-only on Claude exactly when it is on Codex.

    Claude reads disable-model-invocation: true from the frontmatter; Codex reads
    policy.allow_implicit_invocation: false from agents/openai.yaml. A workflow
    skill linked to Codex without the policy would be started by the model there.
    A skill that is not linked to Codex needs no policy file, and one that sets the
    policy without the frontmatter key is explicit-only on one harness only.
    """
    n = 0
    for name, fm in C_SKILLS.items():
        policy_file = CORE / "skills" / name / "agents" / "openai.yaml"
        implicit = True
        if policy_file.is_file():
            try:
                data = yaml.safe_load(policy_file.read_text()) or {}
            except yaml.YAMLError as e:
                fail(f"{rel(policy_file)}: invalid YAML — {str(e).splitlines()[0]}")
                continue
            policy = data.get("policy") if isinstance(data, dict) else None
            if not isinstance(policy, dict):
                fail(f"{rel(policy_file)}: needs a policy: mapping")
                continue
            implicit = policy.get("allow_implicit_invocation", True)
        explicit = fm.get("disable-model-invocation") is True
        if explicit:
            n += 1
        if explicit and name in X_SKILLS and implicit is not False:
            fail(f"skill '{name}': disable-model-invocation is true but {rel(policy_file)} "
                 f"does not set policy.allow_implicit_invocation: false, so Codex would "
                 f"start it on its own")
        if not explicit and implicit is False:
            fail(f"skill '{name}': {rel(policy_file)} makes it explicit-only on Codex, "
                 f"but it lacks disable-model-invocation: true for Claude")
    return f"{n} explicit-only skills agree between Claude frontmatter and Codex policy"


def check_frontmatter_keys() -> str:
    """Every key is one the harness reads, and every tool name is a real tool."""
    n_keys = n_tools = 0
    inventories = (("claude agent", C_AGENTS), ("skill", C_SKILLS))
    for label, inv in inventories:
        allowed = ALLOWED_KEYS[label]
        for name, fm in inv.items():
            for key in fm:
                n_keys += 1
                if key not in allowed:
                    fail(f"{label} '{name}': unknown frontmatter key '{key}'")
            for field in ("tools", "disallowedTools"):
                value = fm.get(field)
                if not isinstance(value, str):
                    continue
                for tool in (x.strip() for x in value.split(",") if x.strip()):
                    n_tools += 1
                    if tool not in KNOWN_TOOLS and not tool.startswith("mcp__"):
                        fail(f"{label} '{name}': {field} names unknown tool '{tool}'")
    return f"{n_keys} keys across two artifact types are known; {n_tools} tool names resolve"


def check_colors() -> str:
    """Claude colors come from the fixed palette and are unique.

    Uniqueness on Claude downgrades to a warning once the roster outgrows the
    eight-name palette, since a collision is then unavoidable.
    """
    seen: dict[str, str] = {}
    for name, fm in C_AGENTS.items():
        color = fm.get("color")
        if color is None:
            continue
        if color not in CLAUDE_COLORS:
            fail(f"claude agent '{name}': color '{color}' is not one of {sorted(CLAUDE_COLORS)}")
            continue
        if color in seen:
            msg = f"claude agent '{name}': color '{color}' already used by '{seen[color]}'"
            if len(C_AGENTS) > len(CLAUDE_COLORS):
                print(f"  warn  {msg} (roster exceeds the palette)")
            else:
                fail(msg)
        seen[color] = name
    return f"{len(seen)} claude agent colors are valid and unique"


def check_injection_lines() -> str:
    """No skill or agent body starts a line with a shell injection.

    Claude Code runs a !`...` line when it loads the file, and every other harness
    ships it as a dead literal, so a shared body says it as a first step instead.
    """
    n = 0
    roots = (CORE / "skills", CLAUDE / "agents")
    for root in roots:
        for f in sorted(root.rglob("*.md")):
            n += 1
            in_fence = False
            for i, line in enumerate(f.read_text().splitlines(), 1):
                if line.startswith("```"):
                    in_fence = not in_fence
                elif not in_fence and line.startswith("!`"):
                    fail(f"{rel(f)}:{i}: bare injection line outside a code fence")
    return f"{n} skill and agent files carry no bare injection lines"


def check_skill_placeholders() -> str:
    """No SKILL.md carries an argument placeholder.

    Claude Code substitutes $ARGUMENTS and $N in a skill body when it loads, so a
    skill that mentions one, even inside inline code, reaches the agent with the
    token erased. Reference files are read from disk and are not substituted.
    """
    pat = re.compile(r"\$ARGUMENTS\b|\$\d+\b")
    n = 0
    for f in sorted((CORE / "skills").glob("*/SKILL.md")):
        n += 1
        for i, line in enumerate(f.read_text().splitlines(), 1):
            m = pat.search(line)
            if m:
                fail(f"{rel(f)}:{i}: argument placeholder {m.group(0)} is substituted "
                     f"away when the skill loads; say it in words")
    return f"{n} SKILL.md files carry no argument placeholders"


def check_file_trees() -> str:
    """No tracked doc outside evals/ draws a file tree.

    A tree copies what `ls` already shows and goes stale on the next rename;
    doc-templates says to describe directory roles instead. Eval fixtures are
    exempt because they are sample repos, not the suite's own docs.
    """
    pat = re.compile("[\u251c\u2514]\u2500\u2500")
    files = subprocess.run(
        ["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    n = 0
    for name in files:
        if name.startswith("evals/"):
            continue
        f = ROOT / name
        if not f.is_file():
            continue
        n += 1
        for i, line in enumerate(f.read_text().splitlines(), 1):
            if pat.search(line):
                fail(f"{name}:{i}: file tree; describe directory roles instead")
                break
    return f"{n} docs carry no file trees"


def check_reference_pointers() -> str:
    n_files = n_ptr = n_link = 0
    pat_scoped = re.compile(r"\b([a-z][a-z0-9-]*)/reference/([a-z0-9-]+\.md)\b")
    pat_link = re.compile(r"\]\(([A-Za-z0-9_./-]+\.md)\)")
    for root in (CORE / "skills", ANTIGRAVITY / "skills"):
        for f in sorted(root.rglob("*.md")):
            text = f.read_text()
            n_files += 1
            for skill, fname in set(pat_scoped.findall(text)):
                n_ptr += 1
                if not (root / skill / "reference" / fname).is_file():
                    fail(f"{rel(f)}: pointer to missing {skill}/reference/{fname}")
            for target in set(pat_link.findall(text)):
                if target.startswith(("http", "/")):
                    continue
                n_link += 1
                if not (f.parent / target).resolve().is_file():
                    fail(f"{rel(f)}: markdown link to missing {target}")
    return f"{n_ptr} reference pointers + {n_link} markdown links across {n_files} files resolve"


def check_chain_targets() -> str:
    """Every declared chain names a workflow skill that exists wherever its declarer does.

    A skill declares a chain with the fixed phrase "run the `<name>` workflow", or
    the list form "run the `a`, `b`, and `c` workflows". The phrase may wrap
    across lines, so the whole body is matched rather than line by line.
    """
    pat = re.compile(r"\brun the\s+((?:`[a-z0-9-]+`(?:,?\s+and\s+|,\s*)?)+)\s*workflows?\b")
    name_pat = re.compile(r"`([a-z0-9-]+)`")
    platforms = (CODEX / "skills", ANTIGRAVITY / "skills")

    def linked(root: Path, name: str) -> bool:
        return (root / name).is_symlink() or (root / name).exists()

    n = 0
    for f in sorted((CORE / "skills").glob("*/SKILL.md")):
        declarer = f.parent.name
        text = f.read_text()
        for m in pat.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            for target in name_pat.findall(m.group(1)):
                n += 1
                where = f"{rel(f)}:{line}: chain target `{target}`"
                if target not in C_SKILLS:
                    fail(f"{where} has no skills/{target}/SKILL.md")
                    continue
                if C_SKILLS[target].get("disable-model-invocation") is not True:
                    fail(f"{where} is not a workflow skill "
                         f"(needs disable-model-invocation: true)")
                for root in platforms:
                    if linked(root, declarer) and not linked(root, target):
                        fail(f"{where} is not linked at {rel(root / target)}, "
                             f"though {declarer} is")
    return f"{n} declared chain target(s) are workflow skills linked wherever their declarer is"


def index_tokens(path: Path) -> tuple[set[str], set[str], set[str]]:
    """Backticked first-column identifiers, split into (skills, agents, invoked).

    `invoked` holds `/name` tokens, a skill the user invokes by name.
    """
    skills, agents, invoked = set(), set(), set()
    for line in path.read_text().splitlines():
        m = re.match(r"^\|\s*`([^`]+)`\s*\|", line)
        if not m:
            continue
        tok = m.group(1).strip()
        if tok.startswith("@"):
            agents.add(tok[1:])
        elif tok.startswith("/"):
            invoked.add(tok[1:].split()[0])
        else:
            skills.add(tok.split()[0])
    return skills, agents, invoked


def check_index(index: Path, skills: dict, agents: dict,
                require_mentions: bool = True) -> str:
    """Every name an index lists exists, and everything it must mention is mentioned.

    A `/name` token resolves to a skill, invoked by that name. An explicit-only skill must be mentioned even when skill
    mentions are otherwise not required: Claude and Codex hide it from the model,
    and Antigravity, with no explicit-only key, relies on its index to list it.
    """
    named_s, named_a, named_c = index_tokens(index)
    for s in sorted(named_s):
        if s not in skills:
            fail(f"{rel(index)}: lists skill '{s}', which does not exist")
    for a in sorted(named_a):
        if a not in agents and a not in BUILTIN_AGENTS:
            fail(f"{rel(index)}: lists agent '{a}', which does not exist")
    for c in sorted(named_c):
        if c not in skills:
            fail(f"{rel(index)}: lists '/{c}', which is not a skill")

    # Existence -> mention, as a backticked token: `name`, `/name args`, `@name`,
    # or `$name` (Codex). A substring test let 'why' match inside any word.
    text = index.read_text()

    def mentioned(name: str) -> bool:
        return re.search(r"`[/@$]?" + re.escape(name) + r"(?:\s[^`]*)?`", text) is not None

    # Claude Code injects the skill and agent listings itself, so its index only
    # has to mention the explicit-only skills the harness hides from the model.
    for s in sorted(skills if require_mentions else {}):
        if not mentioned(s):
            fail(f"{rel(index)}: skill '{s}' exists but is never mentioned")
    for a in sorted(agents if require_mentions else {}):
        if not mentioned(a):
            fail(f"{rel(index)}: agent '{a}' exists but is never mentioned")
    explicit = {n for n, fm in skills.items() if fm.get("disable-model-invocation") is True}
    for s in sorted(explicit):
        if not mentioned(s):
            fail(f"{rel(index)}: explicit-only skill '{s}' exists but is never mentioned")
    on_disk = (f"{len(skills)}/{len(agents)} skills/agents on disk all mentioned"
               if require_mentions else
               f"{len(explicit)} explicit-only skills on disk all mentioned")
    return (f"{len(named_s)} skills, {len(named_a)} agents, {len(named_c)} /names "
            f"listed all exist; {on_disk}")


def check_countable_claims(index: Path, skills: dict, root: Path) -> str:
    """Catch index prose stating a phase count or range the skill contradicts."""
    n = 0
    for line in index.read_text().splitlines():
        m = re.match(r"^\|\s*`([a-z][a-z0-9-]*)`\s*\|(.*)$", line)
        if not m:
            continue
        name, desc = m.group(1), m.group(2)
        if name not in skills:
            continue
        body = (root / name / "SKILL.md").read_text()
        actual = {int(x) for x in re.findall(r"^##\s+Phase\s+(\d+)", body, re.M)}
        if not actual:
            continue

        claimed = {int(x) for x in re.findall(r"\bPhase\s+(\d+)", desc)}
        for lo, hi in re.findall(r"\bphases\s+(\d+)\s*[\u2013\u2014-]\s*(\d+)", desc, re.I):
            claimed |= set(range(int(lo), int(hi) + 1))
        total = re.search(r"(\d+)[- ]phase\b", desc)

        if total and int(total.group(1)) != len(actual):
            fail(f"{rel(index)}: describes '{name}' as {total.group(1)}-phase, "
                 f"but the skill defines {len(actual)} phases")
        if not claimed <= actual:
            fail(f"{rel(index)}: describes '{name}' as having phase(s) "
                 f"{sorted(claimed - actual)}, which the skill does not define")
        if claimed or total:
            n += 1
    return f"{n} phase claim(s) in {rel(index)} match their skill's headings"


def check_shared_links() -> str:
    """Every platform skill dir is a symlink into the canonical skills/ tree.

    The platforms used to hold generated copies kept in step by a sync script.
    They are now symlinks, so drift is impossible by construction — what can
    still break is a dangling link, or a real directory that quietly forked.
    """
    n = 0
    for root, hand_maintained in ((CODEX / "skills", set()),
                                  (ANTIGRAVITY / "skills", set())):
        if not root.is_dir():
            continue
        for d in sorted(root.iterdir()):
            if not (d.is_dir() or d.is_symlink()):
                continue
            if d.name in hand_maintained:
                if d.is_symlink():
                    fail(f"{rel(d)}: is a symlink but is meant to be hand-maintained")
                continue
            if not d.is_symlink():
                fail(f"{rel(d)}: is a real directory — it should be a symlink into skills/")
                continue
            target = d.resolve()
            if not target.is_dir():
                fail(f"{rel(d)}: dangling symlink -> {os.readlink(d)}")
            elif target.parent != (ROOT / "skills").resolve():
                fail(f"{rel(d)}: resolves outside skills/ -> {target}")
            else:
                n += 1
    return f"{n} platform skill dirs symlink into the canonical skills/ tree"


def check_antigravity_hooks() -> str:
    """Antigravity hooks.json is valid, its scripts exist, and its guards match Claude's deny list."""
    hooks_path = ANTIGRAVITY / "hooks.json"
    if not hooks_path.is_file():
        return "antigravity hooks.json absent"
    try:
        hooks_cfg = json.loads(hooks_path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        fail(f"{rel(hooks_path)}: invalid JSON — {e}")
        return ""

    # Verify every relative ./hooks/... script referenced in hooks.json exists.
    n_handlers = 0
    for name, spec in hooks_cfg.items():
        if not isinstance(spec, dict):
            fail(f"{rel(hooks_path)}: hook '{name}' must be a JSON object")
            continue
        for event, entries in spec.items():
            if event == "enabled" or not isinstance(entries, list):
                continue
            for entry in entries:
                handlers = entry.get("hooks", []) if isinstance(entry, dict) and "hooks" in entry else [entry]
                for h in handlers:
                    if not isinstance(h, dict):
                        continue
                    cmd = h.get("command", "")
                    if not cmd:
                        fail(f"{rel(hooks_path)}: hook '{name}' ({event}) missing command")
                        continue
                    n_handlers += 1
                    for m in re.findall(r"\./hooks/[A-Za-z0-9_.-]+", cmd):
                        script = ANTIGRAVITY / m[2:]
                        if not script.is_file():
                            fail(f"{rel(hooks_path)}: hook '{name}' references missing {rel(script)}")

    guard_path = ANTIGRAVITY / "hooks/guard.py"
    if not guard_path.is_file():
        fail(f"{rel(guard_path)}: missing guard script")
        return ""
    mod_spec = importlib.util.spec_from_file_location("antigravity_guard", guard_path)
    if mod_spec is None or mod_spec.loader is None:
        fail(f"{rel(guard_path)}: could not load module")
        return ""
    guard = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(guard)

    # Every Read(...) deny rule in Claude's settings.json.example must be denied here too.
    seed = json.loads((CLAUDE / "settings.json.example").read_text())
    deny_rules = seed.get("permissions", {}).get("deny", [])
    n_rules = 0
    for rule in deny_rules:
        m = re.fullmatch(r"Read\((.+)\)", rule)
        if not m:
            continue
        n_rules += 1
        pat = m.group(1)
        sample = (pat
                  .replace("**/", "/repo/sub/")
                  .replace("./", "/repo/")
                  .replace("/**", "/db.key")
                  .replace("*", "foo"))
        res = guard.check_secrets({"toolCall": {"args": {"Path": sample}}})
        if not res or res.get("decision") != "deny":
            fail(f"{rel(guard_path)}: failed to deny Claude rule {rule!r} (sample {sample!r})")

    # Safe paths must pass through unchanged (None -> empty stdout).
    for safe in ("/repo/.env.example", "/repo/README.md", "/repo/src/app.py"):
        res = guard.check_secrets({"toolCall": {"args": {"Path": safe}}})
        if res is not None:
            fail(f"{rel(guard_path)}: falsely blocked safe path {safe!r} with {res!r}")

    # File-tree guard must deny Markdown trees across both ACP and IDE arg shapes,
    # and allow normal Markdown and non-Markdown files.
    tree = "\u251c\u2500\u2500 src/"
    for args in (
        {"Path": "/repo/README.md", "Content": tree},
        {"Path": "/repo/docs/guide.mdx", "Replacement": tree},
        {"TargetFile": "/repo/README.markdown", "CodeContent": tree},
        {"TargetFile": "/repo/README.md", "ReplacementContent": tree},
        {"TargetFile": "/repo/README.md", "ReplacementChunks": [{"ReplacementContent": tree}]},
    ):
        res = guard.check_file_trees({"toolCall": {"args": args}})
        if not res or res.get("decision") != "deny":
            fail(f"{rel(guard_path)}: failed to deny Markdown file tree for {args!r}")

    for args in (
        {"Path": "/repo/README.md", "Content": "# Clean doc\n"},
        {"Path": "/repo/script.py", "Content": f"# {tree}\n"},
    ):
        res = guard.check_file_trees({"toolCall": {"args": args}})
        if res is not None:
            fail(f"{rel(guard_path)}: falsely blocked non-tree or non-Markdown edit {args!r}")

    return f"{n_handlers} hook handlers resolve; guard covers all {n_rules} Claude deny rules + file trees"


# ---------------------------------------------------------------------- main

def main() -> int:
    quiet = "-q" in sys.argv or "--quiet" in sys.argv

    print("validating the core suite and its three platform views\n")
    print(f"  inventory  claude: {len(C_SKILLS)} skills, {len(C_AGENTS)} agents")
    print(f"             codex: {len(X_SKILLS)} skills")
    print(f"             antigravity: {len(A_SKILLS)} skills\n")

    checks = [
        ("descriptions", check_descriptions),
        ("identifiers", check_identifiers),
        ("agent skill refs", check_agent_skill_refs),
        ("skill agent refs", check_skill_agent_refs),
        ("explicit-only", check_explicit_only),
        ("frontmatter keys", check_frontmatter_keys),
        ("colors", check_colors),
        ("injection lines", check_injection_lines),
        ("skill placeholders", check_skill_placeholders),
        ("reference pointers", check_reference_pointers),
        ("chain targets", check_chain_targets),
        ("file trees", check_file_trees),
        ("claude index", lambda: check_index(CLAUDE / "CLAUDE.md", C_SKILLS, C_AGENTS,
                                             require_mentions=False)),
        ("claude phase counts",
         lambda: check_countable_claims(CLAUDE / "CLAUDE.md", C_SKILLS, CORE / "skills")),
        ("codex index", lambda: check_index(CODEX / "AGENTS.md", X_SKILLS, {})),
        ("antigravity index", lambda: check_index(ANTIGRAVITY / "AGENTS.md", A_SKILLS, {},
                                                  require_mentions=False)),
        ("antigravity phase counts",
         lambda: check_countable_claims(ANTIGRAVITY / "AGENTS.md", A_SKILLS, ANTIGRAVITY / "skills")),
        ("shared skill links", check_shared_links),
        ("antigravity hooks", check_antigravity_hooks),
    ]

    for label, fn in checks:
        before = len(problems)
        detail = fn() or ""
        added = len(problems) - before
        if added:
            print(f"  FAIL  {label:<24}  {added} problem{'' if added == 1 else 's'}")
        elif not quiet:
            print(f"  ok    {label:<24}  {detail}")

    if problems:
        print("\nproblems:")
        for problem in problems:
            print(f"  - {problem}")
        print(f"\n{len(problems)} problem(s) found across {len(checks)} checks.")
        return 1
    print(f"\nall {len(checks)} checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

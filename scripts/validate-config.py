#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Validate the suite and its four platform views for integrity and parity.

Checks that identifiers match filenames, that every cross-reference resolves
(agent -> skill, command -> agent, skill -> reference file), that the index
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
OPENCODE = ROOT / "platforms/opencode"
CODEX = ROOT / "platforms/codex"
ANTIGRAVITY = ROOT / "platforms/antigravity"

# Agent identifiers provided by the harness, so no file backs them.
BUILTIN_AGENTS = {"explore", "general", "plan", "build"}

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
    "claude command": {
        "description", "argument-hint", "disable-model-invocation", "user-invocable",
        "allowed-tools", "model", "effort", "context", "agent", "hooks",
    },
    "skill": {
        "name", "description", "argument-hint", "disable-model-invocation",
        "user-invocable", "allowed-tools", "model", "effort", "context", "agent",
        "hooks", "license", "metadata",
    },
    "opencode agent": {
        "description", "mode", "model", "temperature", "top_p", "tools", "permission",
        "disable", "hidden", "color", "prompt", "steps", "options",
    },
    "opencode command": {"description", "agent", "subtask", "model", "template"},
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
O_SKILLS = skill_dirs(OPENCODE / "skills")
A_SKILLS = skill_dirs(ANTIGRAVITY / "skills")
C_AGENTS = md_files(CLAUDE / "agents")
O_AGENTS = md_files(OPENCODE / "agent")
O_COMMANDS = md_files(OPENCODE / "commands")
C_COMMANDS = md_files(CLAUDE / "commands")


# -------------------------------------------------------------------- checks

def check_descriptions() -> str:
    n = 0
    for label, inv in (("claude skill", C_SKILLS), ("opencode skill", O_SKILLS),
                       ("claude agent", C_AGENTS), ("opencode agent", O_AGENTS),
                       ("claude command", C_COMMANDS),
                       ("opencode command", O_COMMANDS)):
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
    for label, inv in (("skill", C_SKILLS), ("opencode skill", O_SKILLS),
                       ("codex skill", X_SKILLS), ("antigravity skill", A_SKILLS)):
        for name, fm in inv.items():
            if fm.get("name") != name:
                fail(f"{label} '{name}': name: is {fm.get('name')!r}, "
                     f"must match the directory")
    return (f"{len(C_AGENTS)} agent files, {len(C_SKILLS)} skill dirs, "
            f"{len(O_SKILLS)} opencode + {len(X_SKILLS)} codex + {len(A_SKILLS)} antigravity dirs match their identifiers")


def check_agent_skill_refs() -> str:
    n = 0
    for name, fm in C_AGENTS.items():
        for s in fm.get("skills") or []:
            n += 1
            if s not in C_SKILLS:
                fail(f"claude agent '{name}' preloads unknown skill '{s}'")
            elif C_SKILLS[s].get("disable-model-invocation"):
                fail(f"claude agent '{name}' preloads '{s}', which sets "
                     f"disable-model-invocation — workflow skills cannot be preloaded")
    return f"{n} preload refs across {len(C_AGENTS)} claude agents resolve and are preloadable"


def check_command_agent_refs() -> str:
    for name, fm in C_COMMANDS.items():
        a = fm.get("agent")
        if a and a not in C_AGENTS and a not in BUILTIN_AGENTS:
            fail(f"claude command '{name}' routes to unknown agent '{a}'")
    for name, fm in O_COMMANDS.items():
        a = fm.get("agent")
        if a and a not in O_AGENTS and a not in BUILTIN_AGENTS:
            fail(f"opencode command '{name}' routes to unknown agent '{a}'")
    total = len(C_COMMANDS) + len(O_COMMANDS)
    routed = sum(1 for fm in list(C_COMMANDS.values()) + list(O_COMMANDS.values()) if fm.get("agent"))
    return (f"{routed} of {total} commands name an agent, all resolving "
            f"({len(C_COMMANDS)} claude + {len(O_COMMANDS)} opencode commands)")


def check_command_invocation() -> str:
    """Every claude command is explicit-only, and no skill masquerades as one.

    These were workflow skills once, which cost them disable-model-invocation:
    a skill that sets it cannot be reached by /name at all, so the key had to go
    and an index paragraph asked the model not to self-invoke instead. Restoring
    them as commands restored the frontmatter switch. Enforce it here so the
    guarantee is structural rather than a habit.
    """
    for name, fm in C_COMMANDS.items():
        if fm.get("disable-model-invocation") is not True:
            fail(f"claude command '{name}': must set disable-model-invocation: true")
        if fm.get("name"):
            fail(f"claude command '{name}': carries a name: key, but a command is "
                 f"identified by its filename")
    for name in C_SKILLS:
        if name in C_COMMANDS:
            fail(f"'{name}' exists as both a skill and a claude command; "
                 f"/{name} would be ambiguous")
    return (f"{len(C_COMMANDS)} claude commands are explicit-only, "
            f"none colliding with a skill name")


def check_frontmatter_keys() -> str:
    """Every key is one the harness reads, and every tool name is a real tool."""
    n_keys = n_tools = 0
    inventories = (("claude agent", C_AGENTS), ("claude command", C_COMMANDS),
                   ("skill", C_SKILLS), ("opencode agent", O_AGENTS),
                   ("opencode command", O_COMMANDS))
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
    return f"{n_keys} keys across five artifact types are known; {n_tools} tool names resolve"


def check_colors() -> str:
    """Claude colors come from the fixed palette; OpenCode colors are hex; both unique.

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
    hexes: dict[str, str] = {}
    for name, fm in O_AGENTS.items():
        color = fm.get("color")
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            fail(f"opencode agent '{name}': color must be a six-digit hex string, got {color!r}")
            continue
        low = color.lower()
        if low in hexes:
            fail(f"opencode agent '{name}': color '{color}' already used by '{hexes[low]}'")
        hexes[low] = name
    return f"{len(seen)} claude and {len(hexes)} opencode agent colors are valid and unique"


def check_injection_lines() -> str:
    """No skill or agent body starts a line with a shell injection.

    Commands run their !`...` lines on purpose; a skill or agent that carries one
    outside a code fence either runs it unexpectedly or ships a dead literal.
    """
    n = 0
    roots = (CORE / "skills", CLAUDE / "agents", OPENCODE / "agent")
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
    """No SKILL.md carries a command argument placeholder.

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
    for root in (CORE / "skills", OPENCODE / "skills", ANTIGRAVITY / "skills"):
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


def index_tokens(path: Path) -> tuple[set[str], set[str], set[str]]:
    """Backticked first-column identifiers, split into (skills, agents, commands)."""
    skills, agents, commands = set(), set(), set()
    for line in path.read_text().splitlines():
        m = re.match(r"^\|\s*`([^`]+)`\s*\|", line)
        if not m:
            continue
        tok = m.group(1).strip()
        if tok.startswith("@"):
            agents.add(tok[1:])
        elif tok.startswith("/"):
            commands.add(tok[1:].split()[0])
        else:
            skills.add(tok.split()[0])
    return skills, agents, commands


def check_index(index: Path, skills: dict, agents: dict, commands: dict,
                require_mentions: bool = True) -> str:
    named_s, named_a, named_c = index_tokens(index)
    for s in sorted(named_s):
        if s not in skills:
            fail(f"{rel(index)}: lists skill '{s}', which does not exist")
    for a in sorted(named_a):
        if a not in agents and a not in BUILTIN_AGENTS:
            fail(f"{rel(index)}: lists agent '{a}', which does not exist")
    for c in sorted(named_c):
        if c not in commands:
            fail(f"{rel(index)}: lists command '{c}', which does not exist")

    # Existence -> mention, as a backticked token: `name`, `/name args`, `@name`,
    # or `$name` (Codex). A substring test let 'why' match inside any word.
    text = index.read_text()

    def mentioned(name: str) -> bool:
        return re.search(r"`[/@$]?" + re.escape(name) + r"(?:\s[^`]*)?`", text) is not None

    # Claude Code injects the skill and agent listings itself, so its index only
    # has to mention commands, which explicit-only invocation hides from the model.
    for s in sorted(skills if require_mentions else {}):
        if not mentioned(s):
            fail(f"{rel(index)}: skill '{s}' exists but is never mentioned")
    for a in sorted(agents if require_mentions else {}):
        if not mentioned(a):
            fail(f"{rel(index)}: agent '{a}' exists but is never mentioned")
    for c in sorted(commands):
        if not mentioned(c):
            fail(f"{rel(index)}: command '{c}' exists but is never mentioned")
    on_disk = (f"{len(skills)}/{len(agents)}/{len(commands)} on disk all mentioned"
               if require_mentions else f"{len(commands)} commands on disk all mentioned")
    return f"{len(named_s)}/{len(named_a)}/{len(named_c)} skills/agents/commands named all exist; {on_disk}"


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


def check_index_description_parity() -> str:
    """A shared skill carries the same description in the OpenCode and Codex indexes.

    The skill files are symlinks and cannot drift, but the two index tables are
    separate documents. Claude's index carries no skill table: the harness injects
    the listing from frontmatter, so there is nothing there to compare.
    """
    def desc(text: str, skill: str) -> str | None:
        m = re.search(r"^\| `" + re.escape(skill) + r"` \| (.*?) \|(?: .*)?$", text, re.M)
        return m.group(1).strip() if m else None

    o_text = (OPENCODE / "AGENTS.md").read_text()
    x_index = CODEX / "AGENTS.md"
    if not x_index.is_file():
        return "codex index absent; nothing to compare"
    x_text = x_index.read_text()
    n = 0
    for name in sorted(set(O_SKILLS) & set(X_SKILLS)):
        o_desc, x_desc = desc(o_text, name), desc(x_text, name)
        if o_desc is None or x_desc is None:
            continue  # coverage is already enforced by check_index
        n += 1
        if o_desc != x_desc:
            i = next((k for k, (a, b) in enumerate(zip(o_desc, x_desc)) if a != b),
                     min(len(o_desc), len(x_desc)))
            start = max(0, i - 15)
            fail(f"index descriptions disagree for shared skill '{name}' at char {i}: "
                 f"opencode {'...' if start else ''}{o_desc[start:i + 45]!r}, "
                 f"codex {'...' if start else ''}{x_desc[start:i + 45]!r}")
    if not n:
        fail("no shared skill descriptions were compared: the index tables parsed "
             "as zero rows, so this check is silently passing on nothing")
    return f"{n} shared skill descriptions agree between the opencode and codex indexes"


def check_shared_links() -> str:
    """Every platform skill dir is a symlink into the canonical skills/ tree.

    The platforms used to hold generated copies kept in step by a sync script.
    They are now symlinks, so drift is impossible by construction — what can
    still break is a dangling link, or a real directory that quietly forked.
    """
    n = 0
    for root, hand_maintained in ((OPENCODE / "skills", set()),
                                  (CODEX / "skills", set()),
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

    print("validating the core suite and its four platform views\n")
    print(f"  inventory  claude: {len(C_SKILLS)} skills, {len(C_AGENTS)} agents, "
          f"{len(C_COMMANDS)} commands")
    print(f"             opencode: {len(O_SKILLS)} skills, {len(O_AGENTS)} agents, "
          f"{len(O_COMMANDS)} commands")
    print(f"             codex: {len(X_SKILLS)} skills")
    print(f"             antigravity: {len(A_SKILLS)} skills\n")

    checks = [
        ("descriptions", check_descriptions),
        ("identifiers", check_identifiers),
        ("agent skill refs", check_agent_skill_refs),
        ("command agent refs", check_command_agent_refs),
        ("command invocation", check_command_invocation),
        ("frontmatter keys", check_frontmatter_keys),
        ("colors", check_colors),
        ("injection lines", check_injection_lines),
        ("skill placeholders", check_skill_placeholders),
        ("reference pointers", check_reference_pointers),
        ("file trees", check_file_trees),
        ("claude index", lambda: check_index(CLAUDE / "CLAUDE.md", C_SKILLS, C_AGENTS, C_COMMANDS,
                                             require_mentions=False)),
        ("opencode index", lambda: check_index(OPENCODE / "AGENTS.md", O_SKILLS, O_AGENTS, O_COMMANDS)),
        ("claude phase counts",
         lambda: check_countable_claims(CLAUDE / "CLAUDE.md", C_SKILLS, CORE / "skills")),
        ("opencode phase counts",
         lambda: check_countable_claims(OPENCODE / "AGENTS.md", O_SKILLS, OPENCODE / "skills")),
        ("codex index", lambda: check_index(CODEX / "AGENTS.md", X_SKILLS, {}, {})),
        ("antigravity index", lambda: check_index(ANTIGRAVITY / "AGENTS.md", A_SKILLS, {}, {},
                                                  require_mentions=False)),
        ("antigravity phase counts",
         lambda: check_countable_claims(ANTIGRAVITY / "AGENTS.md", A_SKILLS, ANTIGRAVITY / "skills")),
        ("index description parity", check_index_description_parity),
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

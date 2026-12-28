---
name: ci-pipeline
description: CI/CD pipeline patterns for GitHub Actions and GitLab CI — stage order, architecture and coverage enforcement gates, auditing an existing pipeline for stages it is missing, and a procedure for determining the toolchain of a stack with no reference file yet. Load when building or reviewing a pipeline, adding quality gates, inheriting a repo whose CI you have not read, or working out which checks a stack needs.
---

# CI Pipeline

Design and review CI/CD pipelines: what runs, in what order, and which conventions the build *enforces* rather than merely reports.

The judgment lives here; the YAML lives in `reference/`. Read the platform file for the project's CI system and the stack file for its language:

| Reference | Contents |
|---|---|
| `ci-pipeline/reference/github-actions.md` | Workflow skeleton, per-ecosystem caching, matrix builds |
| `ci-pipeline/reference/gitlab-ci.md` | Stages, cache keys, coverage reports |
| `ci-pipeline/reference/node.md` | Node / TypeScript jobs and roles |
| `ci-pipeline/reference/go.md` | Go jobs and roles |
| `ci-pipeline/reference/rust.md` | Rust jobs and roles |

Working in a stack with no file above? Follow **Determining a Stack's Toolchain**, then offer what you verified as a new stack reference for this skill, so the next run starts from it instead of rediscovering.

## Auditing an Existing Pipeline

A green build only proves the configured stages passed. Before relying on it as
a safety net, confirm those stages exist. A repo can carry a full test suite that
nothing ever executes, and it will stay green through every regression.

Check, in order:

1. **Does any job run the tests?** Grep the CI config for the test runner by
   name. Check the build too, and do not assume it covers you — a Dockerfile
   that installs dependencies is not running tests.
2. **Does the test job gate anything?** A job that runs and reports but blocks
   no downstream step lets failures through. Trace what `requires`/`needs` it.
3. **Is it required on the protected branch?** A passing job that is not a
   required status check does not stop a merge.

Say so before shipping into a pipeline with a gap. A suite nobody runs is worse
than no suite: it advertises a level of safety that is not there, and the first
sign of the gap is usually a production failure that a local test would have
caught.

## Pipeline Stages (in order)

```
lint -> test -> build -> deploy
 |       |               |
 |       +-- unit         +-- staging
 |       +-- integration  +-- production
 +-- format
 +-- typecheck
 +-- boundaries
```

Lint and check first (format, lint, typecheck where the build does not cover it, architecture rules, dependency audit), then unit before integration with coverage gated against the project threshold rather than reported, then build, then staging automatically and production behind approval or staging verification.

## Enforcing Conventions

A convention that lives only in a review checklist decays. When a project agrees a rule a machine could check — the one-way dependency direction in `code-review-checklist`, a layer boundary, a module nothing else may import, a coverage floor — encode it so the build fails instead of a reviewer having to notice.

### Architecture rules

Prefer a boundary the compiler enforces over one a linter checks:

- **Go** — `internal/` packages and package-level exports; package cycles are a compile error.
- **Rust** — crate-level visibility and workspace splits; Cargo rejects crate cycles.
- **TypeScript, Python, JVM** — no compile-time equivalent, so the boundary needs a lint rule.

Where a lint rule is the only option:

| Rule | Tools |
|---|---|
| Import direction / forbidden imports | eslint `no-restricted-imports`, `eslint-plugin-boundaries`, dependency-cruiser (JS/TS); import-linter (Python); ArchUnit (JVM); `depguard` via golangci-lint (Go, for rules `internal/` can't express) |
| Import cycles | dependency-cruiser `no-circular`, `madge --circular` (JS/TS); import-linter (Python); ArchUnit (JVM) |

These are static and need no build, so they belong in Stage 1 alongside the other linters.

Add the rule when the boundary is agreed, not later. Retrofitting one onto an existing codebase means either a large cleanup or a graveyard of suppression comments; where violations already exist, baseline them and fail only on new ones.

### Coverage gates

Reporting a coverage number nobody gates on changes nothing. Configure the threshold where the runner can act on it so the run exits nonzero below target; the stack files give the mechanism per language. Take the per-category targets from `test-strategy`.

## Determining a Stack's Toolchain

The stage order above is language-independent — only the commands change. When the project's stack has no `reference/` file, derive one.

### 1. Identify the stack

Read the manifest at the repo root: `package.json`, `go.mod`, `Cargo.toml`, `pyproject.toml`, `mix.exs`, `build.gradle(.kts)`, `pom.xml`, `Gemfile`, `composer.json`, `pubspec.yaml`, `*.csproj`, `deno.json`. A monorepo may hold several — each gets its own job.

### 2. Take the project's own commands first

Read, in order: existing CI config, `Makefile` / `justfile` / `Taskfile.yml`, the manifest's script or task section, `CONTRIBUTING.md`. Commands the project already runs beat any generic recommendation — the pipeline should run what a maintainer runs locally. Fill only the genuine gaps.

### 3. Fill each role

Map the five roles a pipeline needs onto the stack's tooling:

| Role | What to look for |
|---|---|
| Format | The language's canonical formatter, in `--check` mode |
| Lint | The standard static-analysis tool, plus its warnings-as-errors flag |
| Type check | A separate step only where types aren't already checked during build or test |
| Test + coverage | The test runner, and whether it can fail below a threshold |
| Boundary enforcement | A compile-time visibility mechanism first; a lint rule only if none exists |

Prefer first-party tooling that ships with the language toolchain — it needs no install step, versions with the compiler, and rarely breaks. Reach for third-party tools only for roles the toolchain leaves empty.

Where the language has one canonical formatter, a `--check` step is uncontroversial. Where the ecosystem has several competing linters, use whichever the project already has rather than introducing one.

### 4. Check what the compiler already enforces

Ask of the new stack what `Enforcing Conventions` asks of Go and Rust: does the language have a visibility or module mechanism that makes a boundary lint redundant? Answer that before adding a tool — a lint rule duplicating a compile error is pure pipeline latency.

### 5. Verify every command before writing it down

Do not write a flag from memory. For each command, confirm the tool exists, read its `--help`, and confirm the flag does what you intend.

Then prove the check can fail. Run it against a deliberately broken input — an unformatted file, coverage below threshold — and confirm a nonzero exit. A check that always passes is worse than no check: it reads as coverage in the pipeline and provides none. `gofmt -l .` exits 0 whether or not it finds unformatted files; `test -z "$(gofmt -l .)"` is the version that fails.

### 6. Write it down

Draft a stack reference in the shape of the existing stack files: the job YAML, a roles table, and any role the stack leaves empty with a note on why. Record what you verified, not what you assumed. Present the draft to the user as a proposed addition to this skill and leave the skill's own directory unedited: it is shared across projects, and a new file there also needs a row in the table above.

## Toolchain Versions

Target the ecosystem's current supported release. "LTS" only means something in some ecosystems, so know which rule applies:

| Ecosystem | Target | How it works |
|---|---|---|
| Node | Active LTS | Through 26, only even majors enter LTS, each in October; from 27, every major does, in the October after its April release. Current carries unreleased-feature risk; Maintenance LTS is an upgrade signal, not a resting place |
| Go | Latest stable | No LTS. Only the two most recent majors get security fixes, so one behind is the floor rather than the goal |
| Rust | `stable` channel | No LTS. Pin the channel and let the toolchain action resolve it |
| Python | Latest stable minor | No LTS. Each minor is supported roughly five years |
| Databases and services | Latest supported major | Postgres and peers support a major for about five years |

**Verify before pinning.** A version written from memory is stale the moment a release lands, and a stale pin in a template propagates into every project built from it:

```sh
curl -s https://nodejs.org/dist/index.json       # newest entry per major with lts != false
curl -s "https://go.dev/dl/?mode=json"           # stable releases, newest first
curl -s https://endoflife.date/api/python.json   # also postgresql, node, and most others
```

Pin the major in templates (`node:<major>-slim`, `go-version: '<major>.<minor>'`, filled in from the checks above) so patch releases arrive without an edit, and pin further — to a digest — in a production image where reproducibility outweighs convenience. Let Renovate or Dependabot raise the major bump as a reviewable PR instead of discovering it years later.

## Security in CI

Masked variables, never echoed. Pin every action, official or third-party, to its major version tag (`@v4`): a workflow reads at a glance, and minor and patch releases arrive without an edit. Pin an action to a full commit SHA only after a tag move breaks the pipeline, with the tag it replaced in a trailing comment (`@<sha> # v4`). OIDC for cloud deploys instead of long-lived credentials. `permissions: { contents: read }` per job, widened only where a job needs more.

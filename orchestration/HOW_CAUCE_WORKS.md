# HOW_CAUCE_WORKS.md — read this in full before writing or regenerating `tasks.yaml`

This is for whichever model is about to turn a project's spec into a task
board (via the bootstrap prompt in `EXAMPLE_PROMPTS.md`). It documents what
Cauce's scripts actually do, mechanically — not what a reasonable
orchestrator *might* do. Every claim below is a description of real code
in `orchestration/scripts/`, not an aspiration. Don't infer Cauce's
behavior from the shape of `tasks.yaml` or from what would be convenient;
read this instead. Getting this wrong doesn't error out — it produces a
board that looks fine and behaves wrong, silently, which is the worst kind
of mistake to make here.

`EXAMPLE_PROMPTS.md` is the companion doc: it shows the *style* a good
task is written in and the literal bootstrap prompt to use. This doc is
the mechanical ground truth that style is built on.

---

## Cauce v3: mechanical extension

Cauce v3 adds a FastMCP interface and a local read model, but it does not
replace the existing board or finish semantics:

- `next_task(agent?, owner?, task_id?)` is the agent entry point. It can
  return an existing claim or call the existing claim machinery; it never
  bypasses dependencies or scope conflicts. The returned payload is frozen
  as contract v1 (`schema_version: "1.0"`).
- `finish(result)` accepts a validated finish payload. Its `done` path writes
  the handoff and invokes `finish_task.py`; `failed`, `blocked` and
  `needs_split` use the existing event/task APIs. Rejection preserves the
  claimed task and returns the script error.
- `report`, `events`, `board`, `remember`, `locate`, `impact`, `slice` and
  `library` are read/reporting or optional-query tools. Graph and library
  tools are registered as separate modules without changing the MCP server.

The claim remains the Git-serialized operation. For every other read,
Cauce v3 uses SQLite (`core/store`) as a persistent mirror of `tasks.yaml`
and as storage for memory, events, graph nodes/edges, summaries and library
indexes. Opening or reading the store resynchronizes the task mirror when
the board file changed; `tasks.yaml` remains the shared source of truth.
The default database is `orchestration/state/<repo>.db`; `CAUCE_STATE_DB`
overrides it.

Per-task events are JSONL files under `orchestration/state/events/`. Appends
are file-locked and reads use byte cursors. This is the live event stream
used by MCP `events` and can feed SSE; it is separate from the SQLite task
mirror.

The persistent graph uses a hash per file to reparse only changed files.
The tools use that index for `locate`, `impact` and `slice`:

```bash
cd orchestration
python -m core.graph_index reindex
python -m core.graph_index reindex --changed
```

The library is a separate cross-project resource index. `next_task` may
include selected resources, and the MCP `library` tool selects by stack,
kind and tags. Ingest proposals are not automatically trusted; the approved
library flow installs resources into `library/`.

`./orchestration/scripts/auto.sh` is an operator wrapper, not a new board:
it launches an independent loop per agent. The loop reclaims existing work,
otherwise calls `claim_task.py`, runs the agent in its worktree, commits
leftover changes, calls `finish_task.py`, and retries failures with the
existing attempt/tier mechanism. It is bounded by
`CAUCE_AUTO_MAX_ATTEMPTS` (3) and `CAUCE_AUTO_TIMEOUT` (3600 seconds).
Stopping auto leaves a task claimed; restarting resumes it.

The existing `work.sh`, `finish.sh`, `autopilot.sh` and `fleet.sh` remain
supported. MCP and SQLite are additional interfaces over the same scripts,
locks, scope checks, tests and merges documented below.

---

## 1. Claiming is poll-based and routed. There is no reservation.

`claim_task.py` considers every task that is `status: todo` with every
`depends_on` entry `status: done`, that the claiming agent may take (the
optional `agents` list) and whose scope does not overlap a claimed task.
Among those, `router.py` picks the one with the highest score for THIS
agent: tasks that (transitively) unblock the most other tasks first, then
the agent's strengths (`agents.yaml`), how well the task's tier matches the
agent's cost, an explicit `agents` pin, and how fast this agent finished
this kind of task before. File order is only a tiny tiebreaker.
`CAUCE_ROUTER=fifo` restores plain "first eligible in file order".
`python orchestration/scripts/router.py preview` shows what every agent
would take right now and why.

Two optional task fields feed it: `tier` (light, standard, heavy; default
from `suggested_model`: haiku light, sonnet standard, opus heavy; else
guessed from size) and `kind` (frontend, backend, tests, docs, infra, data,
refactor, debug; default inferred from scope paths and title). Set them
when the guess would be wrong. Every failed attempt (tests failed at
finish, merge conflict, autopilot [e]scalate) adds 1 to `attempts`, which
bumps the tier one step for the next launch.

**Never write a task expecting a specific person to do it, and never put
that expectation in the task's `description`.** It has no mechanical
effect. If only certain agents should take a task, list them in `agents`
(that IS enforced). A task's `owner` is `null` until claimed and
`add_task.py` always writes `owner: null`. If a task genuinely needs a
specific human first, the only lever is claiming it by hand
(`claim_task.py --owner "X"`) before any loop is running.

Corollary: if task A must be done strictly before task B, that has to be a
real `depends_on` edge. Do not rely on file order or on the router to
sequence work: the router reorders freely among eligible tasks.

## 1b. How agents see each other's work

When `finish_task.py` merges a task it stores a `handoff` on it: files
changed, commit subjects, and the agent's own `.cauce-handoff.md` (every
prompt asks the agent to leave one; it is git ignored, never committed).
Every task that depends on it gets those handoffs in its initial prompt,
plus the list of tasks other agents hold right now with their paths, plus
the failure output when it is a retry. So write task descriptions that
say what to leave behind (DOCS), and trust the handoff to carry it.

## 1c. What else the agent's prompt carries (context budget)

In this order (stable first, so prompt caching works): fixed working rules,
project memory entries relevant to the task (by path, kind, or because they
came from a dependency), a generated code map (signatures of files the
dependencies changed and of files already in scope), dependency handoffs (the
interface card if one was distilled), other agents' claims, then the task.
A relaunch of the same task resumes the agent's own session when its CLI
supports it and sends only the delta. So: keep descriptions focused on what
THIS task builds; shared conventions belong in AGENTS.md or in memory
(`cauce remember`), not repeated in every task.

## 2. What `scope` actually gates — and what it doesn't

`scope` is a list of repo-relative paths (files, or directory prefixes
like `src/api/`). Two scopes "overlap" if any path in one equals or is a
parent/child of any path in the other (`common._paths_overlap`).

The conflict check (`claim_task.py`) only compares the candidate task's
scope against tasks that are **currently `status: claimed`** — not against
every other `todo` task in the board. This means:

- Two tasks with overlapping scope can both sit in `tasks.yaml` as `todo`
  at the same time with no error. The board itself is never validated for
  scope overlap as a whole.
- What actually gets refused is claiming a task whose scope overlaps a
  task someone is *currently, actively* working on. Once that in-progress
  task finishes (merges to main), the scope is free again and the other
  task becomes claimable.
- So sequential tasks that touch the same files don't need distinct
  non-overlapping scopes — they need a `depends_on` edge (see below) if
  the second one genuinely requires the first one's *result*, or nothing
  at all if they just happen to touch the same file but could be claimed
  in either order without conflict once neither is in flight.

Write `scope` for **what could realistically be claimed in parallel** —
err toward listing more paths than fewer for anything you expect several
agents to work on at the same time, since that's the only case this check
actually protects.

## 3. What `depends_on` actually gates — and how tasks "unlock" others

`dependencies_satisfied(task)` is true only when every id in `depends_on`
has `status: done` — meaning it was not just worked on, but successfully
merged into `main` by `finish_task.py` (a real git merge, not a status
flip). A task with any unfinished dependency is never eligible, full stop.

When `finish_task.py` finishes a task, it scans the whole board for any
`todo` task that lists the just-finished id in its own `depends_on` and
whose *other* dependencies (if any) are already `done` too, and prints
those as "newly unblocked." It never claims them automatically — that's
always a separate, later `claim_task.py` call by whatever agent runs next.

Use `depends_on` to encode every real ordering constraint: MUST before
SHOULD before COULD, a schema before the queries that read it, a parser
before the route that calls it. Don't rely on file order to express a
dependency that isn't actually one — file order only breaks ties among
tasks that are *already* independently eligible.

## 4. Granularity: what should be one task

One task is what a single agent session can claim, complete, verify
against its own description, and commit — entirely inside its own
worktree — without the file-in-progress state of some other claimed task.
Two failure modes to avoid, in order of how often they actually happen:

- **Too coarse**: a task that bundles several unrelated deliverables means
  an agent either does a partial job and calls it done, or takes far
  longer than the claim → work → review → finish cycle is built for,
  making the human review step at `finish` harder to actually check
  (`git diff --stat` stops being a quick skim once a task tries to be
  three things).
- **Too fine**: a task smaller than "one BUILD/VERIFY/DOCS unit" wastes
  the fixed overhead of claim → worktree → agent launch → human review →
  finish on something that didn't need its own session, and multiplies
  the total number of merges (and thus test-gate + merge-conflict checks)
  for no real isolation benefit, since nothing else was going to run
  against the same files concurrently anyway.

Rule of thumb: if writing the task's VERIFY step honestly takes more than
one command/check, or the BUILD step needs "and then, separately," it's
probably two tasks with a `depends_on` edge between them, not one.

## 5. Writing real test files at board-authoring time, not just declaring paths

`test_paths` (optional, per task) is not merely a note — `finish_task.py`
literally re-runs `CAUCE_TEST_CMD` (default `pytest`) against exactly
those paths, in the task's own worktree, and refuses to merge on a
nonzero exit (see `EXAMPLE_PROMPTS.md` for when a task should declare one
at all).

If the same agent that implements a task also invents its own test for
it from scratch, the test can end up trivially satisfying itself — it's
checking whatever the agent happened to build, not whatever the task
actually required. Writing the test file for real, at the point the board
itself is authored (when the full spec is still in view, before any
implementation exists to bias it), removes that. The task then becomes
"make this specific, already-written test pass" instead of "decide for
yourself what passing means."

Two cases, handled differently:

- **The expected behavior is already fully specified** (an endpoint's
  exact response shape, a fixed input/output pair, a fixed status code) —
  write the complete test, with real assertions, at board-creation time.
  The task's own `description` doesn't need to re-explain what the test
  checks; the test file is the spec for that part.
- **The exact behavior can't be pinned down yet** (it depends on an
  implementation detail that doesn't exist until some other task builds
  it, or on a measurement that's only meaningful once something real
  exists to measure) — write the test as a skeleton: the real test
  function, a clear comment naming exactly what's still undetermined and
  why, and either `pytest.mark.skip(reason=...)` or an assertion against a
  placeholder the claiming agent is explicitly told (in the task's
  description) to replace. Never leave it silently passing on nothing —
  an empty test function that asserts nothing is worse than no test at
  all, since it looks like coverage and isn't.

Concretely, this means the board-authoring pass doesn't only call
`add_task.py` for every task — for every task with `test_paths`, it also
creates the actual file(s) at those paths (via normal file-write tools)
in the same pass, before any task is ever claimed.

**Make the test runner able to resolve project imports on its own, as
part of the very first scaffolding task — before any task declares
`test_paths`.** Confirmed by actually running this end to end: a
correctly-written test that does `from src.api.x import y` fails with
`ModuleNotFoundError`, not an assertion error, unless the repo root is on
`sys.path` — pytest does not add it automatically for a plain `src/`
layout with no `__init__.py` chain up to root. That failure looks
identical to a real bug in the terminal and costs real debugging time to
tell apart from one, exactly when time is scarcest. Fix it once, in
whatever the first scaffolding task creates (a `pyproject.toml` with
`[tool.pytest.ini_options]` / `pythonpath = ["."]`, or a root
`conftest.py`, or an installed editable package) — not per task, and not
as something each claiming agent has to rediscover.

# Cauce

Cauce is a task orchestrator for a small team running Claude Code and/or
Cursor in parallel. **There is no central server.** Coordination happens
entirely through `orchestration/tasks.yaml`, committed and pushed like any
other file — git and GitHub *are* the backend. The only thing anyone might
leave running is the boss dashboard (a read-only monitor); every script
under `orchestration/scripts/` is a short-lived command run by whoever
needs it, or by the wrapper scripts below on your behalf.

## Cauce v3: MCP, persistent state and a code-aware agent

Cauce v3 keeps Git as the shared source of truth, but agents no longer need
to scan `tasks.yaml` or call the git-based scripts directly. They connect to
the FastMCP server with stdio and use the v1 contract:

```bash
cd orchestration
python -m core.mcp --list
python -m core.mcp
```

The primary tools are `next_task` and `finish`. `next_task` claims work and
returns the task, relevant project memory, dependency handoffs, graph slice
and selected library resources. `finish` validates the result, writes the
handoff, runs the declared tests and merges a completed task. Optional tools
are `report`, `events`, `board`, `remember`, `locate`, `impact`, `slice` and
`library`. Claude Code, Codex CLI and opencode configuration examples are in
[`orchestration/core/mcp/README.md`](orchestration/core/mcp/README.md).

Persistent local state lives in SQLite under
`orchestration/state/<repo>.db` (override with `CAUCE_STATE_DB`). It mirrors
the board and stores memory, event indexes, the graph, module summaries and
the library index. The store rebuilds its task mirror from `tasks.yaml` when
it opens or detects a board change. Git still serializes and distributes
claims: the MCP claim path uses the existing `claim_task.py` lock, and finish
uses `finish_task.py`.

The graph is built and updated by
`python -m core.graph_index reindex [--changed]`. The MCP tools `locate`,
`impact` and `slice` query that index, so an agent can receive only the code
needed for its scope instead of searching the whole repository. The graph
and library sections use the frozen `schema_version: "1.0"` contract under
`orchestration/core/contract/`.

Events are append-only JSONL files in `orchestration/state/events/<task>.jsonl`.
`report` and `events` use byte cursors, and SSE can expose the same events to
the dashboard. Library resources come from `library/` and are selected for
the task's stack, kind and tags; additions require the controlled ingest and
approval flow.

The unmanned mode is:

```bash
./orchestration/scripts/auto.sh setup
./orchestration/scripts/auto.sh start             # claude codex agy opencode
./orchestration/scripts/auto.sh start claude codex
./orchestration/scripts/auto.sh status
./orchestration/scripts/auto.sh logs claude
./orchestration/scripts/auto.sh stop
```

`auto.sh` launches one loop per agent. A loop claims an eligible task, starts
the agent in its worktree, commits leftover changes if needed, runs finish,
and retries failures up to `CAUCE_AUTO_MAX_ATTEMPTS` (default 3). Sessions
have a `CAUCE_AUTO_TIMEOUT` limit (default 3600 seconds). It can be stopped;
claimed tasks remain available to resume when `start` is run again.

```
                    ┌───────────────────────┐
                    │   GitHub (origin)     │
                    │   tasks.yaml + code   │
                    └───────────▲───────────┘
                     git push / │ \ git pull
                    ┌───────────┼──┼───────────────┐
                    │           │  │               │
             ┌──────┴─────┐ ┌───┴──┴────┐   ┌──────┴──────┐
             │ Dev A       │ │ Dev B      │   │ boss-dashboard│
             │ work.sh /   │ │ autopilot.sh│  │ (read-only,   │
             │ autopilot.sh│ │ + Claude/Cursor│ local mirror  │
             └─────────────┘ └────────────┘   │ every 5s)     │
                                                └───────────────┘
             ┌──────────────────────────┐
             │ model-requester           │  <- writes new tasks
             │ (form -> add_task.py ->   │     straight to tasks.yaml,
             │  commit + push)           │     never reads for monitoring
             └──────────────────────────┘

Nothing above talks to anything else directly — every arrow is a git
pull or a git push. The two dashboards are just local read/write views
into that same tasks.yaml.
```

## Cauce v2.1: one command, per machine agents, a team board, and a lean context window

```bash
./orchestration/cauce install     # once: `cauce` everywhere
cauce init                        # which agents THIS machine has (claude, agy, copilot, cursor-agent, muse),
                                  # helper agent, review/cards/resume, target repo, team board
cauce doctor                      # everything green before starting
cauce fleet                       # one autopilot per enabled agent (Terminal on macOS, tmux elsewhere)
cauce dash                        # dashboard
cauce status | plan SPEC.md | summary T014 | review T014 | checkpoint T014 | tokens | remember "..."
```

**Not everyone has every agent.** `cauce init` writes `orchestration/local.yaml`
(gitignored, one per machine): the agents this machine runs, the helper agent
for headless jobs, and switches. `fleet`, `work`, `doctor`, `status` and the
dashboard only use those agents. Without local.yaml, every installed CLI is used.

**Team board.** With `CAUCE_SHARED_BOARD=1` (asked by `cauce init`) the board
of an external target lives on a branch `cauce/board` of the target repo's own
remote, so every teammate's Cauce sees the same tasks, claims, handoffs and
memory. Product branches never see it. The first machine creates it.

**Context window.**
1. Prompt order is cache friendly: identical rules first, then project memory,
   code map, handoffs, parallel work, and the task last.
2. Project memory (`cauce memory`): lessons agents write in the `## Lessons`
   section of their handoff, plus `cauce remember`. Each task only gets the
   lessons that touch its paths, its kind or its dependencies.
3. Code map (`context_pack.py`): signatures of what dependencies built and of
   the files in scope, from ast/regex, no model call. Agents stop exploring blind.
4. Interface cards: with `distill: true`, the helper turns each handoff into a
   short card that dependents read instead of raw notes.
5. Session resume: relaunching a task reopens the agent's own previous session
   (`--continue`, detected from each CLI's `--help`, see `cauce caps`) and sends
   only the delta (failure output), not the whole prompt again.
6. Relay: autopilot `[c]heckpoint` summarizes the session and starts a fresh one
   from the checkpoint, freeing a saturated window.
7. Token ledger: Claude Code token usage per task and agent, with cache hit rate
   (`cauce tokens`, dashboard).

**Safety nets.** Every session summary (any agent, git based) flags files
changed outside the task's scope; `CAUCE_SCOPE_STRICT=1` makes finish refuse
them. With `review: true` the helper reviews the diff against the task before
you answer the autopilot prompt. The router also skips tasks that would collide
with files a running agent is REALLY editing, not only its declared scope.

**Planner.** `cauce plan SPEC.md` drafts a whole board with the helper agent,
validates it and prints it; `--apply` adds it.

**Dashboard actions.** Set `CAUCE_DASHBOARD_TOKEN` in `orchestration/.env` and
the task panel gets release, escalate, checkpoint and note buttons (token asked
once per browser).

## Cauce v2: a router with judgment, and agents that hand off to each other

Before a hackathon, run one command:

```bash
./orchestration/scripts/doctor.sh          # deps, target repo, agents on PATH, board check, router preview
```

**Who takes what (router).** `claim_task.py` no longer takes the first
eligible task. `scripts/router.py` scores every eligible task for the agent
that is claiming: tasks that unblock the most other work first (critical
path), then the agent's strengths, cost vs task tier, explicit `agents`
pins, and past speed per kind of task. Agent profiles live in
`orchestration/agents.yaml` (edit freely). The hard rules are unchanged:
dependencies, `agents` allow lists and scope conflicts still decide what is
allowed; the router only orders what is allowed.

```bash
python orchestration/scripts/router.py preview      # what each installed agent would take now, and why
python orchestration/scripts/router.py explain T014 # kind, tier, model and effort per agent
CAUCE_ROUTER=fifo ./orchestration/scripts/fleet.sh  # escape hatch: the old file order behavior
```

**Which model.** One place, `agent_cmd.py`, builds the launch command for
every CLI (work.sh and autopilot.sh share it). Precedence: env pin
(`CAUCE_<AGENT>_MODEL`, `CAUCE_<AGENT>_EFFORT`) over the tier table in
`agents.yaml` over the CLI's default. Tier comes from the task (`tier`, or
`suggested_model`, or a guess). Every failed attempt bumps it one step.

**Agents see each other.** Each prompt now carries: the handoff of every
dependency (files changed, commit subjects, and the `.cauce-handoff.md`
note the previous agent left, captured by `finish_task.py`), what the other
agents are holding right now and on which paths, and on retries the
failure output. Agents are asked to leave their own handoff; the file is
git ignored automatically.

**Recovery without hand edits.**

```bash
python orchestration/scripts/task_event.py escalate T014      # next launch one tier stronger
python orchestration/scripts/task_event.py release T014       # give it to another agent; branch and worktree are kept and resumed
python orchestration/scripts/task_event.py note T014 "text"   # add a human note to its handoff
python orchestration/scripts/validate_board.py                # cycles, broken depends_on, empty scopes, parallel overlaps
```

autopilot's prompt after each session is now `[f]inish, [r]eopen,
[e]scalate, [l]et go, [q]uit`. A failed finish (tests or conflict) is
recorded automatically, so the relaunch already gets the failure output
and a stronger model. `fleet.sh` validates the board and prints the router
preview before opening any window.

**Dashboard.** Agent lanes (what each agent holds, model, elapsed time,
last own commit, a warning when it looks stuck), the router's next pick per
idle agent with its reasons, the board split into Ready / Blocked / In
progress / Done with kind, tier and "unlocks N" on every card, and a side
panel per task with its handoff, failure, commits and the exact prompt an
agent would get. Press `/` to filter.

**Tests.** `pytest orchestration/tests` covers the router, prompts, board
validation and a full git cycle in external target mode (claim, work,
handoff, finish, failing tests, escalation, release and resume). CI runs it.

## Working on a different repo (external target mode)

Instead of copying Cauce into a project, keep it in its own folder and point
it at the repo to work on with `CAUCE_TARGET_REPO` (in the shell, or as a
default in `orchestration/.env`):

```bash
export CAUCE_TARGET_REPO=~/Desktop/Proyects/Exhibit-A
./orchestration/scripts/work.sh '' muse     # claim next task, launch Muse Code in its worktree
./orchestration/scripts/finish.sh T001      # run its tests, merge into the target's main, mark done
PORT=8001 ./orchestration/scripts/dashboard.sh   # live board for that target
```

- **Nothing of Cauce is added to the target repo.** The board lives in
  `orchestration/boards/<repo-name>/tasks.yaml` (gitignored, local file, no
  commit/push of the board). Worktrees are siblings of the target named
  `<repo>-task-<id>`, branches are `task/<id>`.
- **One board per target**; switch targets by changing the variable. Run one
  dashboard per target on different ports.
- **Your checkout is never reset.** `finish` refuses if tracked files have
  uncommitted changes, fast-forwards (never `reset --hard`) the base branch,
  and puts the branch you were on back afterwards.
- **The dashboard** reads the board file and the target's task branches
  directly, so it is live (no mirror clone).
- **Agents:** `claude` (default), `cursor-agent` and `muse`
  (Meta's Muse Code CLI: `muse [OPTIONS] [PROMPT]`). For `muse`, put
  `META_API_KEY` in `orchestration/.env` (exported to `muse` only) or use
  `muse login`; pin a model with `CAUCE_MUSE_MODEL`. `task_log.py` only
  parses Claude Code transcripts, so review `muse` sessions with `git diff`.

## Using this as a template for a new project

This repo is meant to be **copied wholesale** into a new hackathon/project
repo (or cloned and repointed at a new `origin`), not rebuilt from scratch:

1. Copy everything here into the new repo, alongside your actual product
   code (`src/`, `api/`, whatever it ends up being called) — `orchestration/`
   is entirely self-contained and never assumes anything about the rest of
   the tree beyond "it's a git repo with an `origin` remote".
2. Fill in the TODOs in `AGENTS.md` (stack, build/test commands) and in
   `.claude/skills/*/SKILL.md` for the new project's actual conventions.
3. Replace the two example tasks in `orchestration/tasks.yaml` with a real
   first batch — read `orchestration/HOW_CAUCE_WORKS.md` first (the
   mechanical ground truth: how claiming/scope/depends_on/test_paths
   actually behave), then see `orchestration/EXAMPLE_PROMPTS.md` for a
   task-writing example and a ready-to-use prompt that generates the whole
   initial board
   from your `AGENTS.md`/spec in one shot.
4. Run `./orchestration/scripts/setup.sh` (once per machine) and you're
   coordinating for real. If the team wants a per-hackathon runbook
   (Discord setup with this project's real repo URL/names, a day-to-day
   walkthrough) beyond what this README already covers generically, ask
   Claude Code to write one once the project exists — it'll have the real
   details to fill in, instead of a template guessing at them in advance.

## Install

Requires **Python 3.11+** and **git** on macOS, Windows, or Linux.
`./orchestration/scripts/setup.sh` does the steps below for you (creates
`orchestration/.venv`, installs deps, and sets `git config user.name` if
unset) — run it manually only if you want more control:

```bash
cd orchestration
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Discord notifications (optional)

`orchestration/scripts/notify_discord.py` never crashes your workflow if
unconfigured — with neither variable set, it just prints to the console.
Pick one mode:

- **Webhook (posts to a channel):**
  ```bash
  export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
  ```
- **Bot DM (messages the task owner directly):**
  ```bash
  export DISCORD_BOT_TOKEN="your-bot-token"
  ```
  Also fill in `orchestration/discord_map.yaml`, mapping each teammate's
  name (as used for `owner` / `git config user.name`) to their Discord
  user id.

Both go in `orchestration/.env` (copy from `orchestration/.env.example`) —
gitignored, one per machine, only the machine sending notifications needs
it filled in.

## Day-to-day workflow

The one-command path (recommended — handles worktree sync, model
selection, and the initial prompt for you):

```bash
./orchestration/scripts/work.sh                    # claim next task, launch `claude` in its worktree
./orchestration/scripts/work.sh '' cursor-agent    # ...or launch Cursor instead
./orchestration/scripts/finish.sh T002             # mark it done from anywhere (worktree included)
./orchestration/scripts/autopilot.sh               # loop: claim -> agent -> your review -> finish -> repeat
./orchestration/scripts/fleet.sh                   # one autopilot.sh loop per agent CLI, in parallel
./orchestration/scripts/dashboard.sh               # (one person) serve the board monitor
```

None of these bypass permission prompts — the agent still asks before every
action, exactly as if you'd launched it by hand. `autopilot.sh` only
automates the claim → launch → (**you** review the diff) → finish → claim-next
cycle; it stops and asks you to confirm the work stayed inside the task's
declared scope before it ever runs `finish_task.py`.

The manual path, if you want to see every step:

1. **Claim a task:**
   ```bash
   python orchestration/scripts/claim_task.py --owner "Alice"   # or omit --owner to use git config user.name
   ```
   This finds the `todo` task (dependencies all `done`, scope not colliding
   with anything currently `claimed`) that the router ranks best for you,
   marks it claimed in `tasks.yaml`, and creates a worktree at
   `../task-<id>` on branch `task/<id>`. It prints the task's full
   description and worktree path.

2. **Do the work.** `cd ../task-<id>` and point Claude Code or Cursor at
   the printed description. Commit as you go, inside that worktree.

3. **Finish the task**, from your main checkout (not the worktree — or
   just run `finish.sh`, which does this from anywhere):
   ```bash
   python orchestration/scripts/finish_task.py --task-id T002
   ```
   This refuses if the branch has no commits beyond `main` (nothing to
   finish). If the task declared its own `test_paths` (not every task
   needs one — see `orchestration/EXAMPLE_PROMPTS.md`), it re-runs exactly
   those (via `CAUCE_TEST_CMD`, default `pytest`) in the task's own
   worktree first — a failure blocks the same way a conflict does: nothing
   pushed, task stays `claimed`, fix and re-run. Then it test-merges your
   branch against `main` in an isolated temp clone. If it conflicts,
   **nothing is pushed** and the task stays `claimed` — resolve the
   conflict by hand, then re-run the same command. If it merges cleanly:
   your branch is pushed, **merged into `main` for real and pushed** (not
   just a status flip), the now-redundant worktree and branch are cleaned
   up, `tasks.yaml` is updated to `done`, and any tasks that just became
   unblocked are printed (they are not auto-claimed).

4. **Or let the poller do the claiming for you:**
   ```bash
   python orchestration/scripts/poller.py --interval 30 --owner "Alice"
   ```
   Every interval it pulls, looks for an eligible task, and claims one
   automatically if you don't already have a claim in progress. It rings
   the terminal bell and prints `TASK READY: ...` — it never starts Claude
   Code or Cursor itself; you still do that by hand (or use `work.sh`
   instead of the poller, which does start the agent for you).

5. **Add a new task** (or use the model-requester form below):
   ```bash
   python orchestration/scripts/add_task.py \
     --title "Add pagination to /tasks" \
     --description "..." \
     --scope src/api/tasks.py --scope tests/test_tasks.py \
     --test-path tests/test_tasks.py \
     --depends-on T001 \
     --suggested-model sonnet
   ```
   `--test-path` is optional and repeatable — only add it for tasks worth
   gating on a real test run (see point 3 above and
   `orchestration/EXAMPLE_PROMPTS.md`).
   See `orchestration/EXAMPLE_PROMPTS.md` for what a task worth claiming
   actually looks like, and for a prompt that generates a whole first batch
   from your project's spec.

**Hard rule:** never hand-edit `tasks.yaml`. Every script above handles
concurrent pushes safely (`git pull --rebase` + retry, up to 5 attempts,
plus a machine-local lock so two processes sharing one checkout — e.g. two
`fleet.sh` agents — never race each other's git commands); a hand edit can
still race with someone else's claim and corrupt it.

## Running the two dashboards

They are separate apps, on separate ports, and neither needs to run 24/7
unless someone wants it available continuously.

**boss-dashboard** (read-only monitor, port 8000):
```bash
./orchestration/scripts/dashboard.sh
```
Open http://localhost:8000. It keeps its own local mirror clone
(`orchestration/boss-dashboard/_mirror` by default — see `CAUCE_REPO_URL` /
`CAUCE_MIRROR_PATH` env vars to point it elsewhere) so it never touches
anyone's actual working checkout. It polls `/api/state` every 5 seconds: a
view of agent lanes, the router's next pick per agent, a ready / blocked /
in progress / done board, per agent stats and a task detail panel (see
the Cauce v2 section above). No websockets — pure
polling, no write endpoints.

**model-requester** (write-only task intake, port 8001):
```bash
cd orchestration/model-requester
uvicorn app:app --port 8001
```
Open http://localhost:8001. A single form — title, description, one or
more scope paths, a multi-select of existing tasks for `depends_on`, and a
suggested-model dropdown — that calls `add_task.py`'s logic on submit,
commits, pushes, and shows the generated task id. It never polls for
monitoring; the only `GET` it exposes just lists current task ids/titles
to populate the dependency dropdown.

## Repo layout

```
AGENTS.md / CLAUDE.md        shared conventions for coding agents (fill in the TODOs)
.claude/skills/               placeholder Skills for the team to fill in
.github/workflows/ci.yml      placeholder CI (adjust to the real stack)
orchestration/                everything Cauce — self-contained, never product code
  tasks.yaml                  the task board (never hand-edit)
  discord_map.yaml            name -> Discord user id, for bot-DM mode
  HOW_CAUCE_WORKS.md          mechanical ground truth: claiming/scope/depends_on/test_paths
  EXAMPLE_PROMPTS.md           a well-written task, and a board-bootstrapping prompt
  scripts/
    setup.sh                  one-time per machine: venv, deps, git user.name
    work.sh                   claim the next task and launch the agent in its worktree
    finish.sh                 mark a task done, from anywhere
    autopilot.sh              the claim -> agent -> your review -> finish loop
    fleet.sh                  one autopilot.sh loop per agent CLI, in parallel
    dashboard.sh              serve boss-dashboard
    doctor.sh                 pre flight check before a hackathon
    claim_task.py / finish_task.py / add_task.py / poller.py
    router.py                 which task each agent takes, and with which model
    prompt.py / agent_cmd.py  the agent's initial prompt (handoffs, parallel work) and launch command
    task_event.py             escalate / release / note a task without hand edits
    local_config.py / init_wizard.py   per machine agents and switches (cauce init)
    agent_caps.py             resume / headless flags read from each CLI's --help
    memory.py / context_pack.py        project memory and code map for prompts
    session.py / headless.py  summary, review, checkpoint, tokens; helper agent calls
    plan.py / board_status.py cauce plan / cauce status
    validate_board.py         board sanity check (fleet.sh runs it first)
    check_merge.py / notify_discord.py / task_log.py / locked_git.py / common.py
  cauce                       the one command (cauce help)
  agents.yaml                 agent profiles for the router: strengths, cost, model per tier
  local.yaml                  this machine's agents and switches (gitignored, cauce init)
  tests/                      pytest suite (CI runs it)
  boss-dashboard/             read-only monitor (FastAPI, port 8000)
  model-requester/            write-only task intake (FastAPI, port 8001)
```

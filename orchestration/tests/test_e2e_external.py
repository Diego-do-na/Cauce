"""End to end in external target mode with real git: add, claim (router),
work + handoff, finish (merge), next prompt carries the handoff, failing
tests record an attempt, release and resume."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def sh(cmd, cwd, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)


@pytest.fixture()
def target(tmp_path):
    origin = tmp_path / "origin.git"
    repo = tmp_path / "cauce-e2e-fixture-repo"
    sh(["git", "init", "-q", "--bare", "-b", "main", str(origin)], tmp_path)
    sh(["git", "clone", "-q", str(origin), str(repo)], tmp_path)
    for args in (["config", "user.email", "t@t"], ["config", "user.name", "T"], ["checkout", "-q", "-b", "main"]):
        sh(["git", *args], repo)
    (repo / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-qm", "init"], repo)
    sh(["git", "push", "-q", "-u", "origin", "main"], repo)
    board_dir = SCRIPTS.parent / "boards" / repo.name
    env = {k: v for k, v in os.environ.items() if not k.startswith("CAUCE_")}
    env = dict(env, CAUCE_TARGET_REPO=str(repo), GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@t")
    # Empty (not absent): common.py's load_dotenv never overrides an existing
    # variable, so a real webhook in orchestration/.env stays silent in tests.
    env.update(DISCORD_WEBHOOK_URL="", DISCORD_BOT_TOKEN="", CAUCE_ROUTER="router", CAUCE_NO_DOTENV="1")
    yield repo, env, board_dir
    import shutil
    shutil.rmtree(board_dir, ignore_errors=True)


def run(script, *args, env, ok=True):
    r = sh([sys.executable, str(SCRIPTS / script), *args], SCRIPTS.parent, env)
    if ok:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


def board(board_dir):
    return {t["id"]: t for t in yaml.safe_load((board_dir / "tasks.yaml").read_text())["tasks"]}


def test_full_cycle(target):
    repo, env, board_dir = target
    if board_dir.exists():
        import shutil
        shutil.rmtree(board_dir)
    run("add_task.py", "--title", "API", "--description", "api", "--scope", "src/api/", env=env)
    run("add_task.py", "--title", "API tests", "--description", "t", "--scope", "tests/test_api.py",
        "--depends-on", "T001", "--test-path", "tests/test_api.py", env=env)
    run("validate_board.py", env=env)

    out = run("claim_task.py", "--owner", "me-claude", env=env).stdout
    assert "Claimed T001" in out and "route:" in out
    wt = repo.parent / "cauce-e2e-fixture-repo-task-T001"
    (wt / "src" / "api").mkdir(parents=True)
    (wt / "src" / "api" / "__init__.py").write_text("def ping():\n    return 'pong'\n")
    sh(["git", "add", "-A"], wt)
    sh(["git", "commit", "-qm", "feat: ping"], wt)
    (wt / ".cauce-handoff.md").write_text("ping() lives in src/api\n")
    assert sh(["git", "status", "--porcelain"], wt).stdout.strip() == ""  # handoff file is ignored
    run("finish_task.py", "--task-id", "T001", env=env)
    b = board(board_dir)
    assert b["T001"]["status"] == "done" and "ping() lives" in b["T001"]["handoff"]["notes"]
    assert "src/api/__init__.py" in b["T001"]["handoff"]["files"]

    run("claim_task.py", "--owner", "me-copilot", env=env)
    prompt = run("agent_cmd.py", "--agent", "copilot", "--task", "T002", "--print", env=env).stdout
    assert "ping() lives in src/api" in prompt and "--reasoning-effort low" in prompt

    wt2 = repo.parent / "cauce-e2e-fixture-repo-task-T002"
    (wt2 / "tests").mkdir()
    (wt2 / "tests" / "test_api.py").write_text("def test_x():\n    assert False, 'nope'\n")
    sh(["git", "add", "-A"], wt2)
    sh(["git", "commit", "-qm", "test"], wt2)
    r = run("finish_task.py", "--task-id", "T002", env=env, ok=False)
    assert r.returncode != 0
    b = board(board_dir)
    assert b["T002"]["attempts"] == 1 and "nope" in b["T002"]["last_failure"]
    retry = run("agent_cmd.py", "--agent", "copilot", "--task", "T002", "--print", env=env).stdout
    assert "attempt 2" in retry and "--reasoning-effort medium" in retry

    run("task_event.py", "release", "T002", env=env)
    out = run("claim_task.py", "--owner", "me-claude", env=env).stdout
    assert "resuming existing worktree" in out
    (wt2 / "tests" / "test_api.py").write_text("def test_x():\n    assert True\n")
    sh(["git", "commit", "-qam", "fix"], wt2)
    run("finish_task.py", "--task-id", "T002", env=env)
    assert board(board_dir)["T002"]["status"] == "done"
    assert "merge: T002" in sh(["git", "log", "--oneline", "-3", "main"], repo).stdout

"""CLI：退出碼契約、approve 只核准「被請求的 payload」、狀態檔命名與定位。"""

from __future__ import annotations

import io
import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
from fakes import BRANCH, REPO, FakeWorld, make_config
from harness import drive
from pr_autopilot import cli
from pr_autopilot.phases import Phase
from pr_autopilot.ports import UsageLimitReached
from pr_autopilot.state import StateStore, Status, default_state_dir


def run_cli(argv: list[str], world: FakeWorld, *, state_dir: Path) -> tuple[int, dict[str, object]]:
    out = io.StringIO()
    code = cli.main(
        [*argv, "--state-dir", str(state_dir), "--repo", REPO],
        ports_factory=lambda config: world.ports(),
        out=out,
    )
    text = out.getvalue().strip()
    return code, (json.loads(text.splitlines()[-1]) if text else {})


def world_at_first_human_gate(tmp_path: Path) -> tuple[FakeWorld, Path]:
    world = FakeWorld(tmp_path, commits=1)
    state_dir = tmp_path / "state"
    code, out = run_cli(["run", "--branch", BRANCH], world, state_dir=state_dir)
    assert (code, out["status"]) == (10, "waiting_human"), out
    return world, state_dir


def test_exit_code_contract_is_stable() -> None:
    assert cli.EXIT == {
        "done": 0,
        "waiting_human": 10,
        "waiting_agent": 11,
        "waiting_external": 12,
        "blocked": 13,
        "abandoned": 14,
        "paused_usage_limit": 75,
        "error": 2,
    }


def test_run_reports_waiting_agent_with_exit_11(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=0)
    code, out = run_cli(["run", "--branch", BRANCH], world, state_dir=tmp_path / "state")
    assert code == 11
    assert out["phase"] == "IMPLEMENT" and out["status"] == "waiting_agent"


def test_run_prints_one_json_object_with_the_state_file(tmp_path: Path) -> None:
    world, state_dir = world_at_first_human_gate(tmp_path)
    code, out = run_cli(["status", "--branch", BRANCH], world, state_dir=state_dir)
    assert code == 0
    assert out["pause"]["kind"] == "review_contract"
    assert Path(str(out["state_file"])).is_file()
    assert out["head_sha"]


def test_usage_limit_exits_75(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=0)
    world.fault(
        "agent.collect",
        UsageLimitReached("Claude usage limit reached. Your limit will reset at 5pm"),
    )
    code, out = run_cli(["run", "--branch", BRANCH], world, state_dir=tmp_path / "state")
    assert code == 75 and out["status"] == "paused_usage_limit"


def test_approve_grants_exactly_the_requested_payload(tmp_path: Path) -> None:
    world, state_dir = world_at_first_human_gate(tmp_path)
    code, out = run_cli(
        [
            "approve",
            "--branch",
            BRANCH,
            "--kind",
            "review_contract",
            "--statement",
            "contract 我看過了",
        ],
        world,
        state_dir=state_dir,
    )
    assert code == 0, out
    state = StateStore(Path(str(out["state_file"]))).load()
    assert state is not None
    rec = state.approvals["review_contract"]
    assert rec["statement"] == "contract 我看過了"
    assert rec["payload_digest"]


def test_approve_for_a_kind_that_was_not_requested_is_refused(tmp_path: Path) -> None:
    world, state_dir = world_at_first_human_gate(tmp_path)
    code, out = run_cli(
        ["approve", "--branch", BRANCH, "--kind", "merge", "--statement", "ok"],
        world,
        state_dir=state_dir,
    )
    assert code == 2
    assert "review_contract" in str(out["error"])
    state = StateStore(Path(str(out["state_file"]))).load()
    assert state is not None and state.approvals == {}


def test_approve_without_a_statement_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world, state_dir = world_at_first_human_gate(tmp_path)
    with pytest.raises(SystemExit) as ei:
        run_cli(
            ["approve", "--branch", BRANCH, "--kind", "review_contract"], world, state_dir=state_dir
        )
    assert ei.value.code == 2


def test_approve_merge_takes_the_version_bump_decision(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, commits=0)
    world.cleanup_safe = {BRANCH}
    state_dir = tmp_path / "state"
    store = StateStore(state_dir / "branch-feat-x.json", durable=False)
    drive(
        world,
        store,
        make_config(),
        stop_on=lambda r: r.phase is Phase.MERGE_APPROVAL and r.status is Status.WAITING_HUMAN,
    )
    code, out = run_cli(
        [
            "approve",
            "--branch",
            BRANCH,
            "--kind",
            "merge",
            "--statement",
            "看過了",
            "--extra",
            "version_bump=minor",
        ],
        world,
        state_dir=state_dir,
    )
    assert code == 0, out
    state = StateStore(Path(str(out["state_file"]))).load()
    assert state is not None and state.approvals["merge"]["extras"] == {"version_bump": "minor"}


def test_extra_must_be_key_value(tmp_path: Path) -> None:
    world, state_dir = world_at_first_human_gate(tmp_path)
    code, out = run_cli(
        [
            "approve",
            "--branch",
            BRANCH,
            "--kind",
            "review_contract",
            "--statement",
            "ok",
            "--extra",
            "oops",
        ],
        world,
        state_dir=state_dir,
    )
    assert code == 2 and "key=value" in str(out["error"])


def test_second_concurrent_run_is_refused_with_error_exit(tmp_path: Path) -> None:
    world, state_dir = world_at_first_human_gate(tmp_path)
    store = StateStore(next(state_dir.glob("*.json")), durable=False)
    with store.lock():
        code, out = run_cli(["run", "--branch", BRANCH], world, state_dir=state_dir)
    assert code == 2 and "lock" in str(out["error"]).lower()


def test_state_file_is_named_by_pr_when_known_and_by_branch_otherwise(tmp_path: Path) -> None:
    world, state_dir = world_at_first_human_gate(tmp_path)
    assert (state_dir / "branch-feat-x.json").is_file()
    # PR 建立後，用 --pr 仍然找得到同一個檔案
    drive_state = StateStore(state_dir / "branch-feat-x.json", durable=False).load()
    assert drive_state is not None
    drive_state.pr = 101
    StateStore(state_dir / "branch-feat-x.json", durable=False).save(drive_state)
    code, out = run_cli(["status", "--pr", "101"], world, state_dir=state_dir)
    assert code == 0 and out["pr"] == 101


def test_status_for_an_unknown_pr_is_an_error(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path)
    code, out = run_cli(["status", "--pr", "999"], world, state_dir=tmp_path / "state")
    assert code == 2 and "no state" in str(out["error"]).lower()


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("https://github.com/heyu-ai/yibi-stack.git", "heyu-ai/yibi-stack"),
        ("https://github.com/heyu-ai/yibi-stack", "heyu-ai/yibi-stack"),
        ("git@github.com:heyu-ai/yibi-stack.git", "heyu-ai/yibi-stack"),
        ("ssh://git@github.com/heyu-ai/yibi-stack.git", "heyu-ai/yibi-stack"),
    ],
)
def test_repo_slug_is_parsed_from_remote_urls(url: str, slug: str) -> None:
    assert cli.parse_repo_slug(url) == slug


@pytest.mark.parametrize("bad", ["", "not a url", "https://example.com/"])
def test_unparseable_remote_url_is_rejected(bad: str) -> None:
    with pytest.raises(ValueError, match="repo"):
        cli.parse_repo_slug(bad)


@pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")
def test_default_state_dir_survives_worktree_removal(tmp_path: Path) -> None:
    """狀態必須放在 git common dir：清理 worktree 時不會跟著消失。"""
    main = tmp_path / "main"
    subprocess.run(["git", "init", "-q", "-b", "main", str(main)], check=True, timeout=30)  # nosec B603 B607
    (main / "a").write_text("x", encoding="utf-8")
    env = ["git", "-c", "user.name=t", "-c", "user.email=t@e.com"]
    subprocess.run([*env, "-C", str(main), "add", "a"], check=True, timeout=30)  # nosec B603
    subprocess.run([*env, "-C", str(main), "commit", "-qm", "i"], check=True, timeout=30)  # nosec B603
    wt = tmp_path / "wt"
    subprocess.run(
        [*env, "-C", str(main), "worktree", "add", "-q", "-b", "feat", str(wt)],
        check=True,
        timeout=30,
    )  # nosec B603

    common = cli.resolve_git_common_dir(wt)
    assert common == (main / ".git").resolve()
    state = default_state_dir(git_common_dir=common, repo=REPO)
    assert wt.resolve() not in state.parents

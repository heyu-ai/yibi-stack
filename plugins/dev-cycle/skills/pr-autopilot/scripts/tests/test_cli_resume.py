"""production 路徑的 resume：第一次 run 的設定要存進 state，之後只帶 --branch／--repo 就能接續。

先前所有 CLI 測試都走 ports_factory，production 路徑（_production_ports）零覆蓋，所以沒抓到：
run 設定（reviewer 指令、PR body、voices、merge mode）沒存進 state，handover 印出的
`run --branch --repo` 一跑就因缺 --reviewer-cmd 失敗；漏帶 --pr-body-file 則 digest 變成空字串的
雜湊，核准失效並可能建出空 body 的 PR。這裡用真實 git（本機 bare remote）加一個假的 gh 驗證。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess  # nosec B404
from pathlib import Path

import pytest
from pr_autopilot import cli
from pr_autopilot.phases import Phase
from pr_autopilot.runner import Runner
from pr_autopilot.state import StateStore

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")

BODY = "## Review Contract\n### Goal\n把 X 做完\n"

FAKE_GH = r"""#!/usr/bin/env python3
import json, os, subprocess, sys

state_path = os.environ["FAKE_GH_STATE"]
remote = os.environ["FAKE_GH_REMOTE"]
try:
    state = json.load(open(state_path))
except FileNotFoundError:
    state = {"creates": 0, "body": None, "labels": [], "branch": None}
args = sys.argv[1:]


def save():
    json.dump(state, open(state_path, "w"))


def head():
    out = subprocess.run(["git", "--git-dir", remote, "rev-parse", "refs/heads/" + state["branch"]],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def pr():
    return {"number": 101, "state": "OPEN", "headRefOid": head(), "headRefName": state["branch"],
            "baseRefName": "main", "isDraft": False, "mergeStateStatus": "CLEAN",
            "mergeCommit": None, "url": "https://github.com/acme/widgets/pull/101"}


def flag(name):
    return args[args.index(name) + 1]


if args[:2] == ["pr", "list"]:
    print(json.dumps([pr()] if state["creates"] else []))
elif args[:2] == ["pr", "create"]:
    state["creates"] += 1
    state["branch"] = flag("--head")
    state["body"] = open(flag("--body-file")).read()
    save()
    print("https://github.com/acme/widgets/pull/101")
elif args[:2] == ["pr", "view"]:
    print(json.dumps({"labels": [{"name": n} for n in state["labels"]]}
                     if flag("--json") == "labels" else pr()))
elif args[:2] == ["label", "list"]:
    print(json.dumps([{"name": "review-in-progress"}]))
elif args[:2] == ["pr", "edit"]:
    if "--add-label" in args:
        state["labels"].append(flag("--add-label"))
    save()
elif args[:2] == ["pr", "checks"]:
    sys.stderr.write("no checks reported on the '" + state["branch"] + "' branch\n")
    sys.exit(1)
else:
    sys.stderr.write("fake gh: unexpected " + " ".join(args) + "\n")
    sys.exit(99)
"""


def git(*args: str, cwd: Path) -> str:
    out = subprocess.run(  # nosec B603 B607
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return out.stdout.strip()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    remote = tmp_path / "origin.git"
    work = tmp_path / "work"
    git("init", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    git("clone", str(remote), str(work), cwd=tmp_path)
    (work / "a.txt").write_text("base\n", encoding="utf-8")
    git("add", "a.txt", cwd=work)
    git("commit", "-m", "init", cwd=work)
    git("branch", "-M", "main", cwd=work)
    git("push", "-u", "origin", "main", cwd=work)
    git("checkout", "-b", "feat/x", cwd=work)
    (work / "a.txt").write_text("feature\n", encoding="utf-8")
    git("commit", "-am", "feature", cwd=work)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GH_STATE", str(tmp_path / "gh-state.json"))
    monkeypatch.setenv("FAKE_GH_REMOTE", str(remote))
    body = tmp_path / "body.md"
    body.write_text(BODY, encoding="utf-8")
    return {
        "work": work,
        "state": tmp_path / "state",
        "body": body,
        "gh_state": tmp_path / "gh-state.json",
    }


def run(argv: list[str], env: dict[str, Path]) -> tuple[int, dict[str, object]]:
    out = io.StringIO()
    code = cli.main(
        [*argv, "--repo", "acme/widgets", "--state-dir", str(env["state"])],
        out=out,
        cwd=env["work"],
    )
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


def test_second_run_resumes_with_only_branch_and_repo(env: dict[str, Path]) -> None:
    code, out = run(
        [
            "run",
            "--branch", "feat/x",
            "--reviewer-cmd", "claude=true",
            "--reviewer-cmd", "codex=true",
            "--pr-body-file", str(env["body"]),
            "--pr-title", "feat: x",
            "--poll-budget", "1",
        ],
        env,
    )  # fmt: skip
    assert code == 10 and out["pause"]["kind"] == "review_contract"  # type: ignore[index]

    code, out = run(
        [
            "approve",
            "--branch",
            "feat/x",
            "--kind",
            "review_contract",
            "--statement",
            "contract 看過了",
        ],
        env,
    )
    assert code == 0, out

    # handover 印出的續跑指令只有 --branch 與 --repo（加上與環境相關的 poll 預算）
    code, out = run(["run", "--branch", "feat/x", "--poll-budget", "1"], env)

    assert code == 12, out  # waiting_external：PR 已建立，正在等 CI 註冊
    assert out["phase"] == "CI_REGISTERED"
    gh_state = json.loads(env["gh_state"].read_text(encoding="utf-8"))
    assert gh_state["creates"] == 1
    assert gh_state["body"] == BODY, "第二次沒有帶 --pr-body-file，仍要用第一次存下的 body"
    assert gh_state["labels"] == ["review-in-progress"]


def test_run_config_is_persisted_in_the_state_file(env: dict[str, Path]) -> None:
    run(
        [
            "run", "--branch", "feat/x",
            "--reviewer-cmd", "claude=echo hi",
            "--voices", "claude",
            "--merge-mode", "auto",
            "--pr-body-file", str(env["body"]),
            "--pr-title", "feat: x",
        ],
        env,
    )  # fmt: skip
    state = StateStore(next(env["state"].glob("*.json"))).load()
    assert state is not None and state.run_config is not None
    cfg = state.run_config
    assert cfg["voices"] == ["claude"]
    assert cfg["merge_mode"] == "auto"
    assert cfg["pr_body"] == BODY and cfg["pr_title"] == "feat: x"
    assert cfg["reviewer_cmds"] == {"claude": ["echo", "hi"]}


def test_explicit_flags_override_the_stored_config(env: dict[str, Path]) -> None:
    base = ["run", "--branch", "feat/x", "--reviewer-cmd", "claude=true", "--voices", "claude"]
    run([*base, "--merge-mode", "manual", "--pr-body-file", str(env["body"])], env)
    run([*base, "--merge-mode", "auto"], env)
    state = StateStore(next(env["state"].glob("*.json"))).load()
    assert state is not None and state.run_config is not None
    assert state.run_config["merge_mode"] == "auto"
    assert state.run_config["pr_body"] == BODY, "沒有再帶的設定沿用之前存的"


def test_a_first_run_without_a_reviewer_command_fails_early(env: dict[str, Path]) -> None:
    code, out = run(["run", "--branch", "feat/x", "--pr-body-file", str(env["body"])], env)
    assert code == 2 and "reviewer-cmd" in str(out["error"])
    assert not list(env["state"].glob("*.json")), "設定不完整時不應建立狀態檔"


def test_effective_run_config_precedence() -> None:
    defaults = cli.effective_run_config({}, None)
    assert defaults["merge_mode"] == "manual" and defaults["voices"] == ["claude", "codex"]
    stored = {"merge_mode": "auto", "pr_body": "舊"}
    assert cli.effective_run_config({}, stored)["merge_mode"] == "auto"
    merged = cli.effective_run_config({"merge_mode": "manual"}, stored)
    assert merged["merge_mode"] == "manual" and merged["pr_body"] == "舊"


def test_runner_persists_run_config_and_does_not_clobber_it_when_not_given(tmp_path: Path) -> None:
    from fakes import FakeWorld, make_config
    from harness import new_store

    world, store, config = FakeWorld(tmp_path, commits=1), new_store(tmp_path), make_config()
    Runner(store, world.ports(), config, run_config={"merge_mode": "auto"}).run()
    assert store.load().run_config == {"merge_mode": "auto"}  # type: ignore[union-attr]
    Runner(store, world.ports(), config).run()
    assert store.load().run_config == {"merge_mode": "auto"}  # type: ignore[union-attr]
    Runner(store, world.ports(), config, run_config={"merge_mode": "manual"}).run()
    assert store.load().run_config == {"merge_mode": "manual"}  # type: ignore[union-attr]


def test_cli_poll_budget_default_stays_under_the_bash_tool_timeout() -> None:
    """Bash 工具預設 timeout 是 120 秒；預設輪詢預算必須低於它，否則 CI pending 時會被工具砍掉。"""
    args = cli.build_parser().parse_args(["run"])
    assert 0 < args.poll_budget < 120


def test_phase_after_the_first_halt_is_push(env: dict[str, Path]) -> None:
    run(
        ["run", "--branch", "feat/x", "--reviewer-cmd", "claude=true", "--voices", "claude",
         "--pr-body-file", str(env["body"])],
        env,
    )  # fmt: skip
    state = StateStore(next(env["state"].glob("*.json"))).load()
    assert state is not None and state.phase is Phase.PUSH

"""檔案式 AgentWork、ManualMerger、CommandReviewers、clean-wt、mycelium、handover 的 adapter 測試。"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import time
from pathlib import Path

import pytest
from pr_autopilot.adapters import (
    CleanupError,
    CleanWtCleaner,
    CommandReviewers,
    FileAgentWork,
    FileHandover,
    ManualMergeOnly,
    ManualMerger,
    MyceliumRetroStore,
    RetroUnavailable,
)
from pr_autopilot.ports import ShellResult, WorkRequest


class Scripted:
    def __init__(self, *steps: tuple[list[str], ShellResult]) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def run(self, argv: list[str], **kw: object) -> ShellResult:
        self.calls.append((argv, kw))
        assert self.steps, f"多餘的呼叫：{argv}"
        prefix, result = self.steps.pop(0)
        assert argv[: len(prefix)] == prefix, f"預期 {prefix}，實際 {argv}"
        return result


# ------------------------------------------------------------ FileAgentWork


def req(key: str = "fix:1:abc", **payload: object) -> WorkRequest:
    return WorkRequest(kind="review_fix", key=key, payload=dict(payload) or {"findings": ["F1"]})


def test_submit_writes_machine_and_human_readable_requests(tmp_path: Path) -> None:
    work = FileAgentWork(tmp_path)
    assert work.submit(req()) == "fix:1:abc"
    files = sorted(p.name for p in tmp_path.iterdir())
    assert any(f.endswith(".request.json") for f in files)
    md = next(p for p in tmp_path.iterdir() if p.suffix == ".md").read_text(encoding="utf-8")
    assert "review_fix" in md and "F1" in md
    assert ".result.json" in md, "要告訴 agent 結果寫到哪裡"


def test_submit_is_idempotent_for_the_same_request(tmp_path: Path) -> None:
    work = FileAgentWork(tmp_path)
    work.submit(req())
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    work.submit(req())
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_submit_refuses_a_different_payload_under_the_same_key(tmp_path: Path) -> None:
    work = FileAgentWork(tmp_path)
    work.submit(req(findings=["F1"]))
    with pytest.raises(ValueError, match="key"):
        work.submit(req(findings=["F2"]))


def result_file(directory: Path) -> Path:
    """agent 應該把結果寫到哪裡：與 request 同名，只把 .request. 換成 .result."""
    request_file = next(p for p in directory.iterdir() if p.name.endswith(".request.json"))
    return request_file.with_name(request_file.name.replace(".request.", ".result."))


def test_collect_waits_for_the_result_file(tmp_path: Path) -> None:
    work = FileAgentWork(tmp_path)
    work.submit(req())
    assert work.collect("fix:1:abc") is None
    result_file(tmp_path).write_text(
        json.dumps({"ok": True, "payload": {"head_sha": "abc"}}), encoding="utf-8"
    )
    got = work.collect("fix:1:abc")
    assert got is not None and got.ok and got.payload == {"head_sha": "abc"}


@pytest.mark.parametrize(
    "bad", ["{ nope", "[]", json.dumps({"payload": {}}), json.dumps({"ok": "yes", "payload": {}})]
)
def test_malformed_result_is_an_error_not_a_pending_result(tmp_path: Path, bad: str) -> None:
    work = FileAgentWork(tmp_path)
    work.submit(req())
    result_file(tmp_path).write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError, match="result"):
        work.collect("fix:1:abc")


def test_keys_with_path_separators_cannot_escape_the_directory(tmp_path: Path) -> None:
    work = FileAgentWork(tmp_path / "work")
    work.submit(req(key="../../etc/passwd:1"))
    produced = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert produced and all((tmp_path / "work") in p.parents for p in produced)


def test_distinct_keys_never_collide_after_sanitising(tmp_path: Path) -> None:
    work = FileAgentWork(tmp_path)
    work.submit(req(key="a:b"))
    work.submit(req(key="a/b"))
    assert len([p for p in tmp_path.iterdir() if p.name.endswith(".request.json")]) == 2


# --------------------------------------------------------------- ManualMerger


def test_manual_merger_prints_the_human_command_and_cannot_merge() -> None:
    m = ManualMerger()
    text = m.instruction(5, "h" * 40)
    assert text.splitlines()[0] == (
        f"! gh pr merge 5 --squash --delete-branch --match-head-commit {'h' * 40}"
    )
    assert "主 repo" in text, (
        "要提醒從主 repo 目錄執行（worktree 內會 'main is already used by worktree'）"
    )
    assert "h" * 40 in text
    with pytest.raises(ManualMergeOnly):
        m.merge(5, "h" * 40)


def test_gh_merger_pins_the_approved_head_so_a_moved_head_cannot_be_merged() -> None:
    """auto 模式的 merge 以 --match-head-commit 綁住核准的 head：gh 端也會拒絕已移動的 head。"""
    from pr_autopilot.adapters import GhMerger

    shell = Scripted((["gh", "pr", "merge", "5"], ShellResult(0, "", "")))
    merger = GhMerger(shell, repo="acme/widgets")
    assert merger.auto is True
    merger.merge(5, "h" * 40)
    argv = shell.calls[0][0]
    assert argv[argv.index("--match-head-commit") + 1] == "h" * 40
    assert "--squash" in argv and "--delete-branch" in argv


def test_gh_merger_failure_is_an_error() -> None:
    from pr_autopilot.adapters import GhMerger
    from pr_autopilot.ports import GhError

    shell = Scripted(
        (["gh"], ShellResult(1, "", "Head branch was modified. Review and try the merge again."))
    )
    with pytest.raises(GhError, match="modified"):
        GhMerger(shell, repo=None).merge(5, "h" * 40)


# ------------------------------------------------------------ CommandReviewers


def wait_for(poll, job: str, *, timeout: float = 10.0):  # type: ignore[no-untyped-def]
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = poll(job)
        if st.state != "running":
            return st
        time.sleep(0.05)
    raise AssertionError("job 沒有在時限內結束")


def test_reviewer_job_success_with_result_reports_the_sha256(tmp_path: Path) -> None:
    rv = CommandReviewers(
        tmp_path, {"claude": ["bash", "-c", 'echo "review body" > "$PR_AUTOPILOT_RESULT"']}
    )
    job = rv.dispatch(voice="claude", round=1, head_sha="abc")
    st = wait_for(rv.poll, job)
    assert st.state == "success" and st.result_present
    body = (tmp_path / job / "result.md").read_bytes()
    assert st.report_sha256 == hashlib.sha256(body).hexdigest()


def test_reviewer_exit_zero_without_a_result_file_is_success_without_result(tmp_path: Path) -> None:
    rv = CommandReviewers(tmp_path, {"codex": ["bash", "-c", "true"]})
    st = wait_for(rv.poll, rv.dispatch(voice="codex", round=1, head_sha="abc"))
    assert st.state == "success" and st.result_present is False


def test_reviewer_empty_result_file_does_not_count_as_a_result(tmp_path: Path) -> None:
    rv = CommandReviewers(tmp_path, {"codex": ["bash", "-c", ': > "$PR_AUTOPILOT_RESULT"']})
    st = wait_for(rv.poll, rv.dispatch(voice="codex", round=1, head_sha="abc"))
    assert st.result_present is False


def test_reviewer_nonzero_exit_is_failed_with_the_exit_code(tmp_path: Path) -> None:
    rv = CommandReviewers(tmp_path, {"codex": ["bash", "-c", "exit 3"]})
    st = wait_for(rv.poll, rv.dispatch(voice="codex", round=1, head_sha="abc"))
    assert st.state == "failed" and "exit 3" in st.reason


def test_reviewer_receives_its_context_via_environment(tmp_path: Path) -> None:
    cmd = [
        "bash",
        "-c",
        'echo "$PR_AUTOPILOT_VOICE $PR_AUTOPILOT_ROUND $PR_AUTOPILOT_HEAD" > "$PR_AUTOPILOT_RESULT"',
    ]
    rv = CommandReviewers(tmp_path, {"claude": cmd})
    job = rv.dispatch(voice="claude", round=2, head_sha="deadbeef")
    wait_for(rv.poll, job)
    assert (tmp_path / job / "result.md").read_text(encoding="utf-8").strip() == "claude 2 deadbeef"


def test_dispatch_is_idempotent_and_does_not_run_the_command_twice(tmp_path: Path) -> None:
    counter = tmp_path / "runs.txt"
    cmd = ["bash", "-c", f'echo run >> "{counter}"; echo ok > "$PR_AUTOPILOT_RESULT"']
    rv = CommandReviewers(tmp_path / "jobs", {"claude": cmd})
    first = rv.dispatch(voice="claude", round=1, head_sha="abc")
    wait_for(rv.poll, first)
    second = rv.dispatch(voice="claude", round=1, head_sha="abc")
    assert first == second
    time.sleep(0.2)
    assert counter.read_text(encoding="utf-8").count("run") == 1


def test_a_running_job_is_reported_running_and_a_killed_one_failed(tmp_path: Path) -> None:
    rv = CommandReviewers(tmp_path, {"claude": ["bash", "-c", "sleep 30"]})
    job = rv.dispatch(voice="claude", round=1, head_sha="abc")
    assert rv.poll(job).state == "running"
    pid = int((tmp_path / job / "pid").read_text(encoding="utf-8"))
    os.killpg(os.getpgid(pid), signal.SIGKILL)
    st = wait_for(rv.poll, job)
    assert st.state == "failed" and ("killed" in st.reason or "crash" in st.reason)


def test_unknown_voice_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="voice"):
        CommandReviewers(tmp_path, {}).dispatch(voice="gemini", round=1, head_sha="abc")


# --------------------------------------------------------------- CleanWtCleaner

# 實測（2026-11-29）：bash commands/scripts/clean_wt.sh（報告模式，節錄）
REPORT = """\
── 同步 remote 狀態（fetch --prune）──

══ SAFE：可刪除（已證實內容在 origin/main）══
  fix/675-checkpoint-human-review  [併回 origin/main 為 no-op（merge-tree 內容比對）; 僅本地]
  fix/rel-c01-skill-arg-mismatch  [tip 已是 origin/main 的祖先; 僅本地]

══ KEEP：保留 ══
  worktree-pr-autopilot  (worktree 被 lock，可能有 session 正在使用：/Users/x/.claude/worktrees/pr-autopilot)
  worktree-pr-autopilot-impl  (呼叫端所在分支)

══ BLOCKED：有無法確認或未提交的內容，不自動處理 ══
  (無)

══ REVIEW：無證據顯示內容已進 origin/main，需人工判斷 ══
  docs/rule11-decision-table-crossref  (63d 未更新, 3 個獨有 commit) [STALE]

（預設只報告。確認 SAFE 清單無誤後，才執行刪除。）
核准後執行刪除，請原樣使用這組參數：--apply --base main --stale-days 30 --only fix/675-checkpoint-human-review --only fix/rel-c01-skill-arg-mismatch
"""

APPLY_OK = """\
── 執行刪除（僅 SAFE 且列在 --only 的分支）──
  [OK] worktree 已移除：/x/wt
  [OK] 分支已刪除：fix/675-checkpoint-human-review

剩餘分支：
  main

[OK] 完成
"""

SCRIPT = Path("/repo/commands/scripts/clean_wt.sh")


def test_report_parses_the_real_clean_wt_output() -> None:
    shell = Scripted((["bash", str(SCRIPT)], ShellResult(0, REPORT, "")))
    rep = CleanWtCleaner(shell, SCRIPT).report()
    assert rep.safe == ("fix/675-checkpoint-human-review", "fix/rel-c01-skill-arg-mismatch")
    assert rep.keep == ("worktree-pr-autopilot", "worktree-pr-autopilot-impl")
    assert rep.review == ("docs/rule11-decision-table-crossref",)
    assert rep.blocked == ()
    assert "--apply" not in shell.calls[0][0], "報告模式絕不帶 --apply"


def test_report_failure_is_an_error_not_an_empty_report() -> None:
    shell = Scripted((["bash"], ShellResult(1, "", "[FAIL] 不在 git repo 內")))
    with pytest.raises(CleanupError, match="git repo"):
        CleanWtCleaner(shell, SCRIPT).report()


def test_report_with_no_recognisable_sections_is_an_error() -> None:
    shell = Scripted((["bash"], ShellResult(0, "totally different output", "")))
    with pytest.raises(CleanupError, match="格式|SAFE"):
        CleanWtCleaner(shell, SCRIPT).report()


def test_apply_passes_only_the_approved_branches_and_reads_the_deletions() -> None:
    shell = Scripted((["bash", str(SCRIPT), "--apply"], ShellResult(0, APPLY_OK, "")))
    res = CleanWtCleaner(shell, SCRIPT).apply(["fix/675-checkpoint-human-review"])
    argv = shell.calls[0][0]
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--only"] == [
        "fix/675-checkpoint-human-review"
    ]
    assert res.deleted == ("fix/675-checkpoint-human-review",) and res.kept == () and res.ok


def test_apply_refuses_an_empty_approval_list() -> None:
    with pytest.raises(ValueError, match="only"):
        CleanWtCleaner(Scripted(), SCRIPT).apply([])


def test_apply_with_a_partial_failure_reports_what_was_not_deleted() -> None:
    shell = Scripted(
        (
            ["bash"],
            ShellResult(
                1,
                APPLY_OK,
                "  [WARN] --only 核准的分支重新分類後已不是 SAFE，不刪除：b\n[FAIL] 有項目刪除或清理失敗",
            ),
        )
    )
    res = CleanWtCleaner(shell, SCRIPT).apply(["fix/675-checkpoint-human-review", "b"])
    assert res.deleted == ("fix/675-checkpoint-human-review",)
    assert res.kept == ("b",)
    assert res.ok is False and "清理失敗" in res.detail


# ---------------------------------------------------------- MyceliumRetroStore


def test_retro_find_returns_the_id_of_the_matching_record() -> None:
    body = json.dumps([{"id": "r-1", "pr_number": 678}])
    shell = Scripted((["mycelium", "retro", "search"], ShellResult(0, body, "")))
    assert MyceliumRetroStore(shell, project="yibi-stack").find(678) == "r-1"
    argv = shell.calls[0][0]
    assert argv[argv.index("--pr-number") + 1] == "678"
    assert argv[argv.index("--project") + 1] == "yibi-stack"
    assert "--json" in argv


def test_retro_find_returns_none_only_for_an_empty_list() -> None:
    shell = Scripted((["mycelium"], ShellResult(0, "[]\n", "")))
    assert MyceliumRetroStore(shell, project="p").find(1) is None


def test_retro_find_ignores_records_of_other_prs() -> None:
    body = json.dumps([{"id": "r-9", "pr_number": 9}])
    assert (
        MyceliumRetroStore(Scripted((["mycelium"], ShellResult(0, body, ""))), project="p").find(1)
        is None
    )


@pytest.mark.parametrize(
    "result",
    [ShellResult(1, "", "boom"), ShellResult(0, "(無符合記錄)", ""), ShellResult(0, "{}", "")],
)
def test_retro_find_errors_are_not_read_as_no_retro(result: ShellResult) -> None:
    """查詢失敗不是「沒有 retro」：否則會重複寫入（lessons add 是無條件 INSERT）。"""
    with pytest.raises(RetroUnavailable):
        MyceliumRetroStore(Scripted((["mycelium"], result)), project="p").find(1)


def test_missing_mycelium_binary_is_unavailable_not_none() -> None:
    class Missing:
        def run(self, argv: list[str], **_: object) -> ShellResult:
            raise FileNotFoundError("mycelium")

    with pytest.raises(RetroUnavailable):
        MyceliumRetroStore(Missing(), project="p").find(1)  # type: ignore[arg-type]


# ----------------------------------------------------------------- FileHandover


def test_handover_is_written_to_a_file(tmp_path: Path) -> None:
    path = FileHandover(tmp_path).write(101, "# 交班\n下一步：run")
    assert Path(path).read_text(encoding="utf-8").startswith("# 交班")
    assert Path(path).parent == tmp_path and "101" in Path(path).name


def test_handover_without_pr_still_has_a_name(tmp_path: Path) -> None:
    path = FileHandover(tmp_path).write(None, "x")
    assert Path(path).is_file()


def test_handover_is_also_sent_to_mycelium_best_effort(tmp_path: Path) -> None:
    shell = Scripted((["mycelium", "handover", "write"], ShellResult(0, "ok", "")))
    path = FileHandover(tmp_path, shell=shell).write(101, "交班內容")
    argv, _ = shell.calls[0]
    payload_file = Path(argv[argv.index("--from-file") + 1])
    assert payload_file.parent == tmp_path, "payload 檔留在 handover 目錄，不丟進 /tmp"
    payload = json.loads(payload_file.read_text(encoding="utf-8"))
    assert {"session_type", "topic", "summary", "next"} <= set(payload)
    assert payload["session_type"] in {"sdd", "debug", "discussion", "admin"}
    assert "101" in payload["topic"]
    assert "WARN" not in Path(path).read_text(encoding="utf-8")


def test_mycelium_failure_never_loses_the_handover(tmp_path: Path) -> None:
    shell = Scripted((["mycelium"], ShellResult(1, "", "db locked")))
    path = FileHandover(tmp_path, shell=shell).write(101, "交班內容")
    text = Path(path).read_text(encoding="utf-8")
    assert "交班內容" in text and "WARN" in text and "db locked" in text

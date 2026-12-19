"""GhCli：以 **真實 gh 2.105.0 輸出**（2026-11-29 實測）為樣本的解析與錯誤分類測試。

最重要的一條：``gh pr checks`` 在「尚無任何 check」與「PR 不存在」時都是 exit 1，
兩者只能靠 stderr 文字區分；把後者當成「沒有 check」會讓 autopilot 永遠等一個不存在的 PR。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pr_autopilot.adapters import GhCli, HeadMovedError, LabelMissing
from pr_autopilot.ports import GhDataError, GhError, ShellResult

REPO = "heyu-ai/yibi-stack"
HEAD = "bb37ef2198b9380d46c2a482bebc614cc2d72ff4"

# 實測：gh pr view 678 --json state,mergeCommit,headRefOid,headRefName,baseRefName,isDraft,...
PR_678 = {
    "baseRefName": "main",
    "headRefName": "fix/675-checkpoint-human-review",
    "headRefOid": HEAD,
    "isDraft": False,
    "mergeCommit": {"oid": "90b6066b64438a9cdd635ff6267e558e025cc86f"},
    "mergeStateStatus": "UNKNOWN",
    "number": 678,
    "state": "MERGED",
    "url": "https://github.com/heyu-ai/yibi-stack/pull/678",
}

# 實測：gh pr checks 678 --json name,state,bucket,link,workflow,startedAt,completedAt
CHECKS_678 = [
    {
        "bucket": "pass",
        "completedAt": "2026-11-27T08:46:30Z",
        "link": "https://github.com/heyu-ai/yibi-stack/runs/140402125805",
        "name": "CodeQL",
        "startedAt": "2026-11-27T08:46:27Z",
        "state": "SUCCESS",
        "workflow": "",
    },
    {
        "bucket": "pass",
        "completedAt": "2026-11-27T08:51:13Z",
        "link": "https://github.com/heyu-ai/yibi-stack/actions/runs/45968206517/job/140401910889",
        "name": "check",
        "startedAt": "2026-11-27T08:45:59Z",
        "state": "SUCCESS",
        "workflow": "CI",
    },
    {
        "bucket": "pass",
        "completedAt": "2026-11-27T08:46:37Z",
        "link": "https://github.com/heyu-ai/yibi-stack/actions/runs/45968200749/job/140401899674",
        "name": "Analyze (actions)",
        "startedAt": "2026-11-27T08:45:57Z",
        "state": "SUCCESS",
        "workflow": "CodeQL",
    },
]

# 實測：gh run list --commit <sha> --json databaseId,name,status,conclusion,headSha,workflowName
RUNS_678 = [
    {
        "conclusion": "success",
        "databaseId": 45968206517,
        "headSha": HEAD,
        "name": "CI",
        "status": "completed",
        "workflowName": "CI",
    },
    {
        "conclusion": "success",
        "databaseId": 45968200749,
        "headSha": HEAD,
        "name": "PR #678",
        "status": "completed",
        "workflowName": "CodeQL",
    },
]

NO_CHECKS = "no checks reported on the 'worktree-update-readme' branch"  # 實測，exit 1
NOT_FOUND = "GraphQL: Could not resolve to a PullRequest with the number of 99999999. (repository.pullRequest)"  # 實測，exit 1


def ok(obj: object) -> ShellResult:
    return ShellResult(returncode=0, stdout=json.dumps(obj), stderr="")


class ScriptedShell:
    """依序回應；每一步斷言 argv 前綴，確保 adapter 發出的是預期的指令序列。"""

    def __init__(self, *steps: tuple[list[str], ShellResult]) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def run(self, argv: list[str], **kw: object) -> ShellResult:
        self.calls.append((argv, kw))
        assert self.steps, f"多餘的呼叫：{argv}"
        prefix, result = self.steps.pop(0)
        assert argv[: len(prefix)] == prefix, f"預期 {prefix}，實際 {argv}"
        return result

    def done(self) -> None:
        assert not self.steps, f"還有未使用的步驟：{self.steps}"


def gh(shell: ScriptedShell, repo: str | None = REPO) -> GhCli:
    return GhCli(shell, repo=repo, head_owner="heyu-ai")


# ------------------------------------------------------------------ view_pr


def test_view_pr_parses_real_output() -> None:
    shell = ScriptedShell((["gh", "pr", "view", "678"], ok(PR_678)))
    pr = gh(shell).view_pr(678)
    assert (pr.number, pr.state, pr.head_sha, pr.head_ref, pr.base_ref) == (
        678,
        "MERGED",
        HEAD,
        "fix/675-checkpoint-human-review",
        "main",
    )
    assert pr.merge_commit == "90b6066b64438a9cdd635ff6267e558e025cc86f"
    assert pr.is_draft is False
    argv = shell.calls[0][0]
    assert argv[argv.index("--repo") + 1] == REPO
    fields = set(argv[argv.index("--json") + 1].split(","))
    assert fields >= {
        "number",
        "state",
        "headRefOid",
        "headRefName",
        "baseRefName",
        "isDraft",
        "mergeStateStatus",
        "mergeCommit",
        "url",
    }
    shell.done()


def test_view_pr_open_has_no_merge_commit() -> None:
    shell = ScriptedShell(
        (["gh", "pr", "view"], ok({**PR_678, "state": "OPEN", "mergeCommit": None}))
    )
    assert gh(shell).view_pr(678).merge_commit is None


def test_view_pr_without_repo_omits_the_flag() -> None:
    shell = ScriptedShell((["gh", "pr", "view"], ok(PR_678)))
    gh(shell, repo=None).view_pr(678)
    assert "--repo" not in shell.calls[0][0]


@pytest.mark.parametrize("bad", ["", "not json", "[]", '{"number": 678}'])
def test_view_pr_malformed_output_is_an_error_not_an_empty_pr(bad: str) -> None:
    shell = ScriptedShell((["gh"], ShellResult(returncode=0, stdout=bad, stderr="")))
    with pytest.raises(GhError, match="malformed|格式"):
        gh(shell).view_pr(678)


def test_gh_failure_carries_stderr_and_exit_code() -> None:
    shell = ScriptedShell((["gh"], ShellResult(returncode=1, stdout="", stderr=NOT_FOUND)))
    with pytest.raises(GhError) as ei:
        gh(shell).view_pr(99999999)
    assert ei.value.stderr == NOT_FOUND and ei.value.returncode == 1


def test_missing_gh_binary_is_a_clear_error() -> None:
    class Missing:
        def run(self, argv: list[str], **_: object) -> ShellResult:
            raise FileNotFoundError("gh")

    with pytest.raises(GhError, match="gh"):
        gh(Missing()).view_pr(1)  # type: ignore[arg-type]


# --------------------------------------------------------------------- checks


def _checks_steps(
    checks: ShellResult, *, head_after: str = HEAD, runs: ShellResult | None = None
) -> list[tuple[list[str], ShellResult]]:
    steps = [
        (["gh", "pr", "view"], ok({**PR_678, "state": "OPEN"})),
        (["gh", "pr", "checks", "678"], checks),
        (["gh", "pr", "view"], ok({**PR_678, "state": "OPEN", "headRefOid": head_after})),
    ]
    if runs is not None:
        steps.append((["gh", "run", "list"], runs))
    return steps


def test_checks_parses_real_output_and_binds_run_ids_to_the_head_sha() -> None:
    shell = ScriptedShell(*_checks_steps(ok(CHECKS_678), runs=ok(RUNS_678)))
    snap = gh(shell).checks(678, HEAD)
    assert snap.head_sha == HEAD
    assert [c.name for c in snap.checks] == ["CodeQL", "check", "Analyze (actions)"]
    assert {c.bucket for c in snap.checks} == {"pass"}
    assert snap.run_ids == ("45968206517", "45968200749")
    # run id 由 `gh run list --commit <sha>` 取得（gh pr checks 沒有 databaseId 欄位）
    run_call = shell.calls[3][0]
    assert run_call[run_call.index("--commit") + 1] == HEAD
    fields = set(shell.calls[1][0][shell.calls[1][0].index("--json") + 1].split(","))
    assert "databaseId" not in fields, "gh pr checks 沒有 databaseId；用了會靜默回空值"
    shell.done()


def test_no_checks_reported_is_an_empty_snapshot_not_an_error() -> None:
    shell = ScriptedShell(*_checks_steps(ShellResult(returncode=1, stdout="", stderr=NO_CHECKS)))
    snap = gh(shell).checks(678, HEAD)
    assert snap.checks == () and snap.run_ids == ()
    shell.done()


def test_pr_not_found_is_an_error_never_an_empty_snapshot() -> None:
    """兩者都是 exit 1：把「PR 不存在」當成「尚無 check」會永遠輪詢下去。"""
    shell = ScriptedShell(
        (["gh", "pr", "view"], ok({**PR_678, "state": "OPEN"})),
        (["gh", "pr", "checks"], ShellResult(returncode=1, stdout="", stderr=NOT_FOUND)),
    )
    with pytest.raises(GhError) as ei:
        gh(shell).checks(678, HEAD)
    assert "Could not resolve" in ei.value.stderr


def test_pending_exit_code_with_json_is_parsed() -> None:
    pending = [{**CHECKS_678[0], "bucket": "pending", "state": "IN_PROGRESS", "completedAt": ""}]
    shell = ScriptedShell(
        *_checks_steps(
            ShellResult(returncode=8, stdout=json.dumps(pending), stderr=""), runs=ok([])
        )
    )
    snap = gh(shell).checks(678, HEAD)
    assert [c.bucket for c in snap.checks] == ["pending"]


def test_failing_exit_code_with_json_is_parsed_not_raised() -> None:
    failing = [{**CHECKS_678[1], "bucket": "fail", "state": "FAILURE"}]
    shell = ScriptedShell(
        *_checks_steps(
            ShellResult(returncode=1, stdout=json.dumps(failing), stderr=""), runs=ok(RUNS_678)
        )
    )
    snap = gh(shell).checks(678, HEAD)
    assert [c.bucket for c in snap.checks] == ["fail"]


def test_head_moving_during_the_read_is_detected() -> None:
    shell = ScriptedShell(*_checks_steps(ok(CHECKS_678), head_after="f" * 40))
    with pytest.raises(HeadMovedError) as ei:
        gh(shell).checks(678, HEAD)
    assert ei.value.expected == HEAD and ei.value.actual == "f" * 40


def test_checks_for_a_head_the_pr_no_longer_has_is_refused_before_reading() -> None:
    shell = ScriptedShell(
        (["gh", "pr", "view"], ok({**PR_678, "state": "OPEN", "headRefOid": "e" * 40}))
    )
    with pytest.raises(HeadMovedError):
        gh(shell).checks(678, HEAD)
    shell.done()


# -------------------------------------------------------------- find / create


def _list(*prs: dict[str, object]) -> ShellResult:
    return ok([{**p, "headRepositoryOwner": {"login": "heyu-ai"}} for p in prs])


def test_find_pr_by_head_prefers_the_open_one() -> None:
    shell = ScriptedShell(
        (
            ["gh", "pr", "list"],
            _list(
                {**PR_678, "number": 5, "state": "CLOSED"}, {**PR_678, "number": 9, "state": "OPEN"}
            ),
        )
    )
    pr = gh(shell).find_pr_by_head("fix/675-checkpoint-human-review")
    assert pr is not None and pr.number == 9
    argv = shell.calls[0][0]
    assert argv[argv.index("--head") + 1] == "fix/675-checkpoint-human-review"
    assert argv[argv.index("--state") + 1] == "all"


def test_find_pr_by_head_returns_none_when_there_is_none() -> None:
    assert gh(ScriptedShell((["gh", "pr", "list"], _list()))).find_pr_by_head("x") is None


def test_find_pr_by_head_with_two_open_prs_is_ambiguous() -> None:
    shell = ScriptedShell(
        (
            ["gh", "pr", "list"],
            _list(
                {**PR_678, "number": 1, "state": "OPEN"}, {**PR_678, "number": 2, "state": "OPEN"}
            ),
        )
    )
    with pytest.raises(GhError, match="ambiguous|多個"):
        gh(shell).find_pr_by_head("x")


def test_create_pr_uses_a_body_file_and_returns_the_new_pr(tmp_path: Path) -> None:
    seen: dict[str, str] = {}

    class Shell(ScriptedShell):
        def run(self, argv: list[str], **kw: object) -> ShellResult:
            if argv[:3] == ["gh", "pr", "create"]:
                seen["body"] = Path(argv[argv.index("--body-file") + 1]).read_text(encoding="utf-8")
                seen["path"] = argv[argv.index("--body-file") + 1]
            return super().run(argv, **kw)

    shell = Shell(
        (
            ["gh", "pr", "create"],
            ShellResult(0, "https://github.com/heyu-ai/yibi-stack/pull/102\n", ""),
        ),
        (["gh", "pr", "view", "102"], ok({**PR_678, "number": 102, "state": "OPEN"})),
    )
    pr = gh(shell).create_pr(
        branch="feat/x", base="main", title="feat: x", body="## Review Contract\n內容"
    )
    assert pr.number == 102
    assert seen["body"] == "## Review Contract\n內容"
    assert not Path(seen["path"]).exists(), "暫存 body 檔用完要清掉"
    argv = shell.calls[0][0]
    assert argv[argv.index("--head") + 1] == "feat/x"
    assert argv[argv.index("--base") + 1] == "main"
    assert "--body" not in argv, "body 一律走 --body-file（內嵌 heredoc 會被 hook 攔下）"


# ---------------------------------------------------------- comments / issues


def test_post_comment_sends_json_on_stdin_and_returns_the_id() -> None:
    shell = ScriptedShell((["gh", "api"], ok({"id": 123, "body": "x"})))
    cid = gh(shell).post_comment(5, "<!-- m -->\nhello")
    assert cid == "123"
    argv, kw = shell.calls[0]
    assert f"repos/{REPO}/issues/5/comments" in argv
    assert argv[argv.index("--method") + 1] == "POST"
    assert json.loads(str(kw["input"])) == {"body": "<!-- m -->\nhello"}


def test_list_comments_handles_paginated_concatenated_json() -> None:
    paged = '[{"id":1,"body":"a"}]\n[{"id":2,"body":"b"}]'
    shell = ScriptedShell((["gh", "api"], ShellResult(0, paged, "")))
    got = gh(shell).list_comments(5)
    assert [(c.id, c.body) for c in got] == [("1", "a"), ("2", "b")]
    assert "--paginate" in shell.calls[0][0]


def test_list_issues_uses_the_list_endpoint_and_drops_pull_requests() -> None:
    body = [
        {"number": 7, "title": "bug", "body": "來源：PR #3（merge commit abc）"},
        {"number": 8, "title": "a pr", "body": "x", "pull_request": {"url": "u"}},
    ]
    shell = ScriptedShell((["gh", "api"], ok(body)))
    got = gh(shell).list_issues(since="2026-11-27T00:00:00Z")
    assert [i.number for i in got] == [7]
    joined = " ".join(shell.calls[0][0])
    assert "issues?" in joined and "state=all" in joined and "since=2026-11-27T00:00:00Z" in joined
    assert "search" not in joined, "不用 search：索引延遲會誤判不存在"


def test_create_issue_passes_labels_and_parses_the_number(tmp_path: Path) -> None:
    shell = ScriptedShell(
        (["gh", "issue", "create"], ShellResult(0, "https://github.com/o/r/issues/45\n", ""))
    )
    n = gh(shell).create_issue(
        title="模組 X 重新生成會誤刪", body="來源：PR #3", labels=("bug", "harness")
    )
    assert n == 45
    argv = shell.calls[0][0]
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--label"] == ["bug", "harness"]
    assert "--body-file" in argv and "--body" not in argv


# --------------------------------------------------------------------- labels


LABEL = "review-in-progress"


def labels(*names: str) -> ShellResult:
    return ok({"labels": [{"name": n} for n in names]})


def test_add_label_checks_the_repo_defines_it_edits_then_reads_back() -> None:
    """沿用 review-label.sh 的做法：label list → edit → 回讀。"""
    shell = ScriptedShell(
        (["gh", "label", "list"], ok([{"name": LABEL}, {"name": "bug"}])),
        (["gh", "pr", "edit", "5"], ShellResult(0, "", "")),
        (["gh", "pr", "view", "5"], labels(LABEL)),
    )
    gh(shell).set_label(5, LABEL, True)
    assert "--add-label" in shell.calls[1][0]
    assert shell.calls[0][0][shell.calls[0][0].index("--search") + 1] == LABEL
    shell.done()


def test_label_the_repo_does_not_define_is_a_distinct_non_fatal_condition() -> None:
    shell = ScriptedShell((["gh", "label", "list"], ok([{"name": "review-in-progress-old"}])))
    with pytest.raises(LabelMissing):
        gh(shell).set_label(5, LABEL, True)
    shell.done()  # 沒定義就不該去 edit


def test_empty_label_search_output_means_the_repo_does_not_define_it() -> None:
    """實測 gh 2.108.0：搜尋不到任何 label 時 exit 0、stdout 0 bytes，不是 ``[]``（issue #710）。"""
    shell = ScriptedShell((["gh", "label", "list"], ShellResult(0, "", "")))
    with pytest.raises(LabelMissing):
        gh(shell).set_label(5, LABEL, True)
    shell.done()  # 沒定義就不該去 edit


@pytest.mark.parametrize("raw", ["\n", " ", "{}", "null", "[{"])
def test_only_zero_byte_label_output_counts_as_empty(raw: str) -> None:
    """只有完全空的輸出算「沒有 label」；空白、換行或格式錯誤仍是資料錯誤。"""
    shell = ScriptedShell((["gh", "label", "list"], ShellResult(0, raw, "")))
    with pytest.raises(GhDataError):
        gh(shell).set_label(5, LABEL, True)
    shell.done()


def test_failed_label_search_with_empty_output_is_not_label_missing() -> None:
    """gh 失敗時 stdout 也常是空的；必須回報 GhError，不可當成「沒有這個 label」。"""
    shell = ScriptedShell((["gh", "label", "list"], ShellResult(1, "", "HTTP 502")))
    with pytest.raises(GhError) as excinfo:
        gh(shell).set_label(5, LABEL, True)
    assert not isinstance(excinfo.value, LabelMissing)
    shell.done()


def test_add_label_readback_mismatch_is_an_error() -> None:
    shell = ScriptedShell(
        (["gh", "label", "list"], ok([{"name": LABEL}])),
        (["gh", "pr", "edit"], ShellResult(0, "", "")),
        (["gh", "pr", "view"], labels()),
    )
    with pytest.raises(GhError, match="回讀|read-back"):
        gh(shell).set_label(5, LABEL, True)


def test_remove_label_edits_then_reads_back() -> None:
    shell = ScriptedShell(
        (["gh", "pr", "view", "5"], labels(LABEL)),
        (["gh", "pr", "edit", "5"], ShellResult(0, "", "")),
        (["gh", "pr", "view", "5"], labels()),
    )
    gh(shell).set_label(5, LABEL, False)
    assert "--remove-label" in shell.calls[1][0]
    shell.done()


def test_remove_label_that_is_still_there_is_an_error() -> None:
    shell = ScriptedShell(
        (["gh", "pr", "view"], labels(LABEL)),
        (["gh", "pr", "edit"], ShellResult(0, "", "")),
        (["gh", "pr", "view"], labels(LABEL)),
    )
    with pytest.raises(GhError, match="回讀|read-back"):
        gh(shell).set_label(5, LABEL, False)

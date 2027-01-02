"""本次改到的 change 若有內容沒被檢查，不得回報成功（guardrail testplan-zero-checked）。

事故形狀：
- yibi-mvp PR #3702（2026-12-26）：TC 表欄名是中文，`--strict --change` 只印
  `[WARN] unparsable` 就 exit 0。
- yibi-stack PR #223 的同類形狀：多張 TC 表只有第一張的欄名被認得，其餘靜默略過。

每個案例用暫時目錄裡的真 git repo 跑 CLI，不碰任何真實 repo。
"""

from __future__ import annotations

import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import check_testplan_trace
import pytest
from check_testplan_trace import parse_testplan

SCRIPT = Path(__file__).resolve().parents[1] / "check_testplan_trace.py"

# yibi-mvp change 0334 的表頭原樣（PR #3702）
PLAN_3702 = (
    "# 0334 Test Plan\n\n## TC Table\n\n"
    "| TC-ID | Kind | Seam | Precondition | 步驟 | 預期結果 |\n"
    "|---|---|---|---|---|---|\n"
    "| ABC-VL-001 | auto | `api` | 無 | 呼叫 | 回 200 |\n"
    "| ABC-VL-002 | auto | `api` | 無 | 呼叫 | 回 400 |\n\n"
    "## Manual Verification\n\n"
    + "".join(f"- [ ] MV-00{n} 人工確認第 {n} 項\n" for n in range(1, 9))
)
PLAN_OK = (
    "## TC Table\n\n| TC-ID | Kind | Test Purpose | Expected Result |\n"
    "|---|---|---|---|\n| OKK-VL-001 | auto | p | e |\n"
)


def _rows(prefix: str, count: int) -> str:
    return "".join(f"| {prefix}-{n:03d} | auto | s | e |\n" for n in range(1, count + 1))


def _plan_partial() -> str:
    """101 個 TC，只有第一張表（3 個）的欄名是認得的。"""
    good = "| TC-ID | Kind | Test Purpose | Expected Result |\n|---|---|---|---|\n"
    odd = "| TC-ID | Kind | Scenario | Expected |\n|---|---|---|---|\n"
    return f"## A\n\n{good}{_rows('AAA-VL', 3)}\n## B\n\n{odd}{_rows('BBB-VL', 98)}"


def _env(**extra: str) -> dict[str, str]:
    drop = ("GIT_", "GITHUB_", "TESTPLAN_TRACE_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop) and k != "CI"}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, **extra)
    return env


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(  # nosec B603 B607
        ["git", "-C", str(repo), *identity, *args], check=True, capture_output=True, env=_env()
    )


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _plan(repo: Path, change: str, text: str, root: str = "openspec") -> None:
    _write(repo, f"{root}/changes/{change}/testplan.md", text)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)


def _repo(tmp_path: Path, base_plans: dict[str, str], *, trunk: str = "main") -> Path:
    """建立 origin/<trunk> 停在 base commit、目前在 feature branch 的 repo。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", trunk)
    _write(repo, "README.md", "x\n")
    for change, text in base_plans.items():
        _plan(repo, change, text)
    _commit(repo, "base")
    _git(repo, "update-ref", f"refs/remotes/origin/{trunk}", "HEAD")
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{trunk}")
    _git(repo, "checkout", "-q", "-b", "feature")
    return repo


def _run(repo: Path, *args: str, cwd: Path | None = None, **env: str) -> tuple[int, str, str]:
    proc = subprocess.run(  # nosec B603
        [sys.executable, str(SCRIPT), "--repo-root", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd or repo,
        env=_env(**env),
        check=False,
        timeout=120,
    )
    return proc.returncode, proc.stdout, proc.stderr


class TestIncidents:
    def test_tzc_inc_001_mvp_3702_strict_change_with_unreadable_table_fails(
        self, tmp_path: Path
    ) -> None:
        repo = _repo(tmp_path, {"0334-awake": PLAN_3702})
        code, out, err = _run(repo, "--strict", "--change", "0334-awake")
        assert code == 1, out + err
        assert "[FAIL] unparsable: 0334-awake" in out

    def test_tzc_inc_002_mvp_3702_shape_in_branch_diff_fails_summary(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "0334-awake", PLAN_3702)
        _commit(repo, "add change")
        code, out, err = _run(repo, "--summary")
        assert code == 1, out + err
        assert "[FAIL] unparsable: 0334-awake" in out

    def test_tzc_inc_003_partially_read_plan_fails(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "many", _plan_partial())
        code, out, err = _run(repo, "--summary")
        assert code == 1, out + err
        assert "[FAIL] unread-table: many" in out
        assert "98" in out


def _legacy_branch(tmp_path: Path, **kwargs: str) -> Path:
    """base 上已有讀不懂的 legacy change；feature branch 只新增一個正常的 change。"""
    repo = _repo(tmp_path, {"legacy": PLAN_3702}, **kwargs)
    _plan(repo, "fine", PLAN_OK)
    _commit(repo, "add fine")
    return repo


class TestTouched:
    @pytest.mark.parametrize("state", ["committed", "staged", "unstaged", "untracked"])
    def test_tzc_dt_001_every_kind_of_edit_counts(self, tmp_path: Path, state: str) -> None:
        repo = _repo(tmp_path, {} if state == "untracked" else {"legacy": PLAN_3702})
        _plan(repo, "legacy", PLAN_3702 + "edit\n")
        if state in {"committed", "staged"}:
            _git(repo, "add", "-A")
        if state == "committed":
            _commit(repo, "edit")
        code, out, err = _run(repo, "--summary")
        assert code == 1, out + err

    def test_tzc_dt_002_editing_specs_counts(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"legacy": PLAN_3702})
        _write(repo, "openspec/changes/legacy/specs/cap/spec.md", "## ADDED\n")
        code, out, err = _run(repo, "--summary")
        assert code == 1, out + err

    def test_tzc_dt_003_manual_only_plan_fails_when_touched(self, tmp_path: Path) -> None:
        """只有 MV、沒有 TC 表也算沒讀到任何 TC。"""
        repo = _repo(tmp_path, {})
        _plan(repo, "manual-only", "## Manual Verification\n\n- [ ] MV-001 看畫面\n")
        code, out, err = _run(repo, "--summary")
        assert code == 1, out + err

    def test_tzc_dt_004_id_cell_with_extra_text_fails(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "c", PLAN_OK + "| OKK-VL-002 (新增) | auto | p | e |\n")
        code, out, err = _run(repo, "--summary")
        assert code == 1, out + err
        assert "unread-table" in out

    def test_tzc_dt_005_report_for_named_change_exits_1(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"legacy": PLAN_3702})
        code, out, err = _run(repo, "--report", "--change", "legacy")
        assert code == 1 and "[FAIL] unparsable" in err and out.startswith("change\t")

    def test_tzc_dt_006_subdirectory_cwd_and_docs_openspec_root(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "c", PLAN_3702, root="docs/openspec")
        sub = repo / "docs"
        code, out, err = _run(repo, "--summary", "--openspec-dir", "docs/openspec", cwd=sub)
        assert code == 1, out + err

    def test_tzc_dt_007_linked_worktree(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        linked = tmp_path / "linked"
        _git(repo, "worktree", "add", "-q", "-b", "wt", str(linked), "origin/main")
        _plan(linked, "c", PLAN_3702)
        _commit(linked, "add")
        code, out, err = _run(linked, "--summary")
        assert code == 1, out + err

    def test_tzc_dt_008_pr_target_other_than_main(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {}, trunk="dev")
        _git(repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
        _plan(repo, "c", PLAN_3702)
        _commit(repo, "add")
        code, out, err = _run(repo, "--summary", GITHUB_BASE_REF="dev")
        assert code == 1, out + err

    @pytest.mark.parametrize("locale", ["C", "zh_TW.UTF-8"])
    def test_tzc_dt_009_locales_and_non_ascii_change_name(
        self, tmp_path: Path, locale: str
    ) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "中文變更", PLAN_3702)
        _commit(repo, "add")
        code, out, err = _run(
            repo, "--summary", LC_ALL=locale, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"
        )
        assert code == 1, out + err

    def test_tzc_dt_010_output_says_how_much_was_checked(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        plan = "trace: enforced\n\n" + PLAN_OK + "\n## Manual Verification\n\n- [x] MV-001 ok\n"
        _plan(repo, "c", plan)
        _, _, err = _run(repo, "--summary")
        assert "檢查了 1 個 change（本次改到 1 個）、1 個 TC、0／1 個 MV" in err
        _, _, err = _run(repo, "--strict", "--change", "c")
        assert "1／1 個 MV" in err


def test_tzc_dt_011_touched_change_without_testplan_is_named(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {})
    _write(repo, "openspec/changes/no-plan/proposal.md", "x\n")
    code, _, err = _run(repo, "--summary")
    assert code == 0 and "沒有 testplan.md、未檢查的 change：no-plan" in err


class TestMustNotBlock:
    """以下一律 exit 0。"""

    def _assert_passes(self, repo: Path, *args: str, **env: str) -> tuple[str, str]:
        code, out, err = _run(repo, *(args or ("--summary",)), **env)
        assert code == 0, out + err
        assert "[FAIL]" not in out + err
        return out, err

    def test_tzc_ok_001_untouched_legacy_is_only_warn(self, tmp_path: Path) -> None:
        out, _ = self._assert_passes(_legacy_branch(tmp_path))
        assert "[WARN] legacy" in out

    def test_tzc_ok_002_legacy_brought_in_by_merging_main(self, tmp_path: Path) -> None:
        repo = _legacy_branch(tmp_path)
        _git(repo, "checkout", "-q", "main")
        _plan(repo, "from-main", PLAN_3702.replace("ABC", "XYZ"))
        _commit(repo, "main moves")
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(repo, "checkout", "-q", "feature")
        _git(repo, "merge", "-q", "--no-edit", "main")
        self._assert_passes(repo)

    def test_tzc_ok_003_archiving_a_legacy_change(self, tmp_path: Path) -> None:
        repo = _legacy_branch(tmp_path)
        archive = repo / "openspec/changes/archive"
        archive.mkdir()
        _git(repo, "mv", "openspec/changes/legacy", str(archive / "2027-01-01-legacy"))
        _commit(repo, "archive")
        self._assert_passes(repo)

    def test_tzc_ok_004_on_main_after_merge(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"legacy": PLAN_3702})
        _git(repo, "checkout", "-q", "main")
        self._assert_passes(repo)

    def test_tzc_ok_005_code_only_change(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"legacy": PLAN_3702})
        _write(repo, "src/a.py", "x = 1\n")
        _commit(repo, "code")
        self._assert_passes(repo)

    def test_tzc_ok_006_no_base_ref(self, tmp_path: Path) -> None:
        repo = _legacy_branch(tmp_path)
        _git(repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
        _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
        _, err = self._assert_passes(repo)
        assert "找不到可用的 base ref" in err

    def test_tzc_ok_007_not_a_git_repository(self, tmp_path: Path) -> None:
        plain = tmp_path / "plain"
        _plan(plain, "legacy", PLAN_3702)
        _, err = self._assert_passes(plain)
        assert "不是 git 工作區" in err

    def test_tzc_ok_008_touched_healthy_plan(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "c", PLAN_OK)
        self._assert_passes(repo)

    @pytest.mark.parametrize(
        "extra",
        [
            # 退場清單（yibi-mvp change 0317）
            "| TC-ID | 原本驗證 | 退場原因 |\n|---|---|---|\n| OLD-ST-004 | x | y |\n",
            # MV 對照表（change 0184、0237）
            "| TC-ID | Scenario | AC |\n|---|---|---|\n| MV-001 | s | AC-1 |\n",
            # MV 的實際測試清單（change 0182）
            "| TC-ID | 實際測試 | 備註 |\n|---|---|---|\n| MV-001 | f | — |\n",
            # 重複 TC 處置表（change 0077）
            "| TC-ID | 與誰重複 | 處置 |\n|---|---|---|\n| DUP-001 | x | y |\n",
            # 文件裡的表格範例
            "```markdown\n| TC-ID | Steps | Expected |\n|---|---|---|\n| EXA-001 | a | b |\n```\n",
            # 刪除線退場列
            "| TC-ID | Steps | Expected |\n|---|---|---|\n| ~~GON-001~~ | a | b |\n",
            # 已在主表定義的 TC 在別張表重述
            "| TC-ID | Steps | Expected |\n|---|---|---|\n| OKK-VL-001 | a | b |\n",
        ],
        ids=["retired", "mv-map", "mv-tests", "duplicates", "fenced", "struck", "restated"],
    )
    def test_tzc_ok_009_id_tables_that_define_no_new_tc(self, tmp_path: Path, extra: str) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "c", PLAN_OK + "\n## Other\n\n" + extra)
        self._assert_passes(repo)

    def test_tzc_ok_010_disable_switch(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "c", PLAN_3702)
        _, err = self._assert_passes(repo, TESTPLAN_TRACE_ALLOW_UNCHECKED="1")
        assert "TESTPLAN_TRACE_ALLOW_UNCHECKED=1" in err
        self._assert_passes(repo, "--report", "--change", "c", TESTPLAN_TRACE_ALLOW_UNCHECKED="1")

    def test_tzc_ok_011_plain_report_without_change(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {})
        _plan(repo, "c", PLAN_3702)
        code, _, _ = _run(repo, "--report")
        assert code == 0

    def test_tzc_eg_001_bad_explicit_base_is_config_error(self, tmp_path: Path) -> None:
        repo = _legacy_branch(tmp_path)
        code, _, err = _run(repo, "--summary", TESTPLAN_TRACE_BASE="nope")
        assert code == 2 and "TESTPLAN_TRACE_BASE" in err


# ---------------------------------------------------------------------------
# 紅隊在 da732d35 找到的繞過與誤擋
# ---------------------------------------------------------------------------

_ROW = "| AAA-002 | x |\n"
_ROW3 = "| BB-002 | a | b |\n"
_STEPS = "| TC-ID | 步驟 |\n|--|--|\n" + _ROW


@pytest.mark.parametrize(
    "extra",
    [
        # 表中間空一行（yibi-mvp change 0212：125 列只讀到 80）
        "\n| AAA-002 | auto | p | e |\n",
        "\nTC-ID | Expected Result\n---|---\nAAA-002 | x\n",
        "\n| TC-ID | Steps |\n|--|--|\n| AAA-002 ~~old note~~ | x |\n",
        "\n| **TC-ID** | 步驟 |\n|--|--|\n| AAA-002 | x |\n",
        "\n| TC ID | Expected Result |\n|--|--|\n| AAA-002 | x |\n",
        "\n| Test ID | Expected Result |\n|--|--|\n| AAA-002 | x |\n",
        "\n| 編號 | 預期結果 |\n|--|--|\n| AAA-002 | x |\n",
        "\n| # | TC-ID | Expected Result |\n|--|--|--|\n| 1 | AAA-002 | x |\n",
        "\n| TC-ID | Description |\n|--|--|\n| AAA-002 | x |\n",
        "\n```\nexample\n\n" + _STEPS,
        "\n> | TC-ID | Expected Result |\n> |--|--|\n> | AAA-002 | x |\n",
    ],
    ids=[
        "blank-line",
        "no-leading-pipe",
        "strike-elsewhere",
        "bold-header",
        "tc-space-id",
        "test-id",
        "zh-id",
        "id-second-column",
        "description",
        "unclosed-fence",
        "blockquote",
    ],
)
def test_tzc_adv_001_silently_skipped_rows_fail(tmp_path: Path, extra: str) -> None:
    repo = _repo(tmp_path, {})
    _plan(repo, "c", PLAN_OK + extra)
    code, out, err = _run(repo, "--summary")
    assert code == 1, out + err
    assert "unread-table" in out


def test_tzc_adv_002_bold_recognised_header_is_read(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {})
    _plan(repo, "c", "| **TC-ID** | **Expected Result** |\n|--|--|\n" + _ROW)
    code, out, err = _run(repo, "--summary")
    assert code == 0 and "1 個 TC" in err, out + err


def test_tzc_adv_003_archived_testplan_added_in_branch_is_checked(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {})
    _write(repo, "openspec/changes/archive/2027-01-02-c/testplan.md", _STEPS)
    _commit(repo, "add archived")
    code, out, err = _run(repo, "--summary")
    assert code == 1, out + err
    assert "archive/2027-01-02-c" in out


def _no_base(repo: Path) -> None:
    _git(repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")


def test_tzc_adv_004_ci_without_base_fails_unchecked_content(tmp_path: Path) -> None:
    repo = _legacy_branch(tmp_path)
    _no_base(repo)
    code, out, err = _run(repo, "--summary", CI="true")
    assert code == 1, out + err


def test_tzc_adv_005_ci_without_base_passes_when_everything_was_read(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"fine": PLAN_OK})
    _no_base(repo)
    code, out, err = _run(repo, "--summary", CI="true")
    assert code == 0, out + err


@pytest.mark.parametrize("how", ["explicit-head", "origin-head-contains-head"])
def test_tzc_adv_006_base_containing_head_warns(tmp_path: Path, how: str) -> None:
    repo = _legacy_branch(tmp_path)
    env = {}
    if how == "explicit-head":
        env["TESTPLAN_TRACE_BASE"] = "HEAD"
    else:
        _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/dev")
    _, _, err = _run(repo, "--summary", **env)
    assert "已包含 HEAD" in err


@pytest.mark.parametrize(
    "extra",
    [
        "| AC-ID | 目的 |\n|--|--|\n| AC-001-1 | login |\n",
        "| US-ID | Expected |\n|--|--|\n| US-001-A | y |\n",
        "| TC-ID | Seam | 更新 |\n|--|--|--|\n| OLD-001 | api | x |\n",
        # 退場清單中間空一行
        "| TC-ID | 退場原因 |\n|--|--|\n| OLD-002 | x |\n\n| OLD-003 | y |\n",
    ],
    ids=["ac-id", "us-id", "archived-reference", "retired-with-blank-line"],
)
def test_tzc_adv_007_reference_tables_pass(tmp_path: Path, extra: str) -> None:
    repo = _repo(tmp_path, {})
    _write(
        repo,
        "openspec/changes/archive/2026-01-01-old/testplan.md",
        "| TC-ID | Expected Result |\n|--|--|\n| OLD-001 | ok |\n",
    )
    _commit(repo, "archive")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _plan(repo, "c", PLAN_OK + "\n## Ref\n\n" + extra)
    code, out, err = _run(repo, "--summary")
    assert code == 0, out + err


@pytest.mark.parametrize("edit", ["tasks", "rename-dir"])
def test_tzc_adv_008_bookkeeping_does_not_touch(tmp_path: Path, edit: str) -> None:
    repo = _repo(tmp_path, {"legacy": PLAN_3702})
    if edit == "tasks":
        _write(repo, "openspec/changes/legacy/tasks.md", "- [x] 1.1\n")
    else:
        _git(repo, "mv", "openspec/changes/legacy", "openspec/changes/renamed")
    _commit(repo, edit)
    code, out, err = _run(repo, "--summary")
    assert code == 0, out + err


def test_tzc_adv_009_editing_a_bound_test_touches_the_change(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"legacy": PLAN_3702})
    _write(repo, "tests/test_a.py", 'def test_a():\n    """\n    tc: ABC-VL-001\n    """\n')
    _commit(repo, "test")
    code, out, err = _run(repo, "--summary")
    assert code == 1, out + err


def test_tzc_ok_012_github_actions_pull_request_checkout(tmp_path: Path) -> None:
    """CI 的 PR 形狀：CI=true、detached merge commit、GITHUB_BASE_REF 可解析。"""
    repo = _legacy_branch(tmp_path)
    _git(repo, "checkout", "-q", "--detach", "origin/main")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "feature")
    code, out, err = _run(repo, "--summary", CI="true", GITHUB_BASE_REF="main")
    assert code == 0, out + err


@pytest.mark.parametrize(
    "header", ["IT-ID", "UT-ID", "E2E-ID", "REG-ID", "SC-ID", "VL-ID", "Test Case ID", "TC ID"]
)
def test_tzc_adv_010_other_test_id_headers_are_still_reported(header: str) -> None:
    plan = parse_testplan(f"{PLAN_OK}\n| {header} | Steps | Expected |\n|--|--|--|\n" + _ROW3)
    assert [row.cell for row in plan.unread] == ["BB-002"]


@pytest.mark.parametrize(
    "table",
    [
        "| ID | Authentication |\n|--|--|\n| BB-002 | oauth |\n",
        "| Test ID | Authentication |\n|--|--|\n| BB-002 | oauth |\n",
        "| ID | Strengthened by |\n|--|--|\n| BB-002 | x |\n",
        "| ID | 風險 | 預期影響 |\n|--|--|--|\n| RISK-01 | a | b |\n",
        "| ID | Expected impact |\n|--|--|\n| RISK-01 | b |\n",
        "| AC-ID | Expected |\n|--|--|\n| BB-002 | y |\n",
        "| US-ID | Steps |\n|--|--|\n| BB-002 | y |\n",
        "| REQ-ID | Description |\n|--|--|\n| BB-002 | y |\n",
    ],
    ids=[
        "authentication",
        "test-id-auth",
        "strengthened",
        "zh-impact",
        "impact",
        "ac",
        "us",
        "req",
    ],
)
def test_tzc_adv_011_words_containing_keywords_are_not_definitions(table: str) -> None:
    assert parse_testplan(f"{PLAN_OK}\n{table}").unread == []


@pytest.mark.parametrize(
    "header", ["Then", "Test Steps", "Expected Result", "預期", "預期結果", "期望（含狀態碼）"]
)
def test_tzc_adv_012_real_step_headers_stay_definitions(header: str) -> None:
    plan = parse_testplan(f"{PLAN_OK}\n| ID | {header} |\n|--|--|\n| BB-002 | y |\n")
    assert [row.cell for row in plan.unread] == ["BB-002"]


def test_tzc_adv_013_many_unclosed_fences_do_not_recurse() -> None:
    plan = parse_testplan(PLAN_OK + "```x\n" * 3000 + "\n| TC-ID | 步驟 |\n|--|--|\n" + _ROW3)
    assert [row.cell for row in plan.unread] == ["BB-002"]


def test_tzc_adv_014_no_moved_file_means_no_hashing(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, {"legacy": PLAN_OK})
    for n in range(3):
        _plan(repo, f"new-{n}", PLAN_OK)
    calls: list[str] = []
    real = check_testplan_trace._git_output

    def spy(root: Path, *args: str) -> str | None:
        calls.append(args[0])
        return real(root, *args)

    monkeypatch.setattr(check_testplan_trace, "_git_output", spy)
    check_testplan_trace.working_changes(repo, repo / "openspec")
    assert "hash-object" not in calls


def test_tzc_adv_015_shared_tc_id_does_not_touch_through_tests(tmp_path: Path) -> None:
    """多份 testplan 共用的 TC-ID 判定不出歸屬；README 與 spec 寫明不算改到。"""
    plan = PLAN_OK + "\n| OKK-VL-002 | orphan |\n"
    repo = _repo(tmp_path, {"one": plan, "two": plan})
    _write(repo, "tests/test_a.py", 'def test_a():\n    """\n    tc: OKK-VL-001\n    """\n')
    _commit(repo, "test")
    code, out, err = _run(repo, "--summary")
    assert code == 0 and "本次改到 0 個" in err, out + err

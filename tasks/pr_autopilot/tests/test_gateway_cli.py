"""PAUTO-GW-NNN：真實 Gateway 的解析邏輯與 CLI（不呼叫真實 gh／GitHub）。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner, Result

from tasks.pr_autopilot.cli import cli
from tasks.pr_autopilot.errors import PermanentError
from tasks.pr_autopilot.gh_gateway import GhGateway
from tasks.pr_autopilot.models import JobStatus, RunState
from tasks.pr_autopilot.store import StateStore

REPO = "acme/widgets"


def make_gw(tmp_path: Path) -> GhGateway:
    return GhGateway(REPO, tmp_path, tmp_path / "jobs")


def invoke(tmp_path: Path, *args: str) -> Result:
    """`--repo-root`／`--state-root` 是各子命令的選項，附在子命令之後。"""
    env = {"GH_REPO": REPO}
    if args == ("--help",):
        return CliRunner().invoke(cli, list(args), env=env)
    paths = ["--repo-root", str(tmp_path), "--state-root", str(tmp_path / "s")]
    return CliRunner().invoke(cli, [*args, *paths], env=env)


def run(i: int, name: str, status: str, conclusion: str | None) -> dict[str, object]:
    return {"id": i, "name": name, "status": status, "conclusion": conclusion}


class TestChecks:
    def test_pauto_gw_001_zero_check_runs_is_empty_not_failure(self, tmp_path: Path) -> None:
        """PAUTO-GW-001: API 回 total_count=0（尚未註冊）→ 空清單"""
        gw = make_gw(tmp_path)
        with patch.object(gw, "_run", return_value='[{"total_count":0,"check_runs":[]}]'):
            assert gw.list_checks(1, "abc") == []

    def test_pauto_gw_002_paginated_pages_and_bucket_mapping(self, tmp_path: Path) -> None:
        """PAUTO-GW-002: --slurp 的多頁陣列都被讀到；status／conclusion 對映到 bucket"""
        page1 = {
            "check_runs": [run(1, "a", "completed", "success"), run(2, "b", "in_progress", None)]
        }
        page2 = {
            "check_runs": [
                run(3, "c", "completed", "failure"),
                run(4, "d", "completed", "cancelled"),
            ]
        }
        gw = make_gw(tmp_path)
        with patch.object(gw, "_run", return_value=json.dumps([page1, page2])):
            got = {c.name: c.bucket for c in gw.list_checks(1, "abc")}
        assert got == {"a": "pass", "b": "pending", "c": "fail", "d": "cancel"}


class TestParseRobustness:
    """code review：解析失敗必須是 PermanentError（轉 needs_human），不讓 JSONDecodeError 穿出。"""

    def test_pauto_gw_050_braces_inside_strings_do_not_break_pages(self, tmp_path: Path) -> None:
        """PAUTO-GW-050: check-run 文字含 `} {`／`}{` 不會切壞 JSON（改用 --slurp 的頁陣列）"""
        gw = make_gw(tmp_path)
        run_obj = run(1, "a", "completed", "success")
        run_obj["output"] = {"summary": "fn() {} {x} {y} } { z"}
        pages = [{"check_runs": [run_obj]}, {"check_runs": [run(2, "b", "completed", "failure")]}]
        with patch.object(gw, "_run", return_value=json.dumps(pages)) as m:
            got = {c.name: c.bucket for c in gw.list_checks(1, "abc")}
        assert got == {"a": "pass", "b": "fail"}
        assert "--slurp" in m.call_args.args[0]

    def test_pauto_gw_051_malformed_json_is_permanent_error(self, tmp_path: Path) -> None:
        """PAUTO-GW-051: gh 回傳壞 JSON → PermanentError"""
        gw = make_gw(tmp_path)
        with (
            patch.object(gw, "_run", return_value="{not json"),
            pytest.raises(PermanentError),
        ):
            gw.list_checks(1, "abc")

    def test_pauto_gw_052_invalid_result_json_is_permanent_error(self, tmp_path: Path) -> None:
        """PAUTO-GW-052: result.json 的 findings 缺欄位 → PermanentError，不是 ValidationError"""
        gw = make_gw(tmp_path)
        gw.dispatch_job("k", {"kind": "review"})
        d = tmp_path / "jobs" / "k"
        (d / "result.json").write_text(
            json.dumps({"status": "done", "findings": [{"id": "F1"}]}), encoding="utf-8"
        )
        with pytest.raises(PermanentError):
            gw.job("k")

    def test_pauto_gw_053_report_job_rejects_invalid_findings(self, tmp_path: Path) -> None:
        """PAUTO-GW-053: report-job 寫檔前驗證 findings，壞資料不會落地毒害之後每個 tick"""
        gw = GhGateway(REPO, tmp_path, tmp_path / "s" / "jobs" / "acme-widgets")
        gw.dispatch_job("k", {"kind": "review"})
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps([{"id": "F1"}]), encoding="utf-8")
        res = invoke(
            tmp_path, "report-job", "--key", "k", "--status", "done", "--findings-file", str(bad)
        )
        assert res.exit_code != 0
        assert gw.job("k") is not None and gw.job("k").status == JobStatus.DISPATCHED  # type: ignore[union-attr]


class TestNewHeadValidation:
    """安全審查：agent 回報的 new_head 會變成 git 參數，必須是 40 位 SHA（或空）。"""

    def test_pauto_vl_054_job_rejects_option_like_new_head(self, tmp_path: Path) -> None:
        """PAUTO-VL-054: result.json 的 new_head 是 `--output=...` → PermanentError"""
        gw = make_gw(tmp_path)
        gw.dispatch_job("k", {"kind": "fix"})
        (tmp_path / "jobs" / "k" / "result.json").write_text(
            json.dumps({"status": "done", "new_head": "--output=/tmp/pwned"}), encoding="utf-8"
        )
        with pytest.raises(PermanentError):
            gw.job("k")

    def test_pauto_vl_055_report_job_rejects_non_sha_new_head(self, tmp_path: Path) -> None:
        """PAUTO-VL-055: report-job 的 --new-head 只收 40 位 SHA；壞值不落地"""
        gw = GhGateway(REPO, tmp_path, tmp_path / "s" / "jobs" / "acme-widgets")
        gw.dispatch_job("k", {"kind": "fix"})
        bad = invoke(
            tmp_path, "report-job", "--key", "k", "--status", "done", "--new-head", "--output=x"
        )
        ok = invoke(
            tmp_path, "report-job", "--key", "k", "--status", "done", "--new-head", "a" * 40
        )
        assert bad.exit_code != 0 and ok.exit_code == 0
        done = gw.job("k")
        assert done is not None and done.new_head == "a" * 40


class TestMarkerSpoofing:
    """安全審查：idempotency marker 只信任 runner 自己身分張貼的內容。"""

    @staticmethod
    def _gw(tmp_path: Path) -> GhGateway:
        gw = make_gw(tmp_path)
        gw._login = "runner-bot"  # noqa: SLF001 - 略過 `gh api user`
        return gw

    def test_pauto_gw_040_comment_marker_by_other_author_ignored(self, tmp_path: Path) -> None:
        """PAUTO-GW-040: 他人貼出相同 marker 的留言不算「已張貼」"""
        gw = self._gw(tmp_path)
        comments = [
            {"id": 1, "body": "<!-- m -->", "user": {"login": "attacker"}},
            {"id": 2, "body": "<!-- m -->", "user": {"login": "runner-bot"}},
        ]
        with patch.object(gw, "_api", return_value=comments):
            assert gw.find_comment(1, "<!-- m -->") == 2
        with patch.object(gw, "_api", return_value=comments[:1]):
            assert gw.find_comment(1, "<!-- m -->") is None

    def test_pauto_gw_041_issue_marker_by_other_author_ignored(self, tmp_path: Path) -> None:
        """PAUTO-GW-041: 他人建立、body 含 marker 的 issue 不算已建立"""
        gw = self._gw(tmp_path)
        issues = [{"number": 7, "body": "<!-- m -->", "author": {"login": "attacker"}}]
        with patch.object(gw, "_gh", return_value=json.dumps(issues)):
            assert gw.find_issue("<!-- m -->") is None

    def test_pauto_gw_042_followup_from_fork_ignored(self, tmp_path: Path) -> None:
        """PAUTO-GW-042: 來自 fork（headRepositoryOwner 非本 repo owner）的同名分支不採用"""
        gw = self._gw(tmp_path)
        prs = [{"number": 9, "headRepositoryOwner": {"login": "attacker"}}]
        with patch.object(gw, "_gh", return_value=json.dumps(prs)):
            assert gw.find_followup("pr1-followup") is None
        prs[0]["headRepositoryOwner"] = {"login": "acme"}
        with patch.object(gw, "_gh", return_value=json.dumps(prs)):
            assert gw.find_followup("pr1-followup") == 9


class TestCleanupReport:
    def test_pauto_gw_010_parses_only_safe_section(self, tmp_path: Path) -> None:
        """PAUTO-GW-010: 只取 SAFE 區段的分支；KEEP／REVIEW 不算"""
        out = (
            "\n══ SAFE：可刪除（已證實內容在 origin/main）══\n"
            "  feat/a  [tip 已是 origin/main 的祖先; 遠端已刪]\n"
            "\n══ KEEP：保留 ══\n  main  [主 checkout]\n"
            "\n══ REVIEW：無證據顯示內容已進 origin/main ══\n  wip/x  (3d, 2 個獨有 commit)\n"
        )
        gw = make_gw(tmp_path)
        with patch.object(gw, "_run", return_value=out):
            assert gw.cleanup_report(1) == ["feat/a"]

    def test_pauto_gw_011_empty_safe_section(self, tmp_path: Path) -> None:
        """PAUTO-GW-011: SAFE 區段為「(無)」→ 空清單"""
        gw = make_gw(tmp_path)
        with patch.object(gw, "_run", return_value="\n══ SAFE：可刪除 ══\n  (無)\n"):
            assert gw.cleanup_report(1) == []

    def test_pauto_gw_012_apply_always_passes_only_flags(self, tmp_path: Path) -> None:
        """PAUTO-GW-012: cleanup_apply 一律帶 --only（#543），不會裸 --apply"""
        gw = make_gw(tmp_path)
        with patch.object(gw, "_run", return_value="") as m:
            gw.cleanup_apply(["feat/a", "feat/b"])
        argv = m.call_args.args[0]
        assert argv.count("--only") == 2 and "--apply" in argv


class TestFileJobs:
    def test_pauto_gw_020_dispatch_report_read_roundtrip(self, tmp_path: Path) -> None:
        """PAUTO-GW-020: dispatch → report-job → job() 讀回；dispatch 前 None、回報前 dispatched"""
        gw = GhGateway(
            REPO, tmp_path, tmp_path / "s" / "jobs" / "acme-widgets"
        )  # 與 CLI 同一個 job root
        key = "pr42:review:r1:codex"
        assert gw.job(key) is None
        gw.dispatch_job(key, {"kind": "review", "round": 1, "voice": "codex"})
        snap = gw.job(key)
        assert snap is not None and snap.status == JobStatus.DISPATCHED
        findings = tmp_path / "f.json"
        findings.write_text(
            json.dumps([{"id": "F1", "severity": "important", "title": "t", "evidence": "a.py:1"}])
        )
        res = invoke(
            tmp_path, "report-job", "--key", key, "--status", "done",
            "--findings-file", str(findings),
        )  # fmt: skip
        assert res.exit_code == 0, res.output
        done = gw.job(key)
        assert done is not None and done.status == JobStatus.DONE
        assert [f.id for f in done.findings] == ["F1"]

    def test_pauto_gw_021_report_unknown_job_fails(self, tmp_path: Path) -> None:
        """PAUTO-GW-021: 回報不存在的 job → 失敗，不憑空建立 result"""
        res = invoke(tmp_path, "report-job", "--key", "nope", "--status", "done")
        assert res.exit_code != 0


class TestCli:
    def test_pauto_gw_030_help_lists_every_command(self, tmp_path: Path) -> None:
        """PAUTO-GW-030: 所有子命令都已註冊（Subcommand Dead Code Trap）"""
        res = invoke(tmp_path, "--help")
        for name in ("start", "run", "resume", "status", "approve", "waive-reviewer",
                     "accept-head", "authorize", "report-job", "dry-run"):  # fmt: skip
            assert name in res.output

    def test_pauto_gw_031_authorize_blocks_terraform_apply(self, tmp_path: Path) -> None:
        """PAUTO-GW-031: authorize 對 terraform apply exit 3、對 plan exit 0"""
        StateStore(tmp_path / "s" / "state").save(RunState(pr=5, repo=REPO, head_sha="h"))
        blocked = invoke(tmp_path, "authorize", "--pr", "5", "--command", "terraform apply")
        allowed = invoke(tmp_path, "authorize", "--pr", "5", "--command", "terraform plan")
        assert blocked.exit_code == 3 and allowed.exit_code == 0

    def test_pauto_gw_032_approve_needs_human_confirmation(self, tmp_path: Path) -> None:
        """PAUTO-GW-032: 非 TTY 且沒有 --yes → 拒絕核准；--yes 才寫入，並綁 head SHA"""
        store = StateStore(tmp_path / "s" / "state")
        store.save(RunState(pr=5, repo=REPO, head_sha="abc12345"))
        refused = invoke(tmp_path, "approve", "--pr", "5", "--gate", "merge")
        assert refused.exit_code != 0
        assert store.load(REPO, 5).approvals == {}
        ok = invoke(tmp_path, "approve", "--pr", "5", "--gate", "merge", "--yes")
        assert ok.exit_code == 0
        assert store.load(REPO, 5).approvals["merge"].head_sha == "abc12345"

"""PAUTO-ST-NNN：autopilot 不變式與四個具名故障情境（每個情境各自獨立測試）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tasks.pr_autopilot.errors import (
    ApprovalRequired,
    PermanentError,
    RunnerBusyError,
    TransientError,
    UsageLimitError,
)
from tasks.pr_autopilot.models import (
    Finding,
    JobStatus,
    Phase,
    Policy,
    Severity,
    Status,
)
from tasks.pr_autopilot.tests.fakes import PR, REPO, FakeGateway
from tasks.pr_autopilot.tests.helpers import World, drive, phases_visited, step_until

HAPPY_EFFECTS = {
    "push": 2,
    "comment": 2,
    "issue": 1,
    "followup": 0,
    "dispatch": 9,
    "cleanup": 1,
}


class TestHappyPath:
    def test_pauto_st_001_end_to_end(self, tmp_path: Path) -> None:
        """PAUTO-ST-001: 完整流程走過 13 個 phase，副作用各恰好一次"""
        w = World(tmp_path)
        res = drive(w)
        st = w.state()
        assert res.status == Status.DONE
        assert st.phase == Phase.CLEANED
        assert set(phases_visited(st)) == {p.value for p in Phase}
        assert w.gw.effect_calls() == HAPPY_EFFECTS
        assert w.gw.pushes == [("feat/x", "h1"), ("feat/x", "h2")]
        assert st.round == 2
        assert w.gw.cleanup_applied == [["feat/x"]]

    def test_pauto_st_002_runner_never_merges(self, tmp_path: Path) -> None:
        """PAUTO-ST-002: 無核准不前進；核准後仍由人類 merge，runner 只觀察"""
        w = World(tmp_path)
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "awaiting_approval:merge")
        assert w.gw.pr_state == "OPEN"
        w.ap.approve(PR, "merge")
        res = w.ap.run(PR)
        assert (res.status, res.reason) == (Status.WAITING, "awaiting_merge")
        assert w.gw.pr_state == "OPEN"
        assert not any(c == "merge" for c in w.gw.calls)

    def test_pauto_st_003_approval_bound_to_head_sha(self, tmp_path: Path) -> None:
        """PAUTO-ST-003: 核准後 head 又變動 → 核准作廢並停下；接受新 head 後須重走 CI"""
        w = World(tmp_path)
        drive(w, human=False)
        w.ap.approve(PR, "merge")
        w.gw.external_push("h3")
        res = w.ap.run(PR)
        st = w.state()
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "stale_head")
        assert st.approvals == {}
        st = w.ap.accept_head(PR)
        assert st.phase == Phase.CI_REGISTERED
        assert st.head_sha == "h3"
        res = drive(w, human=False)
        assert res.reason == "awaiting_approval:merge" or w.state().phase != Phase.MERGE_APPROVAL

    def test_pauto_st_004_terminal_run_is_noop(self, tmp_path: Path) -> None:
        """PAUTO-ST-004: DONE 後再 run 不碰任何外部呼叫"""
        w = World(tmp_path)
        drive(w)
        before = len(w.gw.calls)
        assert w.ap.run(PR).status == Status.DONE
        assert len(w.gw.calls) == before


class TestRefetchBeforePush:
    def test_pauto_st_010_fetch_pr_immediately_precedes_every_push(self, tmp_path: Path) -> None:
        """PAUTO-ST-010: 每次 push 前，最近一次讀取類呼叫必為 fetch_pr（I3）"""
        w = World(tmp_path)
        drive(w)
        pushes = [i for i, c in enumerate(w.gw.calls) if c == "push"]
        assert len(pushes) == 2
        for i in pushes:
            prior = [c for c in w.gw.calls[:i] if c in ("fetch_pr", "job")]
            assert prior[-1] == "fetch_pr"


class TestStaleHeadSha:
    def test_pauto_st_020_stale_head_before_initial_push(self, tmp_path: Path) -> None:
        """PAUTO-ST-020: PUSH 前遠端被別人推進 → needs_human(stale_head)，不 push"""
        w = World(tmp_path)
        step_until(w, lambda s: s.phase == Phase.PUSH)
        w.gw.external_push("hx")
        res = w.ap.run(PR)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "stale_head")
        assert w.gw.pushes == []
        assert w.gw.remote["feat/x"] == "hx"

    def test_pauto_st_021_stale_head_before_fix_push(self, tmp_path: Path) -> None:
        """PAUTO-ST-021: 修正 push 前遠端被推進 → 不 push（不 force、不覆蓋）"""
        w = World(tmp_path)
        step_until(w, lambda s: s.phase == Phase.FIXES_PUSHED)
        w.gw.external_push("hx")
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "stale_head")
        assert w.gw.pushes == [("feat/x", "h1")]
        assert w.gw.remote["feat/x"] == "hx"


class TestLateCiRegistration:
    def test_pauto_st_030_empty_checks_are_not_failure(self, tmp_path: Path) -> None:
        """PAUTO-ST-030: checks 晚註冊 → 一直 waiting，從不判 CI 失敗、不派 ci-fix"""
        gw = FakeGateway()
        gw.register_after["h1"] = 3
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.CI_REGISTERED)
        for _ in range(3):
            res = w.ap.step(PR)
            assert (res.status, res.reason) == (Status.WAITING, "ci_not_registered")
            assert w.state().phase == Phase.CI_REGISTERED
        assert not any("cifix" in k for k in gw.dispatches)
        drive(w)
        assert w.state().phase == Phase.CLEANED
        assert not any("cifix" in k for k in gw.dispatches)

    def test_pauto_st_031_registration_timeout_is_human_not_failure(self, tmp_path: Path) -> None:
        """PAUTO-ST-031: 逾時仍無 checks → needs_human，不是 CI failed"""
        gw = FakeGateway()
        gw.register_after["h1"] = 10**6
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.CI_REGISTERED)
        w.ap.step(PR)
        w.clock.advance(w.policy.ci_registration_timeout_s + 1)
        res = w.ap.step(PR)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "ci_registration_timeout")
        assert not any("cifix" in k for k in gw.dispatches)
        assert w.state().ci_runs == []

    def test_pauto_st_032_checks_of_other_sha_do_not_count(self, tmp_path: Path) -> None:
        """PAUTO-ST-032: 只有舊 SHA 的 checks（綠）不算已註冊"""
        gw = FakeGateway()
        gw.checks_head_override = "old-sha"
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.CI_REGISTERED)
        res = w.ap.step(PR)
        assert (res.status, res.reason) == (Status.WAITING, "ci_not_registered")

    def test_pauto_st_033_real_failure_dispatches_ci_fix_then_recovers(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-033: 已註冊且失敗 → ci-fix → push → 重新等 CI → 綠"""
        gw = FakeGateway()
        gw.bucket["h1"] = "fail"
        w = World(tmp_path, gw)
        drive(w)
        assert any("cifix" in k for k in gw.dispatches)
        assert ("feat/x", "h2") in gw.pushes
        assert w.state().phase == Phase.CLEANED

    def test_pauto_st_034_ci_fix_limit(self, tmp_path: Path) -> None:
        """PAUTO-ST-034: ci-fix 超過上限 → needs_human(ci_fix_limit)，不無限迴圈"""
        gw = FakeGateway()
        for n in range(2, 12):
            gw.bucket[f"h{n}"] = "fail"
        gw.bucket["h1"] = "fail"
        w = World(tmp_path, gw, Policy(max_ci_fixes=2))
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "ci_fix_limit")


class TestMissingReviewer:
    @staticmethod
    def _world(tmp_path: Path) -> World:
        gw = FakeGateway()
        gw.never_complete.add(f"pr{PR}:review:r1:codex")
        return World(tmp_path, gw)

    def test_pauto_st_040_outstanding_reviewer_blocks_summary(self, tmp_path: Path) -> None:
        """PAUTO-ST-040: 任一 reviewer 未回 → 不摘要（即使其他兩家已完成）"""
        w = self._world(tmp_path)
        for _ in range(8):
            res = w.ap.run(PR)
            w.clock.advance(30)
        assert (res.status, res.reason) == (Status.WAITING, "reviewers_outstanding")
        assert w.gw.comments == []
        done = [r.status for r in w.state().reviewers["1"].values()]
        assert done.count(JobStatus.DONE) == 2

    def test_pauto_st_041_missing_after_timeout_needs_human_and_waive(self, tmp_path: Path) -> None:
        """PAUTO-ST-041: 逾時 → reviewer_missing（仍不摘要）；人類 waive 後才摘要"""
        w = self._world(tmp_path)
        for _ in range(4):
            w.ap.run(PR)
            w.clock.advance(30)
        w.clock.advance(w.policy.reviewer_timeout_s + 1)
        res = w.ap.run(PR)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "reviewer_missing")
        assert w.gw.comments == []
        assert not any("fix" in k for k in w.gw.dispatches)
        w.ap.waive_reviewer(PR, "codex")
        w.ap.run(PR)
        assert len(w.gw.comments) == 1


class TestMidReviewMerge:
    def test_pauto_st_050_merge_while_reviewers_outstanding(self, tmp_path: Path) -> None:
        """PAUTO-ST-050: review 途中 merge → 等 reviewer 才摘要；修正走新 PR，不 push 舊分支"""
        w = World(tmp_path)
        step_until(
            w,
            lambda s: s.phase == Phase.REVIEW_ROUND and s.round == 1 and bool(s.reviewers),
        )
        w.gw.merge()
        res = w.ap.step(PR)
        assert w.gw.comments == [] or res.reason == "reviewers_outstanding"
        drive(w)
        st = w.state()
        assert st.merged_during_review is True
        assert st.phase == Phase.CLEANED
        assert w.gw.pushes == [("feat/x", "h1")]
        assert len(w.gw.followups) == 1
        fu = w.gw.followups[0]
        assert [f.id for f in fu["findings"]] == ["F1"]
        assert st.followup is not None and st.followup.pr == 900
        assert not any(":fix:" in k for k in w.gw.dispatches)

    def test_pauto_st_051_merge_after_fix_before_push(self, tmp_path: Path) -> None:
        """PAUTO-ST-051: fix 完成但未 push 時被 merge → 以最新 main 開新 PR 承接，不 push 舊分支"""
        w = World(tmp_path)
        step_until(w, lambda s: s.phase == Phase.FIXES_PUSHED)
        w.gw.merge()
        drive(w)
        assert w.gw.pushes == [("feat/x", "h1")]
        assert len(w.gw.followups) == 1
        assert w.gw.followups[0]["source_ref"] == "h2"
        assert w.gw.followups[0]["base_ref"] == "h1"  # 只搬「修正本身」：h1..h2 的差異，不是整檔
        assert w.state().phase == Phase.CLEANED


class TestConvergenceLimits:
    def test_pauto_st_055_circuit_breaker_after_max_rounds(self, tmp_path: Path) -> None:
        """PAUTO-ST-055: 第 2 輪仍有 blocking → circuit_breaker 停下，不開第 3 輪、不再派 fix"""
        gw = FakeGateway()
        gw.review_script[(2, "codex")] = [
            Finding(
                id="F2",
                severity=Severity.CRITICAL,
                title="新問題",
                voice="codex",
                evidence="b.py:1",
            )
        ]
        w = World(tmp_path, gw)
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "circuit_breaker")
        assert w.state().round == 2
        assert [k for k in gw.dispatches if ":fix:" in k] == [f"pr{PR}:fix:r1"]

    def test_pauto_st_056_finding_without_evidence_never_blocks(self, tmp_path: Path) -> None:
        """PAUTO-ST-056: 沒有 evidence 的 Important 不阻擋收斂（Step 7 規則），改列為延後項目"""
        gw = FakeGateway()
        gw.review_script = {
            (1, "codex"): [
                Finding(id="X1", severity=Severity.IMPORTANT, title="推測", voice="codex")
            ]
        }
        w = World(tmp_path, gw)
        drive(w)
        assert not any(":fix:" in k for k in gw.dispatches)
        assert gw.issues and "X1" in gw.issues[0][1]


class TestEntryChecks:
    def test_pauto_st_057_closed_pr_stops(self, tmp_path: Path) -> None:
        """PAUTO-ST-057: PR 被關閉（未 merge）→ needs_human(pr_closed)，不做任何副作用"""
        gw = FakeGateway()
        gw.pr_state = "CLOSED"
        w = World(tmp_path, gw)
        res = w.ap.run(PR)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "pr_closed")
        assert gw.effect_calls() == dict.fromkeys(HAPPY_EFFECTS, 0)

    def test_pauto_st_058_wrong_checkout_branch_stops(self, tmp_path: Path) -> None:
        """PAUTO-ST-058: 目前分支不是 PR 的 head 分支 → branch_mismatch"""
        gw = FakeGateway()
        gw.branch = "nightly-agent/2026-11-29/x"
        w = World(tmp_path, gw)
        res = w.ap.run(PR)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "branch_mismatch")

    def test_pauto_st_059_adopt_skips_implement_job(self, tmp_path: Path) -> None:
        """PAUTO-ST-059: adopt 模式（PR 已有工作）不派 implement job"""
        gw = FakeGateway()
        gw.local = "h0"
        w = World(tmp_path, gw)
        w.ap.init(PR, adopt=True)
        drive(w)
        assert f"pr{PR}:implement" not in gw.dispatches


class TestMutatorLocking:
    """code review：會寫 state 的 API 必須與 run 互斥，否則更新會遺失、單次核准可能復活。"""

    def test_pauto_st_130_mutators_refuse_while_runner_holds_lock(self, tmp_path: Path) -> None:
        """PAUTO-ST-130: approve／waive／accept-head／authorize 在 runner 持鎖時一律拒絕"""
        w = World(tmp_path)
        step_until(
            w, lambda s: s.phase == Phase.REVIEW_ROUND and s.round == 1 and bool(s.reviewers)
        )
        w.ap.approve(PR, "opaque_command", command="python3 -c 'x'")  # head 已確定才核准
        with w.store.lock(REPO, PR):
            with pytest.raises(RunnerBusyError):
                w.ap.approve(PR, "merge")
            with pytest.raises(RunnerBusyError):
                w.ap.waive_reviewer(PR, "codex")
            with pytest.raises(RunnerBusyError):
                w.ap.accept_head(PR)
            with pytest.raises(RunnerBusyError):
                w.ap.authorize_command(PR, "python3 -c 'x'")
        w.ap.authorize_command(PR, "python3 -c 'x'")  # 鎖釋放後可用，且核准仍在（未被誤消耗）

    def test_pauto_st_131_non_gated_authorize_needs_no_lock(self, tmp_path: Path) -> None:
        """PAUTO-ST-131: 不需核准的指令只讀 classify，不取鎖（hook 不被長時間 run 卡住）"""
        w = World(tmp_path)
        w.ap.init(PR)
        with w.store.lock(REPO, PR):
            w.ap.authorize_command(PR, "git status")


class TestCiFixAfterConvergence:
    def test_pauto_st_140_ci_fix_after_converged_is_reviewed_again(self, tmp_path: Path) -> None:
        """PAUTO-ST-140: CONVERGED 後 CI 轉紅 → cifix 的新程式碼必須再過一輪 review 才能進核准"""
        gw = FakeGateway()
        gw.review_script = {}  # 第 1 輪就收斂
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.CONVERGED)
        gw.bucket["h1"] = "fail"
        drive(w)
        assert f"pr{PR}:cifix:1" in gw.dispatches
        assert f"pr{PR}:review:r2:codex" in gw.dispatches  # cifix 的 head 被重新審查
        assert w.state().phase == Phase.CLEANED

    def test_pauto_st_141_ci_fix_after_last_allowed_round_stops(self, tmp_path: Path) -> None:
        """PAUTO-ST-141: 已用滿審查輪數後的 cifix 不再開新輪 → circuit_breaker，不無審查直通核准"""
        w = World(tmp_path)
        step_until(w, lambda s: s.phase == Phase.CONVERGED and s.round == 2)
        w.gw.bucket["h2"] = "fail"
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "circuit_breaker")
        assert not any(":review:r3:" in k for k in w.gw.dispatches)

    def test_pauto_st_142_ci_fix_before_first_review_does_not_skip_round(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-142: 第 1 輪 review 之前的 cifix 不增加輪數（仍是第 1 輪）"""
        gw = FakeGateway()
        gw.bucket["h1"] = "fail"
        w = World(tmp_path, gw)
        drive(w)
        assert f"pr{PR}:review:r1:codex" in gw.dispatches


class TestGateStrictness:
    def test_pauto_st_120_early_approval_does_not_cover_later_head(self, tmp_path: Path) -> None:
        """PAUTO-ST-120: 在 head=h1 時預先核准，不能用來 merge 之後（修正推出的）h2"""
        w = World(tmp_path)
        step_until(w, lambda s: s.phase == Phase.CI_REGISTERED)
        w.ap.approve(PR, "merge")
        assert w.state().approvals["merge"].head_sha == "h1"
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "awaiting_approval:merge")
        assert w.state().head_sha == "h2"

    def test_pauto_st_121_merge_commit_required_before_retro(self, tmp_path: Path) -> None:
        """PAUTO-ST-121: merge 已發生但 merge commit 尚未就緒 → 等待，不進 retro（Step 10 驗證）"""
        gw = FakeGateway()
        gw.merge_commit_value = ""
        w = World(tmp_path, gw)
        drive(w, human=False)
        w.ap.approve(PR, "merge")
        gw.merge()
        res = w.ap.run(PR)
        assert (res.status, res.reason) == (Status.WAITING, "merge_commit_pending")
        assert w.state().phase == Phase.MERGED
        assert not any(k.endswith(":retro") for k in gw.dispatches)
        gw.merge_commit = "mc1"
        assert drive(w).status == Status.DONE

    def test_pauto_st_122_converged_rechecks_ci_on_final_head(self, tmp_path: Path) -> None:
        """PAUTO-ST-122: CONVERGED 時最終 head 的 CI 轉紅 → 回 CI_GREEN，不進 MERGE_APPROVAL"""
        w = World(tmp_path)
        step_until(w, lambda s: s.phase == Phase.CONVERGED)
        w.gw.bucket["h2"] = "fail"
        w.ap.step(PR)
        assert w.state().phase == Phase.CI_GREEN

    def test_pauto_st_123_converged_pending_ci_waits(self, tmp_path: Path) -> None:
        """PAUTO-ST-123: CONVERGED 時最終 head 的 CI 還在跑 → 等待"""
        w = World(tmp_path)
        step_until(w, lambda s: s.phase == Phase.CONVERGED)
        w.gw.bucket["h2"] = "pending"
        res = w.ap.step(PR)
        assert (res.status, res.reason) == (Status.WAITING, "ci_pending")
        assert w.state().phase == Phase.CONVERGED


class TestReviewHeadBinding:
    def test_pauto_st_093_head_moves_mid_review_is_stale(self, tmp_path: Path) -> None:
        """PAUTO-ST-093: review 進行中別人推進 head → stale_head，不對舊 head 的結果摘要"""
        w = World(tmp_path)
        step_until(
            w, lambda s: s.phase == Phase.REVIEW_ROUND and s.round == 1 and bool(s.reviewers)
        )
        w.gw.external_push("hx")
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "stale_head")
        assert w.gw.comments == []

    def test_pauto_st_094_existing_checkpoint_final_counts_as_summary(self, tmp_path: Path) -> None:
        """PAUTO-ST-094: pr-cycle-deep 已張貼該輪 checkpoint-final → 採用，不再貼 autopilot 摘要"""
        gw = FakeGateway()
        gw.comments.append('<!-- checkpoint-final:{"review_round": 1, "head": "h1"} -->\nfinal')
        w = World(tmp_path, gw)
        drive(w)
        assert not any(f"autopilot:review-summary pr={PR} round=1" in c for c in gw.comments)
        assert any(f"autopilot:review-summary pr={PR} round=2" in c for c in gw.comments)

    def test_pauto_st_095_voices_limited_to_detected_set(self, tmp_path: Path) -> None:
        """PAUTO-ST-095: init 指定可用 voices（detect_voices 結果）→ 只派這些，不等不存在的 voice"""
        w = World(tmp_path)
        w.ap.init(PR, reviewers=["claude", "codex"])
        drive(w)
        keys = [k for k in w.gw.dispatches if ":review:" in k]
        assert keys and not any(k.endswith(":gemini") for k in keys)
        assert w.state().phase == Phase.CLEANED


class TestFollowupSource:
    def test_pauto_st_052_followup_uses_local_head_when_agent_omits_new_head(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-052: agent 沒帶 --new-head 時，follow-up 仍以本機 HEAD 為來源（不掉資料）"""
        gw = FakeGateway()
        gw.omit_new_head = True
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.FIXES_PUSHED)
        gw.merge()
        drive(w)
        assert len(gw.followups) == 1
        assert gw.followups[0]["source_ref"] == "h2"  # 取自 local_head，不是空字串
        assert gw.followups[0]["base_ref"] == "h1"

    def test_pauto_st_053_fix_without_new_commit_stops_instead_of_empty_followup(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-053: merge 後 fix 完成卻沒有新 commit → needs_human，不建空的 follow-up"""
        gw = FakeGateway()
        gw.fix_noop = True
        gw.omit_new_head = True  # agent 也沒回報任何 head：確實沒有新 commit
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.FIXES_PUSHED)
        gw.merge()
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "fix_produced_no_commit")
        assert gw.followups == []


class TestFollowupSourceVerification:
    """code review 第 3 輪：merge 後本機 checkout 可能已離開 PR 分支（--delete-branch）。"""

    def test_pauto_st_054_agent_head_used_even_if_checkout_left_the_branch(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-054: agent 有回報 new_head 時以它為來源，不受本機 checkout 已切到 main 影響"""
        gw = FakeGateway()
        gw.local_after_fix = "main-tip"  # fix 完成後本機 HEAD 其實停在 main 的 tip
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.FIXES_PUSHED)
        w.gw.merge()
        w.gw.branch = "main"  # gh pr merge 把 checkout 切到 main、刪掉本機 PR 分支
        drive(w)
        assert len(w.gw.followups) == 1
        assert w.gw.followups[0]["source_ref"] == "h2"  # agent 回報的 fix commit，不是 main tip

    def test_pauto_st_055_local_fallback_requires_checkout_on_pr_branch(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-055: 沒有 agent 回報、又不在 PR 分支 → 不憑本機 HEAD 猜，轉人工"""
        gw = FakeGateway()
        gw.omit_new_head = True
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.FIXES_PUSHED)
        gw.merge()
        gw.branch = "main"
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "followup_source_unverified")
        assert gw.followups == []

    def test_pauto_st_056_source_must_descend_from_reviewed_head(self, tmp_path: Path) -> None:
        """PAUTO-ST-056: 來源不是 st.head_sha 的後代 → 轉人工，不建 follow-up（不反向套回 PR）"""
        gw = FakeGateway()
        gw.descendant = False
        w = World(tmp_path, gw)
        step_until(w, lambda s: s.phase == Phase.FIXES_PUSHED)
        gw.merge()
        res = drive(w, human=False)
        assert (res.status, res.reason) == (Status.NEEDS_HUMAN, "followup_source_unverified")
        assert gw.followups == []


class TestRetryAndBackoff:
    def test_pauto_st_060_transient_504_retried_with_exponential_backoff(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-060: GitHub 504 以 1,2,4 秒指數 backoff 重試後成功"""
        w = World(tmp_path)
        w.gw.raise_on["fetch_pr"] = [TransientError("HTTP 504")] * 3
        w.ap.run(PR)
        assert w.clock.sleeps[:3] == [1.0, 2.0, 4.0]
        assert w.gw.calls.count("fetch_pr") >= 4

    def test_pauto_st_061_backoff_is_capped(self, tmp_path: Path) -> None:
        """PAUTO-ST-061: backoff 不超過 backoff_cap_s"""
        w = World(tmp_path, policy=Policy(transient_attempts=8, backoff_cap_s=5.0))
        w.gw.raise_on["fetch_pr"] = [TransientError("HTTP 504")] * 7
        w.ap.run(PR)
        assert max(w.clock.sleeps) == 5.0

    def test_pauto_st_062_exhaustion_is_waiting_not_crash(self, tmp_path: Path) -> None:
        """PAUTO-ST-062: 重試用盡 → waiting(transient_exhausted)，狀態保留可 resume"""
        w = World(tmp_path)
        w.gw.raise_on["fetch_pr"] = [TransientError("HTTP 504")] * 50
        res = w.ap.run(PR)
        assert (res.status, res.reason) == (Status.WAITING, "transient_exhausted")
        assert len(w.clock.sleeps) == w.policy.transient_attempts - 1
        w.gw.raise_on["fetch_pr"] = []
        assert drive(w).status == Status.DONE

    def test_pauto_st_063_permanent_error_not_retried(self, tmp_path: Path) -> None:
        """PAUTO-ST-063: 永久性錯誤不重試，轉 needs_human"""
        w = World(tmp_path)
        w.gw.raise_on["fetch_pr"] = [PermanentError("HTTP 404 Not Found")]
        res = w.ap.run(PR)
        assert res.status == Status.NEEDS_HUMAN
        assert res.reason.startswith("permanent_error")
        assert w.gw.calls.count("fetch_pr") == 1
        assert w.clock.sleeps == []


class TestUsageLimit:
    def test_pauto_st_070_pause_writes_one_handover_and_resumes(self, tmp_path: Path) -> None:
        """PAUTO-ST-070: usage limit → paused＋handover；limit 解除後續跑且不重複副作用"""
        w = World(tmp_path)
        w.gw.raise_on["dispatch_job"] = [UsageLimitError("usage limit reached, resets 5pm")]
        res = w.ap.run(PR)
        assert res.status == Status.PAUSED
        files = sorted(w.handover_dir.glob("*.md"))
        assert len(files) == 1
        text = files[0].read_text(encoding="utf-8")
        assert f"#{PR}" in text and "usage limit" in text and "resume" in text
        st = w.state()
        assert st.pause is not None and st.pause.handover_path == str(files[0])
        assert drive(w).status == Status.DONE
        assert w.gw.effect_calls() == HAPPY_EFFECTS
        assert len(list(w.handover_dir.glob("*.md"))) == 1
        assert w.state().pause is None


class TestApprovalGates:
    def test_pauto_st_080_terraform_and_migration_files_need_their_own_approval(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-080: PR 動到 .tf／migrations → MERGE_APPROVAL 另需對應 gate 核准"""
        gw = FakeGateway()
        gw.files = ["infra/main.tf.json", "infra/prod.tfvars.json", "db/migrations/001_init.sql"]
        w = World(tmp_path, gw)
        seen: list[str] = []
        for _ in range(60):
            res = w.ap.run(PR)
            if res.reason.startswith("awaiting_approval:"):
                gate = res.reason.split(":", 1)[1]
                seen.append(gate)
                w.ap.approve(PR, gate)
            elif res.status == Status.WAITING:
                w.clock.advance(30)
            if res.reason == "awaiting_merge":
                break
        assert set(seen) == {"merge", "terraform_apply", "db_migration"}

    @pytest.mark.parametrize(
        ("command", "gate"),
        [
            ("terraform apply", "terraform_apply"),
            ("env TF_VAR_x=1 terraform apply -target=aws_s3_bucket.b", "terraform_apply"),
            ("alembic upgrade head", "db_migration"),
            ("prisma migrate deploy", "db_migration"),
            ("sudo flyway migrate", "db_migration"),
            # 安全審查：解析歧義／wrapper／子 shell／換行都必須 fail closed
            ("terraform plan\nterraform apply", "terraform_apply"),
            ("terraform plan & terraform apply", "terraform_apply"),
            ("echo $(terraform apply)", "terraform_apply"),
            ("(terraform apply)", "terraform_apply"),
            ("echo `terraform destroy`", "terraform_apply"),
            ("timeout 10 terraform apply", "terraform_apply"),
            ("nice -n 5 terraform apply", "terraform_apply"),
            ("sudo -u deploy terraform apply", "terraform_apply"),
            ("bash -lc 'terraform apply'", "terraform_apply"),
            ("python -m alembic upgrade head", "db_migration"),
            ("npx prisma migrate deploy", "db_migration"),
            ("terraform plan > out.txt; terraform destroy", "terraform_apply"),
            # 第二輪審查：字中引號／反斜線、變數展開、eval
            ('terr""aform apply', "terraform_apply"),
            ('"terra"form apply', "terraform_apply"),
            ("terraform ap\\ply", "terraform_apply"),
            ("t\\erraform apply", "terraform_apply"),
            ("$TF apply", "terraform_apply"),
            ("X=terraform; $X apply", "terraform_apply"),
            ("terraform $SUB", "terraform_apply"),
            ('eval "terraform apply"', "terraform_apply"),
            ("alembic up''grade head", "db_migration"),
            ("terraform ap''ply", "terraform_apply"),
            ('terraform "ap"ply', "terraform_apply"),
            ("ter''raform apply", "terraform_apply"),
            ("terraform ap{ply,}", "terraform_apply"),
            # 第三輪審查：不透明性分散在不同段、續行、命令位置為變數
            ("A=terraform\nB=apply; $A $B", "terraform_apply"),
            ("terra\\\nform apply", "terraform_apply"),
            ("A=terra;B=form;C=ap;D=ply; $A$B $C$D", "opaque_command"),
            ('eval "$(cat script.sh)"', "opaque_command"),
            ("source ./env.sh", "opaque_command"),
            ("echo terraform | xargs -I{} {} apply", "terraform_apply"),
            ("printf apply | xargs terraform", "terraform_apply"),
            # 第四輪審查：glob、命令替換拼接、直譯器內嵌、管線餵 shell
            ("terraform ap?ly", "terraform_apply"),
            ("terraform a[p]ply", "terraform_apply"),
            ("$(printf terra)form apply", "terraform_apply"),
            ("bash <(echo terraform apply)", "terraform_apply"),
            ('python3 -c "import os; os.system(chr(116))"', "opaque_command"),
            ("node -e 'require(\"child_process\")'", "opaque_command"),
            ("cat plan.sh | sh", "opaque_command"),
            ("echo x | sudo bash", "opaque_command"),
            # 第五輪審查：短選項群組、更多直譯器、|&、wrapper 後的 shell
            ("python3 -Sc 'print(1)'", "opaque_command"),
            ("perl -E 'say 1'", "opaque_command"),
            ("node --eval 'x'", "opaque_command"),
            ("php -r 'x();'", "opaque_command"),
            ("awk 'BEGIN{system(1)}'", "opaque_command"),
            ("echo x |& bash", "opaque_command"),
            ("echo x | env FOO=1 bash", "opaque_command"),
            ("echo x | timeout 5 sh", "opaque_command"),
            ("echo x | busybox sh", "opaque_command"),
            # 第六輪審查：wrapper 的選項參數不可讓命令詞被誤判
            ("echo x | sudo -u root bash", "opaque_command"),
            ("echo x | timeout -s KILL 5 sh", "opaque_command"),
            ("echo x | nice -n 5 bash", "opaque_command"),
            ("echo x | env -u HOME bash", "opaque_command"),
            ("echo x | stdbuf -o0 bash", "opaque_command"),
            # 第七輪審查：帶版本號的直譯器名稱
            ("echo x | python3.12", "opaque_command"),
            ("python3.11 -c 'x'", "opaque_command"),
            ("echo x | /usr/bin/python3.13", "opaque_command"),
            ("echo x | node20", "opaque_command"),
            ("echo x | ruby3.3", "opaque_command"),
            ("sudo -u root python3 -c 'x'", "opaque_command"),
            ("timeout -s KILL 5 perl -e 'x'", "opaque_command"),
            ("/usr/local/bin/terraform apply", "terraform_apply"),
        ],
    )
    def test_pauto_vl_081_gated_commands_blocked_without_approval(
        self, tmp_path: Path, command: str, gate: str
    ) -> None:
        """PAUTO-VL-081: terraform apply／db migration 指令無核准即拒絕（含 wrapper）"""
        w = World(tmp_path)
        w.ap.init(PR)
        with pytest.raises(ApprovalRequired) as ei:
            w.ap.authorize_command(PR, command)
        assert ei.value.gate == gate

    def test_pauto_vl_083_opaque_approval_bound_to_exact_command_single_use(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-VL-083: opaque_command 核准綁定確切指令且單次有效；換指令或重用都要重新核准"""
        w = World(tmp_path)
        w.ap.init(PR)
        cmd = 'python3 -c "print(1)"'
        w.ap.approve(PR, "opaque_command", command=cmd)
        with pytest.raises(ApprovalRequired):
            w.ap.authorize_command(PR, 'python3 -c "print(2)"')
        w.ap.authorize_command(PR, cmd)  # 第一次通過
        with pytest.raises(ApprovalRequired):
            w.ap.authorize_command(PR, cmd)  # 單次使用，已消耗

    def test_pauto_vl_084_opaque_approval_requires_command_and_unknown_gate_rejected(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-VL-084: 核准 opaque_command 必須指定指令；未知 gate 名稱一律拒絕"""
        w = World(tmp_path)
        w.ap.init(PR)
        with pytest.raises(PermanentError):
            w.ap.approve(PR, "opaque_command")
        with pytest.raises(PermanentError):
            w.ap.approve(PR, "merg")

    def test_pauto_vl_082_readonly_variants_allowed(self, tmp_path: Path) -> None:
        """PAUTO-VL-082: plan／check 等唯讀指令放行"""
        w = World(tmp_path)
        w.ap.init(PR)
        for cmd in (
            "terraform plan",
            "alembic check",
            "prisma migrate diff",
            "git status",
            "echo terraform",
            "echo $HOME",
            "rg 'a.*b' src",
            "make ci",
            "uv run pytest -q",
            "ls -la $PWD",
            "terraform plan && alembic current",
        ):
            w.ap.authorize_command(PR, cmd)

    def test_pauto_st_083_destructive_cleanup_needs_approval_scoped_to_items(
        self, tmp_path: Path
    ) -> None:
        """PAUTO-ST-083: cleanup 無核准不執行；核准只涵蓋當時列出的項目（#543）"""
        w = World(tmp_path)
        res = drive(w, human=False)
        while res.reason != "awaiting_approval:cleanup":
            from tasks.pr_autopilot.tests.helpers import human_action

            assert human_action(w, res)
            res = drive(w, human=False)
        assert w.gw.cleanup_applied == []
        w.ap.approve(PR, "cleanup")
        w.gw.cleanup_pending.append("someone-elses-branch")
        drive(w)
        assert w.gw.cleanup_applied == [["feat/x"]]


class TestIdempotentAdoption:
    def test_pauto_st_090_existing_retro_is_adopted(self, tmp_path: Path) -> None:
        """PAUTO-ST-090: 遠端已有 retro → 採用，不再派 retro job"""
        gw = FakeGateway()
        gw.retro_done = True
        w = World(tmp_path, gw)
        drive(w)
        assert not any(k.endswith(":retro") for k in gw.dispatches)

    def test_pauto_st_091_existing_issue_marker_not_refiled(self, tmp_path: Path) -> None:
        """PAUTO-ST-091: state 遺失 ledger 但遠端已有 issue marker → 不重複建票"""
        w = World(tmp_path)
        drive(w)
        assert w.gw.effect_calls()["issue"] == 1
        reset = w.state().model_copy(
            update={
                "phase": Phase.FOLLOWUPS_FILED,
                "status": Status.ACTIVE,
                "effects": {},
                "created_issues": {},
            }
        )
        w.store.save(reset)
        w.restart()
        drive(w)
        assert w.gw.effect_calls()["issue"] == 1
        assert w.state().created_issues == {"pr": 100}

    def test_pauto_st_092_existing_summary_marker_not_reposted(self, tmp_path: Path) -> None:
        """PAUTO-ST-092: 遠端已有第 1 輪摘要 marker → 不重複留言（只補第 2 輪）"""
        gw = FakeGateway()
        gw.comments.append(f"<!-- autopilot:review-summary pr={PR} round=1 -->\nold")
        w = World(tmp_path, gw)
        drive(w)
        assert len(gw.comments) == 2

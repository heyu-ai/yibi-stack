"""安全審視提出的三個問題：核准最後一哩路的 head 綁定、fork 同名分支的 PR 混淆、probe 被第三方內容欺騙。

公開 repo 任何人都能在 PR 與 issue 底下留言，所以「以內容比對判斷自己的寫入已落地」必須同時驗證
作者；`gh pr list --head` 只比對分支名，fork 的同名分支也會命中。
"""

from __future__ import annotations

import json
from pathlib import Path

from fakes import BRANCH, PR_NUMBER, FakeWorld, make_config
from harness import drive, new_store
from pr_autopilot.adapters import GhCli, ManualMerger
from pr_autopilot.phases import Phase
from pr_autopilot.ports import GhError, ShellResult
from pr_autopilot.state import Status

GH_504 = GhError("x", stderr="HTTP 504: 504 Gateway Timeout (https://api.github.com/graphql)")


class Scripted:
    def __init__(self, *steps: tuple[list[str], ShellResult]) -> None:
        self.steps = list(steps)
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], **_: object) -> ShellResult:
        self.calls.append(argv)
        assert self.steps, f"多餘的呼叫：{argv}"
        prefix, result = self.steps.pop(0)
        assert argv[: len(prefix)] == prefix, f"預期 {prefix}，實際 {argv}"
        return result


def ok(obj: object) -> ShellResult:
    return ShellResult(0, json.dumps(obj), "")


def scenario(tmp_path: Path) -> FakeWorld:
    world = FakeWorld(tmp_path, commits=0)
    world.cleanup_safe = {BRANCH}
    return world


# --------------------------------------------- 1. 核准最後一哩路的 head 綁定


def test_manual_merge_instruction_pins_the_approved_head() -> None:
    """人類照貼的指令也要綁 head：核准後 head 又被動過，gh 會拒絕 merge。"""
    text = ManualMerger().instruction(5, "h" * 40)
    assert (
        text.splitlines()[0]
        == f"! gh pr merge 5 --squash --delete-branch --match-head-commit {'h' * 40}"
    )


def test_merged_head_that_differs_from_the_approved_head_is_recorded(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(
        world,
        store,
        config,
        stop_on=lambda r: r.phase is Phase.MERGED and r.status is Status.WAITING_HUMAN,
    )
    approved = store.load().approvals["merge"]["head_sha"]  # type: ignore[union-attr]
    world.external_push()  # 核准之後有人又推了新 commit，隨即被 merge
    world.external_merge()

    drive(world, store, config)

    ev = store.load().evidence["MERGED"][-1]  # type: ignore[union-attr]
    assert ev["head_matches_approval"] is False
    assert ev["approved_head"] == approved and ev["merged_head"] != approved


def test_merged_head_that_matches_the_approval_is_recorded_as_such(tmp_path: Path) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    drive(world, store, config)
    ev = store.load().evidence["MERGED"][-1]  # type: ignore[union-attr]
    assert ev["head_matches_approval"] is True


# ------------------------------------------ 2. fork 同名分支的 PR 混淆

PR_BASE = {
    "number": 5,
    "state": "OPEN",
    "headRefOid": "a" * 40,
    "headRefName": "feat/x",
    "baseRefName": "main",
    "isDraft": False,
    "mergeStateStatus": "CLEAN",
    "mergeCommit": None,
    "url": "https://github.com/acme/widgets/pull/5",
}


def pr(number: int, owner: str | None, **over: object) -> dict[str, object]:
    data: dict[str, object] = {**PR_BASE, "number": number, **over}
    if owner is not None:
        data["headRepositoryOwner"] = {"login": owner}
    return data


def find(listing: list[dict[str, object]], **kw: str) -> object:
    shell = Scripted((["gh", "pr", "list"], ok(listing)))
    return GhCli(shell, repo="acme/widgets", **kw).find_pr_by_head("feat/x")  # type: ignore[arg-type]


def test_view_parses_the_head_repository_owner() -> None:
    shell = Scripted((["gh", "pr", "view"], ok(pr(5, "acme"))))
    assert GhCli(shell, repo="acme/widgets").view_pr(5).head_owner == "acme"


def test_a_forks_pr_with_the_same_branch_name_is_not_ours() -> None:
    got = find([pr(9, "mallory"), pr(5, "acme")], head_owner="acme", base="main")
    assert got is not None and got.number == 5  # type: ignore[attr-defined]


def test_only_a_forks_pr_means_there_is_no_pr_of_ours() -> None:
    assert find([pr(9, "mallory")], head_owner="acme", base="main") is None


def test_a_pr_against_another_base_is_not_ours() -> None:
    assert find([pr(7, "acme", baseRefName="release")], head_owner="acme", base="main") is None


def test_a_deleted_fork_with_no_owner_is_not_trusted_when_the_owner_is_configured() -> None:
    assert find([pr(9, None)], head_owner="acme", base="main") is None


def test_without_configuration_the_behaviour_is_unchanged() -> None:
    got = find([pr(9, "mallory")])
    assert got is not None and got.number == 9  # type: ignore[attr-defined]


# ---------------------------------------- 3. probe 不可被第三方內容欺騙


def test_comments_and_issues_carry_their_authors() -> None:
    shell = Scripted(
        (["gh", "api", "--paginate"], ok([{"id": 1, "body": "a", "user": {"login": "bot"}}])),
        (
            ["gh", "api", "--paginate"],
            ok([{"number": 7, "title": "t", "body": "b", "user": {"login": "me"}}]),
        ),
    )
    gh = GhCli(shell, repo="acme/widgets")
    assert gh.list_comments(5)[0].author == "bot"
    assert gh.list_issues()[0].author == "me"


def test_viewer_login_is_read_once_and_failures_fail_closed() -> None:
    shell = Scripted((["gh", "api", "user"], ok({"login": "me"})))
    gh = GhCli(shell, repo="acme/widgets")
    assert gh.viewer_login() == "me"
    assert gh.viewer_login() == "me"  # 第二次不再呼叫 gh（Scripted 沒有第二個步驟）

    broken = GhCli(Scripted((["gh", "api", "user"], ShellResult(1, "", "HTTP 401"))), repo="a/b")
    try:
        broken.viewer_login()
    except GhError:
        pass
    else:
        raise AssertionError("無法確認登入帳號時必須報錯，不能當成『不驗證作者』")


def test_a_third_party_comment_with_our_marker_does_not_suppress_the_summary(
    tmp_path: Path,
) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()

    def spoof(w: FakeWorld) -> None:
        marker = f"<!-- pr-autopilot:pr-{PR_NUMBER}:round-1:{w.pr['head']} -->"
        w.inject_comment(PR_NUMBER, f"{marker}\n假的 summary", "mallory")

    world.on("github.post_comment", spoof, nth=1)
    world.fault("github.post_comment", GH_504, times=1, after_effect=False)  # 逼 runner 走 probe
    drive(world, store, config)
    assert world.counts["comment"] == 2, "第一輪的 summary 被第三方留言騙過而略過了"


def test_a_third_party_issue_with_our_source_line_does_not_suppress_the_followup(
    tmp_path: Path,
) -> None:
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()

    def spoof(w: FakeWorld) -> None:
        w.inject_issue(
            f"來源：PR #{PR_NUMBER}（merge commit {w.prs[PR_NUMBER]['merge_commit']}）\n假的",
            "mallory",
        )

    world.on("github.create_issue", spoof, nth=1)
    world.fault("github.create_issue", GH_504, times=1, after_effect=False)
    drive(world, store, config)
    assert world.counts["issue_create"] == 1, "follow-up issue 被第三方 issue 騙過而略過了"


def test_our_own_landed_comment_is_still_recognised_by_the_probe(tmp_path: Path) -> None:
    """負樣本：作者檢查不能把自己真正落地的寫入也擋掉（否則 504 之後會重複留言）。"""
    world, store, config = scenario(tmp_path), new_store(tmp_path), make_config()
    world.fault("github.post_comment", GH_504, times=1, after_effect=True)
    drive(world, store, config)
    assert world.counts["comment"] == 2

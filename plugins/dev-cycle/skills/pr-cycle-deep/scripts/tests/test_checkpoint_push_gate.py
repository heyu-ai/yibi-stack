"""CPG: guarded push 不得把 review checkpoint 推進死結。

真實的 preflight-pr-push.sh、review_checkpoint.py、Git 與 bare remote；只替換 gh。
事故形狀（lessons DB）：
- mob 審過的 Step 8 直接推修正：yibi-mvp #3415、yibi-story-engine #305、yibi-tts-service #158
- post-fix 之後在 Step 7 再推一次：yibi-story-engine #281、yibi-stack #689／#687、yibi-mvp #3362
- pass 2 的 Step 2 為解衝突推送：yibi-mvp #3365
- pass 1 post-fix 之後、new-pass 之前又推送：yibi-mvp #3338
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404
from collections.abc import Callable
from pathlib import Path

import pytest
from test_review_checkpoint import (
    _aggregate,
    _case,
    _git,
    _late,
    _metadata,
    _move,
    _ok,
    _review_boundary,
    _route,
    _run,
    _state,
    _voices,
)

GATE = Path(__file__).resolve().parent.parent / "preflight-pr-push.sh"
Env = dict[str, str]
Builder = Callable[[Path, Env], None]


def _repo(tmp_path: Path) -> tuple[Path, Env]:
    root, env = _case(tmp_path)
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
    )
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(remote, env, "init", "--bare", "-q")
    _git(root, env, "checkout", "-qb", "feature")
    _git(root, env, "remote", "add", "origin", str(remote))
    _metadata(env, headRefName="feature")
    return root, env


def _configure(root: Path, env: Env) -> None:
    _ok(_run(root, env, "configure-ci", "--ci-command", "make ci"))


def _advance(root: Path, env: Env, *steps: str) -> None:
    for step in steps:
        _ok(_run(root, env, "advance", "--next", step))


def _to_pass2(root: Path, env: Env) -> None:
    """pass 1 修正、post-fix、new-pass；停在 pass 2 的 Step 2。"""
    _late(root, env, blocking=True)
    _configure(root, env)
    _route(root, env, "Step 6")
    _move(root, env)
    _ok(_run(root, env, "post-fix"))
    _ok(_run(root, env, "new-pass"))


def _pass2_late(root: Path, env: Env, *, blocking: bool) -> None:
    _to_pass2(root, env)
    _advance(root, env, "Step 3")
    _voices(root, env)
    _advance(root, env, "Step 5")
    _aggregate(root, env, blocking=blocking)


def _late_at(*steps: str, blocking: bool = False, ci: bool = True, pass2: bool = False) -> Builder:
    def build(root: Path, env: Env) -> None:
        if pass2:
            _pass2_late(root, env, blocking=blocking)
        else:
            _late(root, env, blocking=blocking)
            if ci:
                _configure(root, env)
        _advance(root, env, *steps)

    return build


def _early(*steps: str) -> Builder:
    def build(root: Path, env: Env) -> None:
        _ok(_run(root, env, "start"))
        _advance(root, env, *steps)

    return build


def _mid_review(root: Path, env: Env) -> None:
    _review_boundary(root, env)


def _shipped(*, ci_done: bool, pass2: bool = False) -> Builder:
    def build(root: Path, env: Env) -> None:
        if pass2:
            _certified(root, env)
        else:
            _late_at("Step 5b", "Step 5c", "Step 8")(root, env)
        _ok(_run(root, env, "advance", "--next", "Step 9", "--ship-approved"))
        if ci_done:
            _ok(_run(root, env, "ci"))

    return build


def _step7(*, pass2: bool) -> Builder:
    def build(root: Path, env: Env) -> None:
        if pass2:
            _pass2_late(root, env, blocking=True)
        else:
            _late(root, env, blocking=True)
            _configure(root, env)
        _route(root, env, "Step 6")
        _move(root, env)
        _ok(_run(root, env, "post-fix"))

    return build


def _certified(root: Path, env: Env) -> None:
    _step7(pass2=True)(root, env)
    _ok(_run(root, env, "human-review", "--reason", "human read the diff"))


def _no_ci_shipped(*, ci_done: bool) -> Builder:
    def build(root: Path, env: Env) -> None:
        _late_at("Step 5b", "Step 5c", "Step 8", ci=False)(root, env)
        _ok(_run(root, env, "advance", "--next", "Step 9", "--ship-approved"))
        if ci_done:
            _ok(_run(root, env, "ci"))

    return build


def _stale_final(*steps: str) -> Builder:
    def build(root: Path, env: Env) -> None:
        _late_at(*steps, blocking=True)(root, env)
        final = root / ".pr-review/final.md"
        final.write_text(final.read_text() + "edited after checkpoint\n")

    return build


# post-fix 收得下：guard 不得擋。
ALLOWED: dict[str, Builder] = {
    "p1-step5c": _late_at("Step 5b", "Step 5c"),
    "p1-step6": _late_at("Step 5b", "Step 5c", "Step 6", blocking=True),
    "p1-step9": _shipped(ci_done=False),
    "p1-step10": _shipped(ci_done=True),
    "p2-step5c": _late_at("Step 5b", "Step 5c", pass2=True),
    "p2-step6": _late_at("Step 5b", "Step 5c", "Step 6", blocking=True, pass2=True),
    "p2-step8-certified": _certified,
    "p2-step9-certified": _shipped(ci_done=False, pass2=True),
    "p2-step10-certified": _shipped(ci_done=True, pass2=True),
}
# post-fix 收不下，但 pass 1 可以重新 start：SKILL.md Step 1.6／1.7 本來就會在此推送。
RESTARTABLE: dict[str, Builder] = {
    "p1-step1.5": _early(),
    "p1-step1.6": _early("Step 1.6"),
    "p1-step1.7": _early("Step 1.6", "Step 1.7"),
}
# 推下去就沒有便宜或合法的出口：guard 必須擋。
REFUSED: dict[str, Builder] = {
    "p1-step3": _mid_review,
    "p1-step5a": _late_at(),
    "p1-step5b": _late_at("Step 5b"),
    "p1-step5c-blocking": _late_at("Step 5b", "Step 5c", blocking=True),
    "p1-step5c-no-ci": _late_at("Step 5b", "Step 5c", ci=False),
    "p1-step6-no-ci": _late_at("Step 5b", "Step 5c", "Step 6", blocking=True, ci=False),
    "p1-step7": _step7(pass2=False),
    "p1-step8": _late_at("Step 5b", "Step 5c", "Step 8"),
    "p2-step2": _to_pass2,
    "p2-step5b": _late_at("Step 5b", pass2=True),
    "p2-step5c-blocking": _late_at("Step 5b", "Step 5c", blocking=True, pass2=True),
    "p2-step7": _step7(pass2=True),
    "p2-step8": _late_at("Step 5b", "Step 5c", "Step 8", pass2=True),
    "p1-step9-no-ci": _no_ci_shipped(ci_done=False),
    "p1-step10-no-ci": _no_ci_shipped(ci_done=True),
    "p1-step5c-blocking-stale-final": _stale_final("Step 5b", "Step 5c"),
    "p1-step6-stale-final": _stale_final("Step 5b", "Step 5c", "Step 6"),
}


def _publish(root: Path, env: Env) -> str:
    """把 checkpoint 目前的 PR head 推上 remote；回傳它。"""
    _git(root, env, "push", "-q", "origin", "HEAD:feature")
    return _git(root, env, "rev-parse", "HEAD")


def _commit(root: Path, env: Env) -> str:
    _git(root, env, "commit", "--allow-empty", "-qm", "late fix")
    return _git(root, env, "rev-parse", "HEAD")


def _remote_head(root: Path, env: Env) -> str:
    return _git(root, env, "ls-remote", "origin", "refs/heads/feature").split()[0]


def _guarded_push(
    root: Path, env: Env, expected: str, *, cwd: Path | None = None, bash: str = "bash"
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        [
            bash,
            "-c",
            '"$4" "$1" "$2" "$3" && git push -q origin HEAD:feature',
            "guarded-push",
            str(GATE),
            "7",
            expected,
            bash,
        ],
        cwd=cwd or root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize("position", sorted(REFUSED))
def test_push_that_would_strand_checkpoint_is_refused(tmp_path: Path, position: str) -> None:
    """CPG-ST-001: 事故形狀下 guarded push 失敗，remote 與 state.md 都不變。"""
    root, env = _repo(tmp_path)
    REFUSED[position](root, env)
    head = _publish(root, env)
    before = (root / ".pr-review/state.md").read_bytes()
    _commit(root, env)
    result = _guarded_push(root, env, head)
    assert result.returncode == 5, result.stdout + result.stderr
    assert "[STOP]" in result.stderr and "PR_CHECKPOINT_PUSH_GATE=0" in result.stderr
    assert _remote_head(root, env) == head
    assert (root / ".pr-review/state.md").read_bytes() == before


@pytest.mark.parametrize("position", sorted(ALLOWED))
def test_allowed_push_is_recordable_by_post_fix(tmp_path: Path, position: str) -> None:
    """CPG-ST-002: guard 放行的推送，post-fix 一定收得下。"""
    root, env = _repo(tmp_path)
    ALLOWED[position](root, env)
    head = _publish(root, env)
    pushed = _commit(root, env)
    result = _guarded_push(root, env, head)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _remote_head(root, env) == pushed
    _metadata(env, headRefOid=pushed)
    assert _ok(_run(root, env, "post-fix"))["next"] == "Step 7"


@pytest.mark.parametrize("position", sorted(REFUSED))
def test_refused_positions_really_are_dead_ends(tmp_path: Path, position: str) -> None:
    """CPG-ST-003: guard 只擋 helper 真的收不下的推送（繞過 guard 後 post-fix 被拒）。"""
    root, env = _repo(tmp_path)
    REFUSED[position](root, env)
    _publish(root, env)
    _metadata(env, headRefOid=_commit(root, env))
    before = (root / ".pr-review/state.md").read_bytes()
    for args in (("post-fix",), ("resume",), ("new-pass",)):
        assert _run(root, env, *args).returncode == 2, args
    assert _run(root, env, "human-review", "--reason", "x").returncode == 2
    if position.startswith("p2-"):
        assert _run(root, env, "start").returncode == 2
    assert (root / ".pr-review/state.md").read_bytes() == before


@pytest.mark.parametrize("position", sorted(RESTARTABLE))
def test_pass1_pre_review_push_is_allowed_and_restartable(tmp_path: Path, position: str) -> None:
    """CPG-ST-004: Step 1.5～1.7 的修正推送照舊，之後重新 start。"""
    root, env = _repo(tmp_path)
    RESTARTABLE[position](root, env)
    head = _publish(root, env)
    pushed = _commit(root, env)
    assert _guarded_push(root, env, head).returncode == 0
    _metadata(env, headRefOid=pushed)
    assert _ok(_run(root, env, "start"))["head"] == pushed


def _human_review_first(root: Path, env: Env) -> None:
    _ok(_run(root, env, "human-review", "--reason", "human read the diff"))


def _rerun_step5(root: Path, env: Env) -> None:
    """mob 審過的 Step 8：concern 記為 blocking、重跑 Step 5 checkpoint，走到 Step 6。"""
    _aggregate(root, env, blocking=True)
    _advance(root, env, "Step 5b", "Step 5c", "Step 6")


def _finish_review(root: Path, env: Env) -> None:
    """從 Step 2／3／5a 完成本輪 review，走到 Step 5c。"""
    step = _state(root)["next"]
    if step == "Step 2":
        _advance(root, env, "Step 3")
        step = "Step 3"
    if step == "Step 3":
        _voices(root, env)
        _advance(root, env, "Step 5")
        _aggregate(root, env)
    _advance(root, env, "Step 5b", "Step 5c")
    _configure(root, env)


def _new_pass_then_review(root: Path, env: Env) -> None:
    _ok(_run(root, env, "new-pass"))
    _finish_review(root, env)


def _reblock(root: Path, env: Env) -> None:
    """concern 記為 blocking、重建 Step 5 checkpoint、補 ci_command，走到 Step 6。"""
    _aggregate(root, env, blocking=True)
    _configure(root, env)
    _advance(root, env, "Step 5b", "Step 5c", "Step 6")


def _recheckpoint(root: Path, env: Env) -> None:
    """保留改過的 final.md，照原裁決重建 Step 5 checkpoint。"""
    source = str(root / ".pr-review/aggregation.json")
    _ok(_run(root, env, "checkpoint", "--input", source))
    _advance(root, env, "Step 5b", "Step 5c", "Step 6")


def _to(*steps: str) -> Builder:
    return lambda root, env: _advance(root, env, *steps)


# position -> (照訊息要做的 helper 步驟, 訊息必須提到的字)
REMEDIES: dict[str, tuple[Builder, str]] = {
    "p1-step3": (_finish_review, "Step 5 checkpoint"),
    "p1-step5a": (_to("Step 5b", "Step 5c"), 'advance --next "Step 5c"'),
    "p1-step5b": (_to("Step 5c"), 'advance --next "Step 5c"'),
    "p1-step5c-blocking": (_to("Step 6"), 'advance --next "Step 6"'),
    "p1-step6-no-ci": (_configure, "configure-ci"),
    "p1-step5c-no-ci": (_configure, "configure-ci"),
    "p1-step7": (_new_pass_then_review, "new-pass"),
    "p1-step8": (_rerun_step5, "Step 5 checkpoint"),
    "p2-step2": (_finish_review, "Step 5 checkpoint"),
    "p2-step5b": (_to("Step 5c"), 'advance --next "Step 5c"'),
    "p2-step5c-blocking": (_to("Step 6"), 'advance --next "Step 6"'),
    "p2-step7": (_human_review_first, "human-review"),
    "p2-step8": (_rerun_step5, "Step 5 checkpoint"),
    "p1-step9-no-ci": (_reblock, "Step 5 checkpoint"),
    "p1-step10-no-ci": (_reblock, "Step 5 checkpoint"),
    "p1-step5c-blocking-stale-final": (_recheckpoint, "Step 5 checkpoint"),
    "p1-step6-stale-final": (_recheckpoint, "Step 5 checkpoint"),
}


def test_every_refused_position_has_a_checked_remedy() -> None:
    assert set(REMEDIES) == set(REFUSED)


@pytest.mark.parametrize("position", sorted(REMEDIES))
def test_refusal_names_a_working_way_out(tmp_path: Path, position: str) -> None:
    """CPG-ST-005: 照訊息印出的 git 指令與步驟走，推送與 post-fix 都成功。"""
    remedy, hint = REMEDIES[position]
    root, env = _repo(tmp_path)
    REFUSED[position](root, env)
    head = _publish(root, env)
    pushed = _commit(root, env)
    refused = _guarded_push(root, env, head)
    assert refused.returncode == 5 and hint in refused.stderr, refused.stderr
    if position == "p1-step7":
        assert "整個 pass 2" in refused.stderr
    park, back = [
        line.split() for line in refused.stderr.splitlines() if line.startswith("  git switch")
    ]
    _git(root, env, *park[1:])
    remedy(root, env)
    _git(root, env, *back[1:])
    assert _git(root, env, "rev-parse", "HEAD") == pushed
    result = _guarded_push(root, env, head)
    assert result.returncode == 0, result.stderr
    _metadata(env, headRefOid=pushed)
    assert _ok(_run(root, env, "post-fix"))["next"] == "Step 7"


def test_pass2_step7_with_changed_evidence_does_not_suggest_human_review_yet(
    tmp_path: Path,
) -> None:
    """CPG-ST-008: final.md 改過時 human-review 會拒絕，訊息要先叫人還原；還原後可走通。"""
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    final = root / ".pr-review/final.md"
    original = final.read_bytes()
    final.write_bytes(original + b"edited\n")
    assert _run(root, env, "human-review", "--reason", "x").returncode == 2
    pushed = _commit(root, env)
    refused = _guarded_push(root, env, head)
    assert refused.returncode == 5 and "原始 bytes" in refused.stderr, refused.stderr
    assert "human-review 會拒絕" in refused.stderr, refused.stderr
    final.write_bytes(original)
    _git(root, env, "switch", "-q", "--detach", head)
    _human_review_first(root, env)
    _git(root, env, "switch", "-q", "feature")
    assert _guarded_push(root, env, head).returncode == 0
    _metadata(env, headRefOid=pushed)
    assert _ok(_run(root, env, "post-fix"))["next"] == "Step 7"


def test_second_batch_before_post_fix_is_allowed(tmp_path: Path) -> None:
    """CPG-ST-006: Step 6 分批推送（含解衝突）後只做一次 post-fix，照舊放行。"""
    root, env = _repo(tmp_path)
    ALLOWED["p2-step6"](root, env)
    head = _publish(root, env)
    first = _commit(root, env)
    assert _guarded_push(root, env, head).returncode == 0
    _metadata(env, headRefOid=first)
    second = _commit(root, env)
    assert _guarded_push(root, env, first).returncode == 0
    _metadata(env, headRefOid=second)
    assert _ok(_run(root, env, "post-fix"))["head"] == second


def test_stale_final_at_fix_boundary_is_refused(tmp_path: Path) -> None:
    """CPG-ST-007: final.md 在 Step 6 被改過時 post-fix 會拒絕，推送前就要擋。"""
    root, env = _repo(tmp_path)
    ALLOWED["p1-step6"](root, env)
    head = _publish(root, env)
    final = root / ".pr-review/final.md"
    final.write_text(final.read_text() + "edited after checkpoint\n")
    _commit(root, env)
    result = _guarded_push(root, env, head)
    assert result.returncode == 5 and "Step 5" in result.stderr, result.stderr
    assert _remote_head(root, env) == head


@pytest.mark.parametrize(
    "content",
    [
        None,
        "pr: 7\nnext: Step 7\n",
        '{"schema_version": 1, "pr": 8, "next": "Step 7", "review_round": 2}',
        '{"schema_version": 2, "pr": 7, "next": "Step 7", "review_round": 2}',
        "[]",
    ],
    ids=["absent", "legacy-text", "other-pr", "other-schema", "not-object"],
)
def test_no_live_checkpoint_for_this_pr_does_not_block(tmp_path: Path, content: str | None) -> None:
    """CPG-EG-001: 沒有本 PR 的有效 checkpoint 時照舊推送。"""
    root, env = _repo(tmp_path)
    head = _publish(root, env)
    (root / ".pr-review").mkdir()
    (root / ".git/info/exclude").write_text(".pr-review/\n")
    (root / ".pr-review/voice-attempt.json").write_text("{}")
    if content is not None:
        (root / ".pr-review/state.md").write_text(content)
    _commit(root, env)
    result = _guarded_push(root, env, head)
    assert result.returncode == 0, result.stderr


def _linked(root: Path, env: Env, tree: Path) -> None:
    """主 checkout 讓出 feature，改由 linked worktree 持有。"""
    _git(root, env, "checkout", "-q", "--detach")
    _git(root, env, "worktree", "add", "-q", str(tree), "feature")


def test_subdirectory_still_finds_checkpoint(tmp_path: Path) -> None:
    """CPG-EG-002: 從子目錄推送仍找得到 checkpoint。"""
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    (root / "sub/dir").mkdir(parents=True)
    _commit(root, env)
    assert _guarded_push(root, env, head, cwd=root / "sub/dir").returncode == 5


def test_push_from_second_worktree_sees_the_checkpoint(tmp_path: Path) -> None:
    """CPG-EG-006: checkpoint 在別的 worktree 時也要擋，並指出在哪裡做。"""
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    pushed = _commit(root, env)
    tree = tmp_path / "second tree"
    _linked(root, env, tree)
    refused = _guarded_push(root, env, head, cwd=tree)
    assert refused.returncode == 5, refused.stdout + refused.stderr
    assert _remote_head(root, env) == head
    switch = [x for x in refused.stderr.splitlines() if x.startswith("  git -C")]
    assert len(switch) == 1, refused.stderr
    subprocess.run(["bash", "-c", switch[0]], env=env, check=True, timeout=30)  # nosec B603 B607
    _human_review_first(root, env)
    assert _guarded_push(root, env, head, cwd=tree).returncode == 0
    _metadata(env, headRefOid=pushed)
    _git(root, env, "switch", "-q", "--detach", pushed)
    assert _ok(_run(root, env, "post-fix"))["next"] == "Step 7"


def test_allowed_push_from_second_worktree_says_where_to_post_fix(tmp_path: Path) -> None:
    """CPG-EG-007: 步驟收得下時放行，但提醒到 checkpoint 所在的 worktree 跑 post-fix。"""
    root, env = _repo(tmp_path)
    ALLOWED["p2-step6"](root, env)
    head = _publish(root, env)
    _commit(root, env)
    tree = tmp_path / "second"
    _linked(root, env, tree)
    result = _guarded_push(root, env, head, cwd=tree)
    assert result.returncode == 0, result.stderr
    assert "[WARN]" in result.stderr and str(root.resolve()) in result.stderr


@pytest.mark.parametrize("change", ["older-head", "other-pr"])
def test_unrelated_checkpoint_in_another_worktree_does_not_block(
    tmp_path: Path, change: str
) -> None:
    """CPG-EG-008: 別的 worktree 裡過期或別的 PR 的 checkpoint 不擋本次推送。"""
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    if change == "older-head":
        head = _commit(root, env)
        _publish(root, env)
        _metadata(env, headRefOid=head)
    else:
        path = root / ".pr-review/state.md"
        path.write_text(json.dumps({**_state(root), "pr": 8}))
    _commit(root, env)
    tree = tmp_path / "second"
    _linked(root, env, tree)
    result = _guarded_push(root, env, head, cwd=tree)
    assert result.returncode == 0, result.stderr


def test_abandoned_checkpoint_elsewhere_does_not_override_current(tmp_path: Path) -> None:
    """CPG-EG-012: 目前 worktree 有本 head 的 checkpoint 時由它單獨決定。"""
    root, env = _repo(tmp_path)
    old = tmp_path / "abandoned"
    _git(root, env, "worktree", "add", "-q", "--detach", str(old), "HEAD")
    _mid_review(old, env)
    ALLOWED["p1-step6"](root, env)
    head = _publish(root, env)
    assert json.loads((old / ".pr-review/state.md").read_text())["head"] == head
    _commit(root, env)
    result = _guarded_push(root, env, head)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("locale", ["zh_TW.Big5", "ja_JP.SJIS", "C"])
@pytest.mark.parametrize("position", ["allowed-elsewhere", "refused-elsewhere"])
def test_non_ascii_worktree_path_under_non_utf8_locale(
    tmp_path: Path, position: str, locale: str
) -> None:
    """CPG-EG-013: worktree 路徑含中文、locale 非 UTF-8 時照常判斷。"""
    root, env = _repo(tmp_path)
    builder = ALLOWED["p2-step6"] if position == "allowed-elsewhere" else REFUSED["p2-step7"]
    builder(root, env)
    head = _publish(root, env)
    _commit(root, env)
    tree = tmp_path / "工作 樹"
    _linked(root, env, tree)
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(GATE), "7", head],
        cwd=tree,
        env={**env, "LANG": locale, "LC_ALL": locale},
        capture_output=True,
        check=False,
        timeout=60,
    )
    expected = 0 if position == "allowed-elsewhere" else 5
    assert result.returncode == expected, result.stderr.decode("utf-8", "replace")
    assert b"Traceback" not in result.stderr and b"UnicodeDecodeError" not in result.stderr


def test_unreadable_checkpoint_elsewhere_only_warns(tmp_path: Path) -> None:
    """CPG-EG-014: 別的 worktree 讀不到的 state.md 無法判斷屬於哪個 PR，只警告。"""
    root, env = _repo(tmp_path)
    head = _publish(root, env)
    other = tmp_path / "other-pr"
    _git(root, env, "worktree", "add", "-q", "--detach", str(other), "HEAD")
    (other / ".pr-review").mkdir()
    path = other / ".pr-review/state.md"
    path.write_text("{}")
    path.chmod(0)
    _commit(root, env)
    try:
        result = _guarded_push(root, env, head)
    finally:
        path.chmod(0o644)
    assert result.returncode == 0, result.stderr
    assert "[WARN]" in result.stderr and "other-pr" in result.stderr


@pytest.mark.parametrize("planted", [False, True])
@pytest.mark.parametrize("has_checkpoint", [False, True])
def test_zsh_invocation_never_runs_files_from_cwd(
    tmp_path: Path, planted: bool, has_checkpoint: bool
) -> None:
    """CPG-EG-009: zsh 呼叫時不得執行 checkout 內的同名檔；沒有 checkpoint 時行為不變。"""
    if shutil.which("zsh") is None:
        pytest.skip("zsh 不存在")
    root, env = _repo(tmp_path)
    if has_checkpoint:
        REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    _commit(root, env)
    if planted:
        (root / "checkpoint_push_gate.py").write_text("open('planted-ran', 'w')\n")
    result = subprocess.run(  # nosec B603 B607
        ["zsh", str(GATE), "7", head],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert not (root / "planted-ran").exists()
    if has_checkpoint:
        assert result.returncode == 1 and "bash" in result.stderr, result.stderr
    else:
        assert result.returncode == 0, result.stderr


def test_script_from_stdin_never_runs_files_from_cwd(tmp_path: Path) -> None:
    """CPG-EG-010: bash 從 stdin 讀腳本時沒有 BASH_SOURCE，同樣 fail closed。"""
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    _commit(root, env)
    (root / "checkpoint_push_gate.py").write_text("open('planted-ran', 'w')\n")
    result = subprocess.run(  # nosec B603 B607
        ["bash", "-s", "7", head],
        input=GATE.read_text(),
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert not (root / "planted-ran").exists()


@pytest.mark.parametrize("damage", ["voice-type", "unreadable"])
def test_unjudgeable_checkpoint_fails_closed_without_traceback(tmp_path: Path, damage: str) -> None:
    """CPG-EG-011: 壞掉或讀不到的 checkpoint 給具名訊息，仍不放行。"""
    root, env = _repo(tmp_path)
    ALLOWED["p1-step6"](root, env)
    head = _publish(root, env)
    _commit(root, env)
    path = root / ".pr-review/state.md"
    if damage == "voice-type":
        path.write_text(json.dumps({**_state(root), "voice_decisions": []}))
    else:
        path.chmod(0)
    try:
        result = _guarded_push(root, env, head)
    finally:
        path.chmod(0o644)
    assert result.returncode != 0 and _remote_head(root, env) == head
    assert "Traceback" not in result.stderr and "state.md" in result.stderr, result.stderr


@pytest.mark.parametrize("locale", ["C", "zh_TW.UTF-8"])
@pytest.mark.parametrize("bash", sorted({"/bin/bash", shutil.which("bash") or "/bin/bash"}))
def test_refusal_is_locale_and_bash_independent(tmp_path: Path, bash: str, locale: str) -> None:
    """CPG-EG-003: /bin/bash 3.2、LC_ALL=C 下行為與訊息一致。"""
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    _commit(root, env)
    env["LC_ALL"] = locale
    result = _guarded_push(root, env, head, bash=bash)
    assert result.returncode == 5, result.stderr
    assert "human-review" in result.stderr


@pytest.mark.parametrize(
    "branch", ["x;touch$IFS.pwned", "x$(touch$IFS.pwned)", "x'&touch$IFS.pwned"]
)
@pytest.mark.parametrize("shell", ["/bin/bash", "zsh"])
def test_printed_git_commands_do_not_execute_branch_name(
    tmp_path: Path, shell: str, branch: str
) -> None:
    """CPG-EG-005: 分支名含 shell 字元時，照貼印出的 git switch 不得多執行任何東西。"""
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} 不存在")
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    _git(root, env, "branch", "-m", branch)
    _metadata(env, headRefName=branch)
    head = _publish(root, env)
    _commit(root, env)
    refused = _guarded_push(root, env, head)
    assert refused.returncode == 5, refused.stderr
    commands = [x for x in refused.stderr.splitlines() if x.startswith("  git switch")]
    assert len(commands) == 2
    for command in commands:
        run = subprocess.run(  # nosec B603
            [shell, "-c", command], cwd=root, env=env, capture_output=True, text=True, timeout=30
        )
        assert run.returncode == 0, run.stderr
    assert not (root / ".pwned").exists()
    assert _git(root, env, "symbolic-ref", "--short", "HEAD") == branch


def test_human_override_allows_push(tmp_path: Path) -> None:
    """CPG-EG-004: 人類決定放棄 checkpoint 時可停用，且留下警告。"""
    root, env = _repo(tmp_path)
    REFUSED["p2-step7"](root, env)
    head = _publish(root, env)
    pushed = _commit(root, env)
    env["PR_CHECKPOINT_PUSH_GATE"] = "0"
    result = _guarded_push(root, env, head)
    assert result.returncode == 0, result.stderr
    assert "[WARN]" in result.stderr and _remote_head(root, env) == pushed
    assert _state(root)["next"] == "Step 7"

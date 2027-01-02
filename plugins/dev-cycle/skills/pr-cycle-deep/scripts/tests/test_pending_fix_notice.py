"""還有必修項目時，審查留言必須先寫「修正尚未推送，先不要合併」。

真實 CLI 與 Git；只替換外部 gh 邊界。假 gh 會把貼出的留言存起來，再由 pr view 讀回。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import merge_gate
import pytest
from test_review_checkpoint import (
    URL,
    _aggregate,
    _case,
    _late,
    _metadata,
    _move,
    _ok,
    _review_boundary,
    _run,
    _state,
    _unchanged_failure,
    _voices,
)

NOTICE = "# 修正尚未推送，先不要合併"
SKILL_MD = Path(__file__).resolve().parents[2] / "SKILL.md"
FAKE_GH = """#!{python}
import json, os, pathlib, sys
args = sys.argv[1:]
store = pathlib.Path(os.environ["PR_COMMENTS"])
if args[:2] == ["pr", "view"]:
    data = json.loads(pathlib.Path(os.environ["PR_RESPONSE"]).read_text())
    if args[args.index("--json") + 1] == "comments":
        data = {{"comments": json.loads(store.read_text())}}
    print(json.dumps(data))
elif args[:2] == ["pr", "comment"]:
    if os.environ.get("PR_COMMENT_FAILS"):
        sys.exit("HTTP 403: Resource not accessible")
    body = pathlib.Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")
    rows = json.loads(store.read_text())
    rows.append({{"body": body, "viewerDidAuthor": True}})
    store.write_text(json.dumps(rows))
    print(args[2] + "#issuecomment-1")
else:
    sys.exit(99)
"""


@pytest.fixture
def case(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root, env = _case(tmp_path)
    (tmp_path / "gh").write_text(FAKE_GH.format(python=sys.executable), encoding="utf-8")
    store = tmp_path / "comments.json"
    store.write_text("[]")
    env["PR_COMMENTS"] = str(store)
    return root, env


def _comments(env: dict[str, str]) -> list[dict]:
    return json.loads(Path(env["PR_COMMENTS"]).read_text())


def _publish(env: dict[str, str], *bodies: str, mine: bool = True) -> None:
    """模擬不經 post-summary、直接貼到 PR 的留言。"""
    rows = _comments(env) + [{"body": body, "viewerDidAuthor": mine} for body in bodies]
    Path(env["PR_COMMENTS"]).write_text(json.dumps(rows))


def _final(root: Path) -> str:
    return (root / ".pr-review/final.md").read_text(encoding="utf-8")


def _at_5b(root: Path, env: dict[str, str], *, blocking: bool) -> None:
    _late(root, env, blocking=blocking)
    _ok(_run(root, env, "advance", "--next", "Step 5b"))


def test_blocking_summary_opens_with_notice(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-ST-001: 有必修項目 → 第一個可見行是警告，原報告一字不少，merge gate 仍認得。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    state, final = (root / ".pr-review/state.md").read_bytes(), _final(root)

    result = _run(root, env, "post-summary")

    assert result.returncode == 0, result.stderr
    assert "#issuecomment-1" in result.stdout
    [comment] = _comments(env)
    marker, visible, *_ = comment["body"].split("\n")
    assert marker.startswith("<!-- checkpoint-final:") and visible == NOTICE
    assert _state(root)["head"][:7] in comment["body"]
    assert comment["body"].endswith(final.partition("\n")[2])
    assert merge_gate.checkpoint(comment["body"], URL) == _state(root)["head"]
    # 貼文不改 checkpoint 也不改 final.md，否則 fingerprint 會失效、退回 Step 5。
    assert (root / ".pr-review/state.md").read_bytes() == state and _final(root) == final
    advanced = _run(root, env, "advance", "--next", "Step 5c")
    assert _ok(advanced)["next"] == "Step 5c" and "[WARN]" not in advanced.stderr


def test_clean_summary_has_no_notice(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-ST-002: 沒有必修項目 → 原樣貼出；多餘的警告會讓人不再理會它。"""
    root, env = case
    _at_5b(root, env, blocking=False)
    assert _run(root, env, "post-summary").returncode == 0
    assert [row["body"] for row in _comments(env)] == [_final(root)]
    assert _ok(_run(root, env, "advance", "--next", "Step 5c"))["next"] == "Step 5c"


def test_fix_ruling_after_final_still_warns(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-ST-003: 彙整時 blocking=false，人類之後才裁決 fix → 仍要警告。"""
    root, env = case
    dispute = {"id": "C1", "finding": "disputed bug", "ruling": None}
    _late(root, env, blocking=False, disputed=[dispute])
    _ok(_run(root, env, "ruling", "--finding", "C1", "--ruling", "fix", "--reason", "真的會壞"))
    _ok(_run(root, env, "advance", "--next", "Step 5b"))
    assert _run(root, env, "post-summary").returncode == 0
    assert _comments(env)[0]["body"].split("\n")[1] == NOTICE


@pytest.mark.parametrize(
    "case_name", ["raw-final", "notice-at-end", "notice-after-title", "negated-notice"]
)
def test_summary_without_leading_notice_is_refused(
    case: tuple[Path, dict[str, str]], case_name: str
) -> None:
    """PFN-EG-001: 直接 gh pr comment 貼出、警告不在最前面 → 不能往下走；補貼後可以。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    marker, _, body = _final(root).partition("\n")
    _publish(
        env,
        {
            "raw-final": f"{marker}\n{body}",
            "notice-at-end": f"{marker}\n{body}\n{NOTICE}\n",
            "notice-after-title": f"{marker}\n# Final Aggregated Review\n{NOTICE}\n{body}",
            "negated-notice": f"{marker}\n不需要寫「{NOTICE}」\n{body}",
        }[case_name],
    )
    refused = _unchanged_failure(root, env, "advance", "--next", "Step 5c")
    assert "post-summary" in refused.stderr
    assert _run(root, env, "post-summary").returncode == 0
    assert _ok(_run(root, env, "advance", "--next", "Step 5c"))["next"] == "Step 5c"


def test_later_raw_repost_is_refused(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-EG-002: 先貼了有警告的，後面又貼一則沒有的 → 看最新一則。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    assert _run(root, env, "post-summary").returncode == 0
    _publish(env, _final(root))
    _unchanged_failure(root, env, "advance", "--next", "Step 5c")


def test_unrelated_comments_do_not_count(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-EG-003: 別人貼的、別的 PR／版本的、沒有標記的留言都不算本輪審查留言。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    _publish(env, _final(root), mine=False)
    _publish(env, _final(root).replace(_state(root)["head"], "b" * 40), "LGTM", "")
    result = _run(root, env, "advance", "--next", "Step 5c")
    assert _ok(result)["next"] == "Step 5c"
    assert "[WARN]" in result.stderr and "沒有本輪審查留言" in result.stderr


def test_post_failure_is_distinct_and_does_not_block(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-EG-004: 貼文失敗 → exit 4，留下含警告的檔案可手動貼；流程仍有出口。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    failed = _run(root, {**env, "PR_COMMENT_FAILS": "1"}, "post-summary")
    assert failed.returncode == 4 and not _comments(env)
    assert "HTTP 403" in failed.stderr and ".pr-review/summary-comment.md" in failed.stderr
    draft = (root / ".pr-review/summary-comment.md").read_text(encoding="utf-8")
    assert draft.split("\n")[1] == NOTICE
    assert _ok(_run(root, env, "advance", "--next", "Step 5c"))["next"] == "Step 5c"


@pytest.mark.parametrize("case_name", ["step3", "step5a", "step5c", "final-changed"])
def test_post_summary_only_at_validated_step5b(
    case: tuple[Path, dict[str, str]], case_name: str
) -> None:
    """PFN-EG-005: 還沒彙整、沒經過 Step 5a、已過 Step 5b、或 final 在 gate 之後改過 → 不貼。"""
    root, env = case
    if case_name == "step3":
        _review_boundary(root, env)
    elif case_name == "step5a":
        _late(root, env, blocking=True)
    else:
        _at_5b(root, env, blocking=True)
    if case_name == "step5c":
        assert _run(root, env, "post-summary").returncode == 0
        _ok(_run(root, env, "advance", "--next", "Step 5c"))
    if case_name == "final-changed":
        (root / ".pr-review/final.md").write_text(_final(root) + "changed\n", encoding="utf-8")
    before = _comments(env)
    _unchanged_failure(root, env, "post-summary")
    assert _comments(env) == before


def test_round2_clean_result_has_no_notice(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-ST-004: 第 1 輪有警告，修好並重審後貼出的最新一則沒有警告。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    assert _run(root, env, "post-summary").returncode == 0
    _ok(_run(root, env, "configure-ci", "--ci-command", "make ci"))
    for step in ("Step 5c", "Step 6"):
        _ok(_run(root, env, "advance", "--next", step))
    _move(root, env)
    _ok(_run(root, env, "post-fix"))
    _ok(_run(root, env, "new-pass"))
    _ok(_run(root, env, "advance", "--next", "Step 3"))
    _voices(root, env)
    _ok(_run(root, env, "advance", "--next", "Step 5"))
    _aggregate(root, env, blocking=False)
    _ok(_run(root, env, "advance", "--next", "Step 5b"))
    assert _run(root, env, "post-summary").returncode == 0
    first, second = (row["body"] for row in _comments(env))
    assert NOTICE in first and NOTICE not in second


def test_merged_pr_gets_no_summary(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-EG-006: PR 已合併 → 不貼「先不要合併」。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    _metadata(env, state="MERGED")
    _unchanged_failure(root, env, "post-summary")
    assert not _comments(env)


def test_skill_step5b_posts_through_helper() -> None:
    """PFN-VL-001: runbook 的 Step 5b 只教 post-summary，不再教會漏掉警告的 gh pr comment。"""
    text = SKILL_MD.read_text(encoding="utf-8")
    start, end = text.index("\n### Step 5b —"), text.index("\n### Step 5c —")
    section = text[start:end]
    assert "review_checkpoint.py post-summary --pr {{pr_number}}" in section
    assert NOTICE.removeprefix("# ") in section
    assert "\ngh pr comment" not in section and "`gh pr comment" not in text[:start] + text[end:]


def test_planted_symlink_is_replaced_not_followed(case: tuple[Path, dict[str, str]]) -> None:
    """PFN-EG-007: PR 分支預先放了 summary-comment.md symlink → 換掉它，不寫到它指向的檔案。"""
    root, env = case
    _at_5b(root, env, blocking=True)
    victim = root.parent / "victim.txt"
    victim.write_text("original")
    draft = root / ".pr-review/summary-comment.md"
    draft.symlink_to(victim)
    assert _run(root, env, "post-summary").returncode == 0
    assert victim.read_text() == "original"
    assert not draft.is_symlink() and _comments(env)[0]["body"] == draft.read_text(encoding="utf-8")

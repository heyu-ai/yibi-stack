"""文件與程式的一致性：每條斷言都要求文件寫出正確敘述，事實一律取自程式或 repo 現況。"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

from fakes import BRANCH, PR_NUMBER, REPO, FakeWorld, make_config
from harness import new_store
from pr_autopilot import cli
from pr_autopilot.config import Config
from pr_autopilot.phases import TRANSITIONS, Phase
from pr_autopilot.runner import Runner
from pr_autopilot.state import State, Status

SKILL_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = SKILL_DIR.parents[3]


def _read(rel: str) -> str:
    return (SKILL_DIR / rel).read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    match = re.search(rf"^{re.escape(heading)}\n(.*?)(?=^#{{2,3}} |\Z)", text, re.M | re.S)
    assert match, f"解析前提不成立：找不到標題 {heading}"
    return match.group(1)


def _row(text: str, first_cell: str) -> str:
    rows = [line for line in text.splitlines() if line.startswith(f"| {first_cell} |")]
    assert len(rows) == 1, f"解析前提不成立：{first_cell} 的列數是 {len(rows)}"
    return rows[0]


# ------------------------------------------------------------ I10 無人值守


def test_unattended_section_says_run_writes_and_names_the_read_only_commands() -> None:
    parser = cli.build_parser()
    commands = next(a for a in parser._actions if a.dest == "command").choices
    assert commands is not None
    run_flags = {flag for action in commands["run"]._actions for flag in action.option_strings}
    assert run_flags and not any("read" in f or "dry" in f for f in run_flags)

    section = _section(_read("SKILL.md"), "### 無人值守時")

    assert "`run` 沒有唯讀模式" in section
    for name in ("status", "dry-run"):
        assert name in commands and f"`{name}`" in section
    assert "不得自行產生任何核准" in section


# ------------------------------------------------------------ I11 狀態機與 FAQ


def test_the_status_list_names_every_status() -> None:
    text = _read("references/state-machine.md")
    start = text.index("`status`（與 phase 正交）")
    listed = text[start : text.index("phase 回答", start)]
    for status in Status:
        assert f"`{status.value}`" in listed


def test_ci_registered_is_documented_as_it_behaves(tmp_path: Path) -> None:
    world, store = FakeWorld(tmp_path, commits=1), new_store(tmp_path)
    head = world.local_head
    world._new_pr(BRANCH, head)
    world.ci_by_head[head] = [[("lint", "fail")]]
    with store.lock():
        store.save(
            State.new(
                repo=REPO,
                branch=BRANCH,
                base="main",
                pr=PR_NUMBER,
                head_sha=head,
                phase=Phase.CI_REGISTERED,
            )
        )
    Runner(store, world.ports(), make_config()).run()
    state = store.load()
    assert state is not None
    first = next(h["detail"] for h in state.history if h["event"] == "transition")
    assert first == "CI_REGISTERED->CI_GREEN", "即使 check 已失敗，也是先到 CI_GREEN"

    text = _read("references/state-machine.md")

    assert re.search(r"^CI_REGISTERED\s+-> CI_GREEN\s*$", text, re.M)
    row = _row(text, "`CI_REGISTERED`")
    assert "至少註冊 1 個 check" in row and "穩定與否在 `CI_GREEN` 判定" in row
    assert Phase.FIXES_PUSHED in TRANSITIONS[Phase.CI_REGISTERED]
    assert "`CI_REGISTERED -> FIXES_PUSHED`" in text and "runner 不走這條" in text
    assert "PREFLIGHT 查到 PR 已 merge -> MERGED（merged_mid_review=false）" in text


def test_ci_fix_limit_recovery_runs_once_before_accept_head() -> None:
    row = _row(_read("SKILL.md"), "`blocked: ci_fix_limit`")
    assert re.search(r"`run`.*`stale_head`.*`accept-head`.*`run`", row)


def test_documented_phase_rows_describe_what_the_code_records() -> None:
    text = _read("references/state-machine.md")
    assert "`commits_ahead`" in _row(text, "`PREFLIGHT`")
    assert "required_approvals" not in text
    assert "`human_review`" in _row(text, "`CONVERGED`") and "human summary" not in text
    assert (
        "`carryover`" in _row(text, "`FOLLOWUPS_FILED`") and "deferred-issue.md` 為空" not in text
    )


def test_no_gate_or_setting_is_claimed_that_the_package_does_not_have() -> None:
    sources = "".join(
        p.read_text(encoding="utf-8") for p in (SKILL_DIR / "scripts/pr_autopilot").glob("*.py")
    )
    assert sources and "review_checkpoint" not in sources
    assert not any("usage" in f.name for f in dataclasses.fields(Config))

    text = _read("references/state-machine.md")

    assert "不呼叫它的任何指令" in text
    assert "寫死在 `retry.py`" in text and "可設定" not in text
    assert "目前沒有任何呼叫端接線" in _read("scripts/pr_autopilot/adapters.py")


def test_portability_says_where_clean_wt_really_comes_from() -> None:
    assert (REPO_ROOT / "commands/scripts/clean_wt.sh").is_file()
    assert not (REPO_ROOT / "plugins/dev-cycle/commands/scripts/clean_wt.sh").exists()

    row = _row(_read("references/portability.md"), "`clean-wt`（`commands/scripts/clean_wt.sh`）")

    assert "不隨 plugin 出貨" in row and "make install" in row

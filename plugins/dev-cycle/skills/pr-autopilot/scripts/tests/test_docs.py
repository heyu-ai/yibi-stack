"""文件與程式的一致性：每條斷言都要求文件寫出正確敘述，事實一律取自程式或 repo 現況。"""

from __future__ import annotations

import re
from pathlib import Path

from pr_autopilot import cli

SKILL_DIR = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (SKILL_DIR / rel).read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    match = re.search(rf"^{re.escape(heading)}\n(.*?)(?=^#{{2,3}} |\Z)", text, re.M | re.S)
    assert match, f"解析前提不成立：找不到標題 {heading}"
    return match.group(1)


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

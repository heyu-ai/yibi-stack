"""dry-run 的 retro 是三態：有、沒有、查不到。「查不到」不可被報成「沒有」。

PR #678 的 retro 經兩種查法（有／無 --project）都回 `[]`，所以「merge 後沒有寫 retro」是實測；
但 mycelium 不在 PATH 或查詢失敗時，同一個 `retro_id=None` 不能被當成同樣的結論。
"""

from __future__ import annotations

import json
from pathlib import Path

from pr_autopilot import dry_run
from pr_autopilot.ports import ShellResult
from test_dry_run_evidence import Canned, kinds, rec


class Missing:
    """mycelium 不在 PATH：任何指令都 FileNotFoundError。"""

    def run(self, argv: list[str], **_: object) -> ShellResult:
        raise FileNotFoundError(argv[0])


def test_unknown_retro_is_not_reported_as_missing(tmp_path: Path) -> None:
    report = simulate_with(rec(retro_id=None, retro_unknown=True), tmp_path)
    assert "retro" not in kinds(report)
    diff = next(d for d in report.differences if d.kind == "retro_unverified")
    assert diff.basis == "inferred"


def test_missing_retro_is_still_reported_when_the_lookup_succeeded(tmp_path: Path) -> None:
    report = simulate_with(rec(retro_id=None, retro_unknown=False), tmp_path)
    assert "retro" in kinds(report)
    assert "retro_unverified" not in kinds(report)


def test_notes_are_rendered_in_the_report(tmp_path: Path) -> None:
    report = simulate_with(rec(notes=("無法查詢 retro：找不到 mycelium",)), tmp_path)
    assert "找不到 mycelium" in report.render()


def simulate_with(recorded: dry_run.Recorded, tmp: Path) -> dry_run.Report:
    return dry_run.simulate(recorded, work_dir=tmp)


def pr_json() -> str:
    return json.dumps(
        {
            "number": 7,
            "state": "MERGED",
            "headRefName": "feat/x",
            "baseRefName": "main",
            "mergedAt": None,
            "mergedBy": None,
            "mergeCommit": None,
            "commits": [],
            "comments": [],
            "files": [],
        }
    )


class Dispatch(Canned):
    """沿用 Canned，但 mycelium 的行為可替換。"""

    def __init__(self, mycelium: ShellResult | None) -> None:
        super().__init__(
            {
                ("gh", "pr", "view"): ShellResult(0, pr_json(), ""),
                ("gh", "api", "repos/acme/widgets/branches/feat/x"): ShellResult(0, "{}", ""),
                ("git", "for-each-ref"): ShellResult(0, "", ""),
            }
        )
        self.mycelium = mycelium

    def run(self, argv: list[str], **kw: object) -> ShellResult:
        if argv[0] == "mycelium":
            if self.mycelium is None:
                raise FileNotFoundError("mycelium")
            return self.mycelium
        return super().run(argv, **kw)


def test_fetch_recorded_marks_retro_unknown_when_mycelium_is_missing() -> None:
    recorded = dry_run.fetch_recorded(Dispatch(None), pr=7, repo="acme/widgets")
    assert recorded.retro_id is None
    assert recorded.retro_unknown is True
    assert any("retro" in n for n in recorded.notes)


def test_fetch_recorded_marks_retro_unknown_when_the_query_fails() -> None:
    recorded = dry_run.fetch_recorded(
        Dispatch(ShellResult(1, "", "db locked")), pr=7, repo="acme/widgets"
    )
    assert recorded.retro_unknown is True


def test_fetch_recorded_empty_list_is_a_real_none() -> None:
    recorded = dry_run.fetch_recorded(Dispatch(ShellResult(0, "[]", "")), pr=7, repo="acme/widgets")
    assert recorded.retro_id is None
    assert recorded.retro_unknown is False


def test_fetch_recorded_found_retro() -> None:
    body = json.dumps([{"id": "r-1", "pr_number": 7}])
    recorded = dry_run.fetch_recorded(Dispatch(ShellResult(0, body, "")), pr=7, repo="acme/widgets")
    assert recorded.retro_id == "r-1" and recorded.retro_unknown is False

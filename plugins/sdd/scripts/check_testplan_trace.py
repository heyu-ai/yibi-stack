#!/usr/bin/env python3
"""testplan 與測試之間的雙向追溯檢查（testplan-trace capability）。

背景：過去判斷「TC 有沒有被測到」是拿 TC-ID 字串去 grep 測試碼，通用 ID（例如 SMK-001）會在
fixture 裡誤命中，TC 改名後也沒有任何東西報錯。這支 checker 以 Python docstring 或 Vitest
callback 直接註解內的明確宣告為準，並以各語言 AST 確認測試邊界：

    def test_login():
        \"\"\"
        spec: login#require-password
        tc: LOGIN-VL-001
        \"\"\"

用法：
  python3 check_testplan_trace.py [--repo-root <path>] [--openspec-dir openspec]
                                  [--change <name>] [--tests-dir <path> ...]
                                  [--strict] [--report]

本次改到的 change（`--change` 指定者；未指定時由 git 推得）若讀不到任何 TC，或有 TC 表／TC 列
沒被讀進來，一律 FAIL：沒檢查到的東西不得回報成功。沒改到的 change 只報 WARN。
  「改到」指 testplan.md、specs/、或綁定其 TC（僅限只有一份 active testplan 定義的 ID）的測試檔
  有改動；只搬移目錄、只改 tasks.md 不算。
  本分支新增或改過的 archive/ testplan 也檢查有沒有讀完整。
  設了 CI 卻判定不出改了什麼時，一律當成改到。
  base ref 依序為 TESTPLAN_TRACE_BASE、origin/$GITHUB_BASE_REF、origin/HEAD、origin/main、
  origin/master。TESTPLAN_TRACE_ALLOW_UNCHECKED=1 把這類 FAIL 降回 WARN。

退出碼：0 = 無 FAIL（可能有 WARN）；1 = 至少一筆 FAIL；2 = 設定或 Vitest 解析工具錯誤。
Python-only 不需 Node；Vitest 需要 Node.js 與目標專案或 SDD 套件內的 TypeScript compiler。
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess  # nosec B404
from dataclasses import dataclass, field
from pathlib import Path

# TC-ID：大寫英數字段以連字號串接，至少兩段（LOGIN-VL-001、SMK-001、REG-EG-001a）
_TC_ID_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Za-z0-9]+)+\b")
_TC_LINE_RE = re.compile(r"^\s*tc:\s*(?P<ids>.+?)\s*$")
_SPEC_LINE_RE = re.compile(
    r"(?<![A-Za-z])spec:\s+[A-Za-z0-9][A-Za-z0-9-]*(?:/[A-Za-z0-9][A-Za-z0-9-]*)*"
    r"#(?P<slug>[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)"
)
_ENFORCED_RE = re.compile(r"^(?:>\s*)?trace:\s*enforced\s*$", re.MULTILINE)
_MANUAL_HEADING_RE = re.compile(r"^##\s+Manual Verification\s*$")
_MANUAL_ITEM_RE = re.compile(r"^\s*-\s+\[(?P<mark>[ xX])\]\s+(?P<id>MV-\d+)\b(?P<text>.*)$")
_HEADING_RE = re.compile(r"^#{1,2}\s")
_CHECKBOX_RE = re.compile(r"^\s*-\s+\[(?P<mark>[ xX])\]", re.MULTILINE)
_SLUG_CELL_RE = re.compile(r"scenario\s*slug", re.IGNORECASE)
_AC_REFERENCE_RE = re.compile(r"(?:AC|OQ)-[0-9]+(?:-[0-9]+)*")
_TC_CELL_RE = re.compile(r"^TC-ID", re.IGNORECASE)
# 用來認出「像是在定義 TC、但沒被讀進來」的表。退場清單、重複 TC、traceability 摘要也有 ID 欄，
# 它們沒有定義欄位；AC-ID、US-ID 這類表定義的不是 TC。
# 任何 `XX-ID`（IT-ID、UT-ID、REG-ID…）都可能是測試表；只排除確定不是 TC 的前綴
_TC_KIND_ID_RE = re.compile(
    r"^(?:TC[-_ ]?ID|TEST[-_ ]?CASE[-_ ]?ID"
    r"|(?!(?:AC|US|OQ|MV|REQ|FR|NFR|ADR|DQ|UC|RISK)[-_ ])[A-Z][A-Z0-9]+[-_ ]ID)$",
    re.IGNORECASE,
)
_BARE_ID_RE = re.compile(r"^(?:ID|編號|案例編號)$", re.IGNORECASE)
# 要認整個詞：「Authentication」不是 then，「預期影響」不是預期結果
_STRONG_CELL_RE = re.compile(
    r"\bsteps?\b|\bexpected\b(?!\s+impact)|\bgiven\b|\bthen\b|步驟"
    r"|(?:預期|期望)(?=結果|行為|輸出|值|$|[\s（(/])",
    re.IGNORECASE,
)
_DEFINITION_CELL_RE = re.compile(
    r"^(?:kind|seam|when)$|precondition|purpose|technique|test data|description"
    r"|前置|技術|目的|描述",
    re.IGNORECASE,
)
_NOT_TC_PREFIXES = ("MV-", "AC-", "US-", "OQ-")
_STRUCK_RE = re.compile(r"~~.*?~~")
_QUOTE_RE = re.compile(r"^\s*(?:>\s?)+")
_FENCE_RE = re.compile(r"^\s*(?P<marker>`{3,}|~{3,})")
_PIPELESS_SEPARATOR_RE = re.compile(r"^\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_ALLOW_UNCHECKED_ENV = "TESTPLAN_TRACE_ALLOW_UNCHECKED"
_BASE_ENV = "TESTPLAN_TRACE_BASE"

KIND_AUTO = "auto"
KIND_MANUAL = "manual"
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".tox", ".mypy_cache"}
_JS_EXTENSIONS = frozenset({".js", ".jsx", ".ts", ".tsx"})
_JS_TEST_SUFFIXES = tuple(
    f".{kind}{extension}" for kind in ("test", "spec") for extension in sorted(_JS_EXTENSIONS)
)


@dataclass(frozen=True)
class Binding:
    """一個測試函式宣告的綁定。"""

    nodeid: str
    tc_ids: tuple[str, ...]
    spec_slugs: tuple[str, ...]


@dataclass(frozen=True)
class ManualItem:
    """Manual Verification checklist 的一項。"""

    item_id: str
    checked: bool
    text: str


@dataclass(frozen=True)
class UnreadRow:
    """一列沒被讀進來的 TC。"""

    header: str  # 空字串代表這一列不屬於任何表（例如表中間多了空行）
    cell: str
    ids: tuple[str, ...]
    strong: bool  # 表頭有步驟／預期欄，確定是定義而不是引用


@dataclass
class Testplan:
    """單一 testplan.md 的解析結果。"""

    __test__ = False  # 名稱以 Test 開頭，避免 pytest 誤收集

    enforced: bool = False
    has_kind: bool = False
    parse_ok: bool = False
    tcs: dict[str, str] = field(default_factory=dict)
    seams: dict[str, str] = field(default_factory=dict)
    tc_slugs: dict[str, set[str]] = field(default_factory=dict)
    manual: list[ManualItem] = field(default_factory=list)
    # 看起來定義了 TC、卻沒進 tcs 的列
    unread: list[UnreadRow] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 測試檔解析
# ---------------------------------------------------------------------------


def _docstring_binding(docstring: str | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """從 docstring 取出 (tc_ids, spec_slugs)；只認每行開頭的 tc: 宣告。"""
    if not docstring:
        return (), ()
    tc_ids: list[str] = []
    for line in docstring.splitlines():
        m = _TC_LINE_RE.match(line)
        if m:
            tc_ids.extend(_TC_ID_RE.findall(m.group("ids")))
    slugs = tuple(m.group("slug") for m in _SPEC_LINE_RE.finditer(docstring))
    return tuple(tc_ids), slugs


def _parse_vitest_bindings(paths: list[Path], root: Path) -> list[Binding]:
    """用單一 Node 行程批次解析 Vitest AST；工具失敗不是零綁定。"""
    if not paths:
        return []
    node = shutil.which("node")
    if node is None:
        raise ConfigError("Vitest 追溯需要 Node.js >=18；請安裝 Node.js 後重跑")
    helper = Path(__file__).with_name("vitest_trace.cjs")
    try:
        proc = subprocess.run(  # nosec B603
            [node, str(helper)],
            input=json.dumps(
                {"files": [str(path.resolve()) for path in paths], "repo_root": str(root.resolve())}
            ),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ConfigError(f"Vitest AST 解析工具無法執行：{exc}") from exc
    if proc.returncode:
        detail = proc.stderr.strip() or f"exit {proc.returncode}"
        raise ConfigError(f"Vitest AST 解析失敗：{detail}")
    try:
        rows = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ConfigError("Vitest AST 解析工具未回傳有效 JSON") from exc
    if not isinstance(rows, list):
        raise ConfigError("Vitest AST 解析工具回傳格式錯誤：需要綁定清單")
    bindings: list[Binding] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("nodeid"), str)
            or not row["nodeid"]
            or not isinstance(row.get("tc_ids"), list)
            or not all(isinstance(value, str) for value in row["tc_ids"])
            or not isinstance(row.get("spec_slugs"), list)
            or not all(isinstance(value, str) for value in row["spec_slugs"])
        ):
            raise ConfigError("Vitest AST 解析工具回傳無效的測試綁定")
        bindings.append(Binding(row["nodeid"], tuple(row["tc_ids"]), tuple(row["spec_slugs"])))
    return bindings


def parse_bindings(path: Path, root: Path) -> list[Binding]:
    """解析 Python 測試 docstring 或 Vitest callback 的直接註解。

    兩種語言都依語法樹識別測試，不以字串／fixture 內的 TC-ID 冒充綁定。
    Python 語法錯誤 raise SyntaxError；Vitest 語法或工具失敗 raise ConfigError。
    """
    if path.suffix in _JS_EXTENSIONS:
        return _parse_vitest_bindings([path], root)
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = path.as_posix()

    bindings: list[Binding] = []

    def visit(nodes: list[ast.stmt], prefix: str) -> None:
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}::{node.name}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not node.name.startswith("test"):
                    continue
                tc_ids, slugs = _docstring_binding(ast.get_docstring(node))
                bindings.append(Binding(f"{prefix}::{node.name}", tc_ids, slugs))

    visit(tree.body, rel)
    return bindings


def discover_test_files(roots: list[Path]) -> list[Path]:
    """發現 Python 與 Vitest 測試，走訪時剪除依賴與巢狀 worktree。"""
    found: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            found.append(path)

    for root in roots:
        if root.is_file():
            add(root)
            continue
        if not root.is_dir():
            continue
        for directory, dirs, files in os.walk(root):
            base = Path(directory)
            relative_parts = base.relative_to(root).parts
            dirs[:] = sorted(
                name
                for name in dirs
                if name not in _SKIP_DIRS
                and not (
                    ".claude" in (*relative_parts, name) and "worktrees" in (*relative_parts, name)
                )
            )
            for name in sorted(files):
                python_test = name.endswith(".py") and (
                    name.startswith("test_") or name.endswith("_test.py")
                )
                if python_test or name.endswith(_JS_TEST_SUFFIXES):
                    add(base / name)
    return sorted(found)


# ---------------------------------------------------------------------------
# testplan 解析
# ---------------------------------------------------------------------------


def _split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [cell.strip().strip("`").strip() for cell in body.split("|")]


def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c)


def _split_scenario_cell(cell: str, *, mixed_ac: bool) -> list[tuple[str, str]] | None:
    """回傳各段原文與括號外文字；不平衡時不推定任何內容是合法參照。"""
    separators = ",，;；/" if mixed_ac else ",，;；"
    parts: list[tuple[str, str]] = []
    closing: list[str] = []
    start = outside_start = 0
    outside: list[str] | None = None
    for index, character in enumerate(cell):
        if character in "(（":
            if not closing:
                if outside is None:
                    outside = []
                outside.append(cell[outside_start:index])
            closing.append(")" if character == "(" else "）")
        elif character in ")）":
            if not closing or closing.pop() != character:
                return None
            if not closing:
                outside_start = index + 1
        elif not closing and character in separators:
            raw = cell[start:index]
            if outside is None:
                bare = raw
            else:
                outside.append(cell[outside_start:index])
                bare = " ".join(outside)
            parts.append((raw, bare))
            start = outside_start = index + 1
            outside = None
    if closing:
        return None
    raw = cell[start:]
    if outside is None:
        bare = raw
    else:
        outside.append(cell[outside_start:])
        bare = " ".join(outside)
    parts.append((raw, bare))
    return parts


def _iter_tables(lines: list[str]) -> list[tuple[list[str], list[list[str]]]]:
    """回傳所有 markdown 表格的 (header, rows)。"""
    tables: list[tuple[list[str], list[list[str]]]] = []
    i = 0
    while i < len(lines) - 1:
        line, nxt = lines[i], lines[i + 1]
        if line.lstrip().startswith("|") and nxt.lstrip().startswith("|"):
            header, sep = _split_row(line), _split_row(nxt)
            header = [cell.strip("*_ ").strip("`") for cell in header]
            if _is_separator(sep):
                rows: list[list[str]] = []
                j = i + 2
                while j < len(lines) and lines[j].lstrip().startswith("|"):
                    rows.append(_split_row(lines[j]))
                    j += 1
                tables.append((header, rows))
                i = j
                continue
        i += 1
    return tables


def _col(header: list[str], pattern: re.Pattern[str]) -> int | None:
    for idx, cell in enumerate(header):
        if pattern.search(cell):
            return idx
    return None


def _is_tc_table(header: list[str]) -> bool:
    if not header or not _TC_CELL_RE.match(header[0]) or header[0].upper() != "TC-ID":
        return False
    lowered = {c.lower() for c in header}
    return "test purpose" in lowered or "expected result" in lowered


def _closable_fences(lines: list[str]) -> set[int]:
    """回傳後面有閉合行的 fence 開頭行號（由後往前掃一次，不遞迴也不重掃）。"""
    longest: dict[str, int] = {}
    openers: set[int] = set()
    for index in range(len(lines) - 1, -1, -1):
        m = _FENCE_RE.match(lines[index])
        if not m:
            continue
        marker = m.group("marker")
        if longest.get(marker[0], 0) >= len(marker):
            openers.add(index)
        if lines[index].strip() == marker:
            longest[marker[0]] = max(longest.get(marker[0], 0), len(marker))
    return openers


def _scannable_lines(lines: list[str]) -> list[str]:
    """供漏讀掃描用的行：拿掉 fenced 範例與引言符號，沒有前導 `|` 的表補上 `|`。"""
    unquoted = [_QUOTE_RE.sub("", line) for line in lines]
    # 沒有閉合的 fence 當成一般文字：不能讓它把後面整份文件藏起來
    closable = _closable_fences(unquoted)
    kept: list[str] = []
    fence = ""
    for index, line in enumerate(unquoted):
        m = _FENCE_RE.match(line)
        if m and not fence and index in closable:
            fence = m.group("marker")
        elif (
            m
            and fence
            and m.group("marker").startswith(fence)
            and line.strip() == m.group("marker")
        ):
            fence = ""
        elif not fence:
            kept.append(line.strip())
            continue
        kept.append("")

    i = 1
    while i < len(kept):
        if _PIPELESS_SEPARATOR_RE.match(kept[i]) and "|" in kept[i - 1]:
            j = i - 1
            while j < len(kept) and "|" in kept[j]:
                if not kept[j].startswith("|"):
                    kept[j] = f"|{kept[j]}"
                j += 1
            i = j
        i += 1
    return kept


def _definition_column(header: list[str]) -> tuple[int, bool] | None:
    """回傳 (ID 欄位置, 是否確定為定義)；不是定義 TC 的表回傳 None。"""
    for index, cell in enumerate(header):
        tc_kind = _TC_KIND_ID_RE.match(cell) is not None
        if not tc_kind and not _BARE_ID_RE.match(cell):
            continue
        others = header[:index] + header[index + 1 :]
        strong = any(_STRONG_CELL_RE.search(c) for c in others)
        if strong or (index == 0 and _is_tc_table(header)):
            return index, strong
        if index == 0 and tc_kind and any(_DEFINITION_CELL_RE.search(c) for c in others):
            return index, False
        return None
    return None


def _candidate_ids(cell: str) -> tuple[str, ...]:
    """儲存格裡的 TC-ID；只有被刪除線劃掉的 ID 本身算退場。"""
    ids = _TC_ID_RE.findall(_STRUCK_RE.sub(" ", cell))
    return tuple(i for i in ids if not i.startswith(_NOT_TC_PREFIXES))


def _unread_rows(lines: list[str], defined: dict[str, str]) -> list[UnreadRow]:
    """找出沒被讀成 TC 的列：欄名不認得、ID 格帶多餘文字，或根本不在任何表裡。"""
    unread: list[UnreadRow] = []

    def check(header: str, cell: str, strong: bool) -> None:
        ids = _candidate_ids(cell)
        if any(i not in defined for i in ids):
            unread.append(UnreadRow(header, cell, ids, strong))

    scan = _scannable_lines(lines)
    in_reference = False  # 前一張表是引用表：空行後的殘列一併豁免
    i = 0
    while i < len(scan):
        line = scan[i]
        if not line.startswith("|"):
            in_reference = in_reference and not line
            i += 1
            continue
        tables = _iter_tables(scan[i : i + 2])
        if not tables:  # 不屬於任何表的 `|` 列
            if not in_reference:
                check("", _split_row(line)[0].strip("* "), False)
            i += 1
            continue
        end = i + 2
        while end < len(scan) and scan[end].startswith("|"):
            end += 1
        header, rows = _iter_tables(scan[i:end])[0]
        column = _definition_column(header)
        in_reference = column is None
        if column is not None:
            for row in rows:
                if column[0] < len(row):
                    check(" | ".join(header), row[column[0]], column[1])
        i = end
    return unread


def parse_testplan(text: str) -> Testplan:
    """解析 testplan.md 文字。不做 I/O，方便以合成資料測試。"""
    plan = Testplan(enforced=bool(_ENFORCED_RE.search(text)))
    lines = text.replace("\r\n", "\n").split("\n")

    for header, rows in _iter_tables(lines):
        if _is_tc_table(header):
            plan.parse_ok = True
            kind_idx = _col(header, re.compile(r"^kind$", re.IGNORECASE))
            seam_idx = _col(header, re.compile(r"^seam$", re.IGNORECASE))
            if kind_idx is not None:
                plan.has_kind = True
            for row in rows:
                if not row or not _TC_ID_RE.fullmatch(row[0]):
                    continue
                kind = KIND_AUTO
                if kind_idx is not None and kind_idx < len(row):
                    # 無法辨識的值一律當成 auto：寧可多要求一個測試，不要漏掉
                    kind = KIND_MANUAL if row[kind_idx].lower() == KIND_MANUAL else KIND_AUTO
                plan.tcs[row[0]] = kind
                if seam_idx is not None and seam_idx < len(row) and row[seam_idx]:
                    plan.seams[row[0]] = row[seam_idx]

        slug_idx = _col(header, _SLUG_CELL_RE)
        tc_idx = _col(header, _TC_CELL_RE)
        if slug_idx is not None and tc_idx is not None:
            mixed_ac = re.search(r"/\s*AC\b", header[slug_idx], re.IGNORECASE) is not None
            for row in rows:
                if max(slug_idx, tc_idx) >= len(row):
                    continue
                # 必須整段是參照才排除；不能把 AC 後面的有效 slug 或錯字一起吞掉。
                parts = _split_scenario_cell(row[slug_idx], mixed_ac=mixed_ac)
                if parts is None:
                    slugs = {row[slug_idx].strip().strip("`").strip()}
                else:
                    slugs = {
                        slug
                        for part, bare in parts
                        if (slug := part.strip().strip("`").strip())
                        and slug not in {"-", "—"}
                        and not (
                            mixed_ac
                            and _AC_REFERENCE_RE.match(slug)
                            and _AC_REFERENCE_RE.fullmatch(bare.strip().strip("`").strip())
                        )
                    }
                if not slugs:
                    continue
                for tc_id in _TC_ID_RE.findall(row[tc_idx]):
                    plan.tc_slugs.setdefault(tc_id, set()).update(slugs)

    in_manual = False
    for line in lines:
        if _MANUAL_HEADING_RE.match(line):
            in_manual = True
            continue
        if in_manual and _HEADING_RE.match(line):
            in_manual = False
        if in_manual:
            m = _MANUAL_ITEM_RE.match(line)
            if m:
                plan.manual.append(
                    ManualItem(m.group("id"), m.group("mark") in "xX", m.group("text").strip())
                )
    plan.unread = _unread_rows(lines, plan.tcs)
    return plan


def parse_tasks_state(text: str) -> tuple[int, int]:
    """回傳 tasks.md 的 (checkbox 總數, 已勾選數)。"""
    marks = [m.group("mark") for m in _CHECKBOX_RE.finditer(text)]
    return len(marks), sum(1 for mark in marks if mark in "xX")


# ---------------------------------------------------------------------------
# 檢查核心（純函式）
# ---------------------------------------------------------------------------

SEVERITY_WARN = "WARN"
SEVERITY_FAIL = "FAIL"


class ConfigError(RuntimeError):
    """設定錯誤：不能當成「沒有 finding」回報（exit 2）。"""


@dataclass(frozen=True)
class ChangeInput:
    """一個 active change 的檢查輸入。"""

    name: str
    plan: Testplan
    tasks_total: int
    tasks_done: int


@dataclass(frozen=True)
class Finding:
    """一筆檢查結果。"""

    severity: str
    kind: str
    change: str
    tc_id: str
    detail: str

    def render(self) -> str:
        return f"[{self.severity}] {self.kind}: {self.change} {self.tc_id} -- {self.detail}"


def _severity(change: ChangeInput, strict: bool) -> str:
    """依 ratchet 決定此 change 的 finding 嚴重度。

    只有宣告 trace: enforced 且 TC 表有 Kind 欄的 testplan 會升到 FAIL；
    升級條件為 --strict，或 tasks.md 至少一個 checkbox 且全部勾選（change 宣稱完成）。
    """
    plan = change.plan
    if not (plan.enforced and plan.has_kind):
        return SEVERITY_WARN
    claims_done = change.tasks_total > 0 and change.tasks_done == change.tasks_total
    return SEVERITY_FAIL if strict or claims_done else SEVERITY_WARN


def _unchecked_findings(
    change: ChangeInput, severity: str, archived_ids: frozenset[str] = frozenset()
) -> list[Finding]:
    """這個 change 有哪些內容根本沒被檢查。

    archived_ids 用來認出引用已歸檔 TC 的表：表頭沒有步驟／預期欄、ID 又都定義在歸檔的
    testplan 時視為引用。
    """
    plan = change.plan
    unread = [
        row for row in plan.unread if row.strong or not row.ids or not set(row.ids) <= archived_ids
    ]
    findings: list[Finding] = []
    if not plan.tcs:
        findings.append(
            Finding(
                severity,
                "unparsable",
                change.name,
                "-",
                "沒有讀到任何 TC；TC 表首欄須為 TC-ID，且有 Test Purpose 或 Expected Result 欄",
            )
        )
    if unread:
        headers = "；".join(dict.fromkeys(row.header or "（不在任何表內）" for row in unread))
        findings.append(
            Finding(
                severity,
                "unread-table",
                change.name,
                "-",
                f"{len(unread)} 列 TC 沒被讀到（首列 {unread[0].cell}），"
                f"只檢查了 {len(plan.tcs)} 個 TC；表頭：{headers}。TC 表首欄須為 TC-ID，"
                "且有 Test Purpose 或 Expected Result 欄，ID 儲存格只放 ID，表中間不可有空行",
            )
        )
    return findings


def check_trace(
    active: list[ChangeInput],
    archived: dict[str, Testplan],
    bindings: list[Binding],
    *,
    strict: bool,
    known_active: list[ChangeInput] | None = None,
    touched: frozenset[str] = frozenset(),
) -> list[Finding]:
    """對 active change 做 missing／orphan／mismatch／collision／manual-open／unparsable 檢查。

    touched 內的 change 若有內容沒被檢查（unparsable／unread-table）一律 FAIL。

    enforced testplan 無法解析出 TC 表時 raise ConfigError（呼叫端轉為 exit 2）。
    known_active 提供未選取的 active ownership；只檢查 active，其他計畫僅用於辨識定義與歸屬。
    未提供時保留全量檢查行為；選取模式遇到未解析的 ownership 時明確警告，不推定為空。
    """
    for change in active:
        if change.plan.enforced and not change.plan.parse_ok:
            raise ConfigError(
                f"{change.name}：testplan 宣告 trace: enforced，但找不到可解析的 TC 表"
            )

    findings: list[Finding] = []
    severity = {change.name: _severity(change, strict) for change in active}
    context = {change.name: change for change in (known_active or [])}
    context.update((change.name, change) for change in active)
    incomplete = []
    if known_active is not None:
        incomplete = [name for name, change in context.items() if not change.plan.parse_ok] + [
            f"archive/{name}" for name, plan in archived.items() if not plan.parse_ok
        ]
        if incomplete:
            findings.append(
                Finding(
                    SEVERITY_WARN,
                    "ownership-unparsed",
                    "-",
                    "-",
                    f"無法完整判定 TC 定義與歸屬，testplan 未解析：{', '.join(incomplete)}",
                )
            )

    # 每個 TC-ID 由哪些 testplan 定義（active 與 archived）
    defined_by: dict[str, list[str]] = {}
    for change in context.values():
        for tc_id in change.plan.tcs:
            defined_by.setdefault(tc_id, []).append(change.name)
    for name, plan in archived.items():
        for tc_id in plan.tcs:
            defined_by.setdefault(tc_id, []).append(f"archive/{name}")

    bound: dict[str, list[Binding]] = {}
    for binding in bindings:
        for tc_id in binding.tc_ids:
            bound.setdefault(tc_id, []).append(binding)

    for change in active:
        plan = change.plan
        sev = severity[change.name]
        findings.extend(
            _unchecked_findings(
                change,
                SEVERITY_FAIL if change.name in touched else SEVERITY_WARN,
                frozenset(tc_id for other in archived.values() for tc_id in other.tcs),
            )
        )
        if not plan.parse_ok:
            continue

        for tc_id, kind in plan.tcs.items():
            if kind == KIND_AUTO and tc_id not in bound:
                findings.append(
                    Finding(sev, "missing", change.name, tc_id, "沒有任何測試以 tc 行綁定此 TC")
                )
            others = [owner for owner in defined_by.get(tc_id, []) if owner != change.name]
            if others:
                findings.append(
                    Finding(
                        sev,
                        "collision",
                        change.name,
                        tc_id,
                        f"同一 TC-ID 也定義於 {', '.join(others)}",
                    )
                )

        for tc_id, tests in bound.items():
            if tc_id not in plan.tcs:
                continue
            expected = plan.tc_slugs.get(tc_id)
            if not expected:
                continue  # testplan 沒有映射此 TC 的 scenario，無從判斷
            for binding in tests:
                if not binding.spec_slugs:
                    findings.append(
                        Finding(
                            sev,
                            "mismatch",
                            change.name,
                            tc_id,
                            f"{binding.nodeid} 有 tc 行但沒有 spec 行",
                        )
                    )
                elif not set(binding.spec_slugs) & expected:
                    got, want = sorted(binding.spec_slugs), sorted(expected)
                    detail = f"{binding.nodeid} 的 spec slug {got} 不在 {want}"
                    findings.append(Finding(sev, "mismatch", change.name, tc_id, detail))

        if strict and plan.enforced:
            for item in plan.manual:
                if not item.checked:
                    findings.append(
                        Finding(
                            SEVERITY_FAIL,
                            "manual-open",
                            change.name,
                            item.item_id,
                            item.text or "未完成的人工驗證",
                        )
                    )

    # orphan：以所有 active 的 scenario 判定歸屬，只略過確定屬於未選取 change 的綁定。
    # 零個或多個 owner，以及未解析的 ownership，皆保留 WARN。
    slugs_of = {
        name: set().union(*change.plan.tc_slugs.values()) for name, change in context.items()
    }
    for tc_id, tests in bound.items():
        if tc_id in defined_by:
            continue
        for binding in tests:
            owners = [name for name, slugs in slugs_of.items() if set(binding.spec_slugs) & slugs]
            if len(owners) == 1 and not incomplete:
                if owners[0] not in severity:
                    continue
                sev, owner = severity[owners[0]], owners[0]
            else:
                sev, owner = SEVERITY_WARN, "-"
            findings.append(
                Finding(
                    sev,
                    "orphan",
                    owner,
                    tc_id,
                    (
                        f"{binding.nodeid} 的 TC 未見於已解析 testplan；ownership 不完整"
                        if incomplete
                        else f"{binding.nodeid} 引用了任何 testplan 都沒有定義的 TC"
                    ),
                )
            )

    return findings


# ---------------------------------------------------------------------------
# I/O 與 CLI
# ---------------------------------------------------------------------------


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"無法讀取 {path}：{e}") from e


def load_changes(
    openspec_root: Path, only: str | None
) -> tuple[list[ChangeInput], dict[str, Testplan]]:
    """讀取 active change（含 testplan.md 者）與 archived testplan。"""
    changes_dir = openspec_root / "changes"
    active: list[ChangeInput] = []
    if changes_dir.is_dir():
        for change_dir in sorted(p for p in changes_dir.iterdir() if p.is_dir()):
            if change_dir.name == "archive":
                continue
            if only is not None and change_dir.name != only:
                continue
            testplan = change_dir / "testplan.md"
            if not testplan.is_file():
                continue
            tasks = change_dir / "tasks.md"
            total, done = parse_tasks_state(_read(tasks)) if tasks.is_file() else (0, 0)
            active.append(
                ChangeInput(change_dir.name, parse_testplan(_read(testplan)), total, done)
            )
    if only is not None and not active:
        raise ConfigError(
            f"找不到 active change：{only}（{changes_dir}/{only}/testplan.md 不存在）"
        )

    archived: dict[str, Testplan] = {}
    archive_dir = changes_dir / "archive"
    if archive_dir.is_dir():
        for testplan in sorted(archive_dir.glob("*/testplan.md")):
            archived[testplan.parent.name] = parse_testplan(_read(testplan))
    return active, archived


def load_bindings(roots: list[Path], repo_root: Path) -> list[Binding]:
    """Python 語法錯誤沿用 WARN；Vitest 工具／語法錯誤 fail closed，exit 2。"""
    import sys

    bindings: list[Binding] = []
    vitest_paths: list[Path] = []
    for path in discover_test_files(roots):
        if path.suffix in _JS_EXTENSIONS:
            vitest_paths.append(path)
            continue
        try:
            bindings.extend(parse_bindings(path, repo_root))
        except (SyntaxError, UnicodeDecodeError, OSError) as e:
            print(f"[WARN] 無法解析測試檔 {path}：{e}", file=sys.stderr)
    bindings.extend(_parse_vitest_bindings(vitest_paths, repo_root))
    return bindings


def render_report(active: list[ChangeInput], bindings: list[Binding]) -> list[str]:
    """報告模式：每個 TC 的 Kind、綁定的 nodeid 與狀態。"""
    by_tc: dict[str, list[str]] = {}
    for binding in bindings:
        for tc_id in binding.tc_ids:
            by_tc.setdefault(tc_id, []).append(binding.nodeid)
    lines = ["change\tTC-ID\tkind\tstatus\ttests"]
    for change in active:
        for tc_id, kind in change.plan.tcs.items():
            tests = by_tc.get(tc_id, [])
            status = "manual" if kind == KIND_MANUAL else ("bound" if tests else "missing")
            lines.append(f"{change.name}\t{tc_id}\t{kind}\t{status}\t{', '.join(tests) or '-'}")
    return lines


def render_summary(findings: list[Finding]) -> list[str]:
    """摘要模式：FAIL 逐行保留；WARN 依 change 彙總成一行，附各 kind 的數量。

    每次 commit 都印出數十行 WARN 會讓人習慣性略過輸出，連同真正的 FAIL 一起被忽略。
    """
    lines = [f.render() for f in findings if f.severity == SEVERITY_FAIL]
    per_change: dict[str, dict[str, int]] = {}
    for f in findings:
        if f.severity != SEVERITY_WARN:
            continue
        counts = per_change.setdefault(f.change, {})
        counts[f.kind] = counts.get(f.kind, 0) + 1
    for change, counts in per_change.items():
        total = sum(counts.values())
        detail = ", ".join(f"{kind} {n}" for kind, n in sorted(counts.items()))
        command = "check_testplan_trace.py --report"
        if change != "-":
            command += f" --change {change}"
        lines.append(f"[WARN] {change}: {total} WARN ({detail}) -- run {command}")
    return lines


def _git_output(repo_root: Path, *args: str) -> str | None:
    """在 repo_root 執行 git；失敗回傳 None（呼叫端不得當成空結果）。"""
    # hook 情境下繼承的 GIT_DIR／GIT_WORK_TREE 會讓 -C 指到別的 repo
    env = {k: v for k, v in os.environ.items() if k not in {"GIT_DIR", "GIT_WORK_TREE"}}
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            env=env,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return os.fsdecode(proc.stdout) if proc.returncode == 0 else None


def _git_paths(repo_root: Path, *args: str) -> set[str] | None:
    out = _git_output(repo_root, *args)
    return None if out is None else {path for path in out.split("\0") if path}


def _base_ref(repo_root: Path) -> str | None:
    """本次分支要併入的 ref。明確指定卻解析不到是設定錯誤，不能默默改用別的。"""

    def exists(ref: str) -> bool:
        return (
            _git_output(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
            is not None
        )

    explicit = os.environ.get(_BASE_ENV)
    if explicit:
        if not exists(explicit):
            raise ConfigError(f"{_BASE_ENV}={explicit} 不是可解析的 commit")
        return explicit
    candidates = ["origin/HEAD", "origin/main", "origin/master"]
    if os.environ.get("GITHUB_BASE_REF"):
        candidates.insert(0, f"origin/{os.environ['GITHUB_BASE_REF']}")
    return next((ref for ref in candidates if exists(ref)), None)


@dataclass(frozen=True)
class WorkingChanges:
    """本次分支與工作區改到的檔案（路徑相對於 repo root，含已刪除者）。"""

    paths: frozenset[str]
    moved: frozenset[str]  # 其中只是搬移、內容沒變的檔案
    warning: str | None = None
    undetermined: bool = False  # 判定不出本次改了什麼


def _moved_paths(repo_root: Path, rev: str, prefix: str, paths: set[str]) -> set[str]:
    """內容與 rev 上某個「現在已不存在」的檔案相同者，視為搬移。"""
    candidates = [
        path
        for path in sorted(paths)
        if path.startswith(f"{prefix}/") and (repo_root / path).is_file()
    ]
    if not candidates:
        return set()
    listing = _git_paths(repo_root, "ls-tree", "-r", "-z", rev, "--", prefix) or set()
    gone: set[str] = set()
    for entry in listing:
        meta, _, path = entry.partition("\t")
        if path and not (repo_root / path).exists():
            gone.add(meta.split()[2])
    if not gone:
        return set()
    moved: set[str] = set()
    for start in range(0, len(candidates), 500):  # 分批，避免指令列過長
        batch = candidates[start : start + 500]
        out = _git_output(repo_root, "hash-object", "--", *batch)
        if out is not None:
            moved.update(
                path for path, blob in zip(batch, out.split(), strict=True) if blob in gone
            )
    return moved


def working_changes(repo_root: Path, openspec_root: Path) -> WorkingChanges:
    """以 git 找出本次改到的檔案。"""
    diff = ("diff", "--name-only", "--no-renames", "--relative", "-z")
    untracked = _git_paths(repo_root, "ls-files", "--others", "--exclude-standard", "-z")
    if untracked is None:
        return WorkingChanges(
            frozenset(),
            frozenset(),
            "不是 git 工作區或 git 無法執行，無法判定本次改到哪些 change",
            True,
        )
    uncommitted = _git_paths(repo_root, *diff, "HEAD")
    if uncommitted is None:  # 還沒有任何 commit
        uncommitted = _git_paths(repo_root, *diff, "--cached") or set()

    warning: str | None = None
    undetermined = False
    rev = "HEAD"
    paths = uncommitted
    base = _base_ref(repo_root)
    merge_base = _git_output(repo_root, "merge-base", base, "HEAD") if base else None
    if base and merge_base:
        rev = merge_base.strip()
        since_fork = _git_paths(repo_root, *diff, rev)
        versus_base = _git_paths(repo_root, *diff, base)
        if since_fork is None or versus_base is None:
            warning, undetermined = f"無法與 {base} 比較，只看未提交的改動", True
        else:
            # 交集：與 base 內容相同的檔案（例如 merge main 進來的）不算本次改動
            paths = (uncommitted | since_fork) & versus_base
            head = _git_output(repo_root, "rev-parse", "HEAD")
            if head is not None and head.strip() == rev:
                warning = f"{base} 已包含 HEAD，只看未提交的改動"
    else:
        warning = (
            f"找不到可用的 base ref（可設 {_BASE_ENV}；shallow clone 需先 fetch），只看未提交的改動"
        )
        undetermined = True

    paths = paths | untracked
    prefix = Path(os.path.relpath(openspec_root.resolve() / "changes", repo_root.resolve()))
    moved = _moved_paths(repo_root, rev, prefix.as_posix(), paths)
    return WorkingChanges(frozenset(paths), frozenset(moved), warning, undetermined)


def _change_files(
    repo_root: Path, openspec_root: Path, paths: frozenset[str]
) -> list[tuple[bool, str, tuple[str, ...], str]]:
    """把 changes/ 底下的路徑拆成 (是否在 archive, change 名稱, 其餘段落, 原路徑)。"""
    prefix = Path(os.path.relpath(openspec_root.resolve() / "changes", repo_root.resolve()))
    files: list[tuple[bool, str, tuple[str, ...], str]] = []
    for path in sorted(paths):
        parts = Path(path).parts
        if parts[: len(prefix.parts)] != prefix.parts:
            continue
        rest = parts[len(prefix.parts) :]
        archived = bool(rest) and rest[0] == "archive"
        rest = rest[1:] if archived else rest
        if len(rest) > 1:
            files.append((archived, rest[0], rest[1:], path))
    return files


def _touched_by_tests(
    active: list[ChangeInput], bindings: list[Binding], paths: frozenset[str]
) -> set[str]:
    """改到的測試檔綁定了哪些 change 的 TC。多份 testplan 共用的 ID 無法判定歸屬，不採計。"""
    changed_ids = {
        tc_id
        for binding in bindings
        if binding.nodeid.split("::")[0] in paths
        for tc_id in binding.tc_ids
    }
    defined = {
        change.name: set(change.plan.tcs) | {i for row in change.plan.unread for i in row.ids}
        for change in active
    }
    owners: dict[str, list[str]] = {}
    for name, ids in defined.items():
        for tc_id in ids:
            owners.setdefault(tc_id, []).append(name)
    return {owners[i][0] for i in changed_ids if len(owners.get(i, [])) == 1}


def _git_toplevel() -> Path | None:
    import subprocess  # nosec B404

    try:
        proc = subprocess.run(  # nosec B603
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(proc.stdout.strip()) if proc.returncode == 0 else None


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="testplan 與測試之間的雙向追溯檢查")
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--openspec-dir", default="openspec")
    parser.add_argument("--change", default=None)
    parser.add_argument("--tests-dir", type=Path, action="append", default=None)
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument(
        "--summary",
        action="store_true",
        help="FAIL 逐行列出，WARN 每個 change 彙總成一行（pre-commit 用，避免每次 commit 洗版）",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root if args.repo_root is not None else _git_toplevel()
    if repo_root is None or not repo_root.is_dir():
        print(f"[FAIL] repo root 不存在或無法判定：{repo_root}", file=sys.stderr)
        return 2
    openspec_root = repo_root / args.openspec_dir
    test_roots = [p if p.is_absolute() else repo_root / p for p in (args.tests_dir or [repo_root])]

    try:
        known_active, archived = load_changes(openspec_root, None)
        active = known_active
        if args.change is not None:
            active = [change for change in known_active if change.name == args.change]
            if not active:
                raise ConfigError(
                    f"找不到 active change：{args.change}"
                    f"（{openspec_root}/changes/{args.change}/testplan.md 不存在）"
                )
        bindings = load_bindings(test_roots, repo_root)
        working: WorkingChanges | None = None
        without_plan: list[str] = []
        changed_archives: dict[str, Testplan] = {}
        allow_unchecked = os.environ.get(_ALLOW_UNCHECKED_ENV) == "1"
        names = {change.name for change in active}
        if args.change is not None:
            touched = frozenset({args.change})  # 指名檢查的 change 就是本次的對象
        else:
            working = working_changes(repo_root, openspec_root)
            files = _change_files(repo_root, openspec_root, working.paths)
            edited = {
                name
                for archived_dir, name, rest, path in files
                if not archived_dir
                and path not in working.moved
                and (rest == ("testplan.md",) or rest[0] == "specs")
            }
            edited |= _touched_by_tests(active, bindings, working.paths)
            in_ci = os.environ.get("CI", "").lower() not in {"", "0", "false"}
            if working.undetermined and in_ci:
                edited = set(names)  # CI 判定不出改了什麼時，不能假設什麼都沒改
            touched = frozenset(edited & names)
            without_plan = sorted(
                {
                    name
                    for archived_dir, name, _, _ in files
                    if not archived_dir
                    and name not in names
                    and (openspec_root / "changes" / name).is_dir()
                }
            )
            changed_archives = {
                name: archived[name]
                for archived_dir, name, rest, path in files
                if archived_dir
                and rest == ("testplan.md",)
                and path not in working.moved
                and name in archived
            }
        findings = check_trace(
            active,
            archived,
            bindings,
            strict=args.strict,
            known_active=known_active if args.change is not None else None,
            touched=frozenset() if allow_unchecked else touched,
        )
        severity = SEVERITY_WARN if allow_unchecked else SEVERITY_FAIL
        for name, plan in changed_archives.items():
            others = frozenset(
                tc_id for other, item in archived.items() if other != name for tc_id in item.tcs
            )
            change = ChangeInput(f"archive/{name}", plan, 0, 0)
            findings.extend(_unchecked_findings(change, severity, others))
    except ConfigError as e:
        print(f"[FAIL] {e}", file=sys.stderr)
        return 2

    if working is not None and working.warning:
        print(f"[WARN] {working.warning}", file=sys.stderr)
    if allow_unchecked:
        print(
            f"[WARN] {_ALLOW_UNCHECKED_ENV}=1：本次改到的 change 沒被檢查到的內容不會擋下",
            file=sys.stderr,
        )
    if without_plan:
        print(
            f"[INFO] 本次改到但沒有 testplan.md、未檢查的 change：{', '.join(without_plan)}",
            file=sys.stderr,
        )
    # 印在 stderr：--report 的 stdout 是 TSV，其他模式的 stdout 由 amplifier-verify 逐行解析
    # MV 只在 --strict 且 enforced 時才會被判定，分開列，避免「讀到」被當成「檢查過」
    manual_judged = sum(len(c.plan.manual) for c in active if args.strict and c.plan.enforced)
    print(
        f"[INFO] 檢查了 {len(active)} 個 change（本次改到 {len(touched)} 個）、"
        f"{sum(len(c.plan.tcs) for c in active)} 個 TC、"
        f"{manual_judged}／{sum(len(c.plan.manual) for c in active)} 個 MV、"
        f"{len(bindings)} 個測試函式",
        file=sys.stderr,
    )

    if args.report:
        for finding in findings:
            if finding.kind == "ownership-unparsed":
                print(finding.render(), file=sys.stderr)
        print("\n".join(render_report(active, bindings)))
        # 報告模式不判定追溯結果，但指名的 change 沒讀完整時不能回報成功
        if args.change is None or allow_unchecked:
            return 0
        unchecked = [f for f in findings if f.severity == SEVERITY_FAIL]
        unchecked = [f for f in unchecked if f.kind in {"unparsable", "unread-table"}]
        for finding in unchecked:
            print(finding.render(), file=sys.stderr)
        return 1 if unchecked else 0

    lines = render_summary(findings) if args.summary else [f.render() for f in findings]
    for line in lines:
        print(line)
    return 1 if any(f.severity == SEVERITY_FAIL for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""amplifier-verify.py — TC coverage + docstring traceability check for /pr-cycle-deep.

Exit codes:
  0 — no spectra change in this PR (nothing to check)
  0 — the PR touches only archived material, or names a change that has since been
      archived (finished work; nothing to gate)
  0 — all TCs traced (only INFO gaps; non-blocking)
  0 — testplan.md missing on a change whose proposal.md `type:` does not require one
      (eng / ops / bug / poc / docs); printed as [WARN] and the TC check is skipped
  1 — MUST findings (missing spec: trace on test that targets a TC, or a FAIL line from the sdd
      plugin's check_testplan_trace.py — one MUST per FAIL line, including `unparsable` /
      `unread-table` for a testplan that was not fully read) — blocks merge
  1 — SHOULD findings only (check_testplan_trace.py WARN lines, summarised into one SHOULD with
      per-kind counts; coverage gap, or a TC mapped to an empty / undeclared / conflicting
      Test Seam, or TCs carrying a Seam column with no recognised declaration; printed as [WARN];
      document reason before deferring). A plan with neither a Test Seams table nor a Seam
      column is INFO only, so plans written before Check 4 existed are not retroactively flagged.
  2 — fatal error: invalid/unreadable Spectra YAML or an explicit spec root that is missing,
      not a directory, or unreadable/unsearchable; root/change/archive paths escaping the
      repository; invalid change name or change directory not found; testplan.md missing
      on a feat / refactor change (or one whose `type:` cannot be read), testplan contains
      no TC table, a `gh` / `git` invocation failed (binary not found, timed out, or non-zero),
      metadata snapshot inconsistency (pre/post PR refs changed during scan), file count
      mismatch (API record count != changedFiles), checkout HEAD/PR headRefOid skew, or the
      sdd plugin's check_testplan_trace.py cannot be located or exits with a configuration error
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess  # nosec B404
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class TCRow:
    tc_id: str
    slug: str
    raw_line: str


@dataclass
class CoverageRow:
    slug: str
    status: str  # e.g. "covered", "partial", "missing", "redundant"
    raw_line: str


@dataclass
class TestFunction:
    name: str
    docstring: str
    filepath: str
    spec_trace: str | None  # extracted from "spec: <cap>#<slug>"


@dataclass
class Findings:
    must: list[str] = field(default_factory=list)
    should: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)

    def has_blocking(self) -> bool:
        return bool(self.must)

    def is_empty(self) -> bool:
        return not (self.must or self.should or self.info)


@dataclass
class PRMetadata:
    base_oid: str
    head_oid: str
    changed_file_count: int


@dataclass
class PRFileChange:
    status: str
    old_path: str | None
    new_path: str | None


# ---------------------------------------------------------------------------
# Markdown table parsers
# ---------------------------------------------------------------------------

_TABLE_ROW_RE = re.compile(r"^\|(.+)\|$")
_SEPARATOR_RE = re.compile(r"^\|[-:\s|]+\|$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")

# Markdown escapes a literal pipe inside a cell as `\|`. Splitting on a bare "|"
# injects a phantom cell and shifts every column to its right, so a slug read from
# a far-right column silently becomes garbage from the middle of a Steps cell.
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")

# TC-ID format. Accepts both conventions seen in the wild:
#   3-part  PREFIX-CATEGORY-NUMBER   e.g. YIBI-NFC-001, FBAUTH-UNIT-01
#   2-part  PREFIX-CAT+NUMBER        e.g. FBAUTH-U01, FBAUTH-I12, SMK-001
# The middle CATEGORY-dash segment is optional; the trailing segment is an
# optional letter run fused with a 2-4 digit sequence number.
_TC_ID_RE = re.compile(r"\b[A-Z][A-Z0-9]*-(?:[A-Z]{2,}-)?[A-Z]*\d{2,4}\b")

# Tables are identified STRUCTURALLY (a header row followed by a separator row), and
# their role is decided by WHICH COLUMNS THEY HAVE — never by keyword-matching the
# header text, and never by the enclosing `##` heading.
#
# Both of those were tried and both failed, in the same direction — silently:
#   * matching the header line for a coverage-ish shape used an unanchored regex, so
#     any TC table carrying an "Expected Status Code" column vanished;
#   * requiring a keyword-y "TC-definition" column dropped real TC tables whose
#     headers say Description / Objective / Assertion / 測項, and its keywords
#     overlapped the coverage vocabulary it was meant to exclude, so coverage tables
#     leaked in anyway;
#   * heading names do not identify TC tables at all — measured, they live under
#     arbitrary headings including "redundant items" and "traceability matrix".
#
# What survives is a purely structural pair of predicates, anchored and
# order-independent, shared by both parsers so they cannot drift apart:
#   * a TC table HAS an ID column;
#   * a coverage table HAS a slug column AND an exactly-`Status` column, and is
#     therefore NOT a TC table even when it carries an ID column too.
#
# Measured across an 18-plan corpus: 101 tables have an ID column only (all real TC
# tables), 3 have slug+Status only, and 5 have all three — every one of those 5 is a
# genuine coverage table (`| Scenario Slug | Status | TC-ID | Notes |`). Zero false
# exclusions.
#
# The ID column is not literally "TC-ID": a real plan heads its smoke-test table
# `| SMK-ID | Scenario Slug | Purpose | ... |`, and a TC-ID-only gate dropped all 5 of
# its slug-bearing TCs silently.
#
# The `[-_ ]` separator is MANDATORY, not optional. With `[-_ ]?` this also matched
# VALID, GRID, UUID, RAPID and Invalid (`[A-Z]{2,}` happily eats VAL / GR / UU / RAP),
# so a table headed `| Valid | TC-ID | Test Purpose |` resolved its "ID column" to
# column 0, read "yes" as the TC-ID, matched nothing, and vanished silently.
# Requiring the separator costs only the unattested `TCID` spelling.
_TC_ID_COL_RE = re.compile(r"^\s*[A-Z]{2,}[-_ ]ID\s*$", re.IGNORECASE)
_SLUG_COL_RE = re.compile(r"scenario\s*slug|^\s*slug\s*$", re.IGNORECASE)
# `Covered` 是 sdd testplan 範本自己的欄名；只認 `Status` 時整張覆蓋表解析成 0 列且沒有任何訊息
_STATUS_COL_RE = re.compile(r"^\s*(?:status|covered|coverage)\s*$", re.IGNORECASE)

_MISSING_STATUS_TERMS = {"missing", "partial"}


def _split_cells(row_body: str) -> list[str]:
    """Split a markdown table row body into cells, honouring escaped pipes."""
    return [c.strip().replace("\\|", "|") for c in _CELL_SPLIT_RE.split(row_body)]


def _header_cells(line: str) -> list[str] | None:
    """Return the header row's cells, or None if the line is not a table row."""
    m = _TABLE_ROW_RE.match(line.strip())
    if not m:
        return None
    return _split_cells(m.group(1))


def _iter_table_headers(lines: list[str]) -> Iterator[tuple[int, list[str]]]:
    """Yield (line index, header cells) for every markdown table in the document.

    A table header is identified STRUCTURALLY -- a table row whose next non-empty
    line is a separator row -- not by pattern-matching its text. Every attempt to
    recognise tables by what their header *says* has failed in this file, always in
    the same direction: a predicate that is too loose swallows real TC tables, one
    that is too tight drops them, and both do it silently.

    Fenced code blocks are skipped. A testplan documenting its own table format
    contains example tables; reading those as real ones puts example TC-IDs and slugs
    into the blocking check, which then demands a `spec:` trace for a test whose name
    happens to match an illustration.

    Fences follow CommonMark's character and length rules: ``` and ~~~ both open one, and
    only a bare run of the SAME character at least as long as the opener closes it. A plain
    ```-toggle read a `~~~` example table as real (so its example seams became declared) and
    let an inner ``` close an outer ````. NOT modelled: the 0-3 space indent limit, and a
    backtick info string that itself contains a backtick (which CommonMark reads as inline
    code) -- both still open a fence here and hide the tables after it.
    """
    fence: str | None = None
    for i, line in enumerate(lines):
        m = _FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker
                continue
            if marker[0] == fence[0] and len(marker) >= len(fence) and line.strip() == marker:
                fence = None
                continue
        if fence is not None:
            continue
        if _header_cells(line) is None:
            continue
        nxt = next((lines[j].strip() for j in range(i + 1, len(lines)) if lines[j].strip()), "")
        if _SEPARATOR_RE.match(nxt):
            yield i, _header_cells(line)  # type: ignore[misc]


def _parse_table_rows(lines: list[str], start: int) -> list[list[str]]:
    """Parse markdown table rows starting from the header row index."""
    rows: list[list[str]] = []
    # Skip header and separator
    for i in range(start + 1, len(lines)):
        line = lines[i].strip()
        if not line:
            break
        if _SEPARATOR_RE.match(line):
            continue
        m = _TABLE_ROW_RE.match(line)
        if not m:
            break
        rows.append(_split_cells(m.group(1)))
    return rows


def _find_col(header_cells: list[str], pattern: re.Pattern[str]) -> int | None:
    """Return the index of the first header cell matching pattern, else None."""
    for idx, cell in enumerate(header_cells):
        if pattern.search(cell):
            return idx
    return None


def _coverage_cols(header_cells: list[str]) -> tuple[int, int] | None:
    """Return (slug_col, status_col) if this is a coverage table, else None.

    The single definition of "coverage table", used by BOTH parsers -- one to read
    them, the other to exclude them. They previously each decided this for
    themselves and drifted: parse_tc_table skipped on an unanchored `.*Status`
    header match while parse_coverage_table required an exactly-`Status` column, so a
    table headed `Expected Status` was skipped by the first and rejected by the
    second, and vanished from both.
    """
    slug_col = _find_col(header_cells, _SLUG_COL_RE)
    status_col = _find_col(header_cells, _STATUS_COL_RE)
    if slug_col is None or status_col is None:
        return None
    id_col = _find_col(header_cells, _TC_ID_COL_RE)
    if id_col is not None and id_col < slug_col:
        # Subject-first: a coverage table is ABOUT scenarios and merely references TC
        # IDs, so its slug column comes first; a TC table is ABOUT the TCs. Measured
        # over 57 real plans: all 5 tables carrying ID+slug+Status are coverage and
        # all 5 put slug before ID; no TC-shaped one exists. Without this an
        # ID-first TC table that happens to track per-TC `Status` would be excluded
        # from TC parsing entirely -- silently. Narrowing the exclusion can only
        # over-collect (visible), never under-collect (silent), so it errs the safe
        # way for a gate whose defining bug is silent under-reporting.
        return None
    return slug_col, status_col


def parse_tc_table(
    testplan_text: str,
    conflicts_out: list[tuple[str, str, str]] | None = None,
) -> list[TCRow]:
    """Extract TC rows from EVERY TC table in testplan.md.

    Real testplans group TCs into one table per requirement / feature area, so a
    parser that stops at the first table sees only a fraction of the plan and then
    reports success — a silent no-op. Observed before this was fixed on two real
    downstream plans: 3 of 101 TCs parsed, and 16 of 57 on the plan that established
    the testplan convention in the first place. The gate passed both times.

    A table is a TC table if it HAS an ID column and is not a coverage table. Both
    predicates are structural -- see the _TC_ID_COL_RE block above for the three
    text-matching designs that preceded this and how each one silently dropped real
    tables.

    De-duplication is by ID, but a slug-bearing row always wins over a slug-less one
    regardless of order: the most common table shape has no slug column, so
    first-occurrence-wins would let a slug-less summary table displace the real slug
    and silently blind Check 2 to that TC. An ID restated with two DIFFERENT non-empty
    slugs is an authoring error; pass `conflicts_out` to collect those.
    """
    lines = testplan_text.splitlines()
    by_tc_id: dict[str, TCRow] = {}
    order: list[str] = []
    for i, header_cells in _iter_table_headers(lines):
        tc_col = _find_col(header_cells, _TC_ID_COL_RE)
        if tc_col is None:
            continue  # no ID column -> not a TC table
        if _coverage_cols(header_cells) is not None:
            continue  # a coverage table; parse_coverage_table() owns it
        slug_col = _find_col(header_cells, _SLUG_COL_RE)
        for cells in _parse_table_rows(lines, i):
            if len(cells) <= tc_col:
                continue
            m = _TC_ID_RE.search(cells[tc_col])
            if not m:
                continue
            tc_id = m.group(0)
            slug = ""
            if slug_col is not None and len(cells) > slug_col:
                # Strip backtick formatting from testplan.md cells (e.g. `slug-name` -> slug-name)
                slug = cells[slug_col].strip("`").strip()
            prev = by_tc_id.get(tc_id)
            if prev is None:
                by_tc_id[tc_id] = TCRow(tc_id=tc_id, slug=slug, raw_line=lines[i])
                order.append(tc_id)
                continue
            if not slug or slug == prev.slug:
                continue  # nothing new to learn
            if not prev.slug:
                by_tc_id[tc_id] = TCRow(tc_id=tc_id, slug=slug, raw_line=lines[i])
                continue  # a real slug beats a slug-less restatement
            if conflicts_out is not None:
                conflicts_out.append((tc_id, prev.slug, slug))
    return [by_tc_id[t] for t in order]


# Test Seams (Check 4). A seam is the public boundary a test observes behaviour at; the idea is
# mattpocock/skills' "test only at pre-agreed seams". Tables are told apart the same structural
# way as above: a DECLARATION table has an exactly-`Seam` column, an exactly-`Public interface`
# column and no ID column; a TC table that carries a `Seam` column only REFERENCES a seam per TC.
# Requiring `Public interface` is what keeps a traceability summary such as `| Seam | TC-IDs |`
# from silently declaring every seam it lists -- including the undeclared one under review.
_SEAM_COL_RE = re.compile(r"^\s*seam\s*$", re.IGNORECASE)
_PUBLIC_IFACE_COL_RE = re.compile(r"^\s*public\s+interface\s*$", re.IGNORECASE)


def _norm_seam(cell: str) -> str:
    return cell.strip().strip("`").strip().lower()


def parse_seams(testplan_text: str) -> list[str]:
    """Return the seam names declared in the plan's seam table(s), in order, de-duplicated."""
    lines = testplan_text.splitlines()
    seams: list[str] = []
    for i, header_cells in _iter_table_headers(lines):
        seam_col = _find_col(header_cells, _SEAM_COL_RE)
        if (
            seam_col is None
            or _find_col(header_cells, _PUBLIC_IFACE_COL_RE) is None
            or _find_col(header_cells, _TC_ID_COL_RE) is not None
        ):
            continue
        for cells in _parse_table_rows(lines, i):
            if len(cells) > seam_col:
                name = _norm_seam(cells[seam_col])
                if name and name not in seams:
                    seams.append(name)
    return seams


def parse_tc_seams(testplan_text: str) -> dict[str, list[str]]:
    """Map TC-ID -> every seam cell it carries, across ALL TC tables that have a `Seam` column.

    A TC absent from the result sits only in tables with no Seam column (unmapped); a TC whose
    list holds only "" has the column but no value. Every occurrence is kept, in document order:
    real plans restate a TC across tables, and keeping only the first one let an undeclared seam
    in a later table go unreported (and an empty overview cell outvote a real seam). A row that
    stops before its Seam cell renders as an empty cell, so it records "" rather than vanishing.
    """
    lines = testplan_text.splitlines()
    out: dict[str, list[str]] = {}
    for i, header_cells in _iter_table_headers(lines):
        tc_col = _find_col(header_cells, _TC_ID_COL_RE)
        seam_col = _find_col(header_cells, _SEAM_COL_RE)
        if tc_col is None or seam_col is None or _coverage_cols(header_cells) is not None:
            continue
        for cells in _parse_table_rows(lines, i):
            if len(cells) <= tc_col:
                continue
            m = _TC_ID_RE.search(cells[tc_col])
            if m:
                seam = _norm_seam(cells[seam_col]) if len(cells) > seam_col else ""
                out.setdefault(m.group(0), []).append(seam)
    return out


def parse_coverage_table(testplan_text: str) -> list[CoverageRow]:
    """Extract Coverage Analysis rows from EVERY coverage table in testplan.md.

    Mirrors parse_tc_table deliberately. This function carried the same two defects
    -- stop after the first table, and read columns by hardcoded index -- and fixing
    only its twin is how those defects survived their first review: Check 1 (SHOULD)
    is driven entirely by these rows, so a `missing` row in a second coverage table
    produced no finding at all.

    A coverage table is one that HAS both a slug column and a status column. The old
    header regex (`Scenario Slug ... .*Status`) was wrong twice over: it required slug
    to appear BEFORE status, silently skipping reversed-column tables, and its
    unanchored `.*Status` matched headers like "Expected Status" that the anchored
    _STATUS_COL_RE then refused -- so the table matched the outer gate, found no
    status column, and vanished.
    """
    lines = testplan_text.splitlines()
    coverage_rows: list[CoverageRow] = []
    for i, header_cells in _iter_table_headers(lines):
        cols = _coverage_cols(header_cells)
        if cols is None:
            continue  # not a coverage table
        slug_col, status_col = cols
        for cells in _parse_table_rows(lines, i):
            if len(cells) <= max(slug_col, status_col):
                continue
            slug = cells[slug_col].strip("`").strip()
            # Normalise: strip markdown markers like tick/cross
            status_clean = re.sub(r"[^a-zA-Z]", "", cells[status_col]).lower()
            coverage_rows.append(CoverageRow(slug=slug, status=status_clean, raw_line=lines[i]))
    return coverage_rows


# ---------------------------------------------------------------------------
# PR diff parser
# ---------------------------------------------------------------------------

_SPEC_TRACE_RE = re.compile(r"spec:\s*(\S+#\S+)", re.IGNORECASE)
_TEST_FUNC_RE = re.compile(r"^\+\s*def\s+(test_\w+)\s*\(")
_DOCSTRING_START_RE = re.compile(r'^\+\s*"""')
_FILE_HEADER_RE = re.compile(r"^\+\+\+\s+b/(.+)$")

# 所有路徑分類與磁碟查找共用 spec 根目錄；diff 只讀檔案標頭，不讀正文中的範例路徑。
_VALID_CHANGE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class SpecRoots:
    """共用根目錄順序與明確設定的優先根目錄。"""

    directories: tuple[str, ...]
    configured: str | None = None


_DEFAULT_SPEC_ROOTS = SpecRoots(("openspec", "docs/openspec"))
# The container an archived change is moved into, and the date prefix it gains there.
# Concatenated rather than str.format()-ed into a template: `{4}` in `\d{4}` is a
# positional replacement field to str.format, which raises IndexError.
_ARCHIVE_SEGMENT = "archive"
_ARCHIVE_DATE_PREFIX_RE = r"\d{4}-\d{2}-\d{2}-"
_TESTPLAN_NAME = "testplan.md"
_PROPOSAL_NAME = "proposal.md"


def load_spec_roots(repo_root: Path) -> SpecRoots:
    """讀取目前 checkout／worktree 的 YAML；明確根目錄必須可用，標準佈局可不存在。"""
    config_path = repo_root / ".spectra.yaml"
    try:
        text = config_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        if config_path.is_symlink():
            raise ValueError(f"無法讀取 {config_path}：{exc}") from exc
        text = None
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"無法讀取 {config_path}：{exc}") from exc

    configured: list[str] = []
    if text is not None:
        try:
            config = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"{config_path} 不是有效 YAML：{exc}") from exc
        if not isinstance(config, dict):
            raise ValueError(f"{config_path} 必須是 YAML mapping")
        if "spec_dir" in config:
            value = config["spec_dir"]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{config_path} 的 spec_dir 必須是非空字串")
            configured.append(value)

    roots: list[str] = []
    for value in (*configured, *_DEFAULT_SPEC_ROOTS.directories):
        path = Path(value)
        if path.is_absolute() or ".." in path.parts or "\x00" in value:
            raise ValueError(f"規格根目錄必須位於專案內：{value!r}")
        try:
            contained = (repo_root / path).resolve().is_relative_to(repo_root.resolve())
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError(f"無法解析規格根目錄 {value!r}：{exc}") from exc
        if not contained:
            raise ValueError(f"規格根目錄不可指向專案外：{value!r}")
        root = path.as_posix()
        if root not in roots:
            roots.append(root)
    if configured:
        directory = repo_root / roots[0]
        try:
            if not directory.is_dir():
                raise ValueError(f"明確設定的規格根目錄不存在或不是目錄：{configured[0]!r}")
            with os.scandir(directory) as entries:
                next(entries, None)
            if not os.access(directory, os.R_OK | os.X_OK):
                raise PermissionError(f"目錄缺少讀取或搜尋權限：{directory}")
        except OSError as exc:
            raise ValueError(f"無法讀取明確設定的規格根目錄 {configured[0]!r}：{exc}") from exc
    return SpecRoots(tuple(roots), roots[0] if configured else None)


# 缺 testplan.md 時依 proposal.md frontmatter 的 `type:` 分級。只有這兩類必須附 testplan；
# 其餘已知類型缺檔只警告。讀不到 type、或值不在兩個清單內，一律比照「必須」處理：
# 若改成放行，「忘了寫 frontmatter」就會變成繞過 gate 的方式。
_TYPES_REQUIRING_TESTPLAN = frozenset({"feat", "refactor"})
_TYPES_WITH_OPTIONAL_TESTPLAN = frozenset({"eng", "ops", "bug", "poc", "docs"})
_FRONTMATTER_DELIMITER = "---"
_FRONTMATTER_TYPE_RE = re.compile(r"^type:(.*)$")


def read_change_type(change_dir: Path) -> str | None:
    """讀取 change 目錄內 proposal.md frontmatter 的 `type:`，讀不到時回傳 None。

    只接受檔案第一行為 `---`、且有對應結束行 `---` 的 frontmatter；結束行之後或正文裡出現的
    `type:` 不算數，沒有結束行的 frontmatter 也不算數。回傳值已去除引號、行尾註解並轉小寫，
    但不檢查是否為已知類型——分級由呼叫端決定。

    有疑義一律回 None（呼叫端據此硬擋），因為這個函式的輸出會決定 gate 放不放行：
    分隔線要求頂格，與 YAML frontmatter 的定義一致——接受縮排的 `  ---` 會讓 canonical 工具
    判定「沒有 frontmatter」的檔案在這裡被判成某個類型並放行；重複的 `type:` 鍵同理，
    YAML 是後者勝，但那是典型的可疑形狀，不該用來放行。
    """
    proposal = change_dir / _PROPOSAL_NAME
    try:
        text = proposal.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None

    lines = text.splitlines()
    if not lines or lines[0] != _FRONTMATTER_DELIMITER:
        return None

    change_type: str | None = None
    seen_type_key = False
    for line in lines[1:]:
        if line == _FRONTMATTER_DELIMITER:
            return change_type
        match = _FRONTMATTER_TYPE_RE.match(line)
        if match is None:
            continue
        if seen_type_key:
            return None  # 重複的 type 鍵：有疑義，不放行
        seen_type_key = True
        value = re.split(r"\s+#", match.group(1), maxsplit=1)[0].strip().strip("\"'").strip()
        change_type = value.lower() or None
    return None  # frontmatter 沒有結束行


@dataclass
class DiffChangeRefs:
    """Change directories a diff's FILE HEADERS point at, split by which tree they are in.

    The split is the whole fix for the shadowing bug. **Only a header under the active tree
    creates an obligation to verify**; a header under ``changes/archive/`` creates none,
    whether or not that directory still exists on disk.

    Ranking by which tree the header points into rather than by what each candidate *resolves*
    to is deliberate, and the alternative is worse in both directions. A candidate can resolve
    nowhere — an archive-*deletion* PR emits a header under ``changes/archive/<dated>/`` with
    nothing left on disk — and a resolve-based ranking has no correct slot for it: make
    "nowhere" fatal and the gate aborts on exactly the retirement/cleanup PRs this script was
    fixed to stop blocking; rank it below "archived" so another archived candidate can mask it
    and an unresolvable *active* name gets masked too, which is the shadowing bug one level
    down. Attribution by tree has no such state, because an archive-origin name never reaches
    :func:`locate_change`.
    """

    active_tree: list[str] = field(default_factory=list)
    archive_tree: list[str] = field(default_factory=list)


def classify_spectra_path(
    path: str, spec_roots: SpecRoots = _DEFAULT_SPEC_ROOTS
) -> tuple[str, str | None]:
    """將儲存庫相對路徑分類為啟用中、封存或非 Spectra 變更。"""
    segments = path.split("/")
    for root in spec_roots.directories:
        root_segments = [*Path(root).parts, "changes"]
        if segments[: len(root_segments)] != root_segments:
            continue
        remainder = segments[len(root_segments) :]
        if len(remainder) < 2:
            return ("none", None)
        if remainder[0] == _ARCHIVE_SEGMENT:
            if len(remainder) < 3 or not _VALID_CHANGE_SLUG_RE.fullmatch(remainder[1]):
                return ("none", None)
            return ("archive", remainder[1])
        if not _VALID_CHANGE_SLUG_RE.fullmatch(remainder[0]):
            return ("none", None)
        return ("active", remainder[0])
    return ("none", None)


def derive_change_refs(
    changes: list[PRFileChange], spec_roots: SpecRoots = _DEFAULT_SPEC_ROOTS
) -> DiffChangeRefs:
    """rename 保留舊／新路徑；copy 的來源未變，只對目的路徑產生驗證義務。"""
    refs = DiffChangeRefs()
    for change in changes:
        paths = (
            (change.new_path,) if change.status == "copied" else (change.old_path, change.new_path)
        )
        for path in paths:
            if path is None:
                continue
            tree, slug = classify_spectra_path(path, spec_roots)
            if tree == "active" and slug is not None and slug not in refs.active_tree:
                refs.active_tree.append(slug)
            elif tree == "archive" and slug is not None and slug not in refs.archive_tree:
                refs.archive_tree.append(slug)
    return refs


# 與 repository 的 lint_rule_evidence 一樣解碼 Git C-style 路徑，但 standalone plugin
# 不依賴未隨 plugin 發布的 scripts 模組。八進位代表原始位元組，不能逐字元解碼 UTF-8。
_GIT_C_ESCAPES = {
    "a": 7,
    "b": 8,
    "t": 9,
    "n": 10,
    "v": 11,
    "f": 12,
    "r": 13,
    '"': 34,
    "\\": 92,
}


def _unquote_git_path(raw: str) -> str:
    """還原 Git 引號與跳脫；格式錯誤時明確拒絕，不把不明路徑當成零命中。"""
    if not raw.startswith('"'):
        return raw
    if len(raw) < 2 or not raw.endswith('"'):
        raise ValueError(f"Git 路徑引號沒有正確結尾：{raw}")
    body = raw[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        if body[i] != "\\":
            out.extend(body[i].encode("utf-8", errors="surrogateescape"))
            i += 1
            continue
        i += 1
        if i >= len(body):
            raise ValueError(f"Git 路徑含未完成的跳脫：{raw}")
        escape = body[i]
        if escape in "01234567":
            digits = body[i : i + 3]
            if len(digits) != 3 or any(d not in "01234567" for d in digits):
                raise ValueError(f"Git 路徑含不完整的八進位跳脫：{raw}")
            value = int(digits, 8)
            if value > 255:
                raise ValueError(f"Git 路徑的八進位跳脫超出位元組範圍：{raw}")
            out.append(value)
            i += 3
        elif escape in _GIT_C_ESCAPES:
            out.append(_GIT_C_ESCAPES[escape])
            i += 1
        else:
            raise ValueError(f"Git 路徑含未知跳脫：{raw}")
    return out.decode("utf-8", errors="surrogateescape")


def _split_git_paths(header: str) -> tuple[str, str]:
    """以引號或相同兩側辨識標頭；rename 的不相同路徑由後續專用標頭覆寫。"""
    if header.startswith('"'):
        i = 1
        while i < len(header):
            if header[i] == "\\":
                i += 2
                continue
            if header[i] == '"':
                return (
                    _unquote_git_path(header[: i + 1])[2:],
                    _unquote_git_path(header[i + 1 :].lstrip(" "))[2:],
                )
            i += 1
        raise ValueError(f"Git 檔案標頭的引號沒有結尾：{header}")
    candidates = [i for i in range(len(header)) if header.startswith((" b/", ' "b/'), i)]
    if not candidates:
        raise ValueError(f"Git 檔案標頭缺少新路徑：{header}")
    pairs = [
        (_unquote_git_path(header[:i])[2:], _unquote_git_path(header[i + 1 :])[2:])
        for i in candidates
    ]
    return next((pair for pair in pairs if pair[0] == pair[1]), pairs[0])


def detect_change_refs_from_diff(
    diff_text: str, spec_roots: SpecRoots = _DEFAULT_SPEC_ROOTS
) -> DiffChangeRefs:
    """只讀 Git 區塊標頭與 rename/copy 路徑；hunk 正文中的假標頭不參與分類。"""
    changes: list[PRFileChange] = []
    current: PRFileChange | None = None
    in_header = False
    for line in diff_text.split("\n"):
        if line.startswith("diff --git "):
            old, new = _split_git_paths(line[len("diff --git ") :])
            current = PRFileChange("modified", old, new)
            changes.append(current)
            in_header = True
        elif line.startswith(("@@", "GIT binary patch", "Binary files ")):
            in_header = False
        elif in_header and current is not None:
            if line.startswith(("copy from ", "copy to ")):
                current.status = "copied"
            if line.startswith(("rename from ", "copy from ")):
                current.old_path = _unquote_git_path(line.split(" from ", 1)[1])
            elif line.startswith(("rename to ", "copy to ")):
                current.new_path = _unquote_git_path(line.split(" to ", 1)[1])
    return derive_change_refs(changes, spec_roots)


def detect_change_from_diff(diff_text: str, spec_roots: SpecRoots = _DEFAULT_SPEC_ROOTS) -> str:
    """Return the change slug this PR obliges the gate to verify, or "" if none.

    That is the first **active-tree** slug. A diff touching only archived material returns "",
    because archived work has nothing left to gate — see :class:`DiffChangeRefs`.
    """
    refs = detect_change_refs_from_diff(diff_text, spec_roots)
    return refs.active_tree[0] if refs.active_tree else ""


@dataclass
class ChangeLocation:
    """Where a change name resolves on disk: active, archived, or nowhere.

    The distinction is what separates "nothing to gate" from "the gate is broken".
    An archived change is finished work whose artifacts have moved out of the *active*
    ``openspec/changes/<name>/`` into ``openspec/changes/archive/<YYYY-MM-DD>-<name>/``
    (``archive`` is a child of ``changes/``, not a sibling); treating its absence from the
    active path as a fatal error blocks exactly the PRs most likely to name it — docs changes
    fixing trace paths and other retirement cleanup, which carry historical change names by
    their very nature and have no active change to verify at all.
    """

    active_dir: Path | None = None
    archived_dir: Path | None = None

    @property
    def is_active(self) -> bool:
        return self.active_dir is not None

    @property
    def is_archived_only(self) -> bool:
        return self.active_dir is None and self.archived_dir is not None


def probed_locations(change_name: str, spec_roots: SpecRoots = _DEFAULT_SPEC_ROOTS) -> list[str]:
    """Every location :func:`locate_change` looks at, in the same order, as display strings.

    Derived from the same constants as the lookup and kept adjacent to it so the fatal
    "not found" message cannot drift from what was actually searched. Listing only the two
    active roots was misleading in a specific way: an explicit ``--change`` can name a dated
    archive directory, which by construction never exists at an active root, so the message
    pointed at a path that could not have been there.
    """
    active = [f"{root}/changes/{change_name}/" for root in spec_roots.directories]
    archived = []
    for root in spec_roots.directories:
        archived.append(f"{root}/changes/{_ARCHIVE_SEGMENT}/{change_name}/")
        archived.append(f"{root}/changes/{_ARCHIVE_SEGMENT}/<YYYY-MM-DD>-{change_name}/")
    return active + archived


def locate_change(
    repo_root: Path, change_name: str, spec_roots: SpecRoots = _DEFAULT_SPEC_ROOTS
) -> ChangeLocation:
    """依設定與標準佈局查找 change；無效 slug／archive 容器不算 change。

    Active 優先於封存同名目錄，明確設定的 active 目錄優先於標準佈局。
    根目錄、active 或 archive 路徑逃出專案時拋出錯誤，不可當成已封存放行。

    Two archived spellings are accepted, because the name can arrive by two routes — neither
    of which is a prose mention: :func:`detect_change_refs_from_diff` reads only file headers,
    so a content line that merely names a path yields nothing.
    1. The **archiving PR's own rename header**, whose first path is still the active
       ``a/openspec/changes/<name>/``, so the bare ``<name>`` arrives and its directory is now
       ``archive/<YYYY-MM-DD>-<name>/``.
    2. An explicit ``--change <name>``, in either spelling, including the dated directory name
       verbatim.

    The date prefix is matched with ``fullmatch``, never a ``*-<name>`` glob and never a bare
    ``match``: the glob matches ``2026-01-01-bar-foo`` for the name ``foo``, and ``match``
    — anchored only at the start — matches ``2026-01-01-foo-extra``. Either would report an
    unrelated change as archived, exit 0, and silently skip a verification that should have
    run. An explicit ``^…$`` with ``re.match`` would be equally correct; ``fullmatch`` is
    preferred only because it puts both anchors in the call rather than half in the pattern.
    """
    if change_name == _ARCHIVE_SEGMENT or not _VALID_CHANGE_SLUG_RE.fullmatch(change_name):
        # archive 容器與無效 slug 都不能作為 change；明確 --change 會回報找不到目錄。
        return ChangeLocation()

    # 明確設定的 active 目錄不可借用舊根目錄的同名 plan；未設定時保留舊版的 plan 優先規則。
    active_dirs = [
        d
        for d in (repo_root / root / "changes" / change_name for root in spec_roots.directories)
        if d.is_dir()
    ]
    for candidate in active_dirs:
        if not candidate.resolve().is_relative_to(repo_root.resolve()):
            raise ValueError(f"change 目錄不可指向專案外：{candidate}")
    if spec_roots.configured is not None:
        configured_dir = repo_root / spec_roots.configured / "changes" / change_name
        if configured_dir in active_dirs:
            return ChangeLocation(active_dir=configured_dir)
    for candidate in active_dirs:
        if (candidate / _TESTPLAN_NAME).is_file():
            return ChangeLocation(active_dir=candidate)
    if active_dirs:
        return ChangeLocation(active_dir=active_dirs[0])

    dated_re = re.compile(_ARCHIVE_DATE_PREFIX_RE + re.escape(change_name))
    for root in spec_roots.directories:
        archive_root = repo_root / root / "changes" / _ARCHIVE_SEGMENT
        if not archive_root.resolve().is_relative_to(repo_root.resolve()):
            raise ValueError(f"archive 目錄不可指向專案外：{archive_root}")
        verbatim = archive_root / change_name
        if verbatim.is_dir():
            if not verbatim.resolve().is_relative_to(repo_root.resolve()):
                raise ValueError(f"archive change 不可指向專案外：{verbatim}")
            return ChangeLocation(archived_dir=verbatim)
        if not archive_root.is_dir():
            continue
        # sorted() so a repo that somehow holds two dated copies of one change picks
        # deterministically (oldest first) instead of following directory order.
        for entry in sorted(archive_root.iterdir()):
            if dated_re.fullmatch(entry.name) and entry.is_dir():
                if not entry.resolve().is_relative_to(repo_root.resolve()):
                    raise ValueError(f"archive change 不可指向專案外：{entry}")
                return ChangeLocation(archived_dir=entry)
    return ChangeLocation()


def parse_diff_test_functions(diff_text: str) -> list[TestFunction]:
    """Extract new/modified test functions and their spec traces from a PR diff."""
    functions: list[TestFunction] = []
    current_file = ""
    lines = diff_text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]

        # Track current file
        fhm = _FILE_HEADER_RE.match(line)
        if fhm:
            current_file = fhm.group(1)
            i += 1
            continue

        # New test function added
        fm = _TEST_FUNC_RE.match(line)
        if fm:
            func_name = fm.group(1)
            # Collect docstring — scan up to 50 lines after def to handle blank/setup lines
            docstring_lines: list[str] = []
            j = i + 1
            in_doc = False
            while j < min(i + 50, len(lines)):
                dl = lines[j]
                if _DOCSTRING_START_RE.match(dl):
                    in_doc = True
                if in_doc:
                    docstring_lines.append(dl.lstrip("+").strip())
                    # End of docstring: closing """ on same line or on subsequent line
                    if dl.count('"""') >= 2 or (len(docstring_lines) > 1 and '"""' in dl):
                        break
                elif _TEST_FUNC_RE.match(dl):
                    # Hit the next def — stop scanning this function's docstring
                    break
                j += 1
            docstring = " ".join(docstring_lines)
            trace_m = _SPEC_TRACE_RE.search(docstring)
            trace = trace_m.group(1) if trace_m else None
            functions.append(
                TestFunction(
                    name=func_name,
                    docstring=docstring,
                    filepath=current_file,
                    spec_trace=trace,
                )
            )
        i += 1
    return functions


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------


def analyze(
    tc_rows: list[TCRow],
    coverage_rows: list[CoverageRow],
    test_functions: list[TestFunction],
    slug_conflicts: list[tuple[str, str, str]] | None = None,
    seams: list[str] | None = None,
    tc_seams: dict[str, list[str]] | None = None,
) -> Findings:
    findings = Findings()
    slug_conflicts = slug_conflicts or []
    seams = seams or []
    tc_seams = tc_seams or {}

    # Build slug → TC-ID map
    slug_to_tc: dict[str, str] = {}
    for tc in tc_rows:
        slug_to_tc[tc.slug.lower()] = tc.tc_id

    # Check 1 (SHOULD): coverage table has "missing" or "partial" entries
    # where the PR modifies relevant paths — we flag all missing/partial as SHOULD
    for cov in coverage_rows:
        normalised = re.sub(r"[^a-z]", "", cov.status.lower())
        if any(term in normalised for term in _MISSING_STATUS_TERMS):
            slug = cov.slug
            tc_id = slug_to_tc.get(slug.lower(), "unknown TC")
            findings.should.append(
                f"scenario '{slug}' ({tc_id}) is marked '{cov.status}' in Coverage Analysis"
                f" but no test covering it was found in this PR"
            )

    # Check 2 (MUST): new test functions referencing a TC-ID but missing spec: trace
    slug_set_lower = {s.lower() for s in slug_to_tc}
    for fn in test_functions:
        if fn.spec_trace is None:
            # Check if name contains a slug keyword (heuristic)
            name_lower = fn.name.lower()
            # `s and ...` is load-bearing. A TC table with no Scenario Slug column
            # yields slug == "", and `"" in name_lower` is vacuously True, so an
            # unguarded empty slug matches every function name.
            #
            # Before the guard this was a DETERMINISTIC gate bypass, not a flake:
            # the old code used `next(...)`, which returns the first match, and
            # CPython special-cases `hash("") == 0` (verified across PYTHONHASHSEED
            # 0/1/42/9999/random), so "" always lands in slot 0 and is always iterated
            # first. `next` therefore returned "" ahead of any genuine slug, and ""
            # being falsy then suppressed the finding that slug should have raised --
            # on every run, for any plan containing one slug-less TC.
            #
            # `any` is used over `next` because existence is what this asks; with the
            # guard in place the two are behaviourally identical.
            matched_slug = any(s and s.replace("-", "_") in name_lower for s in slug_set_lower)
            tc_prefix_match = any(
                tc.tc_id.lower().replace("-", "_") in name_lower for tc in tc_rows
            )
            if matched_slug or tc_prefix_match:
                findings.must.append(
                    f"{fn.filepath}::{fn.name} appears to target a TC"
                    f" but its docstring is missing a `spec: <cap>#<slug>` traceability marker"
                )

    # Check 3 (SHOULD): a TC-ID defined twice with two different slugs is an authoring
    # error. De-duplication keeps one; without this the other vanishes silently.
    for tc_id, kept, dropped in slug_conflicts:
        findings.should.append(
            f"{tc_id} is defined with two different Scenario Slugs"
            f" ('{kept}' and '{dropped}'); only '{kept}' is used for traceability"
        )

    # Info: say when the gate is structurally unable to check. Check 2 matches tests
    # to TCs by slug, so a TC with no slug can never be matched, and reporting only
    # "0/N traced" reads as "nothing to do" rather than "not verified".
    #
    # INFO, not SHOULD: the most common table shape has no slug column at all, so a
    # SHOULD here would attach an Important finding to every such plan regardless of
    # the PR's quality -- describing the plan's shape, not a defect in the change.
    # That is alarm fatigue on the gate's own signal. Whether to escalate it is
    # tracked separately.
    slugless = sum(1 for tc in tc_rows if not tc.slug)
    if slugless:
        findings.info.append(
            f"{slugless}/{len(tc_rows)} TCs have no Scenario Slug; Check 2 cannot match"
            f" tests to them by name, so their traceability is UNVERIFIED (not clean)."
        )

    # Check 4 (SHOULD / INFO): Test Seams. Severity mirrors the slugless INFO above: a plan that
    # declares no seams is describing its SHAPE (every plan written before this check existed has
    # none), so it gets INFO -- a SHOULD would flag every older change regardless of quality.
    # Only a plan that declares seams and then maps a TC to an undeclared or empty seam is wrong.
    # "No declaration" must still be split in two: a plan whose TC tables carry NO Seam column is
    # an older plan (INFO), but one whose TC tables DO carry it opted into seams -- if its
    # declaration table is empty or was not recognised (header variant, an extra ID column), the
    # INFO branch would silently waive every TC mapping, so that is a SHOULD.
    declared = {_norm_seam(s) for s in seams}
    if not declared:
        if tc_seams:
            findings.should.append(
                f"{len(tc_seams)} TC(s) carry a Seam column, but no Test Seams declaration was"
                " recognised (needs a table with `Seam` and `Public interface` columns, no ID"
                " column, and at least one seam); their seams are unchecked"
            )
        else:
            findings.info.append(
                "testplan declares no Test Seams table; whether tests sit at agreed public"
                " interfaces is UNVERIFIED (not clean)."
            )
    else:
        for tc in tc_rows:
            if tc.tc_id not in tc_seams:
                continue
            named = list(dict.fromkeys(s for s in tc_seams[tc.tc_id] if s))
            if not named:
                findings.should.append(
                    f"{tc.tc_id} has an empty Seam cell; map it to a declared seam"
                )
                continue
            for seam in named:
                if seam not in declared:
                    findings.should.append(
                        f"{tc.tc_id} is mapped to seam '{seam}', which the Test Seams table does"
                        f" not declare (declared: {', '.join(sorted(declared))})"
                    )
            if len(named) > 1:
                findings.should.append(
                    f"{tc.tc_id} is mapped to different seams across tables"
                    f" ({', '.join(named)}); one TC tests at one seam"
                )
        unmapped = sum(1 for tc in tc_rows if tc.tc_id not in tc_seams)
        if unmapped:
            findings.info.append(
                f"{unmapped}/{len(tc_rows)} TCs sit in tables with no Seam column; their seam is"
                f" UNVERIFIED (add a `Seam` column to map them)."
            )

    # Info: coverage map summary
    total_tcs = len(tc_rows)
    traced = sum(1 for fn in test_functions if fn.spec_trace is not None)
    findings.info.append(f"Coverage map: {traced}/{total_tcs} TCs have `spec:` trace in this PR")

    return findings


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _run(args: list[str], timeout: int = 180) -> str:
    """Run a shell command and return stdout; exit 2 on failure."""
    try:
        result = subprocess.run(  # nosec B603
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as e:
        print(f"[FAIL] command not found: {args[0]}: {e}", file=sys.stderr)
        sys.exit(2)
    except subprocess.TimeoutExpired:
        print(
            f"[FAIL] {' '.join(args)} timed out after {timeout}s",
            file=sys.stderr,
        )
        sys.exit(2)
    if result.returncode != 0:
        print(
            f"[FAIL] {' '.join(args)} exited {result.returncode}: {result.stderr.strip()}",
            file=sys.stderr,
        )
        sys.exit(2)
    return result.stdout


def _run_json(args: list[str], timeout: int = 180) -> Any:
    """執行命令並解析 JSON 標準輸出，失敗時以狀態碼 2 結束。"""
    stdout = _run(args, timeout=timeout)
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as e:
        print(
            f"[FAIL] 無法解析 {' '.join(args)} 的 JSON 輸出：{e}",
            file=sys.stderr,
        )
        sys.exit(2)


def fetch_pr_metadata(pr: int) -> PRMetadata:
    """取得用於一致性驗證的 PR 中繼資料。"""
    data = _run_json(["gh", "pr", "view", str(pr), "--json", "baseRefOid,headRefOid,changedFiles"])
    if not isinstance(data, dict):
        print("[FAIL] PR 中繼資料不是 JSON 物件。", file=sys.stderr)
        sys.exit(2)
    base_oid = data.get("baseRefOid")
    head_oid = data.get("headRefOid")
    changed_file_count = data.get("changedFiles")
    if (
        not isinstance(base_oid, str)
        or not isinstance(head_oid, str)
        or type(changed_file_count) is not int
    ):
        print(
            "[FAIL] PR 中繼資料缺少有效的 baseRefOid、headRefOid 或 changedFiles。", file=sys.stderr
        )
        sys.exit(2)
    return PRMetadata(
        base_oid=base_oid,
        head_oid=head_oid,
        changed_file_count=changed_file_count,
    )


@lru_cache(maxsize=1)
def _get_repo_slug() -> str:
    """取得並快取目前儲存庫的 owner/name 識別字。"""
    slug = _run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"]).strip()
    if not slug:
        print("[FAIL] gh repo view 未回傳 repository 識別字。", file=sys.stderr)
        sys.exit(2)
    return slug


def fetch_pr_file_changes(pr: int) -> list[PRFileChange]:
    """取得並正規化 PR 的所有分頁檔案變更。"""
    slug = _get_repo_slug()
    pages = _run_json(
        [
            "gh",
            "api",
            f"repos/{slug}/pulls/{pr}/files?per_page=100",
            "--paginate",
            "--slurp",
        ]
    )
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        print("[FAIL] PR 檔案 API 未回傳預期的分頁 JSON 陣列。", file=sys.stderr)
        sys.exit(2)

    changes: list[PRFileChange] = []
    known_statuses = {"added", "removed", "renamed", "modified", "changed", "copied"}
    for page in pages:
        for record in page:
            if not isinstance(record, dict):
                print("[FAIL] PR 檔案 API 回傳非物件紀錄。", file=sys.stderr)
                sys.exit(2)
            status = record.get("status")
            if not isinstance(status, str) or status not in known_statuses:
                print(f"[FAIL] PR 檔案 API 回傳未知狀態：{status!r}。", file=sys.stderr)
                sys.exit(2)
            filename = record.get("filename")
            if not isinstance(filename, str):
                print("[FAIL] PR 檔案 API 紀錄缺少有效的 filename。", file=sys.stderr)
                sys.exit(2)

            if status == "renamed":
                previous_filename = record.get("previous_filename")
                if not isinstance(previous_filename, str):
                    print("[FAIL] renamed 檔案缺少有效的 previous_filename。", file=sys.stderr)
                    sys.exit(2)
                changes.append(
                    PRFileChange(status=status, old_path=previous_filename, new_path=filename)
                )
            elif status == "removed":
                changes.append(PRFileChange(status=status, old_path=filename, new_path=None))
            elif status == "added":
                changes.append(PRFileChange(status=status, old_path=None, new_path=filename))
            else:
                # copied/modified/changed: source unchanged, only destination matters
                changes.append(PRFileChange(status=status, old_path=filename, new_path=filename))
    return changes


# ---------------------------------------------------------------------------
# testplan trace（sdd plugin 的 check_testplan_trace.py）
# ---------------------------------------------------------------------------

_TRACE_CHECKER_REL = Path("scripts") / "check_testplan_trace.py"
_TRACE_LINE_RE = re.compile(r"^\[(?P<sev>FAIL|WARN)\] (?P<kind>[a-z-]+): (?P<rest>.*)$")
# 與 check_testplan_trace.py 的 _ENFORCED_RE 同一個宣告；只用來決定 WARN 彙總是 SHOULD 還是 INFO
_TRACE_ENFORCED_RE = re.compile(r"^(?:>\s*)?trace:\s*enforced\s*$", re.MULTILINE)


def locate_trace_checker(repo_root: Path, home: Path | None = None) -> Path | None:
    """找 sdd plugin 的 check_testplan_trace.py；找不到回傳 None（呼叫端必須 fail-closed）。

    dev-cycle 與 sdd 是分開安裝的 plugin，不能互相 import，所以以子程序呼叫。候選順序與
    spectra-amplifier 的「Plugin 資源路徑解析」相同：installed_plugins.json 記錄的生效版本，
    其次是 repo 內的 plugins/sdd（在 yibi-stack 源碼 repo 開發時）。每個候選都以
    「檔案讀得到」為準，不只檢查目錄存在。
    """
    home = home if home is not None else Path.home()
    candidates: list[Path] = []
    registry = home / ".claude" / "plugins" / "installed_plugins.json"
    try:
        data = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    entries = data.get("plugins", {}).get("sdd@yibi-stack", []) if isinstance(data, dict) else []
    for entry in entries if isinstance(entries, list) else []:
        install_path = entry.get("installPath") if isinstance(entry, dict) else None
        if isinstance(install_path, str) and install_path:
            candidates.append(Path(install_path) / _TRACE_CHECKER_REL)
    candidates.append(repo_root / "plugins" / "sdd" / _TRACE_CHECKER_REL)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


@dataclass
class TraceResult:
    """check_testplan_trace.py 的執行結果。"""

    returncode: int | None
    fails: list[str]
    warns: list[str]
    stderr: str


def run_trace_checker(checker: Path, repo_root: Path, change_dir: Path) -> TraceResult:
    """依實際啟用中的 change 路徑傳入精確 spec 根目錄，並拆出 FAIL／WARN 行。"""
    spec_root = change_dir.parent.parent.relative_to(repo_root).as_posix()
    try:
        proc = subprocess.run(  # nosec B603
            [
                sys.executable,
                str(checker),
                "--repo-root",
                str(repo_root),
                f"--openspec-dir={spec_root}",
                "--change",
                change_dir.name,
            ],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return TraceResult(None, [], [], f"無法執行 {checker}：{e}")
    fails: list[str] = []
    warns: list[str] = []
    for line in proc.stdout.splitlines():
        m = _TRACE_LINE_RE.match(line)
        if m is None:
            continue
        (fails if m.group("sev") == "FAIL" else warns).append(line)
    return TraceResult(proc.returncode, fails, warns, proc.stderr)


def apply_trace_result(findings: Findings, result: TraceResult, *, enforced: bool) -> str | None:
    """把 checker 結果併入 findings；回傳錯誤訊息代表呼叫端要 exit 2。

    FAIL 逐行成為 MUST。WARN 彙總成一筆（各 kind 的數量）：逐筆列出會把 review 的 final.md
    淹掉。enforced testplan 的彙總是 SHOULD；legacy testplan（未宣告 trace: enforced）只記
    INFO，比照同檔 Check 4 的判準，不追溯標記寫於本規則之前的 plan。exit 1 卻沒有任何 FAIL
    行、或 exit 0／1 以外的值，都不是可信的結果。
    """
    if result.returncode not in (0, 1):
        detail = result.stderr.strip() or "（沒有 stderr）"
        return f"check_testplan_trace.py 以 exit {result.returncode} 結束：{detail}"
    if result.returncode == 1 and not result.fails:
        return "check_testplan_trace.py 回傳 exit 1 但沒有任何 [FAIL] 行，結果不可信"
    for line in result.fails:
        findings.must.append(f"testplan trace {line}")
    if result.warns:
        counts: dict[str, int] = {}
        for line in result.warns:
            m = _TRACE_LINE_RE.match(line)
            kind = m.group("kind") if m else "unknown"
            counts[kind] = counts.get(kind, 0) + 1
        summary = ", ".join(f"{kind} {n}" for kind, n in sorted(counts.items()))
        message = (
            f"testplan trace: {len(result.warns)} WARN ({summary}) -- "
            "run check_testplan_trace.py --report --change <name> for the per-TC list"
        )
        (findings.should if enforced else findings.info).append(message)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Amplifier-verifier for /pr-cycle-deep")
    parser.add_argument("--pr", required=True, type=int, help="PR number")
    parser.add_argument(
        "--change",
        required=False,
        default="",
        help="Spectra change name (directory under the configured or supported spec roots)",
    )
    opts = parser.parse_args()

    # 先解析目前 checkout／worktree 根目錄，避免從子目錄執行時漏讀專案設定。
    repo_root = Path(_run(["git", "rev-parse", "--show-toplevel"]).strip())
    try:
        spec_roots = load_spec_roots(repo_root)
    except ValueError as exc:
        print(f"[FAIL] Spectra 設定錯誤：{exc}", file=sys.stderr)
        sys.exit(2)

    diff_text = ""
    if opts.change:
        candidates = [opts.change]
        diff_text = _run(["gh", "pr", "diff", str(opts.pr)])
    else:
        pre_meta = fetch_pr_metadata(opts.pr)
        file_changes = fetch_pr_file_changes(opts.pr)
        refs = derive_change_refs(file_changes, spec_roots)
        candidates = refs.active_tree
        if candidates:
            # 文字 diff 僅用於測試函式 docstring 的追溯分析。
            diff_text = _run(["gh", "pr", "diff", str(opts.pr)])

        post_meta = fetch_pr_metadata(opts.pr)
        if pre_meta != post_meta:
            print(
                "[FAIL] PR 在檔案掃描期間發生變更，請重新執行驗證。"
                f" 掃描前：{pre_meta}；掃描後：{post_meta}。",
                file=sys.stderr,
            )
            sys.exit(2)
        if len(file_changes) != pre_meta.changed_file_count:
            print(
                "[FAIL] PR 檔案 API 回傳數量與 changedFiles 不一致："
                f"取得 {len(file_changes)} 筆，預期 {pre_meta.changed_file_count} 筆。",
                file=sys.stderr,
            )
            sys.exit(2)
        checkout_head = _run(["git", "rev-parse", "HEAD"]).strip()
        if checkout_head != pre_meta.head_oid:
            print(
                "[FAIL] 目前 checkout 的 HEAD 與 PR headRefOid 不一致："
                f"本機 {checkout_head}，PR {pre_meta.head_oid}。",
                file=sys.stderr,
            )
            sys.exit(2)

        if not candidates:
            # No obligation to verify. Distinguish "touched archived material" from "touched no
            # change at all": both are exit 0, but a reader debugging a gate that passed needs
            # to know which one happened.
            if refs.archive_tree:
                print(
                    "no active spectra change: this PR touches only archived material"
                    f" ({', '.join(refs.archive_tree)})"
                )
            else:
                print("no spectra change")
            sys.exit(0)

    # Step 2 — resolve every candidate, then locate testplan.md
    try:
        resolved = [(name, locate_change(repo_root, name, spec_roots)) for name in candidates]
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[FAIL] 無法解析 Spectra change 目錄：{exc}", file=sys.stderr)
        sys.exit(2)

    # An ACTIVE candidate wins over an archived one regardless of position. Stopping at the
    # first candidate was a second shadowing bug, one layer below the first: the canonical
    # SDD PR archives one change and proposes another, the archived one arrives first (its
    # rename header's `a/` side is still the active path), and exiting 0 there left the
    # proposed change ungated.
    active = [(name, loc) for name, loc in resolved if loc.is_active]
    if not active:
        archived = [(name, loc) for name, loc in resolved if loc.is_archived_only]
        if len(archived) == len(resolved):
            # Every candidate is finished work: nothing to gate.
            described = ", ".join(
                f"'{name}' ({loc.archived_dir.relative_to(repo_root)})"
                for name, loc in archived
                if loc.archived_dir is not None
            )
            print(f"no active spectra change: exists only in the archive: {described}")
            sys.exit(0)
        # At least one candidate resolves NOWHERE. Report that one — an archived sibling must
        # not excuse it, or an unresolvable active name vanishes the same way.
        name = next(n for n, loc in resolved if not loc.is_active and not loc.is_archived_only)
        roots = " or ".join(probed_locations(name, spec_roots))
        print(
            f"[FAIL] no change directory found for '{name}'. Searched {roots}."
            f" If this name came from the PR diff, the change may have been renamed,"
            f" deleted rather than archived, or the local checkout may not be on the PR branch.",
            file=sys.stderr,
        )
        sys.exit(2)

    change_name, location = active[0]
    if len(active) > 1:
        # First-active-wins predates this script's archive awareness and is left as-is:
        # failing loud on several changes would block PRs that legitimately touch two, and
        # verifying all of them is a wider contract than this gate has. What is not
        # acceptable is doing it invisibly, so name every candidate and which one was used.
        print(
            f"[WARN] {len(active)} active change dirs in this diff"
            f" ({', '.join(name for name, _ in active)}); verifying only '{change_name}'",
            file=sys.stderr,
        )

    assert location.active_dir is not None  # nosec B101 — implied by is_active
    # 無條件印出解析到的 type：它決定本次 gate 放不放行，而值是作者自填、無交叉驗證的，
    # 只在豁免路徑才印會讓標錯類型的 change 在其他路徑完全看不出來。
    change_type = read_change_type(location.active_dir)
    print(f"[OK]   spectra change detected: {change_name} (type: {change_type or 'unknown'})")

    testplan_path = location.active_dir / _TESTPLAN_NAME
    if not testplan_path.is_file():
        if change_type in _TYPES_WITH_OPTIONAL_TESTPLAN:
            print(
                f"[WARN] {_TESTPLAN_NAME} not found for change '{change_name}'"
                f" (type '{change_type}' does not require one); skipping the TC traceability check."
            )
            sys.exit(0)
        if change_type in _TYPES_REQUIRING_TESTPLAN:
            type_note = f"type '{change_type}' requires a testplan"
        elif change_type is None:
            type_note = (
                f"no `type:` could be read from {_PROPOSAL_NAME} frontmatter;"
                " treated as requiring a testplan"
            )
        else:
            type_note = f"unrecognised type '{change_type}'; treated as requiring a testplan"
        print(
            f"[FAIL] {_TESTPLAN_NAME} not found for change '{change_name}' ({type_note})."
            f" Expected at {testplan_path.relative_to(repo_root)}",
            file=sys.stderr,
        )
        sys.exit(2)

    testplan_text = testplan_path.read_text(encoding="utf-8")

    # Step 3 — parse testplan
    slug_conflicts: list[tuple[str, str, str]] = []
    tc_rows = parse_tc_table(testplan_text, conflicts_out=slug_conflicts)
    if not tc_rows:
        # 同一張 type 表也要套在這裡，否則誘因是反的：不需要 testplan 的類型「刪掉檔案」可以放行，
        # 「附上一份 TC-ID 寫法不合解析器胃口的 testplan」反而整個中止 review。
        if change_type in _TYPES_WITH_OPTIONAL_TESTPLAN:
            print(
                f"[WARN] {_TESTPLAN_NAME} at {testplan_path} contains no parsable TC table"
                f" (type '{change_type}' does not require one); skipping the TC traceability check."
            )
            sys.exit(0)
        print(
            f"[FAIL] testplan.md at {testplan_path} contains no TC table"
            f" (expected a table with an ID column header, e.g. 'TC-ID').",
            file=sys.stderr,
        )
        sys.exit(2)

    coverage_rows = parse_coverage_table(testplan_text)

    print(f"[OK]   parsed {len(tc_rows)} TCs, {len(coverage_rows)} coverage rows")

    # Step 4 — parse diff
    test_functions = parse_diff_test_functions(diff_text)
    print(f"[OK]   found {len(test_functions)} new test function(s) in PR diff")

    # Step 5 — analyze
    findings = analyze(
        tc_rows,
        coverage_rows,
        test_functions,
        slug_conflicts=slug_conflicts,
        seams=parse_seams(testplan_text),
        tc_seams=parse_tc_seams(testplan_text),
    )

    # Step 5b — testplan trace（sdd plugin 的 checker；找不到或設定錯誤一律 fail-closed）
    checker = locate_trace_checker(repo_root)
    if checker is None:
        print(
            "[FAIL] 找不到 sdd plugin 的 check_testplan_trace.py；spectra change 無法做 testplan"
            " 追溯檢查。請執行 claude plugin install sdd@yibi-stack",
            file=sys.stderr,
        )
        sys.exit(2)
    trace_error = apply_trace_result(
        findings,
        run_trace_checker(checker, repo_root, location.active_dir),
        enforced=bool(_TRACE_ENFORCED_RE.search(testplan_text)),
    )
    if trace_error is not None:
        print(f"[FAIL] {trace_error}", file=sys.stderr)
        sys.exit(2)

    # Step 6 — report
    print()
    print("=== Amplifier-Verifier Report ===")
    if findings.is_empty():
        print("[OK]   No issues found.")
    else:
        for msg in findings.must:
            print(f"[MUST]   {msg}")
        for msg in findings.should:
            print(f"[SHOULD] {msg}")
        for msg in findings.info:
            print(f"[INFO]   {msg}")

    if findings.has_blocking():
        print()
        print(
            "[FAIL] MUST findings present — fix before merge"
            " (add `spec: <cap>#<slug>` to affected test docstrings)."
        )
        sys.exit(1)

    if findings.should:
        print()
        print("[WARN] SHOULD findings present — document reason in PR description if deferring.")
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()

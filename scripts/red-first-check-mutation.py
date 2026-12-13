#!/usr/bin/env python3
"""red-first-check.py 的 mutation test：證明 self-test 守得住從入口到判定的每一層。

移植說明：本檔自 `heyu-ai/yibi-story-engine` 的同名腳本移植（該檔又移植自 `heyu-ai/yibi-mvp@f15e3262a`）。
判定邏輯的 mutant 保留原編號（M1–M62、M83），anchor 依 ruff format 後的程式碼重寫；只服務 story-engine
特定 stack 的 mutant 刪除：engine／根目錄 scripts/ 的路徑 pattern（M36、M38、M39、M41、M44）、
engine/scripts 專用的豁免提示與措辭（M42、M46）、lab-web／vitest（M48–M53、M56–M59、M61、M63–M67、M91）、
scripts stack 的 best_effort（M68–M82、M84–M90）——這些程式碼在 yibi-stack 版的 checker 已經不存在。
yibi-stack 的 stack 對應另以 Y1–Y15 守。下文 M 編號旁的 issue、PR 編號都指 yibi-mvp。

每個 mutant 只改一處；anchor 必須恰好命中一次，否則 [FAIL]（避免 mutation 靜默沒套上）。
mutant 寫進暫存目錄執行 `--self-test`，self-test 必須轉紅（KILLED）。任何 SURVIVED 即 exit 1。

**先跑未突變版本的 self-test，必須通過**（yibi-mvp PR #2017 R1 I2）：少了這一步，在沒有 pytest 的環境下
self-test 每次都會失敗，於是每個 mutant 都「被殺」——全 KILLED 的綠燈，其實只是環境壞了。

層次對照（mutation 不可只集中在 self-test 已呼叫的函式）：
入口 main（M1、M2）→ 標題解析（M3）→ 豁免解析（M4–M6）→ 變更解析（M7、M8）→ stack 分類
（M10）→ 沒有測試可跑的早退（M11）→ 乾淨度檢查（M12、M13、Y15）→ 隔離（M14、M15）→
HEAD 對照（M16）→ 換成 base（M17、Y14）→ 工具失敗與逾時（M18、M19）→ 結果分類（M20、M24、Y13）→
弱紅燈列出測試檔（M25）→ SIGTERM（M26）→ R2 修正：還原不寫穿 symlink（M27–M29）、
暫存 worktree 建立與清理（M30–M32）、殺整個 process group（M33–M35）→ 只改不支援位置時印 [WARN] 而非
[SKIP]、並印機讀標記（M37、M83）、混合 PR 仍逐檔印 [WARN]（M43）→ refactor 一律指出沒有 Diff Coverage
（M40），且只對 refactor／perf 印（M45）、列出每一個檔（M47）→ 先安裝依賴且失敗時擋下（M54、M55）、
setup 在暫存 worktree 執行（M60）、測試檔引數真的傳給測試工具（M62）→ yibi-stack 的 stack 對應：
產品碼 pattern（Y1–Y6）、測試 pattern 與 testpaths（Y7–Y9）、不支援清單（Y10、Y11）、root 為 repo
根目錄時的路徑處理（Y12、Y15）。

執行：`make red-first-check-mutation`（`uv run` 提供 pytest，跑全部 mutant，不在 `make ci` 內）。
`--shard i/n` 只跑第 i 片，可平行分開跑；分片選取本身由 `--check-shards` 驗證（不跑 mutant）。
`--check-shards` 先以子程序走 `main()` 餵三個已知壞的 selector，必須各自 exit 1 且命中預期那一類
`[FAIL]`，才檢查真正的 `select_shard`。內部對照碰不到入口或尾端短路，那部分由
`scripts/tests/test_red_first_check_shards.py`（pytest 收集，`make ci` 會跑）從外部把真正的
`select_shard` 換壞後確認 exit 1。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import io
import os
import pathlib
import re
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE / "red-first-check.py"

MUTANTS = [
    (
        "M1 main 入口短路 return 0",
        "    expect = a.expect\n",
        "    return 0\n    expect = a.expect\n",
    ),
    (
        "M2 未預期例外改回 exit 1",
        '        print("[FAIL] red-first-check 發生未預期的錯誤，無法判定", file=sys.stderr)\n        return 2\n',
        '        print("[FAIL] red-first-check 發生未預期的錯誤，無法判定", file=sys.stderr)\n        return 1\n',
    ),
    ("M3 標題解析永遠 red", "    t = m.group(1)\n", '    return "red"\n    t = m.group(1)\n'),
    (
        "M4 豁免解析永遠 None",
        "    reasons = [r.strip() for r in EXEMPT_RE.findall(body)]\n",
        "    return None\n    reasons = [r.strip() for r in EXEMPT_RE.findall(body)]\n",
    ),
    (
        "M5 豁免 regex 拿掉行首錨點",
        'EXEMPT_RE = re.compile(r"^[ \\t]*Red-first-exempt:',
        'EXEMPT_RE = re.compile(r".*?Red-first-exempt:',
    ),
    (
        "M6 豁免理由不 strip（全形空白算理由）",
        "    reasons = [r.strip() for r in EXEMPT_RE.findall(body)]\n",
        "    reasons = [r.strip(' \\t') for r in EXEMPT_RE.findall(body)]\n",
    ),
    (
        "M7 不加 -z（非 ASCII 路徑被加引號）",
        '    out = git(repo, "diff", "--name-status", "-z", "-M", f"{base}...HEAD")\n',
        '    out = git(repo, "diff", "--name-status", "-M", f"{base}...HEAD").replace("\\n", "\\0").replace("\\t", "\\0")\n',
    ),
    (
        "M8 改名當成新增（不還原舊路徑）",
        '                    "R" if status == "R" else "A",\n                    tokens[i + 2],\n'
        '                    tokens[i + 1] if status == "R" else None,\n',
        '                    "A",\n                    tokens[i + 2],\n                    None,\n',
    ),
    (
        "M10 生產 stacks 被換成空清單",
        "        return check(repo, a.base, expect, stacks or default_stacks(), logdir, a.timeout)\n",
        "        return check(repo, a.base, expect, stacks or [], logdir, a.timeout)\n",
    ),
    (
        "M11 拿掉沒有測試可跑的早退",
        "    if not runnable:\n        # 不跑任何測試",
        "    if False:\n        # 不跑任何測試",
    ),
    ("M12 乾淨度檢查 no-op", "    if dirty.strip():\n", "    if False:\n"),
    (
        "M13 乾淨度檢查只看產品碼路徑",
        '    dirty = git(repo, "status", "--porcelain", "--", *roots)\n',
        '    dirty = git(repo, "status", "--porcelain", "--", *[c.path for n in runnable for c in plan.prod[n]])\n',
    ),
    (
        "M14 隔離失效（直接在使用者工作樹跑）",
        "        return self.path\n",
        "        return self.repo\n",
    ),
    (
        "M15 暫存 worktree 不清理",
        '清理期間忽略 SIGTERM。"""\n',
        '清理期間忽略 SIGTERM。"""\n        return None\n',
    ),
    (
        "M16 HEAD 對照短路",
        "                rc = run_tests(tree, by_name[name], tests, log, timeout)\n                if rc != 0:\n",
        "                rc = run_tests(tree, by_name[name], tests, log, timeout)\n                rc = 0\n"
        "                if rc != 0:\n",
    ),
    (
        "M17 換成 base no-op",
        "    for c in changes:\n        dst = _inside(tree, tree / c.path)\n",
        "    return\n    for c in changes:\n        dst = _inside(tree, tree / c.path)\n",
    ),
    (
        "M18 找不到工具時不接住",
        "        except FileNotFoundError:\n",
        "        except ZeroDivisionError:\n",
    ),
    (
        "M19 不設 timeout",
        "            return p.wait(timeout=timeout)\n",
        "            return p.wait()\n",
    ),
    (
        "M20 pytest 所有非 0 都當紅燈",
        '        return {1: "red", 2: "weak"}.get(rc, "error")\n',
        '        return {2: "weak"}.get(rc, "red")\n',
    ),
    ("M24 error 分類不擋", '        if kind == "error":\n', "        if False:\n"),
    ("M25 弱紅燈不列出測試檔", "的：{', '.join(tests)}\"", '的"'),
    (
        "M26 不處理 SIGTERM",
        "    old_handler = signal.signal(signal.SIGTERM, _on_term)\n",
        "    old_handler = signal.getsignal(signal.SIGTERM)\n",
    ),
    (
        "M27 還原前不先刪 HEAD 端路徑（沿 symlink 寫穿）",
        "        if dst.is_symlink() or dst.is_file():\n            dst.unlink()\n",
        "        pass\n",
    ),
    ("M28 base 的 symlink 還原成一般檔", '        if mode == "120000":\n', "        if False:\n"),
    (
        "M29 父目錄防線 no-op",
        "    if not parent.is_relative_to(tree.resolve()):\n",
        "    if False:\n",
    ),
    (
        "M30 __enter__ 失敗不自己清理",
        "        except BaseException:\n            self._cleanup()\n            raise\n",
        "        except BaseException:\n            raise\n",
    ),
    (
        "M31 只用一個 --force（刪不掉 locked worktree）",
        '                    "--force",\n                    "--force",\n                    str(self.path),\n',
        '                    "--force",\n                    str(self.path),\n',
    ),
    ("M32 清理失敗靜默", "        if leftover and exc_type is None:\n", "        if False:\n"),
    (
        "M33 測試程序不自成 process group",
        "                env=env,\n                start_new_session=True,\n",
        "                env=env,\n",
    ),
    (
        "M34 逾時只殺直接子程序",
        "        except subprocess.TimeoutExpired:\n            _kill_group(p)\n",
        "        except subprocess.TimeoutExpired:\n            p.kill()\n            p.wait()\n",
    ),
    (
        "M35 SIGTERM 時不殺測試程序",
        "            _kill_group(p)  # SIGTERM",
        "            pass  # SIGTERM",
    ),
    (
        "M37 只改不支援位置時併回 [SKIP]",
        "        if plan.unsupported:\n            # 與「PR 真的沒有產品碼」分開",
        "        if False:\n            # 與「PR 真的沒有產品碼」分開",
    ),
    (
        "M40 refactor 不印「沒有 Diff Coverage」的 WARN",
        '        if expect == "green":\n',
        "        if False:\n",
    ),
    (
        "M43 逐檔 WARN 改回安靜的 SKIP",
        'print(f"[WARN] 檢查器不支援的目錄，未檢查：{p}")',
        'print(f"[SKIP] unsupported stack，未檢查：{p}")',
    ),
    (
        "M45 Diff Coverage WARN 在 feat／fix 也印",
        '        if expect == "green":\n',
        "        if True:\n",
    ),
    (
        "M47 Diff Coverage WARN 只列第一個檔",
        "{', '.join(c.path for c in changes)}\"",
        '{changes[0].path}"',
    ),
    (
        "M54 setup 不執行",
        "                if not st.setup:\n                    continue\n",
        "                continue\n",
    ),
    ("M55 setup 失敗不擋", "if setup_rc != 0:", "if False:"),
    (
        "M60 setup 在使用者 repo 執行（不是暫存 worktree）",
        "                setup_rc = run_in_tree(\n                    tree, st,",
        "                setup_rc = run_in_tree(\n                    repo, st,",
    ),
    (
        "M62 測試檔引數沒有傳給測試工具",
        "st.cmd + [_rel(st, t) for t in tests]",
        "st.cmd",
    ),
    ("M83 只改不支援位置時沒印機讀標記", "            print(UNCHECKED_MARKER)\n", ""),
    # ---- yibi-stack 的 stack 對應（取代 story-engine 的 M36、M38、M39、M41、M44、M48–M53、M59、M63–M91）
    (
        "Y1 產品碼 pattern 不排除 tests/ 目錄",
        'r"^(?!(.*/)?tests/)(?!(.*/)?(test_[^/]*|[^/]*_test)\\.py$)"',
        'r"^(?!(.*/)?(test_[^/]*|[^/]*_test)\\.py$)"',
    ),
    (
        "Y2 產品碼 pattern 不排除 test_*.py／*_test.py 檔名",
        'r"^(?!(.*/)?tests/)(?!(.*/)?(test_[^/]*|[^/]*_test)\\.py$)"',
        'r"^(?!(.*/)?tests/)"',
    ),
    (
        "Y3 產品碼 pattern 漏掉 .sh",
        '                + PROD_ROOTS\n                + r".*\\.(py|sh)$"',
        '                + PROD_ROOTS\n                + r".*\\.py$"',
    ),
    (
        "Y4 PROD_ROOTS 漏掉 plugins/**/scripts",
        r'|\.claude/hooks|plugins/(.*/)?scripts)/"',
        r'|\.claude/hooks)/"',
    ),
    (
        "Y5 PROD_ROOTS 漏掉 .claude/hooks",
        r"|commands/scripts|\.claude/hooks|plugins",
        r"|commands/scripts|plugins",
    ),
    ("Y6 PROD_ROOTS 漏掉 tasks", 'PROD_ROOTS = r"(tasks|scripts|', 'PROD_ROOTS = r"(scripts|'),
    ("Y7 TESTPATHS 漏掉 tasks", 'TESTPATHS = (\n    "tasks",\n', "TESTPATHS = (\n"),
    (
        "Y8 測試 pattern 不限 testpaths（testpaths 外的 tests/ 也拿去跑）",
        '                + "|".join(re.escape(p) for p in TESTPATHS)\n',
        '                + ".*"\n',
    ),
    (
        "Y9 測試 pattern 漏掉 *_test.py",
        '+ r")/(.*/)?(test_[^/]*|[^/]*_test)\\.py$"',
        '+ r")/(.*/)?test_[^/]*\\.py$"',
    ),
    (
        "Y10 不支援清單不排除 tests/ 目錄",
        'UNSUPPORTED = re.compile(r"^(?!(.*/)?tests/)(?!"',
        'UNSUPPORTED = re.compile(r"^(?!"',
    ),
    (
        "Y11 不支援清單不排除產品碼根目錄（支援的檔也逐檔 WARN）",
        '(?!" + PROD_ROOTS + r").*\\.(py|sh)$")',
        '" + r".*\\.(py|sh)$")',
    ),
    (
        "Y12 root 為空字串時仍切掉開頭字元",
        "    return path[len(st.root) + 1 :] if st.root else path\n",
        "    return path[len(st.root) + 1 :]\n",
    ),
    ("Y13 classify 認不得 pytest stack", '    if stack == "pytest":', '    if stack == "engine":'),
    (
        "Y14 還原 base 的 100755 檔時不補執行權限",
        "                dst.chmod(0o755)\n",
        "                pass\n",
    ),
    (
        "Y15 乾淨度檢查把空字串 root 直接當 pathspec（git 拒絕空 pathspec）",
        '    roots = [by_name[n].root or "." for n in runnable]\n',
        "    roots = [by_name[n].root for n in runnable]\n",
    ),
]


def run_selftest(path: pathlib.Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(path), "--self-test"], capture_output=True, text=True
    )


def select_shard(mutants: list, spec: str | None) -> list:
    if spec is None:
        return list(mutants)
    m = re.fullmatch(r"(\d+)/(\d+)", spec)
    if not m or int(m.group(2)) < 1 or int(m.group(1)) >= int(m.group(2)):
        print(f"[FAIL] --shard 必須是 i/n 且 0 <= i < n，收到 {spec!r}", file=sys.stderr)
        raise SystemExit(2)
    i, n = int(m.group(1)), int(m.group(2))
    shards = [mutants[k::n] for k in range(n)]
    return shards[i]


def _bad_always_first(mutants: list, spec: str | None) -> list:
    if spec is None:
        return list(mutants)
    n = int(spec.split("/")[1])
    return mutants[0::n]


def _bad_drop_remainder(mutants: list, spec: str | None) -> list:
    if spec is None:
        return list(mutants)
    i, n = (int(x) for x in spec.split("/"))
    usable = mutants[: len(mutants) - len(mutants) % n]
    return usable[i::n]


def _bad_only_at_control_n(mutants: list, spec: str | None) -> list:
    if spec is None:
        return list(mutants)
    i, n = (int(x) for x in spec.split("/"))
    return mutants[0::n] if n == CONTROL_N else mutants[i::n]


BAD_SELECTORS = {
    "always-first": (_bad_always_first, "重疊"),
    "drop-remainder": (_bad_drop_remainder, "聯集不等於全部"),
    "only-at-control-n": (_bad_only_at_control_n, "重疊"),
}
SYNTHETIC = [(f"S{k}", "", "") for k in range(7)]
BASE_NS = (1, 2, 3)
CONTROL_N = 4


def check_shards(mutants: list, selector=select_shard, ns: tuple[int, ...] = BASE_NS) -> int:
    failures: list[str] = []
    labels = [x[0] for x in mutants]
    if len(set(labels)) != len(labels):
        failures.append("MUTANTS 的 label 有重複，無法以 label 判定分片")
    if sorted(x[0] for x in selector(mutants, None)) != sorted(labels):
        failures.append("不給 --shard 時沒有回傳全部 mutant")
    for n in ns:
        slices = [[x[0] for x in selector(mutants, f"{i}/{n}")] for i in range(n)]
        for i, s in enumerate(slices):
            if not s:
                failures.append(f"--shard {i}/{n} 是空的")
        union = [lab for s in slices for lab in s]
        if sorted(union) != sorted(labels):
            failures.append(
                f"n={n} 各片的聯集不等於全部 mutant（聯集 {len(union)} 個，全部 {len(labels)} 個）"
            )
        for a in range(n):
            for b in range(a + 1, n):
                overlap = set(slices[a]) & set(slices[b])
                if overlap:
                    failures.append(f"--shard {a}/{n} 與 {b}/{n} 重疊 {len(overlap)} 個 mutant")
    for spec in ("2/2", "0/0", "x", "-1/2") if selector is select_shard else ():
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                selector(mutants, spec)
        except SystemExit as e:
            if e.code != 2:
                failures.append(f"--shard {spec!r} 回 exit {e.code}，必須是 2")
        else:
            failures.append(f"--shard {spec!r} 沒有被拒絕（必須 exit 2）")
    for f in failures:
        print(f"[FAIL] check-shards: {f}")
    if failures:
        print(f"check-shards: FAIL ({len(failures)})")
        raise SystemExit(1)
    print(
        f"check-shards: PASS（{len(labels)} 個 mutant，n={'、'.join(map(str, ns))} 的分片聯集等於全部且互不重疊）"
    )
    return 0


def check_shards_with_controls(ns: tuple[int, ...]) -> int:
    for name, (_, expect) in BAD_SELECTORS.items():
        r = subprocess.run(
            [
                sys.executable,
                str(pathlib.Path(__file__).resolve()),
                "--check-shards",
                "--shard",
                f"0/{CONTROL_N}",
                "--negative-control",
                name,
            ],
            capture_output=True,
            text=True,
        )
        fails = [line for line in r.stdout.splitlines() if line.startswith("[FAIL] check-shards:")]
        if r.returncode != 1 or not any(expect in line for line in fails):
            print(
                f"[FAIL] check-shards 的負向對照 {name} 沒有被抓到（rc={r.returncode}，必須是 1 且 [FAIL] 含"
                f"「{expect}」）——分片檢查本身失效，PASS 沒有資訊量\n{r.stdout[-1500:]}{r.stderr[-800:]}"
            )
            raise SystemExit(1)
        print(f"[OK] check-shards 的負向對照 {name} 被抓到（rc=1，{expect}）")
    return check_shards(MUTANTS, select_shard, ns)


def main() -> int:
    ap = argparse.ArgumentParser(description="red-first-check.py 的 mutation test")
    ap.add_argument("--shard", help="只跑第 i 片（i/n，0 起算），供 CI 平行執行；不給時跑全部")
    ap.add_argument(
        "--check-shards",
        action="store_true",
        help="只驗證分片選取（不跑 mutant），CI 在每一片執行 mutation 前先跑；"
        "同時給 --shard i/n 時，n 也納入檢查",
    )
    ap.add_argument("--negative-control", choices=sorted(BAD_SELECTORS), help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.negative_control and not args.check_shards:
        ap.error("--negative-control 只能與 --check-shards 一起用")
    if args.check_shards:
        ns = BASE_NS
        if args.shard is not None:
            select_shard(MUTANTS, args.shard)
            ns = tuple(sorted(set(BASE_NS) | {int(args.shard.split("/")[1])}))
        if args.negative_control:
            return check_shards(SYNTHETIC, BAD_SELECTORS[args.negative_control][0], ns)
        return check_shards_with_controls(ns)
    selected = select_shard(MUTANTS, args.shard)
    print(f"[INFO] 本次執行 {len(selected)}／{len(MUTANTS)} 個 mutant")
    if not selected:
        print("[FAIL] 這一片沒有任何 mutant，結果沒有資訊量", file=sys.stderr)
        return 2
    orig = SRC.read_text()
    baseline = run_selftest(SRC)
    if baseline.returncode != 0:
        print(
            f"[FAIL] 未突變版本的 self-test 沒過（rc={baseline.returncode}）——環境有問題（例如缺 pytest），"
            f"此時每個 mutant 都會「被殺」，結果沒有資訊量\n{baseline.stdout[-1500:]}{baseline.stderr[-800:]}"
        )
        return 2
    print("[OK] 未突變版本的 self-test 通過")
    for label, anchor, _ in MUTANTS:
        n = orig.count(anchor)
        if n != 1:
            print(
                f"[FAIL] {label}: anchor 命中 {n} 次（必須恰好 1 次）——mutant 沒套上，結果沒有資訊量"
            )
            return 2

    def run_one(mutant: tuple[str, str, str]) -> tuple[str, subprocess.CompletedProcess]:
        label, anchor, repl = mutant
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / SRC.name
            p.write_text(orig.replace(anchor, repl))
            return label, run_selftest(p)

    workers = min(8, os.cpu_count() or 2)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(run_one, selected))
    survived = []
    for label, r in results:
        if r.returncode not in (0, 1):
            print(f"[FAIL] {label}: self-test 非預期 rc={r.returncode}\n{r.stderr[-2000:]}")
            return 2
        killed = r.returncode == 1
        failing = sum(1 for line in r.stdout.splitlines() if line.startswith("[FAIL] self-test"))
        print(f"{'KILLED  ' if killed else 'SURVIVED'} {label}: failing_cases={failing}")
        if not killed:
            survived.append(label)
    print("\nmutation: ALL KILLED" if not survived else f"\nmutation: SURVIVED {survived}")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())

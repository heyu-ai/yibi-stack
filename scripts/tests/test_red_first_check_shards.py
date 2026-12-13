#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys
import tempfile

SRC = pathlib.Path(__file__).resolve().parents[1] / "red-first-check-mutation.py"
ANCHOR = "    return shards[i]\n"
EXPECTED_MUTANTS = 56

BROKEN = [
    ("永遠回第 0 片", "    return shards[0]\n", ["--check-shards", "--shard", "0/2"], "重疊"),
    (
        "丟掉除不盡的尾巴",
        "    return mutants[: len(mutants) - len(mutants) % n][i::n]\n",
        ["--check-shards", "--shard", "0/{indivisible}"],
        "聯集不等於全部",
    ),
    (
        "只在 n=4 選錯片（matrix 擴成 4 片）",
        "    return shards[0] if n == 4 else shards[i]\n",
        ["--check-shards", "--shard", "3/4"],
        "重疊",
    ),
]


def run(path: pathlib.Path, argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(path), *argv], capture_output=True, text=True)


def main() -> int:
    orig = SRC.read_text()
    base = run(SRC, ["--check-shards", "--shard", "0/2"])
    if base.returncode != 0 or "check-shards: PASS" not in base.stdout:
        print(
            f"[FAIL] 未突變版本的 --check-shards 沒有通過（rc={base.returncode}），以下對照沒有資訊量\n"
            f"{base.stdout[-1500:]}{base.stderr[-800:]}"
        )
        return 1
    print("[OK] 未突變版本的 --check-shards 通過")
    n = orig.count(ANCHOR)
    if n != 1:
        print(
            f"[FAIL] select_shard 的 anchor 命中 {n} 次（必須恰好 1 次）——壞切法沒套上，對照沒有資訊量"
        )
        return 1
    spec = importlib.util.spec_from_file_location("red_first_check_mutation", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    count = len(mod.MUTANTS)
    if count != EXPECTED_MUTANTS:
        print(
            f"[FAIL] MUTANTS 有 {count} 個，預期 {EXPECTED_MUTANTS} 個。確實要增刪 mutant 時，"
            f"刻意更新本檔的 EXPECTED_MUTANTS；否則是 mutant 清單被誤改"
        )
        return 1
    print(f"[OK] MUTANTS 共 {count} 個，等於 EXPECTED_MUTANTS")
    indivisible = next((k for k in range(2, count) if count % k), None)
    if indivisible is None:
        print(f"[FAIL] 找不到讓 {count} 個 mutant 除不盡的 n，丟尾巴的對照無法成立")
        return 1
    failed = []
    for label, repl, argv, expect in BROKEN:
        argv = [a.format(indivisible=indivisible) for a in argv]
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / SRC.name
            p.write_text(orig.replace(ANCHOR, repl))
            r = run(p, argv)
        fails = [line for line in r.stdout.splitlines() if line.startswith("[FAIL] check-shards:")]
        if r.returncode == 1 and any(expect in line for line in fails):
            print(f"[OK] {label}: exit 1，[FAIL] 含「{expect}」")
        else:
            print(
                f"[FAIL] {label}: --check-shards 沒有抓到選錯片（rc={r.returncode}，必須是 1 且 [FAIL] 含"
                f"「{expect}」）\n{r.stdout[-1500:]}{r.stderr[-800:]}"
            )
            failed.append(label)
    print(
        "\ncheck-shards 外部對照: PASS" if not failed else f"\ncheck-shards 外部對照: FAIL {failed}"
    )
    return 1 if failed else 0


def test_check_shards_external_controls() -> None:
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())

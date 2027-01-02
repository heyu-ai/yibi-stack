"""`plugins/harness/hooks/block-piped-push-gate.py` 的行為測試。

兩層：`test_hook_verdict` 以真實 payload 跑 hook；`test_verdict_matches_real_shell` 用假的
gate／git／make／pre-commit 在真的 shell 執行同一串指令（gate 一律失敗），確認「hook 擋下」
等於「push／commit 真的會在 gate 失敗時執行」。複合構造（`UNCHECKED_*`）hook 只提醒，
真的 shell 那層仍然驗證它們各自會不會 push。

事故來源：heyu-ai/yibi-story-engine PR #230、heyu-ai/yibi-firmware PR #323。
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK = Path(
    os.environ.get("PIPED_PUSH_GATE_SCRIPT")
    or REPO_ROOT / "plugins/harness/hooks/block-piped-push-gate.py"
)

GATE = "bash preflight-pr-push.sh 230 abc123"
PUSH = "git push origin feat:feat"

BLOCK = {
    # 事故
    "story-engine-230": f'{GATE} 2>&1 | grep -E "^\\[" && {PUSH}',
    "firmware-323": f'{GATE} | grep -E "^\\[" && git push',
    # 管線變體
    "tail": f"{GATE} | tail -5 && {PUSH}",
    "pipe-stderr": f"{GATE} |& cat && {PUSH}",
    "multiline-pipe": f"{GATE} |\n  tail -5 &&\n  {PUSH}",
    "continuation": f"{GATE} 2>&1 \\\n  | tail -5 \\\n  && {PUSH}",
    "tee": f"{GATE} | tee gate.log && {PUSH}",
    "direct-exec": f"./preflight-pr-push.sh 1 a | tail -1 && {PUSH}",
    "quoted-path": f'bash "$PWD/preflight-pr-push.sh" 1 a | tail -1 && {PUSH}',
    "env-prefix": f"GH_REPO=o/r {GATE} | tail -1 && {PUSH}",
    "git-dash-c": f"{GATE} | tail -1 && git -c core.x=1 -C . push",
    "commit": f"{GATE} | tail -1 && git commit -m 'x'",
    # exit status 被丟掉
    "semicolon": f"{GATE}; {PUSH}",
    "newline": f"{GATE}\n{PUSH}",
    "pipe-then-semicolon": f"{GATE} | tail -3; {PUSH}",
    "or-true": f"{GATE} || true; {PUSH}",
    "or-true-and": f"{GATE} || true && {PUSH}",
    "or-echo": f"{GATE} || echo failed; {PUSH}",
    "or-push": f"{GATE} || {PUSH}",
    "and-echo-semicolon": f"{GATE} && echo ok; {PUSH}",
    "background": f"{GATE} & {PUSH}",
    "or-subshell-exit": f"{GATE} || (exit 1); {PUSH}",
    # 群組、subshell、流程控制
    "subshell-pipe": f"({GATE} | tail -1) && {PUSH}",
    "group-pipe": f"{{ {GATE}; }} 2>&1 | tail -1 && {PUSH}",
    "subshell-last-echo": f"({GATE}; echo done) && {PUSH}",
    "if-pipe": f"if {GATE} | grep -q OK; then {PUSH}; else {PUSH}; fi",
    "if-then-fi-semicolon": f"if true; then {GATE} | tail -1; fi; {PUSH}",
    "for-loop": f"for n in 1 2; do {GATE} | tail -1 && {PUSH}; done",
    "substitution": f"out=$({GATE} | tail -1) && {PUSH}",
    "pipefail-then-semicolon": f"set -o pipefail; {GATE} | tail -1; {PUSH}",
    "pipefail-in-subshell-only": f"(set -o pipefail); {GATE} | tail -1 && {PUSH}",
    "bash-c": f"bash -c '{GATE} | tail -1 && {PUSH}'",
    "noclobber-redirect": f"{GATE} >| gate.log; {PUSH}",
    "echo-status-is-not-a-check": f'{GATE} | tail -1; echo "rc=$?"; {PUSH}',
    # Claude Code 以 `eval '...' && ...` 執行指令，errexit 在這裡沒有作用
    "errexit-ignored": f"set -e\n{GATE}\n{PUSH}",
    "errexit-euo-ignored": f"set -euo pipefail; {GATE}; {PUSH}",
    # PIPESTATUS 在 zsh 是空的
    "bash-pipestatus-var": f'{GATE} | tail -3; rc=${{PIPESTATUS[0]}}; [ "$rc" -eq 0 ] && {PUSH}',
    "bash-pipestatus-inline": f"{GATE} | tail -3; [ ${{PIPESTATUS[0]:-0}} -eq 0 ] && {PUSH}",
    # 讀了 `$?`，但沒有拿來決定要不要繼續
    "status-saved-unused": f"{GATE}; rc=$?; {PUSH}",
    "test-not-chained": f"{GATE}; [ $? -eq 0 ]; {PUSH}",
    "test-builtin-not-chained": f"{GATE}\ntest $? -eq 0\n{PUSH}",
    "status-in-commit-message": f'{GATE}; git commit -m "handle $? properly"',
    # 引數與賦值裡的 $( )
    "subst-argument": f"{GATE} $(git rev-parse HEAD) | tail -5 && {PUSH}",
    "subst-quoted-argument": f'{GATE} "$(git rev-parse HEAD)" 2>&1 | tail -5 && {PUSH}',
    "subst-cd": f'cd "$(pwd)" && {GATE} | tail && {PUSH}',
    "subst-assignment": f"BR=$(echo feat)\n{GATE} | tail -3\n{PUSH} origin $BR",
    "heredoc-commit-message": (
        "make ci 2>&1 | tail -20 && git commit -m \"$(cat <<'EOF'\nfix: x (a) | b\nEOF\n)\""
    ),
    "poetry-run": f"poetry run pre-commit run -a | tail && {PUSH}",
    # 測試只保護同一條 &&／|| 串接，之後的 push 照樣執行
    "test-then-semicolon": f"{GATE}; [ $? -eq 0 ] && echo ok; {PUSH}",
    "saved-status-then-newline": f"{GATE}; rc=$?; [ $rc -eq 0 ] && echo ok\n{PUSH}",
    # 前置過濾不能比比對器窄
    "make-full-path": f"/usr/bin/make ci | tail && {PUSH}",
    "make-redirect-no-space": f"make ci>log | tail && {PUSH}",
    "pre-commit-option-before-run": f"pre-commit --color=never run -a | tail && {PUSH}",
    # 條件式 exit／return 不一定執行
    "conditional-exit": f"{GATE} | tail -1; [ -f missing ] && exit 1; {PUSH}",
    "conditional-return": f"{GATE} | tail -1; [ -f missing ] && return 1; {PUSH}",
    # pipefail 關掉了
    "pipefail-turned-off": f"set -o pipefail; set +o pipefail; {GATE} | tail -1 && {PUSH}",
    "pipefail-plus-o": f"set +o pipefail; {GATE} | tail -1 && {PUSH}",
    "unsetopt-pipefail": f"unsetopt pipefail; {GATE} | tail -1 && {PUSH}",
    # 管線符號後換行
    "make-ci-multiline-pipe": f"make ci |\n  tail -20 && {PUSH}",
    "pre-commit-multiline-pipe": f"pre-commit run -a 2>&1 |  # 過濾\n\n  tail -5 && {PUSH}",
    # 迴圈：break 之後會走到 push
    "retry-break": f"i=0; while ! {GATE}; do i=$((i+1)); [ $i -ge 2 ] && break; done; {PUSH}",
    "if-break": f"while ! {GATE}; do if true; then break; fi; done; {PUSH}",
    "until-break": f"until {GATE}; do break; done; {PUSH}",
    "while-true-break": f"while true; do {GATE} | tail -1; break; done; {PUSH}",
    "loop-body-push": f"while ! {GATE}; do {PUSH}; break; done",
    # `$?`／PIPESTATUS 讀到的已經不是 gate 的結果
    "rc-after-pipe": f"{GATE} | tail -1; rc=$?; [ $rc -eq 0 ] && {PUSH}",
    "status-after-pipe": f"{GATE} | tail -1; [ $? -eq 0 ] && {PUSH}",
    "status-after-other": f"{GATE}; ls >/dev/null; [ $? -eq 0 ] && {PUSH}",
    "pipestatus-late": f'{GATE} | tail -1; ls; [ "${{PIPESTATUS[0]:-0}}" = 0 ] && {PUSH}',
    # 引號內的跳脫
    "bash-c-escaped-quotes": f'bash -c "bash \\"preflight-pr-push.sh\\" 1 a | tail -1 && {PUSH}"',
    "bash-c-ansi": f"bash -c $'bash preflight-pr-push.sh 1 a\\n{PUSH}'",
    "bash-c-continuation": f'bash -c "bash preflight-pr-\\\npush.sh 1 a | tail -1 && {PUSH}"',
    "split-name": f'bash preflight-pr-"push".sh 1 a | tail -1 && {PUSH}',
    # make ci / pre-commit：只擋「接了管線又用 && 串 push／commit」
    "make-ci": f"make ci 2>&1 | tail -20 && {PUSH}",
    "make-ci-commit": "make -C . ci | tail -20 && git add -A && git commit -m x",
    "pre-commit": "uv run pre-commit run --all-files | tail -5 && git commit -m x",
    "make-ci-if": f"if make ci | tail -3; then {PUSH}; fi",
}

ALLOW = {
    # gate 段沒有管線，管線在別處
    "push-piped": f"{GATE} && {PUSH} 2>&1 | tail -3",
    "later-pipe": f"{GATE} && {PUSH} && git log --oneline | head -3",
    "earlier-pipe": f"git log --oneline | head -3 && {GATE} && {PUSH}",
    "grep-alternation": f"grep -E 'a|b' notes.txt; {GATE} && {PUSH}",
    "quoted-pipe-arg": f"{GATE} 'a|b' && {PUSH}",
    "or-in-pipe-arg": f'{GATE} && {PUSH} && grep "x\\|y" f',
    "redirect-2-1": f"{GATE} 2>&1 && {PUSH}",
    "redirect-noclobber": f"{GATE} >| gate.log 2>&1 && {PUSH}",
    "gate-last-in-pipe": f"echo y | {GATE} && {PUSH}",
    "comment": f"# {GATE} | tail && git push\n{GATE} && {PUSH}",
    "trailing-comment": f"{GATE} && {PUSH}  # 不要寫成 gate | tail",
    # exit status 有被處理
    "and-chain": f"{GATE} && {PUSH}",
    "or-exit": f"{GATE} || exit 1\n{PUSH}",
    "or-group-exit": f"{GATE} || {{ echo STOP; exit 1; }}; {PUSH}",
    "if": f"if {GATE}; then {PUSH}; fi",
    "if-not-exit": f"if ! {GATE}; then exit 1; fi; {PUSH}",
    "rc-variable": f'{GATE} > gate.log 2>&1; rc=$?; tail -5 gate.log; [ "$rc" -eq 0 ] && {PUSH}',
    "test-status": f"{GATE}; [ $? -eq 0 ] && {PUSH}",
    "pipestatus": f'{GATE} | tail -5; [ "${{PIPESTATUS[0]:-$pipestatus[1]}}" = 0 ] && {PUSH}',
    "pipefail": f"set -o pipefail; {GATE} 2>&1 | tail -5 && {PUSH}",
    "pipefail-euo": f"set -euo pipefail\n{GATE} | tail -5 && {PUSH}",
    "substitution": f"out=$({GATE}) && {PUSH}",
    "subshell": f"({GATE} && echo ok) && {PUSH}",
    "push-or-echo": f"{GATE} && {PUSH} || echo failed",
    # 沒有執行 gate
    "cat-gate": f"cat preflight-pr-push.sh | head -5 && {PUSH}",
    "grep-gate-name": f"grep -n 'preflight-pr-push.sh' a.md | head && {PUSH}",
    "syntax-check": f"bash -n preflight-pr-push.sh | tail -1; {PUSH}",
    "echo-text": f'echo "{GATE} | tail && git push"; {PUSH}',
    # 沒有 push／commit
    "no-push": f"{GATE} | tail -5",
    "no-push-status": f"{GATE} | tail -5; git status",
    "dry-run": f"{GATE} | tail -5 && git push --dry-run",
    "stash-push": f"{GATE} | tail -5 && git stash push",
    "retry-until-ok": f"while ! {GATE}; do exit 1; done; {PUSH}",
    "until-ok": f"until {GATE}; do exit 1; done; {PUSH}",
    "or-function": f"die() {{ exit 1; }}; {GATE} || die; {PUSH}",
    "arithmetic-and-case": f'x=$((1<<2)); case "$x" in *) :;; esac; {GATE} && {PUSH} | cat',
    "retry-then-exit": (
        f"n=0; while ! {GATE}; do n=$((n+1)); [ $n -ge 2 ] && exit 1; done; {PUSH}"
    ),
    "while-gate-body": f"while {GATE}; do {PUSH}; break; done",
    "for-or-exit": f"for i in 1; do {GATE} || exit 1; done; {PUSH}",
    "while-true-gate-break": f"while true; do {GATE} && break; exit 1; done; {PUSH}",
    "status-after-pipefail": (f"set -o pipefail; {GATE} | tail -1; rc=$?; [ $rc -eq 0 ] && {PUSH}"),
    "status-after-substitution": f"out=$({GATE}); [ $? -eq 0 ] && {PUSH}",
    "not-gate-and-exit": f"! {GATE} && exit 1; {PUSH}",
    "pipefail-or-exit": f"set -o pipefail; {GATE} | tail -1 || exit 1; {PUSH}",
    "pipefail-multiline-pipe": f"set -o pipefail; {GATE} 2>&1 |\n  tail -5 && {PUSH}",
    # heredoc 內文是資料
    "python-heredoc": (
        "python3 - <<'PY'\n"
        "p='notes.md'\n"
        f"s='改成 {GATE} | grep x && git push 會放行'\n"
        "open(p,'w').write(s)\n"
        "PY"
    ),
    "commit-message-heredoc": (
        "git commit -m \"$(cat <<'EOF'\n"
        f"別寫 {GATE} | tail && git push（) ' \" `\n"
        "EOF\n"
        ')" && git push'
    ),
    "tab-heredoc": f"cat <<-EOF > n.md\n\t{GATE} | tail; git push\n\tEOF\n{GATE} && {PUSH}",
    # make ci／pre-commit 的正常寫法
    "make-ci-and": f"make ci && {PUSH} 2>&1 | tail -3",
    "make-ci-tail-only": "make ci 2>&1 | tail -20",
    "make-ci-tail-semicolon": "make ci 2>&1 | tail -20; git status",
    "make-ci-semicolon-commit": "make ci 2>&1 | tail -20; git commit -m x",
    "make-lint": f"make ci-lint | tail -3 && {PUSH}",
    "precommit-autofix": "pre-commit run --files a.py; git add a.py; git commit -m x",
    "precommit-autofix-or": "pre-commit run -a || true; git add -u && git commit -m x",
    "precommit-pipe-then-newline": "pre-commit run -a | tail -3\ngit add -u && git commit -m x",
    "make-ci-pipefail": f"set -o pipefail; make ci | tail -3 && {PUSH}",
}

# 複合構造：hook 不檢查、只提醒。前者在真的 shell 會在 gate 失敗時 push，後者不會
UNCHECKED_RUNS = {
    k: BLOCK.pop(k)
    for k in (
        "subshell-pipe",
        "group-pipe",
        "subshell-last-echo",
        "or-subshell-exit",
        "if-pipe",
        "if-then-fi-semicolon",
        "for-loop",
        "substitution",
        "pipefail-in-subshell-only",
        "bash-c",
        "retry-break",
        "if-break",
        "until-break",
        "while-true-break",
        "loop-body-push",
        "bash-c-escaped-quotes",
        "bash-c-ansi",
        "bash-c-continuation",
        "make-ci-if",
    )
}
UNCHECKED_SAFE = {
    k: ALLOW.pop(k)
    for k in (
        "or-group-exit",
        "if",
        "if-not-exit",
        "substitution",
        "subshell",
        "retry-until-ok",
        "until-ok",
        "or-function",
        "arithmetic-and-case",
        "retry-then-exit",
        "while-gate-body",
        "for-or-exit",
        "while-true-gate-break",
        "status-after-substitution",
    )
}
# 用測試決定要不要 exit：hook 不解讀測試式的真假，只提醒
UNCHECKED_SAFE["status-saved-then-exit"] = f"{GATE}; rc=$?; [ $rc -eq 0 ] || exit $rc; {PUSH}"
UNCHECKED_SAFE["test-or-exit"] = f"{GATE}; [ $? -eq 0 ] || exit 1; {PUSH}"
GROUPS = {
    "block": BLOCK,
    "allow": ALLOW,
    "unchecked-runs": UNCHECKED_RUNS,
    "unchecked-safe": UNCHECKED_SAFE,
}

# make ci／pre-commit 刻意只看「管線＋&&」，下列寫法在真的 shell 會 commit，仍放行
ALLOWED_ON_PURPOSE = {
    "make-ci-semicolon-commit",
    "precommit-autofix",
    "precommit-autofix-or",
    "precommit-pipe-then-newline",
}

# 這些指令沒有執行會失敗的 gate，push／commit 本來就會執行
NO_GATE_RUN = {
    "cat-gate",
    "grep-gate-name",
    "syntax-check",
    "echo-text",
    "make-lint",
}


def run_hook(
    command: str, *, env: dict[str, str] | None = None, cwd: Path | None = None
) -> tuple[int, str]:
    """回傳 exit code 與提醒內容。"""
    payload = json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": command}}, ensure_ascii=False
    )
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=payload.encode(),
        capture_output=True,
        env={**os.environ, "YIBI_PIPED_PUSH_GATE": "", **(env or {})},
        cwd=cwd,
        check=False,
        timeout=30,
    )
    hint = ""
    if result.stdout:
        hint = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    return result.returncode, hint


CASES = [
    pytest.param(group, command, id=f"{group}-{name}")
    for group, cases in GROUPS.items()
    for name, command in cases.items()
]


@pytest.mark.parametrize(("group", "command"), CASES)
def test_hook_verdict(group: str, command: str) -> None:
    code, hint = run_hook(command)
    assert code == (2 if group == "block" else 0)
    assert ("did not check" in hint) == group.startswith("unchecked")


@pytest.mark.parametrize(
    "command",
    ["(cd x && ls) && git push", "for f in *; do git add $f; done; git commit -m x", "make ci ("],
    ids=["no-gate-subshell", "no-gate-loop", "no-git"],
)
def test_no_reminder_without_gate_and_push(command: str) -> None:
    assert run_hook(command) == (0, "")


@pytest.mark.parametrize(
    "command",
    [
        "git push; pre-commit run; " + "make " * 40000,
        "git push\n" + "make ci\n" * 8000,
        "git push; make ci; echo " + "$(" * 5000,
    ],
    ids=["long-line", "many-gates", "deep-substitution"],
)
def test_large_input_is_fast_and_never_crashes(command: str) -> None:
    assert run_hook(command)[0] in (0, 2)  # run_hook 有 30 秒逾時


@pytest.mark.parametrize("assignment", ["a[]=$?", "a[0]+=$?", "x+=$?"])
def test_odd_assignment_does_not_crash(assignment: str) -> None:
    code, _ = run_hook(f"{GATE}; {assignment}; [ -n y ] && {PUSH}")
    assert code in (0, 2)


def test_unexpected_exception_becomes_a_reminder(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location("piped_push_gate", HOOK)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def boom(*_args: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(module, "_reaches_push", boom)
    assert module.check(BLOCK["tail"]) == module.UNCHECKED


def test_deeply_nested_payload_is_allowed() -> None:
    result = subprocess.run(
        [sys.executable, str(HOOK)], input=b"[" * 200000, capture_output=True, check=False
    )
    assert result.returncode == 0


@pytest.mark.parametrize("locale", ["C", "zh_TW.UTF-8"])
def test_locale_and_cwd_do_not_change_verdict(locale: str, tmp_path: Path) -> None:
    env = {"LC_ALL": locale, "HOME": str(tmp_path), "PYTHONUTF8": "0"}
    blocked = f"{BLOCK['tail']}  # 中文註解"
    assert run_hook(blocked, env=env, cwd=tmp_path)[0] == 2
    assert run_hook(ALLOW["python-heredoc"], env=env, cwd=tmp_path) == (0, "")


def test_block_reason_goes_to_stderr() -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": BLOCK["tail"]}}
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload).encode(),
        capture_output=True,
        env={**os.environ, "YIBI_PIPED_PUSH_GATE": ""},
        check=False,
    )
    assert b"[BLOCKED]" in result.stderr
    assert result.stdout == b""


def test_can_be_disabled() -> None:
    assert run_hook(BLOCK["tail"], env={"YIBI_PIPED_PUSH_GATE": "off"}) == (0, "")


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"not json",
        b"[]",
        b'{"tool_name":"Edit","tool_input":{}}',
        b'{"tool_name":"Bash","tool_input":{"command":1}}',
        json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": f"{GATE} | 'x && git push"}}
        ).encode(),
        json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "(" * 5000 + "make ci | git push"},
            }
        ).encode(),
    ],
    ids=["empty", "garbage", "list", "other-tool", "non-str", "unbalanced", "deep-nesting"],
)
def test_unparseable_input_is_allowed(payload: bytes) -> None:
    result = subprocess.run(
        [sys.executable, str(HOOK)], input=payload, capture_output=True, check=False, timeout=30
    )
    assert result.returncode == 0


SHELLS = [s for s in ("/bin/bash", shutil.which("zsh")) if s and os.path.exists(s)]


def _write_stub(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(
    ("group", "case"), [(group, name) for group, cases in GROUPS.items() for name in cases]
)
def test_verdict_matches_real_shell(group: str, case: str, shell: str, tmp_path: Path) -> None:
    command = GROUPS[group][case]
    if case == "pipe-stderr" and shell == "/bin/bash":
        pytest.skip("bash 3.2 沒有 |&")
    if case.startswith("bash-pipestatus-") and shell == "/bin/bash":
        pytest.skip("bash 有 PIPESTATUS，只有 zsh 會 push")
    if case.startswith("errexit-") and shell == "/bin/bash":
        pytest.skip("macOS 的 bash 3.2 在 eval 裡仍套用 errexit")
    if case == "pipestatus" and "zsh" in shell:
        pytest.skip("${PIPESTATUS[0]:-...} 的寫法只在 bash 驗證")
    if case == "commit-message-heredoc" and shell == "/bin/bash":
        pytest.skip("bash 3.2 解析不了 $(...) 裡帶引號的 heredoc")

    bin_dir = tmp_path / "bin"
    work = tmp_path / "work"
    bin_dir.mkdir()
    work.mkdir()
    ran = tmp_path / "ran"
    # git 只記錄真的會改變狀態的 push／commit
    _write_stub(
        bin_dir / "git",
        'case "$*" in *--dry-run*|*stash*) ;; *push*|*commit*) echo "$*" >> "$RAN";; esac',
    )
    for tool in ("make", "pre-commit"):
        _write_stub(bin_dir / tool, "echo '[STOP]'; exit 1")
    for tool in ("uv", "poetry"):
        _write_stub(bin_dir / tool, 'shift; exec "$@"')
    _write_stub(work / "preflight-pr-push.sh", "echo '[STOP] PR is MERGED'; exit 3")
    (work / "notes.txt").write_text("a\n", encoding="utf-8")

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "RAN": str(ran),
        "LC_ALL": "C",
    }
    flags = ["-f"] if "zsh" in shell else ["--norc", "--noprofile"]
    # `wait` 讓 `&` 的背景工作在檢查前結束
    subprocess.run(
        # 和 Claude Code 一樣以 `eval '...' && ...` 執行
        [shell, *flags, "-c", 'eval "$1" < /dev/null && true', "sh", f"{command}\nwait"],
        cwd=work,
        env=env,
        capture_output=True,
        check=False,
        timeout=30,
    )
    no_gate_allow = group == "allow" and case in NO_GATE_RUN | ALLOWED_ON_PURPOSE
    no_gate = case == "commit-message-heredoc"  # 沒有執行 gate
    should_run = group in ("block", "unchecked-runs") or no_gate_allow or no_gate
    assert ran.exists() == should_run

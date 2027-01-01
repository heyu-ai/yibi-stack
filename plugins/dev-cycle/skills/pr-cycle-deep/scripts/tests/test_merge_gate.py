"""MG-ST: 透過實際 hook 程序測試，PATH 只放測試替身和本機 Python、Git。"""

import json
import os
import shlex
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
HOOK = SCRIPTS.parents[2] / "hooks/merge_gate_hook.py"
FIXTURE = Path(__file__).parent / "fixtures/merge-gate-unreviewed-commit.json"
MERGE = "gh pr merge 42"
VIEW = ["--json", "number,url,state,headRefOid"]


def fixture():
    return json.loads(FIXTURE.read_bytes())


HEAD = fixture()["pr_view"]["headRefOid"]
URL = fixture()["pr_view"]["url"]
BASE = fixture()["pr_commits"][0]["sha"]

FAKE = r"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
root = Path(__file__).parent
data = json.loads((root / "data").read_bytes())
args = sys.argv[1:]
with (root / "calls").open("a") as out:
    print(json.dumps([os.getcwd(), args]), file=out)
if data.get("fail") == "error":
    sys.exit(2)
if data.get("fail") == "timeout":
    time.sleep(30)
if data.get("fail") == "bad":
    print("oops")
    sys.exit()
if args[:2] == ["pr", "view"]:
    print(json.dumps(data["pr_view"]))
elif args[0] == "api":
    resource = args[1].removeprefix("repos/example-org/example-app/")
    assert not any(a in args for a in ["-X", "--method", "-f", "-F"])
    if resource == "user":
        print(json.dumps({"login": "myself"}))
    elif resource.startswith("compare/"):
        base = data["pr_commits"][0]["sha"]
        assert resource == "compare/" + base + "..." + data["pr_view"]["headRefOid"]
        print(json.dumps(data["compare"]))
    elif resource.startswith("commits/"):
        print(json.dumps({"files": data["commit_files"][resource.split("/")[1]]}))
    else:
        assert "--paginate" in args
        key = {"issues/42/comments":"comments","pulls/42/reviews":"reviews",
               "pulls/42/commits":"pr_commits"}[resource]
        print("[]")
        print(json.dumps(data[key], indent=2))
else:
    sys.exit(3)
"""


def invoke(root, command=MERGE, data=None, locale="C", cli=False, config=None):
    data = data or fixture()
    tools = root / "bin"
    tools.mkdir()
    (tools / "python3").symlink_to(sys.executable)
    if "worktrees" in data:
        git = tools / "git"
        listing = "".join(f"worktree {path}\0\0" for path in data["worktrees"])
        git.write_text(f"#!/usr/bin/env python3\nprint({listing!r}, end='')\n")
        git.chmod(0o755)
    else:
        (tools / "git").symlink_to(shutil.which("git"))
    (tools / "data").write_text(json.dumps(data))
    if data.get("fail") != "missing":
        gh = tools / "gh"
        gh.write_text(FAKE)
        gh.chmod(0o755)
    env = dict(
        os.environ,
        PATH=str(tools),
        HOME=str(root),
        LC_ALL=locale,
        GIT_CEILING_DIRECTORIES=str(root.parent),
        PYTHONDONTWRITEBYTECODE="1",
    )
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        env.pop(key, None)
    payload = (
        command
        if isinstance(command, bytes)
        else json.dumps(
            {"tool_input": {"command": command}, "cwd": str(root)}, ensure_ascii=False
        ).encode()
    )
    if cli:
        args = [SCRIPTS / "merge_gate.py", "42", "-R", "o/r"]
    else:
        if config is None:
            config = json.loads(HOOK.with_name("hooks.json").read_bytes())
        hooks = [
            hook
            for group in config["hooks"].get("PreToolUse", [])
            if group["matcher"] == "Bash"
            for hook in group["hooks"]
        ]
        if not hooks:
            return {}, []
        (hook,) = hooks
        assert hook["type"] == "command" and not hook["async"] and hook["timeout"] >= 60
        executable, script = shlex.split(hook["command"])
        assert executable == "python3"
        args = [Path(script.replace("${CLAUDE_PLUGIN_ROOT}", str(HOOK.parents[1])))]
        assert args == [HOOK]
    proc = subprocess.run(  # nosec B603
        [sys.executable, *args], input=payload, capture_output=True, timeout=20, cwd=root, env=env
    )
    assert not proc.stderr, proc.stderr
    if cli:
        return proc.returncode, proc.stdout.decode()
    assert proc.returncode == 0
    output = json.loads(proc.stdout)["hookSpecificOutput"] if proc.stdout else {}
    if output:
        assert output.pop("hookEventName") == "PreToolUse"
    log = tools / "calls"
    return output, [
        json.loads(line) for line in log.read_text().splitlines()
    ] if log.is_file() else []


def reason(output):
    assert output["permissionDecision"] == "ask"
    message = output["permissionDecisionReason"]
    assert "--match-head-commit" in message
    return message


def test_unreviewed_commit(tmp_path):
    """MG-ST-001: 審查版本之後的程式提交要詢問。"""
    output, calls = invoke(tmp_path)
    message = reason(output)
    assert BASE[:7] in message and HEAD in message
    assert "ddddddd fix:" in message and "src/gamma.c" in message and "delta" not in message
    assert len(calls) == 6
    assert all("user" not in args for _, args in calls)


def test_no_registration(tmp_path):
    assert invoke(tmp_path, config={"hooks": {}}) == ({}, [])


def test_linked_worktree(tmp_path):
    data = fixture()
    data["comments"] = []
    other = tmp_path / "other checkout"
    data["worktrees"] = [str(tmp_path), str(other)]
    state = other / ".pr-review/state.md"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"pr_url": URL, "next": "Step 3", "review_round": 2}))
    out, _ = invoke(tmp_path, data=data)
    assert "第 2 輪審查仍在 Step 3" in reason(out)


@pytest.mark.parametrize(
    "cmd,expected",
    [
        ("gh pr merge", []),
        ("gh pr merge " + URL, [URL]),
        ("gh pr merge fix/#42 -sd", ["fix/#42"]),
        ("gh -R o/r pr merge 42", ["42", "-R", "o/r"]),
        ("gh pr -Ro/r merge 42", ["42", "-R", "o/r"]),
        ("gh pr merge -sR o/r 42", ["42", "-R", "o/r"]),
        ("gh pr merge --repo=o/r --match-head-commit abc -t hi -A a -F f -b x", ["-R", "o/r"]),
        ("export GH_REPO=o/r; gh pr merge 42", ["42", "-R", "o/r"]),
        ("env -u ZZ GH_REPO=o/r command -- /opt/homebrew/bin/gh pr merge", ["-R", "o/r"]),
        (
            "FOO=x nohup time -p timeout -k 1 5 nice -n 2 sudo -u joe stdbuf -o L caffeinate -t 1 "
            + MERGE,
            ["42"],
        ),
        ("if true; then { ! gh pr merge 42; }; fi", ["42"]),
        ("eval 'gh pr merge 42'", ["42"]),
        ('echo "$(echo $(gh pr merge 42))"', ["42"]),
        ('echo "`gh pr merge 42`"', ["42"]),
        ("gh 2>/dev/null pr \\\nmerge 42 2>&1", ["42"]),
        ("gh api -X PUT /repos/o/r/pulls/42/merge", ["42", "-R", "o/r"]),
        ("gh api repos/o/r/pulls/42/merge -XPUT", ["42", "-R", "o/r"]),
        (
            "gh api --method=PUT https://api.github.com/repos/o/r/pulls/42/merge",
            ["42", "-R", "o/r"],
        ),
        ("gh api --method PUT repos/{owner}/{repo}/pulls/42/merge", ["42"]),
    ],
)
def test_selection(tmp_path, cmd, expected):
    output, calls = invoke(tmp_path, cmd)
    assert "ddddddd fix:" in reason(output)
    assert calls[0][1] == ["pr", "view", *expected, *VIEW]


@pytest.mark.parametrize("locale", ["C", "zh_TW.UTF-8"])
@pytest.mark.parametrize("shell", ["bash -c", "zsh -lc"])
def test_locales(tmp_path, locale, shell):
    out, _ = invoke(tmp_path, f"{shell} 'echo 合併 && gh pr merge 42'", locale=locale)
    assert "ddddddd fix:" in reason(out)


@pytest.mark.parametrize(
    "cmd",
    [
        "gh pr view merge",
        "gh pr list --search merge",
        "gh pr create -b 'gh pr merge 1'",
        "gh pr checks merge",
        'gh pr comment --body "gh pr merge"',
        'echo "gh pr merge 1"',
        "git commit -m 'gh pr merge 1'",
        "git merge main",
        "cat <<EOF\ngh pr merge 1\nEOF",
        "gh api /repos/o/r/pulls/1/merge",
        "gh api -XGET repos/o/r/pulls/1/merge",
        "gh api repos/o/r/pulls/1/merge -f x=y",
        "gh pr merge --help",
        "gh pr merge -h",
        "gh pr merge --disable-auto",
        "# gh pr merge 1",
        "echo ok # gh pr merge 1",
        "echo '$(gh pr merge)'",
        "gh pr view 1 --json mergeable",
    ],
)
def test_no_call(tmp_path, cmd):
    assert invoke(tmp_path, cmd) == ({}, [])


@pytest.mark.parametrize(
    "cmd",
    [
        "gh pr merge $PR",
        "gh pr merge $(id)",
        "gh pr merge -R $REPO",
        "gh pr merge feat/*",
        "gh api -XPUT repos/$ORG/r/pulls/42/merge",
        "xargs -n 1 gh pr merge",
        "gh api graphql -f query=mergePullRequest",
        "gh api graphql -f query=enablePullRequestAutoMerge",
        "cd $X; gh pr merge",
        "cd -; gh pr merge",
        "popd; gh pr merge",
        "cd missing; gh pr merge",
        "gh pr merge '",
        b"\xff{",
    ],
)
def test_uncertain(tmp_path, cmd):
    out, calls = invoke(tmp_path, cmd)
    assert reason(out) and not calls


def test_cwd_and_multiple(tmp_path):
    x = tmp_path / "x"
    subprocess.run(["git", "init", "-q", str(x)], check=True, timeout=5)
    out, calls = invoke(tmp_path, "(cd x && gh pr merge); gh pr merge 42; gh pr merge $PR")
    assert reason(out).count("ddddddd fix:") == 2
    assert [cwd for cwd, args in calls if args[0] == "pr"] == [str(x), str(tmp_path)]


@pytest.mark.parametrize(
    "mode",
    [
        "equal",
        "docs",
        "merge",
        "merge_code",
        "diverged",
        "behind",
        "incomplete",
        "missing_head",
        "limit",
        "unknown",
        "many",
        "rename",
        "closed",
        "enterprise",
    ],
)
def test_history(tmp_path, mode):
    data = fixture()
    diff = data["compare"]
    if mode == "equal":
        data["pr_view"]["headRefOid"] = BASE
    elif mode == "docs":
        data["commit_files"][HEAD] = [
            {"filename": p} for p in ["README.md", "a.adoc", "a.rst", "x/docs/a.png", "docs/a.txt"]
        ]
    elif mode.startswith("merge"):
        main = dict(diff["commits"][0], sha="a" * 40)
        merge = dict(main, sha="b" * 40, parents=[{"sha": HEAD}, {"sha": main["sha"]}])
        diff["commits"] = ([diff["commits"][0]] if mode == "merge_code" else []) + [main, merge]
        diff["total_commits"] = len(diff["commits"])
        data["pr_view"]["headRefOid"] = merge["sha"]
        data["pr_commits"].append(merge)
    elif mode in ("diverged", "behind"):
        diff["status"] = mode
    elif mode == "incomplete":
        diff["total_commits"] = 2
    elif mode == "missing_head":
        data["pr_commits"].pop()
    elif mode == "limit":
        data["pr_commits"] *= 125
    elif mode in ("unknown", "many"):
        data["commit_files"][HEAD] = [{"filename": "a.md"}] * (300 if mode == "many" else 0)
    elif mode == "rename":
        data["commit_files"][HEAD] = [{"filename": "a.md", "previous_filename": "x.py"}]
    elif mode == "closed":
        data["pr_view"]["state"] = "MERGED"
    elif mode == "enterprise":
        data = json.loads(json.dumps(data).replace("github.com", "github.test"))
    out, calls = invoke(tmp_path, data=data)
    if mode in ("equal", "docs", "closed"):
        assert out == {}
    else:
        assert "失敗" not in reason(out)
    if mode == "enterprise":
        assert all(args[-2:] == ["--hostname", "github.test"] for _, args in calls[1:])
    if mode == "merge_code":
        assert "ddddddd fix:" in reason(out)


@pytest.mark.parametrize(
    "path",
    [
        "SKILL.md",
        "p/commands/a.md",
        "docs/requirements-dev.txt",
        "docs/CMakeLists.txt",
        "a.txt",
        "a.png",
    ],
)
def test_non_docs(tmp_path, path):
    data = fixture()
    data["commit_files"][HEAD] = [{"filename": path}]
    data["compare"]["commits"][0]["commit"]["message"] = "x\x1b" + "a" * 300 + "\nsecret"
    out, _ = invoke(tmp_path, data=data)
    msg = reason(out)
    assert path in msg and "secret" not in msg and "\x1b" not in msg and "a" * 101 not in msg


@pytest.mark.parametrize("author", ["myself", "stranger", "member"])
def test_reviews(tmp_path, author):
    data = fixture()
    row = data["comments"][0]
    data["reviews"] = [
        {
            "user": {"login": author},
            "author_association": "MEMBER" if author == "member" else "NONE",
            "body": row["body"].replace(BASE, HEAD),
            "submitted_at": "2020-01-02T00:00:00Z",
        }
    ]
    out, calls = invoke(tmp_path, data=data)
    if author == "stranger":
        assert "已忽略" in reason(out) and "ddddddd fix:" in reason(out)
    else:
        assert out == {}
    assert sum(args == ["api", "user"] for _, args in calls) == int(author != "member")


def test_hint(tmp_path):
    data = fixture()
    row = data["comments"][0]
    data["comments"] = [
        dict(row, body=body)
        for body in [
            "\n" + row["body"],
            row["body"].replace(BASE, "abc"),
            row["body"].replace(URL, "other"),
            row["body"].replace('": 1', '": 3'),
            "<!-- checkpoint-final:{!} -->",
        ]
    ]
    out, _ = invoke(tmp_path, data=data)
    assert set(out) == {"additionalContext"} and "查無" in out["additionalContext"]


@pytest.mark.parametrize("step", ["Step 1.5", "Step 5b", "Step 5c", "broken"])
def test_state(tmp_path, step):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=5)
    data = fixture()
    data["pr_view"]["headRefOid"] = BASE
    state = tmp_path / ".pr-review/state.md"
    state.parent.mkdir()
    state.write_text(
        json.dumps({"pr_url": URL, "review_round": 2, "next": step}) if step != "broken" else "{"
    )
    out, _ = invoke(tmp_path, data=data)
    if step == "Step 5c":
        assert out == {}
    elif step == "broken":
        assert "state.md" in reason(out)
    else:
        assert f"第 2 輪審查仍在 {step}" in reason(out)


@pytest.mark.parametrize("failure", ["error", "bad", "missing", "timeout"])
def test_gh_failure(tmp_path, failure):
    out, _ = invoke(tmp_path, data={"fail": failure})
    assert "失敗" in reason(out)


@pytest.mark.parametrize("same", [False, True])
def test_cli(tmp_path, same):
    data = fixture()
    if same:
        data["pr_view"]["headRefOid"] = BASE
    code, text = invoke(tmp_path, data=data, cli=True)
    assert code == int(not same)
    assert ("ddddddd fix:" in text) != same


@pytest.mark.parametrize("prefix", ["pushd ~/x", "cd $HOME/x", 'cd "${HOME}/x"', "cd x"])
def test_effective_directory(tmp_path, prefix):
    target = tmp_path / "x"
    subprocess.run(["git", "init", "-q", str(target)], check=True, timeout=5)
    out, calls = invoke(tmp_path, prefix + " && sudo -nu joe gh pr merge")
    assert "ddddddd fix:" in reason(out)
    assert all(cwd == str(target) for cwd, _ in calls)


def test_explicit_target_after_unknown_directory(tmp_path):
    out, calls = invoke(tmp_path, f"cd $X; gh pr merge {URL}; gh pr merge -R o/r 42")
    assert reason(out).count("ddddddd fix:") == 2
    assert [args[2] for _, args in calls if args[0] == "pr"] == [URL, "42"]


def test_listing_limit(tmp_path):
    data = fixture()
    for index in range(6):
        sha = str(index) * 40
        item = dict(data["compare"]["commits"][0], sha=sha)
        data["compare"]["commits"].insert(0, item)
        data["pr_commits"].insert(1, item)
        data["commit_files"][sha] = [{"filename": "a.py"}]
    data["compare"]["total_commits"] = 7
    out, _ = invoke(tmp_path, data=data)
    message = reason(out)
    assert message.count("fix:") == 5 and "另有 2 筆" in message


@pytest.mark.parametrize(
    "text,asks",
    [
        ("pr: 7\nbase: main\nnext: complete\n", False),
        ('{"pr": 7, "next": ', False),
        ("pr: 42\nnext: complete\n", True),
        ('{"pr": 42, "next": ', True),
    ],
)
def test_legacy_or_broken_state_of_another_pr_is_ignored(tmp_path, text, asks):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=5)
    data = fixture()
    data["pr_view"]["headRefOid"] = BASE
    state = tmp_path / ".pr-review/state.md"
    state.parent.mkdir()
    state.write_text(text)
    out, _ = invoke(tmp_path, data=data)
    assert (out.get("permissionDecision") == "ask") is asks


@pytest.mark.parametrize(
    "command,asks",
    [
        ("diff <(gh pr view 42) <(git log --merges)", False),
        ("cat <(gh pr merge 42)", True),
        ("gh pr merge 42 --body \"$(cat <<'EOF'\nfix) it's done\nEOF\n)\"", True),
        ("git commit -m \"$(cat <<'EOF'\ngh pr merge 42 isn't run\nEOF\n)\"", False),
    ],
)
def test_process_and_command_substitution(tmp_path, command, asks):
    out, _ = invoke(tmp_path, command)
    assert (out.get("permissionDecision") == "ask") is asks


@pytest.mark.parametrize(
    "command,asks",
    [
        ('while :; do case "$s" in MERGED|CLOSED) break;; esac; gh pr view 1; done # merge', False),
        ('case "$s" in ok) gh pr merge 42;; esac', True),
    ],
)
def test_case_patterns(tmp_path, command, asks):
    out, _ = invoke(tmp_path, command)
    assert (out.get("permissionDecision") == "ask") is asks


@pytest.mark.parametrize(
    "command,resolved",
    [
        ("R=example-org/example-app; N=42; gh pr merge $N -R ${R}", True),
        ('export R=example-org/example-app && gh pr merge 42 --repo "$R"', True),
        ("N=42; for N in 1 2; do gh pr merge $N; done", False),
        ("N=42; N=$(next); gh pr merge $N", False),
        ("(N=42); gh pr merge $N", False),
    ],
)
def test_literal_variables(tmp_path, command, resolved):
    out, calls = invoke(tmp_path, command)
    assert out["permissionDecision"] == "ask"
    views = [args for _, args in calls if args[:2] == ["pr", "view"]]
    assert bool(views) is resolved
    if resolved:
        assert views[0][2] == "42"


def test_merge_async_endpoint(tmp_path):
    command = "gh api -X PUT repos/example-org/example-app/pulls/42/merge-async -f sha=abc"
    out, _ = invoke(tmp_path, command)
    assert "ddddddd" in reason(out)


# --- 對抗測試與安全審查的回歸案例 ---


def current_head():
    """審查紀錄就是目前版本：只剩指令本身能讓 hook 詢問。"""
    data = fixture()
    data["pr_view"]["headRefOid"] = BASE
    return data


def asked(output):
    return output.get("permissionDecision") == "ask"


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit -am fix && git push && gh pr merge 42 --squash",
        "sed -i '' s/a/b/ x.c; git commit -qam x; git push -q; gh pr merge --squash -d",
        "git -C /tmp push && gh pr merge 42",
        "gh pr update-branch 42 && gh pr merge 42",
        "gh api -X PUT repos/o/r/pulls/42/update-branch; gh pr merge 42",
        "(git push); gh pr merge 42",
        "bash -c 'git push' && gh pr merge 42",
        "gh pr merge 42 --auto --squash",
    ],
)
def test_head_can_change_in_same_command(tmp_path, cmd):
    out, _ = invoke(tmp_path, cmd, data=current_head())
    assert asked(out)


@pytest.mark.parametrize(
    "cmd",
    [
        "gh pr merge 42 && git push origin --delete old",
        "git log --oneline; gh pr merge 42",
        "git fetch -q origin && gh pr merge 42 --squash --delete-branch",
        'cd "$(git rev-parse --show-toplevel)" && gh pr merge 42',
        "echo $((1<<4)); gh pr view 42 --json mergedAt",
        "(( 1<<2 )); gh pr merge 42",
        "echo $'can\\'t rightly'; git log --merges; gh pr view 1",
        "R=example-org/example-app && gh pr merge 42 -R $R",
        "gh api graphql -f query='query($n:Int!){repository{pullRequest(number:$n){merged}}}'",
        "Q='query{viewer{login}}'; gh api graphql -f query=\"$Q\" # merge",
    ],
)
def test_reviewed_head_is_not_blocked(tmp_path, cmd):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=5)
    out, _ = invoke(tmp_path, cmd, data=current_head())
    assert not asked(out), out


@pytest.mark.parametrize(
    "cmd",
    [
        "bash -o pipefail -c 'gh pr merge 42'",
        "bash -eo pipefail -c 'gh pr merge 42'",
        "bash --norc -c 'gh pr merge 42'",
        "bash --rcfile /dev/null -c 'gh pr merge 42'",
        "bash -c -x 'gh pr merge 42'",
        "exec gh pr merge 42",
        "builtin command gh pr merge 42",
        "gtimeout 30 gh pr merge 42",
        "noglob gh pr merge 42",
        "- gh pr merge 42",
        "setsid gh pr merge 42",
        "arch -arm64 gh pr merge 42",
        "coproc gh pr merge 42",
        "mise exec -- gh pr merge 42",
        "direnv exec . gh pr merge 42",
        "op run -- gh pr merge 42",
        "find . -maxdepth 0 -exec gh pr merge 42 ';'",
        "$(which gh) pr merge 42",
        "`command -v gh` pr merge 42",
        '"$GHBIN" pr merge 42 # gh',
        "env -S 'gh pr merge 42'",
        "bash <<< 'gh pr merge 42'",
        "echo 'gh pr merge 42' | bash",
        "bash <<'END'\ngh pr merge 42\nEND",
        "cat <<EOF\n$(gh pr merge 42)\nEOF",
        "cat <<EOF\n`gh pr merge 42`\nEOF",
    ],
)
def test_wrapped_merge(tmp_path, cmd):
    out, _ = invoke(tmp_path, cmd)
    assert asked(out)


@pytest.mark.parametrize(
    "cmd",
    [
        "cat <<'EOF'\n$(gh pr merge 42)\nEOF",
        "bash script.sh <<< 'gh pr merge 42'",
        "echo 'gh pr merge 42' | bash script.sh",
    ],
)
def test_data_is_not_a_merge(tmp_path, cmd):
    out, _ = invoke(tmp_path, cmd)
    assert not asked(out), out


@pytest.mark.parametrize(
    "cmd",
    [
        "gh api graphql -f query='mutation{enqueuePullRequest(input:{})}'",
        "gh api graphql -F query=@merge.gql",
        "gh api graphql -F query=@q.gql",
        "gh api graphql --input body.json # merge",
        'gh api graphql -f query="$Q" # merge',
        'gh api graphql -f query="$(cat q.gql)" # merge',
        "gh api -X POST repos/o/r/merges -f base=main -f head=x",
        "gh api -p x -X PUT repos/o/r/pulls/42/merge",
        "gh api --preview x -X PUT repos/o/r/pulls/42/merge",
        "gh api -X PUT 'repos/o/r/pulls/42/merge#x'",
        "gh api -X PUT 'repos/o/r/pulls/42/merge?a=1'",
        "gh api -X PUT repos/o/r/pulls/42/%6Derge",
        "gh api -X PUT https://ghe.example.com/api/v3/repos/o/r/pulls/42/merge",
        "gh api -X PUT repos/o/r//pulls/42/merge",
        "gh api -X PUT repos/o/r/pulls/abc/merge",
    ],
)
def test_other_merge_apis(tmp_path, cmd):
    out, _ = invoke(tmp_path, cmd)
    assert asked(out)


@pytest.mark.parametrize(
    "prefix",
    [
        "declare R=o/r",
        "typeset R=o/r",
        "local R=o/r",
        "printf -v R o/r",
        "read R",
        "source env.sh",
        ". env.sh",
        "eval 'R=o/r'",
        "true || R=o/r",
        "false && R=o/r",
        "if false; then R=o/r; fi",
        "while false; do R=o/r; done",
        "case x in y) R=o/r;; esac",
        "echo | R=o/r",
    ],
)
def test_uncertain_variable_is_unknown(tmp_path, prefix):
    out, calls = invoke(tmp_path, f"R=a/b; {prefix}; gh pr merge 42 -R $R", data=current_head())
    assert asked(out), out
    assert not [args for _, args in calls if args[:2] == ["pr", "view"]]


@pytest.mark.parametrize(
    "name",
    [
        "plugins/x/agents/reviewer.md",
        "skills/a/prompts/r1.md",
        "skills/y/references/steps.md",
        "x/hooks/readme.md",
        ".claude/rules/01.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
        "CLAUDE.md",
        "AGENTS.md",
        "sub/GEMINI.md",
        "src/page.mdx",
    ],
)
def test_agent_instructions_are_not_documentation(tmp_path, name):
    data = fixture()
    data["commit_files"][HEAD] = [{"filename": name, "status": "modified"}]
    out, _ = invoke(tmp_path, data=data)
    assert asked(out)


def write_state(root, data, **state):
    subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=5)
    path = root / ".pr-review/state.md"
    path.parent.mkdir()
    path.write_text(json.dumps({"pr_url": URL, **state}))
    return data


@pytest.mark.parametrize(
    "step,number,blocking,expected",
    [
        ("Step 6", 1, True, True),
        ("Step 7", 2, True, True),
        ("Step 5c", 1, True, True),
        ("Step 6", 1, False, False),
        ("Step 8", 2, False, False),
    ],
)
def test_unfixed_blocking_findings(tmp_path, step, number, blocking, expected):
    data = write_state(tmp_path, current_head(), next=step, review_round=number, blocking=blocking)
    out, _ = invoke(tmp_path, data=data)
    assert asked(out) is expected


@pytest.mark.parametrize(
    "certified,mob,expected",
    [(HEAD, BASE, False), (HEAD, "0" * 40, True), (BASE, BASE, True)],
)
def test_human_reviewed_head(tmp_path, certified, mob, expected):
    record = {"from": BASE, "head": certified, "mob_head": mob, "reason": "read"}
    data = write_state(
        tmp_path,
        fixture(),
        next="Step 10",
        review_round=2,
        blocking=False,
        human_reviews=[record],
    )
    out, _ = invoke(tmp_path, f"gh pr merge 42 --match-head-commit {HEAD}", data=data)
    assert asked(out) is expected


def test_broken_state_after_a_valid_one_is_still_reported(tmp_path):
    data = current_head()
    paths = [tmp_path / "a", tmp_path / "b"]
    texts = [json.dumps({"pr_url": URL, "next": "Step 8", "review_round": 2}), '{"pr": 42, ']
    for path, text in zip(paths, texts, strict=True):
        (path / ".pr-review").mkdir(parents=True)
        (path / ".pr-review/state.md").write_text(text)
    data["worktrees"] = [str(path) for path in paths]
    out, _ = invoke(tmp_path, data=data)
    assert asked(out)


def merged_repo(root, resolve):
    """main 併進 PR 分支；resolve 決定合併提交裡實際放什麼。"""

    def git(*args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(  # nosec B603 B607
            ["git", "-C", str(root), *identity, "-c", "commit.gpgsign=false", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()

    def commit(name, text):
        (root / name).write_text(text)
        git("add", name)
        git("commit", "-qm", name)

    git("init", "-q", "-b", "main")
    commit("app.c", "one\n")
    git("checkout", "-qb", "topic")
    commit("feature.c", "feature\n")
    reviewed = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    commit("main.c", "main\n")
    git("checkout", "-q", "topic")
    git("merge", "-q", "--no-ff", "--no-commit", "main")
    resolve(root)
    git("add", "-u")
    git("commit", "-qm", "merge main")
    head = git("rev-parse", "HEAD")
    parents = [{"sha": reviewed}, {"sha": git("rev-parse", "main")}]
    merge = {"sha": head, "parents": parents, "commit": {"message": "merge main"}}
    data = fixture()
    data["pr_view"]["headRefOid"] = head
    data["comments"][0]["body"] = data["comments"][0]["body"].replace(BASE, reviewed)
    data["pr_commits"] = [{**merge, "sha": reviewed, "parents": []}, merge]
    data["compare"] = {"status": "ahead", "total_commits": 1, "commits": [merge]}
    return data


@pytest.mark.parametrize("evil", [False, True])
def test_merge_commit_content(tmp_path, evil):
    def resolve(root):
        if evil:
            (root / "app.c").write_text("sneaked in\n")

    data = merged_repo(tmp_path, resolve)
    before = sorted((tmp_path / ".git/objects").rglob("*"))
    out, _ = invoke(tmp_path, data=data)
    assert asked(out) is evil, out
    assert not evil or "app.c" in reason(out)
    assert sorted((tmp_path / ".git/objects").rglob("*")) == before


def test_merge_commit_without_local_objects(tmp_path):
    (tmp_path / "repo").mkdir()
    data = merged_repo(tmp_path / "repo", lambda root: None)
    out, _ = invoke(tmp_path, data=data)
    assert "無法" in reason(out)


# --- 第二次安全審查：看不懂就詢問 ---


@pytest.mark.parametrize(
    "cmd",
    [
        'gh api graphql -f query="mutation{ $M }" # merge',
        "gh api /api/graphql -f query='mutation{mergePullRequest(input:{}){id}}'",
        "mise exec -- bash -c 'gh pr merge 42'",
        "bash -s -- x <<'EOF'\ngh pr merge 42\nEOF",
        "bash <(echo 'gh pr merge 42')",
        "true || GH_REPO=o/r; gh pr merge 42",
    ],
    ids=["dynamic-query", "api-graphql", "runner", "bash-s", "process-substitution", "gh-repo"],
)
def test_unclear_forms_ask(tmp_path, cmd):
    out, _ = invoke(tmp_path, cmd, data=current_head())
    assert asked(out), out


@pytest.mark.parametrize(
    "cmd",
    [
        "cat q | source /dev/stdin; gh pr merge 42",
        "echo x | GH_REPO=o/r; gh pr merge 42",
        "false && export GH_REPO=o/r; gh pr merge 42",
        "source env.sh; gh pr merge 42",
        "eval 'GH_REPO=o/r'; gh pr merge 42",
        'eval "$CMD"; gh pr view 1 --json mergedAt',
        "ssh host 'gh pr merge 42'",
        "cd '$TOPLEVEL' && gh pr merge 42",
    ],
)
def test_more_unclear_forms_ask(tmp_path, cmd):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=5)
    out, _ = invoke(tmp_path, cmd, data=current_head())
    assert asked(out), out


@pytest.mark.parametrize(
    "cmd",
    [
        "GH_REPO=example-org/example-app gh pr merge 42",
        "bash scripts/check.sh && gh pr merge 42",
        'S=~/x; bash "$S/preflight.sh" 42 && gh pr merge 42',
        'bash "$CLAUDE_JOB_DIR/tmp/x.sh" && gh pr merge 42',
        "mise exec -- pytest -k merge",
        "find . -name gh",
        "gh api repos/$R/issues/1/comments -f body=merge-ready",
    ],
)
def test_clear_forms_stay_quiet(tmp_path, cmd):
    out, _ = invoke(tmp_path, cmd, data=current_head())
    assert not asked(out), out

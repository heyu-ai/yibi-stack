"""Reviewer output lifecycle, using only PATH stubs and disposable git repositories."""

import json
import os
import shutil
import signal
import subprocess  # nosec B404
import time
from pathlib import Path

import pytest
import test_agy_scripts
from reviewer_fixtures import stamp_raw

runtime_fixture = test_agy_scripts.agy_runtime_env

SCRIPTS = Path(__file__).resolve().parents[1]
REVIEW = "## Summary\n已檢查 seed.txt\n## Verdict\nLGTM\n"
EXTRACT = '{"verdict":"pass","summary":"沒有可整理的內容","findings":[]}'
VOICES = ["agy", "codex"]
STAGES = ["r1-stage1", "r1-stage2", "r2"]


@pytest.fixture(params=VOICES)
def reviewer(request, runtime_fixture, tmp_path):
    repo = runtime_fixture["repo"]
    env = runtime_fixture["env"]
    env.update(
        AGY_FAKE_CAPTURE="0", AGY_PRINT_TIMEOUT_SECS="480", MODE="success", VERSION="0.154.0"
    )
    review = repo / ".pr-review"
    (review / "gemini-r1-raw.md").unlink()
    (review / "gemini-r1-raw.md.stamp").unlink()
    voice = "gemini" if request.param == "agy" else "codex"
    stub = tmp_path / "bin" / "codex"
    stub.write_text("""#!/bin/bash
if [ "$1" = --version ]; then echo "codex-cli ${VERSION:-0.154.0}"; exit 0; fi
cat >/dev/null
echo called >> "$AGY_FAKE_ARGV"
cat "$AGY_FAKE_OUTPUT"
if [ -n "$MUTATE" ]; then echo changed >> "$MUTATE"; fi
if [ "$MODE" = quota ]; then echo "429 quota" >&2; exit 1; fi
""")
    stub.chmod(0o755)
    agy = tmp_path / "bin" / "agy"
    with agy.open("a") as script:
        script.write("""
if os.environ.get("MODE") == "quota":
    print("429 quota", file=sys.stderr)
    sys.exit(1)
""")

    def run(
        stage, output=REVIEW, *, cwd=repo, preflight=False, shell="bash", scripts=SCRIPTS, **options
    ):
        if voice == "gemini" and stage != "r1-stage2" and not preflight:
            test_agy_scripts.require_isolation()
        Path(env["AGY_FAKE_OUTPUT"]).write_text(output, encoding="utf-8")
        return subprocess.run(  # nosec B603
            [shell, str(scripts / f"{request.param}-{stage}.sh")],
            cwd=cwd,
            env={**env, "AGY_FAKE_CAPTURE": "1" if stage == "r1-stage2" else "0", **options},
            text=True,
            capture_output=True,
            timeout=30,
        )

    return review, voice, run


def test_quota_after_success(reviewer):
    review, voice, run = reviewer
    raw, data, report = [review / f"{voice}-r1{suffix}" for suffix in ("-raw.md", ".json", ".md")]
    assert run("r1-stage1").returncode == 0
    assert run("r1-stage2", EXTRACT.replace("沒有可整理的內容", "已檢查 seed.txt")).returncode == 0
    report.write_text("compact")
    old = {path: path.read_bytes() for path in (data, report, raw)}
    result = run("r1-stage1", "", MODE="quota")
    assert result.returncode == 1, result.stderr
    assert "429 quota" in (review / f"{voice}-r1.stage1.log").read_text()
    for path, contents in old.items():
        assert not path.exists()
        assert Path(f"{path}.prev").read_bytes() == contents
    assert Path(f"{raw}.failed").stat().st_size == 0


@pytest.mark.parametrize("body", ["", " \t\r\n", None])
def test_empty_raw_never_calls_extractor(reviewer, tmp_path, body):
    review, voice, run = reviewer
    if body is not None:
        (review / f"{voice}-r1-raw.md").write_text(body)
        stamp_raw(review / f"{voice}-r1-raw.md")
    data = review / f"{voice}-r1.json"
    data.write_text("old")
    result = run("r1-stage2", EXTRACT)
    assert result.returncode != 0 and "[FAIL]" in result.stderr
    assert not (tmp_path / "agy_argv.txt").exists()
    assert not data.exists()
    assert Path(f"{data}.prev").read_text() == "old"


def outputs(review, voice, stage):
    if stage == "r2":
        return [review / f"{voice}-r2.{ext}" for ext in ("md", "json")]
    names = [".json", ".md"]
    if stage == "r1-stage1":
        names.insert(0, "-raw.md")
    if voice == "gemini":
        names.append(".json.tmp")
    return [review / f"{voice}-r1{name}" for name in names]


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("failure", ["prompt", "gate"])
def test_preflight_rotates_all_outputs(reviewer, tmp_path, stage, failure):
    review, voice, run = reviewer
    paths = outputs(review, voice, stage)
    for path in paths:
        path.write_text("obsolete")
    if stage == "r1-stage2":
        raw = review / f"{voice}-r1-raw.md"
        raw.write_text(REVIEW)
        stamp_raw(raw)
    opts = {}
    if failure == "prompt":
        prompt = {
            "r1-stage1": review / "prompt-r1.md",
            "r1-stage2": tmp_path / "home/.agents/skills/pr-cycle-deep/prompts/extract-r1.md",
            "r2": review / "prompt-r2.md",
        }[stage]
        prompt.unlink()
    elif voice == "gemini":
        opts["AGY_PRINT_TIMEOUT_SECS"] = "0"
    elif stage == "r1-stage2":
        (review / f"{voice}-r1-raw.md").write_text("\u3000")
        stamp_raw(review / f"{voice}-r1-raw.md")
    else:
        opts["VERSION"] = "0.149.0"
    result = run(stage, preflight=True, **opts)
    assert result.returncode != 0 and "[FAIL]" in result.stderr
    for path in paths:
        assert not path.exists()
        assert Path(f"{path}.prev").read_text() == "obsolete"


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("mode", ["quota", "blank"])
def test_failed_model_cannot_publish(reviewer, stage, mode):
    review, voice, run = reviewer
    if stage == "r1-stage2":
        (review / f"{voice}-r1-raw.md").write_text(REVIEW)
        stamp_raw(review / f"{voice}-r1-raw.md")
    paths = outputs(review, voice, stage)
    for path in paths:
        path.write_text("old")
    body = " \t\n" if mode == "blank" else "partial"
    result = run(stage, body, MODE=mode)
    assert result.returncode != 0 and "[FAIL]" in result.stderr
    for path in paths:
        assert not path.exists()
        assert Path(f"{path}.prev").read_text() == "old"
    assert not (review / f"{voice}-extract-input.md").exists()
    assert Path(f"{paths[0]}.failed").read_text() == body


def test_sigterm_after_output(runtime_fixture, tmp_path):
    repo = runtime_fixture["repo"]
    stub = tmp_path / "bin/codex"
    stub.write_text("""#!/bin/bash
if [ "$1" = --version ]; then echo codex-cli 0.154.0; exit; fi
echo '## Summary'
kill -TERM "$PPID"
""")
    stub.chmod(0o755)
    result = subprocess.run(  # nosec B603
        ["bash", str(SCRIPTS / "codex-r1-stage1.sh")],
        cwd=repo,
        env=runtime_fixture["env"],
        capture_output=True,
        timeout=20,
    )
    assert result.returncode != 0
    raw = repo / ".pr-review/codex-r1-raw.md"
    assert not raw.exists()
    assert Path(f"{raw}.failed").read_text() == "## Summary\n"


def test_rotation_failure_stops_before_model(reviewer, tmp_path):
    review, voice, run = reviewer
    data = review / f"{voice}-r1.json"
    data.write_text("old")
    Path(f"{data}.prev").mkdir()
    (review / f"{voice}-r1-raw.md").write_text(REVIEW)
    stamp_raw(review / f"{voice}-r1-raw.md")
    result = run("r1-stage2", EXTRACT)
    assert result.returncode != 0 and "[FAIL]" in result.stderr
    assert not (tmp_path / "agy_argv.txt").exists()
    assert data.read_text() == "old"


@pytest.mark.parametrize("locale", ["C", "zh_TW.UTF-8"])
@pytest.mark.parametrize("finding", [False, True])
def test_extract_twice_in_linked_worktree(reviewer, tmp_path, locale, finding):
    review, voice, run = reviewer
    linked = tmp_path / "linked worktree"
    subprocess.run(  # nosec B603 B607
        ["git", "worktree", "add", "--detach", str(linked)], cwd=review.parent, check=True
    )
    folder = shutil.copytree(review, linked / ".pr-review")
    sub = linked / "sub directory"
    sub.mkdir()
    raw = folder / f"{voice}-r1-raw.md"
    raw.write_text(
        "## Findings\nseed.txt:1 有問題\n## Verdict\nNEEDS_CHANGES"
        if finding
        else "Verdict: LGTM\n"
    )
    stamp_raw(raw)
    other = "codex" if voice == "gemini" else "gemini"
    (folder / f"{other}-r1.json").write_text("keep")
    unchanged = {p: p.read_bytes() for p in folder.iterdir()}
    data = folder / f"{voice}-r1.json"
    report = folder / f"{voice}-r1.md"
    for attempt in range(2):
        expected = {
            "verdict": "fail" if finding else "pass",
            "summary": f"已檢查 seed.txt 第 {attempt} 次",
            "findings": [{"file": "seed.txt", "line": 1}] if finding else [],
        }
        result = run("r1-stage2", json.dumps(expected, ensure_ascii=False), cwd=sub, LC_ALL=locale)
        assert result.returncode == 0, result.stderr
        assert json.loads(data.read_text()) == expected
        assert not report.exists()
        if not attempt:
            assert not Path(f"{data}.prev").exists()
            previous = data.read_bytes()
            report.write_text("compact")
        else:
            assert Path(f"{data}.prev").read_bytes() == previous
            assert Path(f"{report}.prev").read_text() == "compact"
        assert all(p.read_bytes() == body for p, body in unchanged.items())


@pytest.mark.parametrize("stage", ["r1-stage1", "r2"])
def test_review_twice(reviewer, stage):
    review, voice, run = reviewer
    output = outputs(review, voice, stage)[0]
    for body in ("## Verdict\nLGTM\n", REVIEW):
        result = run(stage, body)
        assert result.returncode == 0, result.stderr
        assert output.read_text() == body
    assert Path(f"{output}.prev").read_text() == "## Verdict\nLGTM\n"


def test_missing_diff_invalidates_raw(reviewer):
    review, voice, run = reviewer
    (review / "diff.patch").unlink()
    raw = review / f"{voice}-r1-raw.md"
    raw.write_text(REVIEW)
    result = run("r1-stage1", preflight=True)
    assert result.returncode != 0 and "diff.patch" in result.stderr
    assert not raw.exists()
    assert Path(f"{raw}.prev").read_text() == REVIEW


def test_failed_rename_is_reported(reviewer):
    review, voice, run = reviewer
    (review / f"{voice}-r1-raw.md").write_text(REVIEW)
    stamp_raw(review / f"{voice}-r1-raw.md")
    dest = review / f"{voice}-r1.json.failed"
    dest.mkdir()
    # agy fails in JSON conversion after opening the final destination.
    result = run("r1-stage2", "Reviewed seed.txt" if voice == "gemini" else "  ")
    assert result.returncode != 0 and "[FAIL]" in result.stderr
    assert str(dest) in result.stderr
    assert not (review / f"{voice}-extract-input.md").exists()


@pytest.mark.parametrize("change", ["missing", "corrupt", "diff.patch", "prompt-r1.md", "raw"])
def test_reject_stale_raw(reviewer, tmp_path, change):
    review, voice, run = reviewer
    raw = review / f"{voice}-r1-raw.md"
    raw.write_text(REVIEW)
    stamp = stamp_raw(raw)
    if change == "missing":
        stamp.unlink()
    elif change == "corrupt":
        stamp.write_text("{")
    else:
        (raw if change == "raw" else review / change).write_text("changed")
    result = run("r1-stage2", EXTRACT)
    assert result.returncode != 0 and "[FAIL]" in result.stderr and "Stage 1" in result.stderr
    assert not (tmp_path / "agy_argv.txt").exists()
    assert not (review / f"{voice}-r1.json").exists()


@pytest.mark.parametrize("body", ["\ufeff", "\u200b\u200c\u200d\u2060\x00 \n", "中文", "ASCII"])
def test_visible_raw(reviewer, body):
    review, voice, run = reviewer
    raw = review / f"{voice}-r1-raw.md"
    raw.write_text(body)
    stamp_raw(raw)
    result = run("r1-stage2", EXTRACT.replace("沒有可整理的內容", "seed.txt"))
    assert (result.returncode == 0) == (body in ("中文", "ASCII")), result.stderr


def test_stage1_invalidates_stamp_before_preflight(reviewer):
    review, voice, run = reviewer
    raw = review / f"{voice}-r1-raw.md"
    raw.write_text(REVIEW)
    stamp = stamp_raw(raw)
    (review / "prompt-r1.md").unlink()
    assert run("r1-stage1", preflight=True).returncode != 0
    assert not stamp.exists()


@pytest.mark.parametrize("name", ["diff.patch", "prompt-r1.md"])
def test_hash_before_model(reviewer, name, tmp_path):
    scripts = SCRIPTS
    review, voice, run = reviewer
    if voice == "gemini":
        # 真實隔離環境禁止改動工作樹，在腳本副本用替身模擬外部寫入。
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        for src in SCRIPTS.iterdir():
            if src.suffix in (".sh", ".py"):
                shutil.copy2(src, scripts / src.name)
        (scripts / "agy_isolate.py").write_text(
            "import os, pathlib\n"
            "pathlib.Path(os.environ['MUTATE']).write_text('changed')\n"
            "print('## Verdict\\nLGTM seed.txt')\n"
        )
    original = (review / name).read_bytes()
    assert (
        run("r1-stage1", preflight=True, scripts=scripts, MUTATE=str(review / name)).returncode == 0
    )
    assert run("r1-stage2", EXTRACT).returncode != 0
    (review / name).write_bytes(original)
    assert run("r1-stage2", EXTRACT).returncode == 0


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh unavailable")
@pytest.mark.parametrize("mode", ["success", "quota"])
def test_zsh_exit(reviewer, mode):
    review, voice, run = reviewer
    raw = review / f"{voice}-r1-raw.md"
    raw.write_text(REVIEW)
    stamp_raw(raw)
    result = run(
        "r1-stage2", EXTRACT.replace("沒有可整理的內容", "seed.txt"), shell="zsh", MODE=mode
    )
    assert "read-only variable" not in result.stderr
    assert result.returncode == (0 if mode == "success" else 1), result.stderr
    suffix = "" if mode == "success" else ".failed"
    assert (review / f"{voice}-r1.json{suffix}").is_file()


@pytest.mark.parametrize("suffix", ["", ".stamp"])
def test_publish_failure(runtime_fixture, tmp_path, suffix):
    repo = runtime_fixture["repo"]
    raw = repo / ".pr-review/codex-r1-raw.md"
    stub = tmp_path / "bin/codex"
    stub.write_text("""#!/bin/bash
if [ "$1" = --version ]; then echo codex-cli 0.154.0; exit; fi
echo '## Summary'
mkdir "$BLOCK"
exit 0
""")
    stub.chmod(0o755)
    result = subprocess.run(  # nosec B603
        ["bash", str(SCRIPTS / "codex-r1-stage1.sh")],
        cwd=repo,
        env={**runtime_fixture["env"], "BLOCK": f"{raw}{suffix}"},
        capture_output=True,
        timeout=20,
    )
    assert result.returncode != 0 and b"[FAIL]" in result.stderr
    assert not raw.is_file()
    assert Path(f"{raw}.failed").read_text() == "## Summary\n"


@pytest.mark.parametrize("order", ["kill", "B_then_failed_A", "A_then_B"])
def test_overlapping_runs(runtime_fixture, tmp_path, order):
    repo = runtime_fixture["repo"]
    raw = repo / ".pr-review/codex-r1-raw.md"
    stub = tmp_path / "bin/codex"
    stub.write_text("""#!/bin/bash
if [ "$1" = --version ]; then echo codex-cli 0.154.0; exit; fi
echo "## Summary $ID"
touch "$SYNC/$ID.ready"
while [ ! -f "$SYNC/$ID.go" ]; do sleep 0.02; done
echo "done $ID"
exit "$RC"
""")
    stub.chmod(0o755)
    processes = []

    def start(label, rc):
        proc = subprocess.Popen(  # nosec B603
            ["bash", str(SCRIPTS / "codex-r1-stage1.sh")],
            cwd=repo,
            start_new_session=True,
            env={**runtime_fixture["env"], "ID": label, "SYNC": str(tmp_path), "RC": str(rc)},
        )
        processes.append(proc)
        for _ in range(500):
            if (tmp_path / f"{label}.ready").exists():
                return proc
            assert proc.poll() is None
            time.sleep(0.02)
        pytest.fail("model never started")

    def finish(proc, label):
        (tmp_path / f"{label}.go").touch()
        assert proc.wait(timeout=10) == 0
        assert raw.read_text() == f"## Summary {label}\ndone {label}\n"

    try:
        a = start("A", int(order == "B_then_failed_A"))
        if order == "kill":
            os.killpg(a.pid, signal.SIGKILL)
            assert a.wait(timeout=10) == -signal.SIGKILL
            assert not raw.exists()
            return
        b = start("B", 0)
        if order == "A_then_B":
            finish(a, "A")
            finish(b, "B")
        else:
            finish(b, "B")
            (tmp_path / "A.go").touch()
            assert a.wait(timeout=10) != 0
            assert raw.read_text() == "## Summary B\ndone B\n"
            assert Path(f"{raw}.failed").read_text() == "## Summary A\ndone A\n"
    finally:
        for proc in processes:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh unavailable")
@pytest.mark.parametrize("stage", ["r1-stage1", "r2"])
@pytest.mark.parametrize("mode", ["success", "quota"])
def test_zsh_review_stages(reviewer, stage, mode):
    review, voice, run = reviewer
    result = run(stage, shell="zsh", MODE=mode)
    assert result.returncode == (0 if mode == "success" else 1), result.stderr
    output = outputs(review, voice, stage)[0]
    assert output.is_file() == (mode == "success")
    assert Path(f"{output}.failed").is_file() == (mode == "quota")

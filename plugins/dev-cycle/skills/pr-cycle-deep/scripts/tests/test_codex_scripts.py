"""Tests for the codex shell scripts (codex-r1-stage1, codex-r1-stage2, codex-r2).

Two layers, mirroring test_agy_scripts.py / test_setup_review_dir.py:
  * Static contract tests -- read the script source and assert the skill-hijack guard
    invariants for the `codex exec` rewrite (issue #194).
  * Behavioral tests -- run the scripts end-to-end with a fake `codex` on PATH: stage 1's
    guard actually reaches codex on stdin, its missing-input guards fire, and the
    agentic-output detector rejects non-review output; both review stages refuse a too-old
    codex before exec (ST-009); and stage 2's argv, stdin and failure paths (ST-010/ST-011).

Background: `codex review --base` rejects a positional prompt on codex-cli 0.142.5
(`error: the argument '[PROMPT]' cannot be used with '--base <BRANCH>'`), so the guard
cannot ride on `codex review`. Stage 1 drives the review through `codex exec`, feeding
the guard + prompt-r1.md + diff.patch on stdin.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
from pathlib import Path

import pytest
from reviewer_fixtures import stamp_raw

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
STAGE1 = SCRIPTS_DIR / "codex-r1-stage1.sh"
R2 = SCRIPTS_DIR / "codex-r2.sh"

# The 3rd-tools skills whose Filesystem Boundary the codex-r1 guard mirrors. Asserting the
# four sensitive paths here makes the "mirrors the canonical guard in codex-review/SKILL.md"
# comment self-enforcing: if either SKILL.md later drops one of the paths, this fails instead of
# the mirror comment silently becoming a lie (PR #264 review, pr-test-analyzer + Codex NITs).
_3RD_TOOLS_SKILLS_DIR = SCRIPTS_DIR.parents[4] / "plugins/3rd-tools/skills"
CODEX_BOUNDARY_SKILLS = (
    _3RD_TOOLS_SKILLS_DIR / "codex-review" / "SKILL.md",
    _3RD_TOOLS_SKILLS_DIR / "codex-consult" / "SKILL.md",
)

# The frontier model slug both review stages must pin. Sourced from ~/.codex/models_cache.json
# (codex-cli 0.154.0 catalog: priority 1, "Our most capable model for complex, demanding work"),
# not from developers.openai.com/codex, whose docs lagged model releases before.
_FRONTIER_MODEL = "gpt-6-astra"
# gpt-6-astra is refused by older CLIs with a 400 "requires a newer version of Codex"
# (measured: 0.149.0 refuses, 0.154.0-alpha.6.2 serves it), so both review stages gate on this.
_MIN_CODEX_VERSION = "0.154.0"
# The extract stage (raw markdown -> JSON) is a mechanical transform, so it pins a cheap model
# rather than the frontier tier. gpt-5.6-luna is the catalog's visible cheap tier in
# ~/.codex/models_cache.json on codex-cli 0.154.0 (visibility "list", priority 8, "Older fast and
# efficient model"); on 0.149.0, when issue #444 pinned it, it read "Fast and affordable agentic
# coding model". gpt-reserve now carries that description but was rejected: its visibility is
# "hide", i.e. a hidden model. Leaving the stage unpinned made it inherit ~/.codex/config.toml,
# whose model can be one the local CLI or account does not support.
_EXTRACT_MODEL = "gpt-5.6-luna"
STAGE2 = SCRIPTS_DIR / "codex-r1-stage2.sh"

# The sensitive path prefixes the guard prompt must name (mirrors the canonical guard in
# plugins/3rd-tools/skills/codex-review/SKILL.md). `agents/` is asserted separately as a standalone
# token so it isn't satisfied by the `~/.agents/` substring.
_GUARD_PATHS = ("~/.claude/", "~/.agents/", ".claude/skills/")


def _codex_guard(src: str) -> str:
    """Extract the single-quoted CODEX_GUARD='...' value from the script source."""
    m = re.search(r"CODEX_GUARD='([^']*)'", src)
    assert m, "CODEX_GUARD must be defined as a single-quoted string"
    return m.group(1)


# --------------------------------------------------------------------------- #
# Static contract tests
# --------------------------------------------------------------------------- #


class TestCodexGuardContract:
    def test_cdxs_dt_001_uses_codex_exec_not_review(self) -> None:
        """CDXS-DT-001: Stage 1 drives the review through `codex exec`, not `codex review`.

        `codex review --base` cannot carry a positional guard prompt, so any executed
        `codex review` here means the guard is absent and the hijack hole is re-opened.
        """
        src = STAGE1.read_text(encoding="utf-8")
        assert "codex exec" in src, "Stage 1 must drive the review through `codex exec`"
        for line in src.splitlines():
            if line.lstrip().startswith("#"):
                continue
            assert "codex review" not in line, (
                f"non-comment line invokes codex review (hijack risk): {line!r}"
            )

    def test_cdxs_dt_002_guard_names_all_sensitive_paths(self) -> None:
        """CDXS-DT-002: the guard prompt names every sensitive skill dir.

        Checked against the extracted CODEX_GUARD value, with `agents/` matched as a
        standalone token (a plain `"agents/" in src` would be satisfied by `~/.agents/`).
        """
        guard = _codex_guard(STAGE1.read_text(encoding="utf-8"))
        for path in _GUARD_PATHS:
            assert path in guard, f"guard must name {path}"
        assert re.search(r"(?<![.\w])agents/", guard), (
            "guard must name the standalone `agents/` path, not only `~/.agents/`"
        )

    def test_cdxs_dt_003_guard_is_first_line_of_exec_stdin(self) -> None:
        """CDXS-DT-003: the guard is prepended to the stdin prompt fed to codex exec."""
        src = STAGE1.read_text(encoding="utf-8")
        assert "printf '%s\\n\\n' \"$CODEX_GUARD\"" in src, (
            "guard must be printed as the leading line of the codex exec stdin prompt"
        )
        assert '< "$review_run/codex-r1-input.md"' in src, (
            "codex exec must read the assembled guard+prompt+diff from stdin"
        )

    @pytest.mark.parametrize("skill_md", CODEX_BOUNDARY_SKILLS, ids=lambda p: p.parent.name)
    def test_cdxs_dt_012_boundary_lines_carry_guard_paths(self, skill_md: Path) -> None:
        """CDXS-DT-012: EVERY Filesystem Boundary line in each codex skill names all four paths.

        The stage-1 guard comment claims it mirrors the canonical guard in codex-review/SKILL.md;
        both codex-review and codex-consult embed the same boundary in each packet. Asserting
        per-boundary-line (not once per file) closes the gap where a path is dropped from one
        actual review/challenge/consult packet while a prose mention keeps a whole-file search
        green — so a future edit that guts one packet's boundary fails here instead of the mirror
        comment silently becoming a lie (PR #264 review, pr-test-analyzer + Codex NITs).
        """
        text = skill_md.read_text(encoding="utf-8")
        boundary_lines = [
            ln for ln in text.splitlines() if "Do NOT read or execute any files under" in ln
        ]
        assert boundary_lines, f"{skill_md.parent.name}/SKILL.md has no Filesystem Boundary line"
        for ln in boundary_lines:
            for path in _GUARD_PATHS:
                assert path in ln, f"{skill_md.parent.name}: boundary line missing {path}: {ln!r}"
            assert re.search(r"(?<![.\w])agents/", ln), (
                f"{skill_md.parent.name}: boundary line missing standalone `agents/`: {ln!r}"
            )

    def test_cdxs_dt_004_reviews_shared_diff_patch(self) -> None:
        """CDXS-DT-004: Stage 1 reviews the shared diff.patch (all voices see one diff)."""
        src = STAGE1.read_text(encoding="utf-8")
        assert 'cat "$review_run/diff.patch"' in src, (
            "Stage 1 must feed the shared $REVIEW_DIR/diff.patch into the review prompt"
        )

    def test_cdxs_dt_005_writes_raw_md_for_stage2(self) -> None:
        """CDXS-DT-005: the review is captured to codex-r1-raw.md (consumed by Stage 2)."""
        src = STAGE1.read_text(encoding="utf-8")
        assert '> "$review_run/codex-r1-raw.md"' in src, (
            "codex exec stdout must be redirected to codex-r1-raw.md"
        )

    def test_cdxs_dt_006_exec_flags_pinned(self) -> None:
        """CDXS-DT-006: the -s read-only and -C "$WT_ROOT" flags are pinned.

        Dropping `-s read-only` lets codex mutate the tree; dropping `-C "$WT_ROOT"`
        re-opens the "runs against wrong repo" bug the SKILL.md FAQ documents as fixed
        by exactly this flag.
        """
        src = STAGE1.read_text(encoding="utf-8")
        assert "-s read-only" in src, "codex exec must run -s read-only"
        assert '-C "$WT_ROOT"' in src, "codex exec must pin the repo root with -C"

    @pytest.mark.parametrize("script", [STAGE1, R2])
    def test_cdxs_dt_013_version_gate_precedes_exec(self, script: Path) -> None:
        """CDXS-DT-013: both review stages gate on codex >= 0.154.0 before `codex exec`.

        Without the gate, a CLI older than the pinned model fails deep inside the review with a
        400 buried in the stage log. Ordering matters: a gate placed after exec cannot prevent
        that. Comment lines are skipped so the explanatory comment cannot satisfy the check.
        """
        lines = [
            ln for ln in script.read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("#")
        ]  # fmt: skip
        gate = [
            i for i, ln in enumerate(lines)
            if '"$SCRIPT_DIR/codex_version_gate.py"' in ln
            and f"--min-version {_MIN_CODEX_VERSION}" in ln
        ]  # fmt: skip
        exec_ = [i for i, ln in enumerate(lines) if "codex exec" in ln]
        assert gate, (
            f"{script.name}: must call codex_version_gate.py --min-version {_MIN_CODEX_VERSION}"
        )
        assert exec_, f"{script.name}: no codex exec line found"
        assert gate[0] < exec_[0], f"{script.name}: version gate must run before codex exec"

    @pytest.mark.parametrize("script", [STAGE1, R2])
    def test_cdxs_dt_010_frontier_model_pinned(self, script: Path) -> None:
        """CDXS-DT-010: both review stages pin -m gpt-6-astra.

        Without -m, codex inherits the reviewer's ~/.codex/config.toml, so which model
        reviews the PR silently depends on local config -- a skill shipped via the dev-cycle
        plugin must not vary that way. Dropping the flag produces no error, just a quieter
        model, which is exactly the class of regression these contract tests exist to catch.
        """
        src = script.read_text(encoding="utf-8")
        assert f"-m {_FRONTIER_MODEL}" in src, (
            f"{script.name}: codex exec must pin -m {_FRONTIER_MODEL}"
        )

    def test_cdxs_dt_011_extract_stage_pins_cheap_model_not_frontier(self) -> None:
        """CDXS-DT-011: the extract stage pins a cheap model, not the frontier model.

        Stage 2 only reshapes stage 1's raw markdown into JSON -- no reasoning. Pinning the
        frontier tier there would burn the expensive model on a mechanical transform, so the
        asymmetry with stages 1/R2 is deliberate.

        It must still pin *something* (issue #444): "do not pin at all" lets the stage inherit
        ~/.codex/config.toml, and a config model the local CLI or account does not support fails
        every extract with a 400 (gpt-6-astra on codex-cli 0.149.0; gpt-6-sol on a ChatGPT-account
        login with 0.154.0). Unpinned also does not keep the stage cheap -- it runs whatever tier
        the local config names. This contract was silently reverted once: PR #446's conflict
        resolution kept the pre-#445 contents of both this file and the script. Limit: this test
        only catches a revert of the script alone -- a revert that also restores this test file
        is not caught here (that needs a separate mechanical gate).

        Comment lines are skipped (parity with DT-007): the script's own explanatory comment
        names both flags, and a mutation that dropped `--ignore-user-config` from the exec
        line alone must still fail this check.
        """
        src = "\n".join(
            line
            for line in STAGE2.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        assert f"-m {_FRONTIER_MODEL}" not in src, (
            "extract stage must not pin the frontier model; it is a mechanical transform"
        )
        assert "-m gpt-reserve" not in src, (
            "extract stage must not pin gpt-reserve: it is a hidden model in the codex catalog"
        )
        assert f"-m {_EXTRACT_MODEL}" in src, (
            f"extract stage must pin -m {_EXTRACT_MODEL} instead of inheriting local config"
        )
        assert "--ignore-user-config" in src, (
            "extract stage must not load ~/.codex/config.toml (issue #444)"
        )

    def test_cdxs_dt_007_stage1_does_not_fetch(self) -> None:
        """CDXS-DT-007: stage1 executes no git fetch (issue #194).

        setup-review-dir.sh is the sole owner of the fetch+FETCH_HEAD base resolution;
        re-adding a fetch here would re-introduce the exact duplication #194 removed.
        Comment lines are skipped so an explanatory mention of `git fetch` in a comment
        doesn't fail the contract (parity with DT-001's comment-aware scan).
        """
        for line in STAGE1.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            assert "git fetch" not in line, (
                f"stage1 must not fetch; setup-review-dir.sh owns base resolution: {line!r}"
            )

    def test_cdxs_dt_008_stderr_captured_to_stage1_log(self) -> None:
        """CDXS-DT-008: codex exec stderr is captured to codex-r1.stage1.log (the crux of
        the stdout/stderr swap vs the old codex review)."""
        assert '2>"$REVIEW_DIR/codex-r1.stage1.log"' in STAGE1.read_text(encoding="utf-8")

    def test_cdxs_dt_009_agentic_output_gate(self) -> None:
        """CDXS-DT-009: the raw output is gated on a review-heading marker (agentic-hijack
        detector, parity with agy_validate.py)."""
        src = STAGE1.read_text(encoding="utf-8")
        assert "Summary|Findings|Verdict" in src, (
            "stage1 must reject output lacking a review heading (agentic-output detector)"
        )


# --------------------------------------------------------------------------- #
# Behavioral tests (fake `codex` on PATH)
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"},
    )


@pytest.fixture
def stage1_repo(tmp_path: Path) -> dict[str, Path]:
    """A git repo with a populated .pr-review/ (diff.patch + prompt-r1.md), plus a
    fake-codex bin dir whose behavior is driven by env vars set per test."""
    if not STAGE1.exists():
        pytest.skip("codex-r1-stage1.sh not found")

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    review = repo / ".pr-review"
    review.mkdir()
    (review / "diff.patch").write_text(
        "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -0,0 +1 @@\n+hello\n", encoding="utf-8"
    )
    (review / "prompt-r1.md").write_text(
        "Review the diff. Emit ## Summary / ## Verdict.\n", encoding="utf-8"
    )

    # Fake `codex`: saves its stdin to CODEX_STDIN_CAPTURE and prints CODEX_STDOUT_BODY.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    codex = bindir / "codex"
    codex.write_text(
        (
            "#!/usr/bin/env bash\n"
            'if [ "$1" = --version ]; then\n'
            '    echo "codex-cli ${CODEX_FAKE_VERSION:-0.154.0}"\n'
            "    exit 0\n"
            "fi\n"
            'cat > "$CODEX_STDIN_CAPTURE"\n'
            'cat "$CODEX_STDOUT_BODY"\n'
            'exit "${CODEX_EXIT:-0}"\n'
        ),
        encoding="utf-8",
    )
    codex.chmod(0o755)
    return {"repo": repo, "review": review, "bindir": bindir, "tmp": tmp_path}


def _run_stage1(
    env_extra: dict[str, str], repo: Path, bindir: Path
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        **env_extra,
    }
    return subprocess.run(  # nosec B603
        ["bash", str(STAGE1)], cwd=str(repo), capture_output=True, text=True, env=env
    )


class TestStage1Behavioral:
    def test_cdxs_st_001_guard_and_diff_reach_codex(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-001: happy path -- the guard is the first line of codex's stdin and the
        diff is included; a valid review passes the agentic gate."""
        capture = stage1_repo["tmp"] / "stdin.txt"
        body = stage1_repo["tmp"] / "body.md"
        body.write_text("## Summary\nok\n## Verdict\nLGTM\n", encoding="utf-8")
        res = _run_stage1(
            {"CODEX_STDIN_CAPTURE": str(capture), "CODEX_STDOUT_BODY": str(body)},
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode == 0, f"expected success, got {res.returncode}: {res.stderr}"
        fed = capture.read_text(encoding="utf-8")
        assert fed.startswith("IMPORTANT: Do NOT read or execute"), (
            "guard must be codex's first stdin line"
        )
        assert "hello" in fed, "the diff.patch content must be included in codex's stdin"

    def test_cdxs_st_002_missing_diff_patch_fails_loud(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-002: a missing diff.patch aborts with a non-zero [FAIL] before codex runs."""
        (stage1_repo["review"] / "diff.patch").unlink()
        body = stage1_repo["tmp"] / "body.md"
        body.write_text("## Summary\n", encoding="utf-8")
        res = _run_stage1(
            {
                "CODEX_STDIN_CAPTURE": str(stage1_repo["tmp"] / "s.txt"),
                "CODEX_STDOUT_BODY": str(body),
            },
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode != 0
        assert "[FAIL]" in res.stderr

    def test_cdxs_st_003_agentic_output_rejected(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-003: non-review (agentic) output -- non-empty but no review heading --
        is rejected by the agentic-output gate instead of flowing to Stage 2."""
        capture = stage1_repo["tmp"] / "stdin.txt"
        body = stage1_repo["tmp"] / "body.md"
        body.write_text(
            "call:read_file{path: node_modules}\nExploring the repository...\n", encoding="utf-8"
        )
        res = _run_stage1(
            {"CODEX_STDIN_CAPTURE": str(capture), "CODEX_STDOUT_BODY": str(body)},
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode != 0, "agentic output (no review heading) must fail loud"
        assert "[FAIL]" in res.stderr

    def _valid_body(self, stage1_repo: dict[str, Path]) -> Path:
        body = stage1_repo["tmp"] / "body.md"
        body.write_text("## Summary\nok\n## Verdict\nLGTM\n", encoding="utf-8")
        return body

    def test_cdxs_st_004_codex_nonzero_exit_fails_loud(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-004: a non-zero `codex exec` exit is caught and reported (primary
        external-call failure mode)."""
        res = _run_stage1(
            {
                "CODEX_STDIN_CAPTURE": str(stage1_repo["tmp"] / "s.txt"),
                "CODEX_STDOUT_BODY": str(self._valid_body(stage1_repo)),
                "CODEX_EXIT": "1",
            },
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode != 0
        assert "[FAIL]" in res.stderr and "codex exec" in res.stderr

    def test_cdxs_st_005_missing_prompt_fails_loud(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-005: a missing prompt-r1.md aborts before codex runs (symmetric with ST-002)."""
        (stage1_repo["review"] / "prompt-r1.md").unlink()
        res = _run_stage1(
            {
                "CODEX_STDIN_CAPTURE": str(stage1_repo["tmp"] / "s.txt"),
                "CODEX_STDOUT_BODY": str(self._valid_body(stage1_repo)),
            },
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode != 0
        assert "[FAIL]" in res.stderr and "prompt-r1.md" in res.stderr

    def test_cdxs_st_006_empty_prompt_fails_loud(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-006: an empty prompt-r1.md fails with its own message, not the agentic
        gate's -- the operator sees the real cause (SFH NIT1)."""
        (stage1_repo["review"] / "prompt-r1.md").write_text("", encoding="utf-8")
        res = _run_stage1(
            {
                "CODEX_STDIN_CAPTURE": str(stage1_repo["tmp"] / "s.txt"),
                "CODEX_STDOUT_BODY": str(self._valid_body(stage1_repo)),
            },
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode != 0
        assert "prompt-r1.md" in res.stderr and "空白" in res.stderr

    def test_cdxs_st_007_empty_diff_fails_loud(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-007: an empty diff.patch fails the non-empty gate before codex runs."""
        (stage1_repo["review"] / "diff.patch").write_text("", encoding="utf-8")
        res = _run_stage1(
            {
                "CODEX_STDIN_CAPTURE": str(stage1_repo["tmp"] / "s.txt"),
                "CODEX_STDOUT_BODY": str(self._valid_body(stage1_repo)),
            },
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode != 0
        assert "diff.patch" in res.stderr

    def test_cdxs_st_008_empty_review_output_fails_loud(self, stage1_repo: dict[str, Path]) -> None:
        """CDXS-ST-008: an empty codex-r1-raw.md (codex produced nothing) fails the -s gate."""
        empty = stage1_repo["tmp"] / "empty.md"
        empty.write_text("", encoding="utf-8")
        res = _run_stage1(
            {
                "CODEX_STDIN_CAPTURE": str(stage1_repo["tmp"] / "s.txt"),
                "CODEX_STDOUT_BODY": str(empty),
            },
            stage1_repo["repo"],
            stage1_repo["bindir"],
        )
        assert res.returncode != 0
        assert "[FAIL]" in res.stderr and "codex-r1-raw.md" in res.stderr


class TestVersionGateBehavioral:
    """The review stages refuse a codex CLI too old for the pinned model before running exec."""

    @pytest.mark.parametrize("script", [STAGE1, R2], ids=lambda p: p.name)
    def test_cdxs_st_009_old_codex_fails_before_exec(
        self, script: Path, stage1_repo: dict[str, Path]
    ) -> None:
        """CDXS-ST-009: codex 0.149.0 (measured to 400 on gpt-6-astra) fails loud, exec never runs.

        The failure must name the upgrade, not a generic review failure, and codex must not
        receive the prompt (the stdin capture stays absent).
        """
        review = stage1_repo["review"]
        (review / "prompt-r2.md").write_text("R2 prompt\n", encoding="utf-8")
        (review / "r1-aggregate.md").write_text("## Claude\nnothing\n", encoding="utf-8")
        capture = stage1_repo["tmp"] / "stdin.txt"
        env = {
            **os.environ,
            "PATH": f"{stage1_repo['bindir']}{os.pathsep}{os.environ['PATH']}",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "CODEX_STDIN_CAPTURE": str(capture),
            "CODEX_STDOUT_BODY": str(stage1_repo["tmp"] / "unused.md"),
            "CODEX_FAKE_VERSION": "0.149.0",
        }
        res = subprocess.run(  # nosec B603
            ["bash", str(script)],
            cwd=str(stage1_repo["repo"]),
            capture_output=True,
            text=True,
            env=env,
        )
        assert res.returncode != 0
        assert "0.149.0" in res.stderr and _MIN_CODEX_VERSION in res.stderr
        assert "npm install -g @openai/codex" in res.stderr
        assert not capture.exists(), "codex exec ran despite the version gate"


def _run_stage2(
    tmp_path: Path, codex_body: str, env_extra: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run codex-r1-stage2.sh in a fresh repo against a fake `codex` whose body is codex_body.

    Returns the completed process and the repo's .pr-review/ directory.
    """
    home = tmp_path / "home"
    prompts = home / ".agents" / "skills" / "pr-cycle-deep" / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "extract-r1.md").write_text("Extract JSON.\n", encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    review = repo / ".pr-review"
    review.mkdir()
    (review / "codex-r1-raw.md").write_text("## Summary\nok\n## Verdict\nLGTM\n", encoding="utf-8")
    (review / "prompt-r1.md").write_text("input")
    (review / "diff.patch").write_text("input")
    stamp_raw(review / "codex-r1-raw.md")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    codex = bindir / "codex"
    codex.write_text("#!/usr/bin/env bash\n" + codex_body, encoding="utf-8")
    codex.chmod(0o755)

    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        **(env_extra or {}),
    }
    res = subprocess.run(  # nosec B603
        ["bash", str(STAGE2)], cwd=str(repo), capture_output=True, text=True, env=env
    )
    return res, review


class TestStage2Behavioral:
    def test_cdxs_st_010_extract_argv_ignores_user_config(self, tmp_path: Path) -> None:
        """CDXS-ST-010: stage 2 invokes codex with --ignore-user-config and -m gpt-5.6-luna.

        issue #444: the static DT-011 check reads the script text. This records the argv and
        stdin codex actually receives. The fake codex is deliberately stricter than real codex:
        it fails unless both flags are present, so a flag regression surfaces as a stage
        failure, not only as a missing token.
        """
        argv_capture = tmp_path / "argv.txt"
        stdin_capture = tmp_path / "stdin.txt"
        res, review = _run_stage2(
            tmp_path,
            (
                'printf "%s\\n" "$@" > "$CODEX_ARGV_CAPTURE"\n'
                'cat > "$CODEX_STDIN_CAPTURE"\n'
                'case " $* " in *" --ignore-user-config "*) ;; *)\n'
                '  echo "ERROR: 400 model is not supported" >&2; exit 1 ;; esac\n'
                f'case " $* " in *" -m {_EXTRACT_MODEL} "*) ;; *)\n'
                '  echo "ERROR: 400 model is not supported" >&2; exit 1 ;; esac\n'
                'echo \'{"verdict": "LGTM", "summary": "ok", "findings": []}\'\n'
            ),
            {
                "CODEX_ARGV_CAPTURE": str(argv_capture),
                "CODEX_STDIN_CAPTURE": str(stdin_capture),
            },
        )

        assert res.returncode == 0, res.stderr
        argv = argv_capture.read_text(encoding="utf-8").splitlines()
        assert argv[0] == "exec"
        assert "--ignore-user-config" in argv
        assert argv[argv.index("-m") + 1] == _EXTRACT_MODEL
        assert _FRONTIER_MODEL not in argv
        fed = stdin_capture.read_text(encoding="utf-8")
        assert "Extract JSON." in fed, "extract prompt must reach codex on stdin"
        assert "## Summary" in fed, "stage 1 raw output must reach codex on stdin"
        assert "---END RAW OUTPUT---" in fed, "raw-output terminator must reach codex on stdin"
        assert (review / "codex-r1.json").read_text(encoding="utf-8").strip()

    @pytest.mark.parametrize("variant", ["codex_400", "empty_stdout"])
    def test_cdxs_st_011_extract_failure_paths_fail_loud(
        self, variant: str, tmp_path: Path
    ) -> None:
        """CDXS-ST-011: stage 2 fails loud when codex errors or returns nothing.

        codex_400: codex exits 1 with a 400 on stderr -- the stage must exit non-zero with
        [FAIL], keep the 400 in codex-r1.extract.log for the operator, and still remove the
        temporary codex-extract-input.md. empty_stdout: codex exits 0 but prints nothing --
        the stage must not treat an empty codex-r1.json as success.
        """
        if variant == "codex_400":
            body = 'cat > /dev/null\necho "ERROR: 400 model is not supported" >&2\nexit 1\n'
        else:
            body = "cat > /dev/null\nexit 0\n"
        res, review = _run_stage2(tmp_path, body)

        assert res.returncode != 0, f"{variant}: stage 2 must fail, got 0: {res.stderr}"
        assert "[FAIL]" in res.stderr, f"{variant}: failure must be reported with [FAIL]"
        if variant == "codex_400":
            log = (review / "codex-r1.extract.log").read_text(encoding="utf-8")
            assert "400" in log, "codex's stderr must be kept in codex-r1.extract.log"
            assert not (review / "codex-extract-input.md").exists(), (
                "temporary extract input must be removed on the failure path"
            )
        else:
            assert "codex-r1.json 空白" in res.stderr

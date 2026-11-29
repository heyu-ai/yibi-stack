"""指令分級 gate：terraform apply、DB migration 等不可逆指令必須有人類核准。"""

from __future__ import annotations

import re
import shlex

_WRAPPERS = {"sudo", "env", "nohup", "time", "nice", "command", "exec", "timeout", "xargs"}
_SHELLS = {"bash", "sh", "zsh"}
_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\|")
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def _strip_wrappers(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if (
            t in _WRAPPERS
            or _ENV_ASSIGN.match(t)
            or t.startswith("-")
            and i > 0
            and tokens[i - 1] in _WRAPPERS
        ):
            i += 1
        else:
            break
    return tokens[i:]


def _classify_tokens(tokens: list[str]) -> str | None:
    tokens = _strip_wrappers(tokens)
    if not tokens:
        return None
    prog = tokens[0].rsplit("/", 1)[-1]
    rest = set(tokens[1:])
    if prog in _SHELLS and "-c" in tokens:
        idx = tokens.index("-c")
        if idx + 1 < len(tokens):
            return classify_command(tokens[idx + 1])
        return None
    if prog in {"terraform", "tofu"} and rest & {"apply", "destroy"}:
        return "terraform_apply"
    if prog in {"pulumi", "cdk"} and rest & {"destroy", "up", "deploy"}:
        return "terraform_apply"
    if prog == "alembic" and rest & {"upgrade", "downgrade"}:
        return "db_migration"
    if prog == "prisma" and "migrate" in rest and rest & {"deploy", "dev", "reset"}:
        return "db_migration"
    if prog == "flyway" and rest & {"migrate", "clean", "repair"}:
        return "db_migration"
    return None


def classify_command(command: str) -> str | None:
    """回傳該指令需要的核准 gate 名稱；不需核准則回 None。"""
    for segment in _SEGMENT_SPLIT.split(command):
        gate = _classify_tokens(_tokens(segment.strip()))
        if gate:
            return gate
    return None


def required_gates_for_files(
    files: list[str], gated_paths: dict[str, tuple[str, ...]]
) -> list[str]:
    """PR 動到 .tf／migrations 等路徑時，合併前另需對應 gate 的核准。"""
    gates: list[str] = []
    for gate, needles in gated_paths.items():
        for f in files:
            norm = "/" + f
            if any(f.endswith(n) or n in norm for n in needles):
                gates.append(gate)
                break
    return gates

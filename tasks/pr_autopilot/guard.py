"""指令分級 gate：terraform apply、DB migration 等不可逆指令必須有人類核准。

設計原則是 fail closed：不嘗試「正確解析 shell」（解析歧義正是繞過來源），而是
把所有 shell 元字元（換行、`&`、`;`、`|`、括號、反引號、`$(`、重導向）都當成分隔符切段，
再於每一段的**任何位置**尋找 gated 程式名稱，其後出現 gated 子命令就判定需要核准。
因此 wrapper（`timeout 10`、`nice -n 5`、`sudo -u x`、`env X=1`）、`bash -lc '...'`、
`python -m alembic`、`npx prisma` 都不需要逐一列舉。代價是少量誤判（例如
`terraform plan -out apply`），這是刻意的：誤判只會多一次人類確認。
"""

from __future__ import annotations

import re

_SEPARATORS = re.compile(r"[\n\r&;|()`<>]|\$\(")
_QUOTES = "\"'"

# 程式名稱 -> (gate, 觸發的子命令集合)
_RULES: dict[str, tuple[str, frozenset[str]]] = {
    "terraform": ("terraform_apply", frozenset({"apply", "destroy"})),
    "tofu": ("terraform_apply", frozenset({"apply", "destroy"})),
    "pulumi": ("terraform_apply", frozenset({"destroy", "up"})),
    "cdk": ("terraform_apply", frozenset({"destroy", "deploy"})),
    "alembic": ("db_migration", frozenset({"upgrade", "downgrade"})),
    "flyway": ("db_migration", frozenset({"migrate", "clean", "repair"})),
}
# prisma 的 `migrate` 後面還要接 deploy／dev／reset
_PRISMA_SUB = frozenset({"deploy", "dev", "reset"})


def _words(segment: str) -> list[str]:
    return [w.strip(_QUOTES) for w in segment.split() if w.strip(_QUOTES)]


def _classify_words(words: list[str]) -> str | None:
    for i, w in enumerate(words):
        prog = w.rsplit("/", 1)[-1]
        rest = set(words[i + 1 :])
        if prog in _RULES:
            gate, subs = _RULES[prog]
            if rest & subs:
                return gate
        elif prog == "prisma" and "migrate" in rest and rest & _PRISMA_SUB:
            return "db_migration"
    return None


def classify_command(command: str) -> str | None:
    """回傳該指令需要的核准 gate 名稱；不需核准則回 None。"""
    # 引號原樣與去引號各掃一次：`bash -lc 'a; b'` 的引號內分隔符也要切
    for text in (command, command.replace("'", " ").replace('"', " ")):
        for segment in _SEPARATORS.split(text):
            gate = _classify_words(_words(segment))
            if gate:
                return gate
    return None


def required_gates_for_files(
    files: list[str], gated_paths: dict[str, tuple[str, ...]]
) -> list[str]:
    """PR 動到 .tf／.tf.json／migrations 等路徑時，合併前另需對應 gate 的核准。"""
    gates: list[str] = []
    for gate, needles in gated_paths.items():
        for f in files:
            norm = "/" + f
            if any(f.endswith(n) or n in norm for n in needles):
                gates.append(gate)
                break
    return gates

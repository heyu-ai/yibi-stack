"""指令分級 gate：terraform apply、DB migration 等不可逆指令必須有人類核准。

設計原則是 fail closed：不嘗試「正確解析 shell」（解析歧義正是繞過來源），而是
1. 正規化：引號與反斜線一律**刪除**（還原 `terr""aform`、`ap\\ply` 這類字中切斷），
   另保留「引號換空白」版本（還原 `bash -lc 'a; b'` 的引號內分隔符）；三種版本都掃。
2. 切段：所有 shell 元字元（換行、`&`、`;`、`|`、括號、反引號、`$(`、重導向）都是分隔符。
3. 每段任意位置找 gated 程式（字串包含即算，涵蓋 `/usr/bin/terraform`），其後出現
   gated 子命令就判定需要核准；wrapper、`bash -lc`、`python -m`、`npx` 不需逐一列舉。
4. 變數展開／`eval` 無法靜態還原：該段只要出現 gated 程式或 gated 子命令其一，就要求核准。
代價是少量誤判（例如 `terraform plan -out apply`、`echo $X apply`）：誤判只多一次人類確認。
"""

from __future__ import annotations

import re

_SEPARATORS = re.compile(r"[\n\r&;|()`<>]|\$\(")

# 無法靜態還原的展開：變數 `$`、brace expansion `{`
_OPAQUE = ("$", "{")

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
# 子命令 -> gate（只在無法靜態還原程式名稱時使用）
_SUB_GATE: dict[str, str] = {
    "apply": "terraform_apply",
    "destroy": "terraform_apply",
    "up": "terraform_apply",
    "deploy": "terraform_apply",
    "upgrade": "db_migration",
    "downgrade": "db_migration",
    "migrate": "db_migration",
    "clean": "db_migration",
    "repair": "db_migration",
}


def _variants(command: str) -> list[str]:
    return [
        command,
        command.replace("'", " ").replace('"', " "),
        re.sub(r"[\\'\"]", "", command),
    ]


def _classify_words(words: list[str]) -> str | None:
    opaque = any(c in w for w in words for c in _OPAQUE) or "eval" in words
    for i, w in enumerate(words):
        rest = set(words[i + 1 :])
        tail = " ".join(words[i + 1 :])
        for prog, (gate, subs) in _RULES.items():
            if prog in w and (rest & subs or any(c in tail for c in _OPAQUE)):
                return gate
        if "prisma" in w and "migrate" in rest and rest & _PRISMA_SUB:
            return "db_migration"
    if opaque:  # 程式名稱可能藏在變數裡：只要看到 gated 子命令就擋
        for w in words:
            if w in _SUB_GATE:
                return _SUB_GATE[w]
    return None


def classify_command(command: str) -> str | None:
    """回傳該指令需要的核准 gate 名稱；不需核准則回 None。"""
    for text in _variants(command):
        for segment in _SEPARATORS.split(text):
            gate = _classify_words(segment.split())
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

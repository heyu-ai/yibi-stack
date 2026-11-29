"""指令分級 gate：terraform apply、DB migration 等不可逆指令必須有人類核准。

**這是縱深防禦的啟發式，不是安全邊界。** 字串黑名單無法窮舉 shell 的所有間接執行方式；
runner 本身從不執行這類指令（merge、apply、migration 都由人類執行），這個 gate 只是
給 agent／hook 呼叫的提醒。真正的強制點在其他地方：人類核准綁 head SHA、rule 15、
permission allow-list／PreToolUse hook，以及實際執行處的憑證與角色。

策略是「無法靜態還原就 fail closed」，而不是試圖正確解析 shell：
1. 先收合行尾續行，再正規化引號／反斜線（刪除與換空白兩種版本都掃）。
2. 所有 shell 元字元（換行、`&`、`;`、`|`、括號、反引號、`$(`、重導向）都是分隔符，逐段掃描。
3. 可見的 gated 程式（字串包含）後面出現 gated 子命令 -> 對應 gate。
4. 命令含「不透明」成分（變數／brace／glob／`~`、`eval`、`source`、`xargs`、直譯器內嵌
   `-c`／`-e`、管線餵給 shell 或直譯器）時：整個命令只要可見任一 gated 程式或子命令就擋；
   否則除非每一段的第一個詞都在小型唯讀白名單內，否則要求 `opaque_command` 核准。
代價是會誤判（`terraform plan -out apply`、`python -c ...`）：誤判只多一次人類確認。
"""

from __future__ import annotations

import re

_SEPARATORS = re.compile(r"[\n\r&;|()`<>]|\$\(")
_CONTINUATION = re.compile(r"\\\r?\n")

# 無法靜態還原的展開：變數、brace、glob、~、反引號
_OPAQUE_CHARS = frozenset("${}*?[]~`")
# 一出現就視為不透明的詞
_OPAQUE_WORDS = frozenset({"eval", "source", "exec", "xargs", "."})
_INTERPRETERS = frozenset(
    {"sh", "bash", "zsh", "dash", "python", "python3", "node", "perl", "ruby"}
)
# 管線餵給 shell／直譯器（`... | sh`、`... | xargs`）
_PIPE_TO_EXEC = re.compile(
    r"\|\s*(?:sudo\s+)?(?:/\S*/)?(?:sh|bash|zsh|dash|python\d*|node|perl|ruby|xargs)\b"
)
# 不透明命令中，第一個詞在這裡才放行（皆為不會執行其參數的唯讀程式）
_SAFE_FIRST = frozenset(
    {
        "echo",
        "ls",
        "cat",
        "head",
        "tail",
        "grep",
        "rg",
        "wc",
        "pwd",
        "date",
        "printf",
        "true",
        "false",
    }
)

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
# 子命令 -> gate（程式名稱可能被藏起來時使用）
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
OPAQUE_GATE = "opaque_command"


def _variants(command: str) -> list[str]:
    return [
        command,
        command.replace("'", " ").replace('"', " "),
        re.sub(r"[\\'\"]", "", command),
    ]


def _visible_gate(words: list[str], opaque_tail: bool) -> str | None:
    """可見的 gated 程式＋子命令；opaque_tail=True 時，程式後方出現展開字元也算。"""
    for i, w in enumerate(words):
        rest = set(words[i + 1 :])
        tail = " ".join(words[i + 1 :])
        for prog, (gate, subs) in _RULES.items():
            if prog in w and (rest & subs or (opaque_tail and _has_opaque(tail))):
                return gate
        if "prisma" in w and "migrate" in rest and rest & _PRISMA_SUB:
            return "db_migration"
    return None


def _has_opaque(text: str) -> bool:
    return any(c in text for c in _OPAQUE_CHARS)


def _any_gated_word(words: list[str]) -> str | None:
    for w in words:
        for prog, (gate, _subs) in _RULES.items():
            if prog in w:
                return gate
        if "prisma" in w:
            return "db_migration"
        if w in _SUB_GATE:
            return _SUB_GATE[w]
    return None


def _is_opaque(text: str, words: list[str]) -> bool:
    if _has_opaque(text) or _PIPE_TO_EXEC.search(text):
        return True
    if any(w in _OPAQUE_WORDS for w in words):
        return True
    # 直譯器內嵌程式碼：python -c ...、node -e ...、bash -c ...
    return any(
        w.rsplit("/", 1)[-1] in _INTERPRETERS and ("-c" in words or "-e" in words or "-lc" in words)
        for w in words
    )


def classify_command(command: str) -> str | None:
    """回傳該指令需要的核准 gate 名稱；不需核准則回 None。"""
    command = _CONTINUATION.sub("", command)
    variants = _variants(command)
    # 1. 逐段：可見的 gated 程式＋子命令
    for text in variants:
        opaque_tail = _is_opaque(text, text.split())
        for segment in _SEPARATORS.split(text):
            gate = _visible_gate(segment.split(), opaque_tail)
            if gate:
                return gate
    # 2. 不透明：整個命令可見任一 gated 詞就擋（不受分段影響，涵蓋分散在多段的拼接）
    for text in variants:
        words = _SEPARATORS.sub(" ", text).split()
        if _is_opaque(text, words):
            gate = _any_gated_word(words)
            if gate:
                return gate
    # 3. 不透明且第一個詞不在唯讀白名單 -> 無法驗證，要求核准
    for text in variants:
        if not _is_opaque(text, _SEPARATORS.sub(" ", text).split()):
            continue
        for segment in _SEPARATORS.split(text):
            words = segment.split()
            if words and words[0].rsplit("/", 1)[-1] not in _SAFE_FIRST:
                return OPAQUE_GATE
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

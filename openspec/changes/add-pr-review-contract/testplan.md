# add-pr-review-contract — Test Plan

> Generated for the `add-pr-review-contract` change (extracted from PR #305).
> Source: `openspec/changes/add-pr-review-contract/specs/pr-review-contract/`
> Test convention: host `.claude/rules/09-test-conventions.md`（MODULE 前綴 `PRC`）。`SMK` 冒煙測試前綴
> **非** rule 09 的 category（DT/ST/EG/CV/VL），為沿用前身 `bound-review-loop-with-evidence-gate`
> 的本地 2-part 擴充（`SMK-00N`），僅用於「對真實檔案跑一次」的冒煙層，刻意保留以與前身對齊。
> Mechanical checker: `plugins/dev-cycle/skills/pr-cycle-deep/scripts/tests/test_convergence_contract.py`

---

## 可測性前提（讀 TC 表之前必讀）

pytest 唯一能斷言的表面是 **`pr-cycle-deep/SKILL.md` 這份文件**，以及純函式
`check_convergence_contract(text)`。本 change 的 spec（`pr-review-contract`）**幾乎全部**描述
**aggregator / lead（讀 runbook 的 LLM）在執行期的行為**——contract 凍結、blocking 映射、
human risk 認領、LGTM 判定、conditional R2——這些 **pytest 無法驗證**。因此每個 TC 的
Test Purpose 都帶前綴，讀者不得把 doc-contract 的 PASS 誤讀為行為證明：

| 前綴 | 意義 | 證明了什麼 | 沒證明什麼 |
|------|------|-----------|-----------|
| `[mech]` | 對純函式餵合成 fixture | 檢查器本身正確且會對壞輸入變紅 | — |
| `[doc]` | 對真實 SKILL.md 斷言錨點在場 | runbook **有明文寫**這條規則 | lead 會不會遵守 |

### 本 change 相對前身（`bound-review-loop-with-evidence-gate`）新增了什麼

本 change **新增 3 個 parametrized 測試**（`PRC-DT-005/006/007`）、後續補充的 11 個測試
（`PRC-DT-009～013`、`PRC-EG-014～019`）與一批新的
`REQUIRED_ANCHORS`（Review Contract 六個標題：`## Review Contract` wrapper + 5 段 + 契約決策錨點）、`FORBIDDEN_STRINGS`
（舊的「全員 LGTM／強制 R2」措辭）。`PRC-VL-*` / `PRC-EG-*` / `PRC-DT-001~004` / `SMK-*`
沿用前身，但因錨點清單擴充，`PRC-DT-001`（齊備通過）與 `PRC-EG-006`（逐一錨點 mutation）
**現在額外覆蓋了新增的契約錨點**——移除任一新錨點會使檢查器變紅。

### Unicode 讀取要求（Python 層原始 UTF-8 讀取）

所有錨點比對 **MUST** 以 `Path.read_text(encoding="utf-8")` 讀原始 UTF-8（Python 層讀取慣例，
非 bash 層議題,故不掛靠任何 rule 13 子節）。錨點含 `每個 PR 至多一張` 等全形／CJK 字元;
用 shell `echo` 轉換或 ASCII 替代會**靜默不匹配**、不報錯，導致整批檢查 no-op。

---

## Coverage Analysis

> `Covered` 欄刻意不叫 `Status`——本表是給人讀的覆蓋摘要，非 amplifier 的機械 coverage gate。

| Scenario slug | Covered | Technique | TC-ID(s) | Notes |
|--------------|---------|-----------|---------|-------|
| `complete-contract-starts-review` | △ partial | DT | PRC-DT-005 | 錨點在場（六個標題）為機械層；「凍結後啟動 R1」為執行期行為，不可測 |
| `missing-contract-section-blocks-reviewer-launch` | ✓ | DT / RB | PRC-DT-005, PRC-EG-006 | 移除任一標題錨點使檢查器變紅。**真實檔案** coverage 來自 EG-006（對真實 SKILL.md mutation）與 SMK-001；DT-005 為 `[mech]`，只對合成 fixture 斷言 |
| `confirmation-shows-the-contract-sentences` | △ partial | DT / RB | PRC-DT-009, PRC-EG-006, PRC-EG-014, PRC-EG-018 | 機械層只證明規則寫在 Step 1，而且整段文字沒有被改過；lead 實際問出來的句子好不好懂，pytest 不可證 |
| `author-description-is-unverified-context` | △ partial | DT / RB | PRC-DT-012, PRC-DT-010, PRC-EG-016, PRC-EG-017, PRC-EG-018 | 機械層證明段落的位置與文字正確，且範本標題與 prompt 一致；reviewer 是否查證屬執行期 |
| `third-party-description-is-not-forwarded` | △ partial | DT / RB | PRC-DT-011, PRC-DT-012, PRC-EG-018 | 機械層證明 `/mob-code-review-only` 與 `/pr-cycle-deep` 都寫明何時不附；lead 是否真的查了作者屬執行期 |
| `existing-contract-is-not-published-before-confirmation` | △ partial | DT / RB | PRC-DT-009, PRC-EG-014 | 機械層證明「先確認才更新 PR」寫在 Step 1；實際順序屬執行期 |
| `amendment-confirmation-lists-every-changed-field` | △ partial | DT / RB | PRC-DT-009, PRC-EG-014 | 同上，機械層只證明規則在場 |
| `acceptance-criterion-violation-can-block` | △ partial | DT | PRC-DT-006 | `Contract mapping:` 錨點在場為機械層；映射到 AC 後 blocking 為執行期行為 |
| `missing-mapping-is-non-blocking` | △ partial | DT | PRC-DT-006 | `blocking set is the sole LGTM gate` 錨點在場為機械層；實際降級為執行期行為 |
| `repository-baseline-remains-enforceable` | △ partial | DT | PRC-DT-006 | doc 層；baseline 不可被 contract 豁免屬 lead 判斷 |
| `non-goal-suggestion-is-deferred` | △ partial | DT | PRC-DT-006 | doc 層；scope 內建議 non-blocking 屬執行期 |
| `follow-up-does-not-block` | △ partial | DT | PRC-DT-006 | doc 層；同上 |
| `risk-inside-accepted-boundary-is-non-blocking` | △ partial | DT / RB | PRC-DT-006, PRC-EG-006 | 五個 residual-risk 欄位 label（Failure mode/impact、Accepted boundary、Mitigation、Detection/recovery、Accepted by）**現皆為 REQUIRED_ANCHORS，機械層守住 label 在場**；「風險落在 boundary 內即 non-blocking」的認領判斷仍為執行期 |
| `missing-acceptor-leaves-risk-unaccepted` | △ partial | DT / RB | PRC-DT-006, PRC-EG-006 | `Accepted by:` 等五欄 label 機械層守住；「缺 acceptor 視為未接受」的判斷為執行期 |
| `non-blocking-needs-changes-does-not-veto-merge` | △ partial | DT | PRC-DT-006 | `blocking set is the sole LGTM gate` 錨點在場為機械層；raw verdict 無否決權屬執行期 |
| `blocking-set-prevents-lgtm` | △ partial | DT | PRC-DT-006 | doc 層；同上 |
| `clean-round-1-skips-cross-debate` | △ partial | DT | PRC-DT-006 | `R2 skipped: no contract-blocking candidate or dispute` 字串在場為機械層；「skip Step 4、直接 aggregate」的執行期半為 doc-only |
| `candidate-blocker-activates-cross-debate` | △ partial | DT | PRC-DT-006 | conditional-R2 錨點在場為機械層；實際啟動為執行期 |
| `blocking-disagreement-activates-cross-debate` | △ partial | DT | PRC-DT-006 | doc 層；同上 |
| `material-amendment-restarts-review` | △ partial | DT | PRC-DT-006 | `material amendment` 字串在場為機械層；「restart full-diff R1」的執行期半為 doc-only |
| `editorial-correction-keeps-current-pass` | △ partial | DT | PRC-DT-006 | `editorial amendment` 字串在場為機械層；「keep current pass」的執行期半為 doc-only |
| `required-heading-mutation-fails` | ✓ | DT / RB | PRC-DT-005, PRC-EG-006 | 完全機械化。真實檔案 coverage 由 EG-006 提供；DT-005 為合成 fixture |
| `unanimous-wording-mutation-fails` | ✓ | DT | PRC-DT-007 | 完全機械化：5 個已知語意變體（含 CJK）任一出現即變紅 |
| `conditional-r2-mutation-fails` | ✓ | DT | PRC-DT-006 | 完全機械化：7 個契約決策錨點任一缺失即變紅 |

Legend: ✓ covered · △ partial · ✗ missing

**partial 列的共同缺口（只講一次）**：全部描述 aggregator / lead 的執行期行為。pytest 能證明
runbook **有規定**（doc-contract），但**不能證明 agent 在任意未來 PR 上會遵守**。此殘餘以
pytest **不可消除**——要收斂需 golden-transcript eval harness（見 Missing Coverage）。

---

## TC Table

> TC Table 無 `Scenario Slug` 欄（沿用前身慣例）；slug↔TC 對照見下方 Traceability Matrix。

| TC-ID | Test Purpose | Technique | Risk | Precondition | Steps | Test Data | Expected Result |
|-------|-------------|-----------|------|-------------|-------|-----------|----------------|
| PRC-DT-005 | [mech] Review Contract 六個標題（`## Review Contract` wrapper + 5 段）缺任一 → 檢查器變紅（對合成 fixture，非真實檔案；真實檔案由 EG-006/SMK-001 兜底） | DT | High | 純函式（`_fixture(900)` 合成字串，不讀真實 SKILL.md） | parametrize 6 個標題，各自從 fixture 移除後呼叫檢查器 | `## Review Contract`、`### Goal`、`### Non-goals`、`### Accepted Residual Risks`、`### Acceptance Criteria`、`### Follow-ups` | 每個標題移除後，失敗訊息含該標題與 `absent`；絕不 `[]` |
| PRC-DT-006 | [mech] 契約決策錨點缺任一 → 檢查器變紅（**跨 6 個 requirement**：見 Traceability Matrix 逐錨點對照） | DT | High | 純函式（合成 fixture，不讀真實檔案） | parametrize 7 個錨點，各自移除後呼叫 | `frozen Review Contract`、`Contract mapping:`、`Accepted by:`、`blocking set is the sole LGTM gate`、`R2 skipped: no contract-blocking candidate or dispute`、`material amendment`、`editorial amendment` | 每個錨點移除後失敗並指名 + `absent` |
| PRC-DT-007 | [mech] 舊「全員 LGTM／強制 R2」措辭出現 → 變紅 | DT | High | 純函式 | parametrize 5 個已知語意變體，各自附加到 fixture 後呼叫 | `全員 LGTM（含 actionable NIT）`、`all voices LGTM`、`All voices LGTM`、`Every active voice's latest round outputs …`、`Want to skip R2 and run only R1 \| Not allowed` | 每個變體都觸發 `forbidden string present` |
| PRC-DT-009 | [doc] 白話確認的規則在 Step 1 | DT | High | 真實 SKILL.md | 呼叫 `check_confirmation_section` | 真實檔案 | 回傳 `[]` |
| PRC-DT-012 | [doc] 作者說明在 R1 prompt 的合約之後、輸出格式之前，自成一段 | DT | High | 真實 SKILL.md | 呼叫 `check_author_context_section` | 真實檔案 | 回傳 `[]` |
| PRC-DT-010 | [doc] PR 說明範本的標題與 R1 prompt 引用的名稱一致，且合約放最後 | DT | Med | 真實 SKILL.md 與 `prompts/pr-body-template.md` | 比對 `##` 標題 | `問題是什麼`、`怎麼修`、`Review Contract` | 名稱兩邊都在，最後一個標題是 `## Review Contract` |
| PRC-DT-011 | [doc] `/mob-code-review-only` Step 3 略過作者說明 | DT | High | 真實 `mob-code-review-only/SKILL.md` | 呼叫 `check_review_only_section` | 真實檔案 | 回傳 `[]` |
| PRC-DT-013 | [doc] Step 6 的修復 prompt 只從合約取得範圍，忽略作者說明 | DT | High | 真實 SKILL.md | 呼叫 `check_fix_prompt_section` | 真實檔案 | 回傳 `[]` |
| PRC-EG-014 | [mech] 確認規則移到 Step 1 之前或之後 → 指名該規則 | RB | High | 真實 SKILL.md + 純函式 | 逐一搬移每個字串 | `CONFIRMATION_ANCHORS` × 前後兩側 | 失敗訊息含該字串 |
| PRC-EG-015 | [mech] 空文件或段落標記改名 → 指名缺少什麼，不是空洞通過 | RB | Med | 純函式 | 傳入空字串、改掉起始標記 | `""`、改名後的真實檔案 | 失敗訊息含缺少的標記 |
| PRC-EG-016 | [mech] 作者說明的規則移到合約之前、合約段內或輸出格式之後 → 指名該規則 | RB | High | 真實 SKILL.md + 純函式 | 逐一搬移每個字串 | `AUTHOR_CONTEXT_ANCHORS` × 三個位置 | 失敗訊息含該字串 |
| PRC-EG-017 | [mech] 作者說明排在合約之前，或合約標題不見 → 變紅 | RB | High | 真實 SKILL.md + 純函式 | 對調標題、刪除標題 | 兩個突變體 | 回報順序錯誤 |
| PRC-EG-018 | [mech] 錨點都在、意思被改掉 → 變紅 | RB | High | 真實檔案 + 純函式 | 逐一套用語意突變 | `_MEANING_MUTANTS` | 只有對應的 snapshot 不符 |
| PRC-EG-019 | [mech] 略過作者說明的句子被刪掉 → 指名該句（避免一併更新 hash 就全綠） | RB | High | 真實檔案 + 純函式 | 逐一刪除 | `REVIEW_ONLY_ANCHORS`、`FIX_PROMPT_ANCHOR` | 失敗訊息含該句 |
| PRC-DT-001 | [mech] 必要錨點齊備（含新增契約錨點）→ 通過 | DT | High | 純函式 | 構造含全部必要錨點、無禁字、在預算內的 fixture | 全部 `REQUIRED_ANCHORS` | 回傳 `[]` |
| PRC-DT-002 | [mech] 必要錨點缺失 → 大聲失敗，絕不「沒東西可查」 | DT | High | 純函式 | 從 fixture 移除 `baseline..HEAD`；呼叫 | 移除該錨點 | 失敗訊息含缺失錨點與 `absent`；不得為 `[]`、不得 skip |
| PRC-EG-006 | [mech] 對每個必要錨點做 mutation（含新增契約錨點，guard 須有能力變紅） | RB | High | 真實 SKILL.md + 純函式 | 每個必要錨點：複製真實文字、只刪該錨點、斷言檢查器現在指名它；先斷言錨點確實在場（stale 則大聲失敗） | N 個必要錨點 | N/N 突變體被殺；存活 = 該錨點實際未被檢查 |
| PRC-VL-001 | [mech] 行數預算上界（1220）接受 | BVA | Med | 純函式 | 構造正好 1220 行、錨點齊備 | 1220 行 | 回傳 `[]` |
| PRC-VL-002 | [mech] 行數預算 +1（1221）拒絕，訊息含實際值與預算 | BVA | Med | 純函式 | 構造 1221 行、錨點齊備 | 1221 行 | 非空失敗；恰有一則同時含 `1221` 與 `1220` |
| SMK-001 | [mech] 契約測試套件對真實 SKILL.md 通過 | RB | High | repo 已 checkout | 跑 `test_convergence_contract.py` | 真實檔案 | exit 0；測試有被收集 |
| SMK-002 | [mech] 真實 SKILL.md 行數被回報且在預算內 | RB | High | repo 已 checkout | 以 `-s` 跑行數測試，讀回報數字 | 真實檔案 | 回報數 ≤ 1220，且印給操作者看 |

---

## Missing Coverage

24 個 scenario slug **無一完全未覆蓋**——每個至少有一個 doc-contract 或機械 TC。但下列
**執行期義務**目前僅由 doc 層釘住，pytest 不可證：

- **contract 凍結後才啟動 R1、material amendment 重啟 full-diff R1**——`PRC-DT-005/006`（`[mech]`，
  對合成 fixture）與 `PRC-EG-006`（對真實檔案 mutation）只證**錨點字串在場於 runbook**，無法證
  lead 真的凍結／重啟。執行期半屬 doc-only。
- **blocking 映射到 AC / repo baseline / 未接受風險的實際分類**、**human risk 認領**、
  **conditional R2 的實際啟動與否**——全部為 aggregator / lead 執行期行為。

**建議**：新增 `tests/fixtures/transcripts/` golden-eval harness（種入 review payload →
期望的 contract-compliance 判定），以 `[manual]`／nightly gate 執行，而非放進 pre-commit。
在它存在之前，testplan **必須明講**：契約測試套件全綠只證明**文件符合性**，不證明
agent 遵守。

> **承接**：此建議由 change `add-review-gate-conformance-eval` 實作（`tasks/gate_eval/`：
> 合成 finding fixture → disposition 判定 → 三值穩定度 + 守恆檢查，並附 fixture 層 mutation
> 有效性與 suite 層 sunset 協議）。該 harness 以 `uv run python -m tasks.gate_eval` 手動／排程
> 執行，刻意不進 pre-commit。此處的 `[doc]` 契約測試界線（全綠只證文件符合性）在該 change
> 落地後仍成立——gate_eval 量測的是 agent 對既有規則的**符合度**，不證明規則本身正確。
> **界線**：該 change 目前只交付 deterministic scaffold（harness self-test 用 AnchorPresenceJudge）；
> 量測真實 agent disposition 符合度的生產跑（AgentJudge）尚未執行、排程於 issue #337，故上文
> lines 99-103 的執行期缺口（lead 真的凍結／重啟）**尚未關閉**，只是有了承接它的機制。

---

## Redundant TCs

| TC-ID | 與哪個重複 | 建議動作 |
|-------|-----------|---------|
| PRC-DT-006 的 `conditional-r2` 錨點 | PRC-DT-007 的 forbidden 措辭 | 兩者從相反方向鎖同一條 R2 規則（一個要求新錨點在場、一個要求舊措辭缺席），皆保留：正反雙鎖正是重點 |

---

## Traceability Matrix

帶 `spec:` docstring trace 的主要 TC（amplifier 傳性鉤子；負向對照見上方 TC Table，其餘 scenario 的覆蓋見 Coverage Analysis）：

| Requirement | Scenario slug | TC-ID | pytest docstring `spec:` trace |
|----|--------------|-------|-----------------|
| Deep review requires a confirmed Review Contract | `missing-contract-section-blocks-reviewer-launch` | PRC-DT-005 | `spec: pr-review-contract#missing-contract-section-blocks-reviewer-launch` |
| Deep review requires a confirmed Review Contract | `confirmation-shows-the-contract-sentences` | PRC-DT-009 | `spec: pr-review-contract#confirmation-shows-the-contract-sentences` |
| Deep review requires a confirmed Review Contract | `existing-contract-is-not-published-before-confirmation` | PRC-DT-009 | `spec: pr-review-contract#existing-contract-is-not-published-before-confirmation` |
| Contract amendments preserve review integrity | `amendment-confirmation-lists-every-changed-field` | PRC-DT-009 | `spec: pr-review-contract#amendment-confirmation-lists-every-changed-field` |
| Reviewers receive the author description as unverified context | `author-description-is-unverified-context` | PRC-DT-012 | `spec: pr-review-contract#author-description-is-unverified-context` |
| Reviewers receive the author description as unverified context | `third-party-description-is-not-forwarded` | PRC-DT-011 | `spec: pr-review-contract#third-party-description-is-not-forwarded` |
| Cross-debate Round 2 is conditional | `conditional-r2-mutation-fails` | PRC-DT-006 | `spec: pr-review-contract#conditional-r2-mutation-fails` |
| Mechanical conformance checks protect the Review Contract | `unanimous-wording-mutation-fails` | PRC-DT-007 | `spec: pr-review-contract#unanimous-wording-mutation-fails` |

**PRC-DT-006 逐錨點 → requirement 對照**（DT-006 parametrize 7 錨點，跨 6 個 requirement；docstring 只帶
單一 `conditional-r2-mutation-fails` trace 作為 amplifier 鉤子，以下列出實際覆蓋以免被隱藏）：

- `frozen Review Contract` → Deep review requires a confirmed Review Contract
- `Contract mapping:` → Blocking findings map to a closed set
- `Accepted by:`（＋4 欄位 label，真實檔案由 PRC-EG-006 兜底）→ Residual-risk acceptance belongs to a human
- `blocking set is the sole LGTM gate` → LGTM depends on contract compliance and the blocking set
- `R2 skipped: no contract-blocking candidate or dispute` → Cross-debate Round 2 is conditional
- `material amendment` / `editorial amendment` → Contract amendments preserve review integrity
- （另 PRC-EG-006 對每個錨點於真實檔案 mutation，覆蓋 `required-heading-mutation-fails`，屬機械層無 per-scenario trace）

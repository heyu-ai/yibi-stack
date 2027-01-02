# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- `check_testplan_trace.py` 不再把「沒檢查到」當成通過：本次分支或 `--change` 指定的 change，若 testplan 讀不到任何 TC（`unparsable`），或有 TC 表／TC 列沒被讀進來（新的 `unread-table`），一律 FAIL；`--report --change` 也回傳 1。沒改到的 change 維持 WARN。「改到」指 `testplan.md`、`specs/` 或綁定其 TC 的測試檔有改動（只改 tasks.md 或改目錄名不算）；本分支新增或改過的 `archive/` testplan 也檢查有沒有讀完整。TC 表中間空一行、沒有前導 `|`、表頭加粗、未閉合 fence 等造成的漏讀現在會回報。設了 `CI` 卻找不到 base ref 時，所有 active change 都當成改到。每次執行在 stderr 印出檢查了幾項。只有 Manual Verification、沒有 TC 表的 testplan 也算讀不到。停用：`TESTPLAN_TRACE_ALLOW_UNCHECKED=1`。事故：yibi-mvp PR #3702。
- `amplifier-verify.py` 的覆蓋表除了 `Status`，也認得 `Covered`（sdd testplan 範本的欄名）與 `Coverage`；原本整張表解析成 0 列（yibi-mvp PR #3264），現在 `partial`／`missing` 會列為 SHOULD。

### Added

- dev-cycle 在 Claude Code 執行 `gh pr merge` 或 REST 合併指令前，會比對最新可信的審查紀錄與 PR 目前的版本。若有尚未審查的程式碼（含合併提交裡自行加入的內容）、審查未完成、同一指令先推送再合併、`--auto`，或檢查失敗，會先請使用者確認。查無審查紀錄時只提醒。
- `pr-cycle-deep` 與 `mob-code-review-only` 準備 diff 時，會列出內容看不到的二進位檔並提醒附上原始碼；沒看到內容的 LGTM 不採計。圖片、影音、字型、PDF 與刪除的檔案不提醒。
- 新增 `scripts/lint_hook_stdin_text.py`：檢查 hook 有沒有用文字模式讀 stdin，先只警告。
- 新增 `scripts/setup_cloud_session.sh`：貼進 Claude Code cloud session 的 Setup script，就會安裝 `spectra` CLI（OpenSpectra）、yibi-stack 的 CLI 與 plugin。單項失敗或超過總時限（預設 200 秒）時放棄該項目並印 `[WARN]`，其他項目照裝；不是 Linux 或不是 root 時拒絕執行。設定方式與目前不能用的 skill 見 README「Cloud session」。
- harness plugin 新增 `bash-set-e-hint.py`：Bash 指令直接用 `set -e` 時提醒不會生效，只提醒、不擋。Claude Code 以 `eval '...' && ...` 執行指令，zsh 與 bash 5 在這個位置忽略 errexit，失敗後面的步驟照跑，exit code 只反映最後一步。`bash -c`、heredoc，以及用 `bash` 執行（不是 `source`）的 script 檔裡，`set -e` 有效，不會觸發提醒。

- harness plugin 新增 `bash-nomatch-hint.py`：Bash 輸出有一行以 `(eval):N: no matches found:` 開頭時，提醒 zsh 沒有執行那個指令，空輸出不是「搜尋不到」。例如 `ls no_*.zz | wc -l` 會印出 `0`。只在真的發生後提醒，不擋指令，因為同樣的寫法在新版 Claude Code 多半能執行。
- `bash-nomatch-hint.py` 新增第二種提醒：zsh 開著 noclobber 時，`指令 > 既有檔案` 不會執行，檔案仍是舊內容，整個呼叫卻常常算成功。輸出有一行以 `(eval):N: file exists:` 開頭時提醒不要把舊內容當成新結果，並建議改用 `>|` 或新檔名。只提醒，不擋指令。

### Changed

- harness plugin 的 noclobber 事後提醒補上預防方式：使用者可在 `~/.zshrc` 最後加入 `if [[ -n "${CLAUDECODE:-}" ]]; then setopt clobber; fi`，只在 Claude Code 的 shell 關掉 noclobber，新開的工作階段才套用；目前工作階段仍用 `>|`。
  採用此寫法是因為 `&&` 寫法在沒有 `CLAUDECODE` 時讓 `source` 回傳 1，沒有預設值的寫法則在 `nounset` 下報錯；量測細節見 [Prevent noclobber failures in Claude Code shells](plugins/harness/README.md#prevent-noclobber-failures-in-claude-code-shells)。
- `pr-cycle-deep` 改用白話跟使用者確認 PR 範圍：只問做完會怎樣、這次不做、要接受的風險、怎樣算做完，內容直接引用 Review Contract 原句。新增給人看的 PR 說明範本；R1 reviewer 另外收到作者寫的問題與修法，並註明是未經查證的說法。
- harness plugin 的 Bash hook 只保留兩項檢查：`rg 'a\|b'`（靜默回傳空結果）與零寬字元（肉眼看不到）。移除其餘格式檢查與 `bash-smart-fix.py`，因為被擋的指令都能正常執行；SessionStart 注入的規則縮成五條事實。repo 內 `.claude/hooks/` 的副本不變，`lint_skill_bash.py` 仍以它檢查出貨的 skill。
- harness plugin 關閉上面保留的兩項檢查（`rg 'a\|b'` 與零寬字元）和 SessionStart 注入，進入 14 天觀察期。`rg` 檢查在實際使用中誤擋多於正確攔截（9 次對 4 次），零寬字元檢查沒有看到實際攔截。腳本留在 plugin 裡，重新註冊就能還原。`set -e` 與 zsh 萬用字元提醒不變。

### Fixed

- `pr-cycle-deep` 與 `mob-code-review-only` 的 Gemini 不再因隔離環境讀不到 agy 登入而在 R1 一律認證失敗（#754）。Step 0 也會在同一個隔離環境確認登入，讀不到時派工前就回報 `GEMINI_AUTH: ISOLATION_NO_LOGIN`，可選擇這次跳過 Gemini，不會要求重新登入；agy 已登出則回報 `NOT_AUTHED`（只設 `GEMINI_API_KEY` 不能代替登入，說明已更正）。額度用完仍要到 R1 才會發現。
- `pr-cycle-deep` 與 `mob-code-review-only` 重跑 Codex 或 agy 時，會先把舊結果改名為 `.prev`，失敗時將本次輸出移到 `.failed`。原始報告為空或只有空白字元時就停止萃取，避免把空報告或上一輪結果當成本輪通過。Stage 2 另外核對 Stage 1 成功時寫下的戳記（raw、diff、prompt 的 SHA-256），輸入變了或 Stage 1 沒跑就停止。輸出先寫到暫存目錄、成功才改名，被 SIGKILL 也不會在正式檔名留下半截內容。升級當下已有的 raw 沒有戳記，需重跑 Stage 1。
- `red-first.sh` 的 PR body 暫存檔由 `pr-body.md` 改名為 `red-first-pr-body.md`。兩份 runbook 傳的 `--out-dir` 就是 PR 草稿所在的目錄，原本會把還沒送出的草稿蓋掉。
- `/pr-retro` 改用 REST 讀取 PR 與 repo 身分（新增 `pr_context.py`），不再走 cloud session 會回 403 的 GraphQL。依分支找 PR 時，零個或多個候選、detached HEAD、分支追蹤別的遠端分支或推送到 `origin` 以外的 remote，或在預設分支上只有歷史 PR 時，都會停下來要求 `--pr <n>`。目前目錄的 repo 會尊重 `gh repo set-default`。`commits` 改為含 SHA、標題、內文、時間與作者姓名的物件，輸出分行以便分段讀取。雲端的回顧結果仍不會保留。
- 非 UTF-8 環境（例如 Big5）下，指令含中文時 hook 不再無聲放行。受影響的是 repo 內的 9 支與 harness 出貨的 4 支，包括擋推送 main 的 `protect-push.sh`。已安裝 `protect-push` 的專案要重跑 `install-hook.sh` 才會更新。
- sdd plugin 不再宣稱 spectra 只支援 macOS：README、`/sdd:setup` 與 SessionStart 提示改為優先安裝 OpenSpectra（macOS 與 Linux），Spectra.app 列為替代。`/sdd:setup` 另外回報 PATH 上的 `spectra` 是哪一個實作。
- harness 出貨的 `protect-push.sh` 把攔截理由改印到 stderr。原本印在 stdout，push 被擋時 agent 只看到 `No stderr output`，不知道原因。已安裝的專案要重跑 `install-hook.sh` 才會更新。
- `pr-cycle-fast` 只允許合併同一 GitHub 主機上實際通過審查與 CI 的 HEAD；推送新 commit 後須重審，即使下一輪 CI 尚未建立也會阻擋。重跑會刷新審查基準，手動合併後可核對收據再續接。Fast／deep 合併皆要求 GitHub 比對已核准的 HEAD（#612）。
- 移除 lessons rows 的 200 識別碼上限，保留單一 snapshot 讀回全部 receipt owner 與新候選，避免投影及 tombstone reconciliation 永久停擺（#634）。
- pr-retrospective 依 PR 所屬 repo 決定 project，跨 repo 回顧先確認目標並讀回寫入結果；保留真實 session cwd 供 token 定位（#639）。
- pr-cycle-deep pre-merge gate 讀取 isDraft，draft 須明確人類同意轉 ready 並重新讀回，不能僅憑 CLEAN 或 ship 放行（#617）。
- pr-cycle-deep 從 Step 1.5 原子保存 checkpoint；early resume 不要求尚未產生的 final／red-first，仍拒絕 HEAD 漂移並保留後期證據與 disputed gates（#633）。
- pr-cycle-deep 依 R1 實際結果記錄聲部與失敗原因；外部聲部全失效時停止，Claude-only 必須取得綁定本輪的明確人類裁決，resume 不得沿用其他輪的批准（#630）。
- PR #640 審查補強：以完整 PR identity 與本輪成果綁定 checkpoint／聲部裁決，補齊原子後期轉移及終態續接；lesson 寫後按回傳 id 驗證，保留冪等 skip 與舊 CLI 復原診斷，新增並行 snapshot 與大量 receipt 投影整合驗證。
- 依人類 circuit-breaker 裁決修復 pass 2 三個 Critical：拒絕只有 metadata 的 review、拒絕同 id 不同 finding 轉移裁決，並讓本輪 fix 裁決的 blocking 不受重建 checkpoint 清除；未自動開第三輪 review。
- Hindsight 協定將舊 installed CLI 的 200 識別碼錯誤辨識為版本過舊；更新前維持 degraded，不拆批、不漏 receipt，也不自動安裝或發布。

## [1.24.3] - 2026-11-13

### Changed

- 收緊非阻擋項目建票閘門並改於合併後具名建票 (#643)

## [1.24.2] - 2026-11-11

### Changed

- 新增 explain-to-pm，把技術決策轉成 PM 看得懂的圖文 HTML (#644)
- V1.24.2

## [1.24.1] - 2026-11-11

### Changed

- 模型由 sonnet 改為 haiku (#642)
- V1.24.1

### Fixed

- Plugin 提供的 skill 不再依賴 ~/.claude/skills 下的自己 (#632)
- 補上 PR #632 mob review 的兩個測試缺口 (#635)

## [1.24.0] - 2026-11-04

### Changed

- 每週量出 rule 與子目錄 CLAUDE.md 實際被載入的 session 數 (#628)
- V1.24.0

### Fixed

- Preserve red-first evidence across amplifier refresh (#624)
- Enforce safe scratch directory in red-first.sh and restore runbook contract tests (#626)
- 由 plugin 提供的 skill 不再重複安裝到 ~/.claude/skills (#627)

## [1.23.24] - 2026-11-02

### Added

- Support large Gemini review inputs via stdin (#618)

### Changed

- Bump plugins to 1.23.19 (#572)
- Doc-guard 測試要斷言必須存在的內容 (#588)
- Review 期間貼 review-in-progress label，Step 8 ship 後才撤 (#589)
- Bump certifi (#585)
- Bump the python-security group across 1 directory with 3 updates (#586)
- Bump the python-minor-patch group across 1 directory with 7 updates (#573)
- Bump virtualenv (#594)
- 補記 1.23.22 CHANGELOG（#589），並修正 pylint 4.1.3 兩筆告警恢復 main CI (#595)
- Bump the python-minor-patch group with 3 updates (#597)
- Bump anthropic from 1.17.0 to 2.3.0 (#615)
- Bump the python-minor-patch group with 4 updates (#614)
- Bump the python-security group across 1 directory with 2 updates (#600)
- Bump pyasn1 (#621)
- 重試 gotcha 補 CLAUDE_CODE_RETRY_WATCHDOG 的兩個新旋鈕 (#605)
- Rule 13 補 worktree 隔離守衛 2.1.309 新增拒絕的兩類形狀 (#606)
- Rule 03 的 OTEL 一節補 prompt_text 與 transcript 內容擴大 (#607)
- V1.23.24

### Fixed

- 交班內容改走 JSON 檔，避免撞上下游 repo 的 deny 規則 (#580)
- 擋下空白 topic／summary，修正 /handover 確認與重試指引 (#583)
- CLI 錯誤不再印 traceback，DB 鎖定時允許重試一次 (#590)
- Handover read 完整輸出 summary 與交班清單欄位 (#596)
- 沒有 red-first checker 時一律回報 unchecked，不再 SKIP 放行 (#608)
- 支援 Vitest AST 追溯並修正單一 change 歸屬 (#616)
- Background session scratch 檔一律改放 $CLAUDE_JOB_DIR/tmp/ (#598)
- Invalidate stale final reports on review refresh (#622)

## [1.23.19] - 2026-10-18

### Changed

- V1.23.19

### Fixed

- Respect configured specification roots in review gates (#574)
- Handover-back 拆成兩步解析 SKILL_REPO，避免被 hook 擋下 (#575)

## [1.23.18] - 2026-10-16

### Changed

- Archive review isolation and scope
- Git stash 沒帶 -u 時提醒 untracked 檔不會被存 (#552)
- 將 CLAUDE.md 改為 AGENTS.md（保留 CLAUDE.md symlink） (#558)
- Lessons add 輸出加印 key，show/search 預設路徑補上 id (#557)
- 修正 _field docstring 的工具涵蓋範圍 (#560)
- Archive fix-hindsight-canonical-readback (#565)

### Fixed

- 修正兩條規則的雙反斜線 pattern，並對所有規則加載入測試 (#553)
- Gate review-fix pushes on live PR state (#554)
- Rglob 與 subshell-exit 規則改用 content 欄位，讓 Write 也會觸發 (#556)
- 補 PR #557 mob review 的 NIT：docstring 與三個測試缺口 (#561)
- Run_hook 跳過保護 4，避免放行測試打到真的 gh (#563)
- 新增唯讀 lessons rows 取代 HINDSIGHT.md 的 SQLite mode=ro 讀回 (#564)
- Bootstrap from the loaded skill directory (#569)
- Gate final report against accepted finding counts (#566)
- Pr-control-log 與 pr-cycle-fast 的 Step 0 改用載入的 skill 目錄 (#571)

## [1.23.17] - 2026-10-11

### Changed

- 拆出 rule 17 讓常駐指令檔回到 150k 字元上限內 (#486)
- Step 0 外部 reviewer 偵測收進 detect_voices.py (#494)
- Enforce-testplan-trace -- testplan 與測試的雙向追溯 gate (#474)
- Check_pr_line_budget 加總 open PR 對同一檔案的行數增減 (#500)
- Rule 02 改為 paths: scoped，常駐指令檔騰出 17.5k 字元 (#499)
- 2026-09-28 prompt audit -- 修正過期事實與矛盾規則 (#502)
- 新增 harness-weekly-review，每週用執行期資料盤點 rule／hook／gate (#504)
- Uv sync 加 --locked，lock 與 pyproject 不一致時直接失敗 (#503)
- 新增 weekly 子命令接本機 scheduler（疊在 #506 上） (#508)
- Integrate retrospective Hindsight projection and audit (#512)
- Bump urllib3 (#517)
- Bump urllib3 (#518)
- Rule 新增 section 須宣告機械化狀態（連結既有 gate 或封閉列舉的豁免） (#528)
- 新增 OBSOLETE／STALE-CANDIDATE verdict，驗證前固定 origin/main 基準 (#532)
- Archive add-issue-triage-staleness-review (#538)
- 從舊 stash 救回 worktree 研究文件與 agy-sandbox 規格 archive (#540)
- 更正 protect_push_pr_state.py 對非零退出碼的說明（PR #539 R2 遺留） (#542)
- 為超過 100 行的 reference 檔案補上 Contents 目錄 (#550)

### Fixed

- 補上 #471 mob review 的 blocking finding (#483)
- Plugin-cache-prune 不再把 cache root 下的非 marketplace 目錄當三層結構刪除 (#489)
- 恢復 #445 的 codex extract 修正（被 #446 解衝突時回退） (#495)
- Shell 腳本 bare $VAR 接全形字元導致 unbound variable / 吞字 (#493)
- Codex extract 改 pin 可見的 gpt-5.6-luna，並補 stage2 失敗路徑測試（#495 follow-up） (#497)
- Update stale Claude model pricing tables in fleet-usage-guard and mycelium (#505)
- 量不到的資料不再判成已解除，補齊 PR #504 Round 2 review 的 7 個 Critical (#506)
- Codex exec 一律 pin gpt-6-astra，移除 deprecated web_search_cached (#514)
- Step 1 起草 Review Contract 前加 Spec-drift preflight（#510） (#515)
- 「已解除」改為白名單：來源完整性＋正向證據＋精確歸因（#509） (#516)
- 三個 change 的 spec 改為 delta 格式 (#524)
- 移除 handover 指令檔的 markdownlint 停用註解 (#526)
- Lint_rule_evidence 改從完整 post-image 計算（承接 #528 Round 2） (#535)
- Protect-push 的 BLOCKED 訊息改寫到 stderr (#539)
- Red-first 區分「沒有檢查」與通過，改以內容比對確認工作樹已還原 (#541)
- --apply 加 --only，只刪報告時核准的分支 (#546)
- Red-first 處理 orphan／sequencer 狀態，補 detached HEAD 測試 (#547)
- 隔離 agy 執行並限制 PR finding 範圍 (#548)

## [1.23.2] - 2026-09-27

### Added

- Add fleet burn-rate guard (#428)
- Add contract-mapping validation and evidence hallucination tell (#438)

### Changed

- Standardize Gemini 3.8 Flash across skills (#431)
- V1.22.0 (#433)
- Bump the python-minor-patch group across 1 directory with 5 updates (#430)
- 加入 --depth fast|deep 參數與深度盤點方法論 (#434)
- Bump the python-minor-patch group with 2 updates (#439)
- Codex R1／R2 review 改用 gpt-6-astra，並加上 CLI 版本門檻 (#448)
- Models_cache.json 的 slug 只對應同 client_version 的 CLI (#449)
- 攔截推到「PR 已 merged/closed」的分支 (#450)
- Bump anyio (#452)
- Bump anyio in the python-security group across 1 directory (#453)
- Bump the python-minor-patch group with 4 updates (#451)
- Disable claude.ai skill/plugin auto-sync (Closes #456) (#461)
- 記錄 claude -p exit code 1 新語意（v2.1.277） (#465)
- W39 release note 的 OTEL 與 worktree 巢狀展開補充 (#466)
- 依週報開票前檢查引用路徑存在於目標 repo (#468)
- Bump the python-minor-patch group with 3 updates (#475)
- Testplan 加入 Test Seams，amplifier-verify 新增 Check 4 (#470)
- Pr-cycle 加入 red-first gate，並刪除 tdd-kentbeck 與 flutter-tdd (#469)
- Step 1.5 改 script、fix 階段切 context，附 token 成本研究 (#471)
- 1.23.1 記錄 TDD 方法改變與待觀察指標 (#484)
- Plugin-migration-check 偵測 pack 內被刪除的 skill (#485)

### Fixed

- Plugin-only skill 三層分發管道修復 + OMP 相容性 (#432)
- Expose handover mirror failures (#429)
- Surface event diagnostic on mirror failure + add tests (#435)
- 把 single-voice Critical grep 驗證從散文規則改為 numbered checklist (#436)
- Amplifier-verify 缺 testplan 時依 change type 分級，只擋 feat／refactor (#441)
- Agy print timeout 時 fail loud 並講出真正原因 (#442)
- Codex extract 改 pin gpt-5.6-luna 並忽略本機 config (#444) (#445)
- Agy print timeout 的半截輸出不再計入 mob consensus (#443) (#446)
- Locked worktree 歸 KEEP，worktree 清單改為當下讀取 (#447)
- Step 10 前加入 PR 狀態重查 gate (#462) (#464)
- Check_cited_paths 不再追蹤 fence，宣告只認文件開頭 (#477)
- Red-first gate 收進 red-first.sh 單一呼叫（#469 follow-up） (#481)

## [1.21.0] - 2026-09-04

### Added

- Add permission flag contract tests and sandbox probe script (#427)

### Changed

- Detect relative --add-dir in SKILL.md bash fences (#415)
- Pr-retro 語言 codification + handover normalize-language CLI (#206) (#417)
- Agy-review / agy-consult 預設模型改為 gemini-3.8-flash-high (#420)
- 壓縮 rules 13+15 冗長 sections（-38k bytes / -9.6k tokens per session） (#426)
- V1.21.0

### Fixed

- Downgrade out-of-diff file ref to warning (#208) (#416)
- Redo protect-tracked-rm with fail-closed tri-state probe (#418)

## [1.20.3] - 2026-09-01

### Added

- Add plugin-migration-check skill for orphaned pack detection (#357)
- Add plugin-cache-prune skill for stale plugin version cleanup (#358)

### Changed

- Archive add-review-gate-conformance-eval (#355)
- Rule 15 加入 tri-state safety gate 教訓 (#356)
- Complete Tier 3 lesson-park CLI/DB support and evidence-lint CI wiring (PR #339 follow-up) (#347)
- 新增 /codex-cli 委託 Codex 實作並驗收的 skill (#360)
- Extend rule 11 with two-function invariant-seam variant (#363)
- Legal R2 skip when the lead adopts all blockers as-graded (#362)
- Split agy into agy-review + agy-consult, tighten allow-list (#367)
- Bump anthropic in the python-minor-patch group (#370)
- Bump cryptography (#378)
- Bump cryptography (#377)
- 新增 /pr-retro-hard，對 retro 結論做跨家 mob review (#376)
- Archive add-pr-retro-hard (#380)
- Review 入口加上 merge-state preflight (#382)
- 為 pr-retro-hard Phase 2 建立 change proposal (#384)
- Declare rule-file prose language per-repo instead of inheriting a global default (#385)
- Bump ruff in the python-minor-patch group (#389)
- 更新 D7/D4 scanner 過時說明，反映 issue #252 已修復 (#395)
- Refresh agy sandbox-flag rationale to agy 1.1.12 (#398)
- 擴充支援 Jira Bug 盤點 (#401)
- Bump the python-minor-patch group across 1 directory with 7 updates (#400)
- 改用 gh api 結構化來源取代 diff 文字解析 (#342) (#408)
- Bump ruff in the python-minor-patch group (#411)
- Bump anthropic from 0.122.0 to 1.0.0 (#412)
- Decouple retro retention from harness promotion (#413)
- V1.20.3

### Fixed

- Port 清理改用 entrypoint 檔案檢查，避免殘留目錄誤判 (#354)
- Safe_symlink 被實體路徑擋住時 exit 2，不再靜默略過 (#366)
- 修 PR #360 事後 mob review 的 3 Critical + 6 Important (#368)
- Step 1 解析 base= 覆蓋，不再只寫在 FAQ (#374)
- 讓觸發回歸 gate 從結構上不可能運作變成可運作 (#371)
- 修正 Step 4b 三個缺陷並以錨點測試釘住 (#381)
- 降級建議加上顯式標的資格約束 (#383)
- 位置參數改 ${N}，並加 lint 擋下這個渲染層缺陷 (#387)
- 修正 4 個 scanner 假訊號 + 文件常數不一致 (#392)
- 修正 D7/D4 scanner 對 paths: key 的偵測邏輯（#252） (#393)
- Trigger fixtures + baseline gate for 5 skill families (#396)
- Route bash-hygiene hook block messages to stderr (#397)
- 修正 Atlassian MCP 參數名稱與格式 (#402)
- 預設使用 Claude 模型繞過 Gemini API 台灣地區限制 (#403)
- P0 triage 三筆修復（#369, #359, #330） (#404)
- #394 codex-cli SKILL.md 加 out-of-repo 說明 + #334 fix hostname leak (#405)
- Subshell-exit lint 誤報+漏報 correctness 修復 (#282) (#407)
- --all 擴展 scope 至 baseline ∪ fixtures（#219 Path 2） (#406)
- --add-dir 改傳絕對路徑，修復 agy 1.1.22 靜默失去檔案 context (#409)
- Isolate agy-review DT-006/008/009 from ambient git state (#414)

## [1.16.0] - 2026-07-27

### Changed

- Plugin pack 結構護欄 + 修 dangling symlink 崩潰 (#344)
- Route two PR #339 mob-review lessons into rule 02 (#348)
- Bump the python-minor-patch group with 4 updates (#341)
- Pack taxonomy -- process/knowledge/methodology/harness axis (#351)
- V1.16.0

### Fixed

- Isolate PR creation in a scratch worktree, propagate run() failures via exit code (#349)

## [1.15.2] - 2026-07-26

### Changed

- Implement retro-evidence-gate (Step 5.0 + lint + self-constraint) (#339)

### Fixed

- Amplifier-verify 不再把已歸檔 change 誤判為 active (#324) (#340)
- Un-archive 純 rename 不再讓驗證義務消失（改為修掉而非接受） (#343)

## [1.15.0] - 2026-07-25

### Added

- Add-review-gate-conformance-eval 提案 (#335)

### Changed

- /code-review --fix opt-in 小節與 disallowed-tools、literal $ escape 文件 (#145) (#331)
- Archive document-fix-optin-and-skill-frontmatter (#332)
- Evidence gate conformance eval 實作（含 sunset 協議） (#338)
- V1.15.0

### Fixed

- Step 0 改為 CLI 能力探測，非只驗工具存在 (#333) (#336)

## [1.14.0] - 2026-07-23

### Changed

- 空 release guard -- 零新 commit 時拒絕 make release (#328)
- Step 5 落地路由加入批次佇列分流 (#329)
- Bump pyasn1 (#327)
- V1.14.0

## [1.13.0] - 2026-07-23

### Changed

- V1.13.0

## [1.12.0] - 2026-07-23

### Added

- Add Dependabot config for uv and github-actions (#290)

### Changed

- Wheel 範圍守衛 + smoke test 落地 (#262) (#272)
- Task 4.3 unlink -- remove six real-checkout symlinks and resolver lanes after 4.2 tag verification (15/15 tasks) (#292)
- 專案架構改指向 ARCHITECTURE.md，移除重複的目錄樹與 Skill 執行步驟 (#251)
- Archive add-mycelium-cli-distribution -- promote mycelium-cli spec baseline (issue #222 Gap A closed)
- Bump 6 vulnerable deps to clear 17 Dependabot alerts (#299)
- Lessons delete + retire 退場機制（#242） (#284)
- Pipe masks upstream exit code (rule 13, PR #299 retro) (#306)
- Bump the python-minor-patch group across 1 directory with 11 updates (#304)
- Bump urllib3 (#301)
- Bump idna in /plugins/3rd-tools/skills/verify-gemini-models (#302)
- Bump cryptography (#303)
- Bump astral-sh/setup-uv from 4 to 7 (#294)
- Bump actions/checkout from 4 to 7 (#295)
- Bump actions/cache from 4 to 6 (#296)
- Lint_rule_frontmatter 機械 guard，防 globs: 類靜默失效 (#252) (#274)
- Bump mypy from 1.19.1 to 2.3.0 (#298)
- Pre-push-ruff-format-guard - block pushing unformatted .py (#272 retro) (#300)
- 安全更新也 group 成單一 PR (#309)
- 起草 ADR-0005 相容性閘門用能力探測不用 semver 版本字串 (#256) (#278)
- Correct AP3-C and retry-cap gotchas against 2.1.199/2.1.207 changelog (#310)
- Lessons add 寫入前查重，不再靜默 insert 重複 (#267 Part A) (#277)
- 用 openspectra archive 6 個完成 change，清空積壓 (#227) (#280)
- Rule 09 記錄 snapshot fixture 漂移（PR #280 CI 教訓） (#313)
- 統整 60 條 nightly-agent 孤兒分支，收斂為 8 條已驗證規則 (#312)
- Consolidate 3 residual 07-20 nightly-agent lessons (#314)
- Revert "fix(pr-flow): sync mob-code-review-only final.md rewrite table with engine" (#320)
- 加 Step 1.6 fact-assertion sweep，把 review surface 撐出 diff 之外 (#321)
- Gate mob review with a PR review contract (extracted from #305) (#316)
- Propose add-retro-evidence-gate (retro rule/hook write-time evidence gate) (#322)
- Amplify add-retro-evidence-gate to 5-layer spec (problem-frame, US+AC, Gherkin slugs, testplan)
- V1.12.0

### Fixed

- Drift-guard 把 git -C 路徑傳進 subprocess cwd，杜絕假陰性放行 (#258) (#273)
- State 檔加 repo 隔離維度，杜絕跨 repo 同號 PR fail-open (#246) (#271)
- Post-edit-mypy 收緊 grep pattern 相容 mypy 2.x (#308)
- 補 negative-trigger redirect 修正 over-trigger + 修 lint 雙計 bug (#307)
- 治理 pipeline (generated test/去重/slug/失敗訊號) (#259, #225) (#279)
- Wrapper 的 basename(pwd) fallback 加 [WARN]，不再靜默記錯 project (#276)
- Tree-drift-guard no longer false-blocks git commands with a pipe in a quoted arg (#315)
- Sync mob-code-review-only final.md rewrite table with engine

## [1.11.0] - 2026-07-18

### Changed

- Phase 1 打包骨架 - tasks/ 可安裝化，portman 白老鼠 (#222) (#249)
- Audit log 只記 block + 30 天每日輪替（PR #262） (#263)
- 用證據閘門與兩輪上限收斂 mob review (#266)
- Split codex skill into codex-review + codex-consult (#264)
- Vendor investigate skill from gstack (+ /lessons recall) (#268)
- Mycelium CLI distribution change proposal (issue #222 Gap A Phase A) (#269)
- Enforce the subshell-exit fail-open mechanically (#234 follow-up) (#241)
- Phase A install-from-git -- entry points, six-skill migration, stable hook binary (#281)
- V1.11.0

### Fixed

- LaunchAgent PATH 找不到 uv，nightly-agent 連壞 4 晚無人知 (#261)
- Agy review model 由 Gemini 3.1 Pro (High) 降為 (Low) (#265)
- Fix recurrence-check CLI (lessons search, not find) (#275)
- Repair silently-broken stdin form and the stale probes that caused it (#231)

## [1.10.0] - 2026-07-16

### Changed

- Route PR #224/#233 self-locate lessons into rule 13 (#235)
- Rm -rf must check both halves; never &&-gate a restore (#214 retro) (#236)
- 整併 clean-gone + clean-merged 成 /clean-wt（證據導向，預設只報告） (#239)
- Push 前擋下「已驗證的樹 != 要 push 的樹」 (#255)
- V1.10.0

### Fixed

- Self-locate skill repo via shared resolver, retire config.json lookup (#221 follow-up) (#224)
- Ignore inherited GIT_DIR/GIT_WORK_TREE when self-locating (#233)
- Amplifier TC parser sees 3 of 101 TCs and reports success (#223)
- Block make install from a worktree, fail loud (#232) (#234)
- 把 worktree 守門下推到 Python 層，覆蓋全部 5 個 sink (#240)
- Step 4b 補 --project，修 retro lesson 誤記 project scope (#244)
- Repair spectra-amplifier resource locator + plan plugin-primary delivery (#222) (#230)
- 讀取指令不再注入 --project，還原 CLI 宣稱的「預設全部 project」 (#248)
- 用 paths: 取代 globs: 讓條件式 rules 真正延遲載入 (#250)

## [1.9.0] - 2026-07-14

### Changed

- Pin frontier models for codex and agy review voices (#229)
- V1.9.0

## [1.8.0] - 2026-07-14

### Added

- Address post-merge review findings (#211 follow-up) (#214)

### Changed

- Skip PyPI hint when pyproject has no [build-system]; fix CHANGELOG MD033 (<name> -> backtick) (#216)
- Exclude generated CHANGELOG.md from markdownlint (#217)
- Route PR #210 retro lessons into rule files (#218)
- V1.8.0

### Fixed

- Bootstrap 自我定位 SKILL_REPO，不再信任共享 config key (#215)
- 套用 #215 的 self-locate 修法（同一 root cause） (#221)

## [1.7.0] - 2026-07-13

### Added

- Add verify-before-authoring member -- probe generalizations + reader-run commands (#200 retro) (#201)

### Changed

- Token/cost tracking + dedicated retrospectives table for /pr-retro (#205)
- PR #205 retro follow-ups (stale-symlink gotcha, cross-call bash vars) (#209)
- Skill-trigger-eval module (issue #186 B2 Phase 1) (#211)
- Run spectra-amplifier QA test design at high effort (#212)
- Pin effort medium for clean-merged and clean-gone commands (#213)
- V1.7.0

### Fixed

- Make agy review REVIEW-ONLY with guard + edit detection (#203)
- Write .pr-review exclude via --git-path so it works in worktrees (#204)
- Stop amplifier-verify misdetecting <name> placeholder as a spectra change (#207)
- Lessons 已與 handover 分家，修正 session_id 溯源 (#210)

## [1.6.0] - 2026-07-09

### Added

- Add issue-triage skill for periodic GitHub issue governance (#202)

### Changed

- V1.6.0

## [1.5.2] - 2026-07-08

### Added

- Add EFC paper reference notes for design and experiments (#134)
- Add Quoting Rule 7 -- bare $VAR + non-ASCII folds into name (#198 retro) (#200)

### Changed

- V1.5.2

### Fixed

- Resolve review base from upstream remote for fork PRs (#196) (#198)
- Per-repo skill_repos map to end skill_repo drift (#197) (#199)

## [1.5.1] - 2026-07-08

### Added

- Add figma-design-sync skill for Figma-to-OpenSpec design handoff (#180)
- Add symlink preflight to rule 11 Dual-Source Document Ownership (#189)
- Add lint_skill_overlap.py over-trigger detector (B1 MVP) (#190)

### Changed

- Define LGTM-with-trickle-NITs convergence judgment (#184)
- Internalize SkillOps framing into rule 11 + pr-retro (#188)
- Figma MCP/REST library limitations (context7 + agy verified) (#182)
- Prune CLAUDE.md duplicates + record PR #190 retro lessons (#191)
- Recheck PR status in Step 6 before group re-review (#193)
- V1.5.1

### Fixed

- Correct figma-design-sync Figma MCP contract (follow-up to #180) (#181)
- Repo-wide skill audit fixes (3 Critical / 12 Important / NITs) (#183)
- Correct two inaccurate simple_expansion claims in rules-context (#192)
- Drive Codex R1 through codex exec so the skill-hijack guard works (#195)

## [1.5.0] - 2026-07-02

### Added

- Add mob-code-review-only skill (review others' PRs, suggestions only) (#171)
- Add CI/release/python/license badges and Apache-2.0 LICENSE (#165)
- Add distill subcommand + harden pr-retro capture quality (#173)
- Add problem-frames methodology skill for R/S/W framing (#174)

### Changed

- Draft via Claude Code CLI (subscription) instead of API key (#169)
- 因應 Claude Code 2026-W25 更新調整 rules/CLAUDE.md/settings (#167)
- Adopt Claude Code 2.1.186-2.1.195 release changes into doc-layer defenses (#176)
- Pin mechanical toil commands to sonnet model (#178)
- V1.5.0

### Fixed

- Gate is_due on last attempt, not last success (stop retry-storm) (#170)
- Amplifier-verify reads worktree testplan + accepts 2-part TC-IDs (#172)
- Use git fetch + FETCH_HEAD for setup-review-dir.sh base branch (#175)
- Thread --repo-root so branch detection targets the right repo (#177)

## [1.3.3] - 2026-06-23

### Changed

- V1.3.3

### Fixed

- Stop agy_validate false-rejecting narrated reviews (#168)

## [1.3.2] - 2026-06-20

### Added

- Add CSV import for einvoice blank upload
- Add command
- Add Gmail scan task module
- Add Python dev quality toolchain (ruff, mypy, pre-commit, CI)
- Add .worktrees/ to .gitignore
- Add QA test suite covering all 3 task modules
- Add Gmail billing PDF pipeline with parsers and skill runbooks
- Add markdownlint-cli2 linter for markdown files
- Add parse_git_dir.py + fix Rule2 false positive + Protection 3 (#116)
- Add pr-review-cycle-mob skill for multi-model group PR review (#117)
- Add CLAUDE_EFFORT effort-level branching to all exec skills (#118) (#127)
- Add pre-merge bump-version reminder checkpoint (#131)
- Add exec wrapper deny-rule penetration section (#128)
- Add claude ultrareview as alternative cross-model review option (#129)
- Add CLAUDE_CODE_SESSION_ID and PostToolUse hook docs (#130)
- Add release pipeline with test gates and GitHub CI integration (#132)
- Add list_non_gstack_skills.sh to replace AP1 for-loop (#136)
- Add codex skill + install-force-one to reclaim gstack-overwritten skills (#139)
- Add effort level strategy with high as default (#142)
- Add SaaS invoice PDF amount extractor (#144)
- Add spectra plugin v0.1 -- openspec workflow packaging (#146)
- Add bilingual EN/ZH description of stack benefits and architecture (#1)
- Add GitHub Actions CI and release workflows (#5)
- Add PR #8 retro gotchas -- CI merge commit and --orphan (#10)
- Add Codex/Gemini extract pipeline to reduce token cost (#9)
- Add mob-detection cache to pr-review-cycle-mob
- Add make release target with plugin lockstep versioning (#11)
- Add trap ERR rollback pattern to bash-anti-patterns rule 13 (#15)
- Add process substitution multi-line read pattern to rule 13 (#16)
- Add Vertex AI auth detection for Gemini in mob review
- Add PR #13 lessons -- hook registration, scanner gate design
- Add deny list for destructive git/shell operations
- Add harness plugin (#17)
- Add lessons from PR #18 retro (#21)
- Add gemini allow-list patch script + mob review env check (#25)
- Add $? simple_expansion case + Gemini workspace sandbox note (#28)
- Add stderr routing and sentinel anti-pattern lessons from PR #31
- Add retro lessons from PR #25 (#26)
- Add fire-and-forget event logging to AP1/AP2 hooks (#35)
- Add audit log to AP1/AP2/smart-fix hooks + analysis CLI (#32)
- Add cross-doc cite verification rule (PR #415 retro) (#37)
- Add allow-list hygiene rule + extract PR review setup script (#39)
- Add D9 Subagents & D10 Navigation scanners; enhance D1/D2/D4 with v2 features (#30)
- Add upstream tracking check before git push (rule 15) (#33)
- Add revert PR pre-merge rebase checklist to rule 15 (#59)
- Add tasks.md for rules-english-recall-audit (#63)
- Add repeat-block analysis + transcript backfill (#68)
- Add no-capture hint to agy Stage 1 and Stage 2 (#70)
- Add code-reviewer agent fallback for CC < 2.1.146 (#75)
- Add MD028 blockquote + no-capture hint patterns to rule 11 (#71)
- Add .spectra.yaml
- Add /agy standalone Gemini review skill (#90)
- Add change spec
- Add /pr-review-cycle commands, drop /pr and codex skill (#97)
- Add writing plugin; move detect-ai-slop from 3rd-tools (#98)
- Add PATH= prefix, multi-line commit, output filter to rules-context.md (#107)
- Add retro lessons from PR #107 (#108)
- Add wrapper script to eliminate bash anti-pattern prompts (#109)
- Add gherkin-scenario-writer subagent + Step 1c parallel dispatch (#110)
- Add qa-test-designer subagent + methodology.md dual-track (Phase B) (#112)
- Add pull conflict resolver to avoid process substitution (#113)
- Add verify-done skill (#115)
- Add parallel pre-review check step (#116)
- Add writing plugin + agy/detect-ai-slop/claude-md-prune to README; fix Makefile status label (#120)
- Add /pr-cycle autonomous PR lifecycle orchestrator (#119)
- Add linter suppression tracking rule to 09-test-conventions (#122)
- Add markdownlint auto-fix hook and plugin version lockstep warn rule (#121)
- Add Codebase Research SOP to bash anti-patterns (#123)
- Add effectiveness review — structural eval works, token balance gap (#127)
- Add RFC 2119 severity standard to PR review cycle (#126)
- Add D11 Context / Token Economy dimension (#129)
- Add pr-control-log skill for AI behavior auditing (#135)

### Changed

- Initial commit
- Merge pull request #1 from howie/feat/csv-import-einvoice
- Merge pull request #2 from howie/feat/gmail-scan
- Merge pull request #3 from howie/feat/gmail-scan
- Merge pull request #4 from howie/feat/qa-tests
- Merge pull request #5 from howie/feat/gmail-billing
- Update gitignore
- Merge pull request #6 from howie/fix/billing-parsers
- Global CSV Schema 10 欄 + service enrichment + dbs_bank bug fix
- Merge pull request #7 from howie/feat/add-parser
- 合併 gmail-billing-monthly 並改善 gmail-scan/billing skills
- Merge pull request #9 from howie/feat/improve-gmail-skills
- 移除已完成的 docs/ 計畫文件
- 統一 runtime 檔案至 .runtime/ 目錄
- Merge pull request #10 from howie/feat/improve-gmail-skills
- 整合 my-skills 知識型 skill 至 monorepo
- Merge pull request #11 from howie/claude/ecstatic-lamarr
- Merge pull request #13 from howie/claude/build-agent-architecture-6Ze8p
- 移除硬編碼路徑、修復 mypy 143 errors、強化 CI 檢查
- Merge pull request #12 from howie/refactor/fix-paths-and-enforce-checks
- Update .gitignore
- 新增 icf-global-news-digest 知識型 skill
- 新增 protect-push skill — 防止 worktree branch 直推 origin/main
- Merge pull request #15 from howie/worktree-billing-handling
- 統一 output/ 目錄結構 + SKILL.md 加入 type 分類
- Merge pull request #16 from howie/refactor/output-dir-and-skill-type
- 新增 gmail-newsletter skill 與 scheduler 排程基礎設施
- 實作 CTBC/HNCB 信用卡 parser，修正 HSBC OCR 描述偏移，修復 format CSV 去重
- Merge pull request #17 from howie/feat/billing-parsers-dedup
- Merge pull request #18 from howie/feat/billing-parsers-dedup
- 新增 2024~2025 信用卡帳單交叉驗證與 HSBC 補匯入腳本
- Merge pull request #19 from howie/feat/billing-parsers-dedup
- Update gitignore
- Merge remote-tracking branch 'origin/main' into worktree-feat-import-newsletter-gmail
- Merge pull request #20 from howie/worktree-feat-import-newsletter-gmail
- 新增 .claude/rules/ 專案慣例指引
- Merge pull request #21 from howie/feat/claude-rules
- 安裝 steve-jobs-perspective skill (#26)
- 安裝 handover skill — 跨對話工作交班系統 (#27)
- 掃描富邦/國泰/永豐金證券月對帳單，彙整庫存股票總現值 (#25)
- 新增完整安裝指南與 Syncthing 同步支援 (#29)
- 安裝 flutter-tdd skill — Flutter TDD 專家知識型指引 (#30)
- Gwscli Go binary 取代 gws CLI，支援多帳號 OAuth (#31)
- 安裝 insight-collector skill — Stop hook 自動收集 ★ Insight 至 JSONL (#32)
- 新增 SaaS 發票追蹤 skill，使用 gwscli (#33)
- Rename agents→session-memory，建立 4 個 sub-agent 定義 (#35)
- 新增 spectra-amplifier 知識型 skill (#36)
- 新增 messages send 指令，icf-global-news-digest 改用 gwscli (#37)
- Newjob 改用 worktree-first 工作流，新增 learn skill (#38)
- 帳號自動偵測（Adapter Pattern，四層 fallback） (#39)
- Make install 自動 build Go binaries (#40)
- 將 Claude commands 移至 commands/ 並透過 make install 安裝至 user-level (#43)
- User-level commands、handover 跨機器路徑、PR review 修正
- 新增 AgentShield 安全掃描至 CI 流程 (#45)
- 建立 LedgerOne 帳單匯入 task module 與 skill (#48)
- 新增 auto-handover 三層防護，context 接近上限自動建議交班 (#49)
- 整合 session-memory 教訓，建立三源統一查詢入口 (#51)
- Merge pull request #51 from howie/feat/learn-session-memory-integration
- Auto-handover 成功率評估機制 Phase 1 (#53)
- 新增每日 AI 數位足跡聚合 skill (#52)
- 新增 SaaS 代墊請款 skill (#58)
- 新增 make ci 本地 CI fallback 指令 (#61)
- Merge pull request #65 from howie/fix/verify-ai-models-review
- Simplify hook scripts
- Merge pull request #64 from howie/worktree-debug-auto-handover
- 新增 Gemini 模型可用性驗證 skill (#62)
- 重構 verify-ai-models → verify-gemini-models，加入 Gemini 3.x global 端點支援 (#66)
- 加入 recap hook 收集 Claude Code away_summary (#68)
- 新增 ci-triage、new-task-module skill 與 PostToolUse mypy hook (#69)
- 新增 /debug_report skill — 除錯報告與清理儀式 (#70)
- 機器層 Port 分配登錄系統 (#71)
- Claude Code 為主要安裝目標，支援 npx skills (#75)
- 引入 scope frontmatter，區分全域與本 repo 限定 skill (#77)
- 用 heptabase CLI 自動推入 note (#76)
- 新增 pr-review-cycle-codex skill (#79)
- 新增 bash-anti-patterns skill、rule 與可選裝 PreToolUse hook (#81)
- 補充 bash-anti-patterns 5 秒自我檢查清單
- Revert "feat(rules): 補充 bash-anti-patterns 5 秒自我檢查清單"
- 補充 bash-anti-patterns 5 秒自我檢查清單 (#83)
- 補充 bash-anti-pattern-violations v2 規則素材 (#85)
- AP2 PreToolUse hook + Rule 14 shell quoting hygiene (#86)
- AP1 高頻違規速查 + PreToolUse hook + Cases 16-18 (#87)
- Simplify step before Review (#88)
- Bump-version -- cross-project version bump + CHANGELOG + commit-msg hook (#90)
- Copy .claude/settings.local.json into worktree (Step 2b) (#91)
- D class bash anti-pattern three-layer defense (Cases 25/26 + bash-to-script agent) (#92)
- 新增 anthropics/claude-code bash hook issues 追蹤 (#93)
- Bash anti-patterns v2 -- AP3 stateful cd + rule 14/15 + hook scope (#94)
- Heptabase-daily-journal -- nightly Heptabase journal update skill (#95)
- Patch-pr-review-agents -- auto-apply git -C rule to plugin agents (#96)
- Gbrain vs session-memory 優缺點分析 (#97)
- Flutter 專案同步 VERSION 純文字檔 (#101)
- SKILL.md bash anti-pattern lint + AP1 Detection-5 (#103)
- Pr-review-cycle 加入 Spectra Archive + Jira Sync 收尾步驟 (#106)
- Pr-retrospective skill + handover --exclude-tags discriminator (#108)
- Rule 13 新增「優先使用 Claude 內建工具搜尋程式碼」 (#109)
- Apply release note features (worktree.baseRef + CLAUDE_EFFORT) (#111)
- Bash-hygiene plugin + marketplace (#112)
- Smart-fix hook with auto-corrected command output (#115)
- Migrate gws to gwscli across SKILL.md / agents / tasks docs (#133)
- Simplify mob review threshold + add scope drift step (#135)
- Lesson routing classifier + /claude-md-prune skill (#145)
- Init yibi-stack public repo from ainization-skill
- Update skills/README.md to yibi-stack actual skills + spectra plan ADR
- Reorganize skills into 7 plugin packs for selective marketplace install (#3)
- Block worktree checkout of main/master (#8)
- Apply Claude Code 2026-W20 release notes (#12)
- Claude Code harness 就緒度評量 skill (#13)
- Enhance scanners + add harness-eval-focus sub-skill (#20)
- Rule 5 加入 multi-var 腳本拆解指引
- Step 3g -- Spectra version drift check (Layer 3A)
- Detection 6 -- block rg BRE backslash-pipe in ERE context (#22)
- Merge remote-tracking branch 'origin/main'
- Append PR #23 lessons to rules 13 and 14
- PR #303 retro -- hook doc verification + Gemini @file agentic mode warning (#34)
- FAQ for pr-test-analyzer test-design anti-patterns (#36)
- Land 3 retro lessons (rule 11 + rule 15) (#38)
- Migrate Gemini CLI → Antigravity CLI (agy) (#41)
- Append agy lessons from PR #41 retro (#45)
- Simplify comments and parser in PreCompact hook (#46)
- D9/D10/D4 improvements + mob-review Step 7 bug fix (#42)
- Audit log v2 + /recall command + pre-commit gate (#48)
- Promotion gate + rule consolidation (#50)
- Translate 01-language-and-tone to English
- Translate 03-security to English
- Translate 02-error-and-import to English
- Translate 15-irreversible-operations to English
- Translate 16-allowlist-hygiene to English
- Translate 13-bash-anti-patterns to English
- Replace --dangerously-skip-permissions with --sandbox
- Revert accidental direct push of 6 rules translations (#55)
- Add pre-registered protocol for pr-review-mob multi-tier A/B experiment (#51)
- Blank proposal.md gate for openspec changes (#54)
- Sunset gemini CLI scripts, sync --sandbox in docs (#57)
- Rules-english-recall-audit token optimization study (#53)
- Housekeeping -- commit weekly docs, spectra config, gitignore (#64)
- Integrate /less-permission-prompts guidance into rule 16 and bash-hygiene-audit (#66)
- Update harness-eval D2/D3/D4 rubric for Claude Code 2.1.133-2.1.150 (#67)
- Codify PR #68 lessons -- worktree gotcha + nosec conventions (#72)
- Skip mypy on CLAUDE_EFFORT=low + update CLAUDE.md gotchas (#69)
- Update harness-eval D2/D3/D4 rubric for CC 2.1.133-2.1.150 (#74)
- Translate 6 always-loaded rules to English (#77)
- Mark PR-C tasks done in rules-english-recall-audit
- Translate bash-anti-patterns SKILL.md body to English (#79)
- Record post-PR-C token actuals -- 35.9% reduction (#78)
- Translate pr-review-cycle and pr-review-cycle-mob SKILL.md body to English (#84)
- Enhance D5 scoring with three-sub-item semantic rubric (#83)
- Codify three lessons from PR #83 mob review (#87)
- Translate SKILL.md and .claude/rules/ body to English (pr-d batch2 + pr-e) (#86)
- Mark T-D1-D5 + T-E1-E9 done in tasks.md (#88)
- Translate protect-push SKILL.md body to English
- Typed lessons table with confidence scoring, decay, and /lessons command (#85)
- Translate spectra-amplifier and qa-test-design SKILL.md to English (Batch 4) (#89)
- Spectra upgrade settings + gitignore, remove archived changes
- Ignore spectra auto-generated AI tool files
- Ignore experiments/ directory
- Ignore spectra-generated slash commands and project config
- Mark T-D6-D10 done in tasks.md
- Rename session-memory → mycelium (#93)
- Append PR #92 retro lessons to rules/02, rules/13, CLAUDE.md (#94)
- Prune CLAUDE_EFFORT gotchas to rule 11, drop dup Search Strategy, add PR-91 lessons (#96)
- PR #97 lesson writebacks (#99)
- $CLAUDE_JOB_DIR Edit/Write permission 無法用 option 2 永久放行 (#100)
- Layered memory (#101)
- PR #101 lesson writebacks — module rename hook drift + idempotent schema migration (#106)
- Spectra-amplifier Wave D Phase 1 (#104)
- Append PR #112 retro lessons to rule 11 + CLAUDE.md (#114)
- Mark multitier A/B protocol HOLD — 0/16 trials (readout 2026-06-07)
- Append tool-output field verification + exit code lessons to rule 11 (#117)
- Nightly self-improvement agent (#118)
- Translate CLAUDE.md Known Gotchas to English; route 4 to rules (#124)
- SDD 三方比較研究 — Spec Kit / OpenSpec / Spectra × Teddy 五層約束 (#125)
- Prune CLAUDE.md and append PR #119 lessons (#128)
- Post-PR#130 cleanup -- lessons, ADR, remove weekly reports (#133)
- Align CLAUDE_JOB_DIR wording across rule 11 / 16 / pr-review-cycle-mob (#148)
- Rename lifecycle skills to fast/deep, upgrade amplifier-verifier (#150)
- Route PR #150 lessons to symlink gotcha and rule 11 sync section (#152)
- Retro lessons from PR #135 pr-control-log (#151)
- Post review summary to PR as a comment before fixes (#158)
- Codify PR #157 agy lessons into rule 13, pr-cycle-deep, CLAUDE.md (#159)
- V1.3.1 (#161)
- Default to silent cache reuse with auth re-verify (#164)
- V1.3.2

### Fixed

- Fix pytest testpaths and create test/docs directories
- Sync ruff version and add github_token to claude-code-action
- 修復 DBS CC parser 誤判亂碼 + 新增 card mapping 基礎
- 回應 code review — mypy hook 加 files filter、Dialog type annotation
- 修復 CI mypy/markdownlint 失敗
- 修正 icf-global-news-digest skill 分類與安全問題（PR review）
- 修復 protect-push hook 靜默失效與 SKILL.md 可攜性問題
- PR review 修復 — type 解析、目錄樹結構、docstring
- PR review 修復 — dedup、silent fallback、error handling
- 修正 sinopac_cc type annotations 與 hsbc_cc import-untyped
- 修正 PR review 發現的錯誤處理與靜默失敗問題
- 將 skill type 從 exec 更正為 tool (#28)
- 修復跨機器絕對路徑，支援多台機器共用 handover (#44)
- 修正 python3 -c 內嵌 try/except 語法錯誤 (#47)
- 擴充 protect-push 防護範圍至三個高風險操作 (#50)
- 修正 PR review 發現的五個問題
- 修正 working_dir 被 uv --directory 覆蓋為 skill_repo 路徑的問題 (#54)
- 修正 project 欄位永遠偵測為 ainization-skill 的問題 (#60)
- 修正 PR review 發現的所有問題
- 改善 PreCompact Hook 判斷邏輯
- 修正 markdownlint 與 ruff 錯誤
- 修正 GNU stat 造成第二次攔截 crash 的 bug
- 修正 FILE_MTIME=0 永遠過期 bug + 補 disown
- 修正 markdownlint MD032 list blank lines
- 明確捕捉 test_metrics_eg_001 的預期 UserWarning (#67)
- Detect_project() 在 worktree 下回傳主 repo 名稱 (#72)
- 新增 Makefile hook target，修補安裝路徑碎片化 (#73)
- 移除全域 docker compose，補齊 Step 3 bash guard (#78)
- Handover/handover-back 改用 jq，移除 inline Python (#80)
- Pr-review-cycle-codex 補 codex CLI flag 相容性 fallback (#84)
- 修正 Case 18/19 complexity score 及補 skills/.claude gitignore (#89)
- 修正 bash 指令字串內的 emoji 與 em dash（Anti-Pattern 2） (#82)
- 以 git rev-parse --show-toplevel 取代 CLAUDE_PROJECT_DIR (#98)
- 修正 newjob.md bash anti-pattern 違規（AP1/AP2/AP3） (#99)
- Handover/session-memory bash anti-patterns + AP2 hook tests (#102)
- Fix jq single-quoted filter in subshell triggers CC static analyzer (#104)
- Bump-version 消除 bash+SKILL_DIR 反模式 (#105)
- 遷移 jq skill_repo 至 python3 -c，消除 CC 確認框（Case 27） (#107)
- Pr-review-cycle-codex -- 前置需求 bash 去除 expansion/simple_expansion (#100)
- 修正 newjob.md bash anti-pattern 違規（Case 28） (#110)
- Pr-review-cycle-codex Step 7 fallback add -C flag (AP3 Sub-class A)
- Correct repository owner from ainization to howie (#114)
- Handle git -C worktree paths + block push on main (#113)
- Eliminate bash anti-patterns causing confirmation prompts (#134)
- V0.2.1 fix(skills): fix bash anti-patterns in pr-review-cycle skills (#138)
- Guard against worktree checking out main branch (#141)
- Fix Gemini auth detection for gemini-credentials.json (#4)
- Re-enable all markdownlint rules and fix violations
- Fix skill README classification rule, auth regex, and make target naming (#6)
- Namespace /tmp/pr-review by worktree to prevent parallel session clashes (#14)
- D4 scanner fallback to skills/ for source repos (#18)
- Use single quotes for python3 -c to fix Unhandled node type: string hook (#19)
- Extend git commit exemption to cover git -C /path commit form (#23)
- Prohibit echo exit pattern in Gemini Stage 1 (#24)
- Move REVIEW_DIR to worktree root + fix codex stdout capture (#29)
- Gracefully handle missing gitCommitSha field (#31)
- Extract 6 inline bash blocks to scripts (#40)
- 移除 PreCompact hook 的冗餘 matcher 雙重檢查 (#44)
- Apply Round 2 review fixes
- Replace brace+quote error pattern with if/fi form (#47)
- Eliminate all AP1/AP2 violations across plugins + Makefile (#43)
- Fix E501 in hook tests and align make lint scope with CI (#49)
- Resolve markdownlint violations from PR #59 + disable MD060 (#60)
- Switch BASE_BRANCH/GEMINI_MODEL from env var to positional param
- Replace /simplify with /code-review in PR cycle skills (2.1.147) (#62)
- Replace git rev-parse with CLAUDE_PROJECT_DIR in settings.json (#65)
- Extract Step 0 bash to scripts, eliminating confirm dialogs (#73)
- Rename /learn->recall + agy stage2 JSON extraction with dead guard removed (#76)
- Resolve stash-pop conflicts in enhance-d5-behavior-harness, keep upstream version
- Skip skills/openspec/ ghost dir in install loop (#91)
- Exempt python -m tasks.session_memory arg values from AP2 scan (#92)
- Replace heredoc-in-quotes antipattern with --body-file / -F (#95)
- Extract handover-read to script, fix Quoting Rule 5 violations (#103)
- Extract bash blocks to scripts — eliminate 4x Contains expansion dialogs (#111)
- D3 Grep tool first, ADR-0002 for CC parser bug, regression test (v1.3.0) (#130)
- Replace /recall with /lessons find (#155)
- Harden agy review against nested-worktree agentic failures (#153) (#156)
- Feed review prompt via stdin to avoid nested-worktree agentic failures (#157)
- Honor GH_REPO when resolving repo slug in detect (#160)
- Gate plugin-agent dispatch + align skill/plugin scope (#163)
- Release.sh unbound-var + changelog.sh MD012/duplicate (#162)

### Removed

- Remove bash anti-patterns triggering CC confirmation dialogs (#137)
- Remove unnecessary rm-f after git commit-F (#105)

[1.24.3]: https://github.com/heyu-ai/yibi-stack/compare/v1.24.2..v1.24.3
[1.24.2]: https://github.com/heyu-ai/yibi-stack/compare/v1.24.1..v1.24.2
[1.24.1]: https://github.com/heyu-ai/yibi-stack/compare/v1.24.0..v1.24.1
[1.24.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.23.24..v1.24.0
[1.23.24]: https://github.com/heyu-ai/yibi-stack/compare/v1.23.19..v1.23.24
[1.23.19]: https://github.com/heyu-ai/yibi-stack/compare/v1.23.18..v1.23.19
[1.23.18]: https://github.com/heyu-ai/yibi-stack/compare/v1.23.17..v1.23.18
[1.23.17]: https://github.com/heyu-ai/yibi-stack/compare/v1.23.2..v1.23.17
[1.23.2]: https://github.com/heyu-ai/yibi-stack/compare/v1.21.0..v1.23.2
[1.21.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.20.3..v1.21.0
[1.20.3]: https://github.com/heyu-ai/yibi-stack/compare/v1.16.0..v1.20.3
[1.16.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.15.2..v1.16.0
[1.15.2]: https://github.com/heyu-ai/yibi-stack/compare/v1.15.0..v1.15.2
[1.15.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.14.0..v1.15.0
[1.14.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.13.0..v1.14.0
[1.13.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.12.0..v1.13.0
[1.12.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.11.0..v1.12.0
[1.11.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.10.0..v1.11.0
[1.10.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.9.0..v1.10.0
[1.9.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.8.0..v1.9.0
[1.8.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.7.0..v1.8.0
[1.7.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.6.0..v1.7.0
[1.6.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.5.2..v1.6.0
[1.5.2]: https://github.com/heyu-ai/yibi-stack/compare/v1.5.1..v1.5.2
[1.5.1]: https://github.com/heyu-ai/yibi-stack/compare/v1.5.0..v1.5.1
[1.5.0]: https://github.com/heyu-ai/yibi-stack/compare/v1.3.3..v1.5.0
[1.3.3]: https://github.com/heyu-ai/yibi-stack/compare/v1.3.2..v1.3.3
[1.3.2]: https://github.com/heyu-ai/yibi-stack/compare/v1.3.1..v1.3.2

<!-- generated by git-cliff -->

## 1. Wrapper 順序測試（Wrappers report admin-policy exit 3 before the timeout check）

- [ ] 1.1 依 design「wrapper 順序測試用 stub 取代 helper，而不是用真的 agy stand-in 拉長耗時」，在 `plugins/dev-cycle/skills/pr-cycle-deep/scripts/tests/test_agy_scripts.py` 新增參數化行為測試 `test_wrapper_admin_policy_exit_3_wins_over_timeout`（r1、r2 各一）。測試在副本 runtime 中把 `agy_isolate.py` 換成 stub：sleep 2 秒後 exit 3，並設 `AGY_PRINT_TIMEOUT_SECS=1`。完成後可觀察到：兩支 wrapper 都回 3、stderr 含「標成 unavailable」、review 目錄沒有任何 `*.timeout-partial*`。驗證：`uv run pytest plugins/dev-cycle/skills/pr-cycle-deep/scripts/tests/test_agy_scripts.py -k admin_policy_exit_3` 兩案皆 passed。
- [ ] 1.2 [after: 1.1] 用 mutation 證明 1.1 的測試守得住順序：在隔離副本中，把 `agy-r1-stage1.sh` 的 exit 3 條件改成永遠不成立（W1），以及把 `agy-r2.sh` 的同一個條件改成永遠不成立（W2）。每個 mutant 只改一處，並先斷言 anchor 有套用；從備份還原，並逐位元比對還原後與原檔相同。驗證：W1、W2 各自讓對應案例 failed（KILLED），結果記錄在 PR body。

## 2. 預算不足回 124 的說明

- [ ] 2.1 依 design「預算不足時沿用 exit 124，不改成 exit 1」，在 `agy-r1-stage1.sh` 與 `agy-r2.sh` header 的 `退出碼` 說明中，補上 124 的第二種成因：「或組織 admin policy 擋下後剩餘預算不足以重跑（未逾時、不隔離輸出；請調高 AGY_PRINT_TIMEOUT_SECS）」。完成後兩支 header 對 0、3、124 的描述與 `agy_isolate.py` 的實際 exit 路徑一致。驗證：agent 逐行對照 header 與 helper 的 `remaining < 1` 分支和 exit 3 分支，做 content review。
- [ ] 2.2 在 `plugins/dev-cycle/skills/mob-code-review-only/SKILL.md` 說明 agy script exit code 的段落，補上同一句 124 說明。同時標明這裡的 exit 3 是 agy script 回的，不是 `review_checkpoint.py` 回的（PR #693 NIT CR-5）。完成後 mob-code-review-only 與 pr-cycle-deep SKILL.md 對 exit 3、124 的說法一致。驗證：content review 加上 `uv run pre-commit run markdownlint-cli2 --files plugins/dev-cycle/skills/mob-code-review-only/SKILL.md` 通過。

## 3. Spec delta 與發布

- [ ] 3.1 依 design「用 ADDED 新增 requirement，不 MODIFIED 既有的 permission contract」，確認 delta spec 的兩個 requirement 與已上線行為一致：「Organization admin policy denial degrades to a bounded no-shell rerun」與「Wrappers report admin-policy exit 3 before the timeout check」。逐一核對 scenario 引用的測試名稱都存在於 `test_agy_isolate.py`／`test_agy_scripts.py`，exit-code mapping matrix 的每一列都有對應測試。驗證：`spectra validate agy-admin-policy-spec-sync` 通過，並用 grep 確認每個引用的測試函式名稱命中。
- [ ] 3.2 六個 plugin 的版號 lockstep 升一個 patch，讓修改過的 wrapper 與 SKILL.md 透過 `claude plugin update` 送到使用者手上。驗證：`bash scripts/sync-plugin-versions.sh <next-patch>` 後，`uv run python scripts/check_plugin_version_bump.py` 通過。
- [ ] 3.3 [after: 1.1, 2.1, 2.2, 3.1, 3.2] 全量 CI 綠燈。驗證：先 `git add` 新增與修改的檔案，再跑 `make ci`，exit 0。PR body 逐行寫 `Closes #695`。

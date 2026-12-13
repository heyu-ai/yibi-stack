"""AgentsDB：handover SQLite 資料庫層。"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import HANDOVER_DB_PATH
from .models import (
    ControlLogEntry,
    ControlLogSession,
    EventType,
    HandoverEvent,
    HandoverRecord,
    LessonRecord,
    LessonSource,
    RetrospectiveRecord,
    SessionType,
)


def compute_effective_weight(
    lesson: LessonRecord,
    now: datetime,
    bot_trust_weight: float,
) -> float:
    """計算 lesson 的 effective_weight（排序用浮點數）。

    公式：confidence * decay(age) * log(access_count + 1) * bot_trust_weight
    decay(age) = 0.5 ^ (age_days / 90)（90 天半衰期指數衰減）

    age 使用 last_accessed_at（若有）否則使用 ts（建立時間）。
    """
    ts_str = lesson.last_accessed_at or lesson.ts
    try:
        ts = datetime.fromisoformat(ts_str)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
    except (ValueError, TypeError):
        ts = now

    age_days = max(0.0, (now - ts).total_seconds() / 86400)
    decay: float = float(0.5 ** (age_days / 90))
    freq: float = math.log(lesson.access_count + 1)
    return float(lesson.confidence) * decay * freq * bot_trust_weight


_JSON_ARRAY_COLS = (
    "completed",
    "decisions",
    "blocked",
    "next_priorities",
    "lessons_learned",
    "attempted_approaches",
    "tags",
    "last_files",
)

_RETRO_JSON_ARRAY_COLS = (
    "completed",
    "decisions",
    "next_priorities",
    "lessons_learned",
    "tags",
    "token_cost_by_model",
    "token_optimization_notes",
)


class AgentsDB:  # pylint: disable=too-many-public-methods
    """Handover SQLite：lazy connect、WAL 模式、自動建表。

    跨多張 table（handovers/retrospectives/lessons/events/control_log）的 facade，
    公開方法數量因此超出 pylint 預設門檻——用 class 層級 disable 取代全域門檻調整，
    避免影響其他 class 的檢查範圍。
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = str(db_path or HANDOVER_DB_PATH)
        self._conn: sqlite3.Connection | None = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            # :memory: 不需要建父目錄
            if self._db_path != ":memory:":
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self._db_path)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def init_db(self) -> None:
        """建立 handovers table 與索引（冪等）。

        schema 與舊 `skills/handover/scripts/init_db.sh` 相容，另加 project 欄位。
        """
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS handovers (
              id                   TEXT PRIMARY KEY,
              timestamp            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now')),
              operator             TEXT NOT NULL DEFAULT 'howie',
              session_type         TEXT NOT NULL
                                   CHECK(session_type IN ('sdd','debug','discussion','admin')),
              topic                TEXT NOT NULL,
              conversation_summary TEXT NOT NULL,
              completed            TEXT NOT NULL DEFAULT '[]',
              decisions            TEXT NOT NULL DEFAULT '[]',
              blocked              TEXT NOT NULL DEFAULT '[]',
              next_priorities      TEXT NOT NULL DEFAULT '[]',
              lessons_learned      TEXT NOT NULL DEFAULT '[]',
              attempted_approaches TEXT NOT NULL DEFAULT '[]',
              tags                 TEXT NOT NULL DEFAULT '[]',
              device               TEXT,
              agent_type           TEXT DEFAULT 'unknown',
              subscription_account TEXT,
              branch               TEXT,
              working_dir          TEXT,
              last_files           TEXT DEFAULT '[]',
              test_status          TEXT,
              token_usage_estimate TEXT,
              project              TEXT,
              source_bot           TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_handovers_timestamp
              ON handovers(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_handovers_topic
              ON handovers(topic);
            CREATE INDEX IF NOT EXISTS idx_handovers_session_type
              ON handovers(session_type);
            CREATE INDEX IF NOT EXISTS idx_handovers_tags ON handovers(tags);
            CREATE INDEX IF NOT EXISTS idx_handovers_project ON handovers(project);
            CREATE INDEX IF NOT EXISTS idx_handovers_account
              ON handovers(subscription_account);

            CREATE TABLE IF NOT EXISTS retrospectives (
              id                   TEXT PRIMARY KEY,
              timestamp            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now')),
              operator             TEXT NOT NULL DEFAULT 'howie',
              pr_number            INTEGER NOT NULL,
              topic                TEXT NOT NULL,
              conversation_summary TEXT NOT NULL,
              completed            TEXT NOT NULL DEFAULT '[]',
              decisions            TEXT NOT NULL DEFAULT '[]',
              next_priorities      TEXT NOT NULL DEFAULT '[]',
              lessons_learned      TEXT NOT NULL DEFAULT '[]',
              tags                 TEXT NOT NULL DEFAULT '[]',
              device               TEXT,
              agent_type           TEXT DEFAULT 'unknown',
              subscription_account TEXT,
              branch               TEXT,
              working_dir          TEXT,
              project              TEXT,
              source_bot           TEXT,
              token_input_tokens   INTEGER,
              token_output_tokens  INTEGER,
              token_cache_read_tokens     INTEGER,
              token_cache_creation_tokens INTEGER,
              token_total_cost_usd REAL,
              token_cost_by_model  TEXT NOT NULL DEFAULT '[]',
              session_effort       TEXT,
              token_optimization_notes TEXT NOT NULL DEFAULT '[]',
              token_usage_source   TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_retrospectives_pr_number
              ON retrospectives(pr_number);
            CREATE INDEX IF NOT EXISTS idx_retrospectives_timestamp
              ON retrospectives(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_retrospectives_project
              ON retrospectives(project);

            CREATE TABLE IF NOT EXISTS handover_events (
              id            TEXT PRIMARY KEY,
              timestamp     TEXT NOT NULL,
              session_id    TEXT,
              event_type    TEXT NOT NULL,
              source_layer  TEXT,
              matcher       TEXT,
              handover_id   TEXT,
              project       TEXT,
              device        TEXT,
              extra_json    TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_events_timestamp
              ON handover_events(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_events_session
              ON handover_events(session_id, timestamp);
            CREATE INDEX IF NOT EXISTS idx_events_type
              ON handover_events(event_type);
            """
        )
        # Idempotent column migrations for existing DBs.
        # NOTE: lessons table may not exist yet on fresh DBs (created below);
        # "no such table" is expected and safe to ignore here — the CREATE TABLE
        # statement already includes all these columns.
        for _alter in (
            "ALTER TABLE lessons ADD COLUMN source_bot TEXT",
            "ALTER TABLE handovers ADD COLUMN source_bot TEXT",
            "ALTER TABLE lessons ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lessons ADD COLUMN tier TEXT NOT NULL DEFAULT 'working'",
            "ALTER TABLE lessons ADD COLUMN last_accessed_at TEXT",
            "ALTER TABLE lessons ADD COLUMN access_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lessons ADD COLUMN archived_path TEXT",
            "ALTER TABLE lessons ADD COLUMN retrospective_id TEXT",
            "ALTER TABLE lessons ADD COLUMN retired_at TEXT",
            "ALTER TABLE lessons ADD COLUMN retired_reason TEXT",
            "ALTER TABLE lessons ADD COLUMN superseded_by TEXT",
            "ALTER TABLE lessons ADD COLUMN epistemic_status TEXT DEFAULT 'episode'",
        ):
            try:
                self.conn.execute(_alter)
            except sqlite3.OperationalError as _e:
                msg = str(_e).lower()
                if "duplicate column name" not in msg and "no such table" not in msg:
                    raise  # re-raise real DB errors (locked, read-only, syntax error)
        self.conn.commit()

        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS control_log_entries (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              session_id TEXT,
              pr_number INTEGER NOT NULL,
              project TEXT NOT NULL DEFAULT '',
              category TEXT NOT NULL,
              summary TEXT NOT NULL,
              evidence TEXT,
              user_requested INTEGER NOT NULL DEFAULT 0,
              severity TEXT,
              files_json TEXT,
              verification_status TEXT,
              test_type TEXT,
              handover_id TEXT
            );
            CREATE TABLE IF NOT EXISTS control_log_sessions (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              pr_number INTEGER NOT NULL,
              project TEXT NOT NULL DEFAULT '',
              autonomy_ratio REAL,
              deviation_ratio REAL,
              irreversible_op_count INTEGER,
              verification_score REAL,
              total_entries INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_ctl_entries_pr
              ON control_log_entries(pr_number);
            CREATE INDEX IF NOT EXISTS idx_ctl_entries_created_at
              ON control_log_entries(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_ctl_entries_category
              ON control_log_entries(category);
            """
        )
        self.conn.commit()

        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lessons (
              id          TEXT PRIMARY KEY,
              ts          TEXT NOT NULL,
              project     TEXT NOT NULL,
              skill       TEXT,
              type        TEXT NOT NULL
                          CHECK(type IN (
                              'pattern','pitfall','preference',
                              'architecture','tool',
                              'operational','investigation')),
              key         TEXT NOT NULL
                          CHECK(key GLOB '*' AND key NOT GLOB '* *'),
              insight     TEXT NOT NULL,
              confidence  INTEGER NOT NULL CHECK(confidence BETWEEN 1 AND 10),
              source      TEXT NOT NULL
                          CHECK(source IN ('observed','user-stated','inferred','cross-model')),
              trusted     INTEGER NOT NULL DEFAULT 0,
              files       TEXT NOT NULL DEFAULT '[]',
              handover_id TEXT,
              retrospective_id TEXT,
              retro_pr    INTEGER,
              device          TEXT,
              agent_type      TEXT NOT NULL DEFAULT 'unknown',
              source_bot      TEXT,
              tags            TEXT NOT NULL DEFAULT '[]',
              tier            TEXT NOT NULL DEFAULT 'working',
              last_accessed_at TEXT,
              access_count    INTEGER NOT NULL DEFAULT 0,
              archived_path   TEXT,
              retired_at      TEXT,
              retired_reason  TEXT,
              superseded_by   TEXT,
              epistemic_status TEXT DEFAULT 'episode'
            );

            CREATE INDEX IF NOT EXISTS idx_lessons_proj_ts
              ON lessons(project, ts DESC);
            CREATE INDEX IF NOT EXISTS idx_lessons_proj_type
              ON lessons(project, type);
            CREATE INDEX IF NOT EXISTS idx_lessons_proj_key
              ON lessons(project, key, type);

            CREATE TABLE IF NOT EXISTS lessons_deleted (
              tombstone_id INTEGER PRIMARY KEY AUTOINCREMENT,
              id           TEXT NOT NULL,
              deleted_at   TEXT NOT NULL,
              project      TEXT,
              key          TEXT,
              type         TEXT,
              snapshot     TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_lessons_deleted_id
              ON lessons_deleted(id);
            """
        )
        self.conn.commit()

    def insert_handover(self, record: HandoverRecord) -> None:
        """寫入一筆 handover；`id` 衝突時 raise sqlite3.IntegrityError（呼叫端處理）。"""
        self.conn.execute(
            """
            INSERT INTO handovers (
              id, timestamp, operator, session_type, topic, conversation_summary,
              completed, decisions, blocked, next_priorities,
              lessons_learned, attempted_approaches, tags,
              device, agent_type, subscription_account,
              branch, working_dir, last_files, test_status, token_usage_estimate, project,
              source_bot
            ) VALUES (
              ?, ?, ?, ?, ?, ?,
              ?, ?, ?, ?,
              ?, ?, ?,
              ?, ?, ?,
              ?, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                record.id,
                record.timestamp,
                record.operator,
                record.session_type.value,
                record.topic,
                record.conversation_summary,
                json.dumps(record.completed, ensure_ascii=False),
                json.dumps(record.decisions, ensure_ascii=False),
                json.dumps(record.blocked, ensure_ascii=False),
                json.dumps(record.next_priorities, ensure_ascii=False),
                json.dumps(record.lessons_learned, ensure_ascii=False),
                json.dumps(record.attempted_approaches, ensure_ascii=False),
                json.dumps(record.tags, ensure_ascii=False),
                record.device,
                record.agent_type,
                record.subscription_account,
                record.branch,
                record.working_dir,
                json.dumps(record.last_files, ensure_ascii=False),
                record.test_status,
                record.token_usage_estimate,
                record.project,
                record.source_bot,
            ),
        )
        self.conn.commit()

    def insert_retrospective(self, record: RetrospectiveRecord) -> None:
        """寫入一筆 retrospective；`id` 衝突時 raise sqlite3.IntegrityError（呼叫端處理）。"""
        self.conn.execute(
            """
            INSERT INTO retrospectives (
              id, timestamp, operator, pr_number, topic, conversation_summary,
              completed, decisions, next_priorities, lessons_learned, tags,
              device, agent_type, subscription_account, branch, working_dir,
              project, source_bot,
              token_input_tokens, token_output_tokens, token_cache_read_tokens,
              token_cache_creation_tokens, token_total_cost_usd, token_cost_by_model,
              session_effort, token_optimization_notes, token_usage_source
            ) VALUES (
              ?, ?, ?, ?, ?, ?,
              ?, ?, ?, ?, ?,
              ?, ?, ?, ?, ?,
              ?, ?,
              ?, ?, ?,
              ?, ?, ?,
              ?, ?, ?
            )
            """,
            (
                record.id,
                record.timestamp,
                record.operator,
                record.pr_number,
                record.topic,
                record.conversation_summary,
                json.dumps(record.completed, ensure_ascii=False),
                json.dumps(record.decisions, ensure_ascii=False),
                json.dumps(record.next_priorities, ensure_ascii=False),
                json.dumps(record.lessons_learned, ensure_ascii=False),
                json.dumps(record.tags, ensure_ascii=False),
                record.device,
                record.agent_type,
                record.subscription_account,
                record.branch,
                record.working_dir,
                record.project,
                record.source_bot,
                record.token_input_tokens,
                record.token_output_tokens,
                record.token_cache_read_tokens,
                record.token_cache_creation_tokens,
                record.token_total_cost_usd,
                json.dumps(record.token_cost_by_model, ensure_ascii=False),
                record.session_effort,
                json.dumps(record.token_optimization_notes, ensure_ascii=False),
                record.token_usage_source.value if record.token_usage_source else None,
            ),
        )
        self.conn.commit()

    def upsert_retrospective(self, record: RetrospectiveRecord) -> None:
        """寫入或更新（migrate 用：同 id 視為相同記錄，跳過）。"""
        try:
            self.insert_retrospective(record)
        except sqlite3.IntegrityError as e:
            if "UNIQUE constraint failed: retrospectives.id" not in str(e):
                raise  # 非重複 id 的 IntegrityError（如 NOT NULL、CHECK），照常拋出

    def read_recent_retrospectives(
        self,
        last: int = 4,
        project: str | None = None,
    ) -> list[dict[str, Any]]:
        """取最近 N 筆 retrospective，回傳 dict list（JSON array 欄位已 decode）。"""
        if last <= 0:
            raise ValueError("last 必須為正整數")
        conditions: list[str] = []
        params: list[object] = []
        if project:
            conditions.append("project = ?")
            params.append(project)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = f"SELECT * FROM retrospectives {where} ORDER BY timestamp DESC LIMIT ?"  # nosec B608
        params.append(last)
        cur = self.conn.execute(sql, params)
        return [_decode_retro_row(row) for row in cur.fetchall()]

    def search_retrospectives(
        self,
        query: str | None = None,
        pr_number: int | None = None,
        project: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """搜尋 retrospective 記錄；`pr_number` 為精確匹配。"""
        if limit <= 0:
            raise ValueError("limit 必須為正整數")

        conditions: list[str] = []
        params: list[object] = []

        if query:
            safe_query = _escape_like(query.lower())
            like = f"%{safe_query}%"
            conditions.append(
                "(LOWER(topic) LIKE ? ESCAPE '\\'"
                " OR LOWER(conversation_summary) LIKE ? ESCAPE '\\'"
                " OR LOWER(tags) LIKE ? ESCAPE '\\'"
                " OR LOWER(lessons_learned) LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like, like, like])

        if pr_number is not None:
            conditions.append("pr_number = ?")
            params.append(pr_number)

        if project:
            conditions.append("project = ?")
            params.append(project)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = (
            f"SELECT * FROM retrospectives {where} "  # nosec B608
            "ORDER BY timestamp DESC LIMIT ?"
        )
        params.append(limit)

        cur = self.conn.execute(sql, params)
        return [_decode_retro_row(row) for row in cur.fetchall()]

    def upsert_handover(self, record: HandoverRecord) -> None:
        """寫入或更新（migrate 用：同 id 視為相同記錄，跳過）。"""
        try:
            self.insert_handover(record)
        except sqlite3.IntegrityError as e:
            if "UNIQUE constraint failed: handovers.id" not in str(e):
                raise  # 非重複 id 的 IntegrityError（如 NOT NULL、CHECK），照常拋出

    def fetch_all_handovers(self) -> list[dict[str, Any]]:
        """取出所有 handover 記錄（JSON array 欄位已 decode）。"""
        cur = self.conn.execute("SELECT * FROM handovers ORDER BY timestamp DESC")
        return [_decode_row(row) for row in cur.fetchall()]

    _UPDATABLE_COLS = {
        "topic",
        "conversation_summary",
        *_JSON_ARRAY_COLS,
    }

    def update_handover_text_fields(
        self, handover_id: str, updates: dict[str, str | list[str]]
    ) -> None:
        """更新 handover 的文字欄位（topic / conversation_summary / JSON array 欄位）。"""
        if not updates:
            return
        bad = set(updates) - self._UPDATABLE_COLS
        if bad:
            raise ValueError(f"不允許更新的欄位：{bad}")
        set_parts: list[str] = []
        params: list[object] = []
        json_cols = set(_JSON_ARRAY_COLS)
        for col, val in updates.items():
            set_parts.append(f"{col} = ?")
            if col in json_cols and isinstance(val, list):
                params.append(json.dumps(val, ensure_ascii=False))
            else:
                params.append(val)
        params.append(handover_id)
        sql = f"UPDATE handovers SET {', '.join(set_parts)} WHERE id = ?"  # nosec B608
        self.conn.execute(sql, params)
        self.conn.commit()

    def read_recent(
        self,
        last: int = 4,
        project: str | None = None,
        exclude_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """取最近 N 筆，回傳 dict list（JSON array 欄位已 decode）。"""
        if last <= 0:
            raise ValueError("last 必須為正整數")
        conditions: list[str] = []
        params: list[object] = []
        if project:
            conditions.append("project = ?")
            params.append(project)
        for tag in exclude_tags or []:
            conditions.append("tags NOT LIKE ? ESCAPE '\\'")
            params.append(f'%"{_escape_like(tag)}"%')
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = f"SELECT * FROM handovers {where} ORDER BY timestamp DESC LIMIT ?"  # nosec B608
        params.append(last)
        cur = self.conn.execute(sql, params)
        return [_decode_row(row) for row in cur.fetchall()]

    def search(
        self,
        query: str | None = None,
        session_type: SessionType | None = None,
        project: str | None = None,
        account: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """多條件搜尋：topic / summary / tags / lessons / approaches LIKE，
        搭配 session_type、project、account 等精確匹配。"""
        if limit <= 0:
            raise ValueError("limit 必須為正整數")

        conditions: list[str] = []
        params: list[object] = []

        if query:
            like = f"%{query.lower()}%"
            conditions.append(
                "("
                "LOWER(topic) LIKE ? OR "
                "LOWER(conversation_summary) LIKE ? OR "
                "LOWER(tags) LIKE ? OR "
                "LOWER(lessons_learned) LIKE ? OR "
                "LOWER(attempted_approaches) LIKE ?"
                ")"
            )
            params.extend([like, like, like, like, like])

        if session_type is not None:
            conditions.append("session_type = ?")
            params.append(session_type.value)

        if project:
            conditions.append("project = ?")
            params.append(project)

        if account:
            conditions.append("subscription_account = ?")
            params.append(account)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = (
            f"SELECT * FROM handovers {where} "  # nosec B608
            "ORDER BY timestamp DESC LIMIT ?"
        )
        params.append(limit)

        cur = self.conn.execute(sql, params)
        return [_decode_row(row) for row in cur.fetchall()]

    def query_lessons(
        self,
        project: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """查詢含 lessons_learned 的 handover 記錄。

        只回傳 lessons_learned 非空的記錄，欄位精簡為教訓相關欄位。
        """
        if limit <= 0:
            raise ValueError("limit 必須為正整數")
        if project:
            cur = self.conn.execute(
                "SELECT id, timestamp, topic, project, lessons_learned, attempted_approaches "
                "FROM handovers "
                "WHERE lessons_learned != '[]' AND project = ? "
                "ORDER BY timestamp DESC LIMIT ?",
                (project, limit),
            )
        else:
            cur = self.conn.execute(
                "SELECT id, timestamp, topic, project, lessons_learned, attempted_approaches "
                "FROM handovers "
                "WHERE lessons_learned != '[]' "
                "ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            )
        rows = cur.fetchall()
        result = []
        for row in rows:
            d = dict(row)
            for col in ("lessons_learned", "attempted_approaches"):
                if col in d and isinstance(d[col], str):
                    try:
                        d[col] = json.loads(d[col])
                    except json.JSONDecodeError:
                        d[col] = []
            result.append(d)
        return result

    def insert_lesson(self, record: LessonRecord) -> None:
        """寫入一筆 typed lesson；`id` 衝突時 raise sqlite3.IntegrityError。"""
        self._insert_lesson_row(record)
        self.conn.commit()

    def _insert_lesson_row(self, record: LessonRecord) -> None:
        """寫入 lesson row 但不 commit；供需要單一 transaction 的 mutation path 複用。"""
        self.conn.execute(
            """
            INSERT INTO lessons (
              id, ts, project, skill, type, key, insight, confidence,
              source, trusted, files, handover_id, retrospective_id, retro_pr,
              device, agent_type,
              source_bot, tags, tier, last_accessed_at, access_count, archived_path,
              epistemic_status, superseded_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.ts,
                record.project,
                record.skill,
                record.type.value,
                record.key,
                record.insight,
                record.confidence,
                record.source.value,
                int(record.trusted),
                json.dumps(record.files, ensure_ascii=False),
                record.handover_id,
                record.retrospective_id,
                record.retro_pr,
                record.device,
                record.agent_type,
                record.source_bot,
                json.dumps(record.tags, ensure_ascii=False),
                record.tier,
                record.last_accessed_at,
                record.access_count,
                record.archived_path,
                record.epistemic_status,
                record.superseded_by,
            ),
        )

    def park_lesson(self, record: LessonRecord) -> dict[str, Any]:
        """原子執行 initial park / recurrence bump / reassessment 後 re-park。

        - 無同 key lesson：新增 `parked, recurrence-1`
        - 已 parked：recurrence +1；達 2 時移除 parked，回報 `reassess`
        - 已因 recurrence 解 park：重評仍為 Tier 3 時重套 parked，不再次 bump
        """
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self.conn.execute(
                "SELECT * FROM lessons "
                "WHERE project = ? AND key = ? AND retired_at IS NULL "
                "ORDER BY ts DESC LIMIT 1",
                (record.project, record.key),
            )
            row = cur.fetchone()
            if row is None:
                # 用前綴比對而非硬寫 `recurrence-1`：`park_lesson` 是 public service，
                # 傳入的 record 可能自帶 `recurrence-5` 之類的髒 tag。只濾字面值會讓它與新加的
                # `recurrence-1` 並存，下一次呼叫的 `max(recurrence_values)` 讀到 5 而非 1，
                # recurrence 計數靜默跳號。（PR #347 mob review）
                tags = [
                    *[
                        tag
                        for tag in record.tags
                        if tag != "parked" and not tag.startswith("recurrence-")
                    ],
                    "parked",
                    "recurrence-1",
                ]
                parked_record = record.model_copy(
                    update={"confidence": min(record.confidence, 4), "tags": tags}
                )
                self._insert_lesson_row(parked_record)
                lesson_id = parked_record.id
                recurrence = 1
                status = "parked"
            else:
                existing = _decode_lesson_row(row)
                lesson_id = str(existing["id"])
                tags = list(existing.get("tags", []))
                recurrence_values: list[int] = []
                for tag in tags:
                    if not tag.startswith("recurrence-"):
                        continue
                    try:
                        recurrence_values.append(int(tag.removeprefix("recurrence-")))
                    except ValueError:
                        continue
                recurrence = max(recurrence_values, default=1 if "parked" in tags else 0)
                tags = [tag for tag in tags if not tag.startswith("recurrence-")]

                if "parked" in tags:
                    recurrence += 1
                    tags = [tag for tag in tags if tag != "parked"]
                    status = "reassess" if recurrence >= 2 else "parked"
                    if status == "parked":
                        tags.append("parked")
                elif recurrence >= 2 and int(existing["confidence"]) <= 4:
                    # recurrence 已解除 park、但**尚未** finalize（confidence 仍是 Tier 3 水位）：
                    # 重評仍為 Tier 3 時重套 parked，不再把同一 occurrence bump。
                    #
                    # `confidence <= 4` 是必要條件，不是多餘的保險。`finalize_reassessed_lesson`
                    # 刻意保留 `recurrence-<n>` tag（拿它當 compare-and-set 前提），所以一筆
                    # 已升級的 active lesson 同樣是「未 parked + recurrence≥2」。若這裡只看
                    # recurrence，下一次同 key 的 `--park` 會命中本分支，把它重新掛上 parked 並
                    # 被下方的 `MIN(confidence, 4)` 從 8 夾成 4——該教訓從此在 show / search /
                    # tier promotion 的預設集合中消失，exit 0、無警告。那正是下面 else 分支
                    # 宣稱擋住的損失，從側門發生。（PR #347 re-review 以 mutation 實證；
                    # 此缺陷在 finalize 落地前 latent，落地後變 live。）
                    tags.append("parked")
                    status = "parked"
                else:
                    raise RuntimeError(
                        f"id={lesson_id} 是未 parked 的既有 lesson，拒絕覆寫為 Tier 3"
                    )

                tags.append(f"recurrence-{recurrence}")
                self.conn.execute(
                    "UPDATE lessons SET tags = ?, confidence = MIN(confidence, 4) WHERE id = ?",
                    (json.dumps(tags, ensure_ascii=False), lesson_id),
                )

            saved = self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
            if saved is None:
                raise RuntimeError(f"park lesson id={lesson_id} 寫入後讀回失敗")
            self.conn.commit()
            return {
                "id": lesson_id,
                "status": status,
                "recurrence": recurrence,
                "lesson": _decode_lesson_row(saved),
            }
        except Exception:
            self.conn.rollback()
            raise

    def finalize_reassessed_lesson(
        self,
        lesson_id: str,
        *,
        confidence: int,
        source: str,
        insight: str | None = None,
    ) -> dict[str, Any]:
        """把一筆「因 recurrence 解除 park、重評通過 Tier 1/2」的 lesson 原地升級為 active。

        **為什麼需要這個操作，而不是跑一般 `add_lesson`**（PR #347 mob review 兩輪指出）：
        `add_lesson` 是無條件 INSERT 新 UUID，沒有 key-based upsert。reassess 已經拿掉舊列的
        `parked`，所以跑一般 add 會留下一筆未 parked、未 retired、`confidence ≤ 4` 的孤兒——
        它被 `_dedup_latest_winner` 藏出 show / search，卻通過 tier promotion 的三個過濾條件，
        最終 age 成 archival 匯出成重複 lesson。

        先前的修法是「先 add 後 retire」，但 runbook 對失敗的指示是「重跑整個 script」，
        而該組合**不具冪等性**：重跑會再 INSERT 一列。本方法改為單一 transaction 內的
        compare-and-set，重跑只是把同一列設成同樣的值，因此可安全重試。

        compare-and-set 的前提（任一不成立就 raise，不做部分更新）：
        - id 存在且未 retire
        - 該列目前**不是** parked（已由 recurrence 解除），且帶 `recurrence-<n>` tag
          ——即確實處於「等待重評結論」的狀態，而非任意一列 active lesson

        `insight` 省略時保留原文（park 的原標題／描述 MUST 逐字保留）。
        """
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
            if row is None:
                raise RuntimeError(f"finalize 失敗：找不到 id={lesson_id} 的 lesson")
            existing = _decode_lesson_row(row)
            if existing.get("retired_at"):
                raise RuntimeError(f"finalize 失敗：id={lesson_id} 已 retire，不可再升級")
            tags = list(existing.get("tags", []))
            if "parked" in tags:
                raise RuntimeError(
                    f"finalize 失敗：id={lesson_id} 仍為 parked，尚未因 recurrence 解除 park"
                )
            # CAS 前提必須**證明**這一列走過「第二次 park 而解除 park」，不能只證明它帶了
            # 某個 recurrence tag。`startswith` 太鬆：`recurrence-1`、格式壞掉的 tag、
            # 甚至外部呼叫 `add_lesson({... "tags": ["recurrence-2"]})` 造出的普通 active
            # lesson 都會通過，於是 finalize 變成「可以任意改寫他人 lesson 的 confidence」
            # 的後門。（PR #347 Round 2：Codex 提出，lead 實證重現——一筆 confidence 9 的
            # active lesson 被 finalize 成 1。）
            recurrences: list[int] = []
            for tag in tags:
                if not tag.startswith("recurrence-"):
                    continue
                try:
                    recurrences.append(int(tag.removeprefix("recurrence-")))
                except ValueError:
                    continue
            if max(recurrences, default=0) < 2:
                raise RuntimeError(
                    f"finalize 失敗：id={lesson_id} 沒有 recurrence ≥ 2 的 tag，"
                    "無法證明它經過第二次 park 而解除 park——拒絕改動任意 active lesson"
                )
            # 待重評的列 confidence 必然 ≤ 4。已 > 4 代表它早就升級過了，此時只有一種情況
            # 可以放行：**冪等重試**——既有值與本次請求完全相同，寫下去是 no-op。
            # 其他情況一律拒絕，否則 finalize 會變成「改寫已升級 lesson 的 confidence」的後門。
            already_finalized = (
                int(existing["confidence"]) == confidence
                and existing.get("source") == source
                and (insight is None or existing.get("insight") == insight)
            )
            if int(existing["confidence"]) > 4 and not already_finalized:
                raise RuntimeError(
                    f"finalize 失敗：id={lesson_id} 的 confidence 已 > 4 且與本次請求不符，"
                    "它不是待重評的 Tier 3 列——拒絕覆寫已升級的 lesson"
                )

            # `trusted` 是 `source` 的**衍生不變量**（`models.py` 的 `_set_trusted`：
            # `trusted = (source == user-stated)`），所有其他寫入路徑都經過 `LessonRecord`
            # 而自動維持它。這裡是唯一在 `LessonRecord` 之外寫 `source` 的地方，因此必須
            # 自己重算——漏掉會讓兩者去同步，雙向都有實際後果：
            #   - user-stated 但 trusted=False → 該教訓在 cross-project recall 中隱形
            #     （`query_lessons_typed` 對 `cross_project=True` 會強制 `trusted = 1`）
            #   - inferred 但 trusted=True → 未驗證的教訓被當成可信送給其他 project
            # 兩者都 exit 0、無警告。（PR #347 Round 2：test-analyzer 雙向實證。）
            trusted = int(source == LessonSource.user_stated.value)
            if insight is None:
                self.conn.execute(
                    "UPDATE lessons SET confidence = ?, source = ?, trusted = ? WHERE id = ?",
                    (confidence, source, trusted, lesson_id),
                )
            else:
                self.conn.execute(
                    "UPDATE lessons SET confidence = ?, source = ?, trusted = ?, insight = ? "
                    "WHERE id = ?",
                    (confidence, source, trusted, insight, lesson_id),
                )

            saved = self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
            if saved is None:
                raise RuntimeError(f"finalize lesson id={lesson_id} 寫入後讀回失敗")
            self.conn.commit()
            return {"id": lesson_id, "status": "active", "lesson": _decode_lesson_row(saved)}
        except Exception:
            self.conn.rollback()
            raise

    def query_lessons_typed(  # pylint: disable=too-many-arguments
        self,
        project: str | None = None,
        lesson_type: str | None = None,
        source: str | None = None,
        min_confidence: int = 1,
        trusted_only: bool = False,
        cross_project: bool = False,
        limit: int = 20,
        include_retired: bool = False,
        include_parked: bool = False,
        epistemic_status: str | None = None,
    ) -> list[dict[str, Any]]:
        """查詢 typed lessons table。

        支援 type / source / confidence / trusted / epistemic_status 過濾。
        cross_project=True 時忽略 project 限制，但只回傳 trusted=True 的記錄。
        include_retired=False（預設）時排除已 retire；include_parked=False 排除 parked。
        """
        if limit <= 0:
            raise ValueError("limit 必須為正整數")

        conditions: list[str] = []
        params: list[object] = []

        if not include_retired:
            conditions.append("retired_at IS NULL")
        if not include_parked:
            conditions.append("tags NOT LIKE '%\"parked\"%'")

        if cross_project:
            conditions.append("trusted = 1")
        elif project:
            conditions.append("project = ?")
            params.append(project)

        if lesson_type:
            conditions.append("type = ?")
            params.append(lesson_type)

        if source:
            conditions.append("source = ?")
            params.append(source)

        if min_confidence > 1:
            conditions.append("confidence >= ?")
            params.append(min_confidence)

        if trusted_only:
            conditions.append("trusted = 1")

        if epistemic_status:
            conditions.append("COALESCE(epistemic_status, 'episode') = ?")
            params.append(epistemic_status)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = f"SELECT * FROM lessons {where} ORDER BY ts DESC LIMIT ?"  # nosec B608
        params.append(limit)

        cur = self.conn.execute(sql, params)
        return [_decode_lesson_row(row) for row in cur.fetchall()]

    def search_lessons_typed(  # pylint: disable=too-many-arguments
        self,
        query: str,
        project: str | None = None,
        lesson_type: str | None = None,
        source: str | None = None,
        min_confidence: int = 1,
        trusted_only: bool = False,
        cross_project: bool = False,
        limit: int = 20,
        include_retired: bool = False,
        include_parked: bool = False,
        epistemic_status: str | None = None,
    ) -> list[dict[str, Any]]:
        """在 typed lessons 的 key、insight、files 欄位做 case-insensitive 搜尋。

        lesson_type、source、min_confidence、trusted_only、cross_project 等 filter
        全部在 SQL WHERE 子句套用，不在 Python 層後處理。
        include_retired=False（預設）時排除已 retire；include_parked=False 排除 parked。
        epistemic_status 過濾 episode/observation/corroborated/contradicted。
        """
        if limit <= 0:
            raise ValueError("limit 必須為正整數")

        conditions: list[str] = []
        params: list[object] = []

        if not include_retired:
            conditions.append("retired_at IS NULL")
        if not include_parked:
            conditions.append("tags NOT LIKE '%\"parked\"%'")

        if query:
            safe_query = _escape_like(query.lower())
            like = f"%{safe_query}%"
            conditions.append(
                "(LOWER(key) LIKE ? ESCAPE '\\'"
                " OR LOWER(insight) LIKE ? ESCAPE '\\'"
                " OR LOWER(files) LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like, like])

        if cross_project:
            conditions.append("trusted = 1")
        elif project:
            conditions.append("project = ?")
            params.append(project)

        if lesson_type:
            conditions.append("type = ?")
            params.append(lesson_type)

        if source:
            conditions.append("source = ?")
            params.append(source)

        if min_confidence > 1:
            conditions.append("confidence >= ?")
            params.append(min_confidence)

        if trusted_only:
            conditions.append("trusted = 1")

        if epistemic_status:
            conditions.append("COALESCE(epistemic_status, 'episode') = ?")
            params.append(epistemic_status)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = f"SELECT * FROM lessons {where} ORDER BY ts DESC LIMIT ?"  # nosec B608
        params.append(limit)

        cur = self.conn.execute(sql, params)
        return [_decode_lesson_row(row) for row in cur.fetchall()]

    def find_latest_lesson_by_key(
        self,
        project: str,
        key: str,
    ) -> dict[str, Any] | None:
        """回傳 project、key 精確相符的最新 typed lesson。"""
        cur = self.conn.execute(
            "SELECT * FROM lessons WHERE project = ? AND key = ? ORDER BY ts DESC LIMIT 1",
            (project, key),
        )
        row = cur.fetchone()
        return _decode_lesson_row(row) if row is not None else None

    def find_latest_lesson_by_typed_key(
        self,
        project: str,
        lesson_type: str,
        key: str,
    ) -> dict[str, Any] | None:
        """回傳 project、type、key 精確相符的最新 typed lesson。"""
        cur = self.conn.execute(
            "SELECT * FROM lessons "
            "WHERE project = ? AND type = ? AND key = ? "
            "ORDER BY ts DESC LIMIT 1",
            (project, lesson_type, key),
        )
        row = cur.fetchone()
        return _decode_lesson_row(row) if row is not None else None

    def increment_access_count(self, ids: list[str], now: datetime) -> None:
        """遞增指定 lesson IDs 的 access_count 與 last_accessed_at（batch update）。"""
        if not ids:
            return
        placeholders = ",".join("?" * len(ids))
        self.conn.execute(  # nosec B608
            f"UPDATE lessons SET access_count = access_count + 1, last_accessed_at = ? "
            f"WHERE id IN ({placeholders})",  # nosec B608
            [now.isoformat(), *ids],
        )
        self.conn.commit()

    def count(self) -> int:
        """回傳總筆數（migrate 驗證用）。"""
        cur = self.conn.execute("SELECT COUNT(*) AS c FROM handovers")
        row = cur.fetchone()
        return int(row["c"]) if row else 0

    def count_lessons(self, include_retired: bool = True) -> int:
        """回傳 lessons table 現有筆數。

        include_retired=True（預設）計入 retired；False 只計 `retired_at IS NULL`，
        與 `show` / `search` 預設可見集合一致（delete 後回報剩餘數用）。
        """
        if include_retired:
            cur = self.conn.execute("SELECT COUNT(*) AS c FROM lessons")
        else:
            cur = self.conn.execute("SELECT COUNT(*) AS c FROM lessons WHERE retired_at IS NULL")
        row = cur.fetchone()
        return int(row["c"]) if row else 0

    def get_lesson(self, lesson_id: str) -> dict[str, Any] | None:
        """依 id 取回單筆 typed lesson（含 retired）；找不到時回傳 None。"""
        cur = self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,))
        row = cur.fetchone()
        return _decode_lesson_row(row) if row else None

    def delete_lesson(self, lesson_id: str, now: datetime) -> dict[str, Any] | None:
        """刪除單筆 lesson，寫入 lessons_deleted tombstone 保留 audit trail。

        回傳被刪除的 row（dict）；找不到 id 時回傳 None，不寫 tombstone、不刪除。

        併發安全（mycelium DB 跨 agent／機器共用，併發是運作模型而非邊界情況）：
        - 用 `DELETE ... RETURNING *` 在**同一 statement** 原子取得「實際被刪除的資料列」
          內容來寫 tombstone。不先 SELECT 快照再 DELETE，故沒有兩者之間被併發 UPDATE
          導致「墓碑內容 != 實際刪除的資料」的視窗（Codex re-review 指出的過期快照問題）。
        - RETURNING 回傳 None（0 rows）代表找不到或已被其他 process 刪除：**不寫 tombstone**、
          回傳 None（service 轉成 fail-loud），避免孤兒 tombstone。
        - DELETE 與 tombstone INSERT 包在同一 `with self.conn` transaction，原子 commit／
          rollback。RETURNING 需 SQLite >= 3.35（本專案實測 3.47）。
        """
        with self.conn:  # 單一 transaction：DELETE(RETURNING) + tombstone 原子 commit
            cur = self.conn.execute("DELETE FROM lessons WHERE id = ? RETURNING *", (lesson_id,))
            row = cur.fetchone()
            cur.close()  # 明確關閉 RETURNING cursor：避免未耗盡 statement 在部分 SQLite 版本
            # 阻擋後續 commit（防禦性，跨版本穩健；本專案 3.47 實測不需要但無害）
            if row is None:
                # 找不到，或併發已被刪除：不寫 tombstone、視為找不到
                return None
            decoded = _decode_lesson_row(row)
            self.conn.execute(
                "INSERT INTO lessons_deleted (id, deleted_at, project, key, type, snapshot) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    decoded["id"],
                    now.isoformat(),
                    decoded.get("project"),
                    decoded.get("key"),
                    decoded.get("type"),
                    json.dumps(decoded, ensure_ascii=False),
                ),
            )
        return decoded

    def retire_lesson(
        self,
        lesson_id: str,
        reason: str,
        superseded_by: str | None,
        now: datetime,
    ) -> dict[str, Any] | None:
        """標記單筆 lesson 為 retired（保留內容，退出流通）。

        寫入 retired_at / retired_reason / superseded_by 三欄，只更新**尚未 retire** 的
        lesson（`WHERE ... AND retired_at IS NULL`）——避免重複 retire 覆寫原始退場記錄
        （audit-data loss）。`rowcount != 1` 時回傳 None，代表「找不到」或「已 retire」；
        呼叫端（service）用 get_lesson 先行區分兩者以給出精確錯誤訊息。
        UPDATE 包在 `with self.conn` transaction 內原子 commit。
        """
        with self.conn:
            updated_rows = self.conn.execute(
                "UPDATE lessons SET retired_at = ?, retired_reason = ?, superseded_by = ? "
                "WHERE id = ? AND retired_at IS NULL",
                (now.isoformat(), reason, superseded_by, lesson_id),
            ).rowcount
        if updated_rows != 1:
            return None
        return self.get_lesson(lesson_id)

    def supersede_lesson(self, old_id: str, new_id: str) -> dict[str, Any] | None:
        """設定舊 lesson 的 superseded_by 為 new_id（append-only 修正）。

        不限 retire 狀態——已退休的 lesson 也可能有事實需要修正。
        已有 superseded_by 的 lesson 拒絕覆寫，回傳 None。
        原 lesson 的 insight 等內容不變。
        """
        with self.conn:
            updated_rows = self.conn.execute(
                "UPDATE lessons SET superseded_by = ? WHERE id = ? AND superseded_by IS NULL",
                (new_id, old_id),
            ).rowcount
        if updated_rows != 1:
            return None
        return self.get_lesson(old_id)

    def insert_event(self, event: HandoverEvent) -> None:
        """寫入一筆 handover_event。"""
        self.conn.execute(
            """
            INSERT INTO handover_events (
              id, timestamp, session_id, event_type, source_layer,
              matcher, handover_id, project, device, extra_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.id,
                event.timestamp,
                event.session_id,
                event.event_type.value,
                event.source_layer.value if event.source_layer else None,
                event.matcher,
                event.handover_id,
                event.project,
                event.device,
                json.dumps(event.extra, ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def read_events(
        self,
        last: int = 50,
        session_id: str | None = None,
        event_type: EventType | None = None,
    ) -> list[dict[str, Any]]:
        """讀取最近 N 筆事件，可依 session_id / event_type 過濾。"""
        if last <= 0:
            raise ValueError("last 必須為正整數")

        conditions: list[str] = []
        params: list[object] = []
        if session_id is not None:
            conditions.append("session_id = ?")
            params.append(session_id)
        if event_type is not None:
            conditions.append("event_type = ?")
            params.append(event_type.value)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = (
            f"SELECT * FROM handover_events {where} "  # nosec B608
            "ORDER BY timestamp DESC LIMIT ?"
        )
        params.append(last)

        cur = self.conn.execute(sql, params)
        return [_decode_event_row(row) for row in cur.fetchall()]

    def aggregate_success_counts(
        self,
        since: str | None = None,
        project: str | None = None,
    ) -> dict[str, int]:
        """依 session_id 聚合成功/失敗旗標。

        定義：
        - `wrote_after_intercept`：同 session 有 intercept + handover_written
        - `silent_fail`：同 session 有 intercept + passthrough 但無 handover_written
        - `hard_fail`：同 session 有 layer3_session_start 但無 handover_written
        - `layer1_win`：同 session 有 handover_written 但無 layer2_intercept
        """
        conditions: list[str] = ["session_id IS NOT NULL"]
        params: list[object] = []
        if since:
            conditions.append("timestamp >= ?")
            params.append(since)
        if project:
            conditions.append("project = ?")
            params.append(project)

        where = f"WHERE {' AND '.join(conditions)}"  # nosec B608
        sql = f"""
            WITH flags AS (
              SELECT
                session_id,
                MAX(CASE WHEN event_type='layer2_intercept' THEN 1 ELSE 0 END) AS intercepted,
                MAX(CASE WHEN event_type='handover_written' THEN 1 ELSE 0 END) AS wrote,
                MAX(CASE WHEN event_type='layer2_passthrough' THEN 1 ELSE 0 END) AS passed,
                MAX(CASE WHEN event_type='layer3_session_start' THEN 1 ELSE 0 END) AS compacted,
                MAX(CASE WHEN event_type='layer2_stale_reset' THEN 1 ELSE 0 END) AS stale
              FROM handover_events
              {where}
              GROUP BY session_id
            )
            SELECT
              COUNT(*) AS sessions_observed,
              COALESCE(SUM(intercepted), 0) AS total_intercepts,
              COALESCE(SUM(intercepted*wrote), 0) AS wrote_after_intercept,
              COALESCE(SUM(intercepted*(1-wrote)*passed), 0) AS silent_fail,
              COALESCE(SUM(compacted*(1-wrote)), 0) AS hard_fail,
              COALESCE(SUM((1-intercepted)*wrote), 0) AS layer1_win,
              COALESCE(SUM(stale), 0) AS stale_reset
            FROM flags
        """  # nosec B608
        cur = self.conn.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return dict.fromkeys(
                (
                    "sessions_observed",
                    "total_intercepts",
                    "wrote_after_intercept",
                    "silent_fail",
                    "hard_fail",
                    "layer1_win",
                    "stale_reset",
                ),
                0,
            )
        return {k: int(row[k]) for k in row.keys()}  # noqa: SIM118  sqlite3.Row 非 dict

    def insert_control_log_entry(self, entry: ControlLogEntry) -> int:
        """寫入一筆 control log entry，回傳自動產生的 id。"""
        cur = self.conn.execute(
            """
            INSERT INTO control_log_entries (
              created_at, session_id, pr_number, project, category, summary,
              evidence, user_requested, severity, files_json,
              verification_status, test_type, handover_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.created_at,
                entry.session_id,
                entry.pr_number,
                entry.project,
                entry.category.value,
                entry.summary,
                entry.evidence,
                entry.user_requested,
                entry.severity,
                json.dumps(entry.files, ensure_ascii=False) if entry.files else None,
                entry.verification_status,
                entry.test_type,
                entry.handover_id,
            ),
        )
        self.conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def query_control_log_entries(
        self,
        pr_number: int | None = None,
        project: str | None = None,
        since_iso: str | None = None,
        limit: int | None = 500,
    ) -> list[dict[str, Any]]:
        """查詢 control log entries，可依 pr_number / project / since 過濾。

        limit=None 時不加 LIMIT 子句，用於 analytics 全量掃描。
        """
        conditions: list[str] = []
        params: list[object] = []
        if pr_number is not None:
            conditions.append("pr_number = ?")
            params.append(pr_number)
        if project is not None:
            conditions.append("project = ?")
            params.append(project)
        if since_iso is not None:
            conditions.append("created_at >= ?")
            params.append(since_iso)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # nosec B608
        sql = f"SELECT * FROM control_log_entries {where} ORDER BY created_at ASC"  # nosec B608
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        cur = self.conn.execute(sql, params)
        return [_decode_control_entry_row(row) for row in cur.fetchall()]

    def insert_control_log_session(self, session: ControlLogSession) -> int:
        """寫入一筆 control log session 統計，回傳自動產生的 id。"""
        cur = self.conn.execute(
            """
            INSERT INTO control_log_sessions (
              created_at, pr_number, project, autonomy_ratio, deviation_ratio,
              irreversible_op_count, verification_score, total_entries
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session.created_at,
                session.pr_number,
                session.project,
                session.autonomy_ratio,
                session.deviation_ratio,
                session.irreversible_op_count,
                session.verification_score,
                session.total_entries,
            ),
        )
        self.conn.commit()
        return cur.lastrowid  # type: ignore[return-value]


def _escape_like(value: str, escape_char: str = "\\") -> str:
    """逸出 SQLite LIKE 萬用字元（%、_）和 escape 字元本身。"""
    return (
        value.replace(escape_char, escape_char * 2)
        .replace("%", escape_char + "%")
        .replace("_", escape_char + "_")
    )


def _decode_row(row: sqlite3.Row) -> dict[str, Any]:
    """把 sqlite3.Row 轉成 dict，並把 JSON array 欄位 decode 回 list。"""
    out = dict(row)
    for col in _JSON_ARRAY_COLS:
        if col in out and isinstance(out[col], str):
            try:
                out[col] = json.loads(out[col])
            except json.JSONDecodeError:
                out[col] = []
    return out


def _decode_retro_row(row: sqlite3.Row) -> dict[str, Any]:
    """把 retrospectives 的 sqlite3.Row 轉成 dict，並把 JSON array 欄位 decode 回 list。"""
    out = dict(row)
    for col in _RETRO_JSON_ARRAY_COLS:
        if col in out and isinstance(out[col], str):
            try:
                out[col] = json.loads(out[col])
            except json.JSONDecodeError:
                out[col] = []
    return out


def open_lessons_readonly(db_path: str | Path) -> sqlite3.Connection:
    """以「不建檔、不建表、SQL 層禁止寫入」的方式開啟 lessons DB，供 canonical 讀回。

    用 mode=rw URI 而非 mode=ro：mode=rw 不會建立不存在的檔案，但允許 SQLite 自行建立
    WAL 的 -shm／-wal；mode=ro 在部分 SQLite 版本（實測 3.51.0）遇到沒有 -shm 的 WAL DB
    會回 unable to open database file。連上後立刻開 query_only，不改 journal_mode、
    不呼叫 init_db、不建父目錄（與 AgentsDB 的連線不同）。

    「不寫入」的精確範圍：query_only 擋下的是 SQL 層的資料寫入，不會新增或修改任何 lesson
    資料。但 WAL 模式下，關閉最後一條連線時 SQLite 可能把 -wal 中已 commit 的 frame
    checkpoint 回主檔，這會改寫主檔的頁面（內容是其他寫入者早已 commit 的資料，不是新資料）。
    因此「主檔 sha256 前後不變」只在 -wal 為空時成立。

    檔案不存在、無法開啟或沒有 lessons table 時拋 RuntimeError。
    """
    path = Path(db_path)
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)
    except sqlite3.Error as e:
        raise RuntimeError(f"無法開啟 lessons DB：{path}（{e}）") from e
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.row_factory = sqlite3.Row
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'lessons'"
        ).fetchone()
    except sqlite3.Error as e:
        conn.close()
        raise RuntimeError(f"無法讀取 lessons DB：{path}（{e}）") from e
    if has_table is None:
        conn.close()
        raise RuntimeError(f"DB 沒有 lessons table：{path}")
    return conn


def query_lesson_rows(
    conn: sqlite3.Connection,
    project: str,
    keys: list[str],
    ids: list[str],
) -> list[dict[str, Any]]:
    """回傳 project 相符且 key 或 id 在指定集合內的所有 lesson 列（不去重、不截斷）。

    單一參數化 SELECT，在同一快照內完成；依 key、ts、id 遞增排序。
    keys 與 ids 皆空時回傳空 list，不查詢。sqlite 錯誤轉成 RuntimeError。
    tags／files 以嚴格模式解碼：不是合法 JSON 陣列就拋 RuntimeError，不像 show／search
    用的 _decode_lesson_row 那樣靜默重設為 []（canonical 讀回不能抹掉損壞的證據）。
    """
    clauses: list[str] = []
    params: list[str] = [project]
    if keys:
        clauses.append(f"key IN ({', '.join('?' for _ in keys)})")
        params.extend(keys)
    if ids:
        clauses.append(f"id IN ({', '.join('?' for _ in ids)})")
        params.extend(ids)
    if not clauses:
        return []
    where = " OR ".join(clauses)
    sql = f"SELECT * FROM lessons WHERE project = ? AND ({where})"  # nosec B608
    sql += " ORDER BY key, ts, id"
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error as e:
        raise RuntimeError(f"查詢 lessons 失敗：{e}") from e
    return [_decode_lesson_row_strict(row) for row in rows]


def _decode_lesson_row_strict(row: sqlite3.Row) -> dict[str, Any]:
    """canonical 讀回用的解碼：files／tags 必須是合法 JSON 陣列，否則拋 RuntimeError。

    其餘正規化（trusted 轉 bool、epistemic_status 預設值）與 _decode_lesson_row 相同。
    """
    out = dict(row)
    for col in ("files", "tags"):
        raw = out.get(col)
        try:
            decoded = json.loads(raw) if isinstance(raw, str) else None
        except json.JSONDecodeError as e:
            raise RuntimeError(
                f"lesson id={out.get('id', '?')} 的 {col} 欄位不是合法 JSON：{e}"
            ) from e
        if not isinstance(decoded, list):
            raise RuntimeError(f"lesson id={out.get('id', '?')} 的 {col} 欄位不是 JSON 陣列")
        out[col] = decoded
    out["trusted"] = bool(out.get("trusted", 0))
    if out.get("epistemic_status") is None:
        out["epistemic_status"] = "episode"
    return out


def _decode_lesson_row(row: sqlite3.Row) -> dict[str, Any]:
    """把 lessons 的 sqlite3.Row 轉成 dict，files / tags 欄位 decode 回 list。"""
    out = dict(row)
    for col in ("files", "tags"):
        raw = out.get(col, "[]")
        if isinstance(raw, str):
            try:
                out[col] = json.loads(raw)
            except json.JSONDecodeError:
                import sys

                print(
                    f"[WARN] lesson id={out.get('id', '?')} {col} 欄位 JSON 損壞，reset 為 []",
                    file=sys.stderr,
                )
                out[col] = []
    out["trusted"] = bool(out.get("trusted", 0))
    if out.get("epistemic_status") is None:
        out["epistemic_status"] = "episode"
    return out


def _decode_event_row(row: sqlite3.Row) -> dict[str, Any]:
    """把 handover_events 的 sqlite3.Row 轉成 dict，extra_json decode 為 extra dict。"""
    out = dict(row)
    raw = out.pop("extra_json", "{}")
    if isinstance(raw, str):
        try:
            out["extra"] = json.loads(raw)
        except json.JSONDecodeError:
            out["extra"] = {}
    else:
        out["extra"] = {}
    return out


def _decode_control_entry_row(row: sqlite3.Row) -> dict[str, Any]:
    """把 control_log_entries 的 sqlite3.Row 轉成 dict，files_json decode 為 list。"""
    out = dict(row)
    raw = out.pop("files_json", None)
    if isinstance(raw, str):
        try:
            out["files"] = json.loads(raw)
        except json.JSONDecodeError:
            out["files"] = []
    else:
        out["files"] = []
    return out

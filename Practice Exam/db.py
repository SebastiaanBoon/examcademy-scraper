import functools
import inspect
import json
import os
import sys
import threading
import time
import random
import re
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from question_fixes import apply_case_fixes


def utc_now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


class _Conn(sqlite3.Connection):
    """Connection that copies the database to persistent storage after every committed write."""

    owner: Any = None

    def __exit__(self, exc_type, exc, tb):
        result = super().__exit__(exc_type, exc, tb)
        if exc_type is None and self.total_changes > 0 and self.owner is not None:
            self.owner.sync_to_persistent()
        return result


class ExamDB:
    """SQLite database.

    On Azure the persistent copy sits on a network share, where every query costs tens to hundreds of
    milliseconds. When EXAM_LOCAL_DB_DIR is set, the database is copied to local disk at startup and all
    reads and writes use that copy. Every write is copied back to the persistent file before it returns
    (write-through), so progress survives a restart.
    """

    def __init__(self, db_path: str = "exam_app.db") -> None:
        self.persistent_path = db_path
        self.db_path = db_path
        self._sync_lock = threading.Lock()
        local_dir = os.environ.get("EXAM_LOCAL_DB_DIR")
        if local_dir:
            os.makedirs(local_dir, exist_ok=True)
            local = os.path.join(local_dir, os.path.basename(db_path))
            t = time.perf_counter()
            if os.path.exists(db_path):
                self._copy_db(db_path, local)
                self.db_path = local
                print(f"[db] startup copy to local disk {(time.perf_counter() - t) * 1000:.0f}ms", flush=True)
            else:
                self.db_path = local
                if os.path.exists(local):
                    os.remove(local)
        self._init_db()
        if self.db_path != self.persistent_path and not os.path.exists(self.persistent_path):
            self.sync_to_persistent()

    @staticmethod
    def _copy_db(src_path: str, dst_path: str) -> None:
        src = sqlite3.connect(src_path)
        dst = sqlite3.connect(dst_path, timeout=30)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

    def sync_to_persistent(self) -> None:
        if self.db_path == self.persistent_path:
            return
        with self._sync_lock:
            t = time.perf_counter()
            self._copy_db(self.db_path, self.persistent_path)
            if os.environ.get("EXAM_TIMING"):
                print(f"[timing] db.sync_to_persistent {(time.perf_counter() - t) * 1000:.1f}ms", flush=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, factory=_Conn)
        conn.owner = self
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _sort_qcodes_numeric(qcodes: List[str]) -> List[str]:
        def _key(qcode: str) -> int:
            m = re.match(r"^Q(\d+)$", (qcode or "").upper())
            if m:
                return int(m.group(1))
            return 10**9

        return sorted(qcodes, key=lambda q: (_key(q), q))

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                PRAGMA foreign_keys = ON;

                CREATE TABLE IF NOT EXISTS questions (
                    qcode TEXT PRIMARY KEY,
                    question_number INTEGER,
                    topic TEXT,
                    qtype TEXT,
                    question_text TEXT NOT NULL,
                    question_markdown TEXT,
                    question_html TEXT,
                    options_json TEXT,
                    dropdowns_json TEXT,
                    available_values_json TEXT,
                    statements_json TEXT,
                    select_count INTEGER,
                    correct_answer_json TEXT,
                    explanation TEXT,
                    source_page INTEGER,
                    source_url TEXT,
                    images_question_json TEXT,
                    images_answer_json TEXT,
                    case_study TEXT,
                    case_missing INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    source_docx TEXT NOT NULL,
                    check_mode TEXT NOT NULL,
                    retry_mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    current_round INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS rounds (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    round_number INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (session_id) REFERENCES sessions(id)
                );

                CREATE TABLE IF NOT EXISTS round_questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_id INTEGER NOT NULL,
                    qcode TEXT NOT NULL,
                    order_index INTEGER NOT NULL,
                    FOREIGN KEY (round_id) REFERENCES rounds(id),
                    FOREIGN KEY (qcode) REFERENCES questions(qcode)
                );

                CREATE TABLE IF NOT EXISTS answers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_id INTEGER NOT NULL,
                    qcode TEXT NOT NULL,
                    answer_json TEXT,
                    is_checked INTEGER NOT NULL DEFAULT 0,
                    is_correct INTEGER,
                    feedback TEXT,
                    checked_at TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(round_id, qcode),
                    FOREIGN KEY (round_id) REFERENCES rounds(id),
                    FOREIGN KEY (qcode) REFERENCES questions(qcode)
                );

                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

            self._ensure_column(conn, "questions", "question_number INTEGER")
            self._ensure_column(conn, "questions", "source_page INTEGER")
            self._ensure_column(conn, "questions", "source_url TEXT")
            self._ensure_column(conn, "questions", "question_markdown TEXT")
            self._ensure_column(conn, "questions", "question_html TEXT")
            self._ensure_column(conn, "questions", "images_question_json TEXT")
            self._ensure_column(conn, "questions", "images_answer_json TEXT")
            self._ensure_column(conn, "questions", "case_study TEXT")
            self._ensure_column(conn, "questions", "case_missing INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "rounds", "round_type TEXT")
            self._ensure_column(conn, "sessions", "shuffle_options INTEGER NOT NULL DEFAULT 0")
            apply_case_fixes(conn)

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column_def: str) -> None:
        column_name = column_def.split()[0]
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")

    def has_questions(self) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM questions").fetchone()
            return bool(row["c"])

    def get_meta(self, key: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def upsert_questions(self, questions: List[Dict[str, Any]]) -> None:
        now = utc_now()
        with self._connect() as conn:
            for q in questions:
                conn.execute(
                    """
                    INSERT INTO questions (
                        qcode, question_number, topic, qtype, question_text, question_markdown, question_html, options_json, dropdowns_json,
                        available_values_json, statements_json, select_count,
                        correct_answer_json, explanation, source_page, source_url,
                        images_question_json, images_answer_json, case_study, case_missing, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(qcode) DO UPDATE SET
                        question_number = excluded.question_number,
                        topic = excluded.topic,
                        qtype = excluded.qtype,
                        question_text = excluded.question_text,
                        question_markdown = excluded.question_markdown,
                        question_html = excluded.question_html,
                        options_json = excluded.options_json,
                        dropdowns_json = excluded.dropdowns_json,
                        available_values_json = excluded.available_values_json,
                        statements_json = excluded.statements_json,
                        select_count = excluded.select_count,
                        correct_answer_json = excluded.correct_answer_json,
                        explanation = excluded.explanation,
                        source_page = excluded.source_page,
                        source_url = excluded.source_url,
                        images_question_json = excluded.images_question_json,
                        images_answer_json = excluded.images_answer_json,
                        case_study = excluded.case_study,
                        case_missing = excluded.case_missing,
                        updated_at = excluded.updated_at
                    """,
                    (
                        q["qcode"],
                        q.get("question_number"),
                        q.get("topic", ""),
                        q.get("qtype", "UNKNOWN"),
                        q.get("question_text", ""),
                        q.get("question_markdown", ""),
                        q.get("question_html", ""),
                        json.dumps(q.get("options", []), ensure_ascii=True),
                        json.dumps(q.get("dropdown_groups", {}), ensure_ascii=True),
                        json.dumps(q.get("available_values", []), ensure_ascii=True),
                        json.dumps(q.get("statements", []), ensure_ascii=True),
                        q.get("select_count"),
                        json.dumps(q.get("correct_answer", {}), ensure_ascii=True),
                        q.get("explanation", ""),
                        q.get("source_page"),
                        q.get("source_url", ""),
                        json.dumps(q.get("images_question", []), ensure_ascii=True),
                        json.dumps(q.get("images_answer", []), ensure_ascii=True),
                        q.get("case_study", ""),
                        int(q.get("case_missing", 0) or 0),
                        now,
                        now,
                    ),
                )

    def replace_question_bank(self, questions: List[Dict[str, Any]]) -> None:
        """Replace all practice data with a fresh question bank.

        This resets prior sessions/rounds/answers so stale question sets do not
        remain after switching source documents.
        """
        now = utc_now()
        with self._connect() as conn:
            conn.execute("DELETE FROM answers")
            conn.execute("DELETE FROM round_questions")
            conn.execute("DELETE FROM rounds")
            conn.execute("DELETE FROM sessions")
            conn.execute("DELETE FROM questions")

            for q in questions:
                conn.execute(
                    """
                    INSERT INTO questions (
                        qcode, question_number, topic, qtype, question_text, question_markdown, question_html, options_json, dropdowns_json,
                        available_values_json, statements_json, select_count,
                        correct_answer_json, explanation, source_page, source_url,
                        images_question_json, images_answer_json, case_study, case_missing, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        q["qcode"],
                        q.get("question_number"),
                        q.get("topic", ""),
                        q.get("qtype", "UNKNOWN"),
                        q.get("question_text", ""),
                        q.get("question_markdown", ""),
                        q.get("question_html", ""),
                        json.dumps(q.get("options", []), ensure_ascii=True),
                        json.dumps(q.get("dropdown_groups", {}), ensure_ascii=True),
                        json.dumps(q.get("available_values", []), ensure_ascii=True),
                        json.dumps(q.get("statements", []), ensure_ascii=True),
                        q.get("select_count"),
                        json.dumps(q.get("correct_answer", {}), ensure_ascii=True),
                        q.get("explanation", ""),
                        q.get("source_page"),
                        q.get("source_url", ""),
                        json.dumps(q.get("images_question", []), ensure_ascii=True),
                        json.dumps(q.get("images_answer", []), ensure_ascii=True),
                        q.get("case_study", ""),
                        int(q.get("case_missing", 0) or 0),
                        now,
                        now,
                    ),
                )

    def initialize_question_bank(self, questions: List[Dict[str, Any]]) -> None:
        """Initialize the question bank only if it is empty."""
        if not self.has_questions():
            self.replace_question_bank(questions)

    def get_questions(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM questions
                ORDER BY COALESCE(question_number, CAST(SUBSTR(qcode, 2) AS INTEGER)), qcode
                """
            ).fetchall()
            return [self._row_to_question(r) for r in rows]

    def get_question(self, qcode: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM questions WHERE qcode = ?", (qcode,)).fetchone()
            return self._row_to_question(row) if row else None

    def _row_to_question(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "qcode": row["qcode"],
            "question_number": row["question_number"],
            "topic": row["topic"],
            "qtype": row["qtype"],
            "question_text": row["question_text"],
            "question_markdown": row["question_markdown"] or "",
            "question_html": row["question_html"] or "",
            "options": json.loads(row["options_json"] or "[]"),
            "dropdown_groups": json.loads(row["dropdowns_json"] or "{}"),
            "available_values": json.loads(row["available_values_json"] or "[]"),
            "statements": json.loads(row["statements_json"] or "[]"),
            "select_count": row["select_count"],
            "correct_answer": json.loads(row["correct_answer_json"] or "{}"),
            "explanation": row["explanation"] or "",
            "source_page": row["source_page"],
            "source_url": row["source_url"] or "",
            "images_question": json.loads(row["images_question_json"] or "[]"),
            "images_answer": json.loads(row["images_answer_json"] or "[]"),
            "case_study": row["case_study"] or "",
            "case_missing": bool(row["case_missing"]),
        }

    def create_session(self, name: str, source_docx: str, shuffle_options: bool = False) -> int:
        now = utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO sessions (
                    name, source_docx, check_mode, retry_mode, status,
                    current_round, created_at, updated_at, shuffle_options
                ) VALUES (?, ?, 'flexible', 'manual', 'in_progress', 1, ?, ?, ?)
                """,
                (name, source_docx, now, now, 1 if shuffle_options else 0),
            )
            return int(cur.lastrowid)

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC, id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_session(self, session_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    def update_session_round(self, session_id: int, current_round: int) -> None:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET current_round = ?, updated_at = ? WHERE id = ?",
                (current_round, now, session_id),
            )

    def complete_session(self, session_id: int) -> None:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE sessions
                SET status = 'completed', completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, session_id),
            )

    def create_round(
        self,
        session_id: int,
        round_number: int,
        qcodes: List[str],
        round_type: Optional[str] = None,
    ) -> int:
        """Create a round. round_type is one of 'all', 'wrong-only', 'retry'."""
        now = utc_now()
        # Random order per round, stored in order_index so reruns keep it stable
        ordered_qcodes = list(dict.fromkeys(qcodes))
        random.shuffle(ordered_qcodes)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO rounds (session_id, round_number, status, created_at, round_type)
                VALUES (?, ?, 'in_progress', ?, ?)
                """,
                (session_id, round_number, now, round_type),
            )
            round_id = int(cur.lastrowid)

            # Bulk insert for better performance
            conn.executemany(
                """
                INSERT INTO round_questions (round_id, qcode, order_index)
                VALUES (?, ?, ?)
                """,
                [(round_id, qcode, idx) for idx, qcode in enumerate(ordered_qcodes, 1)],
            )

            return round_id

    def create_retry_round(
        self, session_id: int, qcodes: List[str], round_type: str
    ) -> Tuple[int, int]:
        """Add a new round at the end of a session (also when the retried round is an older one).

        The new round gets the next round number, becomes the session's current round and reopens a session
        that was completed. An untouched round with the same questions that was just created is reused, so a
        double click does not create two rounds. Returns (round_id, round_number).
        """
        wanted = sorted(set(qcodes))
        with self._connect() as conn:
            last = conn.execute(
                "SELECT id, round_number, status FROM rounds WHERE session_id = ? ORDER BY round_number DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            sess = conn.execute("SELECT current_round FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if last and last["status"] == "in_progress" and self.get_round_qcodes_set(int(last["id"])) == wanted:
            with self._connect() as conn:
                touched = conn.execute("SELECT COUNT(*) AS c FROM answers WHERE round_id = ?", (last["id"],)).fetchone()["c"]
            if not touched:
                return int(last["id"]), int(last["round_number"])
        next_no = max(int(last["round_number"]) + 1 if last else 1, int(sess["current_round"]) if sess else 1)
        round_id = self.create_round(session_id, next_no, qcodes, round_type=round_type)
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET current_round = ?, status = 'in_progress', completed_at = NULL, updated_at = ? WHERE id = ?",
                (next_no, now, session_id),
            )
        return round_id, next_no

    def get_round_qcodes_set(self, round_id: int) -> List[str]:
        return sorted(set(self.get_round_qcodes(round_id)))

    def get_round(self, session_id: int, round_number: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM rounds
                WHERE session_id = ? AND round_number = ?
                LIMIT 1
                """,
                (session_id, round_number),
            ).fetchone()
            return dict(row) if row else None

    def get_round_by_id(self, round_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone()
            return dict(row) if row else None

    def get_current_round(self, session_id: int) -> Optional[Dict[str, Any]]:
        session = self.get_session(session_id)
        if not session:
            return None
        return self.get_round(session_id, int(session["current_round"]))

    def list_rounds(self, session_id: int) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM rounds WHERE session_id = ? ORDER BY round_number ASC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def complete_round(self, round_id: int) -> None:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE rounds SET status = 'completed', completed_at = ? WHERE id = ?",
                (now, round_id),
            )

    def get_round_qcodes(self, round_id: int) -> List[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT qcode FROM round_questions WHERE round_id = ? ORDER BY order_index, id", (round_id,)
            ).fetchall()
            return [r["qcode"] for r in rows]

    def get_round_questions(self, round_id: int) -> List[Dict[str, Any]]:
        # One query on one connection. The database sits on network storage, so a connection per question was slow.
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT q.*
                FROM round_questions rq
                JOIN questions q ON q.qcode = rq.qcode
                WHERE rq.round_id = ?
                ORDER BY rq.order_index, rq.id
                """,
                (round_id,),
            ).fetchall()
            return [self._row_to_question(r) for r in rows]

    @staticmethod
    def _payload_filled(value: Any) -> bool:
        if isinstance(value, dict):
            return any(ExamDB._payload_filled(v) for v in value.values())
        if isinstance(value, list):
            return any(ExamDB._payload_filled(v) for v in value)
        return bool(value)

    def get_round_wrong_qcodes(self, round_id: int) -> List[str]:
        """Checked but wrong qcodes of one round, in round order. A submitted round also counts unanswered ones."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT rq.qcode
                FROM round_questions rq
                JOIN rounds r ON r.id = rq.round_id
                LEFT JOIN answers a ON a.round_id = rq.round_id AND a.qcode = rq.qcode
                WHERE rq.round_id = ?
                  AND COALESCE(a.is_correct, 0) != 1
                  AND (COALESCE(a.is_checked, 0) = 1 OR r.status = 'completed')
                ORDER BY rq.order_index, rq.id
                """,
                (round_id,),
            ).fetchall()
            return [r["qcode"] for r in rows]

    def get_last_wrong_qcodes(self) -> Optional[List[str]]:
        """Wrong qcodes of the most recent completed round, None when there is none."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM rounds WHERE status = 'completed' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return self.get_round_wrong_qcodes(int(row["id"]))

    def get_round_summaries(
        self, completed_only: bool = False, with_wrong_only: bool = False, session_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """One row per round with score, answered count and round type, newest first."""
        where = "WHERE r.session_id = ?" if session_id is not None else ""
        params: Tuple[Any, ...] = (int(session_id),) if session_id is not None else ()
        with self._connect() as conn:
            total_questions = conn.execute("SELECT COUNT(*) AS c FROM questions").fetchone()["c"]
            rows = conn.execute(
                """
                SELECT r.id AS round_id, r.session_id, r.round_number, r.status,
                       r.created_at, r.completed_at, r.round_type,
                       s.name AS session_name,
                       (SELECT COUNT(*) FROM round_questions rq WHERE rq.round_id = r.id) AS total,
                       (SELECT COUNT(*) FROM answers a
                         WHERE a.round_id = r.id AND a.is_correct = 1) AS correct,
                       (SELECT COUNT(*) FROM answers a
                         WHERE a.round_id = r.id AND a.is_checked = 1 AND a.is_correct = 0) AS wrong
                FROM rounds r
                JOIN sessions s ON s.id = r.session_id
                """ + where + """
                ORDER BY r.id DESC
                """,
                params,
            ).fetchall()
            answer_rows = conn.execute(
                "SELECT a.round_id, a.answer_json FROM answers a JOIN rounds r ON r.id = a.round_id " + where,
                params,
            ).fetchall()
        answered_by_round: Dict[int, int] = {}
        for ar in answer_rows:
            try:
                payload = json.loads(ar["answer_json"] or "{}")
            except ValueError:
                payload = {}
            if self._payload_filled(payload):
                answered_by_round[ar["round_id"]] = answered_by_round.get(ar["round_id"], 0) + 1
        out: List[Dict[str, Any]] = []
        for row in rows:
            d = dict(row)
            d["answered"] = answered_by_round.get(d["round_id"], 0)
            if completed_only and d["status"] != "completed":
                continue
            if with_wrong_only and not self.get_round_wrong_qcodes(int(d["round_id"])):
                continue
            if not d.get("round_type"):
                # Older rounds have no stored type: infer it from the question count
                if d["total"] == total_questions:
                    d["round_type"] = "all"
                else:
                    d["round_type"] = "retry"
            d["pct"] = round(100.0 * d["correct"] / d["total"]) if d["total"] else 0
            out.append(d)
        return out

    def get_session_activity(self) -> Dict[int, str]:
        """Most recent activity per session: latest answer, round start or finish, or the session itself."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.id AS sid,
                       MAX(COALESCE(s.updated_at, ''), COALESCE(s.created_at, ''),
                           COALESCE((SELECT MAX(COALESCE(r.completed_at, r.created_at, '')) FROM rounds r WHERE r.session_id = s.id), ''),
                           COALESCE((SELECT MAX(a.updated_at) FROM answers a JOIN rounds r2 ON r2.id = a.round_id
                                     WHERE r2.session_id = s.id), '')) AS last
                FROM sessions s
                """
            ).fetchall()
        return {int(r["sid"]): r["last"] or "" for r in rows}

    def get_session_summaries(self) -> List[Dict[str, Any]]:
        """One row per session with its rounds and the score of its latest round."""
        rounds = self.get_round_summaries()
        out: List[Dict[str, Any]] = []
        for s in self.list_sessions():
            srounds = [r for r in rounds if r["session_id"] == s["id"]]
            # An open round only has a partial score, so latest and best look at finished rounds.
            done = [r for r in srounds if r["status"] == "completed"]
            latest = max(done, key=lambda r: r["round_number"]) if done else None
            best = max((r["pct"] for r in done), default=0)
            out.append(
                {
                    **s,
                    "rounds": sorted(srounds, key=lambda r: r["round_number"]),
                    "latest": latest,
                    "best_pct": best,
                }
            )
        return out

    def upsert_answer(
        self,
        round_id: int,
        qcode: str,
        answer_payload: Dict[str, Any],
        is_checked: bool = False,
        is_correct: Optional[bool] = None,
        feedback: Optional[str] = None,
    ) -> None:
        with self._connect() as conn:
            self._write_answer(conn, round_id, qcode, answer_payload, is_checked, is_correct, feedback)

    def upsert_answers(self, round_id: int, rows: List[Dict[str, Any]]) -> None:
        """Store many answers in one transaction, so the database is copied to persistent storage only once."""
        with self._connect() as conn:
            for row in rows:
                self._write_answer(conn, round_id, **row)

    @staticmethod
    def _write_answer(
        conn: sqlite3.Connection,
        round_id: int,
        qcode: str,
        answer_payload: Dict[str, Any],
        is_checked: bool = False,
        is_correct: Optional[bool] = None,
        feedback: Optional[str] = None,
    ) -> None:
        now = utc_now()
        checked_at = now if is_checked else None
        conn.execute(
            """
            INSERT INTO answers (
                round_id, qcode, answer_json, is_checked,
                is_correct, feedback, checked_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(round_id, qcode) DO UPDATE SET
                answer_json = excluded.answer_json,
                is_checked = excluded.is_checked,
                is_correct = excluded.is_correct,
                feedback = excluded.feedback,
                checked_at = excluded.checked_at,
                updated_at = excluded.updated_at
            """,
            (
                round_id,
                qcode,
                json.dumps(answer_payload, ensure_ascii=True),
                1 if is_checked else 0,
                None if is_correct is None else (1 if is_correct else 0),
                feedback,
                checked_at,
                now,
            ),
        )

    def get_answer(self, round_id: int, qcode: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM answers WHERE round_id = ? AND qcode = ?",
                (round_id, qcode),
            ).fetchone()
            if not row:
                return None
            return {
                "answer": json.loads(row["answer_json"] or "{}"),
                "is_checked": bool(row["is_checked"]),
                "is_correct": None
                if row["is_correct"] is None
                else bool(row["is_correct"]),
                "feedback": row["feedback"] or "",
            }

    def get_round_answers(self, round_id: int) -> Dict[str, Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM answers WHERE round_id = ?",
                (round_id,),
            ).fetchall()
            out: Dict[str, Dict[str, Any]] = {}
            for row in rows:
                out[row["qcode"]] = {
                    "answer": json.loads(row["answer_json"] or "{}"),
                    "is_checked": bool(row["is_checked"]),
                    "is_correct": None
                    if row["is_correct"] is None
                    else bool(row["is_correct"]),
                    "feedback": row["feedback"] or "",
                }
            return out

    def get_round_stats(self, round_id: int, qcodes: List[str]) -> Dict[str, int]:
        answers = self.get_round_answers(round_id)
        open_count = 0
        filled = 0
        checked = 0
        correct = 0
        wrong = 0
        for qcode in qcodes:
            a = answers.get(qcode)
            if not a:
                open_count += 1
                continue
            payload = a.get("answer") or {}
            has_value = self._payload_filled(payload)
            if has_value:
                filled += 1
            else:
                open_count += 1
            if a.get("is_checked"):
                checked += 1
                if a.get("is_correct"):
                    correct += 1
                elif a.get("is_correct") is False:
                    wrong += 1
        return {
            "open": open_count,
            "filled": filled,
            "checked": checked,
            "correct": correct,
            "wrong": wrong,
        }

    def get_question_codes(self) -> List[str]:
        """Fetch only question codes for performance optimization."""
        with self._connect() as conn:
            rows = conn.execute("SELECT qcode FROM questions ORDER BY qcode").fetchall()
            return [row["qcode"] for row in rows]

    def prepare_question_codes(self) -> None:
        """Prepare and cache question codes during the setup stage."""
        self._cached_qcodes = self.get_question_codes()

    def get_cached_question_codes(self) -> List[str]:
        """Retrieve cached question codes, ensuring they are prepared first."""
        if not hasattr(self, "_cached_qcodes"):
            self.prepare_question_codes()
        return self._cached_qcodes


if os.environ.get("EXAM_TIMING"):
    def _wrap(name, fn):
        @functools.wraps(fn)
        def inner(*a, **k):
            t = time.perf_counter()
            try:
                return fn(*a, **k)
            finally:
                print(f"[timing] db.{name} {(time.perf_counter() - t) * 1000:.1f}ms", file=sys.stdout, flush=True)
        return inner

    # Only plain instance methods; static methods must stay static.
    for _n in [n for n, v in list(vars(ExamDB).items()) if inspect.isfunction(v) and not n.startswith("__")]:
        setattr(ExamDB, _n, _wrap(_n, getattr(ExamDB, _n)))

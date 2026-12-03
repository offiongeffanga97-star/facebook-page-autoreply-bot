"""SQLite memory: per-user conversation history, dedupe, escalation holds, per-thread persona state."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, psid TEXT NOT NULL, role TEXT NOT NULL,
  text TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_messages_psid ON messages(psid, id);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS seen(mid TEXT PRIMARY KEY, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS escalations(psid TEXT PRIMARY KEY, until_ts REAL NOT NULL, reason TEXT);
CREATE TABLE IF NOT EXISTS thread_state(
  psid TEXT PRIMARY KEY, mood TEXT, mood_held INTEGER DEFAULT 0, turns INTEGER DEFAULT 0,
  minor_flag INTEGER DEFAULT 0, disclosed_ts REAL, last_user_ts REAL, last_emotion TEXT, format_done TEXT DEFAULT '', off_format_streak INTEGER DEFAULT 0);
"""


def channel_of(psid: str) -> str:
    """Thread ids are namespaced per channel: 'wa:<number>' = WhatsApp, 'test:<x>' = dashboard test chat."""
    if psid.startswith("wa:"):
        return "whatsapp"
    if psid.startswith("test:"):
        return "test"
    return "messenger"


class Memory:
    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            try:   # channel tag (messenger | whatsapp | test); old rows default to messenger
                self._db.execute("ALTER TABLE messages ADD COLUMN channel TEXT DEFAULT 'messenger'")
            except sqlite3.OperationalError:
                pass
            for col in ("format_done TEXT DEFAULT ''", "off_format_streak INTEGER DEFAULT 0"):  # upgrade old DBs
                try:
                    self._db.execute(f"ALTER TABLE thread_state ADD COLUMN {col}")
                except sqlite3.OperationalError:
                    pass

    def _run(self, sql: str, args: tuple = ()):
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    # --- dedupe -------------------------------------------------------------
    def seen_before(self, mid: str) -> bool:
        """Returns True if this message id was already processed; records it otherwise."""
        if not mid:
            return False
        cur = self._run("INSERT OR IGNORE INTO seen(mid, ts) VALUES(?, ?)", (mid, time.time()))
        if cur.rowcount == 0:
            return True
        self._run("DELETE FROM seen WHERE ts < ?", (time.time() - 7 * 86400,))
        return False

    # --- conversation -------------------------------------------------------
    def add_message(self, psid: str, role: str, text: str, ts: float | None = None, channel: str | None = None) -> None:
        self._run("INSERT INTO messages(psid, role, text, ts, channel) VALUES(?,?,?,?,?)",
                  (psid, role, text, ts or time.time(), channel or channel_of(psid)))

    def history(self, psid: str, limit: int = 12) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT role, text FROM messages WHERE psid=? ORDER BY id DESC LIMIT ?",
                (psid, limit)).fetchall()
        return [{"role": r["role"], "content": r["text"]} for r in reversed(rows)]

    def reset_thread(self, psid: str) -> None:
        """Forget a thread completely (used by the dashboard test chat Reset button)."""
        for table in ("messages", "thread_state", "escalations"):
            self._run(f"DELETE FROM {table} WHERE psid=?", (psid,))
        self._run("DELETE FROM kv WHERE k=?", (f"away:{psid}",))

    # --- escalation ---------------------------------------------------------
    def escalate(self, psid: str, hours: float, reason: str, now: float | None = None) -> None:
        until = (now or time.time()) + hours * 3600
        self._run("INSERT OR REPLACE INTO escalations(psid, until_ts, reason) VALUES(?,?,?)",
                  (psid, until, reason))

    def escalated_until(self, psid: str, now: float | None = None) -> float:
        with self._lock:
            row = self._db.execute("SELECT until_ts FROM escalations WHERE psid=?", (psid,)).fetchone()
        if row and row["until_ts"] > (now or time.time()):
            return row["until_ts"]
        return 0.0

    def clear_escalation(self, psid: str) -> None:
        self._run("DELETE FROM escalations WHERE psid=?", (psid,))

    # --- per-thread persona / safety state ----------------------------------
    def get_state(self, psid: str) -> dict:
        with self._lock:
            row = self._db.execute("SELECT * FROM thread_state WHERE psid=?", (psid,)).fetchone()
        if row:
            return dict(row)
        return {"psid": psid, "mood": None, "mood_held": 0, "turns": 0, "minor_flag": 0,
                "disclosed_ts": None, "last_user_ts": None, "last_emotion": None, "format_done": "", "off_format_streak": 0}

    def set_state(self, psid: str, **fields) -> dict:
        state = self.get_state(psid)
        state.update(fields)
        self._run(
            "INSERT OR REPLACE INTO thread_state(psid, mood, mood_held, turns, minor_flag, disclosed_ts,"
            " last_user_ts, last_emotion, format_done, off_format_streak) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (psid, state["mood"], state["mood_held"], state["turns"], state["minor_flag"],
             state["disclosed_ts"], state["last_user_ts"], state["last_emotion"], state["format_done"] or "", state["off_format_streak"] or 0))
        return state

    # --- adaptive reply-format progress ---------------------------------------
    def format_done(self, psid: str) -> list[str]:
        raw = self.get_state(psid).get("format_done") or ""
        return [x for x in raw.split(",") if x]

    def mark_format_done(self, psid: str, step_id: str) -> None:
        done = self.format_done(psid)
        if step_id not in done:
            done.append(step_id)
        self.set_state(psid, format_done=",".join(done))

    def bot_reply_count(self, psid: str) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM messages WHERE psid=? AND role='assistant'",
                                    (psid,)).fetchone()[0]

    # --- admin settings (key/value) and thread list -----------------------------
    def kv_get(self, k: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row["v"] if row else default

    def kv_set(self, k: str, v: str) -> None:
        self._run("INSERT OR REPLACE INTO kv(k, v) VALUES(?,?)", (k, v))

    def list_threads(self, limit: int = 50, now: float | None = None) -> list[dict]:
        now = now or time.time()
        with self._lock:
            rows = self._db.execute(
                "SELECT m.psid, m.text, m.role, m.ts, m.channel, e.until_ts, e.reason FROM messages m "
                "JOIN (SELECT psid, MAX(id) mid FROM messages GROUP BY psid) l ON m.id = l.mid "
                "LEFT JOIN escalations e ON e.psid = m.psid ORDER BY m.id DESC LIMIT ?", (limit,)).fetchall()
        return [{"psid": r["psid"], "last_text": r["text"][:160], "last_role": r["role"], "last_ts": r["ts"],
                 "channel": r["channel"] or channel_of(r["psid"]),
                 "paused": bool(r["until_ts"] and r["until_ts"] > now),
                 "paused_until": r["until_ts"] if r["until_ts"] and r["until_ts"] > now else None,
                 "reason": r["reason"] if r["until_ts"] and r["until_ts"] > now else None} for r in rows]

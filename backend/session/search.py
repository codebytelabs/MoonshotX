import sqlite3
import os
import json
from pathlib import Path

class SessionSearch:
    def __init__(self, db_path: str | None = None):
        if db_path is None:
            db_path = os.environ.get("SESSIONS_DB_PATH", "data/sessions.db")
        if not Path(db_path).is_absolute():
            db_path = str(Path(__file__).parent.parent.parent / db_path)
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''
                CREATE VIRTUAL TABLE IF NOT EXISTS lessons USING fts5(
                    id UNINDEXED,
                    ticker,
                    regime,
                    setup_type,
                    close_reason,
                    lesson_type,
                    body,
                    ts UNINDEXED
                )
            ''')
            conn.commit()

    def search(self, query: str, limit: int = 5):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.execute(
                "SELECT * FROM lessons WHERE lessons MATCH ? ORDER BY rank LIMIT ?", 
                (query, limit)
            )
            return [dict(r) for r in cur.fetchall()]

    def insert(self, id: str, ticker: str, regime: str, setup_type: str, close_reason: str, lesson_type: str, body: str, ts: float):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''
                INSERT INTO lessons(id, ticker, regime, setup_type, close_reason, lesson_type, body, ts)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            ''', (id, ticker, regime, setup_type, close_reason, lesson_type, body, ts))
            conn.commit()

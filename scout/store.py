"""SQLite memory: every decision the agent made and later price checks, so it can grade its own calls."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY,
  token TEXT NOT NULL, pool TEXT, symbol TEXT, dex TEXT,
  verdict TEXT NOT NULL, score INTEGER, price_usd REAL, liquidity_usd REAL,
  evidence TEXT NOT NULL, brief TEXT, decided_at TEXT NOT NULL,
  UNIQUE(token, pool)
);
CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY,
  token TEXT NOT NULL, price_usd REAL, checked_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Store:
    def __init__(self, path: str = "scout.db"):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def seen(self, token: str, pool: str) -> bool:
        return self.db.execute("SELECT 1 FROM decisions WHERE token=? AND pool=?", (token, pool)).fetchone() is not None

    def record(self, pool: dict, decision: dict, evidence: dict, brief: str = "") -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO decisions(token,pool,symbol,dex,verdict,score,price_usd,liquidity_usd,evidence,brief,decided_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pool["token"], pool["pool"], pool.get("symbol"), pool.get("dex"), decision["verdict"], decision["score"],
             pool.get("price_usd"), pool.get("liquidity_usd"), json.dumps(evidence), brief, now_iso()),
        )
        self.db.commit()

    def add_check(self, token: str, price: float) -> None:
        self.db.execute("INSERT INTO checks(token,price_usd,checked_at) VALUES(?,?,?)", (token, price, now_iso()))
        self.db.commit()

    def tracked_tokens(self, limit: int = 30) -> list[str]:
        rows = self.db.execute(
            "SELECT DISTINCT token FROM decisions WHERE verdict IN ('WATCH','AVOID') ORDER BY decided_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [r["token"] for r in rows]

    def decisions(self, limit: int = 100) -> list[dict]:
        rows = self.db.execute(
            """SELECT d.*, (SELECT price_usd FROM checks c WHERE c.token=d.token ORDER BY c.id DESC LIMIT 1) AS last_price,
                      (SELECT checked_at FROM checks c WHERE c.token=d.token ORDER BY c.id DESC LIMIT 1) AS last_checked
               FROM decisions d ORDER BY d.decided_at DESC, d.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["evidence"] = json.loads(d["evidence"])
            d["change_pct"] = (
                (d["last_price"] / d["price_usd"] - 1) * 100 if d.get("last_price") and d.get("price_usd") else None
            )
            out.append(d)
        return out

    def scorecard(self) -> dict:
        """How did WATCH calls do versus AVOID calls since the decision? Only rows with a later price count."""
        card = {}
        for verdict in ("WATCH", "AVOID"):
            moves = [d["change_pct"] for d in self.decisions(1000) if d["verdict"] == verdict and d["change_pct"] is not None]
            card[verdict] = {
                "calls": len(moves),
                "median_change_pct": sorted(moves)[len(moves) // 2] if moves else None,
                "share_down_50pct": sum(m <= -50 for m in moves) / len(moves) if moves else None,
            }
        return card

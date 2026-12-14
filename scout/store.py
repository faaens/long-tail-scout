"""SQLite memory: every decision, its later price at fixed horizons, and follow-up events.

Grading rules, chosen so the scorecard cannot flatter the agent:
- Every verdict is graded, SKIP included: SKIP is the control group WATCH must beat.
- Entry and later prices come from the same pool (pools/multi), at fixed horizons after the call.
- A pool that disappears twice in a row or whose liquidity falls under $500 counts as -100% at every open horizon.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import datetime, timedelta, timezone

HORIZONS = {"15m": 15, "1h": 60, "6h": 360}
DEAD_LIQUIDITY_USD = 500
SKIP_RECHECK_MIN = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY,
  token TEXT NOT NULL, pool TEXT, symbol TEXT, dex TEXT,
  verdict TEXT NOT NULL, score INTEGER, price_usd REAL, liquidity_usd REAL,
  evidence TEXT NOT NULL, brief TEXT, decided_at TEXT NOT NULL,
  misses INTEGER NOT NULL DEFAULT 0, dead INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS decisions_token ON decisions(token);
CREATE TABLE IF NOT EXISTS grades (
  decision_id INTEGER NOT NULL, horizon TEXT NOT NULL, change_pct REAL NOT NULL,
  price_usd REAL, liquidity_usd REAL, elapsed_min REAL, dead INTEGER NOT NULL DEFAULT 0, graded_at TEXT NOT NULL,
  PRIMARY KEY (decision_id, horizon)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, decision_id INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL,
  UNIQUE(decision_id, kind)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


class Store:
    def __init__(self, path: str = "scout.db"):
        self.db = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # --- decisions -------------------------------------------------------
    def seen(self, token: str, now: datetime | None = None) -> bool:
        """Judged already, unless the only verdicts are SKIPs older than an hour: quiet launches get a second look."""
        now = now or utcnow()
        for r in self.db.execute("SELECT verdict, decided_at FROM decisions WHERE token=?", (token,)):
            if r["verdict"] != "SKIP" or now - parse_ts(r["decided_at"]) < timedelta(minutes=SKIP_RECHECK_MIN):
                return True
        return False

    def record(self, pool: dict, decision: dict, evidence: dict, brief: str = "", now: datetime | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO decisions(token,pool,symbol,dex,verdict,score,price_usd,liquidity_usd,evidence,brief,decided_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pool["token"], pool["pool"], pool.get("symbol"), pool.get("dex"), decision["verdict"], decision["score"],
             pool.get("price_usd"), pool.get("liquidity_usd"), json.dumps(evidence, default=str), brief,
             (now or utcnow()).isoformat()),
        )
        self.db.commit()
        return cur.lastrowid

    # --- grading ---------------------------------------------------------
    def due(self, now: datetime | None = None, limit: int = 90) -> list[dict]:
        """Open decisions with at least one horizon that has come due and is not graded yet."""
        now = now or utcnow()
        rows = self.db.execute(
            "SELECT d.id, d.pool, d.verdict, d.price_usd, d.liquidity_usd, d.decided_at, d.misses,"
            " (SELECT group_concat(horizon) FROM grades g WHERE g.decision_id=d.id) AS done"
            " FROM decisions d WHERE d.dead=0 AND d.price_usd > 0 ORDER BY d.id"
        ).fetchall()
        out = []
        for r in rows:
            done = set((r["done"] or "").split(","))
            age = (now - parse_ts(r["decided_at"])).total_seconds() / 60
            open_h = [h for h, m in HORIZONS.items() if h not in done and age >= m]
            if open_h:
                out.append({**dict(r), "open": open_h, "age_min": age})
            if len(out) >= limit:
                break
        return out

    def apply_snapshot(self, item: dict, snap: dict | None, now: datetime | None = None) -> str | None:
        """Grade one decision from a pool snapshot (None = pool missing). Returns 'dead' when the token died."""
        now = now or utcnow()
        if snap is None or not snap.get("price_usd"):
            misses = item["misses"] + 1
            self.db.execute("UPDATE decisions SET misses=? WHERE id=?", (misses, item["id"]))
            if misses < 2:
                self.db.commit()
                return None
            snap = {"price_usd": 0.0, "liquidity_usd": 0.0}
        dead = (snap.get("liquidity_usd") or 0) < DEAD_LIQUIDITY_USD
        change = -100.0 if dead else (snap["price_usd"] / item["price_usd"] - 1) * 100
        for h in (item["open"] if not dead else HORIZONS):
            self.db.execute(
                "INSERT OR IGNORE INTO grades(decision_id,horizon,change_pct,price_usd,liquidity_usd,elapsed_min,dead,graded_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (item["id"], h, change, snap.get("price_usd"), snap.get("liquidity_usd"), round(item["age_min"], 1), int(dead), now.isoformat()),
            )
        self.db.execute("UPDATE decisions SET misses=0, dead=? WHERE id=?", (int(dead), item["id"]))
        self.db.commit()
        return "dead" if dead else None

    def add_event(self, decision_id: int, kind: str, detail: str, now: datetime | None = None) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO events(decision_id,kind,detail,at) VALUES(?,?,?,?)",
                              (decision_id, kind, detail, (now or utcnow()).isoformat()))
        self.db.commit()
        return cur.rowcount == 1

    def set_meta(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, json.dumps(value, default=str)))
        self.db.commit()

    def meta(self, key: str, default=None):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    # --- reading ---------------------------------------------------------
    def decisions(self, limit: int = 100) -> list[dict]:
        rows = self.db.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        grades: dict[int, dict] = {}
        events: dict[int, list] = {}
        if rows:
            ids = [r["id"] for r in rows]
            q = ",".join("?" * len(ids))
            for g in self.db.execute(f"SELECT * FROM grades WHERE decision_id IN ({q})", ids):
                grades.setdefault(g["decision_id"], {})[g["horizon"]] = g["change_pct"]
            for e in self.db.execute(f"SELECT * FROM events WHERE decision_id IN ({q}) ORDER BY id", ids):
                events.setdefault(e["decision_id"], []).append({"kind": e["kind"], "detail": e["detail"], "at": e["at"]})
        out = []
        for r in rows:
            d = dict(r)
            d["evidence"] = json.loads(d["evidence"])
            d["grades"] = grades.get(d["id"], {})
            d["events"] = events.get(d["id"], [])
            out.append(d)
        return out

    def events(self, limit: int = 20) -> list[dict]:
        rows = self.db.execute(
            "SELECT e.*, d.symbol, d.pool FROM events e JOIN decisions d ON d.id=e.decision_id ORDER BY e.id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def scorecard(self) -> dict:
        """Per verdict and horizon: number graded, median move, share that lost half or more (deaths included)."""
        card: dict = {}
        for verdict in ("WATCH", "AVOID", "SKIP"):
            card[verdict] = {}
            for h in HORIZONS:
                moves = [r["change_pct"] for r in self.db.execute(
                    "SELECT g.change_pct FROM grades g JOIN decisions d ON d.id=g.decision_id WHERE d.verdict=? AND g.horizon=?",
                    (verdict, h))]
                card[verdict][h] = {
                    "n": len(moves),
                    "median_pct": round(statistics.median(moves), 1) if moves else None,
                    "lost_half_pct": round(100 * sum(m <= -50 for m in moves) / len(moves)) if moves else None,
                }
        return card

    def counts(self) -> dict:
        rows = self.db.execute("SELECT verdict, count(*) AS n FROM decisions GROUP BY verdict").fetchall()
        return {r["verdict"]: r["n"] for r in rows}

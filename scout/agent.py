"""The scout loop: observe young Solana pools, investigate, decide, act, then grade and re-check earlier calls."""
from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from . import llm
from .coingecko import CoinGecko, parse_pool_snapshots, parse_pools, parse_token_info, trade_forensics
from .policy import AVOID, SKIP, WATCH, age_minutes, decide
from .solana import SolanaRPC
from .store import Store, utcnow

MIN_BUYERS_TO_INVESTIGATE = 5
MIN_VOLUME_TO_INVESTIGATE = 1_000
MAX_POOL_AGE_H = 72            # the long tail: launches, not established tokens
RECHECK_WINDOW_MIN = 24 * 60   # WATCH calls are re-checked for a day
DOWNGRADE_PRICE_RATIO = 0.5
DOWNGRADE_LIQUIDITY_RATIO = 0.3
MAX_GRADING_CALLS = 3          # 30 pools per call


@dataclass
class Scout:
    cg: CoinGecko
    rpc: SolanaRPC
    store: Store
    log: Callable[[str], None] = print
    max_investigations: int = 8
    alerts_path: str = "alerts.jsonl"
    check_holders: bool = False   # getTokenLargestAccounts needs a private RPC; the public one rate-limits it
    stats: dict = field(default_factory=dict)

    def observe(self) -> list[dict]:
        pools = parse_pools(self.cg.new_pools()) + parse_pools(self.cg.trending_pools())
        unique, seen = [], set()
        for p in pools:
            age = age_minutes(p.get("created_at"))
            if not p["token"] or p["token"] in seen or (age is not None and age > MAX_POOL_AGE_H * 60):
                continue
            seen.add(p["token"])
            if not self.store.seen(p["token"]):
                unique.append(p)
        return unique

    def investigate(self, pool: dict) -> dict:
        info = parse_token_info(self.cg.token_info(pool["token"]))  # raises: the token is retried next cycle
        try:
            trades = trade_forensics(self.cg.pool_trades(pool["pool"]))
        except Exception as e:
            trades = {"error": str(e)[:120]}
        mint = self.rpc.mint_facts(pool["token"])
        # Prefer the chain; fall back to CoinGecko's authority fields when RPC failed.
        if "error" in mint:
            mint = {"mint_authority": info.get("mint_authority"), "freeze_authority": info.get("freeze_authority"),
                    "risky_extensions": [], "rpc_error": mint["error"],
                    "authorities_from_coingecko": "mint_authority" in info and "freeze_authority" in info}
        holders = self.rpc.holder_concentration(pool["token"], pool["pool"], mint.get("supply")) if self.check_holders and mint.get("supply") else {}
        return {"token_info": info, "trades": trades, "mint": mint, "holders": holders}

    def alert(self, kind: str, pool: dict, text: str) -> None:
        link = f"https://www.geckoterminal.com/solana/pools/{pool['pool']}"
        record = {"at": utcnow().isoformat(), "kind": kind, "symbol": pool.get("symbol"), "token": pool.get("token"),
                  "pool": pool["pool"], "text": text, "geckoterminal": link, "attribution": "Data by Coingecko API"}
        with open(self.alerts_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        self.log(f"ALERT {kind:12} {pool.get('symbol') or '?':<12} {text}")
        send_telegram(f"{kind} {pool.get('symbol')}\n{text}\n{link}\nData by Coingecko API")

    def judge(self, pool: dict) -> str | None:
        try:
            facts = self.investigate(pool)
        except Exception as e:
            self.log(f"skip {pool.get('symbol')}: CoinGecko token info unavailable ({str(e)[:80]}), retry next cycle")
            return None
        decision = decide(pool, facts["token_info"], facts["mint"], facts["trades"], facts["holders"])
        evidence = {"pool": pool, **facts, "age_min": age_minutes(pool.get("created_at")), **decision,
                    "sources": {"pool": self.cg.url(f"/networks/solana/pools/{pool['pool']}"),
                                "token_info": self.cg.url(f"/networks/solana/tokens/{pool['token']}/info"),
                                "trades": self.cg.url(f"/networks/solana/pools/{pool['pool']}/trades"),
                                "mint": f"getAccountInfo {pool['token']}"}}
        brief = llm.template_brief(pool["symbol"], decision)
        if llm.configured():
            answer = llm.ask(evidence, decision["verdict"])
            if answer and llm.valid(answer, decision["verdict"]):
                decision["verdict"] = llm.merge(decision["verdict"], answer.get("verdict"))
                brief = str(answer.get("brief"))[:400]
                evidence["llm"] = answer
            elif answer:
                evidence["llm_rejected"] = answer
        evidence["verdict"] = decision["verdict"]
        self.store.record(pool, decision, evidence, brief)
        if decision["verdict"] in (WATCH, AVOID):
            self.alert(decision["verdict"], pool, brief)
        return decision["verdict"]

    def grade(self) -> dict:
        """Price every due call from its own pool, mark dead pools, and withdraw WATCH calls that broke."""
        due = self.store.due()
        out = {"graded": 0, "dead": 0, "downgrades": 0}
        for i in range(0, min(len(due), 30 * MAX_GRADING_CALLS), 30):
            batch = due[i : i + 30]
            try:
                snaps = parse_pool_snapshots(self.cg.pools_multi([d["pool"] for d in batch]))
            except Exception as e:
                self.log(f"grading paused: {str(e)[:120]}")
                break
            for item in batch:
                snap = snaps.get(item["pool"])
                if self.store.apply_snapshot(item, snap) == "dead":
                    out["dead"] += 1
                out["graded"] += 1
                out["downgrades"] += self.recheck(item, snap)
        return out

    def recheck(self, item: dict, snap: dict | None) -> int:
        if item["verdict"] != WATCH or item["age_min"] > RECHECK_WINDOW_MIN or snap is None:
            return 0
        price, liq = snap.get("price_usd") or 0, snap.get("liquidity_usd") or 0
        reason = None
        if item["liquidity_usd"] and liq <= DOWNGRADE_LIQUIDITY_RATIO * item["liquidity_usd"]:
            reason = ("LIQUIDITY_PULLED", f"liquidity ${item['liquidity_usd']:,.0f} -> ${liq:,.0f} since the WATCH call")
        elif price and price <= DOWNGRADE_PRICE_RATIO * item["price_usd"]:
            reason = ("DOWNGRADE", f"price {100 * (price / item['price_usd'] - 1):+.0f}% since the WATCH call")
        if reason and self.store.add_event(item["id"], *reason):
            row = self.store.db.execute("SELECT token, pool, symbol FROM decisions WHERE id=?", (item["id"],)).fetchone()
            self.alert(reason[0], dict(row), f"WATCH withdrawn: {reason[1]}")
            return 1
        return 0

    def cycle(self) -> dict:
        start = utcnow()
        stats = {"observed": 0, "investigated": 0, WATCH: 0, AVOID: 0, SKIP: 0}
        candidates = self.observe()
        stats["observed"] = len(candidates)
        # Most active first, so the call budget goes where something is happening.
        candidates.sort(key=lambda p: (p.get("buyers_h1") or 0, p.get("volume_h1") or 0), reverse=True)
        for pool in candidates:
            active = (pool.get("buyers_h1") or 0) >= MIN_BUYERS_TO_INVESTIGATE or (pool.get("volume_h1") or 0) >= MIN_VOLUME_TO_INVESTIGATE
            if not active or stats["investigated"] >= self.max_investigations:
                continue  # left unrecorded so a later cycle can pick it up when it wakes
            stats["investigated"] += 1
            verdict = self.judge(pool)
            if verdict:
                stats[verdict] += 1
        stats.update(self.grade())
        stats["coingecko_calls"] = self.cg.calls
        self.stats = stats
        self.store.set_meta("last_cycle", {"at": start.isoformat(), "stats": stats})
        return stats


def send_telegram(text: str) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    body = json.dumps({"chat_id": chat, "text": text, "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body, headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).close()
    except Exception:
        pass

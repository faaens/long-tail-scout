"""The scout loop: observe new and trending Solana pools, investigate, decide, act, then grade earlier calls."""
from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from . import llm
from .coingecko import CoinGecko, parse_pools, parse_prices, parse_token_info
from .policy import AVOID, SKIP, WATCH, age_minutes, decide
from .solana import SolanaRPC
from .store import Store

MIN_BUYERS_TO_INVESTIGATE = 5
MIN_VOLUME_TO_INVESTIGATE = 1_000


@dataclass
class Scout:
    cg: CoinGecko
    rpc: SolanaRPC
    store: Store
    log: Callable[[str], None] = print
    max_investigations: int = 8
    alerts_path: str = "alerts.jsonl"
    stats: dict = field(default_factory=dict)

    def observe(self) -> list[dict]:
        pools = parse_pools(self.cg.new_pools()) + parse_pools(self.cg.trending_pools())
        unique, seen = [], set()
        for p in pools:
            if p["token"] and p["token"] not in seen and not self.store.seen(p["token"]):
                seen.add(p["token"])
                unique.append(p)
        return unique

    def investigate(self, pool: dict) -> tuple[dict, dict]:
        try:
            info = parse_token_info(self.cg.token_info(pool["token"]))
        except Exception as e:
            info = {"error": str(e)[:120]}
        mint = self.rpc.mint_facts(pool["token"])
        # CoinGecko also reports authorities; prefer the chain, fall back to CoinGecko when RPC failed.
        if "error" in mint:
            mint = {"mint_authority": info.get("mint_authority"), "freeze_authority": info.get("freeze_authority"),
                    "risky_extensions": [], "rpc_error": mint["error"],
                    "authorities_from_coingecko": "mint_authority" in info and "freeze_authority" in info}
        return info, mint

    def act(self, pool: dict, decision: dict, brief: str) -> None:
        if decision["verdict"] not in (WATCH, AVOID):
            return
        alert = {"verdict": decision["verdict"], "symbol": pool["symbol"], "token": pool["token"], "pool": pool["pool"],
                 "price_usd": pool["price_usd"], "brief": brief,
                 "geckoterminal": f"https://www.geckoterminal.com/solana/pools/{pool['pool']}"}
        with open(self.alerts_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(alert) + "\n")
        self.log(f"ALERT {decision['verdict']:5} {pool['symbol']:<12} {brief}")
        send_telegram(f"{decision['verdict']} {pool['symbol']}\n{brief}\n{alert['geckoterminal']}\nData by Coingecko API")

    def grade(self) -> int:
        tokens = self.store.tracked_tokens()
        if not tokens:
            return 0
        try:
            prices = parse_prices(self.cg.tokens_multi(tokens))
        except Exception as e:  # grading must not lose the cycle's decisions
            self.log(f"grading skipped: {str(e)[:120]}")
            return 0
        for token, price in prices.items():
            self.store.add_check(token, price)
        return len(prices)

    def cycle(self) -> dict:
        stats = {"observed": 0, "investigated": 0, WATCH: 0, AVOID: 0, SKIP: 0, "graded": 0}
        candidates = self.observe()
        stats["observed"] = len(candidates)
        # Most active first, so the call budget goes where something is happening.
        candidates.sort(key=lambda p: (p.get("buyers_h1") or 0, p.get("volume_h1") or 0), reverse=True)
        for pool in candidates:
            active = (pool.get("buyers_h1") or 0) >= MIN_BUYERS_TO_INVESTIGATE or (pool.get("volume_h1") or 0) >= MIN_VOLUME_TO_INVESTIGATE
            if not active or stats["investigated"] >= self.max_investigations:
                continue  # left unrecorded so a later cycle can pick it up when it wakes
            info, mint = self.investigate(pool)
            stats["investigated"] += 1
            decision = decide(pool, info, mint)
            evidence = {"pool": pool, "token_info": info, "mint": mint, "age_min": age_minutes(pool.get("created_at")), **decision}
            brief = llm.template_brief(pool["symbol"], decision)
            if llm.configured():
                answer = llm.ask(evidence, decision["verdict"])
                if answer:
                    decision["verdict"] = llm.merge(decision["verdict"], answer.get("verdict"))
                    brief = str(answer.get("brief") or brief)[:400]
                    evidence["llm"] = answer
            self.store.record(pool, decision, evidence, brief)
            stats[decision["verdict"]] += 1
            self.act(pool, decision, brief)
        stats["graded"] = self.grade()
        self.stats = stats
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

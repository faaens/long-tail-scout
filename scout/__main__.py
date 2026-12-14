"""CLI: python -m scout run [--once] [--interval 120] | serve | report"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

from .agent import Scout
from .coingecko import CoinGecko
from .solana import SolanaRPC
from .store import Store


def load_env(path: str = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


def make_scout(db: str) -> Scout:
    key = os.environ.get("COINGECKO_API_KEY", "")
    mode = os.environ.get("COINGECKO_PLAN") or ("pro" if key else "public")
    cg = CoinGecko(mode=mode, api_key=key, min_interval=2.1 if mode in ("public", "demo") else 0.2)
    rpc = SolanaRPC(url=os.environ.get("SOLANA_RPC_URL") or "https://api.mainnet-beta.solana.com")
    return Scout(cg=cg, rpc=rpc, store=Store(db), max_investigations=int(os.environ.get("SCOUT_MAX_INVESTIGATIONS", "8")))


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)
    load_env()
    ap = argparse.ArgumentParser(prog="scout")
    ap.add_argument("--db", default=os.environ.get("SCOUT_DB", "scout.db"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the agent loop")
    run.add_argument("--once", action="store_true")
    run.add_argument("--interval", type=int, default=120)
    run.add_argument("--serve", action="store_true", help="also start the dashboard")
    sub.add_parser("serve", help="dashboard only")
    sub.add_parser("report", help="print the scorecard and latest decisions")
    a = ap.parse_args()

    if a.cmd == "serve":
        from .web import serve
        serve(a.db)
    elif a.cmd == "report":
        store = Store(a.db)
        print(json.dumps(store.scorecard(), indent=2))
        for d in store.decisions(15):
            print(f"{d['decided_at']}  {d['verdict']:5}  {d['symbol'] or '?':<12} {d['brief']}")
        print("Data by Coingecko API")
    else:
        if a.serve:
            from .web import serve
            threading.Thread(target=serve, args=(a.db,), daemon=True).start()
        scout = make_scout(a.db)
        print(f"Long Tail Scout: CoinGecko mode={scout.cg.mode}, LLM={'on' if os.environ.get('LLM_BASE_URL') else 'off'}. Data by Coingecko API.")
        while True:
            try:
                print("cycle", scout.cycle())
            except Exception as e:  # keep the loop alive through API hiccups
                print("cycle failed:", str(e)[:200])
            if a.once:
                break
            time.sleep(a.interval)


if __name__ == "__main__":
    main()

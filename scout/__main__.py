"""CLI: python -m scout run [--once] [--interval 120] [--serve] | serve | report | demo"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
from pathlib import Path

from .agent import Scout
from .coingecko import CoinGecko
from .solana import SolanaRPC
from .store import HORIZONS, Store

DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
DEMO_DB = Path(__file__).resolve().parent.parent / "docs" / "demo.db"


def load_env(path: str = ".env") -> str | None:
    p = Path(path)
    if not p.exists():
        return None
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
    return str(p.resolve())


def make_coingecko() -> CoinGecko:
    key = os.environ.get("COINGECKO_API_KEY", "").strip()
    plan = os.environ.get("COINGECKO_PLAN", "").strip().lower()
    if not key:
        return CoinGecko(mode="public", min_interval=2.1)
    for mode in [plan] if plan else ["pro", "demo"]:
        cg = CoinGecko(mode=mode, api_key=key, min_interval=2.1 if mode == "demo" else 0.2)
        try:
            cg.new_pools()
            return cg
        except urllib.error.HTTPError as e:
            if e.code not in (400, 401, 403) or plan:
                raise SystemExit(f"CoinGecko {mode} API rejected the key: HTTP {e.code}. Check COINGECKO_API_KEY and COINGECKO_PLAN.")
    raise SystemExit("CoinGecko rejected COINGECKO_API_KEY as both a Pro and a Demo key. Remove it to use the keyless API.")


def make_scout(db: str) -> Scout:
    rpc_url = os.environ.get("SOLANA_RPC_URL") or DEFAULT_RPC
    holders = os.environ.get("SCOUT_HOLDERS", "auto").lower()
    return Scout(cg=make_coingecko(), rpc=SolanaRPC(url=rpc_url), store=Store(db),
                 max_investigations=int(os.environ.get("SCOUT_MAX_INVESTIGATIONS", "8")),
                 check_holders=holders == "on" or (holders == "auto" and rpc_url != DEFAULT_RPC))


def print_report(store: Store) -> None:
    card = store.scorecard()
    print("verdict " + "".join(f"{h:>22}" for h in HORIZONS))
    def cell(c: dict) -> str:
        return "%+.0f%% med, n=%d" % (c["median_pct"], c["n"]) if c["n"] else "-"

    for v, row in card.items():
        print(f"{v:<8}" + "".join(f"{cell(c):>22}" for c in row.values()))
    for d in store.decisions(15):
        print(f"{d['decided_at'][5:16]}  {d['verdict']:5}  {d['symbol'] or '?':<12} {d['brief']}")
    print("Data by Coingecko API")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True, errors="replace")
    env_file = load_env()
    ap = argparse.ArgumentParser(prog="scout")
    ap.add_argument("--db", default=os.environ.get("SCOUT_DB", "scout.db"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("SCOUT_PORT", "8787")))
    common = argparse.ArgumentParser(add_help=False)  # so --db and --port also work after the command
    common.add_argument("--db", default=argparse.SUPPRESS)
    common.add_argument("--port", type=int, default=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the agent loop", parents=[common])
    run.add_argument("--once", action="store_true")
    run.add_argument("--interval", type=int, default=120)
    run.add_argument("--serve", action="store_true", help="also start the dashboard")
    sub.add_parser("serve", help="dashboard only", parents=[common])
    sub.add_parser("report", help="print the scorecard and latest decisions", parents=[common])
    sub.add_parser("demo", help="open the dashboard on a recorded run, offline", parents=[common])
    a = ap.parse_args()

    if a.cmd == "serve":
        from .web import serve
        serve(a.db, port=a.port)
    elif a.cmd == "demo":
        from .web import serve
        if not DEMO_DB.exists():
            raise SystemExit("docs/demo.db is missing.")
        tmp = Path(tempfile.mkdtemp()) / "demo.db"
        shutil.copy(DEMO_DB, tmp)
        print("Recorded run from docs/demo.db (a copy; nothing is fetched).")
        serve(str(tmp), port=a.port, demo=True)
    elif a.cmd == "report":
        print_report(Store(a.db))
    else:
        scout = make_scout(a.db)
        if a.serve:
            from .web import serve
            threading.Thread(target=serve, args=(a.db,), kwargs={"port": a.port, "interval": a.interval}, daemon=True).start()
        print(f"Long Tail Scout: CoinGecko {scout.cg.mode} API, Solana RPC {scout.rpc.url}, "
              f"holder check {'on' if scout.check_holders else 'off'}, LLM {'on' if os.environ.get('LLM_BASE_URL') else 'off'}"
              f"{', settings from ' + env_file if env_file else ''}. Data by Coingecko API.")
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

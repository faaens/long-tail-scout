"""Local dashboard: the agent's decisions, evidence and self-graded track record. Read-only over the SQLite store."""
from __future__ import annotations

import html
import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .store import HORIZONS, Store, utcnow

CSS = """
:root{color-scheme:light dark;--ok:#1a7f37;--bad:#cf222e;--warn:#9a6700;--mut:#6e7781;--line:#8883}
*{box-sizing:border-box}body{font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;margin:0 auto;max-width:1180px;padding:24px}
h1{margin:0;font-size:22px}h2{font-size:15px;margin:28px 0 8px}.sub,.status{color:var(--mut);margin:4px 0}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid var(--line);padding:7px 6px;text-align:left;vertical-align:top}
th{font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.03em}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.v{font-weight:700}
.WATCH{color:var(--ok)}.AVOID{color:var(--bad)}.SKIP{color:var(--mut)}.up{color:var(--ok)}.down{color:var(--bad)}
.flag{color:var(--bad)}.sig{color:inherit}.q{color:var(--ok)}.why div{margin:1px 0}.chip{display:inline-block;border:1px solid var(--line);border-radius:10px;padding:0 7px;margin:2px 4px 0 0;font-size:12px}
details summary{cursor:pointer;color:var(--mut);font-size:12px}pre{white-space:pre-wrap;font-size:11px;max-height:320px;overflow:auto}
.event{border-left:3px solid var(--bad);padding:4px 10px;margin:6px 0}.demo{background:#9a670022;border:1px solid var(--warn);padding:6px 10px;border-radius:6px}
footer{margin-top:28px;color:var(--mut);font-size:12px}a{color:inherit}
"""


def _e(v) -> str:
    return html.escape("" if v is None else str(v))


def _pct(v) -> str:
    if v is None:
        return '<span class="SKIP">–</span>'
    return f'<span class="{"up" if v >= 0 else "down"}">{v:+.0f}%</span>'


def _ago(iso: str | None) -> str:
    if not iso:
        return "never"
    s = int((utcnow() - datetime.fromisoformat(iso)).total_seconds())
    return f"{s}s ago" if s < 120 else f"{s // 60} min ago" if s < 7200 else f"{s // 3600} h ago"


def render(store: Store, interval: int | None = None, demo: bool = False) -> str:
    card, counts, last = store.scorecard(), store.counts(), store.meta("last_cycle")
    decisions, events = store.decisions(80), store.events(8)
    parts = [f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
             f"{'' if demo else '<meta http-equiv=refresh content=30>'}<title>Long Tail Scout</title><style>{CSS}</style></head><body>",
             "<h1>Long Tail Scout</h1><p class=sub>An autonomous agent for Solana launches: it reads CoinGecko pool, token and trade data plus the token's mint account, "
             "decides WATCH, AVOID or SKIP, withdraws WATCH calls that break, and grades every call against a SKIP control group.</p>"]
    if demo:
        parts.append(f"<p class=demo>Recorded run, served offline. Last cycle in this recording: {_e((last or {}).get('at', '?'))}.</p>")
    elif last:
        nxt = f" · next cycle about every {interval}s" if interval else ""
        s = last.get("stats", {})
        parts.append(f"<p class=status>Last cycle {_ago(last['at'])}{nxt} · observed {s.get('observed', 0)}, investigated {s.get('investigated', 0)}, "
                     f"graded {s.get('graded', 0)} · CoinGecko calls this session {s.get('coingecko_calls', 0)}</p>")
    else:
        parts.append("<p class=status>Waiting for the first cycle (about a minute on the keyless API). The page refreshes every 30 s.</p>")

    parts.append("<h2>Track record: price move since the call, from the same pool</h2><table><thead><tr><th>Verdict</th><th class=num>Calls</th>")
    parts += [f"<th class=num>{h} median</th><th class=num>{h} lost ≥50%</th>" for h in HORIZONS]
    parts.append("</tr></thead><tbody>")
    for v, row in card.items():
        label = "SKIP (control)" if v == "SKIP" else v
        cells = "".join(f"<td class=num>{_pct(c['median_pct'])}{'<br><small>n=' + str(c['n']) + '</small>' if c['n'] else ''}</td>"
                        f"<td class=num>{'–' if c['lost_half_pct'] is None else str(c['lost_half_pct']) + '%'}</td>" for c in row.values())
        parts.append(f"<tr><td class='v {v}'>{label}</td><td class=num>{counts.get(v, 0)}</td>{cells}</tr>")
    parts.append("</tbody></table><p class=sub><small>Dead pools (gone twice or liquidity under $500) count as −100%. "
                 "WATCH is useful only if it beats SKIP at the same horizon.</small></p>")

    if events:
        parts.append("<h2>WATCH calls withdrawn</h2>")
        parts += [f"<div class=event><b>{_e(ev['kind'])}</b> {_e(ev['symbol'])} · {_e(ev['detail'])} · {_e(ev['at'][5:16].replace('T', ' '))} UTC</div>" for ev in events]

    parts.append("<h2>Latest decisions</h2><table><thead><tr><th>Called (UTC)</th><th>Token</th><th>Verdict</th><th>Why</th><th class=num>Liquidity</th>")
    parts += [f"<th class=num>{h}</th>" for h in HORIZONS]
    parts.append("</tr></thead><tbody>")
    for d in decisions:
        ev = d["evidence"]
        tr = ev.get("trades") or {}
        why = "".join(f"<div class=flag>✕ {_e(f)}</div>" for f in ev.get("flags", []))
        why += "".join(f"<div class=sig>• {_e(m)}</div>" for m in ev.get("momentum", []))
        why += "".join(f"<div class=q>✓ {_e(q)}</div>" for q in ev.get("quality", []))
        chips = []
        if tr.get("top3_buy_share") is not None:
            chips.append(f"top-3 buyers {tr['top3_buy_share']:.0f}% of buys")
        if tr.get("roundtrip_share") is not None:
            chips.append(f"two-sided wallets {tr['roundtrip_share']:.0f}% of volume")
        if ev.get("age_min") is not None:
            chips.append(f"pool age {ev['age_min']:.0f} min")
        why += "".join(f"<span class=chip>{_e(c)}</span>" for c in chips)
        for e in d["events"]:
            why += f"<div class=flag><b>{_e(e['kind'])}</b>: {_e(e['detail'])}</div>"
        sources = "".join(f"<div>{_e(k)}: {_e(v)}</div>" for k, v in (ev.get("sources") or {}).items())
        why += (f"<details><summary>evidence</summary><p class=sub>{_e(d['brief'])}</p>{sources}"
                f"<pre>{_e(json.dumps({k: ev.get(k) for k in ('pool', 'token_info', 'trades', 'mint', 'holders', 'llm')}, indent=1, default=str))}</pre></details>")
        link = f"https://www.geckoterminal.com/solana/pools/{d['pool']}"
        liq = f"${d['liquidity_usd']:,.0f}" if isinstance(d["liquidity_usd"], (int, float)) else "–"
        grades = "".join(f"<td class=num>{_pct(d['grades'].get(h))}</td>" for h in HORIZONS)
        parts.append(f"<tr><td>{_e(d['decided_at'][5:16].replace('T', ' '))}</td>"
                     f"<td><a href='{_e(link)}' target=_blank rel=noopener>{_e(d['symbol'] or '?')}</a><br><small>{_e(d['dex'])}</small></td>"
                     f"<td class='v {_e(d['verdict'])}'>{_e(d['verdict'])}</td><td class=why>{why}</td><td class=num>{liq}</td>{grades}</tr>")
    if not decisions:
        parts.append(f"<tr><td colspan={5 + len(HORIZONS)}>No decisions yet.</td></tr>")
    parts.append("</tbody></table><footer>Data by <a href='https://www.coingecko.com/en/api'>Coingecko API</a> "
                 "(onchain pools, tokens and trades) and Solana mainnet RPC. Research tool, not financial advice.</footer></body></html>")
    return "".join(parts)


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8787, interval: int | None = None, demo: bool = False) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            store = Store(db_path)
            try:
                self._respond(store)
            finally:
                store.db.close()

        def _respond(self, store):
            if self.path.startswith("/api/decisions"):
                body = json.dumps({"attribution": "Data by Coingecko API", "scorecard": store.scorecard(),
                                   "last_cycle": store.meta("last_cycle"), "events": store.events(50),
                                   "decisions": store.decisions(100)}, default=str).encode()
                ctype = "application/json"
            elif self.path in ("/", "/index.html"):
                body, ctype = render(store, interval, demo).encode(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    print(f"Dashboard on http://{host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()

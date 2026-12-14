"""Local dashboard: the agent's decisions, evidence and self-graded track record. Read-only over the SQLite store."""
from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .store import Store

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="30"><title>Long Tail Scout</title><style>
:root{color-scheme:light dark;--ok:#1a7f37;--bad:#cf222e;--mid:#9a6700;--mut:#6e7781}
body{font:14px/1.45 system-ui,sans-serif;margin:0 auto;max-width:1100px;padding:24px}
h1{margin:0 0 4px;font-size:22px}.sub{color:var(--mut);margin:0 0 20px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:20px}
.card{border:1px solid #8884;border-radius:8px;padding:12px}.card b{display:block;font-size:20px}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #8883;padding:8px 6px;text-align:left;vertical-align:top}
th{font-size:12px;color:var(--mut);text-transform:uppercase}.v{font-weight:700}.WATCH{color:var(--ok)}.AVOID{color:var(--bad)}.SKIP{color:var(--mut)}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.brief{max-width:460px}.up{color:var(--ok)}.down{color:var(--bad)}
footer{margin-top:24px;color:var(--mut);font-size:12px}a{color:inherit}
</style></head><body>
<h1>Long Tail Scout</h1><p class="sub">An AI agent that watches new Solana pools, checks each token onchain, decides, alerts, and grades its own calls.</p>
<div class="cards">{cards}</div>
<table><thead><tr><th>Decided (UTC)</th><th>Token</th><th>Verdict</th><th>Why</th><th class="num">Liquidity</th><th class="num">Since call</th></tr></thead><tbody>{rows}</tbody></table>
<footer>Data by <a href="https://www.coingecko.com/en/api">Coingecko API</a> and Solana mainnet RPC. Research tool, not financial advice. Page refreshes every 30 s.</footer>
</body></html>"""


def _money(v):
    return f"${v:,.0f}" if isinstance(v, (int, float)) else "â€“"


def render(store: Store) -> str:
    card = store.scorecard()
    decisions = store.decisions(100)
    counts = {v: sum(d["verdict"] == v for d in decisions) for v in ("WATCH", "AVOID", "SKIP")}

    def med(v):
        m = card[v]["median_change_pct"]
        return "â€“" if m is None else f"{m:+.0f}%"

    cards = "".join(f'<div class="card">{html.escape(t)}<b>{html.escape(str(v))}</b></div>' for t, v in [
        ("Tokens investigated", len(decisions)),
        ("WATCH / AVOID / SKIP", f"{counts['WATCH']} / {counts['AVOID']} / {counts['SKIP']}"),
        (f"WATCH median since call ({card['WATCH']['calls']})", med("WATCH")),
        (f"AVOID median since call ({card['AVOID']['calls']})", med("AVOID")),
    ])
    rows = []
    for d in decisions:
        chg = d["change_pct"]
        chg_html = "â€“" if chg is None else f'<span class="{"up" if chg >= 0 else "down"}">{chg:+.0f}%</span>'
        link = f"https://www.geckoterminal.com/solana/pools/{d['pool']}"
        rows.append(
            f"<tr><td>{html.escape(d['decided_at'][5:16].replace('T', ' '))}</td>"
            f'<td><a href="{html.escape(link)}" target="_blank" rel="noopener">{html.escape(d["symbol"] or "?")}</a><br><small>{html.escape(d["dex"] or "")}</small></td>'
            f'<td class="v {html.escape(d["verdict"])}">{html.escape(d["verdict"])}</td><td class="brief">{html.escape(d["brief"] or "")}</td>'
            f'<td class="num">{_money(d["liquidity_usd"])}</td><td class="num">{chg_html}</td></tr>'
        )
    return PAGE.replace("{cards}", cards).replace("{rows}", "".join(rows) or '<tr><td colspan="6">No decisions yet. Run a cycle.</td></tr>')


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8787) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            store = Store(db_path)
            try:
                self._respond(store)
            finally:
                store.db.close()

        def _respond(self, store):
            if self.path.startswith("/api/decisions"):
                body, ctype = json.dumps({"scorecard": store.scorecard(), "decisions": store.decisions(100),
                                          "attribution": "Data by Coingecko API"}, default=str).encode(), "application/json"
            elif self.path in ("/", "/index.html"):
                body, ctype = render(store).encode(), "text/html; charset=utf-8"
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

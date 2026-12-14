"""CoinGecko onchain (GeckoTerminal) client for Solana.

Three modes share one JSON:API response shape:
- pro:    https://pro-api.coingecko.com/api/v3/onchain  header x-cg-pro-api-key  (Analyst plan and up)
- demo:   https://api.coingecko.com/api/v3/onchain      header x-cg-demo-api-key (free Demo key)
- public: https://api.geckoterminal.com/api/v2          no key, ~30 calls/min (CoinGecko's GeckoTerminal API)
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable

BASES = {
    "pro": ("https://pro-api.coingecko.com/api/v3/onchain", "x-cg-pro-api-key"),
    "demo": ("https://api.coingecko.com/api/v3/onchain", "x-cg-demo-api-key"),
    "public": ("https://api.geckoterminal.com/api/v2", None),
}
NETWORK = "solana"

Fetch = Callable[[str, dict[str, str]], Any]


def http_get_json(url: str, headers: dict[str, str], retries: int = 3) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "long-tail-scout/0.2", **headers})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < retries:
                time.sleep(2 * (attempt + 1) + 1)
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries:
                time.sleep(1 + attempt)
                continue
            raise
    raise RuntimeError("unreachable")


@dataclass
class CoinGecko:
    mode: str = "public"
    api_key: str = ""
    fetch: Fetch = http_get_json
    min_interval: float = 0.0  # seconds between calls; set for the keyless and Demo modes
    calls: int = 0

    def __post_init__(self) -> None:
        if self.mode not in BASES:
            raise ValueError(f"unknown CoinGecko mode {self.mode!r}")
        if self.mode != "public" and not self.api_key:
            raise ValueError(f"COINGECKO_API_KEY is required for mode {self.mode!r}")
        self._last = 0.0

    def url(self, path: str, params: dict[str, str] | None = None) -> str:
        url = f"{BASES[self.mode][0]}{path}"
        return url + ("?" + urllib.parse.urlencode(params) if params else "")

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        header = BASES[self.mode][1]
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        self.calls += 1
        return self.fetch(self.url(path, params), {header: self.api_key} if header else {})

    def new_pools(self) -> dict:
        return self._get(f"/networks/{NETWORK}/new_pools", {"include": "base_token,dex"})

    def trending_pools(self, duration: str = "1h") -> dict:
        return self._get(f"/networks/{NETWORK}/trending_pools", {"include": "base_token,dex", "duration": duration})

    def token_info(self, address: str) -> dict:
        return self._get(f"/networks/{NETWORK}/tokens/{address}/info")

    def pool_trades(self, pool: str) -> dict:
        return self._get(f"/networks/{NETWORK}/pools/{pool}/trades")

    def pools_multi(self, pools: list[str]) -> dict:
        return self._get(f"/networks/{NETWORK}/pools/multi/{','.join(pools[:30])}")


def detect_mode(api_key: str, plan: str) -> str:
    """Explicit plan wins; a bare key is tried as Pro first by make_scout, then Demo."""
    if plan:
        return plan
    return "pro" if api_key else "public"


def _num(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _authority(v: Any) -> str | None:
    """CoinGecko reports a renounced authority as the string 'no'; the chain reports null."""
    if v is None or (isinstance(v, str) and v.strip().lower() in ("", "no", "none", "null", "false")):
        return None
    return str(v)


def parse_pools(payload: dict) -> list[dict]:
    """Flatten a pools response into one record per pool with its base token."""
    included = {(i.get("type"), i.get("id")): i.get("attributes") or {} for i in payload.get("included") or []}
    pools = []
    for p in payload.get("data") or []:
        a = p.get("attributes") or {}
        rel = p.get("relationships") or {}
        base_id = ((rel.get("base_token") or {}).get("data") or {}).get("id") or ""
        dex_id = ((rel.get("dex") or {}).get("data") or {}).get("id") or ""
        token = included.get(("token", base_id), {})
        tx = a.get("transactions") or {}
        vol = a.get("volume_usd") or {}
        chg = a.get("price_change_percentage") or {}
        h1 = tx.get("h1") or {}
        pools.append({
            "pool": a.get("address") or "",
            "name": a.get("name") or "",
            "dex": dex_id,
            "token": base_id.split("_", 1)[1] if "_" in base_id else base_id,
            "symbol": token.get("symbol") or (a.get("name") or "").split(" / ")[0],
            "created_at": a.get("pool_created_at"),
            "price_usd": _num(a.get("base_token_price_usd")),
            "fdv_usd": _num(a.get("fdv_usd")),
            "liquidity_usd": _num(a.get("reserve_in_usd")),
            "volume_m5": _num(vol.get("m5")),
            "volume_h1": _num(vol.get("h1")),
            "change_h1": _num(chg.get("h1")),
            "buys_h1": h1.get("buys") or 0,
            "sells_h1": h1.get("sells") or 0,
            "buyers_h1": h1.get("buyers") or 0,
        })
    return pools


def parse_token_info(payload: dict) -> dict:
    a = (payload.get("data") or {}).get("attributes") or {}
    holders = a.get("holders") or {}
    dist = holders.get("distribution_percentage") or {}
    out = {
        "gt_score": _num(a.get("gt_score")),
        "gt_verified": bool(a.get("gt_verified")),
        "has_socials": bool(a.get("websites") or a.get("twitter_handle") or a.get("telegram_handle") or a.get("discord_url")),
        "holders": holders.get("count"),
        "top10_pct": _num(dist.get("top_10")),
        "coingecko_coin_id": a.get("coingecko_coin_id"),
    }
    for k in ("mint_authority", "freeze_authority"):
        if k in a:
            out[k] = _authority(a[k])
    return out


def parse_pool_snapshots(payload: dict) -> dict[str, dict]:
    """pools/multi -> {pool address: {price_usd, liquidity_usd}} for grading from the same pool as the call."""
    out = {}
    for p in payload.get("data") or []:
        a = p.get("attributes") or {}
        if a.get("address"):
            out[a["address"]] = {"price_usd": _num(a.get("base_token_price_usd")), "liquidity_usd": _num(a.get("reserve_in_usd"))}
    return out


def trade_forensics(payload: dict) -> dict:
    """Who is behind the volume in the last (up to 300) trades of a pool.

    top3_buy_share: share of buy volume from the three largest buying wallets.
    roundtrip_share: share of all volume from wallets that both bought and sold in the window (wash-trading pattern).
    """
    buy_by_wallet: dict[str, float] = defaultdict(float)
    vol_by_wallet: dict[str, float] = defaultdict(float)
    sides: dict[str, set] = defaultdict(set)
    trades = 0
    for t in payload.get("data") or []:
        a = t.get("attributes") or {}
        wallet, kind, usd = a.get("tx_from_address"), a.get("kind"), _num(a.get("volume_in_usd"))
        if not wallet or usd is None or kind not in ("buy", "sell"):
            continue
        trades += 1
        vol_by_wallet[wallet] += usd
        sides[wallet].add(kind)
        if kind == "buy":
            buy_by_wallet[wallet] += usd
    total_buy, total = sum(buy_by_wallet.values()), sum(vol_by_wallet.values())
    if trades < 20 or total <= 0:
        return {"trades": trades}
    top3 = sum(sorted(buy_by_wallet.values(), reverse=True)[:3])
    roundtrip = sum(v for w, v in vol_by_wallet.items() if len(sides[w]) == 2)
    return {
        "trades": trades,
        "wallets": len(vol_by_wallet),
        "top3_buy_share": round(100 * top3 / total_buy, 1) if total_buy else None,
        "roundtrip_share": round(100 * roundtrip / total, 1),
    }

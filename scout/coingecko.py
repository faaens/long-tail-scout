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
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "long-tail-scout/0.1", **headers})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries:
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
    min_interval: float = 0.0  # seconds between calls; set for the keyless mode

    def __post_init__(self) -> None:
        if self.mode not in BASES:
            raise ValueError(f"unknown CoinGecko mode {self.mode!r}")
        if self.mode != "public" and not self.api_key:
            raise ValueError(f"COINGECKO_API_KEY is required for mode {self.mode!r}")
        self._last = 0.0

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        base, header = BASES[self.mode]
        url = f"{base}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {header: self.api_key} if header else {}
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        return self.fetch(url, headers)

    def new_pools(self) -> dict:
        return self._get(f"/networks/{NETWORK}/new_pools", {"include": "base_token,dex"})

    def trending_pools(self, duration: str = "1h") -> dict:
        return self._get(f"/networks/{NETWORK}/trending_pools", {"include": "base_token,dex", "duration": duration})

    def token_info(self, address: str) -> dict:
        return self._get(f"/networks/{NETWORK}/tokens/{address}/info")

    def tokens_multi(self, addresses: list[str]) -> dict:
        return self._get(f"/networks/{NETWORK}/tokens/multi/{','.join(addresses[:30])}")


def _num(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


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
        tx = a.get("transactions", {}) or {}
        vol = a.get("volume_usd", {}) or {}
        chg = a.get("price_change_percentage", {}) or {}
        pools.append({
            "pool": a.get("address", ""),
            "name": a.get("name", ""),
            "dex": dex_id,
            "token": base_id.split("_", 1)[1] if "_" in base_id else base_id,
            "symbol": token.get("symbol") or a.get("name", "").split(" / ")[0],
            "created_at": a.get("pool_created_at"),
            "price_usd": _num(a.get("base_token_price_usd")),
            "fdv_usd": _num(a.get("fdv_usd")),
            "liquidity_usd": _num(a.get("reserve_in_usd")),
            "volume_m5": _num(vol.get("m5")),
            "volume_h1": _num(vol.get("h1")),
            "change_h1": _num(chg.get("h1")),
            "buys_h1": (tx.get("h1") or {}).get("buys", 0),
            "sells_h1": (tx.get("h1") or {}).get("sells", 0),
            "buyers_h1": (tx.get("h1") or {}).get("buyers", 0),
        })
    return pools


def parse_token_info(payload: dict) -> dict:
    a = (payload.get("data") or {}).get("attributes", {}) or {}
    holders = a.get("holders") or {}
    dist = holders.get("distribution_percentage") or {}
    return {
        "gt_score": _num(a.get("gt_score")),
        "gt_verified": bool(a.get("gt_verified")),
        "has_socials": bool(a.get("websites") or a.get("twitter_handle") or a.get("telegram_handle") or a.get("discord_url")),
        "holders": holders.get("count"),
        "top10_pct": _num(dist.get("top_10")),
        "coingecko_coin_id": a.get("coingecko_coin_id"),
        **{k: a[k] for k in ("mint_authority", "freeze_authority") if k in a},
    }


def parse_prices(payload: dict) -> dict[str, float]:
    out = {}
    for t in payload.get("data") or []:
        a = t.get("attributes") or {}
        price = _num(a.get("price_usd"))
        if a.get("address") and price is not None:
            out[a["address"]] = price
    return out

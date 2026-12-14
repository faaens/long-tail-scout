"""Read-only Solana JSON-RPC checks on a token mint: authorities, Token-2022 extensions and holder concentration."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

# Token-2022 extensions that let the issuer take, block or tax holders' tokens.
RISKY_EXTENSIONS = {"permanentDelegate", "transferHook", "transferFeeConfig", "nonTransferable", "defaultAccountState", "pausableConfig"}

# Owners of liquidity vaults: their balances are pool reserves, not holders.
AMM_AUTHORITIES = {
    "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",  # Raydium AMM v4
    "GpMZbSM2GgvTKHJirzeGfMFoaZ8UR2X7F4v8vHTvxFbL",  # Raydium CPMM
    "WLHv2UAZm6z4KyaaELi5pjdbJh6RESMva1Rnn8pJVVh",   # Raydium LaunchLab
}

Post = Callable[[str, dict], Any]


def http_post_json(url: str, body: dict, retries: int = 3) -> Any:
    data = json.dumps(body).encode()
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "long-tail-scout/0.2"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            if (result.get("error") or {}).get("code") == 429 and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            return result
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries:
                time.sleep(1 + attempt)
                continue
            raise
    raise RuntimeError("unreachable")


@dataclass
class SolanaRPC:
    url: str = "https://api.mainnet-beta.solana.com"
    post: Post = http_post_json

    def call(self, method: str, params: list) -> Any:
        r = self.post(self.url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" in r:
            raise RuntimeError(f"{method}: {r['error'].get('message')}")
        return r.get("result")

    def mint_facts(self, mint: str) -> dict:
        """Facts read from the mint account itself. Never raises: failures become an 'error' field."""
        try:
            res = self.call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
        except Exception as e:  # network errors and RPC limits must not stop the agent
            return {"error": str(e)[:120]}
        value = (res or {}).get("value")
        if not value:
            return {"error": "mint account not found"}
        parsed = (value.get("data") or {}).get("parsed") or {}
        info = parsed.get("info") or {}
        exts = {e.get("extension") for e in info.get("extensions") or []}
        return {
            "program": "token-2022" if value.get("owner", "").startswith("TokenzQd") else "spl-token",
            "mint_authority": info.get("mintAuthority"),
            "freeze_authority": info.get("freezeAuthority"),
            "supply": info.get("supply"),
            "decimals": info.get("decimals"),
            "risky_extensions": sorted(exts & RISKY_EXTENSIONS),
        }

    def holder_concentration(self, mint: str, pool: str, supply: str | int | None) -> dict:
        """Top holders read from the chain, excluding liquidity vaults owned by the pool or a known AMM authority."""
        try:
            largest = (self.call("getTokenLargestAccounts", [mint]) or {}).get("value") or []
            accounts = [a["address"] for a in largest]
            infos = (self.call("getMultipleAccounts", [accounts, {"encoding": "jsonParsed"}]) or {}).get("value") or []
        except Exception as e:
            return {"error": str(e)[:120]}
        total = int(supply or 0)
        if not total or not largest:
            return {"error": "no supply or holders"}
        holders = []
        for acc, info in zip(largest, infos):
            owner = ((((info or {}).get("data") or {}).get("parsed") or {}).get("info") or {}).get("owner")
            if owner == pool or owner in AMM_AUTHORITIES:
                continue
            holders.append(int(acc.get("amount") or 0))
        holders.sort(reverse=True)
        return {
            "top1_pct": round(100 * holders[0] / total, 1) if holders else 0.0,
            "top10_pct": round(100 * sum(holders[:10]) / total, 1),
            "excluded_vaults": len(largest) - len(holders),
        }

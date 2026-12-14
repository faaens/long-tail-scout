"""Read-only Solana JSON-RPC checks on a token mint: authorities, supply and risky Token-2022 extensions."""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

# Token-2022 extensions that let the issuer take, block or tax holders' tokens.
RISKY_EXTENSIONS = {"permanentDelegate", "transferHook", "transferFeeConfig", "nonTransferable", "defaultAccountState", "pausableConfig"}

Post = Callable[[str, dict], Any]


def http_post_json(url: str, body: dict) -> Any:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "User-Agent": "long-tail-scout/0.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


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

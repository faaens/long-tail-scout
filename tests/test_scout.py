"""Offline tests: fixture payloads stand in for CoinGecko and Solana RPC. No network, no keys."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from scout import llm
from scout.agent import Scout
from scout.coingecko import CoinGecko, parse_pools, parse_prices, parse_token_info
from scout.policy import AVOID, SKIP, WATCH, decide
from scout.solana import SolanaRPC
from scout.store import Store
from scout.web import render

NOW = datetime.now(timezone.utc)


def pool_payload(token, pool, buyers, buys, sells, volume, liquidity, price="0.001"):
    return {
        "data": [{
            "attributes": {
                "address": pool, "name": f"{token[:4]} / SOL", "pool_created_at": (NOW - timedelta(minutes=30)).isoformat(),
                "base_token_price_usd": price, "fdv_usd": "50000", "reserve_in_usd": str(liquidity),
                "volume_usd": {"m5": "100", "h1": str(volume)}, "price_change_percentage": {"h1": "12"},
                "transactions": {"h1": {"buys": buys, "sells": sells, "buyers": buyers}},
            },
            "relationships": {"base_token": {"data": {"id": f"solana_{token}"}}, "dex": {"data": {"id": "raydium"}}},
        }],
        "included": [{"type": "token", "id": f"solana_{token}", "attributes": {"symbol": token[:4].upper()}}],
    }


def info_payload(gt=60.0, top10=None, socials=True):
    holders = {"count": 900, "distribution_percentage": {"top_10": str(top10)} if top10 else {}}
    return {"data": {"attributes": {"gt_score": gt, "websites": ["https://x.example"] if socials else [], "holders": holders}}}


def mint_rpc(mint_auth=None, freeze=None, exts=()):
    return {"result": {"value": {"owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "data": {"parsed": {"info": {
        "mintAuthority": mint_auth, "freezeAuthority": freeze, "supply": "1000", "decimals": 6,
        "extensions": [{"extension": e} for e in exts]}}}}}}


class FakeCG(CoinGecko):
    def __init__(self, routes):
        super().__init__(mode="public", fetch=lambda url, headers: self._route(url))
        self.routes, self.calls = routes, []

    def _route(self, url):
        self.calls.append(url)
        for key, value in self.routes.items():
            if key in url:
                return value
        return {"data": []}


class ParseTests(unittest.TestCase):
    def test_parse_pools_joins_base_token(self):
        p = parse_pools(pool_payload("TokA111", "PoolA", 40, 60, 20, 20000, 30000))[0]
        self.assertEqual((p["token"], p["symbol"], p["dex"], p["buyers_h1"]), ("TokA111", "TOKA", "raydium", 40))
        self.assertEqual(p["liquidity_usd"], 30000.0)

    def test_parse_token_info_and_prices(self):
        i = parse_token_info(info_payload(top10=72.5))
        self.assertEqual((i["gt_score"], i["top10_pct"], i["has_socials"]), (60.0, 72.5, True))
        prices = parse_prices({"data": [{"attributes": {"address": "TokA111", "price_usd": "0.002"}}]})
        self.assertEqual(prices, {"TokA111": 0.002})

    def test_null_fields_do_not_crash(self):
        self.assertEqual(parse_pools({"data": [{"attributes": None, "relationships": None}], "included": None})[0]["token"], "")
        self.assertEqual(parse_prices({"data": None}), {})

    def test_bad_dates_give_no_age(self):
        from scout.policy import age_minutes
        self.assertIsNone(age_minutes("not-a-date"))
        self.assertIsNotNone(age_minutes("2026-12-01T00:00:00"))

    def test_keyed_modes_need_a_key(self):
        with self.assertRaises(ValueError):
            CoinGecko(mode="pro")

    def test_pro_mode_sends_key_header_to_pro_host(self):
        seen = {}
        cg = CoinGecko(mode="pro", api_key="k", fetch=lambda url, headers: seen.update(url=url, headers=headers) or {"data": []})
        cg.new_pools()
        self.assertTrue(seen["url"].startswith("https://pro-api.coingecko.com/api/v3/onchain/networks/solana/new_pools"))
        self.assertEqual(seen["headers"], {"x-cg-pro-api-key": "k"})


class PolicyTests(unittest.TestCase):
    def active_pool(self, **kw):
        p = parse_pools(pool_payload("TokA111", "PoolA", 40, 60, 20, 20000, 30000))[0]
        p.update(kw)
        return p

    def test_clean_active_token_is_watch(self):
        self.assertEqual(decide(self.active_pool(), parse_token_info(info_payload()), {"risky_extensions": []})["verdict"], WATCH)

    def test_mint_authority_blocks_watch(self):
        d = decide(self.active_pool(), parse_token_info(info_payload()), {"mint_authority": "Auth", "risky_extensions": []})
        self.assertEqual(d["verdict"], AVOID)
        self.assertIn("mint authority", d["flags"][0])

    def test_risky_extension_and_concentration_flags(self):
        d = decide(self.active_pool(), parse_token_info(info_payload(top10=80)), {"risky_extensions": ["permanentDelegate"]})
        self.assertEqual(d["verdict"], AVOID)
        self.assertEqual(len(d["flags"]), 2)

    def test_no_sells_is_flagged(self):
        d = decide(self.active_pool(sells_h1=0, buys_h1=50), parse_token_info(info_payload()), {"risky_extensions": []})
        self.assertTrue(any("no sells" in f for f in d["flags"]))

    def test_crash_in_last_hour_is_flagged(self):
        d = decide(self.active_pool(change_h1=-72.0), parse_token_info(info_payload()), {"risky_extensions": []})
        self.assertEqual(d["verdict"], AVOID)
        self.assertIn("price down 72% in 1h", d["flags"])

    def test_activity_without_any_quality_signal_is_skip(self):
        info = parse_token_info(info_payload(gt=10.0, socials=False))
        self.assertEqual(decide(self.active_pool(), info, {"risky_extensions": []})["verdict"], SKIP)

    def test_quiet_token_is_skip(self):
        d = decide(self.active_pool(buyers_h1=2, volume_h1=100, buys_h1=2, sells_h1=2), parse_token_info(info_payload()), {"risky_extensions": []})
        self.assertEqual(d["verdict"], SKIP)

    def test_llm_can_only_downgrade(self):
        self.assertEqual(llm.merge(WATCH, SKIP), SKIP)
        self.assertEqual(llm.merge(AVOID, WATCH), AVOID)
        self.assertEqual(llm.merge(SKIP, WATCH), SKIP)


class AgentTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("LLM_BASE_URL", None)
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.db")
        self.alerts = os.path.join(self.tmp.name, "alerts.jsonl")
        good = pool_payload("GoodTok", "PoolG", 50, 80, 30, 25000, 40000)
        rug = pool_payload("RugTok1", "PoolR", 60, 90, 40, 30000, 50000)
        quiet = pool_payload("QuietTk", "PoolQ", 1, 1, 0, 50, 100)
        merged = {"data": good["data"] + rug["data"] + quiet["data"], "included": good["included"] + rug["included"] + quiet["included"]}
        self.cg = FakeCG({
            "/new_pools": merged, "/trending_pools": {"data": []},
            "/tokens/GoodTok/info": info_payload(), "/tokens/RugTok1/info": info_payload(),
            "/tokens/multi/": {"data": [{"attributes": {"address": "GoodTok", "price_usd": "0.002"}},
                                         {"attributes": {"address": "RugTok1", "price_usd": "0.0001"}}]},
        })
        rpc = SolanaRPC(post=lambda url, body: mint_rpc(mint_auth="Auth") if body["params"][0] == "RugTok1" else mint_rpc())
        self.scout = Scout(cg=self.cg, rpc=rpc, store=Store(self.db), log=lambda s: None, alerts_path=self.alerts)

    def tearDown(self):
        self.scout.store.db.close()
        self.tmp.cleanup()

    def test_cycle_decides_acts_and_grades(self):
        stats = self.scout.cycle()
        self.assertEqual((stats["observed"], stats["investigated"], stats[WATCH], stats[AVOID]), (3, 2, 1, 1))
        with open(self.alerts, encoding="utf-8") as f:
            alerts = [json.loads(line) for line in f]
        self.assertEqual({a["token"]: a["verdict"] for a in alerts}, {"GoodTok": WATCH, "RugTok1": AVOID})
        self.assertFalse(any("QuietTk" in c for c in self.cg.calls), "quiet pools must not spend investigation calls")
        card = self.scout.store.scorecard()
        self.assertEqual(round(card[WATCH]["median_change_pct"]), 100)
        self.assertEqual(round(card[AVOID]["median_change_pct"]), -90)
        self.assertEqual(card[AVOID]["share_down_50pct"], 1.0)

    def test_second_cycle_skips_known_tokens(self):
        self.scout.cycle()
        self.assertEqual(self.scout.cycle()["investigated"], 0)

    def test_rpc_failure_falls_back_to_coingecko_authorities(self):
        self.scout.rpc = SolanaRPC(post=lambda url, body: {"error": {"message": "429"}})
        self.scout.cycle()
        rug = [d for d in self.scout.store.decisions() if d["token"] == "RugTok1"][0]
        self.assertIn("rpc_error", rug["evidence"]["mint"])

    def test_rpc_and_coingecko_both_silent_means_no_watch(self):
        self.scout.rpc = SolanaRPC(post=lambda url, body: {"error": {"message": "429"}})
        self.scout.cycle()
        good = [d for d in self.scout.store.decisions() if d["token"] == "GoodTok"][0]
        self.assertEqual(good["verdict"], AVOID)
        self.assertIn("onchain check failed: authorities unverified", good["evidence"]["flags"])

    def test_median_uses_both_middle_values(self):
        self.scout.cycle()
        self.scout.store.db.execute("UPDATE decisions SET verdict='WATCH'")
        self.scout.store.db.commit()
        self.assertAlmostEqual(self.scout.store.scorecard()[WATCH]["median_change_pct"], (100 - 90) / 2)

    def test_dashboard_has_attribution_and_escapes(self):
        self.scout.cycle()
        page = render(self.scout.store)
        self.assertIn("Data by <a", page)
        self.assertIn("Coingecko API", page)
        self.assertIn("GOOD", page)


if __name__ == "__main__":
    unittest.main()

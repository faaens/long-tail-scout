"""Offline tests. Synthetic payloads test the rules; tests/fixtures/coingecko_real.json holds real CoinGecko
responses captured on 14 Dec 2026 (wallet addresses replaced) to test the parsers. No network, no keys."""
import json
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from scout import llm
from scout.agent import Scout
from scout.coingecko import (CoinGecko, parse_pool_snapshots, parse_pools, parse_token_info, trade_forensics)
from scout.policy import AVOID, SKIP, WATCH, age_minutes, decide
from scout.solana import SolanaRPC
from scout.store import Store, utcnow
from scout.web import render

REAL = json.loads((Path(__file__).parent / "fixtures" / "coingecko_real.json").read_text(encoding="utf-8"))
NOW = utcnow()


def pool_payload(token, pool, buyers, buys, sells, volume, liquidity, price="0.001", age_min=30):
    return {
        "data": [{
            "attributes": {
                "address": pool, "name": f"{token[:4]} / SOL", "pool_created_at": (NOW - timedelta(minutes=age_min)).isoformat(),
                "base_token_price_usd": price, "fdv_usd": "50000", "reserve_in_usd": str(liquidity),
                "volume_usd": {"m5": "100", "h1": str(volume)}, "price_change_percentage": {"h1": "12"},
                "transactions": {"h1": {"buys": buys, "sells": sells, "buyers": buyers}},
            },
            "relationships": {"base_token": {"data": {"id": f"solana_{token}"}}, "dex": {"data": {"id": "raydium"}}},
        }],
        "included": [{"type": "token", "id": f"solana_{token}", "attributes": {"symbol": token[:4].upper()}}],
    }


def merge_payloads(*ps):
    return {"data": sum((p["data"] for p in ps), []), "included": sum((p["included"] for p in ps), [])}


def info_payload(gt=60.0, top10=None, socials=True, authority="no"):
    holders = {"count": 900, "distribution_percentage": {"top_10": str(top10)} if top10 else {}}
    return {"data": {"attributes": {"gt_score": gt, "websites": ["https://x.example"] if socials else [], "holders": holders,
                                    "mint_authority": authority, "freeze_authority": "no"}}}


def trades_payload(wallet_volumes, kind_of=lambda w: "buy"):
    data = []
    for w, usd in wallet_volumes:
        data.append({"attributes": {"tx_from_address": w, "kind": kind_of(w), "volume_in_usd": str(usd)}})
    return {"data": data}


SPREAD_TRADES = trades_payload([(f"w{i}", 10) for i in range(150)])        # 150 wallets, no concentration
CONCENTRATED = trades_payload([("whale1", 500), ("whale2", 400), ("whale3", 300)] + [(f"w{i}", 5) for i in range(40)])


def mint_rpc(mint_auth=None, freeze=None, exts=()):
    return {"result": {"value": {"owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "data": {"parsed": {"info": {
        "mintAuthority": mint_auth, "freezeAuthority": freeze, "supply": "1000", "decimals": 6,
        "extensions": [{"extension": e} for e in exts]}}}}}}


class FakeCG(CoinGecko):
    def __init__(self, routes):
        super().__init__(mode="public", fetch=lambda url, headers: self._route(url))
        self.routes, self.urls = routes, []

    def _route(self, url):
        self.urls.append(url)
        for key, value in self.routes.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value
        return {"data": []}


class RealPayloadTests(unittest.TestCase):
    def test_real_new_pools_parse(self):
        pools = parse_pools(REAL["new_pools"])
        self.assertEqual(len(pools), 4)
        for p in pools:
            self.assertTrue(p["token"] and p["pool"] and p["symbol"])
            self.assertIsNotNone(p["price_usd"])

    def test_real_token_info_normalises_renounced_authorities(self):
        info = parse_token_info(REAL["token_info"])
        self.assertIn("mint_authority", info)
        self.assertIsNone(info["mint_authority"], "CoinGecko's 'no' must mean renounced")

    def test_real_trades_forensics(self):
        f = trade_forensics(REAL["trades"])
        self.assertGreaterEqual(f["trades"], 20)
        self.assertTrue(0 <= f["top3_buy_share"] <= 100 and 0 <= f["roundtrip_share"] <= 100)

    def test_real_pools_multi(self):
        snaps = parse_pool_snapshots(REAL["pools_multi"])
        self.assertEqual(len(snaps), 4)
        self.assertTrue(all(s["price_usd"] for s in snaps.values()))


class ParseTests(unittest.TestCase):
    def test_null_fields_do_not_crash(self):
        self.assertEqual(parse_pools({"data": [{"attributes": None, "relationships": None}], "included": None})[0]["token"], "")
        self.assertEqual(parse_pool_snapshots({"data": None}), {})
        self.assertEqual(trade_forensics({"data": None}), {"trades": 0})

    def test_live_authority_survives(self):
        self.assertEqual(parse_token_info(info_payload(authority="Abc123"))["mint_authority"], "Abc123")

    def test_forensics_numbers(self):
        f = trade_forensics(CONCENTRATED)
        self.assertEqual(f["top3_buy_share"], round(100 * 1200 / 1400, 1))
        both = trade_forensics(trades_payload([(f"w{i % 10}", 10) for i in range(40)], kind_of=lambda w: "buy")
                               | {"data": trades_payload([(f"w{i % 10}", 10) for i in range(40)])["data"]
                                  + [{"attributes": {"tx_from_address": f"w{i}", "kind": "sell", "volume_in_usd": "10"}} for i in range(10)]})
        self.assertEqual(both["roundtrip_share"], 100.0)

    def test_bad_dates_give_no_age(self):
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
    def setUp(self):
        self.pool = parse_pools(pool_payload("TokA111", "PoolA", 40, 60, 20, 20000, 30000))[0]
        self.info = parse_token_info(info_payload())
        self.clean = {"risky_extensions": []}
        self.spread = trade_forensics(SPREAD_TRADES)

    def test_clean_active_token_is_watch(self):
        self.assertEqual(decide(self.pool, self.info, self.clean, self.spread)["verdict"], WATCH)

    def test_mint_authority_blocks_watch(self):
        d = decide(self.pool, self.info, {"mint_authority": "Auth", "risky_extensions": []})
        self.assertEqual(d["verdict"], AVOID)

    def test_three_wallets_behind_the_buys_is_flagged(self):
        d = decide(self.pool, self.info, self.clean, trade_forensics(CONCENTRATED))
        self.assertEqual(d["verdict"], AVOID)
        self.assertTrue(any(f.startswith("3 wallets made 86%") for f in d["flags"]))

    def test_onchain_holder_concentration(self):
        d = decide(self.pool, self.info, self.clean, self.spread, {"top1_pct": 22.0, "top10_pct": 40.0})
        self.assertIn("one wallet holds 22% of supply (onchain)", d["flags"])

    def test_risky_extension_and_concentration_flags(self):
        d = decide(self.pool, parse_token_info(info_payload(top10=80)), {"risky_extensions": ["permanentDelegate"]})
        self.assertEqual((d["verdict"], len(d["flags"])), (AVOID, 2))

    def test_crash_in_last_hour_is_flagged(self):
        d = decide({**self.pool, "change_h1": -72.0}, self.info, self.clean)
        self.assertIn("price down 72% in 1h", d["flags"])

    def test_socials_alone_are_not_quality(self):
        info = parse_token_info(info_payload(gt=10.0, socials=True))
        self.assertEqual(decide(self.pool, info, self.clean)["verdict"], SKIP)

    def test_wide_wallet_base_counts_as_quality(self):
        info = parse_token_info(info_payload(gt=10.0))
        self.assertEqual(decide(self.pool, info, self.clean, self.spread)["verdict"], WATCH)

    def test_quiet_token_is_skip(self):
        quiet = {**self.pool, "buyers_h1": 2, "volume_h1": 100, "buys_h1": 2, "sells_h1": 2}
        self.assertEqual(decide(quiet, self.info, self.clean)["verdict"], SKIP)

    def test_llm_can_only_downgrade_and_must_agree_with_itself(self):
        self.assertEqual(llm.merge(WATCH, SKIP), SKIP)
        self.assertEqual(llm.merge(AVOID, WATCH), AVOID)
        self.assertTrue(llm.valid({"verdict": "SKIP", "brief": "Thin book."}, WATCH))
        self.assertFalse(llm.valid({"verdict": "WATCH", "brief": "Clear AVOID: mint live."}, WATCH))
        self.assertFalse(llm.valid({"verdict": "BUY", "brief": "x"}, WATCH))


class AgentTests(unittest.TestCase):
    def setUp(self):
        for k in ("LLM_BASE_URL", "TELEGRAM_BOT_TOKEN"):
            os.environ.pop(k, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.alerts = os.path.join(self.tmp.name, "alerts.jsonl")
        good = pool_payload("GoodTok", "PoolG", 50, 80, 30, 25000, 40000)
        rug = pool_payload("RugTok1", "PoolR", 60, 90, 40, 30000, 50000)
        quiet = pool_payload("QuietTk", "PoolQ", 1, 1, 0, 50, 100)
        old = pool_payload("OldTokn", "PoolO", 900, 900, 800, 900000, 900000, age_min=10 * 24 * 60)
        self.routes = {
            "/new_pools": merge_payloads(good, rug, quiet, old), "/trending_pools": {"data": []},
            "/tokens/GoodTok/info": info_payload(), "/tokens/RugTok1/info": info_payload(),
            "/pools/PoolG/trades": SPREAD_TRADES, "/pools/PoolR/trades": SPREAD_TRADES,
            "/pools/multi/": {"data": [{"attributes": {"address": "PoolG", "base_token_price_usd": "0.002", "reserve_in_usd": "40000"}},
                                       {"attributes": {"address": "PoolR", "base_token_price_usd": "0.0001", "reserve_in_usd": "300"}}]},
        }
        self.cg = FakeCG(self.routes)
        rpc = SolanaRPC(post=lambda url, body: mint_rpc(mint_auth="Auth") if body["params"][0] == "RugTok1" else mint_rpc())
        self.store = Store(os.path.join(self.tmp.name, "t.db"))
        self.scout = Scout(cg=self.cg, rpc=rpc, store=self.store, log=lambda s: None, alerts_path=self.alerts)

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def age_all(self, minutes):
        self.store.db.execute("UPDATE decisions SET decided_at=?", ((utcnow() - timedelta(minutes=minutes)).isoformat(),))
        self.store.db.commit()

    def test_cycle_decides_and_acts(self):
        stats = self.scout.cycle()
        self.assertEqual((stats["observed"], stats["investigated"], stats[WATCH], stats[AVOID]), (3, 2, 1, 1))
        with open(self.alerts, encoding="utf-8") as f:
            alerts = [json.loads(line) for line in f]
        self.assertEqual({a["token"]: a["kind"] for a in alerts}, {"GoodTok": WATCH, "RugTok1": AVOID})
        self.assertFalse(any("QuietTk" in u or "OldTokn" in u for u in self.cg.urls), "quiet and old pools spend no calls")
        self.assertEqual(stats["graded"], 0, "nothing is graded in the cycle that made the call")

    def test_grading_horizons_dead_pools_and_downgrade(self):
        self.scout.cycle()
        self.age_all(61)
        stats = self.scout.grade()
        self.assertEqual((stats["graded"], stats["dead"], stats["downgrades"]), (2, 1, 0))
        card = self.store.scorecard()
        self.assertEqual(card[WATCH]["1h"]["median_pct"], 100.0)
        self.assertEqual(card[AVOID]["6h"]["median_pct"], -100.0, "a dead pool is -100% at every horizon")
        self.assertEqual(card[WATCH]["6h"]["n"], 0, "6h is not due yet")
        self.routes["/pools/multi/"] = {"data": [{"attributes": {"address": "PoolG", "base_token_price_usd": "0.0004", "reserve_in_usd": "40000"}}]}
        self.age_all(400)
        self.assertEqual(self.scout.grade()["downgrades"], 1)
        self.assertEqual(self.store.events()[0]["kind"], "DOWNGRADE")

    def test_missing_pool_counts_dead_after_two_misses(self):
        self.scout.cycle()
        self.routes["/pools/multi/"] = {"data": []}
        self.age_all(20)
        self.scout.grade()
        self.assertEqual(self.store.scorecard()[WATCH]["15m"]["n"], 0, "one miss is not death")
        self.scout.grade()
        self.assertEqual(self.store.scorecard()[WATCH]["15m"]["median_pct"], -100.0)

    def test_skip_is_graded_as_control_and_rechecked_later(self):
        self.routes["/tokens/GoodTok/info"] = info_payload(gt=10.0, socials=False)
        self.routes["/pools/PoolG/trades"] = {"data": []}
        self.scout.cycle()
        self.assertEqual(self.store.counts().get(SKIP), 1)
        self.assertTrue(self.store.seen("GoodTok"))
        self.age_all(61)
        self.assertFalse(self.store.seen("GoodTok"), "a SKIP gets a second look after an hour")
        self.assertTrue(self.store.seen("RugTok1"))
        self.scout.grade()
        self.assertEqual(self.store.scorecard()[SKIP]["1h"]["n"], 1)

    def test_token_info_outage_records_nothing(self):
        self.routes["/tokens/GoodTok/info"] = RuntimeError("429")
        self.scout.cycle()
        self.assertFalse(self.store.seen("GoodTok"), "retried next cycle instead of a permanent verdict")

    def test_rpc_and_coingecko_both_silent_means_no_watch(self):
        self.routes["/tokens/GoodTok/info"] = {"data": {"attributes": {"gt_score": 70}}}
        self.scout.rpc = SolanaRPC(post=lambda url, body: {"error": {"code": 500, "message": "down"}})
        self.scout.cycle()
        good = [d for d in self.store.decisions() if d["token"] == "GoodTok"][0]
        self.assertEqual(good["verdict"], AVOID)
        self.assertIn("onchain check failed: authorities unverified", good["evidence"]["flags"])

    def test_dashboard(self):
        self.scout.cycle()
        self.age_all(61)
        self.scout.grade()
        page = render(self.store, interval=120)
        for text in ("Data by <a", "Coingecko API", "SKIP (control)", "GOOD", "top-3 buyers", "evidence"):
            self.assertIn(text, page)


if __name__ == "__main__":
    unittest.main()

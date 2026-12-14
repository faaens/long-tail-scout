"""Deterministic risk and momentum rules. The LLM may explain a verdict but never overrides a hard risk flag."""
from __future__ import annotations

from datetime import datetime, timezone

WATCH, AVOID, SKIP = "WATCH", "AVOID", "SKIP"

MIN_LIQUIDITY_USD = 5_000
MIN_BUYERS_H1 = 15
MIN_VOLUME_H1 = 10_000
MAX_TOP10_PCT = 60.0          # CoinGecko holder distribution
MAX_ONCHAIN_TOP1_PCT = 15.0   # largest non-vault wallet, read from the chain
MAX_ONCHAIN_TOP10_PCT = 50.0
MAX_DROP_H1_PCT = -50.0
MAX_TOP3_BUY_SHARE = 60.0     # three wallets bought most of the recent volume
MAX_ROUNDTRIP_SHARE = 75.0    # most volume comes from wallets that both buy and sell: wash-trading pattern
MIN_GT_SCORE = 50.0


def age_minutes(created_at: str | None, now: datetime | None = None) -> float | None:
    if not created_at:
        return None
    try:
        t = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return ((now or datetime.now(timezone.utc)) - t).total_seconds() / 60


def risk_flags(pool: dict, info: dict, mint: dict, trades: dict | None = None, holders: dict | None = None) -> list[str]:
    """Hard flags: any one of them forbids WATCH."""
    trades, holders = trades or {}, holders or {}
    flags = []
    if mint.get("rpc_error") and not mint.get("authorities_from_coingecko"):
        flags.append("onchain check failed: authorities unverified")
    if mint.get("mint_authority"):
        flags.append("mint authority active: supply can be inflated")
    if mint.get("freeze_authority"):
        flags.append("freeze authority active: holders can be frozen")
    for ext in mint.get("risky_extensions", []):
        flags.append(f"Token-2022 extension {ext}")
    if (pool.get("liquidity_usd") or 0) < MIN_LIQUIDITY_USD:
        flags.append(f"liquidity under ${MIN_LIQUIDITY_USD:,}")
    if (pool.get("buys_h1") or 0) >= 20 and (pool.get("sells_h1") or 0) == 0:
        flags.append("buys but no sells in 1h: possible sell block")
    chg = pool.get("change_h1")
    if chg is not None and chg <= MAX_DROP_H1_PCT:
        flags.append(f"price down {abs(chg):.0f}% in 1h")
    top10 = info.get("top10_pct")
    if top10 is not None and top10 > MAX_TOP10_PCT:
        flags.append(f"top 10 holders own {top10:.0f}%")
    if (holders.get("top1_pct") or 0) > MAX_ONCHAIN_TOP1_PCT:
        flags.append(f"one wallet holds {holders['top1_pct']:.0f}% of supply (onchain)")
    elif (holders.get("top10_pct") or 0) > MAX_ONCHAIN_TOP10_PCT:
        flags.append(f"top 10 wallets hold {holders['top10_pct']:.0f}% of supply (onchain)")
    if (trades.get("top3_buy_share") or 0) >= MAX_TOP3_BUY_SHARE:
        flags.append(f"3 wallets made {trades['top3_buy_share']:.0f}% of buy volume in the last {trades['trades']} trades")
    if (trades.get("roundtrip_share") or 0) >= MAX_ROUNDTRIP_SHARE:
        flags.append(f"{trades['roundtrip_share']:.0f}% of volume from {trades.get('wallets', '?')} wallets trading both sides: wash or bot pattern")
    return flags


def momentum_signals(pool: dict) -> list[str]:
    sig = []
    if (pool.get("buyers_h1") or 0) >= MIN_BUYERS_H1:
        sig.append(f"{pool['buyers_h1']} unique buyers in 1h")
    if (pool.get("volume_h1") or 0) >= MIN_VOLUME_H1:
        sig.append(f"${pool['volume_h1']:,.0f} volume in 1h")
    buys, sells = pool.get("buys_h1") or 0, pool.get("sells_h1") or 0
    if sells and buys / sells >= 1.5:
        sig.append(f"buy/sell ratio {buys / sells:.1f}")
    return sig


def quality_signals(info: dict, trades: dict | None = None, holders: dict | None = None) -> list[str]:
    """Evidence that someone other than the launcher stands behind the token. Socials alone do not count."""
    trades, holders = trades or {}, holders or {}
    sig = []
    if info.get("gt_score") is not None and info["gt_score"] >= MIN_GT_SCORE:
        sig.append(f"GT Score {info['gt_score']:.0f}")
    if info.get("coingecko_coin_id"):
        sig.append("listed on CoinGecko")
    if holders.get("top10_pct") is not None and holders["top10_pct"] <= 30:
        sig.append(f"top 10 wallets hold {holders['top10_pct']:.0f}% (onchain)")
    if (trades.get("wallets") or 0) >= 100 and (trades.get("top3_buy_share") or 100) < 30:
        sig.append(f"{trades['wallets']} distinct wallets in recent trades")
    return sig


def decide(pool: dict, info: dict, mint: dict, trades: dict | None = None, holders: dict | None = None) -> dict:
    flags = risk_flags(pool, info, mint, trades, holders)
    momentum = momentum_signals(pool)
    quality = quality_signals(info, trades, holders)
    if flags:
        verdict = AVOID if momentum else SKIP
    elif len(momentum) >= 2 and quality:
        verdict = WATCH
    else:
        verdict = SKIP
    score = 10 * len(momentum) + 5 * len(quality) - 25 * len(flags)
    return {"verdict": verdict, "score": score, "flags": flags, "momentum": momentum, "quality": quality}

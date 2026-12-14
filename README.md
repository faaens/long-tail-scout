# Long Tail Scout

An autonomous agent for the Solana long tail. Every cycle it pulls young Solana pools from the CoinGecko onchain API, spends its call budget where people are actually trading, reads who is behind the trades and what the mint account allows, decides **WATCH**, **AVOID** or **SKIP** with the evidence attached, raises an alert, withdraws WATCH calls that break, and grades every call, SKIP included, at fixed horizons.

Built for the AI Agents track of *Long Tail: a Coingecko API Hackathon on Solana*, 1–15 December 2026.

![Dashboard](docs/dashboard.png)

![An AVOID call with its evidence: wash-trading flag, CoinGecko endpoints and the Solana mint read](docs/avoid.png)

![WATCH calls with quality signals, horizon grades and two withdrawn calls](docs/watch.png)

## Why

Hundreds of Solana tokens launch every hour. Screeners show momentum and leave the safety checks to the trader, and volume is cheap to fake. Long Tail Scout asks two questions before it calls anything: can the token be inflated or frozen (the chain answers), and is the activity real or three wallets trading with themselves (the trade tape answers). It never calls WATCH while a hard risk is present, and it publishes whether its WATCH calls actually beat the tokens it skipped.

## Run it

Python 3.11+ and no third-party packages.

```bash
git clone https://github.com/fogvale/long-tail-scout && cd long-tail-scout
cp .env.example .env           # optional: CoinGecko key, private Solana RPC, LLM endpoint, Telegram
python -m scout run --serve    # agent loop every 120 s + dashboard on http://127.0.0.1:8787
```

| Command | What it does |
| --- | --- |
| `python -m scout run --once` | One cycle, then exit |
| `python -m scout serve` | Dashboard only, over an existing `scout.db` |
| `python -m scout report` | Scorecard and latest calls in the terminal |
| `python -m scout demo` | Dashboard over the recorded run in `docs/demo.db`, offline |
| `python -m unittest discover -s tests -t .` | Offline tests, including parsers run on recorded CoinGecko responses |

Without a key the agent uses CoinGecko's keyless GeckoTerminal API at about 30 calls a minute; the first cycle takes about a minute. With `COINGECKO_API_KEY` it tries the Pro host, falls back to the Demo host if the key is a Demo key, and says which one it uses at start-up (`COINGECKO_PLAN=pro|demo` skips the probe). The key stays in `.env`, which Git ignores.

## How the agent works

| Step | What it does |
| --- | --- |
| Observe | `new_pools` and `trending_pools` for Solana; keeps pools younger than 72 hours and tokens it has not judged. A token called SKIP gets a second look after an hour |
| Prioritise | Sorts by unique buyers and 1-hour volume; quiet pools spend no calls and stay eligible for later cycles |
| Investigate | Token info (GT Score, CoinGecko listing, holder distribution), the pool's last 300 trades, and the mint account on Solana. With a private RPC it also reads the largest token accounts and their owners, excluding pool vaults |
| Decide | Any hard flag forces AVOID (if trading is active) or SKIP. WATCH needs two activity signals, one quality signal and no flag. Socials alone are not quality |
| Explain | Template brief from the evidence, or an LLM brief when `LLM_BASE_URL` is set. The model can turn WATCH into SKIP but never upgrade; a brief that argues for another verdict is rejected and kept as evidence |
| Act | Appends an alert to `alerts.jsonl`, prints it, posts to Telegram when configured |
| Re-check | For 24 hours after a WATCH call: liquidity down 70% → `LIQUIDITY_PULLED`, price down 50% → `DOWNGRADE`, each with an alert |
| Grade | Re-prices calls from their own pool with `pools/multi` at 15 minutes, 1 hour and 6 hours. A pool that vanishes twice or drops under $500 liquidity counts as −100%. SKIP is graded as the control group |

**Hard risk flags**

- Active mint or freeze authority, read from the chain. If the RPC fails and CoinGecko has no authority data either, the token is flagged as unverified.
- Risky Token-2022 extensions: permanent delegate, transfer hook, transfer fee, non-transferable, default frozen state, pausable.
- Liquidity under $5,000; 20 or more buys with zero sells in an hour; price down 50% or more in an hour.
- Holder concentration: CoinGecko top-10 over 60%, or onchain one wallet over 15% or top-10 over 50% after excluding pool vaults.
- Trade tape: three wallets made 60% or more of recent buy volume, or 75% or more of volume comes from wallets that both bought and sold (wash pattern).

**Quality signals** (one needed for WATCH): GT Score 50+, a CoinGecko listing, onchain top-10 at or below 30%, or 100+ distinct wallets in recent trades with the top three under 30% of buys.

## How Coingecko API is used

| Endpoint | Purpose |
| --- | --- |
| `/onchain/networks/solana/new_pools?include=base_token,dex` | Fresh launches |
| `/onchain/networks/solana/trending_pools?include=base_token,dex` | Young pools gaining attention |
| `/onchain/networks/solana/tokens/{address}/info` | GT Score, holder distribution, mint and freeze authority, CoinGecko listing |
| `/onchain/networks/solana/pools/{pool}/trades` | Last 300 trades: wallet concentration of buys and two-sided (wash) volume |
| `/onchain/networks/solana/pools/multi/{pools}` | Price and liquidity of earlier calls, from the same pool, for grading and re-checks |

Every price, liquidity, volume, buyer count and trade statistic in a decision comes from these responses, and each decision stores the request paths it used. Data is attributed as "Data by Coingecko API" on the dashboard, in the JSON API (`/api/decisions`), in the terminal report and in every alert.

## How Solana is used

- `getAccountInfo` with `jsonParsed` on each token mint: mint and freeze authorities, supply, decimals and Token-2022 extensions, straight from the chain. These drive the hard flags. If the RPC fails, the agent falls back to CoinGecko's authority fields and records the RPC error.
- With a private RPC (`SOLANA_RPC_URL`, for example a free Helius endpoint): `getTokenLargestAccounts` plus `getMultipleAccounts` to resolve token-account owners, so pool vaults and known AMM authorities (Raydium AMM v4, CPMM, LaunchLab) are excluded before concentration is measured. The public endpoint rate-limits these calls, so the check is off there unless `SCOUT_HOLDERS=on`.

## First live run

14 December 2026, 02:45–13:29 UTC, keyless API, public RPC, no LLM. 1,061 calls: 26 WATCH, 638 AVOID, 397 SKIP. Median price move since the call, measured on the call's own pool (dead pools count as −100%):

| Verdict | 15 min | 1 h | 6 h |
| --- | --- | --- | --- |
| WATCH | −14% (n=25) | −33% (n=22) | −53% (n=16) |
| AVOID | −37% (n=614) | −64% (n=592) | −100% (n=398) |
| SKIP (control) | −100% (n=389) | −100% (n=371) | −100% (n=294) |

Most young Solana tokens collapse within hours, and the scorecard shows it. WATCH tokens fell far less than skipped or avoided ones at every horizon, but they still fell: WATCH is a shortlist for research, not a buy signal. The agent also withdrew 10 WATCH calls during the run (5 price drops, 5 liquidity pulls). The full recording is in `docs/demo.db` (`python -m scout demo`).

## Configuration

See [`.env.example`](.env.example). Every setting is optional.

## Limits

Research tool, not financial advice. The scorecard shows price moves since each call, not returns anyone could have realised after fees and slippage. Thresholds are fixed rules set before the live run, not fitted to its results. Onchain holder checks need a private RPC.

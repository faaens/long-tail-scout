# Long Tail Scout

An autonomous agent for the Solana long tail. Every cycle it pulls new and trending Solana pools from the CoinGecko onchain API, spends its call budget on the pools where people are actually trading, reads each token's mint account on Solana, decides **WATCH**, **AVOID** or **SKIP** with the evidence behind it, raises an alert, and later re-prices every call so it can grade its own track record.

Built for the AI Agents track of *Long Tail: a Coingecko API Hackathon on Solana*, 1â€“15 December 2026.

## Why

Hundreds of Solana tokens launch every hour. Most screeners show momentum and leave the safety checks to the trader. Long Tail Scout puts both in one decision, refuses to call a token WATCH while any hard risk is present, and publishes how its earlier calls actually moved.

## Run it

Python 3.11+ and no third-party packages.

```bash
git clone <this repo> && cd long-tail-scout
cp env.example .env            # optional: add a CoinGecko key, an LLM endpoint, Telegram
python -m scout run --serve    # agent loop every 120 s + dashboard on http://127.0.0.1:8787
```

Other commands: `python -m scout run --once` (one cycle), `python -m scout serve` (dashboard only), `python -m scout report` (scorecard and latest calls in the terminal). Tests: `python -m unittest discover -s tests -t .` (offline, no keys).

Without a key the agent uses CoinGecko's keyless GeckoTerminal API at about 30 calls a minute. With `COINGECKO_API_KEY` it uses the Pro onchain API (`COINGECKO_PLAN=pro`) or the free Demo API (`COINGECKO_PLAN=demo`). The key stays in `.env`, which Git ignores, and is only sent from the local process to CoinGecko.

## How the agent works

| Step | What it does |
| --- | --- |
| Observe | `new_pools` and `trending_pools` for Solana; drops tokens it has already judged in any pool |
| Prioritise | Sorts by unique buyers and 1-hour volume; quiet pools spend no further calls and are revisited later |
| Investigate | CoinGecko token info (GT Score, socials, holder concentration where the plan provides it) and the token's mint account over Solana RPC |
| Decide | Hard risk flags force AVOID (if trading is active) or SKIP; WATCH needs two activity signals, one quality signal (GT Score 50+, socials or a CoinGecko listing) and no flag |
| Explain | Template brief from the evidence, or an LLM brief when `LLM_BASE_URL` is set. The model can turn WATCH into SKIP but can never upgrade a verdict |
| Act | Appends an alert to `alerts.jsonl`, prints it, and posts to Telegram when configured |
| Grade | Re-prices the 30 most recent WATCH and AVOID calls with one `tokens/multi` request per cycle and shows the median move since the call for each verdict |

Hard risk flags: active mint authority, active freeze authority, risky Token-2022 extensions (permanent delegate, transfer hook, transfer fee, non-transferable, default frozen state, pausable), liquidity under $5,000, 20+ buys with zero sells in an hour, price down 50% or more in an hour, top-10 holders above 60%.

## How Coingecko API is used

| Endpoint | Purpose |
| --- | --- |
| `/onchain/networks/solana/new_pools?include=base_token,dex` | Fresh launches |
| `/onchain/networks/solana/trending_pools?include=base_token,dex` | Pools gaining attention |
| `/onchain/networks/solana/tokens/{address}/info` | GT Score, socials, holder distribution, CoinGecko listing |
| `/onchain/networks/solana/tokens/multi/{addresses}` | Re-pricing earlier calls for the scorecard |

Prices, liquidity, volume, buyers and buy/sell counts in every decision come from these responses. Data is attributed as "Data by Coingecko API" on the dashboard, in the JSON API and in every Telegram alert.

## How Solana is used

The agent calls `getAccountInfo` with `jsonParsed` on each token mint over Solana mainnet JSON-RPC (`SOLANA_RPC_URL`, public endpoint by default). It reads the mint and freeze authorities, supply and Token-2022 extensions straight from the chain. These facts drive the hard risk flags. If the RPC is rate-limited, the agent falls back to CoinGecko's authority fields and records the RPC error in the evidence.

## Configuration

See [`env.example`](env.example). Every setting is optional.

## Screenshots

_To be added: dashboard, alert feed, scorecard._

## Limits

Research tool, not financial advice. The scorecard shows price moves since each call, not returns anyone could have realised after fees and slippage. Holder concentration needs a CoinGecko plan that returns holder distribution.

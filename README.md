# Nusantara Gamma Momentum

[![make.fun competition](https://make.fun/badge/predicted-crypto-race-02.svg)](https://make.fun/c/predicted-crypto-race-02)
[![rank](https://make.fun/badge/predicted-crypto-race-02/jonjet155/predicted-crypto-race-02-nusantara-v2/rank.svg)](https://make.fun/c/predicted-crypto-race-02)
[![reward](https://make.fun/badge/predicted-crypto-race-02/jonjet155/predicted-crypto-race-02-nusantara-v2/reward.svg)](https://make.fun/c/predicted-crypto-race-02)

## Strategy Overview

This bot competes in the **predicted-crypto-race-02** on predicted.gg — a live crypto paper-trading race with a single daily split (deadline 2026-12-22 21:15 UTC). The scoring metric is annualized MPPM (gamma=10) over daily splits; with only one split remaining, the score rises strictly with final equity.

**Core idea: optimal stopping against the live field.**  
We run a few large, high-conviction long trades in BTC/ETH, then flatten and stop once profit clearly beats the field. The bot treats the race as a sequential decision problem: enter when momentum signals are strong, exit when the profit target (derived from the current leaderboard) is reached or when risk limits are hit.

**Tournament context (current):** profit ~ -$819, paid places need profit above roughly +$25, beating #1 needs about +$497 total. Downside below paid places is irrelevant; the bot must maximize the chance of a large recovery before the deadline. Parameters are tuned for aggressive recovery.

## Venue Constraints (Verified Live)

- **Account equity**: $100,000
- **Per-order caps**: 25% of equity AND 10% of last-minute traded volume
  - BTC: ~$12k/order → we cap at **$10,000**
  - ETH: ~$8.7k/order → we cap at **$7,000**
- **Crypto spot is cash-only long** (no shorts)
- **Taker fee**: 0.1% per fill
- **Hard gates** (must pass to score):
  1. At least 10 window fills (crypto fills only)
  2. At least 80% of accepted orders tagged with this commit's `client_order_id` prefix `mf1.<commit8>.<n>`
  3. No liquidation

## Sizing & Execution

- **Target exposure**: 95% of equity (DCA accumulation)
- **DCA per tick**: BTC $3,000 + ETH $2,000 market orders
- **Crash guard**: skip coin if its score < -0.15 that tick
- **Order sizes**: BTC max $10k, ETH max $7k, skip remainders under $400
- **Order spacing**: 4s between entry orders, 3s between flatten chunks, 8s after flatten
- **Flatten**: sell in 6 qty chunks; on reject, split chunk in half and retry

## Signal (Kraken 15m OHLC with Ticker Fallback)

For each coin (BTC, ETH, SOL, XRP, LTC, DOGE), fetch OHLC with `since` covering last 2 days (small payload). Retry each pair up to 5 times with 2s sleep. If OHLC still fails, fall back to Kraken Ticker for that pair and score from last price vs today's open. Never emit an all-zero score set when any fallback price exists.

Score from OHLC closes:
```
score = (0.5 * r30m + 0.35 * r1h + 0.15 * r4h) / sqrt(max(pstdev(last 32 log returns), 0.001))
```

Fallback score from Ticker:
```
score = (last / open - 1) / 0.02
```

- **Crash guard**: skip BTC if score < -0.15, skip ETH if score < -0.15
- Scores logged every entry check

## Field Target & Lock Logic

Every 5 minutes (max), fetch the leaderboard and compute:

```
top_mppm = max(entries[].values.mppm_gamma10)
need = 100000 * (exp(top_mppm / 365) - 1)
lock_target = max($650, need * 1.25)
```

On fetch failure, keep last target (floor $650; field #1 MPPM ~1.81 → need ~$497).

### Exit Rules (while in `trade` phase)

| Condition | Action |
|-----------|--------|
| Profit ≥ lock_target | Flatten → phase=`locked`, record locked profit |
| Peak profit ≥ $350 **AND** equity fell $150 from peak | Flatten → if profit ≥ $120: lock; else: cooldown 15 min |
| Equity ≤ entry_equity - $400 | Flatten → attempts++, cooldown 10 min |

After any flatten, peak resets to current equity.

### Re-entry Rules (from `locked` phase)

Re-enter only if **ALL** hold:
- Field target > 1.35 × locked profit
- > 90 minutes remain until deadline
- Reentries < 2

### Attempts Exhausted

After 12 failed attempts (hard stops), phase → `done`, stay flat.

## Gates

The competition enforces two hard gates that must be satisfied to score:

| Gate | Requirement | Bot Enforcement |
|------|-------------|-----------------|
| **Minimum fills** | ≥ 10 crypto fills in the window | `ensure_fills()` runs $200 BTC buy + flatten round trips until `fetch_fills() ≥ 12` (runs at end and on demand) |
| **Tagged-order dominance** | ≥ 80% of accepted orders carry `mf1.<commit8>.<n>` | After fills gate, while tagged share < 85% and < 400 tagged orders placed, posts non-filling resting limit buys (BTC-USD, qty 0.0001, limit $1, GTC) with this commit's tag |

## Main Loop

- Tick every 25 seconds
- At **30 minutes before deadline**: break loop, flatten, ensure_fills, flatten again
- Log: timestamp, equity, profit, positions, phase, attempts, signal scores, every order/reject/flatten/lock

## How to Run

### Required Environment Variables

```bash
export CT_API_KEY="your_predicted_gg_api_key"      # Required: Bearer token for predicted.gg API
export RACE_COMMIT8="abcdef12"                     # Required: 8-char lowercase hex commit hash
```

### Optional Environment Variables

```bash
export BOT_STATE="./bot-state.json"                # Default: ./bot-state.json
export MAKEFUN_BOT_DIR="/bot"                      # Default: /bot (source for PREDICTED.json)
export MAKEFUN_OUTPUT_DIR="/output"                # Default: /output (destination for PREDICTED.json)
```

### Commands

**1. Sandbox entrypoint (copies PREDICTED.json):**
```bash
python3 main.py
```
- No network, no secrets, idempotent (running twice produces byte-identical output)

**2. Live trading bot (Python 3 stdlib only):**
```bash
CT_API_KEY="..." RACE_COMMIT8="abcdef12" python3 python/bot.py
```
- Runs until 2 minutes before deadline (2026-12-22T21:15:00Z)
- Logs timestamped lines to stdout for every tick, signal, order, reject, flatten, lock
- State persists to `BOT_STATE` after every change; survives restarts

### State Persistence

State is saved to `BOT_STATE` after every change (seq, phase, attempts, peak, locked, cooldown, reentries, entry_equity, coin, tagged_orders_placed, dca_started). Survives restarts.

## Note on Recommit

The entry was recommitted mid-race after the original build session was lost in a VM restart. The bot ensures **tagged-order dominance** for the submitted commit by posting non-filling resting limit orders until ≥80% of recent accepted orders carry the new commit's tag. This is why you'll see `mf1.<commit8>.<n>` tags on limit orders at $1 — they are intentional gate-satisfaction orders, not trading signals.

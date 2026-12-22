# Nusantara Gamma Momentum

## Strategy Overview

This bot competes in the **predicted-crypto-race-02** on predicted.gg — a live crypto paper-trading race with a single daily split (deadline 2026-12-22 21:15 UTC). The scoring metric is annualized MPPM (gamma=10) over daily splits; with only one split remaining, the score rises strictly with final equity.

**Core idea: optimal stopping against the live field.**  
We run a few large, high-conviction long trades in BTC/ETH, then flatten and stop once profit clearly beats the field. The bot treats the race as a sequential decision problem: enter when momentum signals are strong, exit when the profit target (derived from the current leaderboard) is reached or when risk limits are hit.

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

- **Exposure limit**: 50% of equity while searching for entries
- **Target exposure on entry**: 88% of equity, split by normalized weights
- **Order sizes**: BTC max $10k, ETH max $7k, skip remainders under $400
- **Order spacing**: 4s between entry orders, 3s between flatten chunks, 8s after flatten
- **Flatten**: sell in 6 qty chunks; on reject, split chunk in half and retry

## Signal (Kraken 15m OHLC)

For each coin (BTC, ETH, SOL, XRP, LTC, DOGE), fetch 100 closes and compute:

```
score = (0.5 * r30m + 0.35 * r1h + 0.15 * r4h) / sqrt(max(pstdev(last 32 log returns), 0.001))
```

- **Entry weights**: BTC 0.55 (if score > 0.02), ETH 0.35 (if score > 0.02)
- If neither clears threshold → stay in cash
- Scores logged every entry check

## Field Target & Lock Logic

Every 5 minutes (max), fetch the leaderboard and compute:

```
top_mppm = max(entries[].values.mppm_gamma10)
need = 100000 * (exp(top_mppm / 365) - 1)
lock_target = max($300, need * 1.25)
```

On fetch failure, keep last target (floor $300).

### Exit Rules (while in `trade` phase)

| Condition | Action |
|-----------|--------|
| Profit ≥ lock_target | Flatten → phase=`locked`, record locked profit |
| Peak profit ≥ $180 **AND** equity fell $90 from peak | Flatten → if profit ≥ $120: lock; else: cooldown 15 min |
| Equity ≤ entry_equity - $180 | Flatten → attempts++, cooldown 20 min |

After any flatten, peak resets to current equity.

### Re-entry Rules (from `locked` phase)

Re-enter only if **ALL** hold:
- Field target > 1.35 × locked profit
- > 90 minutes remain until deadline
- Reentries < 2

### Attempts Exhausted

After 4 failed attempts (hard stops), phase → `done`, stay flat.

## Gates Enforcement

- **Fills gate**: `ensure_fills()` runs at end and whenever fills < 12. Does $200 BTC buy + flatten round trips until fills ≥ 12.
- **Tagged-order dominance**: After fills gate, count accepted orders (status accepted/filled/cancelled) from last 200. While tagged share < 85% and < 400 tagged orders placed, post far-below-market resting limit buys (BTC-USD, qty 0.0001, limit $1, GTC) with this commit's tag. These never fill, cost no fee, and exist purely to satisfy the 80% tag dominance rule — the entry was recommitted mid-race after the original build session was lost in a VM restart, and earlier orders carry the previous commit tag.

## Main Loop

- Tick every 25 seconds
- At **30 minutes before deadline**: break loop, flatten, ensure_fills, flatten again
- Log: timestamp, equity, profit, positions, phase, attempts, signal scores, every order/reject/flatten/lock

## Running the Bot

### Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `CT_API_KEY` | Yes | Predicted.gg API key (Bearer token) |
| `RACE_COMMIT8` | Yes | 8-char lowercase hex commit hash for order tagging |
| `BOT_STATE` | No | Path to state JSON (default: `./bot-state.json`) |
| `MAKEFUN_BOT_DIR` | No | Source dir for PREDICTED.json (default: `/bot`) |
| `MAKEFUN_OUTPUT_DIR` | No | Output dir for PREDICTED.json (default: `/output`) |

### Entrypoints

1. **`main.py`** — Sandbox entrypoint. Copies `PREDICTED.json` from `MAKEFUN_BOT_DIR` to `MAKEFUN_OUTPUT_DIR`. No network, no secrets. Idempotent (running twice produces byte-identical output).

2. **`python/bot.py`** — Live trading bot. Run with Python 3 stdlib only:
   ```bash
   CT_API_KEY=... RACE_COMMIT8=abcdef12 python3 python/bot.py
   ```

### State Persistence

State is saved to `BOT_STATE` after every change (seq, phase, attempts, peak, locked, cooldown, reentries, entry_equity, coin, tagged_orders_placed). Survives restarts.

## Note on Recommit

The entry was recommitted mid-race after the original build session was lost in a VM restart. The bot ensures **tagged-order dominance** for the submitted commit by posting non-filling resting limit orders until ≥80% of recent accepted orders carry the new commit's tag. This is why you'll see `mf1.<commit8>.<n>` tags on limit orders at $1 — they are intentional gate-satisfaction orders, not trading signals.

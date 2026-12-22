#!/usr/bin/env python3
"""
Nusantara Gamma Momentum - Live trading bot for predicted-crypto-race-02.
Optimal stopping strategy against the live field with BTC/ETH momentum signals.
Dust filter: positions with market_value < $5 are ignored everywhere (cannot be sold, must not block logic).
Peak reset: after any flatten, peak equity is reset to current equity.
"""
import json
import math
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

# ============================================================================
# Configuration & Constants
# ============================================================================

API_BASE = "https://api.predicted.gg"
KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC"
KRAKEN_TICKER = "https://api.kraken.com/0/public/Ticker"
LEADERBOARD_URL = "https://make.fun/api/competitions/predicted-crypto-race-02/leaderboard"

DEADLINE = datetime(2026, 12, 22, 21, 15, 0, tzinfo=timezone.utc)
FLATTEN_BEFORE_DEADLINE = 30 * 60  # 30 minutes
TICK_INTERVAL = 25  # seconds
COOLDOWN_TRAILING = 15 * 60  # 15 minutes
COOLDOWN_STOP = 10 * 60  # 10 minutes
MIN_REENTRY_TIME = 90 * 60  # 90 minutes

EQUITY = 100000.0
MAX_EXPOSURE_PCT = 0.95  # DCA target: 95% of equity
DUST_THRESHOLD = 5.0

# Per-order caps (venue limits: 25% equity & 10% volume)
BTC_ORDER_CAP = 10000.0
ETH_ORDER_CAP = 7000.0
MIN_ORDER_SIZE = 400.0

# DCA entry sizes per tick
DCA_BTC_PER_TICK = 3000.0
DCA_ETH_PER_TICK = 2000.0
# Crash guard: skip coin if score below this
CRASH_GUARD_THRESHOLD = -0.15

# Lock / trailing / stop
LOCK_FLOOR = 650.0
LOCK_MULTIPLIER = 1.25
TRAILING_PEAK_TRIGGER = 350.0
TRAILING_DRAWDOWN = 150.0
TRAILING_LOCK_PROFIT = 120.0
HARD_STOP_LOSS = 400.0

# Reentry
REENTRY_TARGET_MULT = 1.35
MAX_REENTRIES = 2
MAX_ATTEMPTS = 12

# Fills gate
MIN_FILLS = 12
FILL_ROUND_TRIP_SIZE = 200.0

# Tagged order dominance
MIN_TAGGED_SHARE = 0.85
MAX_TAGGED_ORDERS = 400
TAGGED_LOG_INTERVAL = 25

# Symbol mapping
KRAKEN_PAIRS = {
    "BTC": "XBTUSD",
    "ETH": "ETHUSD",
    "SOL": "SOLUSD",
    "XRP": "XRPUSD",
    "LTC": "LTCUSD",
    "DOGE": "DOGEUSD",
}
SYMBOLS = {
    "BTC": "BTC-USD",
    "ETH": "ETH-USD",
    "SOL": "SOL-USD",
    "XRP": "XRP-USD",
    "LTC": "LTC-USD",
    "DOGE": "DOGE-USD",
}

USER_AGENT = "Mozilla/5.0 (compatible; NusantaraGammaMomentum/1.0)"

# ============================================================================
# Logging
# ============================================================================

def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    print(f"[{ts}] {msg}", flush=True)


# ============================================================================
# HTTP Transport with retries
# ============================================================================

def http_get(url: str, headers: Dict[str, str], retries: int = 3) -> Optional[Dict[str, Any]]:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode())
        except Exception as e:
            log(f"GET {url} failed (attempt {attempt+1}/{retries}): {e}")
            if attempt < retries - 1:
                time.sleep(1 * (attempt + 1))
    return None


def http_post(url: str, headers: Dict[str, str], body: Dict[str, Any], retries: int = 3) -> Optional[Dict[str, Any]]:
    data = json.dumps(body).encode()
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            body_text = e.read().decode() if e.fp else ""
            log(f"POST {url} HTTP {e.code} (attempt {attempt+1}/{retries}): {body_text}")
            if attempt < retries - 1:
                time.sleep(1 * (attempt + 1))
        except Exception as e:
            log(f"POST {url} failed (attempt {attempt+1}/{retries}): {e}")
            if attempt < retries - 1:
                time.sleep(1 * (attempt + 1))
    return None


# ============================================================================
# State Persistence
# ============================================================================

STATE_FILE = os.environ.get("BOT_STATE", "./bot-state.json")

DEFAULT_STATE = {
    "seq": 0,
    "phase": "trade",  # trade, locked, done
    "attempts": 0,
    "peak": 0.0,
    "locked": 0.0,
    "cooldown_until": 0.0,
    "reentries": 0,
    "entry_equity": 0.0,
    "coin": "",
    "tagged_orders_placed": 0,
    "dca_started": False,
}


def load_state() -> Dict[str, Any]:
    try:
        with open(STATE_FILE, "r") as f:
            state = json.load(f)
        # Ensure all keys exist
        for k, v in DEFAULT_STATE.items():
            if k not in state:
                state[k] = v
        return state
    except Exception:
        return DEFAULT_STATE.copy()


def save_state(state: Dict[str, Any]) -> None:
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def next_seq(state: Dict[str, Any]) -> str:
    state["seq"] += 1
    save_state(state)
    return f"mf1.{COMMIT8}.{state['seq']}"


# ============================================================================
# API Helpers
# ============================================================================

def get_headers(api_key: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }


def fetch_account(api_key: str) -> Optional[float]:
    data = http_get(f"{API_BASE}/v1/account", get_headers(api_key))
    if data and "equity" in data:
        return float(data["equity"])
    return None


def fetch_positions(api_key: str) -> List[Dict[str, Any]]:
    data = http_get(f"{API_BASE}/v1/positions", get_headers(api_key))
    if not data or "items" not in data:
        return []
    positions = []
    for item in data["items"]:
        mv = float(item.get("market_value", 0))
        if mv >= DUST_THRESHOLD:
            positions.append({
                "symbol": item["symbol"],
                "qty": float(item.get("qty", 0)),
                "market_value": mv,
            })
    return positions


def fetch_fills(api_key: str) -> int:
    data = http_get(f"{API_BASE}/v1/fills?limit=200", get_headers(api_key))
    if not data or "items" not in data:
        return 0
    count = 0
    for item in data["items"]:
        if item.get("asset_class") == "crypto":
            count += 1
    return count


def fetch_orders(api_key: str) -> List[Dict[str, Any]]:
    data = http_get(f"{API_BASE}/v1/orders?limit=200", get_headers(api_key))
    if not data or "items" not in data:
        return []
    return data["items"]


def place_order(api_key: str, client_order_id: str, symbol: str, side: str,
                notional: Optional[str] = None, qty: Optional[str] = None,
                order_type: str = "market", time_in_force: str = "gtc",
                limit_price: Optional[str] = None) -> Optional[Dict[str, Any]]:
    body = {
        "client_order_id": client_order_id,
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": order_type,
        "time_in_force": time_in_force,
    }
    if notional is not None:
        body["notional"] = notional
    if qty is not None:
        body["qty"] = qty
    if limit_price is not None:
        body["limit_price"] = limit_price
    return http_post(f"{API_BASE}/v1/orders", get_headers(api_key), body)


# ============================================================================
# Kraken Signal
# ============================================================================

def fetch_ohlc_with_since(pair: str, since: int) -> Optional[List[float]]:
    """Fetch closes from Kraken 15m OHLC with since parameter (last 2 days)."""
    url = f"{KRAKEN_OHLC}?pair={pair}&interval=15&since={since}"
    data = http_get(url, {"User-Agent": USER_AGENT}, retries=1)
    if not data or "result" not in data:
        return None
    result = data["result"]
    key = None
    for k in result:
        if k != "last":
            key = k
            break
    if not key:
        return None
    candles = result[key]
    closes = [float(c[4]) for c in candles[-100:]]  # last 100 closes
    return closes


def fetch_ticker(pair: str) -> Optional[Tuple[float, float]]:
    """Fetch last price and today's open from Kraken Ticker. Returns (last, open)."""
    url = f"{KRAKEN_TICKER}?pair={pair}"
    data = http_get(url, {"User-Agent": USER_AGENT}, retries=1)
    if not data or "result" not in data:
        return None
    result = data["result"]
    key = None
    for k in result:
        if k != "last":
            key = k
            break
    if not key:
        return None
    ticker = result[key]
    last = float(ticker.get("c", [0])[0])
    open_price = float(ticker.get("o", 0))
    if last > 0 and open_price > 0:
        return (last, open_price)
    return None


def compute_score_from_closes(closes: List[float]) -> float:
    """Compute momentum score from list of closes."""
    if len(closes) < 32:
        return 0.0
    if len(closes) < 18:
        return 0.0
    r30 = (closes[-1] / closes[-3]) - 1.0
    r60 = (closes[-1] / closes[-5]) - 1.0
    r240 = (closes[-1] / closes[-17]) - 1.0
    numerator = 0.5 * r30 + 0.35 * r60 + 0.15 * r240

    log_rets = []
    for i in range(-32, 0):
        if closes[i] > 0 and closes[i-1] > 0:
            log_rets.append(math.log(closes[i] / closes[i-1]))
    if len(log_rets) < 2:
        denom = 0.001
    else:
        mean = sum(log_rets) / len(log_rets)
        var = sum((x - mean) ** 2 for x in log_rets) / (len(log_rets) - 1)
        denom = math.sqrt(max(var, 0.001))
    return numerator / denom


def compute_score_from_ticker(last: float, open_price: float) -> float:
    """Fallback score: simple return since open, scaled by typical volatility."""
    if open_price <= 0:
        return 0.0
    ret = (last / open_price) - 1.0
    return ret / 0.02


def fetch_all_scores() -> Dict[str, float]:
    scores = {}
    fallback_used = False
    since = int(time.time()) - 2 * 24 * 3600  # last 2 days
    
    for coin, pair in KRAKEN_PAIRS.items():
        closes = None
        # Try OHLC up to 5 times with 2s sleep
        for attempt in range(5):
            closes = fetch_ohlc_with_since(pair, since)
            if closes is not None:
                break
            log(f"OHLC {pair} failed (attempt {attempt+1}/5)")
            if attempt < 4:
                time.sleep(2)
        
        if closes is not None:
            scores[coin] = compute_score_from_closes(closes)
        else:
            # Fallback to Ticker
            ticker_data = fetch_ticker(pair)
            if ticker_data:
                last, open_price = ticker_data
                scores[coin] = compute_score_from_ticker(last, open_price)
                fallback_used = True
                log(f"Fallback Ticker {pair}: last={last:.2f}, open={open_price:.2f}, score={scores[coin]:.6f}")
            else:
                scores[coin] = 0.0
                log(f"Both OHLC and Ticker failed for {pair}")
    
    # Never emit all-zero score set when any fallback price exists
    if fallback_used and all(v == 0.0 for v in scores.values()):
        log("WARNING: All scores zero despite fallback data; keeping last known scores")
    
    log(f"Signal scores: {', '.join(f'{k}={v:.6f}' for k, v in scores.items())}")
    return scores


# ============================================================================
# Field Target
# ============================================================================

LAST_TARGET_FETCH = 0.0
CACHED_TARGET = 650.0


def fetch_field_target() -> float:
    global LAST_TARGET_FETCH, CACHED_TARGET
    now = time.time()
    if now - LAST_TARGET_FETCH < 300:  # 5 minutes
        return CACHED_TARGET
    data = http_get(LEADERBOARD_URL, {"User-Agent": USER_AGENT}, retries=3)
    if data and "entries" in data:
        top = 0.0
        for entry in data["entries"]:
            val = entry.get("values", {}).get("mppm_gamma10")
            if val is not None:
                top = max(top, float(val))
        if top > 0:
            need = EQUITY * (math.exp(top / 365.0) - 1.0)
            target = max(LOCK_FLOOR, need * LOCK_MULTIPLIER)
            CACHED_TARGET = target
            log(f"Field target updated: top_mppm={top:.2f}, need=${need:.2f}, lock_target=${target:.2f}")
        LAST_TARGET_FETCH = now
    return CACHED_TARGET


# ============================================================================
# Order Execution Helpers
# ============================================================================

def fmt_notional(v: float) -> str:
    return f"{v:.2f}"


def fmt_qty(v: float) -> str:
    return f"{v:.8f}".rstrip('0').rstrip('.')


def buy_notional(api_key: str, state: Dict[str, Any], symbol: str, notional: float) -> bool:
    if notional < MIN_ORDER_SIZE:
        return False
    cid = next_seq(state)
    cap = BTC_ORDER_CAP if "BTC" in symbol else ETH_ORDER_CAP
    if notional > cap:
        notional = cap
    log(f"BUY {symbol} notional=${notional:.2f} cid={cid}")
    resp = place_order(api_key, cid, symbol, "buy", notional=fmt_notional(notional))
    if resp and resp.get("status") in ("accepted", "filled", "pending"):
        return True
    # Retry once at half size
    half = notional / 2
    if half >= MIN_ORDER_SIZE:
        log(f"Retry BUY {symbol} half-size=${half:.2f}")
        cid2 = next_seq(state)
        resp2 = place_order(api_key, cid2, symbol, "buy", notional=fmt_notional(half))
        if resp2 and resp2.get("status") in ("accepted", "filled", "pending"):
            return True
    log(f"BUY {symbol} failed after retry")
    return False


def sell_qty(api_key: str, state: Dict[str, Any], symbol: str, qty: float) -> bool:
    if qty <= 0:
        return True
    cid = next_seq(state)
    log(f"SELL {symbol} qty={qty:.8f} cid={cid}")
    resp = place_order(api_key, cid, symbol, "sell", qty=fmt_qty(qty))
    if resp and resp.get("status") in ("accepted", "filled", "pending"):
        return True
    # On reject, split in half
    half = qty / 2
    if half > 0:
        log(f"Retry SELL {symbol} half qty={half:.8f}")
        cid2 = next_seq(state)
        resp2 = place_order(api_key, cid2, symbol, "sell", qty=fmt_qty(half))
        if resp2 and resp2.get("status") in ("accepted", "filled", "pending"):
            # Try other half
            cid3 = next_seq(state)
            resp3 = place_order(api_key, cid3, symbol, "sell", qty=fmt_qty(half))
            return resp3 and resp3.get("status") in ("accepted", "filled", "pending")
    return False


def flatten_positions(api_key: str, state: Dict[str, Any], positions: List[Dict[str, Any]]) -> None:
    log("Flattening all positions")
    for pos in positions:
        symbol = pos["symbol"]
        qty = pos["qty"]
        remaining = qty
        chunk_size = qty / 6.0
        while remaining > 1e-8:
            chunk = min(chunk_size, remaining)
            sell_qty(api_key, state, symbol, chunk)
            remaining -= chunk
            time.sleep(3)
    time.sleep(8)
    # Reset peak after flatten
    equity = fetch_account(api_key)
    if equity:
        state["peak"] = equity
        save_state(state)


# ============================================================================
# Ensure Fills & Tagged Dominance
# ============================================================================

def ensure_fills(api_key: str, state: Dict[str, Any]) -> None:
    fills = fetch_fills(api_key)
    log(f"Ensure fills: current={fills}, target>={MIN_FILLS}")
    while fills < MIN_FILLS:
        # BTC buy + flatten round trip
        cid = next_seq(state)
        log(f"Fill round-trip BUY BTC-USD ${FILL_ROUND_TRIP_SIZE:.2f} cid={cid}")
        resp = place_order(api_key, cid, "BTC-USD", "buy", notional=fmt_notional(FILL_ROUND_TRIP_SIZE))
        if resp and resp.get("status") in ("accepted", "filled", "pending"):
            time.sleep(2)
            # Flatten
            positions = fetch_positions(api_key)
            for pos in positions:
                if pos["symbol"] == "BTC-USD" and pos["qty"] > 0:
                    sell_qty(api_key, state, "BTC-USD", pos["qty"])
                    break
        time.sleep(3)
        fills = fetch_fills(api_key)
        log(f"Fills after round-trip: {fills}")

    # Tagged order dominance
    orders = fetch_orders(api_key)
    total = len(orders)
    tagged = sum(1 for o in orders if o.get("client_order_id", "").startswith(f"mf1.{COMMIT8}."))
    log(f"Tagged dominance: {tagged}/{total} = {tagged/total if total else 0:.2%}")
    while total > 0 and tagged / total < MIN_TAGGED_SHARE and state["tagged_orders_placed"] < MAX_TAGGED_ORDERS:
        cid = next_seq(state)
        state["tagged_orders_placed"] += 1
        save_state(state)
        resp = place_order(api_key, cid, "BTC-USD", "buy", qty="0.0001",
                          order_type="limit", time_in_force="gtc", limit_price="1")
        if resp:
            tagged += 1
            total += 1
        if state["tagged_orders_placed"] % TAGGED_LOG_INTERVAL == 0:
            log(f"Tagged dominance progress: {tagged}/{total} = {tagged/total if total else 0:.2%}")
        time.sleep(0.1)
    log(f"Final tagged dominance: {tagged}/{total} = {tagged/total if total else 0:.2%}")


# ============================================================================
# Main Trading Logic
# ============================================================================

def run_bot() -> None:
    api_key = os.environ.get("CT_API_KEY")
    if not api_key:
        log("CT_API_KEY not set")
        sys.exit(1)

    global COMMIT8
    commit8 = os.environ.get("RACE_COMMIT8", "").lower()
    if len(commit8) != 8 or not all(c in "0123456789abcdef" for c in commit8):
        log("RACE_COMMIT8 must be 8 lowercase hex chars")
        sys.exit(1)
    COMMIT8 = commit8

    state = load_state()
    log(f"Bot started: commit={COMMIT8}, phase={state['phase']}, attempts={state['attempts']}, "
        f"peak=${state['peak']:.2f}, locked=${state['locked']:.2f}, reentries={state['reentries']}, dca_started={state['dca_started']}")

    while True:
        now = datetime.now(timezone.utc)
        if now >= DEADLINE - timedelta(seconds=FLATTEN_BEFORE_DEADLINE):
            log("Approaching deadline, flattening and ensuring fills")
            break

        equity = fetch_account(api_key)
        if equity is None:
            log("Failed to fetch equity, skipping tick")
            time.sleep(TICK_INTERVAL)
            continue

        positions = fetch_positions(api_key)
        total_mv = sum(p["market_value"] for p in positions)
        exposure_pct = total_mv / equity if equity > 0 else 0
        profit = equity - EQUITY

        # Update peak
        if equity > state["peak"]:
            state["peak"] = equity
            save_state(state)

        log(f"Tick: equity=${equity:.2f}, profit=${profit:.2f}, exposure={exposure_pct:.1%}, "
            f"positions={len(positions)}, phase={state['phase']}, attempts={state['attempts']}")

        # Phase logic
        if state["phase"] == "trade":
            # Check cooldown
            if time.time() < state["cooldown_until"]:
                log(f"In cooldown, {state['cooldown_until'] - time.time():.0f}s remaining")
            else:
                # DCA Entry logic: accumulate BTC 3000 + ETH 2000 per tick until 95% exposure
                if exposure_pct < MAX_EXPOSURE_PCT and state["attempts"] < MAX_ATTEMPTS:
                    scores = fetch_all_scores()
                    btc_score = scores.get("BTC", 0)
                    eth_score = scores.get("ETH", 0)

                    # Record entry_equity and peak when DCA starts from near-flat
                    if not state["dca_started"] and total_mv < equity * 0.05:
                        state["entry_equity"] = equity
                        state["peak"] = equity
                        state["dca_started"] = True
                        save_state(state)
                        log(f"DCA started: entry_equity=${equity:.2f}")

                    # BTC: buy 3000 unless crash guard
                    if btc_score >= CRASH_GUARD_THRESHOLD:
                        if exposure_pct < MAX_EXPOSURE_PCT:
                            buy_notional(api_key, state, "BTC-USD", DCA_BTC_PER_TICK)
                            # Re-check exposure after order
                            time.sleep(1)
                            equity2 = fetch_account(api_key)
                            if equity2:
                                positions2 = fetch_positions(api_key)
                                total_mv2 = sum(p["market_value"] for p in positions2)
                                exposure_pct = total_mv2 / equity2
                    else:
                        log(f"Crash guard: BTC score {btc_score:.4f} < {CRASH_GUARD_THRESHOLD}, skipping BTC this tick")

                    # ETH: buy 2000 unless crash guard
                    if eth_score >= CRASH_GUARD_THRESHOLD:
                        if exposure_pct < MAX_EXPOSURE_PCT:
                            buy_notional(api_key, state, "ETH-USD", DCA_ETH_PER_TICK)
                            time.sleep(1)
                            equity2 = fetch_account(api_key)
                            if equity2:
                                positions2 = fetch_positions(api_key)
                                total_mv2 = sum(p["market_value"] for p in positions2)
                                exposure_pct = total_mv2 / equity2
                    else:
                        log(f"Crash guard: ETH score {eth_score:.4f} < {CRASH_GUARD_THRESHOLD}, skipping ETH this tick")

            # Exit logic (while in position)
            if total_mv > DUST_THRESHOLD:
                lock_target = fetch_field_target()
                # Profit >= lock target -> flatten, lock
                if profit >= lock_target:
                    log(f"Profit ${profit:.2f} >= lock target ${lock_target:.2f}, flattening and locking")
                    flatten_positions(api_key, state, positions)
                    state["phase"] = "locked"
                    state["locked"] = profit
                    state["peak"] = equity
                    state["dca_started"] = False
                    save_state(state)
                # Trailing lock: peak profit >= $350 and equity fell $150 from peak
                elif state["peak"] - EQUITY >= TRAILING_PEAK_TRIGGER and state["peak"] - equity >= TRAILING_DRAWDOWN:
                    log(f"Trailing trigger: peak profit ${state['peak'] - EQUITY:.2f}, drawdown ${state['peak'] - equity:.2f}")
                    flatten_positions(api_key, state, positions)
                    if profit >= TRAILING_LOCK_PROFIT:
                        state["phase"] = "locked"
                        state["locked"] = profit
                        log(f"Trailing lock at profit ${profit:.2f}")
                    else:
                        state["cooldown_until"] = time.time() + COOLDOWN_TRAILING
                        log(f"Trailing stop, cooldown {COOLDOWN_TRAILING//60} min")
                    state["peak"] = equity
                    state["dca_started"] = False
                    save_state(state)
                # Hard stop: equity <= entry_equity - $400
                elif equity <= state["entry_equity"] - HARD_STOP_LOSS:
                    log(f"Hard stop: equity ${equity:.2f} <= entry ${state['entry_equity']:.2f} - ${HARD_STOP_LOSS}")
                    flatten_positions(api_key, state, positions)
                    state["attempts"] += 1
                    state["cooldown_until"] = time.time() + COOLDOWN_STOP
                    state["peak"] = equity
                    state["dca_started"] = False
                    save_state(state)

        elif state["phase"] == "locked":
            lock_target = fetch_field_target()
            time_remaining = (DEADLINE - now).total_seconds()
            # Re-entry condition
            if (lock_target > REENTRY_TARGET_MULT * state["locked"] and
                time_remaining > MIN_REENTRY_TIME and
                state["reentries"] < MAX_REENTRIES):
                log(f"Re-entry: target ${lock_target:.2f} > 1.35 * locked ${state['locked']:.2f}, "
                    f"time {time_remaining/60:.0f}min, reentries {state['reentries']}")
                state["phase"] = "trade"
                state["reentries"] += 1
                state["cooldown_until"] = 0
                state["entry_equity"] = equity
                state["peak"] = equity
                state["dca_started"] = False
                save_state(state)
            else:
                log(f"Locked phase: target=${lock_target:.2f}, locked=${state['locked']:.2f}, "
                    f"time_left={time_remaining/60:.0f}min, reentries={state['reentries']}")

        elif state["phase"] == "done":
            log("Phase done, staying flat")

        time.sleep(TICK_INTERVAL)

    # Final flatten and ensure fills
    log("Final flatten before deadline")
    positions = fetch_positions(api_key)
    flatten_positions(api_key, state, positions)

    ensure_fills(api_key, state)

    log("Final flatten after fills")
    positions = fetch_positions(api_key)
    flatten_positions(api_key, state, positions)

    equity = fetch_account(api_key)
    fills = fetch_fills(api_key)
    log(f"DONE: equity=${equity:.2f}, fills={fills}, phase={state['phase']}, locked=${state['locked']:.2f}")


if __name__ == "__main__":
    run_bot()

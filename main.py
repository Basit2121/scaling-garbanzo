"""
High-risk / high-reward Binance spot bot
Strategy summary (short):
- Every 4h: pick top-3 coins by 24h % change from a predefined universe.
- For those coins: every 1 minute check:
    * RSI(14) on M5 < 30
    * Price > EMA50 on M1
    * Volume spike in last 3 candles > average volume (last 20)
- Enter market buy with position_size_pct (15% of account USDT)
- TP: +5%, SL: -3%
- Trailing to breakeven when +3% reached
"""

import time
import math
import logging
from datetime import datetime, timedelta
from collections import deque

from binance.client import Client
from binance.enums import *
import numpy as np
import json
import os

# ---------------------- USER CONFIG ----------------------
API_KEY = "API_KEY"
API_SECRET = "API_SECRET"

TEST_MODE = True  # True = don't place real orders, just simulate/log
EXCHANGE = "binance"
SYMBOLS_UNIVERSE = ["SOLUSDT","AVAXUSDT","DOGEUSDT","PEPEUSDT","SHIBUSDT",
                    "APTUSDT","OPUSDT","ARBUSDT"]

SCAN_INTERVAL_SECONDS = 4 * 60 * 60  # 4 hours scanning for top volatile coins
MONITOR_INTERVAL_SECONDS = 60  # check every minute for entry conditions
MAX_HOLD_SECONDS = 2 * 60 * 60  # max 2 hours hold
POSITION_SIZE_PCT = 0.15  # 15% of account (USDT)
MAX_TRADES_PER_DAY = 10

RSI_PERIOD = 14
EMA_PERIOD = 50
VOLUME_AVG_PERIOD = 20

TP_PCT = 0.05  # 5%
SL_PCT = 0.03  # 3%
BREAKEVEN_PCT = 0.03  # once +3% reached move stop to entry

# Logging verbosity
LOG_LEVEL = logging.DEBUG

# JSON events log (one JSON object per line)
JSON_LOG_PATH = os.path.join(os.path.dirname(__file__), "bot_events.jsonl")

# ---------------------- SETUP LOGGING ----------------------
logging.basicConfig(level=LOG_LEVEL,
                    format="%(asctime)s | %(levelname)s | %(message)s")

# ---------------------- STRUCTURED EVENT LOGGING ----------------------
def log_event(event_type, **data):
    payload = {
        "ts": datetime.utcnow().isoformat() + "Z",
        "event": event_type,
        **data,
    }
    try:
        with open(JSON_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception as e:
        logging.debug("Failed to write JSON log: %s", e)

# ---------------------- BINANCE CLIENT ----------------------
# Add request timeout to avoid hanging calls
client = Client(API_KEY, API_SECRET, {"timeout": 10})

# If you want to use testnet, uncomment & configure:
# client.API_URL = 'https://testnet.binance.vision/api'

# ---------------------- UTILITY FUNCTIONS ----------------------
def safe_div(a, b):
    return a / b if b else 0

def get_usdt_balance():
    """Return available USDT balance"""
    try:
        acct = client.get_account()
        for asset in acct['balances']:
            if asset['asset'] == 'USDT':
                return float(asset['free'])
    except Exception as e:
        logging.warning("Couldn't fetch balance (using fallback): %s", e)
    return None

def round_step(quantity, step):
    # round quantity down to the exchange step
    precision = int(round(-math.log(step, 10), 0)) if step < 1 else 0
    return float(round(math.floor(quantity * (10**precision)) / (10**precision), precision))

# ---------------------- INDICATORS ----------------------
def ema(arr, period):
    arr = np.array(arr, dtype=float)
    if len(arr) < period:
        return None
    alpha = 2 / (period + 1)
    ema_val = arr[0]
    for price in arr[1:]:
        ema_val = alpha * price + (1 - alpha) * ema_val
    return float(ema_val)

def rsi(prices, period=14):
    if len(prices) < period + 1:
        return None
    deltas = np.diff(np.array(prices, dtype=float))
    seed = deltas[:period]
    up = seed[seed >= 0].sum() / period
    down = -seed[seed < 0].sum() / period
    rs = safe_div(up, down) if down != 0 else float('inf')
    rsi_val = 100 - (100 / (1 + rs))
    prev_avg_gain = up
    prev_avg_loss = down
    for delta in deltas[period:]:
        gain = max(delta, 0)
        loss = max(-delta, 0)
        prev_avg_gain = (prev_avg_gain * (period - 1) + gain) / period
        prev_avg_loss = (prev_avg_loss * (period - 1) + loss) / period
        rs = safe_div(prev_avg_gain, prev_avg_loss) if prev_avg_loss != 0 else float('inf')
        rsi_val = 100 - (100 / (1 + rs))
    return float(rsi_val)

# ---------------------- MARKET DATA ----------------------
def fetch_klines(symbol, interval, limit=200):
    """Return list of klines; each is [openTime, open, high, low, close, volume, ...]"""
    try:
        return client.get_klines(symbol=symbol, interval=interval, limit=limit)
    except Exception as e:
        logging.error("Error fetching klines for %s: %s", symbol, e)
        return []

def get_last_candle_close_prices(symbol, interval, count):
    klines = fetch_klines(symbol, interval, limit=count+5)
    closes = [float(k[4]) for k in klines[-count:]] if klines else []
    if not closes:
        logging.debug("No closes for %s %s (requested %s)", symbol, interval, count)
    return closes

def get_last_candle_volumes(symbol, interval, count):
    klines = fetch_klines(symbol, interval, limit=count+5)
    vols = [float(k[5]) for k in klines[-count:]] if klines else []
    if not vols:
        logging.debug("No volumes for %s %s (requested %s)", symbol, interval, count)
    return vols

# ---------------------- SCAN TOP VOLATILITY ----------------------
def scan_top_volatility(universe, top_n=3):
    """Pick top-N by absolute 24h % change from the given universe.
    Tries bulk 24h ticker first, then falls back to per-symbol with small retries.
    """

    def with_retries(callable_fn, attempts=3, delay_sec=0.5, *args, **kwargs):
        last_exc = None
        for i in range(attempts):
            try:
                return callable_fn(*args, **kwargs)
            except Exception as e:
                last_exc = e
                if i < attempts - 1:
                    time.sleep(delay_sec)
        if last_exc:
            raise last_exc

    stats = []

    logging.info("Scanning top volatility for universe=%s (top_n=%s)", universe, top_n)

    # 1) Try bulk 24h tickers (fewer API calls, faster and less rate-limit risk)
    bulk = []
    try:
        try:
            bulk = with_retries(client.get_ticker, attempts=2)
        except Exception:
            # Some versions use get_ticker_24hr
            bulk = with_retries(client.get_ticker_24hr, attempts=2)
    except Exception as e:
        logging.warning("Bulk 24h ticker fetch failed, falling back to per-symbol: %s", e)

    if isinstance(bulk, list) and bulk:
        logging.debug("Using bulk 24h tickers path")
        # Filter to universe and compute stats
        symbol_to_row = {row.get('symbol'): row for row in bulk if isinstance(row, dict) and 'symbol' in row}
        for symbol in universe:
            row = symbol_to_row.get(symbol)
            if not row:
                continue
            try:
                change_pct = float(row.get('priceChangePercent'))
                volume = float(row.get('volume'))
                stats.append((symbol, change_pct, volume))
                logging.info("Vol stat %s: change=%s%% volume=%s", symbol, change_pct, volume)
            except Exception as e:
                logging.warning("Bad data in bulk for %s: %s", symbol, e)
    else:
        # 2) Fallback: per-symbol fetch with retries
        logging.debug("Using per-symbol fallback path")
        for symbol in universe:
            try:
                t = with_retries(client.get_ticker_24hr, attempts=2, symbol=symbol)
            except Exception:
                try:
                    t = with_retries(client.get_ticker, attempts=2, symbol=symbol)
                except Exception as e2:
                    logging.warning("Skipping %s: %s", symbol, e2)
                    continue
            try:
                change_pct = float(t['priceChangePercent'])
                volume = float(t['volume'])
                stats.append((symbol, change_pct, volume))
                logging.info("Vol stat %s: change=%s%% volume=%s", symbol, change_pct, volume)
            except Exception as e:
                logging.warning("Skipping %s due to parse error: %s", symbol, e)

    if not stats:
        logging.warning("No volatility stats collected for the given universe. Check connectivity, symbols, or API limits.")
        logging.info("Universe was: %s", universe)

    stats.sort(key=lambda x: abs(x[1]), reverse=True)
    chosen = [x[0] for x in stats[:top_n]]
    logging.info("Top %d volatile: %s", top_n, chosen)
    try:
        log_event(
            "scan_result",
            universe=universe,
            top_n=top_n,
            chosen=chosen,
            stats=[{"symbol": s, "change_pct": chg, "volume": vol} for s, chg, vol in stats],
        )
    except Exception:
        pass
    for sym, chg, vol in stats:
        if sym in chosen:
            logging.debug("Selected %s details: change=%s%% volume=%s", sym, chg, vol)
    return chosen

# ---------------------- ORDER HELPERS ----------------------
def calc_quantity(symbol, usdt_amount):
    """Calculate how much of symbol base asset we can buy with usdt_amount.
       Uses ticker price and step size filters from exchange info."""
    info = client.get_symbol_info(symbol)
    if not info:
        logging.error("No symbol info for %s", symbol)
        return None
    symbol_filters = {f['filterType']: f for f in info['filters']}
    price = float(client.get_symbol_ticker(symbol=symbol)['price'])
    # get lotSize step
    lot = symbol_filters.get('LOT_SIZE')
    step_size = float(lot['stepSize']) if lot else 0.000001
    qty = usdt_amount / price
    qty = round_step(qty, step_size)
    # also ensure minQty
    min_notional = symbol_filters.get('MIN_NOTIONAL')
    if min_notional:
        min_val = float(min_notional.get('minNotional', 0))
        if usdt_amount < min_val:
            logging.info("Amount below MIN_NOTIONAL for %s: %s < %s", symbol, usdt_amount, min_val)
            log_event("sizing_below_min_notional", symbol=symbol, usdt_amount=usdt_amount, min_notional=min_val)
            return None
    logging.info("Sizing %s: usdt=%s price=%s step=%s -> qty=%s", symbol, usdt_amount, price, step_size, qty)
    log_event("sizing", symbol=symbol, usdt_amount=usdt_amount, price=price, step_size=step_size, qty=qty)
    return qty

def place_market_buy(symbol, quantity):
    logging.info("Placing market BUY %s qty=%s", symbol, quantity)
    if TEST_MODE:
        logging.info("[TEST MODE] Simulated buy")
        return {"status":"TEST_FILLED","fills":[],"executedQty":str(quantity),"cummulativeQuoteQty":"0"}
    try:
        order = client.create_order(symbol=symbol, side=SIDE_BUY, type=ORDER_TYPE_MARKET, quantity=quantity)
        return order
    except Exception as e:
        logging.error("Buy failed: %s", e)
        return None

def place_market_sell(symbol, quantity):
    logging.info("Placing market SELL %s qty=%s", symbol, quantity)
    if TEST_MODE:
        logging.info("[TEST MODE] Simulated sell")
        return {"status":"TEST_FILLED","fills":[],"executedQty":str(quantity),"cummulativeQuoteQty":"0"}
    try:
        order = client.create_order(symbol=symbol, side=SIDE_SELL, type=ORDER_TYPE_MARKET, quantity=quantity)
        return order
    except Exception as e:
        logging.error("Sell failed: %s", e)
        return None

# ---------------------- TRADE MANAGEMENT ----------------------
class Position:
    def __init__(self, symbol, qty, entry_price, entry_time, usdt_invested):
        self.symbol = symbol
        self.qty = qty
        self.entry_price = entry_price
        self.entry_time = entry_time
        self.usdt_invested = usdt_invested
        self.tp_price = entry_price * (1 + TP_PCT)
        self.sl_price = entry_price * (1 - SL_PCT)
        self.active = True
        self.max_price_reached = entry_price

positions = {}  # symbol -> Position
trade_count_today = 0
day_reset = datetime.utcnow().date()

def reset_daily():
    global trade_count_today, day_reset
    if datetime.utcnow().date() != day_reset:
        trade_count_today = 0
        day_reset = datetime.utcnow().date()

# ---------------------- MAIN LOGIC ----------------------
def check_and_trade(symbols, usdt_pool):
    global trade_count_today
    reset_daily()
    for symbol in symbols:
        if trade_count_today >= MAX_TRADES_PER_DAY:
            logging.info("Reached max trades per day")
            break

        # fetch M5 closes for RSI
        closes_m5 = get_last_candle_close_prices(symbol, '5m', RSI_PERIOD + 10)
        rsi_val = rsi(closes_m5, RSI_PERIOD) if len(closes_m5) >= RSI_PERIOD+1 else None

        # fetch M1 closes for EMA50
        closes_m1 = get_last_candle_close_prices(symbol, '1m', EMA_PERIOD + 5)
        ema50 = ema(closes_m1[-EMA_PERIOD:], EMA_PERIOD) if len(closes_m1) >= EMA_PERIOD else None
        last_price = float(client.get_symbol_ticker(symbol=symbol)['price'])

        # volume spike
        vols = get_last_candle_volumes(symbol, '1m', VOLUME_AVG_PERIOD + 5)
        if len(vols) >= VOLUME_AVG_PERIOD + 3:
            avg_vol = float(np.mean(vols[-(VOLUME_AVG_PERIOD+3):-3]))
            recent_vol_sum = sum(vols[-3:])
            volume_spike = recent_vol_sum > (2 * avg_vol)  # spike threshold 2x avg of previous window
        else:
            volume_spike = False
            avg_vol = None

        recent3 = sum(vols[-3:]) if vols else None
        logging.info("Check %s: price=%s RSI(5m)=%s EMA50(1m)=%s vol_spike=%s avg_vol(prev)=%s recent3=%s",
                     symbol, last_price, rsi_val, ema50, volume_spike, avg_vol, recent3)
        log_event(
            "check",
            symbol=symbol,
            price=last_price,
            rsi=rsi_val,
            ema50=ema50,
            volume_spike=volume_spike,
            avg_vol_prev=avg_vol,
            recent3=recent3,
        )

        # Entry condition
        condition_rsi = (rsi_val is not None and rsi_val < 30)
        condition_ema = (ema50 is not None and last_price > ema50)
        condition_vol = volume_spike
        already_position = symbol in positions and positions[symbol].active

        logging.debug("Conditions %s: RSI<30=%s Price>EMA50=%s VolSpike=%s AlreadyPosition=%s",
                      symbol, condition_rsi, condition_ema, condition_vol, already_position)
        log_event(
            "conditions",
            symbol=symbol,
            rsi_lt_30=condition_rsi,
            price_gt_ema50=condition_ema,
            volume_spike=condition_vol,
            already_position=already_position,
        )

        if condition_rsi and condition_ema and condition_vol and not already_position:
            # calculate position size
            usdt_for_trade = usdt_pool * POSITION_SIZE_PCT
            qty = calc_quantity(symbol, usdt_for_trade)
            if not qty or qty <= 0:
                logging.info("Cannot calculate qty for %s with usdt %s", symbol, usdt_for_trade)
                continue

            order = place_market_buy(symbol, qty)
            if order:
                entry_price = last_price  # in real life extract executed price from order fills
                pos = Position(symbol, qty, entry_price, datetime.utcnow(), usdt_for_trade)
                positions[symbol] = pos
                trade_count_today += 1
                logging.info("Entered %s qty=%s entry=%s", symbol, qty, entry_price)
                log_event("entry", symbol=symbol, qty=qty, entry_price=entry_price, mode=("TEST" if TEST_MODE else "LIVE"))
        else:
            reasons = []
            if not condition_rsi:
                reasons.append("RSI>=30 or None")
            if not condition_ema:
                reasons.append("Price<=EMA50 or EMA None")
            if not condition_vol:
                reasons.append("No volume spike")
            if already_position:
                reasons.append("Already in position")
            logging.debug("No entry for %s: %s", symbol, ", ".join(reasons) if reasons else "unknown")
            log_event("no_entry", symbol=symbol, reasons=reasons)
        # Manage active positions: check TP/SL/Breakeven and time limit
        if symbol in positions:
            pos = positions[symbol]
            if not pos.active:
                continue
            # update market price
            ticker = client.get_symbol_ticker(symbol=symbol)
            current_price = float(ticker['price'])
            if current_price > pos.max_price_reached:
                pos.max_price_reached = current_price

            # Move stop to breakeven if price >= entry*(1+BREAKEVEN_PCT)
            if pos.max_price_reached >= pos.entry_price * (1 + BREAKEVEN_PCT):
                pos.sl_price = max(pos.sl_price, pos.entry_price)  # move SL to entry (breakeven)
                logging.info("Breakeven move %s: sl set to entry %s (max=%s)", pos.symbol, pos.entry_price, pos.max_price_reached)
                log_event("breakeven_move", symbol=pos.symbol, new_sl=pos.sl_price, max_price=pos.max_price_reached)
            # Check TP
            if current_price >= pos.tp_price:
                logging.info("TP hit for %s current=%s tp=%s", pos.symbol, current_price, pos.tp_price)
                place_market_sell(pos.symbol, pos.qty)
                pos.active = False
                log_event("exit", symbol=pos.symbol, reason="TP", price=current_price, tp=pos.tp_price, qty=pos.qty, pnl_pct=(current_price/pos.entry_price - 1))
            # Check SL
            elif current_price <= pos.sl_price:
                logging.info("SL hit for %s current=%s sl=%s", pos.symbol, current_price, pos.sl_price)
                place_market_sell(pos.symbol, pos.qty)
                pos.active = False
                log_event("exit", symbol=pos.symbol, reason="SL", price=current_price, sl=pos.sl_price, qty=pos.qty, pnl_pct=(current_price/pos.entry_price - 1))
            # Check RSI exit (if RSI on M5 > 70)
            closes_m5_for_pos = get_last_candle_close_prices(symbol, '5m', RSI_PERIOD + 10)
            rsi_now = rsi(closes_m5_for_pos, RSI_PERIOD) if len(closes_m5_for_pos) >= RSI_PERIOD+1 else None
            if rsi_now and rsi_now > 70:
                logging.info("RSI > 70 exit for %s (rsi=%s)", pos.symbol, rsi_now)
                place_market_sell(pos.symbol, pos.qty)
                pos.active = False
                log_event("exit", symbol=pos.symbol, reason="RSI", rsi=rsi_now, qty=pos.qty, price=current_price, pnl_pct=(current_price/pos.entry_price - 1))
            # Time limit
            if datetime.utcnow() - pos.entry_time > timedelta(seconds=MAX_HOLD_SECONDS):
                logging.info("Max hold time reached for %s, exiting (held %ss)", pos.symbol, int((datetime.utcnow() - pos.entry_time).total_seconds()))
                place_market_sell(pos.symbol, pos.qty)
                pos.active = False
                log_event("exit", symbol=pos.symbol, reason="TIME", held_seconds=int((datetime.utcnow() - pos.entry_time).total_seconds()), qty=pos.qty, price=current_price, pnl_pct=(current_price/pos.entry_price - 1))

# ---------------------- MAIN RUNNER ----------------------
def main():
    last_scan = datetime.utcnow() - timedelta(seconds=SCAN_INTERVAL_SECONDS + 10)
    selected_symbols = []
    # get USDT pool (either manually set or from account)
    usdt_balance = get_usdt_balance()
    if usdt_balance is None:
        # fallback: set a manual pool
        ACCOUNT_USDT = 20.0  # <-- set manually if API balance not available
        logging.warning("Using manual ACCOUNT_USDT=%s", ACCOUNT_USDT)
        usdt_balance = ACCOUNT_USDT

    # Quick connectivity & market-data sanity check
    try:
        client.ping()
        sanity = client.get_ticker(symbol='BTCUSDT')
        logging.info("Binance connectivity OK. Sanity BTCUSDT 24h change=%s%% vol=%s",
                     sanity.get('priceChangePercent'), sanity.get('volume'))
        log_event("connectivity_ok", symbol="BTCUSDT", price_change_percent=sanity.get('priceChangePercent'), volume=sanity.get('volume'))
    except Exception as e:
        logging.error("Binance connectivity/ticker check failed: %s", e)
        log_event("connectivity_error", error=str(e))

    while True:
        try:
            now = datetime.utcnow()
            # re-scan every 4 hours
            if (now - last_scan).total_seconds() >= SCAN_INTERVAL_SECONDS or not selected_symbols:
                selected_symbols = scan_top_volatility(SYMBOLS_UNIVERSE, top_n=3)
                last_scan = now

            # run monitor & trade for selected symbols
            check_and_trade(selected_symbols, usdt_balance)

            # sleep until next check
            time.sleep(MONITOR_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            logging.info("Stopping bot (keyboard interrupt).")
            break
        except Exception as e:
            logging.exception("Unexpected error in main loop: %s", e)
            time.sleep(5)

if __name__ == "__main__":
    main()

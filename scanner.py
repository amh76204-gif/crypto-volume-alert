import os
import time
import json
import logging
import requests
import math
from datetime import datetime

# ==========================================
# تنظیمات
# ==========================================

NOBITEX = "https://apiv2.nobitex.ir"
TELEGRAM_API = "https://api.telegram.org/bot"

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = "state.json"

TOP_MARKETS = 20
CANDLE_COUNT = 100
SCAN_DELAY = 1.2

PIVOT_LOOKBACK = 60
PIVOT_LEFT = 2
PIVOT_RIGHT = 2

LEVEL_MERGE_PERCENT = 0.15

MIN_TARGET_DISTANCE_PERCENT = 0.60
PRE_VOLUME_MIN = 1.3
PRE_PRESSURE_MIN = 60
MIN_SIGNAL_GAP = 1800
MIN_CANDLE_CHANGE = 0.10

OPPOSITE_SIGNAL_WINDOW = 7200
MIN_STOP_DISTANCE_PERCENT = 0.5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

session = requests.Session()
session.headers.update({
    "User-Agent": "Nobitex-Spot-Scanner/2.0"
})


# ==========================================
# ابزارهای عمومی
# ==========================================

def api_get(url, params=None, timeout=15):
    try:
        response = session.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except Exception as error:
        logging.warning("API error: %s", error)
        return None


def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("Telegram credentials missing.")
        return False
    url = TELEGRAM_API + BOT_TOKEN + "/sendMessage"
    try:
        response = session.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=20
        )
        result = response.json()
        if not result.get("ok"):
            logging.error("Telegram error: %s", result)
            return False
        return True
    except Exception as error:
        logging.error("Telegram send error: %s", error)
        return False


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return {}


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as file:
            json.dump(state, file, ensure_ascii=False, indent=2)
    except Exception as error:
        logging.error("State save error: %s", error)


def fmt_money(value):
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,.2f} USDT"


def percent_change(old, new):
    if not old:
        return 0.0
    return ((new - old) / old) * 100


def has_recent_opposite_signal(symbol, direction, state, window=OPPOSITE_SIGNAL_WINDOW):
    opposite = "SELL" if direction == "BUY" else "BUY"
    now = time.time()
    for key, ts in state.items():
        if not isinstance(ts, (int, float)):
            continue
        if key.startswith(symbol + "_") and key.endswith("_" + opposite):
            if now - ts < window:
                return True
    return False


def volume_bar(ratio):
    filled = int(round(ratio * 2))
    filled = max(1, min(10, filled))
    return "█" * filled + "░" * (10 - filled)


# ==========================================
# دریافت بازارهای USDT
# ==========================================

def get_markets():
    data = api_get(NOBITEX + "/market/stats", params={"dstCurrency": "usdt"})
    if not data or data.get("status") != "ok":
        logging.error("Cannot get market stats.")
        return []
    stats = data.get("stats", {})
    markets = []
    for symbol, info in stats.items():
        if not symbol.endswith("-usdt"):
            continue
        try:
            price = float(info.get("latest", 0))
            volume = float(info.get("volumeDst", 0))
            change = float(info.get("dayChange", 0))
            if price <= 0 or volume <= 0:
                continue
            markets.append({
                "symbol": symbol,
                "name": symbol.replace("-usdt", "").upper(),
                "price": price,
                "volume": volume,
                "day_change": change
            })
        except (ValueError, TypeError):
            continue
    markets.sort(key=lambda item: item["volume"], reverse=True)
    return markets[:TOP_MARKETS]


# ==========================================
# دریافت کندل‌ها
# ==========================================

def get_candles(symbol):
    now = int(time.time())
    start = now - (CANDLE_COUNT * 5 * 60)
    udf_symbol = symbol.replace("-", "").upper()
    data = api_get(
        NOBITEX + "/market/udf/history",
        params={
            "symbol": udf_symbol,
            "resolution": "5",
            "from": start,
            "to": now
        }
    )
    if not data or data.get("s") != "ok":
        return []
    try:
        candles = []
        for i in range(len(data["t"])):
            candles.append({
                "time": int(data["t"][i]),
                "open": float(data["o"][i]),
                "high": float(data["h"][i]),
                "low": float(data["l"][i]),
                "close": float(data["c"][i]),
                "volume": float(data["v"][i])
            })
        if len(candles) > 1:
            candles = candles[:-1]
        return candles
    except (KeyError, ValueError, TypeError, IndexError):
        logging.warning("Invalid candle data for %s", symbol)
        return []


# ==========================================
# RSI
# ==========================================

def calculate_rsi(candles, period=14):
    if len(candles) < period + 1:
        return 50.0
    closes = [c["close"] for c in candles]
    gains = []
    losses = []
    for i in range(1, len(closes)):
        difference = closes[i] - closes[i - 1]
        gains.append(max(difference, 0))
        losses.append(max(-difference, 0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


# ==========================================
# تحلیل حجم
# ==========================================

def volume_analysis(candles):
    if len(candles) < 16:
        return 0.0
    recent_volume = candles[-1]["volume"]
    previous_volumes = [c["volume"] for c in candles[-16:-1]]
    average = sum(previous_volumes) / len(previous_volumes)
    if average <= 0:
        return 0.0
    return recent_volume / average


# ==========================================
# فشار خرید و فروش
# ==========================================

def trade_pressure(symbol):
    symbol = symbol.replace("-", "").upper()
    data = api_get(NOBITEX + "/v2/trades/" + symbol, timeout=12)
    if not data:
        return None
    if isinstance(data, dict):
        trades = data.get("trades", [])
    elif isinstance(data, list):
        trades = data
    else:
        return None
    if not isinstance(trades, list) or not trades:
        return None
    buy_value = 0.0
    sell_value = 0.0
    for trade in trades:
        try:
            price = float(trade.get("price", 0))
            volume = float(trade.get("volume", 0))
            side = str(trade.get("type", trade.get("side", ""))).lower()
            value = price * volume
            if side in ("buy", "bid"):
                buy_value += value
            elif side in ("sell", "ask"):
                sell_value += value
        except (ValueError, TypeError):
            continue
    total = buy_value + sell_value
    if total <= 0:
        return None
    return {
        "buy": buy_value,
        "sell": sell_value,
        "total": total,
        "net": buy_value - sell_value,
        "buy_pressure": buy_value / total * 100,
        "sell_pressure": sell_value / total * 100
    }


def is_valid_pressure(pressure):
    if not isinstance(pressure, dict):
        return False
    required = ("buy", "sell", "total", "net", "buy_pressure", "sell_pressure")
    try:
        values = {key: float(pressure[key]) for key in required}
    except (KeyError, TypeError, ValueError):
        return False
    if not all(math.isfinite(value) for value in values.values()):
        return False
    if values["total"] <= 0:
        return False
    if values["buy"] < 0 or values["sell"] < 0:
        return False
    if not 0 <= values["buy_pressure"] <= 100:
        return False
    if not 0 <= values["sell_pressure"] <= 100:
        return False
    if abs(values["buy_pressure"] + values["sell_pressure"] - 100) > 0.1:
        return False
    return True


# ==========================================
# شناسایی حمایت و مقاومت
# ==========================================

def find_pivot_levels(candles):
    supports = []
    resistances = []
    if len(candles) < 10:
        return supports, resistances
    start = max(PIVOT_LEFT, len(candles) - PIVOT_LOOKBACK)
    end = len(candles) - PIVOT_RIGHT
    for index in range(start, end):
        current = candles[index]
        left = candles[index - PIVOT_LEFT:index]
        right = candles[index + 1:index + PIVOT_RIGHT + 1]
        low = current["low"]
        high = current["high"]
        if all(low <= item["low"] for item in left + right):
            supports.append(low)
        if all(high >= item["high"] for item in left + right):
            resistances.append(high)
    return supports, resistances


def merge_nearby_levels(levels):
    if not levels:
        return []
    levels = sorted(levels)
    result = []
    for price in levels:
        if not result:
            result.append({"price": price, "count": 1})
            continue
        previous = result[-1]["price"]
        distance = abs(percent_change(previous, price))
        if distance <= LEVEL_MERGE_PERCENT:
            count = result[-1]["count"] + 1
            result[-1]["price"] = (result[-1]["price"] * (count - 1) + price) / count
            result[-1]["count"] = count
        else:
            result.append({"price": price, "count": 1})
    return result


def get_market_levels(candles, price):
    supports, resistances = find_pivot_levels(candles)
    supports = merge_nearby_levels(supports)
    resistances = merge_nearby_levels(resistances)
    support_prices = [x["price"] for x in supports if x["price"] < price]
    resistance_prices = [x["price"] for x in resistances if x["price"] > price]
    support_prices.sort(reverse=True)
    resistance_prices.sort()
    return {
        "supports": support_prices[:3],
        "resistances": resistance_prices[:3]
    }


# ==========================================
# اهداف و حد ضرر
# ==========================================

def calculate_targets_and_stop(candles, price, direction):
    levels = get_market_levels(candles, price)
    supports = levels["supports"]
    resistances = levels["resistances"]
    targets = []

    if direction == "BUY":
        if resistances:
            targets.append({
                "price": resistances[0],
                "percent": percent_change(price, resistances[0])
            })
        for target in resistances[1:]:
            distance = percent_change(price, target)
            if distance >= MIN_TARGET_DISTANCE_PERCENT:
                targets.append({"price": target, "percent": distance})
        if supports:
            stop = supports[0] * 0.998
            stop_reason = "زیر نزدیک‌ترین حمایت"
        else:
            stop = price * 0.985
            stop_reason = "حد جایگزین ۱.۵ درصدی"
        min_stop = price * (1 - MIN_STOP_DISTANCE_PERCENT / 100)
        stop = min(stop, min_stop)
    else:
        if supports:
            targets.append({
                "price": supports[0],
                "percent": abs(percent_change(price, supports[0]))
            })
        for target in supports[1:]:
            distance = abs(percent_change(price, target))
            if distance >= MIN_TARGET_DISTANCE_PERCENT:
                targets.append({"price": target, "percent": distance})
        if resistances:
            stop = resistances[0] * 1.002
            stop_reason = "بالای نزدیک‌ترین مقاومت"
        else:
            stop = price * 1.015
            stop_reason = "حد جایگزین ۱.۵ درصدی"
        min_stop = price * (1 + MIN_STOP_DISTANCE_PERCENT / 100)
        stop = max(stop, min_stop)

    default_steps = [1.0, 2.5, 4.0]
    while len(targets) < 3:
        step = default_steps[len(targets)]
        if direction == "BUY":
            np = price * (1 + step / 100)
        else:
            np = price * (1 - step / 100)
        targets.append({"price": np, "percent": step})

    if direction == "BUY":
        targets.sort(key=lambda x: x["price"])
    else:
        targets.sort(key=lambda x: x["price"], reverse=True)

    targets = targets[:3]
    splits = [50, 30, 20]
    for i, t in enumerate(targets):
        t["position_pct"] = splits[i]

    return {
        "targets": targets,
        "stop": stop,
        "stop_reason": stop_reason,
        "supports": supports,
        "resistances": resistances
    }


def format_targets(levels, price, direction):
    targets = levels.get("targets", [])
    if not targets:
        return "🎯 اهداف معتبر پیدا نشد"
    header = "🎯 اهداف خرید پله‌ای:" if direction == "BUY" else "🎯 اهداف خروج پله‌ای:"
    lines = [header]
    for i, target in enumerate(targets, 1):
        pct = percent_change(price, target["price"])
        pos = target.get("position_pct", 0)
        bar_len = max(1, int(round(pos / 10)))
        pos_bar = "█" * bar_len + "░" * (5 - bar_len)
        lines.append(
            f"  TP{i}  {target['price']:.8g}  "
            f"({pct:+.2f}٪)  {pos_bar} {pos}٪"
        )
    return "\n".join(lines)


def rsi_interpretation(rsi):
    if rsi >= 70: return "اشباع خرید ⚠️"
    if rsi <= 30: return "اشباع فروش ⚠️"
    if rsi >= 60: return "نزدیک اشباع خرید"
    if rsi <= 40: return "نزدیک اشباع فروش"
    return "ناحیه خنثی"


# ==========================================
# خلاصه ساده
# ==========================================

def simple_summary(candles, pressure, ratio, rsi):
    if not is_valid_pressure(pressure):
        return "⚠️ داده فشار نامعتبر"
    vbar = volume_bar(ratio)
    if ratio >= 4: vtag = "⚠️ بحرانی"
    elif ratio >= 2: vtag = "⚠️ مشکوک"
    elif ratio >= 1.3: vtag = "↑ بالا"
    else: vtag = "نرمال"

    bp = pressure["buy_pressure"]
    sp = pressure["sell_pressure"]
    if bp >= 70:
        stag = "🟢 خرید قوی"
        sbar = "█" * max(1, min(10, int(round(bp / 10)))) + "░" * (10 - max(1, min(10, int(round(bp / 10)))))
    elif sp >= 70:
        stag = "🔴 فروش قوی"
        sbar = "█" * max(1, min(10, int(round(sp / 10)))) + "░" * (10 - max(1, min(10, int(round(sp / 10)))))
    elif bp > sp:
        stag = "🟢 خریداران غالب"
        sbar = "█" * max(1, min(10, int(round(bp / 10)))) + "░" * (10 - max(1, min(10, int(round(bp / 10)))))
    else:
        stag = "🔴 فروشندگان غالب"
        sbar = "█" * max(1, min(10, int(round(sp / 10)))) + "░" * (10 - max(1, min(10, int(round(sp / 10)))))

    net = pressure["net"]
    total = pressure["total"]
    fr = abs(net) / total if total > 0 else 0
    fbar = "█" * max(1, min(10, int(round(fr * 10)))) + "░" * (10 - max(1, min(10, int(round(fr * 10)))))
    ftag = f"✅ +{net:,.0f} USDT" if net > 0 else f"⚠️ {net:,.0f} USDT"

    return (
        f"📊 حجم    {vbar} {ratio:.1f}x {vtag}\n"
        f"⚖️ فشار   {sbar} {bp:.0f}/{sp:.0f} {stag}\n"
        f"💰 جریان  {fbar} {ftag}\n"
        f"📈 RSI    {rsi:.0f} ({rsi_interpretation(rsi)})"
    )


# ==========================================
# تأیید برگشت
# ==========================================

def find_confirmed_pivot(candles, rsi=None):
    if len(candles) < 15:
        return None
    recent = candles[-12:]
    current = candles[-1]
    previous = candles[-2]
    low_candle = min(recent[:-1], key=lambda x: x["low"])
    high_candle = max(recent[:-1], key=lambda x: x["high"])
    price = current["close"]
    rise = percent_change(low_candle["low"], price)
    fall = percent_change(high_candle["high"], price)
    bullish_confirmation = (
        current["close"] > current["open"]
        and current["close"] > previous["close"]
        and percent_change(current["open"], current["close"]) >= MIN_CANDLE_CHANGE
    )
    bearish_confirmation = (
        current["close"] < current["open"]
        and current["close"] < previous["close"]
        and percent_change(current["open"], current["close"]) <= -MIN_CANDLE_CHANGE
    )
    if 0.35 <= rise <= 1.5 and bullish_confirmation:
        if rsi is not None and rsi > 65:
            return None
        return "BUY"
    if -1.5 <= fall <= -0.35 and bearish_confirmation:
        if rsi is not None and rsi < 35:
            return None
        return "SELL"
    return None


# ==========================================
# تشخیص حرکت زودهنگام
# ==========================================

def detect_early_move(candles, pressure, ratio, rsi=None):
    if not is_valid_pressure(pressure):
        return None
    if ratio < PRE_VOLUME_MIN:
        return None
    current = candles[-1]
    previous = candles[-2]
    change = percent_change(previous["close"], current["close"])
    buy_pressure = pressure["buy_pressure"]
    sell_pressure = pressure["sell_pressure"]
    if (buy_pressure >= PRE_PRESSURE_MIN
        and pressure["net"] > 0
        and current["close"] > current["open"]
        and 0 < change < 2.5):
        if rsi is not None and rsi > 65:
            return None
        return {"direction": "BUY", "kind": "احتمال افزایش تقاضا"}
    if (sell_pressure >= PRE_PRESSURE_MIN
        and pressure["net"] < 0
        and current["close"] < current["open"]
        and -2.5 < change < 0):
        if rsi is not None and rsi < 35:
            return None
        return {"direction": "SELL", "kind": "احتمال افزایش عرضه"}
    return None


# ==========================================
# ساخت پیام
# ==========================================

def make_message(market, candles, pressure, ratio, rsi, direction, signal_type):
    if not is_valid_pressure(pressure):
        logging.warning("%s: invalid trade pressure; message blocked.", market["symbol"])
        return None
    price = candles[-1]["close"]
    levels = calculate_targets_and_stop(candles, price, direction)
    if direction == "BUY":
        title = "🟢 هشدار خرید"
        action = "ورود خرید"
    else:
        title = "🔴 هشدار خروج"
        action = "خروج / فروش"
    summary = simple_summary(candles, pressure, ratio, rsi)
    stop_pct = abs(percent_change(price, levels["stop"]))
    return (
        f"{title}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💎 {market['name']}/USDT\n"
        f"💵 {action}: {price:.8g}\n"
        f"📊 تغییر روزانه: {market['day_change']:+.2f}٪\n"
        f"📌 {signal_type}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{summary}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🛑 حد ضرر: {levels['stop']:.8g} ({stop_pct:.2f}٪)\n"
        f"{format_targets(levels, price, direction)}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🕐 {datetime.now().strftime('%H:%M:%S')} | تحلیل خودکار\n"
        f"⚠️ بدون تضمین سود\n"
    )


# ==========================================
# اسکن هر ارز
# ==========================================

def scan_market(market, state):
    symbol = market["symbol"]
    candles = get_candles(symbol)
    if len(candles) < 25:
        logging.info("%s: insufficient candles", symbol)
        return
    price = candles[-1]["close"]
    if price <= 0:
        return
    ratio = volume_analysis(candles)
    rsi = calculate_rsi(candles)
    pressure = trade_pressure(symbol)
    if not is_valid_pressure(pressure):
        logging.warning("%s: invalid or unavailable trade pressure; skipped.", symbol)
        return

    if abs(market["day_change"]) >= 10 and 45 <= rsi <= 55:
        logging.info("%s: RSI inconsistent with daily change, skipped.", symbol)
        return

    early = detect_early_move(candles, pressure, ratio, rsi)
    if early:
        direction = early["direction"]
        key = symbol + "_EARLY_" + direction
        if time.time() - state.get(key, 0) >= MIN_SIGNAL_GAP:
            if has_recent_opposite_signal(symbol, direction, state):
                logging.info("%s: opposite signal recently sent, skipped.", symbol)
            else:
                message = make_message(market, candles, pressure, ratio, rsi, direction, early["kind"])
                if message and send_telegram(message):
                    state[key] = time.time()

    pivot_direction = find_confirmed_pivot(candles, rsi)
    if pivot_direction:
        ok = True
        if ratio < PRE_VOLUME_MIN:
            ok = False
        if pivot_direction == "BUY" and pressure["buy_pressure"] < PRE_PRESSURE_MIN:
            ok = False
        if pivot_direction == "SELL" and pressure["sell_pressure"] < PRE_PRESSURE_MIN:
            ok = False
        if ok:
            key = symbol + "_PIVOT_" + pivot_direction
            if time.time() - state.get(key, 0) >= MIN_SIGNAL_GAP:
                if has_recent_opposite_signal(symbol, pivot_direction, state):
                    logging.info("%s: opposite signal recently sent, skipped.", symbol)
                else:
                    message = make_message(
                        market, candles, pressure, ratio, rsi,
                        pivot_direction,
                        "برگشت احتمالی با تأیید کندل و فشار معاملات"
                    )
                    if message and send_telegram(message):
                        state[key] = time.time()


# ==========================================
# اجرای اسکنر
# ==========================================

def main():
    logging.info("Scanner started.")
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing.")
        return
    state = load_state()
    markets = get_markets()
    if not markets:
        logging.error("No markets received.")
        return
    logging.info("Scanning %s USDT markets.", len(markets))
    for market in markets:
        try:
            logging.info("Scanning %s", market["symbol"])
            scan_market(market, state)
            save_state(state)
            time.sleep(SCAN_DELAY)
        except Exception:
            logging.exception("Error scanning %s", market["symbol"])
    save_state(state)
    logging.info("Scan completed.")


if __name__ == "__main__":
    main()

import os
import time
import json
import logging
import requests
from datetime import datetime, timezone

# =========================
# تنظیمات اصلی
# =========================

NOBITEX = "https://apiv2.nobitex.ir"
TELEGRAM_API = "https://api.telegram.org/bot"

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = "state.json"

TOP_MARKETS = 20
CANDLE_RESOLUTION = "5"
CANDLE_COUNT = 100
SCAN_DELAY = 1.2

PIVOT_LOOKBACK = 60
PIVOT_LEFT = 2
PIVOT_RIGHT = 2
LEVEL_MERGE_PERCENT = 0.15

PRE_VOLUME_MIN = 1.3
PRE_PRESSURE_MIN = 55
PUMP_CHANGE_MAX = 2.5

MIN_SIGNAL_GAP = 1800

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

session = requests.Session()
session.headers.update({"User-Agent": "Nobitex-Spot-Scanner/1.0"})


# =========================
# ابزارهای عمومی
# =========================

def api_get(url, params=None, timeout=15):
    try:
        response = session.get(
            url,
            params=params,
            timeout=timeout
        )
        response.raise_for_status()
        return response.json()
    except Exception as error:
        logging.warning("API error: %s", error)
        return None


def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("TELEGRAM_BOT_TOKEN یا TELEGRAM_CHAT_ID تنظیم نشده است.")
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


# =========================
# دریافت بازارها
# =========================

def get_markets():
    data = api_get(
        NOBITEX + "/market/stats",
        params={"dstCurrency": "usdt"}
    )

    if not data or data.get("status") != "ok":
        return []

    stats = data.get("stats", {})
    markets = []

    for symbol, info in stats.items():
        if not symbol.endswith("-usdt"):
            continue

        try:
            volume = float(info.get("volumeDst", 0))
            price = float(info.get("latest", 0))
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

    markets.sort(
        key=lambda item: item["volume"],
        reverse=True
    )

    return markets[:TOP_MARKETS]


# =========================
# دریافت کندل‌ها
# =========================

def get_candles(symbol):
    now = int(time.time())
    start = now - (CANDLE_COUNT * 5 * 60)

    udf_symbol = symbol.replace("-", "").upper()

    data = api_get(
        NOBITEX + "/market/udf/history",
        params={
            "symbol": udf_symbol,
            "resolution": CANDLE_RESOLUTION,
            "from": start,
            "to": now
        }
    )

    if not data or data.get("s") != "ok":
        return []

    try:
        times = data["t"]
        opens = data["o"]
        highs = data["h"]
        lows = data["l"]
        closes = data["c"]
        volumes = data["v"]

        candles = []

        for i in range(len(times)):
            candles.append({
                "time": int(times[i]),
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": float(volumes[i])
            })

        # آخرین کندل ممکن است هنوز کامل نشده باشد.
        if len(candles) > 1:
            candles = candles[:-1]

        return candles

    except (KeyError, ValueError, TypeError, IndexError):
        return []


# =========================
# محاسبه RSI
# =========================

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


# =========================
# فشار خرید و فروش
# =========================

def trade_pressure(symbol):
    """
    دریافت معاملات اخیر بازار.
    در صورت تغییر ساختار پاسخ API، فشار خرید و فروش نامشخص
    گزارش می‌شود و مقدار ساختگی تولید نمی‌شود.
    """

    data = api_get(
        NOBITEX + "/v2/trades/" + symbol,
        timeout=12
    )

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
            trade_type = str(
                trade.get("type", trade.get("side", ""))
            ).lower()

            value = price * volume

            if trade_type in ("buy", "bid"):
                buy_value += value
            elif trade_type in ("sell", "ask"):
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


# =========================
# حجم معاملات
# =========================

def volume_analysis(candles):
    if len(candles) < 15:
        return 0.0

    recent = candles[-1]["volume"]
    previous = [c["volume"] for c in candles[-15:-1]]

    average = sum(previous) / len(previous)

    if average <= 0:
        return 0.0

    return recent / average


def text_volume_chart(candles):
    if not candles:
        return "اطلاعات حجم موجود نیست."

    recent = candles[-10:]
    maximum = max(c["volume"] for c in recent)

    if maximum <= 0:
        return "اطلاعات حجم موجود نیست."

    lines = []

    for candle in recent:
        count = int((candle["volume"] / maximum) * 10)
        bar = "█" * max(1, count)
        lines.append(bar)

    return "\n".join(lines)


# =========================
# تشخیص حمایت و مقاومت
# =========================

def find_pivot_levels(candles):
    supports = []
    resistances = []

    if len(candles) < PIVOT_LEFT + PIVOT_RIGHT + 5:
        return supports, resistances

    start = max(
        PIVOT_LEFT,
        len(candles) - PIVOT_LOOKBACK
    )

    end = len(candles) - PIVOT_RIGHT

    for index in range(start, end):
        low = candles[index]["low"]
        high = candles[index]["high"]

        left = candles[index - PIVOT_LEFT:index]
        right = candles[index + 1:index + PIVOT_RIGHT + 1]

        is_pivot_low = all(
            low <= item["low"] for item in left + right
        )

        is_pivot_high = all(
            high >= item["high"] for item in left + right
        )

        if is_pivot_low and low > 0:
            supports.append({
                "price": low,
                "time": candles[index]["time"]
            })

        if is_pivot_high and high > 0:
            resistances.append({
                "price": high,
                "time": candles[index]["time"]
            })

    return supports, resistances


def merge_nearby_levels(levels):
    if not levels:
        return []

    levels = sorted(levels, key=lambda x: x["price"])
    merged = []

    for level in levels:
        price = level["price"]

        if not merged:
            merged.append({
                "price": price,
                "count": 1
            })
            continue

        previous = merged[-1]["price"]

        distance = abs(
            percent_change(previous, price)
        )

        if distance <= LEVEL_MERGE_PERCENT:
            count = merged[-1]["count"] + 1

            merged[-1]["price"] = (
                merged[-1]["price"] * (count - 1) + price
            ) / count

            merged[-1]["count"] = count
        else:
            merged.append({
                "price": price,
                "count": 1
            })

    return merged


def get_market_levels(candles, current_price):
    supports, resistances = find_pivot_levels(candles)

    supports = merge_nearby_levels(supports)
    resistances = merge_nearby_levels(resistances)

    support_prices = [
        item["price"]
        for item in supports
        if item["price"] < current_price
    ]

    resistance_prices = [
        item["price"]
        for item in resistances
        if item["price"] > current_price
    ]

    support_prices.sort(reverse=True)
    resistance_prices.sort()

    return {
        "supports": support_prices[:3],
        "resistances": resistance_prices[:3]
    }


# =========================
# حد ضرر و اهداف واقعی
# =========================

def calculate_targets_and_stop(candles, price, direction):
    levels = get_market_levels(candles, price)

    supports = levels["supports"]
    resistances = levels["resistances"]

    targets = []

    if direction == "BUY":
        for target in resistances:
            distance = percent_change(price, target)

            if distance > 0:
                targets.append({
                    "price": target,
                    "percent": distance
                })

        if supports:
            stop = supports[0] * 0.998
            stop_reason = "زیر نزدیک‌ترین حمایت"
        else:
            stop = price * 0.985
            stop_reason = "حد ضرر جایگزین ۱.۵ درصدی"

    else:
        for target in supports:
            distance = percent_change(price, target)

            if distance < 0:
                targets.append({
                    "price": target,
                    "percent": abs(distance)
                })

        if resistances:
            stop = resistances[0] * 1.002
            stop_reason = "بالای نزدیک‌ترین مقاومت"
        else:
            stop = price * 1.015
            stop_reason = "حد ضرر جایگزین ۱.۵ درصدی"

    return {
        "targets": targets[:3],
        "stop": stop,
        "stop_reason": stop_reason,
        "supports": supports,
        "resistances": resistances
    }


def levels_text(info, direction):
    lines = []

    if info["supports"]:
        lines.append(
            "حمایت‌ها: " +
            " | ".join(
                f"{x:.8g}" for x in info["supports"]
            )
        )

    if info["resistances"]:
        lines.append(
            "مقاومت‌ها: " +
            " | ".join(
                f"{x:.8g}" for x in info["resistances"]
            )
        )

    if direction == "BUY":
        lines.append("🎯 اهداف خرید بر اساس مقاومت‌های واقعی:")
    else:
        lines.append("🎯 اهداف خروج بر اساس حمایت‌های واقعی:")

    if info["targets"]:
        for index, target in enumerate(info["targets"], 1):
            lines.append(
                f"هدف {index}: {target['price']:.8g} "
                f"({target['percent']:.2f}٪)"
            )
    else:
        lines.append(
            "سطح معتبر برای هدف‌گذاری پیدا نشد؛ "
            "هدف ساختگی نمایش داده نمی‌شود."
        )

    lines.append(
        f"🛑 حد ضرر: {info['stop']:.8g}"
    )
    lines.append(
        f"مبنای حد ضرر: {info['stop_reason']}"
    )

    return "\n".join(lines)


# =========================
# تشخیص کف و سقف کوتاه‌مدت
# =========================

def find_latest_pivot(candles):
    if len(candles) < 10:
        return None

    recent = candles[-12:]

    low_candle = min(recent, key=lambda x: x["low"])
    high_candle = max(recent, key=lambda x: x["high"])

    current = candles[-1]
    price = current["close"]

    rise = percent_change(low_candle["low"], price)
    fall = percent_change(high_candle["high"], price)

    if (
        0.35 <= rise <= 1.5
        and current["close"] > current["open"]
    ):
        return {
            "direction": "BUY",
            "pivot": low_candle["low"]
        }

    if (
        -1.5 <= fall <= -0.35
        and current["close"] < current["open"]
    ):
        return {
            "direction": "SELL",
            "pivot": high_candle["high"]
        }

    return None


# =========================
# تشخیص حرکت زودهنگام
# =========================

def detect_early_move(
    candles,
    pressure,
    ratio,
    change
):
    if pressure is None:
        return None

    buy_pressure = pressure["buy_pressure"]
    sell_pressure = pressure["sell_pressure"]
    net = pressure["net"]

    if (
        ratio >= PRE_VOLUME_MIN
        and buy_pressure >= PRE_PRESSURE_MIN
        and net > 0
        and -1.0 < change < PUMP_CHANGE_MAX
    ):
        return {
            "direction": "BUY",
            "kind": "احتمال ورود پول و رشد"
        }

    if (
        ratio >= PRE_VOLUME_MIN
        and sell_pressure >= PRE_PRESSURE_MIN
        and net < 0
        and -PUMP_CHANGE_MAX < change < 1.0
    ):
        return {
            "direction": "SELL",
            "kind": "احتمال افزایش فشار فروش"
        }

    return None


# =========================
# ساخت پیام تلگرام
# =========================

def make_message(
    market,
    candles,
    pressure,
    ratio,
    rsi,
    direction,
    signal_type
):
    price = market["price"]
    levels = calculate_targets_and_stop(
        candles,
        price,
        direction
    )

    if direction == "BUY":
        title = "🟢 سیگنال بررسی خرید"
        explanation = "احتمال برگشت یا افزایش تقاضا"
    else:
        title = "🔴 هشدار خروج / کاهش ریسک"
        explanation = "احتمال ضعف قیمت یا افزایش عرضه"

    if pressure:
        pressure_text = (
            f"قدرت خریداران: {pressure['buy_pressure']:.1f}٪\n"
            f"قدرت فروشندگان: {pressure['sell_pressure']:.1f}٪\n"
            f"ارزش خرید: {fmt_money(pressure['buy'])}\n"
            f"ارزش فروش: {fmt_money(pressure['sell'])}\n"
            f"جریان خالص پول: {fmt_money(pressure['net'])}"
        )
    else:
        pressure_text = (
            "قدرت خریدار و فروشنده: نامشخص "
            "(داده معاملات دریافت نشد)"
        )

    message = (
        f"{title}\n"
        f"━━━━━━━━━━━━━━\n"
        f"ارز: {market['name']}/USDT\n"
        f"قیمت: {price:.8g}\n"
        f"تغییر روزانه: {market['day_change']:.2f}٪\n"
        f"نوع هشدار: {signal_type}\n"
        f"تحلیل: {explanation}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📊 حجم معاملات:\n"
        f"حجم نسبت به میانگین: {ratio:.2f} برابر\n"
        f"{text_volume_chart(candles)}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📈 قدرت بازار:\n"
        f"{pressure_text}\n"
        f"RSI: {rsi:.1f}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📍 حمایت و مقاومت:\n"
        f"{levels_text(levels, direction)}\n"
        f"━━━━━━━━━━━━━━\n"
        f"⏱ زمان: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"⚠️ این پیام تحلیل خودکار است، نه توصیه قطعی خرید یا فروش."
    )

    return message


# =========================
# بررسی هر بازار
# =========================

def scan_market(market, state):
    symbol = market["symbol"]

    candles = get_candles(symbol)

    if len(candles) < 25:
        logging.info("%s: کندل کافی نیست.", symbol)
        return

    price = candles[-1]["close"]

    if price <= 0:
        return

    ratio = volume_analysis(candles)
    rsi = calculate_rsi(candles)

    pressure = trade_pressure(symbol)

    change = percent_change(
        candles[-2]["close"],
        candles[-1]["close"]
    )

    signal = detect_early_move(
        candles,
        pressure,
        ratio,
        change
    )

    pivot = find_latest_pivot(candles)

    # هشدار حرکت زودهنگام
    if signal:
        direction = signal["direction"]
        key = symbol + "_EARLY_" + direction

        last_time = state.get(key, 0)

        if time.time() - last_time >= MIN_SIGNAL_GAP:
            message = make_message(
                market,
                candles,
                pressure,
                ratio,
                rsi,
                direction,
                signal["kind"]
            )

            if send_telegram(message):
                state[key] = time.time()

    # هشدار برگشت از کف یا سقف
    if pivot:
        direction = pivot["direction"]
        key = symbol + "_PIVOT_" + direction

        last_time = state.get(key, 0)

        if time.time() - last_time >= MIN_SIGNAL_GAP:
            message = make_message(
                market,
                candles,
                pressure,
                ratio,
                rsi,
                direction,
                "برگشت احتمالی از کف یا سقف کوتاه‌مدت"
            )

            if send_telegram(message):
                state[key] = time.time()


# =========================
# اجرای اسکنر
# =========================

def main():
    logging.info("Nobitex scanner started.")

    if not BOT_TOKEN or not CHAT_ID:
        logging.error(
            "توکن تلگرام یا شناسه چت در متغیرهای محیطی موجود نیست."
        )
        return

    state = load_state()

    markets = get_markets()

    if not markets:
        logging.error("بازارها دریافت نشدند.")
        return

    logging.info(
        "Scanning %s USDT markets.",
        len(markets)
    )

    for market in markets:
        try:
            logging.info(
                "Scanning %s",
                market["symbol"]
            )

            scan_market(market, state)
            save_state(state)

            time.sleep(SCAN_DELAY)

        except Exception:
            logging.exception(
                "Error scanning %s",
                market.get("symbol", "unknown")
            )

    save_state(state)

    logging.info("Scan completed.")


if __name__ == "__main__":
    main()

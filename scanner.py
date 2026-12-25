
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
            json.dump(
                state,
                file,
                ensure_ascii=False,
                indent=2
            )
    except Exception as error:
        logging.error("State save error: %s", error)


def fmt_money(value):
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,.2f} USDT"


def percent_change(old, new):
    if not old:
        return 0.0

    return ((new - old) / old) * 100


# ==========================================
# دریافت بازارهای USDT
# ==========================================

def get_markets():
    data = api_get(
        NOBITEX + "/market/stats",
        params={"dstCurrency": "usdt"}
    )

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

    markets.sort(
        key=lambda item: item["volume"],
        reverse=True
    )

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

        # حذف کندل ناتمام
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

    previous_volumes = [
        c["volume"] for c in candles[-16:-1]
    ]

    average = sum(previous_volumes) / len(previous_volumes)

    if average <= 0:
        return 0.0

    return recent_volume / average


def text_volume_chart(candles):
    recent = candles[-10:]

    if not recent:
        return "اطلاعات حجم موجود نیست."

    maximum = max(c["volume"] for c in recent)

    if maximum <= 0:
        return "اطلاعات حجم موجود نیست."

    lines = []

    for candle in recent:
        count = int(
            candle["volume"] / maximum * 10
        )

        lines.append("█" * max(1, count))

    return "\n".join(lines)


# ==========================================
# فشار خرید و فروش
# ==========================================

def trade_pressure(symbol):
    # اصلاح نماد برای API معاملات نوبیتکس
    symbol = symbol.replace("-", "").upper()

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

            side = str(
                trade.get("type", trade.get("side", ""))
            ).lower()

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


# ==========================================
# اعتبارسنجی فشار معاملات
# ==========================================

def is_valid_pressure(pressure):
    if not isinstance(pressure, dict):
        return False

    required = (
        "buy",
        "sell",
        "total",
        "net",
        "buy_pressure",
        "sell_pressure"
    )

    try:
        values = {
            key: float(pressure[key])
            for key in required
        }
    except (KeyError, TypeError, ValueError):
        return False

    if not all(
        math.isfinite(value)
        for value in values.values()
    ):
        return False

    if values["total"] <= 0:
        return False

    if values["buy"] < 0 or values["sell"] < 0:
        return False

    if not 0 <= values["buy_pressure"] <= 100:
        return False

    if not 0 <= values["sell_pressure"] <= 100:
        return False

    if abs(
        values["buy_pressure"] +
        values["sell_pressure"] - 100
    ) > 0.1:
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

    start = max(
        PIVOT_LEFT,
        len(candles) - PIVOT_LOOKBACK
    )

    end = len(candles) - PIVOT_RIGHT

    for index in range(start, end):
        current = candles[index]

        left = candles[index - PIVOT_LEFT:index]
        right = candles[index + 1:index + PIVOT_RIGHT + 1]

        low = current["low"]
        high = current["high"]

        if all(
            low <= item["low"]
            for item in left + right
        ):
            supports.append(low)

        if all(
            high >= item["high"]
            for item in left + right
        ):
            resistances.append(high)

    return supports, resistances


def merge_nearby_levels(levels):
    if not levels:
        return []

    levels = sorted(levels)
    result = []

    for price in levels:
        if not result:
            result.append({
                "price": price,
                "count": 1
            })
            continue

        previous = result[-1]["price"]

        distance = abs(
            percent_change(previous, price)
        )

        if distance <= LEVEL_MERGE_PERCENT:
            count = result[-1]["count"] + 1

            result[-1]["price"] = (
                result[-1]["price"] * (count - 1) + price
            ) / count

            result[-1]["count"] = count

        else:
            result.append({
                "price": price,
                "count": 1
            })

    return result


def get_market_levels(candles, price):
    supports, resistances = find_pivot_levels(candles)

    supports = merge_nearby_levels(supports)
    resistances = merge_nearby_levels(resistances)

    support_prices = [
        x["price"]
        for x in supports
        if x["price"] < price
    ]

    resistance_prices = [
        x["price"]
        for x in resistances
        if x["price"] > price
    ]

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

        for target in resistances:
            distance = percent_change(price, target)

            if distance >= MIN_TARGET_DISTANCE_PERCENT:
                targets.append({
                    "price": target,
                    "percent": distance
                })

        if supports:
            stop = supports[0] * 0.998
            stop_reason = "زیر نزدیک‌ترین حمایت"

        else:
            stop = price * 0.985
            stop_reason = "حد جایگزین ۱.۵ درصدی"

    else:

        for target in supports:
            distance = abs(percent_change(price, target))

            if distance >= MIN_TARGET_DISTANCE_PERCENT:
                targets.append({
                    "price": target,
                    "percent": distance
                })

        if resistances:
            stop = resistances[0] * 1.002
            stop_reason = "بالای نزدیک‌ترین مقاومت"

        else:
            stop = price * 1.015
            stop_reason = "حد جایگزین ۱.۵ درصدی"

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
        lines.append("🎯 اهداف خرید بر اساس مقاومت‌ها:")
    else:
        lines.append("🎯 اهداف خروج بر اساس حمایت‌ها:")

    if info["targets"]:
        for index, target in enumerate(info["targets"], 1):
            lines.append(
                f"هدف {index}: {target['price']:.8g} "
                f"({target['percent']:.2f}٪)"
            )
    else:
        lines.append(
            "هدف معتبر با فاصله کافی پیدا نشد."
        )

    lines.append(
        f"🛑 حد ضرر: {info['stop']:.8g}"
    )

    lines.append(
        f"مبنای حد ضرر: {info['stop_reason']}"
    )

    return "\n".join(lines)


# ==========================================
# تأیید برگشت از سقف یا کف
# ==========================================

def find_confirmed_pivot(candles):
    if len(candles) < 15:
        return None

    recent = candles[-12:]

    current = candles[-1]
    previous = candles[-2]

    low_candle = min(
        recent[:-1],
        key=lambda x: x["low"]
    )

    high_candle = max(
        recent[:-1],
        key=lambda x: x["high"]
    )

    price = current["close"]

    rise = percent_change(
        low_candle["low"],
        price
    )

    fall = percent_change(
        high_candle["high"],
        price
    )

    bullish_confirmation = (
        current["close"] > current["open"]
        and current["close"] > previous["close"]
        and percent_change(
            current["open"],
            current["close"]
        ) >= MIN_CANDLE_CHANGE
    )

    bearish_confirmation = (
        current["close"] < current["open"]
        and current["close"] < previous["close"]
        and percent_change(
            current["open"],
            current["close"]
        ) <= -MIN_CANDLE_CHANGE
    )

    if (
        0.35 <= rise <= 1.5
        and bullish_confirmation
    ):
        return "BUY"

    if (
        -1.5 <= fall <= -0.35
        and bearish_confirmation
    ):
        return "SELL"

    return None


# ==========================================
# تشخیص حرکت زودهنگام
# ==========================================

def detect_early_move(candles, pressure, ratio):
    if not is_valid_pressure(pressure):
        return None

    if ratio < PRE_VOLUME_MIN:
        return None

    current = candles[-1]
    previous = candles[-2]

    change = percent_change(
        previous["close"],
        current["close"]
    )

    buy_pressure = pressure["buy_pressure"]
    sell_pressure = pressure["sell_pressure"]

    if (
        buy_pressure >= PRE_PRESSURE_MIN
        and pressure["net"] > 0
        and current["close"] > current["open"]
        and change > 0
        and change < 2.5
    ):
        return {
            "direction": "BUY",
            "kind": "احتمال افزایش تقاضا"
        }

    if (
        sell_pressure >= PRE_PRESSURE_MIN
        and pressure["net"] < 0
        and current["close"] < current["open"]
        and change < 0
        and change > -2.5
    ):
        return {
            "direction": "SELL",
            "kind": "احتمال افزایش عرضه"
        }

    return None


# ==========================================
# ساخت پیام
# ==========================================

def make_message(
    market,
    candles,
    pressure,
    ratio,
    rsi,
    direction,
    signal_type
):
    if not is_valid_pressure(pressure):
        logging.warning(
            "%s: invalid trade pressure; message blocked.",
            market["symbol"]
        )
        return None

    price = candles[-1]["close"]

    levels = calculate_targets_and_stop(
        candles,
        price,
        direction
    )

    if direction == "BUY":
        title = "🟢 هشدار بررسی خرید"
        explanation = "احتمال افزایش تقاضا یا برگشت صعودی"

    else:
        title = "🔴 هشدار بررسی خروج"
        explanation = "احتمال افزایش عرضه یا برگشت نزولی"

    pressure_text = (
        f"قدرت خریداران: {pressure['buy_pressure']:.1f}٪\n"
        f"قدرت فروشندگان: {pressure['sell_pressure']:.1f}٪\n"
        f"ارزش خرید: {fmt_money(pressure['buy'])}\n"
        f"ارزش فروش: {fmt_money(pressure['sell'])}\n"
        f"جریان خالص پول: {fmt_money(pressure['net'])}"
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
        f"نسبت حجم به میانگین: {ratio:.2f} برابر\n"
        f"{text_volume_chart(candles)}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📈 قدرت بازار:\n"
        f"{pressure_text}\n"
        f"RSI: {rsi:.1f}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📍 حمایت و مقاومت:\n"
        f"{levels_text(levels, direction)}\n"
        f"━━━━━━━━━━━━━━\n"
        f"زمان: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"⚠️ تحلیل خودکار است و تضمین سود ندارد."
    )

    return message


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
        logging.warning(
            "%s: invalid or unavailable trade pressure; signals skipped.",
            symbol
        )
        return

    # هشدار حرکت زودهنگام
    early = detect_early_move(
        candles,
        pressure,
        ratio
    )

    if early:
        direction = early["direction"]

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
                early["kind"]
            )

            if message and send_telegram(message):
                state[key] = time.time()

    # هشدار برگشت تأییدشده
    pivot_direction = find_confirmed_pivot(candles)

    if pivot_direction:
        if ratio < PRE_VOLUME_MIN:
            return

        if pivot_direction == "BUY":
            if pressure["buy_pressure"] < PRE_PRESSURE_MIN:
                return
        else:
            if pressure["sell_pressure"] < PRE_PRESSURE_MIN:
                return

        key = symbol + "_PIVOT_" + pivot_direction

        last_time = state.get(key, 0)

        if time.time() - last_time >= MIN_SIGNAL_GAP:
            message = make_message(
                market,
                candles,
                pressure,
                ratio,
                rsi,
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
        logging.error(
            "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing."
        )
        return

    state = load_state()

    markets = get_markets()

    if not markets:
        logging.error("No markets received.")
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
                market["symbol"]
            )

    save_state(state)

    logging.info("Scan completed.")


if __name__ == "__main__":
    main()

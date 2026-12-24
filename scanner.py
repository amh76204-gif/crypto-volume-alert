
import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

# ==================================================
# NOBITEX CRYPTO ADVISOR
# TOP 20 MARKETS
# Short-term + Medium-term
# Alert only - NO automatic trading
# ==================================================

NOBITEX = "https://apiv2.nobitex.ir"
TELEGRAM_API = "https://api.telegram.org"
STATE_FILE = "state.json"

IRAN = ZoneInfo("Asia/Tehran")

MAX_MARKETS = 20

SHORT_TFS = {
    "5": "۵ دقیقه",
    "15": "۱۵ دقیقه",
    "30": "۳۰ دقیقه",
}

MEDIUM_TFS = {
    "60": "۱ ساعت",
    "240": "۴ ساعت",
    "D": "روزانه",
}

CANDLE_COUNT = 150
MIN_REQUEST_INTERVAL = 1.05
REQUEST_TIMEOUT = 25
MIN_CANDLE_COUNT = 70

STOP_ATR = 1.5
TARGET_ATR = [1.5, 3.0, 4.5]

MIN_TURNOVER_USDT = 0

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

_last_request = 0.0


# ==================================================
# HTTP
# ==================================================

def get_json(url):
    global _last_request

    for attempt in range(4):
        wait = MIN_REQUEST_INTERVAL - (
            time.monotonic() - _last_request
        )

        if wait > 0:
            time.sleep(wait)

        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Nobitex-Crypto-Advisor/1.0"
            }
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=REQUEST_TIMEOUT
            ) as response:
                raw = response.read().decode("utf-8")
                _last_request = time.monotonic()
                return json.loads(raw)

        except Exception:
            _last_request = time.monotonic()

            if attempt == 3:
                raise

            time.sleep(2 ** attempt)

    raise RuntimeError("API request failed")


def send_telegram(message):
    url = (
        f"{TELEGRAM_API}/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
    }).encode()

    request = urllib.request.Request(
        url,
        data=payload
    )

    with urllib.request.urlopen(
        request,
        timeout=REQUEST_TIMEOUT
    ) as response:
        result = json.loads(
            response.read().decode("utf-8")
        )

    if not result.get("ok"):
        raise RuntimeError(
            f"Telegram message failed: {result}"
        )


# ==================================================
# STATE
# ==================================================

def load_state():
    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:
            data = json.load(file)

            return data if isinstance(data, dict) else {}

    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state):
    temp_file = STATE_FILE + ".tmp"

    with open(
        temp_file,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temp_file, STATE_FILE)


def iran_time():
    return datetime.now(
        IRAN
    ).strftime("%Y/%m/%d - %H:%M:%S")


# ==================================================
# INDICATORS
# ==================================================

def ema(values, period):
    if len(values) < period:
        return None

    alpha = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = (
            value * alpha
            + result * (1 - alpha)
        )

    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period

    if avg_loss == 0:
        return 100.0

    if avg_gain == 0:
        return 0.0

    rs = avg_gain / avg_loss

    return 100 - (100 / (1 + rs))


def macd(values):
    if len(values) < 35:
        return None

    macd_values = []

    for i in range(26, len(values) + 1):
        part = values[:i]

        fast = ema(part, 12)
        slow = ema(part, 26)

        if fast is None or slow is None:
            continue

        macd_values.append(fast - slow)

    if len(macd_values) < 9:
        return None

    signal_line = ema(macd_values, 9)

    if signal_line is None:
        return None

    macd_line = macd_values[-1]

    return (
        macd_line,
        signal_line,
        macd_line - signal_line
    )


def atr(highs, lows, closes, period=14):
    if len(closes) < period + 1:
        return None

    ranges = []

    for i in range(1, len(closes)):
        ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))

    return sum(ranges[-period:]) / period


# ==================================================
# MARKET DATA
# ==================================================

def get_candles(symbol, resolution):
    params = urllib.parse.urlencode({
        "symbol": symbol,
        "resolution": resolution,
        "to": int(time.time()),
        "countback": CANDLE_COUNT,
    })

    data = get_json(
        NOBITEX + "/market/udf/history?" + params
    )

    if data.get("s") != "ok":
        print(
            f"No candle data: {symbol} "
            f"{resolution}: "
            f"{data.get('errmsg', data.get('s'))}"
        )
        return None

    keys = ("t", "o", "h", "l", "c", "v")
    arrays = [data.get(key, []) for key in keys]

    if not arrays or not arrays[0]:
        return None

    if not all(
        len(array) == len(arrays[0])
        for array in arrays
    ):
        return None

    try:
        result = {
            "times": [int(x) for x in arrays[0]],
            "opens": [float(x) for x in arrays[1]],
            "highs": [float(x) for x in arrays[2]],
            "lows": [float(x) for x in arrays[3]],
            "closes": [float(x) for x in arrays[4]],
            "volumes": [float(x) for x in arrays[5]],
        }
    except (ValueError, TypeError):
        return None

    durations = {
        "5": 300,
        "15": 900,
        "30": 1800,
        "60": 3600,
        "240": 14400,
        "D": 86400,
    }

    duration = durations.get(resolution)

    if duration is None:
        return None

    now = int(time.time())

    # Remove only the currently forming candle.
    while (
        result["times"]
        and result["times"][-1] + duration > now
    ):
        for key in result:
            result[key].pop()

    if len(result["times"]) < MIN_CANDLE_COUNT:
        return None

    for key in ("opens", "highs", "lows", "closes"):
        if not all(
            value > 0 and value == value
            for value in result[key]
        ):
            return None

    if not all(
        high >= low
        for high, low in zip(
            result["highs"],
            result["lows"]
        )
    ):
        return None

    return result


def get_markets():
    data = get_json(
        NOBITEX + "/market/stats"
    )

    if data.get("status") != "ok":
        raise RuntimeError(
            "Nobitex market stats unavailable"
        )

    markets = data.get("stats", {})
    usdt = markets.get("usdt-rls")

    if not usdt:
        raise RuntimeError(
            "USDT/RLS price unavailable"
        )

    usdt_price = float(
        usdt.get("latest", 0)
    )

    if usdt_price <= 0:
        raise RuntimeError("Invalid USDT price")

    candidates = []

    for pair, item in markets.items():
        if not (
            pair.endswith("-rls")
            or pair.endswith("-usdt")
        ):
            continue

        try:
            if item.get("isClosed") is True:
                continue

            latest = float(item.get("latest", 0))
            turnover = float(item.get("volumeDst", 0))

            if latest <= 0 or turnover <= 0:
                continue

            quote = pair.split("-")[-1]

            if quote == "rls":
                turnover_usdt = turnover / usdt_price
            else:
                turnover_usdt = turnover

            if turnover_usdt < MIN_TURNOVER_USDT:
                continue

            coin = pair.split("-")[0].upper()

            symbol = coin + (
                "IRT" if quote == "rls"
                else "USDT"
            )

            candidates.append({
                "pair": pair,
                "coin": coin,
                "symbol": symbol,
                "quote": quote.upper(),
                "turnover": turnover_usdt,
            })

        except (
            ValueError,
            TypeError,
            IndexError
        ):
            continue

    candidates.sort(
        key=lambda item: item["turnover"],
        reverse=True
    )

    # Only the 20 highest-turnover markets.
    candidates = candidates[:MAX_MARKETS]

    return candidates, usdt_price


# ==================================================
# TECHNICAL ANALYSIS
# ==================================================

def analyze_timeframe(symbol, resolution):
    candles = get_candles(symbol, resolution)

    if not candles:
        return None

    closes = candles["closes"]
    highs = candles["highs"]
    lows = candles["lows"]

    last = closes[-1]

    ema9 = ema(closes, 9)
    ema21 = ema(closes, 21)
    rsi14 = rsi(closes, 14)
    macd_result = macd(closes)
    atr14 = atr(highs, lows, closes)

    if any(x is None for x in (
        ema9, ema21, rsi14, macd_result, atr14
    )):
        return None

    if atr14 <= 0 or last <= 0:
        return None

    macd_line, signal_line, histogram = macd_result

    buy_score = 0
    sell_score = 0

    if ema9 > ema21:
        buy_score += 1
    elif ema9 < ema21:
        sell_score += 1

    if last > ema21:
        buy_score += 1
    elif last < ema21:
        sell_score += 1

    if histogram > 0:
        buy_score += 1
    elif histogram < 0:
        sell_score += 1

    if 50 <= rsi14 <= 70:
        buy_score += 1
    elif 30 <= rsi14 < 50:
        sell_score += 1

    return {
        "time": candles["times"][-1],
        "close": last,
        "ema9": ema9,
        "ema21": ema21,
        "rsi": rsi14,
        "macd": histogram,
        "atr": atr14,
        "support": min(lows[-30:]),
        "resistance": max(highs[-30:]),
        "buy_score": buy_score,
        "sell_score": sell_score,
    }


def analyze_group(symbol, timeframes):
    results = {}

    for resolution, label in timeframes.items():
        try:
            result = analyze_timeframe(
                symbol,
                resolution
            )

            if result is None:
                return None

            results[resolution] = {
                "label": label,
                **result,
            }

        except Exception as error:
            print(
                f"Timeframe failed: {symbol} "
                f"{resolution}: {error}"
            )
            return None

    buy_votes = sum(
        1 for item in results.values()
        if (
            item["buy_score"] >= 3
            and item["buy_score"] > item["sell_score"]
        )
    )

    sell_votes = sum(
        1 for item in results.values()
        if (
            item["sell_score"] >= 3
            and item["sell_score"] > item["buy_score"]
        )
    )

    if buy_votes >= 2 and sell_votes == 0:
        direction = "BUY"
    elif sell_votes >= 2 and buy_votes == 0:
        direction = "SELL"
    else:
        direction = "NONE"

    return {
        "direction": direction,
        "buy_votes": buy_votes,
        "sell_votes": sell_votes,
        "results": results,
    }


# ==================================================
# MESSAGE
# ==================================================

def display_price(value, quote):
    if quote == "RLS":
        return f"{value / 10:,.0f} تومان"

    return f"{value:,.6f} تتر"


def build_message(market, group, title):
    direction = group["direction"]
    results = group["results"]

    primary_key = (
        "5" if title == "کوتاه‌مدت"
        else "60"
    )

    primary = results[primary_key]

    entry = primary["close"]
    atr_value = primary["atr"]

    if direction == "BUY":
        label = "🟢 خرید احتمالی؛ تأیید چند تایم‌فریم"
        stop = entry - STOP_ATR * atr_value
        targets = [
            entry + factor * atr_value
            for factor in TARGET_ATR
        ]
    else:
        label = "🔴 فروش احتمالی؛ تأیید چند تایم‌فریم"
        stop = entry + STOP_ATR * atr_value
        targets = [
            entry - factor * atr_value
            for factor in TARGET_ATR
        ]

    lines = [
        f"🚨 نبض کریپتو | {market['coin']}",
        f"📊 سبک تحلیل: {title}",
        "",
        f"📌 نتیجه: {label}",
        f"💰 قیمت مرجع: {display_price(entry, market['quote'])}",
        "",
        "📈 بررسی تایم‌فریم‌ها:",
    ]

    for item in results.values():
        score = (
            item["buy_score"]
            if direction == "BUY"
            else item["sell_score"]
        )

        lines.append(
            f"• {item['label']}: "
            f"امتیاز {score}/4 | "
            f"RSI {item['rsi']:.1f}"
        )

    lines.extend([
        "",
        f"📍 حمایت تقریبی: {display_price(primary['support'], market['quote'])}",
        f"📍 مقاومت تقریبی: {display_price(primary['resistance'], market['quote'])}",
        "",
        f"🎯 هدف اول: {display_price(targets[0], market['quote'])}",
        f"🎯 هدف دوم: {display_price(targets[1], market['quote'])}",
        f"🎯 هدف سوم: {display_price(targets[2], market['quote'])}",
        f"🛑 حد ضرر تحلیلی: {display_price(stop, market['quote'])}",
        "",
        f"🕒 زمان ایران: {iran_time()}",
        "",
        "⚠️ این پیام تحلیل است، نه دستور معامله.",
        "⚠️ اهداف و حد ضرر تضمین اجرا یا سود نیستند.",
    ])

    return "\n".join(lines)


# ==================================================
# SCAN TOP 20 MARKETS
# ==================================================

def scan(state):
    markets, usdt_price = get_markets()

    total = len(markets)

    if total == 0:
        print("No eligible active markets found.")
        return

    print(f"Markets selected: {total}")
    print("Scanning TOP 20 markets...")

    checked = 0
    failed = 0
    alerts = 0

    for index, market in enumerate(markets, start=1):
        symbol = market["symbol"]

        print(
            f"[{index}/{total}] Analyzing {symbol}"
        )

        try:
            short = analyze_group(symbol, SHORT_TFS)
            medium = analyze_group(symbol, MEDIUM_TFS)

            if short is None or medium is None:
                failed += 1
                print(
                    f"Insufficient candle data: {symbol}"
                )
                continue

            checked += 1

            if (
                short["direction"] != "NONE"
                and medium["direction"] != "NONE"
                and short["direction"] != medium["direction"]
            ):
                print(
                    f"Conflicting timeframes: {symbol}"
                )
                continue

            groups = [
                ("کوتاه‌مدت", short, "short"),
                ("میان‌مدت", medium, "medium"),
            ]

            for title, group, key in groups:
                if group["direction"] == "NONE":
                    continue

                primary_key = (
                    "5" if key == "short"
                    else "60"
                )

                candle_time = (
                    group["results"][primary_key]["time"]
                )

                state_key = f"alert_{symbol}_{key}"

                if state.get(state_key) == candle_time:
                    continue

                message = build_message(
                    market,
                    group,
                    title
                )

                send_telegram(message)

                state[state_key] = candle_time
                save_state(state)

                alerts += 1

                print(
                    f"Alert sent: {symbol} {title}"
                )

        except Exception as error:
            failed += 1
            print(
                f"Market error {symbol}: {error}"
            )

        finally:
            save_state(state)

    state["last_scan_time"] = int(time.time())
    state["last_market_total"] = total
    save_state(state)

    print("--------------------------------")
    print(f"Total selected markets: {total}")
    print(f"Markets checked successfully: {checked}")
    print(f"Markets failed: {failed}")
    print(f"Alerts sent: {alerts}")
    print("Top-20 scan finished.")


# ==================================================
# MAIN
# ==================================================

def main():
    print("Nobitex Crypto Advisor started")
    print("Scanning TOP 20 markets")
    print("Short-term + Medium-term")
    print("Automatic trading is disabled.")

    state = load_state()
    scan(state)

    print("Nobitex Crypto Advisor finished")


if __name__ == "__main__":
    main()

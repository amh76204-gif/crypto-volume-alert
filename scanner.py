
import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

# ================= SETTINGS =================

NOBITEX = "https://apiv2.nobitex.ir"
STATE_FILE = "state.json"

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

IRAN = ZoneInfo("Asia/Tehran")

TIMEFRAME = "5"
CANDLE_COUNT = 100
TOP_MARKETS = 20
REQUEST_DELAY = 1.05

VOLUME_SPIKE = 2.0
PUMP_CHANGE = 2.5
MIN_TURNOVER_USDT = 50000

PIVOT_LEFT = 2
PIVOT_RIGHT = 2
PIVOT_LOOKBACK = 20

# Signal filters
MIN_VOLUME_RATIO = 0.5

MIN_BUY_PRESSURE = 60
MIN_SELL_PRESSURE = 60

MAX_BUY_DISTANCE = 1.5
MAX_SELL_DISTANCE = 1.5

BUY_RSI_MIN = 35
BUY_RSI_MAX = 60

SELL_RSI_MIN = 45
SELL_RSI_MAX = 75

# ==============================================


def get_json(url, timeout=20):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def send_telegram(message):
    url = (
        "https://api.telegram.org/bot"
        + TELEGRAM_TOKEN
        + "/sendMessage"
    )

    data = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message
    }).encode("utf-8")

    try:
        req = urllib.request.Request(url, data=data)

        with urllib.request.urlopen(req, timeout=25) as response:
            result = json.loads(
                response.read().decode("utf-8")
            )

            if not result.get("ok"):
                print("Telegram rejected message:", result)

            return result.get("ok", False)

    except Exception as error:
        print("Telegram error:", error)
        return False


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)


def number(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def fmt_price(value):
    if value >= 1000:
        return f"{value:,.0f}"

    if value >= 1:
        return f"{value:.4f}".rstrip("0").rstrip(".")

    return f"{value:.8f}".rstrip("0").rstrip(".")


def get_markets():
    url = NOBITEX + "/market/stats?dstCurrency=usdt"
    data = get_json(url)

    if data.get("status") != "ok":
        print("Market API status:", data.get("status"))
        return []

    markets = []

    for key, item in data.get("stats", {}).items():
        if not isinstance(item, dict) or not key.endswith("-usdt"):
            continue

        turnover = number(item.get("volumeDst"))
        price = number(item.get("latest"))

        if price <= 0 or turnover < MIN_TURNOVER_USDT:
            continue

        base = key.split("-")[0].upper()

        markets.append({
            "key": key,
            "symbol": base + "USDT",
            "name": base,
            "price": price,
            "change": number(item.get("dayChange")),
            "turnover": turnover
        })

    markets.sort(
        key=lambda market: market["turnover"],
        reverse=True
    )

    return markets[:TOP_MARKETS]


def get_candles(symbol):
    params = urllib.parse.urlencode({
        "symbol": symbol,
        "resolution": TIMEFRAME,
        "countback": CANDLE_COUNT,
        "to": int(time.time())
    })

    data = get_json(
        NOBITEX + "/market/udf/history?" + params
    )

    if data.get("s") != "ok":
        print("Candle API error:", symbol, data.get("s"))
        return []

    arrays = [
        data.get("t", []),
        data.get("o", []),
        data.get("h", []),
        data.get("l", []),
        data.get("c", []),
        data.get("v", [])
    ]

    if not all(arrays):
        return []

    length = min(len(array) for array in arrays)
    candles = []

    for i in range(length):
        candle = {
            "time": int(arrays[0][i]),
            "open": number(arrays[1][i]),
            "high": number(arrays[2][i]),
            "low": number(arrays[3][i]),
            "close": number(arrays[4][i]),
            "volume": number(arrays[5][i])
        }

        if (
            candle["close"] > 0
            and candle["volume"] >= 0
            and candle["high"] >= candle["low"]
        ):
            candles.append(candle)

    candles.sort(key=lambda candle: candle["time"])

    # Remove the currently forming candle
    if candles:
        candles = candles[:-1]

    return candles


def get_recent_trades(symbol):
    try:
        data = get_json(
            NOBITEX + "/v2/trades/" + symbol
        )

        if data.get("status") != "ok":
            print("Trades API status:", symbol, data.get("status"))
            return []

        return data.get("trades", [])

    except Exception as error:
        print("Trades error:", symbol, error)
        return []


def trade_pressure(trades):
    buy_value = 0.0
    sell_value = 0.0

    for trade in trades:
        price = number(trade.get("price"))
        volume = number(trade.get("volume"))
        value = price * volume

        trade_type = str(trade.get("type", "")).lower()

        if trade_type == "buy":
            buy_value += value

        elif trade_type == "sell":
            sell_value += value

    total = buy_value + sell_value

    if total <= 0:
        return 0, 0, 0, 0, 0

    return (
        buy_value / total * 100,
        sell_value / total * 100,
        buy_value,
        sell_value,
        buy_value - sell_value
    )


def volume_analysis(candles):
    if len(candles) < 25:
        return 0, 0

    previous = candles[-21:-1]
    current = candles[-1]

    average_volume = sum(
        candle["volume"] for candle in previous
    ) / len(previous)

    if average_volume <= 0:
        return 0, 0

    ratio = current["volume"] / average_volume

    previous_close = candles[-2]["close"]
    change = 0

    if previous_close > 0:
        change = (
            (current["close"] - previous_close)
            / previous_close
        ) * 100

    return ratio, change


def find_latest_pivot(candles):
    if len(candles) < 30:
        return None

    current = candles[-1]

    start = max(
        PIVOT_LEFT,
        len(candles) - PIVOT_LOOKBACK - PIVOT_RIGHT
    )

    end = len(candles) - PIVOT_RIGHT

    for i in range(end - 1, start - 1, -1):
        left = candles[i - PIVOT_LEFT:i]

        right = candles[
            i + 1:i + 1 + PIVOT_RIGHT
        ]

        low = candles[i]["low"]
        high = candles[i]["high"]

        is_low = all(
            low < candle["low"]
            for candle in left + right
        )

        is_high = all(
            high > candle["high"]
            for candle in left + right
        )

        if is_low and low > 0:
            rise = (
                (current["close"] - low) / low
            ) * 100

            if (
                0.35 <= rise <= MAX_BUY_DISTANCE
                and current["close"] > current["open"]
            ):
                return {
                    "side": "BUY",
                    "price": low,
                    "time": candles[i]["time"],
                    "distance": rise
                }

        if is_high and high > 0:
            fall = (
                (high - current["close"]) / high
            ) * 100

            if (
                0.35 <= fall <= MAX_SELL_DISTANCE
                and current["close"] < current["open"]
            ):
                return {
                    "side": "SELL",
                    "price": high,
                    "time": candles[i]["time"],
                    "distance": fall
                }

    return None


def calculate_rsi(candles, period=14):
    closes = [candle["close"] for candle in candles]

    if len(closes) <= period:
        return 50

    gains = []
    losses = []

    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]

        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))

    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period

    if avg_loss == 0:
        return 100

    rs = avg_gain / avg_loss

    return 100 - (100 / (1 + rs))


def text_volume_chart(candles):
    recent = candles[-10:]

    if not recent:
        return "داده حجم موجود نیست"

    max_volume = max(
        candle["volume"] for candle in recent
    )

    if max_volume <= 0:
        return "داده حجم موجود نیست"

    lines = []

    for i, candle in enumerate(recent, 1):
        size = int(
            candle["volume"] / max_volume * 12
        )

        bar = "█" * max(1, size)

        direction = (
            "🟩"
            if candle["close"] >= candle["open"]
            else "🟥"
        )

        lines.append(
            f"{i:02d} {direction} {bar}"
        )

    return "\n".join(lines)


def make_message(
    market, candles, pivot, pressure, ratio, change
):
    buy_pct, sell_pct, buy_value, sell_value, net = pressure

    current = candles[-1]
    price = current["close"]
    rsi = calculate_rsi(candles)

    if pivot["side"] == "BUY":
        title = "🟢 هشدار خرید اسپات - کف موج"
        action = "بررسی ورود پله‌ای"

        stop = pivot["price"] * 0.985
        target1 = price * 1.02
        target2 = price * 1.04

    else:
        title = "🔴 هشدار فروش اسپات - سقف موج"
        action = "بررسی خروج یا ذخیره سود"

        stop = pivot["price"] * 1.015
        target1 = price * 0.98
        target2 = price * 0.96

    volume_text = (
        f"⚠️ حجم مشکوک: {ratio:.1f} برابر میانگین"
        if ratio >= VOLUME_SPIKE
        else f"حجم: {ratio:.1f} برابر میانگین"
    )

    if change >= PUMP_CHANGE and ratio >= VOLUME_SPIKE:
        event = "🚨 پامپ احتمالی"

    elif change <= -PUMP_CHANGE and ratio >= VOLUME_SPIKE:
        event = "🚨 دامپ احتمالی"

    else:
        event = "پامپ/دامپ تأیید نشده"

    if net > 0:
        money_text = "ورود خالص تخمینی پول"

    elif net < 0:
        money_text = "خروج خالص تخمینی پول"

    else:
        money_text = "جریان پول نامشخص"

    if buy_pct >= 60:
        power = "قدرت خریدار بیشتر است"

    elif sell_pct >= 60:
        power = "قدرت فروشنده بیشتر است"

    else:
        power = "قدرت دو طرف نزدیک است"

    iran_time = datetime.fromtimestamp(
        current["time"], IRAN
    ).strftime("%Y/%m/%d %H:%M")

    return (
        f"{title}\n"
        f"━━━━━━━━━━━━━━\n"
        f"ارز: {market['name']}/USDT\n"
        f"قیمت فعلی: {fmt_price(price)}\n"
        f"قیمت کف/سقف: {fmt_price(pivot['price'])}\n"
        f"فاصله از نقطه برگشت: {pivot['distance']:.2f}%\n"
        f"تغییر کندل: {change:+.2f}%\n"
        f"{volume_text}\n"
        f"{event}\n"
        f"━━━━━━━━━━━━━━\n"
        f"قدرت خریدار: {buy_pct:.1f}%\n"
        f"قدرت فروشنده: {sell_pct:.1f}%\n"
        f"{power}\n"
        f"ارزش خریدهای اخیر: {buy_value:,.0f}\n"
        f"ارزش فروش‌های اخیر: {sell_value:,.0f}\n"
        f"خالص جریان پول تخمینی: {net:+,.0f}\n"
        f"وضعیت پول: {money_text}\n"
        f"RSI: {rsi:.1f}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📍 {action}\n"
        f"حد ضرر محاسباتی: {fmt_price(stop)}\n"
        f"هدف اول: {fmt_price(target1)}\n"
        f"هدف دوم: {fmt_price(target2)}\n"
        f"━━━━━━━━━━━━━━\n"
        f"نمودار حجم ۱۰ کندل:\n"
        f"{text_volume_chart(candles)}\n"
        f"زمان: {iran_time}\n"
        f"⚠️ هشدار تحلیلی است؛ تضمین سود نیست."
    )


def process_market(market, state):
    symbol = market["symbol"]

    try:
        candles = get_candles(symbol)

        if len(candles) < 30:
            print("Not enough candles:", symbol)
            return

        pivot = find_latest_pivot(candles)

        if not pivot:
            print("No confirmed pivot:", symbol)
            return

        ratio, change = volume_analysis(candles)
        rsi = calculate_rsi(candles)

        # Volume filter
        if ratio < MIN_VOLUME_RATIO:
            print(
                f"Rejected - low volume: {symbol} {ratio:.2f}"
            )
            return

        trades = get_recent_trades(symbol)
        pressure = trade_pressure(trades)

        buy_pct, sell_pct = pressure[0], pressure[1]

        if buy_pct + sell_pct == 0:
            print("No trade pressure data:", symbol)
            return

        # Buy filters
        if pivot["side"] == "BUY":

            if pivot["distance"] > MAX_BUY_DISTANCE:
                print("Buy rejected - too far from bottom:", symbol)
                return

            if buy_pct < MIN_BUY_PRESSURE:
                print("Buy rejected - weak buyers:", symbol)
                return

            if not BUY_RSI_MIN <= rsi <= BUY_RSI_MAX:
                print("Buy rejected - RSI:", symbol, rsi)
                return

        # Sell filters
        elif pivot["side"] == "SELL":

            if pivot["distance"] > MAX_SELL_DISTANCE:
                print("Sell rejected - too far from top:", symbol)
                return

            if sell_pct < MIN_SELL_PRESSURE:
                print("Sell rejected - weak sellers:", symbol)
                return

            if not SELL_RSI_MIN <= rsi <= SELL_RSI_MAX:
                print("Sell rejected - RSI:", symbol, rsi)
                return

        alert_key = (
            symbol
            + "_"
            + pivot["side"]
            + "_"
            + str(pivot["time"])
        )

        if state.get(alert_key):
            print("Duplicate alert:", alert_key)
            return

        message = make_message(
            market,
            candles,
            pivot,
            pressure,
            ratio,
            change
        )

        if send_telegram(message):
            state[alert_key] = True
            save_state(state)
            print("Alert sent:", alert_key)

    except Exception as error:
        print("Market error:", symbol, repr(error))


def main():
    print("Nobitex Spot Scanner started")

    state = load_state()
    markets = get_markets()

    print("Markets found:", len(markets))

    for market in markets:
        process_market(market, state)
        time.sleep(REQUEST_DELAY)

    save_state(state)

    print("Scan finished")


if __name__ == "__main__":
    main()

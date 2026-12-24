import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

# -------------------- Settings --------------------

NOBITEX = "https://apiv2.nobitex.ir"
STATE_FILE = "state.json"

VOLUME_USD_MIN = 50_000
VOLUME_MULTIPLIER = 4
TOP_MARKETS = 20
CANDLE_MINUTES = "5"
CANDLE_SECONDS = 300
TRADE_SAMPLE_SIZE = 60
FLOW_PERCENT_MIN = 65
MAX_EMA_DISTANCE_ATR = 0.5

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
IRAN = ZoneInfo("Asia/Tehran")


# -------------------- General helpers --------------------

def get_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"))


def send(message):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message
    }).encode()

    request = urllib.request.Request(url, data=payload)
    with urllib.request.urlopen(request, timeout=25) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise RuntimeError("Telegram rejected message")


def iran_time():
    return datetime.now(IRAN).strftime("%Y/%m/%d - %H:%M:%S")


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)


def money(value, quote):
    if quote == "RLS":
        return f"{value / 10:,.0f} تومان"
    return f"{value:,.2f} تتر"


def display_price(value, quote):
    if quote == "RLS":
        return f"{value / 10:,.0f} تومان"
    return f"{value:,.6f} تتر"


def display_indicator(value, quote):
    return value / 10 if quote == "RLS" else value


def ema(values, period):
    if len(values) < period:
        return None
    alpha = 2 / (period + 1)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = value * alpha + result * (1 - alpha)
    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]
    gains = [max(change, 0) for change in changes[-period:]]
    losses = [max(-change, 0) for change in changes[-period:]]
    average_gain = sum(gains) / period
    average_loss = sum(losses) / period

    if average_loss == 0:
        return 100.0
    if average_gain == 0:
        return 0.0

    rs = average_gain / average_loss
    return 100 - (100 / (1 + rs))


def atr(highs, lows, closes, period=14):
    if len(closes) < period + 1:
        return None

    ranges = []
    for i in range(1, len(closes)):
        ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1])
        ))
    return sum(ranges[-period:]) / period


def midpoint(highs, lows, end_index, period):
    start = end_index - period + 1
    if start < 0:
        return None
    return (
        max(highs[start:end_index + 1]) +
        min(lows[start:end_index + 1])
    ) / 2


def ichimoku_confirmation(highs, lows, closes, index):
    source_index = index - 26
    if source_index < 51:
        return None, None

    tenkan = midpoint(highs, lows, source_index, 9)
    kijun = midpoint(highs, lows, source_index, 26)
    span_b = midpoint(highs, lows, source_index, 52)

    if None in (tenkan, kijun, span_b):
        return None, None

    span_a = (tenkan + kijun) / 2
    cloud_top = max(span_a, span_b)
    cloud_bottom = min(span_a, span_b)
    price = closes[index]

    return price > cloud_top, price < cloud_bottom


def vertical_volume_bar(current, average, height=8):
    if average <= 0:
        return "حجم: داده کافی نیست"

    ratio = current / average
    filled = max(
        0,
        min(height, round(height * ratio / VOLUME_MULTIPLIER))
    )

    lines = []
    for level in range(height, 0, -1):
        lines.append("🟦" if level <= filled else "▫️")

    return "\n".join(lines) + f"\n{ratio:.2f} برابر میانگین"


def detect_volume_position(high, low, close, buy_pct, sell_pct):
    candle_range = high - low

    if candle_range <= 0:
        return "⚪ موقعیت فشار خرید/فروش مشخص نیست"

    close_position = (close - low) / candle_range

    if buy_pct >= FLOW_PERCENT_MIN and close_position <= 0.33:
        return "🟢 فشار خرید غالب در یک‌سوم پایینی کندل"

    if sell_pct >= FLOW_PERCENT_MIN and close_position >= 0.67:
        return "🔴 فشار فروش غالب در یک‌سوم بالایی کندل"

    return "⚪ خرید در کف یا فروش در سقف تأیید نشد"


# -------------------- Crypto scanner --------------------

def scan_crypto(state):
    print("Starting Nobitex crypto scan")

    stats_data = get_json(NOBITEX + "/market/stats")

    if stats_data.get("status") != "ok":
        raise RuntimeError("Nobitex market stats unavailable")

    markets = stats_data.get("stats", {})
    usdt_market = markets.get("usdt-rls")

    if not usdt_market:
        raise RuntimeError("USDT/RLS price not found")

    usdt_price = float(usdt_market.get("latest", 0))

    if usdt_price <= 0:
        raise RuntimeError("Invalid USDT price")

    candidates = []

    for pair, item in markets.items():
        if not (pair.endswith("-rls") or pair.endswith("-usdt")):
            continue

        try:
            turnover = float(item.get("volumeDst", 0))
            latest = float(item.get("latest", 0))

            if turnover > 0 and latest > 0:
                candidates.append((turnover, pair))

        except (TypeError, ValueError):
            continue

    candidates.sort(reverse=True)
    candidates = candidates[:TOP_MARKETS]

    print(f"Checking top {len(candidates)} markets")

    for _, pair in candidates:
        coin, quote = pair.split("-")
        coin = coin.upper()
        quote = quote.upper()

        symbol = coin + ("IRT" if quote == "RLS" else "USDT")

        try:
            query = urllib.parse.urlencode({
                "symbol": symbol,
                "resolution": CANDLE_MINUTES,
                "to": int(time.time()),
                "countback": 120
            })

            candles = get_json(
                NOBITEX + "/market/udf/history?" + query
            )

            if candles.get("s") != "ok":
                continue

            arrays = [
                candles.get(key, [])
                for key in ("t", "o", "h", "l", "c", "v")
            ]

            count_available = min(map(len, arrays))

            if count_available < 80:
                continue

            # حذف کندل در حال تشکیل
            count = count_available - 1

            times = [int(x) for x in arrays[0][:count]]
            opens = [float(x) for x in arrays[1][:count]]
            highs = [float(x) for x in arrays[2][:count]]
            lows = [float(x) for x in arrays[3][:count]]
            closes = [float(x) for x in arrays[4][:count]]
            volumes = [float(x) for x in arrays[5][:count]]

            signal_i = len(closes) - 2
            confirm_i = len(closes) - 1

            if signal_i < 60:
                continue

            if times[confirm_i] - times[signal_i] != CANDLE_SECONDS:
                continue

            setup_closes = closes[:signal_i + 1]
            setup_highs = highs[:signal_i + 1]
            setup_lows = lows[:signal_i + 1]

            ema9 = ema(setup_closes, 9)
            ema21 = ema(setup_closes, 21)
            rsi14 = rsi(setup_closes, 14)
            atr14 = atr(setup_highs, setup_lows, setup_closes, 14)

            if any(x is None for x in (ema9, ema21, rsi14, atr14)):
                continue

            if atr14 <= 0:
                continue

            setup_open = opens[signal_i]
            setup_close = closes[signal_i]
            confirm_close = closes[confirm_i]

            change = (
                (setup_close - setup_open) / setup_open * 100
                if setup_open > 0 else 0
            )

            previous_turnovers = [
                volumes[i] * closes[i]
                for i in range(max(0, signal_i - 20), signal_i)
            ]

            average_turnover = (
                sum(previous_turnovers) / len(previous_turnovers)
                if previous_turnovers else 0
            )

            current_turnover = volumes[signal_i] * setup_close

            minimum_turnover = (
                VOLUME_USD_MIN * usdt_price
                if quote == "RLS"
                else VOLUME_USD_MIN
            )

            suspicious_volume = (
                average_turnover > 0
                and current_turnover >= minimum_turnover
                and current_turnover >= VOLUME_MULTIPLIER * average_turnover
            )

            # نمونه محدود معاملات اخیر
            trade_data = get_json(NOBITEX + f"/v2/trades/{symbol}")
            trades = trade_data.get("trades", [])[:TRADE_SAMPLE_SIZE]

            buy_value = 0.0
            sell_value = 0.0

            for trade in trades:
                try:
                    value = float(trade["price"]) * float(trade["volume"])
                    trade_type = str(trade.get("type", "")).lower()

                    if trade_type == "buy":
                        buy_value += value
                    elif trade_type == "sell":
                        sell_value += value

                except (KeyError, TypeError, ValueError):
                    continue

            total_trade_value = buy_value + sell_value
            trade_data_available = total_trade_value > 0

            buy_pct = (
                buy_value / total_trade_value * 100
                if trade_data_available else 0
            )

            sell_pct = (
                sell_value / total_trade_value * 100
                if trade_data_available else 0
            )

            ichi_buy, ichi_sell = ichimoku_confirmation(
                setup_highs,
                setup_lows,
                setup_closes,
                signal_i
            )

            if ichi_buy is None or ichi_sell is None:
                continue

            next_buy = (
                confirm_close > closes[signal_i]
                and confirm_close > opens[confirm_i]
            )

            next_sell = (
                confirm_close < closes[signal_i]
                and confirm_close < opens[confirm_i]
            )

            near_ema = (
                abs(confirm_close - ema9) <= MAX_EMA_DISTANCE_ATR * atr14
            )

            buy_trend = ema9 > ema21 and setup_close > ema9
            buy_momentum = 50 <= rsi14 <= 70 and change > 0

            buy_flow = (
                trade_data_available
                and suspicious_volume
                and buy_pct >= FLOW_PERCENT_MIN
            )

            sell_trend = ema9 < ema21 and setup_close < ema9
            sell_momentum = 30 <= rsi14 <= 50 and change < 0

            sell_flow = (
                trade_data_available
                and suspicious_volume
                and sell_pct >= FLOW_PERCENT_MIN
            )

            buy_conditions = (
                buy_trend,
                buy_momentum,
                buy_flow,
                next_buy,
                near_ema,
                ichi_buy
            )

            sell_conditions = (
                sell_trend,
                sell_momentum,
                sell_flow,
                next_sell,
                near_ema,
                ichi_sell
            )

            direction = None

            if all(buy_conditions):
                direction = "buy"

            elif all(sell_conditions):
                direction = "sell"

            else:
                continue

            state_key = f"last_strict_alert_{symbol}"
            candle_key = str(times[signal_i])

            if state.get(state_key) == candle_key:
                continue

            entry = confirm_close

            if direction == "buy":
                signal = "🟢 خرید تأییدشده"
                stop = entry - 1.5 * atr14

                targets = [
                    entry + 1.5 * atr14,
                    entry + 3.0 * atr14,
                    entry + 4.5 * atr14
                ]

            else:
                signal = "🔴 فروش تأییدشده"
                stop = entry + 1.5 * atr14

                targets = [
                    entry - 1.5 * atr14,
                    entry - 3.0 * atr14,
                    entry - 4.5 * atr14
                ]

            volume_position = detect_volume_position(
                highs[signal_i],
                lows[signal_i],
                closes[signal_i],
                buy_pct,
                sell_pct
            )

            average_text = money(average_turnover, quote)
            current_text = money(current_turnover, quote)

            threshold_text = money(
                max(
                    minimum_turnover,
                    average_turnover * VOLUME_MULTIPLIER
                ),
                quote
            )

            total_text = (
                money(total_trade_value, quote)
                if trade_data_available else "داده کافی نیست"
            )

            # درصد حد سود و ضرر نسبت به قیمت ورود
            stop_pct = (stop - entry) / entry * 100

            target_pcts = [
                (target - entry) / entry * 100
                for target in targets
            ]

            message = (
                f"🚨 هشدار تأییدشده نوبیتکس | {coin}\n\n"
                f"📌 نتیجه: {signal}\n"
                f"💰 قیمت مرجع: {display_price(entry, quote)}\n"
                f"📊 تغییر کندل سیگنال ۵ دقیقه‌ای: {change:+.2f}%\n"
                f"📈 EMA9: {display_indicator(ema9, quote):,.4f}\n"
                f"📈 EMA21: {display_indicator(ema21, quote):,.4f}\n"
                f"⚖️ RSI14: {rsi14:.1f}\n"
                f"☁️ ایچیموکو: تأیید شد\n\n"

                f"📦 حجم معمولی (میانگین ۲۰ کندل): {average_text}\n"
                f"📊 حجم کندل سیگنال: {current_text}\n"
                f"🚨 آستانه حجم مشکوک: {threshold_text}\n"
                f"📍 وضعیت حجم: {'مشکوک و تأییدشده' if suspicious_volume else 'عادی'}\n"
                f"📊 نمودار عمودی حجم:\n"
                f"{vertical_volume_bar(current_turnover, average_turnover)}\n\n"

                f"قدرت معاملات اخیر (نمونه حداکثر ۶۰ معامله):\n"
                f"🟩 خرید: {buy_pct:.1f}% | 🟥 فروش: {sell_pct:.1f}%\n"
                f"💵 ارزش نمونه معاملات: {total_text}\n"
                f"📍 جایگاه فشار خرید/فروش: {volume_position}\n\n"

                f"🎯 حد سود پله اول: {display_price(targets[0], quote)} "
                f"({target_pcts[0]:+.2f}%)\n"

                f"🎯 حد سود پله دوم: {display_price(targets[1], quote)} "
                f"({target_pcts[1]:+.2f}%)\n"

                f"🎯 حد سود پله سوم: {display_price(targets[2], quote)} "
                f"({target_pcts[2]:+.2f}%)\n"

                f"🛑 حد ضرر: {display_price(stop, quote)} "
                f"({stop_pct:+.2f}%)\n\n"

                f"⚠️ هشدار تحلیلی است و تضمین سود یا دستور معامله نیست.\n"
                f"⚠️ فشار خرید/فروش از نمونه محدودی از معاملات اخیر محاسبه شده است.\n"
                f"🕒 زمان ایران: {iran_time()}"
            )

            send(message)
            state[state_key] = candle_key

            print(f"Confirmed alert sent: {symbol}")
            time.sleep(1.1)

        except Exception as error:
            print(f"Market {symbol} failed: {error}")
            continue

    print("Nobitex crypto scan finished")


# -------------------- Main --------------------

def main():
    print("Scanner started")
    state = load_state()

    try:
        scan_crypto(state)
    except Exception as error:
        print(f"Nobitex crypto scan failed: {error}")

    save_state(state)
    print("Scanner finished")


if __name__ == "__main__":
    main()

import os
import json
import time
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo

# -------------------- Settings --------------------

NOBITEX = "https://apiv2.nobitex.ir"
STATE_FILE = "state.json"

VOLUME_USD_MIN = 50000
VOLUME_MULTIPLIER = 4
CANDLE_MINUTES = "5"
CANDLE_SECONDS = 300
REQUEST_TIMEOUT = 25
TRADE_SAMPLE_SIZE = 60

# GitHub Actions must pass these values through the step's env section.
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

IRAN = ZoneInfo("Asia/Tehran")


# -------------------- General helpers --------------------

def get_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "Telegram secrets are missing. Set TELEGRAM_TOKEN and "
            "TELEGRAM_CHAT_ID in GitHub Actions."
        )

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message
    }).encode("utf-8")

    request = urllib.request.Request(url, data=payload)
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise RuntimeError(f"Telegram rejected message: {result}")


def iran_time():
    return datetime.now(IRAN).strftime("%Y/%m/%d - %H:%M:%S")


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state):
    temporary_file = STATE_FILE + ".tmp"
    with open(temporary_file, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)
    os.replace(temporary_file, STATE_FILE)


def money(value, quote):
    if quote == "RLS":
        return f"{value / 10:,.0f} طھظˆظ…ط§ظ†"
    return f"{value:,.2f} طھطھط±"


def display_price(value, quote):
    if quote == "RLS":
        return f"{value / 10:,.0f} طھظˆظ…ط§ظ†"
    return f"{value:,.6f} طھطھط±"


def display_indicator(value, quote):
    return value / 10 if quote == "RLS" else value


def volume_bar(current_turnover, average_turnover, height=8):
    if average_turnover <= 0 or current_turnover < 0:
        return "\n".join(["â¬œ"] * height), 0.0

    ratio = current_turnover / average_turnover
    filled = max(
        0,
        min(height, round(height * ratio / VOLUME_MULTIPLIER))
    )
    cells = ["ًںں¦" if row < filled else "â¬œ" for row in range(height)]
    cells.reverse()
    return "\n".join(cells), ratio


def safe_float(value, default=0.0):
    try:
        result = float(value)
        return result if result == result else default
    except (TypeError, ValueError):
        return default


# -------------------- Indicators --------------------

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
        values[index] - values[index - 1]
        for index in range(1, len(values))
    ]

    gains = [max(change, 0) for change in changes[-period:]]
    losses = [max(-change, 0) for change in changes[-period:]]

    average_gain = sum(gains) / period
    average_loss = sum(losses) / period

    if average_loss == 0:
        return 100.0
    if average_gain == 0:
        return 0.0

    relative_strength = average_gain / average_loss
    return 100 - (100 / (1 + relative_strength))


def atr(highs, lows, closes, period=14):
    if len(closes) < period + 1:
        return None

    true_ranges = []
    for index in range(1, len(closes)):
        true_ranges.append(max(
            highs[index] - lows[index],
            abs(highs[index] - closes[index - 1]),
            abs(lows[index] - closes[index - 1])
        ))

    return sum(true_ranges[-period:]) / period


# -------------------- Ichimoku --------------------

def ichimoku_confirmation(highs, lows, closes, index):
    """
    Evaluate the cloud visible at index without using future candles.
    Senkou spans visible at index originate 26 candles earlier.
    """
    cloud_source_index = index - 26
    chikou_reference_index = index - 26

    if cloud_source_index < 51 or chikou_reference_index < 0:
        return None

    def midpoint(end_index, period):
        start = end_index - period + 1
        if start < 0:
            return None
        highest = max(highs[start:end_index + 1])
        lowest = min(lows[start:end_index + 1])
        return (highest + lowest) / 2

    tenkan = midpoint(cloud_source_index, 9)
    kijun = midpoint(cloud_source_index, 26)
    span_b = midpoint(cloud_source_index, 52)

    if tenkan is None or kijun is None or span_b is None:
        return None

    span_a = (tenkan + kijun) / 2
    cloud_top = max(span_a, span_b)
    cloud_bottom = min(span_a, span_b)

    bullish = (
        closes[index] > cloud_top
        and tenkan > kijun
        and closes[index] > closes[chikou_reference_index]
    )
    bearish = (
        closes[index] < cloud_bottom
        and tenkan < kijun
        and closes[index] < closes[chikou_reference_index]
    )

    return bullish, bearish


# -------------------- Market data helpers --------------------

def get_market_stats():
    data = get_json(NOBITEX + "/market/stats")
    if data.get("status") != "ok":
        raise RuntimeError(f"Nobitex market stats unavailable: {data}")
    return data.get("stats", {})


def get_candles(symbol):
    now = int(time.time())
    query = urllib.parse.urlencode({
        "symbol": symbol,
        "resolution": CANDLE_MINUTES,
        "to": now,
        "countback": 120
    })
    data = get_json(NOBITEX + "/market/udf/history?" + query)

    if data.get("s") != "ok":
        return None

    keys = ("t", "o", "h", "l", "c", "v")
    arrays = [data.get(key, []) for key in keys]

    if not arrays or min(map(len, arrays)) < 80:
        return None

    count = min(map(len, arrays)) - 1  # Exclude the forming candle.
    if count < 80:
        return None

    try:
        result = {
            "times": [int(value) for value in arrays[0][:count]],
            "opens": [float(value) for value in arrays[1][:count]],
            "highs": [float(value) for value in arrays[2][:count]],
            "lows": [float(value) for value in arrays[3][:count]],
            "closes": [float(value) for value in arrays[4][:count]],
            "volumes": [float(value) for value in arrays[5][:count]],
        }
    except (TypeError, ValueError):
        return None

    return result


def get_trade_pressure(symbol):
    data = get_json(NOBITEX + f"/v2/trades/{symbol}")
    trades = data.get("trades", [])[:TRADE_SAMPLE_SIZE]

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

    total = buy_value + sell_value
    if total <= 0:
        return None

    return buy_value / total * 100, sell_value / total * 100


# -------------------- Message builders --------------------

def build_early_message(coin, quote, close, ratio, turnover,
                        buy_pct, change, rsi_value, close_position):
    return (
        f"ًںں، ط´ع©ط§ط± ظ¾ط§ظ…ظ¾ | ظ‡ط´ط¯ط§ط± ط²ظˆط¯ظ‡ظ†ع¯ط§ظ… {coin}\n\n"
        f"ًں’° ظ‚غŒظ…طھ ظپط¹ظ„غŒ: {display_price(close, quote)}\n"
        f"ًں“¦ ط­ط¬ظ… ع©ظ†ط¯ظ„: {ratio:.2f} ط¨ط±ط§ط¨ط± ظ…غŒط§ظ†ع¯غŒظ† غ²غ° ع©ظ†ط¯ظ„ ظ‚ط¨ظ„\n"
        f"ًں’µ ع¯ط±ط¯ط´ ظ…ط§ظ„غŒ ع©ظ†ط¯ظ„: {money(turnover, quote)}\n"
        f"ًںں© ظپط´ط§ط± ط®ط±غŒط¯ ط¯ط± ظ†ظ…ظˆظ†ظ‡ غ¶غ° ظ…ط¹ط§ظ…ظ„ظ‡ ط§ط®غŒط±: {buy_pct:.1f}%\n"
        f"ًں“ˆ طھط؛غŒغŒط± ع©ظ†ط¯ظ„ غµ ط¯ظ‚غŒظ‚ظ‡â€Œط§غŒ: {change:+.2f}%\n"
        f"âڑ–ï¸ڈ RSI14: {rsi_value:.1f}\n"
        f"ًں“چ ط¨ط³طھظ‡â€Œط´ط¯ظ† ع©ظ†ط¯ظ„: {close_position * 100:.0f}% ط§ط² ع©ظپ طھط§ ط³ظ‚ظپ\n\n"
        "ًں”ژ ظ†ط´ط§ظ†ظ‡â€Œظ‡ط§غŒ ط§ظˆظ„غŒظ‡ ط§ظپط²ط§غŒط´ ظپط¹ط§ظ„غŒطھ ظˆ ظپط´ط§ط± ط®ط±غŒط¯ ط¯غŒط¯ظ‡ ط´ط¯ظ‡ط› "
        "ظ‡ظ†ظˆط² ط³غŒع¯ظ†ط§ظ„ ط®ط±غŒط¯ طھط£غŒغŒط¯ ظ†ط´ط¯ظ‡ ط§ط³طھ.\n"
        "âڈ³ ظ…ظ†طھط¸ط± طھط£غŒغŒط¯ ع©ظ†ط¯ظ„ ط¨ط¹ط¯غŒ ظˆ ظپغŒظ„طھط±ظ‡ط§غŒ ط§طµظ„غŒ ط¨ظ…ط§ظ†.\n"
        "âڑ ï¸ڈ ط§غŒظ† ظ‡ط´ط¯ط§ط± ط§ط­طھظ…ط§ظ„ ط­ط±ع©طھ ط±ط§ ظ†ط´ط§ظ† ظ…غŒâ€Œط¯ظ‡ط¯طŒ ظ†ظ‡ ظ¾غŒط´â€Œط¨غŒظ†غŒ ظ‚ط·ط¹غŒ "
        "ظ¾ط§ظ…ظ¾ غŒط§ ط¯ط³طھظˆط± ط®ط±غŒط¯.\n"
        "âڑ ï¸ڈ ظپط´ط§ط± ط®ط±غŒط¯ ط§ط² ظ†ظ…ظˆظ†ظ‡ ظ…ط­ط¯ظˆط¯ ظ…ط¹ط§ظ…ظ„ط§طھ ط§ط®غŒط± ط§ط³طھطŒ ظ†ظ‡ ع©ظ„ ظ…ط¹ط§ظ…ظ„ط§طھ "
        "ظ‡ظ…ط§ظ† ع©ظ†ط¯ظ„.\n"
        f"ًں•’ ط²ظ…ط§ظ† ط§غŒط±ط§ظ†: {iran_time()}"
    )


def build_signal_message(coin, quote, direction, entry, setup_change,
                         ema9_value, ema21_value, rsi_value, current_turnover,
                         average_turnover, minimum_turnover, buy_pct,
                         sell_pct, flow_location, close_position,
                         distance_atr, atr_value):
    if direction == "buy":
        signal = "ًںں¢ ط®ط±غŒط¯ط› طھظ…ط§ظ… غ· ظپغŒظ„طھط± طھط£غŒغŒط¯ ط´ط¯ظ†ط¯"
        stop = entry - 1.5 * atr_value
        target1 = entry + 1.5 * atr_value
        target2 = entry + 3.0 * atr_value
        target3 = entry + 4.5 * atr_value
    else:
        signal = "ًں”´ ظپط±ظˆط´ط› طھظ…ط§ظ… غ· ظپغŒظ„طھط± طھط£غŒغŒط¯ ط´ط¯ظ†ط¯"
        stop = entry + 1.5 * atr_value
        target1 = entry - 1.5 * atr_value
        target2 = entry - 3.0 * atr_value
        target3 = entry - 4.5 * atr_value

    stop_pct = (stop - entry) / entry * 100
    target1_pct = (target1 - entry) / entry * 100
    target2_pct = (target2 - entry) / entry * 100
    target3_pct = (target3 - entry) / entry * 100

    chart, ratio = volume_bar(current_turnover, average_turnover)

    return (
        f"ًںڑ¨ ط³غŒع¯ظ†ط§ظ„ ظ†ظ‡ط§غŒغŒ ظ†ظˆط¨غŒطھع©ط³ | {coin}\n\n"
        f"ًں“Œ ظ†طھغŒط¬ظ‡: {signal}\n"
        f"ًں’° ظ‚غŒظ…طھ ظ…ط±ط¬ط¹ ظˆط±ظˆط¯: {display_price(entry, quote)}\n"
        f"ًں“ٹ طھط؛غŒغŒط± ع©ظ†ط¯ظ„ ط³غŒع¯ظ†ط§ظ„: {setup_change:+.2f}%\n"
        f"ًں“ˆ EMA9: {display_indicator(ema9_value, quote):,.4f} | "
        f"EMA21: {display_indicator(ema21_value, quote):,.4f}\n"
        f"âڑ–ï¸ڈ RSI14: {rsi_value:.1f}\n"
        "âکپï¸ڈ ط§غŒع†غŒظ…ظˆع©ظˆ: طھط£غŒغŒط¯ ط´ط¯\n"
        "ًں“¦ ظ†ظ…ظˆط¯ط§ط± ط¹ظ…ظˆط¯غŒ ط­ط¬ظ… ع©ظ†ط¯ظ„:\n"
        f"{chart}\n"
        f"âڑھ ظ…غŒط§ظ†ع¯غŒظ† ع¯ط±ط¯ط´ ظ…ط§ظ„غŒ غ²غ° ع©ظ†ط¯ظ„ ظ‚ط¨ظ„: "
        f"{money(average_turnover, quote)}\n"
        f"ًں”µ ع¯ط±ط¯ط´ ظ…ط§ظ„غŒ ع©ظ†ط¯ظ„ ط³غŒع¯ظ†ط§ظ„: {money(current_turnover, quote)}\n"
        f"ًںڑ¨ ط¢ط³طھط§ظ†ظ‡ ط­ط¬ظ… ظ…ط´ع©ظˆع©: "
        f"{money(max(minimum_turnover, VOLUME_MULTIPLIER * average_turnover), quote)}\n"
        f"ًں“ˆ ط­ط¬ظ…: {ratio:.2f} ط¨ط±ط§ط¨ط± ظ…غŒط§ظ†ع¯غŒظ†\n"
        f"ًں“ٹ ظ‚ط¯ط±طھ ط®ط±غŒط¯: {buy_pct:.1f}% | ظ‚ط¯ط±طھ ظپط±ظˆط´: {sell_pct:.1f}%\n"
        f"{flow_location}\n"
        f"ًں“چ ط¬ط§غŒع¯ط§ظ‡ ط¨ط³طھظ‡â€Œط´ط¯ظ† ع©ظ†ط¯ظ„: {close_position * 100:.0f}% ط§ط² ع©ظپ طھط§ ط³ظ‚ظپ\n"
        "ًں•¯ï¸ڈ ع©ظ†ط¯ظ„ ط¨ط¹ط¯غŒ: طھط£غŒغŒط¯ ط´ط¯\n"
        f"ًں“ڈ ظپط§طµظ„ظ‡ ط§ط² EMA9: {distance_atr:.2f} ATR\n\n"
        f"ًںژ¯ ط­ط¯ ط³ظˆط¯ ط§ظˆظ„: {display_price(target1, quote)} ({target1_pct:+.2f}%)\n"
        f"ًںژ¯ ط­ط¯ ط³ظˆط¯ ط¯ظˆظ…: {display_price(target2, quote)} ({target2_pct:+.2f}%)\n"
        f"ًںژ¯ ط­ط¯ ط³ظˆط¯ ط³ظˆظ…: {display_price(target3, quote)} ({target3_pct:+.2f}%)\n"
        f"ًں›‘ ط­ط¯ ط¶ط±ط±: {display_price(stop, quote)} ({stop_pct:+.2f}%)\n\n"
        "âڑ ï¸ڈ ظ‡ط´ط¯ط§ط± طھط­ظ„غŒظ„غŒ ط§ط³طھط› طھط¶ظ…غŒظ† ط³ظˆط¯ غŒط§ ط¯ط³طھظˆط± ظ…ط¹ط§ظ…ظ„ظ‡ ظ†غŒط³طھ.\n"
        "âڑ ï¸ڈ ظ‚ط¯ط±طھ ط®ط±غŒط¯ظˆظپط±ظˆط´ ط§ط² ظ†ظ…ظˆظ†ظ‡ ظ…ط­ط¯ظˆط¯ غ¶غ° ظ…ط¹ط§ظ…ظ„ظ‡ ط§ط®غŒط± ظ…ط­ط§ط³ط¨ظ‡ ط´ط¯ظ‡ ط§ط³طھ.\n"
        f"ًں•’ ط²ظ…ط§ظ† ط§غŒط±ط§ظ†: {iran_time()}"
    )


# -------------------- Crypto scanner --------------------

def scan_crypto(state):
    print("Starting strict Nobitex crypto scan")

    markets = get_market_stats()
    usdt_market = markets.get("usdt-rls")

    if not usdt_market:
        raise RuntimeError("USDT/RLS price not found")

    usdt_price = safe_float(usdt_market.get("latest"))
    if usdt_price <= 0:
        raise RuntimeError("Invalid USDT price")

    # Scan only USDT purchased/sold against Iranian rial.
    candidates = [("usdt-rls", usdt_market)]
    print("Checking only USDT/IRT market")

    sent_alerts = 0

    for pair, _market_data in candidates:
        try:
            coin, quote = pair.split("-")
            coin = coin.upper()
            quote = quote.upper()
            symbol = coin + ("IRT" if quote == "RLS" else "USDT")

            candle_data = get_candles(symbol)
            if candle_data is None:
                print(f"Not enough candle data: {symbol}")
                continue

            times = candle_data["times"]
            opens = candle_data["opens"]
            highs = candle_data["highs"]
            lows = candle_data["lows"]
            closes = candle_data["closes"]
            volumes = candle_data["volumes"]

            confirm_i = len(closes) - 1
            signal_i = confirm_i - 1

            if signal_i < 78:
                continue
            if times[confirm_i] - times[signal_i] != CANDLE_SECONDS:
                print(f"Non-consecutive candles: {symbol}")
                continue

            setup_highs = highs[:signal_i + 1]
            setup_lows = lows[:signal_i + 1]
            setup_closes = closes[:signal_i + 1]
            setup_volumes = volumes[:signal_i + 1]

            setup_open = opens[signal_i]
            setup_close = closes[signal_i]
            confirm_open = opens[confirm_i]
            confirm_close = closes[confirm_i]

            if min(setup_open, setup_close, confirm_open, confirm_close) <= 0:
                continue

            setup_change = (setup_close - setup_open) / setup_open * 100
            setup_range = highs[signal_i] - lows[signal_i]
            close_position = (
                (setup_close - lows[signal_i]) / setup_range
                if setup_range > 0 else 0.5
            )

            ema9_value = ema(setup_closes, 9)
            ema21_value = ema(setup_closes, 21)
            rsi_value = rsi(setup_closes, 14)
            atr_value = atr(setup_highs, setup_lows, setup_closes, 14)

            if any(value is None for value in (
                ema9_value, ema21_value, rsi_value, atr_value
            )):
                continue
            if atr_value <= 0:
                continue

            prior_turnovers = [
                setup_volumes[index] * setup_closes[index]
                for index in range(max(0, signal_i - 20), signal_i)
            ]
            average_turnover = (
                sum(prior_turnovers) / len(prior_turnovers)
                if prior_turnovers else 0.0
            )
            current_turnover = setup_volumes[signal_i] * setup_close

            minimum_turnover = (
                VOLUME_USD_MIN * usdt_price
                if quote == "RLS" else VOLUME_USD_MIN
            )

            suspicious_volume = (
                average_turnover > 0
                and current_turnover >= minimum_turnover
                and current_turnover >= VOLUME_MULTIPLIER * average_turnover
            )

            pressure = get_trade_pressure(symbol)
            if pressure is None:
                print(f"No usable trade sample: {symbol}")
                continue

            buy_pct, sell_pct = pressure

            # -------------------- Early pre-pump watch --------------------

            early_prior_turnovers = [
                volumes[index] * closes[index]
                for index in range(max(0, confirm_i - 20), confirm_i)
            ]
            early_average_turnover = (
                sum(early_prior_turnovers) / len(early_prior_turnovers)
                if early_prior_turnovers else 0.0
            )
            early_turnover = volumes[confirm_i] * confirm_close
            early_ratio = (
                early_turnover / early_average_turnover
                if early_average_turnover > 0 else 0.0
            )
            early_change = (
                (confirm_close - confirm_open) / confirm_open * 100
                if confirm_open > 0 else 0.0
            )
            early_range = highs[confirm_i] - lows[confirm_i]
            early_close_position = (
                (confirm_close - lows[confirm_i]) / early_range
                if early_range > 0 else 0.5
            )
            early_ema9 = ema(closes[:confirm_i + 1], 9)
            early_rsi = rsi(closes[:confirm_i + 1], 14)

            early_volume_ok = (
                early_average_turnover > 0
                and early_turnover >= minimum_turnover
                and early_ratio >= 2.0
            )
            early_momentum_ok = (
                early_rsi is not None
                and 48 <= early_rsi <= 68
                and -0.2 <= early_change <= 2.5
            )
            early_price_ok = (
                early_close_position >= 0.65
                and early_ema9 is not None
                and confirm_close >= early_ema9
                and abs(confirm_close - early_ema9) / atr_value <= 0.8
            )
            early_buy_pressure_ok = buy_pct >= 60

            if all((
                early_volume_ok,
                early_momentum_ok,
                early_price_ok,
                early_buy_pressure_ok
            )):
                early_state_key = f"last_prepump_watch_{symbol}"
                early_candle_time = times[confirm_i]

                if state.get(early_state_key) != early_candle_time:
                    early_message = build_early_message(
                        coin, quote, confirm_close, early_ratio,
                        early_turnover, buy_pct, early_change,
                        early_rsi, early_close_position
                    )
                    send(early_message)
                    sent_alerts += 1
                    state[early_state_key] = early_candle_time
                    save_state(state)
                    print(f"Early pre-pump watch sent: {symbol}")
                    time.sleep(1.1)

            # -------------------- Strict signal filters --------------------

            buy_trend = ema9_value > ema21_value and setup_close > ema9_value
            sell_trend = ema9_value < ema21_value and setup_close < ema9_value

            buy_momentum = 50 <= rsi_value <= 70 and setup_change > 0
            sell_momentum = 30 <= rsi_value <= 50 and setup_change < 0

            buy_flow = suspicious_volume and buy_pct >= 65
            sell_flow = suspicious_volume and sell_pct >= 65

            buy_next_candle = (
                confirm_close > confirm_open
                and confirm_close > setup_close
            )
            sell_next_candle = (
                confirm_close < confirm_open
                and confirm_close < setup_close
            )

            distance_atr = abs(confirm_close - ema9_value) / atr_value
            price_not_extended = distance_atr <= 0.5

            ichi = ichimoku_confirmation(
                setup_highs, setup_lows, setup_closes, signal_i
            )
            if ichi is None:
                print(f"Ichimoku data insufficient: {symbol}")
                continue

            ichi_buy, ichi_sell = ichi

            buy_all = all((
                buy_trend,
                buy_momentum,
                buy_flow,
                buy_next_candle,
                price_not_extended,
                ichi_buy
            ))
            sell_all = all((
                sell_trend,
                sell_momentum,
                sell_flow,
                sell_next_candle,
                price_not_extended,
                ichi_sell
            ))

            if not buy_all and not sell_all:
                print(
                    f"No alert: {symbol} | buy={buy_all} sell={sell_all} "
                    f"volume={suspicious_volume} buy_pct={buy_pct:.1f} "
                    f"sell_pct={sell_pct:.1f} distance_atr={distance_atr:.2f}"
                )
                continue

            if buy_all and not sell_all:
                direction = "buy"
                if close_position <= 0.33:
                    flow_location = (
                        "ًںں¢ ظپط´ط§ط± ط®ط±غŒط¯ ط؛ط§ظ„ط¨ط› ط¨ط³طھظ‡â€Œط´ط¯ظ† ظ‚غŒظ…طھ ط¯ط± غŒع©â€Œط³ظˆظ… "
                        "ظ¾ط§غŒغŒظ†غŒ ع©ظ†ط¯ظ„ (ط§ط­طھظ…ط§ظ„ ط®ط±غŒط¯ ظ†ط²ط¯غŒع© ع©ظپ)"
                    )
                else:
                    flow_location = (
                        "ًںں¢ ظپط´ط§ط± ط®ط±غŒط¯ ط؛ط§ظ„ط¨ط› ط§ظ…ط§ ط®ط±غŒط¯ ظ†ط²ط¯غŒع© ع©ظپ ط§ط² "
                        "ط¬ط§غŒع¯ط§ظ‡ ع©ظ†ط¯ظ„ طھط£غŒغŒط¯ ظ†ط´ط¯"
                    )
            elif sell_all and not buy_all:
                direction = "sell"
                if close_position >= 0.67:
                    flow_location = (
                        "ًں”´ ظپط´ط§ط± ظپط±ظˆط´ ط؛ط§ظ„ط¨ط› ط¨ط³طھظ‡â€Œط´ط¯ظ† ظ‚غŒظ…طھ ط¯ط± غŒع©â€Œط³ظˆظ… "
                        "ط¨ط§ظ„ط§غŒغŒ ع©ظ†ط¯ظ„ (ط§ط­طھظ…ط§ظ„ ظپط±ظˆط´ ظ†ط²ط¯غŒع© ط³ظ‚ظپ)"
                    )
                else:
                    flow_location = (
                        "ًں”´ ظپط´ط§ط± ظپط±ظˆط´ ط؛ط§ظ„ط¨ط› ط§ظ…ط§ ظپط±ظˆط´ ظ†ط²ط¯غŒع© ط³ظ‚ظپ ط§ط² "
                        "ط¬ط§غŒع¯ط§ظ‡ ع©ظ†ط¯ظ„ طھط£غŒغŒط¯ ظ†ط´ط¯"
                    )
            else:
                print(f"No alert: conflicting directions for {symbol}")
                continue

            alert_state_key = f"last_strict_alert_{symbol}"
            confirmed_candle_time = times[confirm_i]

            if state.get(alert_state_key) == confirmed_candle_time:
                print(f"Duplicate alert skipped: {symbol}")
                continue

            message = build_signal_message(
                coin=coin,
                quote=quote,
                direction=direction,
                entry=confirm_close,
                setup_change=setup_change,
                ema9_value=ema9_value,
                ema21_value=ema21_value,
                rsi_value=rsi_value,
                current_turnover=current_turnover,
                average_turnover=average_turnover,
                minimum_turnover=minimum_turnover,
                buy_pct=buy_pct,
                sell_pct=sell_pct,
                flow_location=flow_location,
                close_position=close_position,
                distance_atr=distance_atr,
                atr_value=atr_value
            )

            send(message)
            sent_alerts += 1
            state[alert_state_key] = confirmed_candle_time
            save_state(state)
            print(f"Strict confirmed alert sent: {symbol} ({direction})")
            time.sleep(1.1)

        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            print(f"HTTP error for {symbol}: {error.code} {detail[:300]}")
            continue
        except Exception as error:
            print(f"Market {symbol} failed: {type(error).__name__}: {error}")
            continue

    print("Strict Nobitex crypto scan finished")
    return sent_alerts


# -------------------- Main --------------------

def main():
    print("Strict scanner started")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "Missing TELEGRAM_TOKEN or TELEGRAM_CHAT_ID. "
            "Add both GitHub repository secrets and pass them to the "
            "Run scanner workflow step."
        )

    state = load_state()

    try:
        sent_alerts = scan_crypto(state)
        if sent_alerts:
            status_message = (
                f"\u2705 \u0627\u0633\u06a9\u0646 USDT/IRT \u062a\u0645\u0627\u0645 \u0634\u062f. "
                f"\u062a\u0639\u062f\u0627\u062f \u0647\u0634\u062f\u0627\u0631\u0647\u0627\u06cc \u0627\u0631\u0633\u0627\u0644\u200c\u0634\u062f\u0647: {sent_alerts}"
            )
        else:
            status_message = (
                "\u2705 \u0627\u0633\u06a9\u0646 USDT/IRT \u062a\u0645\u0627\u0645 \u0634\u062f. "
                "\u0627\u06cc\u0646 \u0646\u0648\u0628\u062a \u0647\u0634\u062f\u0627\u0631 \u062e\u0631\u06cc\u062f\u060c \u0641\u0631\u0648\u0634 \u06cc\u0627 \u067e\u06cc\u0634\u200c\u0647\u0634\u062f\u0627\u0631 \u067e\u0627\u0645\u067e \u067e\u06cc\u062f\u0627 \u0646\u0634\u062f."
            )
        send(status_message)
        print("Telegram scan status sent")
    except Exception as error:
        print(f"Nobitex crypto scan failed: {type(error).__name__}: {error}")
        raise
    finally:
        save_state(state)

    print("Strict scanner finished")


if __name__ == "__main__":
    main()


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

REQUEST_DELAY = 0.35

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
IRAN = ZoneInfo("Asia/Tehran")


# -------------------- General helpers --------------------

def get_json(url):
    """Fetch JSON with limited retries for temporary API errors."""

    for attempt in range(4):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "application/json"
                }
            )

            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))

        except urllib.error.HTTPError as error:
            code = error.code

            # 403: retry once only; repeated requests may worsen blocking.
            if code == 403 and attempt == 0:
                print("HTTP 403 received; retrying once after 8 seconds")
                time.sleep(8)
                continue

            # Temporary server or rate-limit errors.
            if code in (429, 500, 502, 503, 504) and attempt < 3:
                wait = (2, 5, 10)[attempt]
                print(f"HTTP {code}; retrying in {wait} seconds")
                time.sleep(wait)
                continue

            raise

        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt >= 3:
                raise

            wait = (2, 5, 10)[attempt]
            print(f"Network error; retrying in {wait} seconds")
            time.sleep(wait)

    raise RuntimeError("Could not retrieve API data")


def send(message):
    url = (
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    )

    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message
    }).encode()

    request = urllib.request.Request(url, data=payload)

    with urllib.request.urlopen(request, timeout=30) as response:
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


def volume_bar(current_turnover, average_turnover, height=8):
    if average_turnover <= 0 or current_turnover < 0:
        return "\n".join(["⬜"] * height), 0.0

    ratio = current_turnover / average_turnover
    filled = max(
        0,
        min(height, round(height * ratio / VOLUME_MULTIPLIER))
    )

    cells = [
        "🟦" if row < filled else "⬜"
        for row in range(height)
    ]

    cells.reverse()
    return "\n".join(cells), ratio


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


# -------------------- Crypto scanner --------------------

def scan_crypto(state):
    print("Starting full Nobitex market scan")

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

    # Collect all available RLS and USDT markets.
    candidates = []

    for pair, item in markets.items():
        if not (pair.endswith("-rls") or pair.endswith("-usdt")):
            continue

        try:
            latest = float(item.get("latest", 0))
            turnover = float(item.get("volumeDst", 0))

            if latest > 0:
                candidates.append((turnover, pair))

        except (TypeError, ValueError):
            continue

    # Sorting changes order only; it does not limit the count.
    candidates.sort(reverse=True)

    print(f"Found {len(candidates)} markets to check")

    checked = 0
    early_alerts = 0
    confirmed_alerts = 0
    failed_markets = 0
    skipped_markets = 0

    for _, pair in candidates:
        coin, quote = pair.split("-")
        coin = coin.upper()
        quote = quote.upper()

        symbol = coin + ("IRT" if quote == "RLS" else "USDT")

        try:
            # Get candles.
            time.sleep(REQUEST_DELAY)

            now = int(time.time())

            query = urllib.parse.urlencode({
                "symbol": symbol,
                "resolution": CANDLE_MINUTES,
                "to": now,
                "countback": 120
            })

            candles = get_json(
                NOBITEX + "/market/udf/history?" + query
            )

            if candles.get("s") != "ok":
                skipped_markets += 1
                continue

            arrays = [
                candles.get(key, [])
                for key in ("t", "o", "h", "l", "c", "v")
            ]

            if min(map(len, arrays)) < 80:
                skipped_markets += 1
                continue

            # Ignore the currently forming candle.
            count = min(map(len, arrays)) - 1

            times = [int(value) for value in arrays[0][:count]]
            opens = [float(value) for value in arrays[1][:count]]
            highs = [float(value) for value in arrays[2][:count]]
            lows = [float(value) for value in arrays[3][:count]]
            closes = [float(value) for value in arrays[4][:count]]
            volumes = [float(value) for value in arrays[5][:count]]

            confirm_i = len(closes) - 1
            signal_i = confirm_i - 1

            if signal_i < 78:
                skipped_markets += 1
                continue

            if times[confirm_i] - times[signal_i] != 300:
                skipped_markets += 1
                continue

            checked += 1

            setup_highs = highs[:signal_i + 1]
            setup_lows = lows[:signal_i + 1]
            setup_closes = closes[:signal_i + 1]
            setup_volumes = volumes[:signal_i + 1]

            setup_open = opens[signal_i]
            setup_close = closes[signal_i]
            confirm_open = opens[confirm_i]
            confirm_close = closes[confirm_i]

            if min(
                setup_open,
                setup_close,
                confirm_open,
                confirm_close
            ) <= 0:
                continue

            setup_change = (
                (setup_close - setup_open) / setup_open * 100
            )

            setup_range = (
                setup_highs[signal_i] - setup_lows[signal_i]
            )

            close_position = (
                (setup_close - setup_lows[signal_i]) / setup_range
                if setup_range > 0 else 0.5
            )

            ema9 = ema(setup_closes, 9)
            ema21 = ema(setup_closes, 21)
            rsi14 = rsi(setup_closes, 14)
            atr14 = atr(setup_highs, setup_lows, setup_closes, 14)

            if any(value is None for value in (
                ema9, ema21, rsi14, atr14
            )):
                continue

            if atr14 <= 0:
                continue

            # Previous 20 candle turnover average.
            prior_turnovers = [
                setup_volumes[i] * setup_closes[i]
                for i in range(max(0, signal_i - 20), signal_i)
            ]

            average_turnover = (
                sum(prior_turnovers) / len(prior_turnovers)
                if prior_turnovers else 0
            )

            current_turnover = (
                setup_volumes[signal_i] * setup_close
            )

            minimum_turnover = (
                VOLUME_USD_MIN * usdt_price
                if quote == "RLS"
                else VOLUME_USD_MIN
            )

            suspicious_volume = (
                average_turnover > 0
                and current_turnover >= minimum_turnover
                and current_turnover >= (
                    VOLUME_MULTIPLIER * average_turnover
                )
            )

            # Recent trades sample.
            time.sleep(REQUEST_DELAY)

            trade_data = get_json(
                NOBITEX + f"/v2/trades/{symbol}"
            )

            trades = trade_data.get("trades", [])[:60]

            buy_value = 0.0
            sell_value = 0.0

            for trade in trades:
                try:
                    value = (
                        float(trade["price"]) *
                        float(trade["volume"])
                    )

                    trade_type = str(
                        trade.get("type", "")
                    ).lower()

                    if trade_type == "buy":
                        buy_value += value
                    elif trade_type == "sell":
                        sell_value += value

                except (KeyError, TypeError, ValueError):
                    continue

            total_trade_value = buy_value + sell_value

            if total_trade_value <= 0:
                skipped_markets += 1
                continue

            buy_pct = buy_value / total_trade_value * 100
            sell_pct = sell_value / total_trade_value * 100

            # -------------------- Early warning --------------------

            early_prior_turnovers = [
                volumes[i] * closes[i]
                for i in range(max(0, confirm_i - 20), confirm_i)
            ]

            early_average_turnover = (
                sum(early_prior_turnovers) /
                len(early_prior_turnovers)
                if early_prior_turnovers else 0.0
            )

            early_turnover = volumes[confirm_i] * confirm_close

            early_ratio = (
                early_turnover / early_average_turnover
                if early_average_turnover > 0 else 0.0
            )

            early_change = (
                (confirm_close - confirm_open) / confirm_open * 100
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
                and abs(confirm_close - early_ema9) / atr14 <= 0.8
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
                    early_message = (
                        f"🟡 شکار پامپ | هشدار زودهنگام {coin}\n\n"
                        f"💰 قیمت فعلی: {display_price(confirm_close, quote)}\n"
                        f"📦 حجم: {early_ratio:.2f} برابر میانگین ۲۰ کندل\n"
                        f"💵 گردش مالی: {money(early_turnover, quote)}\n"
                        f"🟩 فشار خرید: {buy_pct:.1f}%\n"
                        f"📈 تغییر کندل: {early_change:+.2f}%\n"
                        f"⚖️ RSI14: {early_rsi:.1f}\n"
                        f"📍 جایگاه بسته‌شدن کندل: "
                        f"{early_close_position * 100:.0f}%\n\n"
                        "🔎 نشانه‌های اولیه افزایش فعالیت دیده شده است.\n"
                        "⏳ این هشدار هنوز سیگنال خرید تأییدشده نیست.\n"
                        "⚠️ احتمال حرکت است، نه پیش‌بینی قطعی پامپ.\n"
                        f"🕒 زمان ایران: {iran_time()}"
                    )

                    send(early_message)

                    state[early_state_key] = early_candle_time
                    save_state(state)
                    early_alerts += 1

                    print(f"Early alert sent: {symbol}")
                    time.sleep(REQUEST_DELAY)

            # -------------------- Confirmed signal filters --------------------

            buy_trend = ema9 > ema21 and setup_close > ema9
            sell_trend = ema9 < ema21 and setup_close < ema9

            buy_momentum = 50 <= rsi14 <= 70 and setup_change > 0
            sell_momentum = 30 <= rsi14 <= 50 and setup_change < 0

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

            distance_atr = abs(confirm_close - ema9) / atr14
            price_not_extended = distance_atr <= 0.5

            ichi = ichimoku_confirmation(
                setup_highs,
                setup_lows,
                setup_closes,
                signal_i
            )

            if ichi is None:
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
                continue

            if buy_all and not sell_all:
                direction = "buy"
                signal = "🟢 خرید؛ فیلترهای اصلی تأیید شدند"
                flow_location = (
                    "🟢 فشار خرید غالب است"
                    if close_position > 0.33
                    else "🟢 فشار خرید غالب؛ بسته‌شدن نزدیک کف کندل"
                )

            elif sell_all and not buy_all:
                direction = "sell"
                signal = "🔴 فروش؛ فیلترهای اصلی تأیید شدند"
                flow_location = (
                    "🔴 فشار فروش غالب است"
                    if close_position < 0.67
                    else "🔴 فشار فروش غالب؛ بسته‌شدن نزدیک سقف کندل"
                )

            else:
                continue

            # -------------------- Targets and stop loss --------------------

            entry = confirm_close

            if direction == "buy":
                stop = entry - 1.5 * atr14
                target1 = entry + 1.5 * atr14
                target2 = entry + 3.0 * atr14
                target3 = entry + 4.5 * atr14
            else:
                stop = entry + 1.5 * atr14
                target1 = entry - 1.5 * atr14
                target2 = entry - 3.0 * atr14
                target3 = entry - 4.5 * atr14

            stop_pct = (stop - entry) / entry * 100
            target1_pct = (target1 - entry) / entry * 100
            target2_pct = (target2 - entry) / entry * 100
            target3_pct = (target3 - entry) / entry * 100

            # -------------------- Duplicate protection --------------------

            alert_state_key = f"last_strict_alert_{symbol}"
            confirmed_candle_time = times[confirm_i]

            if state.get(alert_state_key) == confirmed_candle_time:
                continue

            message = (
                f"🚨 سیگنال نهایی نوبیتکس | {coin}\n\n"
                f"📌 نتیجه: {signal}\n"
                f"💰 قیمت مرجع: {display_price(entry, quote)}\n"
                f"📊 تغییر کندل سیگنال: {setup_change:+.2f}%\n"
                f"📈 EMA9: {display_indicator(ema9, quote):,.4f} | "
                f"EMA21: {display_indicator(ema21, quote):,.4f}\n"
                f"⚖️ RSI14: {rsi14:.1f}\n"
                f"☁️ ایچیموکو: تأیید شد\n"
                f"📦 نمودار عمودی حجم:\n"
                f"{volume_bar(current_turnover, average_turnover)[0]}\n"
                f"⚪ میانگین گردش مالی ۲۰ کندل: "
                f"{money(average_turnover, quote)}\n"
                f"🔵 گردش مالی کندل سیگنال: "
                f"{money(current_turnover, quote)}\n"
                f"📈 حجم: {current_turnover / average_turnover:.2f} برابر میانگین\n"
                f"📊 قدرت خرید: {buy_pct:.1f}% | "
                f"قدرت فروش: {sell_pct:.1f}%\n"
                f"{flow_location}\n"
                f"📍 جایگاه بسته‌شدن کندل: "
                f"{close_position * 100:.0f}%\n"
                f"🕯️ کندل بعدی: تأیید شد\n"
                f"📏 فاصله از EMA9: {distance_atr:.2f} ATR\n\n"
                f"🎯 هدف اول: {display_price(target1, quote)} "
                f"({target1_pct:+.2f}%)\n"
                f"🎯 هدف دوم: {display_price(target2, quote)} "
                f"({target2_pct:+.2f}%)\n"
                f"🎯 هدف سوم: {display_price(target3, quote)} "
                f"({target3_pct:+.2f}%)\n"
                f"🛑 حد ضرر: {display_price(stop, quote)} "
                f"({stop_pct:+.2f}%)\n\n"
                "⚠️ هشدار تحلیلی است؛ تضمین سود یا دستور معامله نیست.\n"
                "⚠️ فشار خریدوفروش بر اساس نمونه محدود معاملات اخیر است.\n"
                f"🕒 زمان ایران: {iran_time()}"
            )

            send(message)

            state[alert_state_key] = confirmed_candle_time
            save_state(state)
            confirmed_alerts += 1

            print(f"Confirmed alert sent: {symbol}")
            time.sleep(REQUEST_DELAY)

        except Exception as error:
            failed_markets += 1
            print(f"Market {symbol} failed: {error}")
            continue

    print("--------------------------------")
    print("FULL MARKET SCAN FINISHED")
    print(f"Markets found: {len(candidates)}")
    print(f"Markets with usable candles: {checked}")
    print(f"Markets skipped: {skipped_markets}")
    print(f"Early alerts sent: {early_alerts}")
    print(f"Confirmed alerts sent: {confirmed_alerts}")
    print(f"Markets with errors: {failed_markets}")
    print("--------------------------------")


# -------------------- Main --------------------

def main():
    print("Scanner started")
    state = load_state()

    try:
        scan_crypto(state)
    except Exception as error:
        print(f"Scanner failed: {error}")

    save_state(state)
    print("Scanner finished")


if __name__ == "__main__":
    main()

import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

# -------------------- Settings --------------------

NOBITEX = "https://apiv2.nobitex.ir"
RATE_BASE = "https://nerkhara.com/api/v1/latest/"
STATE_FILE = "state.json"

VOLUME_USD_MIN = 50000
VOLUME_MULTIPLIER = 4
TOP_MARKETS = 20
CANDLE_MINUTES = "5"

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
    divisor = 10 if quote == "RLS" else 1
    return value / divisor


def bar(buy_pct, sell_pct, width=20):
    total = buy_pct + sell_pct
    if total <= 0:
        return "⬜" * width

    buy_blocks = max(0, min(width, round(width * buy_pct / total)))
    sell_blocks = width - buy_blocks
    return "🟩" * buy_blocks + "🟥" * sell_blocks


def volume_bar(current_turnover, average_turnover, height=8):
    """Render candle turnover as a vertical bar.

    The full height represents VOLUME_MULTIPLIER times the average turnover.
    """
    if average_turnover <= 0 or current_turnover < 0:
        return "\n".join(["⬜"] * height), 0.0

    ratio = current_turnover / average_turnover
    filled = max(0, min(height, round(height * ratio / VOLUME_MULTIPLIER)))
    cells = ["🟦" if row < filled else "⬜" for row in range(height)]
    cells.reverse()  # Filled blocks rise upward from the bottom.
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
    """
    Evaluate the cloud as it was visible at `index`.
    Senkou spans plotted at index were calculated 26 candles earlier.
    No future candle values are used.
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


# -------------------- Crypto scanner --------------------

def scan_crypto(state):
    print("Starting strict Nobitex crypto scan")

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
                continue

            arrays = [
                candles.get(key, [])
                for key in ("t", "o", "h", "l", "c", "v")
            ]
            if min(map(len, arrays)) < 80:
                continue

            # Ignore the currently forming candle.
            count = min(map(len, arrays)) - 1
            times = [int(value) for value in arrays[0][:count]]
            opens = [float(value) for value in arrays[1][:count]]
            highs = [float(value) for value in arrays[2][:count]]
            lows = [float(value) for value in arrays[3][:count]]
            closes = [float(value) for value in arrays[4][:count]]
            volumes = [float(value) for value in arrays[5][:count]]

            # The signal setup candle must be followed by the next 5-minute
            # completed candle. The latest completed candle is confirmation.
            confirm_i = len(closes) - 1
            signal_i = confirm_i - 1
            if signal_i < 78:
                continue
            if times[confirm_i] - times[signal_i] != 300:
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

            # Candle close location is a proxy for price position, not the
            # exact execution price of each individual buy/sell trade.
            setup_range = setup_highs[signal_i] - setup_lows[signal_i]
            close_position = (
                (setup_close - setup_lows[signal_i]) / setup_range
                if setup_range > 0 else 0.5
            )

            ema9 = ema(setup_closes, 9)
            ema21 = ema(setup_closes, 21)
            rsi14 = rsi(setup_closes, 14)
            atr14 = atr(setup_highs, setup_lows, setup_closes, 14)

            if any(value is None for value in (ema9, ema21, rsi14, atr14)):
                continue
            if atr14 <= 0:
                continue

            # Abnormal turnover on the setup candle versus the prior 20
            # completed candles only.
            prior_turnovers = [
                setup_volumes[i] * setup_closes[i]
                for i in range(max(0, signal_i - 20), signal_i)
            ]
            average_turnover = (
                sum(prior_turnovers) / len(prior_turnovers)
                if prior_turnovers else 0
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

            # Buy/sell pressure is based on the API's limited recent-trades
            # sample, not the complete volume of the setup candle.
            trade_data = get_json(NOBITEX + f"/v2/trades/{symbol}")
            trades = trade_data.get("trades", [])[:60]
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
            if total_trade_value <= 0:
                continue

            buy_pct = buy_value / total_trade_value * 100
            sell_pct = sell_value / total_trade_value * 100

            # -------------------- Early pre-pump watch --------------------
            # This is an early WATCH, not a buy signal. It evaluates the
            # latest completed candle before waiting for the strict next-candle
            # confirmation used by the main signal below.
            early_prior_turnovers = [
                volumes[i] * closes[i]
                for i in range(max(0, confirm_i - 20), confirm_i)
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
            early_minimum_turnover = minimum_turnover

            # A modest volume surge, positive buy pressure, price holding
            # near the top of its candle, and no already-extended price move.
            early_volume_ok = (
                early_average_turnover > 0
                and early_turnover >= early_minimum_turnover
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

            if all((early_volume_ok, early_momentum_ok,
                    early_price_ok, early_buy_pressure_ok)):
                early_state_key = f"last_prepump_watch_{symbol}"
                early_candle_time = times[confirm_i]
                if state.get(early_state_key) != early_candle_time:
                    early_message = (
                        f"🟡 شکار پامپ | هشدار زودهنگام {coin}\n\n"
                        f"💰 قیمت فعلی: {display_price(confirm_close, quote)}\n"
                        f"📦 حجم کندل: {early_ratio:.2f} برابر میانگین ۲۰ کندل قبل\n"
                        f"💵 گردش مالی کندل: {money(early_turnover, quote)}\n"
                        f"🟩 فشار خرید در نمونه ۶۰ معامله اخیر: {buy_pct:.1f}%\n"
                        f"📈 تغییر کندل ۵ دقیقه‌ای: {early_change:+.2f}%\n"
                        f"⚖️ RSI14: {early_rsi:.1f}\n"
                        f"📍 بسته‌شدن کندل: {early_close_position * 100:.0f}% از کف تا سقف\n\n"
                        "🔎 نشانه‌های اولیه افزایش فعالیت و فشار خرید دیده شده؛ هنوز سیگنال خرید تأیید نشده است.\n"
                        "⏳ منتظر تأیید کندل بعدی و فیلترهای اصلی بمان.\n"
                        "⚠️ این هشدار احتمال حرکت را نشان می‌دهد، نه پیش‌بینی قطعی پامپ یا دستور خرید.\n"
                        "⚠️ فشار خرید از نمونه محدود معاملات اخیر است، نه کل معاملات همان کندل.\n"
                        f"🕒 زمان ایران: {iran_time()}"
                    )
                    send(early_message)
                    state[early_state_key] = early_candle_time
                    print(f"Early pre-pump watch sent: {symbol}")
                    time.sleep(1.1)

            # 1) EMA trend and 2) RSI/momentum.
            buy_trend = ema9 > ema21 and setup_close > ema9
            sell_trend = ema9 < ema21 and setup_close < ema9

            buy_momentum = 50 <= rsi14 <= 70 and setup_change > 0
            sell_momentum = 30 <= rsi14 <= 50 and setup_change < 0

            # 3) Abnormal candle turnover and 4) minimum trade pressure.
            buy_flow = suspicious_volume and buy_pct >= 65
            sell_flow = suspicious_volume and sell_pct >= 65

            # 5) Next completed 5-minute candle must confirm direction.
            buy_next_candle = (
                confirm_close > confirm_open
                and confirm_close > setup_close
            )
            sell_next_candle = (
                confirm_close < confirm_open
                and confirm_close < setup_close
            )

            # 6) Do not chase price when it is more than half an ATR
            # away from the setup EMA9.
            distance_atr = abs(confirm_close - ema9) / atr14
            price_not_extended = distance_atr <= 0.5

            # 7) Ichimoku cloud confirmation, calculated without look-ahead.
            ichi = ichimoku_confirmation(
                setup_highs, setup_lows, setup_closes, signal_i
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

            # Absolutely no Telegram message unless every filter passes.
            if not buy_all and not sell_all:
                print(
                    f"No alert: {symbol} | "
                    f"buy={buy_all} sell={sell_all} "
                    f"volume={suspicious_volume} "
                    f"buy_pct={buy_pct:.1f} sell_pct={sell_pct:.1f} "
                    f"distance_atr={distance_atr:.2f}"
                )
                continue

            if buy_all and not sell_all:
                direction = "buy"
                signal = "🟢 خرید؛ تمام ۷ فیلتر تأیید شدند"
                if close_position <= 0.33:
                    flow_location = "🟢 فشار خرید غالب؛ بسته‌شدن قیمت در یک‌سوم پایینی کندل (احتمال خرید نزدیک کف)"
                else:
                    flow_location = "🟢 فشار خرید غالب؛ اما خرید نزدیک کف از جایگاه کندل تأیید نشد"
            elif sell_all and not buy_all:
                direction = "sell"
                signal = "🔴 فروش؛ تمام ۷ فیلتر تأیید شدند"
                if close_position >= 0.67:
                    flow_location = "🔴 فشار فروش غالب؛ بسته‌شدن قیمت در یک‌سوم بالایی کندل (احتمال فروش نزدیک سقف)"
                else:
                    flow_location = "🔴 فشار فروش غالب؛ اما فروش نزدیک سقف از جایگاه کندل تأیید نشد"
            else:
                # Conflicting full confirmations are rejected.
                print(f"No alert: conflicting directions for {symbol}")
                continue

            # Reference levels use ATR from the setup candle and the
            # confirmed candle close as the reference entry.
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

            # Do not resend the same confirmed candle signal on repeated runs.
            alert_state_key = f"last_strict_alert_{symbol}"
            confirmed_candle_time = times[confirm_i]
            if state.get(alert_state_key) == confirmed_candle_time:
                print(f"Duplicate alert skipped: {symbol}")
                continue

            message = (
                f"🚨 سیگنال نهایی نوبیتکس | {coin}\n\n"
                f"📌 نتیجه: {signal}\n"
                f"💰 قیمت مرجع ورود: {display_price(entry, quote)}\n"
                f"📊 تغییر کندل سیگنال: {setup_change:+.2f}%\n"
                f"📈 EMA9: {display_indicator(ema9, quote):,.4f} | "
                f"EMA21: {display_indicator(ema21, quote):,.4f}\n"
                f"⚖️ RSI14: {rsi14:.1f}\n"
                f"☁️ ایچیموکو: تأیید شد\n"
                f"📦 نمودار عمودی حجم کندل (هرچه بلندتر، حجم بیشتر):\n"
                f"{volume_bar(current_turnover, average_turnover)[0]}\n"
                f"⚪ حجم معمولی؛ میانگین ۲۰ کندل قبل: {money(average_turnover, quote)}\n"
                f"🔵 حجم کندل سیگنال: {money(current_turnover, quote)}\n"
                f"🚨 آستانه حجم مشکوک: {money(max(minimum_turnover, VOLUME_MULTIPLIER * average_turnover), quote)}\n"
                f"📈 حجم: {current_turnover / average_turnover:.2f} برابر میانگین\n"
                f"📊 قدرت خرید: {buy_pct:.1f}% | قدرت فروش: {sell_pct:.1f}%\n"
                f"{flow_location}\n"
                f"📍 جایگاه بسته‌شدن کندل: {close_position * 100:.0f}% از کف تا سقف\n"
                f"🕯️ کندل بعدی: تأیید شد\n"
                f"📏 فاصله از EMA9: {distance_atr:.2f} ATR\n\n"
                f"🎯 حد سود اول: {display_price(target1, quote)} ({target1_pct:+.2f}%)\n"
                f"🎯 حد سود دوم: {display_price(target2, quote)} ({target2_pct:+.2f}%)\n"
                f"🎯 حد سود سوم: {display_price(target3, quote)} ({target3_pct:+.2f}%)\n"
                f"🛑 حد ضرر: {display_price(stop, quote)} ({stop_pct:+.2f}%)\n\n"
                "⚠️ هشدار تحلیلی است؛ تضمین سود یا دستور معامله نیست.\n"
                "⚠️ قدرت خریدوفروش از نمونه محدود ۶۰ معامله اخیر محاسبه شده است.\n"
                f"🕒 زمان ایران: {iran_time()}"
            )

            send(message)
            state[alert_state_key] = confirmed_candle_time
            print(f"Strict confirmed alert sent: {symbol} ({direction})")
            time.sleep(1.1)

        except Exception as error:
            print(f"Market {symbol} failed: {error}")
            continue

    print("Strict Nobitex crypto scan finished")


# -------------------- Main --------------------

def main():
    print("Strict scanner started")
    state = load_state()

    try:
        scan_crypto(state)
    except Exception as error:
        print(f"Nobitex crypto scan failed: {error}")

    # Macro notifications are intentionally disabled.
    save_state(state)
    print("Strict scanner finished")


if __name__ == "__main__":
    main()

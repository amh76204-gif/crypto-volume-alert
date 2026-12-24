
import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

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


def get_json(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"))


def send(message):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message
    }).encode()

    req = urllib.request.Request(url, data=payload)

    with urllib.request.urlopen(req, timeout=25) as response:
        result = json.loads(response.read().decode("utf-8"))

        if not result.get("ok"):
            raise RuntimeError("Telegram rejected message")


def iran_time():
    return datetime.now(IRAN).strftime("%Y/%m/%d - %H:%M:%S")


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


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

    gains = [max(x, 0) for x in changes[-period:]]
    losses = [max(-x, 0) for x in changes[-period:]]

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def atr(highs, lows, closes, period=14):
    if len(closes) < period + 1:
        return None

    true_ranges = []

    for i in range(1, len(closes)):
        true_ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1])
        ))

    return sum(true_ranges[-period:]) / period


def bar(buy_pct, sell_pct, width=20):
    if buy_pct + sell_pct <= 0:
        return "⬜" * width

    buy_blocks = max(
        0,
        min(width, round(width * buy_pct / 100))
    )

    sell_blocks = width - buy_blocks

    return "🟩" * buy_blocks + "🟥" * sell_blocks


def money(value, quote):
    if quote == "RLS":
        return f"{value / 10:,.0f} تومان"

    return f"{value:,.2f} تتر"


def scan_crypto(state):
    print("Starting Nobitex crypto scan")

    stats_data = get_json(NOBITEX + "/market/stats")

    if stats_data.get("status") != "ok":
        raise RuntimeError("Nobitex market stats unavailable")

    markets = stats_data.get("stats", {})

    usdt = markets.get("usdt-rls")

    if not usdt:
        raise RuntimeError("USDT/RLS price not found")

    usdt_price = float(usdt["latest"])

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
            turnover = float(item.get("volumeDst", 0))

            if (
                turnover > 0
                and float(item.get("latest", 0)) > 0
            ):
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

        symbol = coin + (
            "IRT" if quote == "RLS" else "USDT"
        )

        try:
            now = int(time.time())

            query = urllib.parse.urlencode({
                "symbol": symbol,
                "resolution": CANDLE_MINUTES,
                "to": now,
                "countback": 60
            })

            candles = get_json(
                NOBITEX + "/market/udf/history?" + query
            )

            if candles.get("s") != "ok":
                continue

            keys = ("t", "o", "h", "l", "c", "v")

            arrays = [
                candles.get(k, [])
                for k in keys
            ]

            if min(map(len, arrays)) < 30:
                continue

            # استفاده از کندل‌های تکمیل‌شده
            count = min(map(len, arrays)) - 1

            opens = [
                float(x) for x in arrays[1][:count]
            ]

            highs = [
                float(x) for x in arrays[2][:count]
            ]

            lows = [
                float(x) for x in arrays[3][:count]
            ]

            closes = [
                float(x) for x in arrays[4][:count]
            ]

            volumes = [
                float(x) for x in arrays[5][:count]
            ]

            open_price = opens[-1]
            close_price = closes[-1]

            if open_price <= 0 or close_price <= 0:
                continue

            change = (
                (close_price - open_price)
                / open_price
                * 100
            )

            ema9 = ema(closes, 9)
            ema21 = ema(closes, 21)
            rsi14 = rsi(closes, 14)
            atr14 = atr(highs, lows, closes, 14)

            if None in (ema9, ema21, rsi14, atr14):
                continue

            recent_turnovers = [
                volumes[i] * closes[i]
                for i in range(
                    max(0, len(closes) - 21),
                    len(closes) - 1
                )
            ]

            avg_turnover = (
                sum(recent_turnovers) / len(recent_turnovers)
                if recent_turnovers else 0
            )

            current_turnover = volumes[-1] * close_price

            min_turnover = (
                VOLUME_USD_MIN * usdt_price
                if quote == "RLS"
                else VOLUME_USD_MIN
            )

            suspicious_volume = (
                avg_turnover > 0
                and current_turnover >= min_turnover
                and current_turnover >= (
                    VOLUME_MULTIPLIER * avg_turnover
                )
            )

            # ۶۰ معامله اخیر؛ نه لزوماً کل معاملات کندل پنج‌دقیقه‌ای
            trade_data = get_json(
                NOBITEX + f"/v2/trades/{symbol}"
            )

            trades = trade_data.get("trades", [])[:60]

            buy_value = 0.0
            sell_value = 0.0

            for trade in trades:
                try:
                    value = (
                        float(trade["price"])
                        * float(trade["volume"])
                    )

                    if trade.get("type") == "buy":
                        buy_value += value

                    elif trade.get("type") == "sell":
                        sell_value += value

                except (KeyError, TypeError, ValueError):
                    continue

            total_trade_value = buy_value + sell_value

            if total_trade_value > 0:
                buy_pct = (
                    buy_value / total_trade_value * 100
                )

                sell_pct = (
                    sell_value / total_trade_value * 100
                )
            else:
                buy_pct = 0.0
                sell_pct = 0.0

            bullish = (
                ema9 > ema21
                and close_price > ema9
                and 50 <= rsi14 <= 70
                and buy_pct >= 55
            )

            bearish = (
                ema9 < ema21
                and close_price < ema9
                and 30 <= rsi14 <= 50
                and sell_pct >= 55
            )

            if bullish:
                signal = "🟢 تمایل صعودی (بررسی خرید)"
                direction = "buy"

            elif bearish:
                signal = "🔴 تمایل نزولی (بررسی فروش)"
                direction = "sell"

            else:
                signal = "🟡 صبر؛ شروط هم‌جهت نیستند"
                direction = "wait"

            # سطوح مرجع بر اساس ATR
            entry = close_price

            if atr14 > 0 and direction == "buy":
                stop = entry - 1.5 * atr14
                target1 = entry + 1.5 * atr14
                target2 = entry + 3.0 * atr14

            elif atr14 > 0 and direction == "sell":
                stop = entry + 1.5 * atr14
                target1 = entry - 1.5 * atr14
                target2 = entry - 3.0 * atr14

            else:
                stop = None
                target1 = None
                target2 = None

            if (
                not suspicious_volume
                and abs(change) < 1.0
                and direction == "wait"
            ):
                continue

            price_label = (
                "تومان" if quote == "RLS" else "دلار"
            )

            display_price = (
                close_price / 10
                if quote == "RLS"
                else close_price
            )

            price_text = (
                f"{display_price:,.0f}"
                if quote == "RLS"
                else f"{display_price:,.6f}"
            )

            volume_text = (
                money(total_trade_value, quote)
                if total_trade_value
                else "داده کافی نیست"
            )

            buy_text = (
                money(buy_value, quote)
                if total_trade_value
                else "نامشخص"
            )

            sell_text = (
                money(sell_value, quote)
                if total_trade_value
                else "نامشخص"
            )

            message = (
                f"🚨 بررسی بازار نوبیتکس | {coin}\n\n"

                f"💰 قیمت: {price_text} {price_label}\n"

                f"📊 تغییر کندل ۵ دقیقه‌ای: "
                f"{change:+.2f}%\n"

                f"📈 EMA9: {ema9 / (10 if quote == 'RLS' else 1):,.4f} | "
                f"EMA21: {ema21 / (10 if quote == 'RLS' else 1):,.4f}\n"

                f"⚖️ RSI14: {rsi14:.1f}\n"

                f"📦 حجم غیرعادی کندل: "
                f"{'بله' if suspicious_volume else 'خیر'}\n\n"

                f"قدرت خرید و فروش (۶۰ معامله اخیر):\n"

                f"{bar(buy_pct, sell_pct)}\n"

                f"🟩 خرید: {buy_pct:.1f}% | "
                f"🟥 فروش: {sell_pct:.1f}%\n\n"

                f"ارزش معاملات ۶۰ معامله اخیر:\n"

                f"🟩 خرید: {buy_text}\n"

                f"🟥 فروش: {sell_text}\n"

                f"📊 کل: {volume_text}\n\n"

                f"📌 نتیجه بررسی: {signal}\n"
            )

            if stop is not None:
                divisor = (
                    10 if quote == "RLS" else 1
                )

                message += (
                    f"\n📍 ورود مرجع: "
                    f"{entry/divisor:,.4f}\n"

                    f"🛑 حد ضرر مرجع: "
                    f"{stop/divisor:,.4f}\n"

                    f"🎯 هدف اول: "
                    f"{target1/divisor:,.4f}\n"

                    f"🎯 هدف دوم: "
                    f"{target2/divisor:,.4f}\n"
                )

            message += (
                "\n⚠️ این‌ها هشدار و سطوح محاسباتی‌اند، "
                "نه تضمین سود یا دستور معامله."

                "\n🕒 زمان ایران: " + iran_time()
            )

            send(message)

            print(f"Alert sent: {symbol}")

            time.sleep(1.1)

        except Exception as e:
            print(f"Market {symbol} failed: {e}")
            continue

    print("Nobitex crypto scan finished")


def scan_macro(state):
    print("Starting dollar, gold and oil scan")

    assets = [
        ("usd", "💵 دلار آزاد ایران"),
        ("gold-18k", "🪙 طلای ۱۸ عیار"),
        ("brent", "🛢️ نفت خام برنت")
    ]

    now = time.time()
    last_run = state.get("macro_last_run", 0)

    if now - last_run < 900:
        print("Macro scan skipped; 15 minutes not elapsed")
        return

    state["macro_last_run"] = now

    changed_assets = []
    source_times = []

    for asset_id, title in assets:
        try:
            data = get_json(
                RATE_BASE + asset_id + ".json"
            )

            item = data["item"]
            price = float(item["price"])

            unit = (
                "تومان"
                if item.get("unit") == "IRT"
                else item.get("unit", "")
            )

            updated = item.get(
                "updated_utc",
                "نامشخص"
            )

            if item.get("stale", False):
                continue

            old_price = state.get(
                "macro_" + asset_id
            )

            if old_price is None:
                state["macro_" + asset_id] = price
                continue

            old_price = float(old_price)

            if old_price <= 0 or price == old_price:
                continue

            change = (
                (price - old_price)
                / old_price
                * 100
            )

            signal = (
                "🟢 افزایش"
                if change > 0
                else "🔴 کاهش"
            )

            changed_assets.append(
                f"{title}\n"
                f"قیمت فعلی: {price:,.0f} {unit}\n"
                f"تغییر از بررسی قبلی: {change:+.3f}%\n"
                f"{signal}"
            )

            source_times.append(updated)
            state["macro_" + asset_id] = price

        except Exception as e:
            print(f"Macro {asset_id} failed: {e}")

    if changed_assets:
        send(
            "🌍 وضعیت بازار:\n\n"
            + "\n\n".join(changed_assets)
            + "\n\nزمان ثبت منبع: "
            + " | ".join(source_times)
            + f"\n📅 زمان ایران: {iran_time()}"
        )


def main():
    print("Scanner started")

    state = load_state()

    try:
        scan_crypto(state)
    except Exception as e:
        print(f"Nobitex crypto scan failed: {e}")

    try:
        scan_macro(state)
    except Exception as e:
        print(f"Macro scan failed: {e}")

    save_state(state)

    print("Scanner finished")


if __name__ == "__main__":
    main()

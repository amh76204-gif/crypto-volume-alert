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

TELEGRAM_TOKEN = (
    os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN", "")
)
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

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
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "Telegram credentials missing: check "
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID secrets"
        )

    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_TOKEN}/sendMessage"
    )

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

    buy_blocks = max(
        0,
        min(width, round(width * buy_pct / total))
    )

    sell_blocks = width - buy_blocks

    return "🟩" * buy_blocks + "🟥" * sell_blocks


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

    gains = [
        max(change, 0)
        for change in changes[-period:]
    ]

    losses = [
        max(-change, 0)
        for change in changes[-period:]
    ]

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


# -------------------- Crypto scanner --------------------

def scan_crypto(state, report):

    print("Starting Nobitex crypto scan", flush=True)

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

        if not (
            pair.endswith("-rls")
            or pair.endswith("-usdt")
        ):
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

    report["markets_total"] = len(candidates)

    print(
        f"Checking top {len(candidates)} markets",
        flush=True
    )

    for index, (_, pair) in enumerate(candidates, start=1):

        coin, quote = pair.split("-")

        coin = coin.upper()
        quote = quote.upper()

        symbol = coin + (
            "IRT" if quote == "RLS" else "USDT"
        )

        report["markets_started"] += 1

        print(
            f"[{index}/{len(candidates)}] Checking {symbol} ...",
            flush=True
        )

        try:
            now = int(time.time())

            query = urllib.parse.urlencode({
                "symbol": symbol,
                "resolution": CANDLE_MINUTES,
                "to": now,
                "countback": 60
            })

            # دریافت کندل‌ها
            # خطای این بخش مانع تحلیل همان بازار می‌شود.
            try:
                candles = get_json(
                    NOBITEX + "/market/udf/history?" + query
                )

            except Exception as error:
                raise RuntimeError(
                    f"CANDLE API ERROR for {symbol}: {error}"
                ) from error

            if candles.get("s") != "ok":
                print(
                    f"CANDLE DATA unavailable for {symbol}",
                    flush=True
                )
                continue

            arrays = [
                candles.get(key, [])
                for key in ("t", "o", "h", "l", "c", "v")
            ]

            if min(map(len, arrays)) < 30:
                print(
                    f"Not enough candle data for {symbol}",
                    flush=True
                )
                continue

            # حذف کندل آخر چون ممکن است هنوز کامل نشده باشد.
            count = min(map(len, arrays)) - 1

            highs = [
                float(value)
                for value in arrays[2][:count]
            ]

            lows = [
                float(value)
                for value in arrays[3][:count]
            ]

            closes = [
                float(value)
                for value in arrays[4][:count]
            ]

            volumes = [
                float(value)
                for value in arrays[5][:count]
            ]

            if len(closes) < 30:
                continue

            open_price = float(arrays[1][count - 1])
            close_price = closes[-1]

            if open_price <= 0 or close_price <= 0:
                continue

            change = (
                (close_price - open_price)
                / open_price * 100
            )

            # محاسبه اندیکاتورها
            ema9 = ema(closes, 9)
            ema21 = ema(closes, 21)
            rsi14 = rsi(closes, 14)
            atr14 = atr(highs, lows, closes, 14)

            if any(
                value is None
                for value in (ema9, ema21, rsi14, atr14)
            ):
                continue

            # بررسی حجم غیرعادی
            previous_turnovers = [
                volumes[index] * closes[index]
                for index in range(
                    max(0, len(closes) - 21),
                    len(closes) - 1
                )
            ]

            average_turnover = (
                sum(previous_turnovers) / len(previous_turnovers)
                if previous_turnovers else 0
            )

            current_turnover = volumes[-1] * close_price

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

            # -------------------- Recent trades --------------------
            # خطای دریافت معاملات نباید تحلیل کندل‌ها را متوقف کند.

            buy_value = 0.0
            sell_value = 0.0
            total_trade_value = 0.0

            buy_pct = None
            sell_pct = None

            trade_data_available = False

            try:
                trade_data = get_json(
                    NOBITEX + f"/v2/trades/{symbol}"
                )

                trades = trade_data.get("trades", [])[:60]

                for trade in trades:

                    try:
                        value = (
                            float(trade["price"])
                            * float(trade["volume"])
                        )

                        trade_type = str(
                            trade.get("type", "")
                        ).lower()

                        if trade_type == "buy":
                            buy_value += value

                        elif trade_type == "sell":
                            sell_value += value

                    except (
                        KeyError,
                        TypeError,
                        ValueError
                    ):
                        continue

                total_trade_value = buy_value + sell_value

                if total_trade_value > 0:

                    buy_pct = (
                        buy_value / total_trade_value * 100
                    )

                    sell_pct = (
                        sell_value / total_trade_value * 100
                    )

                    trade_data_available = True

                else:
                    print(
                        f"TRADES API returned no usable data "
                        f"for {symbol}",
                        flush=True
                    )

            except Exception as error:

                report["trade_api_errors"] += 1

                report["trade_error_details"].append(
                    f"{symbol}: {error}"
                )

                print(
                    f"TRADES API ERROR for {symbol}: {error}",
                    flush=True
                )

            # -------------------- Signal confirmations --------------------

            buy_trend = (
                ema9 > ema21
                and close_price > ema9
            )

            buy_momentum = (
                50 <= rsi14 <= 70
                and change > 0
            )

            buy_flow = (
                trade_data_available
                and suspicious_volume
                and buy_pct >= 55
            )

            sell_trend = (
                ema9 < ema21
                and close_price < ema9
            )

            sell_momentum = (
                30 <= rsi14 <= 50
                and change < 0
            )

            sell_flow = (
                trade_data_available
                and suspicious_volume
                and sell_pct >= 55
            )

            buy_score = sum((
                buy_trend,
                buy_momentum,
                buy_flow
            ))

            sell_score = sum((
                sell_trend,
                sell_momentum,
                sell_flow
            ))

            direction = "wait"

            if buy_score == 3 and buy_score > sell_score:

                signal = "🟢 خرید تأییدشده (۳ از ۳)"
                direction = "buy"

            elif sell_score == 3 and sell_score > buy_score:

                signal = "🔴 فروش تأییدشده (۳ از ۳)"
                direction = "sell"

            elif buy_score >= 2 and buy_score > sell_score:

                signal = (
                    f"🟡 در انتظار تأیید خرید ({buy_score} از ۳)"
                )

            elif sell_score >= 2 and sell_score > buy_score:

                signal = (
                    f"🟡 در انتظار تأیید فروش ({sell_score} از ۳)"
                )

            else:

                signal = "⚪ عدم ورود؛ شرایط کافی نیست"

            # -------------------- Reference levels --------------------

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

            # جلوگیری از ارسال پیام‌های خنثی و کم‌اهمیت
            if (
                direction == "wait"
                and buy_score < 2
                and sell_score < 2
            ):

                if not suspicious_volume and abs(change) < 1.0:
                    continue

            # -------------------- Message values --------------------

            total_text = (
                money(total_trade_value, quote)
                if trade_data_available
                else "داده کافی نیست"
            )

            buy_text = (
                money(buy_value, quote)
                if trade_data_available
                else "نامشخص"
            )

            sell_text = (
                money(sell_value, quote)
                if trade_data_available
                else "نامشخص"
            )

            if trade_data_available:

                flow_text = (
                    f"{bar(buy_pct, sell_pct)}\n"
                    f"🟩 خرید: {buy_pct:.1f}% | "
                    f"🟥 فروش: {sell_pct:.1f}%"
                )

            else:

                flow_text = (
                    "داده معاملات در دسترس نیست؛ "
                    "قدرت خرید و فروش نامشخص است."
                )

            # -------------------- Telegram message --------------------

            message = (
                f"🚨 بررسی بازار نوبیتکس | {coin}\n\n"

                f"💰 قیمت: {display_price(close_price, quote)}\n"

                f"📊 تغییر کندل ۵ دقیقه‌ای: {change:+.2f}%\n"

                f"📈 EMA9: "
                f"{display_indicator(ema9, quote):,.4f} | "
                f"EMA21: "
                f"{display_indicator(ema21, quote):,.4f}\n"

                f"⚖️ RSI14: {rsi14:.1f}\n"

                f"📦 حجم غیرعادی کندل: "
                f"{'بله' if suspicious_volume else 'خیر'}\n\n"

                f"قدرت خرید و فروش (۶۰ معامله اخیر):\n"
                f"{flow_text}\n\n"

                f"ارزش معاملات نمونه اخیر:\n"

                f"🟩 خرید: {buy_text}\n"
                f"🟥 فروش: {sell_text}\n"
                f"📊 کل: {total_text}\n\n"

                f"تأیید خرید: {buy_score}/۳ | "
                f"تأیید فروش: {sell_score}/۳\n"

                f"📌 نتیجه بررسی: {signal}\n"
            )

            if stop is not None:

                divisor = 10 if quote == "RLS" else 1

                message += (
                    f"\n📍 ورود مرجع: "
                    f"{entry / divisor:,.4f}\n"

                    f"🛑 حد ضرر مرجع: "
                    f"{stop / divisor:,.4f}\n"

                    f"🎯 هدف اول: "
                    f"{target1 / divisor:,.4f}\n"

                    f"🎯 هدف دوم: "
                    f"{target2 / divisor:,.4f}\n"
                )

            message += (
                "\n⚠️ این پیام هشدار تحلیلی است، "
                "نه تضمین سود یا دستور معامله."

                "\n⚠️ حجم معاملات خریدوفروش بر اساس "
                "نمونه محدودی از معاملات اخیر است."

                f"\n🕒 زمان ایران: {iran_time()}"
            )

            send(message)

            report["alerts_sent"] += 1

            print(
                f"Alert sent: {symbol}",
                flush=True
            )

            time.sleep(1.1)

        except Exception as error:

            report["market_errors"] += 1

            print(
                f"Market {symbol} failed: {error}",
                flush=True
            )

            continue

    print(
        "Nobitex crypto scan finished",
        flush=True
    )


# -------------------- Dollar, gold and oil scanner --------------------

def scan_macro(state):

    print(
        "Starting dollar, gold and oil scan",
        flush=True
    )

    assets = [
        ("usd", "💵 دلار آزاد ایران"),
        ("gold-18k", "🪙 طلای ۱۸ عیار"),
        ("brent", "🛢️ نفت خام برنت")
    ]

    now = time.time()

    last_run = state.get("macro_last_run", 0)

    if now - last_run < 900:

        print(
            "Macro scan skipped; 15 minutes not elapsed",
            flush=True
        )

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

            state_key = "macro_" + asset_id

            old_price = state.get(state_key)

            if old_price is None:

                state[state_key] = price
                continue

            old_price = float(old_price)

            if old_price <= 0 or price == old_price:
                continue

            change = (
                (price - old_price)
                / old_price * 100
            )

            trend_label = (
                "🟢 افزایش"
                if change > 0
                else "🔴 کاهش"
            )

            changed_assets.append(
                f"{title}\n"
                f"قیمت فعلی: {price:,.0f} {unit}\n"
                f"تغییر از بررسی قبلی: {change:+.3f}%\n"
                f"{trend_label}"
            )

            source_times.append(updated)

            state[state_key] = price

        except Exception as error:

            print(
                f"Macro {asset_id} failed: {error}",
                flush=True
            )

    if changed_assets:

        send(
            "🌍 وضعیت بازار:\n\n"
            + "\n\n".join(changed_assets)
            + "\n\nزمان ثبت منبع: "
            + " | ".join(source_times)
            + f"\n📅 زمان ایران: {iran_time()}"
        )


# -------------------- Main --------------------

def main():

    print("Scanner started", flush=True)

    state = load_state()

    report = {
        "markets_total": 0,
        "markets_started": 0,
        "alerts_sent": 0,
        "market_errors": 0,
        "trade_api_errors": 0,
        "trade_error_details": [],
        "fatal_errors": [],
    }

    try:
        scan_crypto(state, report)

    except Exception as error:

        report["fatal_errors"].append(
            f"خطای اسکن نوبیتکس: {error}"
        )

        print(
            f"Nobitex crypto scan failed: {error}",
            flush=True
        )

    try:
        scan_macro(state)

    except Exception as error:

        report["fatal_errors"].append(
            f"خطای بررسی دلار/طلا/نفت: {error}"
        )

        print(
            f"Macro scan failed: {error}",
            flush=True
        )

    try:
        save_state(state)

    except Exception as error:

        report["fatal_errors"].append(
            f"خطای ذخیره وضعیت: {error}"
        )

        print(
            f"State save failed: {error}",
            flush=True
        )

    not_started = max(
        0,
        report["markets_total"] - report["markets_started"]
    )

    summary = (
        "📋 گزارش پایان اسکن نوبیتکس\n\n"

        f"📊 بازارهای منتخب: "
        f"{report['markets_total']}\n"

        f"🔎 بازارهای بررسی‌شده: "
        f"{report['markets_started']}\n"

        f"📨 هشدارهای ارسال‌شده: "
        f"{report['alerts_sent']}\n"

        f"⚠️ خطاهای بررسی بازار: "
        f"{report['market_errors']}\n"

        f"⚠️ خطاهای API معاملات: "
        f"{report['trade_api_errors']}\n"

        f"⏭ بازارهای بررسی‌نشده: "
        f"{not_started}\n"

        f"🕒 زمان ایران: {iran_time()}"
    )

    if report["fatal_errors"]:

        summary += (
            "\n\n❌ خطاهای اصلی:\n"
            + "\n".join(report["fatal_errors"][:5])
        )

    if report["trade_error_details"]:

        summary += (
            "\n\n⚠️ جزئیات خطای دریافت معاملات:\n"
            + "\n".join(
                report["trade_error_details"][:10]
            )
        )

    try:
        send(summary)

        print(
            "Telegram summary sent successfully",
            flush=True
        )

    except Exception as error:

        print(
            f"Telegram summary failed: {error}",
            flush=True
        )

    print(
        "Scanner finished",
        flush=True
    )


if __name__ == "__main__":
    main()

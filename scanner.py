import os
import json
import time
import logging
from io import BytesIO

import requests
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle


# ================= تنظیمات =================

API = "https://apiv2.nobitex.ir"

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = "state.json"

TOP_MARKETS = 20
CANDLE_COUNT = 150
MIN_CANDLES = 70
REQUEST_INTERVAL = 1.05

TIMEFRAMES = {
    "5m": ("5", 300),
    "15m": ("15", 900),
    "30m": ("30", 1800),
    "1h": ("60", 3600),
    "4h": ("240", 14400),
    "1D": ("D", 86400),
}

SHORT_TFS = ["5m", "15m", "30m"]
MEDIUM_TFS = ["1h", "4h", "1D"]

VOLUME_SPIKE_RATIO = 2.0
PUMP_DUMP_CHANGE = 3.0

session = requests.Session()
last_request_time = 0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)


# ================= ابزارهای عمومی =================

def api_get(url, params=None, timeout=30):
    global last_request_time

    elapsed = time.time() - last_request_time
    if elapsed < REQUEST_INTERVAL:
        time.sleep(REQUEST_INTERVAL - elapsed)

    response = session.get(url, params=params, timeout=timeout)
    last_request_time = time.time()
    response.raise_for_status()
    return response.json()


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    temp = STATE_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(temp, STATE_FILE)


def fmt_price(value):
    if value is None:
        return "-"
    if value >= 1000:
        return f"{value:,.0f}"
    if value >= 1:
        return f"{value:,.4f}"
    return f"{value:.8f}"


def fmt_money(value):
    if abs(value) >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs(value) >= 1_000:
        return f"{value / 1_000:.2f}K"
    return f"{value:.2f}"


# ================= دریافت بازارها =================

def get_markets():
    data = api_get(f"{API}/market/stats")

    if data.get("status") != "ok":
        raise RuntimeError("دریافت آمار بازار ناموفق بود")

    stats = data.get("stats", {})
    if not isinstance(stats, dict):
        raise RuntimeError("ساختار آمار بازار معتبر نیست")

    usdt_rls = None

    for key, item in stats.items():
        if key.lower() in ("usdt-rls", "usdt-irt"):
            try:
                usdt_rls = float(item.get("latest", 0))
            except (TypeError, ValueError):
                pass
            break

    markets = []

    for key, item in stats.items():
        if key == "global" or not isinstance(item, dict):
            continue

        if item.get("isClosed"):
            continue

        try:
            src, dst = key.lower().split("-")
            volume_dst = float(item.get("volumeDst", 0))
            latest = float(item.get("latest", 0))
        except (ValueError, TypeError):
            continue

        if volume_dst <= 0 or latest <= 0:
            continue

        if dst in ("rls", "irt"):
            if not usdt_rls:
                continue
            turnover_usdt = volume_dst / usdt_rls
        elif dst == "usdt":
            turnover_usdt = volume_dst
        else:
            continue

        markets.append({
            "key": key,
            "symbol": f"{src.upper()}{dst.upper()}",
            "base": src.upper(),
            "quote": dst.upper(),
            "latest": latest,
            "day_change": float(item.get("dayChange", 0) or 0),
            "volume_src": float(item.get("volumeSrc", 0) or 0),
            "volume_dst": volume_dst,
            "turnover_usdt": turnover_usdt,
        })

    markets.sort(
        key=lambda x: x["turnover_usdt"],
        reverse=True
    )

    return markets[:TOP_MARKETS]


# ================= دریافت کندل =================

def get_candles(symbol, timeframe):
    resolution, seconds = TIMEFRAMES[timeframe]
    now = int(time.time())

    data = api_get(
        f"{API}/market/udf/history",
        params={
            "symbol": symbol,
            "resolution": resolution,
            "countback": CANDLE_COUNT,
            "to": now,
        }
    )

    if data.get("s") != "ok":
        return []

    arrays = [
        data.get("t", []),
        data.get("o", []),
        data.get("h", []),
        data.get("l", []),
        data.get("c", []),
        data.get("v", []),
    ]

    if len({len(x) for x in arrays}) != 1:
        return []

    candles = []

    for values in zip(*arrays):
        try:
            t, o, h, low, c, v = values

            candle = {
                "time": int(t),
                "open": float(o),
                "high": float(h),
                "low": float(low),
                "close": float(c),
                "volume": float(v),
            }

            numbers = [
                candle["open"],
                candle["high"],
                candle["low"],
                candle["close"],
                candle["volume"],
            ]

            if not all(
                isinstance(x, (int, float)) and
                x == x and abs(x) != float("inf")
                for x in numbers
            ):
                continue

            if min(numbers[:4]) <= 0 or candle["volume"] < 0:
                continue

            if candle["high"] < candle["low"]:
                continue

            # حذف کندل در حال تشکیل
            if candle["time"] + seconds > now:
                continue

            candles.append(candle)

        except (TypeError, ValueError):
            continue

    unique = {c["time"]: c for c in candles}
    candles = sorted(unique.values(), key=lambda x: x["time"])

    if len(candles) < MIN_CANDLES:
        return []

    return candles


# ================= اندیکاتورها =================

def ema(values, period):
    result = []
    multiplier = 2 / (period + 1)

    current = values[0]
    result.append(current)

    for value in values[1:]:
        current = value * multiplier + current * (1 - multiplier)
        result.append(current)

    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return 50.0

    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def macd(values):
    fast = ema(values, 12)
    slow = ema(values, 26)

    line = [
        a - b for a, b in zip(fast, slow)
    ]

    signal = ema(line, 9)

    return line[-1], signal[-1]


def atr(candles, period=14):
    if len(candles) < period + 1:
        return 0.0

    true_ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous_close = candles[i - 1]["close"]

        tr = max(
            current["high"] - current["low"],
            abs(current["high"] - previous_close),
            abs(current["low"] - previous_close),
        )

        true_ranges.append(tr)

    return sum(true_ranges[-period:]) / period


# ================= تحلیل تایم‌فریم =================

def analyze_timeframe(candles):
    closes = [c["close"] for c in candles]

    ema9 = ema(closes, 9)
    ema21 = ema(closes, 21)

    rsi_value = rsi(closes)
    macd_value, macd_signal = macd(closes)
    atr_value = atr(candles)

    buy = (
        ema9[-1] > ema21[-1]
        and closes[-1] > ema9[-1]
        and 50 <= rsi_value <= 75
        and macd_value > macd_signal
    )

    sell = (
        ema9[-1] < ema21[-1]
        and closes[-1] < ema9[-1]
        and 25 <= rsi_value <= 50
        and macd_value < macd_signal
    )

    direction = (
        "BUY" if buy
        else "SELL" if sell
        else "NEUTRAL"
    )

    recent = candles[-30:]

    return {
        "direction": direction,
        "price": closes[-1],
        "rsi": rsi_value,
        "atr": atr_value,
        "support": min(c["low"] for c in recent),
        "resistance": max(c["high"] for c in recent),
        "candles": candles,
    }


# ================= تحلیل حجم و فشار =================

def analyze_volume(candles):
    if len(candles) < 22:
        return None

    previous_volumes = [
        c["volume"] for c in candles[-21:-1]
    ]

    avg_volume = (
        sum(previous_volumes) / len(previous_volumes)
    )

    current = candles[-1]

    ratio = (
        current["volume"] / avg_volume
        if avg_volume > 0 else 0
    )

    last20 = candles[-20:]

    buyer_volume = sum(
        c["volume"] for c in last20
        if c["close"] > c["open"]
    )

    seller_volume = sum(
        c["volume"] for c in last20
        if c["close"] < c["open"]
    )

    total = buyer_volume + seller_volume

    buyer_pct = (
        buyer_volume / total * 100
        if total else 50
    )

    seller_pct = (
        seller_volume / total * 100
        if total else 50
    )

    buy_value = sum(
        c["volume"] * c["close"]
        for c in last20
        if c["close"] > c["open"]
    )

    sell_value = sum(
        c["volume"] * c["close"]
        for c in last20
        if c["close"] < c["open"]
    )

    return {
        "avg_volume": avg_volume,
        "current_volume": current["volume"],
        "ratio": ratio,
        "buyer_pct": buyer_pct,
        "seller_pct": seller_pct,
        "buy_value": buy_value,
        "sell_value": sell_value,
        "net_estimate": buy_value - sell_value,
    }


# ================= تشخیص پامپ و دامپ =================

def detect_events(candles, volume_info):
    events = []

    if not candles or not volume_info:
        return events

    current = candles[-1]
    previous = candles[-2]

    change = (
        (current["close"] - previous["close"])
        / previous["close"] * 100
    )

    if volume_info["ratio"] >= VOLUME_SPIKE_RATIO:
        events.append(
            f"حجم غیرعادی: {volume_info['ratio']:.1f} برابر میانگین ۲۰ کندل"
        )

    if (
        change >= PUMP_DUMP_CHANGE
        and volume_info["ratio"] >= 1.5
    ):
        events.append(
            f"احتمال حرکت پامپی: {change:+.2f}%"
        )

    elif (
        change <= -PUMP_DUMP_CHANGE
        and volume_info["ratio"] >= 1.5
    ):
        events.append(
            f"احتمال حرکت دامپی: {change:+.2f}%"
        )

    return events


# ================= حد ضرر و اهداف =================

def calculate_levels(analysis, direction):
    entry = analysis["price"]
    atr_value = analysis["atr"]

    if atr_value <= 0:
        return entry, entry, entry, entry

    if direction == "BUY":
        stop = entry - 1.5 * atr_value
        risk = entry - stop
        target1 = entry + 1.5 * risk
        target2 = entry + 2.5 * risk
    else:
        stop = entry + 1.5 * atr_value
        risk = stop - entry
        target1 = entry - 1.5 * risk
        target2 = entry - 2.5 * risk

    return entry, stop, target1, target2


# ================= ساخت نمودار =================

def fig_to_bytes(fig):
    output = BytesIO()
    fig.tight_layout()
    fig.savefig(output, format="png", dpi=120)
    plt.close(fig)
    output.seek(0)
    return output


def make_volume_chart(candles):
    data = candles[-60:]
    volumes = [c["volume"] for c in data]

    averages = []

    for i in range(len(volumes)):
        start = max(0, i - 19)
        part = volumes[start:i + 1]
        averages.append(sum(part) / len(part))

    fig, ax = plt.subplots(figsize=(10, 4))

    x = list(range(len(data)))

    ax.bar(x, volumes, label="Volume")
    ax.plot(
        x,
        averages,
        label="20 candle average",
        linewidth=2
    )

    ax.set_title("Volume and 20-candle average")
    ax.legend()
    ax.grid(alpha=0.25)

    return fig_to_bytes(fig)


def make_pressure_chart(info):
    fig, ax = plt.subplots(figsize=(8, 4))

    labels = [
        "Estimated buyer pressure",
        "Estimated seller pressure"
    ]

    values = [
        info["buyer_pct"],
        info["seller_pct"]
    ]

    ax.barh(labels, values)
    ax.set_xlim(0, 100)
    ax.set_xlabel("Percent")
    ax.set_title("Estimated buying and selling pressure")
    ax.grid(axis="x", alpha=0.25)

    return fig_to_bytes(fig)


def make_price_chart(candles, analysis, direction, levels):
    data = candles[-60:]

    fig, ax = plt.subplots(figsize=(11, 5))

    for i, candle in enumerate(data):
        color = (
            "green"
            if candle["close"] >= candle["open"]
            else "red"
        )

        ax.vlines(
            i,
            candle["low"],
            candle["high"],
            color=color,
            linewidth=1
        )

        bottom = min(
            candle["open"],
            candle["close"]
        )

        height = abs(
            candle["close"] - candle["open"]
        )

        height = max(
            height,
            candle["close"] * 0.00001
        )

        rect = Rectangle(
            (i - 0.3, bottom),
            0.6,
            height,
            facecolor=color,
            edgecolor=color,
            alpha=0.75
        )

        ax.add_patch(rect)

    entry, stop, target1, target2 = levels

    lines = [
        (analysis["support"], "Support"),
        (analysis["resistance"], "Resistance"),
        (entry, "Entry"),
        (stop, "Stop Loss"),
        (target1, "Target 1"),
        (target2, "Target 2"),
    ]

    for value, label in lines:
        ax.axhline(
            value,
            linestyle="--",
            linewidth=1,
            label=label
        )

    ax.set_title(f"Price chart - {direction}")
    ax.grid(alpha=0.2)
    ax.legend(fontsize=8, loc="best")

    return fig_to_bytes(fig)


# ================= پیام تلگرام =================

def build_message(
    market,
    timeframe,
    direction,
    analysis,
    levels,
    volume_info,
    events,
    group_votes
):
    entry, stop, target1, target2 = levels

    direction_text = (
        "🟢 سیگنال خرید"
        if direction == "BUY"
        else "🔴 سیگنال فروش"
    )

    if market["quote"] in ("RLS", "IRT"):
        turnover_text = (
            fmt_money(market["volume_dst"]) + " ریال"
        )
    else:
        turnover_text = (
            fmt_money(market["volume_dst"]) + " USDT"
        )

    lines = [
        f"<b>{market['base']}/{market['quote']} | {direction_text}</b>",
        f"⏱ تایم‌فریم: {timeframe}",
        f"📊 تأیید روند: {group_votes} تایم‌فریم",
        "",
        f"💰 قیمت ورود: <code>{fmt_price(entry)}</code>",
        f"🛑 حد ضرر: <code>{fmt_price(stop)}</code>",
        f"🎯 هدف اول: <code>{fmt_price(target1)}</code>",
        f"🎯 هدف دوم: <code>{fmt_price(target2)}</code>",
        "",
        f"📍 حمایت: {fmt_price(analysis['support'])}",
        f"📍 مقاومت: {fmt_price(analysis['resistance'])}",
        f"📈 RSI: {analysis['rsi']:.1f}",
        f"📊 تغییر ۲۴ ساعته: {market['day_change']:+.2f}%",
        f"💵 ارزش معاملات ۲۴ ساعته: {turnover_text}",
        "",
        f"🔥 حجم کندل: {volume_info['ratio']:.1f} برابر میانگین ۲۰ کندل",
        f"🟢 فشار خریدار: {volume_info['buyer_pct']:.1f}%",
        f"🔴 فشار فروشنده: {volume_info['seller_pct']:.1f}%",
        "",
        (
            "💹 ارزش تقریبی معاملات کندل‌های صعودی: "
            f"{fmt_money(volume_info['buy_value'])}"
        ),
        (
            "💹 ارزش تقریبی معاملات کندل‌های نزولی: "
            f"{fmt_money(volume_info['sell_value'])}"
        ),
        (
            "📊 خالص تخمینی: "
            f"{fmt_money(volume_info['net_estimate'])}"
        ),
        "",
        "<i>فشار خرید و فروش تخمینی است، نه جریان واقعی پول.</i>",
    ]

    if events:
        lines.append("")
        lines.extend(
            f"⚠️ {event}" for event in events
        )

    lines.extend([
        "",
        "<i>صرفاً هشدار تحلیلی؛ معامله‌ای انجام نشده است.</i>",
    ])

    return "\n".join(lines)


# ================= ارسال آلبوم تلگرام =================

def send_telegram_album(caption, images):
    if not TOKEN or not CHAT_ID:
        logging.error("توکن یا شناسه تلگرام تنظیم نشده")
        return False

    if len(images) < 2:
        return False

    url = (
        f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup"
    )

    media = []
    files = {}

    for index, image_data in enumerate(images):
        attach_name = f"photo{index}"

        item = {
            "type": "photo",
            "media": f"attach://{attach_name}",
        }

        if index == 0:
            item["caption"] = caption[:1024]
            item["parse_mode"] = "HTML"

        media.append(item)

        files[attach_name] = (
            f"{attach_name}.png",
            image_data.getvalue(),
            "image/png"
        )

    try:
        response = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "media": json.dumps(
                    media,
                    ensure_ascii=False
                ),
            },
            files=files,
            timeout=90,
        )

        result = response.json()

        if not response.ok or not result.get("ok"):
            logging.error(
                "خطای ارسال تلگرام: %s",
                result
            )
            return False

        return True

    except Exception:
        logging.exception("ارسال آلبوم ناموفق بود")
        return False


# ================= پردازش بازار =================

def process_market(market, state):
    symbol = market["symbol"]

    logging.info("بررسی %s", symbol)

    analyses = {}
    candles_by_tf = {}

    for timeframe in TIMEFRAMES:
        try:
            candles = get_candles(
                symbol,
                timeframe
            )

            if not candles:
                continue

            analyses[timeframe] = analyze_timeframe(
                candles
            )

            candles_by_tf[timeframe] = candles

        except Exception:
            logging.exception(
                "خطای تحلیل %s در %s",
                symbol,
                timeframe
            )

    groups = {
        "کوتاه‌مدت": SHORT_TFS,
        "میان‌مدت": MEDIUM_TFS,
    }

    for group_name, timeframes in groups.items():
        votes = []

        for timeframe in timeframes:
            result = analyses.get(timeframe)

            if result and result["direction"] in (
                "BUY",
                "SELL"
            ):
                votes.append(result["direction"])

        buy_count = votes.count("BUY")
        sell_count = votes.count("SELL")

        if buy_count >= 2 and sell_count == 0:
            direction = "BUY"

        elif sell_count >= 2 and buy_count == 0:
            direction = "SELL"

        else:
            continue

        primary_tf = (
            "15m"
            if group_name == "کوتاه‌مدت"
            else "1h"
        )

        if primary_tf not in analyses:
            continue

        analysis = analyses[primary_tf]
        candles = candles_by_tf[primary_tf]

        volume_info = analyze_volume(candles)

        if not volume_info:
            continue

        state_key = f"{symbol}_{group_name}"
        latest_candle_time = candles[-1]["time"]

        if state.get(state_key) == latest_candle_time:
            continue

        levels = calculate_levels(
            analysis,
            direction
        )

        events = detect_events(
            candles,
            volume_info
        )

        message = build_message(
            market=market,
            timeframe=group_name,
            direction=direction,
            analysis=analysis,
            levels=levels,
            volume_info=volume_info,
            events=events,
            group_votes=len(votes),
        )

        try:
            images = [
                make_volume_chart(candles),
                make_pressure_chart(volume_info),
                make_price_chart(
                    candles,
                    analysis,
                    direction,
                    levels
                ),
            ]

            sent = send_telegram_album(
                message,
                images
            )

            if sent:
                state[state_key] = latest_candle_time
                save_state(state)

                logging.info(
                    "هشدار %s برای %s ارسال شد",
                    group_name,
                    symbol
                )
            else:
                logging.error(
                    "ارسال %s برای %s ناموفق بود",
                    group_name,
                    symbol
                )

        except Exception:
            logging.exception(
                "خطا در ساخت یا ارسال نمودار %s",
                symbol
            )


# ================= اجرای اصلی =================

def main():
    if not TOKEN or not CHAT_ID:
        raise RuntimeError(
            "متغیرهای TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID تنظیم نشده‌اند"
        )

    state = load_state()

    markets = get_markets()

    logging.info(
        "تعداد بازارهای انتخاب‌شده: %s",
        len(markets)
    )

    for index, market in enumerate(
        markets,
        start=1
    ):
        logging.info(
            "[%s/%s] %s",
            index,
            len(markets),
            market["symbol"]
        )

        try:
            process_market(market, state)

        except Exception:
            logging.exception(
                "خطا در بازار %s",
                market["symbol"]
            )

    save_state(state)

    logging.info("پایان اسکن")


if __name__ == "__main__":
    main()

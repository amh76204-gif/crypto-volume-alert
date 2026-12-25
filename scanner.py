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

SWING_LEFT = 5
SWING_RIGHT = 5
SWING_LOOKBACK = 80
SWING_MIN_DISTANCE_PCT = 0.5

PIVOT_LOOKBACK = 60
PIVOT_LEFT = 2
PIVOT_RIGHT = 2
LEVEL_MERGE_PERCENT = 0.15

MIN_TARGET_DISTANCE_PERCENT = 0.6
MIN_STOP_DISTANCE_PERCENT = 0.5
MIN_SIGNAL_GAP = 1800
MIN_CANDLE_CHANGE = 0.10
OPPOSITE_SIGNAL_WINDOW = 7200

PUMP_CANDLE_WINDOW = 5
PUMP_MIN_GAIN_PCT = 5.0
PUMP_MIN_VOLUME_RATIO = 3.0
PUMP_MIN_CANDLE_BODY = 1.5

DUMP_CANDLE_WINDOW = 3
DUMP_MIN_DROP_PCT = 5.0
DUMP_MIN_VOLUME_RATIO = 2.5
DUMP_FLASH_CRASH_PCT = 10.0
MIN_PUMP_DUMP_GAP = 900

PRE_VOL_MIN = 1.4
PRE_VOL_MAX = 2.8
PRE_PRES_MIN = 65
PRE_PRES_MAX = 85
PRE_SQUEEZE_CANDLES = 5
PRE_SQUEEZE_MAX_RANGE = 2.0
PRE_MOVE_MIN = 0.3
PRE_MOVE_MAX = 2.0
MIN_PRE_GAP = 900

SUSPICIOUS_VOL_RATIO = 2.0
CRITICAL_VOL_RATIO = 4.0
MIN_SUSPICIOUS_GAP = 1800

ICHIMOKU_TENKAN_PERIOD = 9
ICHIMOKU_KIJUN_PERIOD = 26
ICHIMOKU_TOLERANCE = 1e-10

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

session = requests.Session()
session.headers.update({"User-Agent": "Nobitex-Scanner/4.0"})


# ==========================================
# ابزارهای عمومی
# ==========================================

def api_get(url, params=None, timeout=15):
    try:
        r = session.get(url, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        logging.warning("API error: %s", e)
        return None


def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("Telegram credentials missing.")
        return False

    url = TELEGRAM_API + BOT_TOKEN + "/sendMessage"

    try:
        r = session.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=20
        )

        r.raise_for_status()
        res = r.json()

        if not res.get("ok"):
            logging.error("Telegram error: %s", res)
            return False

        return True

    except Exception as e:
        logging.error("Telegram send error: %s", e)
        return False


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.error("State save error: %s", e)


def percent_change(old, new):
    if not old:
        return 0.0
    return ((new - old) / old) * 100


def has_recent_opposite_signal(
    symbol,
    direction,
    state,
    window=OPPOSITE_SIGNAL_WINDOW
):
    opposite = "SELL" if direction == "BUY" else "BUY"
    now = time.time()

    for key, ts in state.items():
        if not isinstance(ts, (int, float)):
            continue

        if key.startswith(symbol + "_") and key.endswith("_" + opposite):
            if now - ts < window:
                return True

    return False


# ==========================================
# دریافت داده‌ها
# ==========================================

def get_markets():
    data = api_get(
        NOBITEX + "/market/stats",
        params={"dstCurrency": "usdt"}
    )

    if not data or data.get("status") != "ok":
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

    markets.sort(key=lambda x: x["volume"], reverse=True)
    return markets[:TOP_MARKETS]


def get_candles(symbol):
    now = int(time.time())
    start = now - (CANDLE_COUNT * 5 * 60)
    udf = symbol.replace("-", "").upper()

    data = api_get(
        NOBITEX + "/market/udf/history",
        params={
            "symbol": udf,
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

        # حذف کندل در حال تشکیل
        if len(candles) > 1:
            candles = candles[:-1]

        return candles

    except (KeyError, ValueError, TypeError, IndexError):
        return []


def trade_pressure(symbol):
    udf = symbol.replace("-", "").upper()
    data = api_get(NOBITEX + "/v2/trades/" + udf, timeout=12)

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

    buy_val = 0.0
    sell_val = 0.0

    for t in trades:
        try:
            p = float(t.get("price", 0))
            v = float(t.get("volume", 0))
            side = str(t.get("type", t.get("side", ""))).lower()
            val = p * v

            if side in ("buy", "bid"):
                buy_val += val
            elif side in ("sell", "ask"):
                sell_val += val

        except (ValueError, TypeError):
            continue

    total = buy_val + sell_val

    if total <= 0:
        return None

    return {
        "buy": buy_val,
        "sell": sell_val,
        "total": total,
        "net": buy_val - sell_val,
        "buy_pressure": buy_val / total * 100,
        "sell_pressure": sell_val / total * 100
    }


def is_valid_pressure(p):
    if not isinstance(p, dict):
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
        vals = {k: float(p[k]) for k in required}
    except (KeyError, TypeError, ValueError):
        return False

    if not all(math.isfinite(v) for v in vals.values()):
        return False

    if vals["total"] <= 0 or vals["buy"] < 0 or vals["sell"] < 0:
        return False

    if not 0 <= vals["buy_pressure"] <= 100:
        return False

    if not 0 <= vals["sell_pressure"] <= 100:
        return False

    if abs(vals["buy_pressure"] + vals["sell_pressure"] - 100) > 0.1:
        return False

    return True


def volume_analysis(candles):
    if len(candles) < 16:
        return 0.0

    recent = candles[-1]["volume"]
    prev = [c["volume"] for c in candles[-16:-1]]
    avg = sum(prev) / len(prev)

    if avg <= 0:
        return 0.0

    return recent / avg


# ==========================================
# ایچیموکو
# ==========================================

def calculate_ichimoku_lines(candles):
    if len(candles) < ICHIMOKU_KIJUN_PERIOD:
        return None

    tenkan_period = ICHIMOKU_TENKAN_PERIOD
    kijun_period = ICHIMOKU_KIJUN_PERIOD

    tenkan_high = max(c["high"] for c in candles[-tenkan_period:])
    tenkan_low = min(c["low"] for c in candles[-tenkan_period:])

    kijun_high = max(c["high"] for c in candles[-kijun_period:])
    kijun_low = min(c["low"] for c in candles[-kijun_period:])

    tenkan = (tenkan_high + tenkan_low) / 2
    kijun = (kijun_high + kijun_low) / 2

    return {
        "tenkan": tenkan,
        "kijun": kijun,
        "difference": tenkan - kijun
    }


def detect_ichimoku_touch(candles):
    if len(candles) < ICHIMOKU_KIJUN_PERIOD + 1:
        return None

    previous = calculate_ichimoku_lines(candles[:-1])
    current = calculate_ichimoku_lines(candles)

    if not previous or not current:
        return None

    previous_diff = previous["difference"]
    current_diff = current["difference"]

    tolerance = max(
        abs(current["kijun"]) * ICHIMOKU_TOLERANCE,
        1e-12
    )

    previous_touch = abs(previous_diff) <= tolerance
    current_touch = abs(current_diff) <= tolerance

    if current_touch:
        event = "overlap" if previous_touch else "touch"

        return {
            "event": event,
            "tenkan": current["tenkan"],
            "kijun": current["kijun"],
            "direction": "تماس و هم‌پوشانی"
        }

    if (
        not previous_touch
        and previous_diff * current_diff < 0
    ):
        direction = "صعودی" if current_diff > 0 else "نزولی"

        return {
            "event": "cross",
            "tenkan": current["tenkan"],
            "kijun": current["kijun"],
            "direction": direction
        }

    return None


def make_ichimoku_message(market, price, info):
    event_names = {
        "cross": "تقاطع و عبور خطوط",
        "touch": "برخورد و تماس خطوط",
        "overlap": "روی‌هم‌افتادن خطوط"
    }

    return (
        "⚡ هشدار ایچیموکو\n"
        f"💎 {market['name']}/USDT\n"
        f"💵 قیمت: {price:.6g}\n"
        f"📍 وضعیت: {event_names.get(info['event'], 'تغییر خطوط')}\n"
        f"📊 جهت: {info['direction']}\n"
        f"🔹 تنکان‌سن: {info['tenkan']:.6g}\n"
        f"🔹 کیجون‌سن: {info['kijun']:.6g}"
    )


# ==========================================
# نمودار قدرت خرید/فروش
# ==========================================

def pressure_left_right_chart(pressure):
    if not is_valid_pressure(pressure):
        return ""

    sell_p = pressure["sell_pressure"]
    buy_p = pressure["buy_pressure"]

    left_len = max(1, min(10, int(round(sell_p / 10))))
    right_len = max(1, min(10, int(round(buy_p / 10))))

    left_bar = "🔴" * left_len
    right_bar = "🟢" * right_len

    if buy_p >= 70:
        status = "🟢 فشار خرید قوی"
    elif sell_p >= 70:
        status = "🔴 فشار فروش قوی"
    elif buy_p > sell_p:
        status = "🟢 خریداران غالب"
    else:
        status = "🔴 فروشندگان غالب"

    return (
        f"🔴 فروشنده: {sell_p:.1f}٪\n"
        f"🟢 خریدار: {buy_p:.1f}٪\n"
        f"{left_bar}┃{right_bar}\n"
        f"{status}"
    )


# ==========================================
# سقف/کف Swing
# ==========================================

def detect_swing_points(candles):
    swings = []

    if len(candles) < SWING_LEFT + SWING_RIGHT + 2:
        return swings

    start = max(SWING_LEFT, len(candles) - SWING_LOOKBACK)
    end = len(candles) - SWING_RIGHT

    for i in range(start, end):
        c = candles[i]

        window = (
            candles[i - SWING_LEFT:i]
            + candles[i + 1:i + SWING_RIGHT + 1]
        )

        if all(c["high"] >= x["high"] for x in window):
            swings.append({
                "index": i,
                "type": "HIGH",
                "price": c["high"]
            })

        if all(c["low"] <= x["low"] for x in window):
            swings.append({
                "index": i,
                "type": "LOW",
                "price": c["low"]
            })

    return swings


def get_swing_signal(candles):
    swings = detect_swing_points(candles)

    if not swings:
        return None

    current = candles[-1]
    prev = candles[-2]
    price = current["close"]

    confirmed = [
        s for s in swings
        if len(candles) - 1 - s["index"] >= SWING_RIGHT
    ]

    if not confirmed:
        return None

    last_high = None
    last_low = None

    for s in reversed(confirmed):
        if s["type"] == "HIGH" and last_high is None:
            last_high = s

        if s["type"] == "LOW" and last_low is None:
            last_low = s

    if last_high:
        d = percent_change(price, last_high["price"])

        if (
            d <= -SWING_MIN_DISTANCE_PCT
            and current["close"] < current["open"]
            and current["close"] < prev["close"]
            and percent_change(
                current["open"],
                current["close"]
            ) <= -MIN_CANDLE_CHANGE
        ):
            return {
                "direction": "SELL",
                "swing_price": last_high["price"],
                "swing_type": "سقف محلی (Swing High)",
                "distance_pct": abs(d)
            }

    if last_low:
        d = percent_change(last_low["price"], price)

        if (
            d >= SWING_MIN_DISTANCE_PCT
            and current["close"] > current["open"]
            and current["close"] > prev["close"]
            and percent_change(
                current["open"],
                current["close"]
            ) >= MIN_CANDLE_CHANGE
        ):
            return {
                "direction": "BUY",
                "swing_price": last_low["price"],
                "swing_type": "کف محلی (Swing Low)",
                "distance_pct": d
            }

    return None


# ==========================================
# پامپ/دامپ و پیش‌بینی
# ==========================================

def detect_pump(candles, ratio, pressure):
    if not is_valid_pressure(pressure) or len(candles) < PUMP_CANDLE_WINDOW + 2:
        return None

    recent = candles[-PUMP_CANDLE_WINDOW:]
    start = recent[0]["open"]
    end = recent[-1]["close"]

    if start <= 0:
        return None

    gain = percent_change(start, end)

    max_body = max(
        abs(percent_change(c["open"], c["close"]))
        for c in recent
    )

    current = candles[-1]

    if (
        gain >= PUMP_MIN_GAIN_PCT
        and ratio >= PUMP_MIN_VOLUME_RATIO
        and max_body >= PUMP_MIN_CANDLE_BODY
        and current["close"] > current["open"]
        and pressure["buy_pressure"] >= 60
    ):
        sev = (
            "شدید 🔥🔥🔥"
            if gain >= 15 or ratio >= 6
            else (
                "متوسط 🔥🔥"
                if gain >= 10 or ratio >= 4
                else "خفیف 🔥"
            )
        )

        return {
            "gain_pct": gain,
            "severity": sev
        }

    return None


def detect_dump(candles, ratio, pressure):
    if not is_valid_pressure(pressure) or len(candles) < DUMP_CANDLE_WINDOW + 2:
        return None

    recent = candles[-DUMP_CANDLE_WINDOW:]
    start = recent[0]["open"]
    end = recent[-1]["close"]

    if start <= 0:
        return None

    drop = percent_change(start, end)
    current = candles[-1]
    single = percent_change(current["open"], current["close"])

    flash = (
        single <= -DUMP_FLASH_CRASH_PCT
        and current["close"] < current["open"]
    )

    normal = (
        drop <= -DUMP_MIN_DROP_PCT
        and ratio >= DUMP_MIN_VOLUME_RATIO
        and current["close"] < current["open"]
        and pressure["sell_pressure"] >= 60
    )

    if flash or normal:
        sev = (
            "ریزش ناگهانی ⚡⚡⚡"
            if flash
            else (
                "شدید 🔥🔥🔥"
                if drop <= -15 or ratio >= 6
                else (
                    "متوسط 🔥🔥"
                    if drop <= -10 or ratio >= 4
                    else "خفیف 🔥"
                )
            )
        )

        return {
            "drop_pct": abs(drop),
            "single_pct": single,
            "flash": flash,
            "severity": sev
        }

    return None


def detect_pre_pump(candles, pressure, ratio):
    if len(candles) < 10 or not is_valid_pressure(pressure):
        return None

    if not (PRE_VOL_MIN <= ratio <= PRE_VOL_MAX):
        return None

    bp = pressure["buy_pressure"]

    if not (PRE_PRES_MIN <= bp <= PRE_PRES_MAX):
        return None

    recent = candles[-PRE_SQUEEZE_CANDLES:]
    hmax = max(c["high"] for c in recent)
    lmin = min(c["low"] for c in recent)

    if lmin <= 0:
        return None

    squeeze = ((hmax - lmin) / lmin) * 100

    if squeeze > PRE_SQUEEZE_MAX_RANGE:
        return None

    current = candles[-1]
    move = percent_change(candles[-2]["close"], current["close"])

    if (
        not (PRE_MOVE_MIN <= move <= PRE_MOVE_MAX)
        or current["close"] <= current["open"]
        or pressure["net"] <= 0
    ):
        return None

    conf = 30 if ratio >= 2.0 else (20 if ratio >= 1.7 else 10)
    conf += 30 if bp >= 80 else (20 if bp >= 75 else 10)
    conf += 20 if squeeze <= 1.0 else 10

    return {
        "confidence": min(100, conf),
        "volume_ratio": ratio,
        "squeeze": squeeze
    }


def detect_pre_dump(candles, pressure, ratio):
    if len(candles) < 10 or not is_valid_pressure(pressure):
        return None

    if not (PRE_VOL_MIN <= ratio <= PRE_VOL_MAX):
        return None

    sp = pressure["sell_pressure"]

    if not (PRE_PRES_MIN <= sp <= PRE_PRES_MAX):
        return None

    recent = candles[-PRE_SQUEEZE_CANDLES:]
    hmax = max(c["high"] for c in recent)
    lmin = min(c["low"] for c in recent)

    if lmin <= 0:
        return None

    squeeze = ((hmax - lmin) / lmin) * 100

    if squeeze > PRE_SQUEEZE_MAX_RANGE:
        return None

    current = candles[-1]
    move = percent_change(candles[-2]["close"], current["close"])

    if (
        not (-PRE_MOVE_MAX <= move <= -PRE_MOVE_MIN)
        or current["close"] >= current["open"]
        or pressure["net"] >= 0
    ):
        return None

    conf = 30 if ratio >= 2.0 else (20 if ratio >= 1.7 else 10)
    conf += 30 if sp >= 80 else (20 if sp >= 75 else 10)
    conf += 20 if squeeze <= 1.0 else 10

    return {
        "confidence": min(100, conf),
        "volume_ratio": ratio,
        "squeeze": squeeze
    }


def detect_suspicious_volume(candles, pressure, ratio):
    if not is_valid_pressure(pressure) or ratio < SUSPICIOUS_VOL_RATIO:
        return None

    current = candles[-1]
    is_bullish = current["close"] >= current["open"]

    bp = pressure["buy_pressure"]
    sp = pressure["sell_pressure"]
    net = pressure["net"]

    level = (
        "⚠️ بحرانی"
        if ratio >= CRITICAL_VOL_RATIO
        else "⚠️ مشکوک"
    )

    if net > 0 and bp >= 60:
        side = "🟢 حجم مشکوک خرید (ورود پول)"
    elif net < 0 and sp >= 60:
        side = "🔴 حجم مشکوک فروش (خروج پول)"
    elif is_bullish and bp >= 50:
        side = "🟢 حجم مشکوک در جهت خرید"
    elif not is_bullish and sp >= 50:
        side = "🔴 حجم مشکوک در جهت فروش"
    else:
        side = "🟡 حجم مشکوک دوطرفه"

    return {
        "level": level,
        "side": side,
        "net_flow": net
    }


# ==========================================
# حمایت/مقاومت و اهداف
# ==========================================

def find_pivot_levels(candles):
    supports = []
    resistances = []

    if len(candles) < 10:
        return supports, resistances

    start = max(PIVOT_LEFT, len(candles) - PIVOT_LOOKBACK)
    end = len(candles) - PIVOT_RIGHT

    for i in range(start, end):
        c = candles[i]
        left = candles[i - PIVOT_LEFT:i]
        right = candles[i + 1:i + PIVOT_RIGHT + 1]

        if all(c["low"] <= x["low"] for x in left + right):
            supports.append(c["low"])

        if all(c["high"] >= x["high"] for x in left + right):
            resistances.append(c["high"])

    return supports, resistances


def merge_nearby_levels(levels):
    if not levels:
        return []

    levels = sorted(levels)
    res = []

    for p in levels:
        if not res:
            res.append({"price": p, "count": 1})
            continue

        prev = res[-1]["price"]

        if abs(percent_change(prev, p)) <= LEVEL_MERGE_PERCENT:
            cnt = res[-1]["count"] + 1
            res[-1]["price"] = (
                res[-1]["price"] * (cnt - 1) + p
            ) / cnt
            res[-1]["count"] = cnt
        else:
            res.append({"price": p, "count": 1})

    return res


def get_levels(candles, price):
    supports, resistances = find_pivot_levels(candles)

    supports = merge_nearby_levels(supports)
    resistances = merge_nearby_levels(resistances)

    sp = sorted(
        [x["price"] for x in supports if x["price"] < price],
        reverse=True
    )[:3]

    rp = sorted(
        [x["price"] for x in resistances if x["price"] > price]
    )[:3]

    return {
        "supports": sp,
        "resistances": rp
    }


def calculate_targets_and_stop(candles, price, direction, swing_price):
    levels = get_levels(candles, price)

    supports = levels["supports"]
    resistances = levels["resistances"]
    targets = []

    if direction == "BUY":
        if resistances:
            targets.append({
                "price": resistances[0],
                "percent": percent_change(price, resistances[0])
            })

        for t in resistances[1:]:
            d = percent_change(price, t)

            if d >= MIN_TARGET_DISTANCE_PERCENT:
                targets.append({
                    "price": t,
                    "percent": d
                })

        stop = (
            swing_price * 0.998
            if swing_price < price
            else price * 0.985
        )

        stop = min(
            stop,
            price * (1 - MIN_STOP_DISTANCE_PERCENT / 100)
        )

    else:
        if supports:
            targets.append({
                "price": supports[0],
                "percent": abs(percent_change(price, supports[0]))
            })

        for t in supports[1:]:
            d = abs(percent_change(price, t))

            if d >= MIN_TARGET_DISTANCE_PERCENT:
                targets.append({
                    "price": t,
                    "percent": d
                })

        stop = (
            swing_price * 1.002
            if swing_price > price
            else price * 1.015
        )

        stop = max(
            stop,
            price * (1 + MIN_STOP_DISTANCE_PERCENT / 100)
        )

    steps = [1.0, 2.5, 4.0]

    while len(targets) < 3:
        s = steps[len(targets)]

        np = (
            price * (1 + s / 100)
            if direction == "BUY"
            else price * (1 - s / 100)
        )

        targets.append({
            "price": np,
            "percent": s
        })

    targets.sort(
        key=lambda x: x["price"],
        reverse=(direction == "SELL")
    )

    targets = targets[:3]

    for i, t in enumerate(targets):
        t["position_pct"] = [50, 30, 20][i]

    return {
        "targets": targets,
        "stop": stop,
        "supports": supports,
        "resistances": resistances
    }


# ==========================================
# ساخت پیام یکپارچه برای هر ارز
# ==========================================

def make_combined_message(
    market,
    candles,
    pressure,
    ratio,
    signals
):
    price = candles[-1]["close"]

    lines = [
        f"🔔 {market['name']}/USDT",
        f"💵 قیمت: {price:.6g}",
        f"📊 تغییر روزانه: {market['day_change']:+.2f}٪",
        f"📦 حجم: {ratio:.2f}x میانگین"
    ]

    if is_valid_pressure(pressure):
        lines.extend([
            "",
            f"🟢 خرید: {pressure['buy_pressure']:.1f}٪"
            f" | 🔴 فروش: {pressure['sell_pressure']:.1f}٪",
            f"💰 جریان خالص: {pressure['net']:+,.0f} USDT"
        ])

    lines.extend(["", "📌 هشدارها:"])

    for item in signals:
        lines.append("• " + item)

    if not signals:
        lines.append("• موردی ثبت نشد")

    # اطلاعات ایچیموکو
    ichimoku = signals.get("ichimoku_info") if isinstance(signals, dict) else None

    if ichimoku:
        lines.extend([
            "",
            "☁️ ایچیموکو:",
            f"• وضعیت: {ichimoku['direction']}",
            f"• تنکان: {ichimoku['tenkan']:.6g}",
            f"• کیجون: {ichimoku['kijun']:.6g}"
        ])

    return "\n".join(lines)


# ==========================================
# اسکن هر بازار - ارسال فقط یک پیام
# ==========================================

def scan_market(market, state):
    symbol = market["symbol"]
    candles = get_candles(symbol)

    if len(candles) < 27:
        return

    price = candles[-1]["close"]

    if price <= 0:
        return

    ratio = volume_analysis(candles)
    now = time.time()

    messages = []
    state_updates = []
    ichimoku_key = symbol + "_ICHIMOKU_TOUCH"
    ichimoku_info = None

    # ایچیموکو مستقل از فشار خرید و فروش
    ichimoku = detect_ichimoku_touch(candles)

    if ichimoku:
        if not state.get(ichimoku_key, False):
            ichimoku_info = ichimoku

            event_names = {
                "cross": "تقاطع خطوط",
                "touch": "تماس خطوط",
                "overlap": "هم‌پوشانی خطوط"
            }

            messages.append(
                "☁️ ایچیموکو: "
                + event_names.get(ichimoku["event"], "تغییر خطوط")
                + " - "
                + ichimoku["direction"]
            )

            state_updates.append((ichimoku_key, True))
    else:
        state[ichimoku_key] = False

    # سایر تحلیل‌ها به فشار معتبر نیاز دارند
    pressure = trade_pressure(symbol)

    if is_valid_pressure(pressure):

        # Swing
        swing = get_swing_signal(candles)

        if swing:
            direction = swing["direction"]
            key = symbol + "_SWING_" + direction

            if (
                now - state.get(key, 0) >= MIN_SIGNAL_GAP
                and not has_recent_opposite_signal(
                    symbol,
                    direction,
                    state
                )
            ):
                messages.append(
                    f"سقف/کف: {swing['swing_type']} "
                    f"| جهت: {direction} "
                    f"| فاصله: {swing['distance_pct']:.2f}٪"
                )

                state_updates.append((key, now))

        # Pump
        pump = detect_pump(candles, ratio, pressure)

        if pump:
            key = symbol + "_PUMP"

            if now - state.get(key, 0) >= MIN_PUMP_DUMP_GAP:
                messages.append(
                    f"🚀 پامپ: رشد {pump['gain_pct']:.2f}٪ "
                    f"| شدت: {pump['severity']}"
                )
                state_updates.append((key, now))

        # Dump
        dump = detect_dump(candles, ratio, pressure)

        if dump:
            key = symbol + "_DUMP"

            if now - state.get(key, 0) >= MIN_PUMP_DUMP_GAP:
                messages.append(
                    f"📉 دامپ: افت {dump['drop_pct']:.2f}٪ "
                    f"| شدت: {dump['severity']}"
                )
                state_updates.append((key, now))

        # Pre-Pump
        pre_pump = detect_pre_pump(candles, pressure, ratio)

        if pre_pump:
            key = symbol + "_PRE_PUMP"

            if now - state.get(key, 0) >= MIN_PRE_GAP:
                messages.append(
                    f"⚡ احتمال قبل از پامپ "
                    f"| اطمینان: {pre_pump['confidence']}٪"
                )
                state_updates.append((key, now))

        # Pre-Dump
        pre_dump = detect_pre_dump(candles, pressure, ratio)

        if pre_dump:
            key = symbol + "_PRE_DUMP"

            if now - state.get(key, 0) >= MIN_PRE_GAP:
                messages.append(
                    f"⚡ احتمال قبل از دامپ "
                    f"| اطمینان: {pre_dump['confidence']}٪"
                )
                state_updates.append((key, now))

        # حجم مشکوک
        sus_vol = detect_suspicious_volume(candles, pressure, ratio)

        if sus_vol:
            key = symbol + "_SUSVOL"

            if now - state.get(key, 0) >= MIN_SUSPICIOUS_GAP:
                messages.append(
                    f"📊 حجم مشکوک: {sus_vol['side']} "
                    f"| سطح: {sus_vol['level']} "
                    f"| نسبت حجم: {ratio:.2f}x"
                )
                state_updates.append((key, now))

    # اگر هیچ هشداری وجود ندارد، پیام ارسال نشود
    if not messages:
        return

    # ساخت یک پیام برای تمام هشدارهای همین ارز
    message = make_combined_message(
        market,
        candles,
        pressure,
        ratio,
        messages
    )

    if send_telegram(message):
        for key, value in state_updates:
            state[key] = value


# ==========================================
# اجرای اسکنر
# ==========================================

def main():
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("Telegram credentials missing.")
        return

    state = load_state()
    logging.info("Scanner started.")

    try:
        markets = get_markets()

        if not markets:
            logging.warning("No markets received.")
            return

        total = len(markets)
        completed = 0

        for market in markets:
            try:
                scan_market(market, state)
                completed += 1

                logging.info(
                    "Scanned %s/%s: %s",
                    completed,
                    total,
                    market["symbol"]
                )

            except Exception:
                logging.exception(
                    "Scan error for %s",
                    market["symbol"]
                )

            finally:
                save_state(state)
                time.sleep(SCAN_DELAY)

        logging.info(
            "Scan completed. Markets: %s/%s",
            completed,
            total
        )

    except Exception:
        logging.exception("Main loop error")
        save_state(state)


if __name__ == "__main__":
    main()

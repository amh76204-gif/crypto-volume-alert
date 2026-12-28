import os
import html
import time
import json
import logging
import requests
from io import BytesIO
import math
import re
import hashlib
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo


def gregorian_to_jalali(gy, gm, gd):
    """Convert a Gregorian date to the Jalali calendar without extra packages."""
    g_days_in_month = [0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]

    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621

    gy2 = gy + 1 if gm > 2 else gy
    days = (
        365 * gy
        + (gy2 + 3) // 4
        - (gy2 + 99) // 100
        + (gy2 + 399) // 400
        - 80
        + gd
        + sum(g_days_in_month[:gm])
    )

    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461

    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365

    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30

    return jy, jm, jd


def telegram_timestamp():
    # Tehran is used only to calculate the current local clock.
    # No timezone name or UTC offset is displayed in Telegram.
    now = datetime.now(ZoneInfo("Asia/Tehran"))
    jy, jm, jd = gregorian_to_jalali(now.year, now.month, now.day)
    return f"{jy:04d}-{jm:02d}-{jd:02d}      {now:%H:%M}"


def add_telegram_timestamp(message):
    return f"{message}\n{telegram_timestamp()}"


# ==========================================
# تنظیمات
# ==========================================

NOBITEX = "https://apiv2.nobitex.ir"
TELEGRAM_API = "https://api.telegram.org/bot"

BOT_TOKEN = os.getenv("TELEGRAM_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = "state.json"

TOP_MARKETS = 20
CANDLE_COUNT = 240
SCAN_DELAY = 1.2

SWING_LEFT = 5
SWING_RIGHT = 5
SWING_LOOKBACK = 80

PIVOT_LOOKBACK = 60
PIVOT_LEFT = 2
PIVOT_RIGHT = 2
LEVEL_MERGE_ATR = 0.60
PIVOT_ALERT_ATR = 0.45
PIVOT_ALERT_GAP = 1800

MIN_REWARD_RISK = 2.0
MIN_SPOT_BUY_SCORE = 80
MIN_SPOT_BUY_PRESSURE = 60
MIN_SPOT_BUY_VOLUME_RATIO = 1.15
MIN_VALID_TRADES = 5
MIN_SIGNAL_GAP = 1800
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
session.headers.update({
    "User-Agent": "TraderBot/CryptoVolumeScanner-1.0",
    "Accept": "application/json"
})


# ==========================================
# ابزارهای عمومی
# ==========================================

def api_get(url, params=None, timeout=15):
    try:
        r = session.get(url, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        logging.warning("خطای ارتباط با رابط برنامه‌نویسی: %s", e)
        return None




def to_english_digits(value):
    """Convert Persian and Arabic numerals to ASCII digits."""
    return str(value).translate(str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
        "01234567890123456789"
    ))


def get_usdt_irt_rate():
    """Return USDT/IRT midpoint converted from rial to toman."""
    data = api_get(NOBITEX + "/market/stats", params={"dstCurrency": "rls"})
    if not isinstance(data, dict):
        return None
    stats = data.get("stats", {})
    if not isinstance(stats, dict):
        return None
    item = stats.get("usdt-rls") or stats.get("usdt-irt")
    if not isinstance(item, dict):
        return None
    try:
        buy = float(item.get("bestBuy") or item.get("latest"))
        sell = float(item.get("bestSell") or item.get("latest"))
        rate = ((buy + sell) / 2.0) / 10.0
        return rate if math.isfinite(rate) and rate > 0 else None
    except (TypeError, ValueError):
        return None


def _report_signal_style(signals):
    text = " ".join(str(x) for x in (signals or [])).upper()
    if "BUY" in text or "خرید 🟢" in text:
        return "BUY", (30, 170, 80)
    if "SELL" in text or "فروش 🔴" in text or "خروج اسپات" in text:
        return "SELL", (220, 65, 65)
    return "WAIT", (220, 170, 35)


def make_pressure_chart_png(pressure, signals=None, usd_irt_rate=None):
    """Create a colored pressure chart and cash-flow summary as PNG."""
    if not is_valid_pressure(pressure):
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
        width, height = 1000, 570
        image = Image.new("RGB", (width, height), (19, 25, 36))
        draw = ImageDraw.Draw(image)
        font_paths = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
        font = None
        for fp in font_paths:
            try:
                font = ImageFont.truetype(fp, 28)
                break
            except Exception:
                pass
        if font is None:
            font = ImageFont.load_default()
        small = ImageFont.truetype(font_paths[0], 22) if os.path.exists(font_paths[0]) else font
        buy_p = float(pressure["buy_pressure"])
        sell_p = float(pressure["sell_pressure"])
        label, color = _report_signal_style(signals)
        draw.text((40, 25), "BUY / SELL PRESSURE", fill=(240, 243, 248), font=font)
        draw.text((40, 85), f"BUY  {buy_p:.1f}%", fill=(65, 210, 125), font=font)
        draw.text((690, 85), f"SELL  {sell_p:.1f}%", fill=(245, 90, 90), font=font)
        x0, y0, x1, y1 = 40, 145, 960, 205
        draw.rounded_rectangle((x0, y0, x1, y1), radius=18, fill=(55, 63, 77))
        split = x0 + int((x1-x0) * buy_p / 100)
        if split > x0:
            draw.rounded_rectangle((x0, y0, split, y1), radius=18, fill=(35, 175, 95))
            draw.rectangle((max(x0, split-18), y0, split, y1), fill=(35, 175, 95))
        if split < x1:
            draw.rounded_rectangle((split, y0, x1, y1), radius=18, fill=(215, 65, 65))
            draw.rectangle((split, y0, min(x1, split+18), y1), fill=(215, 65, 65))
        draw.text((40, 235), f"SIGNAL: {label}", fill=color, font=font)
        buy = float(pressure["buy"])
        sell = float(pressure["sell"])
        total = float(pressure["total"])
        net = float(pressure["net"])
        rate = float(usd_irt_rate) if usd_irt_rate else None
        rows = [
            ("TOTAL TRADED VOLUME", total),
            ("BUY INFLOW", buy),
            ("SELL OUTFLOW", sell),
            ("NET FLOW", net),
        ]
        y = 300
        for title, amount in rows:
            draw.text((40, y), title, fill=(205, 214, 226), font=small)
            draw.text((500, y), f"{amount:,.2f} USDT", fill=(245, 245, 245), font=small)
            if rate:
                draw.text((750, y), f"{amount*rate:,.0f} TOMAN", fill=(245, 245, 245), font=small)
            y += 58
        if rate:
            draw.text((40, 535), f"USDT/IRT rate: {rate:,.0f} TOMAN", fill=(160, 175, 195), font=small)
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()
    except Exception as exc:
        logging.warning("Pressure chart creation failed: %s", exc)
        return None


_PENDING_REPORT_IMAGE = None


def send_telegram(message):
    """Send the text report even if the optional chart upload fails."""
    global _PENDING_REPORT_IMAGE
    message = to_english_digits(add_telegram_timestamp(message))
    if len(message) > 4000:
        message = message[:3980] + "\n…"

    if not BOT_TOKEN or not CHAT_ID:
        logging.error("اطلاعات اتصال تلگرام تنظیم نشده است.")
        _PENDING_REPORT_IMAGE = None
        return False

    # The chart is optional. A photo failure must never block the text alert.
    if _PENDING_REPORT_IMAGE:
        try:
            photo_url = TELEGRAM_API + BOT_TOKEN + "/sendPhoto"
            photo_response = session.post(
                photo_url,
                data={"chat_id": CHAT_ID},
                files={"photo": ("pressure.png", _PENDING_REPORT_IMAGE, "image/png")},
                timeout=30
            )
            photo_response.raise_for_status()
            if not photo_response.json().get("ok"):
                logging.warning("ارسال نمودار ناموفق بود؛ متن گزارش جداگانه ارسال می‌شود.")
        except Exception as exc:
            logging.warning("ارسال نمودار ناموفق بود؛ متن گزارش جداگانه ارسال می‌شود: %s", exc)
        finally:
            _PENDING_REPORT_IMAGE = None

    try:
        url = TELEGRAM_API + BOT_TOKEN + "/sendMessage"
        response = session.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=20
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            logging.error("خطای تلگرام: %s", result)
            return False
        return True
    except Exception as exc:
        logging.error("خطا در ارسال پیام تلگرام: %s", exc)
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


def fmt_price(value):
    """قیمت را با دقت توافق‌شده و بدون صفرهای اضافه نمایش می‌دهد."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)

    if not math.isfinite(value):
        return str(value)

    if value >= 1:
        result = f"{value:.4f}"
    elif value >= 0.01:
        result = f"{value:.5f}"
    else:
        result = f"{value:.8f}"

    return result.rstrip("0").rstrip(".")


def format_swing_levels(levels, price, direction):
    """Return stop/target text only when the levels are internally valid."""
    if not isinstance(levels, dict):
        return ""

    try:
        current_price = float(price)
        stop = float(levels.get("stop"))
    except (TypeError, ValueError):
        return ""

    if (
        not math.isfinite(current_price)
        or not math.isfinite(stop)
        or current_price <= 0
        or stop <= 0
    ):
        return ""

    if direction == "BUY" and stop >= current_price:
        return ""

    if direction == "SELL" and stop <= current_price:
        return ""

    if direction not in ("BUY", "SELL"):
        return ""

    raw_targets = levels.get("targets", [])

    if not isinstance(raw_targets, (list, tuple)):
        return ""

    valid_targets = []

    for target in raw_targets:
        if not isinstance(target, dict):
            continue

        try:
            target_price = float(target.get("price"))
            target_percent = float(target.get("percent"))
        except (TypeError, ValueError):
            continue

        if not math.isfinite(target_price) or not math.isfinite(target_percent):
            continue

        if target_price <= 0:
            continue

        if direction == "BUY" and target_price <= current_price:
            continue

        if direction == "SELL" and target_price >= current_price:
            continue

        valid_targets.append((target, target_price, target_percent))

    if not valid_targets:
        return ""

    lines = [f"🛑 حد ضرر: {fmt_price(stop)}"]

    for index, (target, target_price, target_percent) in enumerate(valid_targets[:3], 1):
        line = f"🎯 هدف {index}: {fmt_price(target_price)} ({target_percent:+.2f}٪)"

        if target.get("position_pct") is not None:
            line += f" — {target['position_pct']}٪"

        lines.append(line)

    return "\n".join(lines)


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
# اخبار مرتبط رمزارزها (RSS)
# ==========================================

NEWS_FEEDS = [
    "https://cointelegraph.com/rss",
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
]

NEWS_MAX_AGE_HOURS = 24
NEWS_MAX_ITEMS_PER_COIN = 2
NEWS_SUMMARY_MAX_CHARS = 320

COIN_NAMES = {
    "BTC": ["bitcoin"],
    "ETH": ["ethereum", "ether"],
    "BNB": ["bnb", "binance coin"],
    "XRP": ["ripple", "xrp"],
    "SOL": ["solana"],
    "ADA": ["cardano"],
    "DOGE": ["dogecoin"],
    "TRX": ["tron"],
    "TON": ["toncoin", "the open network"],
    "AVAX": ["avalanche"],
    "DOT": ["polkadot"],
    "LINK": ["chainlink"],
    "LTC": ["litecoin"],
    "BCH": ["bitcoin cash"],
    "ETC": ["ethereum classic"],
    "ATOM": ["cosmos"],
    "NEAR": ["near protocol"],
    "APT": ["aptos"],
    "ARB": ["arbitrum"],
    "OP": ["optimism"],
    "SUI": ["sui"],
    "SHIB": ["shiba inu"],
    "PEPE": ["pepe"],
    "FIL": ["filecoin"],
    "ICP": ["internet computer"],
    "INJ": ["injective"],
    "AAVE": ["aave"],
    "UNI": ["uniswap"],
    "MKR": ["maker"],
    "XLM": ["stellar"],
    "XMR": ["monero"],
    "HBAR": ["hedera"],
    "VET": ["vechain"],
    "ALGO": ["algorand"],
    "FTM": ["fantom"],
    "MATIC": ["polygon"],
    "POL": ["polygon"],
    "EOS": ["eos"],
    "XTZ": ["tezos"],
    "SAND": ["the sandbox"],
    "MANA": ["decentraland"],
    "GRT": ["the graph"],
    "RUNE": ["thorchain"],
    "CRV": ["curve"],
    "COMP": ["compound"],
    "SNX": ["synthetix"],
    "DYDX": ["dydx"],
    "WIF": ["dogwifhat"],
    "BONK": ["bonk"],
    "FLOKI": ["floki"],
    "JUP": ["jupiter"],
    "TIA": ["celestia"],
    "SEI": ["sei"],
    "ONDO": ["ondo"],
    "PENDLE": ["pendle"],
    "RENDER": ["render", "render network"],
    "FET": ["fetch.ai", "artificial superintelligence alliance"],
    "QNT": ["quant network"],
    "KAS": ["kaspa"],
    "ZEC": ["zcash"],
    "DASH": ["dash"],
    "ENS": ["ethereum name service"],
    "IMX": ["immutable"],
    "STX": ["stacks"],
    "LDO": ["lido"],
    "EGLD": ["multiversx"],
    "THETA": ["theta network"],
    "AXS": ["axie infinity"],
    "GALA": ["gala games"],
    "FLOW": ["flow blockchain"],
    "MINA": ["mina protocol"],
    "IOTA": ["iota"],
    "KAVA": ["kava"],
    "ROSE": ["oasis network"],
    "ZIL": ["zilliqa"],
    "ENJ": ["enjin"],
    "CHZ": ["chiliz"],
    "BAT": ["basic attention token"],
    "1INCH": ["1inch"],
    "CAKE": ["pancakeswap"],
    "YFI": ["yearn.finance"],
    "FTT": ["ftx token"],
    "LUNC": ["terra luna classic"],
    "USTC": ["terrausd classic"],
}


def _clean_news_text(value):
    if not value:
        return ""

    value = re.sub(r"<[^>]+>", " ", str(value))
    value = html.unescape(value)

    return re.sub(r"\s+", " ", value).strip()


def translate_news_to_persian(value):
    """Translate RSS text to Persian; return an empty string if translation is unavailable."""
    value = _clean_news_text(value)

    if not value:
        return ""

    try:
        response = session.get(
            "https://translate.googleapis.com/translate_a/single",
            params={
                "client": "gtx",
                "sl": "auto",
                "tl": "fa",
                "dt": "t",
                "q": value[:4000]
            },
            timeout=12,
        )

        response.raise_for_status()
        payload = response.json()

        translated = "".join(
            part[0] for part in payload[0] if part and part[0]
        )

        return _clean_news_text(translated)

    except Exception as exc:
        logging.warning("Persian news translation unavailable: %s", exc)
        return ""


def fetch_crypto_news():
    """Fetch RSS news once per scan run and translate its display text to Persian."""
    items = []
    seen = set()

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=NEWS_MAX_AGE_HOURS)

    for feed_url in NEWS_FEEDS:
        try:
            response = session.get(feed_url, timeout=12)
            response.raise_for_status()

            root = ET.fromstring(response.content)

            for item in root.iter():
                tag = item.tag.split("}")[-1].lower()

                if tag not in ("item",):
                    continue

                fields = {}

                for child in list(item):
                    key = child.tag.split("}")[-1].lower()

                    if key == "link" and child.text:
                        fields[key] = child.text.strip()

                    elif key in (
                        "title",
                        "description",
                        "summary",
                        "pubdate",
                        "published",
                        "content:encoded"
                    ):
                        fields[key] = child.text or ""

                title = _clean_news_text(fields.get("title", ""))

                summary = _clean_news_text(
                    fields.get("description")
                    or fields.get("summary")
                    or fields.get("content:encoded")
                    or ""
                )

                link = fields.get("link", "")
                date_text = fields.get("pubdate") or fields.get("published") or ""

                if not title or not link:
                    continue

                try:
                    published = parsedate_to_datetime(date_text)

                    if published.tzinfo is None:
                        published = published.replace(tzinfo=timezone.utc)

                    published = published.astimezone(timezone.utc)

                except Exception:
                    continue

                if published < cutoff or published > now + timedelta(hours=1):
                    continue

                fingerprint = hashlib.sha256(
                    (link or title).encode("utf-8")
                ).hexdigest()[:16]

                if fingerprint in seen:
                    continue

                seen.add(fingerprint)

                title_fa = translate_news_to_persian(title)
                summary_fa = translate_news_to_persian(summary) if summary else ""

                items.append({
                    "title": title_fa[:220] if title_fa else "ترجمه عنوان خبر موقتاً در دسترس نیست",
                    "summary": summary_fa[:NEWS_SUMMARY_MAX_CHARS],
                    "link": link,
                    "published": published.isoformat(),
                    "id": fingerprint,
                    "search_text": (title + " " + summary).lower(),
                })

        except Exception as exc:
            logging.warning("News feed unavailable (%s): %s", feed_url, exc)

    items.sort(key=lambda x: x["published"], reverse=True)

    return items


def get_relevant_news(market, news_items, state):
    """Return fresh, symbol-relevant, not-yet-sent news for this market."""
    if not news_items:
        return [], []

    symbol = market["name"].upper()
    names = COIN_NAMES.get(symbol, [])

    ticker_pattern = (
        re.compile(
            r"(?<![A-Z0-9])" + re.escape(symbol) + r"(?![A-Z0-9])",
            re.I
        )
        if len(symbol) >= 3 else None
    )

    result = []
    state_updates = []

    for item in news_items:
        haystack = item["search_text"]

        matched = bool(
            ticker_pattern and ticker_pattern.search(haystack)
        )

        if not matched:
            for coin_name in names:
                if re.search(
                    r"(?<![a-z0-9])" + re.escape(coin_name.lower()) + r"(?![a-z0-9])",
                    haystack
                ):
                    matched = True
                    break

        if not matched:
            continue

        key = "NEWS_" + symbol + "_" + item["id"]

        if state.get(key):
            continue

        result.append(item)
        state_updates.append((key, True))

        if len(result) >= NEWS_MAX_ITEMS_PER_COIN:
            break

    return result, state_updates


# ==========================================
# دریافت داده‌ها
# ==========================================

def get_markets():
    """فقط بازار تتر در برابر ریال نوبیتکس (USDTIRT) را برمی‌گرداند."""
    data = api_get(
        NOBITEX + "/market/stats",
        params={"dstCurrency": "rls"}
    )

    if not data or data.get("status") != "ok":
        logging.error("دریافت آمار بازار USDT/IRT ناموفق بود.")
        return []

    stats = data.get("stats", {})
    if not isinstance(stats, dict):
        return []

    # نام بازار در آمار نوبیتکس usdt-rls است؛ نماد نمودار/معاملات USDTIRT است.
    info = stats.get("usdt-rls") or stats.get("usdt-irt")
    if not isinstance(info, dict):
        logging.error("بازار USDT/IRT در پاسخ نوبیتکس پیدا نشد.")
        return []

    try:
        price = float(info.get("latest", 0))
        volume = float(info.get("volumeDst", 0))
        change = float(info.get("dayChange", 0))
        if price <= 0:
            logging.error("قیمت معتبر برای بازار USDT/IRT دریافت نشد.")
            return []

        return [{
            "symbol": "usdt-rls",
            "name": "USDT",
            "pair": "USDT/IRT",
            "price": price,
            "volume": volume,
            "day_change": change
        }]
    except (ValueError, TypeError):
        logging.exception("خطا در خواندن آمار بازار USDT/IRT")
        return []


def nobitex_udf_symbol(symbol):
    """نماد سازگار با API کندل و معاملات برای بازار تتر/ریال."""
    if str(symbol).lower() in ("usdt-rls", "usdt-irt", "usdtirt"):
        return "USDTIRT"
    return str(symbol).replace("-", "").upper()


def get_candles(symbol, resolution="5", count=None):
    """دریافت کندل بسته‌شده؛ resolution با API سازگار با UDF نوبیتکس است."""
    interval_minutes = {
        "5": 5,
        "15": 15,
        "60": 60,
        "240": 240,
        "D": 1440
    }.get(str(resolution))

    if interval_minutes is None:
        return []

    count = int(count or CANDLE_COUNT)
    now = int(time.time())
    start = now - (count * interval_minutes * 60)

    udf = nobitex_udf_symbol(symbol)

    data = api_get(
        NOBITEX + "/market/udf/history",
        params={
            "symbol": udf,
            "resolution": str(resolution),
            "from": start,
            "to": now
        }
    )

    if not data or data.get("s") != "ok":
        return []

    try:
        lengths = [
            len(data[k])
            for k in ("t", "o", "h", "l", "c", "v")
        ]

        n = min(lengths)
        candles = []

        for i in range(n):
            candle = {
                "time": int(data["t"][i]),
                "open": float(data["o"][i]),
                "high": float(data["h"][i]),
                "low": float(data["l"][i]),
                "close": float(data["c"][i]),
                "volume": float(data["v"][i])
            }

            if (
                all(
                    math.isfinite(candle[k])
                    for k in ("open", "high", "low", "close", "volume")
                )
                and candle["low"] > 0
                and candle["high"] >= candle["low"]
                and candle["volume"] >= 0
            ):
                candles.append(candle)

        # آخرین کندل معمولاً هنوز در حال تشکیل است؛ از آن در سیگنال استفاده نمی‌شود.
        if len(candles) > 1:
            candles = candles[:-1]

        return candles

    except (KeyError, ValueError, TypeError, IndexError):
        return []


def trade_pressure(symbol):
    """محاسبه فشار از معاملات برگشتی API؛ این داده لزوماً کل بازار نیست."""
    udf = nobitex_udf_symbol(symbol)

    data = api_get(
        NOBITEX + "/v2/trades/" + udf,
        timeout=12
    )

    if not data:
        return None

    if isinstance(data, dict):
        trades = data.get("trades", [])

    elif isinstance(data, list):
        trades = data

    else:
        return None

    if not isinstance(trades, list):
        return None

    buy_val = 0.0
    sell_val = 0.0
    valid_count = 0

    for trade in trades:
        try:
            price = float(trade.get("price", 0))
            volume = float(trade.get("volume", 0))
            side = str(
                trade.get("type", trade.get("side", ""))
            ).lower()

            if (
                not math.isfinite(price)
                or not math.isfinite(volume)
                or price <= 0
                or volume <= 0
            ):
                continue

            value = price * volume

            if side in ("buy", "bid"):
                buy_val += value

            elif side in ("sell", "ask"):
                sell_val += value

            else:
                continue

            valid_count += 1

        except (AttributeError, TypeError, ValueError):
            continue

    total = buy_val + sell_val

    if total <= 0 or valid_count < MIN_VALID_TRADES:
        return None

    return {
        "buy": buy_val,
        "sell": sell_val,
        "total": total,
        "net": buy_val - sell_val,
        "buy_pressure": buy_val / total * 100,
        "sell_pressure": sell_val / total * 100,
        "trade_count": valid_count,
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

    try:
        if int(p.get("trade_count", 0)) < MIN_VALID_TRADES:
            return False

    except (TypeError, ValueError):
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
        event = "cross_up" if current_diff > 0 else "cross_down"

        return {
            "event": event,
            "tenkan": current["tenkan"],
            "kijun": current["kijun"],
            "direction": "رو به بالا" if current_diff > 0 else "رو به پایین"
        }

    return None


def make_ichimoku_message(market, price, info):
    labels = {
        "touch": "تنکان و کیجون مماس شده‌اند.",
        "overlap": "تنکان و کیجون روی هم افتاده‌اند.",
        "cross_up": "تقاطع رو به بالا 🟢",
        "cross_down": "تقاطع رو به پایین 🔴",
    }

    return "☁️ ایچیموکو\n" + labels.get(
        info.get("event"),
        "وضعیت ایچیموکو تغییر کرده است."
    )


# ==========================================
# نمودار قدرت خرید/فروش
# ==========================================

def pressure_left_right_chart(pressure):
    if not is_valid_pressure(pressure):
        return ""

    buy_p = pressure["buy_pressure"]
    sell_p = pressure["sell_pressure"]

    buy_val = pressure["buy"]
    sell_val = pressure["sell"]

    buy_blocks = max(0, min(20, round(buy_p / 5)))
    sell_blocks = 20 - buy_blocks

    chart = "🟢" * buy_blocks + "🔴" * sell_blocks

    if buy_p >= 70:
        status = "🟢 فشار خرید قوی"

    elif sell_p >= 70:
        status = "🔴 فشار فروش قوی"

    elif buy_p > sell_p:
        status = "🟢 خریداران غالب"

    else:
        status = "🔴 فروشندگان غالب"

    return (
        f"🟢 خریدار {buy_p:.1f}%"
        f"                 🔴 فروشنده {sell_p:.1f}%\n"
        f"{chart}\n"
        f"🟢 ورود {buy_val:,.0f}"
        f"                 🔴 خروج {sell_val:,.0f}\n"
        f"{status}"
    )


def calculate_atr(candles, period=14):
    if len(candles) < 2:
        return 0.0

    true_ranges = []

    for i in range(1, len(candles)):
        c = candles[i]
        prev = candles[i - 1]

        tr = max(
            c["high"] - c["low"],
            abs(c["high"] - prev["close"]),
            abs(c["low"] - prev["close"])
        )

        if math.isfinite(tr) and tr >= 0:
            true_ranges.append(tr)

    sample = true_ranges[-period:]

    return sum(sample) / len(sample) if sample else 0.0


def classify_market_structure(candles):
    """روند بر پایه توالی سقف‌ها و کف‌های نوسانی تأییدشده؛ نه درصد ثابت."""
    if len(candles) < 30:
        return "نامشخص"

    swings = detect_swing_points(candles)

    highs = [
        x["price"] for x in swings if x["type"] == "HIGH"
    ][-3:]

    lows = [
        x["price"] for x in swings if x["type"] == "LOW"
    ][-3:]

    if len(highs) < 2 or len(lows) < 2:
        return "نامشخص"

    hh = highs[-1] > highs[-2]
    hl = lows[-1] > lows[-2]
    lh = highs[-1] < highs[-2]
    ll = lows[-1] < lows[-2]

    if hh and hl:
        return "صعودی"

    if lh and ll:
        return "نزولی"

    if (hh and ll) or (lh and hl):
        return "درحال‌تغییر"

    return "خنثی"


# ==========================================
# سقف/کف Swing
# ==========================================

def detect_swing_points(candles):
    swings = []

    if len(candles) < SWING_LEFT + SWING_RIGHT + 2:
        return swings

    start = max(
        SWING_LEFT,
        len(candles) - SWING_LOOKBACK
    )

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
    """برگشت از سقف/کف محلی با تأیید کندل بسته‌شده و مقیاس ATR."""
    if len(candles) < max(SWING_LEFT + SWING_RIGHT + 2, 35):
        return None

    atr = calculate_atr(candles)

    if atr <= 0:
        return None

    swings = detect_swing_points(candles)

    confirmed = [
        x for x in swings
        if len(candles) - 1 - x["index"] >= SWING_RIGHT
    ]

    if not confirmed:
        return None

    current = candles[-1]
    previous = candles[-2]
    price = current["close"]

    last_high = next(
        (x for x in reversed(confirmed) if x["type"] == "HIGH"),
        None
    )

    last_low = next(
        (x for x in reversed(confirmed) if x["type"] == "LOW"),
        None
    )

    body = abs(current["close"] - current["open"])

    if last_high and last_high["price"] > price:
        distance = last_high["price"] - price

        if (
            distance >= 0.8 * atr
            and current["close"] < current["open"]
            and current["close"] < previous["close"]
            and body >= 0.15 * atr
        ):
            return {
                "direction": "SELL",
                "swing_price": last_high["price"],
                "swing_type": "سقف محلی",
                "distance_pct": abs(
                    percent_change(last_high["price"], price)
                )
            }

    if last_low and last_low["price"] < price:
        distance = price - last_low["price"]

        if (
            distance >= 0.8 * atr
            and current["close"] > current["open"]
            and current["close"] > previous["close"]
            and body >= 0.15 * atr
        ):
            return {
                "direction": "BUY",
                "swing_price": last_low["price"],
                "swing_type": "کف محلی",
                "distance_pct": abs(
                    percent_change(last_low["price"], price)
                )
            }

    return None


def detect_candlestick_patterns(candles):
    """الگوهای کندلی ساده و قابل‌آزمون؛ خروجی به‌تنهایی سیگنال معامله نیست."""
    if len(candles) < 3:
        return []

    c = candles[-1]
    p = candles[-2]
    p2 = candles[-3]

    body = abs(c["close"] - c["open"])
    span = max(c["high"] - c["low"], 1e-12)

    upper = c["high"] - max(c["open"], c["close"])
    lower = min(c["open"], c["close"]) - c["low"]

    patterns = []

    if (
        lower >= max(body * 2.0, span * 0.45)
        and upper <= span * 0.25
        and c["close"] > c["open"]
    ):
        patterns.append("چکش صعودی")

    if (
        c["close"] > c["open"]
        and p["close"] < p["open"]
        and c["open"] <= p["close"]
        and c["close"] >= p["open"]
    ):
        patterns.append("انگالفینگ صعودی")

    if (
        p2["close"] < p2["open"]
        and abs(p["close"] - p["open"])
        <= max(abs(p2["close"] - p2["open"]) * 0.55, 1e-12)
        and c["close"] > c["open"]
        and c["close"] > (p2["open"] + p2["close"]) / 2
    ):
        patterns.append("ستاره صبحگاهی احتمالی")

    if body / span <= 0.10:
        patterns.append("دوجی")

    if (
        upper >= max(body * 2.0, span * 0.45)
        and lower <= span * 0.25
        and c["close"] < c["open"]
    ):
        patterns.append("ستاره ثاقب احتمالی")

    return patterns


def score_spot_buy(
    candles,
    candles_15m,
    candles_1h,
    candles_4h,
    pressure,
    ratio
):
    """امتیاز کیفی ۰..۱۰۰؛ تنها با هم‌جهتی چند شاهد اجازه خرید می‌دهد."""
    if len(candles) < 35 or not is_valid_pressure(pressure):
        return {
            "score": 0,
            "reasons": ["داده ناکافی"],
            "patterns": []
        }

    score = 0
    reasons = []

    trends = [
        classify_market_structure(candles_15m)
        if len(candles_15m) >= 30 else "نامشخص",

        classify_market_structure(candles_1h)
        if len(candles_1h) >= 30 else "نامشخص",

        classify_market_structure(candles_4h)
        if len(candles_4h) >= 30 else "نامشخص",
    ]

    for trend, weight, label in zip(
        trends,
        (15, 25, 25),
        ("۱۵دقیقه", "۱ساعته", "۴ساعته")
    ):
        if trend == "صعودی":
            score += weight
            reasons.append(f"روند {label} صعودی")

        elif trend == "نزولی":
            score -= weight
            reasons.append(f"روند {label} نزولی")

    if pressure["buy_pressure"] >= 65 and pressure["net"] > 0:
        score += 15
        reasons.append("فشار خرید قوی")

    elif (
        pressure["buy_pressure"] >= MIN_SPOT_BUY_PRESSURE
        and pressure["net"] > 0
    ):
        score += 8
        reasons.append("فشار خرید مثبت")

    if ratio >= 1.5:
        score += 10
        reasons.append("حجم بالاتر از میانگین")

    elif ratio >= MIN_SPOT_BUY_VOLUME_RATIO:
        score += 5
        reasons.append("افزایش نسبی حجم")

    patterns = detect_candlestick_patterns(candles)

    bullish = {
        "چکش صعودی",
        "انگالفینگ صعودی",
        "ستاره صبحگاهی احتمالی"
    }

    if bullish.intersection(patterns):
        score += 10
        reasons.append("الگوی کندلی صعودی")

    last = candles[-1]
    prev = candles[-2]

    if (
        last["close"] > last["open"]
        and last["close"] > prev["high"]
    ):
        score += 10
        reasons.append("تأیید شکست سقف کندل قبل")

    levels = get_levels(candles, last["close"])
    atr = levels.get("atr", 0.0)

    near_support = bool(
        atr > 0
        and levels["supports"]
        and abs(last["close"] - levels["supports"][0]) <= 1.25 * atr
    )

    if near_support:
        score += 10
        reasons.append("هم‌جواری با حمایت")

    if trends[2] == "نزولی":
        score = min(score, 59)

    return {
        "score": max(0, min(100, score)),
        "reasons": reasons,
        "patterns": patterns,
        "trends": trends
    }


def detect_bullish_liquidity_sweep(candles):
    """شکار نقدینگی صعودی: نفوذ زیر کف پیوت و بسته‌شدن دوباره بالای آن."""
    if len(candles) < 12:
        return None

    recent = candles[-1]
    prior_lows = [x["low"] for x in candles[-12:-2]]

    if not prior_lows:
        return None

    reference = min(prior_lows)

    if (
        recent["low"] < reference
        and recent["close"] > reference
        and recent["close"] > recent["open"]
    ):
        return {
            "level": reference,
            "close": recent["close"]
        }

    return None


def detect_pump(candles, ratio, pressure):
    if not is_valid_pressure(pressure) or len(candles) < PUMP_CANDLE_WINDOW + 2:
        return None

    recent = candles[-PUMP_CANDLE_WINDOW:]
    start = recent[0]["open"]
    end = recent[-1]["close"]

    if start <= 0:
        return None

    gain = percent_change(start, end)
    atr = calculate_atr(candles)

    dynamic_gain_pct = (
        atr * math.sqrt(PUMP_CANDLE_WINDOW) / start * 100 * 2.0
        if atr > 0
        else PUMP_MIN_GAIN_PCT
    )

    required_gain = max(1.0, dynamic_gain_pct)

    max_body = max(
        abs(percent_change(c["open"], c["close"]))
        for c in recent
    )

    current = candles[-1]

    if (
        gain >= required_gain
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
    atr = calculate_atr(candles)

    dynamic_drop_pct = (
        atr * math.sqrt(DUMP_CANDLE_WINDOW) / start * 100 * 2.0
        if atr > 0
        else DUMP_MIN_DROP_PCT
    )

    required_drop = max(1.0, dynamic_drop_pct)
    current = candles[-1]
    single = percent_change(current["open"], current["close"])

    flash = (
        single <= -DUMP_FLASH_CRASH_PCT
        and ratio >= DUMP_MIN_VOLUME_RATIO
        and current["close"] < current["open"]
        and pressure["sell_pressure"] >= 60
    )

    normal = (
        drop <= -required_drop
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
        "بحرانی"
        if ratio >= CRITICAL_VOL_RATIO
        else "مشکوک"
    )

    if net > 0 and bp >= 60:
        side = "🟢 فشار خرید احتمالی در معاملات دریافتی"

    elif net < 0 and sp >= 60:
        side = "🔴 فشار فروش احتمالی در معاملات دریافتی"

    elif is_bullish and bp >= 50:
        side = "🟢 فشار خرید احتمالی"

    elif not is_bullish and sp >= 50:
        side = "🔴 فشار فروش احتمالی"

    else:
        side = "🟡 فشار خرید/فروش احتمالی"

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

    start = max(
        PIVOT_LEFT,
        len(candles) - PIVOT_LOOKBACK
    )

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


def merge_nearby_levels(levels, tolerance):
    """ادغام پیوت‌ها با تلورانس مبتنی بر نوسان (ATR)، نه درصد ثابت."""
    if not levels:
        return []

    tolerance = max(float(tolerance or 0), 1e-12)

    levels = sorted(
        float(x)
        for x in levels
        if math.isfinite(float(x)) and float(x) > 0
    )

    clusters = []

    for value in levels:
        if (
            not clusters
            or abs(value - clusters[-1]["price"]) > tolerance
        ):
            clusters.append({
                "price": value,
                "count": 1,
                "low": value,
                "high": value
            })

        else:
            c = clusters[-1]
            c["count"] += 1

            c["price"] = (
                (c["price"] * (c["count"] - 1)) + value
            ) / c["count"]

            c["low"] = min(c["low"], value)
            c["high"] = max(c["high"], value)

    return clusters


def get_levels(candles, price):
    supports, resistances = find_pivot_levels(candles)
    atr = calculate_atr(candles)

    if atr <= 0:
        return {
            "supports": [],
            "resistances": [],
            "atr": 0.0
        }

    tolerance = atr * LEVEL_MERGE_ATR

    support_clusters = merge_nearby_levels(supports, tolerance)
    resistance_clusters = merge_nearby_levels(resistances, tolerance)

    sp = [
        x for x in support_clusters
        if x["price"] < price
    ]

    rp = [
        x for x in resistance_clusters
        if x["price"] > price
    ]

    sp.sort(
        key=lambda x: (
            abs(price - x["price"]) / atr,
            -x["count"]
        )
    )

    rp.sort(
        key=lambda x: (
            abs(x["price"] - price) / atr,
            -x["count"]
        )
    )

    return {
        "supports": [x["price"] for x in sp[:3]],
        "resistances": [x["price"] for x in rp[:3]],
        "atr": atr,
        "support_zones": sp[:3],
        "resistance_zones": rp[:3]
    }


def get_pivot_proximity_alerts(candles, price, ratio=None):
    """فقط نزدیک‌ترین ناحیه معتبر را با آستانه ATR گزارش می‌کند."""
    if (
        not isinstance(price, (int, float))
        or not math.isfinite(float(price))
        or price <= 0
    ):
        return []

    if ratio is None or ratio < 0.3:
        return []

    levels = get_levels(candles, price)
    atr = levels.get("atr", 0)

    if atr <= 0:
        return []

    candidates = []

    if levels["supports"]:
        value = levels["supports"][0]
        d = abs(price - value)

        if d <= atr * PIVOT_ALERT_ATR:
            candidates.append((
                d / atr,
                "SUPPORT",
                value,
                abs(percent_change(value, price))
            ))

    if levels["resistances"]:
        value = levels["resistances"][0]
        d = abs(value - price)

        if d <= atr * PIVOT_ALERT_ATR:
            candidates.append((
                d / atr,
                "RESISTANCE",
                value,
                abs(percent_change(price, value))
            ))

    if not candidates:
        return []

    _, side, value, distance = min(
        candidates,
        key=lambda x: x[0]
    )

    if side == "SUPPORT":
        msg = (
            f"📍 هشدار نزدیک‌شدن به ناحیه حمایت | "
            f"محدوده مرجع: {fmt_price(value)} | "
            f"فاصله: {distance:.2f}٪"
        )
        suffix = "_PIVOT_SUPPORT"

    else:
        msg = (
            f"📍 هشدار نزدیک‌شدن به ناحیه مقاومت | "
            f"محدوده مرجع: {fmt_price(value)} | "
            f"فاصله: {distance:.2f}٪"
        )
        suffix = "_PIVOT_RESISTANCE"

    return [{
        "side": side,
        "key_suffix": suffix,
        "message": msg
    }]


def calculate_targets_and_stop(candles, price, direction, swing_price):
    """برای خرید اسپات: حدضرر و اهداف از ساختار قیمت و ATR استخراج می‌شوند."""
    if direction != "BUY":
        return None

    try:
        price = float(price)
        swing_price = float(swing_price)

    except (TypeError, ValueError):
        return None

    levels = get_levels(candles, price)
    atr = levels.get("atr", 0)

    if (
        price <= 0
        or swing_price <= 0
        or atr <= 0
        or swing_price >= price
    ):
        return None

    stop = swing_price - (0.25 * atr)

    if stop <= 0 or stop >= price:
        return None

    risk = price - stop

    candidates = [
        x for x in levels["resistances"]
        if x > price
    ]

    valid = []

    for target in candidates:
        reward = target - price
        rr = reward / risk if risk else 0

        if reward > 0 and rr >= MIN_REWARD_RISK:
            valid.append({
                "price": target,
                "percent": percent_change(price, target),
                "rr": rr
            })

    if not valid:
        return None

    valid.sort(key=lambda x: x["price"])
    valid = valid[:3]

    for i, item in enumerate(valid):
        item["position_pct"] = [50, 30, 20][i]

    return {
        "targets": valid,
        "stop": stop,
        "supports": levels["supports"],
        "resistances": levels["resistances"],
        "atr": atr
    }


def make_combined_message(
    market,
    candles,
    pressure,
    ratio,
    signals,
    ichimoku_info=None,
    news_items=None,
    trend_context=None,
    usd_irt_rate=None
):
    global _PENDING_REPORT_IMAGE
    price = candles[-1]["close"]

    lines = [
        f"🪙 {market.get('pair', market['name'] + '/USDT')}",
        f"💰 قیمت: {fmt_price(price)}",
        f"📊 تغییر روزانه: {market['day_change']:+.2f}٪",
        (
            f"📈 نسبت حجم معاملات: {ratio:.2f} برابر"
            if ratio >= 0.01
            else "📈 نسبت حجم معاملات: —"
        )
    ]

    if trend_context:
        lines.append(
            "🧭 ساختار روند | " + " | ".join(
                f"{label}: {value}"
                for label, value in trend_context.items()
            )
        )

    levels = get_levels(candles, price)

    if levels["supports"] or levels["resistances"]:
        lines.extend(["", "📍 حمایت و مقاومت"])

        for i, zone in enumerate(
            levels.get("support_zones", []),
            1
        ):
            lines.append(
                f"• ناحیه حمایت {i}: "
                f"{fmt_price(zone['low'])} تا {fmt_price(zone['high'])} "
                f"| تعداد واکنش‌های پیوت: {zone['count']}"
            )

        for i, zone in enumerate(
            levels.get("resistance_zones", []),
            1
        ):
            lines.append(
                f"• ناحیه مقاومت {i}: "
                f"{fmt_price(zone['low'])} تا {fmt_price(zone['high'])} "
                f"| تعداد واکنش‌های پیوت: {zone['count']}"
            )

    signals = signals or []

    pivot_msgs = [
        x for x in signals
        if x.startswith("📍 هشدار نزدیک‌شدن")
    ]

    pre_msgs = [
        x for x in signals
        if x.startswith("⚡ احتمال قبل از")
    ]

    trade_msgs = [
        x for x in signals
        if x not in pivot_msgs
        and x not in pre_msgs
        and not x.startswith((
            "⚠️ هشدار احتمالی:",
            "📊 حجم مشکوک"
        ))
        and not x.startswith((
            "🛑 حد ضرر",
            "🎯 TP",
            "📊 سود/ریسک"
        ))
    ]

    level_msgs = [
        x for x in signals
        if x.startswith((
            "🛑 حد ضرر",
            "🎯 TP",
            "📊 سود/ریسک"
        ))
    ]

    suspicious_msgs = [
        x for x in signals
        if x.startswith((
            "⚠️ هشدار احتمالی:",
            "📊 حجم مشکوک"
        ))
    ]

    if pivot_msgs:
        lines.extend(["", "📌 هشدار حمایت/مقاومت"])
        lines.extend(
            "• " + x.replace("📍 ", "")
            for x in pivot_msgs
        )

    if pre_msgs:
        lines.extend(["", "🚀 پیش‌هشدارها"])

        for item in pre_msgs:
            label = (
                "پیش‌هشدار پامپ"
                if "پامپ" in item
                else "پیش‌هشدار دامپ"
            )

            details = (
                item
                .replace("⚡ احتمال قبل از پامپ", "")
                .replace("⚡ احتمال قبل از دامپ", "")
                .strip(" |")
            )

            lines.append(
                f"• {label}" + (f" | {details}" if details else "")
            )

    if trade_msgs:
        lines.extend(["", "🔔 سیگنال‌های معاملاتی"])

        for item in trade_msgs:
            if item.startswith("سقف/کف:"):
                direction_label = (
                    "خرید اسپات 🟢"
                    if "خرید 🟢" in item
                    else "هشدار خروج اسپات ⚠️"
                )

                lines.append(f"• سیگنال نوسانی {direction_label}")
                lines.append("  " + item)

            else:
                lines.append("• " + item)

    if level_msgs:
        lines.extend(["", "🎯 حد ضرر و اهداف"])
        lines.extend(level_msgs)

    if is_valid_pressure(pressure):
        if usd_irt_rate is None:
            usd_irt_rate = get_usdt_irt_rate()
        lines.extend([
            "",
            "⚖️ قدرت خرید و فروش",
            f"• خرید: {pressure['buy_pressure']:.1f}٪ 🟢",
            f"• فروش: {pressure['sell_pressure']:.1f}٪ 🔴",
            "",
            "📊 نمودار فشار خرید و فروش",
            pressure_left_right_chart(pressure),
            "",
            "💸 جریان معاملات دریافتی از API",
            f"• ارزش خرید: {pressure['buy']:,.0f} تتر",
            f"• ارزش فروش: {pressure['sell']:,.0f} تتر",
            f"• خالص خرید/فروش: {pressure['net']:+,.0f} تتر",
            f"• تعداد معاملات معتبر بررسی‌شده: {pressure['trade_count']}",
            "(نمونه معاملات برگشتی API؛ لزوماً نماینده کل بازار نیست.)"
        ])
        if usd_irt_rate:
            rate = float(usd_irt_rate)
            lines.extend([
                f"• حجم کل: {pressure['total'] * rate:,.0f} تومان",
                f"• ورود پول: {pressure['buy'] * rate:,.0f} تومان",
                f"• خروج پول: {pressure['sell'] * rate:,.0f} تومان",
                f"• خالص جریان پول: {pressure['net'] * rate:+,.0f} تومان",
                f"• نرخ مبنا: هر USDT برابر {rate:,.0f} تومان (نوبیتکس)"
            ])
        _PENDING_REPORT_IMAGE = make_pressure_chart_png(
            pressure, signals, usd_irt_rate
        )

    else:
        lines.extend([
            "",
            "⚖️ قدرت خرید و فروش: داده ناکافی "
            "(کمتر از ۵ معامله معتبر یا پاسخ نامعتبر API)"
        ])

    if suspicious_msgs:
        lines.extend(["", "⚠️ هشدار حجم مشکوک"])

        for item in suspicious_msgs:
            lines.append("• " + item)

    return "\n".join(lines)


# ==========================================
# اجرای اصلی اسکنر
# ==========================================

def run_scan():
    """اسکن بازار و ارسال گزارش هر ارز به تلگرام."""
    global _PENDING_REPORT_IMAGE

    if not BOT_TOKEN or not CHAT_ID:
        logging.error("TELEGRAM_BOT_TOKEN یا TELEGRAM_CHAT_ID تنظیم نشده است؛ ارسال متوقف شد.")
        return False

    logging.info("شروع اسکن بازار نوبیتکس")
    markets = get_markets()
    if not markets:
        logging.error("فهرست بازارها از نوبیتکس دریافت نشد یا خالی است.")
        send_telegram("⚠️ اسکنر اجرا شد، اما دریافت فهرست بازارهای نوبیتکس ناموفق بود.")
        return False

    state = load_state()
    news_items = fetch_crypto_news()
    usd_irt_rate = get_usdt_irt_rate()
    sent = 0
    failed = 0
    scanned = 0

    for market in markets:
        symbol = market["symbol"]
        try:
            candles = get_candles(symbol, "5")
            if len(candles) < 35:
                logging.warning("داده کندل کافی نیست: %s", symbol)
                continue

            candles_15m = get_candles(symbol, "15")
            candles_1h = get_candles(symbol, "60")
            candles_4h = get_candles(symbol, "240")
            pressure = trade_pressure(symbol)
            ratio = volume_analysis(candles)
            signals = []
            trend_context = {}

            for label, series in (("15m", candles_15m), ("1h", candles_1h), ("4h", candles_4h)):
                if len(series) >= 30:
                    trend_context[label] = classify_market_structure(series)

            swing = get_swing_signal(candles)
            if swing:
                signals.append(
                    f"سیگنال نوسانی: {swing['direction']} | "
                    f"{swing['swing_type']} | فاصله: {swing['distance_pct']:.2f}٪"
                )
                if swing["direction"] == "BUY":
                    levels = calculate_targets_and_stop(
                        candles, candles[-1]["close"], "BUY", swing["swing_price"]
                    )
                    if levels:
                        signals.append(f"🛑 حد ضرر: {fmt_price(levels['stop'])}")
                        for index, target in enumerate(levels["targets"], 1):
                            signals.append(
                                f"🎯 TP{index}: {fmt_price(target['price'])} "
                                f"({target['percent']:+.2f}٪ | R/R {target['rr']:.2f})"
                            )

            if is_valid_pressure(pressure):
                score = score_spot_buy(
                    candles, candles_15m, candles_1h, candles_4h, pressure, ratio
                )
                if score["score"] >= MIN_SPOT_BUY_SCORE:
                    signals.append(
                        f"خرید 🟢 | امتیاز خرید اسپات: {score['score']}/100 | "
                        + "، ".join(score["reasons"][:5])
                    )

                pump = detect_pump(candles, ratio, pressure)
                if pump:
                    signals.append(
                        f"⚠️ هشدار احتمالی: پامپ {pump['severity']} | "
                        f"رشد {pump['gain_pct']:.2f}٪"
                    )
                dump = detect_dump(candles, ratio, pressure)
                if dump:
                    signals.append(
                        f"⚠️ هشدار احتمالی: دامپ {dump['severity']} | "
                        f"ریزش {dump['drop_pct']:.2f}٪"
                    )
                pre_pump = detect_pre_pump(candles, pressure, ratio)
                if pre_pump:
                    signals.append(
                        f"⚡ احتمال قبل از پامپ | اطمینان الگوریتمی: {pre_pump['confidence']}٪"
                    )
                pre_dump = detect_pre_dump(candles, pressure, ratio)
                if pre_dump:
                    signals.append(
                        f"⚡ احتمال قبل از دامپ | اطمینان الگوریتمی: {pre_dump['confidence']}٪"
                    )
                suspicious = detect_suspicious_volume(candles, pressure, ratio)
                if suspicious:
                    signals.append(
                        f"📊 حجم مشکوک: {suspicious['level']} | {suspicious['side']}"
                    )

            ichi = detect_ichimoku_touch(candles)
            ichi_message = make_ichimoku_message(market, candles[-1]["close"], ichi) if ichi else None
            if ichi_message:
                signals.append(ichi_message)

            pivot_alerts = get_pivot_proximity_alerts(candles, candles[-1]["close"], ratio)
            if pivot_alerts:
                signals.extend(pivot_alerts)

            relevant_news, news_updates = get_relevant_news(market, news_items, state)
            for key, value in news_updates:
                state[key] = value

            report = make_combined_message(
                market=market,
                candles=candles,
                pressure=pressure,
                ratio=ratio,
                signals=signals,
                ichimoku_info=ichi,
                news_items=relevant_news,
                trend_context=trend_context,
                usd_irt_rate=usd_irt_rate,
            )
            if relevant_news:
                report += "\n\n📰 اخبار مرتبط\n"
                for item in relevant_news:
                    report += f"• {item['title']}\n{item['link']}\n"

            if send_telegram(report):
                sent += 1
            else:
                failed += 1
            scanned += 1
            save_state(state)
            time.sleep(SCAN_DELAY)

        except Exception:
            logging.exception("خطا هنگام اسکن %s", symbol)
            failed += 1
            _PENDING_REPORT_IMAGE = None

    summary = (
        "📋 پایان اسکن نوبیتکس\n"
        f"• بازارهای دریافت‌شده: {len(markets)}\n"
        f"• ارزهای تحلیل‌شده: {scanned}\n"
        f"• گزارش‌های ارسال‌شده: {sent}\n"
        f"• خطاها یا ارسال‌های ناموفق: {failed}"
    )
    summary_ok = send_telegram(summary)
    logging.info(
        "پایان اسکن: scanned=%s sent=%s failed=%s summary_sent=%s",
        scanned, sent, failed, summary_ok
    )
    return sent > 0 and summary_ok


if __name__ == "__main__":
    try:
        success = run_scan()
        if not success:
            raise SystemExit(1)
    except KeyboardInterrupt:
        logging.warning("اسکن توسط کاربر متوقف شد.")
        raise SystemExit(130)
    except Exception:
        logging.exception("خطای پیش‌بینی‌نشده در اجرای اصلی اسکنر")
        raise SystemExit(1)

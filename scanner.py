import os
import html
import time
import json
import logging
import requests
import math
import statistics
import re
import hashlib
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta

# ==========================================
# تنظیمات
# ==========================================

NOBITEX = "https://apiv2.nobitex.ir"
TELEGRAM_API = "https://api.telegram.org/bot"

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = "state.json"
POSITIONS_FILE = "positions.json"  # موقعیت‌های واقعی را کاربر با قیمت ورود واقعی ثبت می‌کند

WATCHLIST = (
    "X", "XPL", "NOT", "DEXE", "BTC",
    "DOGS", "ENA", "AIA", "BROCCOLI", "BLUR"
)
TOP_MARKETS = 30
MAX_SPREAD_PCT = float(os.getenv("MAX_SPREAD_PCT", "1.0"))
CANDLE_COUNT = 310
SCAN_DELAY = 1.2

SWING_LEFT = 5
SWING_RIGHT = 5
SWING_LOOKBACK = 80
SWING_MIN_DISTANCE_PCT = 0.5

PIVOT_LOOKBACK = 60
PIVOT_LEFT = 5
PIVOT_RIGHT = 5
LEVEL_MERGE_PERCENT = 0.15
PIVOT_ALERT_DISTANCE_PCT = 0.3  # هشدار وقتی قیمت حداکثر ۰.۳٪ با سطح فاصله دارد
PIVOT_ALERT_GAP = 1800  # فاصله حداقل بین هشدارهای تکراری هر سمت (ثانیه)

MIN_TARGET_DISTANCE_PERCENT = 0.6
MIN_STOP_DISTANCE_PERCENT = 0.5
MIN_REWARD_RISK = 1.5
# حداقل نمونه برای نمایش فشار؛ ۲۰ معامله همچنان فقط نمونه کوتاه‌مدت است.
MIN_VALID_TRADES = 30
# برای سیگنال‌های جهت‌دار، نمونه کوچک‌تر از ۳۰ معامله کافی نیست.
MIN_SIGNAL_TRADES = 30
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
        logging.warning("خطای ارتباط با رابط برنامه‌نویسی: %s", e)
        return None


def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("اطلاعات اتصال تلگرام تنظیم نشده است.")
        return False

    url = TELEGRAM_API + BOT_TOKEN + "/sendMessage"

    try:
        r = session.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=20
        )

        r.raise_for_status()
        res = r.json()

        if not res.get("ok"):
            logging.error("خطای تلگرام: %s", res)
            return False

        return True

    except Exception as e:
        logging.error("خطا در ارسال پیام تلگرام: %s", e)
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
        line = f"🎯 هدف {index}: {fmt_price(target_price)} ({abs(target_percent):.2f}{'-' if target_percent < 0 else '+' if target_percent > 0 else ''}٪)"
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
    # اخبار کلان بازار؛ ممکن است بعضی فیدها موقتاً در دسترس نباشند.
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
]
GLOBAL_MARKET_TERMS = (
    "federal reserve", "fed ", "interest rate", "rate cut", "rate hike",
    "inflation", "cpi", "pce", "jobs report", "treasury", "sec ",
    "spot etf", "bitcoin etf", "tariff", "sanction", "geopolitical",
    "war ", "oil price", "dollar index", "liquidity", "central bank"
)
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
            params={"client": "gtx", "sl": "auto", "tl": "fa", "dt": "t", "q": value[:4000]},
            timeout=12,
        )
        response.raise_for_status()
        payload = response.json()
        translated = "".join(part[0] for part in payload[0] if part and part[0])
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
                    elif key in ("title", "description", "summary", "pubdate", "published", "content:encoded"):
                        fields[key] = child.text or ""

                title = _clean_news_text(fields.get("title", ""))
                summary = _clean_news_text(
                    fields.get("description") or fields.get("summary") or
                    fields.get("content:encoded") or ""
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
                    # تاریخ نامعتبر را وارد خبرهای تازه نمی‌کنیم.
                    continue

                if published < cutoff or published > now + timedelta(hours=1):
                    continue

                fingerprint = hashlib.sha256(
                    (link or title).encode("utf-8")
                ).hexdigest()[:16]
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)

                # Relevance matching uses the original English text; Telegram shows Persian only.
                title_fa = translate_news_to_persian(title)
                summary_fa = translate_news_to_persian(summary) if summary else ""
                items.append({
                    "title": title_fa[:220] if title_fa else "ترجمه عنوان خبر موقتاً در دسترس نیست",
                    "summary": summary_fa[:NEWS_SUMMARY_MAX_CHARS],
                    "link": link,
                    "published": published.isoformat(),
                    "id": fingerprint,
                    "search_text": (title + " " + summary).lower(),
                    "is_global": any(term in (title + " " + summary).lower() for term in GLOBAL_MARKET_TERMS),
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
    # Ticker-only matching is limited to symbols with at least 3 characters.
    ticker_pattern = (
        re.compile(r"(?<![A-Z0-9])" + re.escape(symbol) + r"(?![A-Z0-9])", re.I)
        if len(symbol) >= 3 else None
    )

    result = []
    state_updates = []
    for item in news_items:
        haystack = item["search_text"]
        # خبرهای کلان عمومی فقط برای BTC/ETH نمایش داده می‌شوند؛
        # برای استیبل‌کوین‌ها و آلت‌کوین‌های نامرتبط به‌عنوان خبر اختصاصی تکرار نمی‌شوند.
        matched = bool(
            (item.get("is_global") and symbol in ("BTC", "ETH"))
            or (ticker_pattern and ticker_pattern.search(haystack))
        )
        if not matched:
            for coin_name in names:
                if re.search(r"(?<![a-z0-9])" + re.escape(coin_name.lower()) + r"(?![a-z0-9])", haystack):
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
    """انتخاب حداکثر ۳۰ بازار تتری با بیشترین گردش ۲۴ساعته و اسپرد قابل‌قبول.

    ده نماد اصلی در اولویت می‌مانند؛ بقیه ظرفیت با بازارهای پرگردش پر می‌شود.
    volumeDst ارزش معاملات ۲۴ساعته برحسب USDT است، نه تعداد دقیق معاملات.
    """
    data = api_get(
        NOBITEX + "/market/stats",
        params={"dstCurrency": "usdt"}
    )

    if not data or data.get("status") != "ok":
        return []

    stats = data.get("stats", {})
    markets_by_name = {}

    for symbol, info in stats.items():
        if not symbol.endswith("-usdt") or not isinstance(info, dict):
            continue

        try:
            price = float(info.get("latest", 0))
            volume = float(info.get("volumeDst", 0))
            change = float(info.get("dayChange", 0))
            best_buy = float(info.get("bestBuy", 0))
            best_sell = float(info.get("bestSell", 0))
            if not all(math.isfinite(x) for x in (price, volume, change, best_buy, best_sell)):
                continue
            if price <= 0 or volume <= 0 or best_buy <= 0 or best_sell < best_buy:
                continue
            if info.get("isClosed") is True:
                continue

            mid = (best_buy + best_sell) / 2
            spread_pct = ((best_sell - best_buy) / mid) * 100
            if spread_pct > MAX_SPREAD_PCT:
                continue

            name = symbol[:-5].upper()
            markets_by_name[name] = {
                "symbol": symbol,
                "name": name,
                "price": price,
                "volume": volume,
                "day_change": change,
                "spread_pct": spread_pct,
            }
        except (ValueError, TypeError, OverflowError):
            continue

    # حفظ نمادهای اصلیِ واجد شرایط، سپس تکمیل فهرست با بیشترین گردش ۲۴ساعته.
    selected = []
    selected_names = set()
    for name in WATCHLIST:
        market = markets_by_name.get(name)
        if market:
            selected.append(market)
            selected_names.add(name)

    ranked = sorted(
        (m for n, m in markets_by_name.items() if n not in selected_names),
        key=lambda m: m["volume"],
        reverse=True
    )
    selected.extend(ranked[:max(0, TOP_MARKETS - len(selected))])

    logging.info(
        "بازارهای واجد شرایط: %s؛ انتخاب‌شده: %s از %s (رتبه‌بندی بر اساس ارزش معاملات ۲۴ساعته)",
        len(markets_by_name), len(selected), TOP_MARKETS
    )
    return selected[:TOP_MARKETS]


def get_candles(symbol, resolution="5", count=None):
    """دریافت کندل بسته‌شده در تایم‌فریم درخواستی از UDF نوبیتکس."""
    resolution_seconds = {"5": 300, "60": 3600, "240": 14400, "D": 86400}
    if str(resolution) not in resolution_seconds:
        return []
    if count is None:
        count = {"5": CANDLE_COUNT, "60": 120, "240": 90, "D": 120}[str(resolution)]
    now = int(time.time())
    start = now - (int(count) * resolution_seconds[str(resolution)])
    udf = symbol.replace("-", "").upper()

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
        keys = ("t", "o", "h", "l", "c", "v")
        if any(not isinstance(data.get(key), list) for key in keys):
            return []
        lengths = {len(data[key]) for key in keys}
        if len(lengths) != 1 or not lengths or next(iter(lengths)) < 2:
            return []

        candles = []
        previous_time = -1
        for i in range(len(data["t"])):
            candle = {
                "time": int(data["t"][i]),
                "open": float(data["o"][i]),
                "high": float(data["h"][i]),
                "low": float(data["l"][i]),
                "close": float(data["c"][i]),
                "volume": float(data["v"][i])
            }
            values = [candle[k] for k in ("open", "high", "low", "close", "volume")]
            if not all(math.isfinite(x) for x in values):
                return []
            if (candle["time"] <= previous_time or min(values[:4]) <= 0
                    or candle["volume"] < 0
                    or candle["high"] < max(candle["open"], candle["close"], candle["low"])
                    or candle["low"] > min(candle["open"], candle["close"], candle["high"])):
                return []
            previous_time = candle["time"]
            candles.append(candle)

        # حذف کندل در حال تشکیل؛ فقط کندل‌های بسته‌شده تحلیل می‌شوند.
        candles = candles[:-1]
        return candles if len(candles) >= 27 else []

    except (KeyError, ValueError, TypeError, IndexError):
        return []


def trade_pressure(symbol):
    """محاسبه فشار از معاملات برگشتی API؛ این داده لزوماً کل بازار نیست."""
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

    if not isinstance(trades, list):
        return None

    buy_val = sell_val = 0.0
    valid_count = 0
    for trade in trades:
        try:
            price = float(trade.get("price", 0))
            volume = float(trade.get("volume", 0))
            side = str(trade.get("type", trade.get("side", ""))).lower()
            if not math.isfinite(price) or not math.isfinite(volume) or price <= 0 or volume <= 0:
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
        "buy": buy_val, "sell": sell_val, "total": total,
        "net": buy_val - sell_val,
        "buy_pressure": buy_val / total * 100,
        "sell_pressure": sell_val / total * 100,
        "trade_count": valid_count,
        # سطح اطمینان فقط کیفیت همین نمونه را توصیف می‌کند، نه کل بازار.
        "sample_confidence": (
            "low" if valid_count < 30 else
            "medium" if valid_count < 100 else "high"
        ),
        "one_sided_sample": min(buy_val / total, sell_val / total) * 100 <= 2.5,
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

    # نمونه‌های کمتر از ۳۰ معامله یا با برچسب اطمینان پایین
    # فقط داده خام هستند و نباید در تأیید جهت یا نمودار غالب استفاده شوند.
    if p.get("sample_confidence") == "low":
        return False

    if abs(vals["buy_pressure"] + vals["sell_pressure"] - 100) > 0.1:
        return False

    # نمونه‌های یک‌طرفه (مثلاً ۲۰ خرید و صفر فروش) نماینده جریان بازار نیستند؛
    # اجازه ندارند به‌تنهایی تأیید جهت یا ماشه سیگنال باشند.
    one_sided = bool(p.get("one_sided_sample", False))
    if one_sided:
        return False
    smaller_side_pct = min(vals["buy_pressure"], vals["sell_pressure"])
    if smaller_side_pct <= 2.5:
        return False

    return True


def volume_analysis(candles):
    """نسبت حجم آخرین کندل به خط مبنای مقاوم؛ با کف تطبیقی برای جلوگیری از نسبت غیرواقعی."""
    if len(candles) < 16:
        return 0.0

    recent = float(candles[-1]["volume"])
    previous = [float(c["volume"]) for c in candles[-16:-1]]
    reference_history = candles[:-16] or candles[:-1]
    positive_history = [
        float(c["volume"]) for c in reference_history
        if math.isfinite(float(c["volume"])) and float(c["volume"]) > 0
    ]

    if not math.isfinite(recent) or recent < 0 or not positive_history:
        return 0.0

    local_median = statistics.median(previous)
    history_median = statistics.median(positive_history)
    # کف تطبیقی: ۱۰٪ میانه حجم تاریخی؛ مانع کوچک‌شدن افراطی مخرج می‌شود
    # و برخلاف یک عدد ثابت، با مقیاس حجم هر بازار سازگار می‌ماند.
    baseline_floor = history_median * 0.10
    baseline = max(local_median, baseline_floor)

    if not math.isfinite(baseline) or baseline <= 0:
        return 0.0

    return max(0.0, recent / baseline)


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
        info.get("event"), "وضعیت ایچیموکو تغییر کرده است."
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

    # نمودار یکپارچه با مجموع ۲۰ خانه
    buy_blocks = max(0, min(20, round(buy_p / 5)))
    sell_blocks = 20 - buy_blocks

    # برای نمایش نمودار در تلگرام، نوار فروشنده قبل از خریدار قرار می‌گیرد.
    chart = "\u202a" + "🟥" * sell_blocks + "🟩" * buy_blocks + "\u202c"

    if buy_p >= 70:
        status = "🟢 فشار خرید قوی"
    elif sell_p >= 70:
        status = "🔴 فشار فروش قوی"
    elif math.isclose(buy_p, sell_p, rel_tol=0.0, abs_tol=0.05):
        status = "⚖️ فشار خرید و فروش متعادل"
    elif buy_p > sell_p:
        status = "🟢 خریداران غالب"
    else:
        status = "🔴 فروشندگان غالب"

    return (
        "\u202a"
        f"خریدار {buy_p:.1f}%"
        f"                              فروشنده {sell_p:.1f}%"
        "\u202c\n"
        f"{chart}\n"
        "\u202a"
        f"🟢 خرید تهاجمیِ نمونه {buy_val:,.0f}"
        f"                 🔴 فروش تهاجمیِ نمونه {sell_val:,.0f}"
        "\u202c\n"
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
    """فقط برگشت از سقف/کف تأییدشده با کندل بسته‌شده را گزارش می‌کند."""
    if len(candles) < max(SWING_LEFT + SWING_RIGHT + 2, 30):
        return None
    swings = detect_swing_points(candles)
    confirmed = [
        point for point in swings
        if len(candles) - 1 - point["index"] >= SWING_RIGHT
    ]
    if not confirmed:
        return None

    current, previous = candles[-1], candles[-2]
    price = current["close"]
    last_high = next((x for x in reversed(confirmed) if x["type"] == "HIGH"), None)
    last_low = next((x for x in reversed(confirmed) if x["type"] == "LOW"), None)

    if last_high and last_high["price"] > 0:
        distance = percent_change(last_high["price"], price)
        candle_move = percent_change(current["open"], current["close"])
        if (distance <= -SWING_MIN_DISTANCE_PCT
                and current["close"] < current["open"]
                and current["close"] < previous["close"]
                and candle_move <= -MIN_CANDLE_CHANGE):
            return {"direction": "SELL", "swing_price": last_high["price"],
                    "swing_type": "سقف محلی", "distance_pct": abs(distance)}

    if last_low and last_low["price"] > 0:
        distance = percent_change(last_low["price"], price)
        candle_move = percent_change(current["open"], current["close"])
        if (distance >= SWING_MIN_DISTANCE_PCT
                and current["close"] > current["open"]
                and current["close"] > previous["close"]
                and candle_move >= MIN_CANDLE_CHANGE):
            return {"direction": "BUY", "swing_price": last_low["price"],
                    "swing_type": "کف محلی", "distance_pct": distance}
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
        and ratio >= DUMP_MIN_VOLUME_RATIO
        and current["close"] < current["open"]
        and pressure["sell_pressure"] >= 60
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
    """تشخیص جهش حجم؛ از نسبت حجم به‌تنهایی دستکاری یا سطح بحرانی نتیجه نمی‌گیرد."""
    if not is_valid_pressure(pressure) or not math.isfinite(float(ratio)) or ratio < SUSPICIOUS_VOL_RATIO:
        return None

    current = candles[-1]
    bp = pressure["buy_pressure"]
    sp = pressure["sell_pressure"]
    net = pressure["net"]
    count = int(pressure.get("trade_count", 0))
    imbalance = abs(bp - sp)
    bullish_candle = current["close"] > current["open"]
    bearish_candle = current["close"] < current["open"]

    # جهت فشار فقط وقتی گزارش می‌شود که عدم‌تعادل و جهت کندل هم‌سو باشند.
    if net > 0 and bp >= 60 and bullish_candle:
        side = "🟢 جهش حجم همراه با فشار خرید در نمونه معاملات"
    elif net < 0 and sp >= 60 and bearish_candle:
        side = "🔴 جهش حجم همراه با فشار فروش در نمونه معاملات"
    else:
        side = "🟡 جهش حجم؛ جهت بازار تأیید نشده"

    # بحرانی فقط با نمونه بزرگ‌تر و عدم‌تعادل قوی؛ ۲۰ معامله برای آن کافی نیست.
    if ratio >= CRITICAL_VOL_RATIO and count >= 50 and imbalance >= 40:
        level = "بسیار بالا"
    elif ratio >= CRITICAL_VOL_RATIO:
        level = "بالا؛ نیازمند تأیید نمونه بیشتر"
    else:
        level = "افزایش‌یافته"

    return {
        "level": level,
        "side": side,
        "net_flow": net,
        "trade_count": count,
        "sample_confidence": pressure.get("sample_confidence", "low"),
    }


# ==========================================
# حمایت/مقاومت و اهداف
# ==========================================

def find_pivot_levels(candles):
    """Find structurally meaningful swing highs/lows in closed spot candles."""
    supports = []
    resistances = []

    if len(candles) < PIVOT_LEFT + PIVOT_RIGHT + 10:
        return supports, resistances

    start = max(PIVOT_LEFT, len(candles) - PIVOT_LOOKBACK)
    end = len(candles) - PIVOT_RIGHT
    ranges = [max(0.0, c["high"] - c["low"]) for c in candles[max(0, start-20):end]]
    typical_range = sorted(ranges)[len(ranges)//2] if ranges else 0.0
    if typical_range <= 0:
        return supports, resistances

    for i in range(start, end):
        c = candles[i]
        left = candles[i - PIVOT_LEFT:i]
        right = candles[i + 1:i + PIVOT_RIGHT + 1]
        neighbours = left + right

        # Ignore tiny local wiggles: the pivot must produce a material reversal
        # relative to the typical range of the same candle series.
        if (all(c["low"] <= x["low"] for x in neighbours)
                and min(max(x["high"] for x in left), max(x["high"] for x in right)) - c["low"] >= typical_range * 1.5):
            supports.append(c["low"])

        if (all(c["high"] >= x["high"] for x in neighbours)
                and c["high"] - max(min(x["low"] for x in left), min(x["low"] for x in right)) >= typical_range * 1.5):
            resistances.append(c["high"])

    return supports, resistances


def merge_nearby_levels(levels, tolerance):
    if not levels:
        return []

    levels = sorted(levels)
    clusters = []
    for value in levels:
        if not clusters or abs(value - clusters[-1]["price"]) > tolerance:
            clusters.append({"price": value, "count": 1})
            continue
        cluster = clusters[-1]
        cluster["price"] = (cluster["price"] * cluster["count"] + value) / (cluster["count"] + 1)
        cluster["count"] += 1

    # A level is important only after repeated independent swing confirmations.
    return [cluster for cluster in clusters if cluster["count"] >= 2]


def get_levels(candles, price):
    supports, resistances = find_pivot_levels(candles)
    recent = candles[-min(len(candles), PIVOT_LOOKBACK):]
    ranges = sorted(max(0.0, c["high"] - c["low"]) for c in recent)
    typical_range = ranges[len(ranges)//2] if ranges else 0.0
    merge_tolerance = typical_range * 0.75

    supports = merge_nearby_levels(supports, merge_tolerance)
    resistances = merge_nearby_levels(resistances, merge_tolerance)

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


def get_pivot_proximity_alerts(candles, price, ratio=None):
    """Return alerts for the nearest confirmed support/resistance near price."""
    if not isinstance(price, (int, float)) or not math.isfinite(float(price)) or price <= 0:
        return []
    if ratio is None or ratio < 0.3:
        return []

    levels = get_levels(candles, price)
    alerts = []

    if levels["supports"]:
        support = levels["supports"][0]
        distance = abs(percent_change(support, price))
        if 0 <= distance <= PIVOT_ALERT_DISTANCE_PCT:
            alerts.append({
                "side": "SUPPORT",
                "key_suffix": "_PIVOT_SUPPORT",
                "message": (
                    f"📍 هشدار نزدیک‌شدن به حمایت مهم "
                    f"| حمایت: {fmt_price(support)} "
                    f"| فاصله: {distance:.2f}٪"
                )
            })

    if levels["resistances"]:
        resistance = levels["resistances"][0]
        distance = abs(percent_change(price, resistance))
        if 0 <= distance <= PIVOT_ALERT_DISTANCE_PCT:
            alerts.append({
                "side": "RESISTANCE",
                "key_suffix": "_PIVOT_RESISTANCE",
                "message": (
                    f"📍 هشدار نزدیک‌شدن به مقاومت مهم "
                    f"| مقاومت: {fmt_price(resistance)} "
                    f"| فاصله: {distance:.2f}٪"
                )
            })

    return alerts


def calculate_targets_and_stop(candles, price, direction, swing_price):
    """حدضرر فقط از پیوت ساختاری معتبر؛ هدف باید RR حداقل ۱.۵ داشته باشد."""
    levels = get_levels(candles, price)
    supports, resistances = levels["supports"], levels["resistances"]
    try:
        price = float(price)
        swing_price = float(swing_price)
    except (TypeError, ValueError):
        return None
    if price <= 0 or swing_price <= 0 or direction not in ("BUY", "SELL"):
        return None

    if direction == "BUY":
        if swing_price >= price:
            return None
        stop = swing_price * 0.998
        if stop <= 0 or stop >= price:
            return None
        candidates = [x for x in resistances if x > price]
    else:
        if swing_price <= price:
            return None
        stop = swing_price * 1.002
        if stop <= price:
            return None
        candidates = [x for x in supports if x < price]

    risk = abs(price - stop)
    if risk <= 0 or (risk / price * 100) < MIN_STOP_DISTANCE_PERCENT:
        return None
    valid_targets = []
    for target_price in candidates:
        reward = abs(target_price - price)
        rr = reward / risk
        pct = percent_change(price, target_price)
        if reward > 0 and rr >= MIN_REWARD_RISK and abs(pct) >= MIN_TARGET_DISTANCE_PERCENT:
            valid_targets.append({"price": target_price, "percent": pct, "rr": rr})
    if not valid_targets:
        return None

    valid_targets.sort(key=lambda x: x["price"], reverse=(direction == "SELL"))
    valid_targets = valid_targets[:3]
    for i, target in enumerate(valid_targets):
        target["position_pct"] = [50, 30, 20][i]
    return {"targets": valid_targets, "stop": stop,
            "supports": supports, "resistances": resistances}


# ==========================================
# ساخت پیام یکپارچه برای هر ارز
# ==========================================

def make_combined_message(
    market,
    candles,
    pressure,
    ratio,
    signals,
    ichimoku_info=None,
    news_items=None,
    market_context=None
):
    price = candles[-1]["close"]
    tehran_tz = timezone(timedelta(hours=3, minutes=30))
    report_time = datetime.now(tehran_tz)
    lines = [
        f"📅 {report_time.strftime('%Y-%m-%d')}  |  🕒 {report_time.strftime('%H:%M:%S')}",
        "",
        f"🪙 {market['name']}/USDT",
        f"💰 قیمت: {fmt_price(price)}",
        f"📊 تغییر روزانه: {abs(market['day_change']):.2f}{'-' if market['day_change'] < 0 else '+' if market['day_change'] > 0 else ''}٪",
        f"📈 نسبت حجم معاملات: {ratio:.2f} برابر" if ratio >= 0.01 else "📈 نسبت حجم معاملات: —"
    ]

    # خلاصه روند چندتایم‌فریمی و الگوی نزدیک مقاومت
    if market_context:
        lines.extend(["", "🧭 روند و موقعیت قیمت"])
        lines.append(f"• جمع‌بندی تایم‌فریم‌های بالاتر: {market_context.get('overall', 'نامشخص')}")
        for frame, item in market_context.get("frames", {}).items():
            lines.append(f"• روند {frame}: {item.get('trend', 'نامشخص')} ({item.get('strength', '—')})")
        triangle = market_context.get("triangle")
        if triangle:
            lines.append(f"• الگو: مثلث صعودی احتمالی | مقاومت: {fmt_price(triangle['resistance'])} | فاصله: {triangle['near_pct']:.2f}٪")
            lines.append(f"• افت حجم: {'بله' if triangle['vol_fading'] else 'خیر'} | افت قدرت بدنه کندل: {'بله' if triangle['body_fading'] else 'خیر'}")

    # سطوح حمایت و مقاومت فقط از پیوت‌های واقعی محاسبه می‌شوند.
    levels = get_levels(candles, price)
    if levels["supports"]:
        lines.extend(["", "🟢 SUPPORT | حمایت"])
        for i, value in enumerate(levels["supports"], 1):
            distance_pct = percent_change(price, value)
            signed_pct = f"{abs(distance_pct):.2f}{'-' if distance_pct < 0 else '+' if distance_pct > 0 else ''}٪"
            lines.append(f"S{i} ━ {fmt_price(value)} USDT  ({signed_pct})")

    if levels["resistances"]:
        lines.extend(["", "🔴 RESISTANCE | مقاومت"])
        for i, value in enumerate(levels["resistances"], 1):
            distance_pct = percent_change(price, value)
            signed_pct = f"{abs(distance_pct):.2f}{'-' if distance_pct < 0 else '+' if distance_pct > 0 else ''}٪"
            lines.append(f"R{i} ━ {fmt_price(value)} USDT  ({signed_pct})")

    signals = signals or []
    pivot_msgs = [x for x in signals if x.startswith("📍 هشدار نزدیک‌شدن")]
    pre_msgs = [x for x in signals if x.startswith("⚡ احتمال قبل از")]
    trade_msgs = [
        x for x in signals
        if x not in pivot_msgs and x not in pre_msgs
        and not x.startswith(("⚠️ هشدار احتمالی:", "📊 حجم مشکوک", "⚠️ جهش حجم معاملات:"))
        and not x.startswith(("🛑 حد ضرر", "🎯 TP", "📊 سود/ریسک"))
    ]
    level_msgs = [x for x in signals if x.startswith(("🛑 حد ضرر", "🎯 TP", "📊 سود/ریسک"))]
    suspicious_msgs = [x for x in signals if x.startswith(("⚠️ هشدار احتمالی:", "📊 حجم مشکوک", "⚠️ جهش حجم معاملات:"))]

    if pivot_msgs:
        lines.extend(["", "📌 هشدار حمایت/مقاومت"])
        lines.extend("• " + x.replace("📍 ", "") for x in pivot_msgs)

    if pre_msgs:
        lines.extend(["", "🚀 پیش‌هشدارها"])
        for item in pre_msgs:
            label = "پیش‌هشدار پامپ" if "پامپ" in item else "پیش‌هشدار دامپ"
            details = item.replace("⚡ احتمال قبل از پامپ", "").replace("⚡ احتمال قبل از دامپ", "").strip(" |")
            lines.append(f"• {label}" + (f" | {details}" if details else ""))

    if trade_msgs:
        lines.extend(["", "🔔 سیگنال‌های معاملاتی"])
        for item in trade_msgs:
            if item.startswith("سقف/کف:"):
                direction_label = "خرید 🟢" if "خرید 🟢" in item else "فروش 🔴"
                lines.append(f"• سیگنال نوسانی {direction_label}")
                lines.append("  " + item)
            else:
                lines.append("• " + item)

    if level_msgs:
        lines.extend(["", "🎯 حد ضرر و اهداف"])
        lines.extend(level_msgs)

    if is_valid_pressure(pressure):
        # اعداد جریان و خالص از همان مقادیر گرد‌شده ساخته می‌شوند تا
        # جمع/تفریق ارقام قابل‌مشاهده با خالص نمایش‌داده‌شده یکسان باشد.
        buy_display = round(pressure["buy"])
        sell_display = round(pressure["sell"])
        net_display = buy_display - sell_display
        lines.extend([
            "", "⚖️ قدرت خرید و فروش",
            f"• خرید: {pressure['buy_pressure']:.1f}٪ 🟢",
            f"• فروش: {pressure['sell_pressure']:.1f}٪ 🔴",
            "", "📊 نمودار فشار خرید و فروش",
            pressure_left_right_chart(pressure),
            "", "💸 جریان معاملات دریافتی از API",
            f"• ارزش خرید: {buy_display:,.0f} تتر",
            f"• ارزش فروش: {sell_display:,.0f} تتر",
            f"• خالص خرید/فروش: {abs(net_display):,.0f}{'-' if net_display < 0 else '+' if net_display > 0 else ''} تتر",
            f"• تعداد معاملات معتبر بررسی‌شده: {pressure['trade_count']}",
            "(نمونه معاملات برگشتی API؛ لزوماً نماینده کل بازار نیست.)",
            (
                "• اطمینان نمونه: پایین؛ فقط هشدار تحلیلی، نه مبنای سیگنال جهت‌دار"
                if pressure.get("sample_confidence") == "low" else
                "• اطمینان نمونه: متوسط؛ نیازمند تأیید روند و کندل"
                if pressure.get("sample_confidence") == "medium" else
                "• اطمینان نمونه: بالاتر؛ همچنان محدود به داده همین API"
            ),
            (
                "• هشدار کیفیت داده: در نمونه دریافت‌شده فقط یک سمت معامله ثبت شده است؛ صحت طبقه‌بندی سمت معاملات بررسی شود."
                if pressure.get("one_sided_sample") else None
            )
        ])
    else:
        lines.extend(["", f"⚖️ قدرت خرید و فروش: داده ناکافی (کمتر از {MIN_VALID_TRADES} معامله معتبر یا پاسخ نامعتبر API)"])

    # فشار نمونه نزدیک سطح مقابل، شکست/برگشت را تأیید نمی‌کند.
    # این پیام فقط زمینه را روشن می‌کند و هرگز سیگنال ورود نیست.
    if is_valid_pressure(pressure):
        buy_pressure = float(pressure["buy_pressure"])
        sell_pressure = float(pressure["sell_pressure"])
        resistance = levels["resistances"][0] if levels["resistances"] else None
        support = levels["supports"][0] if levels["supports"] else None
        context_messages = []
        if resistance is not None and buy_pressure >= 60:
            distance = abs(percent_change(price, resistance))
            if distance <= PIVOT_ALERT_DISTANCE_PCT:
                context_messages.append(
                    f"فشار خرید در نمونه بالاست، اما قیمت هنوز نزدیک مقاومت {fmt_price(resistance)} است؛ شکست با کلوز بالای سطح تأیید نشده است."
                )
        if support is not None and sell_pressure >= 60:
            distance = abs(percent_change(support, price))
            if distance <= PIVOT_ALERT_DISTANCE_PCT:
                context_messages.append(
                    f"فشار فروش در نمونه بالاست، اما قیمت هنوز نزدیک حمایت {fmt_price(support)} است؛ شکست با کلوز زیر سطح تأیید نشده است."
                )
        if context_messages:
            lines.extend(["", "🧭 تفسیر فشار در مجاورت سطح"])
            lines.extend("• " + message + " | فقط تحلیل — ورود نیست" for message in context_messages)

    if suspicious_msgs:
        lines.extend(["", "⚠️ جهش حجم معاملات"])
        for item in suspicious_msgs:
            item = item.replace("⚠️ هشدار احتمالی: ", "").replace("⚠️ جهش حجم معاملات: ", "")
            if "فقط تحلیل" not in item:
                item += " | فقط تحلیل — ورود نیست"
            lines.append("• " + item)

    if ichimoku_info:
        event = ichimoku_info.get("event")
        ichimoku_labels = {
            "touch": "تنکان و کیجون مماس شده‌اند.",
            "overlap": "تنکان و کیجون روی هم افتاده‌اند.",
            "cross_up": "تقاطع رو به بالا 🟢",
            "cross_down": "تقاطع رو به پایین 🔴",
        }
        lines.extend(["", "☁️ ایچیموکو", ichimoku_labels.get(event, "وضعیت ایچیموکو تغییر کرده است.")])

    if news_items:
        lines.extend(["", "📰 اخبار فارسی"])
        for item in news_items:
            lines.append("• " + item["title"])
            if item.get("summary"):
                lines.append("  " + item["summary"])

    return "\n".join(line for line in lines if line is not None)


# ==========================================
# موتور آزمایشی تحلیل نموداری و یادگیری (فقط گزارش؛ بدون دخالت در سیگنال‌ها)
# ==========================================

LEARNING_HORIZONS = (900, 3600, 14400, 86400)  # 15m, 1h, 4h, 24h
LEARNING_MAX_RECORDS = 3000
LEARNING_MIN_PATTERN_SAMPLES = 20


def detect_candlestick_patterns(candles):
    """تشخیص الگوهای کندلی فقط از کندل‌های بسته‌شده؛ خروجی آزمایشی است."""
    found = []
    if len(candles) < 3:
        return found

    previous, current = candles[-2], candles[-1]
    candle_range = max(current["high"] - current["low"], 1e-12)
    body = abs(current["close"] - current["open"])
    upper_wick = current["high"] - max(current["open"], current["close"])
    lower_wick = min(current["open"], current["close"]) - current["low"]
    body_ratio = body / candle_range

    if body_ratio <= 0.10:
        found.append({"name": "دوجی", "direction": "NEUTRAL"})
    if (lower_wick >= max(body * 2.0, candle_range * 0.45)
            and upper_wick <= candle_range * 0.20
            and current["close"] >= current["low"] + candle_range * 0.60):
        found.append({"name": "چکش", "direction": "BUY"})
    if (upper_wick >= max(body * 2.0, candle_range * 0.45)
            and lower_wick <= candle_range * 0.20
            and current["close"] <= current["low"] + candle_range * 0.40):
        found.append({"name": "ستاره ثاقب", "direction": "SELL"})

    prev_bull = previous["close"] > previous["open"]
    curr_bull = current["close"] > current["open"]
    if (not prev_bull and curr_bull
            and current["open"] <= previous["close"]
            and current["close"] >= previous["open"]):
        found.append({"name": "پوشای صعودی", "direction": "BUY"})
    elif (prev_bull and not curr_bull
            and current["open"] >= previous["close"]
            and current["close"] <= previous["open"]):
        found.append({"name": "پوشای نزولی", "direction": "SELL"})

    first, middle, last = candles[-3], candles[-2], candles[-1]
    first_body = abs(first["close"] - first["open"])
    middle_body = abs(middle["close"] - middle["open"])
    midpoint = (first["open"] + first["close"]) / 2
    if (first["close"] < first["open"]
            and middle_body <= max(first_body * 0.50, 1e-12)
            and last["close"] > last["open"]
            and last["close"] >= midpoint):
        found.append({"name": "ستاره صبحگاهی", "direction": "BUY"})
    elif (first["close"] > first["open"]
            and middle_body <= max(first_body * 0.50, 1e-12)
            and last["close"] < last["open"]
            and last["close"] <= midpoint):
        found.append({"name": "ستاره شامگاهی", "direction": "SELL"})

    return found


def detect_chart_patterns(candles):
    """تشخیص هندسی اولیه روی کندل‌های بسته‌شده؛ نتایج صرفاً مشاهده‌ای هستند."""
    found = []
    if len(candles) < 35:
        return found

    recent = candles[-80:]
    highs, lows = [], []
    for i in range(2, len(recent) - 2):
        c = recent[i]
        if all(c['high'] >= x['high'] for x in recent[i-2:i] + recent[i+1:i+3]):
            highs.append((i, c['high']))
        if all(c['low'] <= x['low'] for x in recent[i-2:i] + recent[i+1:i+3]):
            lows.append((i, c['low']))

    def near(a, b, tolerance=0.025):
        return min(a, b) > 0 and abs(a-b) / ((a+b)/2) <= tolerance

    # سقف/کف دوقلو و سه‌قلو
    for points, is_top in ((highs, True), (lows, False)):
        tail = points[-3:]
        if len(tail) >= 2 and near(tail[-1][1], tail[-2][1], 0.018):
            if len(tail) >= 3 and near(tail[-1][1], tail[-2][1], 0.018) and near(tail[-2][1], tail[-3][1], 0.018):
                found.append(('سقف سه‌قلو' if is_top else 'کف سه‌قلو', 'SELL' if is_top else 'BUY'))
            else:
                found.append(('سقف دوقلو' if is_top else 'کف دوقلو', 'SELL' if is_top else 'BUY'))

    # سر و شانه / معکوس: سه پیوت متوالی با سر برجسته‌تر
    if len(highs) >= 3:
        a,b,c = highs[-3:]
        if a[0] < b[0] < c[0] and b[1] > max(a[1], c[1])*1.025 and near(a[1], c[1], 0.04):
            found.append(('سر و شانه', 'SELL'))
    if len(lows) >= 3:
        a,b,c = lows[-3:]
        if a[0] < b[0] < c[0] and b[1] < min(a[1], c[1])*0.975 and near(a[1], c[1], 0.04):
            found.append(('سر و شانه معکوس', 'BUY'))

    # خطوط روند روی پیوت‌ها و فشردگی دامنه
    if len(highs) >= 2 and len(lows) >= 2:
        h1,h2 = highs[-2:]
        l1,l2 = lows[-2:]
        if h2[0] > h1[0] and l2[0] > l1[0]:
            dh = (h2[1]-h1[1])/max(h1[1], 1e-12)
            dl = (l2[1]-l1[1])/max(l1[1], 1e-12)
            # Wedges are checked before triangles; converging lines must not be
            # swallowed by the broader symmetric-triangle condition.
            if dh > 0.008 and dl > dh + 0.008:
                found.append(('کنج صعودی', 'SELL'))
            elif dl < -0.008 and dh < dl - 0.008:
                found.append(('کنج نزولی', 'BUY'))
            elif dh < -0.008 and dl > 0.008:
                found.append(('مثلث متقارن', 'NEUTRAL'))
            elif abs(dh) <= 0.012 and dl > 0.012:
                found.append(('مثلث صعودی', 'BUY'))
            elif dh < -0.012 and abs(dl) <= 0.012:
                found.append(('مثلث نزولی', 'SELL'))
            elif dh > 0.012 and dl > 0.012 and abs(dh-dl) < 0.025:
                found.append(('کانال صعودی', 'BUY'))
            elif dh < -0.012 and dl < -0.012 and abs(dh-dl) < 0.025:
                found.append(('کانال نزولی', 'SELL'))

    # پرچم‌ها: حرکت تند قبلی و اصلاح کم‌دامنه مخالف
    if len(recent) >= 24:
        impulse = percent_change(recent[-24]['close'], recent[-9]['close'])
        flag = percent_change(recent[-9]['close'], recent[-1]['close'])
        hi = max(x['high'] for x in recent[-8:])
        lo = min(x['low'] for x in recent[-8:])
        width = percent_change(lo, hi)
        if impulse >= 4 and -3.5 <= flag <= 0.5 and width <= 5:
            found.append(('پرچم صعودی', 'BUY'))
        elif impulse <= -4 and -0.5 <= flag <= 3.5 and width <= 5:
            found.append(('پرچم نزولی', 'SELL'))
        # Pennant: strong impulse followed by a compact, contracting range.
        prior_width = percent_change(
            min(x['low'] for x in recent[-16:-8]),
            max(x['high'] for x in recent[-16:-8])
        )
        if prior_width > 0 and width < prior_width * 0.75:
            if impulse >= 4:
                found.append(('پرچم سه‌گوش صعودی', 'BUY'))
            elif impulse <= -4:
                found.append(('پرچم سه‌گوش نزولی', 'SELL'))

    # مستطیل/کانال افقی در صورت تراکم پیوت‌ها
    if len(highs) >= 2 and len(lows) >= 2:
        if near(highs[-1][1], highs[-2][1], 0.015) and near(lows[-1][1], lows[-2][1], 0.015):
            found.append(('مستطیل یا کانال افقی', 'NEUTRAL'))

    # شکست و پولبک / شکست جعلی با سطح پیوت تأییدشده
    price = recent[-1]['close']
    if highs:
        resistance = highs[-1][1]
        prior = recent[-2]['close']
        # عبور فقط وقتی شکست صعودی محسوب می‌شود که کندل بسته‌شده
        # بدنه صعودی داشته باشد؛ سایه یا کلوز کم‌جان به‌تنهایی کافی نیست.
        if (prior <= resistance and price > resistance * 1.002
                and recent[-1]['close'] > recent[-1]['open']):
            found.append(('شکست مقاومت تأییدشده با کلوز', 'BUY'))
        elif prior > resistance and price < resistance * 0.998:
            found.append(('شکست جعلی صعودی', 'SELL'))
    if lows:
        support = lows[-1][1]
        prior = recent[-2]['close']
        # شکست نزولی نیز به کلوز زیر سطح و بدنه نزولی کندل بسته‌شده نیاز دارد.
        if (prior >= support and price < support * 0.998
                and recent[-1]['close'] < recent[-1]['open']):
            found.append(('شکست حمایت تأییدشده با کلوز', 'SELL'))
        elif prior < support and price > support * 1.002:
            found.append(('شکست جعلی نزولی', 'BUY'))

    # الگوهای کندلی نیز به‌عنوان ویژگی آزمایشی ثبت می‌شوند.
    found.extend(
        (item["name"], item["direction"])
        for item in detect_candlestick_patterns(candles)
    )

    # در یک محدوده افقی، سقف/کف‌های تکراری بخشی از همان رنج‌اند؛
    # از گزارش هم‌زمان سه الگوی متناقض جلوگیری می‌کنیم.
    has_rectangle = any(name == "مستطیل یا کانال افقی" for name, _ in found)
    if has_rectangle:
        found = [
            (name, direction) for name, direction in found
            if name not in ("سقف دوقلو", "کف دوقلو", "سقف سه‌قلو", "کف سه‌قلو")
        ]

    # حذف تکرارها با حفظ ترتیب
    unique = []
    seen = set()
    for name, direction in found:
        key = (name, direction)
        if key not in seen:
            seen.add(key)
            unique.append({'name': name, 'direction': direction})
    return unique


def detect_shallow_pullback_patterns(candles, lookback=80, proximity=0.015):
    """ویژگی آزمایشی: کوچک‌شدن اصلاح‌های متوالی هنگام نزدیک‌شدن به سطح مقابل."""
    if len(candles) < 25:
        return []

    recent = candles[-lookback:]
    highs, lows = [], []
    for i in range(2, len(recent) - 2):
        c = recent[i]
        if all(c['high'] >= x['high'] for x in recent[i-2:i] + recent[i+1:i+3]):
            highs.append((i, float(c['high'])))
        if all(c['low'] <= x['low'] for x in recent[i-2:i] + recent[i+1:i+3]):
            lows.append((i, float(c['low'])))

    price = float(recent[-1]['close'])
    found = []

    # مقاومت: دو اصلاح نزولی پیاپی کوچک‌تر شوند و قیمت نزدیک آخرین سقف باشد.
    if len(highs) >= 3:
        h = highs[-3:]
        pullbacks = []
        for left, right in zip(h, h[1:]):
            between = [low for idx, low in lows if left[0] < idx < right[0]]
            if between:
                pullbacks.append((left[1] - min(between)) / max(left[1], 1e-12))
        near_resistance = 0 <= h[-1][1] - price <= h[-1][1] * proximity
        rising_highs = h[1][1] >= h[0][1] * 0.995 and h[2][1] >= h[1][1] * 0.995
        if (len(pullbacks) == 2 and near_resistance and rising_highs
                and pullbacks[0] > 0 and pullbacks[1] < pullbacks[0] * 0.85):
            found.append({'name': 'کاهش عمق اصلاح نزدیک مقاومت', 'direction': 'BUY'})

    # حمایت: دو جهش اصلاحی پیاپی کوچک‌تر شوند و قیمت نزدیک آخرین کف باشد.
    if len(lows) >= 3:
        l = lows[-3:]
        rebounds = []
        for left, right in zip(l, l[1:]):
            between = [high for idx, high in highs if left[0] < idx < right[0]]
            if between:
                rebounds.append((max(between) - left[1]) / max(left[1], 1e-12))
        near_support = 0 <= price - l[-1][1] <= l[-1][1] * proximity
        falling_lows = l[1][1] <= l[0][1] * 1.005 and l[2][1] <= l[1][1] * 1.005
        if (len(rebounds) == 2 and near_support and falling_lows
                and rebounds[0] > 0 and rebounds[1] < rebounds[0] * 0.85):
            found.append({'name': 'کاهش عمق اصلاح نزدیک حمایت', 'direction': 'SELL'})

    return found


def learning_rsi(candles, period=14):
    if len(candles) < period + 1:
        return None
    changes = [candles[i]['close'] - candles[i-1]['close'] for i in range(len(candles)-period, len(candles))]
    gains = sum(max(x, 0.0) for x in changes) / period
    losses = sum(max(-x, 0.0) for x in changes) / period
    if losses == 0:
        return 50.0 if gains == 0 else 100.0
    return 100.0 - (100.0 / (1.0 + gains / losses))


def learning_fibonacci(candles):
    window = candles[-80:]
    high = max(x['high'] for x in window)
    low = min(x['low'] for x in window)
    span = high - low
    if span <= 0:
        return {}
    return {str(level): round(high - span * level, 10) for level in (0.236, 0.382, 0.5, 0.618, 0.786)}


def update_learning_engine(symbol, candles, ratio, pressure, state):
    """ثبت snapshot و نتیجه فقط از کندل همان نماد و دقیقاً در افق زمانی مقرر."""
    learning = state.setdefault('chart_learning_v1', {'pending': [], 'records': [], 'last_candle': {}})
    if not isinstance(learning, dict):
        learning = {'pending': [], 'records': [], 'last_candle': {}}
        state['chart_learning_v1'] = learning
    learning.setdefault('pending', [])
    learning.setdefault('records', [])
    learning.setdefault('last_candle', {})

    if not candles:
        return [], learning
    now_candle = int(candles[-1]['time'])
    price = float(candles[-1]['close'])
    if not math.isfinite(price) or price <= 0:
        return [], learning
    patterns = detect_chart_patterns(candles)
    # این ویژگی فقط وارد گزارش/یادگیری آزمایشی می‌شود و سیگنال اصلی را تغییر نمی‌دهد.
    patterns.extend(detect_shallow_pullback_patterns(candles))
    directions = {p.get("direction") for p in patterns if p.get("direction") in ("BUY", "SELL")}
    if directions == {"BUY", "SELL"}:
        patterns.append({
            "name": "تناقض الگوهای صعودی و نزولی؛ جهت نامشخص",
            "direction": "NEUTRAL",
        })

    # زمان هر نتیجه باید دقیقاً به کندل هدف برسد؛ قیمت دیرتر یا زودتر جایگزین نمی‌شود.
    candle_by_time = {int(c['time']): float(c['close']) for c in candles
                      if math.isfinite(float(c['close'])) and float(c['close']) > 0}
    still_pending = []
    for item in learning['pending']:
        if not isinstance(item, dict):
            continue
        if item.get('symbol') != symbol:
            still_pending.append(item)
            continue

        outcomes = item.setdefault('outcomes', {})
        outcome_times = item.setdefault('outcome_times', {})
        missed = set(item.get('missed_horizons', []))
        try:
            entry_time = int(item['candle_time'])
            entry_price = float(item['entry'])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(entry_price) or entry_price <= 0:
            continue

        for horizon in LEARNING_HORIZONS:
            key = str(horizon)
            target_time = entry_time + horizon
            # برچسب‌های قدیمی فاقد زمان دقیق یا با زمان نامنطبق قابل اعتماد نیستند.
            try:
                old_ret = float(outcomes.get(key))
                old_time = int(outcome_times.get(key))
                old_valid = (math.isfinite(old_ret) and old_time == target_time)
            except (TypeError, ValueError):
                old_valid = False
            if old_valid:
                continue
            outcomes.pop(key, None)
            outcome_times.pop(key, None)
            if key in missed or now_candle < target_time:
                continue

            target_price = candle_by_time.get(target_time)
            if target_price is None:
                # اگر کندل هدف از پنجره داده خارج شده یا در API موجود نیست، حدس نمی‌زنیم.
                missed.add(key)
                continue
            ret = percent_change(entry_price, target_price)
            if math.isfinite(ret):
                outcomes[key] = round(ret, 6)
                outcome_times[key] = target_time
            else:
                missed.add(key)

        item['missed_horizons'] = sorted(missed, key=int)
        resolved = all(str(h) in outcomes or str(h) in missed for h in LEARNING_HORIZONS)
        if resolved:
            if '3600' in outcomes:
                learning['records'].append(item)
        else:
            still_pending.append(item)
    learning['pending'] = still_pending

    if learning['last_candle'].get(symbol) != now_candle:
        valid_pressure = is_valid_pressure(pressure)
        levels = get_levels(candles, price)
        ichimoku_state = detect_ichimoku_touch(candles)
        rsi_value = learning_rsi(candles)
        snapshot = {
            'symbol': symbol, 'candle_time': now_candle, 'timestamp': int(time.time()),
            'entry': price, 'volume_ratio': round(float(ratio), 5),
            'buy_pressure': round(float(pressure['buy_pressure']), 4) if valid_pressure else None,
            'sell_pressure': round(float(pressure['sell_pressure']), 4) if valid_pressure else None,
            'rsi_14': round(rsi_value, 4) if rsi_value is not None else None,
            'ichimoku_event': ichimoku_state.get('event') if isinstance(ichimoku_state, dict) else None,
            'supports': levels.get('supports', []) if isinstance(levels, dict) else [],
            'resistances': levels.get('resistances', []) if isinstance(levels, dict) else [],
            'fibonacci_80_candles': learning_fibonacci(candles),
            'candlestick_patterns': detect_candlestick_patterns(candles),
            'patterns': patterns, 'outcomes': {}, 'outcome_times': {}, 'missed_horizons': []
        }
        learning['pending'].append(snapshot)
        learning['last_candle'][symbol] = now_candle

    learning['records'] = learning['records'][-LEARNING_MAX_RECORDS:]
    learning['pending'] = learning['pending'][-12000:]
    return patterns, learning


def learning_pattern_summary(learning):
    stats = {}
    for record in learning.get('records', []):
        try:
            entry_time = int(record.get('candle_time'))
            ret = float(record.get('outcomes', {}).get('3600'))
            outcome_time = int(record.get('outcome_times', {}).get('3600'))
            if not math.isfinite(ret) or outcome_time != entry_time + 3600:
                continue
        except (TypeError, ValueError):
            # سوابق قدیمی بدون زمان برچسب معتبر از آمار کنار گذاشته می‌شوند.
            continue
        for pattern in record.get('patterns', []):
            name, direction = pattern.get('name'), pattern.get('direction')
            if not name or direction not in ('BUY', 'SELL'):
                continue
            bucket = stats.setdefault(name, {'n': 0, 'wins': 0, 'returns': []})
            bucket['n'] += 1
            bucket['returns'].append(ret if direction == 'BUY' else -ret)
            if (direction == 'BUY' and ret > 0) or (direction == 'SELL' and ret < 0):
                bucket['wins'] += 1
    lines = []
    for name, data in sorted(stats.items(), key=lambda x: x[1]['n'], reverse=True):
        if data['n'] >= LEARNING_MIN_PATTERN_SAMPLES:
            avg = sum(data['returns']) / len(data['returns'])
            lines.append(f"• {name}: دقت جهت‌دار {data['wins']/data['n']*100:.1f}٪ در {data['n']} نمونه | میانگین بازده جهت‌دار {avg:.2f}٪")
    return lines




def load_open_positions():
    """بارگذاری موقعیت‌های واقعی ثبت‌شده توسط کاربر؛ سیگنال خرید معادل اجرای معامله نیست."""
    try:
        with open(POSITIONS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        logging.warning("Positions file could not be read: %s", exc)
        return {}


def save_open_positions(positions):
    try:
        with open(POSITIONS_FILE, "w", encoding="utf-8") as f:
            json.dump(positions, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        logging.error("Positions file could not be saved: %s", exc)


def monitor_open_position(symbol, price, context, positions):
    """پایش موقعیت اسپاتِ ثبت‌شده: افت از سقف + ضعف ساختاری؛ خروج نیازمند تأیید روند است."""
    position = positions.get(symbol)
    if not isinstance(position, dict):
        return []
    try:
        entry = float(position.get("entry_price"))
        peak = max(float(position.get("high_water", entry)), float(price))
        if not all(math.isfinite(x) and x > 0 for x in (entry, peak, float(price))):
            return []
    except (TypeError, ValueError):
        return [f"⚠️ اطلاعات موقعیت باز {symbol} نامعتبر است؛ entry_price را در positions.json بررسی کنید."]

    position["high_water"] = peak
    pnl = (float(price) - entry) / entry * 100
    drawdown = (peak - float(price)) / peak * 100
    frames = context.get("frames", {})
    bearish_higher = sum(
        frames.get(tf, {}).get("trend") == "نزولی"
        for tf in ("۱ ساعته", "۴ ساعته", "روزانه")
    )
    caution_sent = bool(position.get("caution_sent", False))
    exit_sent = bool(position.get("exit_sent", False))
    result = []

    # مرحله احتیاط: افت محسوس از سقف یا چرخش یک تایم‌فریم بالاتر؛ هنوز دستور خروج نیست.
    if not caution_sent and (drawdown >= 2.5 or bearish_higher >= 1):
        result.append(
            f"🟠 احتیاط موقعیت باز {symbol}: سود/زیان نسبت به ورود {pnl:+.2f}٪؛ "
            f"افت از بیشترین قیمت پس از ورود {drawdown:.2f}٪. فعلاً خروج قطعی صادر نشده؛ ساختار روند را زیر نظر بگیرید."
        )
        position["caution_sent"] = True

    # خروج فقط با تأیید نزولی در حداقل دو تایم‌فریم بالاتر و افت معنادار از سقف.
    if not exit_sent and caution_sent and bearish_higher >= 2 and drawdown >= 3.0:
        result.append(
            f"🔴 هشدار خروج از موقعیت {symbol}: تغییر روند در چند تایم‌فریم بالاتر تأیید شده؛ "
            f"بازده نسبت به ورود {pnl:+.2f}٪ و افت از سقف {drawdown:.2f}٪. خروج را بررسی کنید."
        )
        position["exit_sent"] = True
    position["last_price"] = float(price)
    position["last_pnl_pct"] = pnl
    return result


# ==========================================
# موتور روند چندتایم‌فریمی و ضعف حرکت
# ==========================================

def _pivot_points(candles, kind="high", left=3, right=3, lookback=100):
    data = candles[-lookback:]
    points = []
    for i in range(left, len(data) - right):
        value = float(data[i][kind])
        neighbours = data[i-left:i] + data[i+1:i+right+1]
        if kind == "high" and all(value >= float(x["high"]) for x in neighbours):
            points.append((i, value))
        elif kind == "low" and all(value <= float(x["low"]) for x in neighbours):
            points.append((i, value))
    return points


def analyze_trend(candles):
    """روند ساختاری با سقف/کف‌های پیوت و شیب میانگین؛ از حدس یک کندل پرهیز می‌کند."""
    if len(candles) < 35:
        return {"trend": "نامشخص", "strength": "داده ناکافی", "reason": "کندل کافی نیست"}
    highs = _pivot_points(candles, "high", lookback=120)
    lows = _pivot_points(candles, "low", lookback=120)
    closes = [float(c["close"]) for c in candles]
    short = sum(closes[-20:]) / 20
    long = sum(closes[-50:]) / 50 if len(closes) >= 50 else sum(closes) / len(closes)
    hh = len(highs) >= 2 and highs[-1][1] > highs[-2][1] * 1.001
    hl = len(lows) >= 2 and lows[-1][1] > lows[-2][1] * 1.001
    lh = len(highs) >= 2 and highs[-1][1] < highs[-2][1] * 0.999
    ll = len(lows) >= 2 and lows[-1][1] < lows[-2][1] * 0.999
    if hh and hl and short >= long:
        trend, strength = "صعودی", "ساختاری"
    elif lh and ll and short <= long:
        trend, strength = "نزولی", "ساختاری"
    elif short > long * 1.003:
        trend, strength = "صعودی", "متمایل"
    elif short < long * 0.997:
        trend, strength = "نزولی", "متمایل"
    else:
        trend, strength = "خنثی/رنج", "نامطمئن"
    return {"trend": trend, "strength": strength, "hh": hh, "hl": hl,
            "lh": lh, "ll": ll, "short_ma": short, "long_ma": long}


def analyze_ascending_triangle(candles):
    """مثلث صعودی احتمالی + سنجش افت حجم و بدنه؛ بدون فرض قطعی برگشت نزولی."""
    if len(candles) < 40:
        return None
    highs = _pivot_points(candles, "high", left=2, right=2, lookback=90)
    lows = _pivot_points(candles, "low", left=2, right=2, lookback=90)
    if len(highs) < 3 or len(lows) < 3:
        return None
    top = [x[1] for x in highs[-3:]]
    bottom = [x[1] for x in lows[-3:]]
    resistance = statistics.median(top)
    flat_top = (max(top) - min(top)) / max(resistance, 1e-12) <= 0.018
    rising_lows = bottom[0] < bottom[1] < bottom[2]
    price = float(candles[-1]["close"])
    near_level = 0 <= (resistance - price) / resistance <= 0.025
    if not (flat_top and rising_lows and near_level):
        return None
    recent_vol = [float(x["volume"]) for x in candles[-5:]]
    prior_vol = [float(x["volume"]) for x in candles[-15:-5]]
    recent_body = [abs(float(x["close"]) - float(x["open"])) for x in candles[-5:]]
    prior_body = [abs(float(x["close"]) - float(x["open"])) for x in candles[-15:-5]]
    vol_fading = statistics.mean(recent_vol) < statistics.mean(prior_vol) * 0.80 if statistics.mean(prior_vol) > 0 else False
    body_fading = statistics.mean(recent_body) < statistics.mean(prior_body) * 0.80 if statistics.mean(prior_body) > 0 else False
    return {"resistance": resistance, "vol_fading": vol_fading,
            "body_fading": body_fading, "near_pct": (resistance-price)/resistance*100}


def build_market_context(candles_5m, candles_1h=None, candles_4h=None, candles_1d=None):
    """Multi-timeframe trend, chart-pattern and support/resistance context."""
    data_frames = {"۵ دقیقه": candles_5m}
    for label, data in (("۱ ساعته", candles_1h), ("۴ ساعته", candles_4h), ("روزانه", candles_1d)):
        if data and len(data) >= 35:
            data_frames[label] = data
    frames = {label: analyze_trend(data) for label, data in data_frames.items()}
    long_frames = [frames[x]["trend"] for x in ("۴ ساعته", "روزانه") if x in frames]
    if long_frames.count("صعودی") > long_frames.count("نزولی"):
        overall = "صعودی"
    elif long_frames.count("نزولی") > long_frames.count("صعودی"):
        overall = "نزولی"
    elif long_frames:
        overall = "خنثی/متناقض"
    else:
        overall = "نامشخص؛ داده تایم‌فریم بالاتر در دسترس نیست"
    patterns = {}
    for label, data in data_frames.items():
        if len(data) >= 35:
            patterns[label] = detect_chart_patterns(data)
    triangle = analyze_ascending_triangle(candles_1h or candles_5m)
    price = float(candles_5m[-1]["close"])
    highs = _pivot_points(candles_4h or candles_1h or candles_5m, "high", lookback=100)
    lows = _pivot_points(candles_4h or candles_1h or candles_5m, "low", lookback=100)
    supports = sorted([v for _, v in lows if v < price], reverse=True)[:3]
    resistances = sorted([v for _, v in highs if v > price])[:3]
    return {"frames": frames, "overall": overall, "triangle": triangle,
            "patterns": patterns, "supports": supports, "resistances": resistances}


def context_decision(context, candles_5m, pressure, ratio, relevant_news=None):
    """Confluence decision: location + patterns + HTF trend + volume + trade flow.
    Pattern detection alone never triggers an entry/exit.
    """
    price = float(candles_5m[-1]["close"])
    buy_score = sell_score = 0
    reasons = []
    # Pattern votes are weighted by timeframe; 5m is deliberately weakest.
    weights = {"۵ دقیقه": 0.5, "۱ ساعته": 1.0, "۴ ساعته": 1.5, "روزانه": 2.0}
    pattern_lines = []
    for frame, items in context.get("patterns", {}).items():
        w = weights.get(frame, 0.5)
        directional = [x for x in items if x.get("direction") in ("BUY", "SELL")]
        frame_buy = sum(1 for item in directional if item["direction"] == "BUY")
        frame_sell = sum(1 for item in directional if item["direction"] == "SELL")
        # Cap each timeframe so several correlated pattern labels do not inflate votes.
        buy_score += min(2.5, frame_buy * w)
        sell_score += min(2.5, frame_sell * w)
        if directional:
            pattern_lines.append(frame + ": " + ", ".join(x["name"] for x in directional[:4]))
    trend = context.get("overall", "نامشخص")
    if trend == "صعودی": buy_score += 1.5; reasons.append("روند تایم‌فریم بالاتر صعودی")
    elif trend == "نزولی": sell_score += 1.5; reasons.append("روند تایم‌فریم بالاتر نزولی")
    # Price location at confirmed pivot zones.
    supports = context.get("supports", [])
    resistances = context.get("resistances", [])
    near_support = bool(supports and abs(price-supports[0])/price <= 0.012)
    near_resistance = bool(resistances and abs(resistances[0]-price)/price <= 0.012)
    if near_support: buy_score += 1.5; reasons.append("قیمت نزدیک حمایت/کف محدوده")
    if near_resistance: sell_score += 1.5; reasons.append("قیمت نزدیک مقاومت/سقف محدوده")
    # Candle body direction and volume expansion.
    last = candles_5m[-1]
    candle_range = max(float(last["high"])-float(last["low"]), 1e-12)
    body_ratio = abs(float(last["close"])-float(last["open"]))/candle_range
    bullish_breakout = bool(
        near_resistance
        and float(last["close"]) > float(last["open"])
        and body_ratio >= 0.55
        and ratio >= 1.5
        and float(last["close"]) >= float(last["high"]) - candle_range * 0.20
    )
    if near_resistance and not bullish_breakout:
        reasons.append("نزدیکی به مقاومت؛ خرید تا شکست پرقدرت با کلوز تأییدشده مسدود است")
    if ratio >= 1.25 and body_ratio >= 0.45:
        if last["close"] > last["open"]: buy_score += 1.0; reasons.append("حجم و بدنه کندل صعودی تأییدکننده")
        elif last["close"] < last["open"]: sell_score += 1.0; reasons.append("حجم و بدنه کندل نزولی تأییدکننده")
    valid_flow = is_valid_pressure(pressure)
    if valid_flow:
        if pressure["buy_pressure"] >= 58 and pressure["net"] > 0:
            buy_score += 1.5; reasons.append("غلبه ارزش معاملات خرید")
        elif pressure["sell_pressure"] >= 58 and pressure["net"] < 0:
            sell_score += 1.5; reasons.append("غلبه ارزش معاملات فروش")
    else:
        reasons.append("داده جریان معاملات برای تأیید کافی نیست")
    # Global/symbol news is contextual, not a standalone directional trigger.
    news_count = len(relevant_news or [])
    if news_count:
        negative_terms = ("hack", "exploit", "lawsuit", "ban", "investigation", "liquidation", "outflow", "war", "sanction", "rate hike")
        positive_terms = ("approval", "partnership", "inflow", "adoption", "launch", "upgrade", "etf inflow")
        neg = sum(any(t in str(item.get("search_text", "")) for t in negative_terms) for item in relevant_news)
        pos = sum(any(t in str(item.get("search_text", "")) for t in positive_terms) for item in relevant_news)
        # News has a capped, secondary influence and can never create a trade by itself.
        if neg > pos:
            sell_score += min(0.5, 0.25 * (neg-pos))
            reasons.append(f"اخبار دارای ریسک منفی: {neg} مورد؛ عامل کمکی، نه ماشه معامله")
        elif pos > neg:
            buy_score += min(0.5, 0.25 * (pos-neg))
            reasons.append(f"اخبار دارای نشانه مثبت: {pos} مورد؛ عامل کمکی، نه ماشه معامله")
        else:
            reasons.append(f"{news_count} خبر مرتبط/کلان؛ جهت خبری خنثی یا نامشخص")
    score_gap = abs(buy_score-sell_score)
    # سیگنال جهت‌دار باید با فشار معاملات معتبر و هم‌جهت تأیید شود.
    buy_flow_confirmed = bool(
        valid_flow and pressure["buy_pressure"] >= 58 and pressure["net"] > 0
    )
    sell_flow_confirmed = bool(
        valid_flow and pressure["sell_pressure"] >= 58 and pressure["net"] < 0
    )
    decision = "WAIT"
    if max(buy_score, sell_score) >= 5.0 and score_gap >= 2.0:
        if buy_score > sell_score and buy_flow_confirmed:
            decision = "BUY"
        elif sell_score > buy_score and sell_flow_confirmed:
            decision = "SELL"
        else:
            decision = "CAUTION"
    elif max(buy_score, sell_score) >= 3.0:
        decision = "CAUTION"
    # مقاومت نزدیک، بدون شکست حجمی و کندل قوی، اجازه BUY نمی‌دهد؛
    # حتی اگر چند برچسب الگویی صعودی هم‌زمان دیده شوند.
    if decision == "BUY" and near_resistance and not bullish_breakout:
        decision = "CAUTION"
    context["decision"] = decision
    context["buy_score"] = round(buy_score, 1)
    context["sell_score"] = round(sell_score, 1)
    context["pattern_lines"] = pattern_lines
    if decision == "BUY":
        headline = "🟢 هم‌گرایی صعودی: شرایط خرید از نظر چندعاملی تأیید اولیه دارد؛ ورود پله‌ای و حدضرر ضروری است."
    elif decision == "SELL":
        headline = "🔴 هم‌گرایی نزولی: فشار فروش و ساختار قیمت هم‌جهت‌اند؛ برای موقعیت باز، خروج/کاهش ریسک را بررسی کنید."
    elif decision == "CAUTION":
        headline = "⚠️ احتیاط: بخشی از عوامل هم‌جهت‌اند اما تأیید کافی برای خرید/خروج قطعی وجود ندارد."
    else:
        headline = "⏸️ صبر: هم‌گرایی کافی بین موقعیت قیمت، الگو، روند و جریان معاملات دیده نمی‌شود."
    if decision == "WAIT":
        return None
    detail = " | ".join(reasons[:6])
    return headline + ("\n" + detail if detail else "") + f"\nامتیاز تحلیلی خرید: {buy_score:.1f} | فروش: {sell_score:.1f} (امتیاز آماری، نه احتمال سود)"


def scan_market(market, state, news_items=None, open_positions=None):
    symbol = market["symbol"]
    candles = get_candles(symbol)

    if len(candles) < 27:
        return

    price = candles[-1]["close"]

    if price <= 0:
        return

    # تایم‌فریم‌های بالاتر برای جلوگیری از تصمیم‌گیری صرفاً بر اساس نوسان ۵ دقیقه‌ای
    candles_1h = get_candles(symbol, "60", 120)
    candles_4h = get_candles(symbol, "240", 90)
    candles_1d = get_candles(symbol, "D", 120)
    market_context = build_market_context(candles, candles_1h, candles_4h, candles_1d)

    ratio = volume_analysis(candles)
    now = time.time()

    messages = []
    state_updates = []
    ichimoku_key = symbol + "_ICHIMOKU_TOUCH"
    ichimoku_info = None

    # هشدار مستقل نزدیک‌شدن به حمایت/مقاومت؛ به فشار خریدوفروش وابسته نیست.
    for pivot_alert in get_pivot_proximity_alerts(candles, price, ratio):
        key = symbol + pivot_alert["key_suffix"]
        if now - state.get(key, 0) >= PIVOT_ALERT_GAP:
            messages.append(pivot_alert["message"])
            state_updates.append((key, now))

    # ایچیموکو مستقل از فشار خرید و فروش
    ichimoku = detect_ichimoku_touch(candles)

    if ichimoku and ratio >= 0.3:
        if not state.get(ichimoku_key, False):
            ichimoku_info = ichimoku

            ichimoku_info = dict(ichimoku)
            state_updates.append((ichimoku_key, True))
    else:
        state[ichimoku_key] = False

    # سایر تحلیل‌ها به فشار معتبر نیاز دارند
    pressure = trade_pressure(symbol)
    chart_patterns, learning_data = update_learning_engine(
        symbol, candles, ratio, pressure, state
    )

    for position_alert in monitor_open_position(symbol, price, market_context, open_positions or {}):
        messages.append(position_alert)

    relevant_news, news_state_updates = get_relevant_news(
        market, news_items or [], state
    )
    market_context_alert = context_decision(
        market_context, candles, pressure, ratio, relevant_news
    )
    if market_context_alert:
        context_key = symbol + "_MARKET_CONTEXT_CAUTION"
        if now - state.get(context_key, 0) >= 1800:
            messages.append(market_context_alert)
            state_updates.append((context_key, now))

    pressure_signal_ready = (
        is_valid_pressure(pressure)
        and int(pressure.get("trade_count", 0)) >= MIN_SIGNAL_TRADES
    )

    if pressure_signal_ready:

        # Swing
        swing = get_swing_signal(candles) if ratio >= 0.3 else None
        # A legacy swing signal is accepted only when the new confluence engine agrees.
        if swing and market_context.get("decision") != swing["direction"]:
            swing = None
        if swing and swing["direction"] == "BUY":
            if pressure["buy_pressure"] < 55 or pressure["net"] <= 0:
                swing = None
        elif swing and swing["direction"] == "SELL":
            if pressure["sell_pressure"] < 55 or pressure["net"] >= 0:
                swing = None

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
                levels = calculate_targets_and_stop(
                    candles, price, direction, swing["swing_price"]
                )
                levels_text = format_swing_levels(levels, price, direction) if levels else ""
                if levels_text:
                    messages.append(
                        f"سقف/کف: {swing['swing_type']} "
                        f"| جهت: {'خرید 🟢' if direction == 'BUY' else 'فروش 🔴'} "
                        f"| فاصله: {swing['distance_pct']:.2f}٪"
                    )
                    messages.extend(levels_text.split("\n"))
                    first_target = levels["targets"][0]
                    messages.append(f"📊 سود/ریسک مرجع: {first_target['rr']:.2f}")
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
                    f"| امتیاز شرایط: {pre_pump['confidence']} از ۱۰۰ (آماری/تضمینی نیست)"
                )
                state_updates.append((key, now))

        # Pre-Dump
        pre_dump = detect_pre_dump(candles, pressure, ratio)

        if pre_dump:
            key = symbol + "_PRE_DUMP"

            if now - state.get(key, 0) >= MIN_PRE_GAP:
                messages.append(
                    f"⚡ احتمال قبل از دامپ "
                    f"| امتیاز شرایط: {pre_dump['confidence']} از ۱۰۰ (آماری/تضمینی نیست)"
                )
                state_updates.append((key, now))

    # جهش حجم یک هشدار توصیفی است و برای نمایش آن نمونه ۲۰تایی هم کافی است؛
    # اما این هشدار به‌تنهایی جهت ورود/خروج یا دستکاری بازار را اثبات نمی‌کند.
    sus_vol = detect_suspicious_volume(candles, pressure, ratio)
    if sus_vol:
        key = symbol + "_SUSVOL"
        if now - state.get(key, 0) >= MIN_SUSPICIOUS_GAP:
            messages.append(
                f"⚠️ جهش حجم معاملات: {sus_vol['side']} "
                f"| سطح: {sus_vol['level']} "
                f"| نسبت حجم: {ratio:.2f} برابر"
            )
            state_updates.append((key, now))

    # خبر به‌تنهایی هشدار نمی‌سازد؛ فقط کنار هشدار تکنیکال ارسال می‌شود.
    if not messages:
        return

    # ساخت یک پیام برای تمام هشدارهای همین ارز؛ الگوها در تصمیم چندعاملی دخیل‌اند.
    message = make_combined_message(
        market,
        candles,
        pressure,
        ratio,
        messages,
        ichimoku_info=ichimoku_info,
        news_items=relevant_news,
        market_context=market_context
    )

    integrated_patterns = market_context.get("pattern_lines", [])
    if integrated_patterns:
        message += "\n\n🧩 الگوهای مؤثر در ارزیابی چندتایم‌فریمی:\n" + "\n".join("• " + x for x in integrated_patterns[:8])

    # موتور یادگیری و ذخیره نمونه‌ها فعال می‌ماند؛ آمار تکراری آن در پیام هر ارز نمایش داده نمی‌شود.

    if send_telegram(message):
        for key, value in state_updates + news_state_updates:
            state[key] = value


# ==========================================
# اجرای اسکنر
# ==========================================

def main():
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("اطلاعات اتصال تلگرام تنظیم نشده است.")
        return

    state = load_state()
    open_positions = load_open_positions()
    logging.info("اسکنر آغاز به کار کرد؛ موقعیت‌های ثبت‌شده: %s", len(open_positions))

    try:
        markets = get_markets()

        if not markets:
            logging.warning("بازاری دریافت نشد.")
            return

        # دریافت خبر فقط یک‌بار در هر اجرای اسکنر؛ خطای RSS اسکن بازار را متوقف نمی‌کند.
        try:
            news_items = fetch_crypto_news()
            logging.info("تعداد خبرهای تازه دریافت‌شده: %s", len(news_items))
        except Exception:
            logging.exception("دریافت خبر ناموفق بود؛ اسکن بدون خبر ادامه می‌یابد.")
            news_items = []

        total = len(markets)
        completed = 0

        for market in markets:
            try:
                scan_market(market, state, news_items, open_positions)
                save_open_positions(open_positions)
                completed += 1

                logging.info(
                    "بازار بررسی شد %s/%s: %s",
                    completed,
                    total,
                    market["symbol"]
                )

            except Exception:
                logging.exception(
                    "خطا در بررسی بازار %s",
                    market["symbol"]
                )

            finally:
                save_state(state)
                time.sleep(SCAN_DELAY)

        logging.info(
            "اسکن تمام شد. تعداد بازارهای بررسی‌شده: %s/%s",
            completed,
            total
        )

    except Exception:
        logging.exception("خطا در حلقه اصلی اجرا")
        save_state(state)


if __name__ == "__main__":
    main()

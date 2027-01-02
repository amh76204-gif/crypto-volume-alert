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

MIN_TARGET_DISTANCE_PERCENT = 0.8
MIN_STOP_DISTANCE_PERCENT = 0.45
MIN_REWARD_RISK = 1.8
# حداقل نمونه برای نمایش فشار؛ ۲۰ معامله همچنان فقط نمونه کوتاه‌مدت است.
MIN_VALID_TRADES = 20
# برای سیگنال‌های جهت‌دار، نمونه کوچک‌تر از ۴۰ معامله کافی نیست.
MIN_SIGNAL_TRADES = 40
MIN_SIGNAL_GAP = 2400
MIN_CANDLE_CHANGE = 0.12
OPPOSITE_SIGNAL_WINDOW = 9000
# آستانه سخت‌گیرانه‌تر برای کاهش سیگنال‌های ضعیف و ضرر
SIGNAL_SCORE_THRESHOLD = 2.45
MIN_FLOW_WEIGHT_FOR_SIGNAL = 0.55
MIN_CONFLUENCE_FACTORS = 2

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


def send_telegram(message, use_html=True):
    if not BOT_TOKEN or not CHAT_ID:
        logging.error("اطلاعات اتصال تلگرام تنظیم نشده است.")
        return False

    url = TELEGRAM_API + BOT_TOKEN + "/sendMessage"

    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": True,
    }
    if use_html:
        payload["parse_mode"] = "HTML"

    try:
        r = session.post(
            url,
            json=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=20
        )

        r.raise_for_status()
        res = r.json()

        if not res.get("ok"):
            logging.error("خطای تلگرام: %s", res)
            if use_html:
                return send_telegram(message, use_html=False)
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
        matched = bool(ticker_pattern and ticker_pattern.search(haystack))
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


_ARZDIGITAL_USDT_CACHE = {"rate_rial": None, "fetched_at": 0.0}


def get_arzdigital_usdt_rate_rial():
    """دریافت نرخ تتر به تومان از ارزدیجیتال و تبدیل آن به ریال؛ کش یک‌دقیقه‌ای."""
    now = time.time()
    cached_rate = _ARZDIGITAL_USDT_CACHE.get("rate_rial")
    if cached_rate and now - _ARZDIGITAL_USDT_CACHE.get("fetched_at", 0) < 60:
        return cached_rate

    try:
        response = session.get("https://arzdigital.com/coins/tether/", timeout=10)
        response.raise_for_status()
        page_text = html.unescape(re.sub(r"<[^>]+>", " ", response.text))
        page_text = re.sub(r"\s+", " ", page_text).replace("\u200c", " ")

        match = re.search(
            r"(?:قیمت|نرخ)\s*تتر\s*[:：]?\s*([0-9۰-۹٠-٩][0-9۰-۹٠-٩,٬،]*)",
            page_text,
            flags=re.IGNORECASE,
        )
        if not match:
            raise ValueError("نرخ تتر در صفحه ارزدیجیتال پیدا نشد")

        digits = match.group(1).translate(str.maketrans(
            "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"
        ))
        rate_toman = int(re.sub(r"[,٬،]", "", digits))
        if rate_toman <= 0:
            raise ValueError("نرخ تتر نامعتبر است")

        rate_rial = rate_toman * 10
        _ARZDIGITAL_USDT_CACHE.update({"rate_rial": rate_rial, "fetched_at": now})
        return rate_rial
    except Exception as exc:
        logging.warning("دریافت نرخ تتر از ارزدیجیتال ناموفق بود: %s", exc)
        _ARZDIGITAL_USDT_CACHE["fetched_at"] = now
        return cached_rate


def vertical_buy_sell_chart(pressure, rate_rial):
    """نمودار عمودی ورود و خروج با ارتفاع متناسب با درصد هر ستون."""
    buy_pct = float(pressure["buy_pressure"])
    sell_pct = float(pressure["sell_pressure"])
    buy_usdt = round(float(pressure["buy"]))
    sell_usdt = round(float(pressure["sell"]))

    lines = [
        "📊 نمودار عمودی ورود و خروج",
        f"🟢 خرید: {buy_pct:.1f}٪       🔴 فروش: {sell_pct:.1f}٪",
        f"{buy_usdt:,.0f} تتر       {sell_usdt:,.0f} تتر",
    ]
    if rate_rial:
        lines.append(
            f"{buy_usdt * rate_rial / 10:,.0f} تومان       "
            f"{sell_usdt * rate_rial / 10:,.0f} تومان"
        )
    else:
        lines.append("معادل تومانی: نرخ ارزدیجیتال در دسترس نیست")

    lines.append("")
    lines.append("خرید       فروش")
    return lines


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


def detect_edge_reversal(candles, tolerance_pct=0.80):
    """تشخیص برگشت از لبه با فاصله کم، رد قیمت (wick) و کلوز تأییدی."""
    if len(candles) < 25:
        return None
    current, previous = candles[-1], candles[-2]
    price = float(current["close"])
    if price <= 0:
        return None
    levels = get_levels(candles, price)
    candle_range = max(float(current["high"]) - float(current["low"]), 1e-12)
    body = abs(float(current["close"]) - float(current["open"]))
    lower_wick = min(float(current["open"]), float(current["close"])) - float(current["low"])
    upper_wick = float(current["high"]) - max(float(current["open"]), float(current["close"]))
    bullish_rejection = (
        current["close"] > current["open"]
        and current["close"] > previous["close"]
        and lower_wick >= max(body * 0.65, candle_range * 0.18)
        and (current["close"] - current["low"]) / candle_range >= 0.60
    )
    bearish_rejection = (
        current["close"] < current["open"]
        and current["close"] < previous["close"]
        and upper_wick >= max(body * 0.65, candle_range * 0.18)
        and (current["high"] - current["close"]) / candle_range >= 0.60
    )

    if levels["supports"]:
        support = levels["supports"][0]
        distance = abs(percent_change(support, price))
        if distance <= tolerance_pct and bullish_rejection:
            return {"direction": "BUY", "level": support, "distance_pct": distance,
                    "name": "رد قیمت و برگشت از حمایت"}
    if levels["resistances"]:
        resistance = levels["resistances"][0]
        distance = abs(percent_change(price, resistance))
        if distance <= tolerance_pct and bearish_rejection:
            return {"direction": "SELL", "level": resistance, "distance_pct": distance,
                    "name": "رد قیمت و برگشت از مقاومت"}
    return None


def calculate_trade_decision(candles, pressure, ratio, patterns, ichimoku, pump, dump, pre_pump, pre_dump, news_items, learning):
    """امتیازدهی یکپارچه؛ همه ورودی‌ها در تصمیم دخیل‌اند، بدون هشدار مستقل."""
    score = 0.0
    reasons = []

    # اعتبار نمونه فقط وزن فشار معاملات را کم می‌کند؛ داده کم به معنی حذف کامل آن نیست.
    flow_valid = is_valid_pressure(pressure)
    flow_weight = 0.0
    if flow_valid:
        trade_count = int(pressure.get("trade_count", 0))
        confidence = pressure.get("sample_confidence", "low")
        if confidence == "high" and trade_count >= 100:
            flow_weight = 1.0
        elif confidence == "medium" and trade_count >= 30:
            flow_weight = 0.65
        else:
            flow_weight = 0.30
        if pressure.get("one_sided_sample"):
            flow_weight *= 0.25

    # آمار تاریخی یادگیری، وزن الگوهای تکرارشونده را تعدیل می‌کند.
    history = {}
    for record in learning.get("records", []):
        try:
            ret = float(record.get("outcomes", {}).get("3600"))
        except (TypeError, ValueError):
            continue
        for item in record.get("patterns", []):
            name, direction = item.get("name"), item.get("direction")
            if name and direction in ("BUY", "SELL") and math.isfinite(ret):
                bucket = history.setdefault((name, direction), [0, 0])
                bucket[0] += 1
                if (direction == "BUY" and ret > 0) or (direction == "SELL" and ret < 0):
                    bucket[1] += 1

    pattern_delta = 0.0
    for item in patterns or []:
        direction = item.get("direction")
        if direction not in ("BUY", "SELL"):
            continue
        weight = 0.65
        samples, wins = history.get((item.get("name"), direction), (0, 0))
        if samples >= LEARNING_MIN_PATTERN_SAMPLES:
            accuracy = wins / samples
            weight *= max(0.5, min(1.35, 0.5 + accuracy))
        pattern_delta += weight if direction == "BUY" else -weight
    score += max(-2.5, min(2.5, pattern_delta))

    edge_setup = detect_edge_reversal(candles)
    if edge_setup:
        score += 0.85 if edge_setup["direction"] == "BUY" else -0.85
        reasons.append(
            f"{edge_setup['name']} در فاصله {edge_setup['distance_pct']:.2f}٪ "
            f"از سطح {fmt_price(edge_setup['level'])}"
        )

    if flow_valid:
        flow = (float(pressure["buy_pressure"]) - float(pressure["sell_pressure"])) / 25.0
        score += max(-1.5, min(1.5, flow)) * flow_weight
        reasons.append(
            f"قدرت خریدار {pressure['buy_pressure']:.1f}٪ در برابر فروشنده {pressure['sell_pressure']:.1f}٪ "
            f"(وزن اعتبار نمونه: {flow_weight:.2f})"
        )
    else:
        reasons.append("قدرت خریدار/فروشنده: داده معتبر کافی دریافت نشد")

    # حجم فقط با جهت بدنه کندل بسته‌شده رأی می‌دهد.
    if ratio >= 1.5 and candles:
        candle = candles[-1]
        body_move = percent_change(candle["open"], candle["close"])
        volume_vote = max(-1.0, min(1.0, body_move / 2.0))
        score += volume_vote * min(1.0, (ratio - 1.0) / 2.0)
        reasons.append(f"حجم {ratio:.2f} برابر؛ جهت کندل {'صعودی' if body_move > 0 else 'نزولی' if body_move < 0 else 'خنثی'}")
    else:
        reasons.append(f"حجم {ratio:.2f} برابر؛ تأیید حجمی محدود")

    # ایچیموکو در امتیاز دخیل است؛ رویداد آن جداگانه به پیام هشدار تبدیل نمی‌شود.
    if ichimoku:
        event = ichimoku.get("event")
        if event == "cross_up":
            score += 1.0
            reasons.append("تقاطع صعودی تنکان/کیجون")
        elif event == "cross_down":
            score -= 1.0
            reasons.append("تقاطع نزولی تنکان/کیجون")
        else:
            # هم‌جهتی تنکان و کیجون تأیید ضعیف روند است؛ تماس به‌تنهایی سیگنال نیست.
            diff = float(ichimoku.get("tenkan", 0)) - float(ichimoku.get("kijun", 0))
            if diff > 0:
                score += 0.25
            elif diff < 0:
                score -= 0.25

    # پامپ/دامپ و پیش‌هشدارها فقط به امتیاز تصمیم اضافه می‌شوند.
    if pump:
        score += 0.75
    if dump:
        score -= 0.75
    if pre_pump:
        score += 0.35
    if pre_dump:
        score -= 0.35

    # خبرهای مرتبط تازه هم در امتیاز و هم در متن پیام لحاظ می‌شوند.
    news_score = 0
    positive_terms = ("approval", "approved", "partnership", "launch", "adoption", "upgrade", "bullish", "inflow", "etf inflow", "integration", "listing")
    negative_terms = ("hack", "exploit", "lawsuit", "ban", "delist", "outage", "security breach", "bearish", "investigation", "liquidation", "fraud", "lawsuit")
    for item in news_items or []:
        text_value = (item.get("search_text", "") + " " + item.get("title", "") + " " + item.get("summary", "")).lower()
        pos = sum(term in text_value for term in positive_terms)
        neg = sum(term in text_value for term in negative_terms)
        news_score += (1 if pos > neg else -1 if neg > pos else 0)
    if news_items:
        score += max(-1.25, min(1.25, news_score * 0.5))
        reasons.append(f"اخبار مهم مرتبط: {len(news_items)} مورد؛ اثر {'مثبت' if news_score > 0 else 'منفی' if news_score < 0 else 'نامشخص/خنثی'}")
    else:
        reasons.append("خبر مهم مرتبطی در فهرست خبرهای تازه پیدا نشد")

    # رأی نهایی سخت‌گیرانه: فقط وقتی چند عامل مستقل هم‌جهت باشند سیگنال صادر می‌شود.
    confluence = 0
    if edge_setup:
        confluence += 1
    if flow_valid and flow_weight >= MIN_FLOW_WEIGHT_FOR_SIGNAL:
        if (score > 0 and pressure["buy_pressure"] >= 58) or (score < 0 and pressure["sell_pressure"] >= 58):
            confluence += 1
    if ratio >= 1.6:
        confluence += 1
    if ichimoku and ichimoku.get("event") in ("cross_up", "cross_down"):
        confluence += 1
    if pump or dump or pre_pump or pre_dump:
        confluence += 1
    directional_patterns = [
        p for p in (patterns or [])
        if p.get("direction") in ("BUY", "SELL")
    ]
    if len(directional_patterns) >= 2:
        confluence += 1

    raw_decision = "WAIT"
    if score >= SIGNAL_SCORE_THRESHOLD and confluence >= MIN_CONFLUENCE_FACTORS:
        raw_decision = "BUY"
    elif score <= -SIGNAL_SCORE_THRESHOLD and confluence >= MIN_CONFLUENCE_FACTORS:
        raw_decision = "SELL"

    if raw_decision in ("BUY", "SELL"):
        if not flow_valid or flow_weight < MIN_FLOW_WEIGHT_FOR_SIGNAL:
            raw_decision = "WAIT"
            reasons.append("سیگنال به دلیل نمونه معاملات ناکافی لغو شد")
        elif pressure.get("one_sided_sample"):
            raw_decision = "WAIT"
            reasons.append("نمونه یک‌طرفه API — سیگنال جهت‌دار لغو شد تا از ضرر جلوگیری شود")
        elif raw_decision == "BUY" and pressure["buy_pressure"] < 58:
            raw_decision = "WAIT"
            reasons.append("فشار خرید برای تأیید سیگنال خرید کافی نبود")
        elif raw_decision == "SELL" and pressure["sell_pressure"] < 58:
            raw_decision = "WAIT"
            reasons.append("فشار فروش برای تأیید سیگنال فروش کافی نبود")
        buy_pats = [p for p in (patterns or []) if p.get("direction") == "BUY"]
        sell_pats = [p for p in (patterns or []) if p.get("direction") == "SELL"]
        if buy_pats and sell_pats:
            raw_decision = "WAIT"
            reasons.append("تناقض الگوهای صعودی و نزولی — صبر تا رفع ابهام")
        elif raw_decision == "BUY" and flow_valid and pressure["net"] < 0 and pressure["sell_pressure"] >= 60:
            raw_decision = "WAIT"
            reasons.append("تناقض: سیگنال خرید با خروج پول هم‌خوان نیست")
        elif raw_decision == "SELL" and flow_valid and pressure["net"] > 0 and pressure["buy_pressure"] >= 60:
            raw_decision = "WAIT"
            reasons.append("تناقض: سیگنال فروش با ورود پول هم‌خوان نیست")

    decision = raw_decision
    label = {"BUY": "🟢 خرید", "SELL": "🔴 فروش", "WAIT": "⚪ صبر"}[decision]
    confidence_pct = min(95, max(5, 48 + abs(score) * 12 + confluence * 3))
    if decision == "WAIT" and flow_valid and (
        pressure.get("one_sided_sample") or pressure.get("sample_confidence") == "low"
    ):
        confidence_pct = min(confidence_pct, 55)
    pattern_names = [item.get("name", "") for item in (patterns or [])
                     if item.get("name") and item.get("direction") in ("BUY", "SELL")]
    return {
        "direction": decision, "label": label, "score": score,
        "confidence_pct": round(confidence_pct),
        "confluence": confluence,
        "reasons": reasons, "patterns": list(dict.fromkeys(pattern_names))[:6],
        "edge_setup": edge_setup,
    }


def _html_escape(text):
    return html.escape(str(text), quote=False)


def make_combined_message(
    market,
    candles,
    pressure,
    ratio,
    signals,
    ichimoku_info=None,
    news_items=None,
    decision_info=None
):
    """پیام کارت‌مانند شبیه UI تصویر؛ تمیز، خلاصه و مناسب تلگرام."""
    price = candles[-1]["close"]
    tehran_tz = timezone(timedelta(hours=3, minutes=30))
    report_time = datetime.now(tehran_tz)
    name = market["name"]
    day_chg = market.get("day_change", 0.0)
    chg_sign = "+" if day_chg > 0 else ("-" if day_chg < 0 else "")
    chg_icon = "▲" if day_chg > 0 else ("▼" if day_chg < 0 else "●")
    chg_color = "🟢" if day_chg > 0 else ("🔴" if day_chg < 0 else "⚪")

    levels = get_levels(candles, price)
    support = levels["supports"][0] if levels["supports"] else None
    resistance = levels["resistances"][0] if levels["resistances"] else None

    direction = (decision_info or {}).get("direction", "WAIT")
    signal_label = {
        "BUY": "خرید ✅",
        "SELL": "فروش ✅",
        "WAIT": "صبر ⏳",
    }.get(direction, "صبر ⏳")
    signal_emoji = {"BUY": "🟢", "SELL": "🔴", "WAIT": "⚪"}.get(direction, "⚪")

    short_reasons = []
    edge = (decision_info or {}).get("edge_setup")
    dir_now = (decision_info or {}).get("direction", "WAIT")
    if edge and isinstance(edge, dict):
        if dir_now == "WAIT" or edge.get("direction") == dir_now:
            short_reasons.append(edge.get("name", "برگشت از سطح"))
    if dir_now in ("BUY", "SELL"):
        for p in (decision_info or {}).get("patterns", []):
            if isinstance(p, str) and p and p not in short_reasons:
                short_reasons.append(p)
            if len(short_reasons) >= 2:
                break
    if not short_reasons and (decision_info or {}).get("reasons"):
        preferred = [
            r for r in decision_info["reasons"]
            if any(k in r for k in ("تناقض", "لغو", "ناکافی", "یک‌طرفه"))
        ]
        pool = preferred or decision_info["reasons"]
        short_reasons = [r.split("؛")[0][:55] for r in pool[:2]]

    lines = []
    lines.append(f"🤖 <b>نبض کریپتو</b> | <b>{_html_escape(name)}/USDT</b>")
    lines.append(f"<i>{report_time.strftime('%Y-%m-%d  %H:%M')}</i>")
    lines.append("")
    lines.append(f"💰 <b>قیمت:</b>  <code>{fmt_price(price)}</code> USDT")
    lines.append(
        f"{chg_color} <b>تغییر ۲۴س:</b>  {chg_icon} {chg_sign}{abs(day_chg):.2f}٪"
    )
    if ratio >= 0.01:
        lines.append(f"📊 <b>نسبت حجم:</b>  {ratio:.1f}x")
    lines.append("")

    if support is not None or resistance is not None:
        s_txt = fmt_price(support) if support is not None else "—"
        r_txt = fmt_price(resistance) if resistance is not None else "—"
        lines.append(f"🛡 <b>حمایت:</b>  <code>{s_txt}</code>")
        lines.append(f"🏁 <b>مقاومت:</b>  <code>{r_txt}</code>")
        lines.append("")

    lines.append(f"{signal_emoji} <b>سیگنال معاملاتی: {signal_label}</b>")
    conf = (decision_info or {}).get("confidence_pct")
    if conf is not None:
        lines.append(f"📈 اطمینان الگوریتم: {conf}٪")
    if short_reasons:
        for r in short_reasons[:3]:
            lines.append(f"  ✓ {_html_escape(r)}")
    lines.append("")

    if is_valid_pressure(pressure):
        bp = float(pressure["buy_pressure"])
        sp = float(pressure["sell_pressure"])
        buy_blocks = max(0, min(12, round(bp / 8.33)))
        sell_blocks = 12 - buy_blocks
        bar = "🟩" * buy_blocks + "🟥" * sell_blocks
        buy_usdt = round(float(pressure["buy"]))
        sell_usdt = round(float(pressure["sell"]))
        net_usdt = buy_usdt - sell_usdt
        rate_rial = get_arzdigital_usdt_rate_rial()

        lines.append("<b>⚖️ قدرت خرید و فروش</b>")
        lines.append(f"🟢 خریداران {bp:.0f}٪          🔴 فروشندگان {sp:.0f}٪")
        lines.append(bar)
        if rate_rial and rate_rial > 0:
            lines.append(
                f"🟢 ورود پول: <code>{buy_usdt:,.0f}</code> تتر  |  "
                f"<code>{(buy_usdt * rate_rial / 10) / 1_000_000:,.0f}</code> میلیون تومان"
            )
            lines.append(
                f"🔴 خروج پول: <code>{sell_usdt:,.0f}</code> تتر  |  "
                f"<code>{(sell_usdt * rate_rial / 10) / 1_000_000:,.0f}</code> میلیون تومان"
            )
            net_sign = "+" if net_usdt > 0 else ("-" if net_usdt < 0 else "")
            net_m = (net_usdt * rate_rial / 10) / 1_000_000
            lines.append(
                f"🔵 خالص: <code>{net_sign}{abs(net_usdt):,.0f}</code> تتر  |  "
                f"<code>{net_m:+,.0f}</code> میلیون تومان"
            )
        else:
            net_sign = "+" if net_usdt > 0 else ("-" if net_usdt < 0 else "")
            lines.append(f"🟢 ورود پول: <code>{buy_usdt:,.0f}</code> تتر")
            lines.append(f"🔴 خروج پول: <code>{sell_usdt:,.0f}</code> تتر")
            lines.append(f"🔵 خالص: <code>{net_sign}{abs(net_usdt):,.0f}</code> تتر")
        if pressure.get("one_sided_sample"):
            lines.append("⚠️ نمونه یک‌طرفه API — به فشار خرید/فروش اعتماد کامل نکنید")
        lines.append(
            f"<i>نمونه {pressure.get('trade_count', 0)} معامله API — لزوماً کل بازار نیست</i>"
        )
        lines.append("")
    else:
        lines.append(
            f"⚖️ قدرت خرید/فروش: داده ناکافی (کمتر از {MIN_VALID_TRADES} معامله)"
        )
        lines.append("")

    if decision_info and decision_info.get("trade_levels") and direction in ("BUY", "SELL"):
        level_text = format_swing_levels(
            decision_info["trade_levels"], price, direction
        )
        if level_text:
            lines.append("<b>📐 مدیریت معامله</b>")
            for row in level_text.split("\n"):
                lines.append(row)
            lines.append("")

    if direction == "BUY":
        status = "بازار در وضعیت صعودی قرار دارد 🟢"
    elif direction == "SELL":
        status = "بازار در وضعیت نزولی قرار دارد 🔴"
    else:
        status = "بازار بدون سیگنال قطعی — صبر توصیه می‌شود ⚪"
    lines.append(f"📌 {status}")

    if ichimoku_info and isinstance(ichimoku_info, dict) and ichimoku_info.get("event"):
        event = ichimoku_info.get("event")
        ichi_map = {
            "cross_up": "[ایچیموکو] تقاطع / مماس رو به بالا 🟢",
            "cross_down": "[ایچیموکو] تقاطع / مماس رو به پایین 🔴",
            "touch": "[ایچیموکو] تماس تنکان و کیجون",
            "overlap": "[ایچیموکو] هم‌پوشانی تنکان و کیجون",
        }
        lines.append("")
        lines.append("<b>☁️ هشدار ایچیموکو</b>")
        lines.append(f"  • {_html_escape(ichi_map.get(event, '[ایچیموکو] تغییر وضعیت'))}")

    if news_items:
        lines.append("")
        lines.append("<b>📰 هشدار اخبار مرتبط</b>")
        for item in news_items[:2]:
            lines.append(f"  [خبر] {_html_escape(item.get('title', '')[:120])}")

    if signals:
        lines.append("")
        lines.append("<b>⚠️ هشدارها (بر اساس عامل)</b>")
        for s in signals[:6]:
            s_text = str(s)
            if "پامپ" in s_text:
                tag = "[پامپ]"
            elif "دامپ" in s_text:
                tag = "[دامپ]"
            elif "حمایت" in s_text or "کف" in s_text:
                tag = "[حمایت/کف]"
            elif "مقاومت" in s_text or "سقف" in s_text:
                tag = "[مقاومت/سقف]"
            elif "حجم" in s_text:
                tag = "[حجم]"
            elif "خرید" in s_text:
                tag = "[خریدار]"
            elif "فروش" in s_text:
                tag = "[فروشنده]"
            else:
                tag = "[سایر]"
            lines.append(f"  {tag} {_html_escape(s_text)}")

    return "\n".join(line for line in lines if line is not None)


# ==========================================
# موتور تحلیل نموداری و یادگیری؛ خروجی آن در تصمیم نهایی استفاده می‌شود
# ==========================================

LEARNING_HORIZONS = (900, 3600, 14400, 86400)  # 15m, 1h, 4h, 24h
LEARNING_MAX_RECORDS = 3000
LEARNING_MIN_PATTERN_SAMPLES = 20


def detect_candlestick_patterns(candles):
    """تشخیص الگوهای کندلی از کندل‌های بسته‌شده برای امتیاز تصمیم."""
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



def _linear_slope(points):
    """شیب خط رگرسیون ساده برای نقاط (index, price)."""
    if len(points) < 2:
        return 0.0
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    xm = sum(xs) / len(xs)
    ym = sum(ys) / len(ys)
    denom = sum((x - xm) ** 2 for x in xs)
    return sum((x - xm) * (y - ym) for x, y in zip(xs, ys)) / denom if denom else 0.0


def detect_channel_structure(candles, lookback=90):
    """
    تشخیص کانال با چند پیوت تأییدشده؛ فقط وقتی قیمت به مرز کانال نزدیک
    و کندل بسته‌شده نشانه برگشت داشته باشد، جهت معاملاتی می‌دهد.
    """
    if len(candles) < 30:
        return []
    recent = candles[-lookback:]
    highs, lows = [], []
    for i in range(2, len(recent) - 2):
        c = recent[i]
        neighbours = recent[i-2:i] + recent[i+1:i+3]
        if all(c["high"] >= x["high"] for x in neighbours):
            highs.append((i, float(c["high"])))
        if all(c["low"] <= x["low"] for x in neighbours):
            lows.append((i, float(c["low"])))
    if len(highs) < 3 or len(lows) < 3:
        return []

    hp, lp = highs[-4:], lows[-4:]
    hs, ls = _linear_slope(hp), _linear_slope(lp)
    price = float(recent[-1]["close"])
    idx = len(recent) - 1
    hline = sum(y - hs*x for x, y in hp) / len(hp) + hs*idx
    lline = sum(y - ls*x for x, y in lp) / len(lp) + ls*idx
    width = hline - lline
    if width <= 0 or price <= 0:
        return []

    # کانال فقط وقتی معتبر است که دو مرز هم‌جهت و شیب نسبی نزدیک باشند.
    avg_price = max(price, 1e-12)
    parallel = abs(hs - ls) / avg_price <= 0.0008
    same_direction = hs * ls > 0
    if not (parallel and same_direction):
        return []

    current = recent[-1]
    near_low = (price - lline) / avg_price <= 0.0045
    near_high = (hline - price) / avg_price <= 0.0045
    bullish_reversal = current["close"] > current["open"] and current["close"] > recent[-2]["close"]
    bearish_reversal = current["close"] < current["open"] and current["close"] < recent[-2]["close"]

    if hs > 0:
        name = "کانال صعودی"
    else:
        name = "کانال نزولی"

    result = [(name, "NEUTRAL")]
    if near_low and bullish_reversal:
        result.append(("برگشت تأییدشده از کف " + name, "BUY"))
    if near_high and bearish_reversal:
        result.append(("برگشت تأییدشده از سقف " + name, "SELL"))
    return result


def detect_rsi_divergence(candles, lookback=70, period=14):
    """واگرایی ساده RSI روی دو پیوت اخیر؛ به‌تنهایی سیگنال قطعی نیست."""
    if len(candles) < period + 18:
        return []
    recent = candles[-lookback:]
    closes = [float(c["close"]) for c in recent]
    rsi_values = [None] * len(closes)
    for i in range(period, len(closes)):
        changes = [closes[j] - closes[j-1] for j in range(i-period+1, i+1)]
        gains = sum(max(v, 0.0) for v in changes) / period
        losses = sum(max(-v, 0.0) for v in changes) / period
        rsi_values[i] = 50.0 if gains == losses == 0 else (
            100.0 if losses == 0 else 100.0 - 100.0 / (1.0 + gains / losses)
        )

    lows, highs = [], []
    for i in range(2, len(recent)-2):
        c = recent[i]
        neighbours = recent[i-2:i] + recent[i+1:i+3]
        if all(c["low"] <= x["low"] for x in neighbours) and rsi_values[i] is not None:
            lows.append((i, float(c["low"]), rsi_values[i]))
        if all(c["high"] >= x["high"] for x in neighbours) and rsi_values[i] is not None:
            highs.append((i, float(c["high"]), rsi_values[i]))

    found = []
    if len(lows) >= 2:
        a, b = lows[-2:]
        if b[0] - a[0] >= 4 and b[1] < a[1] * 0.997 and b[2] > a[2] + 3:
            found.append(("واگرایی مثبت RSI", "BUY"))
    if len(highs) >= 2:
        a, b = highs[-2:]
        if b[0] - a[0] >= 4 and b[1] > a[1] * 1.003 and b[2] < a[2] - 3:
            found.append(("واگرایی منفی RSI", "SELL"))
    return found


def detect_chart_patterns(candles):
    """تشخیص هندسی الگوهای نموداری روی کندل‌های بسته‌شده."""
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
            # مثلث‌ها، کنج‌ها و کانال‌ها با شیب دو مرز از هم تفکیک می‌شوند.
            if abs(dh) <= 0.012 and dl > 0.012:
                found.append(('مثلث صعودی', 'BUY'))
            elif dh < -0.012 and abs(dl) <= 0.012:
                found.append(('مثلث نزولی', 'SELL'))
            elif dh < -0.008 and dl > 0.008:
                found.append(('مثلث متقارن', 'NEUTRAL'))
            elif dh > 0.008 and dl > 0.008:
                if dh < dl * 0.65:
                    found.append(('کنج صعودی', 'SELL'))
                elif abs(dh - dl) < 0.025:
                    found.append(('کانال صعودی', 'BUY'))
            elif dh < -0.008 and dl < -0.008:
                if abs(dh) > abs(dl) * 1.5:
                    found.append(('کنج نزولی', 'BUY'))
                elif abs(dh - dl) < 0.025:
                    found.append(('کانال نزولی', 'SELL'))

    # پرچم‌ها: حرکت تند قبلی و اصلاح کم‌دامنه مخالف
    if len(recent) >= 24:
        impulse = percent_change(recent[-24]['close'], recent[-9]['close'])
        flag = percent_change(recent[-9]['close'], recent[-1]['close'])
        hi = max(x['high'] for x in recent[-8:])
        lo = min(x['low'] for x in recent[-8:])
        width = percent_change(lo, hi)
        consolidation = recent[-8:]
        contracting = (
            max(x['high'] for x in consolidation[:4]) > max(x['high'] for x in consolidation[4:])
            and min(x['low'] for x in consolidation[:4]) < min(x['low'] for x in consolidation[4:])
        )
        if impulse >= 4 and -3.5 <= flag <= 0.5 and width <= 5:
            found.append(('پرچم صعودی', 'BUY'))
            if contracting:
                found.append(('پنانت صعودی', 'BUY'))
        elif impulse <= -4 and -0.5 <= flag <= 3.5 and width <= 5:
            found.append(('پرچم نزولی', 'SELL'))
            if contracting:
                found.append(('پنانت نزولی', 'SELL'))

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

    # الگوهای کندلی نیز به‌عنوان ورودی امتیاز تصمیم ثبت می‌شوند.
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

    # ساختار کانال و واگرایی RSI به‌عنوان تأییدهای مستقل اضافه می‌شوند.
    found.extend(detect_channel_structure(candles))
    found.extend(detect_rsi_divergence(candles))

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
    """تشخیص کاهش عمق اصلاح‌ها برای امتیازدهی روند."""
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
    # این ویژگی نیز همراه سایر الگوها در امتیاز تصمیم دخالت می‌کند.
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


def scan_market(market, state, news_items=None):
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

    # Keep existing support/resistance proximity alerts unchanged.
    for pivot_alert in get_pivot_proximity_alerts(candles, price, ratio):
        key = symbol + pivot_alert["key_suffix"]
        if now - state.get(key, 0) >= PIVOT_ALERT_GAP:
            messages.append(pivot_alert["message"])
            state_updates.append((key, now))

    pressure = trade_pressure(symbol)
    chart_patterns, learning_data = update_learning_engine(
        symbol, candles, ratio, pressure, state
    )

    # These detectors are inputs to the single decision, not standalone Telegram alerts.
    ichimoku = detect_ichimoku_touch(candles)
    pump = detect_pump(candles, ratio, pressure)
    dump = detect_dump(candles, ratio, pressure)
    pre_pump = detect_pre_pump(candles, pressure, ratio)
    pre_dump = detect_pre_dump(candles, pressure, ratio)

    # هشدارهای پیش‌نگر جدا از سیگنال خرید/فروش قطعی نگه داشته می‌شوند.
    for event_name, event_data, text_value in (
        ("PRE_PUMP", pre_pump,
         f"🟡 پیش‌هشدار پامپ (قبل از وقوع) | اطمینان: {pre_pump.get('confidence', 0)}٪ | حجم: {ratio:.2f}x | عامل: انباشت خریدار" if pre_pump else ""),
        ("PRE_DUMP", pre_dump,
         f"🟠 پیش‌هشدار دامپ (قبل از وقوع) | اطمینان: {pre_dump.get('confidence', 0)}٪ | حجم: {ratio:.2f}x | عامل: توزیع فروشنده" if pre_dump else ""),
        ("PUMP", pump,
         f"🚀 پامپ تأییدشده | رشد: {pump.get('gain_pct', 0):.2f}٪ | شدت: {pump.get('severity', '')} | عامل: حرکت صعودی قیمت+حجم" if pump else ""),
        ("DUMP", dump,
         f"🧨 دامپ تأییدشده | افت: {dump.get('drop_pct', 0):.2f}٪ | شدت: {dump.get('severity', '')} | عامل: حرکت نزولی قیمت+حجم" if dump else ""),
    ):
        if event_data:
            gap = MIN_PRE_GAP if event_name.startswith("PRE_") else MIN_PUMP_DUMP_GAP
            key = symbol + "_" + event_name
            if now - state.get(key, 0) >= gap:
                messages.append(text_value)
                state_updates.append((key, now))

    # Keep the existing swing calculation as an additional technical input.
    swing = get_swing_signal(candles) if ratio >= 0.3 else None
    if swing and is_valid_pressure(pressure):
        if swing["direction"] == "BUY" and (pressure["buy_pressure"] < 55 or pressure["net"] <= 0):
            swing = None
        elif swing["direction"] == "SELL" and (pressure["sell_pressure"] < 55 or pressure["net"] >= 0):
            swing = None
    if swing:
        chart_patterns = list(chart_patterns or []) + [{
            "name": "سیگنال سقف/کف نوسانی", "direction": swing["direction"]
        }]

    # Descriptive suspicious-volume alert remains separate; it does not set direction alone.
    sus_vol = detect_suspicious_volume(candles, pressure, ratio)
    if sus_vol:
        key = symbol + "_SUSVOL"
        if now - state.get(key, 0) >= MIN_SUSPICIOUS_GAP:
            messages.append(
                f"⚠️ جهش حجم معاملات: {sus_vol['side']} "
                f"| سطح: {sus_vol['level']} | نسبت حجم: {ratio:.2f} برابر"
            )
            state_updates.append((key, now))

    relevant_news, news_state_updates = get_relevant_news(
        market, news_items or [], state
    )
    decision = calculate_trade_decision(
        candles, pressure, ratio, chart_patterns, ichimoku,
        pump, dump, pre_pump, pre_dump, relevant_news, learning_data
    )

    # حد ضرر و اهداف فقط در صورت وجود ساختار پیوت معتبر و نسبت سود به زیان کافی درج می‌شوند.
    if decision["direction"] == "BUY":
        candidate = get_levels(candles, price)["supports"]
        swing_price = candidate[0] if candidate else None
    elif decision["direction"] == "SELL":
        candidate = get_levels(candles, price)["resistances"]
        swing_price = candidate[0] if candidate else None
    else:
        swing_price = None
    if swing_price is not None:
        trade_levels = calculate_targets_and_stop(
            candles, price, decision["direction"], swing_price
        )
        if trade_levels:
            decision["trade_levels"] = trade_levels

    # فقط در این حالات پیام ارسال می‌شود تا اسپم و سیگنال ضعیف کم شود:
    # ۱) سیگنال جهت‌دار (BUY/SELL)
    # ۲) هشدار مهم پامپ/دامپ/پیوت/حجم مشکوک
    # ۳) خبر مرتبط + حداقل یک عامل تکنیکال قابل توجه
    has_directional = decision["direction"] in ("BUY", "SELL")
    has_strong_alert = bool(messages)
    has_useful_news = bool(relevant_news) and (
        has_directional or ratio >= 1.5 or is_valid_pressure(pressure)
    )
    if not (has_directional or has_strong_alert or has_useful_news):
        return

    # جلوگیری از تکرار سیگنال جهت‌دار در بازه کوتاه
    if has_directional:
        sig_key = symbol + "_SIGNAL_" + decision["direction"]
        if now - state.get(sig_key, 0) < MIN_SIGNAL_GAP:
            if not has_strong_alert:
                return
        else:
            state_updates.append((sig_key, now))

    message = make_combined_message(
        market, candles, pressure, ratio, messages,
        ichimoku_info=ichimoku, news_items=relevant_news,
        decision_info=decision
    )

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
    logging.info("اسکنر آغاز به کار کرد.")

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
                scan_market(market, state, news_items)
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

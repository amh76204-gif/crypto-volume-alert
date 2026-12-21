
import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

BASE = "https://api.bytick.com"
RATE_BASE = "https://nerkhara.com/api/v1/latest/"
STATE_FILE = "state.json"
IRAN = ZoneInfo("Asia/Tehran")


def now():
    return datetime.now(IRAN)


def get_json(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(req, timeout=25) as response:
        data = json.loads(response.read())

    if "retCode" in data and data["retCode"] != 0:
        raise Exception(data.get("retMsg", "API error"))

    return data


def send(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    req = urllib.request.Request(url, data=data)

    with urllib.request.urlopen(req, timeout=25) as response:
        response.read()


def load_state():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except Exception:
        state = {}

    state.setdefault("crypto_sent", {})
    state.setdefault("macro_last", {})
    state.setdefault("macro_last_run", 0)

    return state


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def iran_time():
    return now().strftime("%Y/%m/%d - %H:%M:%S")


# =================================
# بخش اول: ارزهای دیجیتال
# =================================

def scan_crypto(state):
    print("Starting crypto scan")

    data = get_json(
        BASE + "/v5/market/tickers?category=spot"
    )

    tickers = [
        item for item in data["result"]["list"]
        if item["symbol"].endswith("USDT")
    ]

    tickers.sort(
        key=lambda item: float(item.get("turnover24h", 0)),
        reverse=True
    )

    print("USDT pairs found:", len(tickers))

    for coin in tickers[:40]:
        symbol = coin["symbol"]

        try:
            kline_url = BASE + "/v5/market/kline?" + urllib.parse.urlencode({
                "category": "spot",
                "symbol": symbol,
                "interval": "5",
                "limit": "22"
            })

            candles = get_json(kline_url)["result"]["list"]

            if len(candles) < 22:
                continue

            # آخرین کندل کامل پنج دقیقه‌ای
            current = candles[1]
            previous = candles[2:22]

            volume = float(current[6])

            average = sum(
                float(candle[6]) for candle in previous
            ) / 20

            if average <= 0:
                continue

            ratio = volume / average

            open_price = float(current[1])
            close_price = float(current[4])

            if open_price <= 0:
                continue

            change = (close_price / open_price - 1) * 100

            # دو شرط مستقل هشدار
            suspicious = ratio >= 4 and volume >= 50000
            volatility = abs(change) >= 3

            if not suspicious and not volatility:
                continue

            candle_id = str(current[0])

            # جلوگیری از هشدار تکراری
            if state["crypto_sent"].get(symbol) == candle_id:
                continue

            # سهم ارزش خرید و فروش ۶۰ معامله اخیر
            buy_value = 0.0
            sell_value = 0.0

            try:
                trade_url = BASE + "/v5/market/recent-trade?" + urllib.parse.urlencode({
                    "category": "spot",
                    "symbol": symbol,
                    "limit": "60"
                })

                trades = get_json(trade_url)["result"]["list"]

                for trade in trades:
                    value = (
                        float(trade["price"]) *
                        float(trade["size"])
                    )

                    if trade["side"] == "Buy":
                        buy_value += value
                    elif trade["side"] == "Sell":
                        sell_value += value

                total = buy_value + sell_value

                if total > 0:
                    buy_pct = buy_value / total * 100
                    sell_pct = sell_value / total * 100

                    buyer = f"{buy_pct:.1f}%"
                    seller = f"{sell_pct:.1f}%"
                else:
                    buy_pct = 0
                    sell_pct = 0
                    buyer = "نامشخص"
                    seller = "نامشخص"

            except Exception as error:
                print("Trade error:", symbol, error)

                buy_pct = 0
                sell_pct = 0
                buyer = "نامشخص"
                seller = "نامشخص"

            # سیگنال الگوریتمی
            if change >= 3 and buy_pct >= 60:
                signal = "🟢 خرید"
            elif change <= -3 and sell_pct >= 60:
                signal = "🔴 فروش"
            else:
                signal = "🟡 صبر"

            suspicious_text = (
                "🟢 بله" if suspicious else "🔴 خیر"
            )

            volatility_text = (
                "🟢 بله" if volatility else "🔴 خیر"
            )

            direction = (
                "صعودی" if change > 0
                else "نزولی" if change < 0
                else "بدون تغییر"
            )

            message = (
                f"🚨 هشدار بازار: {symbol}\n\n"
                "⚠️ مسئولیت خرید و فروش بر عهده معامله‌گر است.\n\n"
                f"حجم مشکوک: {suspicious_text}\n"
                f"نوسان ۳٪ یا بیشتر: {volatility_text}\n\n"
                f"حجم ۵ دقیقه: ${volume:,.0f}\n"
                f"میانگین حجم: ${average:,.0f}\n"
                f"ضریب حجم: {ratio:.1f} برابر\n"
                f"تغییر قیمت: {change:+.2f}% ({direction})\n\n"
                f"🟢 خریداران: {buyer}\n"
                f"🔴 فروشندگان: {seller}\n\n"
                f"📌 سیگنال: {signal}\n"
                "درصد خرید و فروش بر اساس ارزش ۶۰ معامله اخیر است.\n"
                "صرافی: Bybit\n"
                f"📅 {iran_time()}"
            )

            send(message)

            state["crypto_sent"][symbol] = candle_id
            save_state(state)

            print("Alert sent:", symbol)
            time.sleep(1)

        except Exception as error:
            print("Crypto error:", symbol, error)


# =================================
# بخش دوم: دلار، طلا و نفت
# =================================

def scan_macro(state):
    print("Starting dollar, gold and oil scan")

    assets = [
        ("usd", "💵 دلار آزاد ایران"),
        ("gold-18k", "🪙 طلای ۱۸ عیار"),
        ("brent", "🛢️ نفت خام برنت")
    ]

    for asset_id, name in assets:
        try:
            data = get_json(
                RATE_BASE + asset_id + ".json"
            )

            item = data["item"]

            price = float(item["price"])
            unit = item.get("unit", "")
            updated = item.get("updated_utc", "نامشخص")
            stale = item.get("stale", False)

            if stale:
                print(asset_id, "Stale price; skipped")
                continue

            previous = state["macro_last"].get(asset_id)

            # بار اول فقط قیمت پایه ذخیره می‌شود
            if previous is None:
                state["macro_last"][asset_id] = {
                    "price": price,
                    "time": time.time()
                }
                save_state(state)
                print(asset_id, "Base price saved")
                continue

            old_price = float(previous["price"])

            if old_price <= 0:
                continue

            change = (price / old_price - 1) * 100

            if change > 0:
                signal = "🟢 خرید"
            elif change < 0:
                signal = "🔴 فروش"
            else:
                signal = "🟡 صبر"

            if unit == "IRT":
                price_text = f"{price:,.0f} تومان"
            else:
                price_text = f"${price:,.2f}"

            message = (
                f"🌍 وضعیت بازار: {name}\n\n"
                "⚠️ مسئولیت خرید و فروش بر عهده معامله‌گر است.\n\n"
                f"قیمت فعلی: {price_text}\n"
                f"تغییر از بررسی قبلی: {change:+.3f}%\n"
                "حجم معاملات: نامشخص\n\n"
                f"📌 سیگنال روند قیمت: {signal}\n\n"
                f"زمان ثبت منبع: {updated} UTC\n"
                f"📅 زمان ایران: {iran_time()}\n\n"
                "منبع قیمت: نرخ‌آرا\n"
                "https://nerkhara.com/"
            )

            send(message)

            state["macro_last"][asset_id] = {
                "price": price,
                "time": time.time()
            }

            save_state(state)

            print("Macro alert sent:", asset_id)
            time.sleep(1)

        except Exception as error:
            print("Macro error:", asset_id, error)


# =================================
# اجرای برنامه
# =================================

state = load_state()

try:
    scan_crypto(state)
except Exception as error:
    print("Crypto scan failed:", error)


# بررسی دلار، طلا و نفت هر ۱۵ دقیقه

last_run = float(state.get("macro_last_run", 0))

if time.time() - last_run >= 900:
    state["macro_last_run"] = time.time()
    save_state(state)

    try:
        scan_macro(state)
    except Exception as error:
        print("Macro scan failed:", error)


save_state(state)

print("Scanner finished")

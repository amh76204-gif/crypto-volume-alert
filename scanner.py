
import os
import json
import time
import urllib.request
import urllib.parse

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

BASE = "https://apiv2.nobitex.ir"
STATE_FILE = "state.json"
HEADERS = {"User-Agent": "TraderBot/CryptoVolumeAlert-1.0"}

def get_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read())

def send(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=20) as r:
        result = json.loads(r.read())
    if not result.get("ok"):
        raise RuntimeError("Telegram send failed")

try:
    with open(STATE_FILE) as f:
        sent = json.load(f)
except (OSError, ValueError):
    sent = {}

try:
    stats = get_json(BASE + "/market/stats")
    markets = stats.get("stats", stats)

    if not isinstance(markets, dict):
        raise RuntimeError("Unexpected market stats response")

    checked = 0
    alerts = 0

    for symbol, info in markets.items():
        if not isinstance(info, dict):
            continue

        if not (symbol.endswith("IRT") or symbol.endswith("USDT")):
            continue

        try:
            params = urllib.parse.urlencode({
                "symbol": symbol,
                "resolution": "5",
                "to": str(int(time.time())),
                "countback": "22"
            })
            url = BASE + "/market/udf/history?" + params
            candles = get_json(url)

            if candles.get("s") != "ok":
                continue

            volumes = candles.get("v", [])
            times = candles.get("t", [])
            closes = candles.get("c", [])

            if len(volumes) < 21 or len(times) < 21:
                continue

            # Latest candle may still be forming.
            # Compare the last completed candle with 20 prior candles.
            volume = float(volumes[-2])
            previous = [float(x) for x in volumes[-22:-2]]

            if len(previous) != 20:
                continue

            average = sum(previous) / 20
            if average <= 0:
                continue

            ratio = volume / average
            candle_id = str(times[-2])
            checked += 1

            if ratio < 4 or sent.get(symbol) == candle_id:
                continue

            price_change = 0.0
            if len(closes) >= 2 and len(closes) >= 3:
                old_price = float(closes[-3])
                new_price = float(closes[-2])
                if old_price:
                    price_change = (new_price / old_price - 1) * 100

            message = (
                "⚠️ حجم معاملات غیرعادی نوبیتکس\n\n"
                f"بازار: {symbol}\n"
                f"حجم کندل ۵ دقیقه: {volume:,.4g}\n"
                f"میانگین ۲۰ کندل: {average:,.4g}\n"
                f"افزایش حجم: {ratio:.1f} برابر\n"
                f"تغییر قیمت: {price_change:+.2f}%\n"
                "صرافی: Nobitex\n"
                "زمان: UTC\n\n"
                "این هشدار به‌تنهایی نشانه قطعی دستکاری بازار نیست."
            )

            send(message)
            sent[symbol] = candle_id
            alerts += 1
            time.sleep(0.5)

        except Exception as e:
            print("Market error:", symbol, str(e))

    print("Markets checked:", checked)
    print("Alerts sent:", alerts)

except Exception as e:
    print("Scanner error:", str(e))
    raise

with open(STATE_FILE, "w") as f:
    json.dump(sent, f)
    send("✅ پیام آزمایشی ربات کریپتو")
print("Test message sent")

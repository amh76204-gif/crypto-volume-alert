import os
import json
import time
import urllib.request
import urllib.parse

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

BASE = "https://api.binance.com"
STATE_FILE = "state.json"

def get_json(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())

def send(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": text
    }).encode()
    req = urllib.request.Request(url, data=data)
    urllib.request.urlopen(req, timeout=20).read()

try:
    with open(STATE_FILE) as f:
        sent = json.load(f)
except:
    sent = {}

tickers = get_json(BASE + "/api/v3/ticker/24hr")
tickers = [
    x for x in tickers
    if x["symbol"].endswith("USDT")
]
tickers.sort(
    key=lambda x: float(x["quoteVolume"]),
    reverse=True
)

for coin in tickers[:40]:
    symbol = coin["symbol"]

    try:
        candles = get_json(
            BASE + "/api/v3/klines?symbol=" +
            symbol + "&interval=5m&limit=22"
        )

        current = candles[-2]
        previous = candles[1:-2]

        volume = float(current[7])
        average = sum(float(c[7]) for c in previous) / len(previous)

        if average <= 0:
            continue

        ratio = volume / average
        candle_id = str(current[0])

        if ratio >= 4 and volume >= 50000:
            if sent.get(symbol) == candle_id:
                continue

            change = (
                float(current[4]) / float(current[1]) - 1
            ) * 100

            message = (
                "⚠️ حجم معاملات غیرعادی\n\n"
                f"ارز: {symbol}\n"
                f"حجم کندل ۵ دقیقه: ${volume:,.0f}\n"
                f"میانگین حجم: ${average:,.0f}\n"
                f"افزایش حجم: {ratio:.1f} برابر\n"
                f"تغییر قیمت: {change:+.2f}%\n"
                "صرافی: Binance\n"
                "زمان: UTC\n\n"
                "این هشدار نشانه قطعی دستکاری بازار نیست."
            )

            send(message)
            sent[symbol] = candle_id
            time.sleep(1)

    except Exception as e:
        print(symbol, e)

with open(STATE_FILE, "w") as f:
    json.dump(sent, f)

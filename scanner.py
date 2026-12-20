
import os
import json
import time
import urllib.request
import urllib.parse

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

BASE = "https://api.bybit.com"
STATE_FILE = "state.json"

def get_json(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())

def send(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()
    req = urllib.request.Request(url, data=data)
    urllib.request.urlopen(req, timeout=20).read()

try:
    with open(STATE_FILE) as f:
        sent = json.load(f)
except:
    sent = {}

try:
    data = get_json(
        BASE + "/v5/market/tickers?category=spot"
    )
    tickers = data["result"]["list"]
    tickers = [
        x for x in tickers
        if x["symbol"].endswith("USDT")
    ]
    tickers.sort(
        key=lambda x: float(x["turnover24h"]),
        reverse=True
    )

    for coin in tickers[:40]:
        symbol = coin["symbol"]

        try:
            url = (
                BASE + "/v5/market/kline?"
                + urllib.parse.urlencode({
                    "category": "spot",
                    "symbol": symbol,
                    "interval": "5",
                    "limit": "22"
                })
            )

            candles = get_json(url)["result"]["list"]

            current = candles[1]
            previous = candles[2:22]

            volume = float(current[6])
            average = sum(
                float(c[6]) for c in previous
            ) / len(previous)

            if average <= 0:
                continue

            ratio = volume / average
            candle_id = str(current[0])

            if ratio >= 4 and volume >= 50000:
                if sent.get(symbol) == candle_id:
                    continue

                change = (
                    float(current[4]) /
                    float(current[1]) - 1
                ) * 100

                message = (
                    "⚠️ حجم معاملات غیرعادی\n\n"
                    f"ارز: {symbol}\n"
                    f"حجم کندل ۵ دقیقه: ${volume:,.0f}\n"
                    f"میانگین حجم: ${average:,.0f}\n"
                    f"افزایش حجم: {ratio:.1f} برابر\n"
                    f"تغییر قیمت: {change:+.2f}%\n"
                    "صرافی: Bybit\n"
                    "زمان: UTC\n\n"
                    "این هشدار نشانه قطعی دستکاری بازار نیست."
                )

                send(message)
                sent[symbol] = candle_id
                time.sleep(1)

        except Exception as e:
            print(symbol, e)

except Exception as e:
    print("Scanner error:", e)

with open(STATE_FILE, "w") as f:
    json.dump(sent, f)

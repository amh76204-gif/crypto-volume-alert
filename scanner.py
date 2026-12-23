
import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

NOBITEX = "https://apiv2.nobitex.ir"
RATE_BASE = "https://nerkhara.com/api/v1/latest/"
STATE_FILE = "state.json"

VOLUME_USD_MIN = 50000
VOLUME_MULTIPLIER = 4
PRICE_CHANGE_LIMIT = 3
TOP_MARKETS = 20

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

IRAN = ZoneInfo("Asia/Tehran")


def get_json(url):
    print(f"Requesting: {url}")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def send(message):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message
    }).encode()

    req = urllib.request.Request(url, data=payload)
    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError("Telegram rejected message")


def iran_time():
    return datetime.now(IRAN).strftime("%Y/%m/%d - %H:%M:%S")


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def scan_crypto(state):
    print("Starting Nobitex crypto scan")

    stats_data = get_json(
        NOBITEX + "/market/stats"
    )

    if stats_data.get("status") != "ok":
        raise RuntimeError("Nobitex market stats unavailable")

    markets = stats_data.get("stats", {})

    usdt = markets.get("usdt-rls")
    if not usdt:
        raise RuntimeError("USDT/RLS price not found")

    usdt_price = float(usdt["latest"])
    if usdt_price <= 0:
        raise RuntimeError("Invalid USDT price")

    # 50,000 USD converted to Rials
    min_turnover = VOLUME_USD_MIN * usdt_price

    candidates = []
    for pair, item in markets.items():
        if not (pair.endswith("-rls") or pair.endswith("-usdt")):
            continue
        try:
            volume = float(item.get("volumeDst", 0))
            price = float(item.get("latest", 0))
            if volume > 0 and price > 0:
                candidates.append((volume, pair, item))
        except (TypeError, ValueError):
            continue

    candidates.sort(reverse=True, key=lambda x: x[0])

    print(f"Checking {len(candidates)} Nobitex markets")

    for _, pair, item in candidates:
        coin = pair.split("-")[0].upper()
        quote = pair.split("-")[1].upper()
        symbol = coin + ("IRT" if quote == "RLS" else "USDT")
        min_turnover = VOLUME_USD_MIN * usdt_price if quote == "RLS" else VOLUME_USD_MIN
        try:
            now = int(time.time())

            # Request 22 five-minute candles.
            query = urllib.parse.urlencode({
                "symbol": symbol,
                "resolution": "5",
                "to": now,
                "countback": 22
            })

            candles = get_json(
                NOBITEX + "/market/udf/history?" + query
            )

            if candles.get("s") != "ok":
                print(f"No candle data for {symbol}")
                continue

            times = candles.get("t", [])
            opens = candles.get("o", [])
            closes = candles.get("c", [])
            volumes = candles.get("v", [])

            if min(len(times), len(opens), len(closes), len(volumes)) < 22:
                print(f"Not enough candles for {symbol}")
                continue

            # UDF candles are chronological.
            # Exclude the newest possibly incomplete candle.
            completed = list(range(len(times) - 1))
            if len(completed) < 21:
                continue

            current_index = completed[-1]
            previous_indices = completed[-21:-1]

            open_price = float(opens[current_index])
            close_price = float(closes[current_index])
            current_volume = float(volumes[current_index])

            if open_price <= 0 or close_price <= 0:
                continue

            current_turnover = current_volume * close_price

            previous_turnovers = []
            for i in previous_indices:
                previous_turnovers.append(
                    float(volumes[i]) * float(closes[i])
                )

            average_turnover = (
                sum(previous_turnovers) / len(previous_turnovers)
            )

            suspicious_volume = (
                current_turnover >= min_turnover
                and average_turnover > 0
                and current_turnover >=
                VOLUME_MULTIPLIER * average_turnover
            )

            change = (
                (close_price - open_price) / open_price
            ) * 100

            big_move = abs(change) >= PRICE_CHANGE_LIMIT

            # Recent trades: value-weighted buyer/seller share.
            try:
                trade_data = get_json(
                NOBITEX + f"/v2/trades/{symbol}"
                )
                trades = trade_data.get("trades", [])
            except Exception as e:
                print(f"Trade data failed for {symbol}: {e}")
                trades = []

            buy_value = 0.0
            sell_value = 0.0

            for trade in trades[:60]:
                try:
                    value = (
                        float(trade["price"]) *
                        float(trade["volume"])
                    )
                    if trade.get("type") == "buy":
                        buy_value += value
                    elif trade.get("type") == "sell":
                        sell_value += value
                except (KeyError, TypeError, ValueError):
                    continue

            total_value = buy_value + sell_value

            if total_value > 0:
                buyer_share = buy_value / total_value * 100
                seller_share = sell_value / total_value * 100
            else:
                buyer_share = 0
                seller_share = 0

            if change >= 3 and buyer_share >= 60:
                signal = "🟢 خرید"
            elif change <= -3 and seller_share >= 60:
                signal = "🔴 فروش"
            else:
                signal = "🟡 صبر"

            if not suspicious_volume and not big_move:
                continue
            price_label = "تومان" if quote == "RLS" else "دلار"
            display_price = close_price / 10 if quote == "RLS" else close_price
            price_text = f"{display_price:,.0f}" if quote == "RLS" else f"{display_price:,.6f}"
            message = (
                f"🚨 هشدار نوبیتکس | {coin}\n\n"
                f"💰 قیمت: {price_text} {price_label}\n"
                f"📊 تغییر کندل ۵ دقیقه‌ای: {change:+.2f}%\n\n"
                f"📦 حجم مشکوک: "
                f"{'🟢 بله' if suspicious_volume else '🔴 خیر'}\n"
                f"📈 تغییر حداقل ۳٪: "
                f"{'🟢 بله' if big_move else '🔴 خیر'}\n\n"
                f"🟢 سهم ارزش خرید ۶۰ معامله اخیر: "
                f"{buyer_share:.1f}%\n"
                f"🔴 سهم ارزش فروش ۶۰ معامله اخیر: "
                f"{seller_share:.1f}%\n\n"
                f"📌 سیگنال: {signal}\n"
                f"🕒 زمان ایران: {iran_time()}\n\n"
                f"⚠️ مسئولیت خرید و فروش بر عهده معامله‌گر است."
            )

            send(message)
            print(f"Alert sent: {symbol}")

            time.sleep(0.3)

        except Exception as e:
            print(f"Market {symbol} failed: {e}")
            continue

    print("Nobitex crypto scan finished")


def scan_macro(state):
    print("Starting dollar, gold and oil scan")

    assets = [
        ("usd", "💵 دلار آزاد ایران"),
        ("gold-18k", "🪙 طلای ۱۸ عیار"),
        ("brent", "🛢️ نفت خام برنت")
    ]

    now = time.time()
    last_run = state.get("macro_last_run", 0)

    if now - last_run < 300:
        print("Macro scan skipped; 15 minutes not elapsed")
        return

    state["macro_last_run"] = now

   
    changed_assets = []
    source_times = []

    for asset_id, title in assets:
        try:
            data = get_json(RATE_BASE + asset_id + ".json")
            item = data["item"]

            price = float(item["price"])
            unit = "تومان" if item.get("unit") == "IRT" else item.get("unit", "")
            updated = item.get("updated_utc", "نامشخص")
            stale = item.get("stale", False)

            if stale:
                print(f"Skipping stale data: {asset_id}")
                continue

            old_price = state.get("macro_" + asset_id)

            if old_price is None:
                state["macro_" + asset_id] = price
                print(f"Saved first price for {asset_id}")
                continue

            old_price = float(old_price)

            if price == old_price:
                continue

            change = (price - old_price) / old_price * 100

            if change > 0:
                signal = "🟢 خرید"
            elif change < 0:
                signal = "🔴 فروش"
            else:
                signal = "🟡 صبر"

            changed_assets.append(
                f"{title}\n"
                f"قیمت فعلی: {price:,.0f} {unit}\n"
                f"تغییر از بررسی قبلی: {change:+.3f}%\n"
                f"حجم معاملات: نامشخص\n"
                f"📌 سیگنال روند قیمت: {signal}"
            )

            source_times.append(updated)
            state["macro_" + asset_id] = price

        except Exception as e:
            print(f"Macro {asset_id} failed: {e}")

    if changed_assets:
        message = (
            "🌍 وضعیت بازار:\n\n"
            + "\n\n".join(changed_assets)
            + "\n\nزمان ثبت منبع: "
            + " | ".join(source_times)
            + f"\n📅 زمان ایران: {iran_time()}"
            + "\n\n⚠️ مسئولیت خرید و فروش بر عهده معامله‌گر است."
        )
        send(message)



def main():
    print("Scanner started")
    state = load_state()

    try:
        scan_crypto(state)
    except Exception as e:
        print(f"Nobitex crypto scan failed: {e}")

    try:
        scan_macro(state)
    except Exception as e:
        print(f"Macro scan failed: {e}")

    save_state(state)
    print("Scanner finished")


if __name__ == "__main__":
    main()

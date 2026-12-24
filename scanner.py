        f"━━━━━━━━━━━━━━\n"
        f"📍 حمایت و مقاومت:\n"
        f"{levels_text(level_info, direction)}\n"
        f"حد ضرر: {fmt_price(level_info['stop'])}\n"
        f"مبنای حد ضرر: {level_info['stop_description']}\n"
        f"━━━━━━━━━━━━━━\n"
        f"نمودار حجم:\n{text_volume_chart(candles)}\n"
        f"زمان: {iran_time}\n"
        f"⚠️ جریان پول تخمینی و وابسته به داده معاملات است.\n"
        f"⚠️ سطوح از پیوت‌های تأییدشده تایم‌فریم ۵ دقیقه استخراج شده‌اند.\n"
        f"⚠️ این هشدار تضمین سود یا توصیه قطعی معامله نیست."
    )


def process_early_alert(
    market, candles, pressure, ratio, change, state
):
    signal = detect_early_move(
        candles, pressure, ratio, change
    )

    if not signal:
        return

    symbol = market["symbol"]
    candle_time = candles[-1]["time"]

    alert_key = (
        symbol + "_EARLY_"
        + signal["direction"] + "_"
        + signal["level"] + "_"
        + str(candle_time)
    )

    if state.get(alert_key):
        return

    message = make_early_message(
        market, candles, pressure, ratio, change, signal
    )

    if send_telegram(message):
        state[alert_key] = True
        save_state(state)
        print("Early alert sent:", alert_key)


# ================= BUY / SELL ALERTS =================

def make_message(market, candles, pivot, pressure, ratio, change):
    buy_pct, sell_pct, buy_value, sell_value, net = pressure

    current = candles[-1]
    price = current["close"]
    rsi = calculate_rsi(candles)

    if pivot["side"] == "BUY":
        title = "🟢 هشدار خرید اسپات - کف موج"
        action = "بررسی ورود پله‌ای"
        direction = "BUY"
        fallback_level = pivot["price"]
        direction_text = "صعودی"
    else:
        title = "🔴 هشدار فروش اسپات - سقف موج"
        action = "بررسی خروج یا ذخیره سود"
        direction = "SELL"
        fallback_level = pivot["price"]
        direction_text = "نزولی"

    level_info = calculate_targets_and_stop(
        candles, price, direction, fallback_level
    )

    volume_text = (
        f"⚠️ حجم مشکوک: {ratio:.2f} برابر میانگین"
        if ratio >= VOLUME_SPIKE
        else f"حجم: {ratio:.2f} برابر میانگین"
    )

    if change >= PUMP_CHANGE and ratio >= VOLUME_SPIKE:
        event = "🚨 پامپ احتمالی"
    elif change <= -PUMP_CHANGE and ratio >= VOLUME_SPIKE:
        event = "🚨 دامپ احتمالی"
    else:
        event = "پامپ/دامپ تأیید نشده"

    if net > 0:
        money_text = "ورود خالص تخمینی پول"
    elif net < 0:
        money_text = "خروج خالص تخمینی پول"
    else:
        money_text = "جریان پول نامشخص"

    if buy_pct >= 60:
        power = "قدرت خریدار بیشتر است"
    elif sell_pct >= 60:
        power = "قدرت فروشنده بیشتر است"
    else:
        power = "قدرت دو طرف نزدیک است"

    iran_time = datetime.fromtimestamp(
        current["time"], IRAN
    ).strftime("%Y/%m/%d %H:%M")

    return (
        f"{title}\n"
        f"━━━━━━━━━━━━━━\n"
        f"ارز: {market['name']}/USDT\n"
        f"قیمت فعلی: {fmt_price(price)}\n"
        f"قیمت کف/سقف پیوت: {fmt_price(pivot['price'])}\n"
        f"فاصله از نقطه برگشت: {pivot['distance']:.2f}%\n"
        f"تغییر کندل: {change:+.2f}%\n"
        f"{volume_text}\n"
        f"{event}\n"
        f"━━━━━━━━━━━━━━\n"
        f"قدرت خریدار: {buy_pct:.1f}%\n"
        f"قدرت فروشنده: {sell_pct:.1f}%\n"
        f"{power}\n"
        f"ارزش خریدهای اخیر: {fmt_money(buy_value)}\n"
        f"ارزش فروش‌های اخیر: {fmt_money(sell_value)}\n"
        f"خالص جریان پول تخمینی: {net:+,.2f} USDT\n"
        f"وضعیت پول: {money_text}\n"
        f"RSI: {rsi:.1f}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📍 {action}\n"
        f"حمایت نزدیک: " + (
            fmt_price(level_info["nearest_support"])
            if level_info["nearest_support"] else "پیدا نشد"
        ) + "\n"
        f"مقاومت نزدیک: " + (
            fmt_price(level_info["nearest_resistance"])
            if level_info["nearest_resistance"] else "پیدا نشد"
        ) + "\n"
        f"حد ضرر محاسباتی: {fmt_price(level_info['stop'])}\n"
        f"مبنای حد ضرر: {level_info['stop_description']}\n"
        f"━━━━━━━━━━━━━━\n"
        f"🎯 اهداف پله‌ای {direction_text}:\n"
        f"{levels_text(level_info, direction)}\n"
        f"━━━━━━━━━━━━━━\n"
        f"نمودار حجم ۱۰ کندل:\n"
        f"{text_volume_chart(candles)}\n"
        f"زمان: {iran_time}\n"
        f"⚠️ سطوح از پیوت‌های تأییدشده تایم‌فریم ۵ دقیقه استخراج شده‌اند.\n"
        f"⚠️ هشدار تحلیلی است؛ تضمین سود نیست."
    )


def find_latest_pivot(candles):
    if len(candles) < 30:
        return None

    current = candles[-1]

    start = max(
        PIVOT_LEFT,
        len(candles) - PIVOT_LOOKBACK - PIVOT_RIGHT
    )
    end = len(candles) - PIVOT_RIGHT

    for index in range(end - 1, start - 1, -1):
        left = candles[index - PIVOT_LEFT:index]
        right = candles[index + 1:index + 1 + PIVOT_RIGHT]

        low = candles[index]["low"]
        high = candles[index]["high"]

        is_low = all(
            low < candle["low"] for candle in left + right
        )
        is_high = all(
            high > candle["high"] for candle in left + right
        )

        if is_low and low > 0:
            rise = ((current["close"] - low) / low) * 100

            if (
                0.35 <= rise <= MAX_BUY_DISTANCE
                and current["close"] > current["open"]
            ):
                return {
                    "side": "BUY",
                    "price": low,
                    "time": candles[index]["time"],
                    "distance": rise
                }

        if is_high and high > 0:
            fall = ((high - current["close"]) / high) * 100

            if (
                0.35 <= fall <= MAX_SELL_DISTANCE
                and current["close"] < current["open"]
            ):
                return {
                    "side": "SELL",
                    "price": high,
                    "time": candles[index]["time"],
                    "distance": fall
                }

    return None


def process_market(market, state):
    symbol = market["symbol"]

    try:
        candles = get_candles(symbol)

        if len(candles) < 30:
            print("Not enough candles:", symbol)
            return

        ratio, change = volume_analysis(candles)

        # دریافت معاملات برای تحلیل فشار خرید و فروش
        trades = get_recent_trades(symbol)
        pressure = trade_pressure(trades)

        buy_pct, sell_pct = pressure[0], pressure[1]

        # هشدار زودهنگام مستقل از پیوت
        if buy_pct + sell_pct > 0:
            process_early_alert(
                market, candles, pressure, ratio, change, state
            )
        else:
            print("No trade pressure data:", symbol)

        # ادامه بررسی سیگنال‌های معمول خرید و فروش
        pivot = find_latest_pivot(candles)

        if not pivot:
            print("No confirmed pivot:", symbol)
            return

        rsi = calculate_rsi(candles)

        if ratio < MIN_VOLUME_RATIO:
            print("Rejected - low volume:", symbol, ratio)
            return

        if buy_pct + sell_pct == 0:
            print("No trade pressure data:", symbol)
            return

        current = candles[-1]

        if pivot["side"] == "BUY":
            if pivot["distance"] > MAX_BUY_DISTANCE:
                print("Buy rejected - too far from bottom:", symbol)
                return

            if current["close"] <= current["open"]:
                print("Buy rejected - candle not bullish:", symbol)
                return

            if buy_pct < MIN_BUY_PRESSURE:
                print("Buy rejected - weak buyers:", symbol)
                return

            if not BUY_RSI_MIN <= rsi <= BUY_RSI_MAX:
                print("Buy rejected - RSI:", symbol, rsi)
                return

        elif pivot["side"] == "SELL":
            if pivot["distance"] > MAX_SELL_DISTANCE:
                print("Sell rejected - too far from top:", symbol)
                return

            if current["close"] >= current["open"]:
                print("Sell rejected - candle not bearish:", symbol)
                return

            if ratio < 1.0:
                print("Sell rejected - low volume:", symbol)
                return

            if sell_pct < MIN_SELL_PRESSURE:
                print("Sell rejected - weak sellers:", symbol)
                return

            if not SELL_RSI_MIN <= rsi <= SELL_RSI_MAX:
                print("Sell rejected - RSI:", symbol, rsi)
                return

        alert_key = (
            symbol + "_" + pivot["side"] + "_" + str(pivot["time"])
        )

        if state.get(alert_key):
            print("Duplicate alert:", alert_key)
            return

        message = make_message(
            market, candles, pivot, pressure, ratio, change
        )

        if send_telegram(message):
            state[alert_key] = True
            save_state(state)
            print("Alert sent:", alert_key)

    except Exception as error:
        print("Market error:", symbol, repr(error))


def main():
    print("Nobitex Spot Scanner started")

    state = load_state()
    markets = get_markets()

    print("Markets found:", len(markets))

    for market in markets:
        process_market(market, state)
        time.sleep(REQUEST_DELAY)

    save_state(state)
    print("Scan finished")


if __name__ == "__main__":
    main()

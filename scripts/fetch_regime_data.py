"""BTC/USDT snapshot collector. Only main() writes files or opens the network."""

import csv
import io
import json
import math
import os
import re
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

if __package__:
    from . import zones
else:
    import zones

DOCS = Path(__file__).resolve().parents[1] / "docs"
C = json.loads((DOCS / "config.json").read_text())
NA = "DATA UNAVAILABLE"
H = 3600_000
D = H * 24
FRED = ("DGS2", "DFF", "DFII10", "DTWEXBGS")
INSTRUMENT = "BTC-USDT-SWAP"
STEP = 4 * H
PERIOD = {"4h": STEP, "1d": D, "1w": 7 * D}
FUND = C["funding"]
FH = FUND["intervalHours"] * H
BASE = FUND["baselineDays"] * D // FH
BARS = C["zones"]["days"] * 6
CHECK = "AI_LIVE_CHECK_REQUIRED"


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def boundary(now, step, offset=0):
    return (now - offset) // step * step + offset


def number(v):
    if isinstance(v, bool) or not math.isfinite(float(v)):
        raise ValueError("invalid numeric field")
    return float(v)


def positive(v):
    n = number(v)
    if n <= 0:
        raise ValueError("expected positive value")
    return n


def change(v, old):
    return (v - old) / positive(old) * 100


def mean(last, n):
    return statistics.fmean(last[-n:]) if len(last) >= n else NA


def urls(now):
    year = datetime.fromtimestamp(now / 1000, UTC).year
    bn = "https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval="
    ok = "https://www.okx.com/api/v5/"
    tr = f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all"
    inst = "instId=" + INSTRUMENT
    return {
        "4h": bn + f"4h&limit={BARS + C['historySlots'] + 1}",
        "1d": bn + "1d&limit=210",
        "1w": bn + "1w&limit=210",
        "oi": ok + "public/open-interest?instType=SWAP&" + inst,
        "oi_history": ok
        + "rubik/stat/contracts/open-interest-history?"
        + inst
        + "&period=1H&limit=100",
        "taker": ok + "rubik/stat/taker-volume-contract?" + inst + "&period=1H&unit=0&limit=30",
        "funding": ok + "public/funding-rate?" + inst,
        "settlements": ok + "public/funding-rate-history?" + inst + f"&limit={BASE + 1}",
        "dvol": "https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC"
        f"&start_timestamp={now - (C['dvol']['days'] + 1) * D}&end_timestamp={now}&resolution=3600",
        "DGS2": f"{tr}?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv",
        "DFF": "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/15.json",
        "DFII10": f"{tr}?type=daily_treasury_real_yield_curve&field_tdr_date_value={year}&page&_format=csv",
        "DTWEXBGS": "https://www.federalreserve.gov/releases/h10/summary/jrxwtfb_nb.htm",
    }


def fetch(url):
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BTC-Regime-HUD/1.2"})
            with urllib.request.urlopen(req, timeout=15) as response:
                return response.read().decode("utf-8-sig")
        except OSError:
            if attempt:
                raise
            time.sleep(1)


def blank():
    return dict.fromkeys(
        (
            "close",
            "day",
            "week",
            "rv",
            "context",
            "effort",
            "oi",
            "oi_time",
            "oi_close",
            "oi_source",
            "taker",
            "indicative",
            "indicative_time",
            "settled",
            "settled_time",
            "annual",
            "baseline",
            "funding",
            "leverage",
            "dvol",
            "dvol_time",
            "dvol_change",
            "dvol_level",
            "dvol_trend",
            "spread",
            "spread_date",
            "policy",
            "pressure",
        ),
        NA,
    ) | {
        "pack_number": 0,
        "generated": NA,
        "asof": NA,
        "bars": [],
        "days": [],
        "ma": {k: {"value": NA, "distance": NA} for k in C["averages"]},
        "ranges": {str(k): NA for k in C["landmarkDays"]},
        "moves": {k: dict.fromkeys(["price", "cvd", "oi", "flow", "leverage"], NA) for k in C["moves"]},
        "macro": {k: dict.fromkeys(["date", "value", "change", "status"], NA) for k in FRED},
        "errors": {"startup": "Awaiting first collection"},
        "warnings": {},
        "checks": {"etf": CHECK, "events": CHECK},
        "signals": {
            "pressure": NA,
            "reason": "Insufficient evidence",
            "stable": False,
            "recovery": False,
        },
        "repository": os.environ.get("GITHUB_REPOSITORY", ""),
    }


def candles(rows, key, now):
    step = PERIOD[key]
    # Binance supplies inclusive close milliseconds. Store the exclusive UTC boundary.
    offset = 4 * D if key == "1w" else 0  # Epoch Thursday -> Monday
    expected = boundary(now, step, offset)
    out = []
    for row in rows:
        start = int(row[0])
        if start + step > now:
            continue
        if len(row) != 12 or int(row[6]) + 1 != start + step or (start - offset) % step:
            raise ValueError("wrong candle interval")
        o, h, l, c = map(positive, row[1:5])
        v = number(row[5])
        if not (l <= min(o, c) <= max(o, c) <= h and v >= 0):
            raise ValueError("bad OHLC or negative volume")
        try:
            buy = number(row[9])
            delta = 2 * buy - v if 0 <= buy <= v else NA
        except (TypeError, ValueError):
            delta = NA
        if out and start != out[-1][0]:
            raise ValueError("gap or duplicate candle")
        out.append([start + step, o, h, l, c, v, delta])
    if not out:
        raise ValueError("no closed candles")
    if out[-1][0] != expected:
        grace = C["freshness"]["graceMinutes"][key] * 60000
        if now - expected <= grace and out[-1][0] == expected - step:
            raise ValueError("latest close pending publication")
        raise ValueError("stale candle history")
    return out


def structure(r, books):
    daily, weekly, bars = (books.get(k, []) for k in ("1d", "1w", "4h"))
    if bars:
        r["bars"] = [a[:5] for a in bars[-(BARS + C["historySlots"]) :]]
        r["close"] = bars[-1][4]
        if len(bars) < BARS:
            r["errors"]["range"] = "Insufficient 4H history"
        for k, m in r["moves"].items():
            n = int(k) // 4
            if len(bars) < n:
                r["errors"]["spot" + k] = "Insufficient 4H history"
                continue
            deltas = [a[6] for a in bars[-n:]]
            if NA in deltas:
                r["errors"]["spot" + k] = "Invalid taker volume"
            else:
                m["cvd"] = math.fsum(deltas)
            if len(bars) == n:
                r["errors"]["price" + k] = "Missing comparison close"
                continue
            m["price"] = change(r["close"], bars[-n - 1][4])
            p, v = m["price"], m["cvd"]
            if v == NA:
                continue
            band = C["moves"][k]["priceFlat"]
            m["flow"] = (
                "Aligning bullish"
                if p > band and v > 0
                else "Aligning bearish"
                if p < -band and v < 0
                else "Possible buy absorption"
                if v < 0
                else "Possible sell absorption"
                if v > 0
                else "Mixed"
            )
        flags = {m["flow"] for m in r["moves"].values()}
        r["effort"] = NA if NA in flags else next(iter(flags)) if len(flags) == 1 else "Mixed"
    if daily:
        r["day"] = daily[-1][:6]
        r["days"] = [a[:5] for a in daily[-(C["zones"]["days"] + C["historySlots"] // 6 + 2) :]]
        for n in C["landmarkDays"]:
            if len(daily) >= n:
                r["ranges"][str(n)] = [min(a[3] for a in daily[-n:]), max(a[2] for a in daily[-n:])]
            else:
                r["errors"][f"{n}d"] = "Insufficient daily history"
        n = C["realizedDays"]
        if len(daily) > n:
            r["rv"] = (
                statistics.stdev(math.log(b[4] / a[4]) for a, b in zip(daily[-n - 1 :], daily[-n:]))
                * math.sqrt(365)
                * 100
            )
        else:
            r["errors"]["rv"] = "Insufficient daily returns"
    if weekly:
        r["week"] = weekly[-1][:6]
    states = []
    for key, n in C["averages"].items():
        series = daily if key.endswith("D") else weekly
        value = mean([a[4] for a in series], n)
        r["ma"][key]["value"] = value
        if value == NA:
            r["errors"][key] = f"Need {n} completed candles"
        elif daily:
            dist = change(daily[-1][4], value)
            r["ma"][key]["distance"] = dist
            states.append(key + " " + ("above" if dist > 0 else "below" if dist < 0 else "at"))
    if states:
        r["context"] = " / ".join(states)


def cycle_tide(r):
    """Use the close from the same timeframe as each moving average."""
    missing = {"name": NA, "reason": "Need closed daily and weekly candles and all three averages."}
    if not isinstance(r["day"], list) or not isinstance(r["week"], list):
        return missing
    comparisons = []
    for key, close in (("200D", r["day"][4]), ("50W", r["week"][4]), ("200W", r["week"][4])):
        avg = r["ma"][key]["value"]
        if avg == NA or close == NA:
            return missing
        comparisons.append("above" if close > avg else "below" if close < avg else "at")
    name = (
        {"above": "Bullish Tide", "below": "Bearish Tide"}.get(comparisons[0], "Transitional")
        if len(set(comparisons)) == 1
        else "Transitional"
    )
    a, b, d = comparisons
    return {"name": name, "reason": f"Daily close {a} 200D. Weekly close {b} 50W and {d} 200W."}


def funding_state(rates):
    latest = rates[0]
    if latest <= -FUND["extreme"]:
        return "Extreme negative"
    if latest >= FUND["extreme"]:
        return "Extreme positive"
    if latest < FUND["negative"]:
        return "Negative"
    if sum(x >= FUND["elevated"] for x in rates[: FUND["window"]]) >= FUND["hits"]:
        return "Elevated positive"
    return "Neutral" if latest <= FUND["neutralMax"] else "Positive"


def okx(rows, now, key):
    if str(rows.get("code")) != "0" or not rows.get("data"):
        raise ValueError("OKX error or empty response")
    a = rows["data"]
    if key in ("oi", "funding", "settlements") and any(x["instId"] != INSTRUMENT for x in a):
        raise ValueError("unexpected contract")
    if key in ("oi", "funding"):
        x = a[0]
        t = int(x["ts"])
        if (
            not -C["freshness"]["clockSkewSeconds"] * 1000
            <= now - t
            <= C["freshness"]["currentMinutes"] * 60000
        ):
            raise ValueError("stale or future current observation")
        if key == "oi":
            return {"oi": positive(x["oiCcy"]), "oi_time": iso(t)}
        if int(x["nextFundingTime"]) - int(x["fundingTime"]) != FH:
            raise ValueError("unexpected funding interval")
        return {"indicative": 100 * number(x["fundingRate"]), "indicative_time": iso(t)}
    if key == "settlements":
        rates = {int(x["fundingTime"]): 100 * number(x["realizedRate"]) for x in a}
        if len(rates) != len(a) or any(t % FH for t in rates):
            raise ValueError("irregular settlement interval")
        t = boundary(now, FH)
        if t not in rates:
            if now - t > C["freshness"]["graceMinutes"]["funding"] * 60000:
                raise ValueError("overdue settlement")
            t -= FH
        latest = [rates[t - i * FH] for i in range(FUND["window"])]
        series = [rates.get(t - i * FH, NA) for i in range(BASE)]
        return {
            "settled": latest[0],
            "settled_time": iso(t),
            "annual": latest[0] * (365 * D // FH),
            "baseline": NA if NA in series else mean(series, BASE),
            "funding": funding_state(latest),
        }
    # OKX timestamps label the opening of each hourly bucket.
    by_end = {int(x[0]) + H: x for x in a if int(x[0]) + H <= now}
    if len(by_end) != sum(int(x[0]) + H <= now for x in a) or any(t % H for t in by_end):
        raise ValueError("duplicate or misaligned OKX hour")
    t = boundary(now, STEP)
    if key == "oi_history":
        return {ts: positive(v[2]) for ts, v in by_end.items() if len(v) == 4 and ts <= t}
    net = []
    for i in range(24):
        _, sell, buy = by_end[t - i * H]
        if min(number(sell), number(buy)) < 0:
            raise ValueError("invalid BTC volume")
        net.append(float(buy) - float(sell))
    return {"taker": math.fsum(net)}


def dvol(data, now):
    rows = data["result"]["data"]
    end = boundary(now, H)
    levels = {int(a[0]) + H: positive(a[4]) for a in rows if int(a[0]) + H <= now}
    if end not in levels:
        if now - end > C["freshness"]["graceMinutes"]["hourly"] * 60000:
            raise ValueError("stale DVOL")
        end -= H
    c = C["dvol"]
    v = levels[end]
    old = levels.get(end - c["days"] * D)
    delta = v - old if old is not None else NA
    return {
        "dvol": v,
        "dvol_time": iso(end),
        "dvol_change": delta,
        "dvol_level": "Very elevated"
        if v > c["veryHigh"]
        else "Elevated"
        if v > c["high"]
        else "Normal",
        "dvol_trend": NA
        if delta == NA
        else "Compressing"
        if delta <= -c["changePoints"]
        else "Expanding"
        if delta >= c["changePoints"]
        else "Stable",
    }


def holidays(y):
    # Federal holidays (observed), for conservative FRED lag warnings.
    def nth(m, weekday, n):
        first = date(y, m, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))

    def observed(d):
        return d + timedelta(days={5: -1, 6: 1}.get(d.weekday(), 0))

    return {observed(date(y, m, d)) for m, d in [(1, 1), (6, 19), (7, 4), (11, 11), (12, 25)]} | {
        observed(date(y + 1, 1, 1)),
        nth(1, 0, 3),
        nth(2, 0, 3),
        nth(6, 0, 1) - timedelta(days=7),
        nth(9, 0, 1),
        nth(10, 0, 2),
        nth(11, 3, 4),
    }


def macro_csv(body, key):
    """Normalize official Treasury, NY Fed and Fed Board H.10 feeds to FRED-style CSV."""
    if body.lstrip().startswith("observation_date,"):
        return body
    rows = []
    if key in ("DGS2", "DFII10"):
        col = "2 Yr" if key == "DGS2" else "10 YR"
        reader = csv.DictReader(io.StringIO(body))
        if not reader.fieldnames or "Date" not in reader.fieldnames or col not in reader.fieldnames:
            raise ValueError(f"unexpected Treasury CSV schema for {key}")
        for row in reader:
            raw_date = (row.get("Date") or "").strip()
            raw_val = (row.get(col) or "").strip()
            if not raw_date or raw_val in ("", "."):
                continue
            rows.append((datetime.strptime(raw_date, "%m/%d/%Y").date().isoformat(), raw_val))
    elif key == "DFF":
        payload = json.loads(body)
        for item in payload.get("refRates", ()):
            if item.get("type") == "EFFR" and item.get("effectiveDate") is not None:
                rows.append((str(item["effectiveDate"]), str(item["percentRate"])))
    elif key == "DTWEXBGS":
        pattern = re.compile(
            r"<th[^>]*>\s*(\d{1,2}-[A-Z]{3}-\d{2})\s*</th>\s*<td[^>]*>\s*([0-9]+(?:\.[0-9]+)?)\s*</td>",
            re.IGNORECASE,
        )
        for raw_date, raw_val in pattern.findall(body):
            iso_day = datetime.strptime(raw_date.title(), "%d-%b-%y").date().isoformat()
            rows.append((iso_day, raw_val))
    else:
        raise ValueError(f"unknown macro series {key}")
    if not rows:
        raise ValueError(f"empty macro feed for {key}")
    return f"observation_date,{key}\n" + "".join(f"{d},{v}\n" for d, v in rows)


def macro(text, key, today):
    text = macro_csv(text, key)
    values = {}
    for row in csv.DictReader(io.StringIO(text)):
        if row[key].strip() in ("", "."):
            continue
        day = date.fromisoformat(row["observation_date"])
        if day > today:
            raise ValueError("future observation")
        values[day] = number(row[key])
    days = sorted(values)
    if not days:
        raise ValueError("empty series")
    recent = {}
    warn, stale = C["freshness"]["fredBusinessDays"].get(
        key, C["freshness"]["fredBusinessDays"]["standard"]
    )
    closed = holidays(today.year) | holidays(today.year - 1)
    for last in days[-10:]:
        age = sum(
            1
            for i in range(min((today - last).days, 40))
            if (test := today - timedelta(days=i)).weekday() < 5 and test not in closed
        )
        recent[last] = (values[last], "stale" if age > stale else "lagging" if age > warn else "ok")
    val, status = recent[days[-1]]
    return {
        "date": days[-1].isoformat(),
        "value": val,
        "status": status,
        "change": val - values[days[-6]] if len(days) >= 6 else NA,
    }, recent


def analyze(r, history):
    moves = r["moves"]
    f = r["funding"]
    controlled = f in ("Neutral", "Negative", "Extreme negative")
    fragile = flush = False
    complete = f != NA
    calm = True
    for k, m in moves.items():
        p, v, o = m["price"], m["cvd"], m["oi"]
        cfg = C["moves"][k]
        if NA in (p, v, o, f):
            complete = False
            continue
        down = p < -cfg["priceFlat"]
        up = p > cfg["priceFlat"]
        steady = -cfg["oiFlat"] <= o <= cfg["oiGentle"]
        calm &= steady
        state = "Mixed or neutral"
        if down and o <= -cfg["flush"]:
            flush = True
            state = "Deleveraging underway"
        elif down and o >= -cfg["oiFlat"] and r["settled"] > FUND["neutralMax"]:
            fragile = True
            state = "Bearish fragility"
        elif up and o < -cfg["oiFlat"]:
            state = "Possible short covering"
        elif up and steady and controlled and v > 0:
            state = "Spot-led recovery candidate"
        m["leverage"] = state
    if not complete:
        return
    a, b = moves["24"], moves["72"]
    r["leverage"] = a["leverage"] if a["leverage"] == b["leverage"] else "Mixed horizons"
    falling = any(m["price"] < -C["moves"][k]["priceFlat"] for k, m in moves.items())
    selling = a["cvd"] < 0 and b["cvd"] < 0
    stable = not falling and calm and controlled and a["cvd"] > 0 and b["cvd"] > 0
    recovery = stable and a["price"] > C["moves"]["24"]["priceFlat"]
    # Require consecutive distinct slots, never two manual runs of one slot.
    prior = {x["asof"]: x["signals"] for x in history}
    sustained = stable and all(
        prior.get(iso(r["bars"][-1][0] - i * STEP), {}).get("stable")
        for i in range(1, C["stabilityCloses"])
    )
    if flush:
        state, reason = (
            "Deleveraging Underway",
            "Price and native OI fell together beyond the flush threshold.",
        )
    elif fragile or (falling and selling):
        state, reason = (
            "Downside Pressure",
            "Falling price with "
            + ("fragile leverage." if fragile else "negative spot delta on both horizons."),
        )
    elif sustained:
        state, reason = (
            "Stabilization Developing",
            "Consecutive calm leverage and positive spot flow with price holding.",
        )
    elif not falling and selling:
        state, reason = (
            "Potential Absorption",
            "Price held despite negative spot delta on both horizons.",
        )
    else:
        state, reason = "Balanced", "No persistent directional condition met."
    r["pressure"] = state
    r["signals"] = {"pressure": state, "reason": reason, "stable": stable, "recovery": recovery}


def collect(now, history=(), get=fetch):
    r = blank()
    t = boundary(now, STEP)
    r.update(generated=iso(now), asof=iso(t), errors={})
    err, warn = r["errors"], r["warnings"]
    books, fred, hist = {}, {}, {}

    def request(pair):
        key, url = pair
        try:
            body = get(url)
            return key, body if key in FRED else json.loads(body), None
        except Exception as exc:  # noqa: BLE001 - isolate each external service
            return key, None, exc

    with ThreadPoolExecutor(max_workers=5) as pool:
        for key, obj, problem in pool.map(request, urls(now).items()):
            # Isolate network, schema, timestamp and unit failures by feed.
            try:
                if problem:
                    raise problem
                if key in PERIOD:
                    books[key] = candles(obj, key, now)
                elif key in FRED:
                    today = datetime.fromtimestamp(now / 1000, UTC).date()
                    if key in ("DGS2", "DFII10") and today.month == 1:
                        norm = macro_csv(obj, key)
                        if len(norm.splitlines()) < 7:
                            prev_year = today.year - 1
                            prev_url = urls(now)[key].replace(f"/{today.year}/", f"/{prev_year}/").replace(
                                f"={today.year}&", f"={prev_year}&"
                            )
                            try:
                                prev_norm = macro_csv(get(prev_url), key)
                                obj = norm + "".join(
                                    line + "\n" for line in prev_norm.splitlines()[1:]
                                )
                            except Exception:  # noqa: BLE001 - keep current-year rows if prior fails
                                pass
                    info, fred[key] = macro(obj, key, today)
                    r["macro"][key] = info
                    if info["status"] == "stale":
                        err[key] = "Macro modifier stale/unavailable"
                    elif info["status"] == "lagging":
                        warn[key] = "Observation lag"
                    if info["change"] == NA:
                        err[key + " change"] = "Need six observations"
                elif key == "dvol":
                    r.update(dvol(obj, now))
                    if r["dvol_change"] == NA:
                        err["DVOL change"] = "No exact seven-day baseline"
                    if r["dvol_time"] != iso(boundary(now, H)):
                        warn[key] = "Latest hour pending"
                elif key == "oi_history":
                    hist = okx(obj, now, key)
                else:
                    r.update(okx(obj, now, key))
                    if key == "settlements":
                        if r["baseline"] == NA:
                            err["funding average"] = "Incomplete settlement history"
                        if r["settled_time"] != iso(boundary(now, FH)):
                            warn[key] = "Latest settlement pending"
            except Exception as exc:  # noqa: BLE001 - malformed vendor payloads are feed-specific
                err[key] = f"{type(exc).__name__}: {str(exc)[:100]}"
    structure(r, books)
    r["cycle_tide"] = cycle_tide(r)
    if "DGS2" in fred and "DFF" in fred:
        same = fred["DGS2"].keys() & fred["DFF"].keys()
        if same and all(fred[k][max(same)][1] != "stale" for k in ("DGS2", "DFF")):
            day = max(same)
            r["spread_date"] = day.isoformat()
            v = round(fred["DGS2"][day][0] - fred["DFF"][day][0], 8)
            r["spread"] = v
            b = C["policySpreadPP"]
            r["policy"] = "Pricing tightening" if v > b else "Pricing easing" if v < -b else "Neutral"
        else:
            err["spread"] = "No fresh common observation date"
    cached = {x["asof"]: x["oi_close"] for x in history if isinstance(x.get("oi_close"), (float, int))}
    current = hist.get(t, cached.get(iso(t)))
    if current is not None:
        r["oi_close"] = current
        r["oi_source"] = "OKX native BTC history"
        for k, m in r["moves"].items():
            target = t - int(k) * H
            old = hist.get(target, cached.get(iso(target)))
            if old is None:
                err["oi" + k] = "No exact BTC OI baseline"
            else:
                if target not in hist or t not in hist:
                    r["oi_source"] = "OKX native BTC history + exact cached close"
                m["oi"] = change(current, old)
    else:
        err["oi_history"] = err.get("oi_history", "Missing aligned BTC OI close")
    analyze(r, history)
    return r


def update_history(history, r):
    slot = {k: r[k] for k in ("asof", "oi_close", "signals", "leverage")}
    slot["structure_ok"] = bool(r["bars"] and r["days"])
    records = {x["asof"]: x for x in history}
    # Do not erase good historical evidence on a failed repeat fetch.
    prev = records.get(r["asof"])
    if prev and slot["signals"]["pressure"] == NA and prev["signals"]["pressure"] != NA:
        return history
    records[r["asof"]] = slot
    cutoff = iso(int(datetime.fromisoformat(r["asof"]).timestamp() * 1000) - C["historySlots"] * STEP)
    return [records[k] for k in sorted(records) if cutoff < k <= r["asof"]][-C["historySlots"] :]


def write(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf8"
    )
    tmp.replace(path)


def main():
    snapshot = DOCS / "regime_data.json"
    previous = json.loads(snapshot.read_text(encoding="utf8")) if snapshot.exists() else {}
    counter = previous.get("pack_number", 0)
    if type(counter) is not int or counter < 0:
        raise ValueError("Invalid pack_number. Restore the previous snapshot before collecting.")
    history = json.loads((DOCS / "history.json").read_text(encoding="utf8"))
    r = collect(int(time.time() * 1000), history)
    for k, v in {**r["warnings"], **r["errors"]}.items():
        print(f"Feed {k}: {v}")
    print("Closed UTC slot", r["asof"], "issues", len(r["errors"]))
    history = update_history(history, r)
    zones.sync(r, history, zones.read(DOCS / "zones.json"), C["zones"])
    r["bars"] = r["bars"][-(BARS + 42) :]
    r["days"] = r["days"][-(C["zones"]["days"] + 8) :]
    write(DOCS / "history.json", history)
    r["pack_number"] = counter + 1
    write(snapshot, r)
    print("Built PACK", r["pack_number"])


if __name__ == "__main__":
    main()

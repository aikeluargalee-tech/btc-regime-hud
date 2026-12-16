"""Shared confirmed levels, closed-candle structure and historical re-evaluation."""

import json
import math
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

H = 3600000
D = 24 * H
STEP = 4 * H
NA = "DATA UNAVAILABLE"
ORDER = "Enter four finite, positive prices in order: s_low < s_high < r_low < r_high."


def validate(levels):
    if not all(type(v) in (int, float) and math.isfinite(v) for v in levels):
        raise ValueError(ORDER)
    a, b, c, d = levels
    if not 0 < a < b < c < d:
        raise ValueError(ORDER)


def confirmed(levels, when):
    validate(levels)
    if not when.endswith("Z"):
        raise ValueError("UTC confirmation time required")
    local = datetime.fromisoformat(when).astimezone(timezone(timedelta(hours=8)))
    return {
        "support": dict(zip(("low", "high"), levels[:2])),
        "resistance": dict(zip(("low", "high"), levels[2:])),
        "confirmed_at_utc": when,
        "confirmed_at_sgt": local.strftime("%Y-%m-%d %H:%M:%S SGT"),
        "status": "Confirmed",
    }


def prices(doc):
    return [doc[k][p] for k in ("support", "resistance") for p in ("low", "high")]


def read(path):
    try:
        doc = json.loads(path.read_text(encoding="utf8"))
        if doc["status"] == "Confirmed":
            return confirmed(prices(doc), doc["confirmed_at_utc"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        pass
    return {"status": "Zones required"}


def ms(utc):
    return int(datetime.fromisoformat(utc).timestamp() * 1000)


def structure(bars, days, doc, c, at):
    base = {"regime": "UNRESOLVED", "valid": False, "status": doc["status"]}
    if doc["status"] != "Confirmed":
        return dict(base, detail="Set support and resistance on GitHub.")
    a = [x for x in bars if x[0] <= at][-c["days"] * 6 :]
    daily = {x[0]: x[4] for x in days if x[0] <= at}
    if len(a) < c["break4h"] or a[-1][0] != at or at // D * D not in daily:
        return dict(base, detail="Waiting for the latest closed candles.")
    sl, sh, rl, rh = prices(doc)
    price = a[-1][4]

    def side(x):
        return -1 if x < sl else 1 if x > rh else 0

    broken = break_at = failed = inside = start = count = 0
    source = ""
    for i, (t, _, _, _, v) in enumerate(a):
        direction = side(v)
        if direction:
            count = count + 1 if i and side(a[i - 1][4]) == direction else 1
            inside = 0
            start = i + 1
        else:
            inside += 1
            count = 0
        is_daily = t in daily and side(daily[t]) == direction
        if broken and direction != broken:
            if not direction and t - break_at <= c["defenseBars"] * STEP:
                failed += 1
            broken = 0
        if direction and not broken and (is_daily or count >= c["break4h"]):
            broken, break_at = direction, t
            source = "daily close" if is_daily else f"{c['break4h']} consecutive 4H closes"

    def defenses(support):
        hits = tests = 0
        previous = -math.inf
        reset = True
        for i in range(start, len(a)):
            t, _, high, low, close = a[i]
            touch = (low <= sh and high >= sl) if support else (high >= rl and low <= rh)
            if touch and reset and t - previous >= c["spacingHours"] * H:
                tests += 1
                previous = t
                reset = False
                after = a[i + 1 : i + 1 + c["defenseBars"]]
                if any((x[4] > sh if support else x[4] < rl) for x in after):
                    hits += 1
            away = (
                close >= sh * (1 + c["resetPct"] / 100)
                if support
                else close <= rl * (1 - c["resetPct"] / 100)
            )
            if not touch and away:
                reset = True
        return {"hits": hits, "tests": tests}

    s, r = defenses(True), defenses(False)
    ranged = inside * 4 >= c["minRangeHours"] and min(s["hits"], r["hits"]) >= c["minDefenses"]
    far = price > rh * (1 + c["reviewPct"] / 100) or price < sl * (1 - c["reviewPct"] / 100)
    old = at - ms(doc["confirmed_at_utc"]) >= c["reviewDays"] * D
    detail = "No confirmed break or range"
    regime = "UNRESOLVED"
    if broken:
        detail = ("Below support" if broken < 0 else "Above resistance") + " · " + source
        regime = "DECLINE DEVELOPING" if broken < 0 else "REBOUND DEVELOPING"
    elif side(price):
        detail = "One outside close · awaiting confirmation"
    elif ranged:
        detail, regime = "Both boundaries defended", "CONFIRMED RANGE"
    return {
        "status": "Review required" if far else "Review due" if old else "Confirmed",
        "valid": not far,
        "detail": detail,
        "failed": failed,
        "s": s,
        "r": r,
        "hours": inside * 4,
        "regime": "UNRESOLVED" if far else regime,
        "ds": (sl / price - 1) * 100,
        "dr": (rh / price - 1) * 100,
    }


def point(r, record, doc, c):
    t = ms(record["asof"])
    s = structure(r["bars"], r["days"], doc, c, t)
    if record.get("structure_ok") is False:
        s.update(regime=NA, valid=False, detail="Missing structure in that snapshot")
    signals = record["signals"]
    name, reason = signals["pressure"], signals["reason"]
    if name == NA:
        reason = "Missing aligned spot, OI or settled funding evidence."
    elif (
        signals["recovery"]
        and s["valid"]
        and s["regime"] == "REBOUND DEVELOPING"
        and name not in ("Deleveraging Underway", "Downside Pressure")
    ):
        name = "Recovery Confirmation"
        reason = "Confirmed break with rising price, positive spot flow and controlled leverage."
    return {"slot": t, "s": s, "p": {"name": name, "reason": reason}}


def persistence(indexed, now):
    """Never bridge a missing observation, even if both adjacent labels agree."""

    def count(section, field):
        n = 0
        while now - n * STEP in indexed:
            item = indexed[now - n * STEP][section]
            label = item[field]
            if (
                label == NA
                or (section == "s" and not item["valid"])
                or label != indexed[now][section][field]
            ):
                break
            n += 1
        return n or NA

    return {"structure": count("s", "regime"), "pressure": count("p", "name")}


def sync(r, history, doc, c):
    """Recompute against one zone version. Never create missing historical observations."""
    r["zones"] = doc
    now = ms(r["asof"])
    indexed = {}
    for record in history:
        value = point(r, record, doc, c)
        record["zones"] = doc
        record["evaluation"] = value
        indexed[value["slot"]] = value
    indexed[now] = point(r, r, doc, c)
    r["persistence"] = persistence(indexed, now)
    r["progression"] = [
        dict(indexed[now - hours * H], hours=hours)
        for hours in (168, 72, 24, 0)
        if now - hours * H in indexed
    ]


def set_from_env(path):
    try:
        values = [float(os.environ[k]) for k in ("S_LOW", "S_HIGH", "R_LOW", "R_HIGH")]
        doc = confirmed(values, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    except (KeyError, ValueError) as exc:
        raise SystemExit("::error::" + ORDER) from exc
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    set_from_env(Path(__file__).resolve().parents[1] / "docs" / "zones.json")

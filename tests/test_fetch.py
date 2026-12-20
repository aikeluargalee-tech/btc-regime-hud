"""Network-free tests. Use the actual dashboard functions through Node's JS runtime."""

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import fetch_regime_data as f

T = int(datetime.fromisoformat("2026-12-14T00:00:00+00:00").timestamp() * 1000)
NOW = T + 300000
H = f.H
NA = f.NA


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(
        f.urllib.request, "urlopen", lambda *a, **k: pytest.fail("Unexpected network call")
    )


def klines(key, n):
    step = f.PERIOD[key]

    def bar(i):
        start = T - step * i
        value = 100 if i else 999999
        return [
            start,
            value,
            value + 2,
            value - 2,
            value,
            10,
            start + step - 1,
            0,
            0,
            7 if i else 0,
            0,
            0,
        ]

    return [bar(i) for i in range(n, -1, -1)]


def mock_get(fail=(), stale=False):
    names = {v: k for k, v in f.urls(NOW).items()}

    def load(url):
        k = names[url]
        if k in fail:
            raise TimeoutError("mock failure")
        if k in f.PERIOD:
            return json.dumps(klines(k, 210))
        if k in f.FRED:
            month = "01" if stale else "12"
            return (
                "observation_date,"
                + k
                + "\n"
                + "".join(f"2026-{month}-{i:02},{i}\n" for i in range(5, 12))
            )
        if k == "dvol":
            return json.dumps(
                {
                    "result": {
                        "data": [[T - i * H, 0, 0, 0, 999 if not i else 50 + i] for i in range(180)]
                    }
                }
            )
        x = {"instId": f.INSTRUMENT, "ts": str(NOW)}
        if k == "oi":
            data = [dict(x, oiCcy="110", oiUsd="9999999")]
        elif k == "funding":
            data = [dict(x, fundingTime=T + 8 * H, nextFundingTime=T + 16 * H, fundingRate="0.0003")]
        elif k == "settlements":
            data = [dict(x, fundingTime=T - 8 * i * H, realizedRate="0.0001") for i in range(21)]
        elif k == "oi_history":
            data = [[str(T - i * H), "333", "100" if i > 1 else "110", "9000"] for i in range(100)]
        elif k == "taker":
            data = [[T - i * H, "2", "999" if not i else "5"] for i in range(25)]
        else:
            pytest.fail("unexpected URL")
        return json.dumps({"code": "0", "data": data})

    return load


def js(source, r=None):
    html = (f.DOCS / "index.html").read_text(encoding="utf8")
    core, _ui = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    header = 'const assert=require("node:assert/strict");\n'
    info = {"r": r if r is not None else f.blank(), "c": f.C, "T": T, "now": NOW}
    script = header + core + "\nconst {r,c,T,now}=" + json.dumps(info) + ";\n" + source
    result = subprocess.run(
        ["node", "-"], check=False, input=script, capture_output=True, encoding="utf8"
    )
    assert result.returncode == 0, result.stderr


def test_all_feeds_closed_only():
    r = f.collect(NOW, get=mock_get())
    assert not r["errors"]
    assert r["day"][4] == r["week"][4] == r["close"] == 100
    assert all(m["value"] == 100 for m in r["ma"].values())
    assert r["moves"]["24"]["cvd"] == 24 and r["moves"]["72"]["cvd"] == 72
    assert r["moves"]["24"]["oi"] == pytest.approx(10)
    assert r["taker"] == 72 and r["dvol"] == 51 and r["dvol_change"] == -168
    assert r["settled"] == pytest.approx(0.01) and r["indicative"] == pytest.approx(0.03)
    assert r["macro"]["DGS2"]["change"] == 5
    assert "unit=0" in f.urls(NOW)["taker"]


@pytest.mark.parametrize("key,n,anchor", [("1d", 199, "200D"), ("1w", 49, "50W"), ("1w", 199, "200W")])
def test_insufficient_ma(key, n, anchor):
    r = f.blank()
    f.structure(r, {key: f.candles(klines(key, n), key, NOW)})
    assert r["ma"][anchor] == {"value": NA, "distance": NA}
    if n == 199 and key == "1w":
        assert r["ma"]["50W"]["value"] == 100


def test_preserve_latest_completed_even_if_no_open_row():
    assert len(f.candles(klines("4h", 6)[:-1], "4h", NOW)) == 6
    with pytest.raises(ValueError):
        f.candles(klines("4h", 6)[:-2], "4h", NOW)
    with pytest.raises(ValueError):
        f.candles(klines("4h", 6)[::2], "4h", NOW)


def test_http_failures_are_isolated():
    r = f.collect(NOW, get=mock_get({"oi", "oi_history", "taker", "funding", "settlements"}))
    assert r["oi"] == r["pressure"] == r["funding"] == r["taker"] == NA
    assert "oi" in r["errors"]
    assert r["close"] == 100 and r["moves"]["24"]["cvd"] == 24 and r["dvol"] == 51
    r = f.collect(NOW, get=mock_get(f.urls(NOW)))
    assert r["rv"] == r["close"] == r["dvol"] == r["moves"]["24"]["cvd"] == NA
    assert set(f.urls(NOW)) <= set(r["errors"])
    json.dumps(r, allow_nan=False)


def test_macro_only_degradation():
    r = f.collect(NOW, get=mock_get(stale=True))
    assert r["macro"]["DGS2"]["status"] == "stale" and r["spread"] == NA
    assert r["close"] == 100 and r["oi"] == 110 and r["pressure"] == "Balanced"
    js(
        'const v=evaluate(r,[],c,[90,92,108,110],now,now);assert.equal(v.gate,"DEGRADED");assert.equal(v.p.name,"Balanced");assert(v.s.valid)',
        r,
    )


def test_aligned_oi_only():
    get = mock_get()

    def missing(url):
        if "open-interest-history" not in url:
            return get(url)
        body = json.loads(get(url))
        del body["data"][25]
        return json.dumps(body)

    r = f.collect(NOW, get=missing)
    assert r["moves"]["24"]["oi"] == NA and r["moves"]["72"]["oi"] == pytest.approx(10)
    r = f.collect(NOW, [{"asof": f.iso(T - 24 * H), "oi_close": 100, "signals": {}}], missing)
    assert r["moves"]["24"]["oi"] == pytest.approx(10) and "cached" in r["oi_source"]


@pytest.mark.parametrize(
    "rates,expected",
    [
        ([0.01, 0.01, 0], "Elevated positive"),
        ([0.01, 0, 0], "Positive"),
        ([0.03, 0, 0], "Extreme positive"),
        ([-0.03, 0.01, 0.01], "Extreme negative"),
        ([-0.0025, 0, 0], "Neutral"),
        ([-0.003, 0, 0], "Negative"),
    ],
)
def test_funding(rates, expected):
    assert f.funding_state(rates) == expected


def signals(a, b, prior=True, rate=0):
    r = f.blank()
    r.update(bars=[[T]], settled=rate, funding=f.funding_state([rate] * 3))
    for k, vals in zip(("24", "72"), (a, b)):
        r["moves"][k].update(zip(("price", "oi", "cvd"), vals))
    f.analyze(r, [{"asof": f.iso(T - f.STEP), "signals": {"stable": prior}}])
    return r["signals"]


@pytest.mark.parametrize(
    "a,b,rate,expected",
    [
        ((-1, -4, 2), (-2, 4, -1), 0.01, "Deleveraging Underway"),
        ((1, 0, 1), (-2, -6, 1), 0, "Deleveraging Underway"),
        ((-1, 0, 2), (0, 0, 1), 0.01, "Downside Pressure"),
        ((-1, 0, -1), (0, 0, -1), 0, "Downside Pressure"),
        ((0, 0, -1), (0, 0, -1), 0, "Potential Absorption"),
        ((0, 0, 1), (0, 0, 1), 0, "Stabilization Developing"),
        ((1, -2, 1), (2, -3, 1), 0, "Balanced"),
        ((1, NA, 1), (2, 0, 1), 0, NA),
    ],
)
def test_pressure_precedence(a, b, rate, expected):
    s = signals(a, b, rate=rate)
    assert s["pressure"] == expected and not s["recovery"]


def test_consecutive_slots_and_structural_recovery():
    assert signals((0, 0, 1), (0, 0, 1), False)["pressure"] == "Balanced"
    s = signals((2, 0, 1), (2, 0, 1))
    js(
        """
    const structureOK={valid:true,regime:"REBOUND DEVELOPING"}
    assert.equal(tilt(r,structureOK).name,"Recovery Confirmation")
    assert.equal(tilt(r,{valid:false}).name,"Stabilization Developing")
    assert.equal(tilt({...r,pressure:NA},structureOK).name,NA)
    """,
        s,
    )


def test_range_requires_spacing_reset_and_time():
    js("""
    const z=[90,92,108,110],days=[[T,100,101,99,100]]
    const bars=Array.from({length:20},(_,i)=>[T-(19-i)*STEP,100,101,99,100])
    const read=()=>structure(bars,days,z,T,c.zones,T)
    bars[0][3]=91;bars[2][3]=91;bars[7][2]=109;bars[13][2]=109
    assert.equal(read().s.hits,1);assert.equal(read().r.hits,2)
    assert.equal(read().regime,"UNRESOLVED")
    bars[2][3]=99;bars[3][3]=91
    assert.equal(read().regime,"CONFIRMED RANGE")
    bars[1][4]=92.2;bars[2][4]=92.4
    assert.equal(read().s.hits,1)
    assert.equal(structure(bars.slice(4),days,z,T,c.zones,T).regime,"UNRESOLVED")
    bars[18][4]=111;bars[19][4]=111
    assert.equal(read().regime,"REBOUND DEVELOPING")
    bars[19][4]=120
    assert.equal(read().regime,"UNRESOLVED");assert.equal(read().status,"Review required")
    bars[17][4]=111;bars[19][4]=100
    assert.equal(read().failed,1)
    bars[19][4]=days[0][4]=89
    assert.equal(read().regime,"DECLINE DEVELOPING")
    """)


def test_no_future_data_or_automatic_zone_changes():
    js("""
    const z=[90,92,108,110],days=[[T,100,101,99,100]]
    const bars=[[T-STEP,100,101,99,100],[T,100,101,99,100],[T+STEP,112,113,110,112]]
    assert.equal(structure(bars,days,z,T,c.zones,T).regime,"UNRESOLVED")
    assert(!valid([90,100,99,110]))
    assert.equal(structure(bars,days,undefined,T,c.zones,T).status,"Zones required")
    """)


def test_history_deduplication_cap():
    r = f.collect(NOW, get=mock_get())
    history = []
    for i in range(190):
        r["asof"] = f.iso(T + i * f.STEP)
        history = f.update_history(history, r)
    assert len(f.update_history(history, r)) == 180
    assert history[0]["asof"] == f.iso(T + 10 * f.STEP)


@pytest.mark.parametrize("starter", [True, False])
def test_packet_integrity(starter):
    r = f.blank() if starter else f.collect(NOW, get=mock_get())
    js(
        r"""
    const live=r.close!==NA
    const z=live?[90,92,108,110]:undefined
    const h=[24,72].map(i=>({asof:new Date(T-i*H).toISOString(),signals:{pressure:"Potential Absorption"}}))
    const v=evaluate(r,h,c,z,live?T:undefined,now)
    const text=packet(r,v)
    const rule=text.indexOf("After the bullets")
    assert(rule>text.indexOf("Then at most four short bullets")&&rule<text.indexOf("=== VERIFIED"))
    for(const part of ["Zones required","Review due","Review required","7D, 14D, and 30D","4H/1D",
      "S_low–S_high","R_low–R_high","never invent unseen pivots","routine intraday noise",
      "one-line rationale","Zones check: Confirmed zones remain valid — no update needed",
      "tightening or widening"])assert(text.includes(part),part)
    assert(text.includes("HUD suggested zones: Support DATA UNAVAILABLE | Resistance DATA UNAVAILABLE"))
    assert(!/undefined|null|NaN|Infinity|\$\{/.test(text))
    assert.equal(text.split("AI_LIVE_CHECK_REQUIRED").length-1,2)
    for(const part of ["Data Integrity Gate","24H ago","72H ago","200D SMA","50W SMA","200W SMA","IBIT","FBTC","Binary macro","SGT","END PACKET","+0.010%"])assert(text.includes(part),part)
    if(live){
      assert(text.includes("90.00 – 92.00")&&text.includes("108.00 – 110.00"))
      assert.equal(v.points[1].p.name,"Potential Absorption")
      assert.equal(v.gate,"HEALTHY")
      const old=evaluate(r,h,c,z,T,now+9*H)
      assert.equal(old.gate,"STALE");assert.equal(old.p.name,NA);assert.equal(old.s.regime,"UNRESOLVED")
    }else assert(text.includes(NA))
    """,
        r,
    )


def test_incomplete_taker_rows_preserve_structure():
    raw = klines("4h", 100)
    raw[-2][9] = None
    r = f.blank()
    f.structure(r, {"4h": f.candles(raw, "4h", NOW)})
    assert r["moves"]["24"]["cvd"] == NA
    assert r["close"] == 100 and r["moves"]["24"]["price"] == 0
    assert "spot24" in r["errors"]


def test_blocked_okx_and_invalid_csv_do_not_stop_writes(tmp_path, monkeypatch):
    good = mock_get()

    def blocked(url):
        if "okx.com" in url:
            return "<html>Access denied</html>"
        if "daily_treasury_yield_curve" in url:
            return "invalid headers\ninvalid value"
        return good(url)

    original = f.collect
    monkeypatch.setattr(f, "collect", lambda now, h: original(NOW, h, blocked))
    monkeypatch.setattr(f, "DOCS", tmp_path)
    f.write(tmp_path / "history.json", [])
    f.main()
    r = json.loads((tmp_path / "regime_data.json").read_text())
    assert r["close"] == 100 and r["moves"]["72"]["cvd"] == 72
    assert r["oi"] == r["pressure"] == r["spread"] == NA
    assert r["macro"]["DFF"]["value"] == 11
    assert "oi" in r["errors"] and "DGS2" in r["errors"]
    assert len(json.loads((tmp_path / "history.json").read_text())) == 1


def test_macro_holiday_skips_observed_days():
    text = "observation_date,DFF\n2026-12-22,1\n"
    info, _ = f.macro(text, "DFF", datetime.fromisoformat("2026-12-28").date())
    assert info["status"] == "ok"


def test_official_macro_parsers():
    today = datetime.fromisoformat("2026-12-20").date()
    dgs2_csv = (
        'Date,"1 Yr","2 Yr","10 Yr"\n'
        + "".join(f"12/{i:02d}/2026,4.5,{4.0 + i * 0.05:.2f},4.9\n" for i in range(18, 10, -1))
    )
    info, _ = f.macro(dgs2_csv, "DGS2", today)
    assert info["date"] == "2026-12-18" and info["value"] == pytest.approx(4.90)
    assert info["change"] == pytest.approx(0.25)

    dfii10_csv = (
        'Date,"5 YR","10 YR"\n'
        + "".join(f"12/{i:02d}/2026,2.5,{2.0 + i * 0.05:.2f}\n" for i in range(18, 10, -1))
    )
    info, _ = f.macro(dfii10_csv, "DFII10", today)
    assert info["date"] == "2026-12-18" and info["value"] == pytest.approx(2.90)

    effr_json = json.dumps(
        {
            "refRates": [
                {"effectiveDate": f"2026-12-{i:02d}", "type": "EFFR", "percentRate": 4.14}
                for i in range(17, 9, -1)
            ]
        }
    )
    info, _ = f.macro(effr_json, "DFF", today)
    assert info["date"] == "2026-12-17" and info["value"] == pytest.approx(4.14)
    assert info["change"] == pytest.approx(0.0)

    h10_html = (
        '<table><tr><th id="r1" headers="a1"> 4-DEC-26 </th><td headers="a2 a1 r1"> 124.5892 </td></tr>'
        '<tr><th id="r1" headers="a1"> 7-DEC-26 </th><td headers="a2 a1 r1"> 124.5827 </td></tr>'
        '<tr><th id="r1" headers="a1"> 8-DEC-26 </th><td headers="a2 a1 r1"> 124.7366 </td></tr>'
        '<tr><th id="r1" headers="a1"> 9-DEC-26 </th><td headers="a2 a1 r1"> 124.5577 </td></tr>'
        '<tr><th id="r1" headers="a1">10-DEC-26 </th><td headers="a2 a1 r1"> 125.2032 </td></tr>'
        '<tr><th id="r1" headers="a1">11-DEC-26 </th><td headers="a2 a1 r1"> 125.1602 </td></tr></table>'
    )
    info, _ = f.macro(h10_html, "DTWEXBGS", today)
    assert info["date"] == "2026-12-11" and info["value"] == pytest.approx(125.1602)
    assert info["change"] == pytest.approx(0.5710)


def test_suggestions_are_candidates_only():
    js("""
    const bars=Array.from({length:48},(_,i)=>[T-(47-i)*STEP,100,101,99,100])
    for(const i of [6,18])bars[i][3]=92
    for(const i of [12,24])bars[i][2]=109
    const rec=suggest(bars,c.zones)
    assert(valid(rec.z))
    assert(rec.z[0]<92&&rec.z[1]>92&&rec.z[2]<109&&rec.z[3]>109)
    assert.equal(evaluate(r,[],c,undefined,undefined,now).s.status,'Zones required')
    """)


def test_packet_keeps_candidates_separate_from_confirmed_zones():
    js(
        """
    for(const i of [24,36])r.bars.at(-i)[3]=92
    for(const i of [30,42])r.bars.at(-i)[2]=109
    const rec=suggest(r.bars,c.zones)
    assert(valid(rec.z))
    for(const [z,when,status] of [
        [undefined,undefined,"Zones required"],
        [[90,93,107,110],T,"Confirmed"],
        [[90,93,107,110],T-31*D,"Review due"],
        [[70,75,80,85],T,"Review required"]
    ]){
        const v=evaluate(r,[],c,z,when,now), text=packet(r,v,rec)
        assert(text.includes("Validity: "+status))
        assert(text.includes("Confirmed zones: Support "+band(z,0)+" | Resistance "+band(z,2)))
        const tier=text.slice(text.indexOf("[TIER 1"),text.indexOf("[TIER 2"))
        assert(tier.includes("HUD suggested zones: Support "+band(rec.z,0)+" | Resistance "+band(rec.z,2)))
        assert.equal(text,packet(r,v))
        assert(!/undefined|null|NaN/.test(text))
    }
    """,
        f.collect(NOW, get=mock_get()),
    )


def test_zone_form_and_read(tmp_path, monkeypatch):
    path = tmp_path / "zones.json"
    for k, v in zip(
        ("S_LOW", "S_HIGH", "R_LOW", "R_HIGH"), ("40832.87", "42084.00", "48766.96", "51100.24")
    ):
        monkeypatch.setenv(k, v)
    f.zones.set_from_env(path)
    doc = f.zones.read(path)
    assert doc["status"] == "Confirmed" and doc["confirmed_at_utc"].endswith("Z")
    assert f.zones.prices(doc) == [40832.87, 42084, 48766.96, 51100.24]
    monkeypatch.setenv("S_LOW", "42084")
    with pytest.raises(SystemExit, match="s_low < s_high"):
        f.zones.set_from_env(path)
    assert f.zones.read(path) == doc


@pytest.mark.parametrize(
    "values",
    [(2, 2, 3, 4), (1, 3, 3, 4), (1, 4, 3, 5), (1, 2, 4, 3), (0, 1, 2, 3), (1, 2, 3, float("inf"))],
)
def test_invalid_zone_order(values):
    with pytest.raises(ValueError, match="s_high < r_low"):
        f.zones.validate(values)


def test_missing_zones_and_malformed(tmp_path):
    path = tmp_path / "zones.json"
    r = f.collect(NOW, get=mock_get())
    for content in (None, "broken", "{}"):
        if content is not None:
            path.write_text(content)
        f.zones.sync(r, [], f.zones.read(path), f.C["zones"])
        s = r["progression"][-1]["s"]
        assert s["status"] == "Zones required" and s["regime"] == "UNRESOLVED"
        assert r["close"] == 100


def test_server_progression_and_private_preview():
    r = f.collect(NOW, get=mock_get())
    h = [
        {"asof": f.iso(T - k * H), "signals": r["signals"], "structure_ok": True}
        for k in (168, 72, 24, 0)
    ]
    for i in (5, 9):
        r["bars"][-i][3] = 91
    for i in (14, 18):
        r["bars"][-i][2] = 109
    doc = f.zones.confirmed([90, 92, 108, 110], f.iso(T))
    f.zones.sync(r, h, doc, f.C["zones"])
    assert [x["hours"] for x in r["progression"]] == [168, 72, 24, 0]
    assert h[-1]["evaluation"]["s"]["regime"] == "CONFIRMED RANGE"
    assert h[0]["evaluation"]["s"]["regime"] == "UNRESOLVED"
    js(
        """
    const {z,confirmed}=shared(r.zones)
    const v=evaluate(r,[],c,z,confirmed,now)
    for(const x of v.points){
      assert.deepEqual(x.s,structure(r.bars,r.days,z,confirmed,c.zones,x.slot))
      assert.deepEqual(x.p,tilt(r.signals,x.s))
    }
    assert.equal(v.s.regime,"CONFIRMED RANGE")
    assert.equal(scenario("?s=92-90&r=102-103"),undefined)
    const alt=scenario("?s=80-85&r=97-99")
    const test=evaluate(r,[],c,alt,undefined,now,true)
    assert.equal(test.s.regime,"REBOUND DEVELOPING")
    assert(packet(r,test).includes("WHAT-IF ONLY"))
    assert.deepEqual(shared(r.zones).z,[90,92,108,110])
    """,
        r,
    )
    f.zones.sync(r, h, f.zones.confirmed([80, 85, 97, 99], f.iso(T)), f.C["zones"])
    assert all(x["evaluation"]["s"]["regime"] == "REBOUND DEVELOPING" for x in h)


def test_server_review_and_failed_break():
    r = f.collect(NOW, get=mock_get())
    r["bars"][-3][4] = r["bars"][-2][4] = 111
    doc = f.zones.confirmed([90, 92, 108, 110], f.iso(T - 31 * f.D))
    f.zones.sync(r, [], doc, f.C["zones"])
    s = r["progression"][0]["s"]
    assert s["failed"] == 1 and s["status"] == "Review due"
    r["bars"][-1][4] = 120
    f.zones.sync(r, [], doc, f.C["zones"])
    s = r["progression"][0]["s"]
    assert s["status"] == "Review required" and s["regime"] == "UNRESOLVED"


def test_pack_sequence(tmp_path, monkeypatch):
    original = f.collect
    monkeypatch.setattr(f, "DOCS", tmp_path)
    monkeypatch.setattr(f, "collect", lambda now, h: original(NOW, h, mock_get()))
    f.write(tmp_path / "history.json", [])
    path = tmp_path / "regime_data.json"
    assert f.blank()["pack_number"] == 0
    f.write(path, {"generated": f.NA})
    for n in (1, 2, 3):
        if n == 3:
            f.write(tmp_path / "zones.json", f.zones.confirmed([90, 92, 108, 110], f.iso(T)))
        f.main()
        data = json.loads(path.read_text())
        assert type(data["pack_number"]) is int and data["pack_number"] == n
        assert len(json.loads((tmp_path / "history.json").read_text())) == 1
    assert data["zones"]["confirmed_at_sgt"] == "2026-12-14 08:00:00 SGT"
    monkeypatch.setattr(f, "collect", lambda now, h: pytest.fail("Unexpected collection"))
    f.write(path, {"pack_number": "3"})
    with pytest.raises(ValueError, match="pack_number"):
        f.main()


def test_pack_header_day_rollover_and_starter():
    when = "2026-12-31T17:05:09Z"
    assert f.zones.confirmed([1, 2, 3, 4], when)["confirmed_at_sgt"] == "2027-01-01 01:05:09 SGT"
    js(r"""
    const copy=()=>packet(r,evaluate(r,[],c,undefined,undefined,now))
    assert(copy().startsWith("# PACK 0 · built DATA UNAVAILABLE UTC / DATA UNAVAILABLE SGT · regime-hud v1.2.4\n"))
    r.pack_number=73
    r.generated="2026-12-31T17:05:09Z"
    r.asof="2026-12-31T16:00:00Z"
    const text=copy()
    assert(text.startsWith("# PACK 73 · built 2026-12-31 17:05:09 UTC / 2027-01-01 01:05:09 SGT · regime-hud v1.2.4\nYou are my objective, zero-hype BTC Regime Auditor."))
    assert(text.includes("Date (UTC / SGT)"))
    assert(text.includes("Closed market slot 2027-01-01 00:00 SGT"))
    assert(!/undefined|null|NaN/.test(text))
    assert.equal(copy(),text)
    """)


@pytest.mark.parametrize(
    "averages,expected",
    [
        ((99, 199, 150), "Bullish Tide"),
        ((101, 201, 220), "Bearish Tide"),
        ((99, 201, 150), "Transitional"),
        ((100, 199, 150), "Transitional"),
        ((99, 199, NA), NA),
    ],
)
def test_tide_uses_corresponding_closed_timeframes(averages, expected):
    r = f.collect(NOW, get=mock_get())
    r["day"][4], r["week"][4] = 100, 200
    for key, value in zip(("200D", "50W", "200W"), averages):
        r["ma"][key]["value"] = value
    assert f.cycle_tide(r)["name"] == expected
    r["week"] = NA
    assert f.cycle_tide(r)["name"] == NA


def test_independent_streaks_stop_at_gaps_and_invalid_readings():
    z = f.zones
    h = {
        T - i * z.STEP: {
            "s": {"valid": True, "regime": "CONFIRMED RANGE"},
            "p": {"name": "Downside Pressure"},
        }
        for i in (0, 1, 2, 4)
    }
    assert z.persistence(h, T) == {"structure": 3, "pressure": 3}
    h[T - z.STEP]["p"]["name"] = "Mixed"
    h[T - 2 * z.STEP]["s"]["valid"] = False
    assert z.persistence(h, T) == {"structure": 2, "pressure": 1}
    h[T]["s"]["valid"] = False
    h[T]["p"]["name"] = NA
    assert z.persistence(h, T) == {"structure": NA, "pressure": NA}


def test_tide_and_streak_packet():
    r = f.collect(NOW, get=mock_get())
    doc = f.zones.confirmed([90, 92, 108, 110], f.iso(T))
    h = f.update_history(f.update_history([], r), r)
    f.zones.sync(r, h, doc, f.C["zones"])
    assert len(h) == 1
    assert r["persistence"]["structure"] == 1
    js(
        """
    const {z,confirmed}=shared(r.zones)
    const v=evaluate(r,[],c,z,confirmed,now)
    const txt=packet(r,v)
    assert(txt.includes("Cycle Tide (1D / 1W): "+r.cycle_tide.name))
    assert(txt.includes("Structure 1 observed close"))
    assert(txt.includes("7D ago"))
    assert.equal(v.points[0].s.regime,NA)
    assert.equal(streak(8),"8 consecutive closes · 1d 4h observed")
    assert(!/undefined|null|NaN/.test(txt))
    const old=evaluate(r,[],c,z,confirmed,now+24*H)
    assert(!old.tide && !old.counts)
    """,
        r,
    )

"""Send changes only. The state contains public labels, never Telegram identifiers."""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".github/telegram-state.json"
DOCS = ROOT / "docs"
SGT = timezone(timedelta(hours=8))
NA = "DATA UNAVAILABLE"
TITLES = {
    "DECLINE DEVELOPING": "🔴 Decline Developing",
    "REBOUND DEVELOPING": "🟢 Rebound Developing",
    "CONFIRMED RANGE": "🔵 Confirmed Range",
    "UNRESOLVED": "🟡 Unresolved",
}


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def incident(old, reason):
    # One warning per continuous outage. Keep the last real regime for recovery.
    return {**old, "failure": True}, [] if old.get("failure") else ["⚠️ System failure\n" + reason]


def assess(r, old, now, freshness):
    slot = datetime.fromisoformat(r["asof"])
    age = now - datetime.fromisoformat(r["generated"])
    if slot > now or age < -timedelta(seconds=freshness["clockSkewSeconds"]):
        return incident(old, "Invalid HUD timestamp.")
    if now >= slot + timedelta(hours=4, minutes=freshness["graceMinutes"]["4h"]) or age > timedelta(
        minutes=freshness["snapshotStaleMinutes"]
    ):
        return incident(
            old,
            "Refresh overdue. Last close "
            + slot.astimezone(SGT).strftime("%d %b %H:%M SGT")
            + ". Check Update BTC Regime.",
        )
    point = next(x for x in r["progression"] if x["hours"] == 0)
    s = point["s"]
    regime = s["regime"]
    status = s["status"]
    price = r["close"]
    if (
        point["slot"] != int(slot.timestamp() * 1000)
        or not isinstance(price, (int, float))
        or not price > 0
        or regime not in TITLES
        or point["p"]["name"] == NA
        or r["cycle_tide"]["name"] == NA
        or (status in ("Confirmed", "Review due") and not s["valid"])
        or any(key in r["errors"] for key in ("4h", "1d", "1w"))
    ):
        return incident(
            old,
            "Critical closed-price, spot, leverage or cycle data unavailable. Check the health badge.",
        )
    new = {**old, "failure": False}
    notes = []
    review = status if status != "Confirmed" else ""
    if review and review != old.get("review"):
        notes.append("🟠 Zone review — " + review + "\nCheck the shared support and resistance bands.")
    new["review"] = review
    if s["valid"]:
        if old.get("regime") and old["regime"] != regime:
            notes.append(
                TITLES[regime] + "\nPreviously " + old["regime"].title() + ". " + s["detail"] + "."
            )
        new["regime"] = regime
    if notes:
        notes.append(
            f"BTC/USDT {price:,.2f} · {slot.astimezone(SGT):%d %b %H:%M SGT} · PACK #{r['pack_number']}"
        )
    return new, notes


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def send(message):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise SystemExit("Telegram credentials missing.")
    data = urllib.parse.urlencode(
        {"chat_id": chat, "text": message, "disable_web_page_preview": "true"}
    ).encode()
    try:
        with urllib.request.build_opener(NoRedirect).open(
            f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=15
        ) as response:
            result = json.load(response)
            if result.get("ok") and str(result["result"]["chat"]["id"]) == chat:
                print("Telegram accepted the message for the configured chat.")
                return
    except Exception:  # noqa: BLE001 - never expose the request URL
        # Transport errors can contain the tokenized request URL. Never log them.
        raise SystemExit("Telegram transport failed. Check bot access and secrets.") from None
    raise SystemExit("Telegram delivery unconfirmed. Check bot access and secrets.")


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    owner, name = repo.split("/")
    url = f"https://{owner}.github.io/{name}/"
    actions = f"https://github.com/{repo}/actions"
    mode = os.environ.get("ALERT_MODE", "check")
    if mode == "test":
        send(
            "✅ BTC Regime HUD v1.2.4 — Telegram test\nAlerts connected. This is a one-time test.\n"
            + url
        )
        return
    old = read(STATE) if STATE.exists() else {}
    if mode == "failed":
        new, notes = incident(old, "Collection or publication failed. Check GitHub Actions.")
    else:
        try:
            new, notes = assess(
                read(DOCS / "regime_data.json"),
                old,
                datetime.now(UTC),
                read(DOCS / "config.json")["freshness"],
            )
        except (OSError, ValueError, KeyError, TypeError, StopIteration, AttributeError):
            new, notes = incident(old, "HUD snapshot missing or unreadable.")
        if mode == "watch" and old.get("failure") and not new.get("failure"):
            # A committed snapshot is insufficient evidence of a successful deploy.
            return
    if notes:
        send("\n".join(notes + [actions if new["failure"] else url]))
    else:
        print("No new alert.")
    if old != new:
        STATE.write_text(json.dumps(new, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()

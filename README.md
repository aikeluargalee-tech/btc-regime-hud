# BTC Regime HUD v1.2.4

A mobile BTC/USDT monitor for closed-candle structure, spot flow, leverage, volatility and macro observations. Python collects 13 public feeds. Python evaluates shared zones from docs/zones.json and publishes a static page for all devices. There are no API keys, trade orders, position sizes or AI requests. Copying puts the prompt and observations on your clipboard.

## Publish in three steps

1. Create an **empty public repository** named `btc-regime-hud` on GitHub. Leave the README, license and .gitignore boxes unchecked. In PowerShell, open the project folder containing this README. Replace `YOUR_USERNAME` below with your GitHub username. For an extracted ZIP, first run `git init -b main`, `git add .` and `git commit -m "Build BTC Regime HUD v1.2.4"`. The supplied local Git checkout already has that commit.

   ```powershell
   git remote add origin https://github.com/YOUR_USERNAME/btc-regime-hud.git
   git push -u origin main
   ```

2. Open **Settings → Pages → Build and deployment → Source → GitHub Actions**. Enable Actions under **Settings → Actions → General** if disabled. The workflow requests contents write access for its snapshot commit and Pages write and ID token access for deployment. Repository rules must permit the Actions bot to update the snapshot, history and shared zones on main.
3. Open **Actions → Update BTC Regime → Run workflow → main → Run workflow**. Check both jobs, then follow the deployment URL or open `https://YOUR_USERNAME.github.io/btc-regime-hud/`. Expand the health badge to check the feeds. A successful deployment can contain partial data. The first snapshot starts the history.

The UTC schedule is `5 0,4,8,12,16,20 * * *`, targeting 00:05, 04:05, 08:05, 12:05, 16:05 and 20:05 SGT. Runs can start late. **Trigger Refresh** opens the workflow page for a signed-in manual run. After changing code or thresholds, run the workflow again to publish.

## Run locally

Python 3.11+ and Node.js 20+ on PATH are needed for the tests. The collector uses only the Python standard library. From the repository root, run the following commands.

```powershell
python -m pip install -r requirements.txt
python -m pytest -q
python -m http.server 8000 --bind 127.0.0.1 --directory docs
```

Open [the local dashboard](http://127.0.0.1:8000/). The starter contains no market values. To collect live readings, run `python scripts/fetch_regime_data.py` in a second terminal in this folder and reload. This updates both JSON files. Tests use mocked responses, block network access and exercise the actual JavaScript with Node.

## Read the HUD

**Cycle Tide** compares the latest completed daily close with the 200-day SMA and the latest completed weekly close with both the 50-week and 200-week SMAs. All above gives Bullish Tide, all below gives Bearish Tide, mixed or equal gives Transitional. Missing inputs give DATA UNAVAILABLE. This descriptive convention has no effect on the structural regime or Pressure Tilt.

**Persistence** counts matching consecutive 4H observations separately for each label. The elapsed span runs from the first observed close to the latest. Three closes span eight hours. Repeated runs in one slot count once. A gap, unavailable reading or changed label ends the streak. History is limited to 180 slots and recalculated using the current zones. Simulations omit persistence. Time inside the boundaries is a separate price measurement. The 7D comparison needs an observation exactly 168 hours earlier.


The header badge and first line of the clipboard packet identify the same build. The starter is PACK #0. Every completed collection advances the counter once, including manual refreshes and zone changes within a single 4H slot. Copying, reloading and simulations never advance it. Build times use UTC / SGT with seconds. Candle closes use SGT (UTC+8).

- Select **Update Zones on GitHub** and sign in to GitHub with repository write access. Open **Run workflow** on main. Enter four positive numbers in ascending order (support low, support high, resistance low, resistance high), using decimal points without commas. Submit once. The workflow validates, timestamps, refreshes the collector and deploys the result. Invalid values leave the previous publication unchanged.
- Shared levels and their history are public. The page shows candidate levels separately. No browser token or local storage is needed. For a temporary simulation, append `?s=low-high&r=low-high` with numeric bounds. The packet labels a simulation and the shared file stays unchanged. Remove the query to restore the shared view.
- The same confirmed zones apply to the current, 24H, 72H and 7D comparisons. Missing exact slots stay unavailable until history builds. The collector keeps one entry per 4H slot for 30 days, capped at 180. A repeated manual run cannot add an extra stabilization period. The chart uses 84 closed bars plus 42 earlier bars for historical comparisons.
- A break needs two consecutive 4H closes or a daily close beyond the outer edge. Returning inside within two more bars records a failed break. A range needs 72 hours inside and two defenses per side. A touch must close back beyond the inner edge on a subsequent bar within eight hours. Another test requires 12 hours and a 0.75% reset. A 5% overshoot flags the zones for review and suppresses the verdict. A 30-day reminder prompts a review.
- Pressure precedence runs from unavailable through recovery, deleveraging, downside pressure, stabilization, potential absorption and balanced. Python records the zone-independent evidence. Python promotes recovery only after a confirmed upside break. A flush on either horizon excludes recovery. Stabilization needs two consecutive qualifying slots.
- **Copy Master Prompt + Data Packet** includes the integrity status, SGT timestamps, zone history comparisons and two external checks for ETF fund composition and event risk. Paste it into an AI with web access. Without web access those checks stay unavailable.

## Data and maintenance

Edit [docs/config.json](docs/config.json) for thresholds. Percent changes use percentage units. The values are monitoring heuristics with no proven predictive performance. The last closed daily close anchors all three SMA distances. Realized volatility uses 30 daily log returns, sample deviation and annualization by √365.

[Binance spot](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints) supplies OHLCV and taker buys. [OKX](https://www.okx.com/docs-v5/en/) supplies native BTC OI and BTC taker volume for BTC-USDT-SWAP. Changes use matching completed hourly buckets at the same 4H boundary as price. Current OI and indicative funding are separately timestamped. Only settlements drive funding classification. The [OKX funding formula](https://www.okx.com/en-us/help/perps-funding-fee-mechanism) can produce +0.010% near spot. [Deribit](https://docs.deribit.com/api-reference/market-data/public-get_volatility_index_data) uses an eight-day buffer for the exact seven-day DVOL change.

[FRED](https://fred.stlouisfed.org/) displays each observation date. The spread uses the latest fresh common date. US federal holidays and weekends are excluded from lag estimates. Stale macro data affects only macro. A blocked OKX feed leaves price and spot intact. Missing readings carry DATA UNAVAILABLE and a reason. A missed 4H update suppresses the current verdict after its grace period. The snapshot itself becomes stale after eight hours.

## Private Telegram alerts

Set repository Actions secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` for a bot you have started in Telegram. Keep credentials outside the checkout and backups. A restored repository needs new secret configuration. To verify delivery, open Actions → BTC Telegram Alerts → Run workflow on main and tick the test box. Leave it unchecked for a normal check.

After Update BTC Regime or Set S/R Zones finishes on main, the alert workflow compares the current closed structural label with the last valid one. It sends one message for a new decline, rebound, range or unresolved state, a zone review warning or escalation, or the start of a critical outage. A failed collection or deployment, overdue close, unreadable snapshot, or missing required structure, cycle or pressure evidence counts as an outage. Secondary feed warnings remain on the HUD. A healthy run silently resets the outage flag. Pressure changes alone, unchanged labels and repeated failures stay quiet. After a zone edit the new boundaries can change the label.

The separate watchdog targets 27 minutes past each four-hour UTC boundary. It checks the repository snapshot against the HUD freshness rules. It shares GitHub Actions infrastructure, so a scheduler-wide outage can also prevent notifications. Check the live timestamp and Actions history if uncertain. Telegram delivery is best effort. A failed send leaves the last public labels in `.github/telegram-state.json` unchanged for the next check. A crash after delivery but before saving state can repeat an alert. The test box bypasses state and sends once per requested run.

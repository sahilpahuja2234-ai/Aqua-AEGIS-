# 4D. Live pages and TV view (Days 5 to 6)

**Done when:** the TV view is readable from 3 metres and goes grey when data
is stale.

| Page | File | Shows |
|---|---|---|
| Live Monitoring | `dashboard/pages/7_Live_Monitoring.py` | Status strip (online/offline, calibration per sensor, maintenance, 24 h completeness, DO not fitted); four tiles against their limits; screening prediction with the out-of-range badge and SHAP bars (Association); 24 h and 7-day trends with events shaded; event table; CSV export. Refreshes every 15 s (`st.fragment(run_every=15)`) |
| Sensor Node | `dashboard/pages/8_Sensor_Node.py` | Device registry; maintenance-mode switch; calibration history with error vs reference; H1–H8 measured beside target; completeness per day and gaps; drift checks; bench test log |
| TV view | `dashboard/pages/9_TV_View.py` | Four large tiles, limit status, reading age, "Screening only, not a drinking-water safety certificate". No "safe" wording, no ML class. Grey after 5 minutes without data, on a fault flag, in maintenance mode or if the database is down. Turbidity is a change indicator, never a pass against 1 NTU |

All values come from PostgreSQL via `dashboard/live_common.py`. Every value
carries one of the five labels.

The report sections cited by the prompt (10.2 to 10.4) are numbered V-K in
our copy; the pages follow V-K.

## Display rules and where they come from

| Rule | Value | Source |
|---|---|---|
| Stale / offline | no reading for 5 min | Report V-F and Table XI |
| Refresh | 15 s | Report V-K (10–15 s) |
| pH status | within / outside 6.5–8.5 | IS 10500:2012 as quoted in report II-B |
| EC status | reading only | IS 10500 sets no EC limit; derived TDS is never judged against 500 mg/L (V-G) |
| Temperature | reading only | No limit applies |
| Turbidity | last 15 min vs median of the previous 24 h; "Rising (cloudier)" beyond ±5 % | Report V-G: change indicator, relative index. **The 5 % band is a display setting, not a water limit: TODO set it from the H3 bench data** |

## Run it

On the server laptop (the dashboard reads `DATABASE_URL` from `.env`):

```bash
streamlit run dashboard/app.py --browser.gatherUsageStats false
```

`dashboard/app.py` belongs to Member 3. Pages in `dashboard/pages/` are
picked up automatically. **If Member 3 switches to `st.navigation`, they must
add pages 7 to 9 to it.** Until `app.py` exists, a page can run on its own:

```bash
streamlit run dashboard/pages/9_TV_View.py --browser.gatherUsageStats false
```

## TV setup

1. Connect the non-smart TV to the spare laptop or Raspberry Pi over HDMI.
   Set the output to the TV's native 16:9 resolution (usually 1920×1080).
2. Turn off sleep, screen blanking and the screensaver on that machine.
3. Open the TV view full screen (replace the IP with the server laptop's):

```bash
chromium --kiosk "http://192.168.1.50:8501/TV_View?embed=true"
```

   `?embed=true` hides Streamlit's menu. Add `&device=node-01` for another
   device.
4. **Readability check (the "Done when"):** stand 3 m away with Member 3.
   Both of you must read all four values, the reading age and the screening
   line without moving closer. Write the result and the TV size on the bench
   sheet.
5. **Stale check:** unplug the node (or stop ingestion) and time it. The
   board must turn grey with "No current data" within 5 minutes plus one
   refresh (at most 5 min 15 s). Plug it back in; colour returns within one
   minute.

Screenshots at 1920×1080 with **synthetic test data** (not node readings):
`img/tv_view_fresh_synthetic.png` and `img/tv_view_stale_synthetic.png`.

## Tests

`python -m pytest tests/test_live_pages.py` renders each page against the
test database and checks: fresh vs stale vs fault vs maintenance vs database
down; the screening line is always there; the word "safe" never appears;
no model class (`live_prediction.pred_class`) reaches the TV; turbidity
never shows as NTU; out-of-range predictions are greyed with no class;
simulator rows are labelled synthetic and grey the TV; the maintenance
switch opens and closes a `device_maintenance` window (the interface in
`db/schema.sql`); `--check-schema` passes on `db/schema.sql`.

## Handover message (to everyone)

```
DONE: 4D
How to run it: streamlit run dashboard/app.py; TV: chromium --kiosk "http://<server>:8501/TV_View?embed=true"
What you can use now: Live Monitoring, Sensor Node and TV view pages
Still missing: event list needs workers/monitor.py running; prediction box needs workers/inference.py (see INTERFACE_NOTES item 4)
```

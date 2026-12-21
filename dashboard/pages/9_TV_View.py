"""TV view for the 16:9 LED TV beside the tap (prompt 4D).

Open full screen on the TV laptop or Raspberry Pi, for example:
    chromium --kiosk "http://<server-ip>:8501/TV_View?embed=true"

Rules (sprint plan, "Tap and TV setup"):
  - four large tiles, limit status, reading age and the screening line;
  - never the word "safe", and no ML class (the model learned from CPCB
    river stations, not treated tap water);
  - grey after 5 minutes without data or on a fault flag;
  - turbidity is a change indicator, never a pass against 1 NTU.
Add ?device=node-01 to the address to choose another device.
"""

import html
import sys
from datetime import timedelta
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dashboard import live_common as lc  # noqa: E402

st.set_page_config(page_title="Aqua Aegis TV", layout="wide",
                   initial_sidebar_state="collapsed")

# Sizes use vw so the layout scales with the TV width. At 1920 px wide,
# values are about 140 px tall and labels about 45 px, which stays readable
# from 3 m on a 32-43 inch TV.
st.markdown("""
<style>
header, footer, [data-testid="stToolbar"], [data-testid="stSidebar"],
[data-testid="collapsedControl"], [data-testid="stSidebarCollapsedControl"]
  {display:none !important;}
.stApp {background:#0b1d2a;}
.block-container {padding:1.2vw 2vw !important; max-width:100% !important;}
.tv-head {display:flex; justify-content:space-between; align-items:baseline;
  color:#e9f1f7; font-size:2.3vw; font-weight:600; margin-bottom:1vw;}
.tv-head .age {font-size:2.3vw; font-weight:700;}
.tv-tiles {display:grid; grid-template-columns:repeat(4,1fr); gap:1.2vw;}
.tv-tiles .tile {border-radius:1vw; padding:1.4vw 1.4vw; background:#12344a;
  color:#ffffff; border:0.35vw solid #3b7ea1; min-height:22vw;}
.tv-tiles .tile.within {border-color:#57b8e6;}
.tv-tiles .tile.outside {border-color:#ffb347; background:#4a3312;}
.tv-tiles .tile.info {border-color:#8fa9bb;}
.tv-tiles .tile.grey {background:#3a3a3a; color:#a8a8a8; border-color:#6b6b6b;}
.tv-tiles .title {font-size:2.4vw; font-weight:600;}
.tv-tiles .value {font-size:7.2vw; font-weight:800; line-height:1.15;}
.tv-tiles .unit {font-size:2.4vw; font-weight:600; margin-left:0.6vw;}
.tv-tiles .status {font-size:1.7vw; line-height:1.3;}
.tv-tiles .label {font-size:1.25vw; opacity:0.75; margin-top:0.6vw;}
.tv-grey {background:#5a5a5a; color:#ffffff; font-size:2.6vw; font-weight:800;
  text-align:center; padding:0.9vw; border-radius:0.8vw; margin-bottom:1vw;}
.tv-foot {color:#ffffff; font-size:2.4vw; font-weight:700; text-align:center;
  margin-top:1.4vw; padding:0.8vw; border:0.25vw solid #8fa9bb;
  border-radius:0.8vw;}
.tv-note {color:#b8cad6; font-size:1.6vw; text-align:center; margin-top:0.6vw;}
</style>
""", unsafe_allow_html=True)

device_id = st.query_params.get("device", lc.DEFAULT_DEVICE)


@st.fragment(run_every=lc.REFRESH_SECONDS)
def tv_board():
    now = lc.now_utc()
    try:
        maintenance = lc.maintenance_on(device_id)
        latest = lc.latest_reading(device_id)
        recent = lc.readings(device_id, now - lc.BASELINE_WINDOW
                             - lc.RECENT_WINDOW - timedelta(minutes=1))
        v_clear = lc.latest_v_clear(device_id)
        db_error = None
    except Exception as e:  # database down: show grey board, not a crash
        maintenance, latest, recent, v_clear = False, None, None, None
        db_error = f"Database not reachable ({type(e).__name__})"

    tiles, grey = lc.build_tiles(latest, recent, now, v_clear, maintenance)
    if db_error is None and grey is None and latest is not None \
            and lc.is_synthetic(latest.get("fw")):
        db_error = "Test mode: simulator data, not the sensor node"
    if db_error:
        grey = db_error
        for t in tiles:
            t.kind = "grey"
    age = lc.fmt_age(lc.age_of(latest["ts"], now)) if latest else "no reading yet"
    st.markdown(
        f'<div class="tv-head"><span>Aqua Aegis water monitor · '
        f'{html.escape(device_id)}</span>'
        f'<span class="age">Last reading: {html.escape(age)}</span></div>',
        unsafe_allow_html=True)
    if grey:
        st.markdown(f'<div class="tv-grey">{html.escape(grey)}</div>',
                    unsafe_allow_html=True)
    st.markdown(lc.tiles_html(tiles, "tv-tiles"), unsafe_allow_html=True)
    st.markdown(f'<div class="tv-foot">{html.escape(lc.SCREENING_LINE)}.</div>'
                '<div class="tv-note">The sensors do not measure bacteria, '
                'BOD, nitrate or metals. For laboratory follow-up only.</div>',
                unsafe_allow_html=True)


tv_board()

# Data cards

Written 5 December 2026. **Basis:** the three CPCB files were seen only as 19-row samples
(all CPCB event rows belong to station MPCPCB001); the two NWMP PDFs were read in full; the
nitrogen file was seen only as a text extract. Figures marked "sample" must be replaced with
figures from `data/load_report/load_report.txt` after running on the full files.

## What is loaded

| File | Contents | Loaded? | Why |
|---|---|---|---|
| updated station master.csv | One row per CPCB station: position, district, type hints, event counts, rain cell | Yes, into `station` | Every sample needs its station |
| water_quality_events.csv | One row per station and date, lab values | Yes, into `sample` | Main dataset; also cross-checks the rainfall file |
| water_quality_events_with_rainfall.csv | Same columns plus rainfall features | Yes, into `sample` and `sample_context` | Supplies `rain_7d/30d/90d`; rows found in only one of the two files are kept |
| nwmp-physicochemical.pdf | Annual 2024 min/max per river station | Yes, source `nwmp2024_physico` | Supplementary |
| bacteriological PDF | Annual 2024 coliform statistics per station | Yes (fecal coliform only), source `nwmp2024_bacterio` | Supplementary |
| nitrogen file | Annual 2024 nitrogen statistics | **No** | Only a text extract was available; blank cells collapse, so values cannot be assigned to columns |

## 1. CPCB station master

- **Source:** the file says "CPCB (NWDP export)" for station, district, tehsil and coordinates.
  Other columns appear to be added by the team's processing.
- **Licence:** TODO. Not stated in the file. Record the licence shown on the NWDP download page.
- **Loaded fields:** `station_id`, `station_name` to `name`, `state`, `district`,
  `latitude`/`longitude` to `lat`/`lon` (decimal degrees; datum assumed WGS84, not stated).
- **Not loaded:** 27 other columns (LGD code, tehsil, type hints, rain cell, co-location, notes).
- **Coverage (sample):** 19 stations, Madhya Pradesh; `first_date` 2018-01-01 to
  `last_date` 2021-12-31; `n_events` sums to 677 for these 19.
- **Limitations:** no river basin (the file says River/Basin is "-" everywhere), so
  `station.basin` is empty; `water_body_name` empty; water body type "unverified"; at least
  one station has a groundwater/surface type conflict (MPCPCB017); several stations are
  within 1 km of each other and share a rain cell.

## 2. CPCB event files

- **Source:** team-processed combination of CPCB chemistry, bacteriology and physical files
  (`match_status`, `source_period` = "2018-2020 files (named 1961-2020)"). These are not
  untouched raw exports.
- **Licence:** TODO, as above.
- **Loaded** (`stat` = `inst`, source `cpcb_event`):

| Source column | `sample` column | Unit | Factor | Filled (sample, of 19) |
|---|---|---|---|---|
| (none) | temp_c | - | - | **0: no column** |
| ph | ph | pH | 1 | 19 |
| ec_uScm | ec_us_cm | uS/cm | 1 | 11 (none in 2019) |
| do_mgL | do_mg_l | mg/L | 1 | 19 |
| bod_mgL | bod_mg_l | mg/L | 1 | 18 |
| nitrate_n_mgL | nitrate_mg_l | mg/L **as N** | 1 | 11 (none in 2019) |
| fecal_coliform_mpn | fecal_coliform | MPN, per 100 mL assumed | 1 | 19 |
| tds_mgL | tds_mg_l | mg/L | 1 | **0** |
| turbidity_ntu | turbidity_ntu | NTU | 1 | 11 (none in 2019) |

- **Not loaded:** ammonia, total coliform, hardness, metals and other columns with no place
  in `sample`; derived columns (season, completeness, flags).
- **Rainfall file:** `rainfall_7d/30d/90d` go to `sample_context` (label "Derived"). A window
  whose `complete_*` flag is not 1 is left empty; if 7 d > 30 d or 30 d > 90 d all three are
  blanked.
- **Coverage (sample):** one station, 2019-04-27 to 2020-11-23. No two rows share
  `station_id` + `sample_date`. The team's figure of about 7,718 records is **not verified**.
- **Limitations:** no temperature; no TDS in the sample; irregular, roughly monthly dates;
  sampling method and depth "not provided in source"; fecal coliform is only 1 or 2 in the
  sample (possibly a reporting floor, not confirmed).

## 3. NWMP-2024 physicochemical PDF

- **Source:** "Water Quality Data of River for PhysicoChemical Parameters Monitored under
  NWMP-2024". PDF metadata: author "Mahipal", made with Excel, 16 March 2026.
  TODO: download page URL and publisher.
- **Licence:** TODO. Not stated in the file.
- **Loaded:** temperature (deg C), DO, BOD, TDS (mg/L), pH, conductivity (umho/cm = uS/cm).
  Turbidity is headed **mg/L**, not NTU, so it is not loaded unless you pass
  `--nwmp-turbidity-is-ntu` after confirming. Not loaded: COD, counts, means, StdDev, Z-score.
- **Coverage:** 2,079 stations in 32 states/UTs (157 in Madhya Pradesh); 4,158 rows. Filled:
  temp 98 %, pH 100 %, EC 97 %, DO and BOD about 100 %, TDS 96 %, turbidity 94 % if enabled.
- **Observed ranges:** pH 2 to 9.8; DO 0.3 to 26 mg/L; EC 5 to 115,780 uS/cm; temperature
  0 to 43.
- **Limitations:** annual extremes, no dates. A "min" row is not a water sample: its values
  can come from different visits. BOD equals 1.0 in 1,000 rows and is never lower, which
  suggests a reporting floor (not confirmed). Extreme values are kept, not judged. 15
  stations have degree-minute-second coordinates that are blanked (TODO). Basin names are
  inconsistent ("MEDIUM AND MINOR", "MEDIUM & MINOR" are not basins).

## 4. NWMP-2024 bacteriological PDF

- **Source:** "Water Quality Data of River for Parameters Bectological Monitored under
  NWMP-2024" (spelling as printed). Metadata as above. **Licence:** TODO.
- **Loaded:** fecal coliform min and max (MPN/100 mL). Not loaded: total coliform, fecal
  streptococci, E. coli, median, StdDev, location counts.
- **Coverage:** 1,914 stations (157 in Madhya Pradesh); 1,892 have fecal coliform (3,784
  rows); 22 have none (44 rows rejected as empty).
- **Limitations:** annual extremes; values span 2 to 1.6 billion, so check outliers before
  use and consider a log scale; 5 stations have 0,0 coordinates (blanked).

## 5. NWMP-2024 nitrogen file

- **Source:** "Water Quality Data of Rivers for Parameters Nitorgen Indicators Monitored
  under NWMP-2024" (as printed). **Licence:** TODO.
- **Fields named in the text:** ammoniacal-N, nitrate-N, nitrite-N, phosphate, total
  Kjeldahl nitrogen, total organic nitrogen.
- **Coverage, units per column, limitations:** TODO until the PDF is supplied.

## Station identity

NWMP stations are stored as `NWMP-<STN code>`; no mapping to `MPCPCB...` IDs was found.
In the sample, 12 of 19 CPCB stations have an NWMP station within 100 m, mostly at identical
coordinates (rule `SAME_LOCATION_AS_CPCB_STATION`). Nothing is merged. **ML must put such
pairs in the same fold**, or "held-out" stations will not really be held out.

## Validation rules

| Kind | Rules |
|---|---|
| Row rejected | unknown station, unreadable or future date, year differs from date, station without id or name, NWMP row with no loadable value, repeated NWMP station |
| Value blanked | not a number; temperature outside 0 to 50; pH outside 0 to 14; negative amounts; NWMP min greater than max; bad or 0,0 coordinates; "0"/"-" as district or basin; incomplete or decreasing rain windows |
| Not loaded | NWMP turbidity while its unit is unconfirmed |
| Load stops | duplicate station+date or event_id; two event files giving different values; missing columns; changed PDF header |
| Warning only | coordinates differ from master; parameter count differs from `n_numeric_params`; event count differs from master; source's own suspicious flag; NWMP station on a CPCB station |

No upper limits are applied except temperature and pH. TODO: team to approve more.

## Column meanings not confirmed

1. `nitrate_n_mgL` / NWMP "NitrateN": stored as nitrate-N. The BIS limit of 45 mg/L used by
   the WQI is, as far as we know, expressed as NO3 (verify in IS 10500). NO3 = N x 4.4268.
2. `fecal_coliform_mpn`: per 100 mL assumed; meaning of the repeated 1 and 2.
3. `ec_uScm` and NWMP conductivity: referenced to 25 deg C or not.
4. NWMP "Turbidity (mg/L)": NTU or really mg/L.
5. `rainfall_*`: unit (mm assumed), gridded product, whether the sample day is included.
6. `rainy_days_30d`: threshold; it differs from the `ge1mm` and `ge0p1mm` columns.
7. `complete_7d/30d/90d`: assumed 1 means the whole window was available.
8. `n_numeric_params`: says 10 for MPCPCB001_20200125 but 9 numeric columns are filled.
9. "appearance-word token(s) ... (2020 export defect)": which columns were affected.
10. `phase2_physical_added`, `phase2_row_added`, `phase2_physical_only_events_added`.
11. `gw_param_profile`, `scope`, `station_type_hint`, `name_keyword_hint`: whether any
    groundwater station must be excluded.
12. `rain_station_id`: a grid-point id or a rain gauge.
13. NWMP "No of Location Monitored" (number of visits?) and "Z-Score".

## If duplicates exist

The loader stops and writes every duplicated row to `data/load_report/duplicates.csv`.
First look at them. If they are two real samples from one day, apply this change (tested on
an empty schema; **not applied**) and number the copies in `replicate_no`; the loader then
needs a matching edit. If they are the same record twice, decide with the team which to keep.

```sql
BEGIN;
ALTER TABLE sample ADD COLUMN replicate_no SMALLINT NOT NULL DEFAULT 1 CHECK (replicate_no >= 1);
ALTER TABLE sample DROP CONSTRAINT sample_station_id_sample_date_year_stat_source_key;
ALTER TABLE sample ADD CONSTRAINT sample_natural_key
    UNIQUE NULLS NOT DISTINCT (station_id, sample_date, year, stat, source, replicate_no);
COMMIT;
```

"""Read the NWMP-2024 river PDFs into annual 'min' and 'max' sample rows.

Owner: Member 1 (data/DB)
Columns are found by their printed header text and unit, not by position, so a changed
layout raises an error instead of loading numbers into the wrong column.
"""
import re

from etl.rules import PARAMS, clean_value, to_float

YEAR = 2024

# source value -> {sample column: (accepted header names, required unit text, factor)}
SPECS = {
    "nwmp2024_physico": {
        "temp_c": (("temperature",), "°c", 1.0),
        "do_mg_l": (("dissolvedoxygen",), "mg/l", 1.0),
        "ph": (("ph",), "", 1.0),
        "bod_mg_l": (("bod",), "mg/l", 1.0),
        "ec_us_cm": (("conductivity",), "umho/cm", 1.0),       # 1 umho/cm = 1 uS/cm
        "turbidity_ntu": (("turbidity",), "mg/l", 1.0),        # header unit is NOT NTU
        "tds_mg_l": (("totaldissolvedsolids",), "mg/l", 1.0),
    },
    "nwmp2024_bacterio": {
        "fecal_coliform": (("fecalcoliform",), "mpn/100ml", 1.0),
    },
    # Not yet tried on the real PDF: only a text extract of it was available.
    "nwmp2024_nitrogen": {
        "nitrate_mg_l": (("nitraten", "nitrate-n", "nitrate"), "mg/l", 1.0),  # stored AS N
    },
}

ID_COLUMNS = {"stncode": "code", "monitoringlocation": "name", "latitude": "lat",
              "longitude": "lon", "riverbasin": "basin", "district": "district",
              "statename": "state"}

STATES = (
    "Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar",
    "Chandigarh", "Chhattisgarh", "Daman and Diu, Dadra and Nagar Haveli", "Delhi", "Goa",
    "Gujarat", "Haryana", "Himachal Pradesh", "Jammu & Kashmir", "Jharkhand", "Karnataka",
    "Kerala", "Ladakh", "Lakshadweep", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Puducherry", "Punjab", "Rajasthan",
    "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand",
    "West Bengal")


def _squash(text):
    text = (text or "").replace("µ", "u").replace("μ", "u")
    return re.sub(r"\s+", "", text).lower()


def read_pdf_tables(path):
    if str(path).lower().endswith(".txt"):
        raise ValueError(
            f"{path}: a text extract cannot be loaded. Blank cells collapse in it, so values "
            "cannot be assigned to columns. Provide the original PDF.")
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        keep_spaces = {"text_keep_blank_chars": True}          # needed by unwrap()
        return [table for page in pdf.pages for table in page.extract_tables(keep_spaces)]


def _find_columns(table, spec):
    """Return {key: column index} from the two header rows."""
    group_row, sub_row = table[0], table[1]
    columns, group, groups = {}, "", []
    for cell in group_row:
        if cell and cell.strip():
            group = cell
        groups.append(_squash(group))
    for i, (a, b) in enumerate(zip(group_row, sub_row)):
        label = _squash(a) + _squash(b)
        if label in ID_COLUMNS:
            columns[ID_COLUMNS[label]] = i
    for column, (names, unit, _) in spec.items():
        for bound in ("min", "max"):
            hits = [i for i, g in enumerate(groups)
                    if g.split("(")[0] in names and unit in g and _squash(sub_row[i]) == bound]
            if len(hits) != 1:
                raise ValueError(
                    f"header '{names[0]} ... {unit}' / '{bound}' found {len(hits)} times. "
                    f"Header cells seen: {[c for c in group_row if c]}")
            columns[(column, bound)] = hits[0]
    missing = set(ID_COLUMNS.values()) - set(columns)
    if missing:
        raise ValueError(f"identity columns not found: {sorted(missing)}")
    return columns


def unwrap(cell):
    """Join the lines of a PDF cell.

    In these PDFs a line wrapped between words ends in a space; a word broken in the middle
    ('TUNGABHADR' / 'A') does not. So the lines are simply concatenated.
    """
    return " ".join("".join((cell or "").split("\n")).split())


def _text(cell, column, log, source, row, key):
    value = unwrap(cell)
    if value in ("0", "-"):
        log.add(source, row, key, "PLACEHOLDER_TEXT", "value_blanked", column, value)
        return None
    return value or None


def _state_name(cell, log, file, row, key):
    squashed = _squash(cell)
    for name in STATES:
        if _squash(name) == squashed:
            return name
    log.add(file, row, key, "STATE_NAME_UNRECOGNISED", "warning", "state", cell)
    return unwrap(cell) or None


def parse_tables(tables, source, log, load_turbidity=False):
    """Return (stations by id, sample dicts). One 'min' and one 'max' row per station."""
    spec = SPECS[source]
    stations, samples, header = {}, [], None
    row_number = 0
    for table in tables:
        top = [[_squash(c) for c in r] for r in table[:2]]
        if header is None:
            header, columns = top, _find_columns(table, spec)
        elif top != header:                 # every page must repeat the same two header rows
            raise ValueError(f"{source}: header differs between pages: {table[:2]}")
        for position, raw in enumerate(table):
            row_number += 1
            first = (raw[0] or "").strip()
            if position < 2:
                continue
            if not first.isdigit():
                log.add(source, row_number, "", "NOT_A_STATION_ROW", "row_rejected",
                        raw=" | ".join(c or "" for c in raw))
                continue
            code_key = f"NWMP-{first}"
            if code_key in stations:
                log.add(source, row_number, code_key, "DUPLICATE_STATION_ROW", "row_rejected",
                        raw=" | ".join(c or "" for c in raw))
                continue
            cell = lambda k: raw[columns[k]]
            lat, lon = (_coordinate(cell(k), limit, log, source, row_number, code_key, k)
                        for k, limit in (("lat", 90), ("lon", 180)))
            if lat == 0 or lon == 0:
                log.add(source, row_number, code_key, "COORD_ZERO_PLACEHOLDER", "value_blanked",
                        "lat,lon", f"{lat},{lon}")
                lat = lon = None
            if lat is not None and lon is not None and not (6 <= lat <= 38 and 68 <= lon <= 98):
                log.add(source, row_number, code_key, "COORD_OUTSIDE_INDIA", "warning",
                        "lat,lon", f"{lat},{lon}")
            stations[code_key] = {
                "station_id": code_key, "name": unwrap(cell("name")),
                "state": _state_name(cell("state"), log, source, row_number, code_key),
                "district": _text(cell("district"), "district", log, source, row_number, code_key),
                "basin": _text(cell("basin"), "basin", log, source, row_number, code_key),
                "lat": lat, "lon": lon}
            samples += _min_max_rows(raw, columns, spec, source, code_key, row_number,
                                     log, load_turbidity)
    return stations, samples


def _coordinate(text, limit, log, source, row, key, name):
    """Decimal degrees only. Stray non-breaking-space junk ('\u00c2') is stripped and logged.

    TODO: degree-minute-second entries are blanked, not converted.
    """
    raw = (text or "").strip()
    cleaned = re.sub(r"[\s\u00a0\u00c2]+", "", raw)
    value, ok = to_float(cleaned)
    if not ok or (value is not None and abs(value) > limit):
        log.add(source, row, key, "BAD_COORDINATE", "value_blanked", name, raw)
        return None
    if cleaned != raw:
        log.add(source, row, key, "COORD_STRAY_CHARACTERS_REMOVED", "warning", name, raw)
    return value


def _min_max_rows(raw, columns, spec, source, key, row, log, load_turbidity):
    values = {"min": dict.fromkeys(PARAMS), "max": dict.fromkeys(PARAMS)}
    for column, (_, _, factor) in spec.items():
        cells = {b: (raw[columns[(column, b)]] or "").strip() for b in ("min", "max")}
        if column == "turbidity_ntu" and not load_turbidity:
            if any(cells.values()):
                log.add(source, row, key, "TURBIDITY_UNIT_UNCONFIRMED", "not_loaded", column,
                        f"min={cells['min']} max={cells['max']}")
            continue
        pair = {b: clean_value(cells[b], column, factor, log, source, row, key)
                for b in ("min", "max")}
        if None not in pair.values() and pair["min"] > pair["max"]:
            log.add(source, row, key, "MIN_GREATER_THAN_MAX", "value_blanked", column,
                    f"min={cells['min']} max={cells['max']}")
            pair = {"min": None, "max": None}
        for bound in ("min", "max"):
            values[bound][column] = pair[bound]
    out = []
    for bound in ("min", "max"):
        if all(v is None for v in values[bound].values()):
            log.add(source, row, f"{key}:{bound}", "NO_LOADABLE_VALUES", "row_rejected")
            continue
        out.append({"station_id": key, "sample_date": None, "year": YEAR, "stat": bound,
                    "source": source, **values[bound]})
    return out

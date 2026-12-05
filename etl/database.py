"""Write validated rows to PostgreSQL. Upserts, so loading twice changes nothing.

Owner: Member 1 (data/DB)
"""
from etl.cpcb import CPCB_SOURCE, LoadError
from etl.rules import PARAMS, RAIN

STATION_COLUMNS = ("station_id", "name", "state", "district", "basin", "lat", "lon")
SAMPLE_COLUMNS = ("station_id", "sample_date", "year", "stat", *PARAMS, "source")


def _upsert_sql(table, columns, conflict, returning=""):
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in columns if c not in conflict)
    return (f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join(f'%({c})s' for c in columns)}) "
            f"ON CONFLICT ({', '.join(conflict)}) DO UPDATE SET {updates} {returning}")


def write_db(con, stations, samples, rain, replace_rain):
    """Upsert everything in the caller's transaction. Keeps sample_id stable across reloads."""
    with con.cursor() as cur:
        if replace_rain:
            cur.execute("SELECT to_regclass('sample_context')")
            if cur.fetchone()[0] is None:
                raise LoadError("table sample_context is missing; run "
                                "psql \"$DATABASE_URL\" -f db/add_sample_context.sql")
        if stations:
            cur.executemany(_upsert_sql("station", STATION_COLUMNS, ("station_id",)),
                            list(stations.values()))
        ids = {}
        if samples:
            cur.executemany(
                _upsert_sql("sample", SAMPLE_COLUMNS,
                            ("station_id", "sample_date", "year", "stat", "source"),
                            "RETURNING sample_id"),
                samples, returning=True)
            for sample in samples:
                ids[(sample["source"], sample["station_id"], sample["sample_date"],
                     sample["stat"])] = cur.fetchone()[0]
                cur.nextset()
        if replace_rain:
            event_ids = [i for k, i in ids.items() if k[0] == CPCB_SOURCE]
            cur.execute("DELETE FROM sample_context WHERE sample_id = ANY(%s)", (event_ids,))
            rows = [{"sample_id": ids[(CPCB_SOURCE, station, day, "inst")], **values}
                    for (station, day), values in rain.items()]
            if rows:
                cur.executemany(_upsert_sql("sample_context", ("sample_id", *RAIN),
                                            ("sample_id",)), rows)
        warnings = []
        for source in sorted({s["source"] for s in samples}):
            cur.execute("SELECT count(*) FROM sample WHERE source = %s", (source,))
            extra = cur.fetchone()[0] - sum(s["source"] == source for s in samples)
            if extra:
                warnings.append(f"{extra} rows with source {source} are in the database but "
                                "not in this load (left untouched)")
    return warnings

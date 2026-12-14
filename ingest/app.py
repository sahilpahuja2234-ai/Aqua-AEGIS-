"""FastAPI endpoint: POST /ingest  (report 7.1, 7.3, Appendix B).

Owner: Member 1 (data/DB)
Run:  uvicorn ingest.app:app --host 0.0.0.0 --port 8000     (needs DATABASE_URL, NODE01_KEY)

Rules applied here (report 7.3): authentication, timestamp window, plausible range,
sensor fault, not calibrated, duplicate. Stuck value, implausible jump and calibration
expired need history, so the report gives them to the monitor worker.
Flagged readings are stored, never dropped. Retried POSTs are harmless.
"""
import hmac
import math
import struct
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, Field, field_validator
from typing import Annotated

from aqua import config
from dotenv import load_dotenv
load_dotenv()
def fits_real(value: float) -> float:
    """The columns are 4-byte REAL. A value outside that range would make the insert fail (500),
    and the node would keep retrying it, so it is refused with 422 instead."""
    try:
        stored = struct.unpack("f", struct.pack("f", value))[0]
    except OverflowError:                   # some Python builds raise, others return infinity
        raise ValueError("too large for a 4-byte float")
    if math.isinf(stored):
        raise ValueError("too large for a 4-byte float")
    if value != 0 and stored == 0:
        raise ValueError("too close to zero for a 4-byte float")
    return value


Real = Annotated[float, Field(allow_inf_nan=False), AfterValidator(fits_real)]   # NaN/inf -> 422


class Reading(BaseModel):
    device_id: str
    ts: int = Field(ge=0)                   # epoch seconds, UTC
    temp_c: Real | None = None
    ph: Real | None = None
    ec_us_cm: Real | None = None
    turb_ntu: Real | None = None
    v_ph: Real | None = None
    v_tds: Real | None = None
    v_turb: Real | None = None
    rssi: int | None = Field(None, ge=config.SMALLINT[0], le=config.SMALLINT[1])
    uptime_s: int | None = Field(None, ge=config.INTEGER[0], le=config.INTEGER[1])
    fw: str | None = Field(None, max_length=64)

    @field_validator("fw")
    @classmethod
    def fw_is_storable(cls, value):
        """PostgreSQL text cannot hold NUL, and a lone surrogate cannot be sent as UTF-8."""
        if value is not None:
            if "\x00" in value:
                raise ValueError("must not contain NUL")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("not valid text")
        return value


def utcnow():
    return datetime.now(timezone.utc)       # one place, so tests can replace it


@asynccontextmanager
async def lifespan(_):
    config.device_keys()                    # stop at start-up if NODE01_KEY is missing
    config.database_url()
    yield


app = FastAPI(title="Aqua Aegis ingestion", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def bad_payload(_: Request, exc: RequestValidationError):
    """422 listing only the field and the reason. FastAPI's default body repeats the bad value,
    and NaN cannot be written as JSON, so the default turned a bad NaN reading into a 500."""
    return JSONResponse(status_code=422, content={"detail": [
        {"field": ".".join(str(part) for part in e["loc"]), "problem": e["msg"]}
        for e in exc.errors()]})


def authenticate(x_api_key: str | None = Header(None)) -> str:
    """Return the device this key belongs to, or 401. Runs before the fields are validated.
    (Text that is not JSON at all is rejected by FastAPI with 422 first; nothing is stored.)"""
    found = None
    for device_id, key in config.device_keys().items():
        if x_api_key and hmac.compare_digest(key.encode(), x_api_key.encode()):
            found = device_id               # no early exit: same work for every key
    if found is None:
        raise HTTPException(401, "bad key")
    return found


EDGE = 1e-9                                 # float rounding: 3.3 - 0.02 is 3.2800000000000002


def quality_flags(r: Reading) -> list[str]:
    flags = []
    for field, (low, high, tag) in config.RANGES.items():
        value = getattr(r, field)
        if value is None:
            flags.append(config.MISSING_FLAG.get(field, f"NO_CAL_{tag}"))
        elif field == "temp_c" and value in config.TEMP_FAULT_VALUES:
            flags.append("FAULT_TEMP")      # a fault, not a range problem: one flag only
        elif not low <= value <= high:
            flags.append(f"RANGE_{tag}")
    top = config.FULL_SCALE_V - config.FAULT_MARGIN_V     # "within 20 mV" includes exactly 20 mV
    for field, tag in config.VOLTAGE_CHANNELS.items():
        volts = getattr(r, field)
        if volts is not None and (volts <= config.FAULT_MARGIN_V + EDGE or volts >= top - EDGE):
            flags.append(f"FAULT_{tag}")
    return flags


def device_time(ts: int) -> datetime:
    """Epoch seconds -> UTC time inside the accepted window, else 422."""
    now = utcnow()
    try:
        when = datetime.fromtimestamp(ts, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise HTTPException(422, "timestamp outside accepted window")
    if when > now + timedelta(minutes=config.MAX_FUTURE_MINUTES) or \
            when < now - timedelta(days=config.MAX_AGE_DAYS):
        raise HTTPException(422, "timestamp outside accepted window")
    return when


# Built once from the single mapping. Columns and placeholders come from config, not input.
_COLUMNS = list(config.PAYLOAD_TO_COLUMN.values()) + ["quality_flags"]
_INSERT = (f"INSERT INTO sensor_reading ({', '.join(_COLUMNS)}) "
           f"VALUES ({', '.join(['%s'] * len(_COLUMNS))}) "
           "ON CONFLICT (device_id, ts_device) DO NOTHING")


@app.post("/ingest")
def ingest(r: Reading, device_id: str = Depends(authenticate)):
    if r.device_id != device_id:            # a valid key, but for another device
        raise HTTPException(401, "bad key")
    when = device_time(r.ts)
    values = [when if name == "ts" else getattr(r, name) for name in config.PAYLOAD_TO_COLUMN]
    with psycopg.connect(config.database_url()) as con:   # a database error gives 500, so the
        cur = con.execute(_INSERT, values + [quality_flags(r)])   # node keeps its buffer
    return {"stored": cur.rowcount == 1}    # 200 either way: retries are safe

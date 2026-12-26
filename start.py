"""Start Aqua Aegis: ingestion API, monitor, inference and dashboard. Ctrl-C stops all.

  python start.py --init-db     first run on an empty database (creates the tables)
  python start.py               normal start, reachable from this computer only
  python start.py --lan         let the ESP32 and other devices on the network connect
  python start.py --sim         also send SYNTHETIC readings (never into a database
                                that holds real node readings)

Reads DATABASE_URL and NODE01_KEY from .env. Stopping any one process stops the rest.
"""
import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API_PORT, UI_PORT = 8000, 8501


class StartError(RuntimeError):
    pass


def commands(lan, sim, model):
    """[(name, argv)] in start order."""
    host = "0.0.0.0" if lan else "127.0.0.1"
    py = [sys.executable, "-u", "-m"]
    out = [("ingest", py + ["uvicorn", "ingest.app:app", "--host", host, "--port", str(API_PORT)]),
           ("monitor", py + ["workers.monitor"])]
    if model:
        out.append(("inference", py + ["workers.inference"]))
    out.append(("dashboard", py + ["streamlit", "run", "dashboard/app.py",
                                   "--server.address", host, "--server.port", str(UI_PORT),
                                   "--server.headless", "true",
                                   "--browser.gatherUsageStats", "false"]))
    if sim:
        out.append(("simulator", py + ["sim.simulate", "--live"]))
    return out


def prepare_database(url, init_db, sim):
    """Check the database; return True if a live model can be served."""
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(url, autocommit=True, connect_timeout=5) as con:
        def has(table):
            return con.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is not None

        if not has("sensor_reading"):
            if not init_db:
                raise StartError("the database has no tables. Run: python start.py --init-db")
            if has("station"):
                raise StartError("the database is only partly set up; use an empty one")
            con.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
            print("tables created from db/schema.sql")
        for table, script in (("sample_context", "add_sample_context.sql"),
                              ("device_maintenance", "add_device_maintenance.sql")):
            if not has(table):
                if not init_db:
                    raise StartError(f"table {table} is missing. Run: python start.py --init-db")
                con.execute((ROOT / "db" / script).read_text(encoding="utf-8"))
        if sim and con.execute("SELECT 1 FROM sensor_reading WHERE coalesce(fw_version, '') "
                               "NOT LIKE 'sim%' LIMIT 1").fetchone():
            raise StartError("--sim refused: this database holds real node readings. "
                             "Use a separate database for the simulator.")

    from workers.inference import load_model
    try:
        with psycopg.connect(url, row_factory=dict_row) as con:
            load_model(con)
    except (RuntimeError, OSError) as e:
        print(f"note: inference NOT started: {e}")
        return False
    return True


def port_busy(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_for_port(port, process, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if process.poll() is not None:
            break
        if port_busy(port):
            return
        time.sleep(0.3)
    raise StartError(f"nothing is listening on port {port}; read the messages above")


def stop(processes):
    for _, p in processes:
        if p.poll() is None:
            p.terminate()
    for _, p in processes:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--init-db", action="store_true")
    ap.add_argument("--lan", action="store_true")
    ap.add_argument("--sim", action="store_true")
    args = ap.parse_args(argv)
    os.chdir(ROOT)

    running = []
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        from dotenv import load_dotenv
        from aqua import config

        load_dotenv(ROOT / ".env")
        url = config.database_url()
        config.device_keys()                       # fails early if NODE01_KEY is empty
        for port in (API_PORT, UI_PORT):
            if port_busy(port):
                raise StartError(f"port {port} is already in use (is it already running?)")
        model = prepare_database(url, args.init_db, args.sim)
        for name, command in commands(args.lan, args.sim, model):
            print(f"starting {name}", flush=True)
            running.append((name, subprocess.Popen(command, cwd=ROOT)))
            if name == "ingest":
                wait_for_port(API_PORT, running[-1][1])
            if name == "dashboard":
                wait_for_port(UI_PORT, running[-1][1])
        print(f"\nready: dashboard http://localhost:{UI_PORT}  "
              f"ingestion http://localhost:{API_PORT}/ingest  (Ctrl-C stops everything)\n",
              flush=True)
        while True:
            for name, p in running:
                if p.poll() is not None:
                    raise StartError(f"{name} stopped (exit code {p.returncode})")
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping")
        return 0
    except ImportError as e:
        print(f"ERROR: {e}. Activate .venv and run: pip install -r requirements.txt")
        return 1
    except Exception as e:                         # any start-up failure: say it, stop children
        print(f"ERROR: {e}")
        return 1
    finally:
        stop(running)


if __name__ == "__main__":
    sys.exit(main())
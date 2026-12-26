# Fresh-machine setup

Needs **Python 3.11**, **PostgreSQL 15 or newer** (with `createdb` and `psql` on the PATH) and Git.
Run every command from the repository folder.

## 1. Get the code and install

```bash
git clone https://github.com/sahilpahuja2234-ai/Aqua-AEGIS-.git
cd Aqua-AEGIS-
python3.11 -m venv .venv
source .venv/bin/activate          # Windows PowerShell: py -3.11 -m venv .venv ; .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 2. Database and secrets

```bash
createdb aqua                      # add -h localhost -U postgres if your install needs it
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Edit `.env`: put your database user and password in `DATABASE_URL`, and the printed text in
`NODE01_KEY`. Some commands below read the shell, not `.env`, so load it too:

```bash
set -a; source .env; set +a        # PowerShell: $env:DATABASE_URL="..." ; $env:NODE01_KEY="..."
```

## 3. Start

```bash
python start.py --init-db          # creates the tables; later just: python start.py
```

Wait for `ready:`, then open http://localhost:8501. Ctrl-C stops everything.
`inference NOT started` is expected until a model is trained (step 5).

## 4. Prove the pipeline with synthetic data (no hardware, no raw files)

Use a separate database so synthetic rows never sit beside real ones. Stop the run from step 3
(Ctrl-C) first. Terminal 1:

```bash
createdb aqua_demo
```

Point `DATABASE_URL` in `.env` at `aqua_demo`, reload it (step 2), then `python start.py --init-db`.
Terminal 2 (activate `.venv` and load `.env` first):

```bash
python -m sim.simulate --backfill --seed 1
python -m workers.monitor --once --lookback-minutes 10080
python -m ml.e7_score --synthetic --baseline-hours 8 --baseline-start \
  "$(python -c 'from datetime import *; print((datetime.now(timezone.utc)-timedelta(hours=23)).isoformat(timespec="seconds"))')"
```

(In PowerShell, run the inner `python -c` alone and paste its output after `--baseline-start`.)
It should score 3 injections and say `SYNTHETIC` at the top. These numbers only show that the
code runs; never put them in the report. Afterwards point `.env` back at `aqua`.

## 5. Real data and models

Raw files are not in the repository. Copy them into `data/raw/`, then follow README
"Loading the data" and "Scoring the water quality". Then:

```bash
python -m ml.experiments --log-db
python -m ml.train_live
python start.py
```

A model that does not beat the majority baseline is not served (report 9.7).

## 6. Real node

`python start.py --lan`, then set the laptop's LAN address and the same `NODE01_KEY` in the
firmware's `secrets.h` (see `firmware/README.md`). Allow port 8000 through the firewall. `--lan`
also exposes the dashboard to the network, so use it only on a network you trust (plain HTTP).

## 7. Score the real injection tests (E7)

```bash
python -m aqua.testlog list
python -m workers.monitor --once --lookback-minutes 10080   # only if the monitor was not running
python -m ml.e7_score --baseline-start "YYYY-MM-DD HH:MM+05:30" --baseline-hours 48
```

The baseline is 48 hours with no intervention. `--lookback-minutes 10080` covers data that
**arrived** in the last 7 days; use a larger number for older tests. Results go to `data/e7/`.

## Tests

```bash
python -m pytest
```

Database tests use a throwaway schema in `DATABASE_URL` and drop it afterwards.
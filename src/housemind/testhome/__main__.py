"""The test home from the command line.

    python -m housemind.testhome csv --nist data data/test-home.csv   # once, on the development PC
    python -m housemind.testhome run --csv /datasets/test-home.csv    # in deploy/test-home.yaml
    python -m housemind.testhome check --csv /datasets/test-home.csv  # end-to-end check (check.py)

``csv`` writes the hourly series of the NIST home in the plain form the replay reads (time in UTC, kW), so
the services image does not need the libraries that read the study's files. Any other home can be replayed
from a CSV of the same form. ``run`` prepares Home Assistant (HA_URL) and replays the home declared in
HOUSE_CONFIG, with the power of the devices HouseMind commands (devices.py); the token, the owner's password
and the replay state stay in TESTHOME_DIR.
"""

import argparse
import csv
import logging
import os
import sys
from pathlib import Path

from housemind.common.config import load_config
from housemind.common.settings import Settings
from housemind.connector.homeassistant import HomeAssistant
from housemind.connector.monitoring import get, post
from housemind.simulation import read_nist, read_series
from housemind.testhome.check import report, run_check
from housemind.testhome.devices import TestDevices
from housemind.testhome.onboarding import TOKEN_FILE, onboard
from housemind.testhome.replay import replay, sensors_to_replay


def write_csv(load, pv, path):
    with open(path, "w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["time", "consumption_kw", "pv_kw"])
        for t in sorted(load):
            values = (load[t], pv.get(t))
            out.writerow([t.isoformat(), *("" if v is None else f"{v:.4f}" for v in values)])


def folder():
    return Path(os.environ.get("TESTHOME_DIR", "/run/housemind/testhome"))


def check(args):
    settings = Settings.from_env()
    config = load_config(settings.house_config)
    load, pv = read_series(args.csv, args.time, args.load, args.pv)
    token = (folder() / TOKEN_FILE).read_text().strip()
    dataset = {"consumption": load, "pv": pv}
    results = run_check(settings, config, dataset, folder() / "replay.json", token, args.timeout_min * 60)
    sys.exit(0 if report(results) else 1)


def run(args):
    base_url = os.environ.get("HA_URL", "http://homeassistant:8123")
    config = load_config(Path(os.environ.get("HOUSE_CONFIG", "houses/test-home.yaml")))
    load, pv = read_series(args.csv, args.time, args.load, args.pv)
    pairs = sensors_to_replay(config, load, pv)
    token = onboard(base_url, folder())

    def write_state(entity, body):
        post(base_url, token, f"states/{entity}", body)

    def read_state(entity):
        try:
            return get(base_url, token, f"states/{entity}")
        except (OSError, ValueError):  # not there yet, or Home Assistant restarting
            return None

    replay(
        lambda: HomeAssistant(base_url, token),
        write_state,
        pairs,
        folder() / "replay.json",
        args.live_days,
        devices=TestDevices(),
        read=read_state,
    )


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("csv", help="write the NIST home as a CSV for the replay")
    export.add_argument("--nist", required=True, metavar="DATA_DIR", help="folder with NIST/processed")
    export.add_argument("out", type=Path)
    play = commands.add_parser("run", help="prepare Home Assistant and replay the home")
    verify = commands.add_parser("check", help="check HouseMind end to end against the replayed data")
    for command in (play, verify):
        command.add_argument("--csv", required=True)
        command.add_argument("--time", default="time")
        command.add_argument("--load", default="consumption_kw")
        command.add_argument("--pv", default="pv_kw")
    play.add_argument("--live-days", type=int, default=28, help="last days of the data replayed live")
    verify.add_argument("--timeout-min", type=int, default=25, help="how long to wait for everything to hold")
    args = parser.parse_args()
    if args.command == "csv":
        write_csv(*read_nist(args.nist), args.out)
    elif args.command == "check":
        check(args)
    else:
        run(args)


if __name__ == "__main__":
    main()

"""Train on a PC of the home: python -m housemind.trainer --server http://<home server>:8765 [--code 123456]

The first time, the six-digit code shown by HouseMind pairs this PC; the token is kept in the state folder.
Then, for each quantity, the PC downloads the data, searches the hyperparameters with Optuna for at most
``--minutes`` and sends back only the best ones. The search uses exactly the training and validation days
the home server uses, so the two scores can be compared; the server still tries them against its own
before using them.
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import numpy as np

from housemind.common.times import floor
from housemind.forecaster.data import Home, build_inputs, weather_arrays
from housemind.forecaster.features import HOUR
from housemind.forecaster.metrics import scores
from housemind.forecaster.model import (
    LOG_SCALE,
    PARAMS,
    ROUNDS,
    SEARCH_SPACE,
    clean_params,
    fit_parts,
    predict_parts,
    split,
)

log = logging.getLogger("housemind.trainer")
STATE = Path(os.environ.get("HOUSEMIND_TRAINER_STATE", Path.home() / ".housemind-trainer"))


class Server:
    def __init__(self, url, token=None, opener=urlopen):
        self.url, self.token, self.opener = url.rstrip("/"), token, opener

    def call(self, method, path, body=None):
        if not self.url.startswith(("http://", "https://")):
            raise ValueError("the server address must start with http:// or https://")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        request = Request(f"{self.url}{path}", data=data, headers=headers, method=method)  # noqa: S310 - checked above
        with self.opener(request, timeout=120) as response:
            return json.loads(response.read() or b"{}")

    def pair(self, code, name):
        self.token = self.call("POST", "/pair", {"code": code, "name": name})["token"]
        return self.token

    def data(self, quantity):
        return self.call("GET", f"/data?quantity={quantity}")

    def send(self, quantity, params, pinball, trials):
        return self.call(
            "POST", "/hyperparameters", {"quantity": quantity, "params": params, "pinball": pinball, "trials": trials}
        )


def unpack(payload):
    """The home's data as the forecaster's own code reads them: inputs on the hourly grid, and the time."""
    obs = {datetime.fromisoformat(t): kw for t, kw in payload["observations"]}
    weather = weather_arrays(
        [(issued, valid, irradiance, temperature) for valid, issued, irradiance, temperature, *_ in payload["weather"]]
    )
    home = Home(
        ZoneInfo(payload["timezone"]), payload.get("latitude"), payload.get("longitude"), payload.get("holidays")
    )
    now = datetime.fromisoformat(payload["now"])
    known = [t for t, v in obs.items() if v is not None]
    if not known:
        return None, now
    inputs = build_inputs(
        home, {"target": obs}, weather, floor(min(known), HOUR), floor(now, HOUR) + 25 * HOUR, HOUR, 24
    )
    return inputs, now


def search(payload, minutes=60, trials=None, seed=0):
    """Best hyperparameters on the server's validation days: (params, pinball, trials, pinball of the fixed ones)."""
    import optuna  # only on the PC: the home server never needs it

    inputs, now = unpack(payload)
    data = None if inputs is None else split(inputs, payload["quantity"], "24h", now)
    if data is None:
        return None
    spec, _, train_rows, valid_rows = data

    def score(params, rounds):
        model = {"spec": spec, "parts": fit_parts(train_rows, spec, params, rounds), "band": None}
        q = predict_parts(model, valid_rows)
        ok = np.isfinite(q[:, 1])
        return scores(valid_rows["y"][ok], q[ok])["pinball"]

    def objective(trial):
        proposed = {}
        for name, (low, high) in SEARCH_SPACE.items():
            if name in ("max_depth", "rounds"):
                proposed[name] = trial.suggest_int(name, int(low), int(high))
            else:
                proposed[name] = trial.suggest_float(name, low, high, log=name in LOG_SCALE)
        return score(*clean_params(proposed))

    optuna.logging.set_verbosity(optuna.logging.WARNING)
    study = optuna.create_study(direction="minimize", sampler=optuna.samplers.TPESampler(seed=seed))
    study.optimize(objective, n_trials=trials, timeout=minutes * 60 if trials is None else None)
    return study.best_params, study.best_value, len(study.trials), score(PARAMS, ROUNDS)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--server", required=True, help="address of the HouseMind trainer API on the home network")
    parser.add_argument("--code", help="six-digit pairing code, needed only the first time")
    parser.add_argument("--name", default=os.uname().nodename, help="name of this PC, shown to the administrator")
    parser.add_argument("--quantities", default="consumption,pv")
    parser.add_argument("--minutes", type=float, default=60, help="time for the search of each quantity")
    parser.add_argument("--trials", type=int, help="number of trials instead of a time limit")
    args = parser.parse_args(argv)
    logging.basicConfig(level="INFO", format="%(asctime)s %(message)s")

    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_file = STATE / "token"
    server = Server(args.server, token_file.read_text().strip() if token_file.exists() else None)
    if args.code:
        token_file.write_text(server.pair(args.code, args.name))
        token_file.chmod(0o600)
        log.info("paired with %s", args.server)
    if not server.token:
        sys.exit("not paired yet: run again with --code and the code shown by HouseMind")
    for quantity in args.quantities.split(","):
        found = search(server.data(quantity), args.minutes, args.trials)
        if found is None:
            log.info("%s: not enough data yet on the home server", quantity)
            continue
        params, pinball, trials, fixed = found
        log.info("%s: pinball %.4f after %d trials (fixed hyperparameters: %.4f)", quantity, pinball, trials, fixed)
        if pinball < fixed:
            server.send(quantity, params, pinball, trials)
            log.info("%s: sent to the home server, it will try them at the next training", quantity)
        else:
            log.info("%s: nothing better than the fixed hyperparameters, nothing sent", quantity)


if __name__ == "__main__":
    main()

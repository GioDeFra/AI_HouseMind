"""Run the study on a PC of the home: python -m housemind.trainer --server http://<home server>:8765 [--code 123456]

The first time, the six-digit code shown by HouseMind pairs this PC; the token is kept in the state folder.
Then the PC asks the home server which studies are due, and for each one downloads the data, repeats the study
of the notebooks (trainer/study.py) within ``--minutes`` and sends back the model with its report. The server
uses it only as a challenger: it must beat the current model on the days that follow (HOUSE-93, D-54).
"""

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from urllib.request import Request, urlopen

from housemind.trainer.study import TRIALS, run_study

log = logging.getLogger("housemind.trainer")
STATE = Path(os.environ.get("HOUSEMIND_TRAINER_STATE", Path.home() / ".housemind-trainer"))


class Server:
    def __init__(self, url, token=None, opener=urlopen):
        self.url, self.token, self.opener = url.rstrip("/"), token, opener

    def call(self, method, path, body=None, timeout=300):
        if not self.url.startswith(("http://", "https://")):
            raise ValueError("the server address must start with http:// or https://")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        request = Request(f"{self.url}{path}", data=data, headers=headers, method=method)  # noqa: S310 - checked above
        with self.opener(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")

    def pair(self, code, name):
        self.token = self.call("POST", "/pair", {"code": code, "name": name})["token"]
        return self.token

    def due(self):
        return self.call("GET", "/study")["due"]

    def data(self, quantity, horizon="24h"):
        return self.call("GET", f"/data?quantity={quantity}&horizon={horizon}")

    def send_study(self, study_id, result):
        return self.call("POST", "/study", {"id": study_id, **result})

    def send(self, quantity, params, pinball, trials):
        return self.call(
            "POST", "/hyperparameters", {"quantity": quantity, "params": params, "pinball": pinball, "trials": trials}
        )


def run_due(server, state, minutes, trials=TRIALS, seed=0):
    """Every study the server says is due, one after the other; return how many were sent."""
    sent = 0
    for study in server.due():
        quantity, horizon = study["quantity"], study["horizon"]
        log.info("study %s: %s %s (%s)", study["id"], quantity, horizon, study["reason"])
        result = run_study(server.data(quantity, horizon), state / "studies", minutes, trials, seed)
        if result is None:
            log.info("study %s: not enough data yet on the home server", study["id"])
            continue
        report = result["report"]
        log.info(
            "study %s: pinball %.4f against %s for the baseline rule, window %s, hyperparameters %s",
            study["id"],
            report["cv"]["model"]["pinball"],
            f"{report['cv']['baseline']['pinball']:.4f}" if report["cv"]["baseline"] else "-",
            report["window"],
            report["tuning"]["chosen"],
        )
        server.send_study(study["id"], {"quantity": quantity, **result})
        sent += 1
    return sent


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--server", required=True, help="address of the HouseMind trainer API on the home network")
    parser.add_argument("--code", help="six-digit pairing code, needed only the first time")
    parser.add_argument("--name", default=os.uname().nodename, help="name of this PC, shown to the administrator")
    parser.add_argument("--minutes", type=float, default=120, help="time for the search of each study")
    parser.add_argument("--trials", type=int, default=TRIALS, help="Optuna trials of each study")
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
    sent = run_due(server, STATE, args.minutes, args.trials)
    log.info("%d studies sent", sent)


if __name__ == "__main__":
    main()

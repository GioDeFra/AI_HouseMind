"""Run the study on a PC of the home: python -m housemind.trainer --server http://<home server>:8765 [--code 123456]

The first time, the six-digit code shown by HouseMind pairs this PC; the token is kept in the state folder.
Then the PC asks the home server which studies are due, and for each one downloads the data, repeats the study
of the notebooks (trainer/study.py) within ``--minutes`` and sends back the model with its report. The server
uses it only as a challenger: it must beat the current model on the days that follow (HOUSE-93, D-54).

With ``--daemon`` it stays in the background (HOUSE-94, D-59): it asks at start and then every night at
``--at``, works at the lowest priority and for at most ``--hours`` a night. The data of a study are kept on
the PC only while the study runs: a study stopped because the PC was switched off starts again the next night
from the same data and the Optuna trials already done, and when it is sent the data and the trials are
deleted. Only the report stays, in the state folder. See docs/trainer.md.
"""

import argparse
import json
import logging
import os
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from housemind.trainer import relay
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

    def metrics(self, service):
        """(text, content type) of the Prometheus metrics of one service of the server (HOUSE-142)."""
        if not self.url.startswith(("http://", "https://")):
            raise ValueError("the server address must start with http:// or https://")
        headers = {"Authorization": f"Bearer {self.token}"}
        request = Request(f"{self.url}/metrics/{service}", headers=headers)  # noqa: S310 - checked above
        with self.opener(request, timeout=10) as response:
            return response.read(), response.headers.get("Content-Type", "text/plain")

    def pair(self, code, name):
        self.token = self.call("POST", "/pair", {"code": code, "name": name})["token"]
        return self.token

    def due(self):
        return self.call("GET", "/study")["due"]

    def data(self, quantity, horizon="24h"):
        return self.call("GET", f"/data?quantity={quantity}&horizon={horizon}")

    def send_study(self, study_id, result):
        return self.call("POST", "/study", {"id": study_id, **result})

    def skip_study(self, study_id):
        """Tell the server the study has too little recent data: the control page stops showing it at work."""
        try:
            self.call("POST", "/study/skipped", {"id": study_id})
        except HTTPError as e:  # a server older than HOUSE-150: it shows the study at work for a few hours
            log.debug("the server does not take skipped studies: %s", e)

    def send(self, quantity, params, pinball, trials):
        return self.call(
            "POST", "/hyperparameters", {"quantity": quantity, "params": params, "pinball": pinball, "trials": trials}
        )


def study_data(server, study, folder):
    """The data of a study: kept from an earlier night if the study was stopped, else downloaded and kept."""
    path = folder / "data.json"
    if path.exists():
        log.info("study %s: continuing with the data downloaded on an earlier night", study["id"])
        return json.loads(path.read_text())
    payload = server.data(study["quantity"], study["horizon"])
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(payload))
    path.chmod(0o600)
    return payload


def forget(state, keep):
    """Delete the data of the studies no longer due (sent, or dropped by the server)."""
    studies = state / "studies"
    if not studies.exists():
        return
    for folder in studies.iterdir():
        if folder.is_dir() and folder.name not in keep:
            shutil.rmtree(folder)


def run_due(server, state, minutes, trials=TRIALS, seed=0, deadline=None):
    """Every study the server says is due, one after the other; return how many were sent.

    ``deadline`` (time.monotonic) stops starting new studies; a study keeps at most ``minutes`` for its search.
    """
    sent = 0
    due = server.due()
    forget(state, {str(s["id"]) for s in due})
    for study in due:
        if deadline is not None and time.monotonic() > deadline:
            log.info("time for tonight is over: the other studies wait for tomorrow")
            break
        quantity, horizon = study["quantity"], study["horizon"]
        log.info("study %s: %s %s (%s)", study["id"], quantity, horizon, study["reason"])
        folder = state / "studies" / str(study["id"])
        budget = minutes if deadline is None else max(1.0, min(minutes, (deadline - time.monotonic()) / 60))
        result = run_study(study_data(server, study, folder), folder, budget, trials, seed)
        if result is None:
            log.info("study %s: not enough recent data yet on the home server", study["id"])
            shutil.rmtree(folder, ignore_errors=True)
            server.skip_study(study["id"])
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
        drift = folder / f"drift-{quantity}-{horizon}.html"  # aggregate distributions only, no readings (D-56)
        html = drift.read_text() if drift.exists() else None
        server.send_study(study["id"], {"quantity": quantity, **result, "drift_html": html})
        reports = state / "reports"
        reports.mkdir(exist_ok=True)
        for name in (f"report-{quantity}-{horizon}.json", f"drift-{quantity}-{horizon}.html"):
            if (folder / name).exists():
                shutil.copy(folder / name, reports / f"{study['id']}-{name}")
        shutil.rmtree(folder)  # the data and the trials leave the PC once the study is sent (D-59)
        sent += 1
    return sent


def next_night(now, at):
    """The next time ``at`` ("HH:MM", the PC's local time) after ``now``."""
    hour, minute = (int(part) for part in at.split(":"))
    found = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return found if found > now else found + timedelta(days=1)


def background():
    """The lowest priority: the PC stays as responsive as without the trainer."""
    try:
        os.nice(19)
    except (AttributeError, OSError):  # not on every system; the container's CPU share still applies
        log.info("could not lower the priority")


def daemon(server, state, args, clock=datetime.now, sleep=time.sleep, nights=None):
    """Ask at start, then every night at ``args.at``; a failed night (server off, no network) waits for the next."""
    done = 0
    while nights is None or done < nights:
        try:
            deadline = time.monotonic() + args.hours * 3600
            sent = run_due(server, state, args.minutes, args.trials, deadline=deadline)
            log.info("%d studies sent", sent)
        except (URLError, OSError, ValueError) as e:
            log.warning("the home server did not answer (%s): trying again next night", e)
        done += 1
        if nights is not None and done >= nights:
            break
        wake = next_night(clock(), args.at)
        log.info("next check at %s", wake.isoformat(timespec="minutes"))
        sleep(max(0.0, (wake - clock()).total_seconds()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--server",
        default=os.environ.get("HOUSEMIND_SERVER"),
        help="address of the HouseMind trainer API: on the home network, or through Tailscale",
    )
    parser.add_argument(
        "--code", default=os.environ.get("HOUSEMIND_CODE"), help="six-digit pairing code, only the first time"
    )
    parser.add_argument("--name", default=os.uname().nodename, help="name of this PC, shown to the administrator")
    parser.add_argument("--minutes", type=float, default=120, help="time for the search of each study")
    parser.add_argument("--trials", type=int, default=TRIALS, help="Optuna trials of each study")
    parser.add_argument("--daemon", action="store_true", help="stay in the background and ask every night")
    parser.add_argument(
        "--at", default=os.environ.get("HOUSEMIND_TRAINER_AT", "01:30"), help="time of the nightly check"
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=float(os.environ.get("HOUSEMIND_TRAINER_HOURS", 5)),
        help="most hours of work in one night",
    )
    parser.add_argument(
        "--metrics-port",
        type=int,
        default=int(os.environ.get("HOUSEMIND_METRICS_PORT", 0)),
        help="relay the metrics of the home server to Prometheus on this port (0: off)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level="INFO", format="%(asctime)s %(message)s")
    if not args.server:
        sys.exit("give the address of the home server with --server or HOUSEMIND_SERVER")

    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_file = STATE / "token"
    server = Server(args.server, token_file.read_text().strip() if token_file.exists() else None)
    if args.code and not server.token:
        token_file.write_text(server.pair(args.code, args.name))
        token_file.chmod(0o600)
        log.info("paired with %s", args.server)
    if not server.token:
        sys.exit("not paired yet: run again with --code and the code shown by HouseMind")
    if args.daemon:
        background()
        if args.metrics_port:
            relay.serve(args.metrics_port, server)
        daemon(server, STATE, args)
        return
    sent = run_due(server, STATE, args.minutes, args.trials)
    log.info("%d studies sent", sent)


if __name__ == "__main__":
    main()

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

Once, with the first studies, the PC also plays the last year of the home again with HouseMind (trainer/replay.py,
HOUSE-151) and sends the bill with and without it. With ``--station-port`` the page of the PC
(trainer/station.py) shows all this on http://localhost:<port>.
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

from housemind.trainer import relay, station
from housemind.trainer.replay import MIN_COVERAGE, run_replay
from housemind.trainer.study import TRIALS, run_study

log = logging.getLogger("housemind.trainer")
STATE = Path(os.environ.get("HOUSEMIND_TRAINER_STATE", Path.home() / ".housemind-trainer"))
KEEP_DATA_S = 20 * 3600  # the data of a stopped study, kept until the next night at most
HISTORY_CHECK = timedelta(minutes=10)  # how often a PC asks again while the home server takes in a history
REPAIR = "This PC is paired with an earlier installation of HouseMind. Take a new file from the control page."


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

    def summary(self):
        """The studies and the forecasts of the home server, for the page of the PC (HOUSE-151)."""
        return self.call("GET", "/summary", timeout=10)

    def replay_data(self):
        return self.call("GET", "/replay")

    def send_replay(self, report):
        return self.call("POST", "/replay", {"report": report})

    def send(self, quantity, params, pinball, trials):
        return self.call(
            "POST", "/hyperparameters", {"quantity": quantity, "params": params, "pinball": pinball, "trials": trials}
        )


def study_data(server, study, folder):
    """The data of a study: kept from an earlier night if the study was stopped, else downloaded and kept."""
    path = folder / "data.json"
    # data of an earlier night are kept for a study stopped by the morning, not for long: the home server may have
    # had a CSV imported or its data deleted since (HOUSE-158)
    if path.exists() and time.time() - path.stat().st_mtime < KEEP_DATA_S:
        log.info("study %s: continuing with the data downloaded on an earlier night", study["id"])
        return json.loads(path.read_text())
    payload = server.data(study["quantity"], study["horizon"])
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(payload))
    path.chmod(0o600)
    return payload


def set_aside(state):
    """The reports and the replay of an earlier installation of the home server, moved out of the page: the new one
    knows nothing of them, and its studies get the same numbers (HOUSE-161). Kept in a folder, not deleted."""
    earlier = [p for p in (state / "reports", state / "replay.json", state / "studies") if p.exists()]
    if not earlier:
        return None
    folder = state / f"earlier-{datetime.now().strftime('%Y%m%d-%H%M')}"
    folder.mkdir(exist_ok=True)
    for path in earlier:
        shutil.move(str(path), folder / path.name)
    log.info("the reports of the earlier installation are kept in %s", folder.name)
    return folder


def gaps(payload):
    """Why the data of a study are too few, in plain words (HOUSE-158): the months with no readings at all, which
    after a CSV import are the ones the home server has not taken in yet."""
    seen = sorted(datetime.fromisoformat(t) for t, v in payload.get("observations") or [] if v is not None)
    if not seen:
        return "the home server has no readings yet"
    now = datetime.fromisoformat(payload["now"])
    month, missing = seen[0].replace(day=1, hour=0, minute=0, second=0, microsecond=0), []
    have = {(t.year, t.month) for t in seen}
    while month <= now:
        if (month.year, month.month) not in have:
            missing.append(month.strftime("%b %Y"))
        month = (month + timedelta(days=32)).replace(day=1)
    if not missing:
        return "the last weeks have too few readings"
    span = missing[0] if len(missing) == 1 else f"{missing[0]} to {missing[-1]}"
    return f"no readings from {span}: after a CSV import the home server takes it in two weeks every five minutes"


def forget(state, keep):
    """Delete the data of the studies no longer due (sent, or dropped by the server)."""
    studies = state / "studies"
    if not studies.exists():
        return
    for folder in studies.iterdir():
        if folder.is_dir() and folder.name not in keep:
            shutil.rmtree(folder)


class Quiet:
    """The page of the PC, when there is none."""

    def waiting(self, why):
        pass

    def now_doing(self, what, **details):
        pass


REPLAY_EVERY = timedelta(days=30)  # the replay made again with the months since, and the model in use (HOUSE-168)


def replay_once(server, state, page=None, now=None):
    """The one-year replay (HOUSE-151): kept in the state folder and sent to the server, made again once a month
    so the months with the model in use join it (HOUSE-168); None when nothing is to be made, or when the home
    has too little history yet, to try again on another night."""
    path = state / "replay.json"
    made = {}
    if path.exists():  # made: again only for another battery to try, or if made on a history with holes
        try:
            made = json.loads(path.read_text())
        except (OSError, ValueError):
            made = {}
        whole = made.get("coverage", 0) >= MIN_COVERAGE  # one made before HOUSE-158 is checked again
        at = made.get("made_at")
        fresh = at is not None and (now or datetime.now().astimezone()) - datetime.fromisoformat(at) < REPLAY_EVERY
        if whole and fresh and made.get("tried") == server.summary().get("tried_battery"):
            return None
        if not whole:  # not shown any more: the page says it is made again once the history is complete
            path.unlink(missing_ok=True)
    # how long the last one took, and the battery tried, for the banner of the page (HOUSE-162)
    tried = (server.summary() or {}).get("tried_battery")
    (page or Quiet()).now_doing(
        "Playing the last year again with HouseMind",
        minutes=made.get("minutes"),
        battery=tried,
    )
    log.info("one-year replay: the last year of the home played again with HouseMind")
    report = run_replay(server.replay_data())
    if report is None:
        log.info("one-year replay: not enough history yet, tried again on another night")
        return None
    report["made_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    path.write_text(json.dumps(report))
    server.send_replay(report)
    saving = report["conservative"]["saving_share"]
    log.info("one-year replay sent: %s saved", "-" if saving is None else f"{100 * saving:.0f} %")
    return report


def refused(server):
    """Whether the home server no longer knows the token of this PC (it answers 401)."""
    try:
        server.due()
    except HTTPError as e:
        return e.code == 401
    except (URLError, OSError, ValueError):
        return False
    return False


def run_due(server, state, minutes, trials=TRIALS, seed=0, deadline=None, page=None):  # noqa: PLR0913
    """Every study the server says is due, one after the other, then the one-year replay if not made yet; return
    how many studies were sent.

    ``deadline`` (time.monotonic) stops starting new studies; a study keeps at most ``minutes`` for its search.
    """
    page = page or Quiet()
    sent = 0
    page.now_doing("Asking the home server what to study")
    # an imported history still on its way: studying now would study a part of it, and the replay too (HOUSE-158)
    try:
        pending = (server.summary() or {}).get("taking_in")
    except (HTTPError, KeyError, TypeError, ValueError):
        pending = None
    if pending:
        log.info("the home server is taking in the history (%s %%): the studies wait for it", pending["percent"])
        page.waiting("the home server is still taking in the imported history")
        page.now_doing(station.TAKING_IN)
        return None  # not a night's work: asked again in a few minutes (HOUSE-161)
    due = server.due()
    forget(state, {str(s["id"]) for s in due})
    for step, study in enumerate(due, 1):
        if deadline is not None and time.monotonic() > deadline:
            log.info("time for tonight is over: the other studies wait for tomorrow")
            break
        quantity, horizon = study["quantity"], study["horizon"]
        name = station.readable(quantity)
        log.info("study %s: %s %s (%s)", study["id"], name, horizon, study["reason"])
        page.now_doing(f"Studying {name} {horizon}", reason=study["reason"], study=study["id"], step=step, of=len(due))
        folder = state / "studies" / str(study["id"])
        budget = minutes if deadline is None else max(1.0, min(minutes, (deadline - time.monotonic()) / 60))
        data = study_data(server, study, folder)
        result = run_study(data, folder, budget, trials, seed)
        if result is None:
            why = gaps(data)
            log.info(
                "study %s: not enough recent data yet on the home server%s", study["id"], f" ({why})" if why else ""
            )
            page.waiting(why)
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
    if deadline is None or time.monotonic() < deadline:
        try:
            replay_once(server, state, page)
        except (HTTPError, KeyError, TypeError, ValueError) as e:  # never in the way of the studies
            log.warning("one-year replay not made: %s", e)
    page.now_doing("Done for now")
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


def daemon(server, state, args, clock=datetime.now, sleep=time.sleep, nights=None, page=None):  # noqa: PLR0913
    """Ask at start, then every night at ``args.at``; a failed night (server off, no network) waits for the next.
    With the page of the PC, "study now" there ends the wait at once."""
    done = 0
    while nights is None or done < nights:
        sent = 0
        try:
            deadline = time.monotonic() + args.hours * 3600
            sent = run_due(server, state, args.minutes, args.trials, deadline=deadline, page=page)
            if sent is not None:
                log.info("%d studies sent", sent)
            if page is not None:
                page.answered(True)
        except HTTPError as e:
            log.warning("the home server refused the request (%s): trying again next night", e)
            if page is not None:
                page.answered(False, f"HTTP {e.code}")
                if e.code == 401:  # its token is no longer known there: HouseMind was installed again (HOUSE-155)
                    page.stopped(REPAIR)
        except (URLError, OSError) as e:
            log.warning("the home server did not answer (%s): trying again next night", e)
            if page is not None:
                page.answered(False, str(getattr(e, "reason", e)))
        except ValueError as e:  # the server answered: the study itself failed, on this PC (HOUSE-155)
            log.warning("a study stopped (%s): trying again next night", e)
        done += 1
        if nights is not None and done >= nights:
            break
        wake = next_night(clock(), args.at)
        if sent is None:  # the history on its way: the studies start once it is in, not the next night (HOUSE-161)
            wake = min(wake, clock() + HISTORY_CHECK)
        log.info("next check at %s", wake.isoformat(timespec="minutes"))
        if page is not None:
            page.sleeping_until(wake)
            page.wait((wake - clock()).total_seconds())
        else:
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
    parser.add_argument(
        "--station-port",
        type=int,
        default=int(os.environ.get("HOUSEMIND_STATION_PORT", 0)),
        help="show the page of this PC on this port (0: off)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level="INFO", format="%(asctime)s %(message)s")
    if not args.server:
        sys.exit("give the address of the home server with --server or HOUSEMIND_SERVER")

    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    station.load_cores(STATE)  # the cores chosen on the page of the PC (HOUSE-162)
    token_file = STATE / "token"
    server = Server(args.server, token_file.read_text().strip() if token_file.exists() else None)
    page = None
    if args.daemon and args.station_port:
        links = {"grafana": "http://localhost:3000", "prometheus": "http://localhost:9090"} if args.metrics_port else {}
        page = station.Station(server, STATE, links)
        logging.getLogger().addHandler(station.LogLines(page))
        station.serve(args.station_port, page)
    problem = None
    if args.code and server.token and refused(server):
        # a new file after HouseMind was installed again: the old token is gone there, the new code pairs (HOUSE-155)
        log.info("the token of this PC is no longer known to the home server: pairing again with the new code")
        server.token = None
        token_file.unlink(missing_ok=True)
        set_aside(STATE)
    if args.code and not server.token:
        try:
            token_file.write_text(server.pair(args.code, args.name))
            token_file.chmod(0o600)
            log.info("paired with %s", args.server)
        except HTTPError as e:
            problem = (
                "The pairing code was refused: it works once and for 10 minutes. Take a new file from the control page."
            )
            log.warning("pairing refused (%s)", e.code)
        except (URLError, OSError) as e:
            problem = f"The home server does not answer at {args.server}: check the address and that the PC is on the same network or on Tailscale."
            log.warning("pairing failed: %s", getattr(e, "reason", e))
    if not server.token:
        problem = problem or "Not paired yet: take the file of this PC from the control page of HouseMind."
        if page is None:
            sys.exit(problem)
        page.stopped(problem)  # the page says what to do; the container stays up to show it
        page.now_doing("Not paired")
        while True:
            page.wait(3600)
    if args.daemon:
        background()
        if args.metrics_port:
            relay.serve(args.metrics_port, server)
        daemon(server, STATE, args, page=page)
        return
    sent = run_due(server, STATE, args.minutes, args.trials)
    log.info("%d studies sent", sent)


if __name__ == "__main__":
    main()

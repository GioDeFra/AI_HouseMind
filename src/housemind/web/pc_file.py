"""The one file a PC of the home needs (HOUSE-142): ``docker compose -f housemind-pc.yaml up -d``, nothing else.

With it, in one zip (HOUSE-151), a starter for each system: a double click on "Start HouseMind" checks that Docker
runs, starts the trainer and opens the page of the PC; "Stop HouseMind" stops it. Nobody has to type in a terminal.

It is deploy/trainer.compose.yaml filled in for this home: the published image of the trainer instead of a build,
the address of the home server, the pairing code and the time zone. With the history, Prometheus and Grafana come
too, their settings written inside the file (compose ``configs``), so the PC needs neither the repository nor
other files. The add-on's image carries deploy/ for this (deploy/addon/Dockerfile).
"""

import copy
import io
import re
import zipfile
from pathlib import Path

import yaml

# in the add-on's image, else the repository this package comes from (development, tests)
DEPLOY = next(
    (p for p in (Path("/etc/housemind/deploy"), Path(__file__).resolve().parents[3] / "deploy") if p.is_dir()),
    Path("/etc/housemind/deploy"),
)
SERVER = re.compile(r"^https?://[A-Za-z0-9.\-\[\]:]+:\d{1,5}$")
CODE = re.compile(r"^\d{6}$")
ZONE = re.compile(r"^[A-Za-z_+\-]+(/[A-Za-z0-9_+\-]+){0,2}$")
HISTORY = ("prometheus", "grafana")


def pc_file(server, code, zone, image, history, deploy=DEPLOY):
    """The compose file of the PC, as text; ValueError for an address, a code or a zone that does not look right."""
    if not SERVER.match(server or "") or not CODE.match(code or "") or not ZONE.match(zone or ""):
        raise ValueError("address, code or time zone not valid")
    source = yaml.safe_load((Path(deploy) / "trainer.compose.yaml").read_text())
    found = {"name": "housemind", "services": {}, "volumes": {}}
    trainer = copy.deepcopy(source["services"]["trainer"])
    trainer.pop("build")
    trainer.update(image=image, container_name="housemind-trainer")
    env = trainer["environment"]
    env.update(HOUSEMIND_SERVER=server, HOUSEMIND_CODE=code, TZ=zone)
    for name in ("HOUSEMIND_TRAINER_AT", "HOUSEMIND_TRAINER_HOURS"):
        env[name] = re.sub(r"^\$\{[A-Z_]+:-(.*)\}$", r"\1", str(env[name]))  # the defaults, without compose's syntax
    # every core Docker has on the PC, set by the starter; the page of the PC chooses how many the studies use,
    # half by default (HOUSE-160, HOUSE-162); 2 when started by hand
    trainer["cpus"], trainer["mem_limit"] = "${HOUSEMIND_CPUS:-2}", "4g"
    if not history:
        env.pop("HOUSEMIND_METRICS_PORT")
    found["services"]["trainer"] = trainer
    found["volumes"]["trainer"] = None
    if history:
        found["configs"] = {}
        for name in HISTORY:
            service = copy.deepcopy(source["services"][name])
            service.pop("profiles")
            mounts, service["configs"] = [], []
            for volume in service.get("volumes", []):
                local, target = volume.split(":")[:2]
                if not local.startswith("./"):
                    mounts.append(volume)
                    continue
                key = Path(local).name.replace(".", "_")
                # compose reads $ as one of its variables: the alerts' {{ $labels }} must stay as they are
                found["configs"][key] = {"content": (Path(deploy) / local).read_text().replace("$", "$$")}
                service["configs"].append({"source": key, "target": target})
            service["volumes"] = mounts
            found["services"][name] = service
            found["volumes"][name] = None
    header = (
        "# HouseMind on a PC of the home, written by the control page. Start it with:\n"
        "#   docker compose -f housemind-pc.yaml up -d\n"
        "# or a double click on the starter of your system, beside this file.\n"
        "# The pairing code works once, within 10 minutes; then the token stays in the volume.\n"
    )
    if history:
        header += "# The history of the home server: Grafana on http://127.0.0.1:3000 (this PC only).\n"
    return header + yaml.safe_dump(found, sort_keys=False, allow_unicode=True, width=1000)


PAGE = "http://localhost:8770"
LINUX = f"""#!/bin/sh
# HouseMind on this PC: a double click starts it and opens its page (or, in a terminal: sh start-housemind.sh)
cd "$(dirname "$0")" || exit 1
if ! docker info >/dev/null 2>&1; then
  echo "Docker is not running. Open Docker Desktop (or start Docker), wait until it is ready, then try again."
  printf "Press Enter to close. "; read -r _; exit 1
fi
# every core Docker can use: how many the studies take is chosen on the page, half by default (HOUSE-162)
cores=$(docker info --format '{{{{.NCPU}}}}' 2>/dev/null)
HOUSEMIND_CPUS=${{cores:-2}}
[ "$HOUSEMIND_CPUS" -lt 2 ] && HOUSEMIND_CPUS=2
export HOUSEMIND_CPUS
echo "HouseMind may use up to $HOUSEMIND_CPUS cores: choose how many on its page."
if docker compose -f housemind-pc.yaml up -d; then
  echo "HouseMind runs on this PC: its page is {PAGE}"
  sleep 4
  xdg-open {PAGE} >/dev/null 2>&1 || echo "Open {PAGE} in the browser."
else
  echo "HouseMind did not start: the lines above say why."
fi
printf "Press Enter to close. "; read -r _
"""
MAC = LINUX.replace("xdg-open", "open").replace("sh start-housemind.sh", "the file can also be run in Terminal")
WINDOWS = f"""@echo off
rem HouseMind on this PC: a double click starts it and opens its page
cd /d "%~dp0"
docker info >nul 2>&1
if errorlevel 1 (
  echo Docker is not running. Open Docker Desktop, wait until it is ready, then try again.
  pause
  exit /b 1
)
rem every core Docker can use: how many the studies take is chosen on the page, half by default (HOUSE-162)
set CORES=2
for /f %%c in ('docker info --format "{{{{.NCPU}}}}"') do set CORES=%%c
set /a HOUSEMIND_CPUS=%CORES%
if %HOUSEMIND_CPUS% LSS 2 set HOUSEMIND_CPUS=2
echo HouseMind may use up to %HOUSEMIND_CPUS% cores: choose how many on its page.
docker compose -f housemind-pc.yaml up -d
if errorlevel 1 (
  echo HouseMind did not start: the lines above say why.
  pause
  exit /b 1
)
echo HouseMind runs on this PC: its page is {PAGE}
timeout /t 4 >nul
start "" {PAGE}
pause
"""
STOP_LINUX = """#!/bin/sh
# Stops HouseMind on this PC; the token and the reports stay, a start goes on from where it was
cd "$(dirname "$0")" || exit 1
docker compose -f housemind-pc.yaml down
printf "HouseMind is stopped. Press Enter to close. "; read -r _
"""
STOP_WINDOWS = """@echo off
rem Stops HouseMind on this PC; the token and the reports stay, a start goes on from where it was
cd /d "%~dp0"
docker compose -f housemind-pc.yaml down
echo HouseMind is stopped.
pause
"""
README = f"""HouseMind on a PC of the home
=============================

1. Install Docker Desktop (https://www.docker.com/products/docker-desktop/) and open it. On Linux, Docker Engine
   with the compose plugin works too.
2. Unzip this folder where it can stay (for example in Documents), within 10 minutes of taking it: the pairing code
   inside works once and for 10 minutes. After that, take a new file from the control page.
3. Double click the starter of your system:
     Windows   Start HouseMind (Windows).bat
     Mac       Start HouseMind (Mac).command   (the first time: right click, Open, Open)
     Linux     start-housemind.sh              (if the file manager asks: Run in terminal)
   The page of this PC opens by itself: {PAGE}

HouseMind starts again with the PC and works at night, at the lowest priority. "Stop HouseMind" stops it.

In a terminal, the same in one line, from this folder:
   docker compose -f housemind-pc.yaml up -d
"""


def entry(name, text, executable=False, windows=False):
    info = zipfile.ZipInfo(f"HouseMind/{name}", date_time=(2026, 1, 1, 0, 0, 0))
    info.external_attr = (0o100755 if executable else 0o100644) << 16  # a starter keeps its right to run on Mac/Linux
    info.compress_type = zipfile.ZIP_DEFLATED
    return info, text.replace("\n", "\r\n") if windows else text


def pc_bundle(text):
    """The zip a PC needs: the compose file, a starter and a stop for each system, and how to use them."""
    files = [
        entry("housemind-pc.yaml", text),
        entry("Start HouseMind (Windows).bat", WINDOWS, windows=True),
        entry("Stop HouseMind (Windows).bat", STOP_WINDOWS, windows=True),
        entry("Start HouseMind (Mac).command", MAC, executable=True),
        entry("Stop HouseMind (Mac).command", STOP_LINUX, executable=True),
        entry("start-housemind.sh", LINUX, executable=True),
        entry("stop-housemind.sh", STOP_LINUX, executable=True),
        entry("README.txt", README),
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info, content in files:
            archive.writestr(info, content)
    return buffer.getvalue()

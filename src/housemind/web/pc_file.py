"""The one file a PC of the home needs (HOUSE-142): ``docker compose -f housemind-pc.yaml up -d``, nothing else.

It is deploy/trainer.compose.yaml filled in for this home: the published image of the trainer instead of a build,
the address of the home server, the pairing code and the time zone. With the history, Prometheus and Grafana come
too, their settings written inside the file (compose ``configs``), so the PC needs neither the repository nor
other files. The add-on's image carries deploy/ for this (deploy/addon/Dockerfile).
"""

import copy
import re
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
    trainer["cpus"], trainer["mem_limit"] = 2, "4g"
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
        "# The pairing code works once, within 10 minutes; then the token stays in the volume.\n"
    )
    if history:
        header += "# The history of the home server: Grafana on http://127.0.0.1:3000 (this PC only).\n"
    return header + yaml.safe_dump(found, sort_keys=False, allow_unicode=True, width=1000)

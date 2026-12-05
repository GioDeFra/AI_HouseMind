"""Start the add-on: python -m housemind.addon (the container's command, as root; the services drop to their user)."""

import logging
import os
import pwd
import shutil
import signal
import subprocess
import time
from pathlib import Path

from housemind.addon import DATA, USER, ensure_secrets, mosquitto_config, processes, read_options

ACL = Path("/etc/housemind/acl")  # deploy/mosquitto/acl, copied by the image


def prepare(data=DATA, user=USER):
    """Folders, secrets and the broker's files under /data, owned by the services' user."""
    shutil.chown(data, user)
    passwords = ensure_secrets(data / "secrets", pwd.getpwnam(user).pw_uid)
    (data / "mosquitto").mkdir(exist_ok=True)
    shutil.chown(data / "mosquitto", "mosquitto", "mosquitto")
    passwd = data / "mosquitto" / "passwd"  # the broker cannot read the secrets folder
    passwd.unlink(missing_ok=True)
    passwd.touch(mode=0o600)
    for name, password in passwords.items():
        command = ["/usr/bin/mosquitto_passwd", "-b", str(passwd), name, password]
        subprocess.run(command, check=True)  # noqa: S603 - passwords made by ensure_secrets
    shutil.chown(passwd, "mosquitto", "mosquitto")
    (data / "mosquitto.conf").write_text(mosquitto_config(data, ACL))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    options = read_options(DATA / "options.json")
    prepare()
    running = processes(options, dict(os.environ))
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    signal.signal(signal.SIGINT, lambda *_: stopping.append(True))
    running[0].launch(time.monotonic())
    time.sleep(1)  # the broker first, so the services find it
    while not stopping:
        for process in running:
            process.check(time.monotonic())
        time.sleep(1)
    logging.getLogger("housemind.addon").info("stopping")
    for process in reversed(running):
        process.stop()
    for process in reversed(running):
        process.wait(20)


if __name__ == "__main__":
    main()

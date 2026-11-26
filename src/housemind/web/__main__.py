"""Start the web service: python -m housemind.web"""

from housemind.common.events import PREFIX, Health
from housemind.common.service import Service
from housemind.web.schema import MIGRATIONS
from housemind.web.server import Web


def main():
    # the web service runs the setup, so it starts before the home file exists and never waits for it
    service = Service("web", MIGRATIONS, wait_for_setup=False, restart_on_change=False)
    web = Web(service.settings, bus=service.bus)
    service.on(f"{PREFIX}/health/+", Health, web.on_health)
    if service.settings.web_port:
        web.serve(service.settings.web_port)
    service.run()


if __name__ == "__main__":
    main()

"""Start the web service: python -m housemind.web"""

from housemind.common.service import Service
from housemind.web.schema import MIGRATIONS


def main():
    Service("web", MIGRATIONS).run()


if __name__ == "__main__":
    main()

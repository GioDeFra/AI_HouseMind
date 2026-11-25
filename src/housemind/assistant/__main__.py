"""Start the assistant service: python -m housemind.assistant"""

from housemind.common.service import Service
from housemind.assistant.schema import MIGRATIONS


def main():
    Service("assistant", MIGRATIONS).run()


if __name__ == "__main__":
    main()

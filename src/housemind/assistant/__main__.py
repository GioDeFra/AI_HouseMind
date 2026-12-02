"""Start the assistant service: python -m housemind.assistant"""

from housemind.assistant.api import AssistantApi
from housemind.assistant.schema import MIGRATIONS
from housemind.common.service import Service


def main():
    # the setup asks for device limits before the home file exists
    service = Service("assistant", MIGRATIONS, wait_for_setup=False)
    # the key saved from the setup is hidden in the logs as soon as it is read
    service.serve_api(AssistantApi(service.settings, redact=service.redact).build(service.settings.api_key()))
    service.run()


if __name__ == "__main__":
    main()

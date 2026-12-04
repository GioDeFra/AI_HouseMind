"""HouseMind: plans when a home uses energy, through Home Assistant.

The code is split into five services (D-28): connector, forecaster, planner, assistant and web. They share only
the helpers in ``housemind.common`` and talk to each other through MQTT events (D-29).
"""

__version__ = "1.0.0-rc28"

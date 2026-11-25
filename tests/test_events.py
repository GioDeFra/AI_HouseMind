from datetime import UTC, datetime

from housemind.common import events
from housemind.common.events import Health, ReadingsReady, health_topic


def test_topics_share_the_prefix():
    topics = [
        value for name, value in vars(events).items() if name.isupper() and isinstance(value, str) and name != "PREFIX"
    ]
    assert topics and all(topic.startswith("housemind/") for topic in topics)
    assert health_topic("planner") == "housemind/health/planner"


def test_event_round_trip():
    sent = ReadingsReady(source="connector", resolution="1h", up_to=datetime(2026, 1, 1, 10, tzinfo=UTC))
    received = ReadingsReady.from_json(sent.to_json())
    assert received == sent


def test_events_are_stamped_in_utc():
    health = Health(source="web", status="ok")
    assert health.sent_at.utcoffset().total_seconds() == 0


def test_unknown_status_is_refused():
    try:
        Health(source="web", status="sleeping")
    except ValueError:
        return
    raise AssertionError("an unknown status was accepted")

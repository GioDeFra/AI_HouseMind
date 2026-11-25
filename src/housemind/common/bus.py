"""Thin wrapper around the MQTT client, so services only deal with topics and events."""

import logging

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)


class Bus:
    def __init__(self, service, host, port, password=None):
        self.service = service
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"housemind-{service}")
        if password is not None:
            # each service is a user of its own: the broker lets it use only its topics (deploy/mosquitto/acl)
            self.client.username_pw_set(service, password)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.handlers = {}
        self.host, self.port = host, port

    def start(self):
        # connect_async + loop_start: the client keeps retrying in the background if the broker is not up yet
        self.client.connect_async(self.host, self.port)
        self.client.loop_start()

    def stop(self):
        self.client.disconnect()
        self.client.loop_stop()

    def publish(self, topic, event, retain=False):
        self.client.publish(topic, event.to_json(), qos=1, retain=retain)

    def subscribe(self, topic, handler):
        """Call ``handler(topic, payload)`` for every message on ``topic`` (MQTT wildcards + and # allowed)."""
        self.handlers[topic] = handler
        if self.client.is_connected():
            self.client.subscribe(topic, qos=1)

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        log.info("connected to MQTT at %s:%s (%s)", self.host, self.port, reason_code)
        # subscriptions are lost on reconnect, so they are renewed here
        for topic in self.handlers:
            client.subscribe(topic, qos=1)

    def _on_message(self, client, userdata, message):
        handler = next(
            (h for pattern, h in self.handlers.items() if mqtt.topic_matches_sub(pattern, message.topic)), None
        )
        if handler is None:
            return
        try:
            handler(message.topic, message.payload)
        except Exception:
            log.exception("handler for %s failed", message.topic)

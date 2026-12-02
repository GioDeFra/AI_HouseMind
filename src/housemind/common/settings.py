"""Runtime settings, read from environment variables.

In the add-on they come from the add-on options; in development from .env or docker compose.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

SERVICES = ("connector", "forecaster", "planner", "assistant", "web")


def token_from_file(path):
    """A token kept in a file (the test home writes its own); None if there is none yet."""
    if not path or not Path(path).exists():
        return None
    return Path(path).read_text().strip() or None


@dataclass(frozen=True)
class Settings:
    house_config: Path
    data_dir: Path
    mqtt_host: str
    mqtt_port: int
    log_level: str
    health_every_s: int
    ha_url: str | None = None
    ha_token: str | None = field(default=None, repr=False)  # never printed, never logged
    mqtt_secrets: Path | None = None
    metrics_port: int = 0
    notify_service: str = "notify.notify"
    trainer_port: int = 0
    history_days: int = 365
    api_port: int = 0
    api_host: str = "0.0.0.0"  # noqa: S104 - one container per service in compose; 127.0.0.1 in the add-on
    api_urls: dict = field(default_factory=dict)
    # where the forecaster reads the /metrics of each service, to pass them to a paired PC (HOUSE-142)
    metrics_urls: dict = field(default_factory=dict)
    web_port: int = 0
    ingress_proxy: str = "172.30.32.2"
    web_dev_admin: bool = False
    addon_slug: str = ""  # in the add-on: for a link to its configuration page in Home Assistant
    override_pause_h: float = 4.0  # a change made by hand pauses automatic mode on that device this long (HOUSE-119)

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        return cls(
            house_config=Path(env.get("HOUSE_CONFIG", "houses/example.yaml")),
            data_dir=Path(env.get("HOUSEMIND_DATA", "/data")),
            mqtt_host=env.get("MQTT_HOST", "localhost"),
            mqtt_port=int(env.get("MQTT_PORT", "1883")),
            log_level=env.get("LOG_LEVEL", "INFO"),
            health_every_s=int(env.get("HEALTH_EVERY_S", "60")),
            # in the add-on the Supervisor provides the token and the address of Home Assistant
            ha_url=env.get("HA_URL") or ("http://supervisor/core" if env.get("SUPERVISOR_TOKEN") else None),
            ha_token=token_from_file(env.get("HA_TOKEN_FILE")) or env.get("HA_TOKEN") or env.get("SUPERVISOR_TOKEN"),
            history_days=int(env.get("HISTORY_DAYS", "365")),
            mqtt_secrets=Path(env["MQTT_SECRETS"]) if env.get("MQTT_SECRETS") else None,
            metrics_port=int(env.get("METRICS_PORT", "0")),
            # the phone app of Home Assistant gives notify.mobile_app_<phone>
            notify_service=env.get("NOTIFY_SERVICE", "notify.notify"),
            # API for a PC of the home that trains (D-54); 0: off
            trainer_port=int(env.get("TRAINER_PORT", "0")),
            # internal API for the pages (D-47); 0: off. <SERVICE>_API is where the web service finds each one
            api_port=int(env.get("API_PORT", "0")),
            api_host=env.get("API_HOST", "0.0.0.0"),  # noqa: S104
            api_urls={s: env[f"{s.upper()}_API"] for s in SERVICES if env.get(f"{s.upper()}_API")},
            metrics_urls={s: env[f"{s.upper()}_METRICS"] for s in SERVICES if env.get(f"{s.upper()}_METRICS")},
            # the pages, through Ingress: only the Supervisor's proxy may call them (HOUSE-86)
            web_port=int(env.get("WEB_PORT", "0")),
            ingress_proxy=env.get("INGRESS_PROXY", "172.30.32.2"),
            # development only: a browser on the PC counts as an administrator, without Ingress
            web_dev_admin=env.get("WEB_DEV_ADMIN", "") == "1",
            override_pause_h=float(env.get("OVERRIDE_PAUSE_H", "4")),
            addon_slug=env.get("ADDON_SLUG", ""),
        )

    def mqtt_password(self, service):
        """The service's own MQTT password, from the secrets folder (None: a broker without users)."""
        if self.mqtt_secrets is None:
            return None
        return (self.mqtt_secrets / service).read_text().strip()

    def api_key(self):
        """Key shared by the services for their internal API (None: the API refuses every call)."""
        if self.mqtt_secrets is None or not (self.mqtt_secrets / "api").exists():
            return None
        return (self.mqtt_secrets / "api").read_text().strip() or None

    def database(self, service):
        """Each service owns one SQLite file (D-29)."""
        return self.data_dir / f"{service}.sqlite"

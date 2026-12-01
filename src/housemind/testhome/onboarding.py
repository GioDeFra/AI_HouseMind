"""First start of the test home's Home Assistant: owner, token, nothing typed by hand.

A new Home Assistant waits for its onboarding. Here it is done through the same API the browser uses: an
owner "housemind" with a random password, then a long-lived token for the replay and the connector. Both
are kept in the secrets volume, like the MQTT passwords; the password is there to open the Home Assistant
page (http://127.0.0.1:8123). Only for the test home: a real home keeps its own users and tokens.
"""

import json
import logging
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from housemind.connector.homeassistant import HomeAssistant

log = logging.getLogger(__name__)

USERNAME = "housemind"
CLIENT_ID = "http://housemind.test/"  # onboarding asks for a client address; nothing is served there
TOKEN_FILE = "homeassistant"  # noqa: S105 - names of files in the secrets volume, not secrets
PASSWORD_FILE = "homeassistant-password"  # noqa: S105
TOKEN_DAYS = 3650


class OnboardingError(RuntimeError):
    pass


def http(base_url, path, body=None, token=None, form=False, opener=urlopen, timeout_s=30):
    """One HTTP call to Home Assistant; returns the decoded JSON answer (None if empty)."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = None
    if body is not None:
        if form:
            data = urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    request = Request(f"{base_url.rstrip('/')}{path}", data=data, headers=headers)  # noqa: S310 - checked below
    if not request.full_url.startswith(("http://", "https://")):
        raise ValueError("Home Assistant address must be http or https")
    with opener(request, timeout=timeout_s) as response:
        text = response.read()
    return json.loads(text) if text else None


def wait_until_up(base_url, timeout_s=300, opener=urlopen, sleep=time.sleep):
    """Wait for Home Assistant to answer: the first start takes a minute or two.

    Returns the onboarding steps, or None when Home Assistant is up and already onboarded: once the onboarding is
    over, /api/onboarding answers 404 (HOUSE-126).
    """
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return http(base_url, "/api/onboarding", opener=opener)
        except HTTPError as e:
            if e.code == 404:
                return None
            if time.monotonic() > deadline:  # an answer, but not yet Home Assistant's (a proxy while it starts)
                raise OnboardingError(f"Home Assistant answers {e.code} at {base_url}") from None
            sleep(5)
        except (URLError, ConnectionError, TimeoutError, OSError):
            if time.monotonic() > deadline:
                raise OnboardingError(f"Home Assistant does not answer at {base_url}") from None
            sleep(5)


def onboard(base_url, secrets_dir, opener=urlopen, sleep=time.sleep, websocket=HomeAssistant):
    """The token of the test home: the stored one, or a new one after the onboarding."""
    token_file = secrets_dir / TOKEN_FILE
    steps = wait_until_up(base_url, opener=opener, sleep=sleep)
    if token_file.exists():
        return token_file.read_text().strip()
    if steps is None or any(step["step"] == "user" and step["done"] for step in steps):
        raise OnboardingError(
            "Home Assistant already has an owner but its token is not in the secrets volume: "
            "remove the homeassistant volume to start the test home again"
        )
    password = secrets.token_urlsafe(18)
    user = {"client_id": CLIENT_ID, "name": "HouseMind", "username": USERNAME, "password": password, "language": "en"}
    code = http(base_url, "/api/onboarding/users", user, opener=opener)["auth_code"]
    grant = {"grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID}
    access = http(base_url, "/auth/token", grant, form=True, opener=opener)["access_token"]
    # the remaining steps, so that the Home Assistant page opens on the dashboard
    http(base_url, "/api/onboarding/core_config", {}, token=access, opener=opener)
    http(base_url, "/api/onboarding/analytics", {}, token=access, opener=opener)
    finish = {"client_id": CLIENT_ID, "redirect_uri": f"{CLIENT_ID}?auth_callback=1"}
    http(base_url, "/api/onboarding/integration", finish, token=access, opener=opener)
    with websocket(base_url, access) as ha:
        token = ha.call("auth/long_lived_access_token", client_name="HouseMind test home", lifespan=TOKEN_DAYS)
    write_secret(secrets_dir / PASSWORD_FILE, password)
    write_secret(token_file, token)
    log.info("test home ready: owner %r, password and token in the secrets volume", USERNAME)
    return token


def write_secret(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.write_text(value)

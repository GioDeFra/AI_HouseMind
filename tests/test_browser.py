"""The pages in a real browser (HOUSE-127): setup, control, dashboard and chat, for an administrator and for a
member of the family. The web service runs as in the add-on, behind a stand-in for Ingress that adds who is
asking; the other services are fakes that answer what the pages need.

Needs Playwright and its Chromium (``pip install playwright && playwright install chromium``); without them the
tests are skipped. CI runs them in their own job.
"""

from datetime import datetime

import pytest
from test_setup import NOW, SetupHomeAssistant, web_settings

from housemind.common.api import ApiError
from housemind.common.config import load_config
from housemind.connector.setup import home_assistant_view
from housemind.web.server import Web

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

ADMIN, FAMILY = "u1", "u2"
HOURS = [f"2026-11-30T{h:02d}:00:00+00:00" for h in range(24)]


class Services:
    """Connector, forecaster, planner and assistant in one fake; it keeps every change it is asked."""

    def __init__(self):
        self.changes = []

    def get(self, path):
        if path == "/users":
            return {"users": [{"id": ADMIN, "name": "Gio", "is_admin": True}, {"id": FAMILY, "name": "Anna"}]}
        if path == "/setup/home-assistant":
            return home_assistant_view(SetupHomeAssistant(), NOW)
        if path == "/presence/sources":
            return {"away": {"sources": []}, "night": {"sources": []}}
        if path == "/modes":
            device = {"device": "lavatrice", "mode": "advice", "since": NOW.isoformat(), "missing_for_automatic": []}
            return {"devices": [device], "commands": [], "plans": {"count": 0}}
        if path == "/dashboard":
            return {
                "saving_today_eur": 0.42,
                "saving_month_eur": 6.1,
                "advice": [{"device": "lavatrice", "text": "Start the washing machine at 13:00", "at": HOURS[13]}],
                "plan": {"hours": HOURS, "devices": {"lavatrice": [0.0] * 24}, "saving_eur": 0.55},
                "comfort": None,
            }
        if path == "/today":
            return {
                "consumption": [{"start": t, "kw": 0.4} for t in HOURS],
                "pv": [{"start": t, "kw": 0} for t in HOURS],
            }
        if path in ("/forecasts", "/status", "/questions", "/quality", "/annotations", "/imports", "/spend", "/rules"):
            raise ApiError(503, "not in this test")
        raise ApiError(404, path)

    def post(self, path, body):
        self.changes.append(("POST", path, body))
        if path == "/chat":
            return {"answer": f"You asked: {body['question']} Today you save €0.42.", "source": "llm"}
        if path == "/modes/advice":
            return {"changed": ["lavatrice"]}
        raise ApiError(404, path)

    def put(self, path, body):
        self.changes.append(("PUT", path, body))
        return {"device": path.rsplit("/", 1)[-1], "mode": body["mode"]}


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as e:
            pytest.skip(f"Chromium for Playwright is not installed: {e}")
        yield browser
        browser.close()


@pytest.fixture
def home(tmp_path):
    services = Services()
    clients = dict.fromkeys(("connector", "forecaster", "planner", "assistant"), services)
    server = Web(web_settings(tmp_path), clients=clients).serve(0, host="127.0.0.1")
    yield f"http://127.0.0.1:{server.server_port}/", services, tmp_path / "home.yaml"
    server.shutdown()


@pytest.fixture
def open_as(browser, home):
    """A page opened by one user of Home Assistant, as Ingress would pass it on."""
    url, _, _ = home
    contexts = []

    def open_page(user, path=""):
        context = browser.new_context(extra_http_headers={"X-Remote-User-Id": user}, locale="en-GB")
        contexts.append(context)
        page = context.new_page()
        page.goto(url + path)
        return page

    yield open_page
    for context in contexts:
        context.close()


@pytest.mark.requirement("RF-04")
def test_an_administrator_goes_through_the_setup_and_saves_the_home(open_as, home):
    _, _, path = home
    page = open_as(ADMIN)
    expect(page.locator("#user")).to_have_text("Gio")
    steps = page.locator("#steps button")
    expect(steps.first).to_have_text("1. Assistant (optional)")  # first, for the devices step (HOUSE-155)
    expect(page.locator("#llm-url")).to_be_visible()
    steps.nth(1).click()
    expect(steps.nth(1)).to_have_text("2. Home and contract")
    expect(page.locator("#home-name")).to_be_visible()
    page.fill("#home-name", "Test home")
    steps.filter(has_text="Summary").click()
    expect(page.locator("#step-summary")).to_be_visible()
    page.click("#save")
    expect(page.locator("#message")).to_contain_text("Home file saved")
    assert load_config(path).home.name == "Test home"


def test_the_map_is_drawn_in_the_setup_and_saved_with_the_home(open_as, home):
    # HOUSE-141: the map starts from the devices, a room is added, and the room of each device follows the map
    _, _, path = home
    page = open_as(ADMIN)
    expect(page.locator("#llm-url")).to_be_visible()  # the setup opens on its first step, the assistant
    page.locator("#steps button").filter(has_text="Map").click()
    expect(page.locator("#map-missing")).to_have_text("Every device of the home is on the map.")
    marks = page.locator("#map-plan .device-mark")
    expect(marks.first).to_be_visible()
    placed = marks.count()
    page.click("#map-add-room")
    expect(page.locator("#map-detail h3")).to_have_text("New room")
    page.locator("#map-catalog [data-thing=fridge]").click()
    expect(marks).to_have_count(placed + 1)
    page.locator("#steps button").filter(has_text="Summary").click()
    page.click("#save")
    expect(page.locator("#message")).to_contain_text("Home file saved")
    saved = load_config(path)
    assert [r.name for r in saved.map.floors[0].rooms][-1] == "New room"
    assert all(d.floor for d in saved.devices) and any(i.thing == "fridge" for i in saved.map.floors[0].items)


def test_a_family_member_cannot_open_the_setup_or_the_control_page(open_as, home):
    url, services, path = home
    page = open_as(FAMILY)
    expect(page).to_have_url(
        url + "dashboard.html"
    )  # HOUSE-149 (the page drops its "entry" mark, HOUSE-158): the server sends the family to the dashboard
    page.goto(url + "admin.html")
    expect(page.locator("#message")).to_have_text("This page is for Home Assistant administrators only.")
    expect(page.locator("#all-advice")).to_be_hidden()
    # and asking the API by hand from the same browser gives the same answer
    for method, api in (("GET", "api/control"), ("GET", "api/setup"), ("POST", "api/modes/advice")):
        response = page.request.fetch(url + api, method=method, data={} if method == "POST" else None)
        assert response.status == 403, api
    assert services.changes == [] and not path.exists()


def test_without_ingress_nobody_gets_in(browser, home):
    url, _, _ = home
    context = browser.new_context()
    try:
        response = context.new_page().goto(url + "api/me")
        assert response.status == 403 and "Home Assistant" in response.text()
    finally:
        context.close()


@pytest.mark.requirement("RF-14")
def test_the_control_page_sends_every_device_back_to_advice(open_as, home):
    _, services, _ = home
    page = open_as(ADMIN, "admin.html")
    expect(page.locator("#services")).to_contain_text("connector")
    expect(page.locator("#devices")).to_contain_text("lavatrice")
    # the forecaster down before the setup is saved: the page says why and still opens (HOUSE-140)
    expect(page.locator("#forecasts")).to_contain_text("start once the setup is saved")
    expect(page.locator("#studies")).to_contain_text("Save the setup")
    expect(page.locator("#studies")).not_to_contain_text("null")  # the missing pairing card leaves no text
    page.click("#all-advice")
    expect(page.locator("#message")).to_have_text("All devices are in advice.")
    assert ("POST", "/modes/advice", {"user": "Gio"}) in services.changes


@pytest.mark.requirement("RF-14")
def test_a_family_member_sees_the_dashboard_and_asks_the_assistant(open_as, home):
    _, services, _ = home
    page = open_as(FAMILY, "dashboard.html")
    expect(page.locator("#saving-today")).to_have_text("€0.42")
    expect(page.locator("#advice")).to_contain_text("Start the washing machine at 13:00")
    expect(page.locator("#scene svg")).to_have_count(1)
    expect(page.locator("#today svg")).to_have_count(1)
    expect(page.locator("#plan svg")).to_have_count(1)
    expect(page.locator("#forecasts")).to_contain_text("Not available now")  # one part down, the page still opens
    expect(page.locator("#map")).to_contain_text("No devices in the home file")
    expect(page.locator("#rules")).to_contain_text("not in this test")
    page.fill("#question", "How much do I save today?")
    page.click("#chat button")
    expect(page.locator("#chat-log .msg.user")).to_have_text("How much do I save today?")
    expect(page.locator("#chat-log .msg.assistant")).to_have_text(
        "You asked: How much do I save today? Today you save €0.42."
    )
    assert services.changes == [("POST", "/chat", {"question": "How much do I save today?"})]


def test_study_now_on_the_page_of_the_pc_reaches_the_trainer(browser, tmp_path):
    # the button sent nothing once the page drew the working bar before the request (HOUSE-169)
    from housemind.trainer import station

    class Server:
        url, token = "http://home:8765", "x"

        def summary(self):
            return {"forecasts": [], "studies": [], "replay": None}

    page_of_pc = station.Station(Server(), tmp_path, {})
    page_of_pc.sleeping_until(datetime(2026, 12, 7, 1, 30).astimezone())  # waiting for the night, as after a run
    server = station.serve(0, page_of_pc, host="127.0.0.1")
    context = browser.new_context(locale="en-GB")
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.get_by_role("button", name="Study now").click()
        assert page_of_pc.wake.wait(5) and not errors
        expect(page.locator("#working")).to_be_visible()
    finally:
        context.close()
        server.shutdown()

"""The pages in a real browser (HOUSE-127): setup, control, dashboard and chat, for an administrator and for a
member of the family. The web service runs as in the add-on, behind a stand-in for Ingress that adds who is
asking; the other services are fakes that answer what the pages need.

Needs Playwright and its Chromium (``pip install playwright && playwright install chromium``); without them the
tests are skipped. CI runs them in their own job.
"""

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
                "advice": [{"text": "Avvia la lavatrice alle 13:00"}],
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
            return {"answer": f"Hai chiesto: {body['question']}. Oggi risparmi 0,42 €.", "source": "llm"}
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
        context = browser.new_context(extra_http_headers={"X-Remote-User-Id": user}, locale="it-IT")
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
    expect(page.locator("#home-name")).to_be_visible()
    page.fill("#home-name", "Casa di prova")
    steps = page.locator("#steps button")
    expect(steps.first).to_have_text("1. Casa e contratto")
    steps.filter(has_text="Riepilogo").click()
    expect(page.locator("#step-summary")).to_be_visible()
    page.click("#save")
    expect(page.locator("#message")).to_contain_text("File della casa salvato")
    assert load_config(path).home.name == "Casa di prova"


def test_a_family_member_cannot_open_the_setup_or_the_control_page(open_as, home):
    url, services, path = home
    page = open_as(FAMILY)
    expect(page.locator("#message")).to_have_text("La configurazione è solo per gli amministratori di Home Assistant.")
    expect(page.locator("footer")).to_be_hidden()
    page.goto(url + "admin.html")
    expect(page.locator("#message")).to_have_text("Questa pagina è solo per gli amministratori di Home Assistant.")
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
    expect(page.locator("#forecasts")).to_contain_text("not in this test")  # one part down, the page still opens
    page.click("#all-advice")
    expect(page.locator("#message")).to_have_text("Tutti i dispositivi sono in consigli.")
    assert ("POST", "/modes/advice", {"user": "Gio"}) in services.changes


@pytest.mark.requirement("RF-14")
def test_a_family_member_sees_the_dashboard_and_asks_the_assistant(open_as, home):
    _, services, _ = home
    page = open_as(FAMILY, "dashboard.html")
    expect(page.locator("#savings")).to_contain_text("0,42 €")
    expect(page.locator("#advice")).to_have_text("Avvia la lavatrice alle 13:00")
    expect(page.locator("#today svg")).to_have_count(1)
    expect(page.locator("#plan svg")).to_have_count(1)
    expect(page.locator("#forecasts")).to_contain_text("Non disponibile ora")
    page.fill("#question", "Quanto risparmio oggi?")
    page.click("#chat button")
    expect(page.locator("#answer")).to_have_text("Hai chiesto: Quanto risparmio oggi?. Oggi risparmi 0,42 €.")
    assert services.changes == [("POST", "/chat", {"question": "Quanto risparmio oggi?"})]

# HouseMind demo

A web page that replays weeks of the NIST house as HouseMind would run them: the optimizer's plan for the battery
(simulated), the heat pump, the water heater, the washer, dryer and dishwasher and the dehumidifier, against the house
as it really went. On the page:

- **The home now**: sun, consumption, battery and grid, minute by minute, with the weather of that moment.
- **Four weeks**, one per season, and **the year** month by month, with the energy bought and the net bill.
- **Switches**: battery on or off, heat pump managed by HouseMind or left to its thermostat, alarm.
- **Alerts** HouseMind would send now, and the **schedule** of the appliances it moved.
- **The assistant**: questions about the moment shown, answered by an LLM that sees the same data as the page.
- **Your home**: a floor plan with the appliances, which light up when they run.
- **House rules**: the rules the optimizer follows; saved and recalculated from the page.
- **Home Assistant**: the page writes its values as `sensor.housemind_*` and follows three switches.

The data are simulated: the NIST house has no battery and was never run by HouseMind.

## Run

1. Run `notebooks/optimizer/01_optimizer.ipynb` over the whole period (`QUICK = False`).
2. Build the page's data: `python demo/build_demo_data.py` (it writes `demo/static/week-*.json` and `year.json`).
3. Start the server from the repository: `python demo/server.py`, then open http://localhost:8765.

The page works without anything else. The chat needs `LLM_API_KEY`, `LLM_API_URL` and `LLM_MODEL` in `.env` (any API
compatible with OpenAI chat completions); Home Assistant needs `HA_URL` and `HA_TOKEN`.

**Recalculating.** "Save and recalculate" writes the rules to `house-rules.json` and replays the four weeks with the
optimizer notebook, in parallel (a few minutes), with the environment variables listed in its "How to run" cell. The
replays go to `DATA_DIR/NIST/runs/demo/` and to their own MLflow database, apart from the study's runs. This needs the
repository's Python environment, so it works only outside Docker.

## With Home Assistant (Docker)

From this folder:

```
docker compose up -d                    # Home Assistant on http://localhost:8123
docker compose --profile app up -d      # also the demo, in a container, on http://localhost:8766
```

On the first start create the Home Assistant user, then a long-lived access token (profile > security) and put it in
`.env` as `HA_TOKEN`. `homeassistant/configuration.yaml` defines the three switches (`input_boolean.housemind_*`); the
rest of the folder is written by Home Assistant and stays out of Git.

| File | What it is |
| --- | --- |
| `server.py` | Serves the page, the chat, the rules and the Home Assistant calls; Python standard library only |
| `build_demo_data.py` | Turns the optimizer's runs into the page's JSON files |
| `static/` | The page and its data |
| `house-rules.json` | The house rules, edited from the page |
| `Dockerfile`, `compose.yaml` | The demo and Home Assistant in containers |
| `homeassistant/configuration.yaml` | The demo's switches in Home Assistant |

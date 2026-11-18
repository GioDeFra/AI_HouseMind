# Experiments

What was tried and did not become part of HouseMind, and why. Failed or superseded attempts are kept here so that the
choices in the main notebooks can be traced back to the evidence behind them.

Each block of the study has its own folder (`experiments/<block>/`) for notebooks of discarded attempts, when they are
worth keeping. The register below lists every attempt, with or without a notebook.

| Column | Meaning |
| --- | --- |
| ID | Block letter and number: W weather, P PV, H heat pump and dehumidifier, N non-controllable consumption, F flexible loads, O optimizer, G generalization |
| Tried | What was done |
| Result | What it showed, with numbers where they exist |
| Why not kept | The reason it was discarded or replaced |
| What followed | The choice that replaced it, and where it is |

## Register

| ID | Tried | Result | Why not kept | What followed |
| --- | --- | --- | --- | --- |
| W-01 | Weather forecast simulated as measured weather plus a Gaussian error of assumed size (temperature 0.5 °C at 1 h up to 1.7 °C at 24 h; irradiance 8–15 % of clear sky) | Real HRRR errors are much larger: temperature 1.1 °C at 1 h and 1.8 °C at 14 h; irradiance about 35–40 % of clear sky in daylight | Too optimistic: models trained on it would trust the forecast more than a real one deserves | Real HRRR forecasts at the house: `weather/02`, `weather/03`, `weather/04` |
| W-02 | 24 h weather forecasts from GFS, the model that reaches beyond 15 h | Archive not reachable for 2015 | No data | HRRR leads 6–15 h measure how the error grows; beyond 14 h the growth is extrapolated, and the 24 h table is measured weather plus real HRRR errors (`weather/04`, section 5) |
| W-03 | HRRR irradiance taken as it is on the plane of the panels | HRRR is about 40 % sunnier than the house sensor, also on clear hours; the panels agree with the sensor | Cause not established | No correction: the models see the excess and learn it, as with any real forecast (`weather/04`, section 2) |
| P-01 | PV models with the simulated irradiance error doubled (`All together, 2× sun error`), to see how much the result depends on the assumed forecast quality | With the HRRR forecasts it gave exactly the same numbers as `All together`: the doubling only acted on the simulated forecast | No longer meaningful once the forecasts are real | Removed from `pv/03` and `pv/04`; `All together, perfect` still shows what the forecast error costs |

## Limits of the study data

- **HRRR covers only the United States.** It serves the study of the NIST house; a HouseMind installation reads its
  weather forecasts from a provider that covers its location.

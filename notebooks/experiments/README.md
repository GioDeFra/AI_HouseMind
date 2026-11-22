# Experiments

What was tried and did not become part of HouseMind, and why. Failed or superseded attempts are kept here so that the
choices in the main notebooks can be traced back to the evidence behind them.

Each block of the study has its own folder (`experiments/<block>/`) for notebooks of discarded attempts, when they are
worth keeping. The register below lists every attempt, with or without a notebook.

The notebooks of discarded attempts keep the code they were tested with: ruff does not lint them, and CI does not check
their cell order, since some are trained over several sessions on a GPU machine (Paperspace). Each run is logged to
MLflow, experiment `HouseMind-<block>-history`. Runs trained on another machine are brought in with
`log_to_mlflow.ipynb`, which also reads the results of the notebooks that cannot run here (licensed data, GPU).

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
| H-01 | Heat pump 24 h: one XGBoost model for every lead, removing or adding groups of inputs (`heat_pump/24h_01`) | Best 0.222 kW against 0.198 kW for the same time yesterday; at 1 hour 0.226 kW against 0.105 kW for the last hour; month and day of the year made it worse (0.243 kW with them, 0.227 without) | Lost to the simplest baseline, mostly in spring and in the first hours | Inputs kept (weather forecast, indoor sensors); month and day of the year only with 2 years of data; structure changed in H-02 |
| H-02 | Heat pump 24 h: one model per group of leads, each learning the change from a known value (`heat_pump/24h_02`) | 0.201 kW (0.135 July–January) against 0.198 kW (0.185) for the same time yesterday; at 1 hour 0.101 kW, level with the last hour | Tied with the baseline over the year; the nearly-off hours forecast at 0.19 kW against 0.04 | **Partly adopted:** lead groups and residual are in the final model |
| H-03 | Heat pump 24 h: weather against yesterday, temperature path, on/off stages, monthly retraining (`heat_pump/24h_03`) | `All together` 0.145 kW (0.123 July–January) against 0.198 kW (0.185) for yesterday; monthly retraining the largest gain; two stages alone no gain; tuning 0.130 against 0.129 kW | The nearly-off hours stayed forecast too high (0.10 kW against 0.04); simulated weather | **Partly adopted:** `All together` plus a calibration of the nearly-off hours, on the HRRR forecasts, is the final 24 h model (`heat_pump/02`) |
| H-04 | Heat pump 24 h: encoder–decoder LSTM, on this house, on 22 Austin homes, and pretrained on Austin then fine-tuned (`heat_pump/24h_04`, GPU) | This house only 0.284 kW; Austin + fine-tuned 0.147 kW; mean with XGBoost 0.136 kW | A year of one home is too little for an LSTM; the gain over XGBoost needs a GPU and licensed data from other homes | XGBoost kept; pretraining on other homes stays an idea for new homes with little data |
| H-05 | Heat pump 24 h: a model of the Austin homes as an input of H-03 (`heat_pump/24h_05`) | Not run to the end: no result | — | Not adopted |
| H-06 | Heat pump 2 h: one model, as H-01 at 15 minutes (`heat_pump/2h_01`) | Best 0.184 kW against 0.179 kW for the last hour; at 15 minutes 0.176 against 0.158 kW; the perfect forecast gained little | Lost to copying the last hour | Structure changed in H-07 |
| H-07 | Heat pump 2 h: lead groups and residual from the last hour (`heat_pump/2h_02`) | 0.172 kW against 0.179 kW; backup peaks above 3 kW forecast at 2.07 kW against 3.74; the May fold badly forecast | Small gain only | **Partly adopted:** lead groups and residual |
| H-08 | Heat pump 2 h: temperature path, on/off stages, monthly retraining (`heat_pump/2h_03`) | `All together` 0.151 kW (0.136 July–January) against 0.179 kW (0.174) for the last hour; tuning changed nothing (0.121 kW both) | The nearly-off intervals stayed forecast too high; simulated weather | **Partly adopted:** `All together` plus calibration, on the HRRR forecasts, is the final 2 h model (`heat_pump/03`) |
| H-09 | Dehumidifier 24 h: direct and two-stage forecast (`heat_pump/dehumidifier_01`) | 0.040 kW against 0.052 kW for yesterday (0.048 against 0.074 July–January), but from July 23 % too low: its power changes with the season | See H-11 | — |
| H-10 | Dehumidifier 24 h: on threshold from the data, recent state, humidity detail, moisture balance (`heat_pump/dehumidifier_02`) | No input helped: every version 0.040 kW, the bias from July stayed near −24 % | See H-11 | — |
| H-11 | Dehumidifier 24 h: the heat pump measured and forecast as inputs (`heat_pump/dehumidifier_03`) | No gain from the heat pump forecast; even the heat pump known exactly only 0.037 kW against 0.040 | It starts when its own humidistat decides, at moments nothing outside it shows | **Forecasting dropped:** HouseMind controls the dehumidifier with a humidity model instead |
| N-01 | Non-controllable 2 h and 24 h: the starting configuration B6, first designed on the Austin homes, with the routine read exactly 24 or 168 h back and an alarm derived from consumption (`non_controllable/01`) | 2 h 8.03 % against 8.00 % for the same hour last week; 24 h 8.82 % against 8.05 %; worst months March and November, after the clock changes | Did not beat copying last week; the alarm is found from the consumption of the whole absence, so it reads the future | Routine read at the local clock hour in N-02 |
| N-02 | Non-controllable 2 h: routine read at the local clock hour, re-planning every 15 minutes with a correction from the last error (`non_controllable/02`) | Local clock 6.20 % against 8.04 % with B6 lags and 7.42 % for last week; the correction changed nothing (6.20 %); alarm 6.10 %, still reading the future | Correction without gain; alarm not usable | **Partly adopted:** the local clock is in both final models (`non_controllable/01`, `02`), with an alarm simulated from the presence of the occupants |
| O-01 | Optimizer v1: a rolling 24 h plan (mixed-integer program) of the battery, water heater, washer, dryer, dishwasher and dehumidifier, with the heat pump left to its thermostat and forecast (`optimizer/01_without_heat_pump_control`) | March–January bill 233.1 € against 277.2 € for the same devices on their own controllers with the battery (−16 %); November–January 289.1 € against 300.8 € (−4 %); perfect forecasts 200.9 € | The heat pump, 37 % of the consumption, stays out of the plan: the devices left are too small to change the bill much | The heat pump enters the plan in O-02 |
| O-02 | Optimizer v2: the heat pump in the plan, free to take any mean power every hour at no cost, through a thermal model of the house (`optimizer/02_free_heat_pump_power`) | 103.7 € against 277.2 € (−63 %); November–January 244.8 € against 300.8 €; but 588 heat pump starts against 263, and 518 °C·h outside the comfort band against 399 for the thermostat | A real heat pump cannot follow such a plan: the result is an upper bound of what the heat pump is worth | **Replaced:** the final optimizer (`optimizer/01_optimizer.ipynb`) gives the heat pump the limits of the real machine |
| G-01 | First generalization to other homes: copies of the PV and non-controllable notebooks driven by a `house.json` (time zone, holidays, folds, removed channels, devices), tried on a Pecan Street home in Austin | The notebooks ran on the other home; the optimizer v1 there saved almost nothing against simple rules with a battery (−0.02 %), because that home has little to shift and no indoor temperature to control the air conditioning | Copying notebooks for each home does not scale, and keeps study and production mixed | Production code in `src/` with one configuration per home (`houses/<home>.yaml`); the `house.json` fields are the starting point of its schema |

The heat pump attempts use a **simulated weather forecast** (measured weather plus an assumed error), as designed
before the HRRR forecasts were available: their numbers compare with each other, not with the final models. Each
notebook ends with a "Result and decision" section. H-04 needs the licensed Austin data and a GPU, and H-05 was not run
to the end, so their notebooks show the outputs they have. All results are in MLflow, experiment
`HouseMind-heat-pump-history`.

The non-controllable attempts use the same 6 time-based folds as the final models and **no weather**. Their alarm is
derived from the consumption of the whole empty period, so it reads the future and its gain is only an upper bound;
the final models replace it with a simulated person. All results are in MLflow, experiment
`HouseMind-non-controllable-history`. G-01 has no notebook here: it ran on licensed Austin data, and its result is
the reason for one configuration per home in `src/`.

The optimizer attempts replay March 2015 – January 2016 with the same out-of-sample forecasts as the final optimizer,
the same example tariff and a simulated 10 kWh battery, so their numbers compare with the final one. All results are
in MLflow, experiment `HouseMind-optimizer-history`.

## Limits of the study data

- **HRRR covers only the United States.** It serves the study of the NIST house; a HouseMind installation reads its
  weather forecasts from a provider that covers its location.
- **Pecan Street data (Austin homes) are licensed.** Only aggregate results may be shown; the data stay outside the
  repository.

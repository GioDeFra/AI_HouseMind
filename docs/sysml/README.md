# HouseMind system model (SysML v2)

HouseMind in four views, from the model in [`housemind.sysml`](housemind.sysml). The complete list of requirements is
on Confluence (02 · Requirements); the detailed architecture on 03 · Architecture.

## 1. What HouseMind must achieve

The six goals of the project, each with the main requirements behind it.

<table><tr>
<td><img src="diagrams/1a-requirements.svg" alt="Goals O1-O3 and their requirements"></td>
<td><img src="diagrams/1b-requirements.svg" alt="Goals O4-O6 and their requirements"></td>
</tr></table>

## 2. What it is made of

One Home Assistant add-on with five services, and what is around it, including the PC of the family that trains
the forecasts. Each service is its own process with its own
data; inside the add-on the lines below travel as MQTT events or REST calls.

![Blocks](diagrams/2-blocks.svg)

| Line | What passes along it |
|---|---|
| Home Assistant — connector | sensor readings in, device commands and notifications out |
| weather service — connector | weather forecast for the location of the home |
| connector — forecaster | readings and weather |
| forecaster — planner | forecasts of solar production and consumption |
| planner — connector | commands and notifications to send |
| web — planner | house rules in, plan and advice out |
| assistant — planner | the current plan, to answer questions about it |
| family — web | rules and questions in, dashboard and alerts out |
| web — assistant | questions and answers |
| assistant — language model | a minimal context of the moment, never the history |
| forecaster — PC of the home | the data of a study out, the model and its report back; the data are deleted from the PC once the study is sent |

## 3. What it does every hour

Read, forecast, plan; then command the devices or give advice; alert the family only when it is worth it. The cycle
also runs at once when the family changes a rule.

![Hourly cycle](diagrams/3-hourly-cycle.svg)

## 4. How each device is controlled

Each device starts in advice mode. When it has an entity to command, a power sensor of its own and a model ready,
the administrator can start a 24-hour trial, in which HouseMind only shows what it would command; after it, the
administrator confirms automatic mode. If someone changes the device by hand, HouseMind leaves it alone for four
hours; after three commands in a row not followed, the device goes back to advice. The person always has the last
word, and every device can be brought back to advice at any moment.

![Device states](diagrams/4-device-states.svg)

## Which service answers each requirement

See [traceability.md](traceability.md), generated from the `satisfy` statements of the model.

## Regenerating the diagrams

The model is checked and drawn with the SysML v2 Pilot Implementation, in its own environment:

```bash
conda create -n sysml -c conda-forge jupyter-sysml-kernel
conda activate sysml
python docs/sysml/render_views.py
```

The script stops if the model has an error; otherwise it rewrites `diagrams/` and `traceability.md`. The model can
also be opened in a notebook with the `sysml` kernel: paste `housemind.sysml` into a cell, then draw a view with
`%viz`, for example `%viz --view=state HouseMind::Behaviour::Device`.

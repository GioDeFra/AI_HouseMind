# HouseMind user guide

HouseMind looks at how the home uses energy, forecasts the next hours and plans when it is worth running the
battery, the heat pump, the water heater, the appliances and the car. At first it only gives advice; each device
can later be handed over to HouseMind, one at a time.

This guide assumes the add-on is installed and started ([installation](install.md)).

- [Who sees what](#who-sees-what)
- [The setup](#the-setup)
- [The first days](#the-first-days)
- [The dashboard](#the-dashboard)
- [HouseMind in Home Assistant](#housemind-in-home-assistant)
- [Advice and automatic mode](#advice-and-automatic-mode)
- [The control page](#the-control-page)
- [Training on a PC](#training-on-a-pc)
- [Your data](#your-data)
- [Common problems](#common-problems)

## Who sees what

HouseMind uses the users of Home Assistant, so there is no account to create.

- **Administrators** of Home Assistant see the setup and the control page, and change rules, devices and modes.
- **Everyone else** sees the dashboard: what the home is doing, the plan, the advice and the assistant. They can
  press the night button, but cannot change the setup.

## The setup

The setup opens by itself the first time an administrator opens HouseMind. Each step can be revisited before
saving, and the whole setup can be done again later from the control page (**Setup of the home**).

### Assistant (optional)

If you want the assistant, set it up first: in the devices step it proposes the technical limits of each device
from its brand and model. It works with any service that offers a chat completions API, or with a model running
on a machine of the home (for example Ollama), in which case no key is needed and nothing leaves the home.

Fill in the API address, the model and the key, the price per 1000 tokens and a monthly spending limit. The key is
kept among the secrets of the add-on and never appears in the logs. Without an assistant HouseMind works all the
same and explains its decisions with plain texts.

### Home and contract

Place, time zone, currency and units come from Home Assistant. The tariff starts from an example with three time
bands: replace it with the prices of your bill, or use a single price. Add the price at which the grid buys your
energy, if you have solar panels, and the contracted power.

### Sensors

The sensors of Home Assistant are listed by room, each with a small graph of its last 24 hours. Drag each one into
the right box: grid, solar, total consumption, heat pump, water heater, appliances, dehumidifier, electric car,
other loads, indoor climate. The boxes start already filled from the Energy panel; check them rather than trusting
them. A box only accepts sensors of a fitting kind and unit.

### Devices

For each device enter brand and model. With the assistant set up, HouseMind proposes its limits (power, capacity,
duration of a cycle); check them against the manual and correct them if needed. Without the assistant, type them
by hand. This is also where you choose, for each device, the Home Assistant entity HouseMind may command later.
It can be left empty: the device then stays in advice mode.

### Map of the home

Draw the floors and the rooms and drag each device where it is. The map is used on the dashboard to show which
devices are running. You can also add things HouseMind does not plan, like the fridge or the oven, to find your
way around.

### Rules

Only the rules of the devices you have are shown, with three profiles to start from: **Saving**, **Balanced** and
**Comfort**. A rule can be added to a device, for example quiet hours for the washing machine, a time by which the
dishwasher must be done, a comfort band for some hours for the heat pump, or a higher battery reserve in the
evening.

**Home empty and night** tell HouseMind when nobody is home and when the family sleeps. Choose and order the
sources found in Home Assistant (alarm, people, phones, buttons); the sleep schedule is used only when none of
them answers. Sources about people are used only with the consent of the people concerned. A preview shows what
HouseMind would have decided last night with these settings.

### Summary

The summary checks the configuration: a missing consumption sensor, a sensor counted twice, how much of the
consumption the device sensors cover. The home is saved only if these checks pass. After saving, the services
start again with the new setup and the first plan arrives within an hour.

### CSV history (optional, after saving)

If Home Assistant keeps little history, you can import a file of past readings, for example the 15-minute curve
from the grid operator or an export of the inverter. Match the columns to the sensors and set the time zone.
Readings every 15 minutes or finer serve both the 24-hour and the 2-hour forecasts; hourly readings only the
24-hour one. An imported file can be removed as a whole later.

A large file takes a while to be taken in: the control page shows the progress, and the studies on the PC wait
for it to finish.

## The first days

HouseMind starts with a simple rule for the forecasts (the same hour of the previous days) and replaces it with a
model as soon as a model forecasts better on the days that follow. In the first days the advice is therefore more
cautious; it improves as the history grows and, much faster, with a PC that trains the models.

Devices start in **advice** mode. Automatic mode can be started only after at least 7 days of plans (see below).

## The dashboard

The dashboard is the page everyone sees. From top to bottom:

- **Consumption and production, last 24 hours**: what the home took from the grid, what the panels produced.
- **Plan of the devices**: when each device should run in the next 24 hours, and why.
- **Battery**: the planned charge hour by hour, if there is a battery.
- **Forecasts, next 24 hours**: consumption and solar production with their band. The band is the range in which
  the real value falls about 8 times out of 10.
- **Advice**: what is worth doing now, with the expected saving.
- **Ask HouseMind**: the assistant. It answers questions about the plan ("why is the dishwasher at 14:00?"),
  using only the plan, the forecasts and the rules of the next hours.
- **Your home**: the map, with the devices that run in this hour.
- **Rules of the home**: the rules in force, read only.

The **Night** button, available to everyone, tells HouseMind that the family is going to sleep now, earlier than
the usual schedule: the plan treats the next hours as night. It turns off by itself at the next wake-up.

### Notifications

HouseMind sends a notification only when there is something worth doing: an action that saves at least 0.20 € or a
solar surplus to use. It sends at most one about the same thing every 4 hours, and none during the sleep hours. It also warns
when a service stops answering or the readings stop arriving, and again when the problem is over.

## HouseMind in Home Assistant

HouseMind also writes its state in Home Assistant as sensors, updated every 5 minutes, so it can be used in your
own dashboards and automations:

| Sensor | What it holds |
|---|---|
| `sensor.housemind_status` | Whether the services are working |
| `sensor.housemind_saving_today`, `sensor.housemind_saving_month` | The saving of the day and of the month |
| `sensor.housemind_advice` | The current advice, in the attribute `advice` |
| `sensor.housemind_forecast_consumption` | The consumption forecast for the next hours |
| `sensor.housemind_plan_<device>` | The plan of each device |
| `sensor.housemind_comfort` | The indoor temperature and the comfort band |
| `sensor.housemind_data_age` | How old the last reading is |

The repository has a ready dashboard with these sensors,
[`deploy/homeassistant/housemind-dashboard.yaml`](../deploy/homeassistant/housemind-dashboard.yaml). To add it:

1. In Home Assistant open **Settings → Dashboards** and press **Add dashboard**, then **New dashboard from
   scratch**. Give it a name, for example HouseMind.
2. Open the new dashboard, press the pencil (or the three dots and **Edit dashboard**), then the three dots again
   and **Raw configuration editor**.
3. Delete what is there, paste the content of the file and save.
4. In the card *Consumption and production*, replace `sensor.home_power` and `sensor.inverter_power` with the
   consumption and solar sensors of your home, the same chosen in the setup.

If a card shows "Entity not available", HouseMind has not written that sensor yet: the plan and the forecast
sensors appear after the first plan, the comfort sensor only if the home has an indoor temperature sensor.

## Advice and automatic mode

Each device has a mode, changed on the control page under **Devices**:

| Mode | What happens |
|---|---|
| **advice** | HouseMind plans the device and suggests what to do. You decide. |
| **manual** | HouseMind leaves the device alone and plans the rest of the home around it. |
| **paused** | Like manual, for a while: useful during holidays or repairs. |
| **trial** | For 24 hours HouseMind writes what it would have commanded, without sending anything. |
| **automatic** | HouseMind sends the commands to the device through Home Assistant. |

A device can go into trial only when:

- it has an entity to command, chosen in the devices step;
- it has a power sensor of its own;
- the home has at least 7 days of plans;
- a trained forecast model is in use;
- the model of the device, learned from its history, is ready.

The control page lists what is still missing for each device. After the trial, look at the commands HouseMind
would have sent and, if they make sense, switch the device to automatic.

In automatic mode every command is checked against the limits of the device and the comfort band before it is
sent, and then read back. If someone changes the device by hand, HouseMind steps aside for 4 hours. If three
commands in a row are not followed, the device goes back to advice and the control page says why. The button
**Put every device back in advice now** stops every command at once.

## The control page

The control page is for administrators. The sections, in order:

- **Now on the home server**: what HouseMind is doing.
- **Training on a PC of the home**: the paired PCs, the last studies and the replay of the last year.
- **Rules of the home**, **Weight of comfort in the plan**, **Home empty and night**, **Contract**: the same
  settings as in the setup. Every change makes HouseMind plan again at once.
- **People of the home**: who the sources of presence belong to, and their consent.
- **Setup of the home**: to go through the setup again.
- **Services**: the state of the five services.
- **Devices**: the mode of each device and what is missing for automatic mode.
- **Command log**: every command sent in the last three months, with its result.
- **Forecasts**: the model in use, its error day by day and its drift.
- **Data quality (last 7 days)**: coverage and gaps of each sensor, and the values refused because out of range.
- **Annotations**: days to treat differently in training, for example a fault of a sensor, a holiday with the
  home empty or an exceptional day.
- **Imported history**: the CSV files imported, with the option to remove them.
- **Language model spending**: what the assistant cost this month against the limit.
- **The data of the home**: export as CSV, or delete.

## Training on a PC

With a PC paired (see [installation](install.md#5-optional-a-pc-that-trains-the-forecasts)), every night the
home server tells the PC which forecasts need a new study. The PC repeats on the data of the home the same study
used to develop HouseMind and sends back a model. The model is first put **on trial**: the home server uses it
only if it forecasts better than the current one on the following week. The control page and the page of the PC
show until when a model is on trial.

The page of the PC (<http://localhost:8770>, on the PC itself) shows:

- what the PC is doing and, while it works, which study it is on and since when;
- the studies made, with their error against the simple rule;
- the drift reports of each study;
- the cores it may use: choose how many in **This PC**; the choice applies from the next study;
- **Study now**, to start at once instead of at night.

### The last year with HouseMind

With the first studies the PC plays the last year of the home again, hour by hour, as if HouseMind had been
there: the forecasts of each day come from a model trained only on the days before, the appliances and the car are
moved within their rules, and then each hour is settled with what really happened. The result is the bill with
and without HouseMind, month by month, and the best possible with perfect forecasts.

It is a cautious estimate: presence, the night button and the annotations are left out, and the heat pump and the
water heater are kept as they ran.

If the home has no battery, a battery can be tried on the control page under **Try a battery in the replay**: set
capacity and power, then press **Study now** on the page of the PC (or wait for the night). The result compares
three cases: the home without a battery, the same battery left on its own, and the battery planned by
HouseMind.

## Your data

- The readings and the history stay in the home, in the add-on's folder. Raw readings are kept 90 days, the
  hourly series longer, for the training.
- Leaving the home: the location, for the weather forecast, and, if the assistant uses an external service, the
  question with the plan and the rules of the next hours. Never the history of the readings.
- The PC that trains the models receives the data of a study only while the study runs, and deletes them when it
  is sent.
- Everything can be exported as CSV or deleted from the control page.

## Common problems

**The setup does not save.** The summary lists the checks that fail. The most common one is a sensor counted twice,
for example the total consumption also placed among the devices.

**The forecasts stay on the simple rule.** A model is used only when it does better than the rule. With little
history, or without a PC, this can take a few weeks.

**A device cannot be set to automatic.** The **Devices** section on the control page lists what is missing.

**The PC does not pair.** The code is valid once and for 10 minutes: take a new file from the control page and start
it right away. Check that the `trainer` option is on, that port 8765 has a number under Network and that the PC
reaches the Home Assistant machine.

**The PC is paired but does not study.** If an imported history is still being taken in, the studies wait for it.
After a reinstall of HouseMind, the PC must be paired again with a new file.

**Study now does not react.** Reload the page of the PC (Ctrl+Shift+R): a page left open across an update of the
trainer may still be the old one.

**The assistant does not answer.** Check the key and the address in the setup, and the spending of the month on the
control page: when the limit is reached, the assistant stops until the next month.

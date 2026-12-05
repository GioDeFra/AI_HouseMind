# Installing HouseMind

This guide covers the installation of the add-on on Home Assistant and, optionally, of the trainer on a PC of the
home. Using HouseMind once it is installed is described in the [user guide](user-guide.md).

## What you need

- **Home Assistant OS** (or a Supervised installation): add-ons are not available on Home Assistant Container or
  Core.
- A machine for Home Assistant with an amd64 or aarch64 processor and at least 4 GB of RAM. A mini PC, an old
  laptop or a Raspberry Pi 4/5 with 4 GB or more is enough.
- The consumption of the home already visible in Home Assistant, ideally in the **Energy** panel: a sensor of the
  grid (import and, with solar panels, export) and, if present, of the solar production and of the battery.
  Sensors of single devices (heat pump, water heater, washing machine, car charger) are optional but let
  HouseMind plan them.
- Some history helps: with at least a few weeks of readings in Home Assistant, the forecasts start from the data
  of the home instead of a simple rule. A CSV of past readings can also be imported during the setup.
- Optional: an API key of a language model for the assistant, or a model running on a machine of the home
  (for example Ollama). HouseMind works without it.
- Optional: a PC with Docker, to train the forecasts on the data of the home (section 5).

## 1. Add the repository

1. In Home Assistant open **Settings → Add-ons → Add-on Store** (in recent versions the menu may be called
   **Apps**).
2. Open the menu with the three dots in the top right corner and choose **Repositories**.
3. Paste the address of the repository and press **Add**:

   ```
   https://github.com/GioDeFra/AI_HouseMind
   ```

4. Close the window. If HouseMind does not appear in the store, use **Check for updates** from the same menu, or
   reload the page.

## 2. Install the add-on

1. Open **HouseMind** in the store and press **Install**. The image is downloaded from GitHub; on a slow
   connection this takes a few minutes.
2. Before starting it, open the **Configuration** tab if you want to change the options (they can be changed
   later as well):

   | Option | Default | Meaning |
   |---|---|---|
   | `log_level` | `info` | How much the add-on writes in its log. `debug` only when looking for a problem. |
   | `notify_service` | `notify.notify` | The service used for the notifications, for example `notify.mobile_app_<phone>` for the Home Assistant app on a phone. |
   | `trainer` | off | Lets a PC of the home train the models (section 5). |
   | `history_days` | `365` | How many days of history are read from Home Assistant at the first start (30 to 730). |

3. In the **Info** tab turn on **Start on boot** and **Show in sidebar**, then press **Start**.

The first start takes longer than the next ones: the add-on reads the history of the sensors from Home
Assistant. The **Log** tab shows the progress.

## 3. The setup

Open **HouseMind** from the sidebar. The first time, an administrator of Home Assistant sees the guided setup: the
home and the contract, the sensors, the devices, the map of the rooms, the rules and a summary. Each step is
described in the [user guide](user-guide.md#the-setup).

Until the setup is saved HouseMind does not plan anything and sends nothing to the devices. Users of Home
Assistant who are not administrators only see the dashboard, once the setup is done.

## 4. Check that it works

After saving the setup:

- the dashboard shows the consumption of the last 24 hours and, within an hour, the first plan;
- in Home Assistant the sensors of HouseMind appear, all starting with `sensor.housemind_`: for example
  `sensor.housemind_status` and `sensor.housemind_saving_today`;
- the control page, under **Services**, shows the five services as `ok`.

If a service stays in `error` or `not answering`, the **Log** tab of the add-on usually says why: most of the time
a sensor was renamed or removed in Home Assistant after the setup.

## 5. Optional: a PC that trains the forecasts

The home server forecasts and plans every hour, but the full study of the models (cross-validation, tuning of
the parameters, calibration of the band) is heavy for a small machine. It runs on a PC of the home, paired once,
which only needs Docker.

1. Install Docker on the PC: **Docker Desktop** on Windows and macOS, Docker Engine on Linux.
2. In the add-on, **Configuration** tab: turn on `trainer`. In the **Network** section give port 8765 a number
   (8765 itself is fine), save and restart the add-on.
3. On the control page of HouseMind, section **Training on a PC of the home**, press **Pair a PC** and then
   download the file for the PC, `HouseMind-PC.zip`.
4. Unzip it on the PC and start the file for your system within 10 minutes (the pairing code is valid once and
   for 10 minutes):

   | System | Start | Stop |
   |---|---|---|
   | Windows | `Start HouseMind (Windows).bat` | `Stop HouseMind (Windows).bat` |
   | macOS | `Start HouseMind (Mac).command` | `Stop HouseMind (Mac).command` |
   | Linux | `start-housemind.sh` | `stop-housemind.sh` |

5. The page of the PC opens at <http://localhost:8770>. From there you choose how many cores the studies may use
   and can press **Study now** instead of waiting for the night.

The PC works at night (01:30 by default) at the lowest priority, and the studies resume the next night if it was
turned off. The data needed for a study are deleted from the PC as soon as the study is sent. More details,
including a PC outside the home through Tailscale and the history of the metrics in Prometheus and Grafana, are in
[the trainer guide](trainer.md).

If HouseMind is installed again from scratch, the PC must be paired again: take a new file from the control page.

## 6. Updates

New versions appear in **Settings → Add-ons** like any other update. The databases are upgraded at the first start
of the new version, and a copy of the previous ones is kept next to them. If the trainer is used, take a new file
for the PC after a major update, so the PC runs the same version.

## 7. Backups and removal

Everything HouseMind keeps (databases, models, the home file and its passwords) is in the add-on's own folder and is
included in the backups of Home Assistant. Restoring a backup restores HouseMind as it was.

Uninstalling the add-on deletes that folder. The sensors HouseMind wrote in Home Assistant disappear with it, and no
device is left in automatic mode: commands are sent only while the add-on runs. Before uninstalling, the control
page can export the data of the home as CSV (section **The data of the home**).

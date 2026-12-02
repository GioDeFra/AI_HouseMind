# HouseMind

HouseMind plans when the home uses energy: it forecasts consumption and solar production, plans the battery and
the devices for the next 24 hours, gives advice and, for the devices you allow, sends the commands itself.

After the first start open **HouseMind** in the sidebar and follow the setup. The full guides are in the
repository: [installation](https://github.com/GioDeFra/AI_HouseMind/blob/main/docs/install.md) and
[user guide](https://github.com/GioDeFra/AI_HouseMind/blob/main/docs/user-guide.md).

## Options

| Option | What it does |
|---|---|
| `log_level` | How much the add-on writes in its log |
| `notify_service` | The service that sends the notifications, e.g. `notify.mobile_app_<phone>` |
| `trainer` | Lets a PC of the home train the models: turn it on, give port 8765 a number under Network, restart, then "Pair a PC" on the control page; the same PC can also keep the history of the metrics in Prometheus and Grafana ([guide](https://github.com/GioDeFra/AI_HouseMind/blob/main/docs/trainer.md)) |
| `history_days` | Days of history read from Home Assistant at the first start |

Everything HouseMind keeps (databases, models, the home file, its passwords) is in the add-on's own folder and goes
into Home Assistant's backups.

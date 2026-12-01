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
| `trainer` | Opens port 8765 so a PC of the home can train the models (see the user guide) |
| `history_days` | Days of history read from Home Assistant at the first start |

Everything HouseMind keeps (databases, models, the home file, its passwords) is in the add-on's own folder and goes
into Home Assistant's backups.

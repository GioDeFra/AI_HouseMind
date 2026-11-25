"""Price of energy hour by hour, from the contract in the home configuration (D-32).

Time bands follow the Italian scheme: F1 Monday to Friday 8-19; F2 Monday to Friday 7-8 and 19-23, and
Saturday 7-23; F3 nights, Sundays and holidays. Holidays are not known yet, so they count as working days.
"""


def band(local):
    day, hour = local.weekday(), local.hour
    if day == 6 or hour < 7 or hour >= 23:
        return "F3"
    if day == 5:
        return "F2"
    return "F1" if 8 <= hour < 19 else "F2"


def buy_price(tariff, local):
    """Price of a kWh bought at local time ``local``."""
    if isinstance(tariff.buy_eur_kwh, int | float):
        return float(tariff.buy_eur_kwh)
    prices = tariff.buy_eur_kwh
    if tariff.type == "time_bands":
        name = band(local)
        if name in prices:
            return prices[name]
        if "F23" in prices and name in ("F2", "F3"):
            return prices["F23"]
    raise ValueError(f"no buying price for {local:%Y-%m-%d %H:00} in the tariff")

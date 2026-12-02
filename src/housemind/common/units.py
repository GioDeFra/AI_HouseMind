"""The currency and the unit system of the home (HOUSE-145), chosen in the setup and proposed from Home Assistant.

Inside HouseMind everything stays in kW, kWh and °C, and prices in the currency of the tariff; only what the
family reads (pages, advice, notifications, the sensors written in Home Assistant) and the setpoints sent to a
thermostat follow the home's choice.
"""

SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "JPY": "¥", "INR": "₹", "AUD": "A$", "CAD": "C$", "CHF": "CHF "}
CURRENCIES = ("EUR", "USD", "GBP", "CHF", "SEK", "NOK", "DKK", "PLN", "CZK", "AUD", "CAD", "JPY", "INR")


def money(amount, currency="EUR"):
    """An amount as the family reads it: €1.35, $1.35, 1.35 SEK."""
    symbol = SYMBOLS.get(currency)
    return f"{symbol}{amount:.2f}" if symbol else f"{amount:.2f} {currency}"


def to_fahrenheit(celsius):
    return celsius * 9 / 5 + 32


def to_celsius(fahrenheit):
    return (fahrenheit - 32) * 5 / 9


def temperature(celsius, units="metric", digits=1):
    """A temperature as the family reads it: 21.5 °C, or 70.7 °F in a home with the imperial system."""
    if units == "imperial":
        return f"{to_fahrenheit(celsius):.{digits}f} °F"
    return f"{celsius:.{digits}f} °C"


def degrees(delta_celsius, units="metric", digits=1):
    """A difference of temperature: 1.0 °C is 1.8 °F."""
    if units == "imperial":
        return f"{delta_celsius * 9 / 5:.{digits}f} °F"
    return f"{delta_celsius:.{digits}f} °C"

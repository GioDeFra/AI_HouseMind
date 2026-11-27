"""Public holidays of the home's country (``home.holidays`` in the home file), for the calendar of the forecasts.

Only national holidays, computed for any year: fixed dates, the days that move with Easter and the US federal
holidays. A country not listed here gives no holidays, and the forecasts then have no holiday input (D-55).
"""

from datetime import date, timedelta


def easter(year):
    """Easter Sunday of the Gregorian calendar (anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 19 * m) // 433
    month = (h + m - 7 * n + 90) // 25
    return date(year, month, (h + m - 7 * n + 33 * month + 19) % 32)


def nth_weekday(year, month, weekday, n):
    """The n-th given weekday (Monday = 0) of a month; n = -1 is the last one."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


# (month, day) of the fixed holidays, and the days after Easter Sunday of the moving ones
FIXED = {
    "IT": [(1, 1), (1, 6), (4, 25), (5, 1), (6, 2), (8, 15), (11, 1), (12, 8), (12, 25), (12, 26)],
    "DE": [(1, 1), (5, 1), (10, 3), (12, 25), (12, 26)],
    "AT": [(1, 1), (1, 6), (5, 1), (8, 15), (10, 26), (11, 1), (12, 8), (12, 25), (12, 26)],
    "FR": [(1, 1), (5, 1), (5, 8), (7, 14), (8, 15), (11, 1), (11, 11), (12, 25)],
    "ES": [(1, 1), (1, 6), (5, 1), (8, 15), (10, 12), (11, 1), (12, 6), (12, 8), (12, 25)],
    "NL": [(1, 1), (4, 27), (12, 25), (12, 26)],
    "BE": [(1, 1), (5, 1), (7, 21), (8, 15), (11, 1), (11, 11), (12, 25)],
    "GB": [(1, 1), (12, 25), (12, 26)],
    "US": [(1, 1), (6, 19), (7, 4), (11, 11), (12, 25)],
}
EASTER = {
    "IT": [1],
    "DE": [-2, 1, 39, 50],
    "AT": [1, 39, 50, 60],
    "FR": [1, 39, 50],
    "ES": [-2],
    "NL": [-2, 1, 39, 50],
    "BE": [1, 39, 50],
    "GB": [-2, 1],
    "US": [],
}


def us_moving(year):
    return [
        nth_weekday(year, 1, 0, 3),  # Martin Luther King Jr. Day
        nth_weekday(year, 2, 0, 3),  # Washington's Birthday
        nth_weekday(year, 5, 0, -1),  # Memorial Day
        nth_weekday(year, 9, 0, 1),  # Labor Day
        nth_weekday(year, 10, 0, 2),  # Columbus Day
        nth_weekday(year, 11, 3, 4),  # Thanksgiving
    ]


def known(country):
    return country is not None and country.upper() in FIXED


def holiday_dates(country, years):
    """Set of holiday dates of ``country`` in the given years; empty for a country not listed."""
    if not known(country):
        return set()
    country = country.upper()
    found = set()
    for year in years:
        found.update(date(year, m, d) for m, d in FIXED[country])
        found.update(easter(year) + timedelta(days=k) for k in EASTER[country])
        if country == "US":
            found.update(us_moving(year))
    return found

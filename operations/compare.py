"""The last full day, 7 and 30 days, each next to the same length of time before it (swccg-guild/work#1235).

Whole UTC days only, read from the aggregate store. A day without a value is left out and counted as missing, never
as zero. Nothing here knows a player, an address or a game.
"""
from __future__ import annotations

DAY = 86_400
PERIODS = (1, 7, 30)
NEEDED = 0.8  # share of the days that must be known before two periods are compared
# key, heading, unit, how a day's value is found, source, metric, dimension
#   after: the "yesterday" count of the day after (complete), else the day's own last "today" count
#   last:  the last value of the day
#   grown: how much a running total grew during the day
#   mean:  the mean of the day's 15-minute values (kept for 30 days, so there is no earlier 30-day period)
ROWS = (
    ("visitors_wiki", "Visitors a day: wiki", "count", "after", "audience", "browser_groups", "wiki"),
    ("visitors_site", "Visitors a day: main site", "count", "after", "audience", "browser_groups", "site"),
    ("visitors_play", "Visitors a day: Play", "count", "after", "audience", "browser_groups", "play"),
    ("visitors_forum", "Visitors a day: forum", "count", "after", "audience", "browser_groups", "forum"),
    ("accounts", "New accounts a day", "count", "after", "player", "accounts", "all"),
    ("games_started", "Games started a day", "count", "after", "player", "games_started", "all"),
    ("games_finished", "Games finished a day", "count", "after", "player", "games_finished", "all"),
    ("response_site", "Response time: main site", "milliseconds", "mean", "response", "time", "site"),
    ("response_wiki", "Response time: wiki", "milliseconds", "mean", "response", "time", "wiki"),
    ("response_play", "Response time: Play", "milliseconds", "mean", "response", "time", "play"),
    ("response_forum", "Response time: forum", "milliseconds", "mean", "response", "time", "forum"),
    ("archived", "Archive captures verified a day", "count", "grown", "archive", "verified", "all"),
    ("blocked", "Packets blocked by our own rules a day", "count", "last", "security", "daily_local_dropped_packets", "all"),
    ("memory", "Free memory at the end of the day", "bytes", "last", "host", "memory_available", "all"),
    ("disk_root", "Free main disk at the end of the day", "bytes", "last", "host", "disk_available", "root"),
    ("disk_data", "Free data disk at the end of the day", "bytes", "last", "host", "disk_available", "data"),
)


def _days(store, how, source, metric, dimension, today, count):
    """{start of day: value} for the last full days; a day without a value is absent."""
    first = today - count * DAY

    def daily(name, start, end):
        points = store.history(source, f"{source}.{name}", dimension, start, end, resolution="daily")["points"]
        return {p["start"]: p["value"] for p in points if p["value"] is not None}
    if how == "after":
        same, after = daily("today_" + metric, first, today), daily("yesterday_" + metric, first + DAY, today + DAY)
        return {**same, **{day - DAY: value for day, value in after.items()}}
    if how == "last":
        return daily(metric, first, today)
    if how == "grown":
        ends = daily(metric, first - DAY, today)
        return {day: ends[day] - ends[day - DAY] for day in ends if ends[day] >= ends.get(day - DAY, float("inf"))}
    kept = {}
    for point in store.history(source, f"{source}.{metric}", dimension, max(first, today - 29 * DAY), today)["points"]:
        if point["value"] is not None:
            kept.setdefault(point["start"] // DAY * DAY, []).append(point["value"])
    return {day: sum(values) / len(values) for day, values in kept.items()}


def _mean(days, today, newest, oldest):
    known = [days[day] for day in (today - back * DAY for back in range(newest, oldest + 1)) if day in days]
    return (sum(known) / len(known) if known else None), len(known)


def comparison(store, now):
    """[{"key", "periods": [{"days", "value", "known", "before", "change"}]}]; None means not known."""
    today = now // DAY * DAY
    result = []
    for key, _, _, how, source, metric, dimension in ROWS:
        days = _days(store, how, source, metric, dimension, today, 2 * PERIODS[-1])
        periods = []
        for length in PERIODS:
            value, known = _mean(days, today, 1, length)
            before, known_before = _mean(days, today, length + 1, 2 * length)
            if known_before < NEEDED * length:
                before = None
            change = (value - before) / before * 100 if before and known >= NEEDED * length else None
            periods.append(dict(days=length, value=value, known=known, before=before, change=change))
        result.append(dict(key=key, periods=periods))
    return result

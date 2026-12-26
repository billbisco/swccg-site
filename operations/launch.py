"""Launch numbers by day: visitors, sign-ups and games in one table (swccg-guild/work#108).

Whole-day counts only, read from the aggregate store. Nothing here knows a player, an address or a game.
"""
from __future__ import annotations

from .compare import comparison

DAY = 86_400
DAYS = 14
# key, heading, source, metric without its period, dimension, whether days may be added up
COLUMNS = (
    ("visitors_wiki", "Visitors: wiki", "audience", "browser_groups", "wiki", False),
    ("visitors_site", "Visitors: main site", "audience", "browser_groups", "site", False),
    ("visitors_play", "Visitors: Play", "audience", "browser_groups", "play", False),
    ("visitors_forum", "Visitors: forum", "audience", "browser_groups", "forum", False),
    ("accounts", "New accounts", "player", "accounts", "all", True),
    ("wiki_accounts", "First time on the wiki", "player", "wiki_accounts", "all", True),
    ("games_started", "Games started", "player", "games_started", "all", True),
    ("games_finished", "Games finished", "player", "games_finished", "all", True),
)


def launch_days(store, now, days=DAYS):
    """Newest first: [{"day": epoch, "complete": bool, "values": {key: count or None}}].

    A finished day is taken from the "yesterday" count of the day after, which is complete; if that is missing, from
    the last "today" count of the day itself. None means not counted, never zero.
    """
    today = now // DAY * DAY
    first = today - (days - 1) * DAY
    rows = [{"day": today - back * DAY, "complete": back > 0, "values": {}} for back in range(days)]
    for key, _, source, metric, dimension, _ in COLUMNS:
        def read(period, start, end):
            points = store.history(source, f"{source}.{period}_{metric}", dimension, start, end, resolution="daily")["points"]
            return {p["start"]: p["value"] for p in points}
        after, same = read("yesterday", first + DAY, today + DAY), read("today", first, today + DAY)
        for row in rows:
            value = after.get(row["day"] + DAY)
            row["values"][key] = value if value is not None else same.get(row["day"])
    return rows


def snapshot(store, now):
    """The dashboard's snapshot with the table of days and the comparison over time."""
    return dict(store.snapshot(now), launch=launch_days(store, now), comparison=comparison(store, now))

"""Did a release come out lately, by what is known before its date is settled (release_dates.py)?"""
from __future__ import annotations

from datetime import date

from .models import Item


def came_out_within(it: Item, days: int, today: date | None = None) -> bool:
    """Out in the last `days` by a stated release date or its arrival on the act's page; a sighting proves nothing."""
    when = it.new_since()
    return bool(days and when) and 0 <= ((today or date.today()) - when).days <= days

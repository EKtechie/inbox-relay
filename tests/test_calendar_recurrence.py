import unittest
from datetime import datetime, timezone

from inbox_agent.calendars.base import build_ics


class CalendarRecurrenceTests(unittest.TestCase):
    def test_ics_contains_an_optional_rrule(self):
        start = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
        content = build_ics("Standup", start, start.replace(hour=11), recurrence="FREQ=WEEKLY;COUNT=4")

        self.assertIn("RRULE:FREQ=WEEKLY;COUNT=4", content)

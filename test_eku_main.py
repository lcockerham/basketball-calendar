"""Re-run checks for eku_main.py against an in-memory calendar (no Google calls)."""
import copy
import unittest
from datetime import date, datetime, time, timedelta
from unittest import mock

import eku_main
from calendar_common import CALENDAR_TIMEZONE


def to_datetime(field):
    """Return an event's start or end field as a timezone-aware datetime."""
    if 'date' in field:
        return datetime.combine(date.fromisoformat(field['date']), time.min, tzinfo=CALENDAR_TIMEZONE)
    return datetime.fromisoformat(field['dateTime']).replace(tzinfo=CALENDAR_TIMEZONE)


def as_returned_by_google(event):
    """Copy an event with dateTime fields carrying a UTC offset, as Google returns them."""
    event = copy.deepcopy(event)
    for field in (event['start'], event['end']):
        if 'dateTime' in field:
            field['dateTime'] = to_datetime(field).isoformat()
    return event


class FakeCalendar:
    """Stands in for both the Calendar service and its events() resource."""

    def __init__(self):
        self.stored = {}
        self.inserts = []
        self.updates = []

    def events(self):
        """Return the events resource."""
        return self

    def list(self, **kwargs):
        """Return stored events overlapping [timeMin, timeMax) whose title contains q."""
        time_min = datetime.fromisoformat(kwargs['timeMin'])
        time_max = datetime.fromisoformat(kwargs['timeMax'])
        items = []
        for event in self.stored.values():
            overlaps = to_datetime(event['start']) < time_max and to_datetime(event['end']) > time_min
            if overlaps and kwargs['q'] in event['summary']:
                items.append(as_returned_by_google(event))
        return self._request({'items': items})

    def insert(self, **kwargs):
        """Store a new event."""
        event = {**copy.deepcopy(kwargs['body']), 'id': f"event{len(self.stored) + 1}"}
        self.stored[event['id']] = event
        self.inserts.append(kwargs)
        return self._request(event)

    def update(self, **kwargs):
        """Replace a stored event."""
        self.stored[kwargs['eventId']] = copy.deepcopy(kwargs['body'])
        self.updates.append(kwargs)
        return self._request(kwargs['body'])

    @staticmethod
    def _request(result):
        return mock.Mock(execute=lambda: result)


def make_game(hour=None, day=date(2026, 11, 10), location='Baptist Health Arena | Richmond, Ky.'):
    """Build a parsed home game; hour=None means the time is still TBA."""
    return {
        'date': day,
        'datetime': None if hour is None else datetime.combine(day, time(hour)),
        'opponent': 'Example State',
        'location': location,
    }


class CreateCalendarEventsTest(unittest.TestCase):
    """create_calendar_events() must be safe to re-run."""

    def setUp(self):
        self.calendar = FakeCalendar()
        config = {'attendees': ['fan@example.com']}
        for name, value in (('load_config', config), ('get_calendar_service', self.calendar)):
            patcher = mock.patch.object(eku_main, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def only_event(self):
        """Return the single stored event, failing if there isn't exactly one."""
        self.assertEqual(len(self.calendar.stored), 1)
        return next(iter(self.calendar.stored.values()))

    def test_new_game_is_inserted_once_with_invites(self):
        """A game not on the calendar is inserted once and invites are sent."""
        eku_main.create_calendar_events([make_game(hour=19)])

        self.assertEqual(len(self.calendar.inserts), 1)
        self.assertEqual(self.calendar.inserts[0]['sendUpdates'], 'all')
        self.assertEqual(self.calendar.updates, [])
        self.assertEqual(self.only_event()['start']['dateTime'], '2026-11-10T19:00:00')

    def sent_updates(self):
        """Return the sendUpdates value of each update call."""
        return [call['sendUpdates'] for call in self.calendar.updates]

    def test_unchanged_rerun_keeps_rsvps_and_emails_nobody(self):
        """A second run with a 7:00 PM Eastern game inserts nothing and emails nobody."""
        eku_main.create_calendar_events([make_game(hour=19)])
        rsvps = [{'email': 'fan@example.com', 'responseStatus': 'accepted'}]
        self.only_event()['attendees'] = copy.deepcopy(rsvps)

        eku_main.create_calendar_events([make_game(hour=19)])

        self.assertEqual(len(self.calendar.inserts), 1)
        self.assertEqual(self.sent_updates(), ['none'])
        self.assertEqual(self.only_event()['attendees'], rsvps)

    def test_unchanged_tba_rerun_emails_nobody(self):
        """A second run while the time is still TBA emails nobody."""
        eku_main.create_calendar_events([make_game()])
        eku_main.create_calendar_events([make_game()])

        self.assertEqual(len(self.calendar.inserts), 1)
        self.assertEqual(self.sent_updates(), ['none'])

    def test_time_change_notifies_attendees(self):
        """Moving a game to another time emails attendees once."""
        for hour in (19, 18, 18):
            eku_main.create_calendar_events([make_game(hour=hour)])

        self.assertEqual(len(self.calendar.inserts), 1)
        self.assertEqual(self.sent_updates(), ['all', 'none'])

    def test_location_change_notifies_attendees(self):
        """Moving a game to another venue emails attendees."""
        eku_main.create_calendar_events([make_game(hour=19)])
        eku_main.create_calendar_events([make_game(hour=19, location='New Arena')])

        self.assertEqual(self.sent_updates(), ['all'])
        self.assertEqual(self.only_event()['location'], 'New Arena')

    def test_tba_event_becomes_timed(self):
        """An all-day TBA event is updated, not duplicated, once the time is announced."""
        eku_main.create_calendar_events([make_game()])
        self.assertEqual(self.only_event()['start'], {'date': '2026-11-10'})

        eku_main.create_calendar_events([make_game(hour=19)])

        self.assertEqual(len(self.calendar.inserts), 1)
        self.assertEqual(self.sent_updates(), ['all'])
        event = self.only_event()
        self.assertEqual(event['start'], {'dateTime': '2026-11-10T19:00:00', 'timeZone': 'America/New_York'})
        self.assertEqual(event['end'], {'dateTime': '2026-11-10T21:00:00', 'timeZone': 'America/New_York'})
        self.assertNotIn('TBA', event['description'])

    def test_same_opponent_on_another_day_is_inserted(self):
        """A rematch the next day is a new game, not an update."""
        day = date(2026, 11, 10)
        eku_main.create_calendar_events([make_game(hour=19, day=day), make_game(day=day + timedelta(days=1))])

        self.assertEqual(len(self.calendar.inserts), 2)
        self.assertEqual(self.calendar.updates, [])


if __name__ == '__main__':
    unittest.main()

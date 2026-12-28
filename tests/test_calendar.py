"""Tester för kalenderdelen (CalDAV) med fejkad server.

Kör: python -m unittest discover -s tests -v
Inget nätverk och inga riktiga lösenord behövs.
"""

import json
import sys
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agentmejl
from agentmejl import Config

MULTISTATUS_PRINCIPAL = """<?xml version="1.0"?>
<D:multistatus xmlns:D="DAV:">
  <D:response><D:href>/.well-known/caldav</D:href>
    <D:propstat><D:prop>
      <D:current-user-principal><D:href>/principals/users/mikael%404days.ai/</D:href></D:current-user-principal>
    </D:prop></D:propstat>
  </D:response>
</D:multistatus>"""

MULTISTATUS_HOME = """<?xml version="1.0"?>
<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <D:response><D:href>/principals/users/mikael%404days.ai/</D:href>
    <D:propstat><D:prop>
      <C:calendar-home-set><D:href>/calendars/users/mikael%404days.ai/</D:href></C:calendar-home-set>
    </D:prop></D:propstat>
  </D:response>
</D:multistatus>"""

MULTISTATUS_CALENDARS = """<?xml version="1.0"?>
<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <D:response><D:href>/calendars/users/mikael%404days.ai/</D:href>
    <D:propstat><D:prop><D:displayname>Kalendrar</D:displayname>
      <D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat>
  </D:response>
  <D:response><D:href>/calendars/users/mikael%404days.ai/calendar/</D:href>
    <D:propstat><D:prop><D:displayname>Kalender</D:displayname>
      <D:resourcetype><D:collection/><C:calendar/></D:resourcetype>
    </D:prop></D:propstat>
  </D:response>
</D:multistatus>"""


def report_response(events):
    """events: lista av (href, ics)."""
    chunks = []
    for href, ics in events:
        escaped = (ics.replace("&", "&amp;").replace("<", "&lt;")
                   .replace(">", "&gt;"))
        chunks.append(
            f"<D:response><D:href>{href}</D:href><D:propstat><D:prop>"
            f'<D:getetag>"etag1"</D:getetag>'
            f"<C:calendar-data>{escaped}</C:calendar-data>"
            "</D:prop></D:propstat></D:response>")
    return ('<?xml version="1.0"?>'
            '<D:multistatus xmlns:D="DAV:" '
            'xmlns:C="urn:ietf:params:xml:ns:caldav">'
            + "".join(chunks) + "</D:multistatus>")


class FakeCalDAV:
    """Fejkad CalDAV-server: upptäckt, REPORT, PUT, GET, DELETE."""

    def __init__(self):
        self.events = {}  # href -> ics
        self.requests = []

    def transport(self, method, url, headers, body):
        self.requests.append((method, url, headers, body))
        path = url.split("caldav.one.com", 1)[-1]
        if method == "PROPFIND" and path.startswith("/.well-known"):
            return 207, {}, MULTISTATUS_PRINCIPAL.encode()
        if method == "PROPFIND" and path.startswith("/principals"):
            return 207, {}, MULTISTATUS_HOME.encode()
        if method == "PROPFIND" and path.startswith("/calendars"):
            return 207, {}, MULTISTATUS_CALENDARS.encode()
        if method == "REPORT":
            text = (body or b"").decode()
            if "text-match" in text:
                uid = text.split("<C:text-match>")[1].split("</C:text-match>")[0]
                hits = [(href, ics) for href, ics in self.events.items()
                        if f"UID:{uid}" in ics]
            else:
                hits = list(self.events.items())
            return 207, {}, report_response(hits).encode()
        if method == "PUT":
            self.events[path] = body.decode()
            return 201, {}, b""
        if method == "GET":
            if path in self.events:
                return 200, {"ETag": '"etag1"'}, self.events[path].encode()
            return 404, {}, b""
        if method == "DELETE":
            if path in self.events:
                del self.events[path]
                return 204, {}, b""
            return 404, {}, b""
        return 405, {}, b""


def make_app_config(calendar=True):
    boxes = [
        Config(name="4days", username="mikael@4days.ai", password="hemligt",
               calendar_enabled=calendar,
               mailbox_api_key="nyckel-4days"),
        Config(name="privat", username="privat@example.se",
               password="hemligt2", calendar_enabled=True,
               mailbox_api_key="nyckel-privat"),
    ]
    return Config(api_key="huvudnyckel", mailboxes=boxes, allow_send=False)


class TimezoneTests(unittest.TestCase):
    def test_naive_is_stockholm_winter_and_summer(self):
        winter = agentmejl.parse_datetime_input("2026-12-29T11:00:00")
        self.assertEqual(winter.hour, 10)  # CET = UTC+1
        summer = agentmejl.parse_datetime_input("2026-07-01T11:00:00")
        self.assertEqual(summer.hour, 9)  # CEST = UTC+2

    def test_explicit_offset_and_z(self):
        self.assertEqual(
            agentmejl.parse_datetime_input("2026-12-29T11:00:00+01:00"),
            agentmejl.parse_datetime_input("2026-12-29T10:00:00Z"))


class IcsTests(unittest.TestCase):
    def test_roundtrip_escaping_and_attendees(self):
        start = agentmejl.parse_datetime_input("2026-12-29T11:00:00")
        end = agentmejl.parse_datetime_input("2026-12-29T12:00:00")
        ics = agentmejl.build_event_ics(
            "u1@agentmejl", "Möte; med, komma\nny rad", start, end,
            description="Å ä ö " * 40, location="Arvika",
            attendees=[{"email": "anna@example.se", "name": "Anna"}],
            organizer_email="mikael@4days.ai")
        event = agentmejl.parse_ics_events(ics)[0]
        self.assertEqual(event["title"], "Möte; med, komma\nny rad")
        self.assertEqual(event["location"], "Arvika")
        self.assertEqual(event["attendees"][0]["email"], "anna@example.se")
        self.assertEqual(event["start"], start)
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)

    def test_parse_tzid_and_all_day(self):
        ics = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:u2\r\n"
            "DTSTART;TZID=Europe/Stockholm:20260701T110000\r\n"
            "DTEND;TZID=Europe/Stockholm:20260701T120000\r\n"
            "SUMMARY:Sommar\r\nEND:VEVENT\r\n"
            "BEGIN:VEVENT\r\nUID:u3\r\n"
            "DTSTART;VALUE=DATE:20261224\r\nSUMMARY:Julafton\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n")
        events = agentmejl.parse_ics_events(ics)
        self.assertEqual(events[0]["start"].hour, 9)  # 11 CEST = 09 UTC
        self.assertTrue(events[1]["all_day"])

    def test_weekly_recurrence_keeps_wall_clock_over_dst(self):
        start = agentmejl.parse_datetime_input("2026-03-23T10:00:00")
        end = agentmejl.parse_datetime_input("2026-03-23T11:00:00")
        ics = agentmejl.build_event_ics(
            "u4", "Veckomöte", start, end, rrule="FREQ=WEEKLY;COUNT=3")
        event = agentmejl.parse_ics_events(ics)[0]
        occ = agentmejl.expand_event_occurrences(
            event,
            agentmejl.parse_datetime_input("2026-03-01T00:00:00"),
            agentmejl.parse_datetime_input("2026-05-01T00:00:00"))
        self.assertEqual(
            [o["start"] for o in occ],
            ["2026-03-23T10:00:00+01:00",
             "2026-03-30T10:00:00+02:00",
             "2026-04-06T10:00:00+02:00"])


class CalDAVClientTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCalDAV()
        self.config = make_app_config()
        self.box = self.config.resolve_mailbox("4days")
        self.client = agentmejl.CalDAVClient(
            self.box, transport=self.fake.transport)

    def factory(self, name):
        box = self.config.resolve_mailbox(name)
        return agentmejl.CalDAVClient(box, transport=self.fake.transport)

    def test_discovery_and_check(self):
        result = self.client.check()
        self.assertTrue(result["ok"])
        self.assertEqual(result["calendar_name"], "Kalender")
        self.assertTrue(result["calendar_url"].endswith("/calendar"))
        # Lösenordet ska aldrig synas i resultatet.
        self.assertNotIn("hemligt", json.dumps(result))

    def test_create_list_update_delete(self):
        created = agentmejl.create_event(self.config, {
            "mailbox": "4days", "title": "Veterinär Neo",
            "start": "2026-12-29T11:00:00", "end": "2026-12-29T12:00:00",
            "location": "Arvika",
            "attendees": ["anna@example.se"],
        }, calendar_factory=self.factory)
        self.assertEqual(created["start"], "2026-12-29T11:00:00+01:00")
        self.assertIn("note", created)  # inbjudan skickas inte av agentmejl
        uid = created["uid"]

        listed = agentmejl.list_events(self.config, {
            "mailbox": "4days",
            "start": "2026-12-29T00:00:00", "end": "2026-12-30T00:00:00",
        }, calendar_factory=self.factory)
        self.assertEqual(len(listed["events"]), 1)
        self.assertEqual(listed["events"][0]["title"], "Veterinär Neo")

        updated = agentmejl.update_event(self.config, {
            "mailbox": "4days", "uid": uid,
            "start": "2026-12-29T13:00:00", "end": "2026-12-29T14:00:00",
        }, calendar_factory=self.factory)
        self.assertEqual(updated["title"], "Veterinär Neo")  # behålls
        self.assertEqual(updated["start"], "2026-12-29T13:00:00+01:00")

        deleted = agentmejl.delete_event(self.config, {
            "mailbox": "4days", "uid": uid,
        }, calendar_factory=self.factory)
        self.assertTrue(deleted["deleted"])
        self.assertEqual(self.fake.events, {})

    def test_free_slots(self):
        agentmejl.create_event(self.config, {
            "mailbox": "4days", "title": "Upptagen",
            "start": "2026-12-29T10:00:00", "end": "2026-12-29T11:00:00",
        }, calendar_factory=self.factory)
        result = agentmejl.free_slots(self.config, {
            "mailbox": "4days",
            "start": "2026-12-29T09:00:00", "end": "2026-12-29T12:00:00",
            "duration_minutes": 30,
        }, calendar_factory=self.factory)
        slots = [(s["start"], s["end"]) for s in result["free_slots"]]
        self.assertEqual(slots, [
            ("2026-12-29T09:00:00+01:00", "2026-12-29T10:00:00+01:00"),
            ("2026-12-29T11:00:00+01:00", "2026-12-29T12:00:00+01:00"),
        ])

    def test_calendar_not_enabled_is_clear_error(self):
        config = make_app_config(calendar=False)
        with self.assertRaises(agentmejl.CalendarNotEnabled):
            agentmejl.list_events(config, {"mailbox": "4days"},
                                  calendar_factory=self.factory)

    def test_401_error_has_no_password(self):
        def deny(method, url, headers, body):
            return 401, {}, b""
        client = agentmejl.CalDAVClient(self.box, transport=deny)
        with self.assertRaises(agentmejl.CalendarError) as ctx:
            client.check()
        self.assertNotIn("hemligt", str(ctx.exception))


class ConfigCalendarTests(unittest.TestCase):
    def test_env_parsing(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text(
                "MAILBOX_1_NAME=4days\n"
                "MAILBOX_1_USER=mikael@4days.ai\n"
                "MAILBOX_1_PASS=hemligt\n"
                "MAILBOX_1_CALENDAR=true\n"
                "AGENTMEJL_API_KEY=huvudnyckel\n", encoding="utf-8")
            old = dict(os.environ)
            for key in list(os.environ):
                if key.startswith(("MAILBOX_", "AGENTMEJL_", "CALENDAR",
                                   "CALDAV", "IMAP_", "SMTP_")):
                    del os.environ[key]
            try:
                config = agentmejl.load_config(str(env))
            finally:
                os.environ.clear()
                os.environ.update(old)
        box = config.resolve_mailbox("4days")
        self.assertTrue(box.calendar_enabled)
        self.assertEqual(box.caldav_url, "")  # standard caldav.one.com


class ScopedKeyCalendarHttpTests(unittest.TestCase):
    """En brevlådenyckel når bara sin egen brevlådas kalender."""

    def setUp(self):
        self.fake = FakeCalDAV()
        self.config = make_app_config()

        def calendar_factory(name):
            box = self.config.resolve_mailbox(name)
            return agentmejl.CalDAVClient(box, transport=self.fake.transport)

        def mailbox_factory(name=None):
            raise AssertionError("mejl ska inte öppnas i kalendertestet")

        self.server = agentmejl.make_http_server(
            self.config, mailbox_factory=mailbox_factory, port=0,
            calendar_factory=calendar_factory)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, key, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            method=method,
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_own_calendar_ok_other_forbidden(self):
        status, body = self.call(
            "GET", "/calendar/check?mailbox=4days", "nyckel-4days")
        self.assertEqual(status, 200)
        self.assertEqual(body["mailbox"], "4days")

        status, _ = self.call(
            "GET", "/calendar/check?mailbox=privat", "nyckel-4days")
        self.assertEqual(status, 403)

        status, _ = self.call("POST", "/calendar/events", "nyckel-4days", {
            "mailbox": "privat", "title": "Fel kalender",
            "start": "2026-12-29T11:00:00", "end": "2026-12-29T12:00:00"})
        self.assertEqual(status, 403)
        self.assertEqual(self.fake.events, {})

    def test_mcp_calendar_tools_listed_and_scoped(self):
        names = {tool["name"] for tool in agentmejl.MCP_TOOLS}
        self.assertTrue(agentmejl.CALENDAR_TOOL_NAMES <= names)
        scope = agentmejl.KeyScope(
            mailboxes=frozenset({"4days"}), default="4days")

        def calendar_factory(name):
            box = self.config.resolve_mailbox(name)
            return agentmejl.CalDAVClient(box, transport=self.fake.transport)

        with self.assertRaises(agentmejl.ForbiddenMailbox):
            agentmejl.mcp_call_tool(
                lambda name=None: None, "list_events",
                {"mailbox": "privat"}, app_config=self.config,
                scope=scope, calendar_factory=calendar_factory)
        result = agentmejl.mcp_call_tool(
            lambda name=None: None, "check_calendar", {},
            app_config=self.config, scope=scope,
            calendar_factory=calendar_factory)
        self.assertEqual(result["mailbox"], "4days")


if __name__ == "__main__":
    unittest.main()

"""Tester för kalenderinbjudningar via mejl (iTIP REQUEST/CANCEL).

Kör: python -m unittest discover -s tests -v
Fejkad CalDAV-server och fejkad SMTP. Inget nätverk, inga riktiga
lösenord. Inbjudan ska bära samma UID som CalDAV-händelsen, gå
genom samma sändspärr som vanlig mejl och aldrig läcka lösenordet.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agentmejl
from agentmejl import Config

# --- Fejkad CalDAV (samma upplägg som test_calendar.py) ---------------------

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
  <D:response><D:href>/calendars/users/mikael%404days.ai/calendar/</D:href>
    <D:propstat><D:prop><D:displayname>Kalender</D:displayname>
      <D:resourcetype><D:collection/><C:calendar/></D:resourcetype>
    </D:prop></D:propstat>
  </D:response>
</D:multistatus>"""


def report_response(events):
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
    def __init__(self):
        self.events = {}

    def transport(self, method, url, headers, body):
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
                uid = text.split("<C:text-match>")[1].split(
                    "</C:text-match>")[0]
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


class FakeSMTP:
    def __init__(self):
        self.sent = []
        self.logged_in_as = None

    def login(self, user, password):
        self.logged_in_as = user

    def send_message(self, message, from_addr=None, to_addrs=None):
        self.sent.append(message)

    def quit(self):
        return None


class StubBox:
    """Minimal brevlåda för kopian i Skickat."""

    def __init__(self):
        self.appended = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def find_folder(self, names):
        return "INBOX.Sent"

    def append_message(self, folder, raw, flags=""):
        self.appended.append((folder, raw, flags))


def make_config(allow_send=False, box_allow_send=None):
    box = Config(name="4days", username="mikael@4days.ai",
                 password="hemligt", calendar_enabled=True,
                 mailbox_api_key="nyckel-4days",
                 allow_send_override=box_allow_send)
    return Config(api_key="huvudnyckel", mailboxes=[box],
                  allow_send=allow_send)


def calendar_part(message):
    for part in message.walk():
        if part.get_content_type() == "text/calendar":
            return part
    return None


class IcsMethodTests(unittest.TestCase):
    def setUp(self):
        self.start = agentmejl.parse_datetime_input("2026-12-29T11:00:00")
        self.end = agentmejl.parse_datetime_input("2026-12-29T12:00:00")

    def test_caldav_ics_has_no_method(self):
        # RFC 4791: det som PUT:as till CalDAV-servern ska inte ha
        # någon METHOD-rad (fixen som tidigare bara fanns lokalt).
        ics = agentmejl.build_event_ics(
            "u1@agentmejl", "Möte", self.start, self.end)
        self.assertNotIn("METHOD:", ics)

    def test_request_and_cancel(self):
        request = agentmejl.build_event_ics(
            "u1@agentmejl", "Möte", self.start, self.end,
            method="REQUEST")
        self.assertIn("METHOD:REQUEST", request)
        self.assertIn("UID:u1@agentmejl", request)
        cancel = agentmejl.build_event_ics(
            "u1@agentmejl", "Möte", self.start, self.end,
            method="CANCEL", sequence=3)
        self.assertIn("METHOD:CANCEL", cancel)
        self.assertIn("STATUS:CANCELLED", cancel)
        self.assertIn("SEQUENCE:3", cancel)
        self.assertIn("UID:u1@agentmejl", cancel)


class RecipientTests(unittest.TestCase):
    def setUp(self):
        self.box = make_config().resolve_mailbox("4days")

    def test_attendee_without_email_is_skipped(self):
        recipients, skipped = agentmejl._invitation_recipients(
            self.box, [{"name": "Namnlös Person"},
                       {"email": "anna@example.se", "name": "Anna"}])
        self.assertEqual([r["email"] for r in recipients],
                         ["anna@example.se"])
        self.assertEqual(skipped, ["Namnlös Person"])

    def test_organizer_and_duplicates_excluded(self):
        recipients, skipped = agentmejl._invitation_recipients(
            self.box, ["mikael@4days.ai", "anna@example.se",
                       "ANNA@example.se"])
        self.assertEqual([r["email"] for r in recipients],
                         ["anna@example.se"])
        self.assertEqual(skipped, [])


class InvitationMessageTests(unittest.TestCase):
    def setUp(self):
        self.box = make_config(allow_send=True).resolve_mailbox("4days")
        self.fields = {
            "uid": "evt-123@agentmejl", "title": "Planeringsmöte",
            "start": agentmejl.parse_datetime_input(
                "2026-12-29T11:00:00"),
            "end": agentmejl.parse_datetime_input(
                "2026-12-29T12:00:00"),
            "description": "Ta med underlag.", "location": "Arvika",
            "attendees": [{"email": "anna@example.se", "name": "Anna"}],
        }

    def test_request_message_shape(self):
        recipients, _ = agentmejl._invitation_recipients(
            self.box, self.fields["attendees"])
        msg = agentmejl.build_invitation_message(
            self.box, self.fields, "REQUEST", 0, recipients)
        self.assertEqual(msg["From"], "mikael@4days.ai")
        self.assertEqual(msg["To"], "anna@example.se")
        self.assertEqual(msg["Subject"], "Inbjudan: Planeringsmöte")
        part = calendar_part(msg)
        self.assertIsNotNone(part)
        self.assertEqual(part.get_param("method"), "REQUEST")
        ics = part.get_content()
        self.assertIn("METHOD:REQUEST", ics)
        self.assertIn("UID:evt-123@agentmejl", ics)
        self.assertNotIn("hemligt", msg.as_string())

    def test_cancel_message_shape(self):
        recipients, _ = agentmejl._invitation_recipients(
            self.box, self.fields["attendees"])
        msg = agentmejl.build_invitation_message(
            self.box, self.fields, "CANCEL", 2, recipients)
        self.assertEqual(msg["Subject"], "Avbokat: Planeringsmöte")
        part = calendar_part(msg)
        self.assertEqual(part.get_param("method"), "CANCEL")
        ics = part.get_content()
        self.assertIn("METHOD:CANCEL", ics)
        self.assertIn("STATUS:CANCELLED", ics)
        self.assertIn("UID:evt-123@agentmejl", ics)


class InvitationFlowTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCalDAV()
        self.smtp = FakeSMTP()
        self.stub_box = StubBox()

    def factory(self, config):
        def make(name):
            box = config.resolve_mailbox(name)
            return agentmejl.CalDAVClient(box, transport=self.fake.transport)
        return make

    def call(self, config, func, payload):
        return func(config, payload,
                    calendar_factory=self.factory(config),
                    mailbox_factory=lambda name=None: self.stub_box,
                    smtp_factory=lambda cfg: self.smtp)

    def create(self, config, attendees=None):
        return self.call(config, agentmejl.create_event, {
            "mailbox": "4days", "title": "Veterinär Neo",
            "start": "2026-12-29T11:00:00", "end": "2026-12-29T12:00:00",
            "attendees": attendees if attendees is not None
            else ["anna@example.se"],
        })

    def test_create_sends_request_with_same_uid(self):
        config = make_config(allow_send=True)
        created = self.create(config)
        invitation = created["invitation"]
        self.assertTrue(invitation["sent"])
        self.assertEqual(invitation["method"], "REQUEST")
        self.assertEqual(invitation["to"], ["anna@example.se"])
        self.assertNotIn("note", created)
        self.assertEqual(len(self.smtp.sent), 1)
        self.assertEqual(self.smtp.logged_in_as, "mikael@4days.ai")
        ics = calendar_part(self.smtp.sent[0]).get_content()
        self.assertIn(f"UID:{created['uid']}", ics)
        self.assertIn("METHOD:REQUEST", ics)
        # CalDAV-lagringen ska däremot sakna METHOD (RFC 4791).
        stored = next(iter(self.fake.events.values()))
        self.assertNotIn("METHOD:", stored)
        self.assertIn(f"UID:{created['uid']}", stored)
        # Kopia i Skickat, och inget lösenord i svaret.
        self.assertEqual(len(self.stub_box.appended), 1)
        self.assertNotIn("hemligt", json.dumps(created))

    def test_gate_closed_creates_event_without_invitation(self):
        config = make_config(allow_send=False)
        created = self.create(config)
        invitation = created["invitation"]
        self.assertFalse(invitation["sent"])
        self.assertIn("avstängt", invitation["reason"])
        self.assertEqual(created["note"], invitation["reason"])
        self.assertEqual(self.smtp.sent, [])
        self.assertEqual(len(self.fake.events), 1)  # händelsen finns

    def test_mailbox_send_override_opens_gate(self):
        config = make_config(allow_send=False, box_allow_send=True)
        created = self.create(config)
        self.assertTrue(created["invitation"]["sent"])

    def test_update_without_attendee_change_sends_nothing(self):
        config = make_config(allow_send=True)
        created = self.create(config)
        self.assertEqual(len(self.smtp.sent), 1)
        updated = self.call(config, agentmejl.update_event, {
            "mailbox": "4days", "uid": created["uid"],
            "start": "2026-12-29T13:00:00", "end": "2026-12-29T14:00:00",
        })
        self.assertFalse(updated["invitation"]["sent"])
        self.assertIn("deltagarna ändrades inte",
                      updated["invitation"]["reason"])
        self.assertEqual(len(self.smtp.sent), 1)

    def test_update_with_new_attendee_sends_new_request(self):
        config = make_config(allow_send=True)
        created = self.create(config)
        updated = self.call(config, agentmejl.update_event, {
            "mailbox": "4days", "uid": created["uid"],
            "attendees": ["anna@example.se", "bo@example.se"],
        })
        invitation = updated["invitation"]
        self.assertTrue(invitation["sent"])
        self.assertEqual(invitation["to"],
                         ["anna@example.se", "bo@example.se"])
        self.assertEqual(len(self.smtp.sent), 2)
        ics = calendar_part(self.smtp.sent[1]).get_content()
        self.assertIn(f"UID:{created['uid']}", ics)
        self.assertIn("METHOD:REQUEST", ics)
        self.assertIn("SEQUENCE:1", ics)

    def test_delete_sends_cancel_with_same_uid(self):
        config = make_config(allow_send=True)
        created = self.create(config)
        deleted = self.call(config, agentmejl.delete_event, {
            "mailbox": "4days", "uid": created["uid"],
        })
        self.assertTrue(deleted["deleted"])
        invitation = deleted["invitation"]
        self.assertTrue(invitation["sent"])
        self.assertEqual(invitation["method"], "CANCEL")
        self.assertEqual(invitation["to"], ["anna@example.se"])
        ics = calendar_part(self.smtp.sent[-1]).get_content()
        self.assertIn("METHOD:CANCEL", ics)
        self.assertIn("STATUS:CANCELLED", ics)
        self.assertIn(f"UID:{created['uid']}", ics)
        self.assertEqual(self.fake.events, {})
        self.assertNotIn("hemligt", json.dumps(deleted))

    def test_delete_gate_closed_reports_honestly(self):
        config = make_config(allow_send=True)
        created = self.create(config)
        config_closed = make_config(allow_send=False)
        deleted = self.call(config_closed, agentmejl.delete_event, {
            "mailbox": "4days", "uid": created["uid"],
        })
        self.assertTrue(deleted["deleted"])
        self.assertFalse(deleted["invitation"]["sent"])
        self.assertIn("avstängt", deleted["invitation"]["reason"])
        self.assertEqual(len(self.smtp.sent), 1)  # bara inbjudan


if __name__ == "__main__":
    unittest.main()

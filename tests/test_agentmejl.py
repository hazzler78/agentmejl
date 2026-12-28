"""Tester för agentmejl med fejkad IMAP-anslutning. Kör: python -m unittest discover -s tests -v"""

import base64
import json
import sys
import tempfile
import threading
import unittest
from email.message import EmailMessage
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agentmejl
from agentmejl import Config, Mailbox


def make_message(subject="Hej Björn, ägget är klart", body="Återkommer i morgon. Å ä ö!",
                 attachment=None, inline_image=False, message_id=None):
    msg = EmailMessage()
    msg["From"] = "Björn Berglund <bjorn@example.se>"
    msg["To"] = "agent@example.com"
    msg["Subject"] = subject
    msg["Date"] = "Sat, 19 Dec 2026 08:36:00 +0100"
    if message_id:
        msg["Message-ID"] = message_id
    msg.set_content(body)
    if attachment:
        name, data = attachment
        msg.add_attachment(data, maintype="application", subtype="octet-stream",
                           filename=name)
    if inline_image:
        # Inbäddad bild, som Björns slutbild i webmailen.
        msg.add_related(b"\xff\xd8\xff\xe0fake-jpeg", maintype="image",
                        subtype="jpeg", cid="<bild1>", filename="slutbild.jpg")
    return msg.as_bytes()


class FakeIMAP:
    """Minimal IMAP-fe­jk som svarar som imaplib förvänder sig."""

    def __init__(self, messages, folders=None, folder_messages=None, flags=None):
        self.messages = messages  # uid (str) -> raw bytes
        self.selected_readonly = None
        self.selected = False
        self.fetch_queries = []
        self.literal = None
        self.folders = folders or ["INBOX", "Drafts", "Sent"]
        self.appended = []
        self.current_folder = "INBOX"
        self.folder_messages = folder_messages or {"INBOX": messages}
        self.flags = flags or {uid: set() for uid in messages}
        self.created = []
        self.moved = []
        self.next_uid = max([int(uid) for uid in messages] or [0]) + 1
        self.utf8_enabled = False

    def select(self, folder, readonly=False):
        name = folder.strip('"')
        self.selected = True
        self.selected_readonly = readonly
        self.current_folder = name
        if name in self.folder_messages:
            self.messages = self.folder_messages[name]
        elif name != "INBOX":
            self.messages = self.folder_messages.setdefault(name, {})
        return "OK", [str(len(self.messages)).encode()]

    def _require_selected(self, command):
        if not self.selected:
            raise AssertionError(f"{command} kräver SELECTED, inte AUTH")

    def uid(self, command, *args):
        self._require_selected(command)
        if command == "search":
            if self.literal is not None:
                needle = self.literal.decode("utf-8", errors="ignore").lower()
                self.literal = None
            else:
                criteria = args[-1] if args else "ALL"
                if criteria == "ALL":
                    uids = sorted(self.messages, key=int)
                    return "OK", [" ".join(uids).encode()]
                needle = str(criteria).strip('"').lower()
            uids = [uid for uid, raw in self.messages.items()
                    if needle in raw.decode("utf-8", errors="ignore").lower()]
            return "OK", [" ".join(uids).encode()]
        if command == "fetch":
            uid, query = args
            self.fetch_queries.append(query)
            raw = self.messages.get(uid)
            if raw is None:
                return "NO", [None]
            if "HEADER.FIELDS" in query:
                raw = raw.split(b"\n\n", 1)[0] + b"\n\n"
            flag_text = " ".join(sorted(self.flags.get(uid, set())))
            meta = f"{uid} (FLAGS ({flag_text}) BODY[] {{{len(raw)}}})".encode()
            return "OK", [(meta, raw), b")"]
        if command == "store":
            uid, operation, flag_text = args
            flags = self.flags.setdefault(uid, set())
            if "Seen" in str(flag_text):
                if str(operation).startswith("+"):
                    flags.add("\\Seen")
                else:
                    flags.discard("\\Seen")
            if "Deleted" in str(flag_text) and str(operation).startswith("+"):
                flags.add("\\Deleted")
            return "OK", [b"STORE completed"]
        if command == "copy":
            uid, dest = args
            dest = str(dest).strip('"')
            raw = self.messages.get(uid)
            if raw is None:
                return "NO", [None]
            new_uid = str(self.next_uid)
            self.next_uid += 1
            self.folder_messages.setdefault(dest, {})[new_uid] = raw
            if dest not in self.folders:
                self.folders.append(dest)
            self.moved.append({"uid": uid, "dest": dest, "new_uid": new_uid, "op": "copy"})
            return "OK", [f"[COPYUID 1 {uid} {new_uid}]".encode()]
        if command == "move":
            uid, dest = args
            dest = str(dest).strip('"')
            raw = self.messages.get(uid)
            if raw is None:
                return "NO", [None]
            new_uid = str(self.next_uid)
            self.next_uid += 1
            self.folder_messages.setdefault(dest, {})[new_uid] = raw
            self.messages.pop(uid, None)
            self.folder_messages[self.current_folder] = self.messages
            if dest not in self.folders:
                self.folders.append(dest)
            self.moved.append({"uid": uid, "dest": dest, "new_uid": new_uid, "op": "move"})
            return "OK", [f"[COPYUID 1 {uid} {new_uid}]".encode()]
        raise AssertionError(f"oväntat kommando {command}")

    def list(self, *args):
        data = [f'(\\HasNoChildren) "/" "{name}"'.encode() for name in self.folders]
        return "OK", data

    def create(self, folder):
        name = folder.strip('"')
        if getattr(self, "require_inbox_prefix", False) and not name.upper().startswith("INBOX"):
            return "NO", [b"Mailbox name should probably be prefixed with: INBOX."]
        if name not in self.folders:
            self.folders.append(name)
        self.folder_messages.setdefault(name, {})
        self.created.append(name)
        return "OK", [b"CREATE completed"]

    def expunge(self):
        deleted = [uid for uid, flags in self.flags.items() if "\\Deleted" in flags]
        for uid in deleted:
            self.messages.pop(uid, None)
        return "OK", [b"EXPUNGE completed"]

    def append(self, folder, flags, date_time, raw):
        name = folder.strip('"')
        stored = raw
        if self.utf8_enabled:
            stored = b"UTF8 (" + raw + b")"
        self.appended.append({"folder": name, "flags": flags, "raw": stored})
        new_uid = str(self.next_uid)
        self.next_uid += 1
        self.folder_messages.setdefault(name, {})[new_uid] = stored
        if name not in self.folders:
            self.folders.append(name)
        return "OK", [b"APPEND completed"]

    def logout(self):
        return "BYE", [b"bye"]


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


def make_box(messages):
    fake = FakeIMAP(messages)
    config = Config(username="agent@example.com", password="hemligt")
    return Mailbox(config, connection=fake), fake


class ParsingTests(unittest.TestCase):
    def test_swedish_headers_and_body(self):
        box, _ = make_box({"7": make_message()})
        mail = box.read_mail("7")
        self.assertEqual(mail["subject"], "Hej Björn, ägget är klart")
        self.assertIn("Björn Berglund", mail["from"])
        self.assertIn("Å ä ö!", mail["body"])

    def test_list_newest_first(self):
        box, fake = make_box({
            "1": make_message(subject="Första"),
            "2": make_message(subject="Andra"),
            "3": make_message(subject="Tredje"),
        })
        result = box.list_new(limit=2)
        self.assertEqual([m["subject"] for m in result], ["Tredje", "Andra"])
        self.assertTrue(fake.selected_readonly)
        self.assertTrue(all("BODY.PEEK" in q for q in fake.fetch_queries))

    def test_search(self):
        box, _ = make_box({
            "1": make_message(subject="Om ägget", body="Ägget ligger i sjön."),
            "2": make_message(subject="Om något annat", body="Inget här."),
        })
        result = box.search_mail("ligger")
        self.assertEqual([m["uid"] for m in result], ["1"])

    def test_attachment_download(self):
        data = b"innehall-med-aao"
        box, _ = make_box({"5": make_message(attachment=("rapport-åäö.txt", data))})
        with tempfile.TemporaryDirectory() as tmp:
            result = box.get_attachments("5", out_dir=tmp)
            self.assertEqual(len(result), 1)
            self.assertEqual(Path(result[0]["saved_to"]).read_bytes(), data)
            self.assertNotIn("base64", result[0])

    def test_inline_image_counts_as_attachment(self):
        box, _ = make_box({"9": make_message(inline_image=True)})
        mail = box.read_mail("9")
        names = [a["filename"] for a in mail["attachments"]]
        self.assertIn("slutbild.jpg", names)

    def test_safe_filename(self):
        self.assertEqual(agentmejl.safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(agentmejl.safe_filename("a/b\\c:d.jpg"), "c_d.jpg")
        self.assertEqual(agentmejl.safe_filename("..."), "bilaga")

    def test_html_fallback(self):
        msg = EmailMessage()
        msg["From"] = "a@b.se"
        msg["Subject"] = "HTML"
        msg.set_content("<p>Hej <b>världen</b></p><p>Andra stycket &aring;.</p>",
                        subtype="html")
        box, _ = make_box({"3": msg.as_bytes()})
        body = box.read_mail("3")["body"]
        self.assertIn("Hej världen", body)
        self.assertIn("å", body)


class ConfigTests(unittest.TestCase):
    def test_parse_env(self):
        values = agentmejl.parse_env_text(
            "# kommentar\nIMAP_HOST=imap.one.com\n"
            'IMAP_USERNAME="agent@example.com"\nIMAP_PASSWORD=abc=def\n\n')
        self.assertEqual(values["IMAP_HOST"], "imap.one.com")
        self.assertEqual(values["IMAP_USERNAME"], "agent@example.com")
        self.assertEqual(values["IMAP_PASSWORD"], "abc=def")

    def test_password_not_in_repr(self):
        config = Config(username="x@y.se", password="supersecret")
        self.assertNotIn("supersecret", repr(config))

    def test_legacy_env_is_default_mailbox(self):
        boxes = agentmejl._load_mailboxes(lambda key, default="": {
            "IMAP_HOST": "imap.one.com",
            "IMAP_USERNAME": "agent@example.com",
            "IMAP_PASSWORD": "hemligt",
        }.get(key, default))
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0].name, "default")
        self.assertEqual(boxes[0].username, "agent@example.com")
        self.assertEqual(boxes[0].smtp_host, "send.one.com")

    def test_numbered_mailboxes(self):
        values = {
            "MAILBOX_1_NAME": "zoloread",
            "MAILBOX_1_HOST": "imap.one.com",
            "MAILBOX_1_USER": "agent@example.com",
            "MAILBOX_1_PASS": "hemligt1",
            "MAILBOX_2_NAME": "4days",
            "MAILBOX_2_HOST": "imap.one.com",
            "MAILBOX_2_USER": "annan@example.com",
            "MAILBOX_2_PASS": "hemligt2",
        }
        boxes = agentmejl._load_mailboxes(lambda key, default="": values.get(key, default))
        self.assertEqual([b.name for b in boxes], ["zoloread", "4days"])
        self.assertEqual(boxes[1].username, "annan@example.com")
        public = Config(mailboxes=boxes).public_mailboxes()
        dumped = json.dumps(public)
        self.assertNotIn("hemligt1", dumped)
        self.assertNotIn("hemligt2", dumped)
        self.assertEqual(public[0]["address"], "agent@example.com")


class McpTests(unittest.TestCase):
    def setUp(self):
        self.box, self.fake = make_box({"4": make_message(subject="MCP-test åäö")})
        config = Config(username="agent@example.com", password="hemligt")
        self.factory = lambda: Mailbox(config, connection=self.fake)  # noqa: E731

    def test_initialize_and_tools_list(self):
        resp = agentmejl.handle_mcp_message(self.factory, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"}})
        self.assertEqual(resp["result"]["serverInfo"]["name"], "agentmejl")

        resp = agentmejl.handle_mcp_message(self.factory, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in resp["result"]["tools"]]
        self.assertEqual(names, [
            "check_mailbox", "list_mail", "read_mail", "search_mail",
            "list_folders", "list_attachments", "save_draft", "send_mail",
            "mark_mail", "move_mail",
            "check_calendar", "list_events", "create_event",
            "update_event", "delete_event", "free_slots",
        ])

    def test_tools_call_list_mail_and_legacy_alias(self):
        for tool in ("list_mail", "list_new"):
            resp = agentmejl.handle_mcp_message(self.factory, {
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": tool, "arguments": {"limit": 5}}})
            value = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(value[0]["subject"], "MCP-test åäö")
            self.assertFalse(resp["result"]["isError"])

    def test_notification_gets_no_reply(self):
        resp = agentmejl.handle_mcp_message(self.factory, {
            "jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(resp)


class HttpTests(unittest.TestCase):
    API_KEY = "test-nyckel-åäö-123"

    def setUp(self):
        self.box, self.fake = make_box({
            "1": make_message(subject="Första", body="Här ligger Ägget i sjön."),
            "2": make_message(subject="Andra", attachment=("rapport.txt", b"abc")),
            "3": make_message(subject="Tredje åäö", inline_image=True),
        })
        self.config = Config(
            username="agent@example.com",
            password="hemligt",
            api_key=self.API_KEY,
            http_port=0,
        )
        factory = lambda: Mailbox(self.config, connection=self.fake)  # noqa: E731
        self.server = agentmejl.make_http_server(
            self.config, mailbox_factory=factory, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _request(self, path, key=None, method="GET", payload=None):
        headers = {}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(self._url(path), data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw": body}
            return exc.code, parsed

    def test_server_refuses_to_start_without_key(self):
        config = Config(username="x@y.se", password="hemligt", api_key="")
        with self.assertRaises(agentmejl.AgentmejlError) as ctx:
            agentmejl.make_http_server(config, port=0)
        self.assertIn("AGENTMEJL_API_KEY", str(ctx.exception))
        self.assertNotIn("hemligt", str(ctx.exception))

    def test_401_without_key(self):
        status, payload = self._request("/list")
        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "unauthorized"})
        self.assertNotIn("Första", json.dumps(payload, ensure_ascii=False))

    def test_401_with_wrong_key(self):
        status, payload = self._request("/list", key="fel-nyckel")
        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "unauthorized"})
        self.assertNotIn(self.API_KEY, json.dumps(payload))

    def test_200_with_right_key(self):
        status, payload = self._request("/check", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["messages"], 3)
        self.assertNotIn("hemligt", json.dumps(payload))
        self.assertNotIn(self.API_KEY, json.dumps(payload))

    def test_list_returns_json(self):
        status, payload = self._request("/list?limit=2", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual([m["subject"] for m in payload], ["Tredje åäö", "Andra"])
        self.assertEqual([m["uid"] for m in payload], ["3", "2"])
        self.assertTrue(self.fake.selected_readonly)
        self.assertTrue(all("BODY.PEEK" in q for q in self.fake.fetch_queries))

    def test_read_returns_json(self):
        status, payload = self._request("/read/3", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload["uid"], "3")
        self.assertEqual(payload["subject"], "Tredje åäö")
        self.assertIn("Å ä ö!", payload["body"])
        self.assertTrue(self.fake.selected_readonly)
        self.assertTrue(all("BODY.PEEK" in q for q in self.fake.fetch_queries))

    def test_search_returns_json(self):
        status, payload = self._request("/search?q=%C3%84gget", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual([m["uid"] for m in payload], ["1"])
        self.assertEqual(payload[0]["subject"], "Första")
        self.assertTrue(self.fake.selected_readonly)

    def test_attachments_returns_json(self):
        status, payload = self._request("/attachments/2", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["filename"], "rapport.txt")
        self.assertEqual(payload[0]["size_bytes"], 3)
        self.assertTrue(self.fake.selected_readonly)

    def test_attachments_list_does_not_write_disk(self):
        status, payload = self._request("/attachments/2", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["filename"], "rapport.txt")
        self.assertEqual(payload[0]["size_bytes"], 3)
        self.assertNotIn("base64", payload[0])
        self.assertFalse(Path("bilagor").exists())

    def test_attachment_download_includes_inline_image(self):
        status, listed = self._request("/attachments/3", key=self.API_KEY)
        self.assertEqual(status, 200)
        names = [a["filename"] for a in listed]
        self.assertIn("slutbild.jpg", names)
        index = names.index("slutbild.jpg")
        status, payload = self._request(f"/attachment/3/{index}", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload["filename"], "slutbild.jpg")
        self.assertEqual(base64.b64decode(payload["base64"]),
                         b"\xff\xd8\xff\xe0fake-jpeg")

    def test_api_key_not_in_repr(self):
        self.assertNotIn(self.API_KEY, repr(self.config))
        self.assertNotIn("hemligt", repr(self.config))

    def test_mailboxes_lists_name_and_address(self):
        status, payload = self._request("/mailboxes", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["name"], "default")
        self.assertEqual(payload[0]["address"], "agent@example.com")
        dumped = json.dumps(payload)
        self.assertNotIn("hemligt", dumped)
        self.assertNotIn(self.API_KEY, dumped)


class MailboxHttpTests(unittest.TestCase):
    API_KEY = "test-nyckel-mailbox"

    def setUp(self):
        self.fake_one = FakeIMAP({
            "1": make_message(subject="Från zoloread", message_id="<orig@example.com>"),
        })
        self.fake_two = FakeIMAP({
            "9": make_message(subject="Från 4days"),
        })
        self.box_one = Config(
            name="zoloread", username="agent@example.com", password="hemligt1")
        self.box_two = Config(
            name="4days", username="annan@example.com", password="hemligt2")
        self.config = Config(
            username=self.box_one.username,
            password=self.box_one.password,
            api_key=self.API_KEY,
            http_port=0,
            name=self.box_one.name,
            mailboxes=[self.box_one, self.box_two],
            allow_send=False,
        )
        self.smtp = FakeSMTP()

        def factory(name=None):
            chosen = self.config.resolve_mailbox(name)
            fake = self.fake_one if chosen.name == "zoloread" else self.fake_two
            return Mailbox(chosen, connection=fake)

        self.server = agentmejl.make_http_server(
            self.config, mailbox_factory=factory, host="127.0.0.1", port=0,
            smtp_factory=lambda cfg: self.smtp,
            limiter=agentmejl.SendLimiter(limit=20),
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _request(self, path, key=None, method="GET", payload=None):
        headers = {}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                      headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw": body}
            return exc.code, parsed

    def test_default_mailbox_is_first(self):
        status, payload = self._request("/list", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["subject"], "Från zoloread")

    def test_mailbox_query_selects_second(self):
        status, payload = self._request("/list?mailbox=4days", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["subject"], "Från 4days")

    def test_unknown_mailbox_is_404(self):
        status, payload = self._request("/list?mailbox=saknas", key=self.API_KEY)
        self.assertEqual(status, 404)
        self.assertIn("Okänd brevlåda", payload["error"])
        self.assertNotIn("Traceback", json.dumps(payload))
        self.assertNotIn("hemligt", json.dumps(payload))

    def test_mailboxes_endpoint(self):
        status, payload = self._request("/mailboxes", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(
            [(m["name"], m["address"]) for m in payload],
            [("zoloread", "agent@example.com"), ("4days", "annan@example.com")],
        )
        dumped = json.dumps(payload)
        self.assertNotIn("hemligt1", dumped)
        self.assertNotIn("hemligt2", dumped)

    def test_send_forbidden_when_disabled(self):
        status, payload = self._request("/send", key=self.API_KEY, method="POST", payload={
            "to": "kund@example.se",
            "subject": "Hej",
            "text": "Test",
        })
        self.assertEqual(status, 403)
        self.assertIn("avstängt", payload["error"])
        self.assertEqual(self.smtp.sent, [])

    def test_send_requires_api_key(self):
        status, payload = self._request("/send", method="POST", payload={
            "to": "kund@example.se", "subject": "Hej", "text": "Test",
        })
        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "unauthorized"})

    def test_draft_saves_without_sending(self):
        status, payload = self._request("/draft", key=self.API_KEY, method="POST", payload={
            "mailbox": "zoloread",
            "to": "kund@example.se",
            "subject": "Utkast åäö",
            "text": "Sparat utkast",
        })
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["folder"], "Drafts")
        self.assertEqual(self.smtp.sent, [])
        self.assertEqual(len(self.fake_one.appended), 1)
        self.assertEqual(self.fake_one.appended[0]["folder"], "Drafts")
        self.assertIn("\\Draft", self.fake_one.appended[0]["flags"])
        raw = self.fake_one.appended[0]["raw"].decode("utf-8", errors="replace")
        self.assertIn("Utkast", raw)


class SendHttpTests(unittest.TestCase):
    API_KEY = "test-nyckel-send"

    def setUp(self):
        self.fake = FakeIMAP({
            "1": make_message(subject="Fråga om ägget", message_id="<orig@example.com>"),
        })
        self.config = Config(
            username="agent@example.com",
            password="hemligt",
            api_key=self.API_KEY,
            http_port=0,
            allow_send=True,
        )
        self.smtp = FakeSMTP()
        self.limiter = agentmejl.SendLimiter(limit=20)
        factory = lambda name=None: Mailbox(self.config, connection=self.fake)  # noqa: E731
        self.server = agentmejl.make_http_server(
            self.config, mailbox_factory=factory, host="127.0.0.1", port=0,
            smtp_factory=lambda cfg: self.smtp, limiter=self.limiter,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _post(self, path, payload):
        data = json.dumps(payload).encode("utf-8")
        req = Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers={
                "Authorization": f"Bearer {self.API_KEY}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw": body}
            return exc.code, parsed

    def test_send_reply_sets_headers_and_saves_sent(self):
        status, payload = self._post("/send", {
            "to": "bjorn@example.se",
            "subject": "Fråga om ägget",
            "text": "Här är svaret.",
            "reply_to_uid": "1",
        })
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["subject"], "Re: Fråga om ägget")
        self.assertEqual(payload["in_reply_to"], "<orig@example.com>")
        self.assertIn("<orig@example.com>", payload["references"])
        self.assertTrue(payload["saved_to_sent"])
        self.assertEqual(len(self.smtp.sent), 1)
        sent = self.smtp.sent[0]
        self.assertEqual(sent["In-Reply-To"], "<orig@example.com>")
        self.assertIn("<orig@example.com>", sent["References"])
        self.assertEqual(sent["Subject"], "Re: Fråga om ägget")
        self.assertEqual(self.fake.appended[0]["folder"], "Sent")
        dumped = json.dumps(payload)
        self.assertNotIn("hemligt", dumped)
        self.assertNotIn(self.API_KEY, dumped)

    def test_hourly_limit_returns_429(self):
        body = {"to": "kund@example.se", "subject": "Hej", "text": "x"}
        for _ in range(20):
            status, payload = self._post("/send", body)
            self.assertEqual(status, 200)
        status, payload = self._post("/send", body)
        self.assertEqual(status, 429)
        self.assertIn("timmen", payload["error"])
        self.assertEqual(len(self.smtp.sent), 20)


class FolderMarkMoveTests(unittest.TestCase):
    API_KEY = "test-nyckel-mappar"

    def setUp(self):
        inbox = {
            "1": make_message(subject="Oläst i inkorgen"),
            "2": make_message(subject="Redan läst"),
        }
        sent = {
            "8": make_message(subject="Skickat testmejl", body="Kopia i Sent"),
        }
        self.fake = FakeIMAP(
            inbox,
            folders=["INBOX", "Drafts", "Sent"],
            folder_messages={"INBOX": inbox, "Sent": sent, "Drafts": {}},
            flags={"1": set(), "2": {"\\Seen"}, "8": {"\\Seen"}},
        )
        self.fake.utf8_enabled = True
        self.config = Config(
            username="agent@example.com",
            password="hemligt",
            api_key=self.API_KEY,
            http_port=0,
            allow_send=True,
        )
        self.smtp = FakeSMTP()
        factory = lambda name=None: Mailbox(self.config, connection=self.fake)  # noqa: E731
        self.server = agentmejl.make_http_server(
            self.config, mailbox_factory=factory, host="127.0.0.1", port=0,
            smtp_factory=lambda cfg: self.smtp,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _request(self, path, key=None, method="GET", payload=None):
        headers = {}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                      headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw": body}
            return exc.code, parsed

    def test_list_and_read_include_seen(self):
        status, payload = self._request("/list", key=self.API_KEY)
        self.assertEqual(status, 200)
        by_uid = {m["uid"]: m for m in payload}
        self.assertFalse(by_uid["1"]["seen"])
        self.assertTrue(by_uid["2"]["seen"])
        status, mail = self._request("/read/1", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertFalse(mail["seen"])
        self.assertTrue(self.fake.selected_readonly)

    def test_mark_seen_and_unseen(self):
        status, payload = self._request("/mark", key=self.API_KEY, method="POST", payload={
            "uid": "1", "seen": True,
        })
        self.assertEqual(status, 200)
        self.assertTrue(payload["seen"])
        self.assertIn("\\Seen", self.fake.flags["1"])
        status, mail = self._request("/read/1", key=self.API_KEY)
        self.assertTrue(mail["seen"])
        status, payload = self._request("/mark", key=self.API_KEY, method="POST", payload={
            "uid": "1", "seen": False,
        })
        self.assertEqual(status, 200)
        self.assertFalse(payload["seen"])
        status, listed = self._request("/list", key=self.API_KEY)
        by_uid = {m["uid"]: m for m in listed}
        self.assertFalse(by_uid["1"]["seen"])

    def test_folders_and_list_sent(self):
        status, payload = self._request("/folders", key=self.API_KEY)
        self.assertEqual(status, 200)
        names = [item["name"] for item in payload]
        self.assertIn("INBOX", names)
        self.assertIn("Sent", names)
        status, listed = self._request("/list?folder=Sent", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(listed[0]["uid"], "8")
        self.assertEqual(listed[0]["subject"], "Skickat testmejl")
        self.assertTrue(listed[0]["seen"])

    def test_search_and_read_in_folder(self):
        status, payload = self._request("/search?q=Skickat&folder=Sent", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["uid"], "8")
        status, mail = self._request("/read/8?folder=Sent", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertIn("Kopia i Sent", mail["body"])

    def test_move_creates_folder_and_returns_new_uid(self):
        status, payload = self._request("/move", key=self.API_KEY, method="POST", payload={
            "uid": "1", "folder": "AgentmejlTest",
        })
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["folder"], "AgentmejlTest")
        self.assertTrue(payload["new_uid"])
        self.assertTrue(any(name.endswith("AgentmejlTest") for name in self.fake.created))
        status, listed = self._request("/list?folder=AgentmejlTest", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(listed[0]["subject"], "Oläst i inkorgen")
        status, inbox = self._request("/list", key=self.API_KEY)
        self.assertNotIn("1", [m["uid"] for m in inbox])

    def test_send_and_draft_with_attachments(self):
        blob = base64.b64encode(b"liten-bilaga-ao").decode("ascii")
        status, payload = self._request("/draft", key=self.API_KEY, method="POST", payload={
            "to": "kund@example.se",
            "subject": "Utkast med bilaga",
            "text": "Se bilagan",
            "attachments": [{"filename": "../hemlig.txt", "content_base64": blob}],
        })
        self.assertEqual(status, 200)
        raw = self.fake.appended[0]["raw"]
        self.assertFalse(raw.startswith(b"UTF8 ("))
        self.assertIn(b"hemlig.txt", raw)
        self.assertNotIn(b"../hemlig.txt", raw)
        status, drafts = self._request("/list?folder=Drafts", key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(drafts[0]["subject"], "Utkast med bilaga")
        self.assertIn("agent@example.com", drafts[0]["from"])
        status, draft_mail = self._request("/read/" + drafts[0]["uid"] + "?folder=Drafts",
                                           key=self.API_KEY)
        self.assertEqual(status, 200)
        self.assertEqual(draft_mail["subject"], "Utkast med bilaga")
        self.assertIn("agent@example.com", draft_mail["from"])
        self.assertIn("Se bilagan", draft_mail["body"])
        status, payload = self._request("/send", key=self.API_KEY, method="POST", payload={
            "to": "kund@example.se",
            "subject": "Skick med bilaga",
            "text": "Här kommer filen",
            "attachments": [{"filename": "rapport-åäö.txt", "content_base64": blob}],
        })
        self.assertEqual(status, 200)
        sent = self.smtp.sent[0]
        filenames = [part.get_filename() for part in sent.iter_attachments()]
        self.assertIn("rapport-åäö.txt", filenames)

    def test_attachments_over_10mb_return_413(self):
        huge = base64.b64encode(b"x" * (10 * 1024 * 1024 + 1)).decode("ascii")
        status, payload = self._request("/send", key=self.API_KEY, method="POST", payload={
            "to": "kund@example.se",
            "subject": "För stor",
            "text": "nej",
            "attachments": [{"filename": "stor.bin", "content_base64": huge}],
        })
        self.assertEqual(status, 413)
        self.assertIn("10 MB", payload["error"])
        self.assertEqual(self.smtp.sent, [])

    def test_move_prefixes_inbox_when_server_requires_it(self):
        self.fake.require_inbox_prefix = True
        status, payload = self._request("/move", key=self.API_KEY, method="POST", payload={
            "uid": "1", "folder": "AgentmejlTest",
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["folder"], "INBOX.AgentmejlTest")
        self.assertIn("INBOX.AgentmejlTest", self.fake.created)

    def test_mark_requires_api_key(self):
        status, payload = self._request("/mark", method="POST", payload={
            "uid": "1", "seen": True,
        })
        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "unauthorized"})


class HttpHarness:
    """Startar en riktig HTTP-server mot fejkad IMAP/SMTP."""

    def start_server(self, config, fakes, smtp=None):
        self.smtp = smtp or FakeSMTP()

        def factory(name=None):
            chosen = config.resolve_mailbox(name)
            return Mailbox(chosen, connection=fakes[chosen.name])

        self.server = agentmejl.make_http_server(
            config, mailbox_factory=factory, host="127.0.0.1", port=0,
            smtp_factory=lambda cfg: self.smtp,
            limiter=agentmejl.SendLimiter(limit=20),
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path, key=None, method="GET", payload=None):
        headers = {}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                      headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw": body}
            return exc.code, parsed


class PerMailboxKeyTests(HttpHarness, unittest.TestCase):
    """Nyckel per brevlåda: Gareths nyckel når bara doneunder."""

    MASTER = "huvudnyckel-test"
    GARETH = "gareth-nyckel-test"

    def setUp(self):
        self.fakes = {
            "zoloread": FakeIMAP({"1": make_message(subject="Från zoloread")}),
            "4days": FakeIMAP({"1": make_message(subject="Från 4days")}),
            "doneunder": FakeIMAP({"1": make_message(subject="Från doneunder")}),
        }
        self.boxes = [
            Config(name="zoloread", username="marley@zoloread.com",
                   password="hemligt1"),
            Config(name="4days", username="mikael@4days.ai",
                   password="hemligt2"),
            Config(name="doneunder", username="gareth@doneunder.ai",
                   password="hemligt3", mailbox_api_key=self.GARETH),
        ]
        self.config = Config(
            username="marley@zoloread.com", password="hemligt1",
            api_key=self.MASTER, http_port=0, name="zoloread",
            mailboxes=self.boxes, allow_send=True,
        )
        self.start_server(self.config, self.fakes)

    def tearDown(self):
        self.stop_server()

    def test_mailbox_key_reaches_own_mailbox(self):
        status, payload = self.request(
            "/list?mailbox=doneunder", key=self.GARETH)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["subject"], "Från doneunder")

    def test_mailbox_key_denied_on_other_mailboxes(self):
        for path in ("/list?mailbox=zoloread", "/list?mailbox=4days",
                     "/check?mailbox=4days", "/read/1?mailbox=zoloread",
                     "/search?q=x&mailbox=4days", "/folders?mailbox=zoloread",
                     "/attachments/1?mailbox=4days"):
            status, payload = self.request(path, key=self.GARETH)
            self.assertEqual(status, 403, path)
            self.assertIn("doneunder", payload["error"])

    def test_mailbox_key_denied_on_post_to_other_mailbox(self):
        for path, payload in (
            ("/draft", {"mailbox": "4days", "to": "x@y.se",
                        "subject": "Hej", "text": "x"}),
            ("/send", {"mailbox": "zoloread", "to": "x@y.se",
                       "subject": "Hej", "text": "x"}),
            ("/mark", {"mailbox": "4days", "uid": "1", "seen": True}),
            ("/move", {"mailbox": "4days", "uid": "1", "folder": "Arkiv"}),
        ):
            status, _ = self.request(path, key=self.GARETH, method="POST",
                                     payload=payload)
            self.assertEqual(status, 403, path)
        self.assertEqual(self.smtp.sent, [])

    def test_call_without_mailbox_lands_in_own_mailbox(self):
        status, payload = self.request("/list", key=self.GARETH)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["subject"], "Från doneunder")
        status, payload = self.request("/draft", key=self.GARETH, method="POST",
                                       payload={"to": "x@y.se", "subject": "Hej",
                                                "text": "x"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["mailbox"], "doneunder")

    def test_mailboxes_filtered_for_mailbox_key(self):
        status, payload = self.request("/mailboxes", key=self.GARETH)
        self.assertEqual(status, 200)
        self.assertEqual([m["name"] for m in payload], ["doneunder"])
        dumped = json.dumps(payload)
        self.assertNotIn("hemligt", dumped)
        self.assertNotIn(self.GARETH, dumped)

    def test_master_key_still_reaches_everything(self):
        for name, subject in (("zoloread", "Från zoloread"),
                              ("4days", "Från 4days"),
                              ("doneunder", "Från doneunder")):
            status, payload = self.request(f"/list?mailbox={name}", key=self.MASTER)
            self.assertEqual(status, 200)
            self.assertEqual(payload[0]["subject"], subject)
        status, payload = self.request("/mailboxes", key=self.MASTER)
        self.assertEqual([m["name"] for m in payload],
                         ["zoloread", "4days", "doneunder"])
        # Utan brevlåda gäller första brevlådan, som förut.
        status, payload = self.request("/list", key=self.MASTER)
        self.assertEqual(payload[0]["subject"], "Från zoloread")

    def test_wrong_key_is_401(self):
        for key in ("fel-nyckel", "", None):
            status, payload = self.request("/list?mailbox=doneunder", key=key)
            self.assertEqual(status, 401)
            self.assertEqual(payload, {"error": "unauthorized"})

    def test_per_mailbox_allow_send_overrides_global(self):
        # Globalt på, men doneunder avstängd: Gareth kan inte skicka,
        # huvudnyckeln kan fortfarande skicka från zoloread.
        self.boxes[2].allow_send_override = False
        status, payload = self.request("/send", key=self.GARETH, method="POST",
                                       payload={"to": "x@y.se", "subject": "Hej",
                                                "text": "x"})
        self.assertEqual(status, 403)
        self.assertIn("avstängt", payload["error"])
        self.assertEqual(self.smtp.sent, [])
        status, _ = self.request("/send", key=self.MASTER, method="POST",
                                 payload={"mailbox": "zoloread", "to": "x@y.se",
                                          "subject": "Hej", "text": "x"})
        self.assertEqual(status, 200)
        self.assertEqual(len(self.smtp.sent), 1)

    def test_per_mailbox_allow_send_can_open_when_global_closed(self):
        self.config.allow_send = False
        self.boxes[2].allow_send_override = True
        status, _ = self.request("/send", key=self.GARETH, method="POST",
                                 payload={"to": "x@y.se", "subject": "Hej",
                                          "text": "x"})
        self.assertEqual(status, 200)
        self.assertEqual(len(self.smtp.sent), 1)
        status, _ = self.request("/send", key=self.MASTER, method="POST",
                                 payload={"mailbox": "zoloread", "to": "x@y.se",
                                          "subject": "Hej", "text": "x"})
        self.assertEqual(status, 403)

    def test_config_parses_mailbox_key_and_allow_send(self):
        values = {
            "MAILBOX_1_NAME": "zoloread", "MAILBOX_1_USER": "a@b.se",
            "MAILBOX_1_PASS": "hemligt1",
            "MAILBOX_2_NAME": "doneunder", "MAILBOX_2_USER": "g@d.se",
            "MAILBOX_2_PASS": "hemligt2",
            "MAILBOX_2_API_KEY": "egen-nyckel",
            "MAILBOX_2_ALLOW_SEND": "false",
        }
        boxes = agentmejl._load_mailboxes(
            lambda key, default="": values.get(key, default))
        self.assertEqual(boxes[0].mailbox_api_key, "")
        self.assertIsNone(boxes[0].allow_send_override)
        self.assertEqual(boxes[1].mailbox_api_key, "egen-nyckel")
        self.assertIs(boxes[1].allow_send_override, False)
        self.assertNotIn("egen-nyckel", repr(boxes[1]))

    def test_duplicate_keys_rejected(self):
        config = Config(
            username="a@b.se", password="x", api_key="samma",
            mailboxes=[Config(name="doneunder", username="g@d.se",
                              password="y", mailbox_api_key="samma")],
        )
        with self.assertRaises(agentmejl.AgentmejlError):
            config.validate()


class SharedAccessKeyTests(HttpHarness, unittest.TestCase):
    """Personnyckel: Joseph når sin egen låda och de gemensamma."""

    MASTER = "huvudnyckel-test"
    GARETH = "gareth-nyckel-test"
    JOSEPH = "joseph-nyckel-test"

    def setUp(self):
        self.fakes = {
            "zoloread": FakeIMAP({"1": make_message(subject="Från zoloread")}),
            "4days": FakeIMAP({"1": make_message(subject="Från 4days")}),
            "doneunder": FakeIMAP({"1": make_message(subject="Från doneunder")}),
            "joseph": FakeIMAP({"1": make_message(subject="Från joseph")}),
            "ekonomi": FakeIMAP({"1": make_message(subject="Från ekonomi")}),
            "hello": FakeIMAP({"1": make_message(subject="Från hello")}),
            "books": FakeIMAP({"1": make_message(subject="Från books")}),
        }
        self.boxes = [
            Config(name="zoloread", username="namn@example.com",
                   password="hemligt1"),
            Config(name="4days", username="mikael@example.com",
                   password="hemligt2"),
            Config(name="doneunder", username="gareth@example.com",
                   password="hemligt3", mailbox_api_key=self.GARETH),
            Config(name="joseph", username="joseph@example.com",
                   password="hemligt4", allow_send_override=True),
            Config(name="ekonomi", username="ekonomi@example.com",
                   password="hemligt5", allow_send_override=True),
            Config(name="hello", username="hello@example.com",
                   password="hemligt6", allow_send_override=True),
            Config(name="books", username="books@example.com",
                   password="hemligt7", allow_send_override=True),
        ]
        self.grant = agentmejl.AccessGrant(
            name="joseph", key=self.JOSEPH,
            mailboxes=("joseph", "ekonomi", "hello", "books"),
            default="joseph",
        )
        self.config = Config(
            username="namn@example.com", password="hemligt1",
            api_key=self.MASTER, http_port=0, name="zoloread",
            mailboxes=self.boxes, allow_send=True,
            access_grants=[self.grant],
        )
        self.start_server(self.config, self.fakes)

    def tearDown(self):
        self.stop_server()

    def test_joseph_key_lists_own_and_shared(self):
        status, payload = self.request("/mailboxes", key=self.JOSEPH)
        self.assertEqual(status, 200)
        self.assertEqual(
            [m["name"] for m in payload],
            ["joseph", "ekonomi", "hello", "books"],
        )
        dumped = json.dumps(payload)
        self.assertNotIn("hemligt", dumped)
        self.assertNotIn(self.JOSEPH, dumped)

    def test_joseph_default_is_own_mailbox(self):
        status, payload = self.request("/list", key=self.JOSEPH)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["subject"], "Från joseph")

    def test_joseph_reaches_shared_mailboxes(self):
        for name, subject in (("ekonomi", "Från ekonomi"),
                              ("hello", "Från hello"),
                              ("books", "Från books"),
                              ("joseph", "Från joseph")):
            status, payload = self.request(f"/list?mailbox={name}", key=self.JOSEPH)
            self.assertEqual(status, 200, name)
            self.assertEqual(payload[0]["subject"], subject)

    def test_joseph_denied_on_private_mailboxes(self):
        for path in ("/list?mailbox=4days", "/list?mailbox=zoloread",
                     "/check?mailbox=doneunder", "/folders?mailbox=4days"):
            status, payload = self.request(path, key=self.JOSEPH)
            self.assertEqual(status, 403, path)
            self.assertIn("joseph", payload["error"])
            self.assertIn("ekonomi", payload["error"])

    def test_joseph_denied_on_post_to_private_mailbox(self):
        status, _ = self.request("/send", key=self.JOSEPH, method="POST",
                                 payload={"mailbox": "4days", "to": "x@y.se",
                                          "subject": "Hej", "text": "x"})
        self.assertEqual(status, 403)
        self.assertEqual(self.smtp.sent, [])

    def test_joseph_can_send_from_shared_mailbox(self):
        status, payload = self.request("/send", key=self.JOSEPH, method="POST",
                                       payload={"mailbox": "hello", "to": "x@y.se",
                                                "subject": "Hej", "text": "x"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["mailbox"], "hello")
        self.assertEqual(len(self.smtp.sent), 1)

    def test_gareth_still_only_doneunder(self):
        status, payload = self.request("/mailboxes", key=self.GARETH)
        self.assertEqual([m["name"] for m in payload], ["doneunder"])
        status, _ = self.request("/list?mailbox=joseph", key=self.GARETH)
        self.assertEqual(status, 403)
        status, _ = self.request("/list?mailbox=ekonomi", key=self.GARETH)
        self.assertEqual(status, 403)

    def test_master_still_reaches_everything(self):
        status, payload = self.request("/mailboxes", key=self.MASTER)
        self.assertEqual(
            [m["name"] for m in payload],
            ["zoloread", "4days", "doneunder", "joseph", "ekonomi",
             "hello", "books"],
        )
        status, payload = self.request("/list?mailbox=ekonomi", key=self.MASTER)
        self.assertEqual(status, 200)
        self.assertEqual(payload[0]["subject"], "Från ekonomi")

    def test_config_parses_access_grant(self):
        values = {
            "ACCESS_1_NAME": "joseph",
            "ACCESS_1_KEY": "joseph-nyckel",
            "ACCESS_1_MAILBOXES": "joseph, ekonomi, hello, books",
        }
        grants = agentmejl._load_access_grants(
            lambda key, default="": values.get(key, default))
        self.assertEqual(len(grants), 1)
        self.assertEqual(grants[0].name, "joseph")
        self.assertEqual(grants[0].mailboxes,
                         ("joseph", "ekonomi", "hello", "books"))
        self.assertEqual(grants[0].default, "joseph")
        self.assertNotIn("joseph-nyckel", repr(grants[0]))

    def test_unknown_access_mailbox_rejected(self):
        config = Config(
            username="a@b.se", password="x", api_key="huvud",
            mailboxes=[Config(name="joseph", username="j@b.se", password="y")],
            access_grants=[agentmejl.AccessGrant(
                name="joseph", key="egen", mailboxes=("joseph", "saknas"),
                default="joseph")],
        )
        with self.assertRaises(agentmejl.AgentmejlError):
            config.validate()

    def test_duplicate_access_key_rejected(self):
        config = Config(
            username="a@b.se", password="x", api_key="samma",
            mailboxes=[Config(name="joseph", username="j@b.se", password="y")],
            access_grants=[agentmejl.AccessGrant(
                name="joseph", key="samma", mailboxes=("joseph",),
                default="joseph")],
        )
        with self.assertRaises(agentmejl.AgentmejlError):
            config.validate()


def make_threaded_message(references, message_id="<sista@example.com>",
                          subject="Re: Hej"):
    return (
        "From: Björn <bjorn@example.se>\r\n"
        "To: agent@example.com\r\n"
        f"Subject: {subject}\r\n"
        + (f"Message-ID: {message_id}\r\n" if message_id else "")
        + (f"References: {references}\r\n" if references else "")
        + "Content-Type: text/plain; charset=utf-8\r\n\r\nHej\r\n"
    ).encode("utf-8")


class ReplyThreadingTests(HttpHarness, unittest.TestCase):
    """reply_to_uid: radbruten References kraschade med 500 (20 dec)."""

    API_KEY = "test-nyckel-reply"

    def setUp(self):
        refs = " ".join(f"<msg{i}@mail.example.com>" for i in range(12))
        folded = refs[:60] + "\r\n\t" + refs[60:]
        self.fake = FakeIMAP({
            "54": make_threaded_message(folded),
            "55": make_threaded_message("", message_id=None),
            "56": make_message(subject="Enkel fråga",
                               message_id="<orig@example.com>"),
        })
        self.config = Config(
            username="agent@example.com", password="hemligt",
            api_key=self.API_KEY, http_port=0, allow_send=True,
        )
        self.start_server(self.config, {"default": self.fake})

    def tearDown(self):
        self.stop_server()

    def _send(self, payload):
        return self.request("/send", key=self.API_KEY, method="POST",
                            payload=payload)

    def test_folded_references_reply_works(self):
        status, payload = self._send({
            "to": "bjorn@example.se", "subject": "Re: Hej",
            "text": "Svar.", "reply_to_uid": "54",
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["in_reply_to"], "<sista@example.com>")
        self.assertNotIn("\n", payload["references"])
        self.assertNotIn("\r", payload["references"])
        self.assertIn("<msg0@mail.example.com>", payload["references"])
        self.assertTrue(payload["references"].endswith("<sista@example.com>"))
        self.assertEqual(len(self.smtp.sent), 1)

    def test_reply_uid_as_integer(self):
        status, payload = self._send({
            "to": "bjorn@example.se", "subject": "Enkel fråga",
            "text": "Svar.", "reply_to_uid": 56,
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["in_reply_to"], "<orig@example.com>")

    def test_missing_message_id_is_4xx_and_never_sends(self):
        status, payload = self._send({
            "to": "bjorn@example.se", "subject": "Re: Hej",
            "text": "Svar.", "reply_to_uid": "55",
        })
        self.assertEqual(status, 422)
        self.assertIn("Message-ID", payload["error"])
        self.assertEqual(self.smtp.sent, [])

    def test_unknown_uid_is_4xx_and_never_sends(self):
        status, payload = self._send({
            "to": "bjorn@example.se", "subject": "Re: Hej",
            "text": "Svar.", "reply_to_uid": "999",
        })
        self.assertGreaterEqual(status, 400)
        self.assertLess(status, 500)
        self.assertEqual(self.smtp.sent, [])

    def test_invalid_uid_is_4xx_and_never_sends(self):
        for uid in ("abc", True, "54; DROP"):
            status, _ = self._send({
                "to": "bjorn@example.se", "subject": "Re: Hej",
                "text": "Svar.", "reply_to_uid": uid,
            })
            self.assertGreaterEqual(status, 400, uid)
            self.assertLess(status, 500, uid)
        self.assertEqual(self.smtp.sent, [])

    def test_clean_message_ids_unfolds_and_dedupes(self):
        raw = "<a@x.se>\r\n\t<b@x.se> <a@x.se> skräp <inte giltig>"
        self.assertEqual(agentmejl.clean_message_ids(raw),
                         ["<a@x.se>", "<b@x.se>"])
        self.assertEqual(agentmejl.clean_message_id(""), "")
        self.assertEqual(agentmejl.clean_message_id("inget id här"), "")


if __name__ == "__main__":
    unittest.main()


class HttpMcpTests(HttpHarness, unittest.TestCase):
    """MCP över Streamable HTTP: POST /mcp, samma nycklar som HTTP-API:t."""

    MASTER = "huvudnyckel-mcp"
    SCOPED = "doneunder-nyckel-mcp"
    EXPECTED_TOOLS = [
        "check_mailbox", "list_mail", "read_mail", "search_mail",
        "list_folders", "list_attachments", "save_draft", "send_mail",
        "mark_mail", "move_mail",
        "check_calendar", "list_events", "create_event",
        "update_event", "delete_event", "free_slots",
    ]
    READ_ONLY_TOOLS = {
        "check_mailbox", "list_mail", "read_mail", "search_mail",
        "list_folders", "list_attachments",
        "check_calendar", "list_events", "free_slots",
    }

    def setUp(self):
        self.fakes = {
            "zoloread": FakeIMAP({
                "1": make_message(subject="Från zoloread åäö",
                                  attachment=("rapport.txt", b"abc")),
            }),
            "doneunder": FakeIMAP({
                "1": make_message(subject="Från doneunder"),
            }),
        }
        self.boxes = [
            Config(name="zoloread", username="marley@zoloread.com",
                   password="hemligt1"),
            Config(name="doneunder", username="gareth@doneunder.ai",
                   password="hemligt2", mailbox_api_key=self.SCOPED),
        ]
        self.config = Config(
            username="marley@zoloread.com", password="hemligt1",
            api_key=self.MASTER, http_port=0, name="zoloread",
            mailboxes=self.boxes, allow_send=True,
        )
        self.start_server(self.config, self.fakes)

    def tearDown(self):
        self.stop_server()

    def rpc(self, method, params=None, key=MASTER, msg_id=1):
        payload = {"jsonrpc": "2.0", "method": method}
        if msg_id is not None:
            payload["id"] = msg_id
        if params is not None:
            payload["params"] = params
        return self.request("/mcp", key=key, method="POST", payload=payload)

    def call(self, name, arguments=None, key=MASTER):
        status, payload = self.rpc(
            "tools/call", {"name": name, "arguments": arguments or {}}, key=key)
        self.assertEqual(status, 200)
        return payload

    def call_value(self, name, arguments=None, key=MASTER):
        payload = self.call(name, arguments, key=key)
        self.assertFalse(payload["result"]["isError"], payload)
        return json.loads(payload["result"]["content"][0]["text"])

    def test_initialize_negotiates_protocol(self):
        status, payload = self.rpc("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(payload["result"]["serverInfo"]["name"], "agentmejl")
        self.assertIn("godkänt den exakta", payload["result"]["instructions"])
        # Okänd version faller tillbaka till serverns standard.
        _, payload = self.rpc("initialize", {"protocolVersion": "1999-01-01"})
        self.assertEqual(payload["result"]["protocolVersion"], "2025-03-26")

    def test_tools_list_has_titles_and_annotations(self):
        status, payload = self.rpc("tools/list")
        self.assertEqual(status, 200)
        tools = payload["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], self.EXPECTED_TOOLS)
        for tool in tools:
            self.assertTrue(tool["title"], tool["name"])
            self.assertIn("readOnlyHint", tool["annotations"])
            self.assertIn("destructiveHint", tool["annotations"])
            self.assertIn("mailbox", tool["inputSchema"]["properties"])
        by_name = {t["name"]: t for t in tools}
        for name in self.EXPECTED_TOOLS:
            self.assertEqual(
                by_name[name]["annotations"]["readOnlyHint"],
                name in self.READ_ONLY_TOOLS, name)
        self.assertIn("godkänt den exakta texten",
                      by_name["send_mail"]["description"])

    def test_ping_and_unknown_method(self):
        status, payload = self.rpc("ping")
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"], {})
        status, payload = self.rpc("resources/list")
        self.assertEqual(status, 200)
        self.assertEqual(payload["error"]["code"], -32601)

    def test_notification_gets_202_without_body(self):
        req = Request(
            f"http://127.0.0.1:{self.port}/mcp",
            data=json.dumps(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            ).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.MASTER}",
                     "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 202)
            self.assertEqual(resp.read(), b"")

    def test_401_without_or_with_wrong_key(self):
        for key in (None, "fel-nyckel"):
            status, payload = self.rpc("tools/list", key=key)
            self.assertEqual(status, 401)
            self.assertEqual(payload, {"error": "unauthorized"})

    def test_get_mcp_is_405(self):
        status, payload = self.request("/mcp", key=self.MASTER)
        self.assertEqual(status, 405)

    def test_read_tools_happy_path(self):
        check = self.call_value("check_mailbox", {"mailbox": "zoloread"})
        self.assertTrue(check["ok"])
        self.assertEqual(check["username"], "marley@zoloread.com")
        listed = self.call_value("list_mail", {"mailbox": "zoloread", "limit": 5})
        self.assertEqual(listed[0]["subject"], "Från zoloread åäö")
        mail = self.call_value("read_mail", {"mailbox": "zoloread", "uid": "1"})
        self.assertIn("Å ä ö!", mail["body"])
        found = self.call_value("search_mail", {"text": "morgon"})
        self.assertEqual([m["uid"] for m in found], ["1"])
        folders = self.call_value("list_folders", {"mailbox": "zoloread"})
        self.assertIn("INBOX", [f["name"] for f in folders])
        attachments = self.call_value(
            "list_attachments", {"mailbox": "zoloread", "uid": "1"})
        self.assertEqual(attachments[0]["filename"], "rapport.txt")
        self.assertNotIn("base64", attachments[0])

    def test_write_tools_happy_path(self):
        draft = self.call_value("save_draft", {
            "mailbox": "zoloread", "to": "x@y.se",
            "subject": "Utkast", "text": "Hej",
        })
        self.assertTrue(draft["ok"])
        self.assertEqual(self.smtp.sent, [])
        sent = self.call_value("send_mail", {
            "mailbox": "zoloread", "to": "x@y.se",
            "subject": "Hej", "text": "Brödtext",
        })
        self.assertTrue(sent["ok"])
        self.assertEqual(len(self.smtp.sent), 1)
        marked = self.call_value("mark_mail", {
            "mailbox": "zoloread", "uid": "1", "seen": True,
        })
        self.assertTrue(marked["seen"])
        moved = self.call_value("move_mail", {
            "mailbox": "zoloread", "uid": "1",
            "destination_folder": "Arkiv",
        })
        self.assertEqual(moved["folder"], "Arkiv")

    def test_send_mail_respects_allow_send_gate(self):
        self.boxes[0].allow_send_override = False
        payload = self.call("send_mail", {
            "mailbox": "zoloread", "to": "x@y.se",
            "subject": "Hej", "text": "x",
        })
        self.assertTrue(payload["result"]["isError"])
        self.assertIn("avstängt", payload["result"]["content"][0]["text"])
        self.assertEqual(self.smtp.sent, [])
        # Utkast fungerar fortfarande.
        draft = self.call_value("save_draft", {
            "mailbox": "zoloread", "to": "x@y.se",
            "subject": "Hej", "text": "x",
        })
        self.assertTrue(draft["ok"])

    def test_scoped_key_only_reaches_own_mailbox(self):
        listed = self.call_value("list_mail", {}, key=self.SCOPED)
        self.assertEqual(listed[0]["subject"], "Från doneunder")
        for name, arguments in (
            ("list_mail", {"mailbox": "zoloread"}),
            ("check_mailbox", {"mailbox": "zoloread"}),
            ("read_mail", {"mailbox": "zoloread", "uid": "1"}),
            ("save_draft", {"mailbox": "zoloread", "to": "x@y.se",
                            "subject": "Hej", "text": "x"}),
            ("send_mail", {"mailbox": "zoloread", "to": "x@y.se",
                           "subject": "Hej", "text": "x"}),
            ("mark_mail", {"mailbox": "zoloread", "uid": "1", "seen": True}),
            ("move_mail", {"mailbox": "zoloread", "uid": "1",
                           "destination_folder": "Arkiv"}),
        ):
            payload = self.call(name, arguments, key=self.SCOPED)
            self.assertTrue(payload["result"]["isError"], name)
            self.assertIn("doneunder",
                          payload["result"]["content"][0]["text"], name)
        self.assertEqual(self.smtp.sent, [])

    def test_unknown_tool_and_missing_argument(self):
        payload = self.call("finns_inte", {})
        self.assertTrue(payload["result"]["isError"])
        self.assertIn("Okänt verktyg", payload["result"]["content"][0]["text"])
        status, payload = self.rpc(
            "tools/call", {"name": "read_mail", "arguments": {}})
        self.assertEqual(status, 200)
        self.assertEqual(payload["error"]["code"], -32602)

    def test_invalid_json_is_parse_error(self):
        req = Request(
            f"http://127.0.0.1:{self.port}/mcp",
            data=b"inte json",
            headers={"Authorization": f"Bearer {self.MASTER}",
                     "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=5) as resp:
                status, payload = resp.status, json.loads(resp.read())
        except HTTPError as exc:
            status, payload = exc.code, json.loads(exc.read())
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], -32700)

    def test_access_key_reaches_listed_mailboxes_over_mcp(self):
        self.stop_server()
        joseph = "joseph-nyckel-mcp"
        self.fakes["joseph"] = FakeIMAP({
            "1": make_message(subject="Från joseph"),
        })
        self.fakes["ekonomi"] = FakeIMAP({
            "1": make_message(subject="Från ekonomi"),
        })
        self.boxes.extend([
            Config(name="joseph", username="joseph@example.com",
                   password="hemligt3"),
            Config(name="ekonomi", username="ekonomi@example.com",
                   password="hemligt4"),
        ])
        self.config.mailboxes = self.boxes
        self.config.access_grants = [agentmejl.AccessGrant(
            name="joseph", key=joseph,
            mailboxes=("joseph", "ekonomi"), default="joseph",
        )]
        self.start_server(self.config, self.fakes)
        listed = self.call_value("list_mail", {}, key=joseph)
        self.assertEqual(listed[0]["subject"], "Från joseph")
        shared = self.call_value("list_mail", {"mailbox": "ekonomi"}, key=joseph)
        self.assertEqual(shared[0]["subject"], "Från ekonomi")
        payload = self.call("list_mail", {"mailbox": "zoloread"}, key=joseph)
        self.assertTrue(payload["result"]["isError"])
        self.assertIn("joseph", payload["result"]["content"][0]["text"])
        self.assertIn("ekonomi", payload["result"]["content"][0]["text"])

    def test_no_secrets_in_mcp_responses(self):
        for method, params in (
            ("initialize", {"protocolVersion": "2025-03-26"}),
            ("tools/list", None),
            ("tools/call", {"name": "check_mailbox", "arguments": {}}),
        ):
            _, payload = self.rpc(method, params)
            dumped = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn("hemligt", dumped)
            self.assertNotIn(self.MASTER, dumped)
            self.assertNotIn(self.SCOPED, dumped)

"""Tester för agentmejl med fejkad IMAP-anslutning. Kör: python -m unittest discover -s tests -v"""

import base64
import json
import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agentmejl
from agentmejl import Config, Mailbox


def make_message(subject="Hej Björn, ägget är klart", body="Återkommer i morgon. Å ä ö!",
                 attachment=None, inline_image=False):
    msg = EmailMessage()
    msg["From"] = "Björn Berglund <bjorn@example.se>"
    msg["To"] = "marley@zoloread.com"
    msg["Subject"] = subject
    msg["Date"] = "Sat, 19 Dec 2026 08:36:00 +0100"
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

    def __init__(self, messages):
        self.messages = messages  # uid (str) -> raw bytes
        self.selected_readonly = None
        self.fetch_queries = []

    def select(self, folder, readonly=False):
        self.selected_readonly = readonly
        return "OK", [str(len(self.messages)).encode()]

    def uid(self, command, *args):
        if command == "search":
            criteria = args[-1] if args else "ALL"
            if criteria == "ALL":
                uids = sorted(self.messages, key=int)
            else:
                needle = criteria.strip('"').lower()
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
            return "OK", [(f"{uid} (BODY[] {{{len(raw)}}})".encode(), raw), b")"]
        raise AssertionError(f"oväntat kommando {command}")

    def logout(self):
        return "BYE", [b"bye"]


def make_box(messages):
    fake = FakeIMAP(messages)
    config = Config(username="marley@zoloread.com", password="hemligt")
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
            'IMAP_USERNAME="marley@zoloread.com"\nIMAP_PASSWORD=abc=def\n\n')
        self.assertEqual(values["IMAP_HOST"], "imap.one.com")
        self.assertEqual(values["IMAP_USERNAME"], "marley@zoloread.com")
        self.assertEqual(values["IMAP_PASSWORD"], "abc=def")

    def test_password_not_in_repr(self):
        config = Config(username="x@y.se", password="supersecret")
        self.assertNotIn("supersecret", repr(config))


class McpTests(unittest.TestCase):
    def setUp(self):
        self.box, _ = make_box({"4": make_message(subject="MCP-test åäö")})
        self.factory = lambda: self.box  # noqa: E731

    def test_initialize_and_tools_list(self):
        resp = agentmejl.handle_mcp_message(self.factory, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"}})
        self.assertEqual(resp["result"]["serverInfo"]["name"], "agentmejl")

        resp = agentmejl.handle_mcp_message(self.factory, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in resp["result"]["tools"]]
        self.assertEqual(names, ["list_new", "read_mail", "search_mail", "get_attachment"])

    def test_tools_call_list_new(self):
        resp = agentmejl.handle_mcp_message(self.factory, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "list_new", "arguments": {"limit": 5}}})
        value = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(value[0]["subject"], "MCP-test åäö")
        self.assertFalse(resp["result"]["isError"])

    def test_notification_gets_no_reply(self):
        resp = agentmejl.handle_mcp_message(self.factory, {
            "jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(resp)


if __name__ == "__main__":
    unittest.main()

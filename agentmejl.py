#!/usr/bin/env python3
"""agentmejl — en liten brygga mellan en AI-agent och en vanlig IMAP-brevlåda.

Version 1 är bara läsning: lista, läsa, söka och hämta bilagor.
Programmet kan aldrig skicka, radera eller markera mejl som lästa
(det öppnar brevlådan skrivskyddat och använder BODY.PEEK).

Bara Pythons standardbibliotek — inga pip-installationer behövs.

Användning:
    python agentmejl.py check
    python agentmejl.py list --limit 10
    python agentmejl.py read 123
    python agentmejl.py search Björn
    python agentmejl.py attachments 123
    python agentmejl.py --json list
    python agentmejl.py mcp        # MCP-server över stdio, för agenten
    python agentmejl.py serve      # HTTP-server på localhost, kräver API-nyckel

Inställningar läses från en lokal .env-fil bredvid programmet
(eller i aktuell mapp). Se .env.example. Lösenordet och API-nyckeln
skrivs aldrig ut.
"""

from __future__ import annotations

import argparse
import base64
import email
import email.header
import email.policy
import email.utils
import hmac
import html
import imaplib
import json
import os
import re
import ssl
import sys
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

VERSION = "0.1.0"
DEFAULT_HOST = "imap.one.com"
DEFAULT_PORT = 993
DEFAULT_FOLDER = "INBOX"
DEFAULT_HTTP_PORT = 8765
ATTACHMENT_DIR = "bilagor"


# ---------------------------------------------------------------------------
# Inställningar
# ---------------------------------------------------------------------------

@dataclass
class Config:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    username: str = ""
    # repr=False så lösenordet aldrig råkar skrivas ut i loggar/felmeddelanden.
    password: str = field(default="", repr=False)
    folder: str = DEFAULT_FOLDER
    api_key: str = field(default="", repr=False)
    http_port: int = DEFAULT_HTTP_PORT

    def validate(self) -> None:
        missing = []
        if not self.username:
            missing.append("IMAP_USERNAME")
        if not self.password:
            missing.append("IMAP_PASSWORD")
        if missing:
            raise AgentmejlError(
                "Saknar inställning i .env: " + ", ".join(missing)
                + ". Kopiera .env.example till .env och fyll i."
            )

    def require_api_key(self) -> None:
        if not self.api_key.strip():
            raise AgentmejlError(
                "Saknar AGENTMEJL_API_KEY i .env. Servern startar inte utan nyckel."
            )


class AgentmejlError(Exception):
    """Fel som kan visas för användaren utan att läcka hemligheter."""


def parse_env_text(text: str) -> dict:
    """Läs enkel KEY=value-text. Stöder # kommentarer och citattecken."""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_config(env_path: str | None = None) -> Config:
    """Läs .env bredvid programmet eller i aktuell mapp. Miljövariabler vinner."""
    candidates = []
    if env_path:
        candidates.append(Path(env_path))
    else:
        candidates.append(Path(__file__).resolve().parent / ".env")
        candidates.append(Path.cwd() / ".env")

    values: dict = {}
    for candidate in candidates:
        if candidate.is_file():
            values = parse_env_text(candidate.read_text(encoding="utf-8"))
            break

    def get(key: str, default: str = "") -> str:
        return os.environ.get(key, values.get(key, default))

    try:
        port = int(get("IMAP_PORT", str(DEFAULT_PORT)))
    except ValueError:
        raise AgentmejlError("IMAP_PORT i .env är inte ett tal.")

    try:
        http_port = int(get("AGENTMEJL_PORT", str(DEFAULT_HTTP_PORT)))
    except ValueError:
        raise AgentmejlError("AGENTMEJL_PORT i .env är inte ett tal.")
    if not (1 <= http_port <= 65535):
        raise AgentmejlError("AGENTMEJL_PORT i .env är inte en giltig port.")

    config = Config(
        host=get("IMAP_HOST", DEFAULT_HOST),
        port=port,
        username=get("IMAP_USERNAME"),
        password=get("IMAP_PASSWORD"),
        folder=get("IMAP_FOLDER", DEFAULT_FOLDER),
        api_key=get("AGENTMEJL_API_KEY"),
        http_port=http_port,
    )
    config.validate()
    return config


# ---------------------------------------------------------------------------
# Tolkning av mejl (headers, text, bilagor) — testbar utan nätverk
# ---------------------------------------------------------------------------

def decode_header_value(raw: str | None) -> str:
    """Avkoda en header som kan vara MIME-kodad (=?UTF-8?...?=)."""
    if not raw:
        return ""
    parts = []
    for chunk, charset in email.header.decode_header(raw):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(charset or "utf-8", errors="replace"))
            except (LookupError, UnicodeDecodeError):
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _part_text(part) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        raw = part.get_payload()
        return raw if isinstance(raw, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _html_to_text(markup: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", markup)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_body(msg) -> str:
    """Plocka ut läsbar text. Föredrar text/plain, annars avskalad HTML."""
    plain = None
    html_part = None
    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disposition = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            ctype = part.get_content_type()
            if ctype == "text/plain" and plain is None:
                plain = _part_text(part)
            elif ctype == "text/html" and html_part is None:
                html_part = _part_text(part)
    else:
        if msg.get_content_type() == "text/html":
            html_part = _part_text(msg)
        else:
            plain = _part_text(msg)
    if plain and plain.strip():
        return plain.strip()
    if html_part:
        return _html_to_text(html_part)
    return ""


def list_attachments(msg) -> list[dict]:
    """Lista bilagor, inklusive inbäddade bilder med filnamn."""
    result = []
    index = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        disposition = (part.get("Content-Disposition") or "").lower()
        if not filename and "attachment" not in disposition:
            continue
        payload = part.get_payload(decode=True) or b""
        result.append({
            "index": index,
            "filename": decode_header_value(filename) or f"bilaga-{index}",
            "content_type": part.get_content_type(),
            "size_bytes": len(payload),
            "_payload": payload,
        })
        index += 1
    return result


def safe_filename(name: str) -> str:
    """Gör ett filnamn säkert att spara lokalt (ingen sökväg, inga konstigheter)."""
    name = re.split(r"[/\\]", name)[-1].strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(". ")
    return name or "bilaga"


def summarize_message(uid: str, msg) -> dict:
    return {
        "uid": uid,
        "from": decode_header_value(msg.get("From")),
        "to": decode_header_value(msg.get("To")),
        "subject": decode_header_value(msg.get("Subject")),
        "date": decode_header_value(msg.get("Date")),
    }


def parse_message(raw: bytes):
    return email.message_from_bytes(raw, policy=email.policy.compat32)


# ---------------------------------------------------------------------------
# Brevlådan (IMAP, skrivskyddad)
# ---------------------------------------------------------------------------

class Mailbox:
    """Skrivskyddad IMAP-anslutning. `connection` kan bytas ut i tester."""

    def __init__(self, config: Config, connection=None):
        self.config = config
        self._conn = connection
        self._owns_connection = connection is None

    def __enter__(self) -> "Mailbox":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connect(self):
        if self._conn is not None:
            return self._conn
        context = ssl.create_default_context()
        try:
            conn = imaplib.IMAP4_SSL(
                self.config.host, self.config.port, ssl_context=context, timeout=30
            )
            conn.login(self.config.username, self.config.password)
            # one.com m.fl. kräver UTF8=ACCEPT innan SELECT för att åäö ska gå
            # att skicka i SEARCH. ENABLE är bara tillåtet i AUTH-läge.
            try:
                caps = conn.capabilities or ()
                names = {
                    (c.decode("ascii", "ignore") if isinstance(c, bytes) else str(c))
                    for c in caps
                }
                if "ENABLE" in names:
                    conn.enable("UTF8=ACCEPT")
            except (imaplib.IMAP4.error, AttributeError):
                pass
        except imaplib.IMAP4.error:
            raise AgentmejlError(
                "Inloggningen misslyckades. Kontrollera IMAP_USERNAME och "
                "IMAP_PASSWORD i .env (och att IMAP är påslaget hos webbhotellet)."
            )
        except (OSError, ssl.SSLError) as exc:
            raise AgentmejlError(
                f"Kunde inte nå {self.config.host}:{self.config.port} ({exc.__class__.__name__}). "
                "Kontrollera nätverket och IMAP_HOST/IMAP_PORT i .env."
            )
        self._conn = conn
        return conn

    def close(self) -> None:
        if self._conn is not None and self._owns_connection:
            try:
                self._conn.logout()
            except Exception:
                pass
        self._conn = None

    def _select(self) -> int:
        conn = self.connect()
        # readonly=True: servern låter oss inte ändra något i brevlådan.
        status, data = conn.select(self.config.folder, readonly=True)
        if status != "OK":
            raise AgentmejlError(f"Kunde inte öppna mappen {self.config.folder}.")
        try:
            return int(data[0])
        except (TypeError, ValueError, IndexError):
            return 0

    def _search_uids(self, criteria: list) -> list[str]:
        conn = self.connect()
        self._select()
        status, data = conn.uid("search", None, *criteria)
        if status != "OK" or not data or not data[0]:
            return []
        return data[0].decode("ascii", errors="ignore").split()

    def _fetch_raw(self, uid: str, what: str) -> bytes:
        conn = self.connect()
        # FETCH kräver SELECTED. read/attachments anropade tidigare FETCH
        # direkt efter LOGIN, vilket servern avvisar.
        self._select()
        # BODY.PEEK: hämtar utan att markera mejlet som läst.
        try:
            status, data = conn.uid("fetch", uid, f"(BODY.PEEK[{what}])")
        except imaplib.IMAP4.error:
            raise AgentmejlError(f"Hittade inget mejl med uid {uid}.")
        if status != "OK" or not data:
            raise AgentmejlError(f"Hittade inget mejl med uid {uid}.")
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                return item[1]
        raise AgentmejlError(f"Hittade inget mejl med uid {uid}.")

    # -- kommandon ---------------------------------------------------------

    def check(self) -> dict:
        count = self._select()
        return {
            "ok": True,
            "host": self.config.host,
            "username": self.config.username,
            "folder": self.config.folder,
            "messages": count,
        }

    def list_new(self, limit: int = 10) -> list[dict]:
        uids = self._search_uids(["ALL"])
        newest = uids[-limit:] if limit > 0 else []
        result = []
        for uid in reversed(newest):
            raw = self._fetch_raw(uid, "HEADER.FIELDS (FROM TO SUBJECT DATE)")
            result.append(summarize_message(uid, parse_message(raw)))
        return result

    def read_mail(self, uid: str) -> dict:
        msg = parse_message(self._fetch_raw(uid, ""))
        result = summarize_message(uid, msg)
        result["body"] = extract_body(msg)
        result["attachments"] = [
            {k: v for k, v in att.items() if not k.startswith("_")}
            for att in list_attachments(msg)
        ]
        return result

    def _decode_uid_list(self, data) -> list[str]:
        if not data or not data[0]:
            return []
        raw = data[0]
        if isinstance(raw, bytes):
            return raw.decode("ascii", errors="ignore").split()
        return str(raw).split()

    def _search_field(self, field: str, text: str) -> list[str]:
        """Sök i ett fält. Svenska tecken skickas som UTF-8, inte ASCII."""
        conn = self.connect()
        self._select()
        quoted = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
        try:
            status, data = conn.uid("search", None, field, quoted)
        except UnicodeEncodeError:
            # imaplib är kvar i ASCII-läge: skicka sökordet som literal.
            conn.literal = text.encode("utf-8")
            status, data = conn.uid("search", None, field)
        except imaplib.IMAP4.error:
            return []
        if status != "OK":
            return []
        return self._decode_uid_list(data)

    def search_mail(self, text: str, limit: int = 20) -> list[dict]:
        if not text.strip():
            raise AgentmejlError("Söktexten är tom.")
        # one.com matchar SUBJECT även när TEXT ger tomt svar.
        found = []
        seen = set()
        for field in ("SUBJECT", "TEXT", "FROM"):
            for uid in self._search_field(field, text):
                if uid not in seen:
                    seen.add(uid)
                    found.append(uid)
        found.sort(key=lambda uid: int(uid) if uid.isdigit() else 0)
        result = []
        for uid in reversed(found[-limit:]):
            raw = self._fetch_raw(uid, "HEADER.FIELDS (FROM TO SUBJECT DATE)")
            result.append(summarize_message(uid, parse_message(raw)))
        return result

    def get_attachments(self, uid: str, out_dir: str | Path = ATTACHMENT_DIR,
                        include_base64: bool = False) -> list[dict]:
        msg = parse_message(self._fetch_raw(uid, ""))
        attachments = list_attachments(msg)
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        result = []
        for att in attachments:
            filename = safe_filename(att["filename"])
            target = out / filename
            counter = 1
            while target.exists():
                target = out / f"{Path(filename).stem}-{counter}{Path(filename).suffix}"
                counter += 1
            target.write_bytes(att["_payload"])
            entry = {
                "index": att["index"],
                "filename": att["filename"],
                "content_type": att["content_type"],
                "size_bytes": att["size_bytes"],
                "saved_to": str(target),
            }
            if include_base64:
                entry["base64"] = base64.b64encode(att["_payload"]).decode("ascii")
            result.append(entry)
        return result

    def list_attachment_info(self, uid: str) -> list[dict]:
        """Lista bilagor med filnamn och storlek, utan att spara till disk."""
        msg = parse_message(self._fetch_raw(uid, ""))
        return [
            {k: v for k, v in att.items() if not k.startswith("_")}
            for att in list_attachments(msg)
        ]

    def get_attachment(self, uid: str, index: int) -> dict:
        """Hämta en bilaga som base64, utan att spara till disk."""
        msg = parse_message(self._fetch_raw(uid, ""))
        attachments = list_attachments(msg)
        if index < 0 or index >= len(attachments):
            raise AgentmejlError(f"Hittade ingen bilaga med index {index}.")
        att = attachments[index]
        return {
            "index": att["index"],
            "filename": att["filename"],
            "content_type": att["content_type"],
            "size_bytes": att["size_bytes"],
            "base64": base64.b64encode(att["_payload"]).decode("ascii"),
        }


# ---------------------------------------------------------------------------
# MCP-server över stdio (JSON-RPC, bara standardbibliotek)
# ---------------------------------------------------------------------------

MCP_TOOLS = [
    {
        "name": "list_new",
        "description": "Lista de senaste mejlen i inkorgen (avsändare, datum, ämne, uid). Skrivskyddat.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 10}},
        },
    },
    {
        "name": "read_mail",
        "description": "Läs ett helt mejl med uid från list_new/search_mail. Markerar inte som läst.",
        "inputSchema": {
            "type": "object",
            "properties": {"uid": {"type": "string"}},
            "required": ["uid"],
        },
    },
    {
        "name": "search_mail",
        "description": "Sök mejl som innehåller texten (ämne, avsändare eller innehåll).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["text"],
        },
    },
    {
        "name": "get_attachment",
        "description": "Spara alla bilagor (även inbäddade bilder) från ett mejl till bilagor-mappen och returnera sökvägarna.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "uid": {"type": "string"},
                "include_base64": {"type": "boolean", "default": False},
            },
            "required": ["uid"],
        },
    },
]


def mcp_call_tool(mailbox_factory, name: str, arguments: dict):
    with mailbox_factory() as box:
        if name == "list_new":
            return box.list_new(int(arguments.get("limit", 10)))
        if name == "read_mail":
            return box.read_mail(str(arguments["uid"]))
        if name == "search_mail":
            return box.search_mail(str(arguments["text"]), int(arguments.get("limit", 20)))
        if name == "get_attachment":
            return box.get_attachments(
                str(arguments["uid"]),
                include_base64=bool(arguments.get("include_base64", False)),
            )
    raise AgentmejlError(f"Okänt verktyg: {name}")


def handle_mcp_message(mailbox_factory, message: dict) -> dict | None:
    """Hantera ett JSON-RPC-meddelande. Returnerar svar eller None (notis)."""
    method = message.get("method", "")
    msg_id = message.get("id")
    params = message.get("params") or {}

    def result(value):
        return {"jsonrpc": "2.0", "id": msg_id, "result": value}

    def error(code, text):
        return {"jsonrpc": "2.0", "id": msg_id,
                "error": {"code": code, "message": text}}

    if method == "initialize":
        return result({
            "protocolVersion": params.get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agentmejl", "version": VERSION},
        })
    if method.startswith("notifications/"):
        return None
    if method == "ping":
        return result({})
    if method == "tools/list":
        return result({"tools": MCP_TOOLS})
    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            value = mcp_call_tool(mailbox_factory, name, arguments)
            return result({
                "content": [{"type": "text",
                             "text": json.dumps(value, ensure_ascii=False)}],
                "isError": False,
            })
        except AgentmejlError as exc:
            return result({
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            })
        except KeyError as exc:
            return error(-32602, f"Saknar argument: {exc}")
    if msg_id is None:
        return None
    return error(-32601, f"Okänd metod: {method}")


def run_mcp(config: Config, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    factory = lambda: Mailbox(config)  # noqa: E731
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle_mcp_message(factory, message)
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()


# ---------------------------------------------------------------------------
# HTTP-server på localhost (nyckelkrav, bara läsning)
# ---------------------------------------------------------------------------

def extract_bearer_token(header: str | None) -> str:
    """Plocka ut Bearer-nyckeln. Tom sträng om headern saknas eller är fel."""
    if not header:
        return ""
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


def api_key_matches(provided: str, expected: str) -> bool:
    """Jämför nycklar i konstant tid. Använd aldrig vanlig ==."""
    if not expected:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    )


def _parse_positive_int(raw: str | None, default: int, name: str) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise AgentmejlError(f"{name} måste vara ett heltal.")
    if value < 1:
        raise AgentmejlError(f"{name} måste vara minst 1.")
    return value


def _require_uid(uid: str) -> str:
    if not uid.isdigit():
        raise AgentmejlError("Ogiltigt uid.")
    return uid


def handle_http_get(mailbox_factory, path: str, query: dict) -> tuple[int, object]:
    """Hantera ett autentiserat GET-anrop. Returnerar (status, JSON-värde)."""
    parts = [p for p in path.split("/") if p]

    def q(name: str) -> str | None:
        values = query.get(name)
        if not values:
            return None
        return values[0]

    known = (
        parts == ["check"]
        or parts == ["list"]
        or (len(parts) == 2 and parts[0] == "read")
        or parts == ["search"]
        or (len(parts) == 2 and parts[0] == "attachments")
        or (len(parts) == 3 and parts[0] == "attachment")
    )
    if not known:
        return 404, {"error": "not_found"}

    with mailbox_factory() as box:
        if parts == ["check"]:
            return 200, box.check()
        if parts == ["list"]:
            limit = _parse_positive_int(q("limit"), 10, "limit")
            return 200, box.list_new(limit)
        if len(parts) == 2 and parts[0] == "read":
            return 200, box.read_mail(_require_uid(parts[1]))
        if parts == ["search"]:
            text = (q("q") or "").strip()
            if not text:
                raise AgentmejlError("Söktexten är tom.")
            limit = _parse_positive_int(q("limit"), 20, "limit")
            return 200, box.search_mail(text, limit)
        if len(parts) == 2 and parts[0] == "attachments":
            return 200, box.list_attachment_info(_require_uid(parts[1]))
        uid = _require_uid(parts[1])
        try:
            index = int(parts[2])
        except ValueError:
            raise AgentmejlError("Ogiltigt bilageindex.")
        return 200, box.get_attachment(uid, index)


def make_http_handler(api_key: str, mailbox_factory):
    """Bygg en request-handler som kräver Bearer-nyckel på varje anrop."""

    class AgentmejlHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Logga bara metod och sökväg — aldrig headers, nyckel eller lösenord.
            sys.stderr.write("%s %s\n" % (self.command, urlparse(self.path).path))

        def log_error(self, format, *args):
            return

        def _send_json(self, status: int, value) -> None:
            body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            provided = extract_bearer_token(self.headers.get("Authorization"))
            return api_key_matches(provided, api_key)

        def _dispatch(self) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            if self.command != "GET":
                self._send_json(405, {"error": "method_not_allowed"})
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            try:
                status, value = handle_http_get(mailbox_factory, path, query)
                self._send_json(status, value)
            except AgentmejlError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                # Logga typ och text, aldrig headers, nyckel eller lösenord.
                sys.stderr.write("HTTP 500 %s: %s\n" % (type(exc).__name__, exc))
                self._send_json(500, {"error": "internal_error"})

        def do_GET(self):
            self._dispatch()

        def do_POST(self):
            self._dispatch()

        def do_PUT(self):
            self._dispatch()

        def do_DELETE(self):
            self._dispatch()

        def do_PATCH(self):
            self._dispatch()

        def do_HEAD(self):
            self._dispatch()

    return AgentmejlHandler


def make_http_server(config: Config, mailbox_factory=None,
                     host: str = "127.0.0.1", port: int | None = None):
    """Skapa HTTP-servern. Vägrar starta om API-nyckeln saknas."""
    config.require_api_key()
    bind_port = config.http_port if port is None else port
    factory = mailbox_factory or (lambda: Mailbox(config))
    handler = make_http_handler(config.api_key, factory)
    try:
        return ThreadingHTTPServer((host, bind_port), handler)
    except OSError as exc:
        raise AgentmejlError(
            f"Kunde inte starta HTTP-servern på {host}:{bind_port} "
            f"({exc.__class__.__name__})."
        )


def run_http(config: Config, mailbox_factory=None) -> None:
    server = make_http_server(config, mailbox_factory=mailbox_factory)
    host, port = server.server_address[:2]
    print(f"agentmejl HTTP lyssnar på http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# ---------------------------------------------------------------------------
# Kommandorad
# ---------------------------------------------------------------------------

def print_result(value, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return
    if isinstance(value, list):
        if not value:
            print("(inget hittades)")
        for item in value:
            if "subject" in item:
                print(f"[{item['uid']}] {item['date']}\n"
                      f"  Från: {item['from']}\n  Ämne: {item['subject']}")
            elif "saved_to" in item:
                print(f"{item['filename']} ({item['size_bytes']} byte) -> {item['saved_to']}")
            else:
                print(item)
    elif isinstance(value, dict) and "body" in value:
        print(f"Från: {value['from']}\nTill: {value['to']}\n"
              f"Datum: {value['date']}\nÄmne: {value['subject']}\n")
        print(value["body"])
        if value.get("attachments"):
            print("\nBilagor:")
            for att in value["attachments"]:
                print(f"  - {att['filename']} ({att['size_bytes']} byte)")
    elif isinstance(value, dict):
        for key, val in value.items():
            print(f"{key}: {val}")
    else:
        print(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentmejl",
        description="Läs en IMAP-brevlåda skrivskyddat (v1: ingen sändning).",
    )
    parser.add_argument("--json", action="store_true",
                        help="skriv svaret som JSON (för agenten)")
    parser.add_argument("--env", default=None, help="sökväg till .env-fil")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="testa anslutning och inloggning")

    p_list = sub.add_parser("list", help="lista senaste mejlen")
    p_list.add_argument("--limit", type=int, default=10)

    p_read = sub.add_parser("read", help="läs ett mejl")
    p_read.add_argument("uid")

    p_search = sub.add_parser("search", help="sök mejl")
    p_search.add_argument("text", nargs="+")
    p_search.add_argument("--limit", type=int, default=20)

    p_att = sub.add_parser("attachments", help="spara bilagor från ett mejl")
    p_att.add_argument("uid")
    p_att.add_argument("--out", default=ATTACHMENT_DIR, help="mapp att spara i")

    sub.add_parser("mcp", help="kör som MCP-server över stdio")
    sub.add_parser("serve", help="kör HTTP-server på localhost (kräver API-nyckel)")

    args = parser.parse_args(argv)
    try:
        config = load_config(args.env)
        if args.command == "mcp":
            run_mcp(config)
            return 0
        if args.command == "serve":
            run_http(config)
            return 0
        with Mailbox(config) as box:
            if args.command == "check":
                value = box.check()
            elif args.command == "list":
                value = box.list_new(args.limit)
            elif args.command == "read":
                value = box.read_mail(args.uid)
            elif args.command == "search":
                value = box.search_mail(" ".join(args.text), args.limit)
            elif args.command == "attachments":
                value = box.get_attachments(args.uid, out_dir=args.out)
                if not value:
                    print("Mejlet har inga bilagor.")
                    return 0
            else:  # pragma: no cover
                parser.error(f"okänt kommando {args.command}")
        print_result(value, args.json)
        return 0
    except AgentmejlError as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

# agentmejl

En liten brygga mellan en AI-agent och vanlig mejl hos ett webbhotell
(one.com, Loopia och liknande). Programmet körs på din egen dator, pratar
IMAP och SMTP, och ger agenten enkla verktyg.

Det här kan agentmejl i dag:

- läsa, lista och söka mejl
- hämta bilagor och skicka eller spara utkast med bilagor
- skicka mejl när du själv har slagit på spärren
- spara utkast
- hantera flera brevlådor
- markera läst eller oläst
- lista mappar och läsa i valfri mapp
- flytta mejl
- lista, boka, ändra och ta bort kalenderhändelser och hitta
  lediga tider via CalDAV, när kalendern slagits på per brevlåda
- köra som MCP-server över stdio och över HTTP (`POST /mcp`),
  så Grok Bot, Claude och andra kan lägga till den som connector
- köra som HTTP-server med API-nyckel

Läsning hämtar mejl med `BODY.PEEK`, så list och read markerar inte
mejlen som lästa. Skickande kräver både API-nyckel och
`AGENTMEJL_ALLOW_SEND=true`. Standard är att skickande är avstängt.

Lösenordet ligger i en lokal `.env`-fil. Det lämnar aldrig datorn,
skrivs aldrig ut och ska aldrig hamna i GitHub.

## Vad du behöver

- Windows med PowerShell eller Kommandotolken
- Python 3.10 eller nyare. Inga extra paket — bara standardbiblioteket
- En mejladress med IMAP påslaget hos webbhotellet

Kolla att Python finns:

```powershell
python --version
```

Saknas det: installera från https://www.python.org/downloads/ och kryssa
i "Add python.exe to PATH".

## Installation på Windows

1. Klona repot och gå in i mappen:

```powershell
git clone https://github.com/hazzler78/agentmejl.git
cd agentmejl
```

2. Skapa `.env` från exemplet:

```powershell
copy .env.example .env
notepad .env
```

3. Fyll i adress och lösenord. Exempelvärdena i `.env.example` är påhittade.
   Byt `namn@example.com` mot din riktiga adress och
   `skriv-ditt-losenord-har` mot ditt lösenord.

En `.env` med bara `IMAP_USERNAME` och `IMAP_PASSWORD` fungerar som
brevlådan `default`. Flera brevlådor läggs in som block:

```env
MAILBOX_1_NAME=arbete
MAILBOX_1_HOST=imap.one.com
MAILBOX_1_USER=namn@example.com
MAILBOX_1_PASS=skriv-ditt-losenord-har
MAILBOX_2_NAME=privat
MAILBOX_2_HOST=imap.one.com
MAILBOX_2_USER=annan@example.com
MAILBOX_2_PASS=skriv-ditt-losenord-har
```

Ska någon annan person eller agent nå bara en av brevlådorna får den
brevlådan en egen nyckel. Den nyckeln når bara sin egen brevlåda —
anrop mot en annan brevlåda ger `403`, anrop utan brevlåda landar i
nyckelns egen, och `/mailboxes` listar bara den. Huvudnyckeln
`AGENTMEJL_API_KEY` når fortfarande allt, precis som förut:

```env
MAILBOX_2_API_KEY=en-egen-lang-slumpnyckel
# Valfritt: skickande för just den här brevlådan, överstyr den globala.
MAILBOX_2_ALLOW_SEND=false
```

Ska en person nå flera brevlådor, till exempel sin egen och några
gemensamma, får personen en `ACCESS`-nyckel. Första namnet i
`MAILBOXES` är standard när anropet inte anger `mailbox`:

```env
ACCESS_1_NAME=kollega
ACCESS_1_KEY=en-egen-lang-slumpnyckel
ACCESS_1_MAILBOXES=kollega,gemensam,info
```

För one.com är IMAP `imap.one.com:993` och SMTP `send.one.com:465`.

### Kalender

Vill du att agenten ska kunna boka i din kalender? Slå på kalendern
för brevlådan i `.env`:

```env
MAILBOX_1_CALENDAR=true
```

Det är allt som behövs hos one.com: agentmejl använder samma
användarnamn och lösenord som mejlen mot `caldav.one.com` (one.com:s
egen CalDAV-server) och hittar kalendern automatiskt. Lösenordet
ligger kvar i din lokala `.env` och lämnar aldrig datorn. En
brevlådenyckel når bara sin egen brevlådas kalender — `403` på andra,
precis som för mejlen — och huvudnyckeln når alla.

Testa anslutningen:

```powershell
python agentmejl.py --mailbox arbete calendar-check
python agentmejl.py --mailbox arbete calendar-list --days 7
```

Hittar den automatiska upptäckten ingen kalender: logga in i
webmailen, öppna kalenderinställningarna, kopiera kalenderns
CalDAV-URL ("Visa CalDAV-URL") och lägg in den som
`MAILBOX_1_CALENDAR_URL` i `.env`. För andra webbhotell går servern
att ställa in med `MAILBOX_1_CALDAV_URL`. Har du bara en brevlåda
heter raderna `CALENDAR=true`, `CALDAV_URL` och `CALENDAR_URL`.

Tider anges i ISO 8601. Utan tidszon tolkas de som
Europe/Stockholm, och svaren ges i Europe/Stockholm.
Återkommande händelser expanderas till förekomster i intervallet,
med samma väggklocka över sommartidsbyten. Deltagare skrivs in i
händelsen och får dessutom en riktig inbjudan via mejl från
brevlådans adress (kalenderinbjudan med samma UID, så mottagarens
kalenderprogram visar Tacka ja/nej) — vid bokning och när
deltagarna ändras; vid borttagning skickas en avbokning.
Inbjudningar går genom samma sändspärr som vanlig mejl
(`AGENTMEJL_ALLOW_SEND`/`MAILBOX_N_ALLOW_SEND`): är skickande
avstängt skapas händelsen ändå, och svaret säger att ingen
inbjudan skickades.

4. Skapa en API-nyckel och lägg in den som `AGENTMEJL_API_KEY`:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

5. Testa anslutningen:

```powershell
python agentmejl.py check
```

## Kommandon

```powershell
python agentmejl.py list --limit 10
python agentmejl.py read 123
python agentmejl.py search Björn
python agentmejl.py attachments 123
python agentmejl.py mailboxes
python agentmejl.py --mailbox privat list
python agentmejl.py --json list
```

Utan `--mailbox` används den första brevlådan. Bilagor sparas i mappen
`bilagor`. Inbäddade bilder räknas också som bilagor.

## MCP

Samma verktyg nås på två sätt: över stdio för en agent på samma dator,
och över HTTP (Streamable HTTP) för agenter i molnet.

MCP-verktygen är `check_mailbox`, `list_mail`, `read_mail`,
`search_mail`, `list_folders` och `list_attachments` (skrivskyddade)
samt `save_draft`, `send_mail`, `mark_mail` och `move_mail`.
Kalenderverktygen är `check_calendar`, `list_events` och
`free_slots` (skrivskyddade) samt `create_event`, `update_event`
och `delete_event`. De arbetar i brevlådans egen kalender hos
webbhotellet och kräver att kalendern är påslagen i `.env`. Varje
verktyg tar en valfri `mailbox`-parameter. Läsning markerar aldrig mejl
som lästa. `send_mail` kräver samma spärrar som HTTP-API:t
(`AGENTMEJL_ALLOW_SEND` eller `MAILBOX_N_ALLOW_SEND`, högst 20 mejl per
timme och brevlåda) och ska bara användas när ägaren godkänt den exakta
texten — annars `save_draft`.

### MCP över stdio

```powershell
python agentmejl.py mcp
```

### MCP över HTTP: Grok Bot, Claude och andra connectors

Starta servern och öppna en tunnel, som i HTTP-avsnittet nedan.
Connector-adressen är då `https://<din-tunnel>/mcp`, och nyckeln går
som header: `Authorization: Bearer <nyckel>`. Nyckelns räckvidd gäller
exakt som för HTTP-API:t: huvudnyckeln når alla brevlådor, en
`MAILBOX_N_API_KEY` når bara sin egen brevlåda och nekas på andra.
En `ACCESS_N_KEY` når de brevlådor som står i `ACCESS_N_MAILBOXES`.
Ge aldrig huvudnyckeln till någon annans agent.

**Grok Bot:** öppna **Connect apps**, välj **Add a custom connector**,
sätt typ **Remote HTTPS**, namn `agentmejl`, Server URL
`https://<din-tunnel>/mcp` och lägg till headern `Authorization` med
värdet `Bearer <nyckel>`. Spara med **Add plugin**. Du kan också be
din Bot lägga till servern i chatten — nyckeln ska då in i det säkra
nyckelkortet, aldrig som vanlig chatttext.

**Claude Code:**

```powershell
claude mcp add --transport http agentmejl https://<din-tunnel>/mcp --header "Authorization: Bearer <nyckel>"
```

Claudes connector-katalog (claude.ai) kräver OAuth för tjänster som
agerar på ett konto, så dit kommer agentmejl först med en molnversion.
Fram till dess är det custom connector med nyckel som gäller där
klienten stöder headers, som Grok Bot och Claude Code.

En `server.json` för den officiella MCP Registryn ligger i repot. Den
är inte publicerad än, och adressen i den är en platshållare
(`example.com`): varje installation har sin egen tunneladress, så byt
ut den mot din egen innan du publicerar eller delar den.

## HTTP-server med nyckel

```powershell
python agentmejl.py serve
```

Servern lyssnar bara på `127.0.0.1`. Varje anrop måste ha
`Authorization: Bearer <nyckel>`. Fel eller saknad nyckel ger `401`.

Om agenten sitter på en annan dator kan du öppna en tunnel, till exempel:

```powershell
ngrok http 8765
```

Alla endpoints svarar JSON. `?mailbox=<namn>` väljer brevlåda.
`?folder=<namn>` väljer mapp. Standardmappen är `INBOX`.

```text
GET  /mailboxes
GET  /folders
GET  /check
GET  /list?limit=10
GET  /read/<uid>
GET  /search?q=text
GET  /attachments/<uid>
GET  /attachment/<uid>/<index>
POST /send
POST /draft
POST /mark
POST /move
GET  /calendar/check
GET  /calendar/events?start=2026-12-29T00:00:00&end=2026-12-30T00:00:00
GET  /calendar/free?start=...&end=...&duration_minutes=30
POST /calendar/events            {"mailbox": "arbete", "title": "Möte", "start": "2026-12-29T11:00:00", "end": "2026-12-29T12:00:00"}
POST /calendar/events/update     {"mailbox": "arbete", "uid": "...", "start": "...", "end": "..."}
POST /calendar/events/delete     {"mailbox": "arbete", "uid": "..."}
POST /mcp   (MCP över Streamable HTTP, se MCP-avsnittet)
```

`/mailboxes` listar namn och adresser, aldrig lösenord.
`/folders` listar mapparna. List- och read-svar innehåller `seen`.
`/attachments/<uid>` listar filnamn och storlek. `/attachment/<uid>/<index>`
returnerar en bilaga som base64.

Skicka eller spara utkast:

```json
{"mailbox": "arbete", "to": "kund@example.com", "subject": "Hej", "text": "Brödtext", "reply_to_uid": "43", "attachments": [{"filename": "rapport.txt", "content_base64": "..."}]}
```

Bilagor får vara högst 10 MB totalt, annars `413`. Filnamn saneras.
Vid svar sätts `In-Reply-To` och `References`, och ämnet får `Re:` om
det saknas. `reply_to_uid` accepteras som sträng eller heltal. Saknar
originalet giltigt `Message-ID`, eller finns inte uid, blir svaret ett
tydligt `4xx`-fel innan något skickas — aldrig `500`, aldrig otrådat i
tysthet, så ett omförsök aldrig kan dubbelskicka. `/draft` sparar i
Drafts. `/send` skickar via SMTP och sparar en kopia i Sent.

```json
POST /mark   {"mailbox": "arbete", "uid": "43", "seen": true}
POST /move   {"mailbox": "arbete", "uid": "43", "folder": "Arkiv"}
```

`/send` kräver `AGENTMEJL_ALLOW_SEND=true`, eller
`MAILBOX_N_ALLOW_SEND=true` för just den brevlådan (den överstyr den
globala). Annars blir svaret `403`.
Högst 20 skickade mejl per timme och brevlåda; över det `429`.

```powershell
curl.exe -H "Authorization: Bearer DIN_NYCKEL" http://127.0.0.1:8765/list?limit=10
```

## Säkerhet

- Lösenord och API-nyckel finns bara i lokal `.env`
- Skickande kräver godkännande via `AGENTMEJL_ALLOW_SEND=true`
- HTTP och MCP kräver nyckel på varje anrop; MCP-verktygen har
  samma räckvidd och skickespärrar som HTTP-API:t
- En nyckel per person/agent: `MAILBOX_N_API_KEY` når bara sin egen
  brevlåda; `ACCESS_N_KEY` kan nå flera namngivna brevlådor. Båda går
  att stänga av utan att röra andra
- Se [SECURITY.md](SECURITY.md)

## Tester

```powershell
python -m unittest discover -s tests -v
```

Testerna kör mot fejkad IMAP, SMTP och CalDAV och behöver varken
nätverk eller lösenord.

## Licens

MIT. Se [LICENSE](LICENSE).

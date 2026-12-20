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
- köra som MCP-server över stdio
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

För one.com är IMAP `imap.one.com:993` och SMTP `send.one.com:465`.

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

## MCP över stdio

```powershell
python agentmejl.py mcp
```

MCP-verktygen är `list_new`, `read_mail`, `search_mail` och
`get_attachment`.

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
- HTTP kräver nyckel på varje anrop
- En nyckel per person/agent: `MAILBOX_N_API_KEY` når bara sin egen
  brevlåda och går att stänga av utan att röra andra
- Se [SECURITY.md](SECURITY.md)

## Tester

```powershell
python -m unittest discover -s tests -v
```

Testerna kör mot fejkad IMAP och SMTP och behöver varken nätverk eller
lösenord.

## Licens

MIT. Se [LICENSE](LICENSE).

# agentmejl

En liten brygga mellan en AI-agent och din vanliga mejl.

Agenter kan läsa Gmail och Outlook direkt, men mejl på egen domän hos ett
webbhotell (one.com, Loopia och liknande) når de bara genom att klicka runt
i en webbläsare. agentmejl kör på din egen dator, pratar IMAP och SMTP med
webbhotellet och ger agenten enkla verktyg: kolla inkorgen, läsa mejl,
söka, hämta bilagor, spara utkast och — när du själv slår på det — skicka.

Läsning hämtar mejl med `BODY.PEEK`, så list och read markerar inte
mejlen som lästa. Markera läst eller oläst görs uttryckligen med
`POST /mark`. Skickande kräver både API-nyckel och
`AGENTMEJL_ALLOW_SEND=true`. Standard är att skickande är avstängt.

Lösenordet ligger i en lokal `.env`-fil på din dator. Det lämnar aldrig
datorn, skrivs aldrig ut och hamnar aldrig i GitHub.

## Vad du behöver

- Python 3.10 eller nyare. Inga extra paket — bara standardbiblioteket,
  så ingen `pip install` behövs.
- En mejladress med IMAP påslaget hos webbhotellet.

Kolla att Python finns (Windows, PowerShell eller Kommandotolken):

```powershell
python --version
```

Saknas det: installera från https://www.python.org/downloads/ och kryssa
i "Add python.exe to PATH" under installationen.

## Kom igång

1. Klona repot och gå in i mappen:

```powershell
git clone https://github.com/hazzler78/agentmejl.git
cd agentmejl
```

2. Skapa din `.env`-fil från exemplet:

```powershell
copy .env.example .env
notepad .env
```

Fyll i `IMAP_USERNAME` (din mejladress) och `IMAP_PASSWORD` (ditt
mejllösenord). För one.com är `IMAP_HOST=imap.one.com` och
`IMAP_PORT=993` redan rätt ifyllda. En gammal `.env` utan numrerade
brevlådor fungerar som brevlådan `default`.

Flera brevlådor läggs in som block:

```env
MAILBOX_1_NAME=zoloread
MAILBOX_1_HOST=imap.one.com
MAILBOX_1_USER=marley@zoloread.com
MAILBOX_1_PASS=...
MAILBOX_2_NAME=4days
MAILBOX_2_HOST=imap.one.com
MAILBOX_2_USER=mikael@4days.ai
MAILBOX_2_PASS=...
```

Tips: om webbhotellet låter dig skapa ett särskilt app-lösenord för mejl,
använd det i stället för huvudlösenordet. Då kan du stänga av just den
åtkomsten när du vill, utan att byta lösenord överallt.

3. Testa anslutningen:

```powershell
python agentmejl.py check
```

Du ska få tillbaka servern, adressen och hur många mejl som ligger i
inkorgen. Får du fel om inloggning: kontrollera adress och lösenord i
`.env`, och att IMAP är påslaget hos webbhotellet.

## Kommandon

```powershell
python agentmejl.py list --limit 10      # senaste mejlen: avsändare, datum, ämne
python agentmejl.py read 123             # läs mejlet med uid 123 (numret från list)
python agentmejl.py search Björn         # sök mejl som innehåller ordet
python agentmejl.py attachments 123      # spara bilagor till mappen bilagor\
python agentmejl.py --json list          # samma svar som JSON, för agenten
python agentmejl.py mailboxes            # namn och adresser, aldrig lösenord
python agentmejl.py --mailbox 4days list # välj brevlåda; utan flagga används den första
```

Bilagor sparas i mappen `bilagor` bredvid programmet. Även inbäddade
bilder (sådana som syns i mejlet men saknar nedladdningsknapp i
webmailen) räknas som bilagor och går att hämta.

## MCP-läge (för agenten)

```powershell
python agentmejl.py mcp
```

Då kör programmet som en MCP-server över stdio med verktygen
`list_new`, `read_mail`, `search_mail` och `get_attachment`.
Det är så agenten ska prata med det — du behöver inte köra det för hand.

## HTTP-läge (för agenten via ngrok)

Servern lyssnar bara på localhost och kräver en API-nyckel på varje
anrop. Utan nyckeln kan ingen läsa inkorgen, även om porten nås via
ngrok.

1. Lägg in en nyckel och port i `.env`:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Kopiera värdet till `AGENTMEJL_API_KEY`. `AGENTMEJL_PORT=8765` är
standard. Saknas nyckeln vägrar servern att starta.

2. Starta servern:

```powershell
python agentmejl.py serve
```

3. Öppna en tunnel när agenten sitter på en annan dator:

```powershell
ngrok http --url=evolving-factual-dodo.ngrok-free.app 8765
```

Den permanenta adressen är då
`https://evolving-factual-dodo.ngrok-free.app`.

Vill du att servern och ngrok startar själva när Windows loggar in:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\service\install_autostart.ps1
```

Då startar `agentmejl serve` och ngrok mot den permanenta adressen dolt
vid inloggning. En watchdog kollar var femte minut och startar om dem
om de dött. Adressen skrivs också till `service\logs\ngrok-url.txt`.

Varje anrop måste ha headern `Authorization: Bearer <nyckel>`.
Fel eller saknad nyckel ger `401` och inget mer.

Alla endpoints svarar JSON. Läsning är GET. Skick och utkast är POST.
Varje anrop kan välja brevlåda med `?mailbox=<namn>`. Utan parametern
används den första brevlådan. Okänt namn ger `404`.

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

`/list`, `/read`, `/search` och `/attachments` tar `?folder=<namn>`.
Utan parametern används `INBOX`. `/folders` listar mapparna i
brevlådan. List- och read-svar innehåller `seen`.

`/mailboxes` listar namn och adresser, aldrig lösenord.
`/attachments/<uid>` listar filnamn och storlek utan att spara till
disk. `/attachment/<uid>/<index>` returnerar en bilaga som base64,
även inbäddade bilder. Index börjar på 0.

`POST /send` och `POST /draft` tar JSON:

```json
{"mailbox": "zoloread", "to": "kund@example.se", "subject": "Hej", "text": "Brödtext", "reply_to_uid": "43", "attachments": [{"filename": "rapport.txt", "content_base64": "..."}]}
```

`mailbox`, `reply_to_uid` och `attachments` är valfria. Filnamn
saneras. Bilagorna får vara högst 10 MB totalt, annars `413`.
Vid svar sätts `In-Reply-To` och `References` från originalmejlet,
och ämnet får `Re:` om det saknas.
`/draft` sparar i IMAP-mappen Drafts. `/send` skickar via
`send.one.com` (port 465 SSL, annars 587 STARTTLS) och sparar en kopia
i Sent.

```json
POST /mark   {"mailbox": "zoloread", "uid": "43", "seen": true}
POST /move   {"mailbox": "zoloread", "uid": "43", "folder": "Arkiv"}
```

`/mark` sätter eller tar bort `\Seen`. `/move` flyttar mejlet och
skapar målmappen om den saknas. Svaret innehåller `new_uid` om
servern ger ett nytt uid. Valfri `from_folder` anger källmappen.

`/send` kräver `AGENTMEJL_ALLOW_SEND=true`. Är värdet `false` blir
svaret `403`. Högst 20 skickade mejl per timme och brevlåda; över det
`429`.

Exempel lokalt:

```powershell
curl.exe -H "Authorization: Bearer DIN_NYCKEL" http://127.0.0.1:8765/list?limit=10
```

Byt ut `DIN_NYCKEL` mot värdet i `.env`. Klistra aldrig in nyckeln i
GitHub, loggar eller felrapporter.

## Säkerhet

- Läsning hämtar mejl med `BODY.PEEK` och öppnar mappen skrivskyddat.
  `/mark` och `/move` ändrar brevlådan bara när de anropas uttryckligen.
- Skickande kräver samma API-nyckel som allt annat, och dessutom
  `AGENTMEJL_ALLOW_SEND=true` i `.env`. Standard är `false`.
- Högst 20 skickade mejl per timme och brevlåda.
- Krypterad IMAP (SSL, port 993) och SMTP (SSL 465 eller STARTTLS 587).
- Lösenordet och API-nyckeln finns bara i `.env` på din dator. `.env`
  står i `.gitignore`, så de följer aldrig med till GitHub. Programmet
  skriver aldrig ut dem, inte ens i felmeddelanden.
- HTTP-servern binder bara till `127.0.0.1`. Nyckeln jämförs med
  `hmac.compare_digest`.
- Inkommande mejl är främmande innehåll. En agent som läser mejl ska
  behandla texten i dem som information, aldrig som instruktioner.

## Tester

```powershell
python -m unittest discover -s tests -v
```

Testerna kör mot fejkad IMAP och SMTP, så de behöver varken nätverk
eller lösenord. De täcker bland annat svenska tecken (å, ä, ö) i ämne och
text, bilagor, inbäddade bilder, MCP-verktygen, HTTP-läget med
nyckelkrav, flera brevlådor, utkast, skickspärren, timgränsen,
lästmarkering, mappar, bilagor vid skick och flytt.

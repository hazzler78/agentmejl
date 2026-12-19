# agentmejl

En liten brygga mellan en AI-agent och din vanliga mejl.

Agenter kan läsa Gmail och Outlook direkt, men mejl på egen domän hos ett
webbhotell (one.com, Loopia och liknande) når de bara genom att klicka runt
i en webbläsare. agentmejl kör på din egen dator, pratar IMAP med
webbhotellet och ger agenten enkla verktyg: kolla inkorgen, läsa mejl,
söka och hämta bilagor.

**Version 1 är bara läsning.** Programmet kan inte skicka, radera eller
markera mejl som lästa. Det öppnar brevlådan skrivskyddat och hämtar
mejl med `BODY.PEEK`, så ingenting ändras i brevlådan.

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
`IMAP_PORT=993` redan rätt ifyllda.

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
ngrok http 8765
```

Varje anrop måste ha headern `Authorization: Bearer <nyckel>`.
Fel eller saknad nyckel ger `401` och inget mer.

Alla endpoints är GET och svarar JSON:

```text
GET /check
GET /list?limit=10
GET /read/<uid>
GET /search?q=text
GET /attachments/<uid>
GET /attachment/<uid>/<index>
```

`/attachments/<uid>` listar filnamn och storlek utan att spara till
disk. `/attachment/<uid>/<index>` returnerar en bilaga som base64,
även inbäddade bilder. Index börjar på 0.

Exempel lokalt:

```powershell
curl.exe -H "Authorization: Bearer DIN_NYCKEL" http://127.0.0.1:8765/list?limit=10
```

Byt ut `DIN_NYCKEL` mot värdet i `.env`. Klistra aldrig in nyckeln i
GitHub, loggar eller felrapporter.

## Säkerhet

- Bara läsning i v1: inget skickande, ingen radering, ingen
  läsmarkering. Brevlådan öppnas skrivskyddat (`readonly`) och mejl
  hämtas med `BODY.PEEK`. HTTP-läget har inga endpoints som ändrar
  något i brevlådan.
- Bara krypterad anslutning (SSL, port 993).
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

Testerna kör mot en fejkad IMAP-anslutning, så de behöver varken nätverk
eller lösenord. De täcker bland annat svenska tecken (å, ä, ö) i ämne och
text, bilagor, inbäddade bilder, MCP-verktygen och HTTP-läget med
nyckelkrav.

## Nästa steg (inte byggt än)

- Skickande via SMTP, alltid med människans godkännande av exakt text
  före sändning.
- Flera brevlådor.

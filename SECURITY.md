# Säkerhet

## Lösenord stannar lokalt

IMAP- och SMTP-lösenord samt API-nyckeln ligger bara i en lokal `.env`-fil
på din dator. `.env` ska inte checkas in. Programmet skriver aldrig ut
lösenord eller nyckel i svar, loggar eller felmeddelanden.

## En nyckel per person eller agent

`AGENTMEJL_API_KEY` är huvudnyckeln och når alla brevlådor. Dela aldrig
ut den till någon annan. Ska en annan person eller agent nå en enda
brevlåda får den brevlådan en egen nyckel, `MAILBOX_N_API_KEY`. Den
nyckeln når bara sin egen brevlåda: anrop mot en annan brevlåda ger
`403`, anrop utan brevlåda landar i nyckelns egen, och `/mailboxes`
listar bara den. Ska personen nå flera brevlådor används `ACCESS_N_KEY`
med `ACCESS_N_MAILBOXES`. Den nyckeln når bara de namngivna lådorna.
Nyckeln går att stänga av genom att ta bort raden ur `.env` och starta
om servern, utan att någon annans nyckel påverkas. Varje nyckel ska
vara unik; servern vägrar starta om samma nyckel används på två
ställen. Nycklar jämförs i konstant tid och skrivs aldrig ut i svar
eller loggar.

## MCP har samma spärrar som HTTP

MCP över HTTP (`POST /mcp`) kräver samma Bearer-nyckel som HTTP-API:t,
och nyckelns räckvidd gäller på samma sätt: en brevlådenyckel når bara
sin egen brevlåda, en ACCESS-nyckel når bara de namngivna lådorna,
även via MCP-verktygen. `send_mail` kräver samma
skickespärr och timgräns som `/send`. Verktygsbeskrivningen säger att
ägaren ska godkänna den exakta texten först, men det är en instruktion
till agenten, inte en teknisk spärr — den tekniska spärren är
`AGENTMEJL_ALLOW_SEND` / `MAILBOX_N_ALLOW_SEND`. Dela aldrig ut
huvudnyckeln till en connector som någon annan styr; ge den agenten en
egen brevlådenyckel. MCP över stdio har ingen nyckel: den processen
körs av ägaren själv på den egna datorn.

## Skickande kräver godkännande

Läsning är standard. Skickande kräver både giltig API-nyckel och
`AGENTMEJL_ALLOW_SEND=true` i `.env`. Standardvärdet är `false`.
`MAILBOX_N_ALLOW_SEND=true/false` kan överstyra den globala spärren för
just den brevlådan. Ägaren slår på skickande manuellt. Högst 20 mejl
per timme och brevlåda.

## Rapportera säkerhetsproblem

Öppna inte en publik issue med lösenord, nycklar eller mejlinnehåll.
Rapportera privat via GitHub Security Advisories på det här repot,
eller kontakta repoägaren direkt. Beskriv problemet, hur det kan
återskapas och vilken version du körde.

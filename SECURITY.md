# Säkerhet

## Lösenord stannar lokalt

IMAP- och SMTP-lösenord samt API-nyckeln ligger bara i en lokal `.env`-fil
på din dator. `.env` ska inte checkas in. Programmet skriver aldrig ut
lösenord eller nyckel i svar, loggar eller felmeddelanden.

## Skickande kräver godkännande

Läsning är standard. Skickande kräver både giltig API-nyckel och
`AGENTMEJL_ALLOW_SEND=true` i `.env`. Standardvärdet är `false`.
Ägaren slår på skickande manuellt. Högst 20 mejl per timme och brevlåda.

## Rapportera säkerhetsproblem

Öppna inte en publik issue med lösenord, nycklar eller mejlinnehåll.
Rapportera privat via GitHub Security Advisories på det här repot,
eller kontakta repoägaren direkt. Beskriv problemet, hur det kan
återskapas och vilken version du körde.

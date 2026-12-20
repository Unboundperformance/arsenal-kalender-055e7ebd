# Arsenal biljett-kalender

Privat påminnelsekalender om Arsenals lottningar (ballots), Ticket Exchange och bortaförsäljning för herrlaget.
Läser Arsenals offentliga sidor "Ticket Information" (via arsenal.com/sitemap.xml) var 30:e minut med GitHub Actions
och publicerar `kalender/arsenal-biljetter.ics` med GitHub Pages. Loggar aldrig in, anmäler aldrig och köper ingenting.

**Prenumerera** (iCloud, så syns den i mobilen): Kalender → Arkiv → Ny kalenderprenumeration → adressen till
`kalender/arsenal-biljetter.ics` på GitHub Pages. Plats iCloud, uppdatera varje kvart, avmarkera "Ta bort påminnelser".

**Ställ in** överst i `arsenal_biljetter.py`: `BORTAPOANG` (höj när du får poäng), `MEDLEMSNIVA`, `MEDLEM_SEDAN`.
**Se listan lokalt:** `python3 arsenal_biljetter.py --lista`
**Kör direkt:** Actions → Uppdatera kalendern → Run workflow.

Om Arsenal ändrar sidornas format kan tolkningen sluta fungera — jämför `--lista` med sidan på arsenal.com.
GitHub stänger av schemalagda körningar om repot står helt stilla i 60 dagar; då räcker det att trycka "Enable workflow".

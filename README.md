# gamma-seed

**English summary.** Daily dealer-gamma levels for TradingView: gamma flip, call and put walls, strike shelf, max pain and expected move for DAX, FTSE 100, Nasdaq 100, Dow, S&P 500 and gold, computed from options open interest and written into a Pine v6 indicator with the day's levels baked in. For the DAX the input is real ODAX index options from the public Eurex statistics API (settlement and open interest per strike, no account needed); for the US markets ETF proxies are used (QQQ, DIA, GLD). Three layers are kept apart so that same-day 0DTE gamma does not swamp the structural map: structure (7 to 45 DTE), near (0 to 5 DTE) and intraday 0DTE volume. Everything else in this README is in German; the method and its limits are documented in English in the open research studies at https://kruegeralgorithms.com/en/research (see the dealer-gamma study). Not a trade signal, a context layer.

---

# Gamma-Seed v3 — Tägliche Gamma-Level für TradingView (DAX / FTSE / NQ / DOW / GOLD / SPX)

Berechnet täglich **Gamma-Flip, Call/Put-Walls, Strike-Regal, Max Pain, Expected
Move** aus echten Options-Daten und generiert den TradingView-Indikator
`GammaLevels_auto.pine` mit eingebrannten Tages-Leveln.

Datenquellen:
- **US** (NQ/DOW/GOLD): yfinance-ETF-Proxies QQQ→NQ, DIA→DOW, GLD→GOLD
- **DAX**: echte **ODAX-Indexoptionen** direkt von der öffentlichen
  Eurex-Statistik-API (Settlement + Open Interest je Strike, gratis, kein
  Account) — IV wird je Strike aus dem Settlement-Preis invertiert.
  Kein ETF-Umweg, Strikes = Indexpunkte.
- **FTSE 100** (seit 2026-10-30): **ICE-ESX-Indexoptionen** aus dem
  Tagesbericht des ICE Report Center (`ice.com/report/166`, ICE Futures Europe
  > Options, Produkt ESX, PDF). Der Download bleibt Handarbeit (Disclaimer +
  Captcha, wird bewusst nicht automatisiert). OI je Strike steht nur in der
  Fassung, die am nächsten Handelstag geladen wird; die Abendfassung (~22:00)
  hat OI 0 und wird übersprungen. Parser: `pine-scripts/ice_esx/ice_esx_to_tv.py`
  (Summen-Anker OI je Strike = Report-Totals), Forward je Verfall aus
  Put-Call-Parität, IV je Strike per Black-76 aus dem Settle des OTM-Beins,
  mult 10. **ICE-Bedingungen verbieten die Weitergabe: FTSE-Level nur privat,
  `GammaLevels_auto.pine` mit FTSE-Werten nie veröffentlichen.**

## Neu in v3 (2026-07-12)

- **Vanna- & Charm-Strike-Linien** (violett/aqua, gepunktet) + **FLOW-Zeile im
  Label**: Gesamt-Vanna/-Charm in $Mio mit Lesart (Vol-runter=Kauf bzw.
  Zeit=Kauf-Stütze/Verkauf-Druck) und dominantem Strike. Gleiche
  Dealer-Vorzeichen-Konvention wie GEX. **Unvalidiert — reiner Modellschätzer,
  Kontext-Schicht, kein Trade-Signal.**
- **VIX-Regime im Label** (`CBOE:VIX`, gestriger Daily-Close = kein Repaint):
  Tertile über 250 Handelstage + Richtung → Tilt-Text
  (hoch/steigend = Entscheidungstag, niedrig/fallend = Chop). Kontext, kein Signal.
- **Template komplett ASCII**: `clip <` in den .bat-Ritualen kopiert ANSI —
  Nicht-ASCII-Zeichen (—, ±) kamen als Zeichensalat in TradingView an. Das
  Template darf nie wieder Nicht-ASCII enthalten.

## Das Drei-Schichten-Modell (Kern von v2, 2026-06-11)

Das alte v1 mischte alle Laufzeiten (0–60 Tage) in eine Karte. Folge: Das
explodierende Gamma der **heute auslaufenden** Optionen („0DTE-Schreihals")
dominierte alles — die Walls klebten am Spot, das Regime-Label war Rauschen,
und die Karte zerfiel im Tagesverlauf von selbst. v2 trennt drei Schichten:

| Schicht | Laufzeiten | Daten | Im Chart | Halbwertszeit |
|---|---|---|---|---|
| **STRUKTUR** | 7–45 DTE | Über-Nacht-OI | dicke Linien (Flip gelb, CW rot, PW grün) + Regal (gestrichelt) | Tage |
| **NAH** | 0–5 DTE | Über-Nacht-OI | gepunktet (orange/türkis, 0DTE-Flip optional) | bis ~Mittag der US-Session |
| **0DTE-VOLUMEN** | 0–1 DTE | **heutiges** per-Strike-Volumen | ersetzt nachmittags die gepunkteten Walls | Rest des Tages |

Die Struktur-Karte ist methodisch identisch zur KasseRL-QC-Historie
(7–45 DTE, T = Handelstage/252) → Live-Level und künftige Agent-Features
sprechen dieselbe Sprache.

## Tägliche Rituale

```bash
# EINFACHSTER WEG: Doppelklick auf die nummerierten .bat-Dateien im Ordner.
# Jede .bat laesst den Lauf laufen und legt den Pine-Code automatisch in die
# ZWISCHENABLAGE -> im TradingView-Pine-Editor nur noch Strg+A, Strg+V, Save.

# 1) 1_gamma_morgen_eu.bat      ~08:30 Berlin (VOR DAX-Open 09:00)
python build_seed.py --eu
#    -> DAX frisch (Eurex-EOD von gestern) + FTSE frisch (neuestes brauchbares
#       ESX*.pdf aus ~/Downloads, "Claude to-do" oder data/ice/).
#       ICE traegt das OI erst gegen Mittag des Folgetags ein -> vor 13:00
#       (ICE_OI_READY_HOUR) gilt der Bericht vom VORLETZTEN Handelstag als
#       aktuell, danach der vom letzten. Fehlt er: ice.com/report/166 oeffnet
#       sich, Anweisung steht im Log (ESX, Datum, PDF), der Lauf beobachtet
#       ~/Downloads bis ICE_WAIT_MIN (10 min) auf ein neues PDF und laeuft dann
#       weiter. Timeout -> FTSE bleibt auf dem letzten Stand, "!!"-Block im Log.
#       --no-wait oder GAMMA_NO_WAIT=1: kein Browser, kein Warten (Tests).
#       US-Linien bleiben Vortags-Stand. Check: "[eurex] ... Stand YYYYMMDD"
#       muss den VORTAG zeigen. Pine einfuegen, EU-Karte einfrieren.

# 2) 2_gamma_mittag_voll.bat    ~14:00 Berlin (nach US-OI-Update ~12:30, VOR US-Open)
python build_seed.py
#    -> rechnet NUR die US-Maerkte neu (NQ/DOW/GOLD/SPX). DAX + FTSE werden
#       seit 2026-10-30 nicht neu gerechnet, sondern byte-gleich aus dem
#       Morgenlauf uebernommen (Label: "US run | US today | DAX today | FTSE ...").
#    -> Pine einfuegen. Level fuer den Tag EINGEFROREN.

# 3) 3_gamma_0dte_update.bat    optional ~16:45 Berlin (nach der 1. US-Stunde)
python build_seed.py --intraday
#    -> NUR die gepunkteten 0DTE-Walls aus dem HEUTIGEN US-Volumen.
#       Struktur + DAX/FTSE unangetastet. Label zeigt "+0DTE volume update".

# Layout-Aenderung ohne Neuberechnung (eingefrorene Level behalten):
python regen_pine.py
```

**Eiserne Regeln:**
- **Nie nach 15:30 Berlin voll neu rechnen.** Ab US-Open werden Spot/IV live —
  eine Neuberechnung gewichtet das gestrige OI dem Preis hinterher
  („preispoliert"/Repainting) und ist als Referenz wertlos. Zwischen ~12:30
  und 15:29 liefert der Build übrigens identische Zahlen (Inputs ändern sich
  in dem Fenster nicht) — 14:00 gibt nur Puffer + frische Karte fürs
  Gold-14:15-Setup.
- Die Pine-Konstanten ändern sich **nie von selbst** — jede Level-Änderung am
  Chart kommt von einem neuen Einfügen. Live ist nur die Einfärbung
  (Regime-Hintergrund, Label) — sie vergleicht den Kurs mit den festen Linien.

## Lese-Spickzettel

- **Spot unter Struktur-Flip = Short-Gamma:** Dealer verstärken Bewegungen →
  Trend-/Expansionstage, große Kerzen, Gap-Risiko. Breaks laufen lassen,
  Addons; jede Rally ist verdächtig, bis der Flip zurückerobert ist.
- **Spot über Struktur-Flip = Long-Gamma:** Dealer dämpfen → Pinning Richtung
  Call-Wall, Mean-Reversion. Ziele statt Trails, Teilgewinne an den Walls.
- **Flip-Zone (±0,3%, grauer Hintergrund):** Niemandsland, kein Signal.
- **Walls:** Long-Gamma = Magnete/Zäune; Short-Gamma = Falltüren, wenn sie
  brechen (dann zählt das **Regal**: CW2/PW2 = nächste Ziel-Zone).
- **Umkehr-Signatur** nach Kaskade: IV-Spitze + **Put-Wall-Reclaim** von unten
  (Alert vorhanden) = Dealer-Rückkäufe laufen an.
- **Expected Move (blau):** vom Optionsmarkt eingepreiste 1-Tages-Spanne;
  Kaskaden-Tage laufen oft das 1,5–2-Fache.
- Alle Linien sind in den Indikator-Einstellungen einzeln schaltbar, jeder
  Schalter benennt Farbe + Stil. Veraltet-Warnung im Label, wenn der Build
  vergessen wurde. 5 Alerts im Alert-Dialog.

## Dateien

- `1_gamma_morgen_eu.bat` / `2_gamma_mittag_voll.bat` / `3_gamma_0dte_update.bat`
  — Doppelklick-Rituale; legen den Pine-Code automatisch in die Zwischenablage
- `build_seed.py` — Orchestrator: EU-Morgenlauf (`--eu`, DAX + FTSE), US-Lauf
  (`main`), 0DTE-Update (`--intraday`), Pine-Generator, Seed-CSV-Writer
- `providers.py` — Datenquellen: yfinance (US-ETFs) + `eurex_dax()` Web-API
  (ODAX gratis; Datei-Modus als Fallback) + `ice_ftse()` (ICE-ESX-PDF);
  Paid als Platzhalter
- `eurex_selftest.py` — validiert die Eurex-Datei-Kette (Parser + IV-Inversion)
- `gex.py` — GEX-Mathematik: BS-Gamma → Flip/Walls/Regal/Max-Pain/EM
  (identisch in der KasseRL-QC-Historie verwendet) + Vanna/Charm-Flow
  (`bs_vanna`, `bs_charm`, dominante Strikes)
- `regen_pine.py` — Pine neu bauen ohne Neuberechnung
- `compare_methods.py` — Diagnose: Methodik- vs. Markt-Effekt zerlegen
- `GammaLevels_auto.pine` — AUTO-GENERIERT, nicht händisch editieren
- `today_levels.txt` — Tages-Level als Text (Struktur + Nah je Index)
- `data/ice/` — Archiv der benutzten ESX-PDFs (`ESX_<Berichtsdatum>.pdf`),
  Parse-Cache `index.json`, `last_used.json` (welcher Bericht im Pine steckt)
- `data/*.csv`, `symbol_info/` — Pine-Seed-Format (für späteres
  TradingView-Seed-Whitelisting; aktuell läuft alles über das Auto-Pine)

## Grenzen (ehrlich)

- **0DTE-Blindfleck:** Heute eröffnete 0DTE-Positionen stehen in keinem OI —
  der `--intraday`-Volumen-Proxy ist die Gratis-Näherung (Validierung
  2026-06-10: Volumen-CW 29.167 traf das NQ-Tageshoch 29.17 exakt).
- **Vorzeichen-Konvention** (Dealer long Calls / short Puts) ist eine
  Modell-Annahme — GEX ist eine Schätzung, kein Kontoauszug.
- **DIA** liefert via yfinance öfter keine 0–1-DTE-Daten (`[skip]` ist normal,
  alte Werte bleiben dann stehen).
- ETF-Proxies (QQQ/DIA/GLD) ≈ Index-Gamma; SPX/NDX-Indexoptionen fehlen.
  Skalierung ETF→Index über das Tages-Verhältnis der Schlusskurse.
- Vor US-Open liefert yfinance gestrige Schluss-IVs/Spots — deshalb sind alle
  Vor-Open-Läufe gleichwertig.
- **FTSE:** nur gelistete Monatsoptionen (ESX), keine Wochen-Verfälle → die
  Nah-Karte (0–5 DTE) ist meist leer; im 7–45-DTE-Fenster liegt oft nur ein
  Verfall (Ende Oktober nur November, ~7 % des Gesamt-OI). Spot = Forward des
  nächsten Verfalls (aus Put-Call-Parität), nicht der Kassa-Index. Level sind
  nicht gegen eine zweite Quelle geprüft. UK-Feiertage kennt der Lauf nicht
  (dann läuft das Warten ins Timeout).

## Ausbau-Ideen

- SPY→SPX als vierter US-Index (eine CONFIG-Zeile)
- Die drei .bat-Läufe als Windows-Aufgabe automatisieren
  (08:30 `--eu` / 14:00 voll / 16:45 `--intraday`, werktags)
- OPEX-Karte (nur Monats-Verfall) in der Woche vor dem 3. Freitag
- TradingView-Pine-Seed-Whitelisting (Repo public → `request.seed(...)`),
  dann entfällt das tägliche Copy-Paste

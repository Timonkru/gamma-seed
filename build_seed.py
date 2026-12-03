"""
Orchestrator: holt je Index die Kette vom Provider -> rechnet GEX-Level -> schreibt sie im
TradingView-Pine-Seed-Format (data/*.csv + symbol_info/) + generiert GammaLevels_auto.pine.

v2 (2026-06-11): STRUKTUR-Karte (7-45 DTE, konsistent zur KasseRL-QC-Historie) und
NAH-Karte (0-5 DTE, das 0DTE-"Tageswetter") werden GETRENNT gerechnet — vorher
dominierte das Verfalls-Gamma die Walls (CW 7 Punkte ueberm Spot = ATM-Strike von
heute, keine Struktur). Dazu: zweite Walls (Strike-Regal), Expected Move (1d),
Flip-ZONE statt binaerem Regime, Veraltet-Warnung im Pine, Alerts.

Jeder Tag = eine neue Zeile je Ticker. Idempotent: heutiges Datum wird ersetzt.

2026-10-30: two run types. `--eu` (morning) computes DAX (Eurex API) and FTSE
(ICE ESX report PDF, manual download; the run opens the ICE page and waits for
it). The US runs (main, --intraday) compute only the US markets and take the
stored DAX/FTSE values over unchanged. FTSE values = ICE data: private only.
"""
from pathlib import Path
from datetime import date, timedelta
import json
import pandas as pd
import gex
import providers as P

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"; SYM = ROOT / "symbol_info"
DATA.mkdir(exist_ok=True); SYM.mkdir(exist_ok=True)

STRUCT_MIN_DTE = 7    # Struktur-Karte: wie KasseRL/QC (MIN_DTE=7, MAX_DTE=45)
NEAR_MAX_DTE = 5      # Nah-Karte: 0DTE-Wochen-Verfaelle

# US run (main = job gamma_full, --intraday = gamma_0dte): US markets only.
CONFIG = [
    ("NQ",   "USD", lambda: P.yf_us("QQQ")),
    ("DOW",  "USD", lambda: P.yf_us("DIA")),
    ("GOLD", "USD", lambda: P.yf_us("GLD")),
    # SPX seit 2026-07-22: SPY-Proxy — der DOMINANTE US-Vol-Komplex (VIX = SPX-Vol!).
    # DIA/QQQ sind Randfenster; Vanna/Charm des Gesamtmarkts lebt hier.
    ("SPX",  "USD", lambda: P.yf_us("SPY")),
]
# EU morning run (--eu = job gamma_eu), see eu_morning_update():
#   DAX  = Eurex ODAX API (index strikes, mult=5, no ETF scaling)
#   FTSE = ICE ESX daily report PDF (index strikes, mult=10), downloaded by hand
# Since 2026-10-30 (Timon) the US runs no longer recompute DAX: they keep the
# stored morning values of DAX and FTSE and only refresh the US markets.
EU_MARKETS = ["DAX", "FTSE"]
ALL_MARKETS = ["NQ", "DOW", "GOLD", "SPX", "DAX", "FTSE"]
CCY = {"NQ": "USD", "DOW": "USD", "GOLD": "USD", "SPX": "USD", "DAX": "EUR", "FTSE": "GBP"}

ICE_WAIT_MIN = 10     # --eu: minutes to wait for the ESX PDF download, then keep stored FTSE
ICE_POLL_S = 3        # seconds between two looks into the download folder
# ICE adds the per-strike OI to report D only around midday of D+1: PDF
# CreationDate of the 28.10.2026 report WITH OI = 29.10. 12:59 Berlin, the
# 29.10. report fetched 30.10. 05:45 Berlin had OI 0 (one observation each).
# Before this local hour the newest report that can carry OI is the one of the
# business day BEFORE the last one; the morning run expects that one.
ICE_OI_READY_HOUR = 13

INDEX_SYM = {"NQ": "^NDX", "DOW": "^DJI", "GOLD": "GC=F", "SPX": "^GSPC"}
METRICS = ["FLIP", "CWALL", "PWALL", "CWALL2", "PWALL2", "NCWALL", "NPWALL",
           "NFLIP", "MAXPAIN", "EM1D", "GEXBN", "SPOT",
           "VANNA", "VANNAK", "CHARM", "CHARMK"]
DESC = {"FLIP": "Gamma Flip", "CWALL": "Call Wall", "PWALL": "Put Wall",
        "CWALL2": "Call Wall 2", "PWALL2": "Put Wall 2",
        "NCWALL": "Near Call Wall (0-5d)", "NPWALL": "Near Put Wall (0-5d)",
        "NFLIP": "Near Gamma Flip (0-5d)",
        "MAXPAIN": "Max Pain", "EM1D": "Expected Move 1d",
        "GEXBN": "Net GEX ($bn)", "SPOT": "Underlying Spot",
        "VANNA": "Total Vanna ($M)", "VANNAK": "Vanna Strike",
        "CHARM": "Total Charm ($M)", "CHARMK": "Charm Strike"}

SCALE_KEYS = ("gamma_flip", "call_wall", "call_wall2", "put_wall", "put_wall2",
              "max_pain", "exp_move_1d", "vanna_strike", "charm_strike")


def _fmt_row(t, scale, k_int=False):
    """Eine Zeile: strike;callOI;putOI;iv;dte.
    v1.6: bei skalierten Maerkten (ETF-Strikes x R) traegt der Strike sinnlose
    Nachkommastellen — 18492.52 statt 18493 bei ~41 Punkten Strike-Raster.
    Ganzzahlig gerundet spart 3 Zeichen je Zeile, iv mit 3 statt 4 Dezimalen
    ein weiteres: zusammen ~22 %% mehr Zeilen im selben Zeichenbudget.
    Die Rundung liegt weit unter dem Strike-Raster und aendert die Rechnung
    nicht messbar (Paritaet wird per tv_seed_selftest geprueft)."""
    k = t[1] * scale
    ks = f"{k:.0f}" if k_int else f"{k:.2f}".rstrip("0").rstrip(".")
    return f"{ks};{t[2]:.0f};{t[3]:.0f};{t[4]:.3f};{t[5]:.1f}"


def tv_seed_block(win, spot, day, scale=1.0, aiv=None, market=None, gmap=None):
    """Paste-Block fuer das oeffentliche TV-Skript "Gamma Exposure Profile —
    Manual Chain Input": Header + eine Zeile je Strike
    (strike;callOI;putOI;iv;dte).
    win = Ketten-Slice (Struktur ODER Nah), spot in INDEX-PunkTEN, scale = R
    (ETF->Index; skaliert nur die Strikes).
    FIX-HISTORIE 2026-07-20 (Timons Befunde, 2 Runden):
    (1) EINE Mittel-DTE fuer die ganze Karte verschob den DOW-Flip um 368
        Punkte (Gamma ~1/sqrt(T)) und kippte das Regime -> Feld 5 = DTE.
    (2) Auch die Buendelung JE STRIKE blieb -50 Punkte daneben — Haupttreiber
        war die OI-gemischte Call/Put-IV am selben Strike. Jetzt: EINE ZEILE
        PRO OPTION (Calls: k;oi;0;iv;dte / Puts: k;0;oi;iv;dte) — gemessen
        exakt (Diff -0.1 Pkt zur vollen privaten Rechnung). Zeilen werden nach
        |GEX|-Beitrag am Spot sortiert und auf 99.5 %% kumuliertes Gewicht
        getrimmt (DAX: 649 -> 411 Zeilen; haelt den Paste kompakt und
        entfernt Deep-OTM-Rauschen). Header-DTE bleibt Fallback."""
    if win is None or not len(win):
        return None
    tot_oi = float(win["oi"].sum())
    if tot_oi <= 0:
        return None
    dte = float((win["dte"] * win["oi"]).sum() / tot_oi)
    mult = float(win["mult"].iloc[0])
    S = spot / scale if scale else spot
    weighted = []
    for _, r in win.iterrows():
        oi = float(r["oi"])
        if oi <= 0:
            continue
        # Trim-Gewicht ueber ALLE drei Groessen (GEX, Vanna, Charm) — reines
        # GEX-Gewicht warf Zeilen weg, die kaum Gamma, aber relevantes
        # Vanna/Charm tragen (gemessen: -4 % Vanna beim reinen GEX-Trim).
        wg = abs(float(gex.bs_gamma(S, r["strike"], r["T"], r["iv"])) * oi)
        wv = abs(float(gex.bs_vanna(S, r["strike"], r["T"], r["iv"])) * oi)
        wc = abs(float(gex.bs_charm(S, r["strike"], r["T"], r["iv"])) * oi)
        c = oi if r["type"] == "C" else 0.0
        p = oi if r["type"] == "P" else 0.0
        # Feld 5 = T*365, NICHT die Kalender-dte: die Ketten-T-Spalte ist
        # Busdays/252 (KasseRL-Konvention); das Pine rechnet Feld5/365. Nur
        # T*365 reproduziert das private T exakt (dte waere ~8%% daneben —
        # gemessen als -3.7M Vanna / -3.7M Charm).
        weighted.append([0.0, float(r["strike"]), c, p,
                         float(r["iv"]), float(r["T"]) * 365.0, wg, wv, wc,
                         abs(float(r["strike"]) - S)])
    if not weighted:
        return None
    for gi in (6, 7, 8):                            # normiert je Groesse
        m = max(t[gi] for t in weighted) or 1.0
        for t in weighted:
            t[0] += t[gi] / m
    weighted.sort(key=lambda t: -t[0])
    # HARTES ZEICHEN-BUDGET statt Gewichts-Quantil (21.07., gemessen):
    # TVs input.text_area kappt still bei 10.905 Zeichen — ein 14K-Block
    # verlor die hohen Strikes, ohne es anzuzeigen. Budget 10.500 laesst
    # Marge fuer Header/Marker. Kompakt-Format (Strike ohne .00, iv 4 / dte
    # 1 Dezimale) ist paritaets-verifiziert: Flip/Vanna/Charm exakt.
    # v1.6: zwei Struktur-Felder je Markt im Skript -> doppeltes Budget.
    # tv_seed_block liefert weiter EINEN Block; write_tv_seed teilt ihn in
    # Teile, die je unter das TV-Feldlimit passen.
    BUDGET = 20200
    keep, used = [], 90   # Header-Reserve
    k_int = abs(scale - 1.0) > 1e-9   # skalierter Markt -> ganzzahlige Strikes
    for t in weighted:
        ln = len(_fmt_row(t, scale, k_int)) + 1
        if used + ln > BUDGET:
            break
        keep.append(t)
        used += ln
    # ATM-Pflicht: die 6 spot-naechsten Zeilen IMMER mitnehmen — das Pine
    # schaetzt die ATM-IV (Expected Move) als Median dieser Zeilen, exakt wie
    # die private Referenz; der Trim darf sie nicht wegwerfen.
    kept = {id(t) for t in keep}
    for t in sorted(weighted, key=lambda t: t[9])[:6]:
        if id(t) not in kept:
            keep.append(t)
    keep.sort(key=lambda t: (t[1], t[5]))          # nach Strike, dann DTE
    rows = [_fmt_row(t, scale, k_int) for t in keep]
    # aiv-Parameter = atm_iv aus DEMSELBEN compute_levels-Lauf wie das Label
    # (eine Quelle!). Eigene Neuberechnung nur als Fallback: am ATM liegen
    # viele Zeilen mit identischer Distanz — welche 6 der Median sieht, haengt
    # sonst an der Sortier-Reihenfolge (nicht wohldefiniert bei Ties).
    if aiv is None:
        atm = win.loc[(win["strike"] - S).abs().sort_values().index[:6], "iv"]
        aiv = float(atm.median()) if len(atm) else None
    hdr = "#"
    if market:
        hdr += f"market={market};"          # v1.3: Auto-Detect-Schluessel
    if gmap:
        hdr += f"map={gmap};"               # v1.3: near-Karte im selben Feld
    hdr += f"spot={spot:.2f};dte={dte:.1f};mult={mult:g};date={day}"
    if aiv:
        # ATM-IV der vollen Kette (auch OI=0-Zeilen tragen IV-Info) — das
        # Seed-Format transportiert nur OI>0; ohne aiv weicht der EM ~10% ab.
        hdr += f";aiv={aiv:.4f}"
    return hdr + "\n" + "\n".join(rows)


FIELD_LIMIT = 9900           # TV kappt input.text_area still bei 10.905.
# Reserve, weil Editor und Zwischenablage aus jedem Zeilenumbruch ein
# CRLF machen koennen - das zaehlt fuers Limit mit (~450 Zeilen = ~450 Zeichen).


def _split_block(block, limit=FIELD_LIMIT):
    """Zerlegt einen Seed-Block in Teile, die je unter das TV-Feldlimit
    passen. Jeder Teil bekommt denselben Header, damit er fuer sich
    parsebar ist (das Skript haengt die Teile wieder aneinander)."""
    ln = block.split("\n")
    hdr, rows = ln[0], ln[1:]
    parts, cur, used = [], [], len(hdr) + 1
    for r in rows:
        if used + len(r) + 1 > limit and cur:
            parts.append(hdr + "\n" + "\n".join(cur))
            cur, used = [], len(hdr) + 1
        cur.append(r)
        used += len(r) + 1
    if cur:
        parts.append(hdr + "\n" + "\n".join(cur))
    return parts


def write_tv_seed(prefix, df, struct, near, today):
    """Seed-Dateien fuers oeffentliche GEX Profile. Als FUNKTION an beiden
    Pfaden (voller Lauf UND --eu) - vorher schrieb nur der volle Lauf; der
    --eu-Morgenlauf liess die Seeds auf Vortags-Stand (Befund 21.07.).
    v1.6: schreibt je Karte feldfertige Teile:
      <MARKT>_S1.txt / _S2.txt   Struktur (Skript-Felder "structure" / "part 2")
      <MARKT>_N1.txt             Nah
    Die frueheren Sammeldateien bleiben als <MARKT>.txt fuer den Blick ins
    Rohmaterial erhalten."""
    try:
        R = float(struct.get("R") or 1.0)
        tvdir = ROOT / "tv_seed"; tvdir.mkdir(exist_ok=True)
        sb = tv_seed_block(df[df["dte"] >= STRUCT_MIN_DTE], struct["spot"], today, R,
                           aiv=struct.get("atm_iv"), market=prefix)
        nb = tv_seed_block(df[df["dte"] <= NEAR_MAX_DTE], struct["spot"], today, R,
                           aiv=(near or {}).get("atm_iv"), market=prefix, gmap="near")
        if not sb:
            return
        for old in tvdir.glob(f"{prefix}_S*.txt"):
            old.unlink()
        for old in tvdir.glob(f"{prefix}_N*.txt"):
            old.unlink()
        sparts = _split_block(sb)
        for i, p in enumerate(sparts, 1):
            (tvdir / f"{prefix}_S{i}.txt").write_text(p + "\n", encoding="utf-8")
        nparts = _split_block(nb) if nb else []
        for i, p in enumerate(nparts, 1):
            (tvdir / f"{prefix}_N{i}.txt").write_text(p + "\n", encoding="utf-8")
        (tvdir / f"{prefix}.txt").write_text(
            sb + ("\n\n" + nb if nb else "") + "\n", encoding="utf-8")
        rows_s = sb.count("\n")
        print(f"[tv_seed] {prefix}: Struktur {rows_s} Zeilen -> {len(sparts)} Feld(er), "
              f"Nah -> {len(nparts)} Feld(er)")
        if len(sparts) > 2 or len(nparts) > 2:
            print(f"[WARNUNG] {prefix}: Struktur {len(sparts)} / Nah {len(nparts)} Teile, "
                  f"das Skript hat je 2 Felder - Teil 3+ geht verloren.")
    except Exception as e:
        print(f"[warn] {prefix}: TV-Seed fehlgeschlagen ({e})")


def pack_paste_fields(tvdir):
    """v1.3: verteilt die Bloecke ALLER vorhandenen Markt-Dateien auf
    PASTE_1..n.txt, jede Datei <= ein text_area-Feld (TV kappt still bei
    10.905 Zeichen - live gemessen 21.07.). Der --eu-Lauf aktualisiert nur
    DAX; die US-Bloecke stammen dann aus den bestehenden Dateien des letzten
    vollen Laufs (konsistent zum Label "US = previous day")."""
    FIELD_BUDGET = 10300
    blocks = []
    for m in ("DAX", "NQ", "DOW", "GOLD", "FTSE"):
        p = tvdir / f"{m}.txt"
        if not p.exists():
            continue
        txt = p.read_text(encoding="utf-8")
        if "market=" not in txt.split(chr(10))[0] and "market=" not in txt:
            print(f"[warn] pack_paste_fields: {m}.txt ohne market=-Key (Altformat) -> uebersprungen, naechster voller Lauf erneuert sie")
            continue
        cur = []
        for ln in txt.splitlines():
            if ln.startswith("#") and cur:
                blocks.append("\n".join(cur))
                cur = []
            if ln.strip() and not ln.startswith("==="):
                cur.append(ln)
        if cur:
            blocks.append("\n".join(cur))
    if not blocks:
        return
    fields = []
    for b in blocks:
        placed = False
        for i, fx in enumerate(fields):
            if len(fx) + len(b) + 2 <= FIELD_BUDGET:
                fields[i] = fx + "\n\n" + b
                placed = True
                break
        if not placed:
            if len(b) > FIELD_BUDGET:
                print(f"[warn] pack_paste_fields: Block > Feld-Budget ({len(b)})")
            fields.append(b)
    for old in tvdir.glob("PASTE_*.txt"):
        old.unlink()
    for i, fx in enumerate(fields, 1):
        (tvdir / f"PASTE_{i}.txt").write_text(fx + "\n", encoding="utf-8")
    mx = max(len(f) for f in fields)
    print(f"[tv_seed] {len(blocks)} Bloecke -> {len(fields)} Paste-Felder (max {mx} Zeichen)")
    # TV kappt input.text_area still bei 10.905 Zeichen (live gemessen 21.07.)
    if mx > 10800:
        print(f"[FEHLER] Paste-Feld {mx} Zeichen > TV-Limit 10.905 - Budget senken!")
    if len(fields) > 10:
        print(f"[WARNUNG] {len(fields)} Felder, das Skript hat nur 10 - "
              f"PASTE_11+ wird NICHT gelesen. Maerkte reduzieren.")


def append_row(ticker, d, value):
    f = DATA / f"{ticker}.csv"
    stamp = d.strftime("%Y%m%d") + "T"
    rows = []
    if f.exists():
        rows = [ln.strip() for ln in f.read_text().splitlines() if ln.strip()]
        rows = [r for r in rows if not r.startswith(stamp)]
    v = round(float(value or 0.0), 2)
    rows.append(f"{stamp},{v},{v},{v},{v},0")
    rows.sort()
    f.write_text("\n".join(rows) + "\n")


def write_symbol_info(tickers, meta):
    info = {
        "timezone": "Etc/UTC",
        "symbol": tickers,
        "description": [meta[t][0] for t in tickers],
        "currency": [meta[t][1] for t in tickers],
        "pricescale": [meta[t][2] for t in tickers],
        "minmovement": [1] * len(tickers),
        "session": ["24x7"] * len(tickers),
        "type": ["index"] * len(tickers),
    }
    (SYM / "gamma-seed.json").write_text(json.dumps(info, indent=2))


AUTO_TEMPLATE = r'''//@version=6
// Gamma Levels v3 (Auto) [KruegerAlgorithms] - AUTO-GENERATED by build_seed.py (DO NOT edit)
// STRUCTURE map (7-45 DTE) = thick lines | NEAR map (0-5 DTE) = dotted = daily weather/pinning
// v3: Vanna/Charm strikes + VIX regime in the label (context, unvalidated - not a signal).
// Template is deliberately pure ASCII (the .bat rituals copy via `clip` = ANSI).
// Morning before DAX open: `python build_seed.py --eu` (DAX + FTSE fresh, US kept).
// Daily BEFORE US open: `python build_seed.py` (US fresh, DAX/FTSE kept from the morning).
// After each run paste the whole file into the Pine editor -> Save.
// PRIVATE: the FTSE values come from ICE data (no redistribution) - never publish this file with them.
indicator("Gamma Levels v3 (Auto) [KruegerAlgorithms]", overlay = true)

// ===== DAILY LEVELS in INDEX POINTS (auto-generated __DATE__) =====
__LEVELS__
// ==================================================================

idx        = input.string("Auto", "Index", options = ["Auto", "NQ", "DOW", "SPX", "GOLD", "DAX", "FTSE"])
offset     = input.float(0.0, "Manual offset (points, broker basis)")
neutralPct = input.float(0.3, "Flip zone (+/- %)", minval = 0.05, step = 0.05)
showReg    = input.bool(true, "Regime background (green/red/grey)")

grpS = "STRUCTURE map (7-45 DTE) - stable daily lines"
showFlip = input.bool(true,  "FLIP - yellow, thick",                     group = grpS)
showCW   = input.bool(true,  "CALL WALL - red, thick",                   group = grpS)
showPW   = input.bool(true,  "PUT WALL - green, thick",                  group = grpS)
showCW2  = input.bool(true,  "CALL WALL 2 (strike shelf) - red, dashed",    group = grpS)
showPW2  = input.bool(true,  "PUT WALL 2 (strike shelf) - green, dashed",   group = grpS)

grpN = "NEAR map (0-5 DTE) - 0DTE daily weather/pinning"
showNCW  = input.bool(true,  "0DTE CALL WALL - orange, dotted",          group = grpN)
showNPW  = input.bool(true,  "0DTE PUT WALL - teal, dotted",             group = grpN)
showNF   = input.bool(false, "0DTE FLIP - yellow, dotted",               group = grpN)

grpX = "Other"
showEM   = input.bool(true,  "EXPECTED MOVE +/-1 day - blue, dotted",    group = grpX)
showMP   = input.bool(false, "MAX PAIN - grey, dotted",                  group = grpX)

grpV = "FLOW & VIX (context, unvalidated - not a trade signal)"
showVanna = input.bool(true,  "VANNA strike - purple, dotted",           group = grpV)
showCharm = input.bool(true,  "CHARM strike - aqua, dotted",             group = grpV)
showVix   = input.bool(true,  "VIX regime in label (CBOE:VIX)",          group = grpV)

grpI = "ICEBERG fills (OrderflowDOM report) - futures order flow, context, unvalidated"
showIce  = input.bool(true, "ICE levels - fuchsia: solid = hidden BUYER (bid), dashed = hidden SELLER (ask)", group = grpI)
iceMin   = input.int(10,    "ICE: min hidden contracts", minval = 1,      group = grpI)
iceSymIn = input.string("", "ICE: futures symbol for the basis (empty = auto)", group = grpI)

t = str.upper(syminfo.ticker)
detect() =>
    r = "NONE"
    if str.contains(t,"NAS") or str.contains(t,"US100") or str.contains(t,"USTEC") or str.contains(t,"NDX") or str.contains(t,"USTECH")
        r := "NQ"
    else if str.contains(t,"US30") or str.contains(t,"WS30") or str.contains(t,"DJ") or str.contains(t,"DOW")
        r := "DOW"
    else if str.contains(t,"XAU") or str.contains(t,"GOLD")
        r := "GOLD"
    else if str.contains(t,"GER") or str.contains(t,"DAX") or str.contains(t,"DE40") or str.contains(t,"DE30")
        r := "DAX"
    else if str.contains(t,"UK100") or str.contains(t,"FTSE")
        r := "FTSE"
    else if str.contains(t,"US500") or str.contains(t,"SPX") or str.contains(t,"SP500") or str.contains(t,"S&P")
        r := "SPX"
    r
sel = idx == "Auto" ? detect() : idx

pick(nq, dw, gd, dx, ft, sp) => sel == "NQ" ? nq : sel == "DOW" ? dw : sel == "GOLD" ? gd : sel == "DAX" ? dx : sel == "FTSE" ? ft : sel == "SPX" ? sp : 0.0
off(x) => x > 0 ? x + offset : x

flip  = off(pick(NQ_FLIP, DOW_FLIP, GOLD_FLIP, DAX_FLIP, FTSE_FLIP, SPX_FLIP))
cw    = off(pick(NQ_CW,   DOW_CW,   GOLD_CW,   DAX_CW,   FTSE_CW,   SPX_CW))
pw    = off(pick(NQ_PW,   DOW_PW,   GOLD_PW,   DAX_PW,   FTSE_PW,   SPX_PW))
cw2   = off(pick(NQ_CW2,  DOW_CW2,  GOLD_CW2,  DAX_CW2,  FTSE_CW2,  SPX_CW2))
pw2   = off(pick(NQ_PW2,  DOW_PW2,  GOLD_PW2,  DAX_PW2,  FTSE_PW2,  SPX_PW2))
ncw   = off(pick(NQ_NCW,  DOW_NCW,  GOLD_NCW,  DAX_NCW,  FTSE_NCW,  SPX_NCW))
npw   = off(pick(NQ_NPW,  DOW_NPW,  GOLD_NPW,  DAX_NPW,  FTSE_NPW,  SPX_NPW))
nflip = off(pick(NQ_NF,   DOW_NF,   GOLD_NF,   DAX_NF,   FTSE_NF,   SPX_NF))
mp    = off(pick(NQ_MP,   DOW_MP,   GOLD_MP,   DAX_MP,   FTSE_MP,   SPX_MP))
spotL = pick(NQ_SPOT, DOW_SPOT, GOLD_SPOT, DAX_SPOT, FTSE_SPOT, SPX_SPOT)
em    = pick(NQ_EM,   DOW_EM,   GOLD_EM,   DAX_EM,   FTSE_EM,   SPX_EM)
van   = pick(NQ_VAN,  DOW_VAN,  GOLD_VAN,  DAX_VAN,  FTSE_VAN,  SPX_VAN)     // USD millions, sign = dealer convention
vank  = off(pick(NQ_VANK, DOW_VANK, GOLD_VANK, DAX_VANK, FTSE_VANK, SPX_VANK))
chm   = pick(NQ_CHM,  DOW_CHM,  GOLD_CHM,  DAX_CHM,  FTSE_CHM,  SPX_CHM)
chmk  = off(pick(NQ_CHMK, DOW_CHMK, GOLD_CHMK, DAX_CHMK, FTSE_CHMK, SPX_CHMK))

// ---- ICEBERG fills: FUTURES prices from the OrderflowDOM end-of-day report ----
// Shifted to this chart by the basis (future - chart) on closed 15m bars, so no manual offset.
iceStr  = sel == "NQ" ? NQ_ICE : sel == "DOW" ? DOW_ICE : sel == "GOLD" ? GOLD_ICE : sel == "DAX" ? DAX_ICE : sel == "FTSE" ? FTSE_ICE : sel == "SPX" ? SPX_ICE : ""
iceSymA = sel == "NQ" ? NQ_ICESYM : sel == "DOW" ? DOW_ICESYM : sel == "GOLD" ? GOLD_ICESYM : sel == "DAX" ? DAX_ICESYM : sel == "FTSE" ? FTSE_ICESYM : sel == "SPX" ? SPX_ICESYM : ""
iceSym  = iceSymIn != "" ? iceSymIn : iceSymA
iceOn   = showIce and iceStr != "" and iceSym != ""
iceFut  = request.security(iceOn ? iceSym : syminfo.tickerid, "15", close[2], ignore_invalid_symbol = true)
iceCht  = request.security(syminfo.tickerid, "15", close[2])
iceBasis = iceFut - iceCht

// ---- VIX regime (yesterday's daily close = confirmed, no repaint) ----
// Tertiles relative to the last 250 trading days; tilt per validated finding:
// high/rising -> decision day (trend OR whipsaw), low/falling -> chop.
[vix1, vix2, vp33, vp67] = request.security("CBOE:VIX", "D",
     [close[1], close[2],
      ta.percentile_linear_interpolation(close[1], 250, 33.333),
      ta.percentile_linear_interpolation(close[1], 250, 66.667)],
     ignore_invalid_symbol = true)
vixReg  = na(vix1) or na(vp33) ? "n/a" : vix1 <= vp33 ? "LOW" : vix1 >= vp67 ? "HIGH" : "MID"
vixDir  = na(vix1) or na(vix2) ? "" : vix1 > vix2 + 0.05 ? "rising" : vix1 < vix2 - 0.05 ? "falling" : "flat"
vixTilt = vixReg == "n/a" ? "" :
     (vixReg == "HIGH" or vixDir == "rising") ? "decision tilt (trend/whipsaw, little chop)" :
     (vixReg == "LOW" and vixDir != "rising") ? "chop tilt" : "neutral"

distPct = flip > 0 ? (close - flip) / flip * 100 : na
reg = flip <= 0 ? -99 : math.abs(distPct) < neutralPct ? 0 : distPct > 0 ? 1 : -1
bgcolor(showReg and reg != -99 ? (reg == 1 ? color.new(color.green, 93) : reg == -1 ? color.new(color.red, 93) : color.new(color.gray, 90)) : na)

levTime = timestamp("GMT", LEV_Y, LEV_M, LEV_D, 23, 59)
isStale = (timenow - levTime) > 1000 * 60 * 60 * 36

var line  lF = na, var line lC = na, var line lP = na, var line lC2 = na, var line lP2 = na
var line  lNC = na, var line lNP = na, var line lNF = na, var line lM = na
var line  lE1 = na, var line lE2 = na
var line  lVA = na, var line lCH = na
var label lab = na
var iceLines = array.new_line()
if barstate.islast
    line.delete(lF), line.delete(lC), line.delete(lP), line.delete(lC2), line.delete(lP2)
    line.delete(lNC), line.delete(lNP), line.delete(lNF), line.delete(lM)
    line.delete(lE1), line.delete(lE2)
    line.delete(lVA), line.delete(lCH)
    label.delete(lab)
    x1 = bar_index - 400
    for iceOld in iceLines
        line.delete(iceOld)
    array.clear(iceLines)
    iceN = 0
    if iceOn and not na(iceBasis)
        for icePart in str.split(iceStr, ";")
            iceF = str.split(icePart, ":")
            if array.size(iceF) >= 3
                iceHid = str.tonumber(array.get(iceF, 2))
                icePx  = math.round_to_mintick(str.tonumber(array.get(iceF, 1)) - iceBasis)
                if iceHid >= iceMin
                    iceN += 1
                    array.push(iceLines, line.new(x1, icePx, bar_index, icePx, color = color.new(color.fuchsia, 15), width = iceHid >= 30 ? 2 : 1, extend = extend.right, style = array.get(iceF, 0) == "B" ? line.style_solid : line.style_dashed))
    iceTxt = iceOn ? "\nICE " + ICE_DATE + ": " + (na(iceBasis) ? "no futures data for " + iceSym : str.tostring(iceN) + " levels, basis " + str.tostring(iceBasis, "#.#")) : ""
    if showFlip and flip > 0
        lF := line.new(x1, flip, bar_index, flip, color = color.yellow, width = 2, extend = extend.right)
    if showCW and cw > 0
        lC := line.new(x1, cw, bar_index, cw, color = color.red, width = 2, extend = extend.right)
    if showPW and pw > 0
        lP := line.new(x1, pw, bar_index, pw, color = color.green, width = 2, extend = extend.right)
    if showCW2 and cw2 > 0
        lC2 := line.new(x1, cw2, bar_index, cw2, color = color.new(color.red, 45), width = 1, extend = extend.right, style = line.style_dashed)
    if showPW2 and pw2 > 0
        lP2 := line.new(x1, pw2, bar_index, pw2, color = color.new(color.green, 45), width = 1, extend = extend.right, style = line.style_dashed)
    if showNCW and ncw > 0
        lNC := line.new(x1, ncw, bar_index, ncw, color = color.orange, width = 1, extend = extend.right, style = line.style_dotted)
    if showNPW and npw > 0
        lNP := line.new(x1, npw, bar_index, npw, color = color.teal, width = 1, extend = extend.right, style = line.style_dotted)
    if showNF and nflip > 0
        lNF := line.new(x1, nflip, bar_index, nflip, color = color.new(color.yellow, 35), width = 1, extend = extend.right, style = line.style_dotted)
    if showMP and mp > 0
        lM := line.new(x1, mp, bar_index, mp, color = color.gray, width = 1, extend = extend.right, style = line.style_dotted)
    if showEM and em > 0 and spotL > 0
        lE1 := line.new(x1, spotL + em + offset, bar_index, spotL + em + offset, color = color.new(color.blue, 55), width = 1, extend = extend.right, style = line.style_dotted)
        lE2 := line.new(x1, spotL - em + offset, bar_index, spotL - em + offset, color = color.new(color.blue, 55), width = 1, extend = extend.right, style = line.style_dotted)
    if showVanna and vank > 0
        lVA := line.new(x1, vank, bar_index, vank, color = color.new(color.purple, 40), width = 1, extend = extend.right, style = line.style_dotted)
    if showCharm and chmk > 0
        lCH := line.new(x1, chmk, bar_index, chmk, color = color.new(color.aqua, 45), width = 1, extend = extend.right, style = line.style_dotted)
    regTxt = reg == 1 ? "LONG GAMMA (pin/reversion)" : reg == -1 ? "SHORT GAMMA (trend/amplify)" : reg == 0 ? "FLIP ZONE (no signal)" : "no data"
    flowTxt = (van != 0.0 or chm != 0.0) ?
         "\nVanna " + (van > 0 ? "+" : "") + str.tostring(van, "#.#") + "M (vol down = " + (van > 0 ? "BUY" : "SELL") + ")" + (vank > 0 ? " @" + str.tostring(vank, format.mintick) : "") +
         "  |  Charm " + (chm > 0 ? "+" : "") + str.tostring(chm, "#.#") + "M (" + (chm > 0 ? "time = buy support" : "time = sell pressure") + ")" + (chmk > 0 ? " @" + str.tostring(chmk, format.mintick) : "") : ""
    vixTxt = showVix and vixReg != "n/a" ?
         "\nVIX " + str.tostring(vix1, "#.##") + " (" + vixReg + ", " + vixDir + ") -> " + vixTilt : ""
    txt = sel + " - " + regTxt + (flip > 0 ? "  Flip " + str.tostring(flip, format.mintick) + " (" + str.tostring(distPct, "#.##") + "%)" : "") + flowTxt + vixTxt + iceTxt + "\nLevels as of " + LEV_DATE + (isStale ? "  !! STALE - run build_seed !!" : "")
    lab := label.new(bar_index, high, txt, style = label.style_label_left, color = isStale ? color.new(color.orange, 10) : reg == 1 ? color.new(color.green, 25) : reg == -1 ? color.new(color.red, 25) : color.new(color.gray, 25), textcolor = color.white, size = size.small)

// ===== ALERTS (selectable in the alert dialog) =====
alertcondition(ta.crossover(close, flip),  "Gamma: Flip cross UP",   "Spot crosses the gamma flip UPWARD -> towards long gamma/pinning")
alertcondition(ta.crossunder(close, flip), "Gamma: Flip cross DOWN", "Spot crosses the gamma flip DOWNWARD -> short gamma/amplify")
alertcondition(ta.crossunder(close, pw),   "Gamma: Put wall BREAK",  "Put wall broken -> trapdoor open (amplify risk)")
alertcondition(ta.crossover(close, pw),    "Gamma: Put wall RECLAIM", "Put wall reclaimed from below -> reversal signature (dealer buybacks)")
alertcondition(ta.crossover(close, cw),    "Gamma: Call wall break UP", "Call wall exceeded -> usually magnet/pin, rarely follow-through")
'''


def load_ice_levels(today, max_age_days=4):
    """Iceberg levels of the latest OrderflowDOM end-of-day report (futures prices).

    Returns ({market: "B:25100:34;A:25390.25:13"}, {market: "CME_MINI:NQZ2026"}, date text).
    Any problem (no file, old report, bad content) gives empty strings: the
    gamma build never fails because of this optional block.
    """
    import json
    import os
    from datetime import date as _date
    path = Path(os.environ.get("GAMMA_ICE_FILE") or
                ROOT.parent / "OrderflowDOM" / "data" / "reports" / "ice_levels.json")
    try:
        rep = json.loads(path.read_text(encoding="utf-8"))
        asof = _date.fromisoformat(rep["asof"])
        if (today - asof).days > max_age_days or (today - asof).days < 0:
            return {}, {}, ""
        strs, syms = {}, {}
        for feed in rep.get("feeds", {}).values():
            market = feed.get("pine_market")
            parts = [f"{lv['side']}:{float(lv['price']):.10g}:{int(lv['hidden'])}"
                     for lv in feed.get("levels", []) if lv.get("side") in ("B", "A")]
            if market and parts:
                strs[market] = ";".join(parts)
                syms[market] = str(feed.get("tv_symbol", ""))
        note = rep["asof"] + (" (replay)" if rep.get("mode") == "replay" else "")
        return strs, syms, note
    except Exception as exc:                      # optional input: report and carry on
        if path.exists():
            print(f"  [ice] report ignored: {type(exc).__name__}: {exc}")
        return {}, {}, ""


def gen_auto_pine(levels, today, note=""):
    order = ["NQ", "DOW", "GOLD", "DAX", "FTSE", "SPX"]
    ice_str, ice_sym, ice_date = load_ice_levels(today)
    zero = {k: 0.0 for k in ["flip", "cw", "pw", "cw2", "pw2", "ncw", "npw",
                             "nflip", "mp", "spot", "em",
                             "van", "vank", "chm", "chmk"]}
    lines = []
    for k in order:
        v = {**zero, **levels.get(k, {})}
        for name, key in [("FLIP", "flip"), ("CW", "cw"), ("PW", "pw"),
                          ("CW2", "cw2"), ("PW2", "pw2"), ("NCW", "ncw"),
                          ("NPW", "npw"), ("NF", "nflip"), ("MP", "mp"),
                          ("SPOT", "spot"), ("EM", "em"),
                          ("VAN", "van"), ("VANK", "vank"),
                          ("CHM", "chm"), ("CHMK", "chmk")]:
            lines.append(f"{k}_{name} = {v[key]:.2f}")
    for k in order:
        lines.append(f'{k}_ICE = "{ice_str.get(k, "")}"')
        lines.append(f'{k}_ICESYM = "{ice_sym.get(k, "")}"')
    lines.append(f'ICE_DATE = "{ice_date}"')
    lines.append(f'LEV_DATE = "{today}{note}"')
    lines.append(f"LEV_Y = {today.year}")
    lines.append(f"LEV_M = {today.month}")
    lines.append(f"LEV_D = {today.day}")
    pine = AUTO_TEMPLATE.replace("__LEVELS__", "\n".join(lines)).replace(
        "__DATE__", str(today))
    (ROOT / "GammaLevels_auto.pine").write_text(pine, encoding="utf-8")
    return ROOT / "GammaLevels_auto.pine"


def g(lv, key):
    return (lv or {}).get(key) or 0.0


def levels_entry(s, n):
    """Pine level set of one market (structure s, near n)."""
    return {"flip": g(s, "gamma_flip"), "cw": g(s, "call_wall"),
            "pw": g(s, "put_wall"), "cw2": g(s, "call_wall2"),
            "pw2": g(s, "put_wall2"), "ncw": g(n, "call_wall"),
            "npw": g(n, "put_wall"), "nflip": g(n, "gamma_flip"),
            "mp": g(s, "max_pain"),
            "spot": s["spot"], "em": g(s, "exp_move_1d"),
            "van": (s.get("total_vanna") or 0.0) / 1e6,
            "vank": g(s, "vanna_strike"),
            "chm": (s.get("total_charm") or 0.0) / 1e6,
            "chmk": g(s, "charm_strike")}


def market_lines(prefix, s, n):
    """today_levels.txt lines of one market (format is read by kasse-terminal/market.py)."""
    lines = [
        f"{prefix:5s} STRUKT | {s['regime'].upper():7s} | Flip {g(s,'gamma_flip'):.2f} "
        f"| CW {g(s,'call_wall'):.2f} (2nd {g(s,'call_wall2'):.2f}) "
        f"| PW {g(s,'put_wall'):.2f} (2nd {g(s,'put_wall2'):.2f}) "
        f"| EM1d ±{g(s,'exp_move_1d'):.2f} | Spot {s['spot']:.2f}"]
    if s.get("total_vanna") is not None:
        lines.append(
            f"{prefix:5s} FLOW   | Vanna {s['total_vanna']/1e6:+.0f}M ({s.get('vanna_flow','?')} "
            f"@{g(s,'vanna_strike'):.0f}) | Charm {s['total_charm']/1e6:+.0f}M "
            f"({s.get('charm_flow','?')} @{g(s,'charm_strike'):.0f})")
    if n:
        lines.append(
            f"{prefix:5s} NAH    | CW {g(n,'call_wall'):.2f} | PW {g(n,'put_wall'):.2f} "
            f"| Flip {g(n,'gamma_flip'):.2f}")
    return lines


def process_market(prefix, ch, today):
    """One market end to end: structure + near map, ETF -> index scaling, TV seed
    files, one CSV row per metric. Shared by the US run and the EU morning run.
    Returns (struct, near) or None."""
    df = ch.df
    struct = gex.compute_levels(df[df["dte"] >= STRUCT_MIN_DTE], ch.spot)
    near = gex.compute_levels(df[df["dte"] <= NEAR_MAX_DTE], ch.spot)
    if struct is None:
        print(f"[skip] {prefix}: keine Struktur-Kette")
        return None

    # ETF-Level -> Index-Punkte (Verhaeltnis Index/ETF, taggleich)
    isym = INDEX_SYM.get(prefix)
    if isym:
        try:
            ispot = P.index_spot(isym)
            R = ispot / struct["spot"]
            for lv in (struct, near):
                if lv is None:
                    continue
                for kk in SCALE_KEYS:
                    if lv.get(kk) is not None:
                        lv[kk] = lv[kk] * R
            struct["etf_spot"] = struct["spot"]
            struct["spot"] = ispot
            struct["R"] = round(R, 4)
        except Exception as e:
            print(f"[warn] {prefix}: Index-Spot {isym} fehlgeschlagen ({e})")

    write_tv_seed(prefix, df, struct, near, today)

    print(f"{prefix:5s} spot {struct['spot']:.0f} | {struct['regime'].upper():7s} "
          f"| Flip {g(struct,'gamma_flip'):.0f} ({struct['dist_to_flip_pct'] or 0:+.2f}%) "
          f"| CW {g(struct,'call_wall'):.0f}/{g(struct,'call_wall2'):.0f} "
          f"| PW {g(struct,'put_wall'):.0f}/{g(struct,'put_wall2'):.0f} "
          f"| EM1d ±{g(struct,'exp_move_1d'):.0f} "
          f"| Nah-CW {g(near,'call_wall'):.0f} Nah-PW {g(near,'put_wall'):.0f}")

    vals = {"FLIP": g(struct, "gamma_flip"), "CWALL": g(struct, "call_wall"),
            "PWALL": g(struct, "put_wall"), "CWALL2": g(struct, "call_wall2"),
            "PWALL2": g(struct, "put_wall2"), "NCWALL": g(near, "call_wall"),
            "NPWALL": g(near, "put_wall"), "NFLIP": g(near, "gamma_flip"),
            "MAXPAIN": g(struct, "max_pain"),
            "EM1D": g(struct, "exp_move_1d"),
            "GEXBN": struct["total_gex"] / 1e9, "SPOT": struct["spot"],
            "VANNA": (struct.get("total_vanna") or 0.0) / 1e6,
            "VANNAK": g(struct, "vanna_strike"),
            "CHARM": (struct.get("total_charm") or 0.0) / 1e6,
            "CHARMK": g(struct, "charm_strike")}
    for m in METRICS:
        append_row(f"{prefix}_{m}", today, vals[m])
    return struct, near


def write_symbol_info_all():
    """symbol_info for every market that has stored rows - a US run must not drop
    the EU tickers (and vice versa)."""
    tickers, meta = [], {}
    for p in ALL_MARKETS:
        if not (DATA / f"{p}_FLIP.csv").exists():
            continue
        for m in METRICS:
            tk = f"{p}_{m}"
            tickers.append(tk)
            meta[tk] = (f"{p} {DESC[m]}", CCY[p], 1 if m == "GEXBN" else 100)
    if tickers:
        write_symbol_info(tickers, meta)
        print(f"\nGeschrieben: {len(tickers)} Ticker -> {DATA}")


def stored_dates():
    """{market: date of its last stored row} from data/<M>_FLIP.csv."""
    out = {}
    for p in ALL_MARKETS:
        f = DATA / f"{p}_FLIP.csv"
        if not f.exists():
            continue
        rows = [ln for ln in f.read_text().splitlines() if ln.strip()]
        if rows:
            s = rows[-1][:8]
            out[p] = date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    return out


ICE_USED = DATA / "ice" / "last_used.json"


def ice_last_used():
    try:
        return json.loads(ICE_USED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def asof_note(today, run):
    """Label suffix: which run wrote the Pine and how old each block is."""
    d = stored_dates()

    def fmt(x):
        return "n/a" if x is None else ("today" if x == today else x.isoformat())
    us = max((d[p] for p in d if p not in EU_MARKETS), default=None)
    rep = ice_last_used().get("report_date")
    return (f" {run} | US {fmt(us)} | DAX {fmt(d.get('DAX'))} | FTSE {fmt(d.get('FTSE'))}"
            + (f" (ICE report {rep})" if rep and "FTSE" in d else ""))


def write_today_levels(today, fresh, note):
    """today_levels.txt: lines of the markets computed in THIS run, all other
    markets copied verbatim from the existing file (a US run keeps the morning
    DAX/FTSE lines, the EU run keeps the US lines)."""
    f = ROOT / "today_levels.txt"
    kept = {}
    if f.exists():
        for ln in f.read_text(encoding="utf-8").splitlines():
            tok = ln.split(" ", 1)[0]
            if tok in ALL_MARKETS and tok not in fresh:
                kept.setdefault(tok, []).append(ln)
    lines = [f"=== GAMMA-LEVEL v2  {today}  (Struktur 7-45 DTE | Nah 0-5 DTE) ==="]
    for m in ALL_MARKETS:
        lines += fresh.get(m) or kept.get(m, [])
    lines.append(f"# as of:{note}")
    block = "\n".join(lines)
    print("\n" + block)
    f.write_text(block + "\n", encoding="utf-8")


def main():
    """US RUN (~14:00 Berlin, before US open): NQ / DOW / GOLD / SPX fresh.
    DAX and FTSE are NOT recomputed (Timon 2026-10-30): their stored values
    from the EU morning run go into the Pine unchanged."""
    today = date.today()
    levels = load_stored_levels()
    fresh = {}
    print(f"=== Gamma-Seed-Build v2  {today}  (US run, DAX/FTSE = stored morning values) ===\n")
    for prefix, ccy, thunk in CONFIG:
        try:
            ch = thunk()
            # SANITY-GATE 2026-07-13: Montag-vor-US-Open lieferte Yahoo kollabierte
            # IVs (Median 0.031, 44% der Kette IV<=0.01) -> Flip/CW/PW klebten am
            # ATM, EM1d ±1 Punkt, und der Muell wurde eingefroren. Degenerierte
            # Kette => Markt skippen, gespeicherte Level bleiben stehen.
            if "iv" in ch.df.columns and "dte" in ch.df.columns:
                _s = ch.df[ch.df["dte"] >= STRUCT_MIN_DTE]
                _med_iv = float(_s["iv"].median()) if len(_s) else 0.0
                if _med_iv < 0.05:
                    print(f"[DEGENERIERT] {prefix}: Median-IV {_med_iv:.3f} < 0.05 "
                          f"(Kette stale — Wochenende/vor US-Open?). Geskippt, alte Level bleiben.")
                    continue
        except Exception as e:
            print(f"[skip] {prefix}: {e}")
            continue
        res = process_market(prefix, ch, today)
        if res is None:
            continue
        # SANITY-GATE 2026-07-13: start from the stored levels and overwrite only
        # fresh markets - skipped ones keep their old lines in the Pine.
        levels[prefix] = levels_entry(*res)
        fresh[prefix] = market_lines(prefix, *res)

    write_symbol_info_all()
    note = asof_note(today, "US run")
    write_today_levels(today, fresh, note)
    for m in EU_MARKETS:
        if m in levels:
            print(f"{m:5s} kept from the EU morning run (Flip {levels[m]['flip']:.0f})")
    auto = gen_auto_pine(levels, today, note=note)
    print(f"\nAUTO-Indikator v2 regeneriert -> {auto}")
    print("   => Datei komplett in den TradingView-Pine-Editor kopieren (1x taeglich, vor US-Open).")


def load_stored_levels():
    """Letzte gespeicherte Tages-Level aus data/*.csv (fuer regen/intraday)."""
    m2k = {"FLIP": "flip", "CWALL": "cw", "PWALL": "pw", "CWALL2": "cw2",
           "PWALL2": "pw2", "NCWALL": "ncw", "NPWALL": "npw", "NFLIP": "nflip",
           "MAXPAIN": "mp", "SPOT": "spot", "EM1D": "em",
           "VANNA": "van", "VANNAK": "vank", "CHARM": "chm", "CHARMK": "chmk"}
    levels = {}
    for f in DATA.glob("*.csv"):
        parts = f.stem.split("_", 1)
        if len(parts) != 2 or parts[1] not in m2k:
            continue
        prefix, metric = parts
        last = [ln for ln in f.read_text().splitlines() if ln.strip()][-1]
        levels.setdefault(prefix, {k: 0.0 for k in m2k.values()})
        levels[prefix][m2k[metric]] = float(last.split(",")[1])
    return levels


def intraday_update():
    """NACHMITTAGS-RITUAL: nur die 0DTE-Linien aus dem HEUTIGEN Volumen
    aktualisieren (die einzige Zutat, die sich intraday wirklich erneuert).
    Struktur-Karte bleibt eingefroren. Kein Schreiben in die Tages-CSVs.
    US markets only (CONFIG); DAX/FTSE stay as stored."""
    from datetime import datetime
    today = date.today()
    levels = load_stored_levels()
    print(f"=== 0DTE-Volumen-Update {datetime.now():%H:%M} ===")
    for prefix, ccy, thunk in CONFIG:
        if prefix not in levels:
            continue
        try:
            ch = P.yf_us({"NQ": "QQQ", "DOW": "DIA", "GOLD": "GLD", "SPX": "SPY"}[prefix],
                         max_days=1)
        except Exception as e:
            print(f"[skip] {prefix}: {e}")
            continue
        df = ch.df[ch.df["vol"] > 0]
        if df.empty:
            print(f"[skip] {prefix}: kein 0DTE-Volumen")
            continue
        try:
            R = P.index_spot(INDEX_SYM[prefix]) / ch.spot
        except Exception:
            R = 1.0
        calls = df[df["type"] == "C"].groupby("strike")["vol"].sum()
        puts = df[df["type"] == "P"].groupby("strike")["vol"].sum()
        ncw = float(calls.idxmax()) * R if len(calls) else 0.0
        npw = float(puts.idxmax()) * R if len(puts) else 0.0
        levels[prefix]["ncw"] = ncw
        levels[prefix]["npw"] = npw
        print(f"{prefix:5s} 0DTE-Volumen-Walls: CW {ncw:.0f} | PW {npw:.0f} "
              f"(Call-Vol {calls.sum():,.0f} / Put-Vol {puts.sum():,.0f})")
    out = gen_auto_pine(levels, today, note=asof_note(today, "+0DTE volume update"))
    print(f"\nPine aktualisiert -> {out} (nur gepunktete Linien neu, "
          f"Struktur unveraendert). In den Pine-Editor kopieren.")


def last_business_day(today):
    """Previous Mon-Fri (UK bank holidays are not known here)."""
    d = today - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _loud(*msg):
    print("!" * 72)
    for m in msg:
        print(m)
    print("!" * 72)


def wait_for_esx(expected, best):
    """Open the ICE report page and watch the download folder for a new PDF that
    holds the report of `expected` with OI. Returns ice_esx_best() or None on
    timeout. Download itself stays manual (disclaimer + captcha)."""
    import time
    import webbrowser
    dl = P.ICE_DOWNLOADS
    have = f"newest usable report = {best['rdate']}" if best else "no usable ESX report on disk"
    _loud(f"[FTSE] {have}; the report for {expected:%a %d %b %Y} is missing.",
          f"       Opening {P.ICE_REPORT_URL} - ICE Futures Europe > Options,",
          f"       product ESX (NOT FLX), date {expected:%d-%b-%Y}, PDF; accept disclaimer + captcha,",
          f"       save the PDF into {dl}.",
          f"       Waiting up to {ICE_WAIT_MIN} min. (Was {expected:%d %b} a UK holiday? Then let it time out.)")
    try:
        webbrowser.open(P.ICE_REPORT_URL)
    except Exception as e:
        print(f"[warn] browser did not open ({e}) - open the link by hand.")

    def snapshot():
        return {p: p.stat().st_size for p in dl.glob("*.pdf")} if dl.exists() else {}
    seen, pending = snapshot(), {}
    t0, next_note = time.time(), 60
    while time.time() - t0 < ICE_WAIT_MIN * 60:
        time.sleep(ICE_POLL_S)
        for p, size in snapshot().items():
            if seen.get(p) == size:
                continue
            if pending.get(p) != size:          # new or still growing -> look again next poll
                pending[p] = size
                continue
            seen[p] = size
            pending.pop(p, None)
            rdate, ok, reason, _ = P.ice_esx_check(p)
            if not ok:
                print(f"[FTSE] {p.name}: not usable - {reason}. Still waiting ...")
            elif rdate < expected:
                print(f"[FTSE] {p.name}: report {rdate}, but {expected} is needed. Still waiting ...")
            else:
                print(f"[FTSE] {p.name}: report {rdate}, {reason} -> continuing.")
                return P.ice_esx_best(extra=[p])
        if time.time() - t0 >= next_note:
            print(f"[FTSE] ... waiting {next_note // 60}/{ICE_WAIT_MIN} min")
            next_note += 60
    _loud(f"[FTSE] TIMEOUT after {ICE_WAIT_MIN} min: no ESX report for {expected} arrived.")
    return None


def ftse_morning(today, levels, wait=True):
    """FTSE part of the EU morning run. Returns (struct, near) when FTSE was
    recomputed, None when the stored FTSE levels stay (reported loudly)."""
    from datetime import datetime
    expected = last_business_day(today)
    if datetime.now().hour < ICE_OI_READY_HOUR:
        expected = last_business_day(expected)
        print(f"[FTSE] before {ICE_OI_READY_HOUR}:00 the newest ESX report with OI is the one of "
              f"{expected} (ICE adds OI around midday of the next business day).")
    best = P.ice_esx_best()
    if best is None or best["rdate"] < expected:
        if wait:
            best = wait_for_esx(expected, best) or P.ice_esx_best()
        else:
            print(f"[FTSE] newest usable report {best['rdate'] if best else 'none'}, "
                  f"expected {expected}; waiting disabled (--no-wait / GAMMA_NO_WAIT).")
    used = ice_last_used().get("report_date")
    stored = stored_dates().get("FTSE")
    if best is None:
        _loud("[FTSE] NOT UPDATED: no usable ESX report (Downloads / 'Claude to-do' / data/ice).",
              f"       {'Stored levels of ' + stored.isoformat() + ' stay in the Pine.' if stored else 'No FTSE levels at all.'}")
        return None
    if used and best["rdate"].isoformat() <= used and "FTSE" in levels:
        msg = [f"[FTSE] NOT UPDATED: no report newer than {used} (already used, stored {stored})."]
        if best["rdate"] < expected:
            msg.append(f"       FTSE levels are STALE - the {expected} report is still missing.")
        (_loud if best["rdate"] < expected else print)(*msg)
        return None
    if best["rdate"] < expected:
        _loud(f"[FTSE] STALE: using report {best['rdate']} (expected {expected}).")
    try:
        ch = P.ice_ftse(path=best["path"])
    except Exception as e:
        _loud(f"[FTSE] NOT UPDATED: {e}")
        return None
    res = process_market("FTSE", ch, today)
    if res is not None:
        ICE_USED.parent.mkdir(parents=True, exist_ok=True)
        ICE_USED.write_text(json.dumps({"report_date": ch.asof, "pdf": str(best["path"]),
                                        "source": str(best["source"]),
                                        "run_date": today.isoformat()}, indent=1),
                            encoding="utf-8")
    return res


def eu_morning_update(wait=True):
    """MORGEN-RITUAL (~08:30 Berlin, vor DAX-Open 09:00): DAX frisch von der
    Eurex-API (EOD-Settlement/OI von gestern, ueber Nacht publiziert) + FTSE aus
    dem ICE-ESX-Tagesbericht (PDF, Download von Hand). US-Level bleiben die
    gespeicherten vom letzten US-Lauf — kein yfinance-Fetch.
    Missing ESX report -> ICE page opens, the download folder is watched for
    ICE_WAIT_MIN minutes (wait=False: no browser, no waiting)."""
    today = date.today()
    levels = load_stored_levels()
    fresh = {}
    print(f"=== Gamma EU morning run {today} (DAX + FTSE fresh, US = last US run) ===\n")
    try:
        res = process_market("DAX", P.eurex_dax(), today)
    except Exception as e:
        print(f"[ERROR] DAX: {e}")
        res = None
    if res is not None:
        levels["DAX"] = levels_entry(*res)
        fresh["DAX"] = market_lines("DAX", *res)
        # Write the Pine right away: if the FTSE wait below is cancelled, the
        # fresh DAX lines are already on disk.
        gen_auto_pine(levels, today, note=asof_note(today, "EU morning"))
    print()
    res = ftse_morning(today, levels, wait)
    if res is not None:
        levels["FTSE"] = levels_entry(*res)
        fresh["FTSE"] = market_lines("FTSE", *res)
    write_symbol_info_all()
    note = asof_note(today, "EU morning")
    write_today_levels(today, fresh, note)
    out = gen_auto_pine(levels, today, note=note)
    print(f"\nPine aktualisiert -> {out}")
    print("   => In den Pine-Editor kopieren. US-Linien = letzter US-Lauf, um 14:00 US-Lauf machen.")


if __name__ == "__main__":
    import os
    import sys
    if "--intraday" in sys.argv:
        intraday_update()
    elif "--eu" in sys.argv:
        eu_morning_update(wait=not ("--no-wait" in sys.argv or os.environ.get("GAMMA_NO_WAIT")))
    else:
        main()

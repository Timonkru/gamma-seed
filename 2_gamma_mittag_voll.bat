@echo off
rem ============================================================
rem  GAMMA VOLLER LAUF  --  ~14:00 Berlin (nach US-OI-Update
rem  ~12:30, VOR US-Open 15:30). Rechnet die US-Maerkte neu:
rem  NQ / DOW / GOLD / SPX (yfinance). DAX + FTSE bleiben vom Morgenlauf (seit 30.10.2026).
rem  Danach liegt der Pine-Code in der ZWISCHENABLAGE.
rem
rem  MONTAGS + NACH US-FEIERTAGEN: erst ab ~15:45 laufen lassen!
rem  Yahoo-IVs zerfallen nach 2+ Tagen Pause (Median-IV ~0.03) ->
rem  das Sanity-Gate skippt die US-Maerkte dann mit [DEGENERIERT]
rem  und behaelt die alten Level (Vorfall + Fix: 2026-07-13).
rem ============================================================
cd /d "%~dp0"
echo === Gamma US-Lauf (US frisch, DAX + FTSE vom Morgen) ===
echo.
python build_seed.py
if errorlevel 1 (
    echo.
    echo FEHLER - Ausgabe oben pruefen.
    pause
    exit /b 1
)
clip < GammaLevels_auto.pine
echo.
echo ============================================================
echo  FERTIG. Pine-Code ist in der ZWISCHENABLAGE.
echo  TradingView Pine-Editor: Strg+A, Strg+V, Save. Einfrieren.
echo  Hinweis: nach US-Feiertagen koennen yfinance-Ketten stale
echo  sein ([skip]/Flip 0) - dann spaeter erneut laufen lassen.
echo ============================================================
pause

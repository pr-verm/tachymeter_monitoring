from __future__ import annotations
import os
import numpy as np
from messung import Messung, Punkt

""" Textausgaben einer Messung: Protokoll (Rohmesswerte + Ausgleichungsergebnisse) und CSV für GeoVis (Amberg).
    Alle Dateien werden atomar geschrieben (.tmp, fsync, os.replace). Fehler werden nicht abgefangen,
    damit der Status einer Messung erst nach erfolgreichem Schreiben auf 'abgeschlossen' gesetzt wird."""

RHO_GON = 200 / np.pi


def _schreibe_atomar(pfad: str, text: str):
    os.makedirs(os.path.dirname(os.path.abspath(pfad)), exist_ok=True)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, pfad)
    try:
        fd = os.open(os.path.dirname(os.path.abspath(pfad)), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _passpunkte(messung: Messung) -> list[Punkt]:
    st = messung.stationierung
    return list(st.anschlusspunkte) if st is not None else []


def objektpunkte(messung: Messung):
    """Positionen mit globaler Koordinate, die nicht als Anschlusspunkt verwendet wurden
       (wegen des Globaltests ausgeschlossene Anschlusspunkte zählen wieder als Objektpunkte)."""
    pp = _passpunkte(messung)
    return [pos for pos in messung.positionen if "global" in pos.koordinaten and pos.punkt not in pp]


def dateiname(messung: Messung, endung: str) -> str:
    return f"{messung.zeitstempel:%Y%m%d_%H%M%S}_{messung.standort.name}_{endung}"


# =========================================================================================================
# GeoVis (Amberg)
# =========================================================================================================

def geovis_csv(messung: Messung) -> str:
    """Format wie im main-Branch (dort in GeoVis bereits erfolgreich importiert)."""
    zeit = f"{messung.zeitstempel:%d.%m.%Y %H:%M}"
    zeilen = ["DateTime;SensorName;CustomerName;Flags;SensorType;Unit;East;North;Height;km;VALUE1;VALUE2;VALUE3;CULTURE:US"]
    for pos in sorted(objektpunkte(messung), key=lambda p: p.punkt.name):
        x, y, z = pos.koordinaten["global"].getKoors()
        zeilen.append(f"{zeit};{pos.punkt.name};;;Prism;m;;;;;{x:.3f};{y:.3f};{z:.3f};;;")
    return "\n".join(zeilen) + "\n"


def schreibe_geovis_csv(pfad: str, messung: Messung) -> bool:
    """Schreibt die CSV. Gibt False zurück (ohne Datei), wenn keine Objektpunkte vorhanden sind."""
    if not objektpunkte(messung):
        print(f"Keine Objektpunkte für GeoVis-Export: {messung}")
        return False
    _schreibe_atomar(pfad, geovis_csv(messung))
    print(f"GeoVis-Export: {pfad}")
    return True


# =========================================================================================================
# Protokoll
# =========================================================================================================

def protokoll(messung: Messung, ausgleichung=None) -> str:
    """Protokoll aus der Messung. Mit dem Ausgleichungs-Objekt kommen Iterationen, Testgrößen und
       normierte Verbesserungen dazu; ohne (z. B. nach dem Laden aus der Datenbank) nur das Gespeicherte."""
    z = []
    w = z.append
    linie = "=" * 78

    w(linie)
    w(f" PROTOKOLL  {messung.standort.name}  {messung.zeitstempel:%d.%m.%Y %H:%M:%S}")
    w(linie)
    if messung.id is not None:
        w(f"Messung-ID: {messung.id}")
    w(f"Status:     {messung.status}")
    sx, sy, sz = messung.standort.koordinate.getKoors()
    w(f"Standort:   {messung.standort.name}  X = {sx:.4f}  Y = {sy:.4f}  Z = {sz:.4f}")
    w(f"Sätze:      {len(messung.saetze)}")
    w("")

    # --- Rohmesswerte ---
    w("--- Rohmesswerte " + "-" * 61)
    w(f"  {'Satz':>4} {'Lage':<4} {'Punkt':<12} {'Hz [gon]':>12} {'Vz [gon]':>12} {'S [m]':>11}")
    for nr, satz in enumerate(messung.saetze, 1):
        for mw in sorted((m for m in satz.messwerte if m.lage != "Mittel"), key=lambda m: (m.lage, m.ziel.hz)):
            w(f"  {nr:>4} {mw.lage:<4} {mw.ziel.punkt.name:<12} {mw.hz * RHO_GON:12.5f} {mw.vz * RHO_GON:12.5f} {mw.strecke:11.4f}")
        fehlend = [f"{zl.punkt.name} ({satz.status(zl)})" for zl in satz.unvollstaendige_ziele()]
        if fehlend:
            w(f"       unvollständig: {', '.join(fehlend)}")
    w("")

    st = messung.stationierung
    if st is None:
        w("Keine Stationierung vorhanden.")
        return "\n".join(z) + "\n"

    # --- Ausgleichung ---
    w("--- Stationierung (Gauß-Markov, 6 Parameter) " + "-" * 33)
    if ausgleichung is not None:
        w(f"  Iterationen: {ausgleichung.iterationen},  n = {len(ausgleichung.L)},  u = {len(ausgleichung.X0)},  r = {ausgleichung.r}")
    w(f"  Anschlusspunkte: {', '.join(p.name for p in st.anschlusspunkte)}")
    w(f"  Ausgeschlossen:  {', '.join(p.name for p in st.ausgeschlossen) or '-'}")
    s_x = np.sqrt(np.diag(np.asarray(st.sigma_xx, dtype=float)))
    for i, name in enumerate(("tx", "ty", "tz")):
        w(f"  {name} = {st.t[i]:14.4f} m      s = {s_x[i] * 1000:7.2f} mm")
    for i, (name, wert) in enumerate((("rx", st.rx), ("ry", st.ry), ("rz", st.rz)), 3):
        w(f"  {name} = {wert * RHO_GON:14.5f} gon    s = {s_x[i] * RHO_GON * 1000:7.2f} mgon")
    w(f"  s0² = {st.s0_2:.3f}")
    if ausgleichung is not None:
        w(f"  Globaltest: T = {ausgleichung.T:.2f} {'<=' if st.globaltest_ok else '>'} k = {ausgleichung.k_global:.2f}"
          f"  -> {'bestanden' if st.globaltest_ok else 'NICHT bestanden'}")
        w(f"  Punkttest (k = {ausgleichung.k_punkt:.2f}): "
          + ", ".join(f"{p.name}: {T:.2f}{' !' if T > ausgleichung.k_punkt else ''}"
                      for p, T in zip(ausgleichung.punkte, ausgleichung.T_punkt)))
        if ausgleichung.auffaellig:
            w(f"  Auffällige Beobachtungen (NV > {ausgleichung.k_nv:.2f}): "
              + ", ".join(f"{n}: {nv:.2f}" for n, nv in ausgleichung.auffaellig))
    else:
        w(f"  Globaltest: {'bestanden' if st.globaltest_ok else 'NICHT bestanden'}")
    w("")

    # --- Abweichungen Soll - Ist ---
    w("--- Anschlusspunkte: Soll - Ist (global) " + "-" * 37)
    w(f"  {'Punkt':<12} {'dX [mm]':>9} {'dY [mm]':>9} {'dZ [mm]':>9} {'3D [mm]':>9}")
    for p in list(st.anschlusspunkte) + list(st.ausgeschlossen):
        pos = messung.position_von(p)
        soll = p.sollkoordinate_zu(messung.zeitstempel)
        if pos is None or "global" not in pos.koordinaten or soll is None or soll.koordinate is None:
            continue
        d = (np.array(soll.koordinate.getKoors()) - np.array(pos.koordinaten["global"].getKoors())) * 1000
        w(f"  {p.name:<12} {d[0]:9.2f} {d[1]:9.2f} {d[2]:9.2f} {np.linalg.norm(d):9.2f}"
          + ("   ausgeschlossen" if p in st.ausgeschlossen else ""))
    w("")

    # --- Objektpunkte ---
    w("--- Objektpunkte (global) " + "-" * 52)
    w(f"  {'Punkt':<12} {'X [m]':>14} {'Y [m]':>14} {'Z [m]':>12} {'sX':>6} {'sY':>6} {'sZ':>6} [mm]")
    for pos in sorted(objektpunkte(messung), key=lambda p: p.punkt.name):
        k = pos.koordinaten["global"]
        s = k.getUnsicherheiten()
        s = s * 1000 if s is not None else (np.nan,) * 3
        w(f"  {pos.punkt.name:<12} {k.x:14.4f} {k.y:14.4f} {k.z:12.4f} {s[0]:6.2f} {s[1]:6.2f} {s[2]:6.2f}")

    return "\n".join(z) + "\n"


def schreibe_protokoll(pfad: str, messung: Messung, ausgleichung=None):
    _schreibe_atomar(pfad, protokoll(messung, ausgleichung))
    print(f"Protokoll: {pfad}")


def schreibe_ergebnisse(ordner: str, messung: Messung, ausgleichung=None) -> dict[str, str | None]:
    """Schreibt Protokoll und GeoVis-CSV in den Ordner und gibt die Pfade zurück."""
    pfad_txt = os.path.join(ordner, dateiname(messung, "protokoll.txt"))
    pfad_csv = os.path.join(ordner, dateiname(messung, "geovis.csv"))
    schreibe_protokoll(pfad_txt, messung, ausgleichung)
    return {"protokoll": pfad_txt, "geovis": pfad_csv if schreibe_geovis_csv(pfad_csv, messung) else None}

import messung
import math
import numpy as np
from messung import Messung, Satz, Position, Punkt, Ziel, Koordinate


""" Auswertung von Messdaten 
    hier werden die Lagen gemittelt, die Sätze gemittelt und lokale Koordinaten berechnet
    Ausgangspunkt sind Messungen der Polaraufnahme und die a-priori Unsicherheit der Messgrößen
    x = Rechtswert, y = Hochwert, z = Höhe, HZ-Winkel von y auf x im Uhrzeigersinn, VZ-Winkel vom Zenit auf die XY-Ebene, Strecke = 3D-Strecke"""
    
    
def satzmittel(messung: Messung) -> Satz:
    """ Diese Funktion erstellt für eine gegebene Messung das Mittel aus alles Sätzen.
        Für eine Messung mit nur einem Satz wird ein MaaS als Satz mit nur den Lagenmitteln erstellt."""

    saetze = messung.saetze
    if not saetze:
        raise ValueError("Die Satzliste ist leer.")

    ziele_pro_satz = [{mw.ziel for mw in s.messwerte if mw.lage == "Mittel"} for s in saetze]
    gemeinsame = set.intersection(*ziele_pro_satz)
    ausgeschlossen = set.union(*ziele_pro_satz) - gemeinsame
    if ausgeschlossen:
        namen = ", ".join(sorted(z.punkt.name for z in ausgeschlossen))
        print(f"Nicht in allen Sätzen vorhanden, wird nicht gemittelt: {namen}")

    mittelsatz = messung.neuer_mittelsatz()
    
    for ziel in gemeinsame:
        mws = [s.messwert_von(ziel, "Mittel") for s in saetze]

        # Hz um den ersten Wert reduzieren, damit der Sprung 0/2π das Mittel nicht verfälscht
        hz0 = mws[0].hz
        d_hz = [((mw.hz - hz0 + np.pi) % (2 * np.pi)) - np.pi for mw in mws]
        hz = (hz0 + np.mean(d_hz)) % (2 * np.pi)
        vz = np.mean([mw.vz for mw in mws])
        s  = np.mean([mw.strecke for mw in mws])
        
        mittelsatz.neuer_messwert(ziel, float(hz), float(vz), float(s), "Mittel")
        
    return mittelsatz
    
def lagenmittel(satz: Satz) -> Satz:
    """Bildet für jedes Ziel, das in Lage I und II gemessen wurde, das Lagenmittel
       und speichert es als Messwert mit Lage "Mittel" im selben Satz.
       Hz und Vz des Mittels werden auf Lage I reduziert."""
       
    if satz is satz.messung.mittelsatz:
        raise ValueError("Für den Mittelsatz wird kein Lagenmittel gebildet.")

    satz.entferne_mittel() 

    ziele_I  = {mw.ziel for mw in satz.messwerte if mw.lage == "I"}
    ziele_II = {mw.ziel for mw in satz.messwerte if mw.lage == "II"}
    beide = ziele_I & ziele_II
    einseitig = (ziele_I | ziele_II) - beide
    if einseitig:
        namen = ", ".join(sorted(z.punkt.name for z in einseitig))
        print(f"Punkt nur in einer Lage gemessen, wird nicht gemittelt: {namen}")

    for ziel in beide:
        mw1 = satz.messwert_von(ziel, "I")
        mw2 = satz.messwert_von(ziel, "II")


        d_hz = ((mw2.hz - mw1.hz) % (2 * np.pi)) - np.pi
        hz = (mw1.hz + d_hz / 2) % (2 * np.pi)
        vz = (mw1.vz + 2 * np.pi - mw2.vz) / 2
        s  = (mw1.strecke + mw2.strecke) / 2

        satz.neuer_messwert(ziel, float(hz), float(vz), float(s), "Mittel")

    if not beide:
        print("Kein Lagenmittel gebildet, kein einziges Ziel in beiden Lagen vorhanden.")

    return satz
    
GON = np.pi / 200   # 1 gon in rad
MGON = GON / 1000   # 1 mgon in rad


def lokaleKoordinaten(messung: Messung,
                      standpunkt: tuple[float, float, float] = (0.0, 0.0, 0.0),
                      # TODO: Platzhalter! Die a-priori-Genauigkeiten sind vorläufige Standardwerte und müssen
                      # später aus der zentralen Parameterablage (z. B. Datenbank / Klasse Genauigkeit) übergeben
                      # werden. Erst dann die Standardwerte hier entfernen.
                      s_hz: float = 0.15 * MGON,
                      s_vz: float = 0.15 * MGON,
                      s_strecke_a: float = 0.0006,
                      s_strecke_ppm: float = 1.0,
                      s_zentrierung: float = 0.0005
                      ) -> list[Position]:
    """Berechnet aus dem Mittelsatz lokale Koordinaten aller Ziele und deren Kovarianzmatrix.
       Der Standpunkt wird als fehlerfrei angenommen (er definiert das lokale System).
       Zufällige Anteile werden mit der Anzahl der Sätze reduziert, systematische (ppm, Zentrierung) nicht.
       x = Rechtswert, y = Hochwert, z = Höhe; Hz von y nach x im Uhrzeigersinn, Vz vom Zenit.
       Einheiten: s_hz, s_vz [rad] (Herstellerangabe, ISO 17123-3, beide Lagen),
                  s_strecke_a [m] und s_strecke_ppm [ppm] (Herstellerangabe "a mm + b ppm"),
                  s_zentrierung [m] (Zentrier-/Anzielunsicherheit am Prisma)."""
                  
    mittelsatz = messung.mittelsatz
    if mittelsatz is None:
        raise ValueError("Kein Mittelsatz vorhanden. Zuerst lagenmittel() und satzmittel() ausführen.")
    if not mittelsatz.messwerte:
        print("WARNUNG: Der Mittelsatz ist leer, es werden keine lokalen Koordinaten berechnet.")
        return []

    n = len(messung.saetze)
    x0, y0, z0 = standpunkt
    positionen = []

    for mw in mittelsatz.messwerte:
        hz, vz, s = mw.hz, mw.vz, mw.strecke

        x = x0 + s * np.sin(vz) * np.sin(hz)
        y = y0 + s * np.sin(vz) * np.cos(hz)
        z = z0 + s * np.cos(vz)

        F = np.array([
            [ s * np.sin(vz) * np.cos(hz),  s * np.cos(vz) * np.sin(hz),  np.sin(vz) * np.sin(hz)],
            [-s * np.sin(vz) * np.sin(hz),  s * np.cos(vz) * np.cos(hz),  np.sin(vz) * np.cos(hz)],
            [ 0.0,                         -s * np.sin(vz),               np.cos(vz)             ],
        ])

        s_zentr_rad = s_zentrierung / s
        s_hz_eff = np.sqrt(s_hz**2 / n + s_zentr_rad**2)
        s_vz_eff = np.sqrt(s_vz**2 / n + s_zentr_rad**2)
        s_strecke_eff = np.sqrt(s_strecke_a**2 / (2 * n)
                                + (s_strecke_ppm * 1e-6 * s)**2
                                + s_zentrierung**2)

        sigma_ll = np.diag([s_hz_eff**2, s_vz_eff**2, s_strecke_eff**2])
        sigma_xx = F @ sigma_ll @ F.T

        koordinate = Koordinate(float(x), float(y), float(z), kovarianzmatrix=sigma_xx, system="lokal")

        position = messung.position_von(mw.ziel.punkt)
        if position is None:
            position = Position(koordinate, mw.ziel.punkt)
            messung.add_position(position)
        else:
            position.set_koordinate(koordinate)
        positionen.append(position)

    return positionen
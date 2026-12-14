import math
import time
from pyGeoCOM.surveytools import Angle
from pyGeoCOM.GeoComLite import TotalStation, AtmosphericCorrectionData
from pyGeoCOM.GeoComEnumeration import PositionMode, ATRMode, EDMMeasurementMode, BAPPrismenType, LeicaReturnCode
from messung import Messung, Satz, Ziel, Lage

""" Steuerung einer Leica-Totalstation über GeoCOM.
    Die Aufnahme wird über den Standort der Messung definiert, der die Liste der Ziele enthält.
    Hat die Messung einen Speicher, wird jeder Messwert sofort in der Datenbank abgelegt (siehe messung.py)."""


RHO = 200 / math.pi


class Tachymeter:
    """Misst eine Messung mit anz_saetze Sätzen.
       Enthält die Messung bereits Sätze (z. B. nach lade_messung()), werden zuerst deren fehlende Ziele
       nachgemessen und dann nur die noch fehlenden Sätze ergänzt.
       Bricht die Verbindung ab (z. B. Spannungsverlust), wird bis zu max_neustarts-mal neu verbunden und
       das Gerät neu eingerichtet; die bereits gemessenen Werte bleiben erhalten.

       Verwendung:  Tachymeter(messung, anz_saetze=2).messen()"""

    def __init__(self, messung: Messung, anz_saetze: int, temp: float = 20.0, druck: float = 1000,
                 port: str = "/dev/ttyUSB1", baudrate: int = 115200, versuche: int = 1, nachholen: bool = True,
                 verbindungsversuche: int = 3, wartezeit: float = 10.0, max_neustarts: int = 5):
        if anz_saetze < 1:
            raise ValueError(f"anz_saetze muss mindestens 1 sein, ist: {anz_saetze}")
        if versuche < 1:
            raise ValueError(f"versuche muss mindestens 1 sein, ist: {versuche}")
        self.messung = messung
        self.anz_saetze = anz_saetze
        self.temp = temp
        self.druck = druck
        self.port = port
        self.baudrate = baudrate
        self.versuche = versuche                        # Versuche je Ziel und Lage
        self.nachholen = nachholen                      # am Satzende unvollständige Ziele erneut messen
        self.verbindungsversuche = verbindungsversuche
        self.wartezeit = wartezeit                      # [s] zwischen Verbindungsversuchen
        self.max_neustarts = max_neustarts              # Neuverbindungen je Messung
        self.neustarts = 0
        self.totalstation: TotalStation | None = None
        self.atmo_data = AtmosphericCorrectionData(0.2818, self.druck, self.temp, self.temp)

    # --------------------------------------------------------------------------------------------------
    # Ablauf
    # --------------------------------------------------------------------------------------------------

    def messen(self) -> Messung:
        """Verbindet, misst bzw. vervollständigt alle Sätze, fährt in Warteposition und trennt.
           Mit Speicher wird am Ende der Status 'gemessen' gesetzt. Bei einem Abbruch bleibt der
           Status 'laufend', die Messung kann dann über pruefe_beim_start() fortgesetzt werden."""
        try:
            self.verbinden()
            self.einrichten()

            for nr, satz in enumerate(self.messung.saetze, 1):
                if satz.unvollstaendige_ziele():
                    print(f"Satz {nr}: fehlende Ziele nachmessen...")
                    self.vervollstaendige_satz(satz, nr)

            for nr in range(len(self.messung.saetze) + 1, self.anz_saetze + 1):
                print(f"Starte Satz {nr} von {self.anz_saetze}...")
                self.messe_satz(nr)

            print("Satzmessung beendet, Warteposition...")
            self.moveit(0, 200)

            if self.messung.speicher is not None:
                self.messung.speicher.setze_status(self.messung, "gemessen")
            print("Gute Nacht, Tachymeter!")
            return self.messung
        finally:
            self.trennen()

    def messe_satz(self, nr: int) -> Satz:
        satz = self.messung.neuer_satz()
        for ziel in self.sortierte_ziele(True):
            self.messe_ziel(satz, ziel, "I")
        for ziel in self.sortierte_ziele(False):
            self.messe_ziel(satz, ziel, "II")
        if self.nachholen:
            self.vervollstaendige_satz(satz, nr)
        else:
            self.warne_unvollstaendig(satz, nr)
        return satz

    def vervollstaendige_satz(self, satz: Satz, nr: int):
        """Misst alle fehlenden Lagen der aktiven Ziele eines Satzes nach."""
        for ziel in satz.unvollstaendige_ziele():
            for lage in ("I", "II"):
                if satz.messwert_von(ziel, lage) is None:
                    self.messe_ziel(satz, ziel, lage)
        self.warne_unvollstaendig(satz, nr)

    def warne_unvollstaendig(self, satz: Satz, nr: int):
        for ziel in satz.unvollstaendige_ziele():
            print(f"WARNUNG Satz {nr}: {ziel.punkt.name} -> {satz.status(ziel)}")

    def sortierte_ziele(self, aufsteigend: bool) -> list[Ziel]:
        """Aktive Ziele des Standorts, sortiert nach Hz."""
        return sorted(self.messung.standort.aktive_ziele(), key=lambda z: z.hz, reverse=not aufsteigend)

    # --------------------------------------------------------------------------------------------------
    # Einzelmessung
    # --------------------------------------------------------------------------------------------------

    def messe_ziel(self, satz: Satz, ziel: Ziel, lage: Lage) -> bool:
        """Misst ein Ziel in einer Lage. Gibt True zurück, wenn ein gültiger Messwert gespeichert wurde.
           Bei einem Kommunikationsfehler wird die Verbindung geprüft und ggf. neu aufgebaut;
           der Versuch zählt dann nicht."""
        hz = ziel.hz * RHO
        vz = ziel.vz * RHO
        if lage == "II":
            hz, vz = hz + 200, 400 - vz

        versuch = 0
        while versuch < self.versuche:
            versuch += 1
            try:
                print(f"Lage {lage}: Punkt {ziel.punkt.name} (Versuch {versuch})")

                rc = self.moveit(hz, vz)
                if rc != LeicaReturnCode.GRC_OK:
                    print(f"  Anzielen fehlgeschlagen: {rc}")
                    continue

                m = self.totalstation.measure(ziel.punkt.name, self.atmo_data, time.time())
                if m is None or not m.slope_distances or m.slope_distances <= 0:
                    print("  keine gültige Strecke")
                    continue

                satz.neuer_messwert(ziel=ziel,
                                    hz=float(m.direction.value_rad),
                                    vz=float(m.zenith.value_rad),
                                    strecke=float(m.slope_distances) + ziel.prismenkonstante,
                                    lage=lage)
                return True
            except Exception as e:
                print(f"  Fehler: {e}")
                if not self.verbindung_ok():
                    self.neu_verbinden()
                    versuch -= 1
        return False

    # --------------------------------------------------------------------------------------------------
    # Verbindung und Einrichtung
    # --------------------------------------------------------------------------------------------------

    def verbinden(self):
        """Baut die Verbindung mit mehreren Versuchen auf und weckt das Gerät."""
        for versuch in range(1, self.verbindungsversuche + 1):
            try:
                print(f"Verbindungsversuch {versuch}/{self.verbindungsversuche} auf {self.port}...")
                self.totalstation = TotalStation(self.port, self.baudrate)
                self.totalstation.wake_up()
                time.sleep(5)
                print(f"Verbunden mit: {self.totalstation.get_instrument_name()}")
                return
            except Exception as e:
                print(f"Verbindungsfehler bei Versuch {versuch}: {e}")
                self.port_schliessen()
                if versuch < self.verbindungsversuche:
                    time.sleep(self.wartezeit)
        raise ConnectionError(f"Tachymeter reagiert auch nach {self.verbindungsversuche} Versuchen nicht.")

    def einrichten(self):
        """Prismentyp, Atmosphäre und Streckenmessmodus setzen. Nach einem Neustart des Geräts erneut nötig."""
        self.set_prism_type(BAPPrismenType.BAP_PRISM_ROUND)    # Leica-Konstante 0.0000, Abweichung über Ziel.prismenkonstante
        print(f"Sende Atmo-Daten: {self.temp}°C bei {self.druck}hPa")
        self.totalstation.set_atm_correction(self.atmo_data)
        self.changeEDMmode(0)

    def verbindung_ok(self) -> bool:
        try:
            self.totalstation.get_instrument_name()
            return True
        except Exception:
            return False

    def neu_verbinden(self):
        """Neuaufbau nach Verbindungsverlust. Wirft ConnectionError, wenn max_neustarts erreicht ist."""
        self.neustarts += 1
        if self.neustarts > self.max_neustarts:
            raise ConnectionError(f"Abbruch nach {self.max_neustarts} Neuverbindungen in dieser Messung.")
        print(f"Verbindung verloren, Neuverbindung {self.neustarts}/{self.max_neustarts}...")
        self.port_schliessen()
        time.sleep(self.wartezeit)
        self.verbinden()
        self.einrichten()

    def trennen(self):
        if self.totalstation is None:
            return
        print("Schließen der Verbindungen...")
        try:
            self.totalstation.turn_off()
        except Exception as e:
            print(f"Warnung beim Abschalten: {e}")
        self.port_schliessen()

    def port_schliessen(self):
        if self.totalstation is None:
            return
        try:
            self.totalstation.serialPort.close()
        except Exception as e:
            print(f"Warnung beim Port-Schließen: {e}")
        self.totalstation = None

    # --------------------------------------------------------------------------------------------------
    # Gerätebefehle
    # --------------------------------------------------------------------------------------------------

    def moveit(self, hz_gon: float, vz_gon: float):
        return self.totalstation.set_telescope_position(Angle.from_gon(hz_gon % 400), Angle.from_gon(vz_gon % 400),
                                                        PositionMode.AUT_NORMAL, ATRMode.AUT_TARGET)

    def changeEDMmode(self, index: int):
        mode = EDMMeasurementMode.EDM_SINGLE_STANDARD if index == 0 else EDMMeasurementMode.EDM_SINGLE_SRANGE
        self.totalstation.set_edm_mode(mode)

    def set_prism_type(self, prism_type: BAPPrismenType):
        return self.totalstation.request(f"%R1Q,17008:{prism_type.value}")[0]

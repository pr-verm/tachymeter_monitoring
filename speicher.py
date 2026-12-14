from __future__ import annotations
import datetime
import json
import os
import sqlite3
import numpy as np
from messung import (Punkt, Standort, Ziel, Koordinate, SollKoordinate, Messung, Satz, Messwert,
                     Position, Stationierung, Status)


""" Dauerhafte Speicherung in einer SQLite-Datenbank.

    Konfiguration (Punkte, Sollkoordinaten-Historie, Standorte, Ziele, Parameter) liegt dauerhaft in der Datenbank.
    Rohdaten (Messung, Satz, Messwert) werden sofort beim Messen angehängt und nie überschrieben.
    Abgeleitete Werte (Lagenmittel, Mittelsatz, lokale Koordinaten) werden nicht gespeichert.
    Ergebnisse (Stationierung, globale Koordinaten) werden je Auswertung als neuer Eintrag abgelegt,
    so dass eine Messung beliebig oft neu ausgewertet werden kann; gültig ist jeweils die letzte Auswertung."""


STANDARD_PFAD = os.path.expanduser("~/tachymeter_daten/monitoring.db")

STATUS = ("laufend", "gemessen", "abgeschlossen", "nicht auswertbar", "abgebrochen")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS parameter (
    name        TEXT PRIMARY KEY,
    wert        TEXT NOT NULL,              -- JSON
    geaendert   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS punkt (
    name        TEXT PRIMARY KEY,
    x REAL NOT NULL, y REAL NOT NULL, z REAL NOT NULL   -- Darstellungskoordinate (global)
);
CREATE TABLE IF NOT EXISTS sollkoordinate (
    id          INTEGER PRIMARY KEY,
    punkt       TEXT NOT NULL REFERENCES punkt(name),
    gueltig_ab  TEXT NOT NULL,
    x REAL, y REAL, z REAL,                 -- NULL = ab hier kein Anschlusspunkt mehr
    kovarianz   TEXT,
    quelle      TEXT NOT NULL DEFAULT '',
    eingetragen TEXT NOT NULL,
    UNIQUE (punkt, gueltig_ab)
);
CREATE TABLE IF NOT EXISTS standort (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    x REAL NOT NULL, y REAL NOT NULL, z REAL NOT NULL,
    kovarianz   TEXT,
    beschreibung TEXT
);
CREATE TABLE IF NOT EXISTS ziel (
    id          INTEGER PRIMARY KEY,
    standort_id INTEGER NOT NULL REFERENCES standort(id),
    punkt       TEXT NOT NULL REFERENCES punkt(name),
    hz REAL NOT NULL, vz REAL NOT NULL,
    prismenkonstante REAL NOT NULL,
    aktiv       INTEGER NOT NULL,
    UNIQUE (standort_id, punkt)
);
CREATE TABLE IF NOT EXISTS messung (
    id          INTEGER PRIMARY KEY,
    standort_id INTEGER NOT NULL REFERENCES standort(id),
    zeitstempel TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ({", ".join(f"'{s}'" for s in STATUS)})),
    geaendert   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS satz (
    id          INTEGER PRIMARY KEY,
    messung_id  INTEGER NOT NULL REFERENCES messung(id),
    nr          INTEGER NOT NULL,
    UNIQUE (messung_id, nr)
);
CREATE TABLE IF NOT EXISTS messwert (
    id          INTEGER PRIMARY KEY,
    satz_id     INTEGER NOT NULL REFERENCES satz(id),
    ziel_id     INTEGER NOT NULL REFERENCES ziel(id),
    hz REAL NOT NULL, vz REAL NOT NULL, strecke REAL NOT NULL,
    lage        TEXT NOT NULL CHECK (lage IN ('I', 'II')),
    zeit        TEXT NOT NULL,
    UNIQUE (satz_id, ziel_id, lage)
);
CREATE TABLE IF NOT EXISTS stationierung (
    id          INTEGER PRIMARY KEY,
    messung_id  INTEGER NOT NULL REFERENCES messung(id),
    tx REAL NOT NULL, ty REAL NOT NULL, tz REAL NOT NULL,
    rx REAL NOT NULL, ry REAL NOT NULL, rz REAL NOT NULL,
    sigma_xx    TEXT NOT NULL,
    s0_2        REAL NOT NULL,
    globaltest_ok INTEGER NOT NULL,
    anschlusspunkte TEXT NOT NULL,          -- JSON-Liste der Punktnamen
    ausgeschlossen  TEXT NOT NULL,
    berechnet   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS position (
    id          INTEGER PRIMARY KEY,
    stationierung_id INTEGER NOT NULL REFERENCES stationierung(id),
    punkt       TEXT NOT NULL REFERENCES punkt(name),
    system      TEXT NOT NULL CHECK (system IN ('lokal', 'global')),
    x REAL NOT NULL, y REAL NOT NULL, z REAL NOT NULL,
    kovarianz   TEXT,
    UNIQUE (stationierung_id, punkt, system)
);
CREATE INDEX IF NOT EXISTS idx_messung_status ON messung(status);
CREATE INDEX IF NOT EXISTS idx_satz_messung ON satz(messung_id);
CREATE INDEX IF NOT EXISTS idx_messwert_satz ON messwert(satz_id);
CREATE INDEX IF NOT EXISTS idx_stationierung_messung ON stationierung(messung_id);
"""


def _jetzt() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")

def _zeit(t: datetime.datetime) -> str:
    return t.isoformat()

def _json(m) -> str | None:
    return None if m is None else json.dumps(np.asarray(m, dtype=float).tolist())

def _matrix(s: str | None):
    return None if s is None else np.array(json.loads(s))


class Speicher:
    """Zugriff auf die Datenbank. Punkte und Standorte werden zwischengespeichert, damit beim Laden
       immer dieselben Objekte verwendet werden (wichtig für Vergleiche wie `p in ausgeschlossen`)."""

    def __init__(self, pfad: str = STANDARD_PFAD):
        self.pfad = pfad
        os.makedirs(os.path.dirname(os.path.abspath(pfad)), exist_ok=True)
        self.con = sqlite3.connect(pfad)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=FULL")
        self.con.execute("PRAGMA foreign_keys=ON")
        with self.con:
            self.con.executescript(SCHEMA)
        self._punkte: dict[str, Punkt] = {}
        self._standorte: dict[int, Standort] = {}
        self._standort_ids: dict[str, int] = {}
        self._ziel_ids: dict[tuple[str, str], int] = {}

    def schliessen(self):
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.schliessen()

    # =====================================================================================================
    # Parameter (a-priori-Genauigkeiten, Testniveaus, ...)
    # =====================================================================================================

    def setze_parameter(self, name: str, wert):
        with self.con:
            self.con.execute("INSERT INTO parameter (name, wert, geaendert) VALUES (?, ?, ?) "
                             "ON CONFLICT(name) DO UPDATE SET wert = excluded.wert, geaendert = excluded.geaendert",
                             (name, json.dumps(wert), _jetzt()))

    def lade_parameter(self, name: str, standard=None):
        row = self.con.execute("SELECT wert FROM parameter WHERE name = ?", (name,)).fetchone()
        return standard if row is None else json.loads(row["wert"])

    def alle_parameter(self) -> dict:
        return {r["name"]: json.loads(r["wert"]) for r in self.con.execute("SELECT name, wert FROM parameter")}

    # =====================================================================================================
    # Punkte und Sollkoordinaten
    # =====================================================================================================

    def speichere_punkt(self, punkt: Punkt):
        """Legt den Punkt an (falls neu) und hängt alle noch nicht gespeicherten Sollkoordinaten an.
           Vorhandene Sollkoordinaten werden nie überschrieben."""
        alt = self._punkte.get(punkt.name)
        if alt is not None and alt is not punkt:
            raise ValueError(f"Für {punkt.name} ist bereits ein anderes Punkt-Objekt registriert.")
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO punkt (name, x, y, z) VALUES (?, ?, ?, ?)",
                             (punkt.name, *punkt.darstellung.getKoors()))
            for s in punkt.soll_historie:
                self._insert_soll(punkt.name, s)
        self._punkte[punkt.name] = punkt

    def neue_sollkoordinate(self, punkt: Punkt, koordinate: Koordinate | None, gueltig_ab: datetime.datetime,
                            quelle: str = "") -> SollKoordinate:
        """Neue Sollkoordinate am Objekt und in der Datenbank (beides oder nichts)."""
        if punkt.name not in self._punkte:
            self.speichere_punkt(punkt)
        soll = punkt.neue_sollkoordinate(koordinate, gueltig_ab, quelle)
        try:
            with self.con:
                self._insert_soll(punkt.name, soll)
        except Exception:
            punkt.soll_historie.remove(soll)
            raise
        return soll

    def _insert_soll(self, name: str, s: SollKoordinate):
        k = s.koordinate
        xyz = k.getKoors() if k is not None else (None, None, None)
        self.con.execute("INSERT OR IGNORE INTO sollkoordinate (punkt, gueltig_ab, x, y, z, kovarianz, quelle, eingetragen) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (name, _zeit(s.gueltig_ab), *xyz, _json(k.kovarianzmatrix) if k else None, s.quelle, _jetzt()))

    def lade_punkte(self) -> dict[str, Punkt]:
        """Lädt alle Punkte, die noch nicht im Zwischenspeicher sind."""
        for r in self.con.execute("SELECT * FROM punkt"):
            if r["name"] in self._punkte:
                continue
            punkt = Punkt(r["name"], Koordinate(r["x"], r["y"], r["z"], system="global"))
            for s in self.con.execute("SELECT * FROM sollkoordinate WHERE punkt = ? ORDER BY gueltig_ab", (r["name"],)):
                k = None
                if s["x"] is not None:
                    k = Koordinate(s["x"], s["y"], s["z"], kovarianzmatrix=_matrix(s["kovarianz"]), system="global")
                punkt.neue_sollkoordinate(k, datetime.datetime.fromisoformat(s["gueltig_ab"]), s["quelle"])
            self._punkte[punkt.name] = punkt
        return dict(self._punkte)

    def punkt(self, name: str) -> Punkt:
        if name not in self._punkte:
            self.lade_punkte()
        return self._punkte[name]

    # =====================================================================================================
    # Standorte und Ziele
    # =====================================================================================================

    def speichere_standort(self, standort: Standort) -> int:
        """Legt den Standort an bzw. aktualisiert Beschreibung und Ziele (Ziele sind Konfiguration, keine Rohdaten)."""
        for z in standort.ziele:
            if z.punkt.name not in self._punkte:
                self.speichere_punkt(z.punkt)
        k = standort.koordinate
        with self.con:
            self.con.execute("INSERT INTO standort (name, x, y, z, kovarianz, beschreibung) VALUES (?, ?, ?, ?, ?, ?) "
                             "ON CONFLICT(name) DO UPDATE SET x = excluded.x, y = excluded.y, z = excluded.z, "
                             "kovarianz = excluded.kovarianz, beschreibung = excluded.beschreibung",
                             (standort.name, *k.getKoors(), _json(k.kovarianzmatrix), standort.beschreibung))
            sid = self.con.execute("SELECT id FROM standort WHERE name = ?", (standort.name,)).fetchone()["id"]
            for z in standort.ziele:
                self.con.execute("INSERT INTO ziel (standort_id, punkt, hz, vz, prismenkonstante, aktiv) "
                                 "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(standort_id, punkt) DO UPDATE SET "
                                 "hz = excluded.hz, vz = excluded.vz, prismenkonstante = excluded.prismenkonstante, "
                                 "aktiv = excluded.aktiv",
                                 (sid, z.punkt.name, z.hz, z.vz, z.prismenkonstante, int(z.aktiv)))
        self._standorte[sid] = standort
        self._standort_ids[standort.name] = sid
        return sid

    def lade_standort(self, name: str) -> Standort:
        if name in self._standort_ids:
            return self._standorte[self._standort_ids[name]]
        r = self.con.execute("SELECT * FROM standort WHERE name = ?", (name,)).fetchone()
        if r is None:
            raise KeyError(f"Standort {name} nicht in der Datenbank.")
        return self._standort_aus_zeile(r)

    def _standort_von_id(self, sid: int) -> Standort:
        if sid not in self._standorte:
            self._standort_aus_zeile(self.con.execute("SELECT * FROM standort WHERE id = ?", (sid,)).fetchone())
        return self._standorte[sid]

    def _standort_aus_zeile(self, r) -> Standort:
        k = Koordinate(r["x"], r["y"], r["z"], kovarianzmatrix=_matrix(r["kovarianz"]), system="global")
        ziele = [Ziel(self.punkt(z["punkt"]), z["hz"], z["vz"], z["prismenkonstante"], bool(z["aktiv"]))
                 for z in self.con.execute("SELECT * FROM ziel WHERE standort_id = ? ORDER BY id", (r["id"],))]
        standort = Standort(r["name"], k, r["beschreibung"], ziele)
        self._standorte[r["id"]] = standort
        self._standort_ids[standort.name] = r["id"]
        return standort

    def _ziel_id(self, standort: Standort, ziel: Ziel) -> int:
        key = (standort.name, ziel.punkt.name)
        if key not in self._ziel_ids:
            r = self.con.execute("SELECT id FROM ziel WHERE standort_id = ? AND punkt = ?",
                                 (self._standort_ids[standort.name], ziel.punkt.name)).fetchone()
            if r is None:
                raise KeyError(f"Ziel {ziel.punkt.name} ist für {standort.name} nicht gespeichert.")
            self._ziel_ids[key] = r["id"]
        return self._ziel_ids[key]

    # =====================================================================================================
    # Rohdaten während der Messung
    # =====================================================================================================

    def neue_messung(self, messung: Messung) -> int:
        """Legt die Messung mit Status 'laufend' an und verknüpft sie mit diesem Speicher."""
        if messung.id is not None:
            raise ValueError(f"{messung} ist bereits gespeichert (id {messung.id}).")
        if messung.standort.name not in self._standort_ids:
            self.speichere_standort(messung.standort)
        with self.con:
            cur = self.con.execute("INSERT INTO messung (standort_id, zeitstempel, status, geaendert) VALUES (?, ?, ?, ?)",
                                   (self._standort_ids[messung.standort.name], _zeit(messung.zeitstempel),
                                    "laufend", _jetzt()))
        messung.id = cur.lastrowid
        messung.status = "laufend"
        messung.speicher = self
        return messung.id

    def speichere_satz(self, satz: Satz) -> int:
        nr = satz.messung.saetze.index(satz) + 1
        with self.con:
            cur = self.con.execute("INSERT INTO satz (messung_id, nr) VALUES (?, ?)", (satz.messung.id, nr))
        satz.id = cur.lastrowid
        return satz.id

    def speichere_messwert(self, mw: Messwert) -> int:
        if mw.lage == "Mittel":
            raise ValueError("Lagenmittel werden nicht als Rohdaten gespeichert.")
        ziel_id = self._ziel_id(mw.satz.messung.standort, mw.ziel)
        with self.con:
            cur = self.con.execute("INSERT INTO messwert (satz_id, ziel_id, hz, vz, strecke, lage, zeit) "
                                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   (mw.satz.id, ziel_id, mw.hz, mw.vz, mw.strecke, mw.lage, _jetzt()))
        mw.id = cur.lastrowid
        return mw.id

    def setze_status(self, messung: Messung, status: Status):
        if status not in STATUS:
            raise ValueError(f"Ungültiger Status: {status!r}")
        with self.con:
            self.con.execute("UPDATE messung SET status = ?, geaendert = ? WHERE id = ?", (status, _jetzt(), messung.id))
        messung.status = status

    # =====================================================================================================
    # Ergebnisse
    # =====================================================================================================

    def speichere_ergebnis(self, messung: Messung) -> int:
        """Speichert Stationierung und globale Koordinaten als neue Auswertung (eine Transaktion)."""
        st = messung.stationierung
        if st is None:
            raise ValueError(f"{messung} hat keine Stationierung.")
        with self.con:
            cur = self.con.execute(
                "INSERT INTO stationierung (messung_id, tx, ty, tz, rx, ry, rz, sigma_xx, s0_2, globaltest_ok, "
                "anschlusspunkte, ausgeschlossen, berechnet) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (messung.id, *map(float, st.t), float(st.rx), float(st.ry), float(st.rz), _json(st.sigma_xx),
                 float(st.s0_2), int(bool(st.globaltest_ok)), json.dumps([p.name for p in st.anschlusspunkte]),
                 json.dumps([p.name for p in st.ausgeschlossen]), _jetzt()))
            stid = cur.lastrowid
            for pos in messung.positionen:
                k = pos.koordinaten.get("global")
                if k is not None:
                    self.con.execute("INSERT INTO position (stationierung_id, punkt, system, x, y, z, kovarianz) "
                                     "VALUES (?, ?, 'global', ?, ?, ?, ?)",
                                     (stid, pos.punkt.name, *map(float, k.getKoors()), _json(k.kovarianzmatrix)))
        return stid

    # =====================================================================================================
    # Laden
    # =====================================================================================================

    def lade_messung(self, messung_id: int) -> Messung:
        """Baut die Messung mit Sätzen, Rohmesswerten und (falls vorhanden) der letzten Auswertung wieder auf.
           Lagenmittel, Mittelsatz und lokale Koordinaten werden nicht geladen, sondern neu gerechnet."""
        r = self.con.execute("SELECT * FROM messung WHERE id = ?", (messung_id,)).fetchone()
        if r is None:
            raise KeyError(f"Messung {messung_id} nicht in der Datenbank.")
        standort = self._standort_von_id(r["standort_id"])
        messung = Messung(standort, datetime.datetime.fromisoformat(r["zeitstempel"]))
        messung.id = r["id"]
        messung.status = r["status"]

        ziele = {z.punkt.name: z for z in standort.ziele}
        for s in self.con.execute("SELECT * FROM satz WHERE messung_id = ? ORDER BY nr", (messung_id,)).fetchall():
            satz = messung.neuer_satz()
            satz.id = s["id"]
            for m in self.con.execute("SELECT m.*, z.punkt FROM messwert m JOIN ziel z ON z.id = m.ziel_id "
                                      "WHERE m.satz_id = ? ORDER BY m.id", (s["id"],)):
                mw = satz.neuer_messwert(ziele[m["punkt"]], m["hz"], m["vz"], m["strecke"], m["lage"])
                mw.id = m["id"]

        st = self.con.execute("SELECT * FROM stationierung WHERE messung_id = ? ORDER BY id DESC LIMIT 1",
                              (messung_id,)).fetchone()
        if st is not None:
            messung.stationierung = Stationierung(
                t=(st["tx"], st["ty"], st["tz"]), rx=st["rx"], ry=st["ry"], rz=st["rz"],
                sigma_xx=_matrix(st["sigma_xx"]), s0_2=st["s0_2"], globaltest_ok=bool(st["globaltest_ok"]),
                anschlusspunkte=[self.punkt(n) for n in json.loads(st["anschlusspunkte"])],
                ausgeschlossen=[self.punkt(n) for n in json.loads(st["ausgeschlossen"])])
            for p in self.con.execute("SELECT * FROM position WHERE stationierung_id = ?", (st["id"],)):
                k = Koordinate(p["x"], p["y"], p["z"], kovarianzmatrix=_matrix(p["kovarianz"]), system=p["system"])
                pos = messung.position_von(self.punkt(p["punkt"]))
                if pos is None:
                    messung.add_position(Position(k, self.punkt(p["punkt"])))
                else:
                    pos.set_koordinate(k)

        messung.speicher = self      # erst jetzt, damit beim Aufbau nichts erneut gespeichert wird
        return messung

    def messungen(self, status: Status | None = None, standort: str | None = None) -> list[sqlite3.Row]:
        """Übersicht (id, standort, zeitstempel, status, letzte_aktivitaet, ausgewertet) ohne Objekte zu laden."""
        sql = ("SELECT m.id, s.name AS standort, m.zeitstempel, m.status, "
               "COALESCE((SELECT MAX(w.zeit) FROM messwert w JOIN satz sa ON sa.id = w.satz_id "
               "          WHERE sa.messung_id = m.id), m.zeitstempel) AS letzte_aktivitaet, "
               "EXISTS(SELECT 1 FROM stationierung st WHERE st.messung_id = m.id) AS ausgewertet "
               "FROM messung m JOIN standort s ON s.id = m.standort_id WHERE 1=1")
        args = []
        if status is not None:
            sql += " AND m.status = ?"
            args.append(status)
        if standort is not None:
            sql += " AND s.name = ?"
            args.append(standort)
        return self.con.execute(sql + " ORDER BY m.zeitstempel", args).fetchall()

    def pruefe_beim_start(self, max_alter: datetime.timedelta = datetime.timedelta(minutes=30)) -> dict[str, list]:
        """Sichtet unfertige Messungen beim Programmstart:
           'fortsetzen':       laufend und jünger als max_alter (fehlende Ziele nachmessen)
           'auswerten':        gemessen oder abgebrochen, aber ohne Stationierung (ältere laufende werden hier
                               als abgebrochen markiert und ebenfalls aufgenommen)
           'nicht_auswertbar': Übersicht der fehlgeschlagenen Epochen"""
        jetzt = datetime.datetime.now()
        fortsetzen = []
        for r in self.messungen("laufend"):
            m = self.lade_messung(r["id"])
            if jetzt - datetime.datetime.fromisoformat(r["letzte_aktivitaet"]) < max_alter:
                fortsetzen.append(m)
            else:
                self.setze_status(m, "abgebrochen")
        auswerten = [self.lade_messung(r["id"]) for st in ("gemessen", "abgebrochen")
                     for r in self.messungen(st) if not r["ausgewertet"]]
        return {"fortsetzen": fortsetzen, "auswerten": auswerten,
                "nicht_auswertbar": self.messungen("nicht auswertbar")}

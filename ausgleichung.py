from __future__ import annotations
import numpy as np
import sympy as sp
from scipy.stats import chi2, norm
from messung import Messung, Stationierung


""" Ausgleichung der Stationierung im Gauß-Markov-Modell (Transformation lokal -> global, 6 Parameter, kein Maßstab)

    Beobachtungen L:  lokale Koordinaten der Anschlusspunkte (aus lokaleKoordinaten()) mit Kovarianzmatrix
    Unbekannte X:     tx, ty, tz, rx, ry, rz
    Konstanten:       globale Sollkoordinaten der Anschlusspunkte (werden als fehlerfrei angenommen)

    Beobachtungsgleichung:
        x_i = R^T · (X_i - t)        mit R = Rz(rz) · Ry(ry) · Rx(rx)

    Konventionen wie in auswertung.py: x = Rechtswert, y = Hochwert, z = Höhe, Hz von y nach x im Uhrzeigersinn.
    rz ist die Orientierung (Richtungswinkel global = Hz lokal + rz, im Uhrzeigersinn).
    rx, ry sind Kippungen um die x- bzw. y-Achse (rechtshändig). Alle Winkel in rad, alle Strecken in m."""


class Ausgleichung:

    def __init__(self, messung: Messung,
                 alpha: float = 0.05,          # Irrtumswahrscheinlichkeit Globaltest
                 alpha_nv: float = 0.001,      # Irrtumswahrscheinlichkeit normierte Verbesserungen
                 toleranz: float = 1e-6,       # [m] Schlussprobe als Konvergenzkriterium
                 max_iter: int = 20):
        self.messung = messung
        self.alpha = alpha
        self.alpha_nv = alpha_nv
        self.toleranz = toleranz
        self.max_iter = max_iter
        self.ausgeschlossen = []               # Anschlusspunkte, die wegen des Globaltests ausgeschlossen wurden

    def ausgleichen(self):
        """Führt alle Schritte nacheinander aus. Fällt der Globaltest durch, wird der Anschlusspunkt mit der
           größten punktweisen Testgröße ausgeschlossen (für diese Messung nur noch Objektpunkt) und neu
           gerechnet – bis der Globaltest besteht oder weniger als 4 Anschlusspunkte übrig sind.
           Anschließend werden die Stationierung in der Messung gespeichert und die globalen Koordinaten
           aller Positionen berechnet."""
        self.ausgeschlossen = []

        while True:
            self.lade_beobachtungen()
            self.stochastisches_modell()
            self.funktionales_modell()
            self.iteration()
            self.globaltest()
            self.normierte_verbesserungen()
            self.punkttest()
            print(f"Globaltest: T = {self.T:.2f}, k = {self.k_global:.2f} -> "
                  f"{'bestanden' if self.globaltest_ok else 'NICHT bestanden'}")

            if self.globaltest_ok or self.anz < 4:
                break

            punkt = self.punkte[np.argmax(self.T_punkt)]
            print(f"Schließe Anschlusspunkt {punkt.name} aus (größte Testgröße T = {np.max(self.T_punkt):.2f}), rechne neu.\n")
            self.ausgeschlossen.append(punkt)

        if not self.globaltest_ok:
            print("WARNUNG: Globaltest auch mit den verbleibenden 3 Anschlusspunkten nicht bestanden.")
        self.bericht()

        self.messung.stationierung = Stationierung(
            t=tuple(self.x_dach[0:3]), rx=self.x_dach[3], ry=self.x_dach[4], rz=self.x_dach[5],
            sigma_xx=self.sigma0_2 * self.Q_xx, s0_2=self.s0_2, globaltest_ok=self.globaltest_ok,
            anschlusspunkte=list(self.punkte), ausgeschlossen=list(self.ausgeschlossen))
        self.messung.berechne_globale_koordinaten()

    # =====================================================================================================
    # Beobachtungsvektor L, Sollkoordinaten und Näherungswerte des Parametervektors X0
    # =====================================================================================================

    def lade_beobachtungen(self):
        zp = self.messung.zeitstempel
        self.punkte = [p for p in self.messung.koordinaten("lokal")
                       if p.ist_anschlusspunkt(zp) and p not in self.ausgeschlossen]
        self.anz = len(self.punkte)
        if self.anz < 3:
            raise ValueError(f"Nur {self.anz} Anschlusspunkte. Für Redundanz > 0 sind mindestens 3 nötig.")

        lokal = [self.messung.position_von(p).koordinaten["lokal"] for p in self.punkte]
        soll = [p.sollkoordinate_zu(zp).koordinate for p in self.punkte]
        namen = [p.name for p in self.punkte]

        # L = [x1..xn, y1..yn, z1..zn]
        self.L = np.array([k.x for k in lokal] + [k.y for k in lokal] + [k.z for k in lokal])
        self.L_namen = [f"x {n}" for n in namen] + [f"y {n}" for n in namen] + [f"z {n}" for n in namen]

        # Kovarianzmatrizen der lokalen Koordinaten je Punkt (3x3)
        self.Q_lokal = [np.array(k.kovarianzmatrix, dtype=float) for k in lokal]

        # Sollkoordinaten (fehlerfrei), Zeile i = Punkt i
        self.X_soll = np.array([k.getKoors() for k in soll])

        # Näherungswerte: Kippungen 0, rz als Mittelwert der Richtungswinkeldifferenzen global - lokal
        # (Richtungswinkel vom jeweiligen Schwerpunkt aus), t aus den Schwerpunkten
        x_lok = np.array([k.getKoors() for k in lokal])
        dx = x_lok - x_lok.mean(axis=0)
        dX = self.X_soll - self.X_soll.mean(axis=0)
        d = (np.arctan2(dX[:, 0], dX[:, 1]) - np.arctan2(dx[:, 0], dx[:, 1])) % (2 * np.pi)
        rz0 = (d[0] + np.mean((d - d[0] + np.pi) % (2 * np.pi) - np.pi)) % (2 * np.pi)   # Mittel, Sprung 0/2π abgefangen
        R0 = np.array([[np.cos(rz0), np.sin(rz0), 0], [-np.sin(rz0), np.cos(rz0), 0], [0, 0, 1]])
        t0 = self.X_soll.mean(axis=0) - R0 @ x_lok.mean(axis=0)

        # X0 = [tx, ty, tz, rx, ry, rz]
        self.X0 = np.array([*t0, 0.0, 0.0, rz0])
        self.X_namen = ["tx", "ty", "tz", "rx", "ry", "rz"]

        print(f"{self.anz} Anschlusspunkte geladen: {', '.join(namen)}")

    # =====================================================================================================
    # Stochastisches Modell Sigma_LL, Q_LL, P mit sigma0² = 1
    # =====================================================================================================

    def stochastisches_modell(self):
        n = self.anz
        self.sigma0_2 = 1.0
        self.Sigma_LL = np.zeros((3 * n, 3 * n))

        for i in range(n):
            idx = [i, n + i, 2 * n + i]                  # Zeilen von x_i, y_i, z_i in L
            self.Sigma_LL[np.ix_(idx, idx)] = self.Q_lokal[i]

        self.Q_LL = self.Sigma_LL / self.sigma0_2
        self.P = np.linalg.inv(self.Q_LL)

    # =====================================================================================================
    # FUNKTIONALES MODELL: Beobachtungsgleichungen und A-Matrix
    # =====================================================================================================

    def funktionales_modell(self):
        n = self.anz
        tx, ty, tz, rx, ry, rz = sp.symbols("tx ty tz rx ry rz")
        self.X_sym = [tx, ty, tz, rx, ry, rz]

        Rx = sp.Matrix([[1, 0, 0], [0, sp.cos(rx), -sp.sin(rx)], [0, sp.sin(rx), sp.cos(rx)]])
        Ry = sp.Matrix([[sp.cos(ry), 0, sp.sin(ry)], [0, 1, 0], [-sp.sin(ry), 0, sp.cos(ry)]])
        Rz = sp.Matrix([[sp.cos(rz), sp.sin(rz), 0], [-sp.sin(rz), sp.cos(rz), 0], [0, 0, 1]])   # im Uhrzeigersinn
        R = Rz * Ry * Rx
        t = sp.Matrix([tx, ty, tz])

        # lokale Koordinaten aus Unbekannten und (festen) Sollkoordinaten: x_i = R^T · (X_i - t)
        lok = [R.T * (sp.Matrix(self.X_soll[i]) - t) for i in range(n)]

        # gleiche Reihenfolge wie L: [x1..xn, y1..yn, z1..zn]
        self.F_sym = sp.Matrix([l[0] for l in lok] + [l[1] for l in lok] + [l[2] for l in lok])
        self.A_sym = self.F_sym.jacobian(self.X_sym)

        # in numerische Funktionen umwandeln: f(X) -> L,  A(X) -> Designmatrix
        self.f = sp.lambdify(self.X_sym, self.F_sym, "numpy")
        self.A_f = sp.lambdify(self.X_sym, self.A_sym, "numpy")

    # =====================================================================================================
    # ITERATIVE LÖSUNG 
    # =====================================================================================================

    def iteration(self):
        x0 = self.X0.copy()

        for it in range(1, self.max_iter + 1):
            A = np.array(self.A_f(*x0), dtype=float)                 # Designmatrix an der Stelle x0
            l0 = np.array(self.f(*x0), dtype=float).flatten()        # L aus Näherungswerten
            dl = self.L - l0                                         # gekürzter Beobachtungsvektor
            N = A.T @ self.P @ A                                     # Normalgleichungsmatrix
            rs = A.T @ self.P @ dl                                   # rechte Seite
            dx = np.linalg.solve(N, rs)                              # Zuschläge
            x_dach = x0 + dx                                         # ausgeglichene Parameter
            v = A @ dx - dl                                          # Verbesserungen

            # Schlussprobe: L + v muss mit f(x_dach) übereinstimmen
            schlussprobe = np.max(np.abs(self.L + v - np.array(self.f(*x_dach), dtype=float).flatten()))
            print(f"Iteration {it}: max|dx| = {np.max(np.abs(dx)):.3e}, Schlussprobe = {schlussprobe:.3e} m")

            if schlussprobe < self.toleranz:
                break
            x0 = x_dach
        else:
            raise RuntimeError(f"Keine Konvergenz nach {self.max_iter} Iterationen.")

        self.iterationen = it
        self.A = A
        self.N = N
        self.x_dach = x_dach
        self.v = v
        self.L_dach = self.L + v
        self.Q_xx = np.linalg.inv(N)                                  # Kofaktoren der Parameter
        self.Q_vv = self.Q_LL - A @ self.Q_xx @ A.T                   # Kofaktoren der Verbesserungen

    # =====================================================================================================
    # GLOBALTEST (χ²-Test der Varianz der Gewichtseinheit)
    # =====================================================================================================

    def globaltest(self):
        self.r = len(self.L) - len(self.X0)                           # Redundanz
        self.vTPv = self.v @ self.P @ self.v
        self.s0_2 = self.vTPv / self.r                                # empirische Varianz der Gewichtseinheit
        self.T = self.vTPv / self.sigma0_2                            # Testgröße, χ²-verteilt mit r Freiheitsgraden
        self.k_global = chi2.ppf(1 - self.alpha, self.r)              # kritischer Wert
        self.globaltest_ok = self.T <= self.k_global

    # =====================================================================================================
    # 6. NORMIERTE VERBESSERUNGEN
    # =====================================================================================================

    def normierte_verbesserungen(self):
        self.r_i = np.diag(self.Q_vv @ self.P)                        # Redundanzanteile
        self.s_v = np.sqrt(self.sigma0_2 * np.abs(np.diag(self.Q_vv)))  # Standardabweichung der Verbesserungen
        self.NV = np.abs(self.v) / self.s_v                           # normierte Verbesserungen
        self.k_nv = norm.ppf(1 - self.alpha_nv / 2)                   # kritischer Wert (zweiseitig)
        self.auffaellig = [(self.L_namen[i], self.NV[i]) for i in np.argsort(-self.NV) if self.NV[i] > self.k_nv]

    # =====================================================================================================
    # PUNKTWEISER AUSREISSERTEST
    # =====================================================================================================

    def punkttest(self):
        """Testet für jeden Anschlusspunkt die Hypothese einer 3D-Verschiebung seiner lokalen Koordinate:
           T_i = (P·v)_i^T · [(P·Q_vv·P)_ii]^-1 · (P·v)_i / sigma0²,  χ²-verteilt mit 3 Freiheitsgraden.
           (P·Q_vv·P)_ii ist der 3x3-Block der Beobachtungen x_i, y_i, z_i. Bei 3 Anschlusspunkten ist dieser
           Block singulär (eine Verschiebungsrichtung ist nicht erkennbar), daher die Pseudoinverse."""
        n = self.anz
        Pv = self.P @ self.v
        M = self.P @ self.Q_vv @ self.P
        self.T_punkt = np.zeros(n)
        for i in range(n):
            idx = [i, n + i, 2 * n + i]
            self.T_punkt[i] = Pv[idx] @ np.linalg.pinv(M[np.ix_(idx, idx)]) @ Pv[idx] / self.sigma0_2
        self.k_punkt = chi2.ppf(1 - self.alpha_nv, 3)

    # =====================================================================================================
    # Ausgabe
    # =====================================================================================================

    def bericht(self):
        s_x = np.sqrt(self.sigma0_2 * np.diag(self.Q_xx))
        rho_mgon = 200_000 / np.pi
        print(f"\nAusgleichung {self.messung}: {self.iterationen} Iterationen, n = {len(self.L)}, "
              f"u = {len(self.X0)}, r = {self.r}")
        print(f"  Anschlusspunkte: {', '.join(p.name for p in self.punkte)}")
        if self.ausgeschlossen:
            print(f"  Ausgeschlossen:  {', '.join(p.name for p in self.ausgeschlossen)}")
        for i in range(3):
            print(f"  {self.X_namen[i]} = {self.x_dach[i]:14.4f} m     s = {s_x[i] * 1000:.2f} mm")
        for i in range(3, 6):
            print(f"  {self.X_namen[i]} = {self.x_dach[i] * rho_mgon / 1000:14.5f} gon   s = {s_x[i] * rho_mgon:.2f} mgon")
        print(f"  s0² = {self.s0_2:.3f},  Globaltest: T = {self.T:.2f} {'<=' if self.globaltest_ok else '>'} "
              f"k = {self.k_global:.2f}  -> {'bestanden' if self.globaltest_ok else 'NICHT bestanden'}")
        print(f"  Punkttest (k = {self.k_punkt:.2f}): "
              + ", ".join(f"{p.name}: {T:.2f}{' !' if T > self.k_punkt else ''}" for p, T in zip(self.punkte, self.T_punkt)))
        if self.auffaellig:
            print(f"  Auffällige Beobachtungen (NV > {self.k_nv:.2f}):")
            for name, nv in self.auffaellig:
                print(f"    {name}: NV = {nv:.2f}")
        else:
            print(f"  Keine normierte Verbesserung > {self.k_nv:.2f}")
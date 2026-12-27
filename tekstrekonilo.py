#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tekstrekonilo — grafika OCR-ilo por la gazetoj de BitArkivo.

Reproduktas la OCR/PDF-A-parton de gazetoj/TODO/archivar_revistas_llm.md:
ocrmypdf + tesseract (defaŭlte «epo»), eligo PDF/A-2 en <Gazeto>/_pdfa/,
protokolo _progreso.log (tail -f), ≤ celo% de la CPU per nice -n 10 kaj
OMP_THREAD_LIMIT=1, notify-send kaj (laŭvole) systemctl suspend je la fino.

Lanĉo:  /usr/bin/python3 tekstrekonilo.py [dosierujo|PDF ...]
"""
import datetime
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.parse
from tkinter import filedialog, messagebox, simpledialog, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kerno  # noqa: E402

# Treni-kaj-faligi (drag & drop) el la dosieradministrilo: tkinterdnd2 0.7.0
# (MIT), kunmetita en ./tkinterdnd2/ (nur la linuksa x64-parto de tkdnd).
# Se ĝi ne ŝargeblas, la aplikaĵo funkcias normale, nur sen faligado.
try:
    from tkinterdnd2 import COPY as DND_COPY, DND_FILES, TkinterDnD
except Exception:  # noqa: BLE001
    TkinterDnD = None
    DND_FILES = "DND_Files"
    DND_COPY = "copy"

KOLUMNOJ = (
    ("marko", "✔", 34),
    ("nomo", "Nomo", 300),
    ("speco", "Speco", 60),
    ("paĝoj", "Paĝoj", 55),
    ("bildoj", "Bildoj", 120),
    ("ocr", "OCR", 210),
    ("lingvoj", "Lingvoj", 110),
    ("progreso", "Progreso", 220),
    ("stato", "Stato", 200),
    ("antaŭ", "Antaŭ (MB)", 85),
    ("post", "Post (MB)", 85),
)


def malkodi_faligitajn(datumoj, dividi_liston):
    """Transformas la datumojn de faligo (tkdnd «DND_Files») al lokaj vojoj.

    datumoj estas Tcl-listo: eroj kun spacoj estas inter {…}, kaj iuj
    fontoj donas URI-ojn file://… (procente koditajn). dividi_liston estas
    tk.splitlist. Redonas liston de vojoj (sen duoblaĵoj, laŭorde).
    """
    if isinstance(datumoj, (list, tuple)):
        eroj = [str(d) for d in datumoj]
    else:
        try:
            eroj = [str(d) for d in dividi_liston(datumoj)]
        except Exception:  # noqa: BLE001
            eroj = str(datumoj).splitlines()
    vojoj, viditaj = [], set()
    for ero in eroj:
        ero = ero.strip("\r\n")
        if not ero or ero.startswith("#") or ero in ("copy", "cut"):
            continue          # komentoj / kaplinio de x-special/gnome-copied-files
        if ero.lower().startswith("file:"):
            parto = urllib.parse.urlsplit(ero)
            ero = urllib.parse.unquote(parto.path)
            if parto.netloc and parto.netloc.lower() != "localhost":
                ero = "//" + parto.netloc + ero
        if not ero:
            continue
        ero = os.path.abspath(os.path.expanduser(ero))
        if ero not in viditaj:
            viditaj.add(ero)
            vojoj.append(ero)
    return vojoj


BAZA_TITOLO = "Tekstrekonilo — OCR por BitArkivo"


def formati_daŭron(sekundoj):
    """Mallonga daŭro por la fenestra titolo: <1m, 14m, 2h05m."""
    sekundoj = max(0.0, float(sekundoj))
    if sekundoj < 60.0:
        return "<1m"
    minutoj = int(round(sekundoj / 60.0))
    if minutoj < 60:
        return "%dm" % minutoj
    horoj, rest_min = divmod(minutoj, 60)
    return "%dh%02dm" % (horoj, rest_min)


def formati_finhoron(fino, nun=None):
    """Horo de fino; inkluzivas la tagon se ĝi ne estas hodiaŭ."""
    nun = nun or datetime.datetime.now()
    if fino.date() == nun.date():
        return fino.strftime("%H:%M")
    if fino.date() == nun.date() + datetime.timedelta(days=1):
        return "morgaŭ " + fino.strftime("%H:%M")
    return fino.strftime("%Y-%m-%d %H:%M")


def _ero_preterlasita(ero):
    stato = getattr(ero, "stato", "") or ""
    return (stato.startswith(("preterlasita", "eligo jam ekzistas"))
            or stato == "neniu bildo")


def _ero_farita(ero):
    stato = getattr(ero, "stato", "") or ""
    return stato.startswith(("farita", "reduktita")) or getattr(ero, "progreso", 0.0) >= 1.0


class EtaKalkulilo:
    """Kalkulas la progreson kaj antaŭviditan finon (ETA) por la tuta vico.

    Uzas mezuritan rapidon laŭ paĝoj se ĉiuj aktivaj eroj havas paĝnombron,
    alie laŭ dosieroj. Ne kalkulas paŭzitan tempon nek preterlasitajn erojn.
    """

    def __init__(self, etikedo="OCR", min_sekundoj=5.0, nun_mono=None):
        self.etikedo = etikedo
        self.min_sekundoj = float(min_sekundoj)
        self.aktiva_sek = 0.0
        self._lasta_tik = time.monotonic() if nun_mono is None else float(nun_mono)

    def _sumi_laboron(self, eroj):
        aktivaj = [e for e in eroj if not _ero_preterlasita(e)]
        tuta_eroj = len(aktivaj)
        pretaj = sum(1 for e in aktivaj if _ero_farita(e) or e.stato == "ERARO")
        faritaj = sum(1 for e in aktivaj if _ero_farita(e))
        uzas_paĝojn = bool(aktivaj) and all(getattr(e, "paĝoj", 0) > 0 for e in aktivaj)

        laborita = 0.0
        restanta = 0.0
        tuta_laboro = 0.0
        realaj_paĝoj = 0

        for e in aktivaj:
            prog = max(0.0, min(1.0, float(getattr(e, "progreso", 0.0))))
            pezo = float(e.paĝoj) if uzas_paĝojn else 1.0
            if _ero_farita(e):
                laborita += pezo
                tuta_laboro += pezo
                if uzas_paĝojn:
                    realaj_paĝoj += e.paĝoj
            elif e.stato == "ERARO":
                far = pezo * prog
                laborita += far
                tuta_laboro += far
                if uzas_paĝojn:
                    realaj_paĝoj += getattr(e, "farita_paĝoj", 0)
            else:
                far = pezo * prog
                laborita += far
                restanta += pezo - far
                tuta_laboro += pezo
                if uzas_paĝojn:
                    realaj_paĝoj += getattr(e, "farita_paĝoj", 0)

        return {
            "tuta_eroj": tuta_eroj,
            "pretaj": pretaj,
            "faritaj": faritaj,
            "uzas_paĝojn": uzas_paĝojn,
            "laborita": laborita,
            "restanta": restanta,
            "tuta_laboro": tuta_laboro,
            "realaj_paĝoj": realaj_paĝoj,
        }

    def ĝisdatigi(self, eroj, paŭzita=False, nun_mono=None, nun_dt=None):
        nun_m = time.monotonic() if nun_mono is None else float(nun_mono)
        dt = nun_m - self._lasta_tik
        self._lasta_tik = nun_m
        if not paŭzita and dt > 0.0:
            self.aktiva_sek += dt

        s = self._sumi_laboron(eroj)
        if s["tuta_laboro"] > 0.0:
            procento = int(round(100.0 * s["laborita"] / s["tuta_laboro"]))
            if s["restanta"] > 1e-6:
                procento = min(99, procento)
            procento = max(0, min(100, procento))
        else:
            procento = 0

        kapo = "Tekstrekonilo — %s %d%% (%d/%d)" % (
            self.etikedo, procento, s["pretaj"], s["tuta_eroj"])

        if paŭzita:
            return "%s · paŭzita" % kapo

        sufiĉe_tempo = self.aktiva_sek >= self.min_sekundoj
        if s["uzas_paĝojn"]:
            min_paĝoj = 2 if s["tuta_laboro"] >= 4 else 1
            sufiĉe_laboro = s["realaj_paĝoj"] >= min_paĝoj and s["laborita"] > 0.0
        else:
            sufiĉe_laboro = s["laborita"] >= 0.5 or s["faritaj"] >= 1

        if sufiĉe_tempo and sufiĉe_laboro and s["laborita"] > 0.0:
            rapido = s["laborita"] / self.aktiva_sek
            restas = s["restanta"] / rapido
            nun_d = nun_dt or datetime.datetime.now()
            fino = nun_d + datetime.timedelta(seconds=restas)
            return "%s · ETA %s (restas %s)" % (
                kapo, formati_finhoron(fino, nun_d), formati_daŭron(restas))

        return "%s · kalkulas ETA…" % kapo


class Tekstrekonilo:
    def __init__(self, radiko):
        self.radiko = radiko
        self._lasta_titolo = BAZA_TITOLO
        radiko.title(BAZA_TITOLO)
        radiko.geometry("1480x820")
        radiko.minsize(900, 560)

        self.eroj = []
        self.eroj_laŭ_iid = {}
        self.radika_dosierujo = None
        self.propra_eliga_dosierujo = None
        self.planilo = None
        self.reduktisto = None
        self.vico = queue.Queue()
        self.protokolo = kerno.Protokolo(os.path.join(
            "/tmp", "tekstrekonilo_%s.log" % os.environ.get("USER", "uzanto")))
        self.vosto_vojo = None
        self.vosto_pozicio = 0
        self._ĝisdatigotaj = set()
        self.stato_konservenda = None
        self.eta_kalkulilo = None
        self._lasta_titola_ĝisdatigo = 0.0

        # Variabloj de la supraj elektiloj
        self.var_dormigi = tk.BooleanVar(value=False)
        self.var_sono = tk.BooleanVar(value=True)
        self.var_devigi = tk.BooleanVar(value=False)
        self.var_mrc = tk.BooleanVar(value=False)
        self.var_epo_nor_txt = tk.BooleanVar(value=True)
        self.var_verapdf = tk.BooleanVar(value=os.path.exists(kerno.VERAPDF))
        # «Sono post fino» kaj «Sciigo» estas unu sola elektilo
        self.var_sciigo = self.var_sono
        self.var_lingvoj = tk.StringVar(value=kerno.DEFAŬLTAJ_LINGVOJ)
        self.var_cpu = tk.DoubleVar(value=80.0)
        self.var_stato = tk.StringVar(value="Malfermu dosierujon aŭ PDF-on (menuo «Malfermi»).")

        self._konstrui_menuon()
        self._konstrui_suprajn()
        self._konstrui_centron()
        self._konstrui_malsupron()
        # Ĉe la lanĉo la panelo estu tute malplena: nur linioj de nun.
        self._ŝanĝi_vostan_dosieron(self.protokolo.vojo, nur_novajn=True)
        self._agordi_faligon()

        radiko.protocol("WM_DELETE_WINDOW", self.fermi)
        radiko.after(150, self._prilabori_vicon)
        radiko.after(300, self._legi_voston)
        threading.Thread(target=self._kontroli_ilojn, daemon=True).start()

    # ------------------------------------------------------------------
    # Konstruado de la fenestro
    # ------------------------------------------------------------------
    def _konstrui_menuon(self):
        menuo = tk.Menu(self.radiko)
        malfermi = tk.Menu(menuo, tearoff=False)
        malfermi.add_command(label="Malfermi dosierujon…", accelerator="Ctrl+O",
                             command=self.malfermi_dosierujon)
        malfermi.add_command(label="Malfermi PDF-on…", accelerator="Ctrl+P",
                             command=self.malfermi_pdfon)
        malfermi.add_separator()
        malfermi.add_command(label="Reanalizi ĉion", command=self.reanalizi_ĉion)
        malfermi.add_separator()
        malfermi.add_command(label="Eliri", accelerator="Ctrl+Q", command=self.fermi)
        menuo.add_cascade(label="Malfermi", menu=malfermi)

        agordoj = tk.Menu(menuo, tearoff=False)
        agordoj.add_command(label="Elekti eliran dosierujon…", command=self.elekti_eligon)
        agordoj.add_command(label="Uzi la defaŭltan eliran dosierujon (_pdfa)",
                            command=self.defaŭlta_eligo)
        agordoj.add_separator()
        agordoj.add_checkbutton(label="Kontroli PDF/A per veraPDF", variable=self.var_verapdf)
        agordoj.add_checkbutton(label="Sono kaj sciigo (notify-send) post fino",
                                variable=self.var_sono)
        agordoj.add_checkbutton(label="Devigi re-OCR (--force-ocr)", variable=self.var_devigi)
        agordoj.add_checkbutton(
            label="Kunpremo per tavoloj (MRC, Mixed Raster Content), ne plata bildo",
            variable=self.var_mrc)
        menuo.add_cascade(label="Agordoj", menu=agordoj)

        helpo = tk.Menu(menuo, tearoff=False)
        helpo.add_command(label="Kiel instali lingvojn de tesseract",
                          command=lambda: self._montri_instaladon(["deu", "ita"]))
        helpo.add_command(label="Pri Tekstrekonilo", command=self.pri)
        menuo.add_cascade(label="Helpo", menu=helpo)
        self.radiko.config(menu=menuo)
        self.radiko.bind_all("<Control-o>", lambda e: self.malfermi_dosierujon())
        self.radiko.bind_all("<Control-p>", lambda e: self.malfermi_pdfon())
        self.radiko.bind_all("<Control-q>", lambda e: self.fermi())

    def _konstrui_suprajn(self):
        supro = ttk.Frame(self.radiko, padding=(8, 6, 8, 2))
        supro.pack(fill="x")

        vico1 = ttk.Frame(supro)
        vico1.pack(fill="x")
        ttk.Checkbutton(vico1, text="Dormigi komputilon post fino",
                        variable=self.var_dormigi).pack(side="left")
        ttk.Checkbutton(vico1, text="Sono kaj sciigo post fino",
                        variable=self.var_sono).pack(side="left", padx=(14, 0))
        ttk.Checkbutton(vico1, text="Devigi re-OCR",
                        variable=self.var_devigi).pack(side="left", padx=(14, 0))
        ttk.Checkbutton(vico1, text="Kontroli PDF/A (veraPDF)",
                        variable=self.var_verapdf).pack(side="left", padx=(14, 0))

        vico1b = ttk.Frame(supro)
        vico1b.pack(fill="x", pady=(4, 0))
        ttk.Checkbutton(
            vico1b,
            text="Uzi kunpremon per tavoloj (MRC, Mixed Raster Content), ne platan bildon",
            variable=self.var_mrc).pack(side="left")
        ttk.Checkbutton(
            vico1b,
            text="Krei *.ocr.<lingvoj>.*.txt",
            variable=self.var_epo_nor_txt).pack(side="left", padx=(14, 0))

        vico2 = ttk.Frame(supro)
        vico2.pack(fill="x", pady=(6, 0))
        ttk.Label(vico2, text="Lingvoj por rekoni:").pack(side="left")
        self.eniro_lingvoj = ttk.Entry(vico2, textvariable=self.var_lingvoj, width=22)
        self.eniro_lingvoj.pack(side="left", padx=(4, 4))
        self.eniro_lingvoj.bind("<FocusOut>", lambda e: self._normigi_ĝeneralajn())
        self.eniro_lingvoj.bind("<Return>", lambda e: self._normigi_ĝeneralajn())
        ttk.Label(vico2, text="CPU:").pack(side="left", padx=(20, 0))
        self.etikedo_cpu_nuna = ttk.Label(vico2, text="(nuna — %)", width=11, anchor="center")
        self.etikedo_cpu_nuna.pack(side="left", padx=(2, 2))
        self.skalo = ttk.Scale(vico2, from_=20, to=90, variable=self.var_cpu,
                               orient="horizontal", length=220, command=self._skalo_movita)
        self.skalo.pack(side="left", padx=4)
        self.etikedo_cpu = ttk.Label(vico2, text="", width=34)
        self.etikedo_cpu.pack(side="left")
        self._skalo_movita()
        self._cpu_mezurilo = kerno.CpuMezurilo()
        self._cpu_post = self.radiko.after(1200, self._mezuri_cpu_nunan)

        vico3 = ttk.Frame(supro)
        vico3.pack(fill="x", pady=(6, 2))
        self.butono_rekoni = ttk.Button(vico3, text="OCR", command=self.rekoni)
        self.butono_rekoni.pack(side="left")
        self.butono_redukti = ttk.Button(vico3, text="⬇ Redukti bildojn",
                                         command=self.redukti_bildojn)
        self.butono_redukti.pack(side="left", padx=(6, 0))
        self.butono_ocr_txt = ttk.Button(vico3, text="Krei ocr.txt", command=self.krei_ocr_txt)
        self.butono_ocr_txt.pack(side="left", padx=(6, 0))
        self.butono_metadatumoj = ttk.Button(vico3, text="Legi metadatumojn",
                                             command=self.legi_metadatumojn)
        self.butono_metadatumoj.pack(side="left", padx=(6, 0))
        self.butono_haltigi = ttk.Button(vico3, text="■ Haltigi", command=self.haltigi,
                                         state="disabled")
        self.butono_haltigi.pack(side="left", padx=(6, 18))
        ttk.Button(vico3, text="Marki ĉiujn", command=lambda: self.marki_ĉiujn(True)).pack(side="left")
        ttk.Button(vico3, text="Malmarki ĉiujn",
                   command=lambda: self.marki_ĉiujn(False)).pack(side="left", padx=4)
        ttk.Button(vico3, text="Aŭtodetekti lingvojn (elektitaj)",
                   command=self.aŭtodetekti_elektitajn).pack(side="left", padx=(18, 0))
        self.etikedo_eligo = ttk.Label(vico3, text="", foreground="#555")
        self.etikedo_eligo.pack(side="right")

    def _konstrui_centron(self):
        self.paneo = ttk.PanedWindow(self.radiko, orient="vertical")
        self.paneo.pack(fill="both", expand=True, padx=8, pady=4)

        kadro = ttk.Frame(self.paneo)
        self.kadro_listo = kadro
        self.arbo = ttk.Treeview(kadro, columns=[k[0] for k in KOLUMNOJ],
                                 show="headings", selectmode="extended")
        for nomo, titolo, larĝo in KOLUMNOJ:
            self.arbo.heading(nomo, text=titolo)
            self.arbo.column(nomo, width=larĝo, minwidth=30,
                             stretch=nomo in ("nomo", "ocr", "stato"),
                             anchor="e" if nomo in ("antaŭ", "post") else
                             ("center" if nomo in ("marko", "paĝoj", "speco") else "w"))
        rul = ttk.Scrollbar(kadro, orient="vertical", command=self.arbo.yview)
        self.rul_listo = rul
        rulx = ttk.Scrollbar(kadro, orient="horizontal", command=self.arbo.xview)
        self.arbo.configure(yscrollcommand=rul.set, xscrollcommand=rulx.set)
        kadro.rowconfigure(0, weight=1)
        kadro.columnconfigure(0, weight=1)
        self.arbo.grid(row=0, column=0, sticky="nsew")
        rul.grid(row=0, column=1, sticky="ns")
        rulx.grid(row=1, column=0, sticky="ew")
        self.arbo.tag_configure("malmarkita", foreground="#888888")
        self.arbo.tag_configure("laboras", background="#e8f0ff")
        self.arbo.tag_configure("farita", background="#e6f6e6")
        self.arbo.tag_configure("eraro", background="#fde4e4")
        self.arbo.bind("<Button-1>", self._klako)
        self.arbo.bind("<space>", lambda e: self._baskuli_elektitajn())
        self.arbo.bind("<Button-3>", self._dekstra_klako)
        self.arbo.bind("<Double-1>", self._duobla_klako)
        self.arbo.bind("<Control-a>", self._elekti_ĉion_liston)
        self.arbo.bind("<Control-A>", self._elekti_ĉion_liston)
        self.arbo.bind("<Delete>", self._supr_el_listo)
        self.arbo.bind("<KP_Delete>", self._supr_el_listo)
        self.radiko.bind("<Control-a>", self._elekti_ĉion_se_ne_teksto)
        self.radiko.bind("<Control-A>", self._elekti_ĉion_se_ne_teksto)
        self.paneo.add(kadro, weight=3)

        self.kunteksta = tk.Menu(self.radiko, tearoff=False)
        self.kunteksta.add_command(label="Aŭtodetekti lingvojn", command=self.aŭtodetekti_elektitajn)
        self.kunteksta.add_command(label="Agordi lingvojn…", command=self.agordi_lingvojn)
        self.kunteksta.add_command(label="Uzi la ĝeneralajn lingvojn",
                                   command=self.forigi_proprajn_lingvojn)
        self.kunteksta.add_separator()
        self.kunteksta.add_command(label="Marki", command=lambda: self._marki_elektitajn(True))
        self.kunteksta.add_command(label="Malmarki", command=lambda: self._marki_elektitajn(False))
        self.kunteksta.add_command(label="Reanalizi", command=self.reanalizi_elektitajn)
        self.kunteksta.add_command(label="Redukti bildojn (originaloj → originaloj/)",
                                   command=lambda: self.redukti_bildojn(nur_elektitaj=True))
        self.kunteksta.add_separator()
        self.kunteksta.add_command(label="Malfermi la fonton", command=lambda: self._malfermi(False))
        self.kunteksta.add_command(label="Malfermi la eligon", command=lambda: self._malfermi(True))
        self.kunteksta.add_command(label="Forigi el la listo", command=self.forigi_el_listo)

        # Protokolo kiel terminalo (tail -f de _progreso.log)
        protokola_kadro = ttk.Frame(self.paneo)
        kapo = ttk.Frame(protokola_kadro)
        kapo.pack(fill="x")
        self.etikedo_protokolo = ttk.Label(kapo, text="Protokolo", foreground="#444")
        self.etikedo_protokolo.pack(side="left")
        ttk.Button(kapo, text="Viŝi la vidon", command=self._viŝi_protokolon).pack(side="right")
        self.teksto = tk.Text(protokola_kadro, height=12, bg="#101010", fg="#d6d6d6",
                              insertbackground="#d6d6d6", font=("DejaVu Sans Mono", 9),
                              wrap="none", state="disabled")
        # Kunteksta menuo por kopii el la protokolo (la Text estas "disabled")
        self.menuo_protokolo = tk.Menu(self.teksto, tearoff=0)
        self.menuo_protokolo.add_command(label="Kopii", command=self._kopii_protokolon)
        self.menuo_protokolo.add_command(label="Kopii ĉion", command=lambda: self._kopii_protokolon(ĉion=True))
        self.menuo_protokolo.add_separator()
        self.menuo_protokolo.add_command(label="Elekti ĉion", command=self._elekti_ĉion_protokolon)
        self.teksto.bind("<Button-3>", self._dekstra_klako_protokolo)
        self.teksto.bind("<Button-1>", lambda ev: self.teksto.focus_set(), add="+")
        self.teksto.bind("<Control-c>", lambda ev: (self._kopii_protokolon(), "break")[1])
        self.teksto.bind("<Control-a>", lambda ev: (self._elekti_ĉion_protokolon(), "break")[1])
        rul2 = ttk.Scrollbar(protokola_kadro, orient="vertical", command=self.teksto.yview)
        rul3 = ttk.Scrollbar(protokola_kadro, orient="horizontal", command=self.teksto.xview)
        self.teksto.configure(yscrollcommand=rul2.set, xscrollcommand=rul3.set)
        rul3.pack(side="bottom", fill="x")
        self.teksto.pack(side="left", fill="both", expand=True)
        rul2.pack(side="right", fill="y")
        self.teksto.tag_configure("eraro", foreground="#ff7070")
        self.teksto.tag_configure("bona", foreground="#80e080")
        self.teksto.tag_configure("stato", foreground="#ffd75f")
        self.paneo.add(protokola_kadro, weight=2)

    def _konstrui_malsupron(self):
        malsupro = ttk.Frame(self.radiko, padding=(8, 0, 8, 6))
        malsupro.pack(fill="x")
        self.tuta_progreso = ttk.Progressbar(malsupro, maximum=1000, length=300)
        self.tuta_progreso.pack(side="left")
        ttk.Label(malsupro, textvariable=self.var_stato).pack(side="left", padx=10)

    # ------------------------------------------------------------------
    # Iloj kaj lingvoj
    # ------------------------------------------------------------------
    def _kontroli_ilojn(self):
        instalitaj, dosierujo = kerno.instalitaj_lingvoj()
        mankoj = [n for n, v in (("ocrmypdf", kerno.OCRMYPDF), ("tesseract", kerno.TESSERACT),
                                 ("img2pdf", kerno.IMG2PDF), ("gs", kerno.GS)) if not v]
        self.vico.put(("iloj", sorted(l for l in instalitaj if l != "osd"), mankoj))
        self.protokolo("Tekstrekonilo lanĉita · %s · tesseract %s · gs %s · %d kernoj · "
                       "lingvoj: %s" % (kerno.versio("ocrmypdf"), kerno.versio("tesseract"),
                                       kerno.versio("gs"), kerno.NPROC,
                                       "+".join(sorted(instalitaj))))

    def _normigi_ĝeneralajn(self, averti=True):
        normaj = kerno.normigi_lingvojn(self.var_lingvoj.get())
        self.var_lingvoj.set(normaj)
        mankantaj = kerno.mankantaj_lingvoj(normaj)
        if mankantaj and averti:
            self._montri_instaladon(mankantaj)   # «Rekontroli» povas nuligi la mankon
        for e in self.eroj:
            if not e.lingvoj:
                self._ĝisdatigi_vicon(e)
        return normaj


    def _montri_instaladon(self, kodoj):
        """Dialogo «Mankantaj lingvoj de tesseract» kun butono «Rekontroli».

        «Rekontroli» rulas denove «tesseract --list-langs»; se ĉiuj lingvoj jam
        estas instalitaj, la dialogo fermiĝas. Redonas True, se ĉiuj kodoj
        estas instalitaj (do la vokinto povas daŭrigi), alie False.
        """
        kodoj = list(kodoj)
        rezulto = {"ĉiuj": False}
        fen = tk.Toplevel(self.radiko)
        fen.withdraw()
        fen.title("Mankantaj lingvoj de tesseract")
        fen.transient(self.radiko)
        kadro = ttk.Frame(fen, padding=12)
        kadro.pack(fill="both", expand=True)
        teksto = tk.Text(kadro, wrap="word", width=92, height=15, font=("DejaVu Sans Mono", 9),
                         relief="flat", background=fen.cget("background"))
        teksto.pack(fill="both", expand=True)
        stato = tk.StringVar(value="")
        ttk.Label(kadro, textvariable=stato, foreground="#a04000").pack(anchor="w", pady=(6, 0))
        butonoj = ttk.Frame(kadro)
        butonoj.pack(fill="x", pady=(8, 0))

        def montri(enhavo):
            teksto.config(state="normal")
            teksto.delete("1.0", "end")
            teksto.insert("1.0", enhavo)
            teksto.config(state="disabled")

        def fermi():
            fen.destroy()

        def rekontroli():
            instalitaj, _ = kerno.instalitaj_lingvoj(refreŝigi=True)
            mankas = [k for k in kodoj if k not in instalitaj]
            if not mankas:
                rezulto["ĉiuj"] = True
                self.protokolo("Rekontrolitaj lingvoj de tesseract: %s instalita(j)."
                               % ", ".join(kodoj))
                fermi()
                return
            montri(kerno.instal_instrukcioj(mankas))
            stato.set("Ankoraŭ mankas: %s  (%s)" % (", ".join(mankas), kerno.nun_hhmm()))
            self.protokolo("Rekontrolitaj lingvoj de tesseract: ankoraŭ mankas %s."
                           % ", ".join(mankas))

        ttk.Button(butonoj, text="Rekontroli", command=rekontroli).pack(side="right", padx=(6, 0))
        b_fermi = ttk.Button(butonoj, text="Fermi", command=fermi)
        b_fermi.pack(side="right")
        montri(kerno.instal_instrukcioj(kodoj))
        fen.protocol("WM_DELETE_WINDOW", fermi)
        fen.bind("<Escape>", lambda e: fermi())
        fen.update_idletasks()
        # Centri super la ĉefa fenestro
        px, py = self.radiko.winfo_rootx(), self.radiko.winfo_rooty()
        pw, ph = self.radiko.winfo_width(), self.radiko.winfo_height()
        w, h = fen.winfo_reqwidth(), fen.winfo_reqheight()
        fen.geometry("+%d+%d" % (max(0, px + (pw - w) // 2), max(0, py + (ph - h) // 3)))
        fen.deiconify()
        try:
            fen.grab_set()
        except tk.TclError:
            pass
        b_fermi.focus_set()
        self.radiko.wait_window(fen)
        return rezulto["ĉiuj"]

    # ------------------------------------------------------------------
    # CPU-glitilo
    # ------------------------------------------------------------------
    def _mezuri_cpu_nunan(self):
        """Ĝisdatigas «(nuna X %)» per la meza CPU-uzo ekde la antaŭa legado (/proc/stat)."""
        self._cpu_post = None
        try:
            uzo = self._cpu_mezurilo.mezuri()
            self.etikedo_cpu_nuna.config(text="(nuna %d %%)" % int(round(max(0.0, min(100.0, uzo)))))
        except (OSError, ValueError, tk.TclError):
            pass
        try:
            self._cpu_post = self.radiko.after(1200, self._mezuri_cpu_nunan)
        except tk.TclError:
            self._cpu_post = None

    def _skalo_movita(self, *_):
        valoro = int(round(self.var_cpu.get() / 5.0) * 5)
        kernoj = max(1, int(kerno.NPROC * valoro / 100.0))
        teksto = "%d %% → %d el %d kernoj" % (valoro, kernoj, kerno.NPROC)
        if self.planilo is not None and self.planilo.is_alive():
            self.planilo.ŝanĝi_celon(valoro)
            teksto += " · nun %d%% (%d)" % (self.planilo.cpu, self.planilo.efika_buĝeto())
        self.etikedo_cpu.config(text=teksto)

    # ------------------------------------------------------------------
    # Malfermado kaj analizo
    # ------------------------------------------------------------------
    def _ŝalti_butonojn(self, liberaj):
        stato = "normal" if liberaj else "disabled"
        self.butono_rekoni.config(state=stato)
        self.butono_redukti.config(state=stato)
        self.butono_ocr_txt.config(state=stato)
        self.butono_metadatumoj.config(state=stato)
        self.butono_haltigi.config(state="disabled" if liberaj else "normal")

    def _markoj_ŝanĝitaj(self):
        """Post ŝanĝo de markoj: se laboro kuras, tuj rekalkulu ETA kaj nombrojn."""
        if self._laboras() and self.eta_kalkulilo is not None:
            self._lasta_titola_ĝisdatigo = 0.0
            self._ĝisdatigi_ĉion()

    @staticmethod
    def _eroj_por_progreso(eroj):
        """Eroj de la kuranta laboro kiuj kalkuliĝas en ETA/nombroj: sen la
        ankoraŭ ne prilaboritaj eroj kiujn la uzanto malmarkis."""
        return [e for e in eroj
                if not (kerno.ero_prokrastita_pro_malmarko(e)
                        and (e.stato or "").startswith("atendas"))]

    def _laboras(self):
        fadeno = getattr(self, "metadatumoj_fadeno", None)
        return ((self.planilo is not None and self.planilo.is_alive())
                or (self.reduktisto is not None and self.reduktisto.is_alive())
                or (fadeno is not None and fadeno.is_alive()))

    def malfermi_dosierujon(self):
        if self._laboras():
            messagebox.showinfo("Okupata", "Atendu ĝis la OCR finiĝos aŭ haltigu ĝin.")
            return
        komenca = "/home/kapis/bitarkivo/gazetoj/TODO"
        dosierujo = filedialog.askdirectory(
            parent=self.radiko, title="Malfermi dosierujon",
            initialdir=komenca if os.path.isdir(komenca) else os.path.expanduser("~"))
        if dosierujo:
            self.ŝargi([dosierujo])

    def malfermi_pdfon(self):
        if self._laboras():
            messagebox.showinfo("Okupata", "Atendu ĝis la OCR finiĝos aŭ haltigu ĝin.")
            return
        komenca = self.radika_dosierujo or "/home/kapis/bitarkivo/gazetoj/TODO"
        dosieroj = filedialog.askopenfilenames(
            parent=self.radiko, title="Malfermi PDF-on", initialdir=komenca,
            filetypes=[("PDF", "*.pdf *.PDF"), ("Ĉiuj dosieroj", "*")])
        if dosieroj:
            self.ŝargi(list(dosieroj))

    # ------------------------------------------------------------------
    # Treni-kaj-faligi sur la listo
    # ------------------------------------------------------------------
    def _agordi_faligon(self):
        """Ebligas faligi dosierojn/dosierujojn el Thunar/PCManFM sur la liston."""
        self.dnd_disponebla = False
        if TkinterDnD is None:
            return
        try:
            TkinterDnD.require(self.radiko)
            stiloj = ttk.Style(self.radiko)
            stiloj.configure("Falo.Treeview", fieldbackground="#cfe4ff")
            for fenestraĵo in (self.arbo, self.kadro_listo, self.rul_listo):
                fenestraĵo.drop_target_register(DND_FILES)
                fenestraĵo.dnd_bind("<<DropEnter>>", self._falo_eniri)
                fenestraĵo.dnd_bind("<<DropLeave>>", self._falo_foriri)
                fenestraĵo.dnd_bind("<<Drop>>", self._falo)
            self.dnd_disponebla = True
        except Exception as e:  # noqa: BLE001  (neniam malhelpu la lanĉon)
            self.protokolo("Treni-kaj-faligi ne disponebla: %s" % e)

    def _falo_eniri(self, evento):
        if self._laboras():
            return "refuse_drop"
        try:
            self.arbo.configure(style="Falo.Treeview")
        except tk.TclError:
            pass
        return DND_COPY

    def _falo_foriri(self, evento):
        try:
            self.arbo.configure(style="Treeview")
        except tk.TclError:
            pass
        return evento.action

    def _falo(self, evento):
        self._falo_foriri(evento)
        vojoj = malkodi_faligitajn(evento.data, self.radiko.tk.splitlist)
        self.aldoni_faligitajn(vojoj)
        return DND_COPY

    def aldoni_faligitajn(self, vojoj):
        """Aldonos faligitajn dosierojn/dosierujojn al la listo.

        Samaj reguloj kiel la menuo «Malfermi»: dosierujo → ĉiuj PDF-oj kaj
        dosierujoj kun bildoj rekte en ĝi (kerno.serĉi_erojn, sen subdosierujoj); PDF → unu ero.
        Se la listo estas malplena, kondutas ekzakte kiel la menuo (ŝargi).
        Se la listo jam havas erojn, la novaj estas ALDONATAJ al la fino
        (sen duoblaĵoj), por ne perdi la jam listigitajn.
        """
        if self._laboras():
            self.var_stato.set("Okupata: atendu ĝis la OCR finiĝos aŭ haltigu ĝin.")
            return 0
        subtenataj, preterlasitaj = [], []
        for v in vojoj:
            if os.path.isdir(v) or (os.path.isfile(v) and v.lower().endswith(".pdf")):
                subtenataj.append(v)
            else:
                preterlasitaj.append(v)
        noto = ""
        if preterlasitaj:
            nomoj = ", ".join(os.path.basename(v.rstrip("/")) for v in preterlasitaj[:3])
            if len(preterlasitaj) > 3:
                nomoj += ", …"
            noto = " · preterlasitaj %d (nek PDF nek dosierujo): %s" % (len(preterlasitaj), nomoj)
            self.protokolo("Faligo: preterlasitaj %s" % ", ".join(preterlasitaj))
        if not subtenataj:
            self.var_stato.set("Nenio aldonita" + (noto or ": neniu dosiero faligita."))
            return 0

        if not self.eroj:
            self.ŝargi(subtenataj)
            forigitaj = self._forigi_duoblajn_erojn()
            if forigitaj:
                noto = " · %d duoblaj preterlasitaj" % forigitaj + noto
            if noto:
                self.stato_konservenda = noto.lstrip(" ·")
                self.var_stato.set(self.var_stato.get() + noto)
            return len(self.eroj)

        # Listo jam plena: aldoni nur la novajn erojn
        ekzistantaj = {os.path.normpath(os.path.abspath(e.vojo)) for e in self.eroj}
        novaj, duoblaj = [], 0
        for v in subtenataj:
            if os.path.isdir(v):
                kandidatoj = kerno.serĉi_erojn(v, rekursie=False)
            else:
                kandidatoj = [kerno.Ero(v, "pdf")]
            for e in kandidatoj:
                ŝlosilo = os.path.normpath(os.path.abspath(e.vojo))
                if ŝlosilo in ekzistantaj:
                    duoblaj += 1
                    continue
                ekzistantaj.add(ŝlosilo)
                novaj.append(e)
        for e in novaj:
            kerno.prepari_sen_analizo(e, self.eliga_dosierujo())
            self.eroj.append(e)
            e.iid = self.arbo.insert("", "end", values=self._valoroj(e))
            self.eroj_laŭ_iid[e.iid] = e
        mesaĝo = "Falo: aldonitaj %d eroj" % len(novaj)
        if novaj:
            mesaĝo += " · metadatumoj ne legitaj (butono «Legi metadatumojn»)"
        if duoblaj:
            mesaĝo += " · %d jam estis en la listo" % duoblaj
        mesaĝo += noto
        self.var_stato.set(mesaĝo)
        self.protokolo("Faligitaj: %s → %s" % (", ".join(subtenataj)[:300], mesaĝo))
        if novaj:
            self.arbo.see(novaj[0].iid)
        self._konservi_staton()
        return len(novaj)

    def _forigi_duoblajn_erojn(self):
        """Forigas el la listo erojn kun la sama vojo (ekz. dosierujo + PDF en ĝi)."""
        viditaj, forigi = set(), []
        for e in self.eroj:
            ŝlosilo = os.path.normpath(os.path.abspath(e.vojo))
            if ŝlosilo in viditaj:
                forigi.append(e)
            else:
                viditaj.add(ŝlosilo)
        for e in forigi:
            self.arbo.delete(e.iid)
            self.eroj_laŭ_iid.pop(e.iid, None)
            self.eroj.remove(e)
        return len(forigi)

    def _konservi_staton(self):
        """Malhelpas, ke la fina mesaĝo de la fona analizo («Pretas: …»)
        anstataŭu la resumon de la faligo en la stata breto."""
        self.stato_konservenda = self.var_stato.get()

    def eliga_dosierujo(self):
        if self.propra_eliga_dosierujo:
            return self.propra_eliga_dosierujo
        return os.path.join(self.radika_dosierujo or "/tmp", kerno.ELIGA_SUBDOSIERUJO)

    def ŝargi(self, vojoj):
        """Ŝargas dosierujon (serĉas erojn sub ĝi) aŭ unu/plurajn PDF-ojn."""
        self.stato_konservenda = None
        vojoj = [os.path.abspath(v) for v in vojoj]
        if len(vojoj) == 1 and os.path.isdir(vojoj[0]):
            self.radika_dosierujo = vojoj[0]
            eroj = kerno.serĉi_erojn(vojoj[0], rekursie=False)
        else:
            self.radika_dosierujo = os.path.dirname(vojoj[0])
            eroj = []
            for v in vojoj:
                if os.path.isdir(v):
                    eroj.extend(kerno.serĉi_erojn(v, rekursie=False))
                elif v.lower().endswith(".pdf"):
                    eroj.append(kerno.Ero(v, "pdf"))
        self.protokolo.ŝanĝi_vojon(os.path.join(self.radika_dosierujo, kerno.PROTOKOLA_NOMO))
        self._ŝanĝi_vostan_dosieron(self.protokolo.vojo)
        self.arbo.delete(*self.arbo.get_children())
        self.eroj, self.eroj_laŭ_iid = eroj, {}
        for e in eroj:
            e.iid = self.arbo.insert("", "end", values=self._valoroj(e))
            self.eroj_laŭ_iid[e.iid] = e
        self.etikedo_eligo.config(text="Eligo: " + self.eliga_dosierujo())
        if not self._laboras():
            self._agordi_titolon(BAZA_TITOLO)
        eliga = self.eliga_dosierujo()
        for e in eroj:
            kerno.prepari_sen_analizo(e, eliga)
            self._ĝisdatigi_vicon(e)
        self.var_stato.set("%d eroj aldonitaj · metadatumoj ne legitaj "
                           "(premu «Legi metadatumojn» por la markitaj)" % len(eroj))
        self.protokolo("Malfermita: %s (%d eroj, sen legi metadatumojn)"
                       % (", ".join(vojoj)[:300], len(eroj)))

    def legi_metadatumojn(self):
        """Butono «Legi metadatumojn»: legas la metadatumojn de la markitaj eroj,
        unu post la alia, en fona fadeno."""
        if self._laboras():
            return
        markitaj = [e for e in self.eroj if e.markita]
        if not markitaj:
            messagebox.showinfo("Legi metadatumojn", "Neniu ero estas markita.")
            return
        self._ŝalti_butonojn(False)
        self.butono_haltigi.config(state="disabled")
        self.var_stato.set("Legas metadatumojn de %d markitaj eroj…" % len(markitaj))
        self.metadatumoj_fadeno = self._analizi_fone(markitaj, fini_butonojn=True)

    def _analizi_fone(self, eroj, fini_butonojn=False):
        eliga = self.eliga_dosierujo()

        def laboro():
            for i, e in enumerate(eroj):
                e.stato = "analizas…"
                self.vico.put(("ero", e))
                kerno.analizi(e, eliga)
                self.vico.put(("ero", e))
                self.vico.put(("stato", "Analizis %d/%d erojn" % (i + 1, len(eroj))))
            resumo = {}
            for e in eroj:
                resumo[e.klaso] = resumo.get(e.klaso, 0) + 1
            self.protokolo("Analizo finita: " + ", ".join(
                "%s %d" % (k or "?", n) for k, n in sorted(resumo.items())))
            self.vico.put(("stato", "Pretas: %d eroj, %d markitaj."
                           % (len(eroj), sum(1 for e in eroj if e.markita))))
            if fini_butonojn:
                self.vico.put(("metadatumoj_fino",))
        fadeno = threading.Thread(target=laboro, daemon=True)
        fadeno.start()
        return fadeno

    def reanalizi_ĉion(self):
        if self.eroj and not self._laboras():
            self._analizi_fone(list(self.eroj))

    def reanalizi_elektitajn(self):
        if not self._laboras():
            self._analizi_fone(self._elektitaj())

    def elekti_eligon(self):
        dosierujo = filedialog.askdirectory(parent=self.radiko, title="Elira dosierujo")
        if dosierujo:
            self.propra_eliga_dosierujo = dosierujo
            self._aktualigi_eligojn()

    def defaŭlta_eligo(self):
        self.propra_eliga_dosierujo = None
        self._aktualigi_eligojn()

    def _aktualigi_eligojn(self):
        self.etikedo_eligo.config(text="Eligo: " + self.eliga_dosierujo())
        eliga = self.eliga_dosierujo()
        for e in self.eroj:
            e.eligo = kerno.kalkuli_eligon(e, eliga)

    # ------------------------------------------------------------------
    # La listo
    # ------------------------------------------------------------------
    def _valoroj(self, e):
        if e.progreso > 0 or e.stato.startswith(("laboras", "farita", "paŭzita")):
            progreso = "%s %3d%%" % (kerno.teksta_breto(e.progreso, 14), int(100 * e.progreso))
            if e.paĝoj:
                progreso += "  %d/%d" % (e.farita_paĝoj, e.paĝoj)
        else:
            progreso = ""
        lingvoj = e.lingvoj if e.lingvoj else self.var_lingvoj.get()
        stato = e.stato + (" — " + e.eraro if e.eraro else "")
        return ("☑" if e.markita else "☐", e.nomo, "PDF" if e.speco == "pdf" else "bildoj",
                e.paĝoj or "", e.teksto_bildoj() if e.klaso else "",
                e.teksto_ocr() if e.klaso else "", lingvoj, progreso, stato,
                kerno.teksto_mb(e.bajtoj_antaŭ) if e.bajtoj_antaŭ is not None else "",
                kerno.teksto_mb(e.bajtoj_post))

    def _ĝisdatigi_vicon(self, e):
        if not e.iid or not self.arbo.exists(e.iid):
            return
        etikedoj = []
        if not e.markita:
            etikedoj.append("malmarkita")
        if e.stato.startswith(("laboras", "paŭzita")):
            etikedoj.append("laboras")
        elif e.stato.startswith("farita"):
            etikedoj.append("farita")
        elif e.stato == "ERARO":
            etikedoj.append("eraro")
        self.arbo.item(e.iid, values=self._valoroj(e), tags=etikedoj)

    def _elektitaj(self):
        return [self.eroj_laŭ_iid[i] for i in self.arbo.selection() if i in self.eroj_laŭ_iid]

    def _klako(self, evento):
        if self.arbo.identify("region", evento.x, evento.y) != "cell":
            return
        if self.arbo.identify_column(evento.x) == "#1":
            iid = self.arbo.identify_row(evento.y)
            e = self.eroj_laŭ_iid.get(iid)
            if e:
                kerno.baskuli_markon(e)
                self._ĝisdatigi_vicon(e)
                self._markoj_ŝanĝitaj()
                return "break"

    def _baskuli_elektitajn(self):
        for e in self._elektitaj():
            kerno.baskuli_markon(e)
            self._ĝisdatigi_vicon(e)
        self._markoj_ŝanĝitaj()
        return "break"

    def _marki_elektitajn(self, valoro):
        for e in self._elektitaj():
            kerno.agordi_markon(e, valoro)
            self._ĝisdatigi_vicon(e)
        self._markoj_ŝanĝitaj()

    def marki_ĉiujn(self, valoro):
        for e in self.eroj:
            kerno.agordi_markon(e, valoro)
            self._ĝisdatigi_vicon(e)
        self._markoj_ŝanĝitaj()

    def _dekstra_klako(self, evento):
        iid = self.arbo.identify_row(evento.y)
        if not iid:
            return
        if iid not in self.arbo.selection():
            self.arbo.selection_set(iid)
        self.kunteksta.tk_popup(evento.x_root, evento.y_root)

    def _duobla_klako(self, evento):
        if self.arbo.identify_column(evento.x) == "#7":
            self.agordi_lingvojn()
        elif self.arbo.identify_column(evento.x) != "#1":
            self._malfermi(False)

    def agordi_lingvojn(self):
        elektitaj = self._elektitaj()
        if not elektitaj:
            return
        komenca = elektitaj[0].lingvoj or self.var_lingvoj.get()
        respondo = simpledialog.askstring(
            "Lingvoj", "Lingvoj de tesseract por %d ero(j), apartigitaj per «+»:\n"
            "(epo ĉiam estos inkluzivita)" % len(elektitaj),
            initialvalue=komenca, parent=self.radiko)
        if respondo is None:
            return
        normaj = kerno.normigi_lingvojn(respondo)
        mankantaj = kerno.mankantaj_lingvoj(normaj)
        if mankantaj:
            self._montri_instaladon(mankantaj)
        for e in elektitaj:
            e.lingvoj = normaj
            self._ĝisdatigi_vicon(e)

    def forigi_proprajn_lingvojn(self):
        for e in self._elektitaj():
            e.lingvoj = None
            self._ĝisdatigi_vicon(e)

    def _elekti_ĉion_liston(self, _evento=None):
        ĉiuj = self.arbo.get_children()
        if ĉiuj:
            self.arbo.selection_set(ĉiuj)
            self.arbo.focus(ĉiuj[0])
        self.arbo.focus_set()
        return "break"

    def _elekti_ĉion_se_ne_teksto(self, evento=None):
        fokuso = self.radiko.focus_get()
        if isinstance(fokuso, (tk.Entry, ttk.Entry, tk.Text)):
            return None
        return self._elekti_ĉion_liston(evento)

    def _supr_el_listo(self, _evento=None):
        self.forigi_el_listo()
        return "break"

    def forigi_el_listo(self):
        if self._laboras():
            return
        for e in self._elektitaj():
            self.arbo.delete(e.iid)
            self.eroj_laŭ_iid.pop(e.iid, None)
            self.eroj.remove(e)

    def _malfermi(self, eligo):
        for e in self._elektitaj()[:3]:
            vojo = e.eligo if eligo else e.vojo
            if vojo and os.path.exists(vojo):
                subprocess.Popen(["xdg-open", vojo], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)

    # ------------------------------------------------------------------
    # Aŭtodetekto de lingvoj
    # ------------------------------------------------------------------
    def aŭtodetekti_elektitajn(self):
        elektitaj = self._elektitaj()
        if not elektitaj:
            messagebox.showinfo("Aŭtodetekto", "Elektu unu aŭ plurajn erojn en la listo.")
            return

        def laboro():
            for e in elektitaj:
                antaŭa = e.stato
                e.stato = "detektas lingvojn…"
                self.vico.put(("ero", e))
                try:
                    trovitaj, mankantaj, detaloj = kerno.aŭtodetekti_lingvojn(e, self.protokolo)
                except Exception as eraro:
                    trovitaj, mankantaj, detaloj = ["epo"], [], "eraro: %s" % eraro
                e.stato = antaŭa
                self.vico.put(("lingvoj", e, trovitaj, mankantaj, detaloj))
        threading.Thread(target=laboro, daemon=True).start()

    def _lingvoj_detektitaj(self, e, trovitaj, mankantaj, detaloj):
        e.lingvoj = "+".join(trovitaj)
        self._ĝisdatigi_vicon(e)
        self.protokolo("[%s] aŭtodetekto: %s (%s)%s" % (
            e.nomo, e.lingvoj, detaloj,
            " · MANKAS en tesseract: " + "+".join(mankantaj) if mankantaj else ""))
        if mankantaj and self._montri_instaladon(mankantaj):
            # La mankantaj lingvoj estis detektitaj sed ne instalitaj; nun jes.
            e.lingvoj = "+".join(list(trovitaj) + [k for k in mankantaj if k not in trovitaj])
            self._ĝisdatigi_vicon(e)
            self.protokolo("[%s] lingvoj post rekontrolo: %s" % (e.nomo, e.lingvoj))

    # ------------------------------------------------------------------
    # OCR
    # ------------------------------------------------------------------
    def rekoni(self):
        if self._laboras():
            return
        markitaj = [e for e in self.eroj if e.markita]
        if not markitaj:
            messagebox.showinfo("Rekoni OCR", "Neniu ero estas markita.")
            return
        # averti=False: la kontrolon de mankantaj lingvoj (kun dialogo) faras
        # la buklo sube por ĉiuj markitaj eroj, do ne aperas du dialogoj.
        ĝeneralaj = self._normigi_ĝeneralajn(averti=False)
        mankantaj = set()
        for e in markitaj:
            mankantaj.update(kerno.mankantaj_lingvoj(kerno.normigi_lingvojn(e.lingvoj or ĝeneralaj)))
        if self.var_epo_nor_txt.get():
            mankantaj.update(kerno.mankantaj_lingvoj(kerno.EPO_NOR_LINGVOJ))
        if mankantaj:
            if not self._montri_instaladon(sorted(mankantaj)):
                return
        if not kerno.OCRMYPDF:
            messagebox.showerror("Mankas ocrmypdf", "ocrmypdf ne troviĝis (atendita en %s)."
                                 % kerno.VENV_BIN)
            return
        for e in markitaj:
            e.eligo = kerno.kalkuli_eligon(e, self.eliga_dosierujo())
            e.bajtoj_antaŭ = kerno.kalkuli_bajtojn_antaŭ(e)
            e.bajtoj_post = None
            e.stato, e.progreso, e.farita_paĝoj, e.eraro = "atendas", 0.0, 0, ""
            self._ĝisdatigi_vicon(e)
        self.protokolo("tail -f %s" % self.protokolo.vojo)
        kerno.prepari_markojn_de_laboro(markitaj)
        self.planilo = kerno.Planilo(
            markitaj, ĝeneralaj, int(round(self.var_cpu.get() / 5.0) * 5),
            {"devigi": self.var_devigi.get(), "verapdf": self.var_verapdf.get(),
             "mrc": self.var_mrc.get(),
             "epo_nor_txt": self.var_epo_nor_txt.get()},
            self.protokolo, sciigi=lambda e: self.vico.put(("ero", e)),
            fine=lambda *a: self.vico.put(("fino",) + a),
            cpu_sciigi=lambda cpu, b: self.vico.put(("cpu", cpu, b)),
            eliga_dosierujo=self.eliga_dosierujo())
        self.planilo.start()
        self._ŝalti_butonojn(False)
        self.eta_kalkulilo = EtaKalkulilo("OCR")
        self._lasta_titola_ĝisdatigo = 0.0
        self._agordi_titolon(self.eta_kalkulilo.ĝisdatigi(markitaj, paŭzita=False))
        self.var_stato.set("OCR de %d eroj…" % len(markitaj))

    def krei_ocr_txt(self):
        """Butono «Krei ocr.txt»: nur la teksta dosiero <fonto>.ocr.epo.nor.txt
        por la markitaj eroj, sen krei nek anstataŭigi la OCR-PDF-on."""
        if self._laboras():
            return
        markitaj = [e for e in self.eroj if e.markita]
        if not markitaj:
            messagebox.showinfo("Krei ocr.txt", "Neniu ero estas markita.")
            return
        ĝeneralaj = self._normigi_ĝeneralajn(averti=False)
        mankantaj = set(kerno.mankantaj_lingvoj(kerno.EPO_NOR_LINGVOJ))
        if mankantaj:
            if not self._montri_instaladon(sorted(mankantaj)):
                return
        if not kerno.OCRMYPDF:
            messagebox.showerror("Mankas ocrmypdf", "ocrmypdf ne troviĝis (atendita en %s)."
                                 % kerno.VENV_BIN)
            return
        for e in markitaj:
            e.stato, e.progreso, e.farita_paĝoj, e.eraro = "atendas tekston", 0.0, 0, ""
            self._ĝisdatigi_vicon(e)
        self.protokolo("tail -f %s" % self.protokolo.vojo)
        self.protokolo("Krei ocr.txt: nur %s (%s), sen krei nek anstataŭigi OCR-PDF-ojn"
                       % (kerno.EPO_NOR_SUFIKSO, kerno.EPO_NOR_LINGVOJ), kruda=True)
        kerno.prepari_markojn_de_laboro(markitaj)
        self.planilo = kerno.Planilo(
            markitaj, ĝeneralaj, int(round(self.var_cpu.get() / 5.0) * 5),
            {"nur_teksto": True},
            self.protokolo, sciigi=lambda e: self.vico.put(("ero", e)),
            fine=lambda *a: self.vico.put(("fino",) + a),
            cpu_sciigi=lambda cpu, b: self.vico.put(("cpu", cpu, b)),
            eliga_dosierujo=self.eliga_dosierujo())
        self.planilo.start()
        self._ŝalti_butonojn(False)
        self.eta_kalkulilo = EtaKalkulilo("ocr.txt")
        self._lasta_titola_ĝisdatigo = 0.0
        self._agordi_titolon(self.eta_kalkulilo.ĝisdatigi(markitaj, paŭzita=False))
        self.var_stato.set("Kreas %s por %d eroj…" % (kerno.EPO_NOR_SUFIKSO, len(markitaj)))

    def redukti_bildojn(self, nur_elektitaj=False):
        if self._laboras():
            return
        if nur_elektitaj:
            fonto = self._elektitaj()
        else:
            fonto = [e for e in self.eroj if e.markita]
            # PDF-oj kun teksta tavolo ne estas markitaj defaŭlte: se la uzanto
            # elektis (reliefigis) PDF-ojn en la listo, inkluzivu ilin ankaŭ.
            for e in self._elektitaj():
                if e.speco == "pdf" and not any(e is f for f in fonto):
                    fonto.append(e)
        bildaj = [e for e in fonto if e.speco in ("bildoj", "pdf")]
        if not bildaj:
            messagebox.showinfo(
                "Redukti bildojn",
                "Neniu dosierujo kun bildoj nek PDF estas %s.\n\n"
                "Malfermu dosierujon kun bildoj aŭ PDF-ojn (menuo «Malfermi») aŭ trenu ilin "
                "en la liston. PDF-ojn vi ankaŭ povas elekti en la listo aŭ uzi la dekstran klakon."
                % ("elektita" if nur_elektitaj else "markita"))
            return
        n_pdf = sum(1 for e in bildaj if e.speco == "pdf")
        n_dos = len(bildaj) - n_pdf
        teksto = ""
        if n_dos:
            teksto += ("Dosierujoj kun bildoj (%d):\n"
                       "• La kunpremitaj bildoj restos en la sama dosierujo.\n"
                       "• La originaloj estos movitaj al la subdosierujo «originaloj/».\n"
                       "• Bildoj kies originalo jam estas en «originaloj/» estos preterlasitaj.\n\n"
                       % n_dos)
        if n_pdf:
            teksto += ("PDF-oj (%d):\n"
                       "• Ĉiu PDF estos anstataŭigita samloke per reduktita PDF kun la sama nomo.\n"
                       "• La originala PDF estos movita al la subdosierujo «originaloj/» apud ĝi "
                       "(se tie jam ekzistas samnoma dosiero, aldoniĝos sufikso _2, _3…).\n"
                       "• La teksta tavolo (OCR) kaj la metadatumoj konserviĝas; ne estas re-OCR.\n\n" % n_pdf)
        if not messagebox.askyesno(
                "Redukti bildojn",
                "Redukti %d ero(j)n?\n\n" % len(bildaj) + teksto.rstrip()):
            return
        for e in bildaj:
            e.stato, e.progreso, e.farita_paĝoj, e.eraro = "atendas redukton", 0.0, 0, ""
            self._ĝisdatigi_vicon(e)
        kerno.prepari_markojn_de_laboro(bildaj)
        self.reduktisto = kerno.Reduktisto(
            bildaj, self.protokolo,
            sciigi=lambda e: self.vico.put(("ero", e)),
            fine=lambda *a: self.vico.put(("redukto_fino",) + a),
            kernoj=kerno.redukto_kernoj(int(round(self.var_cpu.get() / 5.0) * 5)))
        self.reduktisto.start()
        self._ŝalti_butonojn(False)
        self.eta_kalkulilo = EtaKalkulilo("Redukto")
        self._lasta_titola_ĝisdatigo = 0.0
        self._agordi_titolon(self.eta_kalkulilo.ĝisdatigi(bildaj, paŭzita=False))
        if n_pdf and not n_dos:
            self.var_stato.set("Reduktas %d PDF (reduktita PDF samloke, originalo → originaloj/)…" % n_pdf)
        elif n_pdf:
            self.var_stato.set("Reduktas bildojn de %d eroj (%d PDF → reduktita PDF, originalo → originaloj/)…"
                               % (len(bildaj), n_pdf))
        else:
            self.var_stato.set("Reduktas bildojn de %d eroj (originaloj → originaloj/)…" % len(bildaj))

    def _redukto_fino(self, faritaj_eroj, faritaj_bildoj, eraroj, haltigita, resumo):
        self._ŝalti_butonojn(True)
        self.var_stato.set(resumo)
        tuta = len(self.reduktisto.eroj) if self.reduktisto is not None else faritaj_eroj
        self.eta_kalkulilo = None
        if haltigita:
            self._agordi_titolon("Tekstrekonilo — Redukto haltigita (%d/%d)" % (faritaj_eroj, tuta))
        elif eraroj:
            self._agordi_titolon("Tekstrekonilo — Redukto finita (%d/%d, %d %s)" % (
                faritaj_eroj, tuta, eraroj, "eraro" if eraroj == 1 else "eraroj"))
        else:
            self._agordi_titolon("Tekstrekonilo — Redukto finita (%d/%d)" % (faritaj_eroj, tuta))
        if haltigita:
            return
        if self.var_sciigo.get():
            nomo = os.path.basename(self.radika_dosierujo or "")
            threading.Thread(target=kerno.sistema_sciigo, args=(
                "BitArkivo",
                "%s: bildoj reduktitaj (%d bildoj, %d eraroj)" % (nomo, faritaj_bildoj, eraroj)),
                daemon=True).start()
        if self.var_sono.get():
            def soni():
                if not kerno.ludi_sonon():
                    self.vico.put(("sonorilo",))
            threading.Thread(target=soni, daemon=True).start()

    def haltigi(self):
        if self.planilo is not None and self.planilo.is_alive():
            if messagebox.askyesno(
                    "Haltigi", "Ĉu haltigi la OCR-on? Nefinitaj eroj ne estos konservitaj."):
                self.planilo.haltigi()
        elif self.reduktisto is not None and self.reduktisto.is_alive():
            if messagebox.askyesno("Haltigi", "Ĉu haltigi la reduktadon de bildoj?"):
                self.reduktisto.haltigi()

    def _fino(self, faritaj, eraroj, haltigita, resumo):
        self._ŝalti_butonojn(True)
        mb = kerno.resumo_mb(self.planilo.eroj) if self.planilo is not None else ""
        if mb:
            resumo += " · " + mb
            self.protokolo("OCR · " + mb)
        self.var_stato.set(resumo)
        tuta = len(self.planilo.eroj) if self.planilo is not None else faritaj
        self.eta_kalkulilo = None
        if haltigita:
            self._agordi_titolon("Tekstrekonilo — Haltigita (%d/%d)" % (faritaj, tuta))
        elif eraroj:
            self._agordi_titolon("Tekstrekonilo — Finita (%d/%d, %d %s)" % (
                faritaj, tuta, eraroj, "eraro" if eraroj == 1 else "eraroj"))
        else:
            self._agordi_titolon("Tekstrekonilo — Finita (%d/%d)" % (faritaj, tuta))
        if haltigita:
            return
        # La elektiloj estas legataj nur nun, do ili ŝanĝeblas dum la laboro.
        if self.var_sciigo.get():
            nomo = os.path.basename(self.radika_dosierujo or "")
            threading.Thread(target=kerno.sistema_sciigo, args=(
                "BitArkivo", "%s: lote terminado (%d PDF, %d fallos)" % (nomo, faritaj, eraroj)),
                daemon=True).start()
        if self.var_sono.get():
            def soni():
                if not kerno.ludi_sonon():
                    self.vico.put(("sonorilo",))
            threading.Thread(target=soni, daemon=True).start()
        if self.var_dormigi.get():
            self.protokolo("Dormigas la komputilon post 10 s (systemctl suspend)…")
            self.radiko.after(10000, self._dormigi)

    def _dormigi(self):
        if self.var_dormigi.get():      # ankoraŭ eblas malŝalti dum la 10 s
            self.protokolo("systemctl suspend")
            threading.Thread(target=kerno.dormigi_komputilon, daemon=True).start()
        else:
            self.protokolo("Dormigo nuligita.")

    # ------------------------------------------------------------------
    # Vico de eventoj el la fonaj fadenoj
    # ------------------------------------------------------------------
    def _prilabori_vicon(self):
        try:
            for _ in range(500):
                evento = self.vico.get_nowait()
                speco = evento[0]
                if speco == "ero":
                    self._ĝisdatigotaj.add(evento[1])
                elif speco == "stato":
                    if self.stato_konservenda is not None and \
                            evento[1].startswith("Pretas:"):
                        evento = (speco, evento[1] + " · " + self.stato_konservenda)
                        self.stato_konservenda = None
                    self.var_stato.set(evento[1])
                elif speco == "lingvoj":
                    self._lingvoj_detektitaj(*evento[1:])
                elif speco == "cpu":
                    self._skalo_movita()
                elif speco == "fino":
                    self._ĝisdatigi_ĉion()
                    self._fino(*evento[1:])
                elif speco == "metadatumoj_fino":
                    self._ŝalti_butonojn(True)
                elif speco == "redukto_fino":
                    self._ĝisdatigi_ĉion()
                    self._redukto_fino(*evento[1:])
                elif speco == "sonorilo":
                    self.radiko.bell()
                elif speco == "iloj":
                    lingvoj, mankoj = evento[1], evento[2]
                    if mankoj:
                        messagebox.showwarning("Mankantaj iloj", "Ne trovitaj: " + ", ".join(mankoj))
        except queue.Empty:
            pass
        self._ĝisdatigi_ĉion()
        self.radiko.after(200, self._prilabori_vicon)

    def _agordi_titolon(self, titolo):
        if titolo != self._lasta_titolo:
            self._lasta_titolo = titolo
            self.radiko.title(titolo)

    def _ĝisdatigi_ĉion(self):
        for e in self._ĝisdatigotaj:
            self._ĝisdatigi_vicon(e)
        self._ĝisdatigotaj.clear()
        if self.planilo is not None and self.planilo.is_alive():
            eroj = self._eroj_por_progreso(self.planilo.eroj)
            paĝoj = sum(e.paĝoj for e in eroj) or 1
            faritaj = sum(e.paĝoj * e.progreso if e.paĝoj else 0 for e in eroj)
            self.tuta_progreso["value"] = int(1000 * faritaj / paĝoj)
            pretaj = sum(1 for e in eroj if e.progreso >= 1.0 or e.stato == "ERARO")
            self.var_stato.set("%d/%d eroj · %d/%d paĝoj · CPU %d%%" % (
                pretaj, len(eroj), int(faritaj), paĝoj, self.planilo.cpu))
            if self.eta_kalkulilo is not None:
                nun_m = time.monotonic()
                kurantaj = list(self.planilo.kurantaj)
                paŭzita = bool(kurantaj) and all(l.paŭzita for l in kurantaj)
                titolo = self.eta_kalkulilo.ĝisdatigi(eroj, paŭzita=paŭzita, nun_mono=nun_m)
                if nun_m - self._lasta_titola_ĝisdatigo >= 1.0 or paŭzita:
                    self._lasta_titola_ĝisdatigo = nun_m
                    self._agordi_titolon(titolo)
        elif self.reduktisto is not None and self.reduktisto.is_alive():
            eroj = self._eroj_por_progreso(self.reduktisto.eroj)
            paĝoj = sum(e.paĝoj for e in eroj) or 1
            faritaj = sum(e.farita_paĝoj for e in eroj)
            self.tuta_progreso["value"] = int(1000 * faritaj / paĝoj)
            pretaj = sum(1 for e in eroj if e.progreso >= 1.0)
            self.var_stato.set("Reduktas: %d/%d eroj · %d/%d bildoj" % (
                pretaj, len(eroj), int(faritaj), paĝoj))
            if self.eta_kalkulilo is not None:
                nun_m = time.monotonic()
                titolo = self.eta_kalkulilo.ĝisdatigi(eroj, paŭzita=False, nun_mono=nun_m)
                if nun_m - self._lasta_titola_ĝisdatigo >= 1.0:
                    self._lasta_titola_ĝisdatigo = nun_m
                    self._agordi_titolon(titolo)
        elif self.planilo is not None or self.reduktisto is not None:
            self.tuta_progreso["value"] = 1000

    # ------------------------------------------------------------------
    # Protokolo: «tail -f» enkonstruita
    # ------------------------------------------------------------------
    def _ŝanĝi_vostan_dosieron(self, vojo, nur_novajn=False):
        self.vosto_vojo = vojo
        try:
            grando = os.path.getsize(vojo)
        except OSError:
            grando = 0
        if nur_novajn:
            # nur linioj skribotaj ekde nun; la lanĉa linio de ĉi tiu lanĉo
            # (skribata poste de la fona kontrolo de iloj) ankaŭ ne aperu
            self.vosto_pozicio = grando
            self.kaŝi_lanĉan_linion = True
        else:
            self.vosto_pozicio = max(0, grando - 8000)   # montru la finon de malnova protokolo
            self.kaŝi_lanĉan_linion = False
        self.etikedo_protokolo.config(text="Protokolo (tail -f %s)" % vojo)

    def _legi_voston(self):
        try:
            if self.vosto_vojo and os.path.exists(self.vosto_vojo):
                grando = os.path.getsize(self.vosto_vojo)
                if grando < self.vosto_pozicio:
                    self.vosto_pozicio = 0
                if grando > self.vosto_pozicio:
                    with open(self.vosto_vojo, "rb") as f:
                        f.seek(self.vosto_pozicio)
                        datumoj = f.read(grando - self.vosto_pozicio)
                    lasta = datumoj.rfind(b"\n")
                    if lasta >= 0:
                        self.vosto_pozicio += lasta + 1
                        teksto = datumoj[:lasta + 1].decode("utf-8", "replace")
                        if getattr(self, "kaŝi_lanĉan_linion", False):
                            teksto = "".join(l for l in teksto.splitlines(True)
                                             if "Tekstrekonilo lanĉita" not in l)
                        if teksto:
                            self._aldoni_tekston(teksto)
        except OSError:
            pass
        self.radiko.after(300, self._legi_voston)

    def _aldoni_tekston(self, teksto):
        ĉe_fino = self.teksto.yview()[1] >= 0.999
        self.teksto.config(state="normal")
        for linio in teksto.splitlines(True):
            etikedo = ()
            if "ERARO" in linio or "error" in linio.lower():
                etikedo = ("eraro",)
            elif "FARITA" in linio or "FINITA" in linio:
                etikedo = ("bona",)
            elif "ETA " in linio:
                etikedo = ("stato",)
            self.teksto.insert("end", linio, etikedo)
        linioj = int(self.teksto.index("end-1c").split(".")[0])
        if linioj > 6000:
            self.teksto.delete("1.0", "%d.0" % (linioj - 5000))
        self.teksto.config(state="disabled")
        if ĉe_fino:
            self.teksto.see("end")

    def _dekstra_klako_protokolo(self, ev):
        self.teksto.focus_set()
        try:
            self.menuo_protokolo.tk_popup(ev.x_root, ev.y_root)
        finally:
            self.menuo_protokolo.grab_release()
        return "break"

    def _kopii_protokolon(self, ĉion=False):
        try:
            if ĉion:
                teksto = self.teksto.get("1.0", "end-1c")
            else:
                teksto = self.teksto.get("sel.first", "sel.last")
        except tk.TclError:
            teksto = self.teksto.get("1.0", "end-1c")   # nenio elektita: kopiu ĉion
        self.teksto.clipboard_clear()
        self.teksto.clipboard_append(teksto)

    def _elekti_ĉion_protokolon(self):
        self.teksto.tag_add("sel", "1.0", "end-1c")

    def _viŝi_protokolon(self):
        self.teksto.config(state="normal")
        self.teksto.delete("1.0", "end")
        self.teksto.config(state="disabled")

    # ------------------------------------------------------------------
    def pri(self):
        messagebox.showinfo(
            "Pri Tekstrekonilo",
            "Tekstrekonilo — OCR de gazetoj por BitArkivo\n\n"
            "ocrmypdf + tesseract → PDF/A-2 en <dosierujo>/_pdfa/\n"
            "Protokolo: <dosierujo>/_progreso.log\n"
            "Gvidilo: gazetoj/TODO/archivar_revistas_llm.md\n\n"
            "%s · tesseract %s · gs %s" % (kerno.versio("ocrmypdf"),
                                           kerno.versio("tesseract"), kerno.versio("gs")))

    def fermi(self):
        if self._laboras():
            if not messagebox.askyesno("Eliri", "Laboro ankoraŭ ruliĝas. Ĉu haltigi kaj eliri?"):
                return
            if self.planilo is not None and self.planilo.is_alive():
                self.planilo.haltigi()
            if self.reduktisto is not None and self.reduktisto.is_alive():
                self.reduktisto.haltigi()
        if getattr(self, "_cpu_post", None) is not None:
            try:
                self.radiko.after_cancel(self._cpu_post)
            except tk.TclError:
                pass
            self._cpu_post = None
        self.radiko.destroy()


def ĉefa():
    radiko = tk.Tk()
    try:
        ttk.Style(radiko).theme_use("clam")
    except tk.TclError:
        pass
    app = Tekstrekonilo(radiko)
    argumentoj = [a for a in sys.argv[1:] if os.path.exists(a)]
    if argumentoj:
        radiko.after(200, lambda: app.ŝargi(argumentoj))
    radiko.mainloop()


if __name__ == "__main__":
    ĉefa()

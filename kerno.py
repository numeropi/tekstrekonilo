# -*- coding: utf-8 -*-
"""Kerno de Tekstrekonilo: analizo de PDF-oj, lingvo-detektado, OCR-laboroj
kaj la planilo, kiu reguligas la paralelecon laŭ la CPU-uzo.

Neniu dependo de Tk ĉi tie, por ke ĉio estu testebla sen fenestro.
Kongrua kun Python 3.8.
"""
import collections
import datetime
import math
import multiprocessing
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

# ---------------------------------------------------------------------------
# Konstantoj kaj iloj
# ---------------------------------------------------------------------------

APP_DOSIERUJO = os.path.dirname(os.path.abspath(__file__))
VENV_BIN = "/home/kapis/.pyenv/versions/bitarkivo/bin"
VERAPDF = "/home/kapis/programas/verapdf/verapdf"
KROMAĴO = os.path.join(APP_DOSIERUJO, "ocrmypdf_progreso.py")
MRC_SKRIPTO = os.path.join(APP_DOSIERUJO, "mrc_pdfa.py")
SONO_FINO = "/usr/share/sounds/freedesktop/stereo/complete.oga"

BILDAJ_SUFIKSOJ = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".ppm", ".pgm",
                   ".pbm", ".bmp", ".jp2", ".webp")
PRETERLASATAJ_DOSIERUJOJ = {"ocred", "konvertita", "__pycache__", "pdfa",
                            "escaneos", "reduktitaj", "originaloj"}
REDUKTITAJ_SUBDOSIERUJO = "reduktitaj"   # malnova (ne plu uzata)
ORIGINALOJ_SUBDOSIERUJO = "originaloj"   # la originaloj estas movataj ĉi tien
ELIGA_SUBDOSIERUJO = "_pdfa"          # laŭ la gvidilo: labor-PDF/A en TODO/<Gazeto>/_pdfa/
PROTOKOLA_NOMO = "_progreso.log"      # laŭ la gvidilo §0.1 (tail -f)
DEFAŬLTAJ_LINGVOJ = "epo"             # laŭ la gvidilo: Tesseract «epo» defaŭlte
NPROC = os.cpu_count() or 1


def trovi_programon(nomo, preferataj=()):
    """Redonas la absolutan vojon de programo (preferante la donitajn vojojn)."""
    for vojo in preferataj:
        if os.path.isfile(vojo) and os.access(vojo, os.X_OK):
            return vojo
    return shutil.which(nomo)


OCRMYPDF = trovi_programon("ocrmypdf", [VENV_BIN + "/ocrmypdf"])
IMG2PDF = trovi_programon("img2pdf", [VENV_BIN + "/img2pdf"])
VENV_PITONO = trovi_programon("python3", [VENV_BIN + "/python"])
TESSERACT = trovi_programon("tesseract")
GS = trovi_programon("gs")


def ruli(argumentoj, tempolimo=120, enigo=None):
    """Rulas komandon kaj redonas (elirkodo, stdout, stderr)."""
    try:
        r = subprocess.run(argumentoj, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True,
                           errors="replace", timeout=tempolimo, input=enigo)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "tempolimo superita"
    except OSError as e:
        return -1, "", str(e)


def natura_ŝlosilo(teksto):
    """Ordiga ŝlosilo «natura»: p2 < p10."""
    return [int(p) if p.isdigit() else p.lower()
            for p in re.split(r"(\d+)", teksto)]


def nun_hhmm():
    return datetime.datetime.now().strftime("%H:%M")


def daŭro_teksto(sekundoj):
    sekundoj = max(0, int(sekundoj))
    h, resto = divmod(sekundoj, 3600)
    return "%dh%02dm" % (h, resto // 60)


def teksta_breto(frakcio, larĝo=20):
    frakcio = min(1.0, max(0.0, frakcio))
    plenaj = int(round(frakcio * larĝo))
    return "█" * plenaj + "·" * (larĝo - plenaj)


def libera_spaco_gb(vojo):
    try:
        while vojo and not os.path.exists(vojo):
            vojo = os.path.dirname(vojo)
        return shutil.disk_usage(vojo or "/").free / 1e9
    except OSError:
        return float("nan")


# ---------------------------------------------------------------------------
# Versioj kaj instalitaj lingvoj
# ---------------------------------------------------------------------------

_versioj = {}


def versio(programo):
    """Mallonga versio de ilo (kaŝmemorita)."""
    if programo in _versioj:
        return _versioj[programo]
    teksto = "?"
    if programo == "tesseract" and TESSERACT:
        _, el, er = ruli([TESSERACT, "--version"], 20)
        m = re.search(r"tesseract\s+v?([\d.]+)", el + er)
        teksto = m.group(1) if m else "?"
    elif programo == "ocrmypdf" and OCRMYPDF:
        _, el, er = ruli([OCRMYPDF, "--version"], 60)
        teksto = (el or er).strip().splitlines()[0] if (el or er).strip() else "?"
    elif programo == "gs" and GS:
        _, el, _ = ruli([GS, "--version"], 20)
        teksto = el.strip() or "?"
    _versioj[programo] = teksto
    return teksto


def gs_havas_tekstan_cimon():
    """Ghostscript 10.0.0–10.02.0 koruptas PDF-ojn kun ekzistanta teksto
    (ocrmypdf rifuzas --skip-text + PDF/A kun ĝi)."""
    try:
        partoj = [int(x) for x in versio("gs").split(".")[:3]]
        while len(partoj) < 3:
            partoj.append(0)
        return (10, 0, 0) <= tuple(partoj) < (10, 2, 1)
    except ValueError:
        return False


_lingvoj_kaŝmemoro = None
_lingvoj_kaŝmemoro_tempo = 0.0
LINGVOJ_KAŜMEMORO_SEKUNDOJ = 3.0   # mallonga kaŝmemoro; neniam «nur je la lanĉo»


def instalitaj_lingvoj(refreŝigi=False):
    """Redonas (aro de instalitaj lingvoj de tesseract, tessdata-dosierujo).

    Rulas «tesseract --list-langs» denove, se la kaŝmemoro estas pli olda ol
    LINGVOJ_KAŜMEMORO_SEKUNDOJ (aŭ se refreŝigi=True). Tiel lingvoj instalitaj
    dum Tekstrekonilo estas malfermita estas rekonataj sen rekomenci ĝin.
    """
    global _lingvoj_kaŝmemoro, _lingvoj_kaŝmemoro_tempo
    if (not refreŝigi and _lingvoj_kaŝmemoro is not None
            and time.monotonic() - _lingvoj_kaŝmemoro_tempo < LINGVOJ_KAŜMEMORO_SEKUNDOJ):
        return _lingvoj_kaŝmemoro
    lingvoj, dosierujo = set(), "/usr/share/tesseract-ocr/5/tessdata"
    if TESSERACT:
        _, el, er = ruli([TESSERACT, "--list-langs"], 20)
        linioj = (el + er).splitlines()
        for linio in linioj:
            m = re.search(r'"(.+?)"', linio)
            if m:
                dosierujo = m.group(1).rstrip("/")
            elif linio.strip() and " " not in linio.strip():
                lingvoj.add(linio.strip())
    if lingvoj or _lingvoj_kaŝmemoro is None:
        _lingvoj_kaŝmemoro = (lingvoj, dosierujo)
        _lingvoj_kaŝmemoro_tempo = time.monotonic()
    else:
        # tesseract malsukcesis/tempolimiĝis: konservu la antaŭan liston
        _lingvoj_kaŝmemoro_tempo = time.monotonic()
    return _lingvoj_kaŝmemoro


def normigi_lingvojn(teksto):
    """«fra, eng» -> «epo+fra+eng»; Esperanto ĉiam ĉeestas kaj unua."""
    kodoj = [k for k in re.split(r"[+,;\s]+", teksto or "") if k]
    rezulto = ["epo"]
    for k in kodoj:
        if k not in rezulto:
            rezulto.append(k)
    return "+".join(rezulto)


def mankantaj_lingvoj(lingvoj_teksto):
    instalitaj, _ = instalitaj_lingvoj()
    return [k for k in lingvoj_teksto.split("+") if k and k not in instalitaj]


def instal_instrukcioj(kodoj):
    """Teksto, kiu klarigas kiel instali mankantajn lingvojn de tesseract."""
    _, dosierujo = instalitaj_lingvoj()
    pakoj = " ".join("tesseract-ocr-" + k.replace("_", "-").lower() for k in kodoj)
    linioj = [
        "Tesseract ne havas jenajn lingvojn: " + ", ".join(kodoj),
        "",
        "Plej simple (pakoj de Ubuntu/Mint, la PPA de tesseract 5 jam estas aktiva):",
        "    sudo apt install " + pakoj,
        "",
        "Aŭ elŝutu la plej bonan modelon (tessdata_best) rekte en la tessdata-dosierujon:",
    ]
    for k in kodoj:
        linioj.append("    sudo wget -O %s/%s.traineddata "
                      "https://github.com/tesseract-ocr/tessdata_best/raw/main/%s.traineddata"
                      % (dosierujo, k, k))
    linioj += ["", "Post la instalo ne necesas rekomenci Tekstrekonilon:",
               "premu «Rekontroli», kaj se ĉiuj lingvoj jam estas instalitaj,",
               "ĝi daŭrigos (kontrolu permane per: tesseract --list-langs)."]
    return "\n".join(linioj)


# ---------------------------------------------------------------------------
# Eroj kaj ilia analizo
# ---------------------------------------------------------------------------

# --- markoj (☑/☐) dum kuranta laboro ---------------------------------------
# La uzanto povas malmarki erojn dum OCR / «Krei ocr.txt» / «Redukti bildojn».
# Ero de la kuranta laboro, kiu estis markita je la komenco (aŭ poste) kaj estas
# malmarkita kiam la laboro atingas ĝin, estas preterlasita.  Se ĝi estas
# remarkita antaŭ ol la laboro finiĝas, ĝi estas prilaborita.
MARKO_SERURO = threading.Lock()


def prepari_markojn_de_laboro(eroj):
    """Voku (en la ĉefa fadeno) antaŭ ol lanĉi laboron super ĉi tiuj eroj."""
    with MARKO_SERURO:
        for e in eroj:
            e.en_kuranta_laboro = True
            e.iam_markita_en_laboro = bool(e.markita)


def fini_markojn_de_laboro(eroj):
    with MARKO_SERURO:
        for e in eroj:
            e.en_kuranta_laboro = False


def agordi_markon(ero, valoro):
    with MARKO_SERURO:
        ero.markita = bool(valoro)
        if ero.markita and getattr(ero, "en_kuranta_laboro", False):
            ero.iam_markita_en_laboro = True


def baskuli_markon(ero):
    with MARKO_SERURO:
        ero.markita = not ero.markita
        if ero.markita and getattr(ero, "en_kuranta_laboro", False):
            ero.iam_markita_en_laboro = True


# Sekundoj kiujn la laboro atendas remarkon kiam ĉiuj restantaj eroj estas
# malmarkitaj kaj nenio kuras; poste la malmarkitaj estas preterlasitaj.
ATENDO_REMARKO = 15


def ero_prokrastita_pro_malmarko(ero):
    """True se la ero apartenas al la kuranta laboro sed nun estas malmarkita
    (kaj estis markita je la komenco aŭ poste)."""
    with MARKO_SERURO:
        return (getattr(ero, "en_kuranta_laboro", False) and not ero.markita
                and getattr(ero, "iam_markita_en_laboro", False))


class Ero:
    """Unu ero de la listo: PDF-dosiero aŭ dosierujo kun skanitaj bildoj."""

    def __init__(self, vojo, speco):
        self.vojo = vojo
        self.speco = speco              # "pdf" aŭ "bildoj"
        self.nomo = os.path.basename(vojo.rstrip("/"))
        self.markita = True
        self.lingvoj = None             # propraj lingvoj (None = la ĝeneralaj)
        self.paĝoj = 0
        self.bildoj = 0
        self.ppi = None
        self.havas_tekston = False
        self.ĉu_ocr = False
        self.ocr_ilo = ""
        self.ocr_dato = ""
        self.klaso = ""                 # skanaĵo / ocr / teksta / bildoj / malplena
        self.bildaj_dosieroj = []
        self.eligo = None
        self.eligo_dato = ""
        self.stato = "analizota"
        self.progreso = 0.0
        self.farita_paĝoj = 0
        self.eraro = ""
        self.pdfa = ""
        self.iid = None
        self.bajtoj_antaŭ = None     # grandeco antaŭ OCR/redukto (bajtoj)
        self.bajtoj_post = None      # grandeco post OCR/redukto (bajtoj)
        self.redukta_dosierujo = ""  # PDF: subdosierujo <nomo>_paginas/ kun la reduktitaj bildoj
        self.epo_nor_teksto = ""     # vojo de la kreita <fonto>.ocr.epo.nor.txt (se petita)
        self.epo_nor_eraro = False
        self.analizita = False       # metadatumoj (paĝoj, teksta tavolo, OCR…) jam legitaj?

    # Tekstoj por la kolumnoj de la listo
    def teksto_bildoj(self):
        if self.speco == "bildoj":
            return "jes (%d bildoj)" % self.bildoj
        if not self.bildoj:
            return "ne"
        if self.ppi:
            return "jes (%d, %s ppi)" % (self.bildoj, self.ppi)
        return "jes (%d)" % self.bildoj

    def teksto_ocr(self):
        if self.klaso == "teksta":
            return "teksta PDF, ne bezonas OCR"
        if self.ĉu_ocr:
            t = "jes"
            if self.ocr_dato:
                t += ", " + self.ocr_dato
            if self.ocr_ilo:
                t += " (" + self.ocr_ilo + ")"
            return t
        if self.havas_tekston:
            return "havas tekston (ne OCR)"
        return "ne"


EPO_NOR_LINGVOJ = "epo+nor"
EPO_NOR_SUFIKSO = ".ocr.epo.nor.txt"


def sufikso_de_ocr_teksto(lingvoj):
    """.ocr.<lingvoj>.txt kun la lingvoj apartigitaj per punktoj: epo+swe → .ocr.epo.swe.txt."""
    lingvoj = normigi_lingvojn(lingvoj or "epo")
    return ".ocr." + lingvoj.replace("+", ".") + ".txt"


def lingvoj_el_metadatumoj(pdf):
    """Lingvoj de la OCR laŭ la metadatumoj de la PDF (ba:ocrRecepto «langs=…»).

    Redonas ekz. «epo+swe», aŭ "" se la PDF ne havas tiun informon."""
    teksto = ""
    try:
        kodo, el, _ = ruli(["exiftool", "-s3", "-XMP-ba:OcrRecepto", pdf], 120)
        if kodo == 0:
            teksto = el
    except Exception:  # noqa: BLE001
        teksto = ""
    if "langs=" not in teksto:
        # sen exiftool: serĉi en la XMP (kutime ne kunpremita), po pecoj
        try:
            with open(pdf, "rb") as f:
                resto = b""
                while True:
                    peco = f.read(4 << 20)
                    if not peco:
                        break
                    datumoj = resto + peco
                    m = re.search(rb"ocrRecepto[^<]{0,400}?langs=([A-Za-z0-9_+]+)", datumoj)
                    if m:
                        return m.group(1).decode("ascii", "replace")
                    resto = datumoj[-600:]
        except OSError:
            return ""
        return ""
    m = re.search(r"langs=([A-Za-z0-9_+]+)", teksto)
    return m.group(1) if m else ""


def vojo_de_epo_nor_teksto(ero, lingvoj=None):
    """<fonto>.ocr.<lingvoj>.txt apud la fonto (sen lingvoj: la malnova .ocr.epo.nor.txt).

    PDF: samnoma dosiero apud la PDF (sen la sufikso .pdf).
    Bilda dosierujo: apud la dosierujo (en ĝia patra dosierujo), kun ĝia nomo.
    """
    vojo = ero.vojo.rstrip("/") or ero.vojo
    if ero.speco == "pdf":
        vojo = os.path.splitext(vojo)[0]
    return vojo + (sufikso_de_ocr_teksto(lingvoj) if lingvoj else EPO_NOR_SUFIKSO)


def kalkuli_eligon(ero, eliga_dosierujo):
    nomo = ero.nomo
    if ero.speco == "pdf":
        nomo = os.path.splitext(nomo)[0]
    return os.path.join(eliga_dosierujo, nomo + ".pdf")


def analizi_pdf(ero):
    """Plenigas la informojn de PDF-ero per poppler-iloj."""
    vojo = ero.vojo
    _, el, _ = ruli(["pdfinfo", "-isodates", vojo], 60)
    info = {}
    for linio in el.splitlines():
        ŝlosilo, _, valoro = linio.partition(":")
        info[ŝlosilo.strip()] = valoro.strip()
    try:
        ero.paĝoj = int(info.get("Pages", "0") or 0)
    except ValueError:
        ero.paĝoj = 0
    produktilo = info.get("Producer", "") + " " + info.get("Creator", "")
    lasta = max(1, min(ero.paĝoj or 30, 30))

    # Bildoj (pdfimages -list): nur la unuaj 30 paĝoj, por rapideco
    _, el, _ = ruli(["pdfimages", "-list", "-l", str(lasta), vojo], 180)
    bildoj, ppioj = 0, []
    for linio in el.splitlines()[2:]:
        kampoj = linio.split()
        if len(kampoj) >= 14 and kampoj[2] == "image":
            bildoj += 1
            try:
                ppioj.append(int(kampoj[12]))
            except ValueError:
                pass
    ero.bildoj = bildoj
    if ppioj:
        ppioj.sort()
        ero.ppi = ppioj[len(ppioj) // 2]

    # Tiparoj: GlyphLessFont = nevidebla OCR-tavolo de tesseract/ocrmypdf
    _, tiparoj, _ = ruli(["pdffonts", "-l", str(lasta), vojo], 60)

    # Teksto en kelkaj specimenaj paĝoj
    specimenoj = sorted({1, max(1, ero.paĝoj // 2), max(1, ero.paĝoj)})
    signoj = 0
    for p in specimenoj:
        _, t, _ = ruli(["pdftotext", "-f", str(p), "-l", str(p), vojo, "-"], 60)
        signoj += sum(1 for c in t if c.isalnum())
    ero.havas_tekston = signoj / float(len(specimenoj)) >= 25

    ocr_ilo = ""
    if "GlyphLessFont" in tiparoj:
        ocr_ilo = "tesseract"
    m = re.search(r"ocrmypdf|tesseract|abbyy|finereader|omnipage|readiris|"
                  r"paper capture|kofax|nuance", produktilo, re.I)
    if m:
        ocr_ilo = m.group(0)
    if ero.havas_tekston and not ocr_ilo and bildoj and bildoj >= 0.8 * lasta:
        ocr_ilo = "nekonata ilo"     # teksto super skanaĵoj = iu OCR
    # Teksta PDF sen bildoj, nur trapasinta ocrmypdf (--skip-text), ne estas «OCR»
    ero.ĉu_ocr = (bool(ocr_ilo) and ero.havas_tekston
                  and (bildoj > 0 or "GlyphLessFont" in tiparoj))
    ero.ocr_ilo = ocr_ilo if ero.ĉu_ocr else ""
    if ero.ĉu_ocr:
        dato = info.get("ModDate") or info.get("CreationDate") or ""
        ero.ocr_dato = dato[:10]

    if bildoj and not ero.havas_tekston:
        ero.klaso = "skanaĵo"
    elif ero.ĉu_ocr:
        ero.klaso = "ocr"
    elif ero.havas_tekston and not bildoj:
        ero.klaso = "teksta"
    elif ero.havas_tekston:
        ero.klaso = "teksto+bildoj"
    else:
        ero.klaso = "malplena"
    # Defaŭlte ĉiuj eroj restas markitaj (ankaŭ PDF-oj kun teksta tavolo);
    # nur la uzanto malmarkas.


def analizi_bildojn(ero):
    dosieroj = [os.path.join(ero.vojo, d) for d in os.listdir(ero.vojo)
                if d.lower().endswith(BILDAJ_SUFIKSOJ)
                and os.path.isfile(os.path.join(ero.vojo, d))]
    dosieroj.sort(key=lambda v: natura_ŝlosilo(os.path.basename(v)))
    ero.bildaj_dosieroj = dosieroj
    ero.bildoj = ero.paĝoj = len(dosieroj)
    ero.klaso = "bildoj"
    ero.markita = True



# ---------------------------------------------------------------------------
# Grandecoj «Antaŭ (MB)» / «Post (MB)» por la listo
# ---------------------------------------------------------------------------

def _bildaj_bajtoj(dosierujo):
    """Sumo de la bildoj rekte en dosierujo (sen subdosierujoj kiel originaloj/)."""
    tuta = 0
    try:
        nomoj = os.listdir(dosierujo)
    except OSError:
        return None
    for d in nomoj:
        p = os.path.join(dosierujo, d)
        if d.lower().endswith(BILDAJ_SUFIKSOJ) and os.path.isfile(p):
            try:
                tuta += os.path.getsize(p)
            except OSError:
                pass
    return tuta


def kalkuli_bajtojn_antaŭ(ero):
    """PDF: grandeco de la PDF; bilda dosierujo: sumo de ĝiaj bildoj (sen originaloj/)."""
    if ero.speco == "pdf":
        try:
            return os.path.getsize(ero.vojo)
        except OSError:
            return None
    return _bildaj_bajtoj(ero.vojo)


def kalkuli_bajtojn_post_redukto(ero):
    """Post «Redukti bildojn»: bilda dosierujo → bildoj restantaj en ĝi (sen originaloj/);
    PDF → la reduktita PDF (samnoma, samloke)."""
    if ero.speco == "pdf":
        try:
            return os.path.getsize(ero.vojo)
        except OSError:
            return None
    return _bildaj_bajtoj(ero.vojo)


def kalkuli_bajtojn_post_ocr(ero):
    """Post «Rekoni OCR»: grandeco de la rezulta PDF (ero.eligo)."""
    if ero.eligo and os.path.isfile(ero.eligo):
        try:
            return os.path.getsize(ero.eligo)
        except OSError:
            return None
    return None


def teksto_mb(bajtoj):
    if bajtoj is None:
        return "—"
    mb = bajtoj / (1024.0 * 1024.0)
    if mb >= 1.0:
        return "%.1f MB" % mb
    if bajtoj == 0:
        return "0 MB"
    if mb >= 0.01:
        return "%.2f MB" % mb
    return "%.3f MB" % mb


def resumo_mb(eroj):
    """«Antaŭ X MB → Post Y MB» por la eroj kiuj havas ambaŭ valorojn."""
    kun = [e for e in eroj if e.bajtoj_antaŭ is not None and e.bajtoj_post is not None]
    if not kun:
        return ""
    a = sum(e.bajtoj_antaŭ for e in kun)
    p = sum(e.bajtoj_post for e in kun)
    ŝpar = 100.0 * (1.0 - p / float(a)) if a else 0.0
    return "Antaŭ %s → Post %s (%+.1f%%)" % (teksto_mb(a), teksto_mb(p), -ŝpar)


def analizi(ero, eliga_dosierujo):
    try:
        if ero.speco == "pdf":
            analizi_pdf(ero)
        else:
            analizi_bildojn(ero)
    except Exception as e:      # ne lasu unu malbonan dosieron haltigi ĉion
        ero.eraro = "analizo: %s" % e
    ero.eligo = kalkuli_eligon(ero, eliga_dosierujo)
    ero.bajtoj_antaŭ = kalkuli_bajtojn_antaŭ(ero)
    if os.path.exists(ero.eligo) and os.path.abspath(ero.eligo) != os.path.abspath(ero.vojo):
        if ero.bajtoj_post is None and not ero.redukta_dosierujo:
            ero.bajtoj_post = kalkuli_bajtojn_post_ocr(ero)   # OCR-eligo jam ekzistas
        ero.eligo_dato = datetime.datetime.fromtimestamp(
            os.path.getmtime(ero.eligo)).strftime("%Y-%m-%d %H:%M")
        ero.stato = "eligo jam ekzistas (%s)" % ero.eligo_dato
    else:
        ero.stato = "atendas" if ero.markita else "ne markita"
    ero.analizita = True


def prepari_sen_analizo(ero, eliga_dosierujo):
    """Malmultekosta preparado kiam ero estas aldonita (sen legi metadatumojn):
    nur la eliga vojo kaj la grandeco «Antaŭ (MB)». La metadatumoj estas legitaj
    poste per la butono «Legi metadatumojn» aŭ aŭtomate kiam laboro bezonas ilin."""
    ero.eligo = kalkuli_eligon(ero, eliga_dosierujo)
    ero.bajtoj_antaŭ = kalkuli_bajtojn_antaŭ(ero)
    ero.analizita = False
    ero.stato = "metadatumoj ne legitaj"


def certigi_analizon(ero, eliga_dosierujo=None, protokolo=None):
    """Legas la metadatumojn de la ero se ili ankoraŭ ne estis legitaj."""
    if getattr(ero, "analizita", False):
        return False
    markita = ero.markita
    if not eliga_dosierujo:
        eliga_dosierujo = (os.path.dirname(ero.eligo) if ero.eligo
                           else os.path.dirname(ero.vojo.rstrip("/")))
    if protokolo:
        protokolo("[%s] legas metadatumojn (ankoraŭ ne legitaj)" % ero.nomo)
    analizi(ero, eliga_dosierujo)
    ero.markita = markita
    return True


SEN_TEKSTO_MESAĜO = "neniu teksta tavolo — uzu la butonon OCR"


def pdf_teksta_tavolo(vojo, ruli_fn=None):
    """Ĉu la PDF jam havas tekstan tavolon (OCR aŭ denaska teksto)?

    Redonas (havas, priskribo). Uzata de «Krei ocr.txt»: se jes, la teksto estas
    nur eltirata per pdftotext -layout, sen refari la OCR-on.
    ruli_fn: optional runner with the same signature as ruli() (used by Laboro
    so Halt/CPU-pause can signal the child processes)."""
    ruli_fn = ruli_fn or ruli
    _, info, _ = ruli_fn(["pdfinfo", vojo], 60)
    paĝoj = 0
    for linio in info.splitlines():
        if linio.startswith("Pages:"):
            try:
                paĝoj = int(linio.split(":", 1)[1].strip())
            except ValueError:
                paĝoj = 0
    _, tiparoj, _ = ruli_fn(["pdffonts", vojo], 180)
    n_tiparoj = sum(1 for l in tiparoj.splitlines()[2:] if l.strip())
    _, teksto, _ = ruli_fn(["pdftotext", vojo, "-"], 900)
    signoj = sum(1 for c in teksto if c.isalnum())
    mezumo = signoj / float(max(1, paĝoj))
    havas = signoj >= 25 and (mezumo >= 25 or (n_tiparoj > 0 and mezumo >= 10))
    return havas, ("%d paĝoj, %d tiparoj, %d literoj/ciferoj (%.0f po paĝo)"
                   % (paĝoj, n_tiparoj, signoj, mezumo))


def serĉi_erojn(radiko, rekursie=True):
    """Trovas la erojn sub dosierujo: ĉiu PDF, kaj ĉiu dosierujo kun bildoj.

    rekursie=False: nur la enhavo rekte en la dosierujo (la PDF-oj rekte en ĝi,
    kaj la dosierujo mem se ĝi enhavas bildojn); la subdosierujoj estas
    preterlasataj. Uzata kiam oni faligas aŭ malfermas dosierujon."""
    eroj = []
    for dosierujo, subdosierujoj, dosieroj in os.walk(radiko):
        if not rekursie:
            subdosierujoj[:] = []
        subdosierujoj[:] = sorted(
            [d for d in subdosierujoj
             if not d.startswith((".", "_")) and not d.endswith(".borrar")
             and d not in PRETERLASATAJ_DOSIERUJOJ],
            key=natura_ŝlosilo)
        dosieroj.sort(key=natura_ŝlosilo)
        if any(d.lower().endswith(BILDAJ_SUFIKSOJ) for d in dosieroj):
            eroj.append(Ero(dosierujo, "bildoj"))
        for d in dosieroj:
            if d.lower().endswith(".pdf"):
                eroj.append(Ero(os.path.join(dosierujo, d), "pdf"))
    # PDF-oj kun la sama nomo en malsamaj subdosierujoj: aldonu la gepatron
    nomoj = collections.Counter(os.path.splitext(e.nomo)[0] for e in eroj)
    for e in eroj:
        if nomoj[os.path.splitext(e.nomo)[0]] > 1 and e.speco == "pdf":
            e.nomo = os.path.basename(os.path.dirname(e.vojo)) + "_" + e.nomo
    return eroj


# ---------------------------------------------------------------------------
# Aŭtodetekto de lingvoj
# ---------------------------------------------------------------------------

HALTVORTOJ = {
    "epo": "kaj estas la de en al por kun ne ke mi vi li ŝi ni ili ĝi tiu tio kiu kio "
           "kiel sed aŭ pri el se ankaŭ nur jam tre estis estos sur sub inter dum post "
           "antaŭ ĉe ĉi ĉu da ol oni pli plej unu ties kies ĉiuj ĉio iu io nenio tiam "
           "kiam nun tamen do ja eĉ ĝis per pro sen laŭ krom jen jes ankoraŭ esperanto "
           "estu povas devas tiel ĉar",
    "eng": "the and of to in is that for it with as was on be by this are from at or "
           "have not which his her they you we",
    "fra": "le les des du et est une un que qui dans pour pas sur au aux ce cette sont "
           "avec il elle nous vous mais été par",
    "spa": "el los las del y es una un que en por con no se su para al lo como más pero "
           "sus fue son está muy también",
    "por": "o os as do da dos das e é um uma que em no na nos para com não se por mais "
           "como ao foi são também",
    "deu": "der die das und ist nicht ein eine zu den von mit sich des auf für im dem "
           "auch es an werden aus er sie",
    "ita": "il lo gli della di e è che per non un una del le dei nel alla sono con anche "
           "più si",
    "nld": "de het een en van is dat niet op te zijn voor met die aan er maar ook als bij",
    "ces": "a je se na v že to s z do o jako pro ale jsou by k od jeho které tak",
    "pol": "i w z na się że nie do to jest jak o po a od przez dla jego ale są",
    "hun": "a az és hogy nem is egy meg van de ez már csak volt mint",
    "swe": "och att det som en på är för med av till den inte har om ett jag",
    "cat": "el la els les i de que és amb per una un als no del ho",
}
HALTVORTOJ = {k: set(v.split()) for k, v in HALTVORTOJ.items()}
EPO_UNIKAJ = {"kaj", "estas", "ankaŭ", "ĉe", "ĉi", "ĉu", "kiu", "kio", "kiel", "tiu",
              "tio", "estis", "estos", "ŝi", "ĝi", "aŭ", "laŭ", "ili", "ankoraŭ", "ĉar",
              "eĉ", "ĝis", "tiel", "povas", "devas", "oni", "kiam", "tiam"}
EPO_FINAĴOJ = ("oj", "ojn", "aj", "ajn", "on", "an", "as", "is", "os", "us", "iĝis",
               "igis", "anta", "inta")

ISO_AL_TESSERACT = {
    "en": "eng", "fr": "fra", "es": "spa", "pt": "por", "de": "deu", "it": "ita",
    "nl": "nld", "cs": "ces", "pl": "pol", "hu": "hun", "sv": "swe", "da": "dan",
    "no": "nor", "fi": "fin", "ca": "cat", "ro": "ron", "hr": "hrv", "sk": "slk",
    "sl": "slv", "lt": "lit", "lv": "lav", "et": "est", "tr": "tur", "ru": "rus",
    "uk": "ukr", "bg": "bul", "el": "ell", "ja": "jpn", "zh-cn": "chi_sim",
    "zh-tw": "chi_tra", "ko": "kor", "ar": "ara", "he": "heb", "id": "ind",
    "vi": "vie", "af": "afr", "sq": "sqi", "cy": "cym", "mk": "mkd", "fa": "fas",
    "hi": "hin", "th": "tha", "sw": "swa", "tl": "tgl", "so": "som",
}
SKRIBO_AL_LINGVO = {
    "Cyrillic": "rus", "Greek": "ell", "Han": "chi_sim", "Japanese": "jpn",
    "Hangul": "kor", "Arabic": "ara", "Hebrew": "heb", "Devanagari": "hin",
    "Thai": "tha", "Georgian": "kat", "Armenian": "hye",
}

try:
    import langdetect            # se disponebla (ĉe Kapis: jes, en la sistema Python)
    langdetect.DetectorFactory.seed = 0
except Exception:                # pragma: ne nepre
    langdetect = None


def _vortoj(teksto):
    return re.findall(r"[^\W\d_]+", teksto.lower())


def klasigi_pecon(vortoj, teksto=""):
    """Redonas la tesseract-kodon de la plej verŝajna lingvo de teksteropeco."""
    if len(vortoj) < 5:
        return None
    poentoj = {}
    for lingvo, aro in HALTVORTOJ.items():
        poentoj[lingvo] = sum(1 for v in vortoj if v in aro)
    poentoj["epo"] += (sum(2 for v in vortoj if v in EPO_UNIKAJ)
                       + 0.5 * sum(1 for v in vortoj if len(v) > 3 and v.endswith(EPO_FINAĴOJ))
                       + 2 * sum(1 for c in teksto if c in "ĉĝĥĵŝŭĈĜĤĴŜŬ"))
    plej = max(poentoj, key=poentoj.get)
    if plej == "epo" and poentoj["epo"] >= 0.25 * len(vortoj):
        return "epo"
    if langdetect is not None:
        try:
            for kandidato in langdetect.detect_langs(teksto or " ".join(vortoj)):
                if kandidato.prob >= 0.7:
                    kodo = ISO_AL_TESSERACT.get(kandidato.lang)
                    if kodo and not (kodo != "epo" and poentoj["epo"] >= 0.4 * len(vortoj)):
                        return kodo
                break
        except Exception:
            pass
    if poentoj[plej] >= 2:
        return plej
    return None


def detekti_lingvojn_el_teksto(teksto):
    """Redonas {lingvo: nombro_de_vortoj} laŭ pecoj de ~40 vortoj."""
    kalkulo = collections.Counter()
    peco = []
    for linio in teksto.splitlines() + [""]:
        if linio.strip():
            peco.append(linio)
        if (not linio.strip() and peco) or len(" ".join(peco).split()) >= 40:
            pecteksto = " ".join(peco)
            vortoj = _vortoj(pecteksto)
            lingvo = klasigi_pecon(vortoj, pecteksto)
            if lingvo:
                kalkulo[lingvo] += len(vortoj)
            peco = []
    return kalkulo


def mezaj_paĝoj(ero, nombro=3):
    n = ero.paĝoj or 1
    komenco = max(1, (n - nombro) // 2 + 1)
    return list(range(komenco, min(n, komenco + nombro - 1) + 1))


def aŭtodetekti_lingvojn(ero, protokolo=None):
    """OCR de 3 mezaj paĝoj (150 dpi) kaj detekto de la lingvoj.

    Redonas (trovitaj_instalitaj, mankantaj, detaloj).  Esperanto ĉiam
    estas en la rezulto, eĉ se ne detektita."""
    instalitaj, _ = instalitaj_lingvoj()
    provaj = ["epo"] + sorted(l for l in instalitaj if l not in ("epo", "osd"))[:7]
    provaj_teksto = "+".join(l for l in provaj if l in instalitaj) or "epo"
    tmp = tempfile.mkdtemp(prefix="tekstrekonilo_detekto_")
    teksto, skriboj = "", collections.Counter()
    try:
        bildoj = []
        if ero.speco == "bildoj":
            if not ero.bildaj_dosieroj:
                analizi_bildojn(ero)
            n = len(ero.bildaj_dosieroj)
            komenco = max(0, (n - 3) // 2)
            bildoj = ero.bildaj_dosieroj[komenco:komenco + 3]
        else:
            if not ero.paĝoj:
                analizi_pdf(ero)
            for p in mezaj_paĝoj(ero):
                prefikso = os.path.join(tmp, "p%04d" % p)
                ruli(["pdftoppm", "-r", "150", "-gray", "-png", "-f", str(p), "-l", str(p),
                      "-singlefile", ero.vojo, prefikso], 120)
                if os.path.exists(prefikso + ".png"):
                    bildoj.append(prefikso + ".png")
        for bildo in bildoj:
            if "osd" in instalitaj:
                _, el, er = ruli([TESSERACT, bildo, "stdout", "--psm", "0"], 120)
                m = re.search(r"Script:\s*(\w+)", el + er)
                k = re.search(r"Script confidence:\s*([\d.]+)", el + er)
                if m and (not k or float(k.group(1)) >= 1.0):
                    skriboj[m.group(1)] += 1
            _, el, _ = ruli([TESSERACT, bildo, "stdout", "-l", provaj_teksto, "--psm", "3"],
                            300)
            teksto += el + "\n\n"
            if protokolo:
                protokolo("[%s] aŭtodetekto: OCR de %s (%d signoj)"
                          % (ero.nomo, os.path.basename(bildo), len(el)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    kalkulo = detekti_lingvojn_el_teksto(teksto)
    sumo = float(sum(kalkulo.values())) or 1.0
    trovitaj = []
    for lingvo, n in kalkulo.most_common():
        if n / sumo >= 0.10 or (n / sumo >= 0.05 and n >= 40):
            trovitaj.append(lingvo)
    for skribo, n in skriboj.items():
        lingvo = SKRIBO_AL_LINGVO.get(skribo)
        if lingvo and lingvo not in trovitaj:
            trovitaj.append(lingvo)
    rezulto = ["epo"] + [l for l in trovitaj if l != "epo"]
    instalitaj_rez = [l for l in rezulto if l in instalitaj]
    mankantaj = [l for l in rezulto if l not in instalitaj]
    detaloj = ", ".join("%s %d%%" % (l, round(100 * n / sumo)) for l, n in kalkulo.most_common())
    if skriboj:
        detaloj += " · skriboj: " + ", ".join(skriboj)
    return instalitaj_rez, mankantaj, detaloj or "neniu teksto rekonita"


# ---------------------------------------------------------------------------
# CPU-mezurilo
# ---------------------------------------------------------------------------

class CpuMezurilo:
    """Mezuras la tutan CPU-uzon el /proc/stat (kiel top/mpstat)."""

    def __init__(self):
        self.antaŭa = self._legi()

    @staticmethod
    def _legi():
        with open("/proc/stat") as f:
            valoroj = [int(x) for x in f.readline().split()[1:]]
        senokupa = valoroj[3] + (valoroj[4] if len(valoroj) > 4 else 0)
        return senokupa, sum(valoroj[:8])

    def mezuri(self):
        senokupa, tuta = self._legi()
        ds, dt = senokupa - self.antaŭa[0], tuta - self.antaŭa[1]
        self.antaŭa = (senokupa, tuta)
        return 0.0 if dt <= 0 else 100.0 * (1.0 - ds / float(dt))


# ---------------------------------------------------------------------------
# OCR-laboro de unu ero
# ---------------------------------------------------------------------------

METADATUMA_SKRIPTO = r'''
# Aldonas ba:ocrRecepto al la XMP kaj deklaras la skemon «ba» kiel
# PDF/A-etendan skemon (alie veraPDF malakceptas, ISO 19005-2 §6.6.2.3.1).
import sys, pikepdf
from xml.sax.saxutils import escape
vojo, recepto = sys.argv[1], sys.argv[2]
BA = "https://bitarkivo.org/ns/pdfmeta/1.0/"
ETENDO = (
    '<rdf:Description rdf:about="" '
    'xmlns:pdfaExtension="http://www.aiim.org/pdfa/ns/extension/" '
    'xmlns:pdfaSchema="http://www.aiim.org/pdfa/ns/schema#" '
    'xmlns:pdfaProperty="http://www.aiim.org/pdfa/ns/property#">'
    '<pdfaExtension:schemas><rdf:Bag><rdf:li rdf:parseType="Resource">'
    '<pdfaSchema:schema>BitArkivo PDF-metadatumoj</pdfaSchema:schema>'
    '<pdfaSchema:namespaceURI>' + BA + '</pdfaSchema:namespaceURI>'
    '<pdfaSchema:prefix>ba</pdfaSchema:prefix>'
    '<pdfaSchema:property><rdf:Seq><rdf:li rdf:parseType="Resource">'
    '<pdfaProperty:name>ocrRecepto</pdfaProperty:name>'
    '<pdfaProperty:valueType>Text</pdfaProperty:valueType>'
    '<pdfaProperty:category>external</pdfaProperty:category>'
    '<pdfaProperty:description>OCR-recepto (motoro, lingvoj, versioj)</pdfaProperty:description>'
    '</rdf:li></rdf:Seq></pdfaSchema:property>'
    '</rdf:li></rdf:Bag></pdfaExtension:schemas></rdf:Description>')
with pikepdf.open(vojo, allow_overwriting_input=True) as pdf:
    meta = pdf.Root.get("/Metadata")
    if meta is None:
        sys.exit("sen XMP")
    xmp = meta.read_bytes().decode("utf-8")
    if "ocrRecepto" in xmp:
        sys.exit(0)
    if "pdfaExtension:schemas" in xmp or "</rdf:RDF>" not in xmp:
        sys.exit("XMP jam havas etendajn skemojn; ba:ocrRecepto ne aldonita")
    aldono = (ETENDO + '<rdf:Description rdf:about="" xmlns:ba="' + BA + '">'
              '<ba:ocrRecepto>' + escape(recepto) + '</ba:ocrRecepto></rdf:Description>')
    xmp = xmp.replace("</rdf:RDF>", aldono + "</rdf:RDF>", 1)
    meta.write(xmp.encode("utf-8"))
    pdf.save(vojo)
'''


# --- diagnozo de fiaskoj de ocrmypdf (kodo 7 = SubprocessOutputError) -------
# Kun -v 1 ocrmypdf montras la spuron kun la vera kaŭzo, ekz.
#   subprocess.CalledProcessError: Command '['tesseract', ...]' died with <Signals.SIGTERM: 15>.
# Sen -v 1 nur aperas «SubprocessOutputError».  La detalaj linioj de -v 1 ne
# estas montrataj en la protokolo, krom kiam la rulo malsukcesas.
_VERBOSE_KOMENCOJ = (
    "Running:", "Found ", "stdout/stderr", "pikepdf ", "os.symlink",
    "Gathering info", "Using Tesseract", "Installed fpdf2", "Final size summary",
    "- pages:", "- fonts:", "- images:", "- other:", "ocrmypdf ",
    "Speculative PDF/A conversion complete",
)
_VERBOSE_ENHAVO = ("Rasterize", "Rasterizing", "resolution (", "OCR image needs no changes",
                   "mmap enabled")
_LINGVOJ_LISTO = set("afr amh ara asm aze bel ben bod bos bre bul cat ceb ces chr cos cym dan deu div dzo ell eng enm epo est eus fao fas fil fin fra frm fry gla gle glg grc guj hat heb hin hrv hun hye iku ind isl ita jav jpn kan kat kaz khm kir kmr kor lao lat lav lit ltz mal mar mkd mlt mon mri msa mya nep nld nor oci ori osd pan pol por pus que ron rus san sin slk slv snd spa sqi srp srp_latn sun swa swe syr tam tat tel tgk tha tir ton tur uig ukr urd uzb uzb_cyrl vie yid yor".split())


def _estas_detalo_verbose(linio):
    s = linio.strip()
    # la detalaj linioj de -v 1 ofte komenciĝas per la paĝnumero («   1 Running: ...»)
    partoj = s.split(None, 1)
    if len(partoj) == 2 and partoj[0].isdigit():
        s = partoj[1]
    if s in _LINGVOJ_LISTO:
        return True
    if s.startswith(_VERBOSE_KOMENCOJ):
        return True
    if any(x in s for x in _VERBOSE_ENHAVO):
        return True
    return _estas_spuro(linio)


def _estas_spuro(linio):
    """Linioj de la spuro (traceback) de ocrmypdf; la kaŭzo estas resumita aparte."""
    s = linio.strip()
    if linio.startswith(("    ", "	")) and not s.startswith("subprocess."):
        return True
    if s.startswith(("Traceback", "File ", "^", "raise ", "The above exception",
                     "During handling of")):
        return True
    if s in ("ExitCodeException",):
        return True
    if s.startswith(("ocrmypdf.exceptions.", "subprocess.CalledProcessError",
                     "concurrent.futures")) and "died with" not in s and "returned non-zero" not in s:
        return True
    return False


def memoro_disponebla_mb():
    """MemAvailable el /proc/meminfo, en MB (None se ne legebla)."""
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for linio in f:
                if linio.startswith("MemAvailable:"):
                    return int(linio.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _kaŭzo_ocrmypdf(linioj):
    """Elektas la liniojn, kiuj klarigas kial ocrmypdf malsukcesis."""
    ŝlosiloj = ("died with", "CalledProcessError", "Error", "error", "ERARO",
                "Killed", "killed", "Memory", "memory", "No space", "Ghostscript",
                "Exception", "failed", "Failed", "returned non-zero")
    trafitaj = []
    for l in linioj:
        s = l.strip()
        if (not s or s == "SubprocessOutputError" or s == "ExitCodeException"
                or s.startswith(("Traceback", "raise ", "File ", "^", "ocrmypdf.exceptions."))):
            continue
        if any(k in s for k in ŝlosiloj):
            trafitaj.append(s)
    if not trafitaj:
        trafitaj = [l.strip() for l in linioj
                    if l.strip() and l.strip() != "SubprocessOutputError"
                    and not l.startswith(("Traceback", "  "))][-4:]
    unikaj = []
    for s in trafitaj:
        if s not in unikaj:
            unikaj.append(s)
    return unikaj[-5:]



# ---------------------------------------------------------------------------
# Paĝoj deklaritaj je ~10 ppi (gigantaj paĝoj, ekz. dLibra-PDF-oj):
# ocrmypdf/Ghostscript konsumus ĉian memoron je tia paĝogrando.
# ---------------------------------------------------------------------------

PPI_CELA = 150.0
PPI_SOJLO = 50.0


def _pdf_bildaj_ppioj(vojo):
    """Listo de x-ppi de la bildoj (pdfimages -list)."""
    _, el, _ = ruli(["pdfimages", "-list", vojo], 600)
    ppioj = []
    for linio in el.splitlines()[2:]:
        kampoj = linio.split()
        if len(kampoj) >= 14 and kampoj[2] == "image":
            try:
                ppioj.append(int(kampoj[12]))
            except ValueError:
                pass
    return ppioj


def _pdf_userunit_kaj_grando(vojo):
    """(maksimuma UserUnit, maksimuma paĝoflanko en pt × UserUnit) aŭ (1, 0)."""
    try:
        import pikepdf
        with pikepdf.open(vojo) as pdf:
            uu = 1.0
            flanko = 0.0
            for p in pdf.pages:
                u = float(p.get("/UserUnit", 1))
                uu = max(uu, u)
                mb = [float(x) for x in p.MediaBox]
                flanko = max(flanko, max(abs(mb[2] - mb[0]), abs(mb[3] - mb[1])) * u)
            return uu, flanko
    except Exception:  # noqa: BLE001
        return 1.0, 0.0


def _skali_skatolon(page, ŝlosilo, s, ox, oy):
    b = page.get(ŝlosilo)
    if b is None:
        return
    import pikepdf
    v = [float(x) for x in b]
    page[ŝlosilo] = pikepdf.Array([ox + (v[0] - ox) * s, oy + (v[1] - oy) * s,
                                  ox + (v[2] - ox) * s, oy + (v[3] - oy) * s])


def korekti_ppi_se_necese(vojo, tmp, protokolo=None, nomo=None):
    """Se la PDF havas bildojn je < PPI_SOJLO ppi (aŭ gigantajn paĝojn kun
    UserUnit > 1), skribas senperdan korektitan kopion en tmp (skalas la
    paĝskatolojn al ~PPI_CELA ppi, forigas /UserUnit, kaj metas cm-skalon
    komence de la enhava fluo, q ... Q; bildoj ne estas rekunpremitaj) kaj
    redonas ĝian vojon. Alie redonas vojo. La fonta dosiero neniam estas ŝanĝita."""
    nomo = nomo or os.path.basename(vojo)
    try:
        ppioj = _pdf_bildaj_ppioj(vojo)
        uu, flanko = _pdf_userunit_kaj_grando(vojo)
        ppi = None
        if ppioj:
            ppioj.sort()
            ppi = ppioj[len(ppioj) // 2]
        if not ((ppi is not None and ppi < PPI_SOJLO) or (flanko > 2000 and uu > 1)
                or flanko > 3000):
            return vojo
        if ppi is None or ppi <= 0:
            # sen bildoj: skalu laŭ la paĝoflanko al ~842 pt (A4-alto)
            s = 842.0 / flanko if flanko else 1.0
            ppi = 0
        else:
            s = ppi / PPI_CELA
        if s >= 1.0:
            return vojo
        import pikepdf
        celo = os.path.join(tmp, "ppi_korektita.pdf")
        with pikepdf.open(vojo) as pdf:
            for p in pdf.pages:
                mb = [float(x) for x in p.MediaBox]
                ox, oy = mb[0], mb[1]
                for ŝlosilo in ("/MediaBox", "/CropBox", "/TrimBox", "/BleedBox", "/ArtBox"):
                    _skali_skatolon(p, ŝlosilo, s, ox, oy)
                if "/UserUnit" in p:
                    del p["/UserUnit"]
                annots = p.get("/Annots")
                if annots is not None:
                    for a in annots:
                        r = a.get("/Rect")
                        if r is not None:
                            v = [float(x) for x in r]
                            a["/Rect"] = pikepdf.Array([
                                ox + (v[0] - ox) * s, oy + (v[1] - oy) * s,
                                ox + (v[2] - ox) * s, oy + (v[3] - oy) * s])
                enhavo = p.get("/Contents")
                pre = pdf.make_stream(("q %.8f 0 0 %.8f %.4f %.4f cm\n"
                                       % (s, s, ox * (1 - s), oy * (1 - s))).encode())
                post = pdf.make_stream(b"\nQ\n")
                if isinstance(enhavo, pikepdf.Array):
                    p["/Contents"] = pikepdf.Array([pre] + list(enhavo) + [post])
                elif enhavo is None:
                    p["/Contents"] = pikepdf.Array([pre, post])
                else:
                    p["/Contents"] = pikepdf.Array([pre, enhavo, post])
            pdf.save(celo, compress_streams=False,
                     object_stream_mode=pikepdf.ObjectStreamMode.preserve)
        if protokolo:
            protokolo("[%s] korektis paĝograndon: %s ppi → %d ppi (provizora kopio, fonto ne ŝanĝita)"
                      % (nomo, ("%g" % ppi) if ppi else "?", int(PPI_CELA)))
        return celo
    except Exception as e:  # noqa: BLE001
        if protokolo:
            protokolo("[%s] averto: kontrolo de paĝogrando/ppi malsukcesis: %s" % (nomo, e))
        return vojo


class Laboro(threading.Thread):
    """Rulas ocrmypdf por unu ero en propra procezgrupo (paŭzebla)."""

    def __init__(self, ero, lingvoj, taskoj, opcioj, protokolo, sciigi):
        threading.Thread.__init__(self, daemon=True)
        self.ero = ero
        self.lingvoj = lingvoj
        self.taskoj = taskoj
        self.opcioj = opcioj          # dict: force OCR, veraPDF, MRC
        self.protokolo = protokolo
        self.sciigi = sciigi          # funkcio(ero) por ĝisdatigi la fenestron
        self.procezo = None
        self.paŭzita = False
        self.haltigita = False
        self.fazo = ""
        self.komenco = time.time()

    # --- regado de la procezo -------------------------------------------
    def _signalo(self, sig):
        p = self.procezo
        if p is not None and p.poll() is None:
            try:
                os.killpg(p.pid, sig)
            except OSError:
                pass

    def paŭzi(self):
        if not self.paŭzita:
            self.paŭzita = True
            self._signalo(signal.SIGSTOP)
            self.ero.stato = "paŭzita (CPU)"
            self.protokolo("[%s] paŭzita por ne superi la CPU-celon" % self.ero.nomo)
            self.sciigi(self.ero)

    def daŭrigi(self):
        if self.paŭzita:
            self.paŭzita = False
            self._signalo(signal.SIGCONT)
            if self.opcioj.get("nur_teksto"):
                self.ero.stato = "elprenas tekston (pdftotext)"
            else:
                self.ero.stato = "laboras (%d kernoj)" % self.taskoj
            self.protokolo("[%s] daŭrigita" % self.ero.nomo)
            self.sciigi(self.ero)

    def haltigi(self):
        self.haltigita = True
        self._signalo(signal.SIGCONT)
        self._signalo(signal.SIGTERM)

    def _ruli(self, argumentoj, tempolimo=120):
        """Run a command like ruli(), keeping the child in a new process group
        so pause (SIGSTOP) and Halt (SIGTERM) can reach pdftotext/pdfinfo."""
        if self.haltigita:
            return -1, "", "haltigita"
        try:
            self.procezo = subprocess.Popen(
                argumentoj, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True, errors="replace",
                start_new_session=True)
            if self.paŭzita:
                self._signalo(signal.SIGSTOP)
            try:
                el, er = self.procezo.communicate(timeout=tempolimo)
            except subprocess.TimeoutExpired:
                self._signalo(signal.SIGTERM)
                try:
                    el, er = self.procezo.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    self._signalo(signal.SIGKILL)
                    el, er = self.procezo.communicate()
                return -1, el or "", "tempolimo superita"
            if self.haltigita:
                return -1, el or "", "haltigita"
            return self.procezo.returncode, el or "", er or ""
        except OSError as e:
            return -1, "", str(e)
        finally:
            self.procezo = None

    # --- la laboro --------------------------------------------------------
    def run(self):
        ero = self.ero
        tmp = tempfile.mkdtemp(prefix="tekstrekonilo_")
        try:
            self._fari(tmp)
        except Exception as e:
            ero.stato = "ERARO"
            ero.eraro = str(e)
            self.protokolo("[%s] ERARO: %s" % (ero.nomo, e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            self.sciigi(ero)

    def _komando(self, enigo, eligo, reĝimo, kromflanko=None):
        k = ["nice", "-n", "10", OCRMYPDF, "-v", "1", "-l", self.lingvoj,
             "--jobs", str(self.taskoj), "--optimize", "0",
             "--tesseract-pagesegmode", "3", "--tesseract-timeout", "3600",
             "--plugin", KROMAĴO]
        if reĝimo == "force":
            k += ["--force-ocr", "--output-type", "pdfa-2"]
        elif reĝimo == "skip":
            # Ghostscript 10.0.0–10.02.0 + ekzistanta teksto + PDF/A = koruptado
            k += ["--skip-text", "--output-type",
                  "auto" if gs_havas_tekstan_cimon() else "pdfa-2"]
        else:
            k += ["--output-type", "pdfa-2"]
        if kromflanko:
            # teksta kromdosiero (sidecar) kun la teksto rekonita de tesseract
            k += ["--sidecar", kromflanko]
        return k + [enigo, eligo]

    def _apliki_mrc(self, tmp, provizora):
        """Replace the OCR PDF with an MRC-layered PDF/A when pages have scans.

        Returns True if MRC was applied. On skip (no images) the OCR PDF stays.
        """
        ero = self.ero
        if not VENV_PITONO or not os.path.isfile(MRC_SKRIPTO):
            raise RuntimeError("MRC-ilo ne trovita (mrc_pdfa.py / venv Python)")
        mrc_eligo = os.path.join(tmp, "mrc.pdf")
        self.protokolo("[%s] MRC: kunpremo per tavoloj (ne plata bildo)" % ero.nomo)
        ero.stato = "MRC"
        self.sciigi(ero)
        self.procezo = subprocess.Popen(
            [VENV_PITONO, MRC_SKRIPTO, provizora, mrc_eligo],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, errors="replace", bufsize=1,
            start_new_session=True)
        if self.paŭzita:
            self._signalo(signal.SIGSTOP)
        eliro = []
        for linio in self.procezo.stdout:
            linio = linio.rstrip("\n")
            if linio.strip():
                eliro.append(linio.strip())
                self.protokolo("[%s] MRC %s" % (ero.nomo, linio.strip()))
        kodo = self.procezo.wait()
        if self.haltigita:
            return False
        teksto = "\n".join(eliro)
        if kodo != 0:
            if "no raster images" in teksto:
                self.protokolo("[%s] MRC preterlasita: neniu rastruma bildo" % ero.nomo)
                return False
            raise RuntimeError("MRC malsukcesis: " + (teksto[-300:] or ("kodo %s" % kodo)))
        if not os.path.exists(mrc_eligo):
            raise RuntimeError("MRC ne kreis eligan PDF")
        shutil.move(mrc_eligo, provizora)
        self.protokolo("[%s] MRC PDF/A preta (%d bajtoj)"
                       % (ero.nomo, os.path.getsize(provizora)))
        return True

    def _kunmeti_bildojn(self, tmp):
        ero = self.ero
        if not ero.bildaj_dosieroj:
            analizi_bildojn(ero)
        enigo = os.path.join(tmp, "kunmetita.pdf")
        self.protokolo("[%s] kunmetas %d bildojn per img2pdf" % (ero.nomo, len(ero.bildaj_dosieroj)))
        kodo, _, er = ruli([IMG2PDF] + ero.bildaj_dosieroj + ["-o", enigo], 1800)
        if kodo != 0:
            self.protokolo("[%s] img2pdf malsukcesis (%s); provas per convert"
                           % (ero.nomo, er.strip().splitlines()[-1:] or ""))
            kodo, _, er = ruli(["convert"] + ero.bildaj_dosieroj + [enigo], 3600)
            if kodo != 0:
                raise RuntimeError("ne eblis kunmeti la bildojn: " + er.strip()[-300:])
        return enigo

    def _legi_eliron(self):
        ero = self.ero
        self.ocr_eligo = []
        for linio in self.procezo.stdout:
            linio = linio.rstrip("\n")
            if linio.startswith("@@PROGRESO"):
                partoj = linio.split("\t")
                if len(partoj) >= 5:
                    self._progreso(partoj[1], partoj[3], partoj[4])
                continue
            if linio.strip():
                self.ocr_eligo.append(linio.rstrip())
                if not _estas_detalo_verbose(linio):
                    self.protokolo("[%s] %s" % (ero.nomo, linio.strip()))

    def _protokoli_kaŭzon(self, kodo):
        """Skribas en la protokolon la veran kaŭzon de la fiasko de ocrmypdf."""
        ero = self.ero
        kaŭzoj = _kaŭzo_ocrmypdf(getattr(self, "ocr_eligo", []))
        if kaŭzoj:
            for k in kaŭzoj:
                self.protokolo("[%s] kaŭzo (kodo %s): %s" % (ero.nomo, kodo, k[:400]))
        else:
            self.protokolo("[%s] kaŭzo (kodo %s): ocrmypdf ne skribis klarigon"
                           % (ero.nomo, kodo))
        return " | ".join(kaŭzoj)

    def _progreso(self, priskribo, sumo, nuna):
        ero = self.ero
        try:
            sumo = float(sumo) if sumo else 0.0
            nuna = float(nuna)
        except ValueError:
            return
        frakcio = (nuna / sumo) if sumo else 0.0
        if priskribo != self.fazo:
            self.fazo = priskribo
            self.protokolo("[%s] fazo: %s" % (ero.nomo, priskribo))
        if priskribo.startswith("Scanning"):
            ero.progreso = 0.05 * frakcio
        elif priskribo in ("OCR", "Image processing"):
            if sumo:
                ero.paĝoj = int(sumo)
            ero.farita_paĝoj = int(nuna)
            ero.progreso = 0.05 + 0.85 * frakcio
        else:
            ero.progreso = max(ero.progreso, 0.90 + 0.08 * frakcio)
        self.sciigi(ero)

    # --- teksta dosiero <fonto>.ocr.epo.nor.txt (epo+nor) -------------------
    def _ruli_kroman_ocr(self, enigo, kromflanko, tmp):
        """Aparta OCR per la lingvoj de la ero nur por la teksta kromdosiero
        (kiam la ĉefa rulo ne rekonis la paĝojn, ekz. --skip-text, kaj la
        ekzistanta teksto ne estis elprenebla). La PDF de tiu ĉi rulo estas
        forĵetata. Redonas True se la kromdosiero estis kreita."""
        ero = self.ero
        lingvoj = self.lingvoj
        sufikso = sufikso_de_ocr_teksto(lingvoj)
        forĵeti = os.path.join(tmp, "epo_nor_forĵeti.pdf")
        komando = ["nice", "-n", "10", OCRMYPDF, "-l", lingvoj,
                   "--jobs", str(self.taskoj), "--optimize", "0",
                   "--tesseract-pagesegmode", "3", "--tesseract-timeout", "3600",
                   "--force-ocr", "--output-type", "pdf",
                   "--sidecar", kromflanko, enigo, forĵeti]
        self.protokolo("[%s] kroma OCR %s por %s" % (ero.nomo, lingvoj, sufikso))
        ero.stato = "teksto %s" % lingvoj
        self.sciigi(ero)
        mediumo = dict(os.environ, OMP_THREAD_LIMIT="1", PYTHONUNBUFFERED="1")
        self.procezo = subprocess.Popen(
            komando, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, errors="replace", bufsize=1,
            env=mediumo, start_new_session=True)
        if self.paŭzita:
            self._signalo(signal.SIGSTOP)
        eliro = []
        for linio in self.procezo.stdout:
            linio = linio.rstrip("\n")
            if linio.strip() and not linio.startswith("@@PROGRESO"):
                eliro.append(linio.strip())
        kodo = self.procezo.wait()
        if self.haltigita:
            return False
        if kodo != 0 or not os.path.isfile(kromflanko):
            self.protokolo("[%s] averto: kroma OCR %s malsukcesis (kodo %s): %s"
                           % (ero.nomo, lingvoj, kodo, " | ".join(eliro[-3:])))
            return False
        return True

    def _konservi_epo_nor_tekston(self, tmp, enigo, kromflanko, el_ĉefa):
        """Skribas ekzakte unu <fonto>.ocr.<lingvoj>.txt apud la fonton, kun la
        lingvoj de la ero (Lingvoj de la ero, aŭ la ĝeneralaj).

        el_ĉefa: la ĉefa ocrmypdf-rulo jam kreis la kromdosieron (samaj lingvoj,
        sen --skip-text). Kun --skip-text la ekzistanta teksto estas elprenata
        per pdftotext -layout el la eliga PDF. Alie rulas apartan OCR-on per la
        lingvoj de la ero.
        Fiasko ĉi tie ne malsukcesigas la PDF-eligon; ĝi nur estas protokolata.
        """
        ero = self.ero
        lingvoj = self.lingvoj
        sufikso = sufikso_de_ocr_teksto(lingvoj)
        try:
            if not (el_ĉefa and os.path.isfile(kromflanko)):
                elprenita = False
                if getattr(self, "reĝimo_fina", "") == "skip" and os.path.isfile(ero.eligo):
                    kodo, _, _ = ruli(["pdftotext", "-layout", ero.eligo, kromflanko], 1800)
                    elprenita = (kodo == 0 and os.path.isfile(kromflanko)
                                 and os.path.getsize(kromflanko) > 0)
                    if elprenita:
                        self.protokolo("[%s] --skip-text: ekzistanta teksto elprenita per "
                                       "pdftotext -layout por %s" % (ero.nomo, sufikso))
                if not elprenita and not self._ruli_kroman_ocr(enigo, kromflanko, tmp):
                    if self.haltigita:
                        ero.stato = "haltigita"
                        self.protokolo("[%s] haltigita de la uzanto" % ero.nomo)
                    else:
                        ero.epo_nor_eraro = True
                    return
            celo = vojo_de_epo_nor_teksto(ero, lingvoj)
            provizora = celo + ".tmp"
            shutil.copyfile(kromflanko, provizora)
            os.replace(provizora, celo)
            ero.epo_nor_teksto = celo
            self.protokolo("[%s] teksto %s → %s (%d bajtoj)"
                           % (ero.nomo, lingvoj, celo, os.path.getsize(celo)))
        except Exception as e:  # noqa: BLE001
            ero.epo_nor_eraro = True
            self.protokolo("[%s] averto: %s ne skribita: %s" % (ero.nomo, sufikso, e))


    def _elpreni_ekzistantan_tekston(self):
        """Se la PDF jam havas tekstan tavolon, skribas <fonto>.ocr.<lingvoj>.txt
        per pdftotext -layout (sen OCR). La lingvoj venas el la metadatumoj de
        la PDF (ba:ocrRecepto langs=…); se mankas, el la Lingvoj de la ero aŭ
        la ĝeneralaj. Redonas "farita", "sen_teksto" aŭ "pdftotext_malsukcesis"."""
        ero = self.ero
        try:
            havas, priskribo = pdf_teksta_tavolo(ero.vojo, self._ruli)
        except Exception as e:  # noqa: BLE001
            havas, priskribo = False, "kontrolo malsukcesis: %s" % e
        if not havas:
            self.protokolo("[%s] sen teksta tavolo (%s)" % (ero.nomo, priskribo))
            return "sen_teksto"
        lingvoj = lingvoj_el_metadatumoj(ero.vojo)
        if lingvoj:
            lingvoj = normigi_lingvojn(lingvoj)
            self.protokolo("[%s] lingvoj el la metadatumoj: %s" % (ero.nomo, lingvoj))
        else:
            lingvoj = self.lingvoj
            self.protokolo("[%s] metadatumoj sen lingvoj; uzas %s" % (ero.nomo, lingvoj))
        sufikso = sufikso_de_ocr_teksto(lingvoj)
        celo = vojo_de_epo_nor_teksto(ero, lingvoj)
        provizora = celo + ".tmp"
        ero.stato = "elprenas tekston (pdftotext)"
        self.sciigi(ero)
        kodo, _, er = self._ruli(
            ["nice", "-n", "10", "pdftotext", "-layout", ero.vojo, provizora], 1800)
        if self.haltigita:
            if os.path.exists(provizora):
                os.remove(provizora)
            return "haltigita"
        if kodo != 0 or not os.path.isfile(provizora) or os.path.getsize(provizora) == 0:
            if os.path.exists(provizora):
                os.remove(provizora)
            self.protokolo("[%s] pdftotext malsukcesis (kodo %s: %s)"
                           % (ero.nomo, kodo, er.strip()[-200:]))
            return "pdftotext_malsukcesis"
        os.replace(provizora, celo)
        ero.epo_nor_teksto = celo
        ero.progreso = 1.0
        ero.farita_paĝoj = ero.paĝoj
        ero.stato = "farita · +" + sufikso
        self.protokolo("[%s] vojo: pdftotext -layout (jam havas tekstan tavolon: %s) → %s (%d bajtoj)"
                       % (ero.nomo, priskribo, celo, os.path.getsize(celo)))
        self.protokolo("[%s] FARITA (nur teksto) en %s → %s"
                       % (ero.nomo, daŭro_teksto(time.time() - self.komenco), celo))
        return "farita"

    # --- nur la teksta dosiero <fonto>.ocr.epo.nor.txt (butono «Krei ocr.txt») ---
    def _fari_nur_tekston(self, tmp):
        """Kreas nur <fonto>.ocr.epo.nor.txt el la teksto, kiun la PDF jam havas,
        per pdftotext -layout.  Neniam rulas OCR-on: se la PDF ne havas tekstan
        tavolon (aŭ la ero estas bilda dosierujo), la ero estas markita kiel
        ERARO «neniu teksta tavolo — uzu la butonon OCR» kaj neniu .txt estas
        kreita; la laboro daŭras per la sekva ero."""
        ero = self.ero
        ero.progreso, ero.farita_paĝoj, ero.eraro = 0.0, 0, ""
        ero.epo_nor_teksto = ""
        ero.epo_nor_eraro = False
        if ero.speco == "pdf":
            rezulto = self._elpreni_ekzistantan_tekston()
            if rezulto == "farita":
                return
            if self.haltigita:
                ero.stato = "haltigita"
                self.protokolo("[%s] haltigita de la uzanto" % ero.nomo)
                return
            if rezulto == "pdftotext_malsukcesis":
                mesaĝo = "pdftotext malsukcesis — uzu la butonon OCR"
            else:
                mesaĝo = SEN_TEKSTO_MESAĜO
        else:
            mesaĝo = SEN_TEKSTO_MESAĜO
            self.protokolo("[%s] bilda dosierujo: neniu teksta tavolo" % ero.nomo)
        ero.epo_nor_eraro = True
        ero.stato = "ERARO"
        ero.eraro = mesaĝo
        self.protokolo("[%s] ERARO: %s (neniu OCR farita, neniu %s kreita)"
                       % (ero.nomo, mesaĝo, ".ocr.<lingvoj>.txt"))

    def _fari(self, tmp):
        certigi_analizon(self.ero, protokolo=self.protokolo)
        if self.haltigita:
            self.ero.stato = "haltigita"
            return
        if self.opcioj.get("nur_teksto"):
            return self._fari_nur_tekston(tmp)
        ero = self.ero
        if not OCRMYPDF:
            raise RuntimeError("ocrmypdf ne trovita")
        ero.stato = "laboras (%d kernoj)" % self.taskoj
        ero.progreso, ero.farita_paĝoj, ero.eraro, ero.pdfa = 0.0, 0, "", ""
        self.sciigi(ero)
        enigo = self._kunmeti_bildojn(tmp) if ero.speco == "bildoj" else ero.vojo
        enigo = korekti_ppi_se_necese(enigo, tmp, self.protokolo, ero.nomo)
        provizora = os.path.join(tmp, "eligo.pdf")
        if self.opcioj.get("devigi"):
            reĝimo = "force"
        elif ero.speco == "pdf" and ero.havas_tekston:
            reĝimo = "skip"
        else:
            reĝimo = "default"
        mediumo = dict(os.environ, OMP_THREAD_LIMIT="1", PYTHONUNBUFFERED="1")
        volas_txt = bool(self.opcioj.get("epo_nor_txt"))
        kromflanko = os.path.join(tmp, "epo_nor.txt")
        sidecar_en_ĉefa = False
        reprovoj_kodo7 = 0
        self.ocr_eligo = []
        for provo in range(6):
            # La kromdosiero de la ĉefa rulo taŭgas nur se ĝi uzas epo+nor kaj
            # vere rekonas la paĝojn (kun --skip-text ĝi enhavus nur «OCR skipped»).
            # la ĉefa rulo uzas la lingvojn de la ero, do ĝia kromdosiero taŭgas
            sidecar_en_ĉefa = volas_txt and reĝimo != "skip"
            if os.path.exists(kromflanko):
                os.remove(kromflanko)
            komando = self._komando(enigo, provizora, reĝimo,
                                    kromflanko if sidecar_en_ĉefa else None)
            self.protokolo("[%s] OCR=%s · %s" % (ero.nomo, self.lingvoj, " ".join(
                os.path.basename(x) if x in (KROMAĴO, OCRMYPDF) else x for x in komando[3:])))
            self.procezo = subprocess.Popen(
                komando, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                universal_newlines=True, errors="replace", bufsize=1,
                env=mediumo, start_new_session=True)
            if self.paŭzita:          # paŭzita dum la starto
                self._signalo(signal.SIGSTOP)
            self._legi_eliron()
            kodo = self.procezo.wait()
            if self.haltigita:
                ero.stato = "haltigita"
                self.protokolo("[%s] haltigita de la uzanto" % ero.nomo)
                return
            if kodo == 6 and reĝimo == "default":   # PriorOcrFoundError
                self.protokolo("[%s] jam havas tekston: reprovas per --skip-text" % ero.nomo)
                reĝimo = "skip"
                continue
            if kodo in (7, -9, -15) and reprovoj_kodo7 < 2:
                kaŭzo = self._protokoli_kaŭzon(kodo)
                reprovoj_kodo7 += 1
                if os.path.exists(provizora):
                    os.remove(provizora)
                if reprovoj_kodo7 == 1:
                    self.protokolo("[%s] ocrmypdf malsukcesis (kodo %s, infana procezo); "
                                   "reprovas (1/2) per la samaj opcioj" % (ero.nomo, kodo))
                else:
                    # dua reprovo: unuopa tasko kaj, se mankas memoro, atendo
                    self.taskoj = 1
                    disponebla = memoro_disponebla_mb()
                    if disponebla is not None and disponebla < 1500:
                        self.protokolo("[%s] malmulte da disponebla memoro (%d MB): atendas 30 s"
                                       % (ero.nomo, disponebla))
                        for _ in range(60):
                            if self.haltigita:
                                break
                            time.sleep(0.5)
                    if self.haltigita:
                        ero.stato = "haltigita"
                        self.protokolo("[%s] haltigita de la uzanto" % ero.nomo)
                        return
                    self.protokolo("[%s] ocrmypdf denove malsukcesis (kodo %s); reprovas (2/2) "
                                   "per --jobs 1" % (ero.nomo, kodo))
                continue
            break
        self.reĝimo_fina = reĝimo
        if kodo != 0 or not os.path.exists(provizora):
            if reprovoj_kodo7:
                self._protokoli_kaŭzon(kodo)
                raise RuntimeError("ocrmypdf finiĝis kun kodo %s (ankaŭ post %d reprovoj)"
                                   % (kodo, reprovoj_kodo7))
            if kodo != 0:
                self._protokoli_kaŭzon(kodo)
            raise RuntimeError("ocrmypdf finiĝis kun kodo %s" % kodo)

        mrc_uzita = False
        if self.opcioj.get("mrc"):
            mrc_uzita = self._apliki_mrc(tmp, provizora)
            if self.haltigita:
                ero.stato = "haltigita"
                self.protokolo("[%s] haltigita de la uzanto" % ero.nomo)
                return

        os.makedirs(os.path.dirname(ero.eligo), exist_ok=True)
        shutil.move(provizora, ero.eligo)
        ero.progreso = 0.98
        self.sciigi(ero)

        # ba:ocrRecepto (gvidilo §2.1b), sen tuŝi Producer/CreatorTool
        recepto = ("ocrmypdf %s + tesseract %s; langs=%s; psm=3; mode=%s; jobs=%d; gs %s; "
                   "mrc=%s; tekstrekonilo %s"
                   % (versio("ocrmypdf"), versio("tesseract"),
                      self.lingvoj, reĝimo, self.taskoj, versio("gs"),
                      "1" if mrc_uzita else "0",
                      datetime.date.today().isoformat()))
        if VENV_PITONO:
            kodo, _, er = ruli([VENV_PITONO, "-c", METADATUMA_SKRIPTO, ero.eligo, recepto], 300)
            if kodo != 0:
                self.protokolo("[%s] averto: ba:ocrRecepto ne skribita: %s"
                               % (ero.nomo, er.strip()[-200:]))
        if self.opcioj.get("verapdf") and os.path.exists(VERAPDF):
            ero.pdfa = "?"
            for gusto in ("2u", "2b"):
                _, el, _ = ruli([VERAPDF, "--flavour", gusto, ero.eligo], 900)
                if 'isCompliant="true"' in el:
                    ero.pdfa = "PDF/A-" + gusto
                    break
            else:
                ero.pdfa = "ne PDF/A"
            self.protokolo("[%s] veraPDF: %s" % (ero.nomo, ero.pdfa))
        daŭro = time.time() - self.komenco
        ero.progreso = 1.0
        ero.farita_paĝoj = ero.paĝoj
        if volas_txt:
            self._konservi_epo_nor_tekston(tmp, enigo, kromflanko, sidecar_en_ĉefa)
            if self.haltigita:
                ero.stato = "haltigita"
                return

        ero.stato = "farita" + (" · " + ero.pdfa if ero.pdfa else "")
        if getattr(ero, "epo_nor_teksto", ""):
            ero.stato += " · +" + sufikso_de_ocr_teksto(self.lingvoj)
        elif getattr(ero, "epo_nor_eraro", False):
            ero.stato += " · " + sufikso_de_ocr_teksto(self.lingvoj) + " ERARO"
        ero.eligo_dato = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        ero.bajtoj_post = kalkuli_bajtojn_post_ocr(ero)
        self.protokolo("[%s] FARITA en %s → %s (Antaŭ %s → Post %s)"
                       % (ero.nomo, daŭro_teksto(daŭro), ero.eligo,
                          teksto_mb(ero.bajtoj_antaŭ), teksto_mb(ero.bajtoj_post)))


# ---------------------------------------------------------------------------
# Planilo: vico de eroj + reguligo de paraleleco laŭ la CPU-celo
# ---------------------------------------------------------------------------

class Planilo(threading.Thread):
    """Lanĉas la laborojn, tenante la CPU-uzon proksime al la celo.

    Buĝeto = etaĝo(nproc × celo%) kernoj (min. 1).  Nova ero ricevas
    --jobs = libera // min(atendantaj, libera), do unu granda PDF uzas ĉiujn
    liberajn kernojn kaj multaj malgrandaj ruliĝas samtempe.  Ĉiujn 3 s la
    planilo mezuras la realan CPU-uzon: se ĝi superas la celon je >8 punktoj,
    la buĝeto malpliiĝas (la plej nova laboro estas paŭzigita per SIGSTOP);
    se ĝi estas >8 punktojn sub la celo, la buĝeto kreskas (daŭrigo de
    paŭzitaj aŭ lanĉo de pliaj eroj).  La celo ŝanĝeblas dum la laboro."""

    def __init__(self, eroj, ĝeneralaj_lingvoj, celo, opcioj, protokolo, sciigi,
                 fine, cpu_sciigi=None, eliga_dosierujo=None):
        threading.Thread.__init__(self, daemon=True)
        self.eroj = eroj
        self.ĝeneralaj_lingvoj = ĝeneralaj_lingvoj
        self.celo = celo
        self.opcioj = opcioj
        self.protokolo = protokolo
        self.sciigi = sciigi
        self.fine = fine
        self.cpu_sciigi = cpu_sciigi
        self.eliga_dosierujo = eliga_dosierujo
        self.korekto = 0
        self.haltigi_peto = False
        self.kurantaj = []
        self.cpu = 0.0
        self.komenco = time.time()
        self.lasta_nomo = ""
        self.lastaj_lingvoj = ĝeneralaj_lingvoj
        self._malmarkitaj_ekde = None

    def ŝanĝi_celon(self, celo):
        if int(celo) != int(self.celo):
            self.celo = celo
            self.korekto = 0
            self.protokolo("CPU-celo ŝanĝita al %d%% → buĝeto %d kernoj"
                           % (celo, self.baza_buĝeto()))

    def baza_buĝeto(self):
        return max(1, int(math.floor(NPROC * self.celo / 100.0)))

    def efika_buĝeto(self):
        return max(1, min(NPROC, self.baza_buĝeto() + self.korekto))

    def haltigi(self):
        self.haltigi_peto = True
        for l in list(self.kurantaj):
            l.haltigi()

    def stata_linio(self, fina=False):
        """Linio laŭ la formato de la gvidilo §0.1."""
        sumo = len(self.eroj)
        faritaj = sum(1 for e in self.eroj if e.stato.startswith("farita"))
        eraroj = sum(1 for e in self.eroj if e.stato == "ERARO")
        pretaj = faritaj + eraroj
        paĝoj_sumo = sum(e.paĝoj for e in self.eroj) or 1
        paĝoj_faritaj = sum(e.paĝoj if e.progreso >= 1.0 else e.farita_paĝoj for e in self.eroj)
        pasinta = time.time() - self.komenco
        if paĝoj_faritaj >= 3 and pasinta > 20:
            restas = pasinta * (paĝoj_sumo - paĝoj_faritaj) / float(paĝoj_faritaj)
            fino = datetime.datetime.now() + datetime.timedelta(seconds=restas)
            morgaŭ = "morgaŭ " if fino.date() != datetime.date.today() else ""
            eta = "ETA %s%s (%s)" % (morgaŭ, fino.strftime("%H:%M"), daŭro_teksto(restas))
        else:
            eta = "ETA --:--"
        procento = 100.0 * paĝoj_faritaj / paĝoj_sumo
        metapdf = sum(1 for e in self.eroj if e.stato.startswith("farita"))
        linio = ("%s  %s  OCR=%s %d/%d (%d%%) [%s] · metapdf %d/%d · CPU %d%% · "
                 "Espacio %.1f GB · último: %s"
                 % (nun_hhmm(), eta, self.lastaj_lingvoj, pretaj, sumo, procento,
                    teksta_breto(procento / 100.0), metapdf, sumo, self.cpu,
                    libera_spaco_gb(self.eliga_dosierujo or "/"), self.lasta_nomo or "-"))
        if eraroj:
            linio += " · fiaskoj %d" % eraroj
        return linio

    def run(self):
        atendantaj = collections.deque(self.eroj)
        mezurilo = CpuMezurilo()
        lasta_mezuro = lasta_stato = time.time()
        self.protokolo("Komenco: %d eroj · %d kernoj · CPU-celo %d%% → buĝeto %d"
                       % (len(self.eroj), NPROC, self.celo, self.baza_buĝeto()))
        nur_teksto = bool(self.opcioj.get("nur_teksto"))
        if nur_teksto:
            self.protokolo("Nur teksto: la eroj estas prilaborataj paralele "
                           "(ĝis %d samtempe, 1 kerno por ero)" % self.baza_buĝeto(), kruda=True)
        while (atendantaj or self.kurantaj) and not self.haltigi_peto:
            for l in list(self.kurantaj):
                if not l.is_alive():
                    self.kurantaj.remove(l)
                    self.lasta_nomo = l.ero.nomo
            nun = time.time()
            if nun - lasta_mezuro >= 3:
                lasta_mezuro = nun
                self.cpu = mezurilo.mezuri()
                if self.kurantaj:
                    if self.cpu > self.celo + 8:
                        self.korekto = max(self.korekto - 1, -NPROC)
                    elif self.cpu < self.celo - 8 and (atendantaj or any(
                            l.paŭzita for l in self.kurantaj)):
                        self.korekto = min(self.korekto + 1, NPROC)
                if self.cpu_sciigi:
                    self.cpu_sciigi(self.cpu, self.efika_buĝeto())
            buĝeto = self.efika_buĝeto()
            aktivaj = [l for l in self.kurantaj if not l.paŭzita]
            uzataj = sum(l.taskoj for l in aktivaj)
            # Tro multe: paŭzigu la plej novajn (almenaŭ unu restas aktiva)
            while uzataj > buĝeto and len(aktivaj) > 1:
                l = aktivaj.pop()
                l.paŭzi()
                uzataj -= l.taskoj
            # Spaco: unue daŭrigu paŭzitajn
            for l in [l for l in self.kurantaj if l.paŭzita]:
                if uzataj + l.taskoj <= buĝeto or not aktivaj:
                    l.daŭrigi()
                    aktivaj.append(l)
                    uzataj += l.taskoj
            if atendantaj and not self.kurantaj and all(
                    ero_prokrastita_pro_malmarko(e) for e in atendantaj):
                # nenio plu farebla krom se la uzanto remarkas iun: donu iom da tempo
                if self._malmarkitaj_ekde is None:
                    self._malmarkitaj_ekde = nun
                    self.protokolo("Ĉiuj restantaj eroj estas malmarkitaj; se neniu estos "
                                   "remarkita post %d s, la laboro finiĝos."
                                   % ATENDO_REMARKO, kruda=True)
                elif nun - self._malmarkitaj_ekde >= ATENDO_REMARKO:
                    break
            else:
                self._malmarkitaj_ekde = None
            libera = buĝeto - uzataj
            if (atendantaj and libera > 0 and not any(l.paŭzita for l in self.kurantaj)):
                if nur_teksto:
                    # pdftotext is single-threaded: one core per item, fill the budget now
                    lanĉitaj = 0
                    while atendantaj and libera > 0:
                        indekso = next((i for i, e in enumerate(atendantaj)
                                        if not ero_prokrastita_pro_malmarko(e)), None)
                        if indekso is None:
                            break
                        ero = atendantaj[indekso]
                        del atendantaj[indekso]
                        lingvoj = normigi_lingvojn(ero.lingvoj or self.ĝeneralaj_lingvoj)
                        self.lastaj_lingvoj = lingvoj
                        l = Laboro(ero, lingvoj, 1, self.opcioj, self.protokolo, self.sciigi)
                        self.kurantaj.append(l)
                        l.start()
                        libera -= 1
                        lanĉitaj += 1
                    if lanĉitaj == 0:
                        # all waiting items are unmarked: wait for remark or finish
                        time.sleep(0.5)
                        continue
                else:
                    n = min(len(atendantaj), libera)
                    taskoj = max(1, libera // n)
                    indekso = next((i for i, e in enumerate(atendantaj)
                                    if not ero_prokrastita_pro_malmarko(e)), None)
                    if indekso is None:
                        # ĉiuj atendantaj estas malmarkitaj: atendu remarkon aŭ finon
                        time.sleep(0.5)
                        continue
                    ero = atendantaj[indekso]
                    del atendantaj[indekso]
                    lingvoj = normigi_lingvojn(ero.lingvoj or self.ĝeneralaj_lingvoj)
                    self.lastaj_lingvoj = lingvoj
                    l = Laboro(ero, lingvoj, taskoj, self.opcioj, self.protokolo, self.sciigi)
                    self.kurantaj.append(l)
                    l.start()
            if nun - lasta_stato >= 30:
                lasta_stato = nun
                self.protokolo(self.stata_linio(), kruda=True)
            time.sleep(0.5)
        for l in self.kurantaj:
            l.join(10)
        preterlasitaj = 0
        for e in atendantaj:
            if ero_prokrastita_pro_malmarko(e):
                e.stato = "preterlasita (malmarkita)"
                preterlasitaj += 1
                self.protokolo("[%s] preterlasita (malmarkita)" % e.nomo)
            else:
                e.stato = "ne farita"
            self.sciigi(e)
        fini_markojn_de_laboro(self.eroj)
        faritaj = sum(1 for e in self.eroj if e.stato.startswith("farita"))
        eraroj = sum(1 for e in self.eroj if e.stato == "ERARO")
        self.protokolo(self.stata_linio(fina=True), kruda=True)
        if self.haltigi_peto:
            resumo = "ERARO: haltigita de la uzanto (%d/%d faritaj)" % (faritaj, len(self.eroj))
        elif self.opcioj.get("nur_teksto"):
            resumo = "FINITA (nur teksto): %d %s kreitaj, %d fiaskoj, en %s" % (
                faritaj, ".ocr.<lingvoj>.txt", eraroj, daŭro_teksto(time.time() - self.komenco))
        else:
            resumo = "FINITA: %d PDF faritaj, %d fiaskoj, en %s" % (
                faritaj, eraroj, daŭro_teksto(time.time() - self.komenco))
        if preterlasitaj:
            resumo += " · %d preterlasitaj (malmarkitaj)" % preterlasitaj
        self.protokolo(resumo, kruda=True)
        self.fine(faritaj, eraroj, self.haltigi_peto, resumo)


# ---------------------------------------------------------------------------
# Protokolo (log-dosiero por tail -f)
# ---------------------------------------------------------------------------

class Protokolo:
    """Aldonas liniojn al _progreso.log (neniam reskribas)."""

    def __init__(self, vojo):
        self.vojo = vojo
        self.ŝlosilo = threading.Lock()

    def ŝanĝi_vojon(self, vojo):
        with self.ŝlosilo:
            self.vojo = vojo

    def __call__(self, mesaĝo, kruda=False):
        linio = mesaĝo if kruda else "%s  %s" % (nun_hhmm(), mesaĝo)
        with self.ŝlosilo:
            try:
                os.makedirs(os.path.dirname(self.vojo), exist_ok=True)
                with open(self.vojo, "a", encoding="utf-8") as f:
                    f.write(linio + "\n")
            except OSError as e:
                sys.stderr.write("protokolo: %s\n" % e)


# ---------------------------------------------------------------------------
# Fino: sono, sciigo, dormigo
# ---------------------------------------------------------------------------

def ludi_sonon():
    """Ludas simplan sonon; redonas True se sukcesis."""
    if os.path.exists(SONO_FINO):
        for ludilo in ("paplay", "ogg123"):
            if shutil.which(ludilo) and ruli([ludilo, SONO_FINO], 15)[0] == 0:
                return True
    if shutil.which("aplay"):
        import struct
        import wave
        vojo = os.path.join(tempfile.gettempdir(), "tekstrekonilo_bip.wav")
        try:
            with wave.open(vojo, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(22050)
                kadroj = b"".join(
                    struct.pack("<h", int(12000 * math.sin(2 * math.pi * f * i / 22050.0)))
                    for f in (880, 1320) for i in range(int(22050 * 0.25)))
                w.writeframes(kadroj)
            return ruli(["aplay", "-q", vojo], 15)[0] == 0
        except Exception:
            return False
    return False


def sistema_sciigo(titolo, teksto):
    if shutil.which("notify-send"):
        ruli(["notify-send", "-u", "normal", "-i", "document-save", titolo, teksto], 10)


def dormigi_komputilon():
    return ruli(["systemctl", "suspend"], 30)
# ---------------------------------------------------------------------------
# Reduktado de skanitaj bildoj laŭ teksta denseco kaj kolormodo
# ---------------------------------------------------------------------------

def _importi_bildajn_ilojn():
    import cv2
    import numpy as np
    from PIL import Image, ImageOps
    return cv2, np, Image, ImageOps


def _legi_grizan(vojo, cv2, np, Image, ImageOps):
    g = cv2.imread(vojo, cv2.IMREAD_GRAYSCALE)
    if g is not None:
        return g
    with Image.open(vojo) as im:
        im = ImageOps.exif_transpose(im).convert("L")
        return np.array(im)


def mezuri_glifon(vojo, g=None):
    """Mezuras la medianan liter-alton (glifo_px) per OpenCV (sen OCR)."""
    cv2, np, Image, ImageOps = _importi_bildajn_ilojn()
    if g is None:
        g = _legi_grizan(vojo, cv2, np, Image, ImageOps)
    h, w = g.shape[:2]
    b = cv2.adaptiveThreshold(
        g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 51, 15
    )
    _, _, st, _ = cv2.connectedComponentsWithStats(b, 8)
    if len(st) <= 1:
        glifo_px = 0.0
        n_komp = 0
    else:
        hh, ww, ar = st[1:, 3], st[1:, 2], st[1:, 4]
        m = (hh > h * 0.004) & (hh < h * 0.05) & (ww < hh * 3) & (ar > 15)
        n_komp = int(m.sum())
        glifo_px = float(np.median(hh[m])) if n_komp > 20 else 0.0
    return {
        "w": int(w),
        "h": int(h),
        "glifo_px": round(glifo_px, 1),
        "glifo_pct": round(100.0 * glifo_px / h, 2) if (glifo_px and h) else 0.0,
        "n_komponantoj": n_komp,
    }


def rekomendi_maks_flankon(d, min_glifo=15.0, min_px=1500, maks_px=2800):
    """Kalkulas la celan plej grandan flankon (neniam pligrandigas; <=2000px restas)."""
    flanko = max(d["w"], d["h"])
    if flanko <= 2000:
        return int(flanko)
    if d["glifo_px"] <= 0:
        return int(min(flanko, min_px))
    skalo = float(min_glifo) / float(d["glifo_px"])
    celo = int(math.ceil((flanko * skalo) / 50.0) * 50)
    return int(min(flanko, max(min_px, min(celo, maks_px))))


def detekti_kolormodon(vojo, g=None):
    """Detektas la optimuman kolormodon: '1' (pura N/B), 'L' (griza) aŭ 'RGB' (kolora).

    Pritraktas malnovan flavecan/sepian paperon en RGB kiel unukoloran (griza 'L'),
    konservante 'RGB' nur kiam ekzistas realaj koloraj elementoj aŭ vigle kolora papero.
    """
    cv2, np, Image, ImageOps = _importi_bildajn_ilojn()
    img = cv2.imread(vojo, cv2.IMREAD_UNCHANGED)
    if img is None:
        with Image.open(vojo) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode == "1":
                return "1"
            if im.mode in ("L", "LA"):
                img = np.array(im.convert("L"))
            else:
                rgb = np.array(im.convert("RGB"))
                img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    if img.ndim == 3 and img.shape[2] >= 3:
        bgr = img[:, :, :3]
        h, w = bgr.shape[:2]
        if max(h, w) > 500:
            skalo = 500.0 / float(max(h, w))
            malgranda = cv2.resize(
                bgr, (max(1, int(w * skalo)), max(1, int(h * skalo))),
                interpolation=cv2.INTER_AREA
            )
        else:
            malgranda = bgr
        lab = cv2.cvtColor(malgranda, cv2.COLOR_BGR2LAB).astype(np.float32)
        L = lab[:, :, 0]
        a = lab[:, :, 1] - 128.0
        b = lab[:, :, 2] - 128.0
        papero = L >= np.percentile(L, 50)
        med_L = max(float(np.median(L[papero])), 1.0)
        med_a = float(np.median(a[papero]))
        med_b = float(np.median(b[papero]))

        # Vigle kolora papero (ne neŭtrala nek flaveca/sepia malnova papero)
        if abs(med_a) > 10.0 or med_b < -8.0 or med_b > 28.0:
            return "RGB"

        # Kroma devio relative al la linio de nigra inko (0,0) al papero (med_a, med_b)
        skalo_L = np.clip(L / med_L, 0.0, 1.2)
        a_res = a - med_a * skalo_L
        b_res = b - med_b * skalo_L
        kromo = np.sqrt(a_res * a_res + b_res * b_res)
        if float((kromo > 18.0).mean()) >= 0.003 or float(np.percentile(kromo, 99.5)) > 24.0:
            return "RGB"

        if g is None:
            g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    else:
        if g is None:
            g = img if img.ndim == 2 else img[:, :, 0]

    # Pura nigro-blanko (1-bita sen mezaj grizoj) — sur plena distingivo
    bw_proporcio = float(((g < 25) | (g > 230)).mean())
    mez_grizo = float(((g >= 40) & (g <= 215)).mean())
    if bw_proporcio >= 0.96 and mez_grizo < 0.025:
        return "1"
    return "L"


def redukti_bildon(fonto, celo_dosierujo, min_glifo=15.0, min_px=1500, maks_px=2800,
                   kvalito=82):
    """Reduktas unu bildon en celo_dosierujo kaj redonas resumon (dict)."""
    cv2, np, Image, ImageOps = _importi_bildajn_ilojn()
    os.makedirs(celo_dosierujo, exist_ok=True)
    orig_bajtoj = os.path.getsize(fonto)

    g = _legi_grizan(fonto, cv2, np, Image, ImageOps)
    d = mezuri_glifon(fonto, g=g)
    maks_flanko = rekomendi_maks_flankon(d, min_glifo=min_glifo, min_px=min_px, maks_px=maks_px)
    modo = detekti_kolormodon(fonto, g=g)
    lanczos = getattr(Image, "Resampling", Image).LANCZOS

    bazo = os.path.splitext(os.path.basename(fonto))[0]
    with Image.open(fonto) as im0:
        im = ImageOps.exif_transpose(im0)
        orig_w, orig_h = im.size
        if modo == "1":
            eligo = os.path.join(celo_dosierujo, bazo + ".png")
            if max(im.size) > maks_flanko:
                im = im.convert("L")
                im.thumbnail((maks_flanko, maks_flanko), lanczos)
                im = im.point(lambda p: 255 if p >= 128 else 0, mode="1")
            elif im.mode != "1":
                im = im.convert("L").point(lambda p: 255 if p >= 128 else 0, mode="1")
            im.save(eligo, "PNG", optimize=True)
        else:
            eligo = os.path.join(celo_dosierujo, bazo + ".jpg")
            if im.mode != modo:
                im = im.convert(modo)
            if max(im.size) > maks_flanko:
                im.thumbnail((maks_flanko, maks_flanko), lanczos)
            im.save(eligo, "JPEG", quality=kvalito, optimize=True, progressive=True)
        nova_w, nova_h = im.size

    novaj_bajtoj = os.path.getsize(eligo)
    sxpar = 100.0 * (1.0 - (novaj_bajtoj / float(orig_bajtoj))) if orig_bajtoj else 0.0
    return {
        "fonto": fonto,
        "eligo": eligo,
        "orig_dim": (orig_w, orig_h),
        "nova_dim": (nova_w, nova_h),
        "orig_bajtoj": orig_bajtoj,
        "novaj_bajtoj": novaj_bajtoj,
        "glifo_px": d["glifo_px"],
        "maks_flanko": maks_flanko,
        "modo": modo,
        "ŝpar_pct": round(sxpar, 1),
    }


def originalo_jam_konservita(fonto):
    """True se originaloj/ jam enhavas dosieron kun la sama nomo aŭ bazonomo."""
    dosierujo = os.path.dirname(fonto)
    orig = os.path.join(dosierujo, ORIGINALOJ_SUBDOSIERUJO)
    if not os.path.isdir(orig):
        return False
    nomo = os.path.basename(fonto)
    bazo = os.path.splitext(nomo)[0]
    for d in os.listdir(orig):
        if d == nomo or os.path.splitext(d)[0] == bazo:
            return True
    return False


def redukti_surloke(fonto, **kw):
    """Reduktas surloke: kunpremita bildo restas en la dosierujo, la originalo
    estas movata al <dosierujo>/originaloj/. Neniam anstataŭigas ekzistantan
    sekurkopion. Redonas resumon aŭ None se preterlasita."""
    dosierujo = os.path.dirname(os.path.abspath(fonto))
    nomo = os.path.basename(fonto)
    orig_dos = os.path.join(dosierujo, ORIGINALOJ_SUBDOSIERUJO)
    if originalo_jam_konservita(fonto):
        return None
    tmp = tempfile.mkdtemp(prefix=".redukto_", dir=dosierujo)
    try:
        r = redukti_bildon(fonto, tmp, **kw)
        provizora = r["eligo"]
        if not os.path.isfile(provizora) or os.path.getsize(provizora) == 0:
            raise RuntimeError("la kunpremita dosiero ne kreiĝis")
        from PIL import Image
        with Image.open(provizora) as im:
            im.verify()
        fina = os.path.join(dosierujo, os.path.basename(provizora))
        if os.path.abspath(fina) != os.path.abspath(fonto) and os.path.exists(fina):
            raise RuntimeError("%s jam ekzistas" % os.path.basename(fina))
        os.makedirs(orig_dos, exist_ok=True)
        celo_orig = os.path.join(orig_dos, nomo)
        if os.path.exists(celo_orig):
            raise RuntimeError("originaloj/%s jam ekzistas" % nomo)
        shutil.move(fonto, celo_orig)
        try:
            shutil.move(provizora, fina)
        except Exception:
            shutil.move(celo_orig, fonto)   # restarigu la originalon
            raise
        r["eligo"] = fina
        r["originalo"] = celo_orig
        return r
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# PDF → subdosierujo kun reduktitaj paĝobildoj (sen «originaloj/»)
# ---------------------------------------------------------------------------
# La paĝoj estas rastrumitaj same kiel la Thunar-ago «pdf-exportar-paginas.sh»:
# distingivo de ĉiu paĝo = la plej granda ppi de ĝiaj bildoj (defaŭlte 300,
# inter 72 kaj 1200); paĝo, kies ĉiuj bildoj estas 1-bitaj, estas rastrumita
# per «pdftocairo -mono». Ĉiu paĝo estas rastrumita en provizoran dosierujon,
# reduktita per redukti_bildon() (la sama redukto kiel por bildaj dosierujoj)
# kaj la rastrumita originalo estas tuj forigita.

PDF_PAGXOJ_SUFIKSO = "_paginas"
PDF_DEFAŬLTA_PPI = 300
PDF_MIN_PPI = 72
PDF_MAKS_PPI = 1200


def pdf_paĝaj_distingivoj(vojo):
    """Redonas {paĝo: (ppi, mono)} laŭ «pdfimages -list» (kiel pdf-exportar-paginas.sh)."""
    _, el, _ = ruli(["pdfimages", "-list", vojo], 900)
    datumoj = {}
    for linio in el.splitlines()[2:]:
        k = linio.split()
        if len(k) < 14:
            continue
        try:
            p, w, h, bpc = int(k[0]), int(k[3]), int(k[4]), int(k[7])
            ppi = max(float(k[12]), float(k[13]))
        except ValueError:
            continue
        d = datumoj.setdefault(p, [0.0, 0, 0])
        d[1] += 1
        if bpc == 1:
            d[2] += 1
        if w >= 40 and h >= 40:
            d[0] = max(d[0], ppi)
    return {p: (d[0], d[1] > 0 and d[1] == d[2]) for p, d in datumoj.items()}


def pdf_paĝa_distingivo(datumoj, p):
    ppi, mono = datumoj.get(p, (0.0, False))
    r = int(ppi + 0.5) if ppi > 0 else PDF_DEFAŬLTA_PPI
    return max(PDF_MIN_PPI, min(PDF_MAKS_PPI, r)), mono


def pdf_nombro_da_paĝoj(vojo):
    _, el, _ = ruli(["pdfinfo", vojo], 60)
    for linio in el.splitlines():
        if linio.startswith("Pages:"):
            try:
                return int(linio.split(":", 1)[1].strip())
            except ValueError:
                return 0
    return 0


def nova_pdf_pagxa_dosierujo(pdf):
    """Kreas kaj redonas «<nomo>_paginas/» apud la PDF; se ĝi jam ekzistas,
    uzas «<nomo>_paginas_2/», «_3»… (neniam superskribas ekzistantan dosierujon)."""
    dos = os.path.dirname(os.path.abspath(pdf))
    nom = os.path.splitext(os.path.basename(pdf))[0]
    eligo = os.path.join(dos, nom + PDF_PAGXOJ_SUFIKSO)
    k = 2
    while os.path.exists(eligo):
        eligo = os.path.join(dos, "%s%s_%d" % (nom, PDF_PAGXOJ_SUFIKSO, k))
        k += 1
    os.makedirs(eligo)
    return eligo


def _morti_kun_gepatro():
    """En la ido (pdftocairo): ricevu SIGTERM se la laborista procezo mortas."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG
    except Exception:  # noqa: BLE001
        pass


def _rastrumi_pdf_paĝon(pdf, p, r, mono, celo_sen_sufikso, halti=None):
    """Rulas pdftocairo por unu paĝo; kontrolas halti() dum ĝi laboras.
    Redonas (sukceso, mesaĝo)."""
    komando = ["pdftocairo", "-png"]
    if mono:
        komando.append("-mono")
    komando += ["-r", str(r), "-f", str(p), "-l", str(p), "-singlefile", pdf, celo_sen_sufikso]
    try:
        proc = subprocess.Popen(komando, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                preexec_fn=_morti_kun_gepatro)
    except OSError as e:
        return False, str(e)
    komenco = time.time()
    gepatro = os.getppid()
    while proc.poll() is None:
        if os.getppid() != gepatro:      # la laborista procezo estis mortigita
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            return False, "haltigita"
        if halti is not None and halti():
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            return False, "haltigita"
        if time.time() - komenco > 1800:
            proc.kill()
            proc.wait()
            return False, "tempolimo superita"
        time.sleep(0.15)
    er = proc.stderr.read().decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        return False, er or "pdftocairo eliris kun kodo %d" % proc.returncode
    if not os.path.isfile(celo_sen_sufikso + ".png") or os.path.getsize(celo_sen_sufikso + ".png") == 0:
        return False, er or "la rastrumita paĝo ne kreiĝis"
    return True, er


# ---------------------------------------------------------------------------
# Paraleleco de «Redukti bildojn» (pluraj procezoj, unu po kerno)
# ---------------------------------------------------------------------------

def redukto_kernoj(cpu_procento=None):
    """Nombro da procezoj por «Redukti bildojn»: la kernoj de la CPU-glitilo
    (NPROC × procento), almenaŭ 1; sen glitilo, ĉiuj kernoj."""
    if cpu_procento is None:
        return max(1, NPROC)
    try:
        return max(1, int(NPROC * float(cpu_procento) / 100.0))
    except (TypeError, ValueError):
        return max(1, NPROC)


def _redukta_laboristo_preta():
    """Ĉiu laboristo uzu nur unu fadenon interne (OpenCV), por ne superi la kernojn."""
    try:
        import cv2
        cv2.setNumThreads(1)
    except Exception:  # noqa: BLE001
        pass
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except Exception:  # noqa: BLE001
        pass


class _ParalelaRedukto:
    """Procezaro (spawn) por redukti bildojn/paĝojn paralele. Se ĝi ne povas
    kreiĝi, la vokanto laboras sinsekve."""

    def __init__(self, n):
        self.n = max(1, int(n))
        self.pool = None
        if self.n > 1:
            try:
                kunteksto = multiprocessing.get_context("spawn")
                self.pool = kunteksto.Pool(self.n, initializer=_redukta_laboristo_preta)
            except Exception:  # noqa: BLE001
                self.pool = None

    @property
    def paralela(self):
        return self.pool is not None

    def ruli(self, funkcio, taskoj, halti, kiam_preta):
        """Rulas funkcio(tasko) por ĉiu tasko; vokas kiam_preta(tasko, rezulto, escepto)
        en la vokanta fadeno kiam ĉiu finiĝas. Ĉesas sendi novajn taskojn se halti().
        Redonas True se haltigita."""
        if not self.paralela:
            for t in taskoj:
                if halti():
                    return True
                try:
                    kiam_preta(t, funkcio(t), None)
                except Exception as exc:  # noqa: BLE001
                    kiam_preta(t, None, exc)
            return False
        atendantaj = []
        sekva = 0
        taskoj = list(taskoj)
        maks_en_vico = self.n + 2
        while True:
            if halti():
                return True
            while sekva < len(taskoj) and len(atendantaj) < maks_en_vico:
                t = taskoj[sekva]
                sekva += 1
                atendantaj.append((t, self.pool.apply_async(funkcio, (t,))))
            if not atendantaj:
                break
            restantaj = []
            io_preta = False
            for t, rez in atendantaj:
                if rez.ready():
                    io_preta = True
                    try:
                        kiam_preta(t, rez.get(), None)
                    except Exception as exc:  # noqa: BLE001
                        kiam_preta(t, None, exc)
                else:
                    restantaj.append((t, rez))
            atendantaj = restantaj
            if not io_preta:
                time.sleep(0.1)
        return False

    def fermi(self, tuj=False):
        if self.pool is None:
            return
        try:
            if tuj:
                self.pool.terminate()
            else:
                self.pool.close()
            self.pool.join()
        except Exception:  # noqa: BLE001
            pass
        self.pool = None


def _tasko_redukti_surloke(tasko):
    """Laboristo: reduktas unu bildon de dosierujo surloke. Redonas (stato, rezulto)."""
    vojo, kw = tasko
    try:
        r = redukti_surloke(vojo, **kw)
    except Exception as exc:  # noqa: BLE001
        return "eraro", str(exc)
    if r is None:
        return "preterlasita", None
    return "ok", r


def _tasko_pdf_paĝo(tasko):
    """Laboristo: rastrumas kaj reduktas unu PDF-paĝon en sian propran provizoran
    dosierujon. Redonas dict kun la rezulto (ne ĵetas esceptojn)."""
    (pdf, p, bazo, r, mono, tmp_paĝo, eligo, kw) = tasko
    rezulto = {"p": p, "stato": "eraro", "eraro": "", "orig": 0, "nova": 0}
    try:
        os.makedirs(tmp_paĝo, exist_ok=True)
        provizora = os.path.join(tmp_paĝo, bazo)
        ok, mesaĝo = _rastrumi_pdf_paĝon(pdf, p, r, mono, provizora, None)
        if not ok:
            raise RuntimeError("rastrumado de paĝo %d: %s" % (p, mesaĝo))
        fonto = provizora + ".png"
        rez = redukti_bildon(fonto, tmp_paĝo, **kw)
        reduktita = rez["eligo"]
        from PIL import Image
        with Image.open(reduktita) as im:
            im.verify()
        fina = os.path.join(eligo, os.path.basename(reduktita))
        if os.path.exists(fina):
            raise RuntimeError("%s jam ekzistas" % os.path.basename(fina))
        shutil.move(reduktita, fina)
        rezulto["stato"] = "ok"
        rezulto["orig"] = rez["orig_bajtoj"]
        rezulto["nova"] = os.path.getsize(fina)
        rezulto["rez"] = {k: rez[k] for k in ("orig_dim", "nova_dim", "glifo_px", "modo",
                                             "ŝpar_pct", "orig_bajtoj")}
        rezulto["fonto"] = os.path.basename(fonto)
        rezulto["fina"] = os.path.basename(fina)
        rezulto["r"] = r
        rezulto["mono"] = mono
    except Exception as exc:  # noqa: BLE001
        rezulto["eraro"] = str(exc)
    finally:
        shutil.rmtree(tmp_paĝo, ignore_errors=True)
    return rezulto


def redukti_pdf_al_bildoj(ero, protokolo, sciigi, halti=None,
                          min_glifo=15.0, min_px=1500, maks_px=2800, kvalito=82,
                          paralela=None):
    """Rastrumas la paĝojn de PDF-ero kaj konservas nur la reduktitajn bildojn en
    nova subdosierujo «<nomo>_paginas/» apud la PDF. Ne kreas «originaloj/» kaj
    ne tuŝas la PDF-on. Redonas (faritaj_paĝoj, eraroj, orig_bajtoj, novaj_bajtoj,
    eliga_dosierujo, haltigita)."""
    pdf = ero.vojo
    np = ero.paĝoj or pdf_nombro_da_paĝoj(pdf)
    if np <= 0:
        ero.stato = "ERARO"
        ero.eraro = "ne eblas legi la nombron da paĝoj"
        protokolo("[%s] ERARO: %s" % (ero.nomo, ero.eraro))
        sciigi(ero)
        return 0, 1, 0, 0, "", False
    ero.paĝoj = np
    datumoj = pdf_paĝaj_distingivoj(pdf)
    eligo = nova_pdf_pagxa_dosierujo(pdf)
    ero.redukta_dosierujo = eligo
    nom = os.path.splitext(os.path.basename(pdf))[0]
    larĝo = len(str(np))
    protokolo("[%s] PDF → %s/ (nur reduktitaj bildoj, sen originaloj/)"
              % (ero.nomo, eligo))
    tmp = tempfile.mkdtemp(prefix=".redukto_pdf_", dir=eligo)
    faritaj = 0
    eraroj = 0
    orig = 0
    nova = 0
    haltigita = False
    ero.stato = "reduktas 0/%d" % np
    ero.progreso = 0.0
    ero.farita_paĝoj = 0
    sciigi(ero)
    kunteksto = paralela if paralela is not None else _ParalelaRedukto(1)
    propra = paralela is None
    kw = dict(min_glifo=min_glifo, min_px=min_px, maks_px=maks_px, kvalito=kvalito)
    taskoj = []
    for p in range(1, np + 1):
        r, mono = pdf_paĝa_distingivo(datumoj, p)
        taskoj.append((pdf, p, "%s-%0*d" % (nom, larĝo, p), r, mono,
                       os.path.join(tmp, "p%0*d" % (larĝo, p)), eligo, kw))
    finitaj = set()

    def preta(tasko, rez, exc):
        nonlocal faritaj, eraroj, orig, nova
        p = tasko[1]
        finitaj.add(p)
        if exc is not None or rez is None:
            rez = {"stato": "eraro", "eraro": str(exc)}
        if rez.get("stato") == "ok":
            orig += rez["orig"]
            nova += rez["nova"]
            faritaj += 1
            z = rez["rez"]
            modo_etikedo = {"1": "1-bita PNG", "L": "griza L", "RGB": "kolora RGB"}[z["modo"]]
            protokolo(
                "[%s] p.%d (%d dpi%s) %s → %s · %dx%d → %dx%d (glifo %.1fpx, %s) · %.0f→%.0f KB (%+.0f%%)"
                % (ero.nomo, p, rez["r"], ", mono" if rez["mono"] else "", rez["fonto"],
                   rez["fina"],
                   z["orig_dim"][0], z["orig_dim"][1], z["nova_dim"][0], z["nova_dim"][1],
                   z["glifo_px"], modo_etikedo,
                   z["orig_bajtoj"] / 1024.0, rez["nova"] / 1024.0,
                   -z["ŝpar_pct"]))
        else:
            eraroj += 1
            ero.eraro = rez.get("eraro", "")
            protokolo("[%s] ERARO en paĝo %d: %s" % (ero.nomo, p, ero.eraro))
        k = len(finitaj)
        ero.farita_paĝoj = k
        ero.progreso = k / float(np)
        ero.stato = "reduktas %d/%d" % (k, np)
        sciigi(ero)

    try:
        haltigita = kunteksto.ruli(_tasko_pdf_paĝo, taskoj,
                                   halti if halti is not None else (lambda: False), preta)
        if haltigita or propra:
            kunteksto.fermi(tuj=haltigita)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if haltigita:
            # laboristoj mortigitaj: forigu provizorajn dosierujojn .redukto_* restintajn
            for d in os.listdir(eligo) if os.path.isdir(eligo) else []:
                if d.startswith(".redukto_"):
                    shutil.rmtree(os.path.join(eligo, d), ignore_errors=True)

    if haltigita:
        ero.stato = "haltigita (%d/%d)" % (faritaj, np)
        if faritaj == 0 and eraroj == 0:
            try:
                os.rmdir(eligo)
            except OSError:
                pass
    elif eraroj:
        ero.stato = "reduktita kun %d eraroj" % eraroj
    else:
        ero.progreso = 1.0
        pdf_bajtoj = os.path.getsize(pdf)
        ero.stato = "reduktita (PDF %.1f→%.1f MB)" % (
            pdf_bajtoj / (1024.0 * 1024.0), nova / (1024.0 * 1024.0))
    if os.path.isdir(eligo):
        ero.bajtoj_post = kalkuli_bajtojn_post_redukto(ero)
    else:
        ero.redukta_dosierujo = ""
    sciigi(ero)
    if not haltigita:
        pdf_bajtoj = os.path.getsize(pdf)
        protokolo("[%s] FARITA · %d/%d paĝoj en %s · PDF %.2f MB → bildoj %.2f MB%s"
                  % (ero.nomo, faritaj, np, eligo, pdf_bajtoj / (1024.0 * 1024.0),
                     nova / (1024.0 * 1024.0),
                     (" · %d eraroj" % eraroj) if eraroj else ""))
    return faritaj, eraroj, orig, nova, eligo, haltigita



# ---------------------------------------------------------------------------
# PDF → reduktita PDF samnoma samloke; la originalo iras al originaloj/
# ---------------------------------------------------------------------------
# La bildoj (XObjects) ene de la PDF estas malkoditaj, malgrandigitaj laŭ la
# sama kriterio kiel la bildoj de dosierujoj (rekomendi_maks_flankon +
# detekti_kolormodon) kaj ree koditaj. La enhava fluo de la paĝoj (do la
# teksta tavolo de OCR), la tiparoj kaj la metadatumoj (DocInfo/XMP) restas.

def _kolekti_pdf_bildojn(pdf):
    """Redonas {objgen: stream} de ĉiuj bildaj XObjects (ankaŭ ene de Formoj)."""
    import pikepdf
    trovitaj = {}
    vizititaj = set()

    def rigardi(res, profundo=0):
        if res is None or profundo > 12:
            return
        try:
            xo = res.get("/XObject")
        except Exception:  # noqa: BLE001
            return
        if xo is None:
            return
        for _nomo, obj in xo.items():
            if not isinstance(obj, pikepdf.Stream):
                continue
            og = obj.objgen
            if og in vizititaj:
                continue
            vizititaj.add(og)
            sub = obj.get("/Subtype")
            if sub == pikepdf.Name.Image:
                trovitaj[og] = obj
            elif sub == pikepdf.Name.Form:
                rigardi(obj.get("/Resources"), profundo + 1)

    for paĝo in pdf.pages:
        rigardi(paĝo.get("/Resources"))
        annots = paĝo.get("/Annots")
        if annots is not None:
            for a in annots:
                try:
                    ap = a.get("/AP")
                    if ap is None:
                        continue
                    for _k, v in ap.items():
                        if isinstance(v, pikepdf.Stream):
                            vizititaj.add(v.objgen)
                            rigardi(v.get("/Resources"), 1)
                except Exception:  # noqa: BLE001
                    continue
    return trovitaj


def _bildo_reduktebla(obj):
    """Kialo kial bildo ne estu tuŝata, aŭ None."""
    if bool(obj.get("/ImageMask", False)):
        return "masko"
    if "/Mask" in obj:
        return "kolorŝlosila masko"
    if "/Decode" in obj:
        return "Decode"
    cs = obj.get("/ColorSpace")
    if cs is not None and isinstance(cs, pikepdf_Array()) and len(cs) > 0 \
            and cs[0] in (pikepdf_Name("/Separation"), pikepdf_Name("/DeviceN")):
        return "Separation/DeviceN"
    sm = obj.get("/SMask")
    if sm is not None and "/Decode" in sm:
        return "SMask Decode"
    return None


def pikepdf_Array():
    import pikepdf
    return pikepdf.Array


def pikepdf_Name(n):
    import pikepdf
    return pikepdf.Name(n)


def _tasko_pdf_bildo(tasko):
    """Laboristo: preparas la reduktitan version de unu bildo de PDF.
    Skribas la novajn datumojn en tmp kaj redonas dict (neniam ĵetas)."""
    pdf_vojo, objgen, tmp, kw = tasko
    rez = {"objgen": objgen, "stato": "preterlasita", "kialo": "", "vojo": "", "smask_vojo": ""}
    import pikepdf
    from PIL import Image
    import io
    import zlib
    pdf = None
    try:
        pdf = pikepdf.open(pdf_vojo)
        obj = pdf.get_object(objgen)
        kialo = _bildo_reduktebla(obj)
        if kialo:
            rez["kialo"] = kialo
            return rez
        malnova = len(obj.read_raw_bytes())
        pim = pikepdf.PdfImage(obj)
        im = pim.as_pil_image()
        fonto = os.path.join(tmp, "b_%d_%d.png" % objgen)
        if im.mode == "1":
            im.save(fonto)
        elif im.mode in ("L", "RGB"):
            im.save(fonto)
        else:
            im.convert("RGB").save(fonto)
            im = im.convert("RGB")
        d = kerno_mezuri = mezuri_glifon(fonto)
        maks = rekomendi_maks_flankon(d, min_glifo=kw["min_glifo"], min_px=kw["min_px"],
                                      maks_px=kw["maks_px"])
        modo = detekti_kolormodon(fonto)
        if im.mode == "1":
            modo = "1"
        orig_w, orig_h = im.size
        lanczos = getattr(Image, "Resampling", Image).LANCZOS
        nova = im
        if max(orig_w, orig_h) > maks:
            skalo = maks / float(max(orig_w, orig_h))
            nova = im.resize((max(1, int(round(orig_w * skalo))), max(1, int(round(orig_h * skalo)))),
                             lanczos)
        buf = io.BytesIO()
        if modo == "1":
            if nova.mode != "1":
                nova = nova.convert("L").point(lambda p: 255 if p >= 128 else 0, mode="1")
            datumoj = zlib.compress(nova.tobytes(), 9)
            kodado = "flate1"
        elif modo == "L":
            if nova.mode != "L":
                nova = nova.convert("L")
            nova.save(buf, "JPEG", quality=kw["kvalito"], optimize=True)
            datumoj = buf.getvalue()
            kodado = "jpegL"
        else:
            if nova.mode != "RGB":
                nova = nova.convert("RGB")
            nova.save(buf, "JPEG", quality=kw["kvalito"], optimize=True)
            datumoj = buf.getvalue()
            kodado = "jpegRGB"
        sm = obj.get("/SMask")
        sm_datumoj = None
        sm_malnova = 0
        if sm is not None:
            sm_malnova = len(sm.read_raw_bytes())
            smim = pikepdf.PdfImage(sm).as_pil_image().convert("L")
            if smim.size != nova.size:
                smim = smim.resize(nova.size, lanczos)
            sm_datumoj = zlib.compress(smim.tobytes(), 9)
        if len(datumoj) + (len(sm_datumoj) if sm_datumoj else 0) >= malnova + sm_malnova:
            rez["kialo"] = "ne pli malgranda"
            rez["malnova"] = malnova + sm_malnova
            return rez
        vojo = os.path.join(tmp, "r_%d_%d.bin" % objgen)
        with open(vojo, "wb") as f:
            f.write(datumoj)
        rez.update({"stato": "ok", "vojo": vojo, "kodado": kodado, "w": nova.size[0],
                    "h": nova.size[1], "orig_dim": (orig_w, orig_h), "modo": modo,
                    "malnova": malnova + sm_malnova,
                    "nova": len(datumoj) + (len(sm_datumoj) if sm_datumoj else 0),
                    "glifo_px": d["glifo_px"]})
        if sm_datumoj is not None:
            svojo = os.path.join(tmp, "s_%d_%d.bin" % objgen)
            with open(svojo, "wb") as f:
                f.write(sm_datumoj)
            rez["smask_vojo"] = svojo
        return rez
    except Exception as exc:  # noqa: BLE001
        rez["stato"] = "eraro"
        rez["kialo"] = str(exc)
        return rez
    finally:
        if pdf is not None:
            pdf.close()
        try:
            os.remove(os.path.join(tmp, "b_%d_%d.png" % objgen))
        except OSError:
            pass


def _apliki_pdf_bildon(pdf, rez):
    import pikepdf
    obj = pdf.get_object(tuple(rez["objgen"]))
    with open(rez["vojo"], "rb") as f:
        datumoj = f.read()
    kodado = rez["kodado"]
    if kodado == "flate1":
        obj.write(datumoj, filter=pikepdf.Name.FlateDecode)
        obj.ColorSpace = pikepdf.Name.DeviceGray
        obj.BitsPerComponent = 1
    elif kodado == "jpegL":
        obj.write(datumoj, filter=pikepdf.Name.DCTDecode)
        obj.ColorSpace = pikepdf.Name.DeviceGray
        obj.BitsPerComponent = 8
    else:
        obj.write(datumoj, filter=pikepdf.Name.DCTDecode)
        obj.ColorSpace = pikepdf.Name.DeviceRGB
        obj.BitsPerComponent = 8
    obj.Width = rez["w"]
    obj.Height = rez["h"]
    for k in ("/DecodeParms", "/Intent"):
        if k in obj and k == "/DecodeParms":
            del obj[k]
    if rez.get("smask_vojo"):
        sm = obj.SMask
        with open(rez["smask_vojo"], "rb") as f:
            sm.write(f.read(), filter=pikepdf.Name.FlateDecode)
        sm.Width = rez["w"]
        sm.Height = rez["h"]
        sm.ColorSpace = pikepdf.Name.DeviceGray
        sm.BitsPerComponent = 8
        if "/DecodeParms" in sm:
            del sm["/DecodeParms"]


def libera_originala_pdf_vojo(pdf):
    """Vojo en originaloj/ apud la PDF kiu ne ekzistas: <nomo>.pdf, aŭ
    <nomo>_2.pdf, <nomo>_3.pdf… se ĝi jam ekzistas."""
    dos = os.path.join(os.path.dirname(os.path.abspath(pdf)), ORIGINALOJ_SUBDOSIERUJO)
    nomo = os.path.basename(pdf)
    bazo, suf = os.path.splitext(nomo)
    celo = os.path.join(dos, nomo)
    k = 2
    while os.path.exists(celo):
        celo = os.path.join(dos, "%s_%d%s" % (bazo, k, suf))
        k += 1
    return celo


# ---------------------------------------------------------------------------
# PDF-oj denaske ciferecaj (InDesign k.s.): redukto per Ghostscript pdfwrite
# ---------------------------------------------------------------------------

GS_MINIMUM_ŜPARO = 0.05      # anstataŭigu nur se la rezulto estas almenaŭ 5 % pli malgranda
GS_OCR_PRODUKTANTOJ = ("abbyy", "finereader", "ocrmypdf", "tesseract", "scan", "kofax", "omnipage")


def _pdf_bildolistoj(pdf_vojo):
    """pdfimages -list → listo de dict (nur tipo «image», sen smask/stencil)."""
    kodo, el, _ = ruli(["pdfimages", "-list", pdf_vojo], 600)
    bildoj = []
    if kodo != 0:
        return bildoj
    for linio in el.splitlines()[2:]:
        p = linio.split()
        if len(p) < 14 or p[2] != "image":
            continue
        try:
            bildoj.append({"w": int(p[3]), "h": int(p[4]), "enc": p[8],
                           "xppi": float(p[12]), "yppi": float(p[13])})
        except ValueError:
            continue
    return bildoj


def pdf_bilda_distingivo(pdf_vojo):
    """Tipa distingivo (ppi) de la signifaj bildoj: mediana x/y-ppi, ignorante
    etajn bildojn (malpli ol 200 px je iu flanko aŭ malpli ol 90 000 rastrumeroj).
    Redonas (ppi aŭ None, nombro de signifaj bildoj)."""
    valoroj = []
    for b in _pdf_bildolistoj(pdf_vojo):
        if min(b["w"], b["h"]) < 200 or b["w"] * b["h"] < 90000:
            continue
        ppi = (b["xppi"] + b["yppi"]) / 2.0
        if ppi > 0:
            valoroj.append(ppi)
    if not valoroj:
        return None, 0
    valoroj.sort()
    n = len(valoroj)
    mediana = valoroj[n // 2] if n % 2 else (valoroj[n // 2 - 1] + valoroj[n // 2]) / 2.0
    return mediana, n


def gs_agordo_laŭ_distingivo(ppi):
    """Sekva PLI MALALTA antaŭagordo de Ghostscript.
    /printer kaj /prepress = 300 ppi, /ebook = 150, /screen = 72.
    ≥ ~290 → /ebook; ~140 … < 290 → /screen; ≤ ~85 aŭ sen rastrumaj bildoj →
    None (neniu malgrandigo de bildoj, nur senperda optimumigo)."""
    if ppi is None:
        return None
    if ppi >= 280:          # ~300 kun tolero (ankaŭ 285)
        return "/ebook"
    if ppi >= 140:
        return "/screen"
    if ppi > 85:
        return "/screen"
    return None


def pdf_denaske_cifereca(pdf_vojo, pdf, np):
    """Ĉu la PDF estas denaske cifereca (vera teksto, ne OCR; ne paĝgrandaj skanaĵoj)?
    Redonas (jes, kialo)."""
    produktanto = ""
    try:
        info = pdf.docinfo
        produktanto = "%s %s" % (info.get("/Producer", ""), info.get("/Creator", ""))
    except Exception:  # noqa: BLE001
        pass
    try:
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            produktanto += " " + str(meta.get("xmp:CreatorTool", ""))
    except Exception:  # noqa: BLE001
        pass
    mal = produktanto.lower()
    if any(k in mal for k in GS_OCR_PRODUKTANTOJ):
        return False, "produktita de OCR-ilo (%s)" % produktanto.strip()
    _, tiparoj, _ = ruli(["pdffonts", pdf_vojo], 120)
    if "GlyphLessFont" in tiparoj:
        return False, "OCR-teksto (GlyphLessFont)"
    _, teksto, _ = ruli(["pdftotext", pdf_vojo, "-"], 600)
    signoj = sum(1 for c in teksto if c.isalnum())
    if signoj < 200 * max(1, np):
        return False, "malmulte da teksto (%d signoj en %d paĝoj)" % (signoj, np)
    bildoj = _pdf_bildolistoj(pdf_vojo)
    grandaj = sum(1 for b in bildoj if b["w"] >= 1400 and b["h"] >= 1800)
    if grandaj >= 0.5 * max(1, np):
        return False, "%d paĝgrandaj bildoj en %d paĝoj (skanaĵo)" % (grandaj, np)
    return True, "%d signoj da teksto, %d paĝgrandaj bildoj" % (signoj, grandaj)


def _restarigi_metadatumojn(originalo, nova):
    """Kopias la XMP kaj la Info-vortaron de la originalo al la nova PDF (gs reskribas ilin)."""
    import pikepdf
    provizora = nova + ".meta"
    with pikepdf.open(originalo) as fonto, pikepdf.open(nova) as celo:
        m = fonto.Root.get("/Metadata")
        if m is not None:
            datumoj = m.read_raw_bytes()
            nova_m = celo.make_stream(datumoj)
            try:
                for k in m.keys():
                    if k != "/Length":
                        nova_m[k] = m[k]
            except Exception:  # noqa: BLE001
                nova_m["/Type"] = pikepdf.Name.Metadata
                nova_m["/Subtype"] = pikepdf.Name.XML
            celo.Root.Metadata = nova_m
        try:
            for k in list(celo.docinfo.keys()):
                if k not in fonto.docinfo:
                    del celo.docinfo[k]
            for k, v in fonto.docinfo.items():
                celo.docinfo[k] = v
        except Exception:  # noqa: BLE001
            pass
        celo.save(provizora)
    os.replace(provizora, nova)


def redukti_pdf_per_ghostscript(pdf_vojo, eligo, agordo):
    """gs pdfwrite. agordo: '/ebook', '/screen' aŭ None (sen malgrandigo de bildoj).
    Redonas (sukceso, mesaĝo)."""
    gs = shutil.which("gs")
    if not gs:
        return False, "ghostscript (gs) ne trovita"
    k = [gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite",
         "-dCompatibilityLevel=1.6", "-dDetectDuplicateImages=true", "-dCompressFonts=true"]
    if agordo:
        k.append("-dPDFSETTINGS=%s" % agordo)
    else:
        k += ["-dDownsampleColorImages=false", "-dDownsampleGrayImages=false",
              "-dDownsampleMonoImages=false", "-dAutoFilterColorImages=false",
              "-dAutoFilterGrayImages=false", "-dColorImageFilter=/FlateEncode",
              "-dGrayImageFilter=/FlateEncode"]
    k += ["-sOutputFile=" + eligo, pdf_vojo]
    try:
        r = subprocess.run(k, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True, errors="replace", timeout=3600)
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if r.returncode != 0 or not os.path.isfile(eligo) or os.path.getsize(eligo) == 0:
        return False, "gs finiĝis kun kodo %s: %s" % (r.returncode, (r.stdout or "").strip()[-200:])
    if "Error" in (r.stdout or "") and "openjpeg warning" not in (r.stdout or ""):
        return False, "gs raportis eraron: %s" % r.stdout.strip()[-200:]
    return True, ""


def _anstataŭigi_per_reduktita(pdf_vojo, provizora_pdf):
    """Movas la originalon al originaloj/ kaj metas la reduktitan PDF-on samloke, samnome."""
    dosierujo = os.path.dirname(pdf_vojo)
    originala_dos = os.path.join(dosierujo, ORIGINALOJ_SUBDOSIERUJO)
    os.makedirs(originala_dos, exist_ok=True)
    celo_orig = libera_originala_pdf_vojo(pdf_vojo)
    shutil.move(pdf_vojo, celo_orig)
    try:
        shutil.move(provizora_pdf, pdf_vojo)
    except Exception:
        shutil.move(celo_orig, pdf_vojo)
        raise
    return originala_dos, celo_orig


def redukti_pdf_gs_surloke(ero, protokolo, sciigi, kialo=""):
    """Reduktas PDF-on per Ghostscript laŭ la distingivo de ĝiaj bildoj.
    Redonas (faritaj_bildoj, eraroj, orig_bajtoj, novaj_bajtoj, originala_dosierujo, haltigita)."""
    import pikepdf
    pdf_vojo = os.path.abspath(ero.vojo)
    orig_bajtoj = os.path.getsize(pdf_vojo)
    ero.bajtoj_antaŭ = orig_bajtoj
    try:
        np = pdf_nombro_da_paĝoj(pdf_vojo)
    except Exception:  # noqa: BLE001
        np = ero.paĝoj or 0
    ppi, n_bildoj = pdf_bilda_distingivo(pdf_vojo)
    agordo = gs_agordo_laŭ_distingivo(ppi)
    if ppi is None:
        protokolo("[%s] neniuj signifaj rastrumaj bildoj → Ghostscript sen malgrandigo de bildoj"
                  % ero.nomo)
    else:
        protokolo("[%s] distingivo de la bildoj: %.0f ppi (mediano de %d signifaj bildoj) → %s"
                  % (ero.nomo, ppi, n_bildoj,
                     ("Ghostscript %s" % agordo) if agordo
                     else "jam malalta; Ghostscript sen malgrandigo de bildoj"))
    ero.stato = "reduktas per Ghostscript"
    sciigi(ero)
    tmp = tempfile.mkdtemp(prefix=".redukto_gs_", dir=os.path.dirname(pdf_vojo))
    try:
        provizora = os.path.join(tmp, "gs.pdf")
        bone, mesaĝo = redukti_pdf_per_ghostscript(pdf_vojo, provizora, agordo)
        if not bone:
            ero.stato = "ne reduktita (Ghostscript malsukcesis)"
            ero.eraro = mesaĝo
            ero.bajtoj_post = orig_bajtoj
            ero.progreso = 1.0
            sciigi(ero)
            protokolo("[%s] Ghostscript malsukcesis: %s; la PDF restas senŝanĝa" % (ero.nomo, mesaĝo))
            return 0, 1, orig_bajtoj, orig_bajtoj, "", False
        try:
            _restarigi_metadatumojn(pdf_vojo, provizora)
        except Exception as exc:  # noqa: BLE001
            protokolo("[%s] averto: metadatumoj ne restaritaj: %s" % (ero.nomo, exc))
        with pikepdf.open(provizora) as kontrolo:
            if np and len(kontrolo.pages) != np:
                raise RuntimeError("la reduktita PDF havas %d paĝojn anstataŭ %d"
                                   % (len(kontrolo.pages), np))
        nova_bajtoj = os.path.getsize(provizora)
        if nova_bajtoj > orig_bajtoj * (1.0 - GS_MINIMUM_ŜPARO):
            ero.stato = "ne reduktita (Ghostscript ne malgrandigis sufiĉe)"
            ero.bajtoj_post = orig_bajtoj
            ero.progreso = 1.0
            sciigi(ero)
            protokolo("[%s] Ghostscript: %.2f MB → %.2f MB, malpli ol %d %% da ŝparo; la PDF restas senŝanĝa"
                      % (ero.nomo, orig_bajtoj / 1048576.0, nova_bajtoj / 1048576.0,
                         int(GS_MINIMUM_ŜPARO * 100)))
            return 0, 0, orig_bajtoj, orig_bajtoj, "", False
        originala_dos, celo_orig = _anstataŭigi_per_reduktita(pdf_vojo, provizora)
        ero.progreso = 1.0
        ero.farita_paĝoj = np
        ero.bajtoj_post = nova_bajtoj
        ero.stato = "reduktita per Ghostscript (%.1f→%.1f MB)" % (
            orig_bajtoj / 1048576.0, nova_bajtoj / 1048576.0)
        sciigi(ero)
        protokolo("[%s] FARITA · Ghostscript %s · PDF %.2f MB → %.2f MB (-%.1f%%) · originalo: %s"
                  % (ero.nomo, agordo or "sen malgrandigo",
                     orig_bajtoj / 1048576.0, nova_bajtoj / 1048576.0,
                     100.0 * (1.0 - nova_bajtoj / float(orig_bajtoj)), celo_orig))
        return 1, 0, orig_bajtoj, nova_bajtoj, originala_dos, False
    except Exception as exc:  # noqa: BLE001
        ero.stato = "ERARO"
        ero.eraro = str(exc)
        ero.bajtoj_post = orig_bajtoj
        protokolo("[%s] ERARO (Ghostscript): %s; la PDF restas senŝanĝa" % (ero.nomo, ero.eraro))
        sciigi(ero)
        return 0, 1, orig_bajtoj, orig_bajtoj, "", False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)



def redukti_pdf_surloke(ero, protokolo, sciigi, halti=None,
                        min_glifo=15.0, min_px=1500, maks_px=2800, kvalito=82,
                        paralela=None):
    """Reduktas la bildojn ene de PDF kaj anstataŭigas la PDF-on per la reduktita
    samnoma PDF; la originalo estas movata al originaloj/ apud ĝi.
    Redonas (faritaj_bildoj, eraroj, orig_bajtoj, novaj_bajtoj, originala_dosierujo, haltigita)."""
    import pikepdf
    pdf_vojo = os.path.abspath(ero.vojo)
    dosierujo = os.path.dirname(pdf_vojo)
    if os.path.basename(dosierujo) == ORIGINALOJ_SUBDOSIERUJO:
        ero.stato = "preterlasita (originalo)"
        sciigi(ero)
        return 0, 0, 0, 0, "", False
    orig_bajtoj = os.path.getsize(pdf_vojo)
    try:
        pdf = pikepdf.open(pdf_vojo)
        np = len(pdf.pages)
        bildoj = _kolekti_pdf_bildojn(pdf)
    except Exception as exc:  # noqa: BLE001
        ero.stato = "ERARO"
        ero.eraro = "ne eblas malfermi la PDF-on: %s" % exc
        protokolo("[%s] ERARO: %s" % (ero.nomo, ero.eraro))
        sciigi(ero)
        return 0, 1, orig_bajtoj, orig_bajtoj, "", False
    ero.paĝoj = np
    objgens = sorted(bildoj.keys())
    protokolo("[%s] PDF kun %d paĝoj kaj %d bildoj; reduktita PDF samloke, originalo → %s/"
              % (ero.nomo, np, len(objgens), ORIGINALOJ_SUBDOSIERUJO))
    try:
        denaska, kialo_d = pdf_denaske_cifereca(pdf_vojo, pdf, np)
    except Exception as exc:  # noqa: BLE001
        denaska, kialo_d = False, "kontrolo malsukcesis: %s" % exc
    if denaska:
        pdf.close()
        protokolo("[%s] denaske cifereca PDF (%s): redukto per Ghostscript" % (ero.nomo, kialo_d))
        return redukti_pdf_gs_surloke(ero, protokolo, sciigi, kialo_d)
    tmp = tempfile.mkdtemp(prefix=".redukto_pdf_", dir=dosierujo)
    kunteksto = paralela if paralela is not None else _ParalelaRedukto(1)
    propra = paralela is None
    kw = dict(min_glifo=min_glifo, min_px=min_px, maks_px=maks_px, kvalito=kvalito)
    stato = {"faritaj": 0, "eraroj": 0, "finitaj": 0, "ŝanĝitaj": 0,
             "bildaj_eraroj": 0, "eraraj_kialoj": collections.Counter()}
    n = max(1, len(objgens))
    ero.stato = "reduktas 0/%d" % len(objgens)
    ero.progreso = 0.0
    ero.farita_paĝoj = 0
    sciigi(ero)
    haltigita = False
    provizora_pdf = os.path.join(tmp, "reduktita.pdf")

    def preta(tasko, rez, exc):
        og = tasko[1]
        if exc is not None or rez is None:
            rez = {"stato": "eraro", "kialo": str(exc)}
        stato["finitaj"] += 1
        if rez["stato"] == "ok":
            try:
                _apliki_pdf_bildon(pdf, rez)
                stato["faritaj"] += 1
                stato["ŝanĝitaj"] += 1
                modo_etikedo = {"1": "1-bita", "L": "griza L", "RGB": "kolora RGB"}[rez["modo"]]
                protokolo("[%s] bildo %d %d: %dx%d → %dx%d (glifo %.1fpx, %s) · %.0f→%.0f KB"
                          % (ero.nomo, og[0], og[1], rez["orig_dim"][0], rez["orig_dim"][1],
                             rez["w"], rez["h"], rez["glifo_px"], modo_etikedo,
                             rez["malnova"] / 1024.0, rez["nova"] / 1024.0))
            except Exception as e2:  # noqa: BLE001
                stato["eraroj"] += 1
                ero.eraro = str(e2)
                protokolo("[%s] ERARO aplikante bildon %d: %s" % (ero.nomo, og[0], e2))
        elif rez["stato"] == "eraro":
            # ne unu linio por ĉiu bildo: nur kalkulu, resumo poste
            stato["eraroj"] += 1
            stato["bildaj_eraroj"] += 1
            kialo_e = rez.get("kialo", "")
            if "broken data stream" in kialo_e:
                kialo_e = "broken data stream (JPEG2000?)"
            elif "unfilterable" in kialo_e:
                kialo_e = "ne malĉifrebla fluo (JBIG2?)"
            stato["eraraj_kialoj"][kialo_e[:120]] += 1
            ero.eraro = rez.get("kialo", "")
        else:
            stato["faritaj"] += 1
            protokolo("[%s] bildo %d ne ŝanĝita (%s)" % (ero.nomo, og[0], rez.get("kialo", "")))
        k = stato["finitaj"]
        ero.farita_paĝoj = k
        ero.progreso = 0.9 * k / float(n)
        ero.stato = "reduktas bildojn %d/%d" % (k, len(objgens))
        sciigi(ero)

    originala_dos = ""
    nova_bajtoj = orig_bajtoj
    try:
        if objgens:
            haltigita = kunteksto.ruli(
                _tasko_pdf_bildo, [(pdf_vojo, og, tmp, kw) for og in objgens],
                halti if halti is not None else (lambda: False), preta)
        if haltigita or propra:
            kunteksto.fermi(tuj=haltigita)
        if haltigita:
            ero.stato = "haltigita"
            ero.bajtoj_post = None
            sciigi(ero)
            return 0, stato["eraroj"], 0, 0, "", True
        if stato["bildaj_eraroj"]:
            protokolo("[%s] %d bildoj ne legeblis (%s); ili restas senŝanĝaj"
                      % (ero.nomo, stato["bildaj_eraroj"],
                         "; ".join("%s ×%d" % (k, v) for k, v in stato["eraraj_kialoj"].most_common(3))))
        if stato["ŝanĝitaj"] == 0:
            pdf.close()
            protokolo("[%s] neniu bildo malgrandiĝis → provo per Ghostscript" % ero.nomo)
            shutil.rmtree(tmp, ignore_errors=True)
            return redukti_pdf_gs_surloke(ero, protokolo, sciigi)
        pdf.save(provizora_pdf)
        pdf.close()
        # kontrolu la provizoran PDF-on antaŭ ol movi la originalon
        with pikepdf.open(provizora_pdf) as kontrolo:
            if len(kontrolo.pages) != np:
                raise RuntimeError("la reduktita PDF havas %d paĝojn anstataŭ %d"
                                   % (len(kontrolo.pages), np))
        nova_bajtoj = os.path.getsize(provizora_pdf)
        if nova_bajtoj >= orig_bajtoj:
            protokolo("[%s] la bilda redukto ne malgrandigis la PDF-on → provo per Ghostscript" % ero.nomo)
            shutil.rmtree(tmp, ignore_errors=True)
            return redukti_pdf_gs_surloke(ero, protokolo, sciigi)
        originala_dos = os.path.join(dosierujo, ORIGINALOJ_SUBDOSIERUJO)
        os.makedirs(originala_dos, exist_ok=True)
        celo_orig = libera_originala_pdf_vojo(pdf_vojo)
        shutil.move(pdf_vojo, celo_orig)
        try:
            shutil.move(provizora_pdf, pdf_vojo)
        except Exception:
            shutil.move(celo_orig, pdf_vojo)
            raise
        ero.progreso = 1.0
        ero.farita_paĝoj = np
        ero.bajtoj_post = nova_bajtoj
        if stato["eraroj"]:
            ero.stato = "reduktita kun %d eraroj (%.1f→%.1f MB)" % (
                stato["eraroj"], orig_bajtoj / 1048576.0, nova_bajtoj / 1048576.0)
        else:
            ero.stato = "reduktita (%.1f→%.1f MB)" % (orig_bajtoj / 1048576.0, nova_bajtoj / 1048576.0)
        sciigi(ero)
        protokolo("[%s] FARITA · PDF %.2f MB → %.2f MB · originalo: %s"
                  % (ero.nomo, orig_bajtoj / 1048576.0, nova_bajtoj / 1048576.0, celo_orig))
        return stato["faritaj"], stato["eraroj"], orig_bajtoj, nova_bajtoj, originala_dos, False
    except Exception as exc:  # noqa: BLE001
        ero.stato = "ERARO"
        ero.eraro = str(exc)
        protokolo("[%s] ERARO: %s" % (ero.nomo, ero.eraro))
        sciigi(ero)
        return stato["faritaj"], stato["eraroj"] + 1, orig_bajtoj, orig_bajtoj, "", False
    finally:
        try:
            pdf.close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)



class Reduktisto(threading.Thread):
    """Fona fadeno kiu reduktas la bildojn de la elektitaj eroj en <dosierujo>/reduktitaj/."""

    def __init__(self, eroj, protokolo, sciigi, fine,
                 min_glifo=15.0, min_px=1500, maks_px=2800, kvalito=82, kernoj=None):
        super().__init__(daemon=True)
        self.eroj = list(eroj)
        self.kernoj = max(1, int(kernoj)) if kernoj else max(1, NPROC)
        self.protokolo = protokolo
        self.sciigi = sciigi
        self.fine = fine
        self.min_glifo = min_glifo
        self.min_px = min_px
        self.maks_px = maks_px
        self.kvalito = kvalito
        self._haltigi = False

    def haltigi(self):
        self._haltigi = True

    def run(self):
        komenco = time.time()
        faritaj_eroj = 0
        faritaj_bildoj = 0
        eraroj = 0
        tuta_orig = 0
        tuta_nova = 0
        eligaj_dosierujoj = []
        paralela = _ParalelaRedukto(self.kernoj)
        self.protokolo("Reduktado per %d procezoj%s" % (
            paralela.n if paralela.paralela else 1,
            "" if paralela.paralela else " (sinsekve)"), kruda=True)

        if any(e.speco == "pdf" for e in self.eroj):
            self.protokolo("==== REDUKTADO KOMENCITA: %d eroj (bildaj dosierujoj: kunpremitaj restas "
                           "surloke, originaloj → %s/; PDF-oj: reduktita PDF samnoma samloke, "
                           "originalo → %s/) ====" % (len(self.eroj), ORIGINALOJ_SUBDOSIERUJO,
                                                     ORIGINALOJ_SUBDOSIERUJO))
        else:
            self.protokolo("==== REDUKTADO KOMENCITA: %d eroj (kunpremitaj restas surloke, "
                           "originaloj → %s/) ====" % (len(self.eroj), ORIGINALOJ_SUBDOSIERUJO))
        preterlasitaj = 0

        atendantaj = list(self.eroj)
        malmarkitaj_ekde = None
        while atendantaj:
            if self._haltigi:
                break
            indekso = next((i for i, e in enumerate(atendantaj)
                            if not ero_prokrastita_pro_malmarko(e)), None)
            if indekso is None:
                # ĉiuj restantaj estas malmarkitaj: atendu remarkon iom da tempo
                if malmarkitaj_ekde is None:
                    malmarkitaj_ekde = time.time()
                    self.protokolo("Ĉiuj restantaj eroj estas malmarkitaj; se neniu estos "
                                   "remarkita post %d s, la reduktado finiĝos." % ATENDO_REMARKO,
                                   kruda=True)
                elif time.time() - malmarkitaj_ekde >= ATENDO_REMARKO:
                    break
                time.sleep(0.5)
                continue
            malmarkitaj_ekde = None
            ero = atendantaj.pop(indekso)
            ero.bajtoj_antaŭ = kalkuli_bajtojn_antaŭ(ero)
            ero.bajtoj_post = None
            if ero.speco == "pdf":
                f, er, o, n, eligo, halt = redukti_pdf_surloke(
                    ero, self.protokolo, self.sciigi, halti=lambda: self._haltigi,
                    min_glifo=self.min_glifo, min_px=self.min_px,
                    maks_px=self.maks_px, kvalito=self.kvalito, paralela=paralela)
                faritaj_bildoj += f
                eraroj += er
                tuta_orig += o
                tuta_nova += n
                if eligo and os.path.isdir(eligo):
                    eligaj_dosierujoj.append(eligo)
                if not halt and not er and f:
                    faritaj_eroj += 1
                if halt:
                    break
                continue
            if os.path.basename(ero.vojo.rstrip("/")) in (REDUKTITAJ_SUBDOSIERUJO,
                                                          ORIGINALOJ_SUBDOSIERUJO):
                ero.stato = "preterlasita (jam reduktitaj)"
                self.sciigi(ero)
                continue
            if not ero.bildaj_dosieroj:
                analizi_bildojn(ero)
            bildoj = ero.bildaj_dosieroj
            if not bildoj:
                ero.stato = "neniu bildo"
                self.sciigi(ero)
                continue

            celo = os.path.join(ero.vojo, ORIGINALOJ_SUBDOSIERUJO)
            eligaj_dosierujoj.append(celo)
            ero_orig = 0
            ero_nova = 0
            ero_eraroj = 0
            ero.stato = "reduktas 0/%d" % len(bildoj)
            ero.progreso = 0.0
            ero.farita_paĝoj = 0
            self.sciigi(ero)

            stato_bildoj = {"finitaj": 0}
            kw = dict(min_glifo=self.min_glifo, min_px=self.min_px,
                      maks_px=self.maks_px, kvalito=self.kvalito)

            def preta_bildo(tasko, rez, exc, ero=ero, bildoj=bildoj):
                nonlocal preterlasitaj, tuta_orig, tuta_nova, faritaj_bildoj, eraroj
                nonlocal ero_orig, ero_nova, ero_eraroj
                vojo = tasko[0]
                if exc is not None or rez is None:
                    rez = ("eraro", str(exc))
                stato_r, r = rez
                if stato_r == "preterlasita":
                    preterlasitaj += 1
                    self.protokolo("[%s] %s preterlasita: la originalo jam estas en %s/"
                                   % (ero.nomo, os.path.basename(vojo),
                                      ORIGINALOJ_SUBDOSIERUJO))
                elif stato_r == "eraro":
                    ero_eraroj += 1
                    eraroj += 1
                    ero.eraro = r
                    self.protokolo("[%s] ERARO en %s: %s" % (ero.nomo, os.path.basename(vojo), r))
                else:
                    ero_orig += r["orig_bajtoj"]
                    ero_nova += r["novaj_bajtoj"]
                    tuta_orig += r["orig_bajtoj"]
                    tuta_nova += r["novaj_bajtoj"]
                    faritaj_bildoj += 1
                    modo_etikedo = {"1": "1-bita PNG", "L": "griza L", "RGB": "kolora RGB"}[r["modo"]]
                    self.protokolo(
                        "[%s] %s → %s · %dx%d → %dx%d (glifo %.1fpx, %s) · %.0f→%.0f KB (%+.0f%%)"
                        % (ero.nomo, os.path.basename(vojo), os.path.basename(r["eligo"]),
                           r["orig_dim"][0], r["orig_dim"][1], r["nova_dim"][0], r["nova_dim"][1],
                           r["glifo_px"], modo_etikedo,
                           r["orig_bajtoj"] / 1024.0, r["novaj_bajtoj"] / 1024.0,
                           -r["ŝpar_pct"])
                    )
                stato_bildoj["finitaj"] += 1
                k = stato_bildoj["finitaj"]
                ero.farita_paĝoj = k
                ero.progreso = k / float(len(bildoj))
                ero.stato = "reduktas %d/%d" % (k, len(bildoj))
                self.sciigi(ero)

            halt_bildoj = paralela.ruli(
                _tasko_redukti_surloke, [(v, kw) for v in bildoj],
                lambda: self._haltigi, preta_bildo)
            if halt_bildoj:
                paralela.fermi(tuj=True)
                for d in os.listdir(ero.vojo):
                    if d.startswith(".redukto_"):
                        shutil.rmtree(os.path.join(ero.vojo, d), ignore_errors=True)
                ero.stato = "haltigita (%d/%d)" % (stato_bildoj["finitaj"], len(bildoj))
                self.sciigi(ero)

            analizi_bildojn(ero)   # dosiernomoj eble ŝanĝiĝis (.jpg → .png)
            ero.bajtoj_post = kalkuli_bajtojn_post_redukto(ero)
            if not self._haltigi:
                if ero_eraroj:
                    ero.stato = "reduktita kun %d eraroj" % ero_eraroj
                else:
                    faritaj_eroj += 1
                    ero.progreso = 1.0
                    ero.stato = "reduktita (%.1f→%.1f MB)" % (
                        ero_orig / (1024.0 * 1024.0), ero_nova / (1024.0 * 1024.0))
                self.sciigi(ero)
                sxpar_ero = 100.0 * (1.0 - ero_nova / float(ero_orig)) if ero_orig else 0.0
                self.protokolo(
                    "[%s] FARITA · originaloj en %s · %.2f → %.2f MB (-%.1f%%)"
                    % (ero.nomo, celo, ero_orig / (1024.0 * 1024.0),
                       ero_nova / (1024.0 * 1024.0), sxpar_ero)
                )

        paralela.fermi(tuj=self._haltigi)
        malmarkitaj = 0
        for e in atendantaj:
            if ero_prokrastita_pro_malmarko(e):
                e.stato = "preterlasita (malmarkita)"
                malmarkitaj += 1
                self.protokolo("[%s] preterlasita (malmarkita)" % e.nomo)
                self.sciigi(e)
        fini_markojn_de_laboro(self.eroj)

        sxpar_tuta = 100.0 * (1.0 - tuta_nova / float(tuta_orig)) if tuta_orig else 0.0
        if any(e.speco == "pdf" for e in self.eroj) and not any(e.speco != "pdf" for e in self.eroj):
            resumo = ("Reduktado %s en %s: %d bildoj (%d PDF), bildoj %.2f → %.2f MB "
                      "(-%.1f%%), %d eraroj"
                      % ("haltigita" if self._haltigi else "FINITA",
                         daŭro_teksto(time.time() - komenco),
                         faritaj_bildoj, faritaj_eroj,
                         tuta_orig / (1024.0 * 1024.0), tuta_nova / (1024.0 * 1024.0),
                         sxpar_tuta, eraroj))
        else:
            resumo = ("Reduktado %s en %s: %d bildoj (%d eroj), %.2f → %.2f MB (-%.1f%%), "
                      "%d preterlasitaj (jam en originaloj/), %d eraroj"
                      % ("haltigita" if self._haltigi else "FINITA",
                         daŭro_teksto(time.time() - komenco),
                         faritaj_bildoj, faritaj_eroj,
                         tuta_orig / (1024.0 * 1024.0), tuta_nova / (1024.0 * 1024.0),
                         sxpar_tuta, preterlasitaj, eraroj))
        if malmarkitaj:
            resumo += " · %d preterlasitaj (malmarkitaj)" % malmarkitaj
        mb = resumo_mb(self.eroj)
        if mb:
            resumo += " · " + mb
        self.protokolo("==== %s ====" % resumo)
        if len(eligaj_dosierujoj) == 1:
            if all(e.speco == "pdf" for e in self.eroj):
                self.protokolo("Originaloj de la PDF-oj: %s" % eligaj_dosierujoj[0])
            else:
                self.protokolo("Originaloj: %s" % eligaj_dosierujoj[0])
        self.fine(faritaj_eroj, faritaj_bildoj, eraroj, self._haltigi, resumo)

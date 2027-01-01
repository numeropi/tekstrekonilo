# Tekstrekonilo

Lingvoj: **Esperanto** · [English](README.en.md) · [Castellano](README.es.md)

**Tekstrekonilo** estas grafika OCR-ilo (Tkinter) por la gazetoj de [BitArkivo](https://bitarkivo.org). Ĝi rekonas tekston per **ocrmypdf** + **tesseract** (Esperanto `epo` ĉiam aktiva), kreas PDF/A-2, eltiras `.ocr.<lingvoj>.txt` kaj reduktas skanitajn bildojn.

![Tekstrekonilo, pestaĝo Redukti](docs/tekstrekonilo_ekrankapturo.png)

La ekrankopio montras la reduktadon de PDF-oj de *Espero Katolika*: antaŭa/posta grandeco, progreso kaj la protokolo `_progreso.log`.

## Ebloj

- Malfermi dosierujon aŭ PDF, aŭ treni dosierojn al la fenestro.
- Listo de eroj kun paĝoj, bildoj, OCR-stato, lingvoj, progreso kaj grandeco antaŭ/post.
- Pestaĝo **OCR**: **Rekoni**, **Krei ocr.txt**, aŭtodetekto de lingvoj, deviga re-OCR, PDF/A (veraPDF), MRC.
- **Krei ocr.txt** eltiras la jam ekzistantan tekston (`pdftotext -layout`) paralele, laŭ la CPU-celo; ĝi ne faras novan OCR-on.
- Pestaĝo **Redukti**: kunpremas bildojn aŭ PDF-ojn; la originaloj iras al `originaloj/`.
- CPU-glitilo (20–90 %), haltebla laboro, sono/sciigo kaj (laŭvole) dormigo je la fino.
- Protokolo en la fenestro kaj en `<dosierujo>/_progreso.log`.

OCR-PDF/A iras al `<dosierujo>/_pdfa/`. La tekstdosieroj nomiĝas `<fonto>.ocr.<lingvoj>.txt` (ekz. `.ocr.epo.nor.txt`).

## Dependecoj

Ubuntu / Linux Mint:

```bash
sudo apt install python3 python3-tk ocrmypdf tesseract-ocr tesseract-ocr-epo \
    ghostscript poppler-utils img2pdf
```

Utilaj aldonoj: pliaj lingvopakoj `tesseract-ocr-*`, `exiftool`, `python3-pikepdf`. MRC bezonas Python kun PyMuPDF, Pillow, NumPy kaj pikepdf. veraPDF estas laŭvola.

## Lanĉo

```bash
./ruli_tekstrekonilon.sh
# aŭ
python3 tekstrekonilo.py [dosierujo|PDF ...]
```

La interfaco estas en Esperanto. Elektu erojn en la listo antaŭ **Rekoni**, **Krei ocr.txt**, **Redukti bildojn** aŭ **Legi metadatumojn**.

## Permesilo

Persona / BitArkivo-ilo. Vidu la dosierojn de la deponejo.

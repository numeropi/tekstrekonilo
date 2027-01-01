# Tekstrekonilo

Languages: [Esperanto](README.md) · **English** · [Castellano](README.es.md)

**Tekstrekonilo** is a graphical OCR tool (Tkinter) for the [BitArkivo](https://bitarkivo.org) magazines. It recognises text with **ocrmypdf** + **tesseract** (Esperanto `epo` is always enabled), writes PDF/A-2, extracts `.ocr.<languages>.txt` files, and reduces scanned images.

![Tekstrekonilo, Reduce tab](docs/tekstrekonilo_ekrankapturo.png)

The screenshot shows PDF reduction for *Espero Katolika*: size before/after, progress, and the `_progreso.log` log.

## Features

- Open a folder or PDF, or drag files onto the window.
- Item list with pages, images, OCR status, languages, progress, and size before/after.
- **OCR** tab: **Rekoni** (Recognise), **Krei ocr.txt**, language autodetection, force re-OCR, PDF/A check (veraPDF), MRC.
- **Krei ocr.txt** extracts existing text (`pdftotext -layout`) in parallel, up to the CPU target; it does not run a new OCR pass.
- **Redukti** (Reduce) tab: compresses images or PDFs; originals go to `originaloj/`.
- CPU slider (20–90%), stoppable jobs, sound/notification, and optional suspend when finished.
- Log in the window and in `<folder>/_progreso.log`.

OCR PDF/A files go to `<folder>/_pdfa/`. Text files are named `<source>.ocr.<languages>.txt` (for example `.ocr.epo.nor.txt`).

## Dependencies

Ubuntu / Linux Mint:

```bash
sudo apt install python3 python3-tk ocrmypdf tesseract-ocr tesseract-ocr-epo \
    ghostscript poppler-utils img2pdf
```

Useful extras: more `tesseract-ocr-*` language packs, `exiftool`, `python3-pikepdf`. MRC needs a Python with PyMuPDF, Pillow, NumPy, and pikepdf. veraPDF is optional.

## Run

```bash
./ruli_tekstrekonilon.sh
# or
python3 tekstrekonilo.py [folder|PDF ...]
```

The interface is in Esperanto. Select items in the list before **Rekoni**, **Krei ocr.txt**, **Redukti bildojn**, or **Legi metadatumojn**.

## License

Personal / BitArkivo tool. See the files in this repository.

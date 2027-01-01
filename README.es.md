# Tekstrekonilo

Idiomas: [Esperanto](README.md) · [English](README.en.md) · **Castellano**

**Tekstrekonilo** es una herramienta gráfica de OCR (Tkinter) para las revistas de [BitArkivo](https://bitarkivo.org). Reconoce texto con **ocrmypdf** + **tesseract** (el esperanto `epo` siempre está activo), genera PDF/A-2, extrae `.ocr.<idiomas>.txt` y reduce imágenes escaneadas.

![Tekstrekonilo, pestaña Reducir](docs/tekstrekonilo_ekrankapturo.png)

La captura muestra la reducción de PDF de *Espero Katolika*: tamaño antes/después, progreso y el registro `_progreso.log`.

## Funciones

- Abrir una carpeta o un PDF, o arrastrar archivos a la ventana.
- Lista de elementos con páginas, imágenes, estado OCR, idiomas, progreso y tamaño antes/después.
- Pestaña **OCR**: **Rekoni** (Reconocer), **Krei ocr.txt**, autodetección de idiomas, forzar re-OCR, PDF/A (veraPDF), MRC.
- **Krei ocr.txt** extrae el texto que el PDF ya tiene (`pdftotext -layout`) en paralelo, según el tope de CPU; no hace un OCR nuevo.
- Pestaña **Redukti** (Reducir): comprime imágenes o PDF; los originales pasan a `originaloj/`.
- Deslizador de CPU (20–90 %), trabajo detenible, sonido/aviso y, si se marca, suspender al terminar.
- Registro en la ventana y en `<carpeta>/_progreso.log`.

Los PDF/A del OCR van a `<carpeta>/_pdfa/`. Los textos se llaman `<fuente>.ocr.<idiomas>.txt` (por ejemplo `.ocr.epo.nor.txt`).

## Dependencias

Ubuntu / Linux Mint:

```bash
sudo apt install python3 python3-tk ocrmypdf tesseract-ocr tesseract-ocr-epo \
    ghostscript poppler-utils img2pdf
```

Extras útiles: más paquetes de idioma `tesseract-ocr-*`, `exiftool`, `python3-pikepdf`. MRC necesita un Python con PyMuPDF, Pillow, NumPy y pikepdf. veraPDF es opcional.

## Arranque

```bash
./ruli_tekstrekonilon.sh
# o
python3 tekstrekonilo.py [carpeta|PDF ...]
```

La interfaz está en esperanto. Selecciona elementos de la lista antes de **Rekoni**, **Krei ocr.txt**, **Redukti bildojn** o **Legi metadatumojn**.

## Licencia

Herramienta personal / de BitArkivo. Consulta los archivos de este repositorio.

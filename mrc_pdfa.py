#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild a searchable PDF as Mixed Raster Content (MRC) PDF/A-2u.

Each scanned page is split into:
  - background (downsampled JPEG)
  - foreground colours (JPEG)
  - 1-bit mask (soft mask)

The OCR text layer is copied as invisible Unicode text. PDF/A-2u is
stamped with pikepdf (sRGB OutputIntent) without Ghostscript, because
Ghostscript 10.0.0 corrupts Esperanto glyphs on rewrite.

Intended to run with the BitArkivo venv Python (PyMuPDF + Pillow + NumPy
+ pikepdf).
"""
from __future__ import annotations

import io
import os
import sys

import numpy as np
import pikepdf
import pymupdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image, ImageFilter

ICC_CANDIDATES = (
    "/usr/share/color/icc/ghostscript/srgb.icc",
    "/usr/share/color/icc/colord/sRGB.icc",
)
FONTFILE = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _icc_path():
    for p in ICC_CANDIDATES:
        if os.path.isfile(p):
            return p
    raise RuntimeError("sRGB ICC profile not found")


def page_image(doc, page):
    """Return a RGB PIL image of the page scan (or a 300 dpi render)."""
    imgs = page.get_images(full=True)
    if len(imgs) == 1:
        pix = pymupdf.Pixmap(doc, imgs[0][0])
        if pix.colorspace is None or pix.n != 3 or pix.alpha:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    pix = page.get_pixmap(dpi=300, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def segment(img):
    """Split a page into background, foreground and a 1-bit ink mask."""
    gray = img.convert("L")
    local = gray.filter(ImageFilter.BoxBlur(12))
    g = np.asarray(gray).astype(np.int16)
    lm = np.asarray(local).astype(np.int16)
    mask = g < (lm - 10)
    mimg = Image.fromarray((mask.astype(np.uint8) * 255), mode="L")
    mimg = mimg.filter(ImageFilter.MedianFilter(3))
    mimg = mimg.filter(ImageFilter.MaxFilter(3))
    mask_arr = np.asarray(mimg) > 127

    bg_blur = img.filter(ImageFilter.GaussianBlur(radius=5))
    bg = np.asarray(img).copy()
    bg[mask_arr] = np.asarray(bg_blur)[mask_arr]
    return Image.fromarray(bg), img, mimg


def jpeg_bytes(im, quality):
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def mask_png_bytes(mask_l):
    bw = mask_l.point(lambda p: 255 if p > 127 else 0).convert("1")
    buf = io.BytesIO()
    bw.save(buf, format="PNG")
    return buf.getvalue()


def dokumento_havas_bildojn(vojo):
    doc = pymupdf.open(vojo)
    try:
        return any(page.get_images() for page in doc)
    finally:
        doc.close()


def konstrui_mrc(enigo, eligo, bg_down=2):
    src = pymupdf.open(enigo)
    out = pymupdf.open()
    if not os.path.isfile(FONTFILE):
        raise RuntimeError("DejaVuSans.ttf not found")
    try:
        for page in src:
            img = page_image(src, page)
            bg, fg, mask = segment(img)
            if bg_down > 1:
                bg = bg.resize(
                    (max(1, bg.width // bg_down), max(1, bg.height // bg_down)),
                    Image.Resampling.BOX,
                )
            new = out.new_page(width=page.rect.width, height=page.rect.height)
            new.insert_image(new.rect, stream=jpeg_bytes(bg, 35))
            new.insert_image(
                new.rect, stream=jpeg_bytes(fg, 42), mask=mask_png_bytes(mask)
            )
            new.insert_font(fontname="DejaVu", fontfile=FONTFILE)
            # Copy OCR lines (keeps spaces) as invisible Unicode text.
            for block in page.get_text("dict").get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    text = "".join(span.get("text", "") for span in line.get("spans", []))
                    if not text.strip():
                        continue
                    x0, y0, x1, y1 = line["bbox"]
                    size = max(4.0, (y1 - y0) * 0.92)
                    try:
                        width = pymupdf.get_text_length(
                            text, fontname="DejaVu", fontsize=size
                        )
                    except Exception:
                        width = 0
                    if width > 0 and (x1 - x0) > 0 and width > (x1 - x0):
                        size = max(3.0, size * (x1 - x0) / width)
                    baseline = y1 - 0.12 * (y1 - y0)
                    new.insert_text(
                        (x0, baseline),
                        text,
                        fontsize=size,
                        fontname="DejaVu",
                        render_mode=3,
                    )
        out.save(eligo, deflate=True, garbage=4)
    finally:
        out.close()
        src.close()


def stampi_pdfa(vojo):
    """Add PDF/A-2u structures without rewriting page content or fonts."""
    icc = open(_icc_path(), "rb").read()
    pdf = pikepdf.open(vojo, allow_overwriting_input=True)
    try:
        for obj in pdf.objects:
            try:
                if (isinstance(obj, pikepdf.Dictionary)
                        and obj.get("/Subtype") == Name.CIDFontType2
                        and "/CIDToGIDMap" not in obj):
                    obj.CIDToGIDMap = Name.Identity
            except Exception:
                continue
        icc_stream = Stream(pdf, icc)
        icc_stream.N = 3
        icc_stream.Alternate = Name.DeviceRGB
        pdf.Root.OutputIntents = Array([
            Dictionary(
                Type=Name.OutputIntent,
                S=Name.GTS_PDFA1,
                OutputConditionIdentifier="sRGB",
                Info="sRGB IEC61966-2.1",
                DestOutputProfile=icc_stream,
            )
        ])
        for page in pdf.pages:
            page.obj.Group = Dictionary(S=Name.Transparency, CS=Name.DeviceRGB)
            xobjects = page.obj.get("/Resources", {}).get("/XObject", {})
            for xo in xobjects.values():
                smask = xo.get("/SMask") if hasattr(xo, "get") else None
                # DeviceGray 1-bit masks are more portable than ICCBased gray.
                if smask is not None:
                    smask.ColorSpace = Name.DeviceGray
                    if "/Decode" in smask:
                        del smask.Decode
        xmp = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/">
   <pdfaid:part>2</pdfaid:part>
   <pdfaid:conformance>U</pdfaid:conformance>
  </rdf:Description>
  <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">
   <dc:format>application/pdf</dc:format>
  </rdf:Description>
  <rdf:Description rdf:about="" xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
   <pdf:Producer>Tekstrekonilo MRC</pdf:Producer>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""
        meta = Stream(pdf, xmp.encode("utf-8"))
        meta.Type = Name.Metadata
        meta.Subtype = Name.XML
        pdf.Root.Metadata = meta
        if "/ID" not in pdf.trailer:
            pdf.trailer.ID = Array([
                pikepdf.String(os.urandom(16)),
                pikepdf.String(os.urandom(16)),
            ])
        pdf.save(vojo)
    finally:
        pdf.close()


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: mrc_pdfa.py input.pdf output.pdf")
    enigo, eligo = sys.argv[1], sys.argv[2]
    if not dokumento_havas_bildojn(enigo):
        sys.exit("no raster images: MRC skipped")
    konstrui_mrc(enigo, eligo)
    stampi_pdfa(eligo)


if __name__ == "__main__":
    main()

"""Where each part name is printed in a board's schematic PDF, so the viewer can open the
schematic at a part. Only text PDFs can be searched (an export from a CAD program); a scan
or a picture has no text, and then the index is simply empty."""
import re

# Words that look like a part name: letters then a number, maybe a gate letter (U12, R3, CN1, IC5A, U12.1).
REF = re.compile(r"[A-Za-z][A-Za-z_]{0,5}\d{1,5}(?:[A-Za-z]|[.\-/]\d{1,2})?")
MAX_HITS = 64           # per name: the pins of a power symbol named like a part are not wanted anyway


def build(pdf_path):
    """{"pages": [[w, h], ...], "refs": {"U12": [[page, x0, y0, x1, y1], ...]}}, all in PDF points
    with the origin at the bottom left of the page's media box, as the PDF has them."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    pdf = pdfium.PdfDocument(str(pdf_path))
    pages, refs = [], {}
    try:
        for pno in range(len(pdf)):
            page = pdf[pno]
            pages.append([round(page.get_width(), 1), round(page.get_height(), 1)])
            tp = page.get_textpage()
            word, box = [], None

            def flush():
                text = "".join(word)
                if box and REF.fullmatch(text):
                    hits = refs.setdefault(text, [])
                    if len(hits) < MAX_HITS:
                        hits.append([pno] + [round(v, 1) for v in box])

            for i in range(tp.count_chars()):
                ch = chr(raw.FPDFText_GetUnicode(tp.raw, i) or 32)
                if ch.isspace() or ch == "\0":
                    flush(); word, box = [], None
                    continue
                l, b, r, t = tp.get_charbox(i)
                if box and not _touches(box, (l, b, r, t)):     # a new word with no space between
                    flush(); word, box = [], None
                word.append(ch)
                box = (l, b, r, t) if box is None else (min(box[0], l), min(box[1], b), max(box[2], r), max(box[3], t))
            flush()
            tp.close(); page.close()
    finally:
        pdf.close()
    return {"pages": pages, "refs": refs}


def _touches(a, b):
    """Two character boxes close enough to be letters of one word (also for turned text)."""
    gap = max(a[3] - a[1], a[2] - a[0], b[3] - b[1], b[2] - b[0]) * 0.6
    return b[0] <= a[2] + gap and a[0] <= b[2] + gap and b[1] <= a[3] + gap and a[1] <= b[3] + gap


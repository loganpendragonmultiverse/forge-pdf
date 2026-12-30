"""Local, read-only comparison of a source PDF with a candidate export."""

from __future__ import annotations

import base64
from html import escape
import io
from pathlib import Path

from PIL import ImageChops

from .document import Document, read_pdf


def _tile(doc: Document, index: int):
    width, height = doc.size(index)
    if min(width, height) <= 0 or max(width, height) > 14400:
        raise ValueError("Page geometry exceeds proof limits.")
    image = doc.render(index, scale=min(1.5, 360 / width, 460 / height))
    try:
        return image.convert("RGB")
    finally:
        image.close()


def _picture(image, label):
    output = io.BytesIO()
    image.save(output, format="PNG")
    data = base64.b64encode(output.getvalue()).decode("ascii")
    return f'<figure><img src="data:image/png;base64,{data}" alt="{label}"><figcaption>{label}</figcaption></figure>'


def _bounds(page):
    return tuple(round(float(v), 2) for v in page.cropbox)


def _changed_edges(a, b):
    if a.size != b.size:
        return False
    with ImageChops.difference(a, b) as difference:
        w, h = a.size
        pad = max(1, min(w, h) // 20)
        for box in ((0, 0, w, pad), (0, h - pad, w, h), (0, 0, pad, h), (w - pad, 0, w, h)):
            with difference.crop(box) as strip:
                if max(hi for _, hi in strip.getextrema()) > 60:
                    return True
    return False


def proof(source: Document, result: Document, target: Path, scores=None):
    """Create a self-contained report. Thumbnails may contain private data."""
    if target.suffix.lower() != ".html":
        raise ValueError("Choose a new HTML file for the proof.")
    if max(source.count, result.count) > 100:
        raise ValueError("Review up to 100 pages at a time.")
    left, right = read_pdf(source.data), read_pdf(result.data)
    missing = set(left.get_fields() or {}) - set(right.get_fields() or {})
    notes = []
    if missing:
        notes.append(f"{len(missing)} missing form fields")
    if source.count != result.count:
        notes.append(f"Page count changed from {source.count} to {result.count}")
    rows = []
    for i in range(min(source.count, result.count)):
        before, after = left.pages[i], right.pages[i]
        old = before.extract_text().strip()
        new = after.extract_text().strip()
        flags = []
        if before.rotation != after.rotation:
            flags.append(f"Rotation changed to {after.rotation}°")
        elif after.rotation:
            flags.append(f"Rotated {after.rotation}°")
        if _bounds(before) != _bounds(after):
            flags.append("Crop changed • inspect for clipping")
        if tuple(before.mediabox) != tuple(after.mediabox):
            flags.append("Page size changed")
        if not new:
            flags.append("No searchable text")
        elif old and old != new:
            flags.append("Existing text changed")
        score = (scores or {}).get(str(i))
        summary = (
            "Existing text retained" if old and old == new else f"{len(new)} searchable characters"
        )
        if score is not None:
            summary += f" · OCR confidence {score:.0f}%"
            if score < 75:
                flags.append("Low confidence")
        with _tile(source, i) as a, _tile(result, i) as b:
            if all(low > 247 for low, _ in b.getextrema()):
                flags.append("Possibly blank")
            if _changed_edges(a, b):
                flags.append("Edge content changed • inspect margins")
            pictures = _picture(a, "Original") + _picture(b, "Export")
        heading = " · ".join(flags) or "No warning detected"
        rows.append(
            f"<section><h2>Page {i + 1} · {escape(heading)}</h2><p>{escape(summary)}</p><div>{pictures}</div></section>"
        )
    with target.open("x", encoding="utf-8") as out:
        out.write("""<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Forge PDF review</title>
<style>body{font:16px/1.45 system-ui;max-width:850px;margin:auto;padding:20px;color:#17323e;background:#f4f6f9}
section{padding:18px;margin:18px 0;background:white;break-inside:avoid}div{display:flex;gap:1em}
figure{flex:1;min-width:0;margin:0;text-align:center}img{max-width:100%;border:1px solid #bbcbd5}h2{font-size:18px}</style>
<h1>Private export review</h1><p>Compare by page position. These thumbnails contain document content.
Edge changes and blank pages are estimates. Review the original at full size before sharing.</p>""")
        out.write("<strong>" + escape(" · ".join(notes)) + "</strong>" + "".join(rows) + "</html>")


def retry_source(source, selected, degrees, previous=None):
    """Reuse completed pages from our last export, resetting selected pages to the original."""
    from pypdf.generic import NameObject
    from .document import serialize

    if (
        not selected
        or len(set(selected)) != len(selected)
        or len(selected) > 20
        or min(selected) < 0
        or max(selected) >= source.count
    ):
        raise ValueError("Choose 1 to 20 distinct valid pages.")
    if degrees not in (0, 90, 180, 270):
        raise ValueError("Rotation must be 0, 90, 180 or 270 degrees clockwise.")
    if source.count > 100:
        raise ValueError("Choose a document with at most 100 pages.")
    writer = source.writer()
    if previous:
        if previous.count != source.count:
            raise ValueError("Checkpoint page count changed.")
        old = read_pdf(previous.data)
        for i, page in enumerate(writer.pages):
            if i in selected:
                continue
            checkpoint = old.pages[i]
            for key in ("/Contents", "/Resources", "/Rotate"):
                if key in checkpoint:
                    page[NameObject(key)] = checkpoint.raw_get(key).clone(writer)
                else:
                    page.pop(key, None)
    if degrees:
        for index in selected:
            if not writer.pages[index].extract_text().strip():
                writer.pages[index].rotate(degrees)
    result = Document(serialize(writer))
    result.sources.update(source.sources)
    result.source_identities.update(source.source_identities)
    if previous:
        result.sources.update(previous.sources)
        result.source_identities.update(previous.source_identities)
    return result


def word_score(path):
    """Read only word confidence and retain no OCR text."""
    if not path.is_file() or path.stat().st_size > 4_000_000:
        return None
    values = []
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            fields = line.split("\t", 11)
            if len(fields) == 12 and fields[0] == "5":
                try:
                    value = float(fields[10])
                except ValueError:
                    continue
                if 0 <= value <= 100:
                    values.append(value)
    return round(sum(values) / len(values), 1) if values else None

from pathlib import Path
import pytest
from forge_pdf.document import Document, read_pdf
from forge_pdf.proof import proof, retry_source, word_score


def test_proof(tmp_path: Path):
    doc = Document.blank(2, "A4", False)
    changed = retry_source(doc, [0], 90)
    path = tmp_path / "proof.html"
    proof(doc, changed, path, {"0": 43})
    html = path.read_text()
    assert "Possibly blank" in html and "No searchable text" in html
    assert "Low confidence" in html and "Rotation changed" in html
    assert html.count("data:image/png;base64,") == 4
    with pytest.raises(FileExistsError):
        proof(doc, changed, path)


def test_checkpoint():
    doc = Document.blank(3, "A4", False)
    prior = retry_source(doc, [0, 1], 90)
    out = retry_source(doc, [1], 180, prior)
    assert [p.rotation for p in read_pdf(out.data).pages] == [90, 180, 0]
    assert [p.rotation for p in read_pdf(prior.data).pages] == [90, 90, 0]
    assert [p.rotation for p in read_pdf(doc.data).pages] == [0, 0, 0]
    for pages in ([], [-1], [0, 0], [3]):
        with pytest.raises(ValueError):
            retry_source(doc, pages, 90)


def test_scores(tmp_path):
    tsv = tmp_path / "page.tsv"
    assert word_score(tsv) is None
    tsv.write_text("".join("5\t" + "0\t" * 9 + f"{value}\tword\n" for value in ("bad", -1, 95, 60)))
    assert word_score(tsv) == 77.5


def test_scan_retry_through_worker_inputs(tmp_path, monkeypatch):
    import io
    import sys
    import subprocess
    from PIL import Image
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import ImageReader

    scan = io.BytesIO()
    c = Canvas(scan, pagesize=(240, 120))
    for _ in range(3):
        c.drawImage(ImageReader(Image.new("RGB", (240, 120), "gray")), 0, 0, width=240, height=120)
        c.showPage()
    c.save()
    source = Document(scan.getvalue())
    engine = tmp_path / ("tesseract.exe" if sys.platform == "win32" else "tesseract")
    engine.touch()
    (tmp_path / "tessdata").mkdir()
    for lang in ("eng", "deu"):
        (tmp_path / "tessdata" / (lang + ".traineddata")).touch()
    calls = []

    class Engine:
        def __init__(self, args, **kwargs):
            calls.append(args[4])
            with Image.open(args[1]) as image:
                size = (image.width / 2, image.height / 2)
            out = Path(args[2])
            layer = Canvas(str(out.with_suffix(".pdf")), pagesize=size)
            obj = layer.beginText(20, 30)
            obj.setTextRenderMode(3)
            obj.textLine(args[4])
            layer.drawText(obj)
            layer.save()
            out.with_suffix(".tsv").write_text("5\t" + "0\t" * 9 + "74\tword\n")
            self.returncode = 0

        def communicate(self, timeout):
            return b"", b""

    monkeypatch.setattr(subprocess, "Popen", Engine)
    first = tmp_path / "first.pdf"
    scores = {}
    source.export_searchable_layer_copy(
        first, ocr_dir=tmp_path, selected=[0, 1, 2], mixed=True, ocr_scores=scores
    )
    assert scores == {"0": 74, "1": 74, "2": 74}
    first_data = first.read_bytes()
    retry = retry_source(source, [1], 90, Document.open(first))
    second = tmp_path / "second.pdf"
    retry.export_searchable_layer_copy(
        second, ocr_dir=tmp_path, selected=[1], mixed=True, language="deu"
    )
    assert calls == ["eng", "eng", "eng", "deu"]
    assert [p.extract_text().strip() for p in read_pdf(second.read_bytes()).pages] == [
        "eng",
        "deu",
        "eng",
    ]
    assert first.read_bytes() == first_data

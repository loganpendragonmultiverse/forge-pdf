import pytest
from PIL import ImageChops
from forge_pdf.document import Document
from test_document import fixture_pdf


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_cropped_copy_survives_reopen(tmp_path, rotation):
    from pypdf import PdfWriter
    from forge_pdf.document import serialize
    import io

    writer = PdfWriter(clone_from=io.BytesIO(fixture_pdf(1)))
    writer.pages[0].rotate(rotation)
    doc = Document(serialize(writer))
    doc.crop_pages([0], (14, 23, 35, 19), margins=True)
    expected = doc.render(0)
    out = tmp_path / "review.pdf"
    doc.save_copy(out)
    recovered = Document.open(out)
    assert recovered.page_text(0) == doc.page_text(0)
    assert recovered.render(0).size == expected.size
    assert ImageChops.difference(expected, recovered.render(0)).getbbox() is None

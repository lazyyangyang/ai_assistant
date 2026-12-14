import pytest
from docx import Document

from app.config import AttachmentLimits
from app.services.attachments.parsers import ParseFailure, parse_document


def pdf_fixture(path, pages, rotate=0, password=None):
    trailer = b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(pages), b" ".join(
            f"{4 + 2*i} 0 R".encode() for i in range(len(pages)))),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, value in enumerate(pages):
        stream = b"BT /F1 12 Tf 10 50 Td (" + value + b") Tj ET"
        if password is not None:
            from hashlib import md5
            from pdfminer.arcfour import Arcfour
            from pdfminer.pdfdocument import PDFStandardSecurityHandler
            pad = PDFStandardSecurityHandler.PASSWORD_PADDING
            owner = Arcfour(md5((b"owner"+pad)[:32]).digest()[:5]).encrypt((password+pad)[:32])
            file_id = bytes(range(16))
            key = md5((password+pad)[:32]+owner+(-4).to_bytes(4, "little", signed=True)+file_id).digest()[:5]
            user = Arcfour(key).encrypt(pad)
            objkey = md5(key + (5+2*i).to_bytes(3, "little") + bytes(2)).digest()[:10]
            stream = Arcfour(objkey).encrypt(stream)
        objects.extend([f"<< /Type /Page /Rotate {rotate} ".encode() + b"/Parent 2 0 R /MediaBox [0 0 100 100] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (5+2*i),
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"])
    if password is not None:
        trailer = f"/Encrypt {len(objects)+1} 0 R /ID [<{file_id.hex()}><{file_id.hex()}>]".encode()
        objects.append(f"<< /Filter /Standard /V 1 /R 2 /O <{owner.hex()}> /U <{user.hex()}> /P -4 >>".encode())
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{n} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Root 1 0 R /Size {len(objects)+1} {trailer.decode()} >>\nstartxref\n{xref}\n%%EOF".encode())
    path.write_bytes(data)


def test_pdf_sources_and_blank_pages(tmp_path):
    path = tmp_path / "original"
    pdf_fixture(path, [b"first", b"", b"last"])
    result = parse_document(path, ".pdf", AttachmentLimits())
    assert result["status"] == "partial"
    assert [(s["page"], s["text"]) for s in result["segments"]] == [(1, "first"), (3, "last")]
    assert any("第 2 页" in w for w in result["warnings"])
    result = parse_document(path, ".pdf", AttachmentLimits(pdf_pages=1))
    assert result["status"] == "partial" and result["coverage"]["inspected_pages"] == 1
    pdf_fixture(path, [b""])
    assert parse_document(path, ".pdf", AttachmentLimits())["status"] == "needs_ocr"


def test_docx_order_coverage_and_limits(tmp_path):
    doc = Document()
    doc.add_paragraph("首段")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "技能"
    table.cell(0, 1).text = "Python"
    doc.add_paragraph("末段")
    doc.sections[0].header.paragraphs[0].text = "页眉"
    path = tmp_path / "original"
    doc.save(path)
    result = parse_document(path, ".docx", AttachmentLimits())
    assert [s["text"] for s in result["segments"]] == ["首段", "技能\tPython", "末段"]
    assert result["status"] == "partial" and "页眉" in result["warnings"][0]
    for limits in [AttachmentLimits(docx_entries=1), AttachmentLimits(docx_entry_bytes=20),
                   AttachmentLimits(docx_expanded_bytes=100)]:
        with pytest.raises(ParseFailure, match="解压规模"):
            parse_document(path, ".docx", limits)


def test_text_preserves_content_and_reports_cap(tmp_path):
    path = tmp_path / "original"
    text = " 简历😀\r\n**经验**\n"
    path.write_bytes(text.encode("utf-8-sig"))
    result = parse_document(path, ".md", AttachmentLimits())
    assert result["status"] == "ready" and result["segments"][0]["text"] == text
    result = parse_document(path, ".txt", AttachmentLimits(text_characters=3))
    assert result["status"] == "partial" and result["segments"][0]["text"] == text[:3]


@pytest.mark.parametrize("ext,data", [(".txt", b"ab\xff"), (".txt", b"PK\x03\x04"),
    (".md", b"a\x00b"), (".pdf", b"%PDF-1.5 garbage"), (".docx", b"PK\x03\x04bad")])
def test_reject_invalid_content(tmp_path, ext, data):
    path = tmp_path / "original"
    path.write_bytes(data)
    with pytest.raises(ParseFailure):
        parse_document(path, ext, AttachmentLimits())

def test_docx_textbox_and_image_warn_without_reordering_body(tmp_path):
    from io import BytesIO
    from docx.oxml import parse_xml
    from PIL import Image

    doc = Document()
    doc.add_paragraph("first")
    picture = BytesIO()
    Image.new("RGB", (2, 2)).save(picture, format="PNG")
    doc.add_picture(picture)
    para = doc.add_paragraph()
    para._p.append(parse_xml('<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:v="urn:schemas-microsoft-com:vml"><w:pict><v:shape><v:textbox><w:txbxContent>'
        '<w:p><w:r><w:t>textbox</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r>'))
    doc.add_paragraph("last")
    path = tmp_path / "sample.docx"
    doc.save(path)
    result = parse_document(path, ".docx", AttachmentLimits())
    assert result["status"] == "partial" and any("文本框" in w for w in result["warnings"])
    assert [s["text"] for s in result["segments"] if s["text"].strip()] == ["first", "last"]

def test_encrypted_and_rotated_pdf(tmp_path):
    import pdfplumber

    path = tmp_path / "protected.pdf"
    pdf_fixture(path, [b"secret"], password=b"test")
    with pdfplumber.open(path, password="test") as document:
        assert document.pages[0].extract_text() == "secret"
    with pytest.raises(ParseFailure, match="加密"):
        parse_document(path, ".pdf", AttachmentLimits())
    pdf_fixture(path, [b"A", b"B"], rotate=90)
    result = parse_document(path, ".pdf", AttachmentLimits())
    assert [(s["page"], s["text"]) for s in result["segments"]] == [(1, "A"), (2, "B")]

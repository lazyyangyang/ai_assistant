"""Extract bounded, source-labelled text inside the isolated attachment process."""
from pathlib import Path
from zipfile import ZipFile

import pdfplumber
from docx import Document
from docx.table import Table
from pdfminer.pdfdocument import PDFPasswordIncorrect


class ParseFailure(ValueError):
    pass


class Result:
    def __init__(self, limit):
        self.limit = limit
        self.characters = 0
        self.segments = []
        self.warnings = []
        self.coverage = {}

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def add(self, text, section, page=None):
        remaining = self.limit - self.characters
        if len(text) >= remaining:
            self.warn("提取字符数达到上限")
        text = text[:remaining]
        for start in range(0, len(text), 16384):
            if len(self.segments) >= 4096:
                self.warn("片段数量达到上限")
                return False
            part = text[start:start + 16384]
            self.segments.append(dict(text=part, section=section, page=page))
            self.characters += len(part)
        return self.characters < self.limit


def read_pdf(path, limits, result):
    with pdfplumber.open(path) as pdf:
        if pdf.doc.encryption:
            raise ParseFailure("加密 PDF 暂不支持")
        pages = pdf.pages
        result.coverage.update(pages=len(pages), inspected_pages=0)
        if len(pages) >= limits.pdf_pages:
            result.warn("PDF 页数达到上限")
        blank = 0
        for number, page in enumerate(pages[:limits.pdf_pages], 1):
            result.coverage["inspected_pages"] += 1
            try:
                text = page.extract_text() or ""
                if page.images:
                    result.warn(f"第 {number} 页含图片，未识别图片内容")
            except (MemoryError, OSError):
                raise
            except Exception:
                result.warn(f"第 {number} 页解析失败")
                continue
            finally:
                page.close()
            if not text.strip():
                result.warn(f"第 {number} 页未提取到文字，可能需要 OCR")
                blank += 1
            elif not result.add(text, f"第 {number} 页", number):
                break
        return blank > 0 and blank == result.coverage["inspected_pages"]


def read_docx(path, limits, result):
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if (len(entries) > limits.docx_entries or
                sum(e.file_size for e in entries) > limits.docx_expanded_bytes or
                any(e.file_size > limits.docx_entry_bytes for e in entries)):
            raise ParseFailure("DOCX 解压规模超过限制")
        names = archive.namelist()
        if "word/document.xml" not in names or len(set(names)) != len(names):
            raise ParseFailure("DOCX 文件结构无效")
        if any(n.startswith(("word/header", "word/footer", "word/footnotes", "word/endnotes")) for n in names):
            result.warn("页眉、页脚或注释正文未纳入提取")
    doc = Document(path)
    body = doc.element.body
    if body.xpath(".//w:drawing | .//w:pict | .//w:txbxContent | .//w:object"):
        result.warn("图片、文本框或嵌入对象未纳入提取")
    if body.xpath("./*[not(self::w:p or self::w:tbl or self::w:sectPr)] | .//w:sdt | .//w:ins | .//w:del"):
        result.warn("存在未提取的文档结构或修订内容")
    for i, block in enumerate(doc.iter_inner_content(), 1):
        if isinstance(block, Table):
            if block._tbl.xpath(".//w:tc/w:tbl"):
                result.warn("嵌套表格未纳入提取")
            for j, row in enumerate(block.rows, 1):
                if not result.add("\t".join(cell.text for cell in row.cells), f"正文块 {i} 表格行 {j}"):
                    return
        elif not result.add(block.text, f"正文块 {i}"):
            return


def parse_document(path: Path, extension: str, limits):
    result = Result(limits.text_characters)
    needs_ocr = False
    with path.open("rb") as stream:
        signature = stream.read(8)
    try:
        if extension in (".txt", ".md"):
            if signature.startswith((b"%PDF-", b"PK\x03\x04", b"\x7fELF", b"\xd0\xcf\x11\xe0")):
                raise ParseFailure("文件内容与文本格式不符")
            with path.open(encoding="utf-8-sig", newline="") as stream:
                while block := stream.read(16384):
                    if any(ord(c) < 32 and c not in "\t\r\n\f" for c in block):
                        raise ParseFailure("文本含二进制控制字符")
                    if not result.add(block, f"字符 {result.characters + 1} 起"):
                        break
        elif extension == ".pdf" and signature.startswith(b"%PDF-"):
            needs_ocr = read_pdf(path, limits, result)
        elif extension == ".docx" and signature.startswith(b"PK\x03\x04"):
            read_docx(path, limits, result)
        else:
            raise ParseFailure("文件内容与支持的格式不符")
    except UnicodeDecodeError as exc:
        raise ParseFailure("文本不是有效的 UTF-8 编码") from exc
    except PDFPasswordIncorrect as exc:
        raise ParseFailure("加密 PDF 暂不支持") from exc
    except (MemoryError, OSError, ParseFailure):
        raise
    except Exception as exc:
        if isinstance(exc.__context__, PDFPasswordIncorrect):
            raise ParseFailure("加密 PDF 暂不支持") from exc
        raise ParseFailure("文件结构损坏，无法解析") from exc
    if needs_ocr:
        status = "needs_ocr"
    elif not any(s["text"].strip() for s in result.segments):
        raise ParseFailure("未提取到可用文字" + ("；" + result.warnings[0] if result.warnings else ""))
    else:
        status = "partial" if result.warnings else "ready"
    result.coverage["characters"] = result.characters
    return dict(status=status, segments=result.segments, warnings=result.warnings, coverage=result.coverage)

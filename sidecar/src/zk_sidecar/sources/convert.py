"""Turn an original file into Markdown text for search, summaries and GraphRAG.

Choices from the Phase 0 spike (spike/REPORT.md):
- PDFs: pypdfium2 (Google's PDFium, Apache/BSD). MarkItDown's pdfminer glued words together in
  16 of 19 papers. PyMuPDF was used first but is AGPL. PDFium matched its words to within 0.3%
  on 20 arXiv papers, and rejoins words split across lines.
- PDF pages with no text layer: RapidOCR. "Print to PDF" files draw letters as shapes.
- Web pages: trafilatura keeps the article and drops menus, shop links and footers.
- Word, Excel, PowerPoint and EPUB: MarkItDown.
"""
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

#: File types a source can be, by extension. The value is the source kind.
KINDS = {
    '.pdf': 'pdf',
    '.docx': 'docx',
    '.xlsx': 'xlsx',
    '.pptx': 'pptx',
    '.epub': 'epub',
    '.html': 'html',
    '.htm': 'html',
    '.md': 'text',
    '.txt': 'text',
}

#: A page with fewer words than this in its text layer gets OCR.
OCR_BELOW_WORDS = 20


@dataclass
class Converted:
    text: str
    title: str
    method: str


def kind_of(name: str) -> str | None:
    return KINDS.get(Path(name).suffix.lower())


@cache
def _ocr():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


# PDFium marks a word split across a line break with U+FFFE. Rejoin it ("Fig-ure" → "Figure"),
# but keep a real hyphen when either side isn't a lowercase letter ("LLM-based", "Jean-Baptiste").
_SPLIT = re.compile(r'(?<=[a-z])\ufffe\s*(?=[a-z])')


def clean_pdf_text(text: str) -> str:
    text = _SPLIT.sub('', text.replace('\r\n', '\n').replace('\r', '\n'))
    return re.sub(r'\ufffe\s*', '-', text).replace('\x00', '')


def pdf_pages(path: Path, first: int = 1, last: int | None = None) -> tuple[list[str], int]:
    """The text of pages first to last (1-based, inclusive), and how many needed OCR."""
    import pypdfium2 as pdfium

    pages, ocr_pages = [], 0
    doc = pdfium.PdfDocument(path)
    try:
        last = len(doc) if last is None else min(last, len(doc))
        for i in range(max(first, 1) - 1, last):
            page = doc[i]
            tp = page.get_textpage()
            text = clean_pdf_text(tp.get_text_range())
            tp.close()
            if len(text.split()) < OCR_BELOW_WORDS:
                # 200 dpi, as BGR pixels: the layout RapidOCR (OpenCV) expects.
                image = page.render(scale=200 / 72).to_numpy()
                result, _ = _ocr()(image)
                ocr_text = '\n'.join(r[1] for r in (result or []))
                if len(ocr_text.split()) > len(text.split()):
                    text, ocr_pages = ocr_text, ocr_pages + 1
            pages.append(text.strip())
    finally:
        doc.close()
    return pages, ocr_pages


def ocr_method(ocr_pages: int) -> str:
    return f'pdfium+ocr ({ocr_pages} {"page" if ocr_pages == 1 else "pages"})' if ocr_pages else 'pdfium'


def _pdf(path: Path) -> Converted:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(path)
    try:
        title = (doc.get_metadata_dict() or {}).get('Title') or ''
    finally:
        doc.close()
    pages, ocr_pages = pdf_pages(path)
    return Converted('\n\n'.join(p for p in pages if p), title.strip(), ocr_method(ocr_pages))


def _html(path: Path) -> Converted:
    import trafilatura

    html = path.read_text(errors='replace')
    text = trafilatura.extract(html, output_format='markdown', include_tables=True, include_links=False) or ''
    meta = trafilatura.extract_metadata(html)
    return Converted(text, (meta.title if meta and meta.title else '').strip(), 'trafilatura')


def _office(path: Path) -> Converted:
    from markitdown import MarkItDown

    result = MarkItDown().convert(str(path))
    return Converted(result.text_content or '', (result.title or '').strip(), 'markitdown')


def convert(path: Path) -> Converted:
    kind = kind_of(path.name)
    if kind == 'pdf':
        return _pdf(path)
    if kind == 'html':
        return _html(path)
    if kind in ('docx', 'xlsx', 'pptx', 'epub'):
        return _office(path)
    if kind == 'text':
        return Converted(path.read_text(errors='replace'), '', 'plain')
    raise ValueError(f'unsupported file type: {path.suffix or path.name}')

"""Small real files for the converters, made in code so nothing binary lives in the repo."""
import zipfile
from pathlib import Path

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


def pdf(path: Path, text: str) -> Path:
    """Made with reportlab (BSD). Long text wraps onto lines."""
    c = canvas.Canvas(str(path))
    t = c.beginText(50, 790)
    t.setFont('Helvetica', 12)
    line = ''
    for word in text.split():
        if len(line) + len(word) > 80:
            t.textLine(line)
            line = ''
        line = f'{line} {word}'.strip()
    t.textLine(line)
    c.drawText(t)
    c.save()
    return path


def scanned_pdf(path: Path, text: str) -> Path:
    """A PDF whose only page is a picture of text, as "Print to PDF" and scanners make."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new('RGB', (1250, 420), 'white')
    ImageDraw.Draw(img).text((60, 160), text, fill='black', font=ImageFont.load_default(size=56))
    c = canvas.Canvas(str(path), pagesize=(600, 200))
    c.drawImage(ImageReader(img), 0, 0, width=600, height=200)
    c.save()
    return path


def docx(path: Path, heading: str, para: str) -> Path:
    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    body = (f'<w:document xmlns:w="{ns}"><w:body>'
            f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>{heading}</w:t></w:r></w:p>'
            f'<w:p><w:r><w:t>{para}</w:t></w:r></w:p></w:body></w:document>')
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('[Content_Types].xml',
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '</Types>')
        z.writestr('_rels/.rels',
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   '</Relationships>')
        z.writestr('word/document.xml', body)
    return path


def xlsx(path: Path, rows: list[list]) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    wb.save(path)
    return path


def page(title: str, text: str) -> str:
    return (f'<html><head><title>{title}</title></head><body>'
            f'<nav>Home | Shop | Basket</nav><article><h1>{title}</h1><p>{text}</p></article>'
            f'<footer>Copyright</footer></body></html>')


def book_pdf(path: Path, chapters: list[tuple[str, list[str]]]) -> Path:
    """A PDF with one bookmark per chapter (level 0) and per page after the first (level 1).

    chapters: (title, the text of each of its pages).
    """
    c = canvas.Canvas(str(path))
    for ci, (title, pages) in enumerate(chapters):
        for pi, text in enumerate(pages):
            key = f'c{ci}p{pi}'
            c.bookmarkPage(key)
            if pi == 0:
                c.addOutlineEntry(title, key, level=0)
            else:
                c.addOutlineEntry(f'{title}, part {pi + 1}', key, level=1)
            c.setFont('Helvetica', 12)
            c.drawString(50, 790, text)
            c.showPage()
    c.save()
    return path


def epub(path: Path, title: str, author: str, chapters: list[tuple[str, list[tuple[str, str]]]],
         nav: bool = True) -> Path:
    """An EPUB with one file per chapter. Each chapter has sections, each with an id to link to.

    chapters: (title, [(section title, section text)]). nav=False gives an EPUB 2 book with only an NCX.
    """
    files, points, li = [], [], []
    for ci, (ctitle, sections) in enumerate(chapters, 1):
        name = f'ch{ci}.xhtml'
        body = [f'<h1 id="c{ci}">{ctitle}</h1>']
        sub_points, sub_li = [], []
        for si, (stitle, stext) in enumerate(sections, 1):
            body.append(f'<h2 id="c{ci}s{si}">{stitle}</h2><p>{stext}</p>')
            sub_points.append(f'<navPoint id="n{ci}_{si}"><navLabel><text>{stitle}</text></navLabel>'
                              f'<content src="text/{name}#c{ci}s{si}"/></navPoint>')
            sub_li.append(f'<li><a href="text/{name}#c{ci}s{si}">{stitle}</a></li>')
        files.append((name, '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                      f'<head><title>{ctitle}</title></head><body>{"".join(body)}</body></html>'))
        points.append(f'<navPoint id="n{ci}"><navLabel><text>{ctitle}</text></navLabel>'
                      f'<content src="text/{name}"/>{"".join(sub_points)}</navPoint>')
        li.append(f'<li><a href="text/{name}">{ctitle}</a><ol>{"".join(sub_li)}</ol></li>')
    manifest = ''.join(f'<item id="f{i}" href="text/{n}" media-type="application/xhtml+xml"/>' for i, (n, _) in enumerate(files))
    if nav:
        manifest += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    manifest += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    spine = ''.join(f'<itemref idref="f{i}"/>' for i in range(len(files)))
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f'<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator><dc:publisher>Test Press</dc:publisher>'
           '<dc:date>2021-05-01</dc:date><dc:identifier>urn:isbn:9780000000002</dc:identifier><dc:language>en</dc:language>'
           f'</metadata><manifest>{manifest}</manifest><spine toc="ncx">{spine}</spine></package>')
    ncx = ('<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
           f'<docTitle><text>{title}</text></docTitle><navMap>{"".join(points)}</navMap></ncx>')
    nav_doc = ('<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
               f'<body><nav epub:type="toc"><ol>{"".join(li)}</ol></nav></body></html>')
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml',
                   '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                   '</rootfiles></container>')
        z.writestr('OEBPS/content.opf', opf)
        z.writestr('OEBPS/toc.ncx', ncx)
        if nav:
            z.writestr('OEBPS/nav.xhtml', nav_doc)
        for name, html in files:
            z.writestr(f'OEBPS/text/{name}', html)
    return path

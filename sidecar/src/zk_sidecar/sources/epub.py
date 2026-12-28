"""EPUB books: their details, their table of contents, and the text of one chapter.

The table of contents comes from the book itself: the EPUB 3 nav document, else the EPUB 2 NCX.
Headings in the converted text aren't used, since books often mark code comments as headings.
XML is parsed with defusedxml, so a crafted book can't expand entities or reach files.
"""
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from defusedxml import ElementTree as ET

OPF = '{http://www.idpf.org/2007/opf}'
DC = '{http://purl.org/dc/elements/1.1/}'
NCX = '{http://www.daisy.org/z3986/2005/ncx/}'
XHTML = '{http://www.w3.org/1999/xhtml}'
OPS = '{http://www.idpf.org/2007/ops}'


@dataclass
class NavPoint:
    title: str
    level: int
    #: The spine file, relative to the zip root, and the anchor in it ('' for the file's start).
    file: str
    anchor: str


@dataclass
class Book:
    title: str = ''
    authors: list[str] = field(default_factory=list)
    publisher: str = ''
    year: str = ''
    isbn: str = ''
    #: Content files in reading order, relative to the zip root.
    spine: list[str] = field(default_factory=list)
    toc: list[NavPoint] = field(default_factory=list)


def _text(el) -> str:
    return re.sub(r'\s+', ' ', ''.join(el.itertext())).strip() if el is not None else ''


def _split(href: str, base: str) -> tuple[str, str]:
    path, _, anchor = unquote(href).partition('#')
    return posixpath.normpath(posixpath.join(base, path)) if path else '', anchor


def read(path: Path) -> Book:
    with zipfile.ZipFile(path) as z:
        container = ET.fromstring(z.read('META-INF/container.xml'))
        rootfile = next(e for e in container.iter() if e.tag.endswith('rootfile'))
        opf_path = rootfile.get('full-path', '')
        base = posixpath.dirname(opf_path)
        opf = ET.fromstring(z.read(opf_path))

        book = Book()
        meta = opf.find(f'{OPF}metadata')
        if meta is not None:
            book.title = _text(meta.find(f'{DC}title'))
            book.authors = [a for e in meta.findall(f'{DC}creator') if (a := _text(e))]
            book.publisher = _text(meta.find(f'{DC}publisher'))
            if m := re.match(r'\d{4}', _text(meta.find(f'{DC}date'))):
                book.year = m.group(0)
            for e in meta.findall(f'{DC}identifier'):
                digits = re.sub(r'[^0-9Xx]', '', _text(e))
                if len(digits) in (10, 13) and ('isbn' in _text(e).lower() or digits.startswith('97')):
                    book.isbn = digits
                    break

        items = {}
        nav_href = ncx_href = ''
        for item in opf.iter(f'{OPF}item'):
            items[item.get('id')] = item.get('href', '')
            if 'nav' in (item.get('properties') or '').split():
                nav_href = item.get('href', '')
            if item.get('media-type') == 'application/x-dtbncx+xml':
                ncx_href = item.get('href', '')
        spine = opf.find(f'{OPF}spine')
        if spine is not None:
            book.spine = [_split(items[i.get('idref')], base)[0] for i in spine.findall(f'{OPF}itemref')
                          if i.get('idref') in items and i.get('linear') != 'no']
            if not ncx_href and (toc_id := spine.get('toc')) in items:
                ncx_href = items[toc_id]

        if nav_href:
            book.toc = _nav(z, *_split(nav_href, base))
        if not book.toc and ncx_href:
            book.toc = _ncx(z, _split(ncx_href, base)[0])
        book.toc = [p for p in book.toc if p.file in book.spine]
    return book


def _nav(z: zipfile.ZipFile, nav_path: str, _anchor: str = '') -> list[NavPoint]:
    doc = ET.fromstring(z.read(nav_path))
    base = posixpath.dirname(nav_path)
    toc = next((n for n in doc.iter(f'{XHTML}nav') if n.get(f'{OPS}type') == 'toc'), None)
    if toc is None:
        return []
    out: list[NavPoint] = []

    def walk(ol, level: int):
        for li in ol.findall(f'{XHTML}li'):
            a = li.find(f'{XHTML}a')
            if a is not None and a.get('href'):
                out.append(NavPoint(_text(a), level, *_split(a.get('href'), base)))
            if (sub := li.find(f'{XHTML}ol')) is not None:
                walk(sub, level + 1)

    if (ol := toc.find(f'{XHTML}ol')) is not None:
        walk(ol, 1)
    return out


def _ncx(z: zipfile.ZipFile, ncx_path: str) -> list[NavPoint]:
    doc = ET.fromstring(z.read(ncx_path))
    base = posixpath.dirname(ncx_path)
    out: list[NavPoint] = []

    def walk(parent, level: int):
        for p in parent.findall(f'{NCX}navPoint'):
            content = p.find(f'{NCX}content')
            if content is not None and content.get('src'):
                out.append(NavPoint(_text(p.find(f'{NCX}navLabel')), level, *_split(content.get('src'), base)))
            walk(p, level + 1)

    if (nav_map := doc.find(f'{NCX}navMap')) is not None:
        walk(nav_map, 1)
    return out


def _cut(html: str, anchor: str) -> int:
    """Where the element with this id starts, or -1."""
    m = re.search(r'<[^>]*\bid\s*=\s*["\']' + re.escape(anchor) + r'["\']', html)
    return m.start() if m else -1


def section_html(path: Path, book: Book, index: int) -> str:
    """The HTML of one table-of-contents entry: from it up to the next entry at its level or above."""
    start = book.toc[index]
    stop = next((p for p in book.toc[index + 1:] if p.level <= start.level), None)
    first = book.spine.index(start.file)
    last = book.spine.index(stop.file) if stop else len(book.spine) - 1
    pieces: list[str] = []
    with zipfile.ZipFile(path) as z:
        for i in range(first, last + 1):
            html = z.read(book.spine[i]).decode('utf-8', errors='replace')
            body = re.search(r'<body[^>]*>(.*)</body>', html, re.S | re.I)
            lo, hi = (body.start(1), body.end(1)) if body else (0, len(html))
            if i == first and start.anchor and (at := _cut(html, start.anchor)) >= 0:
                lo = max(lo, at)
            if stop and i == last:
                if stop.anchor and (at := _cut(html, stop.anchor)) >= lo:
                    hi = min(hi, at)
                elif i != first:
                    break  # the next entry starts at the top of this file
            pieces.append(html[lo:hi])
    return f'<html><body>{"".join(pieces)}</body></html>'


def section_text(path: Path, book: Book, index: int) -> str:
    from markitdown.converters import HtmlConverter

    md = HtmlConverter().convert_string(section_html(path, book, index)).markdown or ''
    md = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', md)  # images point inside the zip
    md = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', md)  # links back to the book's own contents
    return re.sub(r'\n{3,}', '\n\n', md).strip()

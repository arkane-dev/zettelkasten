"""Parts of a work: chapters, page ranges and passages. Each part is its own node in the graph.

    Sources/<work>/parts/<part>/
      <Title>.md     the part's note: `type: part`, and `part_of` links back to the work's note
      content.md     the part's text, for search and the graph

The work keeps its own note, with its details and a list of its parts. `in_graph` on the work's
note says whether the whole work is a node too. Adding the first part turns it off, so the text
isn't in the graph twice. Software writes the frontmatter, the passage, the summary and the parts
list. Anything under ## Notes is yours.
"""
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from . import epub
from .store import (CONTENT, Source, SourceStore, ai_block, clean_title, join_frontmatter, note_name, slugify,
                    split_frontmatter)

PARTS = 'parts'
PARTS_START = '<!-- zk:parts -->'
PARTS_END = '<!-- /zk:parts -->'
PARTS_BLOCK = re.compile(re.escape(PARTS_START) + r'.*?' + re.escape(PARTS_END), re.S)
#: Headings this deep or less count as sections in Word files, web pages and text.
HEADING_DEPTH = 3
#: A passage longer than this is quoted in the note only up to here. content.md has all of it.
QUOTE_MAX_WORDS = 400
PENDING = '_Summary pending._'

HEADING = re.compile(r'^(#{1,6})[ \t]+(.+?)[ \t#]*$')
FENCE = re.compile(r'^(`{3,}|~{3,})')


@dataclass
class Entry:
    """One line of a work's contents."""
    title: str
    level: int
    #: How to find the text again: 'toc:<n>' for an EPUB entry, 'h:<n>' for a heading.
    ref: str = ''
    #: First and last page, for PDFs.
    start: int | None = None
    end: int | None = None

    def public(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, '')}


@dataclass
class Spec:
    """What part to make. One of pages, ref or text."""
    title: str = ''
    pages: tuple[int, int] | None = None
    ref: str = ''
    text: str = ''
    #: Where a passage is: a page number or any label ("p. 45", "loc. 1200").
    at: str = ''


class PartError(ValueError):
    pass


def original(src: Source) -> Path | None:
    name = src.meta.get('original')
    return src.folder / name if name and (src.folder / name).is_file() else None


def page_count(path: Path) -> int:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(path)
    try:
        return len(doc)
    finally:
        doc.close()


def _headings(text: str) -> list[tuple[int, int, str]]:
    """(line, level, title) for each heading outside code fences."""
    out, fence = [], ''
    for i, line in enumerate(text.splitlines()):
        if m := FENCE.match(line):
            fence = '' if fence and line.startswith(fence) else (fence or m.group(1))
            continue
        if not fence and (m := HEADING.match(line)) and len(m.group(1)) <= HEADING_DEPTH:
            out.append((i, len(m.group(1)), clean_title(re.sub(r'[*_`]', '', m.group(2)))))
    return out


def outline(src: Source) -> list[Entry]:
    """The work's own contents: PDF bookmarks, the EPUB table of contents, or headings."""
    kind, path = src.meta.get('kind'), original(src)
    if kind == 'pdf' and path:
        return _pdf_outline(path)
    if kind == 'epub' and path:
        return [Entry(p.title or f'Section {i + 1}', p.level, f'toc:{i}') for i, p in enumerate(epub.read(path).toc)]
    content = src.folder / CONTENT
    if kind in ('docx', 'html', 'web', 'text', 'pptx') and content.is_file():
        _, text = split_frontmatter(content.read_text(encoding='utf-8', errors='replace'))
        return [Entry(t, level, f'h:{n}') for n, (_, level, t) in enumerate(_headings(text))]
    return []


def _pdf_outline(path: Path) -> list[Entry]:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(path)
    try:
        pages = len(doc)
        items = []
        for bm in doc.get_toc():
            dest = bm.get_dest()
            items.append((bm.level + 1, clean_title(bm.get_title() or ''), dest.get_index() if dest else None))
    finally:
        doc.close()
    items = [(lvl, t, p + 1) for lvl, t, p in items if p is not None and 0 <= p < pages]
    out = []
    for i, (level, title, start) in enumerate(items):
        nxt = next((p for lvl, _, p in items[i + 1:] if lvl <= level), pages + 1)
        out.append(Entry(title or f'Page {start}', level, start=start, end=max(start, nxt - 1)))
    return out


def part_text(src: Source, spec: Spec) -> tuple[str, dict]:
    """The text of a part, and what to record about where it came from."""
    if spec.text.strip():
        meta = {'kind': 'passage'}
        if spec.at.strip():
            meta['at'] = spec.at.strip()
        return spec.text.strip(), meta
    path = original(src)
    if spec.pages:
        if src.meta.get('kind') != 'pdf' or not path:
            raise PartError('Page ranges work for PDFs. For other works, pick a section or paste a passage.')
        first, last = spec.pages
        total = page_count(path)
        if not 1 <= first <= last <= total:
            raise PartError(f'Pages must be from 1 to {total}, with the first page no later than the last.')
        from .convert import pdf_pages

        pages, _ = pdf_pages(path, first, last)
        return '\n\n'.join(p for p in pages if p), {'kind': 'pages', 'pages': _span(first, last)}
    if spec.ref.startswith('toc:') and src.meta.get('kind') == 'epub' and path:
        book = epub.read(path)
        i = int(spec.ref[4:])
        if not 0 <= i < len(book.toc):
            raise PartError('That section is no longer in the book.')
        return epub.section_text(path, book, i), {'kind': 'chapter', 'ref': spec.ref}
    if spec.ref.startswith('h:'):
        content = src.folder / CONTENT
        _, text = split_frontmatter(content.read_text(encoding='utf-8', errors='replace')) if content.is_file() else ({}, '')
        heads = _headings(text)
        n = int(spec.ref[2:])
        if not 0 <= n < len(heads):
            raise PartError('That heading is no longer in the text.')
        line, level, _ = heads[n]
        end = next((ln for ln, lv, _ in heads[n + 1:] if lv <= level), None)
        lines = text.splitlines()
        return '\n'.join(lines[line:end]).strip(), {'kind': 'chapter', 'ref': spec.ref}
    raise PartError('Say which part: a section, a page range or a passage.')


def _span(first: int, last: int) -> str:
    return str(first) if first == last else f'{first}-{last}'


def text_sha(text: str) -> str:
    return hashlib.sha256(re.sub(r'\s+', ' ', text).strip().encode()).hexdigest()


class PartStore:
    def __init__(self, store: SourceStore):
        self.store = store

    def root(self, work: Source) -> Path:
        return work.folder / PARTS

    def all(self, work: Source) -> list[Source]:
        root = self.root(work)
        if not root.is_dir():
            return []
        out = []
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            for note in sorted(folder.glob('*.md')):
                if note.name == CONTENT:
                    continue
                meta, _ = split_frontmatter(note.read_text(encoding='utf-8', errors='replace'))
                if meta.get('type') == 'part':
                    out.append(Source(folder.name, folder, meta, note))
                    break
        return sorted(out, key=_order)

    def get(self, work: Source, part_slug: str) -> Source:
        if '/' in part_slug or '\\' in part_slug or part_slug.startswith('.'):
            raise KeyError(part_slug)
        found = next((p for p in self.all(work) if p.slug == part_slug), None)
        if not found:
            raise KeyError(part_slug)
        return found

    def find(self, work: Source, meta: dict, sha: str) -> Source | None:
        for p in self.all(work):
            if p.meta.get('sha256') == sha:
                return p
            same_place = [k for k in ('pages', 'ref') if meta.get(k)]
            if same_place and all(p.meta.get(k) == meta[k] for k in same_place):
                return p
        return None

    def new(self, work: Source, title: str, meta: dict, text: str, today: str) -> Source:
        """Write a part's folder, note and text. The summary block is left pending for chapters."""
        root = self.root(work)
        base = slugify(title)
        slug, n = base, 2
        while (root / slug).exists():
            slug, n = f'{base}-{n}', n + 1
        folder = root / slug
        folder.mkdir(parents=True)
        (folder / CONTENT).write_text(text + '\n', encoding='utf-8')
        work_title = str(work.meta.get('title') or work.slug)
        full = {
            'type': 'part',
            'kind': meta['kind'],
            'title': title,
            'part_of': self.link(work.note, work_title),
            'work': work.slug,
            **{k: meta[k] for k in ('pages', 'at', 'ref') if meta.get(k)},
            'added': today,
            'sha256': text_sha(text),
        }
        for key in ('authors', 'year'):
            if work.meta.get(key):
                full[key] = work.meta[key]
        note = folder / f'{note_name(title)}.md'
        note.write_text(join_frontmatter(full, self._body(work, folder, full, text)), encoding='utf-8')
        return Source(slug, folder, full, note)

    def link(self, path: Path, label: str) -> str:
        target = self.store.rel(path)
        target = target[:-3] if target.endswith('.md') else target
        label = label.replace('|', '-').replace(']', ')').replace('[', '(')
        return f'[[{target}|{label}]]'

    def _body(self, work: Source, folder: Path, meta: dict, text: str) -> str:
        where = self.link(work.note, str(work.meta.get('title') or work.slug))
        lines = []
        path = original(work)
        if meta.get('pages'):
            first = meta['pages'].split('-')[0]
            page_link = f'[[{self.store.rel(path)}#page={first}|open at page {first}]]' if path else ''
            lines.append(f'Part of {where}, pages {meta["pages"].replace("-", " to ")}. {page_link}'.strip())
        elif meta.get('at'):
            lines.append(f'Part of {where}, at {meta["at"]}.')
        else:
            lines.append(f'Part of {where}.')
        if meta['kind'] == 'passage':
            words = text.split()
            quote = text if len(words) <= QUOTE_MAX_WORDS else ' '.join(words[:QUOTE_MAX_WORDS]) + ' …'
            lines += ['', '\n'.join(f'> {ln}' if ln.strip() else '>' for ln in quote.splitlines())]
            return '\n'.join([*lines, '', '## Notes', '', ''])
        lines += ['', f'Text: [[{self.store.rel(folder / CONTENT)}|the full text of this part]]']
        return '\n'.join([*lines, '', '## Summary', '', ai_block(PENDING), '', '## Notes', '', ''])

    def update_list(self, work: Source) -> None:
        """Rewrite the parts list in the work's note. Everything else stays as it is."""
        parts = self.all(work)
        rows = []
        for p in parts:
            where = f' (pages {p.meta["pages"]})' if p.meta.get('pages') else f' ({p.meta["at"]})' if p.meta.get('at') else ''
            rows.append(f'- {self.link(p.note, str(p.meta.get("title") or p.slug))}{where}')
        block = f'{PARTS_START}\n' + ('\n'.join(rows) or '_No parts yet._') + f'\n{PARTS_END}'
        text = work.note.read_text(encoding='utf-8')
        meta, body = split_frontmatter(text)
        if PARTS_BLOCK.search(body):
            body = PARTS_BLOCK.sub(lambda _: block, body, count=1)
        else:
            section = f'## Parts\n\n{block}\n\n'
            m = re.search(r'^## (Summary|Notes)[ \t]*$', body, re.M)
            body = body[:m.start()] + section + body[m.start():] if m else body.rstrip() + '\n\n' + section
        self.store.write_note(work, meta, body, before=text)


def _order(p: Source) -> tuple:
    pages = str(p.meta.get('pages') or '')
    ref = str(p.meta.get('ref') or '')
    first = int(pages.split('-')[0]) if pages[:1].isdigit() else None
    n = int(ref.split(':')[1]) if ':' in ref and ref.split(':')[1].isdigit() else None
    return (0 if first is not None or n is not None else 1, first or 0, n or 0, str(p.meta.get('added') or ''), p.slug)


"""Parts of a work: chapters, page ranges and passages as their own nodes."""
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from zk_sidecar.app import create_app
from zk_sidecar.config import Config
from zk_sidecar.graph.corpus import collect
from zk_sidecar.sources import epub, lookup
from zk_sidecar.sources.parts import PartError, Spec, outline, part_text
from zk_sidecar.sources.service import SourceService
from zk_sidecar.sources.store import SourceStore, split_frontmatter
from zk_sidecar.summarise import Summariser

from . import fixtures
from .test_sources import FakeLLM, run

BOOK = [
    ('Woks and heat', ['A wok heats fast at the base.', 'Carbon steel needs seasoning.']),
    ('Sauces', ['Doubanjiang is fermented broad bean paste.']),
    ('Rice', ['Day-old rice fries best.', 'Spread it to dry.', 'Break up the clumps.']),
]

EPUB_BOOK = [
    ('Chapter 1. Heat', [('Woks', 'A wok heats fast.'), ('Oil', 'Use oil with a high smoke point.')]),
    ('Chapter 2. Sauce', [('Paste', 'Doubanjiang is broad bean paste.')]),
]


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def service(tmp_path: Path, llm: FakeLLM) -> SourceService:
    def capture(url: str, out: Path) -> None:
        raise RuntimeError('no web here')

    return SourceService(SourceStore(tmp_path), lambda: Summariser(llm, 8192, check=False), capture)


def add(service: SourceService, path: Path) -> str:
    job = run(service.add_file, path.name, path.read_bytes())
    assert not job.error, job.error
    return service.store.all()[0].slug


def meta_of(path: Path) -> tuple[dict, str]:
    return split_frontmatter(path.read_text())


# ---- outlines

def test_pdf_outline_has_page_ranges(tmp_path: Path, service: SourceService):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    entries = outline(service.store.get(slug))
    top = [(e.title, e.start, e.end) for e in entries if e.level == 1]
    assert top == [('Woks and heat', 1, 2), ('Sauces', 3, 3), ('Rice', 4, 6)]
    sub = [(e.title, e.start, e.end) for e in entries if e.level == 2]
    assert sub[0] == ('Woks and heat, part 2', 2, 2)
    assert sub[-1] == ('Rice, part 3', 6, 6)


@pytest.mark.parametrize('nav', [True, False])
def test_epub_contents_and_sections(tmp_path: Path, nav: bool):
    path = fixtures.epub(tmp_path / 'b.epub', 'Sichuan Cooking', 'Fuchsia Dunlop', EPUB_BOOK, nav=nav)
    book = epub.read(path)
    assert (book.title, book.authors, book.publisher, book.year, book.isbn) == \
        ('Sichuan Cooking', ['Fuchsia Dunlop'], 'Test Press', '2021', '9780000000002')
    assert [(p.title, p.level) for p in book.toc] == [
        ('Chapter 1. Heat', 1), ('Woks', 2), ('Oil', 2), ('Chapter 2. Sauce', 1), ('Paste', 2)]
    chapter = epub.section_text(path, book, 0)
    assert 'A wok heats fast.' in chapter and 'smoke point' in chapter and 'broad bean' not in chapter
    woks = epub.section_text(path, book, 1)
    assert 'A wok heats fast.' in woks and 'smoke point' not in woks
    assert 'broad bean' in epub.section_text(path, book, 4)


def test_headings_outline_skips_code(tmp_path: Path, service: SourceService):
    text = '# Intro\n\nHello.\n\n```python\n# not a heading\n```\n\n## Detail\n\nMore.\n\n# Next\n\nLast.\n'
    p = tmp_path / 'notes.md'
    p.write_text(text)
    slug = add(service, p)
    src = service.store.get(slug)
    assert [(e.title, e.level, e.ref) for e in outline(src)] == [('Intro', 1, 'h:0'), ('Detail', 2, 'h:1'), ('Next', 1, 'h:2')]
    body, meta = part_text(src, Spec(ref='h:0'))
    assert 'Hello.' in body and 'More.' in body and 'Last.' not in body and meta['kind'] == 'chapter'


# ---- adding parts

def test_chapters_become_parts(tmp_path: Path, service: SourceService, llm: FakeLLM):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    calls = len(llm.calls)
    job = run(service.add_parts, slug, [Spec('Woks and heat', pages=(1, 2)), Spec('Rice', pages=(4, 6))])
    assert not job.error and not job.warning
    work = service.store.get(slug)
    parts = service.parts.all(work)
    assert [p.meta['title'] for p in parts] == ['Woks and heat', 'Rice']

    meta, body = meta_of(parts[0].note)
    assert meta['type'] == 'part' and meta['kind'] == 'pages' and meta['pages'] == '1-2' and meta['work'] == slug
    assert meta['part_of'] == f'[[Sources/{slug}/wok|wok]]'
    assert f'[[Sources/{slug}/original.pdf#page=1|open at page 1]]' in body
    text = (parts[0].folder / 'content.md').read_text()
    assert 'base' in text and 'seasoning' in text and 'Doubanjiang' not in text
    assert 'Summary number' in body  # each chapter is summarised
    assert len(llm.calls) == calls + 2
    assert job.note == service.store.rel(parts[0].note)

    work_meta, work_body = meta_of(work.note)
    assert work_meta['in_graph'] is False
    assert '## Parts' in work_body and f'[[Sources/{slug}/parts/woks-and-heat/Woks and heat|Woks and heat]] (pages 1-2)' in work_body
    assert work_body.index('## Parts') < work_body.index('## Summary')


def test_same_part_twice_is_skipped(tmp_path: Path, service: SourceService):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    run(service.add_parts, slug, [Spec('Sauces', pages=(3, 3))])
    job = run(service.add_parts, slug, [Spec('Sauces again', pages=(3, 3)), Spec('', text='A quote.', at='p. 4')])
    assert job.warning.startswith('1 part was already there')
    assert len(service.parts.all(service.store.get(slug))) == 2


def test_bad_page_range(tmp_path: Path, service: SourceService):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    with pytest.raises(PartError, match='from 1 to 6'):
        run(service.add_parts, slug, [Spec('Too far', pages=(5, 9))])


def test_in_graph_you_set_is_kept(tmp_path: Path, service: SourceService):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    service.store.update(service.store.get(slug), meta={'in_graph': True})
    run(service.add_parts, slug, [Spec('Sauces', pages=(3, 3))])
    assert service.store.get(slug).meta['in_graph'] is True


def test_epub_book_and_chapter_parts(tmp_path: Path, service: SourceService):
    path = fixtures.epub(tmp_path / 'dunlop_2021.epub', 'Sichuan Cooking', 'Fuchsia Dunlop', EPUB_BOOK)
    slug = add(service, path)
    work = service.store.get(slug)
    assert work.meta['title'] == 'Sichuan Cooking' and work.meta['authors'] == ['Fuchsia Dunlop']
    assert work.note.name == 'Sichuan Cooking.md'
    assert 'broad bean' in (work.folder / 'content.md').read_text()
    run(service.add_parts, slug, [Spec('Chapter 2. Sauce', ref='toc:3')])
    part = service.parts.all(service.store.get(slug))[0]
    assert part.meta['ref'] == 'toc:3' and part.meta['authors'] == ['Fuchsia Dunlop']
    text = (part.folder / 'content.md').read_text()
    assert 'broad bean' in text and 'wok' not in text


# ---- works without a file, and passages

def test_work_without_a_file_and_a_passage(service: SourceService, llm: FakeLLM):
    work = service.add_work({'title': 'The Food of Sichuan', 'authors': ['Fuchsia Dunlop'], 'year': '2019',
                             'isbn': '978-1-4088-9396-6'})
    meta, body = meta_of(work.note)
    assert meta['kind'] == 'book' and meta['in_graph'] is False and meta['isbn'] == '978-1-4088-9396-6'
    assert '_No parts yet._' in body
    again = service.add_work({'title': 'Another title', 'isbn': '9781408893966'})
    assert again.slug == work.slug  # same ISBN, same work

    quote = 'Mapo tofu should be numbing, hot, fragrant,\ntender and fresh.'
    calls = len(llm.calls)
    job = run(service.add_parts, work.slug, [Spec('', text=quote, at='p. 112')])
    assert not job.error
    part = service.parts.all(service.store.get(work.slug))[0]
    pmeta, pbody = meta_of(part.note)
    assert pmeta['kind'] == 'passage' and pmeta['at'] == 'p. 112'
    assert pmeta['title'] == 'Mapo tofu should be numbing, hot, fragrant, tender …'
    assert '> Mapo tofu should be numbing, hot, fragrant,\n> tender and fresh.' in pbody
    assert 'Part of [[Sources/the-food-of-sichuan/The Food of Sichuan|The Food of Sichuan]], at p. 112.' in pbody
    assert '## Summary' not in pbody and len(llm.calls) == calls  # passages aren't summarised


def test_a_work_needs_a_title(service: SourceService):
    with pytest.raises(PartError):
        service.add_work({'title': '  '})


def test_pages_need_a_pdf(service: SourceService):
    work = service.add_work({'title': 'Print only'})
    with pytest.raises(PartError, match='Page ranges work for PDFs'):
        part_text(work, Spec(pages=(1, 2)))


def test_your_edits_to_the_work_note_stay(service: SourceService):
    work = service.add_work({'title': 'Print only'})
    work.note.write_text(work.note.read_text().replace('## Notes\n', '## Notes\n\nMy own words.\n'))
    run(service.add_parts, work.slug, [Spec('', text='A line.')])
    text = service.store.get(work.slug).note.read_text()
    assert 'My own words.' in text and 'A line' in text


# ---- the graph

def test_graph_reads_parts_not_the_whole_work(tmp_path: Path, service: SourceService):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    run(service.add_parts, slug, [Spec('Sauces', pages=(3, 3))])
    part = service.parts.all(service.store.get(slug))[0]
    part.note.write_text(part.note.read_text() + 'Pixian is the best.\n')
    docs = {d.path: d for d in collect(tmp_path)}
    assert set(docs) == {service.store.rel(part.note)}
    doc = docs[service.store.rel(part.note)]
    assert doc.kind == 'part' and doc.title == 'Sauces (wok)'
    assert 'Doubanjiang' in doc.text and 'Pixian is the best.' in doc.text and 'Summary number' not in doc.text

    service.store.update(service.store.get(slug), meta={'in_graph': True})
    assert len(collect(tmp_path)) == 2


# ---- looking up details

def test_lookup_by_isbn():
    seen = []

    def get(url):
        seen.append(url)
        return {'ISBN:9781408893966': {'title': 'The Food of Sichuan', 'authors': [{'name': 'Fuchsia Dunlop'}],
                                       'publish_date': 'Oct 03, 2019', 'publishers': [{'name': 'Bloomsbury'}]}}

    assert lookup.by_isbn('978-1-4088-9396-6', get) == {
        'kind': 'book', 'title': 'The Food of Sichuan', 'authors': ['Fuchsia Dunlop'], 'year': '2019',
        'publisher': 'Bloomsbury', 'isbn': '9781408893966'}
    assert seen[0].startswith('https://openlibrary.org/api/books?bibkeys=ISBN%3A9781408893966')
    with pytest.raises(lookup.NotFound):
        lookup.by_isbn('9781408893966', lambda url: {})
    with pytest.raises(ValueError):
        lookup.by_isbn('123', get)


def test_lookup_by_doi():
    msg = {'message': {'type': 'journal-article', 'title': ['Attention is all you need'],
                       'author': [{'given': 'Ashish', 'family': 'Vaswani'}], 'issued': {'date-parts': [[2017, 6]]},
                       'publisher': 'NeurIPS'}}
    seen = []
    got = lookup.by_doi('https://doi.org/10.5555/3295222.3295349', lambda url: seen.append(url) or msg)
    assert got == {'kind': 'article', 'title': 'Attention is all you need', 'authors': ['Ashish Vaswani'],
                   'year': '2017', 'publisher': 'NeurIPS', 'doi': '10.5555/3295222.3295349'}
    assert seen == ['https://api.crossref.org/works/10.5555/3295222.3295349']
    with pytest.raises(ValueError):
        lookup.by_doi('not a doi')


# ---- the API

TOKEN = 't0ken'


@pytest.fixture
def api(tmp_path: Path, service: SourceService) -> TestClient:
    client = TestClient(create_app(Config(vault=tmp_path, token=TOKEN), service=service))
    client.headers['Authorization'] = f'Bearer {TOKEN}'
    return client


def wait(api: TestClient, job: dict) -> dict:
    import time
    for _ in range(200):
        job = api.get(f'/jobs/{job["id"]}').json()
        if job['state'] in ('done', 'error'):
            return job
        time.sleep(0.02)
    raise AssertionError('job did not finish')


def test_api_outline_parts_and_works(tmp_path: Path, api: TestClient, service: SourceService):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    out = api.get(f'/sources/{slug}/outline').json()
    assert out['kind'] == 'pdf' and out['pages'] == 6 and out['parts'] == []
    assert out['entries'][0] == {'title': 'Woks and heat', 'level': 1, 'start': 1, 'end': 2}

    job = wait(api, api.post(f'/sources/{slug}/parts', json={'parts': [{'title': 'Rice', 'pages': [4, 6]}]}).json())
    assert job['state'] == 'done', job
    out = api.get(f'/sources/{slug}/outline').json()
    assert out['parts'] == [{'title': 'Rice', 'note': f'Sources/{slug}/parts/rice/Rice.md', 'pages': '4-6', 'kind': 'pages'}]

    assert api.post(f'/sources/{slug}/parts', json={'parts': [{'title': 'Nothing'}]}).status_code == 400
    assert api.post(f'/sources/{slug}/parts', json={'parts': []}).status_code == 422
    assert api.get('/sources/nope/outline').status_code == 404

    made = api.post('/works', json={'title': 'Print book', 'authors': ['A. Writer']}).json()
    assert made['note'] == 'Sources/print-book/Print book.md'
    assert api.post('/works', json={'title': 'x', 'kind': 'film'}).status_code == 422
    assert api.get('/lookup').status_code == 400
    assert api.get('/lookup', params={'isbn': '12'}).status_code == 400


def test_summarise_a_part_again(tmp_path: Path, api: TestClient, service: SourceService, llm: FakeLLM):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    run(service.add_parts, slug, [Spec('Rice', pages=(4, 6)), Spec('', text='A quote.')])
    calls = len(llm.calls)
    job = wait(api, api.post(f'/sources/{slug}/parts/rice/summarise').json())
    assert job['state'] == 'done' and job['note'] == f'Sources/{slug}/parts/rice/Rice.md'
    assert len(llm.calls) == calls + 1
    quote = next(p for p in service.parts.all(service.store.get(slug)) if p.meta['kind'] == 'passage')
    assert api.post(f'/sources/{slug}/parts/{quote.slug}/summarise').status_code == 400
    assert api.post(f'/sources/{slug}/parts/nope/summarise').status_code == 404
    assert api.post(f'/sources/{slug}/parts/..%2F..%2Fx/summarise').status_code == 404


def test_part_frontmatter_is_plain_yaml(tmp_path: Path, service: SourceService):
    slug = add(service, fixtures.book_pdf(tmp_path / 'wok.pdf', BOOK))
    run(service.add_parts, slug, [Spec('Rice: day-old', pages=(4, 4))])
    part = service.parts.all(service.store.get(slug))[0]
    head = part.note.read_text().split('---\n')[1]
    assert yaml.safe_load(head)['title'] == 'Rice: day-old'

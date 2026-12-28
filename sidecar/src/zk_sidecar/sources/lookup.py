"""A work's details from its ISBN (Open Library) or DOI (Crossref). Only run when you press Look up."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

AGENT = 'zk-sidecar (Obsidian Zettelkasten plugin)'
TIMEOUT = 15


class NotFound(LookupError):
    pass


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={'User-Agent': AGENT, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 - fixed https hosts only
        return json.loads(r.read().decode('utf-8'))


def isbn_digits(isbn: str) -> str:
    digits = re.sub(r'[^0-9Xx]', '', isbn).upper()
    if len(digits) not in (10, 13):
        raise ValueError('An ISBN has 10 or 13 digits.')
    return digits


def by_isbn(isbn: str, get=_get) -> dict:
    digits = isbn_digits(isbn)
    q = urllib.parse.urlencode({'bibkeys': f'ISBN:{digits}', 'format': 'json', 'jscmd': 'data'})
    data = get(f'https://openlibrary.org/api/books?{q}').get(f'ISBN:{digits}')
    if not data:
        raise NotFound(f'Open Library has no book with ISBN {digits}.')
    year = re.search(r'\d{4}', data.get('publish_date') or '')
    return _clean({
        'kind': 'book',
        'title': ': '.join(t for t in (data.get('title'), data.get('subtitle')) if t),
        'authors': [a.get('name', '') for a in data.get('authors') or []],
        'year': year.group(0) if year else '',
        'publisher': ', '.join(p.get('name', '') for p in data.get('publishers') or []),
        'isbn': digits,
    })


def doi_of(doi: str) -> str:
    doi = doi.strip()
    doi = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:\s*)', '', doi, flags=re.I)
    if not re.match(r'^10\.\d{4,9}/\S+$', doi):
        raise ValueError('A DOI looks like 10.1234/abc.')
    return doi


def by_doi(doi: str, get=_get) -> dict:
    doi = doi_of(doi)
    try:
        msg = get(f'https://api.crossref.org/works/{urllib.parse.quote(doi, safe="/")}')['message']
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotFound(f'Crossref has no work with DOI {doi}.') from None
        raise
    issued = (msg.get('issued') or {}).get('date-parts') or [[None]]
    kind = msg.get('type') or ''
    return _clean({
        'kind': 'book' if kind.startswith('book') or kind in ('monograph', 'edited-book') else 'article',
        'title': ': '.join(t for t in ((msg.get('title') or [''])[0], (msg.get('subtitle') or [''])[0]) if t),
        'authors': [' '.join(p for p in (a.get('given'), a.get('family')) if p) or a.get('name', '')
                    for a in msg.get('author') or []],
        'year': str(issued[0][0] or ''),
        'publisher': msg.get('publisher') or '',
        'doi': doi,
        'isbn': ((msg.get('ISBN') or [''])[0]).replace('-', ''),
    })


def _clean(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, list):
            v = [re.sub(r'\s+', ' ', x).strip() for x in v if x and x.strip()]
        elif isinstance(v, str):
            v = re.sub(r'\s+', ' ', v).strip()
        if v:
            out[k] = v
    return out

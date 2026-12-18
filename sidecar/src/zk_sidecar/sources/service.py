"""Add, recapture and summarise sources. Each method runs inside a background job."""
import hashlib
import shutil
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from ..jobs import Job
from ..summarise import Summariser
from ..text import strip_references
from .capture import check_url
from .convert import Converted, convert, kind_of
from .store import CONTENT, Source, SourceStore, clean_title
from . import video as media

TRANSCRIPT = 'transcript.vtt'

PENDING = '_Summary pending._'
READER_BLOCK = '```zk-reader\n```'

Capture = Callable[[str, Path], None]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


class SourceService:
    def __init__(self, store: SourceStore, summariser: Callable[[], Summariser], capture: Capture,
                 now: Callable[[], datetime] = datetime.now, whisper_model: str = 'large-v3-turbo',
                 whisper_device: str = 'auto', ytdlp: str = ''):
        self.store = store
        self.summariser = summariser
        self.capture = capture
        self.now = now
        self.whisper_model = whisper_model
        self.whisper_device = whisper_device
        self.ytdlp = ytdlp

    # Adding

    def add_file(self, job: Job, name: str, data: bytes) -> None:
        if media.is_media(name):
            self.add_media(job, name, data=data)
            return
        ext = Path(name).suffix.lower()
        digest = hashlib.sha256(data).hexdigest()
        if existing := self.store.find(sha256=digest):
            self._duplicate(job, existing)
            return
        title = clean_title(Path(name).stem.replace('_', ' ')) or 'Untitled'
        slug, folder = self.store.new_folder(title)
        original = folder / f'original{ext}'
        original.write_bytes(data)

        job.step = 'converting'
        conv = self._convert(original)
        meta = {
            'type': 'source',
            'kind': kind_of(name),
            'title': title,
            'captured': self._today(),
            'original': original.name,
            'sha256': digest,
            'converted_with': conv.method,
        }
        self._finish_new(job, slug, folder, meta, conv, self._reader(meta['kind'], original))

    def add_url(self, job: Job, url: str) -> None:
        url = check_url(url)
        if existing := self.store.find(url=url):
            self._duplicate(job, existing)
            return
        with tempfile.TemporaryDirectory(dir=self._tmp_root()) as tmp:
            snap = Path(tmp) / 'page.html'
            job.step = 'capturing'
            self.capture(url, snap)
            job.step = 'converting'
            conv = self._convert(snap)
            title = clean_title(conv.title) or url.split('://', 1)[1].rstrip('/')
            slug, folder = self.store.new_folder(title)
            name = self._snapshot_name(folder)
            shutil.move(snap, folder / name)
        meta = {
            'type': 'source',
            'kind': 'web',
            'title': title,
            'url': url,
            'captured': self._today(),
            'original': name,
            'snapshots': [name],
            'sha256': sha256(folder / name),
            'converted_with': conv.method,
        }
        reader = f'Saved from <{url}>\n\n{READER_BLOCK}'
        self._finish_new(job, slug, folder, meta, conv, reader)

    # Videos and audio

    def add_media(self, job: Job, name: str, data: bytes | None = None, path: Path | None = None) -> None:
        """A video or audio file: from an upload (data) or a file on this machine (path)."""
        ext = Path(name).suffix.lower()
        digest = hashlib.sha256(data).hexdigest() if data is not None else sha256(path)
        if existing := self.store.find(sha256=digest):
            self._duplicate(job, existing)
            return
        title = clean_title(Path(name).stem.replace('_', ' ')) or 'Untitled'
        slug, folder = self.store.new_folder(title)
        original = folder / f'original{ext}'
        if data is not None:
            original.write_bytes(data)
        else:
            job.step = 'copying'
            shutil.copyfile(path, original)
        meta = {'type': 'source', 'kind': media.media_kind(name), 'title': title, 'captured': self._today(),
                'original': original.name, 'sha256': digest}
        self._finish_media(job, slug, folder, meta, original, None, '')

    def add_video_url(self, job: Job, url: str) -> None:
        url = check_url(url)
        if existing := self.store.find(url=url):
            self._duplicate(job, existing)
            return
        with tempfile.TemporaryDirectory(dir=self._tmp_root()) as tmp:
            got = media.fetch(url, Path(tmp), lambda s: setattr(job, 'step', s), self.ytdlp)
            info = got.info
            title = clean_title(info.get('title') or '') or url.split('://', 1)[1].rstrip('/')
            slug, folder = self.store.new_folder(title)
            original = folder / f'original{got.path.suffix.lower()}'
            shutil.move(got.path, original)
            subs = None
            if got.subtitles:
                subs = folder / '.subtitles.vtt'
                shutil.move(got.subtitles, subs)
        meta = {'type': 'source', 'kind': media.media_kind(original.name), 'title': title,
                'url': info.get('webpage_url') or url, 'captured': self._today(), 'original': original.name,
                'sha256': sha256(original)}
        if url != meta['url']:
            meta['link'] = url
        for key, field in (('channel', 'channel'), ('uploader', 'uploader'), ('license', 'license')):
            if info.get(field) and not (key == 'uploader' and info.get('channel')):
                meta[key] = info[field]
        if d := info.get('upload_date'):
            meta['published'] = f'{d[:4]}-{d[4:6]}-{d[6:8]}'
        self._finish_media(job, slug, folder, meta, original, subs, got.sub_lang)

    def _finish_media(self, job: Job, slug: str, folder: Path, meta: dict, original: Path,
                      subs: Path | None, sub_lang: str) -> None:
        rel = self.store.rel(original)
        lines = [f'Saved from <{meta["url"]}>' if meta.get('url') else f'Original: [[{rel}|{original.name}]]', '', f'![[{rel}]]', '',
                 f'Transcript: [[{self.store.rel(folder / CONTENT)}|text with times]], or `{TRANSCRIPT}` for a player.']
        cues: list[media.Cue] = []
        if subs:
            cues = media.parse_vtt(subs.read_text(encoding='utf-8', errors='replace'))
            subs.unlink()
            if cues:
                meta['transcript'] = f'subtitles from the site ({sub_lang})'
                meta['language'] = sub_lang
        # The note first, so it opens while the transcript is made.
        (folder / CONTENT).write_text('_Transcript pending._\n', encoding='utf-8')
        src = self.store.new_note(slug, folder, meta, '\n'.join(lines), PENDING)
        job.note = self.store.rel(src.note)
        if not cues:
            job.step = 'transcribing'
            try:
                cues, lang, how = media.transcribe(
                    original, self.whisper_model, self.whisper_device,
                    lambda f: setattr(job, 'step', f'transcribing ({f:.0%})'))
            except Exception as e:  # noqa: BLE001 - keep the video, report what failed
                (folder / CONTENT).write_text(f'_No transcript: {e}_\n', encoding='utf-8')
                job.warning = f'No transcript: {e}'
                self.store.update(src, summary=f'_No transcript, so no summary: {e}_')
                return
            src = self.store.get(slug)
            self.store.update(src, meta={'transcript': how, 'language': lang})
        if not cues:
            job.warning = 'No speech found, so there is no transcript or summary.'
            (folder / CONTENT).write_text('_No speech found._\n', encoding='utf-8')
            self.store.update(self.store.get(slug), summary='_No speech found._')
            return
        (folder / TRANSCRIPT).write_text(media.to_vtt(cues), encoding='utf-8')
        text = media.paragraphs(cues)
        (folder / CONTENT).write_text(text + '\n', encoding='utf-8')
        src = self.store.get(slug)
        self.store.update(src, meta={'duration': round(media.duration({}, cues))})
        self._summarise(job, self.store.get(slug), text)

    # Changing

    def recapture(self, job: Job, slug: str) -> None:
        src = self.store.get(slug)
        job.note = self.store.rel(src.note)
        if src.meta.get('kind') != 'web' or not src.meta.get('url'):
            raise ValueError('Only web pages can be captured again.')
        with tempfile.TemporaryDirectory(dir=self._tmp_root()) as tmp:
            snap = Path(tmp) / 'page.html'
            job.step = 'capturing'
            self.capture(src.meta['url'], snap)
            job.step = 'converting'
            conv = self._convert(snap)
            if conv.text.strip() == self._content(src).strip():
                job.unchanged = True
                return
            # A new dated snapshot. Old snapshots are never overwritten.
            name = self._snapshot_name(src.folder)
            shutil.move(snap, src.folder / name)
        (src.folder / CONTENT).write_text(conv.text, encoding='utf-8')
        snapshots = [*src.meta.get('snapshots', []), name]
        self.store.update(src, meta={
            'original': name,
            'snapshots': snapshots,
            'sha256': sha256(src.folder / name),
            'recaptured': self._today(),
            'converted_with': conv.method,
        }, summary=PENDING)
        self._summarise(job, src, conv.text)

    def resummarise(self, job: Job, slug: str) -> None:
        src = self.store.get(slug)
        job.note = self.store.rel(src.note)
        self._summarise(job, src, self._content(src))

    # Helpers

    def _finish_new(self, job: Job, slug: str, folder: Path, meta: dict, conv: Converted, reader: str) -> None:
        (folder / CONTENT).write_text(conv.text, encoding='utf-8')
        src = self.store.new_note(slug, folder, meta, reader, PENDING)
        job.note = self.store.rel(src.note)
        if conv.method.startswith('failed'):
            job.warning = f'Could not extract text: {conv.method}'
        self._summarise(job, src, conv.text)

    def _summarise(self, job: Job, src: Source, text: str) -> None:
        job.step = 'summarising'
        if src.meta.get('kind') == 'pdf':
            text = strip_references(text)  # authors and venues add nothing, and push long papers past the context
        try:
            summary = self.summariser().summarise(src.meta.get('title', src.slug), text)
        except Exception as e:  # noqa: BLE001 - the source stays, only the summary failed
            job.warning = f'Summary failed: {e}'
            summary = f'_Summary failed: {e}. Run "Summarise this source again" to retry._'
        if not self.store.update(src, summary=summary):
            job.warning = 'The summary markers are gone from the note, so the summary was not written.'

    def _duplicate(self, job: Job, existing: Source) -> None:
        job.note = self.store.rel(existing.note)
        job.duplicate = True

    def _convert(self, path: Path) -> Converted:
        try:
            return convert(path)
        except Exception as e:  # noqa: BLE001 - keep the original even if conversion fails
            return Converted('', '', f'failed: {e}')

    def _reader(self, kind: str, original: Path) -> str:
        # The link line comes first. A new note opens with the cursor on line one,
        # and Live Preview shows raw source on the cursor's line.
        link = f'Original: [[{self.store.rel(original)}|{original.name}]]'
        if kind == 'pdf':
            return f'{link}\n\n![[{self.store.rel(original)}]]'
        if kind in ('docx', 'xlsx', 'html'):
            return f'{link}\n\n{READER_BLOCK}'
        return link

    def _content(self, src: Source) -> str:
        path = src.folder / CONTENT
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def _snapshot_name(self, folder: Path) -> str:
        now = self.now()
        name = f'snapshot-{now:%Y-%m-%d}.html'
        if (folder / name).exists():
            name = f'snapshot-{now:%Y-%m-%d-%H%M%S}.html'
        return name

    def _today(self) -> str:
        return self.now().date().isoformat()

    def _tmp_root(self) -> Path:
        root = self.store.vault / '.zk' / 'tmp'
        root.mkdir(parents=True, exist_ok=True)
        return root

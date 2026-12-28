"""The HTTP API. Every route needs the session token."""
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from . import __version__
from .config import Config
from .graph.schedule import Scheduler, parse as parse_schedule
from .graph.service import GraphService
from .jobs import Jobs
from .kernels.env import VaultPython
from .kernels.pool import KernelError, KernelPool
from .sources.capture import capture, check_url
from .sources import lookup
from .sources.convert import KINDS, kind_of
from .sources.parts import PartError, Spec, original, outline, page_count
from .sources.service import SourceService
from .sources.store import SourceStore
from .sources.video import AUDIO, VIDEO, is_media
from .summarise import Summariser

MAX_UPLOAD = 500 * 1024 * 1024


def default_service(config: Config) -> SourceService:
    def summariser() -> Summariser:
        return Summariser(config.complete(), config.llm_context)

    def take(url: str, out: Path) -> None:
        capture(url, out, config.single_file, config.browser)

    return SourceService(SourceStore(config.vault), summariser, take, whisper_model=config.whisper_model,
                         whisper_device=config.whisper_device, ytdlp=config.ytdlp)


def default_graph(config: Config) -> GraphService:
    return GraphService(
        config.vault,
        config.complete,
        config.llm_context,
        config.data_dir / 'nltk',
        model=config.llm_model,
    )


class RebuildIn(BaseModel):
    force: bool = False


class PathIn(BaseModel):
    path: str


class UrlIn(BaseModel):
    url: str


class RunIn(BaseModel):
    #: The note or notebook, relative to the vault. One kernel per path and kernel name.
    path: str
    code: str
    kernel: str = ''
    language: str = ''


class PartIn(BaseModel):
    title: str = Field('', max_length=300)
    pages: tuple[int, int] | None = None
    ref: str = Field('', max_length=40)
    text: str = Field('', max_length=200_000)
    at: str = Field('', max_length=80)


class PartsIn(BaseModel):
    parts: list[PartIn] = Field(..., min_length=1, max_length=500)


class WorkIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    kind: str = Field('book', pattern='^(book|article|other)$')
    authors: list[str] = Field(default_factory=list, max_length=50)
    year: str = Field('', max_length=10)
    publisher: str = Field('', max_length=300)
    isbn: str = Field('', max_length=20)
    doi: str = Field('', max_length=200)
    url: str = Field('', max_length=2000)


class KernelIn(BaseModel):
    path: str
    kernel: str = ''


def create_app(config: Config, service: SourceService | None = None, pool: KernelPool | None = None,
               graph: GraphService | None = None) -> FastAPI:
    started = time.monotonic()
    sources = service or default_service(config)
    jobs = Jobs()
    kernels = pool or KernelPool(VaultPython(config.vault, config.python), config.kernel_idle_minutes)
    communities = graph or default_graph(config)
    rebuilding: list = []  # the current rebuild job, so a second request joins it

    def rebuild(force: bool = False):
        if rebuilding and rebuilding[0].state in ('queued', 'working'):
            return rebuilding[0]
        job = jobs.submit('rebuild-graph', lambda j: communities.rebuild(j, force))
        rebuilding[:] = [job]
        return job

    schedule = Scheduler(parse_schedule(config.graph_schedule),
                         built=lambda: communities.store.state().get('built', ''),
                         changed=communities.changed, run=rebuild)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        schedule.start()
        yield
        schedule.stop()
        kernels.close()

    def auth(authorization: str = Header('')):
        expected = f'Bearer {config.token}'
        if not secrets.compare_digest(authorization.encode(), expected.encode()):
            raise HTTPException(401)

    app = FastAPI(title='zk-sidecar', version=__version__, dependencies=[Depends(auth)],
                  docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.kernels = kernels

    @app.get('/health')
    def health():
        return {'ok': True, 'version': __version__, 'uptime_s': round(time.monotonic() - started, 1)}

    @app.get('/config')
    def get_config():
        return {**config.public(), 'file_types': sorted(KINDS), 'media_types': sorted(VIDEO | AUDIO)}

    @app.get('/jobs/{job_id}')
    def get_job(job_id: str):
        if not (job := jobs.get(job_id)):
            raise HTTPException(404, 'no such job')
        return job.public()

    @app.get('/sources')
    def list_sources():
        return [{'slug': s.slug, 'title': s.meta.get('title', s.slug), 'kind': s.meta.get('kind'),
                 'note': sources.store.rel(s.note)} for s in sources.store.all()]

    @app.post('/sources/file', status_code=202)
    async def add_file(request: Request, name: str = Query(..., min_length=1)):
        name = Path(name).name
        if not kind_of(name) and not is_media(name):
            raise HTTPException(400, f'Unsupported file type. Use one of: {", ".join(sorted(KINDS) + sorted(VIDEO | AUDIO))}')
        data = await request.body()
        if not data:
            raise HTTPException(400, 'The file is empty.')
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, 'The file is larger than 500 MB.')
        return jobs.submit('add-file', lambda job: sources.add_file(job, name, data)).public()

    @app.post('/sources/path', status_code=202)
    def add_path(body: PathIn):
        """A video or audio file on this machine, copied without passing through the plugin."""
        path = Path(body.path).expanduser()
        if not path.is_absolute() or not path.is_file():
            raise HTTPException(400, 'No file at that path.')
        if not is_media(path.name):
            raise HTTPException(400, 'Only video and audio files are added by path.')
        return jobs.submit('add-file', lambda job: sources.add_media(job, path.name, path=path)).public()

    @app.post('/sources/video', status_code=202)
    def add_video(body: UrlIn):
        try:
            url = check_url(body.url)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return jobs.submit('add-video', lambda job: sources.add_video_url(job, url)).public()

    @app.post('/sources/url', status_code=202)
    def add_url(body: UrlIn):
        try:
            url = check_url(body.url)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return jobs.submit('add-url', lambda job: sources.add_url(job, url)).public()

    def existing(slug: str):
        try:
            return sources.store.get(slug)
        except KeyError:
            raise HTTPException(404, 'no such source') from None

    @app.post('/sources/{slug}/recapture', status_code=202)
    def recapture(slug: str):
        src = existing(slug)
        if src.meta.get('kind') != 'web':
            raise HTTPException(400, 'Only web pages can be captured again.')
        return jobs.submit('recapture', lambda job: sources.recapture(job, slug)).public()

    @app.post('/sources/{slug}/summarise', status_code=202)
    def summarise(slug: str):
        existing(slug)
        return jobs.submit('summarise', lambda job: sources.resummarise(job, slug)).public()

    @app.get('/sources/{slug}/outline')
    def source_outline(slug: str):
        """The work's own contents, its page count for a PDF, and the parts it has."""
        src = existing(slug)
        try:
            entries = [e.public() for e in outline(src)]
        except Exception as e:  # noqa: BLE001 - a damaged file still lets you add pages or passages
            entries, error = [], f'Could not read the contents: {e}'
        else:
            error = ''
        path = original(src)
        out = {'slug': slug, 'title': src.meta.get('title', slug), 'kind': src.meta.get('kind'),
               'note': sources.store.rel(src.note), 'entries': entries, 'error': error,
               'parts': [{'title': p.meta.get('title', p.slug), 'note': sources.store.rel(p.note),
                          **{k: p.meta[k] for k in ('pages', 'ref', 'at', 'kind') if p.meta.get(k)}}
                         for p in sources.parts.all(src)]}
        if src.meta.get('kind') == 'pdf' and path:
            out['pages'] = page_count(path)
        return out

    @app.post('/sources/{slug}/parts', status_code=202)
    def add_parts(slug: str, body: PartsIn):
        existing(slug)
        specs = [Spec(p.title, p.pages, p.ref, p.text, p.at) for p in body.parts]
        for s in specs:
            if not (s.text.strip() or s.pages or s.ref):
                raise HTTPException(400, 'Each part needs a section, a page range or a passage.')
        return jobs.submit('add-parts', lambda job: sources.add_parts(job, slug, specs)).public()

    @app.post('/sources/{slug}/parts/{part}/summarise', status_code=202)
    def summarise_part(slug: str, part: str):
        src = existing(slug)
        try:
            p = sources.parts.get(src, part)
        except KeyError:
            raise HTTPException(404, 'no such part') from None
        if p.meta.get('kind') == 'passage':
            raise HTTPException(400, 'Passages are quoted whole, so they have no summary.')
        return jobs.submit('summarise', lambda job: sources.resummarise_part(job, slug, part)).public()

    @app.post('/works')
    def add_work(body: WorkIn):
        try:
            src = sources.add_work(body.model_dump())
        except PartError as e:
            raise HTTPException(400, str(e)) from None
        return {'slug': src.slug, 'note': sources.store.rel(src.note)}

    @app.get('/lookup')
    def look_up(isbn: str = '', doi: str = ''):
        try:
            if isbn:
                return lookup.by_isbn(isbn)
            if doi:
                return lookup.by_doi(doi)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except lookup.NotFound as e:
            raise HTTPException(404, str(e)) from None
        except OSError as e:
            raise HTTPException(502, f'The lookup failed: {e}') from None
        raise HTTPException(400, 'Give an ISBN or a DOI.')

    @app.get('/kernels')
    def list_kernels():
        return {'kernels': kernels.kernels(), 'running': kernels.status(),
                'python': str(kernels.env.python), 'python_ready': not kernels.env.needs_setup()}

    @app.post('/runs', status_code=202)
    def start_run(body: RunIn):
        if not body.code.strip():
            raise HTTPException(400, 'There is no code to run.')
        try:
            return kernels.run(body.path, body.code, body.kernel, body.language).public()
        except KernelError as e:
            raise HTTPException(400, str(e)) from None

    @app.get('/runs/{run_id}')
    def get_run(run_id: str, since: int = -1, wait: float = Query(0, ge=0, le=10)):
        if not (run := kernels.get(run_id)):
            raise HTTPException(404, 'no such run')
        return run.wait(since, wait) if wait else run.public()

    def on_kernels(action):
        def route(body: KernelIn):
            try:
                return {'kernels': action(body.path, body.kernel)}
            except KernelError as e:
                raise HTTPException(400, str(e)) from None
        return route

    @app.get('/models')
    def models():
        """What the model API offers, so the settings can say if the chosen model is missing."""
        try:
            names = config.models()
        except Exception as e:  # noqa: BLE001  any failure means the API isn't reachable
            return {'ok': False, 'error': f'{config.where()} did not answer: {e}', 'models': [],
                    'model': config.llm_model, 'found': False}
        return {'ok': True, 'error': '', 'models': names, 'model': config.llm_model,
                'found': config.llm_model in names}

    @app.get('/graph/status')
    def graph_status():
        job = rebuilding[0].public() if rebuilding else None
        return {**communities.status(), 'schedule': config.graph_schedule, 'job': job}

    @app.post('/graph/rebuild', status_code=202)
    def graph_rebuild(body: RebuildIn):
        return rebuild(body.force).public()

    @app.get('/graph')
    def graph_view():
        return communities.view()

    @app.get('/graph/renames')
    def graph_renames():
        return communities.renames()

    @app.post('/graph/notes')
    def graph_notes():
        communities.refresh_notes()
        return {'ok': True}

    app.post('/kernels/interrupt')(on_kernels(kernels.interrupt))
    app.post('/kernels/restart')(on_kernels(kernels.restart))
    app.post('/kernels/shutdown')(on_kernels(kernels.shutdown))

    return app

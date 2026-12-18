"""Videos and audio as sources: download, transcript, text.

- Links download with yt-dlp, which the user installs. With ffmpeg on PATH, the best video
  and audio up to 1080p are merged into one MP4. Without it, the best single file is kept.
- The creator's own subtitles are the transcript when the site has them. A site's automatic
  captions are not used: Whisper does better.
- Otherwise faster-whisper transcribes the speech on this machine. On the GPU when CUDA 12's
  cuBLAS and cuDNN load (the `video-gpu` extra), else on the CPU. On the CPU,
  large-v3-turbo runs at about 3.6x real time on 32 cores: an hour of talk in about 17 minutes.
- The transcript is kept as WebVTT (transcript.vtt). content.md holds the same words as
  paragraphs, each starting with its time, for search, summaries and the graph.
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import re
import shutil
import site
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

VIDEO = {'.mp4', '.webm', '.mov', '.mkv', '.m4v', '.ogv'}
AUDIO = {'.mp3', '.m4a', '.wav', '.ogg', '.opus', '.flac'}
#: Sites whose links are videos, not pages to save. Other links can be added as videos by choice.
VIDEO_HOSTS = re.compile(r'^https?://(?:[\w-]+\.)*(?:youtube\.com|youtu\.be|vimeo\.com|dailymotion\.com|twitch\.tv|'
                         r'ted\.com|bilibili\.com|archive\.org)/', re.I)
YTDLP_HELP = 'https://github.com/yt-dlp/yt-dlp#installation'
WHISPER_HELP = "Transcribing needs the video extra: uv pip install -e 'sidecar[video]' (make setup installs it)"
#: A paragraph of the text gathers this many seconds of speech, then ends at a sentence.
PARAGRAPH_S = 45


class VideoError(RuntimeError):
    pass


@dataclass
class Cue:
    start: float
    end: float
    text: str


def is_media(name: str) -> bool:
    return Path(name).suffix.lower() in VIDEO | AUDIO


def media_kind(name: str) -> str:
    return 'audio' if Path(name).suffix.lower() in AUDIO else 'video'


def is_video_link(url: str) -> bool:
    return bool(VIDEO_HOSTS.match(url)) or Path(url.split('?', 1)[0]).suffix.lower() in VIDEO | AUDIO


# ---- time and WebVTT

def stamp(t: float, vtt: bool = True) -> str:
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    if vtt:
        return f'{h:02d}:{m:02d}:{s:02d}.{ms:03d}'
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def to_vtt(cues: list[Cue]) -> str:
    out = ['WEBVTT', '']
    for c in cues:
        out += [f'{stamp(c.start)} --> {stamp(c.end)}', c.text, '']
    return '\n'.join(out)


_TIME = re.compile(r'(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})')
_TAG = re.compile(r'<[^>]+>')


def _seconds(m: re.Match) -> float:
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms) / 1000


def parse_vtt(text: str) -> list[Cue]:
    """Cues from WebVTT or SRT. Styling tags go, and a line repeated from the cue before (as
    scrolling captions do) is kept once."""
    cues: list[Cue] = []
    for block in re.split(r'\n\s*\n', text.replace('\r\n', '\n')):
        lines = [x for x in block.strip().split('\n') if x.strip()]
        at = next((i for i, x in enumerate(lines) if '-->' in x), None)
        if at is None:
            continue
        times = list(_TIME.finditer(lines[at]))
        if len(times) < 2:
            continue
        body = [_TAG.sub('', x).strip() for x in lines[at + 1:]]
        body = [x for x in body if x]
        if cues and body and body[0] == cues[-1].text.split('\n')[-1]:
            body = body[1:]
        if body:
            cues.append(Cue(_seconds(times[0]), _seconds(times[1]), ' '.join(body).replace('&amp;', '&').replace('&gt;', '>').replace('&lt;', '<')))
    return cues


#: Sound tags in captions: [ MUSIC ], [Applause], (LAUGHTER), ♪. Not speech, and a bracket
#: would read like a time in the text.
_SOUND = re.compile(r'\[[^\]]{1,40}\]|\([A-Z][A-Z ]{2,30}\)|♪+')


def spoken(text: str) -> str:
    return re.sub(r'\s{2,}', ' ', _SOUND.sub(' ', text)).strip(' -')


def paragraphs(cues: list[Cue], every: float = PARAGRAPH_S, pause: float = 8.0) -> str:
    """The transcript as paragraphs, each starting with its time: [mm:ss] text. A paragraph
    ends at the first sentence end after `every` seconds, or at a pause in the speech."""
    out: list[str] = []
    cur: list[str] = []
    start = 0.0
    prev: Cue | None = None
    for c in cues:
        c = Cue(c.start, c.end, spoken(c.text))
        if not c.text:
            continue
        if cur and prev and (c.start - prev.end >= pause or
                             (c.start - start >= every and re.search(r'[.!?]["”)\]]?$', prev.text.strip()))):
            out.append(f'[{stamp(start, False)}] ' + ' '.join(cur))
            cur = []
        if not cur:
            start = c.start
        cur.append(c.text.strip())
        prev = c
    if cur:
        out.append(f'[{stamp(start, False)}] ' + ' '.join(cur))
    return '\n\n'.join(out)


# ---- downloading

def find_ytdlp() -> str:
    return shutil.which('yt-dlp') or ''


def _run(cmd: list[str], timeout: float) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise VideoError('yt-dlp took too long.') from None
    if p.returncode != 0:
        lines = [x for x in p.stderr.strip().splitlines() if x.startswith('ERROR')] or p.stderr.strip().splitlines()[-1:]
        raise VideoError(f'yt-dlp: {lines[-1].removeprefix("ERROR: ") if lines else "failed"}')
    return p.stdout


@dataclass
class Fetched:
    path: Path
    info: dict
    subtitles: Path | None  # the creator's subtitles, as WebVTT
    sub_lang: str


def subtitle_lang(info: dict) -> str:
    """The creator's subtitles to use: in the video's language, else English. '' if none."""
    subs = {k: v for k, v in (info.get('subtitles') or {}).items() if k != 'live_chat'}
    if not subs:
        return ''
    lang = (info.get('language') or '').lower()
    for want in (lang, 'en'):
        if not want:
            continue
        for k in subs:
            if k.lower() == want or k.lower().startswith(want + '-'):
                return k
    return next(iter(subs)) if len(subs) == 1 else ''


def fetch(url: str, folder: Path, step: Callable[[str], None] = lambda s: None, ytdlp: str = '') -> Fetched:
    """Download a video and the creator's subtitles into folder, as original.<ext>."""
    ytdlp = ytdlp or find_ytdlp()
    if not ytdlp:
        raise VideoError(f'yt-dlp is not installed. Install it ({YTDLP_HELP}), then add the video again.')
    folder.mkdir(parents=True, exist_ok=True)
    step('reading the link')
    info = json.loads(_run([ytdlp, '--no-playlist', '-J', '--', url], 120))
    if info.get('_type') == 'playlist':
        raise VideoError('That link is a playlist. Add its videos one at a time.')
    if info.get('is_live'):
        raise VideoError('That video is live. Add it once it has ended.')
    (folder / '.info.json').write_text(json.dumps(info))
    lang = subtitle_lang(info)
    fmt = 'bv*[height<=1080]+ba/b[height<=1080]/b' if shutil.which('ffmpeg') else 'b[height<=1080]/b'
    cmd = [ytdlp, '--no-playlist', '--load-info-json', str(folder / '.info.json'), '-f', fmt, '--merge-output-format', 'mp4',
           '-o', str(folder / 'original.%(ext)s'), '--no-progress', '--no-part']
    if lang:
        cmd += ['--write-subs', '--sub-langs', lang, '--sub-format', 'vtt/srt/best', '--convert-subs', 'vtt'] if shutil.which('ffmpeg') \
            else ['--write-subs', '--sub-langs', lang, '--sub-format', 'vtt']
    step('downloading')
    _run(cmd, 4 * 3600)
    (folder / '.info.json').unlink(missing_ok=True)
    media = [p for p in folder.glob('original.*') if p.suffix.lower() in VIDEO | AUDIO]
    if not media:
        raise VideoError('yt-dlp finished without a video file.')
    subs = next(iter(sorted(folder.glob('original.*.vtt'))), None)
    return Fetched(media[0], info, subs, lang if subs else '')


# ---- transcribing

@cache
def _gpu_libs() -> bool:
    """Load CUDA 12's cuBLAS and cuDNN from pip packages, for CTranslate2. False if missing."""
    names = ('nvidia/cublas/lib/libcublasLt.so.12', 'nvidia/cublas/lib/libcublas.so.12', 'nvidia/cudnn/lib/libcudnn*.so.9')
    if os.name == 'nt':
        names = ('nvidia/cublas/bin/cublasLt64_12.dll', 'nvidia/cublas/bin/cublas64_12.dll', 'nvidia/cudnn/bin/cudnn*64_9.dll')
    # Each library on its own: a CUDA 13 install has cuDNN 9 but not cuBLAS 12.
    for pat in names:
        loaded = False
        for sp in site.getsitepackages():
            for f in sorted(glob.glob(os.path.join(sp, pat))):
                try:
                    ctypes.CDLL(f, mode=getattr(ctypes, 'RTLD_GLOBAL', 0))
                    loaded = True
                except OSError:
                    pass
        if not loaded:
            return False
    return True


@cache
def _model(name: str, device: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise VideoError(WHISPER_HELP) from None
    if device in ('auto', 'cuda'):
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0 and _gpu_libs():
                return WhisperModel(name, device='cuda', compute_type='float16'), 'GPU'
        except Exception:  # noqa: BLE001 - any GPU trouble falls back to the CPU
            if device == 'cuda':
                raise
    return WhisperModel(name, device='cpu', compute_type='int8'), 'CPU'


def transcribe(path: Path, model: str = 'large-v3-turbo', device: str = 'auto',
               progress: Callable[[float], None] = lambda f: None) -> tuple[list[Cue], str, str]:
    """Cues of the speech in a media file, its language, and how it was transcribed."""
    m, where = _model(model, device)
    segments, info = m.transcribe(str(path), vad_filter=True, condition_on_previous_text=False)
    cues = []
    for s in segments:
        if s.text.strip():
            cues.append(Cue(s.start, s.end, s.text.strip()))
        if info.duration:
            progress(min(s.end / info.duration, 1.0))
    return cues, info.language, f'faster-whisper {model} ({where})'


def duration(info: dict, cues: list[Cue]) -> float:
    return float(info.get('duration') or (cues[-1].end if cues else 0))

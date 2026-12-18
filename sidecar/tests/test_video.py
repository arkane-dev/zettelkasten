import json
import os
import shutil
from pathlib import Path

import pytest

from zk_sidecar.sources import video as media
from zk_sidecar.sources.service import TRANSCRIPT
from zk_sidecar.sources.store import CONTENT

from .test_sources import Clock, FakeLLM, clock, llm, pages, read_note, run, service  # noqa: F401

VTT = """WEBVTT
Kind: captions

00:00:01.000 --> 00:00:04.500
<c>Our planet sits</c> inside a bubble.

00:00:04.500 --> 00:00:09.000 align:start
Our planet sits inside a bubble.
It is called the magnetosphere.

2
00:00:50.000 --> 00:00:52.250
It turns the solar wind aside &amp; keeps us safe.
"""


def test_parse_vtt_drops_tags_and_repeats():
    cues = media.parse_vtt(VTT)
    assert [c.text for c in cues] == ['Our planet sits inside a bubble.', 'It is called the magnetosphere.',
                                      'It turns the solar wind aside & keeps us safe.']
    assert cues[0].start == 1.0 and cues[2].end == 52.25
    again = media.parse_vtt(media.to_vtt(cues))
    assert [(c.start, c.end, c.text) for c in again] == [(c.start, c.end, c.text) for c in cues]


def test_srt_and_paragraphs():
    srt = '1\n00:00:00,500 --> 00:00:02,000\nHello there.\n\n2\n01:02:03,000 --> 01:02:05,000\nLater on.\n'
    cues = media.parse_vtt(srt)
    assert cues[1].start == 3723.0
    assert media.paragraphs(cues) == '[00:00] Hello there.\n\n[1:02:03] Later on.'
    assert media.stamp(3723.5) == '01:02:03.500'
    sound = [media.Cue(0, 1, '[ MUSIC ] Welcome - to the talk.'), media.Cue(1, 2, '♪ ♪'), media.Cue(2, 3, '(APPLAUSE) Thanks.')]
    assert media.paragraphs(sound) == '[00:00] Welcome - to the talk. Thanks.'


def test_subtitle_lang():
    assert media.subtitle_lang({'language': 'de', 'subtitles': {'en': [], 'de-DE': []}}) == 'de-DE'
    assert media.subtitle_lang({'subtitles': {'en-US': [], 'fr': []}}) == 'en-US'
    assert media.subtitle_lang({'subtitles': {'live_chat': []}}) == ''
    assert media.subtitle_lang({'subtitles': {'fr': []}}) == 'fr'
    assert media.subtitle_lang({'subtitles': {'fr': [], 'es': []}}) == ''


def test_video_links():
    assert media.is_video_link('https://youtu.be/abc') and media.is_video_link('https://www.youtube.com/watch?v=x')
    assert media.is_video_link('https://example.com/talk.mp4?x=1')
    assert not media.is_video_link('https://example.com/post')


def fake_transcribe(path, model, device, progress):
    progress(0.5)
    return [media.Cue(0, 3, 'Damson jam needs equal weights of fruit and sugar.'), media.Cue(3, 6, 'Stir it often.')], 'en', 'fake whisper'


def test_add_video_file_transcribes_and_summarises(service, tmp_path, llm, monkeypatch):
    monkeypatch.setattr(media, 'transcribe', fake_transcribe)
    job = run(service.add_file, 'Jam_talk.mp4', b'not really a video')
    assert not job.warning, job.warning
    meta, body = read_note(tmp_path, job)
    assert meta['kind'] == 'video' and meta['transcript'] == 'fake whisper' and meta['language'] == 'en' and meta['duration'] == 6
    folder = (tmp_path / job.note).parent
    assert '![[' in body and 'original.mp4' in body and 'Summary number' in body
    assert (folder / CONTENT).read_text().startswith('[00:00] Damson jam')
    assert media.parse_vtt((folder / TRANSCRIPT).read_text())[1].text == 'Stir it often.'
    assert 'Damson jam' in llm.calls[0][1]
    assert run(service.add_file, 'again.mp4', b'not really a video').duplicate


def test_add_video_file_by_path_without_whisper(service, tmp_path, monkeypatch):
    def missing(*a):
        raise media.VideoError(media.WHISPER_HELP)
    monkeypatch.setattr(media, 'transcribe', missing)
    src = tmp_path / 'outside' / 'lecture.m4a'
    src.parent.mkdir()
    src.write_bytes(b'audio')
    job = run(lambda j: service.add_media(j, src.name, path=src))
    assert 'video extra' in job.warning
    meta, body = read_note(tmp_path, job)
    assert meta['kind'] == 'audio' and 'No transcript' in body


def test_add_video_link_uses_creators_subtitles(service, tmp_path, llm, monkeypatch):
    def fetch(url, folder, step, ytdlp):
        step('downloading')
        (folder / 'original.mp4').write_bytes(b'v')
        (folder / 'original.en.vtt').write_text(VTT)
        info = {'title': 'Earth: a magnetic bubble', 'webpage_url': 'https://www.youtube.com/watch?v=abc',
                'channel': 'NASA', 'upload_date': '20240102', 'duration': 53}
        return media.Fetched(folder / 'original.mp4', info, folder / 'original.en.vtt', 'en')
    monkeypatch.setattr(media, 'fetch', fetch)
    monkeypatch.setattr(media, 'transcribe', lambda *a: pytest.fail('should use the subtitles'))
    job = run(service.add_video_url, 'https://youtu.be/abc')
    meta, body = read_note(tmp_path, job)
    assert meta['url'] == 'https://www.youtube.com/watch?v=abc' and meta['link'] == 'https://youtu.be/abc'
    assert meta['transcript'] == 'subtitles from the site (en)' and meta['channel'] == 'NASA' and meta['published'] == '2024-01-02'
    assert 'Saved from <https://www.youtube.com/watch?v=abc>' in body
    folder = (tmp_path / job.note).parent
    assert not (folder / '.subtitles.vtt').exists() and (folder / TRANSCRIPT).exists()
    assert run(service.add_video_url, 'https://youtu.be/abc').duplicate


def test_missing_ytdlp_says_where_to_get_it(tmp_path, monkeypatch):
    monkeypatch.setattr(media, 'find_ytdlp', lambda: '')
    with pytest.raises(media.VideoError, match='yt-dlp is not installed'):
        media.fetch('https://youtu.be/x', tmp_path)


@pytest.mark.skipif(not os.environ.get('ZK_VIDEO_SAMPLE'), reason='set ZK_VIDEO_SAMPLE to a short video with speech')
def test_live_whisper():
    cues, lang, how = media.transcribe(Path(os.environ['ZK_VIDEO_SAMPLE']), device=os.environ.get('ZK_WHISPER_DEVICE', 'auto'))
    assert lang == 'en' and len(cues) > 5 and 'faster-whisper' in how
    print(how, len(cues), cues[0].text)

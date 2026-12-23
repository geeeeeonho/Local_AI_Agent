"""Regression checks for repeated work, independent of machine speed."""
from types import SimpleNamespace

from core.tools import asr_review, subtitles
from services.tools import languages, translation, subtitles as service
from test_subtitles import _service, _wav, fake_engine  # noqa: F401
from test_translation_speed import Model, _service as translator


def test_linked_sentence_checks_numbers_once_per_audit(monkeypatch):
    calls = []
    original = languages._check_numbers

    def check(source, answer):
        calls.append(source)
        return original(source, answer)

    monkeypatch.setattr(languages, '_check_numbers', check)
    units = [translation.Piece(i, 'and again,', '', int(i < 99), int(i > 0)) for i in range(100)]
    memory = translation.TranslationMemory()
    memory.source_language = 'English'
    memory.target = 'Korean'
    memory.allow_sentence_moves = True
    answers = dict.fromkeys(range(100), '그리고 다시,')
    assert not translation._audit(units, answers, memory, set())
    assert len(calls) == 1
    answers[1] = '다시 한번,'
    translation._audit(units, answers, memory, set(), only=[1])
    assert len(calls) == 2


def test_vad_preserves_overlap_counts_and_input_order():
    words = [subtitles.Word(a, b, ' x') for a, b in [(2500, 2700), (0, 180), (60, 210), (50, 50)]]
    spans = [(1800, 3100), (0, 1000), (200, 1250), (4000, 5100), (1, 15)]
    expected = [(a, b) for a, b in spans if b-a >= 1000 and
                sum(max(0, min(b, w.end)-max(a, w.start)) for w in words) < (b-a)*0.3]
    assert asr_review.unrecognized_speech([SimpleNamespace(words=words)],
                                          [(a, b, 0, 0) for a, b in spans]) == expected


def test_warm_preserves_pending_results_and_bounds_audio(tmp_path, fake_engine, monkeypatch):
    monkeypatch.setattr(service, 'CACHE_ENTRIES', 2)
    monkeypatch.setattr(service, 'WARM_BATCH', 2)
    app = _service(tmp_path, fake_engine)
    source = app.work_dir / 'folder' / 'source.srt'
    source.parent.mkdir(parents=True)
    source.write_text('pending')
    files = [_wav(tmp_path / f'{i}.wav') for i in range(5)]
    original = fake_engine.transcribe_many
    sizes = []

    def recognize(paths, *args, **kwargs):
        sizes.append(len(paths))
        assert len(list(app.work_dir.glob('*/input.wav'))) <= 2
        return original(paths, *args, **kwargs)

    monkeypatch.setattr(fake_engine, 'transcribe_many', recognize)
    options = service.Options(model='large-v3-turbo', quality='fast', language='English', glossary='Sato = 사토')
    batch = app.make_many(files, options)
    assert sizes == [2, 2, 1]
    assert len(batch.results) == len(files)
    assert all(result.reused for _, result in batch.results)
    assert source.read_text() == 'pending'
    assert len(list(app.work_dir.glob('*/transcript.json'))) == 2
    assert not list(app.work_dir.glob('*/input.wav'))


def test_folder_resume_skips_recognition_but_restores_copies(tmp_path, monkeypatch):
    folder, out = tmp_path / 'input', tmp_path / 'output'
    folder.mkdir()
    out.mkdir()
    for stem in ('first', 'second'):
        _wav(folder / (stem + '.wav'))
        (out / (stem + '.ko.srt')).write_text('done')
    media = service.FolderMedia(None, service.Options(model='large-v3-turbo'), main_name=False)
    calls = []
    monkeypatch.setattr(media, 'warm', lambda paths, **kw: calls.extend(paths))
    result = translator(tmp_path, Model()).translate_folder(folder, output_dir=out, media=media)
    assert not calls
    assert len(result.skipped) == 2
    assert len(list(out.glob('*.wav'))) == 2


def test_bad_transcript_invalidates_dependent_reviews(tmp_path, fake_engine):
    app = _service(tmp_path, fake_engine)
    options = service.Options(model='large-v3-turbo', quality='fast')
    media = _wav(tmp_path / 'bad.wav')
    work = app.work_dir / app._key(media, options)
    work.mkdir(parents=True)
    (work / 'transcript.json').write_text('{"data":null}')
    review = work / service._review_cache(service.Options(model='large-v3-turbo', quality='balanced'))
    review.write_text('stale')
    assert not app.make(media, options).reused
    assert not review.exists()


def test_webvtt_without_identifiers_translates_every_cue(tmp_path):
    cues = [subtitles.Cue(i*2500, i*2500+1700, (line,))
            for i, line in enumerate(['Sato smiled.', 'The sky is blue.', 'Sato left.']*10)]
    path = tmp_path / 'film.vtt'
    path.write_text(subtitles.to_vtt(cues), encoding='utf-8')
    result = translator(tmp_path, Model()).translate_file(
        path, model='m:1', source_language='English', target='한국어', pre_review=True)
    actual = subtitles.parse(result.text)
    assert [(c.start, c.end) for c in actual] == [(c.start, c.end) for c in cues]
    assert [c.text for c in actual] == ['사토 웃었다.', '하늘이 파랗다.', '사토 떠났다.']*10


def test_vtt_block_words_are_dialogue_inside_a_cue():
    from core.tools.translation import prepare
    source = ('WEBVTT\r\n\r\nNOTE hidden\r\ninternal note\r\n\r\n'
              'cue-a\r\n00:01.000 --> 00:02.000\r\nNOTE this line\r\nLast line\r\n\r\n'
              '00:02.000 --> 00:04.000\r\nHello!\r\n')
    assert [s.text for s in prepare(source, '.vtt').segments] == ['NOTE this line', 'Last line', 'Hello!']

"""여러 파일은 단계별로 묶어서: 오디오 추출 병렬 → 인식을 whisper 한 번에 → 재확인을 whisper 한 번에 → 번역.

파일마다 '추출 → 인식 → 재확인 → 번역'을 차례로 하면 whisper 모델을 파일마다 두 번 올리고, 번역 LLM과
whisper가 번갈아 GPU를 차지했다.
"""
from test_subtitles import FakeTranslator, _service, _wav, fake_engine  # noqa: F401


def _spy(engine, monkeypatch):
    calls = []
    real = engine.transcribe_many

    def counted(audios, model, **options):
        calls.append(len(list(audios)))
        return real(audios, model, **options)
    monkeypatch.setattr(engine, 'transcribe_many', counted)
    return calls


def test_many_files_load_the_speech_model_a_few_times_not_twice_per_file(tmp_path, fake_engine, monkeypatch):
    from services.tools.subtitles import Options, Translate
    monkeypatch.setenv('FAKE_SCENARIO', 'loop')                # 재확인할 의심 구간이 생기게
    folder = tmp_path / 'show'
    folder.mkdir()
    for index in range(5):
        _wav(folder / ('ep%d.wav' % index))
    calls = _spy(fake_engine, monkeypatch)
    batch = _service(tmp_path, fake_engine, FakeTranslator()).make_folder(
        folder, Options(model='large-v3-turbo'), translate=Translate(target='한국어', model='m:1'))
    assert len(batch.results) == 5 and not batch.failed
    assert calls[0] == 5                                       # 인식: 다섯 파일을 한 번에
    assert len(calls) <= 2                                     # + 재확인 한 번(예전: 파일마다 2번 = 10번)


def test_results_are_the_same_as_one_file_at_a_time(tmp_path, fake_engine, monkeypatch):
    from services.tools.subtitles import Options
    monkeypatch.setenv('FAKE_SCENARIO', 'loop')
    first, second = _wav(tmp_path / 'a.wav'), _wav(tmp_path / 'b.wav')
    together = _service(tmp_path / 'x', fake_engine).make_many([first, second], Options(model='large-v3-turbo'),
                                                                skip_existing=False)
    alone_dir = tmp_path / 'alone'
    alone_dir.mkdir()
    single = _wav(alone_dir / 'a.wav')
    alone = _service(tmp_path / 'y', fake_engine).make(single, Options(model='large-v3-turbo'))
    assert [cue.text for cue in together.results[0][1].cues] == [cue.text for cue in alone.cues]
    assert together.results[0][1].decisions == alone.decisions


def test_a_file_that_cannot_be_read_does_not_stop_the_others(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    good = [_wav(tmp_path / 'a.wav'), _wav(tmp_path / 'b.wav')]
    broken = tmp_path / 'c.mp4'
    broken.write_bytes(b'not a video')
    batch = _service(tmp_path, fake_engine).make_many(good + [broken], Options(model='large-v3-turbo', quality='fast'))
    assert [path.name for path, _ in batch.results] == ['a.wav', 'b.wav']
    assert [path.name for path, _ in batch.failed] == ['c.mp4']

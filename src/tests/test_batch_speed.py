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


def test_one_unreadable_file_does_not_make_the_whole_batch_run_again(tmp_path, fake_engine, monkeypatch):
    """읽지 못한 파일 하나 때문에 묶음 전체를 CPU로, 다시 파일마다 인식했다."""
    from services.tools.subtitles import Options
    files = [_wav(tmp_path / 'a.wav'), _wav(tmp_path / 'empty.wav', seconds=0), _wav(tmp_path / 'c.wav')]
    calls = _spy(fake_engine, monkeypatch)
    batch = _service(tmp_path, fake_engine).make_many(files, Options(model='large-v3-turbo', quality='fast'))
    assert [path.name for path, _ in batch.results] == ['a.wav', 'c.wav']
    assert [path.name for path, _ in batch.failed] == ['empty.wav']
    assert calls == [3, 1]                                     # 묶음 한 번 + 읽지 못한 파일만 다시


def test_partial_results_keep_each_files_own_speech_map(tmp_path, fake_engine, monkeypatch):
    """읽지 못한 파일은 'processing' 줄이 없다. 순서로 세면 뒤 파일의 VAD 대응표가 한 칸씩 밀린다."""
    import pytest
    from core.tools import speech
    from integrations.speech.engine import PartialTranscription, Status
    monkeypatch.setenv('FAKE_VAD_LOG', '1')
    monkeypatch.setattr(fake_engine, 'vad_available', lambda: True)
    # GPU 빌드가 일부를 끝냈으면 CPU로 전체를 다시 돌리지 않는다
    monkeypatch.setattr(fake_engine, 'status', lambda **_: Status(('cuda', 'cpu'), models=('large-v3-turbo',)))
    cli, used = fake_engine.cli('cpu'), []
    monkeypatch.setattr(fake_engine, 'cli', lambda build: used.append(build) or cli)
    files = [_wav(tmp_path / 'empty.wav', seconds=0), _wav(tmp_path / 'b.wav'), _wav(tmp_path / 'c.wav')]
    with pytest.raises(PartialTranscription) as caught:
        fake_engine.transcribe_many(files, 'large-v3-turbo', work=tmp_path / 'w')
    first, second, third = caught.value.transcripts
    assert first is None and set(used) == {'cuda'}
    assert len(second.data[speech.VAD_MAP_KEY]) == len(third.data[speech.VAD_MAP_KEY]) == 2

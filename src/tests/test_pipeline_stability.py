"""파이프라인 안정성: 특수 문자 경로, 중간 취소 후 이어하기, 깨진 자막이 섞인 폴더 검수."""
from test_subtitles import FakeTranslator, _service, _wav, fake_engine  # noqa
from core.tools.subtitles import Cue, to_srt


def _tree(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())


def test_korean_spaces_and_brackets_in_paths(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    folder = tmp_path / '내 영상 [2024] (최종)'
    (folder / '1화 – 시작').mkdir(parents=True)
    _wav(folder / '1화 – 시작' / '에피소드 [01].wav'); _wav(folder / "it's #2.wav")
    batch = _service(tmp_path, fake_engine, FakeTranslator()).make_folder(
        folder, Options(model='large-v3-turbo', quality='fast'), translate=Translate(target='한국어', model='m:1'))
    assert len(batch.results) == 2 and not batch.failed, batch.failed
    assert '1화 – 시작/에피소드 [01].srt' in _tree(batch.output)


def test_cancel_in_the_middle_then_resume(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    folder = tmp_path / 'show'; folder.mkdir()
    for i in range(4):
        _wav(folder / ('ep%d.wav' % i))
    service = _service(tmp_path, fake_engine, FakeTranslator())
    seen = []
    stop = lambda: len(seen) >= 2
    try:
        service.make_folder(folder, Options(model='large-v3-turbo', quality='fast'),
                            translate=Translate(target='한국어', model='m:1'),
                            on_file=lambda i, n, p: seen.append(p), cancelled=stop)
    except InterruptedError:
        pass
    out = tmp_path / 'show.ko'
    assert not [p for p in out.rglob('*') if p.name.startswith('.') and p.name.endswith('.part')]  # 반쯤 쓴 사본 없음
    again = service.make_folder(folder, Options(model='large-v3-turbo', quality='fast'),
                                translate=Translate(target='한국어', model='m:1'))
    assert not again.failed and len(again.results) + len(again.skipped) == 4
    assert sum(1 for p in out.iterdir() if p.suffix == '.wav') == 4


def test_broken_subtitles_in_a_review_folder_are_reported_and_others_continue(tmp_path, fake_engine):
    from services.tools.subtitles import scan_subtitles
    folder = tmp_path / 'docs'; folder.mkdir()
    (folder / 'good.srt').write_text(to_srt([Cue(0, 1200, ('So we went',)), Cue(1300, 2600, ('to the market.',))]),
                                     encoding='utf-8')
    (folder / 'empty.srt').write_text('', encoding='utf-8')
    (folder / 'garbage.srt').write_bytes(b'\xff\xfe\x00garbage')
    batch = _service(tmp_path, fake_engine).review_many(scan_subtitles(folder), None, sync=False, folder=folder)
    assert [p.name for p, _ in batch.results] == ['good.srt']
    assert {p.name for p, _ in batch.failed} == {'empty.srt', 'garbage.srt'}

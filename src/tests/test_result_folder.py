"""폴더를 번역하면 원본 폴더는 그대로 두고 옆의 '폴더명.ko'에 깔끔하게 정리한다.

예전 자막 화면은 '파일 이름도 번역'을 켜면 원본 영상·음성의 이름을 바꿨고, 자막을 원본 폴더에 썼다.
이제 결과 폴더 하나에 번역·원어 자막과 영상·음성 사본(번역 이름)이 같은 구조로 들어가고, 하위 폴더 이름도
번역할 수 있다.
"""
from test_subtitles import FakeTranslator, GlossaryModel, _service, _translator, _wav, fake_engine  # noqa: F401

DIRS = {'season 1': '시즌 1', 'season 1/extra': '부록'}
NAMES = {'pilot': '첫 화', 'finale': '마지막 화'}


class NamingTranslator(FakeTranslator):
    """FakeTranslator + 파일·폴더 이름 번역(번역 도구의 계약)."""
    def __init__(self):
        super().__init__()
        self.asked = []

    def translated_names(self, paths, model, target, *, terms=None, cancelled=None):
        self.asked += [path.name for path in paths]
        return {path: NAMES.get(path.stem) for path in paths}

    def translated_dir_names(self, folder, relatives, model, target, *, terms=None, cancelled=None):
        return {rel: DIRS.get(rel) for rel in relatives}


def _tree(root):
    return sorted(path.relative_to(root).as_posix() for path in root.rglob('*') if path.is_file())


def _series(tmp_path):
    folder = tmp_path / 'show'
    (folder / 'season 1' / 'extra').mkdir(parents=True)
    _wav(folder / 'season 1' / 'pilot.wav')
    _wav(folder / 'season 1' / 'extra' / 'finale.wav')
    _wav(folder / 'trailer.wav')
    return folder


def test_subtitle_folder_results_go_to_one_clean_folder_and_the_originals_stay(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    folder = _series(tmp_path)
    before = _tree(folder)
    translator = NamingTranslator()
    service = _service(tmp_path, fake_engine, translator)
    batch = service.make_folder(folder, Options(model='large-v3-turbo', quality='fast'),
                                translate=Translate(target='한국어', model='m:1', translate_name=True),
                                translate_dirs=True)
    out = tmp_path / 'show.ko'
    assert batch.output == out and len(batch.results) == 3 and not batch.failed
    assert _tree(folder) == before                                       # 원본 폴더는 한 글자도 그대로
    assert _tree(out) == ['trailer.en.srt', 'trailer.srt', 'trailer.wav',
                          '시즌 1/부록/마지막 화.en.srt', '시즌 1/부록/마지막 화.srt', '시즌 1/부록/마지막 화.wav',
                          '시즌 1/첫 화.en.srt', '시즌 1/첫 화.srt', '시즌 1/첫 화.wav']
    assert (out / '시즌 1' / '첫 화.wav').read_bytes() == (folder / 'season 1' / 'pilot.wav').read_bytes()
    # 다시 실행하면 이미 정리한 파일은 다시 인식하지 않고 건너뛴다
    calls = len(list((tmp_path / 'user_data').rglob('*.calls')))
    again = service.make_folder(folder, Options(model='large-v3-turbo', quality='fast'),
                                translate=Translate(target='한국어', model='m:1', translate_name=True),
                                translate_dirs=True)
    assert not again.results and len(again.skipped) == 3
    assert len(list((tmp_path / 'user_data').rglob('*.calls'))) == calls


def test_without_name_options_the_result_keeps_the_original_names(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    folder = _series(tmp_path)
    translator = NamingTranslator()
    _service(tmp_path, fake_engine, translator).make_folder(
        folder, Options(model='large-v3-turbo', quality='fast'), translate=Translate(target='한국어', model='m:1'))
    assert 'season 1/pilot.wav' in _tree(tmp_path / 'show.ko') and not translator.asked


def test_a_single_file_name_translation_makes_a_copy_and_keeps_the_original(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    media = _wav(tmp_path / 'pilot.wav')
    result = _service(tmp_path, fake_engine, NamingTranslator()).make(
        media, Options(model='large-v3-turbo', quality='fast'),
        translate=Translate(target='한국어', model='m:1', translate_name=True))
    assert media.exists() and (tmp_path / '첫 화.wav').exists()
    assert result.source == tmp_path / '첫 화.wav' and result.renamed_from == media


def test_the_translation_screen_folder_also_copies_media_and_can_translate_folder_names(tmp_path, fake_engine,
                                                                                       monkeypatch):
    from services.tools.subtitles import Options, SubtitleService
    folder = _series(tmp_path)
    (folder / 'season 1' / 'notes.txt').write_text('Sato smiled.\n', encoding='utf-8')
    before = _tree(folder)
    translator = _translator(tmp_path, GlossaryModel())
    monkeypatch.setattr(translator, 'translated_dir_names',
                        lambda folder_, relatives, *a, **k: {rel: DIRS.get(rel) for rel in relatives})
    monkeypatch.setattr(translator, 'translated_names',
                        lambda paths, *a, **k: {path: NAMES.get(path.stem) for path in paths})
    service = SubtitleService(translator, work_dir=tmp_path / 'work', store_dir=tmp_path / 'models',
                              engine=fake_engine, access=lambda refresh: {'allowed': True})
    media = service.folder_media(Options(model='large-v3-turbo', quality='fast'))
    translator.translate_folder(folder, model='m:1', target='한국어', media=media, translate_name=True,
                                translate_dirs=True)
    out = tmp_path / 'show.ko'
    tree = _tree(out)
    assert _tree(folder) == before
    assert {'시즌 1/첫 화.wav', '시즌 1/첫 화.srt', '시즌 1/부록/마지막 화.wav', 'trailer.wav'} <= set(tree)
    assert any(name.startswith('시즌 1/') and name.endswith('.txt') for name in tree)   # 문서도 번역된 폴더에
    assert not any(name.startswith('season 1/') for name in tree)


# ── 기존 자막 검수 → 번역(폴더 단위) ──
def test_existing_subtitles_in_a_folder_are_reviewed_then_translated_into_the_result_folder(tmp_path, fake_engine):
    from core.tools.subtitles import Cue, parse, to_srt
    from services.tools.subtitles import Options, Translate, scan_subtitles
    folder = tmp_path / 'show'
    (folder / 'extra').mkdir(parents=True)
    _wav(folder / 'ep1.wav')
    (folder / 'ep1.srt').write_text(to_srt([Cue(5000, 6980, ('Hello and welcome to the show.',)),
                                            Cue(6980, 9950, ('Today we talk about subtitles, and why rules matter.',))]),
                                    encoding='utf-8')
    (folder / 'extra' / 'notes.srt').write_text(to_srt([Cue(0, 1200, ('So we went',)),
                                                       Cue(1300, 2600, ('to the market.',))]), encoding='utf-8')
    before = _tree(folder)
    service = _service(tmp_path, fake_engine, FakeTranslator())
    batch = service.review_many(scan_subtitles(folder), Options(model='large-v3-turbo', quality='fast'),
                                translate=Translate(target='한국어', model='m:1'), folder=folder)
    out = tmp_path / 'show.ko'
    assert batch.output == out and len(batch.results) == 2 and not batch.failed
    assert _tree(folder) == before                                       # 원본 폴더는 그대로
    assert _tree(out) == ['ep1.en.srt', 'ep1.srt', 'ep1.wav', 'extra/notes.en.srt', 'extra/notes.srt']
    synced = parse((out / 'ep1.en.srt').read_text(encoding='utf-8-sig'))
    assert synced[0].start <= 200                                        # 영상이 있으면 싱크까지
    assert parse((out / 'extra' / 'notes.en.srt').read_text(encoding='utf-8-sig'))[0].text == \
        'So we went to the market.'                                      # 검수(조각 합치기) 뒤에 번역
    assert '번역된 문장' in (out / 'extra' / 'notes.srt').read_text(encoding='utf-8-sig')
    again = service.review_many(scan_subtitles(folder), Options(model='large-v3-turbo', quality='fast'),
                                translate=Translate(target='한국어', model='m:1'), folder=folder)
    assert not again.results and len(again.skipped) == 2                 # 다시 실행하면 건너뛴다


def test_reviewing_without_translation_only_writes_reviewed_subtitles(tmp_path, fake_engine):
    from core.tools.subtitles import Cue, to_srt
    from services.tools.subtitles import Options, scan_subtitles
    folder = tmp_path / 'docs'
    folder.mkdir()
    (folder / 'a.srt').write_text(to_srt([Cue(0, 1200, ('So we went',)), Cue(1300, 2600, ('to the market.',))]),
                                  encoding='utf-8')
    (folder / 'a.og.srt').write_text('old', encoding='utf-8')            # 보관본은 다시 검수하지 않는다
    assert [path.name for path in scan_subtitles(folder)] == ['a.srt']
    batch = _service(tmp_path, fake_engine).review_many(scan_subtitles(folder), None, sync=False, folder=folder)
    assert _tree(batch.output) == ['a.srt']


def test_new_subtitles_are_reviewed_before_they_are_translated(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    translator = FakeTranslator()
    result = _service(tmp_path, fake_engine, translator).make(
        _wav(tmp_path / 'clip.wav'), Options(model='large-v3-turbo', quality='fast'),
        translate=Translate(target='한국어', model='m:1'))
    assert result.translated_outputs                                     # 검수한 자막으로 이어서 번역
    off = _service(tmp_path / 'off', fake_engine).make(_wav(tmp_path / 'off.wav'),
                                                       Options(model='large-v3-turbo', quality='fast', auto_review=False))
    assert off.fixes == ()


def test_a_single_subtitle_is_fixed_in_place_and_translated_beside_it(tmp_path, fake_engine):
    from core.tools.subtitles import Cue, parse, to_srt
    from services.tools.subtitles import Translate
    path = tmp_path / 'notes.srt'
    path.write_text(to_srt([Cue(0, 1200, ('So we went',)), Cue(1300, 2600, ('to the market.',))]), encoding='utf-8')
    batch = _service(tmp_path, fake_engine, FakeTranslator()).review_many(
        [path], None, sync=False, translate=Translate(target='한국어', model='m:1', main_name=True))
    result = batch.results[0][1]
    assert parse(path.read_text(encoding='utf-8-sig'))[0].text == 'So we went to the market.'
    assert (tmp_path / 'notes.og.srt').exists()                         # 원래 자막은 보관
    assert result.translated_outputs == (tmp_path / 'notes.ko.srt',)    # 제자리 검수 자막과 겹치지 않는 이름
    assert result.fixes and result.outputs == (path,)

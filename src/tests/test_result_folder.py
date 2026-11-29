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

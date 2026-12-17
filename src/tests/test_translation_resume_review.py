"""중단한 번역을 이어서 끝낸 뒤에도 용어 검토·수정(자동 용어 교정)이 중단 전에 번역한 부분까지 미치는지."""
import pytest

from test_translation_speed import Model, _StopAfter, _service, _story


def _folder(tmp_path, files=3, lines=5):
    folder = tmp_path / 'book'
    folder.mkdir()
    for number in range(1, files + 1):
        (folder / ('%d.txt' % number)).write_text(
            ''.join('Sato %d-%d smiled.\n' % (number, i) for i in range(lines)), encoding='utf-8')
    return folder


def _stop_after_two(tmp_path, **options):
    """1.txt, 2.txt를 끝내고 3.txt를 시작하기 전에 [중지]."""
    with pytest.raises(InterruptedError):
        _service(tmp_path, Model()).translate_folder(
            tmp_path / 'book', model='m:1', cancelled=lambda: (tmp_path / 'book.ko' / '2.txt').exists(), **options)


def _apply_review(service, results):
    """화면의 자동 용어 검토와 같은 순서: 용어를 검토하고, 제안을 그 용어가 든 줄에만 다시 번역한다."""
    terms = {}
    for item in results:
        terms.update(item.glossary)
    advice = service.review_terms(results, terms)
    changes = {item.source: item.suggestion for item in advice}
    return [service.revise_terms(item, changes) for item in results if service.affected_by(item, changes)]


def test_a_resumed_file_is_reviewed_and_revised_from_its_first_line(tmp_path):
    lines = ['Sato %d smiled.' % i for i in range(50)]
    path = _story(tmp_path, '\n'.join(lines) + '\n')
    stopper = _StopAfter(1)
    with pytest.raises(InterruptedError):
        _service(tmp_path, stopper).translate_file(path, model='m:1', partial=True, cancelled=stopper.stopped)
    model = Model()
    service = _service(tmp_path, model)
    result = service.translate_file(path, model='m:1', partial=True)
    assert result.resumed_units == 20
    _apply_review(service, [result])
    review = [data for kind, _kw, data in model.calls if kind == 'review'][-1]['review'][0]
    assert review['examples'][0]['source'] == 'Sato 0 smiled.'             # 중단 전 줄도 예문으로 본다
    assert result.output.read_text(encoding='utf-8').splitlines() == ['사토 %d 웃었다.' % i for i in range(50)]


@pytest.mark.parametrize('shared', [True, False])
def test_a_resumed_folder_reviews_the_files_finished_before_the_stop(tmp_path, shared):
    folder = _folder(tmp_path)
    _stop_after_two(tmp_path, shared_context=shared)
    output = tmp_path / 'book.ko'
    assert (output / '1.txt').exists() and not (output / '3.txt').exists()
    service = _service(tmp_path, Model())
    result = service.translate_folder(folder, model='m:1', shared_context=shared)
    assert [rel for rel, _ in result.translated] == ['3.txt']
    assert [rel for rel, _ in result.earlier] == ['1.txt', '2.txt']     # 보고는 예전처럼 '이미 번역됨'
    assert [rel for rel, why in result.skipped] == ['1.txt', '2.txt']
    revised = _apply_review(service, [item for _rel, item in result.translated + result.earlier])
    assert len(revised) == 3
    for number in (1, 2, 3):
        assert (output / ('%d.txt' % number)).read_text(encoding='utf-8').splitlines() == \
            ['사토 %d-%d 웃었다.' % (number, i) for i in range(5)]
    assert not list((tmp_path / 'cp').glob('folder-*'))                 # 끝나면 폴더 기록도 지운다


def test_a_file_edited_after_the_stop_is_not_overwritten_by_the_review(tmp_path):
    folder = _folder(tmp_path)
    _stop_after_two(tmp_path)
    edited = tmp_path / 'book.ko' / '1.txt'
    edited.write_text('내가 고친 번역\n', encoding='utf-8')
    result = _service(tmp_path, Model()).translate_folder(folder, model='m:1')
    assert [rel for rel, _ in result.earlier] == ['2.txt']                 # 고친 파일은 검토·수정 대상에서 뺀다
    assert edited.read_text(encoding='utf-8') == '내가 고친 번역\n'


def test_the_screen_auto_review_rewrites_files_finished_before_the_stop(tmp_path):
    pytest.importorskip('tkinter')
    from apps.shared.translation_controller import TranslationController, folder_items, translation_results
    _folder(tmp_path)
    _stop_after_two(tmp_path)
    service = _service(tmp_path, Model())
    result = service.translate_folder(tmp_path / 'book', model='m:1')
    assert [rel for rel, _ in folder_items(result)] == ['3.txt', '1.txt', '2.txt']
    assert len(translation_results('folder', result)) == 3

    class Screen(TranslationController):          # 화면 없이 작업 스레드 쪽 자동 용어 검토만 돌린다
        def __init__(self):
            self.services = type('S', (), {'translator': service,
                                           'events': type('E', (), {'emit': lambda *a: None})()})()
    screen = Screen()
    revised = screen._auto_review_translation('folder', result, 'm:1', lambda: False)
    assert screen._translation_auto_review.note() == ' · AI 용어 검토로 1개 고침'
    assert sum(item.revised for _rel, item in folder_items(revised)) == 15
    for number in (1, 2, 3):
        assert (tmp_path / 'book.ko' / ('%d.txt' % number)).read_text(encoding='utf-8').splitlines() == \
            ['사토 %d-%d 웃었다.' % (number, i) for i in range(5)]

"""번역 품질 채점: 사용자가 준 시험 문서(영·일·중 → 한국어)를 앱과 같은 순서로 번역하고 항목별로 센다.

    python -m tools.evaluate_translation --model <모델> [--only pairs/ja] [--report after.json]
    python -m tools.evaluate_translation --score <번역 결과 폴더>

- single/의 파일은 한 개씩, pairs/의 폴더는 폴더 번역(1화→2화 맥락 공유)으로 한 쌍씩 번역한다.
- 번역 전 용어 검토와 번역 뒤 자동 용어 검토(화면의 '용어 자동 검수')를 함께 켠다.
- 시험 문서와 채점 기준은 저장소에 넣지 않는다(공개 저장소). DATASET 위치에 두거나 --dataset으로 가리킨다:
  single/<파일>, pairs/<이름>/<회차 파일들>, expected.json
- 채점 기준은 expected.json이다. 원문 줄마다 뜻을 가르는 표현만 넓게 적은 규칙이라, 만점이 자연스러운
  번역을 보장하지는 않는다. 대본은 voices에 적은 인물별 말 높이(존대·반말)를 모든 대사에서 지켰는지도 센다.
  점수로 회귀를 찾고, 문장의 자연스러움은 결과 파일을 직접 읽어 판단한다.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

DATASET = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'translation_benchmark'
KINDS = {'name': '이름·별명', 'tone': '말투', 'slang': '은어·욕설', 'fact': '사실 관계', 'nuance': '문맥 구분',
         'code': '숫자·코드', 'same': '회차 사이 표현', 'voice': '인물별 말투'}


def lines(path):
    """비교할 줄들. JSON은 문서 순서의 문자열 값, 그 밖은 빈 줄을 뺀 줄."""
    text = Path(path).read_text(encoding='utf-8-sig')
    if Path(path).suffix.lower() != '.json':
        return [line for line in text.splitlines() if line.strip()]
    found = []
    def walk(value):
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(json.loads(text))
    return found


def _row(kind, what, passed, text, missing=()):
    return {'kind': kind, 'what': what, 'passed': passed, 'text': text, 'missing': list(missing)}


def score_file(source, translated, checks):
    """파일 하나의 채점 [{kind, what, passed, text, missing}]. 줄 수가 달라지면 구조가 깨진 것이다."""
    before, after = lines(source), lines(translated)
    if len(before) != len(after):
        return [_row('code', '줄 구조 보존', False, '%d줄 → %d줄' % (len(before), len(after)))]
    rows = []
    for check in checks:
        index = next(i for i, line in enumerate(before) if check['at'] in line)
        text = after[index]
        missing = [pattern for pattern in check['all'] if not re.search(pattern, text)]
        found = re.search(check['none'], text) if check['none'] else None
        if found:
            missing.append('있으면 안 됨: ' + found.group())
        rows.append(_row(check['kind'], check['what'], not missing, text, missing))
    return rows


def score_pair(folder, translated, checks):
    """회차 사이에 같아야 하는 표현: 원문의 같은 말이 든 줄마다 정규식의 첫 묶음이 모두 같아야 한다."""
    rows = []
    for check in checks:
        forms = []
        for path in sorted(Path(folder).iterdir()):
            for source, text in zip(lines(path), lines(Path(translated) / path.name)):
                if check['at'].lower() in source.lower().replace("kettle's", 'kettle is'):
                    match = re.search(check['same'], text)
                    forms.append(match.group(1) if match else '?')
        # 어미만 다른 것(떨어졌다·떨어졌다고)은 같은 표현이다.
        stem = min(forms, key=len, default='')[:2]
        rows.append(_row('same', check['what'], len(forms) > 1 and '?' not in forms and
                         all(form.startswith(stem) for form in forms), ' / '.join(forms)))
    return rows


# 한국어 높임은 문장 끝에 드러난다. '아니, 저기…'처럼 끝맺지 않은 말은 어느 쪽도 아니다.
POLITE = re.compile(r'(?:요|죠|니다|니까|십시오|시지요|소서)$')
CASUAL = re.compile(r'(?:다|어|아|지|해|야|네|냐|니|라|자|군|걸|게|까|데|나|래|봐|줘|마|든|돼|가|와|려|거든|잖아|단다|구먼|거야)$')


def speech_level(text):
    """한국어 대사의 말 높이: 'polite', 'casual', 섞였으면 'mixed', 알 수 없으면 ''."""
    levels = set()
    for sentence in re.split(r'[.!?…~,"“”‘’「」『』()（）\s]*[.!?…~」』”"][.!?…~"”’」』\s]*', text):
        sentence = sentence.strip()
        if POLITE.search(sentence):
            levels.add('polite')
        elif len(sentence) > 3 and CASUAL.search(sentence):
            levels.add('casual')
    return levels.pop() if len(levels) == 1 else 'mixed' if levels else ''


def score_voices(source, translated, voices, exceptions=()):
    """인물마다 정해 둔 말 높이를 모든 대사에서 지켰는가. exceptions: 상대가 바뀌는 등 예외인 원문 줄의 일부."""
    from core.tools.translation import CAST_LINE, prepare, speaker_of
    doc = prepare(Path(source).read_text(encoding='utf-8-sig'), Path(source).suffix)
    said, after = {}, lines(translated)
    before = lines(source)
    for segment in doc.segments:
        named = CAST_LINE.match(segment.text)
        speaker = speaker_of(doc, segment) or (named.group(1) if named else '')
        if voices.get(speaker, 'any') != 'any' and not any(part in segment.text for part in exceptions):
            index = next(i for i, line in enumerate(before) if segment.text in line)
            text = after[index] if len(after) == len(before) else ''
            said.setdefault(speaker, []).append((speech_level(text), text))
    rows = []
    for speaker, spoken in said.items():
        wrong = [text for level, text in spoken if level not in ('', voices[speaker])]
        rows.append(_row('voice', '%s(%s) %d줄' % (speaker, '존대' if voices[speaker] == 'polite' else '반말', len(spoken)),
                         not wrong and any(level for level, _text in spoken), ' / '.join(wrong)))
    return rows


def score(result_root, dataset=DATASET, only=''):
    """번역 결과 폴더(dataset과 같은 구조) → {파일 또는 폴더: 채점 줄들}. 번역되지 않은 파일은 뺀다."""
    expected = json.loads((Path(dataset) / 'expected.json').read_text(encoding='utf-8'))
    root, found = Path(result_root), {}
    for name, checks in expected['files'].items():
        if name.startswith(only) and (root / name).exists():
            found[name] = score_file(Path(dataset) / name, root / name, checks)
            if name in expected.get('voices', {}):
                found[name] += score_voices(Path(dataset) / name, root / name, expected['voices'][name],
                                            expected.get('exceptions', {}).get(name, ()))
    for name, checks in expected['pairs'].items():
        if name.startswith(only) and all((root / name / path.name).exists() for path in (Path(dataset) / name).iterdir()):
            found[name] = score_pair(Path(dataset) / name, root / name, checks)
    return found


def summary(scores):
    """{'passed','total','kinds': {분류: [통과, 전체]}}"""
    passed, total = Counter(), Counter()
    for rows in scores.values():
        for row in rows:
            total[row['kind']] += 1
            passed[row['kind']] += row['passed']
    return {'passed': sum(passed.values()), 'total': sum(total.values()),
            'kinds': {kind: [passed[kind], total[kind]] for kind in KINDS if total[kind]}}


def show(scores, echo=print):
    for name, rows in scores.items():
        echo('%s  %d/%d' % (name, sum(row['passed'] for row in rows), len(rows)))
        for row in rows:
            if not row['passed']:
                echo('  ✗ [%s] %s: %s  ← %s' % (KINDS[row['kind']], row['what'], row['text'], ', '.join(row['missing'])))
    total = summary(scores)
    echo('합계 %d/%d · ' % (total['passed'], total['total']) +
         ' · '.join('%s %d/%d' % (KINDS[kind], *counts) for kind, counts in total['kinds'].items()))


def jobs(dataset=DATASET, only=''):
    """번역할 단위들: single의 파일 하나하나와 pairs의 폴더 하나하나(상대 경로)."""
    found = [path for part in ('single', 'pairs') for path in sorted((Path(dataset) / part).glob('*'))]
    names = [path.relative_to(dataset).as_posix() for path in found]
    return [name for name in names if name.startswith(only) or only.startswith(name + '/')]


def auto_review(service, results, model):
    """화면의 자동 용어 검수와 같은 순서: 번역하며 새로 정한 용어만 검토하고, 제안이 든 줄만 다시 번역한다."""
    from services.tools.translation import AUTO_REVIEW_TERMS
    terms = {key: value for result in results for key, value in result.glossary.items()
             if key not in result.revision.get('reviewed', ())}
    if not terms:
        return results
    advice = service.review_terms(results, terms, model=model, limit=AUTO_REVIEW_TERMS, automatic=True)
    changes = {item.source: item.suggestion for item in advice}
    return [service.revise_terms(result, changes) if changes and service.affected_by(result, changes) else result
            for result in results]


def translate(service, name, out, *, model, target='한국어', dataset=DATASET):
    """단위 하나를 번역해 out 아래 같은 경로에 쓴다. {'seconds','calls','stages'}"""
    source, dest = Path(dataset) / name, Path(out) / name
    options = {'model': model, 'target': target, 'pre_review': True, 'keep_failed': True}
    started = time.monotonic()
    if source.is_dir():
        shutil.rmtree(dest, ignore_errors=True)
        folder = service.translate_folder(source, output_dir=dest, **options)
        if folder.failed:
            raise RuntimeError('%s: %s' % folder.failed[0])
        results = [result for _rel, result in folder.translated]
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.unlink(missing_ok=True)
        results = [service.translate_file(source, output_path=dest, resume=False, **options)]
    results = auto_review(service, results, model)
    return {'seconds': round(time.monotonic() - started, 1), 'calls': sum(result.model_calls for result in results),
            'stages': [result.metrics for result in results],
            'review': [[line, reason] for result in results for line, reason in result.audit]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--model')
    parser.add_argument('--dataset', type=Path, default=DATASET, help='시험 문서 폴더(기본: %(default)s)')
    parser.add_argument('--endpoint', default='http://127.0.0.1:11434')
    parser.add_argument('--only', default='', help='예: single/translation_benchmark_en.txt, pairs/ja')
    parser.add_argument('--out', help='번역 결과 폴더(기본: 임시 폴더)')
    parser.add_argument('--score', help='번역하지 않고 이 결과 폴더만 채점')
    parser.add_argument('--report')
    args = parser.parse_args(argv)
    if not (args.model or args.score):
        parser.error('--model or --score is required')
    if not (args.dataset / 'expected.json').is_file():
        parser.error('no expected.json in %s' % args.dataset)
    runs = {}
    out = Path(args.score or args.out or tempfile.mkdtemp(prefix='translation-eval-'))
    if not args.score:
        from services.tools.translation import TranslationService
        from tools.benchmark_translation import _Endpoint
        service = TranslationService(_Endpoint(args.endpoint), checkpoint_dir=out / '.checkpoints')
        for name in jobs(args.dataset, args.only):
            runs[name] = translate(service, name, out, model=args.model, dataset=args.dataset)
            print('%-50s %6.1f초 · 요청 %d' % (name, runs[name]['seconds'], runs[name]['calls']))
    scores = score(out, args.dataset, args.only)
    show(scores)
    print('결과:', out)
    if args.report:
        Path(args.report).write_text(json.dumps({'model': args.model, 'summary': summary(scores), 'runs': runs,
                                                 'scores': scores}, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())

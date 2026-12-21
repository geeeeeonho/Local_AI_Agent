"""번역 속도·품질 실측(설정을 바꾸기 전후 비교용). 이미 켜져 있는 Ollama로 샘플 문서를 번역한다.

    python -m tools.benchmark_translation --model gemma3:12b
    python -m tools.benchmark_translation --model gemma3:12b --precise --report after.json
    python -m tools.benchmark_translation --compare before.json after.json
    python -m tools.benchmark_translation --model gemma3:12b --parallel-probe 2

--parallel-probe N은 번역 배치 크기의 요청 N개를 차례로 보낼 때와 동시에 보낼 때의 생성 속도를 비교한다.
앱이 띄우는 Ollama는 OLLAMA_NUM_PARALLEL=1(동시 요청은 줄을 선다)이므로, 병렬 번역을 검토하려면 Ollama를
OLLAMA_NUM_PARALLEL=N으로 띄운 뒤 재야 한다. 배속이 1.3배 이상이고 VRAM이 넘치지 않을 때만 의미가 있다.

기본 자료는 tests/fixtures/translation_dataset(일본어 TXT·JSON, 중국어 장문)이다. 파일마다
걸린 시간, 모델 요청 수, 검수에서 고친 줄·남은 문제, 원문 유지 줄, 원문 문자 잔류율, 구조 보존(JSON)을
적는다. 번역 결과는 --out 폴더(기본: 임시 폴더)에 남기고 원본은 건드리지 않는다. 이어하기는 끈다.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

DATASET = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'translation_dataset'
SUPPORTED = ('.txt', '.json', '.srt', '.md', '.csv', '.tsv')
# 번역 언어가 한국어·영어 등일 때 남으면 안 되는 원문 문자(가나·한자)
_SOURCE_SCRIPT = re.compile(r'[぀-ヿ㐀-鿿]')
_LETTER = re.compile(r'\w')


@dataclass
class FileReport:
    file: str
    seconds: float = 0.0
    units: int = 0
    calls: int = 0
    reused: int = 0
    audit_fixed: int = 0
    audit_left: int = 0
    kept_lines: int = 0
    review_lines: int = 0
    terms: int = 0
    pre_reviewed: int = 0
    leftover_ratio: float = 0.0     # 번역문 글자 중 원문 문자(가나·한자) 비율
    structure_ok: bool = True       # JSON이면 다시 파싱되는지
    error: str = ''
    stages: dict = field(default_factory=dict)


def leftover_ratio(text, target):
    """번역문에 남은 원문 문자 비율. 번역 언어가 일본어·중국어면 가나·한자가 정상이라 잴 수 없어 0."""
    from services.tools.translation import CODES
    if CODES.get(target, '').split('-')[0] in ('ja', 'zh'):
        return 0.0
    letters = len(_LETTER.findall(text))
    return round(len(_SOURCE_SCRIPT.findall(text)) / letters, 4) if letters else 0.0


def dataset_files(root, pattern='*'):
    return sorted(path for path in Path(root).rglob(pattern)
                  if path.is_file() and path.suffix.lower() in SUPPORTED and not path.name.startswith('README'))


def run(service, files, *, model, target='한국어', out, precise=False, pre_review=False, root=None, echo=print):
    """files를 차례로 번역하고 FileReport 목록을 돌려준다. 한 파일이 실패해도 계속한다."""
    out = Path(out)
    reports = []
    for path in files:
        rel = str(path.relative_to(root)) if root else path.name
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.unlink(missing_ok=True)
        report = FileReport(rel)
        started = time.monotonic()
        try:
            result = service.translate_file(path, model=model, target=target, output_path=dest, resume=False,
                                            keep_failed=True, precise=precise, pre_review=pre_review)
            report.stages = getattr(result,'metrics',{})
            report.units, report.calls, report.reused = result.count, result.model_calls, result.reused
            report.audit_fixed, report.audit_left = result.audit_fixed, len(result.audit)
            report.kept_lines, report.review_lines = len(result.kept_lines), len(result.review_lines)
            report.terms, report.pre_reviewed = len(result.glossary), len(result.pre_review)
            report.leftover_ratio = leftover_ratio(result.text, target)
            if path.suffix.lower() == '.json':
                try:
                    json.loads(dest.read_text(encoding='utf-8-sig'))
                except ValueError:
                    report.structure_ok = False
        except Exception as exc:        # 실측 도구: 실패도 결과로 남긴다
            report.stages = getattr(service,'last_metrics',{})
            report.error = '%s: %s' % (type(exc).__name__, exc)
        report.seconds = round(time.monotonic() - started, 1)
        reports.append(report)
        echo(line(report))
    return reports


def line(r):
    if r.error:
        return '%-58s 실패  %s' % (r.file[:58], r.error[:120])
    return ('%-58s %6.1f초 구간 %4d 요청 %4d 검수수정 %3d 남은문제 %3d 원문유지 %3d 잔류 %.2f%%%s%s'
            % (r.file[:58], r.seconds, r.units, r.calls, r.audit_fixed, r.audit_left, r.kept_lines,
               r.leftover_ratio * 100, '' if r.structure_ok else ' JSON손상',
               (' 사전검토 %d' % r.pre_reviewed) if r.pre_reviewed else ''))


def summary(reports):
    done = [r for r in reports if not r.error]
    totals = {key: sum(stage.get(key,0) for r in reports for stage in r.stages.values())
              for key in ('http_requests','prompt_eval_count','eval_count','thinking_chars','server_retries')}
    return {**totals, 'files': len(reports), 'failed': len(reports) - len(done),
            'seconds': round(sum(r.seconds for r in reports), 1), 'units': sum(r.units for r in done),
            'calls': sum(r.calls for r in done), 'audit_fixed': sum(r.audit_fixed for r in done),
            'audit_left': sum(r.audit_left for r in done), 'kept_lines': sum(r.kept_lines for r in done),
            'review_lines': sum(r.review_lines for r in done),
            'structure_broken': sum(1 for r in done if not r.structure_ok),
            'leftover_ratio': round(sum(r.leftover_ratio for r in done) / len(done), 4) if done else 0.0}


def compare(before, after):
    """두 보고서(JSON)의 합계를 나란히. 시간·요청·문제 수는 줄수록 좋다."""
    a, b = before['summary'], after['summary']
    rows = ['%-16s %12s %12s %10s' % ('항목', '전', '후', '변화')]
    for key in ('seconds', 'calls', 'http_requests', 'eval_count', 'prompt_eval_count', 'thinking_chars', 'audit_fixed', 'audit_left', 'kept_lines', 'review_lines',
                'structure_broken', 'leftover_ratio', 'failed'):
        x, y = a.get(key, 0), b.get(key, 0)
        change = ('%+.1f%%' % ((y - x) / x * 100)) if x else ('%+g' % (y - x))
        rows.append('%-16s %12g %12g %10s' % (key, x, y, change))
    return rows


class _Endpoint:
    """이미 실행 중인 Ollama를 그대로 쓴다(앱의 런타임 관리 없이)."""
    def __init__(self, url):
        from integrations.ollama.client import OllamaClient
        self.url, self.client = url, OllamaClient(url)

    def ensure_ready(self):
        return self.url

    def local_models(self):
        return [item.get('name') or item.get('model') for item in self.client.list_models()]


def _probe_text(root, limit=1800):
    """측정용 원문: 데이터셋의 첫 텍스트 파일 앞부분(번역 배치 하나쯤)."""
    for path in dataset_files(root, '*.txt'):
        return path.read_text(encoding='utf-8')[:limit]
    return '雨の日の駅で、彼女は最後の列車を待っていた。' * 40


def parallel_probe(client, model, count, text, *, target='Korean', predict=768, num_ctx=8192, echo=print):
    """같은 크기의 번역 요청 count개를 차례로/동시에 보내 {'sequential','parallel','speedup'}(초당 생성 토큰).
    요청마다 seed를 달리해 같은 답을 캐시로 돌려받지 않게 한다."""
    import threading

    def ask(number, stats):
        client.chat(model, [{'role': 'system', 'content': 'Translate the text into %s. Output only the translation.'
                             % target}, {'role': 'user', 'content': text}], temperature=.15, num_ctx=num_ctx,
                    num_predict=predict, seed=1000 + number, stats=stats, keep_alive='10m')

    def measure(parallel):
        stats = [{} for _ in range(count)]
        started = time.monotonic()
        if parallel:
            threads = [threading.Thread(target=ask, args=(count + n, stats[n])) for n in range(count)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        else:
            for n in range(count):
                ask(n, stats[n])
        tokens = sum(item.get('eval_count', 0) for item in stats)
        return tokens / max(1e-6, time.monotonic() - started)

    ask(-1, {})                                    # 모델 적재·문맥 창 준비(측정에서 뺀다)
    sequential, parallel = measure(False), measure(True)
    result = {'sequential': round(sequential, 1), 'parallel': round(parallel, 1),
              'speedup': round(parallel / sequential, 2) if sequential else 0.0}
    echo('요청 %d개 · 차례로 %.1f tok/s · 동시에 %.1f tok/s · %.2f배' % (count, sequential, parallel, result['speedup']))
    return result


def review_matrix(factory, model):
    """Fixed English/Korean smoke cases. Compare budgets with identical structured prompts."""
    from services.tools.translation import _CountedClient, _review_glossary
    cases = [
        ('Monday', '월요일', 'We leave on Monday.', '월요일'),
        ('Tokyo', '오사카', 'Tokyo is the capital of Japan.', '도쿄'),
        ('May', '5월', 'May gave her brother a birthday card.', '메이'),
        ('Mercury', '수은', 'Mercury is the closest planet to the sun.', '수성'),
        ('Sean', '신', 'Sean Connery was a Scottish actor.', '숀'),
    ]
    reports = []
    for budget in (4096, 0, 512, 1024, 2048, None):
        client = _CountedClient(factory())
        client.metrics.stage = 'review'
        outcomes = []
        for term, current, sentence, expected in cases:
            statuses = {}
            advice = _review_glossary(client, model, {term:current}, lambda *_:[{'source':sentence}],
                                      'English', '한국어', '', automatic=budget is None, think=budget!=0,
                                      statuses=statuses, reasoning_budget=budget)
            proposed = advice[0].suggestion if advice else current
            outcomes.append({'term':term, 'status':statuses[term], 'expected':expected,
                             'proposed':proposed, 'correct':statuses[term] in ('change','keep')
                             and proposed==expected})
        reports.append({'budget':budget if budget is not None else 'adaptive', 'cases':outcomes,
                        'correct':sum(row['correct'] for row in outcomes), 'stages':client.metrics.report()})
    return reports


def main(argv=None):
    parser = argparse.ArgumentParser(description='Measure translation speed and quality on sample files')
    parser.add_argument('--model')
    parser.add_argument('--target', default='한국어')
    parser.add_argument('--dataset', default=str(DATASET))
    parser.add_argument('--files', default='*', help='파일 이름 패턴(예: "*.json")')
    parser.add_argument('--out', help='번역 결과를 둘 폴더(기본: 임시 폴더)')
    parser.add_argument('--endpoint', default='http://127.0.0.1:11434')
    parser.add_argument('--precise', action='store_true', help='정밀 모드(모든 줄 추론)')
    parser.add_argument('--pre-review', action='store_true', help='번역 전 용어 추론 검토')
    parser.add_argument('--no-audit-think', action='store_true', help='검수 재번역에 추론을 쓰지 않음(예전 동작)')
    parser.add_argument('--report', help='결과를 JSON으로 저장')
    parser.add_argument('--compare', nargs=2, metavar=('BEFORE', 'AFTER'))
    parser.add_argument('--review-matrix', action='store_true', help='한영 용어 검토 추론 예산 6종 비교')
    parser.add_argument('--parallel-probe', type=int, metavar='N',
                        help='요청 N개를 차례로/동시에 보내 생성 속도 비교(OLLAMA_NUM_PARALLEL=N으로 띄운 Ollama)')
    args = parser.parse_args(argv)
    if args.compare:
        before, after = (json.loads(Path(path).read_text(encoding='utf-8')) for path in args.compare)
        print('\n'.join(compare(before, after)))
        return 0
    if not args.model:
        parser.error('--model is required')
    if args.review_matrix:
        from integrations.ollama.client import OllamaClient
        rows = review_matrix(lambda: OllamaClient(args.endpoint, timeout=600), args.model)
        payload = json.dumps({'model':args.model,'reviews':rows},ensure_ascii=False,indent=2)
        if args.report:
            Path(args.report).write_text(payload,encoding='utf-8')
        print(payload)
        return 0
    if args.parallel_probe:
        if args.parallel_probe < 2:
            parser.error('--parallel-probe needs 2 or more requests')
        from integrations.ollama.client import OllamaClient
        parallel_probe(OllamaClient(args.endpoint, timeout=600), args.model, args.parallel_probe,
                       _probe_text(Path(args.dataset)))
        return 0
    from services.tools.translation import TranslationService
    out = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix='translation-bench-'))
    service = TranslationService(_Endpoint(args.endpoint), checkpoint_dir=out / '.checkpoints',
                                 audit_think=not args.no_audit_think)
    root = Path(args.dataset)
    files = dataset_files(root, args.files)
    if not files:
        parser.error('no files matched in ' + str(root))
    print('모델 %s · 파일 %d개 · 결과 %s' % (args.model, len(files), out))
    reports = run(service, files, model=args.model, target=args.target, out=out, precise=args.precise,
                  pre_review=args.pre_review, root=root)
    total = summary(reports)
    print('합계: ' + ' · '.join('%s %s' % item for item in total.items()))
    if args.report:
        Path(args.report).write_text(json.dumps({
            'model': args.model, 'target': args.target, 'precise': args.precise, 'pre_review': args.pre_review,
            'audit_think': not args.no_audit_think, 'summary': total,
            'files': [asdict(r) for r in reports]}, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())

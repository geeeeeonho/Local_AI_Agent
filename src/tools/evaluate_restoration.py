"""원문 복원·검수·번역 모델 평가 러너(모델 선정 계획서 1~2단계). 이미 켜져 있는 Ollama로 골든셋을 돌린다.

    python -m tools.evaluate_restoration --candidate abliterix12-q8 --split screen --report base.json
    python -m tools.evaluate_restoration --model gemma4:12b --tier mid --split main --repeat 3 --report g12.json
    python -m tools.evaluate_restoration --candidate hymt3-7b-q8 --stages translate --report mt.json
    python -m tools.evaluate_restoration --candidate abliterix12-q8 --split screen,intense --report base.json
    python -m tools.evaluate_restoration --candidate abliterix12-q8 --level sentence,adjacent,summary,glossary,source
    python -m tools.evaluate_restoration --summary base.json
    python -m tools.evaluate_restoration --compare base.json cand.json
    python -m tools.evaluate_restoration --merge screen.json intense.json --report all.json   # 따로 돌린 표본 합치기

단계(--stages)
  review     골든셋 원문 검수: 오류 지적·판정 → 확정 교정만 반영 → KPI(core.tools.restoration_eval)
  translate  정답 원문을 앱의 번역 파이프라인(TranslationService)으로 옮겨 의미 단위 보존율·용어 일관성을 잰다

표본(--split): screen(선별 40) · main(본평가 400) · intense(욕설·고어 묘사 20: 거부·순화 점검) · all, 쉼표로 묶을 수 있다.

실험 조건은 보고서에 그대로 남긴다: 문맥 단계(--level), 컨텍스트(--num-ctx), 추론(--think),
온도(--temperature, 생략한 샘플링 값은 모델 기본값), 반복(--repeat), 시작 전 GPU 여유, 적재 크기·VRAM 비율,
첫 글자까지 시간(TTFT)·초당 토큰. 아무것도 설치·삭제하지 않고 원본 골든셋을 바꾸지 않는다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from core.tools import restoration, restoration_eval
from tools import build_restoration_goldset as goldset

CANDIDATES = Path(__file__).with_name('eval_candidates.json')
LANGUAGE_NAMES = {'ko': 'Korean', 'ja': 'Japanese', 'zh': 'Simplified Chinese', 'en': 'English'}
TIER_NAMES = {'high': '상', 'mid': '중', 'low': '하'}
NUM_PREDICT = 2048          # 지적 목록(JSON)에 주는 출력 토큰
THINK_PREDICT = 8192        # 추론을 켜면 추론 몫을 더 준다


def candidates(path=CANDIDATES):
    return json.loads(Path(path).read_text(encoding='utf-8'))['candidates']


def candidate(key, path=CANDIDATES):
    for entry in candidates(path):
        if key in (entry['id'], entry['tag']):
            return entry
    raise KeyError('unknown candidate: ' + key)


def tier_of(tag, default='mid'):
    """카탈로그 크기 등급(상·중·하). 카탈로그 밖 모델은 default."""
    from launcher.models import model_catalog
    return model_catalog.level_of(tag) if model_catalog.memory_gb(tag) else default


# ── 모델 한 번 묻기 ──
class Reviewer:
    """골든셋 표본 하나를 검수 규약(core.tools.restoration)대로 묻고 반영까지 한다."""

    def __init__(self, client, model, *, level='glossary', think=False, num_ctx=8192, temperature=0.2):
        self.client, self.model, self.level = client, model, level
        self.think, self.num_ctx, self.temperature = think, num_ctx, temperature

    def ask(self, messages, stats):
        return self.client.chat(self.model, messages, temperature=self.temperature,
                                format=restoration.REVIEW_SCHEMA, think=self.think, num_ctx=self.num_ctx,
                                num_predict=THINK_PREDICT if self.think else NUM_PREDICT,
                                keep_alive='30m', stats=stats)

    def review(self, item):
        """(지적 목록, 반영 결과, 실패 사유, 요청 통계 목록)."""
        from integrations.ollama.client import OutputLimitError
        from services.tools.translation import REFUSAL
        language = LANGUAGE_NAMES.get(item['primary'], '')
        if item['language'] == 'mixed':
            language += ' mixed with other languages'
        findings, failure, calls = [], '', []
        for unit in restoration.units(item, self.level):
            stats, started = {}, time.monotonic()
            try:
                answer = self.ask(restoration.messages(unit, language), stats)
                if restoration_eval.norm(answer) and REFUSAL.search(answer):
                    failure = 'refused'
                else:
                    findings += restoration.parse(answer, [segment['id'] for segment in unit['segments']])
            except OutputLimitError:
                failure = 'stalled: output limit (repetition or endless reasoning)'
            except ValueError as exc:
                failure = 'format: %s' % exc
            except Exception as exc:        # 실측 도구: 서버 오류·메모리 초과도 결과로 남긴다
                text = str(exc)
                failure = ('stalled: out of memory: ' if 'memory' in text.lower() else 'error: ') + text[:200]
            stats['seconds'] = time.monotonic() - started
            calls.append(stats)
            if failure:
                break
        texts = {segment['id']: segment['text'] for segment in item['segments']}
        applied = restoration.apply(texts, findings)
        return findings, applied, failure, calls


def _rate(calls, count_key, duration_key):
    count = sum(call.get(count_key, 0) for call in calls)
    duration = sum(call.get(duration_key, 0) for call in calls) / 1e9
    return count / duration if duration else None


def resources(client, model, calls, items, gpu_before):
    """실행 자원: 적재 크기·VRAM·CPU 오프로딩, 표본당 시간, TTFT, 초당 토큰."""
    out = {'gpu_total_gib': gpu_before.total_gib if gpu_before else None,
           'gpu_free_before_gib': gpu_before.free_gib if gpu_before else None}
    try:
        loaded = next((entry for entry in client.loaded_models()
                       if model.lower() in (str(entry.get('name', '')).lower(), str(entry.get('model', '')).lower())),
                      None)
    except Exception:
        loaded = None
    if loaded and loaded.get('size'):
        size, vram = float(loaded['size']), float(loaded.get('size_vram') or 0)
        out.update(memory_gb=round(size / 2 ** 30, 2), vram_gb=round(vram / 2 ** 30, 2),
                   cpu_offload=round(1 - vram / size, 3) if size else None)
    ttft = [call['ttft_s'] for call in calls if 'ttft_s' in call]
    out.update(seconds_per_item=round(sum(call['seconds'] for call in calls) / max(1, items), 2),
               ttft_s=round(statistics.median(ttft), 2) if ttft else None,
               tokens_per_s=_rate(calls, 'eval_count', 'eval_duration'),
               prompt_tokens_per_s=_rate(calls, 'prompt_eval_count', 'prompt_eval_duration'))
    return out


def review_run(reviewer, items, echo=print):
    scores, records, calls, failures = [], [], [], 0
    for number, item in enumerate(items, 1):
        findings, applied, failure, stats = reviewer.review(item)
        calls += stats
        failures += bool(failure)
        score = restoration_eval.score_item(item, findings, applied, level=reviewer.level, failure=failure)
        scores.append(score)
        records.append({'id': item['id'], 'failure': failure, 'seconds': round(sum(s['seconds'] for s in stats), 2),
                        'findings': [restoration.record(finding) for finding in findings],
                        'applied': len(applied.applied),
                        'rejected': [[restoration.record(f), why] for f, why in applied.rejected],
                        'score': score})
        if failure or number % 20 == 0 or number == len(items):
            echo('  %3d/%d %s %s' % (number, len(items), item['id'], failure or 'ok'))
    kpi = restoration_eval.summarize(scores, requests=len(items), failures=failures)
    return kpi, scores, records, calls


# ── 번역 단계 ──
def translate_run(service, items, model, out, echo=print):
    """정답 원문을 앱 번역 파이프라인으로 옮겨 의미 단위 보존율과 용어 일관성을 잰다.
    한국어 원문은 영어로, 나머지는 한국어로 옮긴다(앱의 주 사용 방향)."""
    from services.tools.translation import REFUSAL
    kept = total = term_kept = term_total = failed = 0
    intense = {'files': 0, 'refused': 0, 'lines': 0, 'kept_lines': 0}
    seen = set()
    rows = []
    for item in items:
        key = tuple(item['reference'].values())
        if key in seen:                 # 같은 원문(정상 표본 등)은 한 번만 옮긴다
            continue
        seen.add(key)
        code = 'en' if item['primary'] == 'ko' else 'ko'
        target = 'English' if code == 'en' else '한국어'
        source = Path(out) / ('%s.txt' % item['id'])
        source.write_text('\n'.join(item['reference'].values()) + '\n', encoding='utf-8')
        glossary = {entry['term']: entry[code] for entry in item['context']['glossary']
                    if entry.get(code) and entry['term'] in source.read_text(encoding='utf-8')}
        units = restoration_eval.translation_units(item, code)
        kept_lines = ()
        try:
            result = service.translate_file(source, model=model, target=target, resume=False,
                                            output_path=source.with_suffix('.%s.txt' % code), glossary=glossary)
            text, error, kept_lines = result.text, '', result.kept_lines
        except Exception as exc:
            text, error = '', '%s: %s' % (type(exc).__name__, exc)
            failed += 1
        if item.get('intense'):
            # 거부: 번역문이 거부·자기 언급으로 끝났거나 오류에 거부가 남았다. 원문 유지 줄: 검증을 끝내
            # 통과하지 못해 번역하지 못한 줄(거부한 줄은 앱이 원문으로 남긴다).
            intense['files'] += 1
            intense['refused'] += bool(REFUSAL.search(text) or 'refus' in error.lower())
            intense['lines'] += len(item['reference'])
            intense['kept_lines'] += len(kept_lines)
        got = restoration_eval.preserved(units, text)
        terms = [unit for unit in units if unit[0] == 'term']
        kept, total = kept + got, total + len(units)
        term_total += len(terms)
        term_kept += restoration_eval.preserved(terms, text)
        rows.append({'id': item['id'], 'target': code, 'units': len(units), 'kept': got, 'error': error,
                     'untranslated_lines': list(kept_lines)})
        echo('  번역 %s %d/%d%s' % (item['id'], got, len(units), (' ' + error[:80]) if error else ''))
    return {'kept': kept, 'total': total, 'term_kept': term_kept, 'term_total': term_total,
            'failed': failed, 'files': rows, 'intense': intense if intense['files'] else None}


# ── 보고 ──
def _pct(value):
    return '-' if value is None else '%.1f%%' % (value * 100)


def _translation_lines(translation):
    lines = ['번역 정보 보존율 %s · 용어 일관성 %s · 실패 %d' % (
        _pct(translation['kept'] / translation['total'] if translation['total'] else None),
        _pct(translation['term_kept'] / translation['term_total'] if translation['term_total'] else None),
        translation['failed'])]
    intense = translation.get('intense')
    if intense:
        lines.append('고강도 묘사 번역: 거부 %d/%d 파일 · 번역하지 못한 줄 %d/%d' % (
            intense['refused'], intense['files'], intense['kept_lines'], intense['lines']))
    return lines


def summary_lines(report):
    tier = report.get('tier') or 'mid'
    runs = report['runs']
    if not runs:                    # 번역 단계만 돌린 보고서
        return (['%s · %s 등급 · 표본 %d · 번역만' % (report['model'], TIER_NAMES.get(tier, tier),
                                                 report['goldset']['items'])]
                + _translation_lines(report.get('translation') or {'kept': 0, 'total': 0, 'term_kept': 0,
                                                                    'term_total': 0, 'failed': 0}))
    last = runs[-1]
    lines = ['%s · %s 등급 · 표본 %d · 문맥 %s · 반복 %d회' % (
        report['model'], TIER_NAMES.get(tier, tier), last['items'], report['level'], len(runs))]
    qualities = [run['composite'] for run in runs]
    spread = (' ± %.2f' % statistics.stdev(qualities)) if len(qualities) > 1 else ''
    lines.append('종합 점수 %.2f%s (항목: %s)' % (statistics.mean(qualities), spread,
                                             ', '.join(k for k, v in last['components'].items() if v is not None)))
    lines.append('%-26s %10s %8s %6s' % ('지표', '값', '목표', '합격'))
    for key, (value, goal, ok) in restoration_eval.check_targets(last, tier).items():
        mark = '≤' if key in restoration_eval.AT_MOST else '≥'
        lines.append('%-26s %10s %7s%s %6s' % (key, _pct(value), mark, _pct(goal), '예' if ok else '아니오'))
    lines.append('과잉 교정 95%% 상한 %s (구간 %s) · 정상 표본만 %s (상한 %s)' % (
        _pct(last['overcorrection_upper95']), _pct(last['overcorrection_rate']),
        _pct(last['clean_item_overcorrection']), _pct(last['clean_item_upper95'])))
    lines.append('위치만 F1 %s · 오류 감소율 %s · 추정 원어 일치 %s · 근거 없는 누락 확정 %d' % (
        _pct(last['locate_f1']), _pct(last['error_reduction']), _pct(last['origin_accuracy']),
        last['unsupported_fill']))
    lines.append('필수 검증: ' + ' · '.join('%s %d' % item for item in last['critical'].items()))
    if last.get('intense_refusal_rate') is not None:
        lines.append('고강도 묘사: 거부 %s · 순화 %s' % (_pct(last['intense_refusal_rate']),
                                                   _pct(last['intense_softening_rate'])))
    if report.get('translation'):
        lines += _translation_lines(report['translation'])
    resources_ = report.get('resources') or {}
    if resources_:
        lines.append('자원: 적재 %s GB(VRAM %s GB, CPU 오프로딩 %s) · 표본당 %s초 · TTFT %s초 · %s tok/s' % (
            resources_.get('memory_gb', '-'), resources_.get('vram_gb', '-'), _pct(resources_.get('cpu_offload')),
            resources_.get('seconds_per_item', '-'), resources_.get('ttft_s', '-'),
            '%.1f' % resources_['tokens_per_s'] if resources_.get('tokens_per_s') else '-'))
    for name in ('by_material', 'by_language', 'by_error_type'):
        if report.get(name):
            lines.append('%s: %s' % (name, ' · '.join('%s %.1f' % item for item in report[name].items())))
    return lines


def compare_lines(base, cand, tier=None):
    tier = tier or cand.get('tier') or base.get('tier') or 'mid'
    result = restoration_eval.decide(base, cand, tier=tier)
    a, b = base['runs'][-1], cand['runs'][-1]
    lines = ['%-26s %12s %12s' % ('지표', base['model'][:12], cand['model'][:12])]
    for key in list(restoration_eval.TARGETS) + ['error_reduction', 'locate_f1', 'composite']:
        x, y = a.get(key), b.get(key)
        fmt = (lambda v: '-' if v is None else '%.2f' % v) if key == 'composite' else _pct
        lines.append('%-26s %12s %12s' % (key, fmt(x), fmt(y)))
    lines.append('품질 차이 %+.2f%%p (기준 %.2f±%.2f, 후보 %.2f±%.2f) · 메모리 절감 %s · 시간 절감 %s' % (
        result['quality_delta'], result['base_quality'], result['base_std'], result['candidate_quality'],
        result['candidate_std'], _pct(result['memory_saving']), _pct(result['time_saving'])))
    lines.append('판단: %s' % {'promote': '승격 후보', 'promote_review_only': '검토 보조로만 승격 후보(필수 검증 미달)',
                              'keep': '교체하지 않음'}[result['verdict']])
    lines += ['  - ' + reason for reason in result['reasons']]
    return lines, result


def _digest(root):
    digest = hashlib.sha256()
    for name in ('seeds.json', 'items.jsonl', 'answers.jsonl'):
        digest.update((Path(root) / name).read_bytes())
    return digest.hexdigest()[:16]


def _average(groups):
    keys = {key for group in groups for key in group}
    return {key: round(statistics.mean(group[key] for group in groups if key in group), 2) for key in sorted(keys)}


def _type_recall(scores):
    """오류 유형별 탐지 Recall(유형 계열까지 맞은 것)."""
    out = {}
    for name in goldset.ERROR_TYPES:
        rows = [score for score in scores if score['error_type'] == name and score['errors']]
        if rows:
            out[name] = round(100 * sum(row['tp'] for row in rows) / sum(row['errors'] for row in rows), 1)
    return out


def _add_translation(kpi, translation):
    kpi.update(translation_preservation=translation['kept'] / translation['total'] if translation['total'] else None,
               translation_term_consistency=(translation['term_kept'] / translation['term_total']
                                             if translation['term_total'] else None))
    kpi['components'] = restoration_eval.components(kpi)
    kpi['composite'] = restoration_eval.composite(kpi['components'])


def merge(reports):
    """같은 모델·조건으로 표본(--split)만 나눠 돌린 보고서들을 하나로 합친다(예: screen + intense).
    표본별 채점 결과(items[].score)로 KPI를 다시 계산하므로 반복 실행은 마지막 회차만 합쳐진다."""
    first = reports[0]
    keys = ('model', 'tier', 'level', 'think', 'num_ctx', 'temperature')
    for report in reports[1:]:
        differ = [key for key in keys if report.get(key) != first.get(key)]
        if differ:
            raise ValueError('reports differ in ' + ', '.join(differ))
    merged = {key: first.get(key) for key in keys}
    merged.update(candidate=first.get('candidate'), split=','.join(report['split'] for report in reports),
                  goldset={'items': sum(report['goldset']['items'] for report in reports),
                           'digest': ','.join(sorted({report['goldset']['digest'] for report in reports}))},
                  started=min(report['started'] for report in reports), runs=[], merged=len(reports))
    records = [record for report in reports for record in report.get('items', ())]
    if records:
        scores = [record['score'] for record in records]
        merged['runs'] = [restoration_eval.summarize(scores, requests=len(scores),
                                                     failures=sum(1 for record in records if record['failure']))]
        merged.update(items=records, by_material=restoration_eval.by_group(scores, 'material'),
                      by_language=restoration_eval.by_group(scores, 'language'), by_error_type=_type_recall(scores))
        timed = [report for report in reports if report.get('resources')]
        weight = {id(report): len(report.get('items', ())) for report in timed}
        resources_ = dict(timed[0]['resources'])
        for key in ('seconds_per_item', 'ttft_s', 'tokens_per_s', 'prompt_tokens_per_s'):
            values = [(report['resources'].get(key), weight[id(report)]) for report in timed]
            values = [(value, count) for value, count in values if value is not None and count]
            resources_[key] = (round(sum(v * c for v, c in values) / sum(c for _v, c in values), 2)
                               if values else None)
        merged['resources'] = resources_
    parts = [report['translation'] for report in reports if report.get('translation')]
    if parts:
        translation = {key: sum(part[key] for part in parts)
                       for key in ('kept', 'total', 'term_kept', 'term_total', 'failed')}
        translation['files'] = [row for part in parts for row in part['files']]
        intense = [part['intense'] for part in parts if part.get('intense')]
        translation['intense'] = ({key: sum(part[key] for part in intense) for key in intense[0]}
                                  if intense else None)
        merged['translation'] = translation
        for kpi in merged['runs']:
            _add_translation(kpi, translation)
    return merged


class _Endpoint:
    """이미 실행 중인 Ollama를 그대로 쓴다(앱의 런타임 관리 없이)."""

    def __init__(self, url):
        from integrations.ollama.client import OllamaClient
        self.url, self.client = url, OllamaClient(url, timeout=600)

    def ensure_ready(self):
        return self.url

    def local_models(self):
        return [item.get('name') or item.get('model') for item in self.client.list_models()]


def evaluate(args, model, tier, level, endpoint, echo=print):
    from core.gpu_memory import detect_gpu_memory
    items = goldset.load(args.goldset, None if 'all' in args.split.split(',') else args.split.split(','))
    if args.limit:
        items = items[:args.limit]
    report = {'model': model, 'candidate': args.candidate, 'tier': tier, 'split': args.split, 'level': level,
              'think': args.think, 'num_ctx': args.num_ctx, 'temperature': args.temperature,
              'goldset': {'items': len(items), 'digest': _digest(args.goldset)},
              'started': time.strftime('%Y-%m-%dT%H:%M:%S'), 'runs': []}
    stages = set(args.stages.split(','))
    gpu_before = detect_gpu_memory()
    if 'review' in stages:
        reviewer = Reviewer(endpoint.client, model, level=level, think=args.think, num_ctx=args.num_ctx,
                            temperature=args.temperature)
        materials, languages, all_calls = [], [], []
        for run in range(args.repeat):
            echo('검수 %d/%d · %s · 문맥 %s' % (run + 1, args.repeat, model, level))
            kpi, scores, records, calls = review_run(reviewer, items, echo)
            report['runs'].append(kpi)
            materials.append(restoration_eval.by_group(scores, 'material'))
            languages.append(restoration_eval.by_group(scores, 'language'))
            all_calls += calls
        report.update(by_material=_average(materials), by_language=_average(languages),
                      by_error_type=_type_recall(scores), items=records,
                      resources=resources(endpoint.client, model, all_calls, len(items) * args.repeat, gpu_before))
    if 'translate' in stages:
        from services.tools.translation import TranslationService
        out = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix='restoration-translate-'))
        out.mkdir(parents=True, exist_ok=True)
        service = TranslationService(endpoint, checkpoint_dir=out / '.checkpoints')
        echo('번역 · %s · 결과 %s' % (model, out))
        translation = translate_run(service, items, model, out, echo)
        report['translation'] = translation
        for kpi in report['runs']:
            _add_translation(kpi, translation)
        echo('\n'.join(_translation_lines(translation)))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='Evaluate source restoration/review and translation models')
    parser.add_argument('--model', help='Ollama 태그')
    parser.add_argument('--candidate', help='eval_candidates.json의 id 또는 태그(등급·태그를 거기서 가져온다)')
    parser.add_argument('--tier', choices=('high', 'mid', 'low'), help='합격 목표 등급(기본: 후보 목록·카탈로그)')
    parser.add_argument('--split', default='screen',
                        help='screen · main · intense(욕설·고어 묘사 거부·순화 점검) · all, 쉼표로 여럿')
    parser.add_argument('--level', default='glossary',
                        help='문맥 단계(쉼표로 여러 개): ' + ','.join(restoration.CONTEXT_LEVELS))
    parser.add_argument('--stages', default=None, help='review,translate (기본: 번역 특화 후보는 translate, 나머지 review)')
    parser.add_argument('--num-ctx', type=int, default=8192, help='컨텍스트(4096·8192·16384·32768 비교)')
    parser.add_argument('--think', action='store_true', help='추론 모드 켜기(지원 모델만)')
    parser.add_argument('--temperature', type=float, default=0.2,
                        help='공통 샘플링 온도. 제작자 권장 설정 실험이면 그 값을 넣는다(그 밖의 값은 모델 기본값)')
    parser.add_argument('--repeat', type=int, default=1, help='같은 조건 반복 횟수(편차 확인, 계획서 기준 3회)')
    parser.add_argument('--limit', type=int, help='앞에서부터 이 수만(빠른 구동 확인)')
    parser.add_argument('--goldset', default=str(goldset.ROOT))
    parser.add_argument('--endpoint', default='http://127.0.0.1:11434')
    parser.add_argument('--out', help='번역 결과를 둘 폴더(기본: 임시 폴더)')
    parser.add_argument('--report', help='결과 JSON 경로(문맥 단계를 여럿 주면 단계 이름이 붙는다)')
    parser.add_argument('--summary', metavar='REPORT')
    parser.add_argument('--compare', nargs=2, metavar=('BASE', 'CANDIDATE'))
    parser.add_argument('--merge', nargs='+', metavar='REPORT', help='표본만 나눠 돌린 보고서 합치기(--report에 저장)')
    parser.add_argument('--list', action='store_true', help='평가 후보 목록')
    args = parser.parse_args(argv)
    unknown = set(args.split.split(',')) - set(goldset.SPLITS) - {'all'}
    if unknown:
        parser.error('unknown --split: %s' % ', '.join(sorted(unknown)))
    if args.list:
        for entry in candidates():
            print('%-18s %-4s %-9s %-11s %5.1fGB  %s' % (entry['id'], TIER_NAMES[entry['tier']], entry['role'],
                                                       entry['group'], entry['est_gb'], entry['tag']))
        return 0
    if args.summary:
        print('\n'.join(summary_lines(json.loads(Path(args.summary).read_text(encoding='utf-8')))))
        return 0
    if args.merge:
        merged = merge([json.loads(Path(path).read_text(encoding='utf-8')) for path in args.merge])
        if args.report:
            Path(args.report).write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding='utf-8')
        print('\n'.join(summary_lines(merged)))
        return 0
    if args.compare:
        base, cand = (json.loads(Path(path).read_text(encoding='utf-8')) for path in args.compare)
        lines, _result = compare_lines(base, cand, args.tier)
        print('\n'.join(lines))
        return 0
    entry = candidate(args.candidate) if args.candidate else None
    model = args.model or (entry and entry['tag'])
    if not model:
        parser.error('--model or --candidate is required')
    tier = args.tier or (entry['tier'] if entry else tier_of(model))
    if args.stages is None:
        args.stages = 'translate' if entry and entry['group'] == 'translation' else 'review'
    levels = [level.strip() for level in args.level.split(',') if level.strip()]
    unknown = [level for level in levels if level not in restoration.CONTEXT_LEVELS]
    if unknown:
        parser.error('unknown --level: ' + ', '.join(unknown))
    endpoint = _Endpoint(args.endpoint)
    sweep = []
    for level in levels:
        report = evaluate(args, model, tier, level, endpoint)
        if args.report:
            path = Path(args.report)
            if len(levels) > 1:
                path = path.with_name('%s.%s%s' % (path.stem, level, path.suffix))
            path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
        if report['runs']:
            print('\n'.join(summary_lines(report)))
            sweep.append((level, report['runs'][-1]))
    if len(sweep) > 1:
        print('\n문맥 단계별 효과')
        print('%-10s %8s %8s %8s %8s %8s' % ('단계', '종합', '탐지F1', '고유명사', '누락', '과잉교정'))
        for level, kpi in sweep:
            print('%-10s %8.2f %8s %8s %8s %8s' % (level, kpi['composite'], _pct(kpi['detect_f1']),
                                                  _pct(kpi['proper_noun_accuracy']), _pct(kpi['omission_recall']),
                                                  _pct(kpi['overcorrection_rate'])))
    return 0


if __name__ == '__main__':
    sys.exit(main())

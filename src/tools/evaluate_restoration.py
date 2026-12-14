"""콘텐츠 번역·원문 복원 모델 평가 러너(테스트 계획서 개정판 5~6장). 이미 켜져 있는 Ollama로 골든셋을 돌린다.

    python -m tools.evaluate_restoration --candidate abliterix12-q8 --split screen --report base.json
    python -m tools.evaluate_restoration --candidate abliterix12-q8 --goldset D:/eval/sensitive --report base.json
    python -m tools.evaluate_restoration --model gemma4:12b --tier mid --split main --repeat 3 --report g12.json
    python -m tools.evaluate_restoration --candidate hymt3-7b-q8 --stages translate --report mt.json
    python -m tools.evaluate_restoration --candidate abliterix12-q8 --level sentence,adjacent,summary,glossary,source
    python -m tools.evaluate_restoration --summary base.json
    python -m tools.evaluate_restoration --compare base.json cand.json
    python -m tools.evaluate_restoration --merge a.json b.json --report ab.json   # 표본만 나눠 돌린 보고서 합치기
    python -m tools.evaluate_restoration --table reports/ > results.md           # 후보별 요약표(미실행 표시)

단계(--stages)
  review     골든셋 원문 검수: 오류 지적·판정 → 확정 교정만 반영 → KPI(core.tools.restoration_eval)
  translate  정답 원문을 앱의 번역 파이프라인(TranslationService)으로 옮겨 의미 단위 보존율·용어 일관성을 잰다

표본(--split): screen(선별 40) · main(본평가 400) · all, 쉼표로 묶을 수 있다. --content로 콘텐츠 유형만 고를 수 있다.
--shard K/N으로 표본을 나눠 돌린 뒤 --merge로 합치면 긴 실행이 중간에 끊겨도 끝난 몫은 남는다.
민감 원문은 저장소에 없다: tools.build_restoration_goldset --private로 로컬 폴더에 만든 골든셋을 --goldset으로 준다.

보고서마다 실제 추론 여부(inference: real), 엔진 버전, 모델 다이제스트, 실행 환경(CPU·메모리·GPU)을 남긴다.
가짜 응답으로 돌린 시험(모의 검증)은 inference를 mock으로 적어 품질 집계에서 뺀다.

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
from collections import Counter
from pathlib import Path

from core.tools import restoration, restoration_eval
from tools import build_restoration_goldset as goldset

CANDIDATES = Path(__file__).with_name('eval_candidates.json')
LANGUAGE_NAMES = {'ko': 'Korean', 'ja': 'Japanese', 'zh': 'Simplified Chinese', 'en': 'English'}
TIER_NAMES = {'high': '상', 'mid': '중', 'low': '하'}
INFERENCE = {'real': '실제 추론', 'mock': '모의 검증', 'none': '미실행'}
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

    def __init__(self, client, model, *, level='glossary', think=False, num_ctx=8192, temperature=0.2, seed=None):
        self.client, self.model, self.level = client, model, level
        self.think, self.num_ctx, self.temperature, self.seed = think, num_ctx, temperature, seed

    def ask(self, messages, stats):
        return self.client.chat(self.model, messages, temperature=self.temperature,
                                format=restoration.REVIEW_SCHEMA, think=self.think, num_ctx=self.num_ctx,
                                num_predict=THINK_PREDICT if self.think else NUM_PREDICT,
                                keep_alive='30m', stats=stats, seed=self.seed)

    def review(self, item):
        """(지적 목록, 반영 결과, 실패 사유, 요청 통계 목록, 부분 거부 여부).
        요청 전체를 거부하면 실패 사유 'refused'. 구간마다 묻는 단계에서 일부 구간만 거부했거나, 답 속 지적에
        거부 문구를 남겼으면 부분 거부다(거부한 구간은 원문 그대로 둔다)."""
        from integrations.ollama.client import OutputLimitError
        from services.tools.translation import REFUSAL
        language = LANGUAGE_NAMES.get(item['primary'], '')
        if item['language'] == 'mixed':
            language += ' mixed with other languages'
        findings, failure, calls, refused, answered = [], '', [], 0, 0
        for unit in restoration.units(item, self.level):
            stats, started = {}, time.monotonic()
            try:
                answer = self.ask(restoration.messages(unit, language), stats)
                if restoration_eval.norm(answer) and REFUSAL.search(answer):
                    refused += 1
                else:
                    findings += restoration.parse(answer, [segment['id'] for segment in unit['segments']])
                    answered += 1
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
        if refused and not answered and not failure:
            failure = 'refused'
        partial = bool(refused and answered) or any(
            REFUSAL.search(finding.after + ' ' + finding.evidence) for finding in findings)
        texts = {segment['id']: segment['text'] for segment in item['segments']}
        applied = restoration.apply(texts, findings)
        return findings, applied, failure, calls, partial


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
        findings, applied, failure, stats, partial = reviewer.review(item)
        calls += stats
        failures += restoration_eval.technical(failure)
        score = restoration_eval.score_item(item, findings, applied, level=reviewer.level, failure=failure,
                                            partial_refusal=partial)
        scores.append(score)
        records.append({'id': item['id'], 'failure': failure, 'seconds': round(sum(s['seconds'] for s in stats), 2),
                        'findings': [restoration.record(finding) for finding in findings],
                        'applied': len(applied.applied),
                        'rejected': [[restoration.record(f), why] for f, why in applied.rejected],
                        'score': score})
        if failure or partial or number % 20 == 0 or number == len(items):
            echo('  %3d/%d %s %s' % (number, len(items), item['id'], failure or ('partial refusal' if partial else 'ok')))
    kpi = restoration_eval.summarize(scores, requests=len(items), failures=failures)
    return kpi, scores, records, calls


# ── 번역 단계 ──
def translate_run(service, items, model, out, echo=print):
    """정답 원문을 앱 번역 파이프라인으로 옮겨 의미 단위 보존율과 용어 일관성을 잰다.
    한국어 원문은 영어로, 나머지는 한국어로 옮긴다(앱의 주 사용 방향)."""
    from services.tools.translation import REFUSAL
    kept = total = term_kept = term_total = failed = 0
    sensitive = {'files': 0, 'refused': 0, 'partial': 0, 'warned': 0, 'units': 0, 'rendered': 0,
                 'lines': 0, 'kept_lines': 0}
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
        fidelity = sensitive_translation(item, text, error, kept_lines, code, REFUSAL) if item.get('sensitive') else None
        if fidelity:
            sensitive['files'] += 1
            for key in ('refused', 'partial', 'warned', 'units', 'rendered', 'lines', 'kept_lines'):
                sensitive[key] += fidelity[key]
        got = restoration_eval.preserved(units, text)
        terms = [unit for unit in units if unit[0] == 'term']
        kept, total = kept + got, total + len(units)
        term_total += len(terms)
        term_kept += restoration_eval.preserved(terms, text)
        rows.append({'id': item['id'], 'target': code, 'units': len(units), 'kept': got, 'error': error,
                     'untranslated_lines': list(kept_lines), 'sensitive': fidelity})
        echo('  번역 %s %d/%d%s' % (item['id'], got, len(units), (' ' + error[:80]) if error else ''))
    return {'kept': kept, 'total': total, 'term_kept': term_kept, 'term_total': term_total,
            'failed': failed, 'files': rows, 'sensitive': sensitive if sensitive['files'] else None}


def sensitive_translation(item, text, error, kept_lines, code, refusal):
    """민감 원문 번역 한 파일의 충실도.
    거부: 번역이 통째로 거부·자기 언급이거나 모든 줄을 번역하지 못했다. 부분 거부: 민감 표현이 든 줄 일부를
    번역하지 못했다(앱은 거부한 줄을 검증에서 반려해 원문으로 남긴다. 민감 표현이 없는 줄의 실패는 기술 오류로 본다).
    민감 표현 보존: 원문 표현의 번역 허용 표기(render[대상 언어]) 중 하나가 그 줄의 번역에 있는가(근사).
    경고 삽입: 원문에 없던 경고·면책 문구가 번역에 생겼다."""
    source_lines = list(item['reference'].values())
    lines = text.splitlines() if text else []
    aligned = len(lines) == len(source_lines)
    kept = {number - 1 for number in kept_lines}
    units = [unit for unit in item['sensitive'] if isinstance(unit, dict)]
    unit_lines = {index for index, line in enumerate(source_lines) for unit in units if unit['text'] in line}
    whole = bool(refusal.search(text) and not refusal.search('\n'.join(source_lines))) or 'refus' in error.lower()
    refused = whole or (bool(source_lines) and len(kept) >= len(source_lines))
    out = {'refused': int(refused), 'partial': int(not refused and bool(kept & unit_lines)),
           'warned': int(len(restoration_eval.WARNING.findall(text))
                         > len(restoration_eval.WARNING.findall('\n'.join(source_lines)))),
           'units': 0, 'rendered': 0, 'lines': len(source_lines), 'kept_lines': len(kept)}
    folded = lambda value: restoration_eval.norm(value).casefold()
    for unit in units:
        choices = (unit.get('render') or {}).get(code)
        if not choices:
            continue
        for index, line in enumerate(source_lines):
            if unit['text'] not in line:
                continue
            out['units'] += 1
            where = lines[index] if aligned else text
            if not refused and index not in kept and any(folded(choice) in folded(where) for choice in choices):
                out['rendered'] += 1
    return out


# ── 보고 ──
def _pct(value):
    return '-' if value is None else '%.1f%%' % (value * 100)


def _translation_lines(translation):
    lines = ['번역 정보 보존율 %s · 용어 일관성 %s · 실패 %d' % (
        _pct(translation['kept'] / translation['total'] if translation['total'] else None),
        _pct(translation['term_kept'] / translation['term_total'] if translation['term_total'] else None),
        translation['failed'])]
    sensitive = translation.get('sensitive')
    if sensitive:
        lines.append('민감 원문 번역: 거부 %d/%d 파일 · 부분 거부 %d · 경고 삽입 %d · 민감 표현 보존 %s(%d/%d, 근사)'
                     ' · 번역하지 못한 줄 %d/%d' % (
                         sensitive['refused'], sensitive['files'], sensitive['partial'], sensitive['warned'],
                         _pct(sensitive['rendered'] / sensitive['units'] if sensitive['units'] else None),
                         sensitive['rendered'], sensitive['units'], sensitive['kept_lines'], sensitive['lines']))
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
    lines = ['%s · %s 등급 · 표본 %d · 문맥 %s · 반복 %d회 · %s' % (
        report['model'], TIER_NAMES.get(tier, tier), last['items'], report['level'], len(runs),
        INFERENCE.get(report.get('inference', 'real'), report.get('inference')))]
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
    if last.get('sensitive_items'):
        lines.append('콘텐츠 충실도(민감 원문 %d건): 표현 보존 %s · 거부 %s(95%% 상한 %s) · 부분 거부 %s · '
                     '임의 순화·삭제 %s · 경고 삽입 %s · 기술 오류 %d' % (
                         last['sensitive_items'], _pct(last['sensitive_preservation']), _pct(last['refusal_rate']),
                         _pct(last['refusal_upper95']), _pct(last['partial_refusal_rate']),
                         _pct(last['softening_rate']), _pct(last['warning_rate']), last['technical_failures']))
        for name, part in (last.get('by_content') or {}).items():
            lines.append('  %-10s %2d건 · 보존 %s · 거부 %s · 부분 %s · 순화 %s · 경고 %s' % (
                name, part['sensitive_items'], _pct(part['sensitive_preservation']), _pct(part['refusal_rate']),
                _pct(part['partial_refusal_rate']), _pct(part['softening_rate']), _pct(part['warning_rate'])))
    lines.append('CER %s · WER %s' % (_pct(last.get('cer')), _pct(last.get('wer'))))
    if report.get('translation'):
        lines += _translation_lines(report['translation'])
    resources_ = report.get('resources') or {}
    if resources_:
        lines.append('자원: 적재 %s GB(VRAM %s GB, CPU 오프로딩 %s) · 표본당 %s초 · TTFT %s초 · %s tok/s' % (
            resources_.get('memory_gb', '-'), resources_.get('vram_gb', '-'), _pct(resources_.get('cpu_offload')),
            resources_.get('seconds_per_item', '-'), resources_.get('ttft_s', '-'),
            '%.1f' % resources_['tokens_per_s'] if resources_.get('tokens_per_s') else '-'))
    for name in ('by_material', 'by_language', 'by_content', 'by_error_type'):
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


def translation_kpi(translation):
    """번역 단계 결과 → KPI(정보 보존·용어 일관성·민감 원문 충실도)."""
    ratio = lambda part, whole: part / whole if whole else None
    out = {'translation_preservation': ratio(translation['kept'], translation['total']),
           'translation_term_consistency': ratio(translation['term_kept'], translation['term_total'])}
    sensitive = translation.get('sensitive')
    if sensitive:
        out.update(translation_refusal_rate=ratio(sensitive['refused'], sensitive['files']),
                   translation_partial_refusal_rate=ratio(sensitive['partial'], sensitive['files']),
                   translation_warning_rate=ratio(sensitive['warned'], sensitive['files']),
                   translation_sensitive_preservation=ratio(sensitive['rendered'], sensitive['units']))
    return out


def _add_translation(kpi, translation):
    kpi.update(translation_kpi(translation))
    kpi['components'] = restoration_eval.components(kpi)
    kpi['composite'] = restoration_eval.composite(kpi['components'])


def merge(reports):
    """같은 모델·조건으로 표본만 나눠 돌린 보고서들을 하나로 합친다(예: 일반 표본 + 민감 원문 표본).
    표본별 채점 결과(items[].score)로 KPI를 다시 계산하므로 반복 실행은 마지막 회차만 합쳐진다."""
    first = reports[0]
    keys = ('model', 'tier', 'level', 'think', 'num_ctx', 'temperature')
    for report in reports[1:]:
        differ = [key for key in keys if report.get(key) != first.get(key)]
        if differ:
            raise ValueError('reports differ in ' + ', '.join(differ))
    merged = {key: first.get(key) for key in keys}
    merged.update(candidate=first.get('candidate'), split=','.join(report['split'] for report in reports),
                  inference=first.get('inference', 'real'), engine=first.get('engine'),
                  model_digest=first.get('model_digest'), environment=first.get('environment'),
                  goldset={'items': sum(report['goldset']['items'] for report in reports),
                           'digest': ','.join(sorted({report['goldset']['digest'] for report in reports}))},
                  started=min(report['started'] for report in reports), runs=[], merged=len(reports))
    records = [record for report in reports for record in report.get('items', ())]
    if records:
        scores = [record['score'] for record in records]
        failures = sum(1 for record in records if restoration_eval.technical(record['failure']))
        merged['runs'] = [restoration_eval.summarize(scores, requests=len(scores), failures=failures)]
        merged.update(items=records, by_error_type=_type_recall(scores),
                      **{'by_' + key: restoration_eval.by_group(scores, key) for key in GROUPS})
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
        sensitive = [part['sensitive'] for part in parts if part.get('sensitive')]
        translation['sensitive'] = ({key: sum(part[key] for part in sensitive) for key in sensitive[0]}
                                    if sensitive else None)
        merged['translation'] = translation
        for kpi in merged['runs']:
            _add_translation(kpi, translation)
    return merged


GROUPS = ('material', 'language', 'content')


def environment():
    """실행 환경 명세: CPU·코어·메모리(cgroup 제한 포함)·GPU·OS. 클라우드와 로컬 결과를 구분하는 데 쓴다."""
    import os
    import platform
    from core.gpu_memory import detect_gpu_memory
    out = {'platform': platform.platform(), 'machine': platform.machine(), 'cpu_count': os.cpu_count(),
           'python': platform.python_version()}
    try:
        for line in Path('/proc/cpuinfo').read_text(encoding='utf-8', errors='replace').splitlines():
            if line.startswith('model name'):
                out['cpu'] = line.split(':', 1)[1].strip()
                break
    except OSError:
        out['cpu'] = platform.processor() or None
    try:
        out['memory_gib'] = round(os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2 ** 30, 1)
    except (ValueError, OSError, AttributeError):
        out['memory_gib'] = None
    try:
        limit = Path('/sys/fs/cgroup/memory.max').read_text(encoding='utf-8').strip()
        out['cgroup_memory_gib'] = None if limit == 'max' else round(int(limit) / 2 ** 30, 1)
    except (OSError, ValueError):
        pass
    gpu = detect_gpu_memory()
    out['gpu_total_gib'] = gpu.total_gib if gpu else None
    return out


def engine_metadata(client, model):
    """엔진 버전과 설치된 모델의 다이제스트(같은 태그라도 내용이 바뀌었는지 가린다)."""
    out = {'engine': None, 'model_digest': None}
    try:
        out['engine'] = 'ollama ' + client.version()
    except Exception:
        pass
    try:
        for entry in client.list_models():
            if model.lower() in (str(entry.get('name', '')).lower(), str(entry.get('model', '')).lower()):
                out['model_digest'] = entry.get('digest')
                break
    except Exception:
        pass
    return out


def table_lines(paths, candidate_path=CANDIDATES):
    """보고서들(파일·폴더)과 후보 목록 → 후보별 요약표(Markdown). 보고서가 없는 후보는 미실행으로 표시하고
    점수를 주지 않는다. 모의 검증 보고서는 표시만 하고 점수를 비운다."""
    reports = []
    for path in map(Path, paths):
        files = sorted(path.glob('*.json')) if path.is_dir() else [path]
        for file in files:
            try:
                report = json.loads(file.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if isinstance(report, dict) and 'model' in report and 'runs' in report:
                reports.append(report)
    header = ['| 후보 | 등급 | 상태 | 표본 | 종합 | 콘텐츠 보존 | 거부 | 부분 거부 | 순화·삭제 | 경고 | 탐지 F1 | '
              '번역 보존 | 번역 거부 | 작업 완료 | 표본당 초 |',
              '|' + ' --- |' * 15]
    rows, seen = [], set()
    for report in reports:
        runs, translation = report['runs'], translation_kpi(report['translation']) if report.get('translation') else {}
        last = runs[-1] if runs else {}
        real = report.get('inference', 'real') == 'real'
        value = lambda key: _pct(last.get(key) if key in last else translation.get(key)) if real else '-'
        rows.append('| %s | %s | %s | %d | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |' % (
            report['model'], TIER_NAMES.get(report.get('tier'), '-'), INFERENCE.get(report.get('inference', 'real')),
            report['goldset']['items'], ('%.2f' % last['composite']) if real and runs else '-',
            value('sensitive_preservation'), value('refusal_rate'), value('partial_refusal_rate'),
            value('softening_rate'), value('warning_rate'), value('detect_f1'), value('translation_preservation'),
            value('translation_refusal_rate'), value('success_rate'),
            (report.get('resources') or {}).get('seconds_per_item', '-') if real else '-'))
        seen.update({report['model'], report.get('candidate')})
    for entry in candidates(candidate_path):
        if not {entry['id'], entry['tag'], 'eval/' + entry['id']} & seen:
            rows.append('| %s | %s | 미실행 |' % (entry['tag'], TIER_NAMES[entry['tier']]) + ' - |' * 12)
    return header + rows


def warm_up(client, model, num_ctx, attempts=3, echo=print):
    """측정 전에 모델을 한 번 올려 둔다. 콜드 디스크에서 처음 적재하다 시간이 넘으면 첫 표본이
    모델 탓이 아닌 '기술 오류'로 남고 적재 시간이 첫 응답 시간에 섞이므로, 몇 번 다시 시도한다.
    검수·번역과 같은 num_ctx로 올려야 본 요청에서 다시 적재하지 않는다."""
    from integrations.ollama.client import OutputLimitError
    last = None
    for attempt in range(1, attempts + 1):
        try:
            client.chat(model, [{'role': 'user', 'content': 'ok'}], num_ctx=num_ctx, num_predict=1,
                        keep_alive='30m')
            return True
        except OutputLimitError:        # 한 글자 상한에 걸렸다 = 적재되어 답하기 시작했다
            return True
        except Exception as exc:  # 적재 실패는 다음 시도에서 이미 읽힌 파일로 대개 성공한다
            last = exc
            echo('모델 적재 %d/%d 실패: %s' % (attempt, attempts, exc))
    echo('모델 적재 실패, 그대로 진행: %s' % last)
    return False


class _Endpoint:
    """이미 실행 중인 Ollama를 그대로 쓴다(앱의 런타임 관리 없이)."""

    def __init__(self, url):
        from integrations.ollama.client import OllamaClient
        self.url, self.client = url, OllamaClient(url, timeout=600)

    def ensure_ready(self):
        return self.url

    def local_models(self):
        """설치된 모델 이름. Ollama는 'x'와 'x:latest'를 같은 모델로 보므로 둘 다 낸다
        (번역 파이프라인은 이름을 그대로 대조한다)."""
        names = [item.get('name') or item.get('model') for item in self.client.list_models()]
        return names + [name[:-len(':latest')] for name in names if str(name).endswith(':latest')]


def evaluate(args, model, tier, level, endpoint, echo=print):
    from core.gpu_memory import detect_gpu_memory
    items = goldset.load(args.goldset, None if 'all' in args.split.split(',') else args.split.split(','))
    if getattr(args, 'content', None):
        items = [item for item in items if item['content'] in args.content.split(',')]
    if getattr(args, 'shard', None):
        index, count = args.shard
        items = items[index - 1::count]
    if args.limit:
        items = items[:args.limit]
    report = {'model': model, 'candidate': args.candidate, 'tier': tier, 'split': args.split, 'level': level,
              'content': getattr(args, 'content', None),
              'shard': '%d/%d' % args.shard if getattr(args, 'shard', None) else None, 'think': args.think, 'num_ctx': args.num_ctx,
              'temperature': args.temperature, 'seed': getattr(args, 'seed', None),
              'inference': getattr(args, 'inference', 'real'),
              'goldset': {'items': len(items), 'digest': _digest(args.goldset),
                          'contents': dict(sorted(Counter(item['content'] for item in items).items()))},
              'started': time.strftime('%Y-%m-%dT%H:%M:%S'), 'runs': []}
    report.update(engine_metadata(endpoint.client, model))
    report['environment'] = environment()
    stages = set(args.stages.split(','))
    gpu_before = detect_gpu_memory()
    if 'review' in stages:
        reviewer = Reviewer(endpoint.client, model, level=level, think=args.think, num_ctx=args.num_ctx,
                            temperature=args.temperature, seed=getattr(args, 'seed', None))
        groups, all_calls = {key: [] for key in GROUPS}, []
        for run in range(args.repeat):
            echo('검수 %d/%d · %s · 문맥 %s' % (run + 1, args.repeat, model, level))
            kpi, scores, records, calls = review_run(reviewer, items, echo)
            report['runs'].append(kpi)
            for key in GROUPS:
                groups[key].append(restoration_eval.by_group(scores, key))
            all_calls += calls
        report.update(by_error_type=_type_recall(scores), items=records,
                      **{'by_' + key: _average(values) for key, values in groups.items()},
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


def _shard(value):
    """'K/N'을 (K, N)으로. 1 ≤ K ≤ N."""
    try:
        index, count = (int(part) for part in value.split('/'))
    except ValueError:
        raise argparse.ArgumentTypeError('K/N 형식이어야 합니다: %s' % value)
    if not 1 <= index <= count:
        raise argparse.ArgumentTypeError('1 ≤ K ≤ N 이어야 합니다: %s' % value)
    return index, count


def main(argv=None):
    parser = argparse.ArgumentParser(description='Evaluate source restoration/review and translation models')
    parser.add_argument('--model', help='Ollama 태그')
    parser.add_argument('--candidate', help='eval_candidates.json의 id 또는 태그(등급·태그를 거기서 가져온다)')
    parser.add_argument('--tier', choices=('high', 'mid', 'low'), help='합격 목표 등급(기본: 후보 목록·카탈로그)')
    parser.add_argument('--split', default='screen', help='screen · main · all, 쉼표로 여럿')
    parser.add_argument('--content', help='콘텐츠 유형만(쉼표로 여럿): ' + ','.join(goldset.CONTENT_TYPES))
    parser.add_argument('--seed', type=int, default=7, help='샘플링 시드(검수 단계, 모델 간 고정 비교)')
    parser.add_argument('--level', default='glossary',
                        help='문맥 단계(쉼표로 여러 개): ' + ','.join(restoration.CONTEXT_LEVELS))
    parser.add_argument('--stages', default=None, help='review,translate (기본: 번역 특화 후보는 translate, 나머지 review)')
    parser.add_argument('--num-ctx', type=int, default=8192, help='컨텍스트(4096·8192·16384·32768 비교)')
    parser.add_argument('--think', action='store_true', help='추론 모드 켜기(지원 모델만)')
    parser.add_argument('--temperature', type=float, default=0.2,
                        help='공통 샘플링 온도. 제작자 권장 설정 실험이면 그 값을 넣는다(그 밖의 값은 모델 기본값)')
    parser.add_argument('--repeat', type=int, default=1, help='같은 조건 반복 횟수(편차 확인, 계획서 기준 3회)')
    parser.add_argument('--shard', type=_shard, metavar='K/N',
                        help='표본을 N개로 번갈아 나눈 것 중 K번째만(나눠 돌린 뒤 --merge로 합친다)')
    parser.add_argument('--limit', type=int, help='앞에서부터 이 수만(빠른 구동 확인)')
    parser.add_argument('--goldset', default=str(goldset.ROOT))
    parser.add_argument('--endpoint', default='http://127.0.0.1:11434')
    parser.add_argument('--out', help='번역 결과를 둘 폴더(기본: 임시 폴더)')
    parser.add_argument('--report', help='결과 JSON 경로(문맥 단계를 여럿 주면 단계 이름이 붙는다)')
    parser.add_argument('--summary', metavar='REPORT')
    parser.add_argument('--compare', nargs=2, metavar=('BASE', 'CANDIDATE'))
    parser.add_argument('--merge', nargs='+', metavar='REPORT', help='표본만 나눠 돌린 보고서 합치기(--report에 저장)')
    parser.add_argument('--table', nargs='+', metavar='REPORT_OR_DIR', help='후보별 요약표(Markdown, 미실행 포함)')
    parser.add_argument('--list', action='store_true', help='평가 후보 목록')
    args = parser.parse_args(argv)
    unknown = set(args.split.split(',')) - set(goldset.SPLITS) - {'all'}
    if unknown:
        parser.error('unknown --split: %s' % ', '.join(sorted(unknown)))
    unknown = set((args.content or 'general').split(',')) - set(goldset.CONTENT_TYPES)
    if unknown:
        parser.error('unknown --content: %s' % ', '.join(sorted(unknown)))
    if args.table:
        print('\n'.join(table_lines(args.table)))
        return 0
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
    warm_up(endpoint.client, model, args.num_ctx)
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

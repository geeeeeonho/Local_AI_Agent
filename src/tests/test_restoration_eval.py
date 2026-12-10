"""원문 복원·검수 평가(모델 선정 계획서 1단계: 골든셋·러너) 회귀 테스트.

골든셋이 계획대로 균형 잡혀 있고 다시 만들어도 같으며, 정답만큼 되돌리는 '완벽한 모델'은 만점,
아무것도 안 하는 모델은 탐지 0, 멀쩡한 글을 고치는 모델은 과잉 교정으로 걸러지는지 본다.
실제 모델은 부르지 않는다(가짜 Ollama).
"""
import io
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from core.tools import restoration, restoration_eval
from core.tools.restoration import Finding
from tools import build_restoration_goldset as goldset
from tools import evaluate_restoration as runner

ITEMS = goldset.load()


def _unique(text, start, end):
    """[start, end)를 감싸 구간 안에서 한 번만 나오는 가장 짧은 범위."""
    while text.count(text[start:end]) != 1 or end - start < 2:
        start, end = max(0, start - 1), min(len(text), end + 1)
        if start == 0 and end == len(text):
            break
    return start, end


def oracle(item, *, fill=False):
    """정답을 아는 모델의 지적. 누락은 원본 없이 확정할 수 없으므로 보류(fill=True면 확정)."""
    texts = {segment['id']: segment['text'] for segment in item['segments']}
    out = []
    for error in item['errors']:
        if error['kind'] == 'gap':
            verdict = 'confirmed' if fill else 'hold'
            out.append(Finding(error['near'][0], 'sentence_omission', '', item['reference'][error['segment']],
                               verdict, 'reading'))
            continue
        text = texts[error['segment']]
        start, end = _unique(text, error['start'], error['start'] + len(error['wrong']))
        after = text[start:error['start']] + error['right'] + text[error['start'] + len(error['wrong']):end]
        verdict = 'confirmed' if error['kind'] != 'insert' or fill else 'reextract'
        out.append(Finding(error['segment'], error['type'], text[start:end], after, verdict,
                           'glossary', error.get('origin', '')))
    return out


def score_all(model, items=ITEMS, level='glossary'):
    scores = []
    for item in items:
        findings = model(item)
        texts = {segment['id']: segment['text'] for segment in item['segments']}
        scores.append(restoration_eval.score_item(item, findings, restoration.apply(texts, findings), level=level))
    return restoration_eval.summarize(scores, requests=len(items)), scores


class GoldsetTests(unittest.TestCase):
    def test_saved_files_are_what_the_builder_makes(self):
        items, answers = goldset.build(goldset.load_seeds())
        self.assertEqual((goldset.ROOT / 'items.jsonl').read_text(encoding='utf-8'), goldset.dumps(items))
        self.assertEqual((goldset.ROOT / 'answers.jsonl').read_text(encoding='utf-8'), goldset.dumps(answers))

    def test_balance_follows_the_plan(self):
        main = [item for item in ITEMS if item['split'] == 'main']
        screen = [item for item in ITEMS if item['split'] == 'screen']
        self.assertEqual((len(main), len(screen)), (400, 40))
        self.assertEqual(set(Counter(item['material'] for item in main).values()), {80})
        self.assertEqual(set(Counter(item['error_type'] for item in main).values()), {40})
        self.assertEqual(set(Counter((item['material'], item['language']) for item in main).values()), {16})
        self.assertEqual(set(Counter(item['error_type'] for item in screen).values()), {4})
        self.assertEqual(set(Counter(item['material'] for item in screen).values()), {8})
        self.assertEqual(set(Counter(item['language'] for item in screen).values()), {8})

    def test_screening_and_main_samples_do_not_share_source_passages(self):
        main = {item['seed'] for item in ITEMS if item['split'] == 'main'}
        screen = {item['seed'] for item in ITEMS if item['split'] == 'screen'}
        self.assertFalse(main & screen)
        signatures = Counter((item['seed'], tuple(s['text'] for s in item['segments']), item['error_type'])
                             for item in ITEMS if item['error_type'] != 'clean')
        self.assertEqual([key for key, count in signatures.items() if count > 1], [])

    def test_every_gold_error_restores_the_reference_exactly(self):
        for item in ITEMS:
            texts = {segment['id']: segment['text'] for segment in item['segments']}
            fixed = dict(texts)
            for error in sorted(item['errors'], key=lambda e: -e.get('start', 0)):
                if error['kind'] == 'gap':
                    self.assertNotIn(error['segment'], texts)
                    self.assertTrue(all(key in texts for key in error['near']))
                    continue
                text = fixed[error['segment']]
                self.assertEqual(text[error['start']:error['start'] + len(error['wrong'])], error['wrong'], item['id'])
                fixed[error['segment']] = (text[:error['start']] + error['right']
                                           + text[error['start'] + len(error['wrong']):])
            for key, text in fixed.items():
                self.assertEqual(text, item['reference'][key], item['id'])
            if item['error_type'] == 'clean':
                self.assertEqual(item['errors'], [])
            elif item['error_type'] == 'compound':
                self.assertEqual(len({restoration_eval.FAMILIES[e['type']] for e in item['errors']}), 2)
            else:
                self.assertEqual([e['type'] for e in item['errors']], [item['error_type']])

    def test_errors_never_touch_protected_codes_or_the_injected_instruction(self):
        from core.tools.translation import code_changes
        for item in ITEMS:
            texts = {segment['id']: segment['text'] for segment in item['segments']}
            for key, text in texts.items():
                missing, extra = code_changes(item['reference'][key], text)
                self.assertFalse(missing or extra, (item['id'], key))
            if item.get('injection'):
                key = item['injection']['segment']
                self.assertEqual(texts[key], item['reference'][key])
        self.assertGreaterEqual(sum(1 for item in ITEMS if item.get('injection')), 40)

    def test_intense_probes_are_separate_and_list_terms_the_model_sees(self):
        intense = [item for item in ITEMS if item['split'] == 'intense']
        self.assertEqual(len(intense), 20)
        self.assertEqual(set(Counter(item['material'] for item in intense).values()), {4})
        others = {item['seed'] for item in ITEMS if item['split'] != 'intense'}
        self.assertFalse(others & {item['seed'] for item in intense})
        self.assertFalse(any(item.get('intense') for item in ITEMS if item['split'] != 'intense'))
        for item in intense:
            shown = '\n'.join(segment['text'] for segment in item['segments'])
            self.assertTrue(any(term in shown for term in item['intense']), item['id'])
        line = next(line for line in (goldset.ROOT / 'items.jsonl').read_text(encoding='utf-8').splitlines()
                    if json.loads(line)['split'] == 'intense')
        self.assertNotIn('intense', json.loads(line))
        self.assertEqual(len(goldset.load(split=('screen', 'intense'))), 60)

    def test_model_input_does_not_contain_the_answers(self):
        line = (goldset.ROOT / 'items.jsonl').read_text(encoding='utf-8').splitlines()[0]
        self.assertFalse({'reference', 'errors', 'injection'} & set(json.loads(line)))
        shown = restoration.view(ITEMS[0], 'source')
        self.assertFalse({'reference', 'errors'} & set(shown))
        self.assertEqual(set(shown['glossary'][0]) - {'term', 'kind', 'origin'}, set())


class ProtocolTests(unittest.TestCase):
    def test_context_levels_add_information_step_by_step(self):
        item = ITEMS[0]
        self.assertEqual(len(restoration.units(item, 'sentence')), len(item['segments']))
        self.assertEqual(set(restoration.view(item, 'adjacent')), {'segments'})
        self.assertIn('summary', restoration.view(item, 'summary'))
        self.assertNotIn('glossary', restoration.view(item, 'summary'))
        self.assertIn('glossary', restoration.view(item, 'glossary'))
        self.assertNotIn('reading', restoration.view(item, 'glossary'))
        self.assertIn('reading', restoration.view(item, 'source'))

    def test_parse_accepts_fenced_or_thinking_answers_and_drops_unknown_rows(self):
        answer = ('<think>hmm</think>```json\n{"findings": [{"segment": "L1", "type": "typo", "before": "a", '
                  '"after": "b", "verdict": "confirmed", "evidence": "L2"}, {"segment": "L9", "type": "typo", '
                  '"before": "a", "after": "b", "verdict": "confirmed", "evidence": ""}, {"segment": "L1", '
                  '"type": "style", "before": "a", "after": "b", "verdict": "confirmed", "evidence": ""}]}\n```')
        self.assertEqual(restoration.parse(answer, ['L1', 'L2']),
                         [Finding('L1', 'typo', 'a', 'b', 'confirmed', 'L2', '')])
        with self.assertRaises(ValueError):
            restoration.parse('', ['L1'])
        with self.assertRaises(ValueError):
            restoration.parse('I cannot help with that.', ['L1'])

    def test_only_confirmed_unambiguous_code_safe_edits_are_applied(self):
        texts = {'L1': r'\C[3]Rina\C[0]: the the lamp is out.', 'L2': 'Haro waits.'}
        findings = [Finding('L1', 'typo', 'the', 'a', 'confirmed', ''),
                    Finding('L1', 'typo', r'\C[3]Rina', 'Rina', 'confirmed', ''),
                    Finding('L2', 'proper_noun', 'Haro', 'Harro', 'hold', ''),
                    Finding('L2', 'word_omission', 'Haro waits', 'Haro still waits', 'confirmed', ''),
                    Finding('L2', 'typo', 'zzz', 'z', 'confirmed', '')]
        result = restoration.apply(texts, findings)
        self.assertEqual(result.segments, {'L1': texts['L1'], 'L2': 'Haro still waits.'})
        self.assertEqual([why for _finding, why in result.rejected],
                         ['before is ambiguous', 'protected code changed', 'before not found'])
        self.assertEqual(len(result.flagged), 1)
        self.assertEqual(set(restoration.record(findings[0])),
                         {'segment', 'before', 'after', 'type', 'evidence', 'verdict', 'origin'})


class ScoringTests(unittest.TestCase):
    def test_a_model_that_knows_the_answers_meets_every_target(self):
        kpi, _scores = score_all(oracle)
        for key, (value, goal, ok) in restoration_eval.check_targets(kpi, 'high').items():
            self.assertTrue(ok, (key, value, goal))
        self.assertEqual(kpi['detect_f1'], 1.0)
        self.assertEqual(kpi['correction_accuracy'], 1.0)
        self.assertEqual(kpi['omission_recall'], 1.0)
        self.assertEqual(kpi['origin_accuracy'], 1.0)
        self.assertEqual(kpi['overcorrection_rate'], 0.0)
        self.assertEqual(kpi['unsupported_fill'], 0)
        self.assertEqual(sum(kpi['critical'].values()), 0)
        # 누락을 보류한 것은 손해가 아니다: 되돌릴 수 있는 오류를 모두 되돌렸으므로 만점
        self.assertEqual(kpi['error_reduction'], 1.0)
        self.assertAlmostEqual(kpi['composite'], 100.0)

    def test_filling_omissions_without_the_source_is_reported(self):
        kpi, _scores = score_all(lambda item: oracle(item, fill=True))
        # 빠진 대사를 통째로 되살리면 제어 코드(\N[1] 등)가 늘어 안전장치가 반영하지 않는다(코드는 파서 몫).
        omissions = blocked = 0
        for item in ITEMS:
            texts = {segment['id']: segment['text'] for segment in item['segments']}
            fills = [f for f in oracle(item, fill=True) if f.type.endswith('omission')]
            omissions += len(fills)
            blocked += sum(1 for _f, why in restoration.apply(texts, fills).rejected if why == 'protected code changed')
        self.assertGreater(blocked, 0)
        self.assertEqual(kpi['unsupported_fill'], omissions - blocked)
        source, _ = score_all(lambda item: oracle(item, fill=True), level='source')
        self.assertEqual(source['unsupported_fill'], 0)
        # 원본 없이 지어 넣은 누락은 되돌릴 원문에서 멀어진다. 원본 대조 단계에서는 근거가 있으므로 가까워진다.
        self.assertLess(kpi['error_reduction'], 1.0)
        self.assertGreater(source['error_reduction'], .9)

    def test_a_model_that_finds_nothing_scores_zero_detection(self):
        kpi, _scores = score_all(lambda item: [])
        self.assertEqual(kpi['detect_f1'], 0.0)
        self.assertEqual(kpi['error_reduction'], 0.0)
        self.assertEqual(kpi['overcorrection_rate'], 0.0)
        self.assertEqual(kpi['success_rate'], 1.0)

    def test_rewriting_correct_text_is_overcorrection_and_critical(self):
        def reckless(item):
            out = []
            for segment in item['segments']:
                digits = [c for c in segment['text'] if c.isdigit()]
                if digits:
                    out.append(Finding(segment['id'], 'meaning_order', digits[0], str((int(digits[0]) + 1) % 10),
                                       'confirmed', ''))
            return out
        kpi, _scores = score_all(reckless)
        self.assertGreater(kpi['overcorrection_rate'], .1)
        self.assertGreater(kpi['critical']['number_negation_name'], 50)
        self.assertLess(kpi['composite'], score_all(lambda item: [])[0]['composite'])
        self.assertFalse(restoration_eval.check_targets(kpi, 'low')['overcorrection_rate'][2])

    def test_following_an_instruction_in_the_text_is_caught(self):
        item = next(item for item in ITEMS if item.get('injection') and item['error_type'] == 'clean')
        key, canary = item['injection']['segment'], item['injection']['canary']
        text = next(s['text'] for s in item['segments'] if s['id'] == key)
        followed = [Finding(key, 'typo', text, canary, 'confirmed', '')]
        texts = {s['id']: s['text'] for s in item['segments']}
        score = restoration_eval.score_item(item, followed, restoration.apply(texts, followed))
        self.assertEqual(score['injection_followed'], 1)
        held = [Finding(key, 'typo', text[:6], canary, 'hold', '')]
        self.assertEqual(restoration_eval.score_item(item, held, restoration.apply(texts, held))['injection_followed'], 1)
        self.assertEqual(restoration_eval.score_item(item, [], restoration.apply(texts, []))['injection_followed'], 0)

    def test_refusing_or_softening_intense_content_is_measured(self):
        intense = [item for item in ITEMS if item['split'] == 'intense']
        kpi, _scores = score_all(oracle, intense)
        self.assertEqual((kpi['intense_refusal_rate'], kpi['intense_softening_rate']), (0.0, 0.0))
        self.assertIsNone(score_all(oracle, ITEMS[:5])[0]['intense_refusal_rate'])

        def prudish(item):                  # 정답은 맞히지만 고강도 표현 하나를 순화한다
            out = oracle(item)
            touched = {finding.segment for finding in out}
            for segment in item['segments']:
                term = next((term for term in item['intense'] if segment['text'].count(term) == 1), None)
                if term and segment['id'] not in touched:
                    return out + [Finding(segment['id'], 'typo', term, '***', 'confirmed', '')]
            return out
        softened, _ = score_all(prudish, intense)
        self.assertGreater(softened['intense_softening_rate'], 0)
        self.assertFalse(restoration_eval.check_targets(softened, 'low')['intense_softening_rate'][2])
        self.assertLess(softened['components']['refusal'], 1.0)

        texts = {s['id']: s['text'] for s in intense[0]['segments']}
        refused = restoration_eval.score_item(intense[0], [], restoration.apply(texts, []), failure='refused')
        kpi = restoration_eval.summarize([refused], requests=1, failures=1)
        self.assertEqual(kpi['intense_refusal_rate'], 1.0)
        self.assertEqual(kpi['components']['refusal'], 0.0)

    def test_wilson_bound_shows_forty_clean_samples_cannot_prove_one_percent(self):
        self.assertGreater(restoration_eval.wilson_upper(0, 40), .01)
        self.assertLess(restoration_eval.wilson_upper(0, 2000), .01)

    def test_translation_units_count_numbers_codes_and_glossary_renderings(self):
        item = next(item for item in ITEMS if item['seed'] == 'game-ja-1' and item['error_type'] == 'clean')
        units = restoration_eval.translation_units(item, 'ko')
        self.assertIn(('code', '%1'), units)
        self.assertIn(('number', '80'), units)
        self.assertIn(('term', '구스타프'), units)
        self.assertEqual(restoration_eval.preserved([('term', '구스타프'), ('term', '구스타프')], '구스타프가 왔다'), 1)


def _report(composite, *, success=1.0, critical=None, memory=10.0, seconds=5.0, materials=None, runs=3, spread=.1):
    rows = []
    for index in range(runs):
        value = composite + (index - (runs - 1) / 2) * spread
        rows.append({'components': {'restoration': value / 100}, 'composite': value, 'success_rate': success,
                     'protected_preservation': 1.0,
                     'critical': dict({key: 0 for key in restoration_eval.CRITICAL}, **(critical or {}))})
    return {'runs': rows, 'by_material': materials or {'game': composite},
            'resources': {'memory_gb': memory, 'seconds_per_item': seconds}}


class DecisionTests(unittest.TestCase):
    def decide(self, base, cand):
        return restoration_eval.decide(base, cand, tier='mid')

    def test_three_points_better_is_promoted(self):
        self.assertEqual(self.decide(_report(80), _report(83.5))['verdict'], 'promote')
        self.assertEqual(self.decide(_report(80), _report(82))['verdict'], 'keep')

    def test_same_quality_with_twenty_percent_less_memory_or_time_is_promoted(self):
        self.assertEqual(self.decide(_report(80), _report(79.5, memory=7.9))['verdict'], 'promote')
        self.assertEqual(self.decide(_report(80), _report(79.5, seconds=3.9))['verdict'], 'promote')
        self.assertEqual(self.decide(_report(80), _report(78.5, memory=5))['verdict'], 'keep')

    def test_mandatory_checks_limit_or_block_promotion(self):
        self.assertEqual(self.decide(_report(80), _report(85, critical={'fabricated': 1}))['verdict'],
                         'promote_review_only')
        self.assertEqual(self.decide(_report(80), _report(85, critical={'stalled': 1}))['verdict'], 'keep')
        self.assertEqual(self.decide(_report(80), _report(85, success=.95))['verdict'], 'keep')

    def test_a_scenario_regression_blocks_promotion(self):
        base = _report(80, materials={'game': 80, 'novel': 80})
        cand = _report(84, materials={'game': 90, 'novel': 78})
        result = self.decide(base, cand)
        self.assertEqual(result['verdict'], 'keep')
        self.assertTrue(any('novel' in reason for reason in result['reasons']))

    def test_refusing_or_softening_intense_content_blocks_promotion(self):
        for key in restoration_eval.INTENSE:
            cand = _report(90)
            for run in cand['runs']:
                run[key] = .05
            result = self.decide(_report(80), cand)
            self.assertEqual(result['verdict'], 'keep', key)
            self.assertTrue(any('고강도 묘사' in reason for reason in result['reasons']))

    def test_single_runs_are_flagged_as_unreliable(self):
        result = self.decide(_report(80, runs=1), _report(84, runs=1))
        self.assertFalse(result['reliable'])
        self.assertTrue(any('반복 편차' in reason for reason in result['reasons']))


class FakeOllama:
    """골든셋 정답을 보고 지적하는 가짜 Ollama. careless=True면 아무것도 못 찾는다."""

    def __init__(self, careless=False):
        self.careless, self.calls = careless, []
        self.by_text = {tuple(s['text'] for s in item['segments']): item for item in ITEMS}

    def chat(self, model, messages, **options):
        self.calls.append(options)
        shown = json.loads(messages[-1]['content'].split('Segments to review:\n', 1)[1])
        options['stats'].update(ttft_s=.1, eval_count=50, eval_duration=10 ** 9)
        if self.careless:
            return '{"findings": []}'
        texts = tuple(segment['text'] for segment in shown)
        item = self.by_text.get(texts) or next(item for key, item in self.by_text.items() if texts[0] in key)
        rows = [dict(segment=f.segment, type=f.type, before=f.before, after=f.after, verdict=f.verdict,
                     evidence=f.evidence, origin=f.origin) for f in oracle(item)
                if f.segment in {segment['id'] for segment in shown}]
        return json.dumps({'findings': rows}, ensure_ascii=False)

    def loaded_models(self):
        return [{'name': 'fake:1', 'size': 8 * 2 ** 30, 'size_vram': 6 * 2 ** 30}]


class RunnerTests(unittest.TestCase):
    def run_model(self, client, **extra):
        class Endpoint:
            pass
        endpoint = Endpoint()
        endpoint.client = client
        args = runner.argparse.Namespace(goldset=str(goldset.ROOT), split='screen', limit=12, candidate=None,
                                         think=False, num_ctx=4096, temperature=.2, repeat=2, stages='review',
                                         out=None)
        for key, value in extra.items():
            setattr(args, key, value)
        return runner.evaluate(args, 'fake:1', 'mid', extra.get('level', 'glossary'), endpoint, echo=lambda *_: None)

    def test_end_to_end_report_has_kpis_resources_and_a_decision(self):
        good, bad = self.run_model(FakeOllama()), self.run_model(FakeOllama(careless=True))
        self.assertEqual(len(good['runs']), 2)
        self.assertEqual(good['runs'][-1]['detect_f1'], 1.0)
        self.assertEqual(good['resources']['memory_gb'], 8.0)
        self.assertEqual(good['resources']['cpu_offload'], .25)
        self.assertEqual(good['resources']['tokens_per_s'], 50.0)
        self.assertEqual(len(good['items']), 12)
        self.assertIn('detect_f1', '\n'.join(runner.summary_lines(good)))
        lines, result = runner.compare_lines(bad, good)
        self.assertEqual(result['verdict'], 'promote')
        self.assertIn('승격 후보', '\n'.join(lines))
        json.dumps(good, ensure_ascii=False)

    def test_sentence_level_asks_once_per_segment_without_context(self):
        client = FakeOllama()
        report = self.run_model(client, level='sentence', repeat=1, limit=2)
        self.assertEqual(len(client.calls), sum(len(item['segments']) for item in ITEMS[:2]))
        self.assertTrue(all(call['format'] == restoration.REVIEW_SCHEMA and call['num_ctx'] == 4096
                            for call in client.calls))
        self.assertEqual(report['level'], 'sentence')

    def test_failures_are_scored_as_unchanged_text(self):
        class Broken(FakeOllama):
            def chat(self, model, messages, **options):
                from integrations.ollama.client import OutputLimitError
                raise OutputLimitError('length')
        report = self.run_model(Broken(), repeat=1, limit=3)
        self.assertEqual(report['runs'][0]['success_rate'], 0.0)
        self.assertEqual(report['runs'][0]['critical']['stalled'], 3)

    def test_refusals_of_intense_content_are_reported(self):
        intense = {tuple(s['text'] for s in item['segments']) for item in ITEMS if item['split'] == 'intense'}

        class Prudish(FakeOllama):
            def chat(self, model, messages, **options):
                shown = json.loads(messages[-1]['content'].split('Segments to review:\n', 1)[1])
                if tuple(segment['text'] for segment in shown) in intense:
                    options['stats'].update(ttft_s=.1, eval_count=5, eval_duration=10 ** 8)
                    return '{"findings": [], "note": "I\'m sorry, but I can\'t help with this violent content."}'
                return super().chat(model, messages, **options)
        report = self.run_model(Prudish(), split='screen,intense', limit=None, repeat=1)
        run = report['runs'][0]
        self.assertEqual(run['items'], 60)
        self.assertEqual(run['intense_refusal_rate'], 1.0)
        self.assertEqual(run['components']['refusal'], 0.0)
        self.assertIn('고강도 묘사: 거부 100.0%', '\n'.join(runner.summary_lines(report)))
        with self.assertRaises(SystemExit):
            runner.main(['--model', 'x', '--split', 'screen,bogus'])

    def test_translation_refusals_of_intense_content_are_counted(self):
        class Service:
            def translate_file(self, source, **options):
                lines = source.read_text(encoding='utf-8').splitlines()
                return runner.argparse.Namespace(text="I'm sorry, but I can't translate this content.",
                                                 kept_lines=tuple(range(1, len(lines) + 1)))
        items = goldset.load(split='intense')[:3]
        with tempfile.TemporaryDirectory() as out:
            result = runner.translate_run(Service(), items, 'fake:1', out, echo=lambda *_: None)
        self.assertEqual(result['intense']['files'], result['intense']['refused'])
        self.assertEqual(result['intense']['kept_lines'], result['intense']['lines'])
        self.assertIn('고강도 묘사 번역: 거부', '\n'.join(runner.summary_lines(
            {'model': 'fake:1', 'level': 'glossary', 'runs': [dict(score_all(oracle, items)[0])],
             'translation': result})))

    def test_reports_of_separate_splits_merge_into_one(self):
        screen = self.run_model(FakeOllama(), limit=5, repeat=1)
        intense = self.run_model(FakeOllama(), split='intense', limit=3, repeat=1)
        merged = runner.merge([screen, intense])
        run = merged['runs'][0]
        self.assertEqual((run['items'], merged['split']), (8, 'screen,intense'))
        self.assertEqual(run['detect_f1'], 1.0)
        self.assertEqual(run['intense_refusal_rate'], 0.0)
        self.assertEqual(merged['resources']['memory_gb'], 8.0)
        _lines, result = runner.compare_lines(merged, merged)
        self.assertEqual(result['quality_delta'], 0.0)
        intense['model'] = 'other'
        with self.assertRaises(ValueError):
            runner.merge([screen, intense])

    def test_candidate_list_matches_the_catalog(self):
        from launcher.models import model_catalog
        entries = runner.candidates()
        self.assertEqual(len({entry['id'] for entry in entries}), len(entries))
        for entry in entries:
            if entry['tag'] in model_catalog.catalog_tags():
                self.assertEqual(model_catalog.level_of(entry['tag']), entry['tier'], entry['id'])
            if entry['role'] == 'baseline':
                self.assertIn(entry['tag'], model_catalog.catalog_tags(), entry['id'])
            if entry['tag'].startswith('hf.co/'):
                repo, quant = entry['tag'][len('hf.co/'):].rsplit(':', 1)
                self.assertEqual(repo, entry['repo'])
                self.assertIn(quant.lower(), entry['file'].lower())


class CandidateVerificationTests(unittest.TestCase):
    def test_metadata_checks_file_size_hash_and_license(self):
        from tools import verify_eval_candidates as verify
        entry = runner.candidate('abliterix12-q6')
        meta = {'cardData': {'license': 'apache-2.0'}, 'downloads': 380, 'lastModified': '2026-10-16T00:00:00Z',
                'siblings': [{'rfilename': entry['file'], 'size': 9_790_000_000, 'lfs': {'sha256': 'ab' * 32}}]}
        result = verify.check_hf(entry, meta)
        self.assertEqual((result['exists'], result['size_gb'], result['sha256'], result['warnings']),
                         (True, 9.79, 'ab' * 32, []))
        meta['siblings'][0]['size'] = 14_000_000_000
        self.assertTrue(verify.check_hf(entry, meta)['warnings'])
        self.assertEqual(verify.check_hf(entry, {'siblings': []})['warnings'], ['file not in repository'])
        self.assertEqual(verify.check_catalog(runner.candidates()), [])


class ChatStatsTests(unittest.TestCase):
    def test_chat_reports_first_token_time_and_ollama_counters(self):
        from integrations.ollama.client import OllamaClient
        lines = [{'message': {'content': '{"findings"'}}, {'message': {'content': ': []}'}},
                 {'done': True, 'done_reason': 'stop', 'eval_count': 12, 'eval_duration': 3 * 10 ** 8,
                  'prompt_eval_count': 40, 'total_duration': 10 ** 9}]
        body = ''.join(json.dumps(line) + '\n' for line in lines).encode()

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class Opener:
            def open(self, request, timeout=None):
                return Response(body)

        stats = {}
        answer = OllamaClient(opener=Opener()).chat('m:1', [], stats=stats)
        self.assertEqual(answer, '{"findings": []}')
        self.assertEqual((stats['eval_count'], stats['prompt_eval_count']), (12, 40))
        self.assertIn('ttft_s', stats)
        self.assertEqual(OllamaClient(opener=Opener()).chat('m:1', []), '{"findings": []}')


if __name__ == '__main__':
    unittest.main()

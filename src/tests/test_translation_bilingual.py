"""원문 칸 → 번역 칸(CSV/TSV·JSON) 짝 찾기와 채우기를 네트워크 없이 검증한다."""
import json
import tempfile
import unittest
from pathlib import Path

from core.tools import bilingual
from core.tools.translation import prepare, render, verify_codes
from services.tools.translation import TranslationService

WORDS = {'こんにちは': '안녕하세요', 'ハロルド': '해럴드', 'さようなら': '안녕히', 'おはよう': '좋은 아침',
         'ねこ': '고양이', '晴れ': '맑음'}


def fake_translate(text):
    for source, target in WORDS.items():
        text = text.replace(source, target)
    return text


class FakeInference:
    def ensure_ready(self): return 'http://127.0.0.1:11434'
    def local_models(self): return ['test-local:1']


class FakeModel:
    def chat(self, name, messages, temperature=.2, **_kwargs):
        system, prompt = messages[0]['content'], messages[-1]['content']
        if system.startswith('You prepare a compact'):
            return json.dumps({'summary': 'Game text.', 'style': 'Natural.', 'terms': {}, 'speakers': {}})
        if system.startswith('Summarize important facts'):
            return json.dumps({'summary': 'Continues.'})
        if prompt.startswith('TRANSLATE_SINGLE:\n'):
            return fake_translate(prompt.split('TRANSLATE_SINGLE:\n')[-1])
        data = json.loads(prompt)
        if 'names' in data:
            return json.dumps({'names': {n: fake_translate(n) for n in data['names']}}, ensure_ascii=False)
        return json.dumps({'translations': [fake_translate(row['text']) for row in data['items']]},
                          ensure_ascii=False)


def fill(doc):
    return render(doc, ['<' + segment.text + '>' for segment in doc.segments])


class PairDetectionTests(unittest.TestCase):
    def test_column_names(self):
        pairs, _ = bilingual.pair_fields(
            ['index', 'type', 'ScriptOffset', 'TextOffset', 'Original', 'Translate', 'NameOriginal', 'NameTranslate'])
        self.assertEqual({(p.sources, p.target, p.speaker) for p in pairs},
                         {((4,), 5, False), ((6,), 7, True)})
        for names, expected in ((['source', 'target'], ((0,), 1)), (['原文', '訳文'], ((0,), 1)),
                                (['Text', 'Translation'], ((0,), 1)), (['Text', 'TextKo'], ((0,), 1)),
                                (['OriginalText', 'TranslatedText'], ((0,), 1)),
                                (['Original(JP)', 'Translate(KR)'], ((0,), 1)), (['원문', '번역'], ((0,), 1))):
            pairs, _ = bilingual.pair_fields(names, 'ko')
            self.assertEqual([(p.sources, p.target) for p in pairs], [expected], names)

    def test_language_columns_use_target_language(self):
        pairs, missing = bilingual.pair_fields(['key', 'ja', 'en', 'ko'], 'ko')
        self.assertEqual([(p.sources, p.target) for p in pairs], [((1, 2), 3)])
        pairs, missing = bilingual.pair_fields(['JP', 'KR'], 'en')
        self.assertEqual((pairs, missing), ([], ['JP']))

    def test_unrelated_names_are_not_pairs(self):
        for names in (['id', 'name', 'description'], ['index', 'type', 'TextOffset'], ['src', 'alt']):
            self.assertEqual(bilingual.pair_fields(names, 'ko')[0], [], names)


class CsvTests(unittest.TestCase):
    HEADER = 'index,type,ScriptOffset,TextOffset,Original,Translate,NameOriginal,NameTranslate\r\n'

    def test_fills_translate_columns_and_keeps_everything_else(self):
        src = (self.HEADER + '0,msg,12,34,"こんにちは、\\N[1]さん",,ハロルド,\r\n'
               '1,msg,13,35,"今日は ""晴れ"" だね",既に訳した,,\r\n'
               '2,msg,14,36,さようなら,さようなら,,\r\n'
               '3,msg,15,37,"二行目\nです",,,\r\n')
        doc = prepare(src, '.csv', target='ko')
        self.assertEqual(doc.detected, 'structured')
        self.assertEqual([s.text for s in doc.segments], ['こんにちは、\\N[1]さん', 'ハロルド', 'さようなら', '二行目\nです'])
        self.assertEqual(doc.segments[0].speaker, 'ハロルド')
        out = fill(doc)
        rows = [[c.value for c in row] for row in bilingual.parse(out, ',')]
        self.assertEqual(rows[1][4:], ['こんにちは、\\N[1]さん', '<こんにちは、\\N[1]さん>', 'ハロルド', '<ハロルド>'])
        self.assertEqual(rows[2][4:6], ['今日は "晴れ" だね', '既に訳した'])     # 이미 번역된 칸은 그대로
        self.assertEqual(rows[3][5], '<さようなら>')                            # 원문 복사본은 다시 채운다
        self.assertEqual(rows[4][5], '<二行目\nです>')
        self.assertTrue(out.startswith(self.HEADER) and out.count('\r\n') == src.count('\r\n'))
        verify_codes(doc, out)

    def test_header_only_file_has_nothing_to_translate(self):
        self.assertEqual(prepare(self.HEADER, '.csv', target='ko').segments, ())

    def test_tsv_language_columns_and_missing_target_column(self):
        doc = prepare('ID\tJP\tKR\nA1\tおはよう\t\n', '.tsv', target='ko')
        self.assertEqual(fill(doc), 'ID\tJP\tKR\nA1\tおはよう\t<おはよう>\n')
        with self.assertRaises(ValueError):
            prepare('ID\tJP\tKR\nA1\tおはよう\t\n', '.tsv', target='en')

    def test_semicolon_and_generic_or_missing_header(self):
        self.assertEqual(fill(prepare('a;b\n剣を取れ;\n', '.csv')), 'a;b\n剣を取れ;<剣を取れ>\n')
        self.assertEqual(fill(prepare('剣を取れ,\n盾,\n', '.csv')), '剣を取れ,<剣を取れ>\n盾,<盾>\n')

    def test_plain_table_is_translated_in_place_without_ids_or_empty_named_columns(self):
        src = 'id,name,notes\n1,剣,\n2,盾,\n'
        self.assertEqual(fill(prepare(src, '.csv')), 'id,name,notes\n1,<剣>,\n2,<盾>,\n')
        self.assertEqual(fill(prepare('Hello,World\n', '.csv')), '<Hello>,<World>\n')

    def test_quotes_where_needed(self):
        doc = prepare('Original,Translate\nA,\n', '.csv')
        self.assertEqual(render(doc, ['say "hi", ok']), 'Original,Translate\nA,"say ""hi"", ok"\n')

    def test_service_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'export.csv'
            path.write_text(self.HEADER + '0,msg,1,2,こんにちは,,ハロルド,\r\n1,msg,3,4,さようなら,,,\r\n',
                            encoding='utf-8-sig')
            service = TranslationService(FakeInference(), lambda endpoint: FakeModel())
            done = service.translate_file(path, model='test-local:1', output_path=Path(tmp) / 'out.csv')
            raw = done.output.read_bytes()
            self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))                    # BOM 유지
            rows = [[c.value for c in row] for row in bilingual.parse(raw.decode('utf-8-sig'), ',')]
            self.assertEqual(rows[1][4:], ['こんにちは', '안녕하세요', 'ハロルド', '해럴드'])
            self.assertEqual(rows[2][4:6], ['さようなら', '안녕히'])


class JsonPairTests(unittest.TestCase):
    def test_fills_empty_or_null_target_fields(self):
        src = json.dumps([{'Original': 'こんにちは', 'Translate': ''}, {'Original': 'やあ', 'Translate': '이미'},
                          {'jp': 'ねこ', 'ko': None, 'id': 'x1'}], ensure_ascii=False)
        doc = prepare(src, '.json', target='ko')
        data = json.loads(fill(doc))
        self.assertEqual(data[0], {'Original': 'こんにちは', 'Translate': '<こんにちは>'})
        self.assertEqual(data[1], {'Original': 'やあ', 'Translate': '이미'})
        self.assertEqual(data[2], {'jp': 'ねこ', 'ko': '<ねこ>', 'id': 'x1'})

    def test_ordinary_json_is_unchanged_behaviour(self):
        src = '{"name":"Alice","text":"Hello there","meta":{"src":"a.png","dst":""}}'
        self.assertEqual(json.loads(fill(prepare(src, '.json', target='ko'))),
                         {'name': '<Alice>', 'text': '<Hello there>', 'meta': {'src': 'a.png', 'dst': ''}})

    def test_service_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'lines.json'
            path.write_text(json.dumps({'lines': [{'NameOriginal': 'ハロルド', 'NameTranslate': '',
                                                   'Original': 'こんにちは', 'Translate': ''}]},
                                       ensure_ascii=False), encoding='utf-8')
            service = TranslationService(FakeInference(), lambda endpoint: FakeModel())
            done = service.translate_file(path, model='test-local:1', output_path=Path(tmp) / 'out.json')
            line = json.loads(done.output.read_text(encoding='utf-8'))['lines'][0]
            self.assertEqual(line, {'NameOriginal': 'ハロルド', 'NameTranslate': '해럴드',
                                    'Original': 'こんにちは', 'Translate': '안녕하세요'})


if __name__ == '__main__':
    unittest.main()

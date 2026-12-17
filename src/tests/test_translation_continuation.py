"""여러 줄에 걸친 대사(자막 큐·대본 줄·게임 메시지 창·대사 표)의 이어짐 회귀 테스트.

줄 구조(줄 수·큐·칸)는 그대로 두고, 한 문장이 다음 줄로 이어지는 줄만 표시해 번역 때 문맥으로 쓴다.
입력은 공개 자료(RPG Maker MV 예제 맵, Fountain 대본, 프랑스어 SRT)에서 본 모양을 본뜬 창작 문장이다.
"""
import json
import tempfile
import unittest
from pathlib import Path

from core.tools.translation import continuations, prepare
from services.tools.translation import TranslationService, _batch_ranges, _dedupe_key, _units


def joined(source, suffix, kind='auto'):
    """이어지는 (앞 줄, 다음 줄) 쌍."""
    doc = prepare(source, suffix, kind=kind)
    units = _units(doc)[0]
    return [(units[i].text, units[later].text) for i, later in sorted(continuations(doc, units).items())]


def rpg(*commands):
    return json.dumps({'events': [None, {'pages': [{'list': [
        {'code': code, 'indent': 0, 'parameters': list(parameters)} for code, *parameters in commands
    ] + [{'code': 0, 'indent': 0, 'parameters': []}]}]}]}, ensure_ascii=False)


class SubtitleTests(unittest.TestCase):
    SRT = ('1\n00:00:01,000 --> 00:00:03,000\nIl fut un temps,\navant le câble,\n\n'
           '2\n00:00:03,500 --> 00:00:05,000\noù le présentateur local\nrégnait en maître.\n\n'
           '3\n00:00:06,000 --> 00:00:08,000\nLa légende de Ron\n\n'
           '4\n00:00:09,000 --> 00:00:10,000\nJ\'ai mangé des côtelettes.\n')

    def test_lines_and_cues_of_one_sentence(self):
        self.assertEqual(joined(self.SRT, '.srt'), [
            ('Il fut un temps,', 'avant le câble,'),
            ('avant le câble,', 'où le présentateur local'),        # 쉼표: 다음 큐로 이어진다
            ('où le présentateur local', 'régnait en maître.'),     # 큐 안: 큐 끝이 마침표로 닫힌다
        ])

    def test_cue_boundary_needs_a_clear_sign(self):
        # 제목 카드('La légende de Ron') 다음 큐는 새 문장이다: 기호가 없다는 것만으로 잇지 않는다.
        self.assertNotIn(('La légende de Ron', "J'ai mangé des côtelettes."), joined(self.SRT, '.srt'))

    def test_dialogue_dash_starts_another_speaker(self):
        srt = '1\n00:00:01,000 --> 00:00:03,000\n- Where are you going\n- Home.\n'
        self.assertEqual(joined(srt, '.srt'), [])

    def test_unpunctuated_japanese_subtitles_use_only_clear_signs(self):
        srt = ('1\n00:00:01,000 --> 00:00:03,000\n今日は天気がいい\n散歩に行こう\n\n'
               '2\n00:00:04,000 --> 00:00:06,000\nだから、\n傘はいらない\n')
        self.assertEqual(joined(srt, '.srt'), [('だから、', '傘はいらない')])


class ScriptTests(unittest.TestCase):
    def test_fountain_character_cue_is_not_part_of_the_line(self):
        script = ('STEEL\nBeer\'s ready!\n\nBRICK\nI told him that if he\ncame back, I\'d leave.\n\n'
                  'And then there\'s a long beat.\nLonger than is funny.\n')
        self.assertEqual(joined(script, '.txt'), [('I told him that if he', "came back, I'd leave.")])

    def test_speaker_label_starts_a_new_line_of_dialogue(self):
        script = 'Alice: I was going to tell you,\nBob: Tell me what?\nAlice: that the door\nis open.\n'
        self.assertEqual(joined(script, '.txt'), [('that the door', 'is open.')])

    def test_title_page_fields_are_separate(self):
        page = 'Credit: Written by\nAuthor: Stu Maschwitz\nSource: Story by KTM\n'
        self.assertEqual(joined(page, '.txt'), [])

    def test_markdown_list_items_and_paragraphs_are_separate(self):
        text = '- First item without a stop\n- second item\n\nA paragraph that wraps\nonto the next line.\n'
        self.assertEqual(joined(text, '.md'), [('A paragraph that wraps', 'onto the next line.')])


class GameDataTests(unittest.TestCase):
    def test_rpg_maker_message_window(self):
        data = rpg((101, '', 0, 0, 2), (401, 'だが、プログラマーもシステムエンジニアも'),
                   (401, 'カスタマーサポートもテスターも全部自分でこなす。'),
                   (101, '', 0, 0, 2), (401, '僕は田中だ。'))
        self.assertEqual(joined(data, '.json'), [('だが、プログラマーもシステムエンジニアも',
                                                  'カスタマーサポートもテスターも全部自分でこなす。')])

    def test_messages_and_choices_are_not_joined(self):
        data = rpg((101, '', 0, 0, 2), (401, 'Choose wisely,'),
                   (101, '', 0, 0, 2), (401, 'for the road is long'),        # 다른 메시지 창
                   (102, ['Go to the town,', 'stay here'], 1, 0, 2))          # 선택지
        self.assertEqual(joined(data, '.json'), [])

    def test_unpunctuated_lyrics_window_is_not_joined(self):
        # 줄마다 기호 없이 끊어 쓴 창(가사·안내문)은 기호가 없다는 것만으로 잇지 않는다.
        data = rpg((101, '', 0, 0, 2), (401, '屏幕下方中间手柄图标可以开启虚拟按键'),
                   (401, '双指上划可以呼叫和取消菜单'))
        self.assertEqual(joined(data, '.json'), [])

    def test_chinese_message_window_without_comma(self):
        data = rpg((101, '', 0, 0, 2), (401, '世界各地都流传着一个勇士打败了'), (401, '许许多多的赏金首的传说。'))
        self.assertEqual(len(joined(data, '.json')), 1)

    def test_dialogue_objects_follow_the_same_speaker(self):
        data = json.dumps([{'speaker': 'Ann', 'text': 'I told him that if he'},
                           {'speaker': 'Ann', 'text': "came back, I'd leave."},
                           {'speaker': 'Ben', 'text': 'and then'},
                           {'speaker': 'Ann', 'text': 'what?'}])
        self.assertEqual(joined(data, '.json'), [('I told him that if he', "came back, I'd leave.")])
        # 사이에 낀 화자 이름 값은 건너뛰고 다음 대사를 가리킨다
        units = _units(prepare(data, '.json'))[0]
        self.assertEqual([u.joins for u in units[:4]], [0, 2, 0, 0])

    def test_multiline_string_value(self):
        data = json.dumps({'text': 'Seems like this slot is empty,\nyou can check it later.'})
        self.assertEqual(len(joined(data, '.json')), 1)

    def test_csv_rows_of_one_speaker(self):
        table = ('speaker,original,translation\nAnn,"Hello, if you",\nAnn,need me I\'m here.,\n'
                 'Ben,and you,\n')
        self.assertEqual(joined(table, '.csv'), [('Hello, if you', "need me I'm here.")])

    def test_html_blocks_are_already_whole(self):
        self.assertEqual(joined('<p>One line\nand the next.</p><p>and more</p>', '.html'), [])


class PromptTests(unittest.TestCase):
    SCRIPT = 'Ann: I told him that if he\ncame back, I\'d leave.\nBen: Good.\n'

    def test_units_carry_the_continuation(self):
        units = _units(prepare(self.SCRIPT, '.txt'))[0]
        self.assertEqual([(u.joins, u.joined) for u in units], [(1, 0), (0, 1), (0, 0)])
        self.assertEqual(units[0].following, "came back, I'd leave.")

    def test_batch_does_not_split_a_sentence(self):
        units = _units(prepare('One.\nTwo.\nThree, and\nfour.\n', '.txt'))[0]
        self.assertEqual(_batch_ranges(units, max_items=3), [[0, 1], [2, 3]])

    def test_same_fragment_in_different_sentences_is_translated_twice(self):
        units = _units(prepare('Ann: Wait,\nplease.\nBen: Hold on,\nplease.\nCal: please.\nDan: please.\n',
                               '.txt'))[0]
        keys = [_dedupe_key(units, i) for i in range(len(units))]
        self.assertNotEqual(keys[1], keys[3])
        self.assertEqual(keys[4], keys[5])        # 이어지지 않는 같은 줄은 예전처럼 한 번만 번역

    def test_model_sees_the_flags_and_lines_stay(self):
        prompts = []

        class Model:
            def chat(self, name, messages, temperature=.2, **options):
                data = json.loads(messages[-1]['content'])
                if 'items' not in data:
                    return '{}'
                prompts.append((messages[0]['content'], data['items']))
                return json.dumps({'translations': [{'id': row['id'], 'text': '대사 %d번 번역' % row['id']}
                                                    for row in data['items']]}, ensure_ascii=False)

        class Inference:
            def ensure_ready(self): return 'http://127.0.0.1:11434'
            def local_models(self): return ['m:1']

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'scene.txt'
            path.write_text(self.SCRIPT, encoding='utf-8')
            service = TranslationService(Inference(), lambda _: Model(),
                                         checkpoint_dir=Path(tmp) / 'cp', protector=None)
            result = service.translate_file(path, model='m:1')
        system, items = prompts[0]
        self.assertIn('"continues_in"', system)
        self.assertEqual((items[0]['continues_in'], items[1]['continues_from']), (items[1]['id'], items[0]['id']))
        self.assertNotIn('next_text', items[0])          # 다음 줄이 같은 요청에 있으면 문맥만 중복된다
        self.assertEqual(result.text, "Ann: 대사 0번 번역\n대사 1번 번역\nBen: 대사 2번 번역\n")


if __name__ == '__main__':
    unittest.main()

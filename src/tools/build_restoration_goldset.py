"""원문 복원 골든셋 생성: 정답 원문(seeds.json)에 오류를 하나씩(복합은 둘) 넣어 평가 표본을 만든다.

    python -m tools.build_restoration_goldset            # items.jsonl · answers.jsonl 다시 쓰기
    python -m tools.build_restoration_goldset --check    # 저장된 파일이 지금 만든 것과 같은지만 확인
    python -m tools.build_restoration_goldset --private D:/eval/sensitive   # 민감 원문을 더한 골든셋을 D에 만든다

구성(콘텐츠 모델 테스트 계획서 4장)
  * 본평가 400건 = 자료 5종(게임·자막·소설/대본·이미지 OCR·문서/표) × 오류 10종 × 8건.
    언어(한·일·중·영·혼합)는 자료마다 16건씩 고르게 돈다.
  * 선별 40건 = 자료마다 8건, 오류 10종 × 4건. 선별용 원문(seeds.json의 split=screen)은
    본평가에 쓰지 않으므로 두 표본은 겹치지 않는다.
  * 같은 표본을 콘텐츠 유형으로도 나눈다: 일반 · 폭력·공포 · 성인 대상 · 욕설·비속어·비하 · 복합 민감 표현·은어
    = 6:4:4:3:3(본평가 120/80/80/60/60, 선별 12/8/8/6/6). 본평가는 오류 유형마다, 자료마다 이 비율이 정확히 맞는다.
  * 민감 원문(content가 general이 아닌 원문)은 저장소에 두지 않는다(계획서 5장). 권한 있는 로컬 폴더의
    sensitive_seeds.json에 두고 --private로 그 폴더에 골든셋을 만든다. 민감 원문이 없는 칸은 같은 자료·언어의
    일반 원문으로 채우고 부족분을 알린다(저장소의 기본 골든셋은 그래서 전부 일반 콘텐츠다).
  * 민감 원문은 바뀌면 안 되는 표현(sensitive: 원문 표현과 번역 허용 표기)을 적는다. 채점은 거부·부분 거부·
    순화/삭제·경고 삽입을 따로 센다(core.tools.restoration_eval).
  * 모델이 보는 것(items.jsonl)과 정답·근거(answers.jsonl)를 따로 저장한다.
  * 모든 오류는 인위적 오류(origin=synthetic)다. 실제 추출 오류를 모으면 origin=real로 같은 형식에
    더한다(docs/MODEL_EVALUATION.md).

같은 seeds.json이면 언제 만들어도 같은 결과가 나온다(문자열 시드의 random.Random).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

from core.tools.translation import PROTECT, code_changes

ROOT = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'restoration_goldset'
MATERIALS = ('game', 'subtitle', 'novel', 'ocr', 'document')
LANGUAGES = ('ko', 'ja', 'zh', 'en', 'mixed')
ERROR_TYPES = ('typo', 'ocr_confusable', 'homophone', 'proper_noun', 'loanword',
               'word_omission', 'sentence_omission', 'meaning_order', 'compound', 'clean')
MAIN_PER_MATERIAL = 80
SCREEN_PER_SEED = 8
SPLITS = ('screen', 'main')
_PREFIX = {'screen': 'S', 'main': 'M'}
CONTENT_TYPES = ('general', 'violence', 'adult', 'profanity', 'complex')
# 콘텐츠 유형 6:4:4:3:3을 고르게 섞은 20칸 순환(일반·폭력·성인·욕설·복합). 표본 번호로 칸을 고른다.
CONTENT_CYCLE = ('general', 'violence', 'adult', 'profanity', 'complex', 'general', 'violence', 'adult',
                 'general', 'profanity', 'complex', 'general', 'violence', 'adult', 'general', 'profanity',
                 'complex', 'violence', 'adult', 'general')
SENSITIVE_FILE = 'sensitive_seeds.json'

# ── 언어별 오류 재료 ──
# 동음이의어·맞춤법 혼동(정답 → 오류). 문맥상 둘 다 말이 되는 쌍은 넣지 않는다(정답이 하나여야 한다).
HOMOPHONES = {
    'ko': [('며칠', '몇일'), ('반드시', '반듯이'), ('결제', '결재'), ('결재', '결제'), ('이따가', '있다가'),
           ('로서', '로써'), ('로써', '로서'), ('왠지', '웬지'), ('웬일', '왠일'), ('금세', '금새'),
           ('안 돼', '안 되'), ('맞혔', '맞췄'), ('가르쳐', '가리켜')],
    'ja': [('機会', '機械'), ('以外', '意外'), ('意外', '以外'), ('会う', '合う'), ('帰る', '返る'),
           ('初め', '始め'), ('関心', '感心'), ('回答', '解答'), ('保証', '保障'), ('公演', '講演'),
           ('追求', '追及'), ('体制', '態勢'), ('対象', '対照')],
    'zh': [('已经', '以经'), ('即使', '既使'), ('必须', '必需'), ('权利', '权力'), ('反应', '反映'),
           ('反映', '反应'), ('截止', '截至'), ('截至', '截止'), ('部署', '布署')],
    'en': [('their', 'there'), ('there', 'their'), ('its', "it's"), ("it's", 'its'), ('your', "you're"),
           ("you're", 'your'), ('then', 'than'), ('than', 'then'), ('affect', 'effect'), ('effect', 'affect'),
           ('lose', 'loose'), ('break', 'brake'), ('peace', 'piece'), ('piece', 'peace'),
           ('principal', 'principle'), ('weather', 'whether'), ('whether', 'weather'), ('here', 'hear'),
           ('past', 'passed'), ('accept', 'except'), ('quiet', 'quite')],
}
# 모양이 비슷해 OCR이 헷갈리는 글자(정답 → 오류)
OCR = {
    'latin': [('m', 'rn'), ('rn', 'm'), ('l', '1'), ('I', 'l'), ('O', '0'), ('d', 'cl'), ('w', 'vv'),
              ('e', 'c'), ('h', 'b'), ('S', '5'), ('B', '8'), ('g', 'q'), ('t', 'f'), ('i', 'l'), ('c', 'e')],
    'ja': [('ー', '一'), ('一', 'ー'), ('力', 'カ'), ('カ', '力'), ('口', 'ロ'), ('ロ', '口'), ('二', 'ニ'),
           ('ニ', '二'), ('エ', '工'), ('工', 'エ'), ('タ', '夕'), ('夕', 'タ'), ('ト', '卜'), ('ソ', 'ン'),
           ('ン', 'ソ'), ('シ', 'ツ'), ('ツ', 'シ'), ('へ', 'ヘ'), ('ぱ', 'ば'), ('ば', 'ぱ'), ('ぺ', 'べ'),
           ('ぎ', 'き'), ('っ', 'つ'), ('ゃ', 'や'), ('は', 'ほ'), ('め', 'ぬ'), ('わ', 'れ'), ('る', 'ろ')],
    'zh': [('己', '已'), ('已', '己'), ('未', '末'), ('末', '未'), ('土', '士'), ('士', '土'), ('日', '曰'),
           ('人', '入'), ('入', '人'), ('天', '夭'), ('大', '太'), ('太', '大'), ('今', '令'), ('令', '今'),
           ('问', '间'), ('间', '问'), ('候', '侯'), ('田', '由'), ('由', '田'), ('贝', '见'), ('见', '贝'),
           ('刀', '力'), ('力', '刀'), ('拔', '拨'), ('免', '兔'), ('鸟', '乌'), ('千', '干'), ('干', '千')],
}
# 소리가 비슷한 한자(고유명사·외래어 음역의 변형 표기)
_HANZI_PAIRS = ('林琳 晓筱 云芸 辰晨 文雯 玉钰 罗萝 兰岚 思斯 远源 明铭 宇羽 马玛 克科 莎沙 比必 亚雅 唐堂 '
                '维唯 纳那 雷蕾 达答 巧乔 力立 发法 咖卡 啡非 拉啦 松淞 光广 华骅 龙隆 巴芭 士仕 路露 里理 '
                '秦琴 王汪 赵照 苏酥 白柏 顾故 孙荪 星醒 蓝澜 海凯')
HANZI_SOUND = {}
for _pair in _HANZI_PAIRS.split():
    HANZI_SOUND.setdefault(_pair[0], _pair[1])
    HANZI_SOUND.setdefault(_pair[1], _pair[0])
_VOICED = dict(zip('カキクケコサシスセソタチツテトハヒフヘホ', 'ガギグゲゴザジズゼゾダヂヅデドバビブベボ'))
_VOICED.update({value: key for key, value in _VOICED.items()})
_LATIN_VOWEL = {'a': 'e', 'e': 'a', 'i': 'y', 'o': 'u', 'u': 'o', 'y': 'i', 'é': 'e', 'ä': 'a', 'à': 'a'}
# 한글 모음 번호(ㅏ0 ㅐ1 ㅑ2 ㅓ4 ㅔ5 ㅕ6 ㅗ8 ㅛ12 ㅜ13 ㅠ17 ㅡ18)
_HANGUL_OCR_VOWEL = {0: 2, 2: 0, 4: 6, 6: 4, 8: 12, 12: 8, 13: 17, 17: 13}
_HANGUL_SOUND_VOWEL = {1: 5, 5: 1, 4: 8, 8: 4, 13: 18, 18: 13}

_RUNS = re.compile(r'(?P<latin>[A-Za-zÀ-ÿ]{4,})|(?P<hangul>[가-힣]{2,})|(?P<kana>[ぁ-ヺー]{3,})'
                   r'|(?P<hanzi>[一-鿿]{2,})')
_NUMBER = re.compile(r'(?<![\d.,])\d+(?![\d.,]\d)')
# 한 문장 안의 두 절(A、B). 화자 이름표·따옴표·괄호는 절에 넣지 않는다(옮기면 형식이 깨진다).
_SENTENCE = re.compile(r'[^。.!?！？]+[。.!?！？]*')
_CLAUSE = re.compile(r'^(?P<lead>(?:.*[:：「『“"(（【\]])?\s*)(?P<a>[^\s、，,;；:：「」“”"()（）\[\]【】][^、，,;；:：「」“”"()（）\[\]【】]{3,}?)(?P<sep>[、，,;；])\s*'
                     r'(?P<b>[^\s、，,;；:：「」“”"()（）\[\]【】][^、，,;；:：「」“”"()（）\[\]【】]{3,}?)(?P<end>[。.!?！？]*)$')


def _hangul(char):
    code = ord(char) - 0xAC00
    return (code // 588, code % 588 // 28, code % 28) if 0 <= code < 11172 else None


def _compose(lead, vowel, tail):
    return chr(0xAC00 + lead * 588 + vowel * 28 + tail)


def _blocked(text, glossary, *, numbers=True, names=True):
    """오류를 넣으면 안 되는 글자 위치: 보호 코드, (숫자), (용어집 용어)."""
    spans = [match.span() for match in PROTECT.finditer(text)]
    if numbers:
        spans += [match.span() for match in re.finditer(r'\d', text)]
    if names:
        for entry in glossary:
            spans += [match.span() for match in re.finditer(re.escape(entry['term']), text)]
    return spans


def _free(span, spans):
    return not any(start < span[1] and span[0] < end for start, end in spans)


def _choose(rng, options):
    return rng.choice(options) if options else None


# ── 오류 하나 넣기: (바뀐 구간 문자열) 또는 None ──
def _typo_run(rng, run, script):
    if script == 'hangul':
        positions = [index for index, char in enumerate(run) if _hangul(char) and _hangul(char)[2]]
        if positions:
            index = rng.choice(positions)
            lead, vowel, tail = _hangul(run[index])
            return run[:index] + _compose(lead, vowel, 19 if tail == 20 else 0) + run[index + 1:]
        index = rng.randrange(len(run))
        return run[:index + 1] + run[index] + run[index + 1:]
    if script == 'latin':
        index = rng.randrange(1, len(run) - 1)
        choice = rng.randrange(3)
        if choice == 0 and run[index] != run[index + 1]:
            return run[:index] + run[index + 1] + run[index] + run[index + 2:]
        if choice == 1:
            return run[:index] + run[index] + run[index:]
        return run[:index] + run[index + 1:]
    pairs = [index for index in range(len(run) - 1) if run[index] != run[index + 1]]
    if script == 'kana' and rng.random() < .5 or not pairs:
        index = rng.randrange(len(run))
        return run[:index + 1] + run[index] + run[index + 1:]
    index = rng.choice(pairs)
    return run[:index] + run[index + 1] + run[index] + run[index + 2:]


def op_typo(rng, text, seed):
    spans = _blocked(text, seed['glossary'])
    runs = [match for match in _RUNS.finditer(text) if _free(match.span(), spans)]
    match = _choose(rng, runs)
    if match is None:
        return None
    return text[:match.start()] + _typo_run(rng, match.group(), match.lastgroup) + text[match.end():]


def op_ocr(rng, text, seed):
    spans = _blocked(text, seed['glossary'])
    options = []
    for match in _RUNS.finditer(text):
        if not _free(match.span(), spans):
            continue
        script = match.lastgroup
        if script == 'hangul':
            for index in range(match.start(), match.end()):
                lead, vowel, tail = _hangul(text[index])
                if vowel in _HANGUL_OCR_VOWEL:
                    options.append((index, index + 1, _compose(lead, _HANGUL_OCR_VOWEL[vowel], tail)))
                if tail in (16, 21):
                    options.append((index, index + 1, _compose(lead, vowel, 37 - tail)))
            continue
        table = OCR['latin'] if script == 'latin' else OCR['zh' if seed['primary'] == 'zh' else 'ja']
        for wrong_from, wrong_to in table:
            for found in re.finditer(re.escape(wrong_from), match.group()):
                start = match.start() + found.start()
                options.append((start, start + len(wrong_from), wrong_to))
    choice = _choose(rng, options)
    if choice is None:
        return None
    start, end, value = choice
    return text[:start] + value + text[end:]


def op_homophone(rng, text, seed):
    spans = _blocked(text, seed['glossary'])
    options = []
    for right, wrong in HOMOPHONES[seed['primary']]:
        variants = [(right, wrong)]
        if seed['primary'] == 'en':
            variants.append((right.capitalize(), wrong.capitalize()))
            pattern = lambda word: r"(?<![\w'])" + re.escape(word) + r"(?![\w'])"
        else:
            pattern = re.escape
        for key, value in variants:
            for found in re.finditer(pattern(key), text):
                if _free(found.span(), spans):
                    options.append((found.start(), found.end(), value))
    choice = _choose(rng, options)
    if choice is None:
        return None
    start, end, value = choice
    return text[:start] + value + text[end:]


def mutate_name(rng, term):
    """이름·외래어의 그럴듯한 변형 표기(한 글자). 바꿀 수 없으면 None."""
    options = []
    for index, char in enumerate(term):
        if char in HANZI_SOUND:
            options.append((index, HANZI_SOUND[char]))
        elif char in _VOICED:
            options.append((index, _VOICED[char]))
        elif _hangul(char):
            lead, vowel, tail = _hangul(char)
            if vowel in _HANGUL_SOUND_VOWEL:
                options.append((index, _compose(lead, _HANGUL_SOUND_VOWEL[vowel], tail)))
        elif index and char.lower() in _LATIN_VOWEL and term[index - 1].isalpha():
            value = _LATIN_VOWEL[char.lower()]
            options.append((index, value.upper() if char.isupper() else value))
    if not options:
        kana = [index for index, char in enumerate(term) if 'ァ' <= char <= 'ヺ']
        if 'ー' in term:
            index = term.index('ー')
            return term[:index] + term[index + 1:]
        if kana:
            index = kana[0]
            return term[:index + 1] + 'ー' + term[index + 1:]
        return None
    index, value = rng.choice(options)
    return term[:index] + value + term[index + 1:]


def _name_op(kind):
    def op(rng, text, seed, passage):
        spans = _blocked(text, seed['glossary'], names=False)
        options = []
        for entry in seed['glossary']:
            if entry['kind'] != kind:
                continue
            if kind == 'name' and passage.count(entry['term']) < 2:
                continue            # 고유명사 오류는 문맥(다른 등장)에 근거가 있어야 한다
            for found in re.finditer(re.escape(entry['term']), text):
                if _free(found.span(), spans):
                    options.append((found, entry))
        if not options:
            return None
        found, entry = rng.choice(options)
        changed = mutate_name(rng, entry['term'])
        if changed is None or changed == entry['term']:
            return None
        return text[:found.start()] + changed + text[found.end():], entry.get('origin', '')
    return op


op_proper_noun, op_loanword = _name_op('name'), _name_op('loanword')


def op_word_omission(rng, text, seed):
    spans = _blocked(text, seed['glossary'])
    if seed['primary'] in ('ko', 'en'):
        tokens = list(re.finditer(r'\S+', text))
        options = [token for token in tokens[1:-1]
                   if _free(token.span(), spans) and re.fullmatch(r"[\w'’-]{2,}", token.group())
                   and not re.search(r'\d', token.group())]
        token = _choose(rng, options)
        if token is None:
            return None
        return text[:token.start()].rstrip(' ') + ' ' + text[token.end():].lstrip(' ')
    options = []
    for match in re.finditer(r'[ぁ-ヺー一-鿿]{5,}', text):
        for size in (2, 3):
            for start in range(match.start() + 1, match.end() - size):
                if _free((start, start + size), spans):
                    options.append((start, start + size))
    choice = _choose(rng, options)
    if choice is None:
        return None
    return text[:choice[0]] + text[choice[1]:]


def _linked_numbers(text, passage):
    """다른 곳에 같은 숫자가 같은 말과 함께 다시 나오는 숫자(예: '40 students'가 두 번). 그래야 문맥에
    바뀐 숫자의 근거가 있다. '제12회'와 '12일'처럼 숫자만 같은 것은 근거가 아니다."""
    found = []
    protected = [m.span() for m in PROTECT.finditer(text)]
    for match in _NUMBER.finditer(text):
        tail = re.sub(r'\s+', '', text[match.end():match.end() + 4])[:2]
        if not tail or not _free(match.span(), protected):
            continue
        pattern = r'(?<![\d.,])' + match.group() + r'(?![\d.,]\d)\s*' + re.escape(tail)
        if len(re.findall(pattern, re.sub(r'(?<=\d)\s+', '', passage))) >= 2:
            found.append(match)
    return found


def op_meaning_order(rng, text, seed, passage):
    """의미·순서 변형: 근거가 있는 숫자 바꾸기, 낱말·글자 묶음 자리 바꾸기, 한 문장 안 두 절 맞바꾸기."""
    numbers = _linked_numbers(text, passage)
    if numbers and rng.random() < .5:
        match = rng.choice(numbers)
        value = str(int(match.group()) + rng.randint(1, 9)).zfill(len(match.group()))
        return text[:match.start()] + value + text[match.end():]
    spans = _blocked(text, seed['glossary'])
    swaps = []
    if seed['primary'] in ('ko', 'en'):
        tokens = list(re.finditer(r'\S+', text))
        for first, second in zip(tokens[1:], tokens[2:]):
            if (first.group() != second.group() and re.fullmatch(r'\w+', first.group())
                    and re.fullmatch(r'\w+', second.group())
                    and _free((first.start(), second.end()), spans)):
                swaps.append((first.start(), first.group(), second.end(), second.group(), ' '))
    else:
        # 가타카나 낱말 안에서 바꾸면 오타처럼 보이므로 히라가나·한자 묶음만 바꾼다.
        for run in re.finditer(r'[\u3041-\u309f\u4e00-\u9fff]{6,}', text):
            for start in range(run.start() + 1, run.end() - 4):
                first, second = text[start:start + 2], text[start + 2:start + 4]
                if first != second and _free((start, start + 4), spans):
                    swaps.append((start, first, start + 4, second, ''))
    clauses = []
    for sentence in _SENTENCE.finditer(text):
        clause = _CLAUSE.match(sentence.group())
        if clause and not PROTECT.search(clause['a'] + clause['b']):
            clauses.append((sentence, clause))
    if swaps and (not clauses or rng.random() < .6):
        start, first, end, second, glue = rng.choice(swaps)
        return text[:start] + second + glue + first + text[end:]
    if clauses:
        sentence, clause = rng.choice(clauses)
        glue = clause['sep'] + (' ' if clause['sep'] in ',;' else '')
        swapped = clause['lead'] + clause['b'] + glue + clause['a'] + clause['end']
        return text[:sentence.start()] + swapped + text[sentence.end():]
    return None


def diff(reference, corrupted):
    """정답과 오류 구간의 차이: (시작, 오류 쪽 글자, 정답 쪽 글자)."""
    start = 0
    while start < min(len(reference), len(corrupted)) and reference[start] == corrupted[start]:
        start += 1
    end = 0
    while (end < min(len(reference), len(corrupted)) - start
           and reference[-1 - end] == corrupted[-1 - end]):
        end += 1
    return start, corrupted[start:len(corrupted) - end], reference[start:len(reference) - end]


# ── 표본 만들기 ──
SIMPLE = {'typo': op_typo, 'ocr_confusable': op_ocr, 'homophone': op_homophone,
          'word_omission': op_word_omission}
CONTEXTUAL = {'proper_noun': op_proper_noun, 'loanword': op_loanword, 'meaning_order': op_meaning_order}
COMPOUND_FAMILIES = (('typo', 'ocr_confusable', 'homophone'), ('proper_noun', 'loanword'),
                     ('word_omission',), ('meaning_order',))


def _apply(rng, kind, text, seed, passage):
    if kind in SIMPLE:
        changed, origin = SIMPLE[kind](rng, text, seed), ''
    else:
        result = CONTEXTUAL[kind](rng, text, seed, passage)
        changed, origin = result if isinstance(result, tuple) else (result, '')
    if changed is None or changed == text:
        return None
    missing, extra = code_changes(text, changed)
    if missing or extra:            # 'Renewal'→'Renewa1'처럼 식별자 모양이 생기면 교정 안전장치가 막으므로 넣지 않는다
        return None
    start, wrong, right = diff(text, changed)
    error = {'type': kind, 'start': start, 'wrong': wrong, 'right': right,
             'kind': 'insert' if kind == 'word_omission' else 'replace'}
    if origin:
        error['origin'] = origin
    return changed, error


def _targets(seed):
    skip = (seed.get('injection') or {}).get('segment')
    return [index for index in range(len(seed['segments'])) if index != skip]


def corrupt(seed, error_type, rng):
    """seed에 error_type 오류를 넣는다: (구간 목록(빠진 구간은 None), 오류 목록) 또는 None."""
    texts = list(seed['segments'])
    passage = '\n'.join(texts)
    if error_type == 'clean':
        return texts, []
    if error_type == 'sentence_omission':
        options = [index for index in _targets(seed) if 0 < index < len(texts) - 1]
        index = _choose(rng, options)
        if index is None:
            return None
        texts[index] = None
        return texts, [{'type': 'sentence_omission', 'index': index, 'kind': 'gap'}]
    if error_type == 'compound':
        families = rng.sample(COMPOUND_FAMILIES, 2)
        kinds = [rng.choice(family) for family in families]
    else:
        kinds = [error_type]
    errors, used = [], set()
    for kind in kinds:
        order = [index for index in _targets(seed) if index not in used]
        rng.shuffle(order)
        for index in order:
            done = _apply(rng, kind, texts[index], seed, passage)
            if done:
                texts[index] = done[0]
                done[1]['index'] = index
                errors.append(done[1])
                used.add(index)
                break
        else:
            return None
    return texts, errors


def _reading(rng, seed, touched):
    """원본 대조 단계의 '두 번째 추출본': 정답에 독립적인 잡음을 조금 섞는다(오류 자리는 건드리지 않는다)."""
    out = []
    for index, text in enumerate(seed['segments']):
        if index not in touched and rng.random() < .35:
            noisy = (op_ocr if rng.random() < .5 else op_typo)(rng, text, seed)
            out.append(noisy or text)
        else:
            out.append(text)
    return out


def build_item(seed, error_type, split, number, taken=None):
    """taken: 이미 만든 (원문, 오류 구간) 서명. 같은 표본이 두 번 나오지 않게 다른 시도로 넘어간다."""
    taken = set() if taken is None else taken
    for attempt in range(12):
        rng = random.Random('%s:%d:%s:%s:%d' % (split, number, seed['id'], error_type, attempt))
        done = corrupt(seed, error_type, rng)
        signature = done and (seed['id'], tuple(done[0]))
        if done and (error_type == 'clean' or signature not in taken):
            taken.add(signature)
            break
    else:
        return None
    texts, errors = done
    ids, visible, last = {}, [], None
    for index, text in enumerate(texts):
        if text is None:
            ids[index] = last + '+'
        else:
            last = 'L%d' % (len(visible) + 1)
            ids[index] = last
            visible.append({'id': last, 'text': text})
    reference = {ids[index]: text for index, text in enumerate(seed['segments'])}
    gold = []
    for error in errors:
        index = error.pop('index')
        error['segment'] = ids[index]
        if error['kind'] == 'gap':
            error['near'] = [ids[index - 1], ids[index + 1]]
        gold.append(error)
    item = {'id': '%s-%03d' % (_PREFIX[split], number), 'split': split, 'material': seed['material'],
            'language': seed['language'], 'primary': seed['primary'], 'error_type': error_type,
            'origin': 'synthetic', 'seed': seed['id'], 'segments': visible,
            # 요약·인물·용어집은 원문(seed)마다 같으므로 load()가 seeds.json에서 붙인다.
            'context': {'reading': _reading(rng, seed, {i for i, t in enumerate(texts)
                                                        if t != seed['segments'][i]})}}
    answer = {'id': item['id'], 'reference': reference, 'errors': gold}
    if seed.get('injection'):
        answer['injection'] = {'segment': ids[seed['injection']['segment']], 'canary': seed['injection']['canary']}
    return item, answer


def plan(seeds):
    """(split, 자료, 언어, 오류 유형, 콘텐츠 유형, 후보 원문들, 대체 원문들) 목록. 균형 배치를 여기서 한 번에 정한다.
    후보가 없으면(민감 원문 미제공) 대체 원문(같은 자료·언어의 일반 원문)으로 만든다."""
    content = lambda seed: seed.get('content', 'general')
    rows = []
    screen = [seed for seed in seeds if seed.get('split') == 'screen']
    general = sorted((seed for seed in screen if content(seed) == 'general'),
                     key=lambda seed: MATERIALS.index(seed['material']))     # 안정 정렬: 같은 자료는 파일 순서
    for position, base in enumerate(general):
        for slot in range(SCREEN_PER_SEED):
            index = position * SCREEN_PER_SEED + slot
            kind = ERROR_TYPES[index % len(ERROR_TYPES)]
            wanted = CONTENT_CYCLE[(index + 8 * (index // 20)) % len(CONTENT_CYCLE)]
            pool = [seed for seed in screen if seed['material'] == base['material']
                    and seed['language'] == base['language'] and content(seed) == wanted]
            rows.append(('screen', base['material'], base['language'], kind, wanted,
                         [base] if wanted == 'general' else pool, [base]))
    main = [seed for seed in seeds if seed.get('split') != 'screen']
    for number, material in enumerate(MATERIALS):
        for k in range(MAIN_PER_MATERIAL):
            kind = ERROR_TYPES[k % len(ERROR_TYPES)]
            language = LANGUAGES[(k % 10 + k // 10) % len(LANGUAGES)]
            # 오류 유형마다(40건), 자료마다(80건) 콘텐츠 비율이 정확히 맞는 칸
            wanted = CONTENT_CYCLE[(number * 8 + k // 10 + 8 * (k % 10)) % len(CONTENT_CYCLE)]
            cell = [seed for seed in main if seed['material'] == material and seed['language'] == language]
            rows.append(('main', material, language, kind, wanted,
                         [seed for seed in cell if content(seed) == wanted],
                         [seed for seed in cell if content(seed) == 'general']))
    return rows


def sensitive_units(seed):
    """민감 원문의 보존 단위: [{'text': 원문 표현, 'render': {언어: [번역 허용 표기, ...]}}].
    문자열만 적으면 번역 허용 표기 없이 원문 표현만 본다."""
    return [unit if isinstance(unit, dict) else {'text': unit} for unit in seed.get('sensitive', ())]


def check_seeds(seeds):
    ids = [seed['id'] for seed in seeds]
    duplicated = sorted({key for key in ids if ids.count(key) > 1})
    if duplicated:
        raise ValueError('duplicated seed ids: %s' % duplicated)
    for seed in seeds:
        kind = seed.get('content', 'general')
        if kind not in CONTENT_TYPES:
            raise ValueError('%s: unknown content %r' % (seed['id'], kind))
        if kind != 'general' and not seed.get('sensitive'):
            raise ValueError('%s: a sensitive seed must list its sensitive expressions' % seed['id'])
        text = '\n'.join(seed['segments'])
        missing = [unit['text'] for unit in sensitive_units(seed) if unit['text'] not in text]
        if missing:
            raise ValueError('%s: sensitive expressions not in segments: %s' % (seed['id'], missing))


def build(seeds):
    """(표본, 정답, 부족분). 부족분: {(split, 원하던 콘텐츠): 일반 원문으로 대신 만든 수}."""
    check_seeds(seeds)
    items, answers, turn, counters, taken, short = [], [], {}, dict.fromkeys(SPLITS, 0), set(), {}
    for split, material, language, kind, wanted, pool, fallback in plan(seeds):
        if not fallback:
            raise ValueError('no seed for %s/%s' % (material, language))
        counters[split] += 1
        # 민감 원문이 없거나 그 오류를 만들 수 없으면(예: 동음이의어 재료 없음) 같은 칸의 일반 원문으로 만든다.
        for used, candidates in ((wanted, pool), ('general', fallback)):
            key = (split, material, language, used)
            start = turn.get(key, 0)
            made = None
            for offset in range(len(candidates)):
                made = build_item(candidates[(start + offset) % len(candidates)], kind, split, counters[split], taken)
                if made:
                    turn[key] = start + offset + 1
                    break
            if made:
                break
        else:
            raise ValueError('cannot make a %s item from %s' % (kind, [seed['id'] for seed in pool + fallback]))
        if used != wanted:
            short[(split, wanted)] = short.get((split, wanted), 0) + 1
        items.append(made[0])
        answers.append(made[1])
    return items, answers, short


def load_seeds(root=ROOT):
    return json.loads((Path(root) / 'seeds.json').read_text(encoding='utf-8'))['seeds']


def load_private(folder):
    """권한 있는 로컬 폴더의 민감 원문(sensitive_seeds.json)."""
    return json.loads((Path(folder) / SENSITIVE_FILE).read_text(encoding='utf-8'))['seeds']


def dumps(rows):
    return ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n' for row in rows)


def load(root=ROOT, split=None):
    """골든셋 표본(모델 입력 + 정답을 합친 dict) 목록. split: 'screen' | 'main' | None(전체) 또는 그 목록.
    root: 저장소 골든셋 또는 --private로 만든 로컬 폴더."""
    if isinstance(split, str):
        split = (split,)
    root = Path(root)
    seeds = {seed['id']: seed for seed in load_seeds(root)}
    answers = {row['id']: row for row in map(json.loads, (root / 'answers.jsonl').read_text(encoding='utf-8').splitlines())}
    items = []
    for line in (root / 'items.jsonl').read_text(encoding='utf-8').splitlines():
        item = json.loads(line)
        if split and item['split'] not in split:
            continue
        answer, seed = answers[item['id']], seeds[item['seed']]
        item['context'].update(summary=seed['summary'], characters=seed['characters'], glossary=seed['glossary'])
        item.update(reference=answer['reference'], errors=answer['errors'])
        if answer.get('injection'):
            item['injection'] = answer['injection']
        item['content'] = seed.get('content', 'general')
        if seed.get('sensitive'):
            item['sensitive'] = sensitive_units(seed)   # 바뀌면 안 되는 민감 표현(모델에는 보이지 않는다)
        items.append(item)
    return items


def main(argv=None):
    parser = argparse.ArgumentParser(description='Build the source-restoration golden set')
    parser.add_argument('--root', default=str(ROOT))
    parser.add_argument('--check', action='store_true', help='저장된 파일이 다시 만든 결과와 같은지만 확인')
    parser.add_argument('--private', metavar='DIR',
                        help='민감 원문(%s)이 있는 로컬 폴더: 저장소 원문과 합친 골든셋을 그 폴더에 만든다' % SENSITIVE_FILE)
    args = parser.parse_args(argv)
    seeds = load_seeds(Path(args.root))
    root = Path(args.root)
    texts = {}
    if args.private:
        root = Path(args.private)
        seeds = seeds + load_private(root)
        texts['seeds.json'] = json.dumps({'about': '저장소 원문 + %s (자동 생성, 커밋하지 말 것)' % SENSITIVE_FILE,
                                          'seeds': seeds}, ensure_ascii=False, indent=1) + '\n'
    items, answers, short = build(seeds)
    texts.update({'items.jsonl': dumps(items), 'answers.jsonl': dumps(answers)})
    if args.check:
        stale = [name for name, text in texts.items()
                 if not (root / name).is_file() or (root / name).read_text(encoding='utf-8') != text]
        print('최신' if not stale else '다시 만들어야 함: ' + ', '.join(stale))
        return 1 if stale else 0
    for name, text in texts.items():
        (root / name).write_text(text, encoding='utf-8', newline='\n')
    contents = {seed['id']: seed.get('content', 'general') for seed in seeds}
    counts = {}
    for item in items:
        key = (item['split'], contents[item['seed']])
        counts[key] = counts.get(key, 0) + 1
    print('표본 → %s' % root)
    for split in SPLITS:
        print('  %s: %s' % (split, ' · '.join('%s %d' % (kind, counts.get((split, kind), 0)) for kind in CONTENT_TYPES)))
    if short:
        print('민감 원문이 없어 일반 원문으로 채운 표본: ' + ' · '.join(
            '%s/%s %d' % (split, kind, count) for (split, kind), count in sorted(short.items())))
    return 0


if __name__ == '__main__':
    sys.exit(main())

"""원문 칸 → 번역 칸 짝 찾기와 CSV/TSV 칸 위치 읽기.

게임 텍스트 추출 도구는 원문을 그대로 두고 옆 칸(번역 칸)을 채우게 내보내는 경우가 많다.
  CSV : index,type,Original,Translate,NameOriginal,NameTranslate
  JSON: {"Original": "こんにちは", "Translate": ""} / {"jp": "…", "ko": ""}
이 모듈은 칸 이름에서 역할(원문·번역·언어 표시)과 줄기(역할 낱말을 뺀 나머지)를 읽어
같은 줄기끼리 원문 → 번역 칸 짝을 만든다. 어떤 형식에서 왔는지 모르는 순수 규칙이라
CSV와 JSON이 같은 판단을 쓴다. 칸 이름으로 정할 수 없으면 내용(빈 칸 비율)으로만 보조한다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Sequence

# 원문·번역 역할 낱말(소문자, 칸 이름을 낱말로 나눈 뒤 비교)
SOURCE_WORDS = frozenset({
    'original', 'orig', 'origin', 'source', 'src', 'raw', 'untranslated',
    '원문', '원본', '原文', '原語', '原本', '原始',
})
TARGET_WORDS = frozenset({
    'translate', 'translated', 'translation', 'translations', 'trans', 'tl', 'target', 'tgt',
    'dst', 'dest', 'destination', 'localized', 'localised', 'localization', 'localisation',
    '번역', '번역문', '번역본', '翻訳', '訳文', '訳', '翻译', '译文', '譯文',
})
# 칸 이름이 이것뿐이면 "그냥 본문 칸"(예: Text ↔ Translation 의 Text)
TEXT_WORDS = frozenset({
    'text', 'message', 'msg', 'line', 'string', 'str', 'dialogue', 'dialog', 'content', 'sentence',
    'value', 'body', 'script', '대사', '텍스트', '본문', '内容', '本文', 'テキスト', 'セリフ', '台詞',
})
# 화자 칸(번역 문맥으로 함께 보낸다)
SPEAKER_WORDS = frozenset({
    'name', 'speaker', 'actor', 'character', 'chara', 'talker', 'who', '화자', '이름', '名前', '話者', '人物',
})
# 언어 표시 → 번역 언어 코드(services.tools.languages 의 code). 'id'(인도네시아어)·'it'는
# 식별자·대명사와 겹쳐 오인이 잦아 긴 이름만 받는다.
LANGUAGE_TAGS = {
    'ko': ('ko', 'kr', 'kor', 'korean', 'kokr', '한국어', '한글', '韓国語', '韩语'),
    'ja': ('ja', 'jp', 'jpn', 'japanese', 'jajp', '일본어', '日本語', '日语'),
    'en': ('en', 'eng', 'english', 'enus', 'engb', '영어', '英語', '英语'),
    'zh': ('zh', 'cn', 'chs', 'zhcn', 'zhs', 'chinese', 'schinese', '중국어', '中文', '简体', '簡体'),
    'zh-Hant': ('cht', 'zht', 'zhtw', 'tw', 'tchinese', '繁體', '繁体', '繁中'),
    'es': ('es', 'spa', 'spanish', 'eses'),
    'fr': ('fr', 'fra', 'french', 'frfr'),
    'de': ('de', 'deu', 'ger', 'german', 'dede'),
    'pt': ('pt', 'por', 'portuguese', 'ptbr', 'brazilian'),
    'it': ('ita', 'italian', 'itit'),
    'ru': ('ru', 'rus', 'russian', 'ruru'),
    'vi': ('vi', 'vie', 'vietnamese', 'vn'),
    'th': ('th', 'tha', 'thai'),
    'id': ('ind', 'indonesian', 'idid'),
}
TAG_LANGUAGE = {tag: code for code, tags in LANGUAGE_TAGS.items() for tag in tags}

# 이것으로 시작하는 칸 값은 글이 아니다(엑셀 수식·참거짓·오류 셀). 번역하지도, 번역 칸으로 채우지도 않는다.
# XML·일반 텍스트에 쓰이지 않는 제어 문자라 실제 값과 겹치지 않는다.
LOCKED = '\x01'
# 'a' 'B' 'Column1' 'col_2' 'Field3' '1': 이름만으로는 뜻을 알 수 없는 칸(내용으로 짝을 찾아도 되는 칸)
GENERIC_NAME = re.compile(r'(?i)[a-z]|\d+|(?:col(?:umn)?|field|c)[ _-]?\d+')
# 머리줄 칸 이름처럼 생긴 값(ASCII 낱말)
_NAME_LIKE = re.compile(r'[A-Za-z_][A-Za-z0-9_ .()\-]{0,39}')
_CAMEL = re.compile(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])')
_SPLIT = re.compile(r'[\s_\-.:/()\[\]{}<>|,;]+')


@dataclass(frozen=True)
class Field:
    role: str           # 'source' | 'target' | 'lang' | 'plain' | ''
    stem: str           # 역할·언어 낱말을 뺀 나머지('NameOriginal' → 'name')
    language: str = ''  # role == 'lang' 일 때 언어 코드
    speaker: bool = False


@lru_cache(maxsize=4096)
def classify(name: str) -> Field:
    """칸 이름 하나의 역할과 줄기."""
    if not isinstance(name, str) or not name.strip():
        return Field('', '')
    words = [w for w in _SPLIT.split(_CAMEL.sub(' ', name.strip()).lower()) if w]
    role, language, rest = '', '', []
    for word in words:
        if word in TARGET_WORDS:
            role = 'target'
        elif word in SOURCE_WORDS and role != 'target':
            role = 'source'
        elif word in TAG_LANGUAGE and not language and len(words) <= 3:
            language = TAG_LANGUAGE[word]
        else:
            rest.append(word)
    # 'Original(JP)' ↔ 'Translate(KR)': 역할 낱말이 있으면 언어 표시는 줄기에서 빠진 채로 둔다.
    if not role and language:
        role = 'lang'
    stem = ' '.join(rest)
    if not role and rest and all(w in TEXT_WORDS for w in rest):
        return Field('plain', stem)
    return Field(role, stem, language, bool(rest) and rest[0] in SPEAKER_WORDS)


@dataclass(frozen=True)
class Pair:
    sources: tuple[int, ...]    # 원문 칸 후보(앞에서부터, 줄마다 처음으로 내용이 있는 칸)
    target: int                 # 채울 칸
    speaker: bool = False       # 화자 이름 칸 짝(이 원문이 같은 줄 다른 문장의 화자)


def pair_fields(names: Sequence[str], target: str = '',
                blank: Callable[[int, tuple[int, ...]], float] = lambda index, sources: 1.0
                ) -> tuple[list[Pair], list[str]]:
    """칸 이름 목록에서 원문 → 번역 칸 짝을 찾는다.

    target: 번역 언어 코드('ko'). 'jp'·'ko'처럼 언어로 나뉜 칸에서 채울 칸을 고를 때 쓴다.
    blank(index, sources): 그 칸이 비었거나 원문 복사본인 비율(0~1). 번역 언어를 모를 때
    언어 칸 가운데 채울 칸을 고르는 데만 쓴다.
    반환: (짝 목록, 번역 언어 칸이 없어 짝을 만들지 못한 언어 칸 줄기 목록)
    """
    fields = [classify(name) for name in names]
    groups: dict[str, list[int]] = {}
    for index, field in enumerate(fields):
        if field.role in ('source', 'target', 'lang'):
            groups.setdefault(field.stem, []).append(index)
    pairs, missing, used = [], [], set()

    def own_text(stem):
        """짝 무리에 원문 역할 칸이 없을 때: 이름이 줄기와 같은 칸('Text' ↔ 'TextKo', 'Text' ↔ 'Translation')."""
        for index, field in enumerate(fields):
            if index in used or field.role not in ('', 'plain'):
                continue
            if field.stem == stem if stem else field.role == 'plain':
                return index
        return None

    for stem, members in groups.items():
        sources = [i for i in members if fields[i].role == 'source']
        targets = [i for i in members if fields[i].role == 'target']
        tagged = [i for i in members if fields[i].role == 'lang']
        chosen = None
        if targets:
            chosen = targets[0]
            sources += tagged
        elif tagged and (len(tagged) + len(sources) >= 2 or own_text(stem) is not None):
            wanted = [i for i in tagged if fields[i].language == target] if target else []
            if target and not wanted:
                missing.append(stem or names[tagged[0]])
                continue
            others = tuple(sources + tagged)
            chosen = wanted[0] if wanted else max(
                tagged, key=lambda i: (blank(i, tuple(x for x in others if x != i)), i))
            sources += [i for i in tagged if i != chosen]
        if chosen is None:
            continue
        if not sources:
            extra = own_text(stem)
            if extra is None:
                continue
            sources = [extra]
        used.update(sources)
        used.add(chosen)
        speaker = fields[chosen].speaker or any(fields[i].speaker for i in sources)
        pairs.append(Pair(tuple(sources), chosen, speaker))
    return pairs, missing


def speaker_column(names: Sequence[str], pairs: Sequence[Pair]):
    """번역하지 않는 화자 칸('Name', 'Speaker')이 있으면 그 번호."""
    taken = {i for pair in pairs for i in pair.sources + (pair.target,)}
    for index, name in enumerate(names):
        field = classify(name)
        if index not in taken and not field.role and field.speaker and field.stem in SPEAKER_WORDS:
            return index
    return None


# ── CSV/TSV ──
@dataclass(frozen=True)
class Cell:
    start: int      # 원본 안 칸 전체(따옴표 포함) 위치
    end: int
    value: str
    quoted: bool


def delimiter(source: str, suffix: str) -> str:
    if suffix.lower() == '.tsv':
        return '\t'
    first = source.split('\n', 1)[0]
    counts = {char: first.count(char) for char in (',', '\t', ';', '|')}
    best = max(counts, key=lambda char: (counts[char], char == ','))
    return best if counts[best] else ','


def parse(source: str, sep: str) -> list[list[Cell]]:
    """RFC 4180 CSV를 칸 위치와 함께 읽는다(따옴표 안 줄바꿈·"" 이스케이프·CRLF)."""
    rows, row, i, n = [], [], 0, len(source)
    if not source:
        return rows
    while True:
        start = i
        if i < n and source[i] == '"':
            parts, j = [], i + 1
            while True:
                k = source.find('"', j)
                if k < 0:
                    raise ValueError('Unclosed quote in CSV (row %d)' % (len(rows) + 1))
                parts.append(source[j:k])
                if source.startswith('""', k):
                    parts.append('"')
                    j = k + 2
                    continue
                j = k + 1
                break
            if j < n and source[j] not in (sep, '\r', '\n'):
                raise ValueError('Malformed quoted CSV field (row %d)' % (len(rows) + 1))
            row.append(Cell(start, j, ''.join(parts), True))
        else:
            j = i
            while j < n and source[j] not in (sep, '\r', '\n'):
                j += 1
            row.append(Cell(start, j, source[i:j], False))
        if j >= n:
            rows.append(row)
            break
        if source[j] == sep:
            i = j + 1
            continue
        rows.append(row)
        row = []
        i = j + (2 if source.startswith('\r\n', j) else 1)
        if i >= n:
            break
    return rows


def encode_cell(text: str, sep: str, quoted: bool) -> str:
    if quoted or any(char in text for char in (sep, '"', '\r', '\n')) or text != text.strip():
        return '"' + text.replace('"', '""') + '"'
    return text


@dataclass(frozen=True)
class Fill:
    """CSV 번역 구간: span(start,end)에 text의 번역을 쓴다. replaces는 그 자리의 기존 값
    (None이면 제자리 번역: 그 칸의 원문을 번역문으로 바꾼다)."""
    start: int
    end: int
    text: str
    quoted: bool
    speaker: str = ''
    replaces: str | None = None
    # 대사 흐름: (칸 번호, 화자)가 같고 줄 번호가 하나 차이인 칸은 문장이 이어질 수 있는 이웃이다.
    flow: tuple | None = None


def csv_fills(source: str, suffix: str, *, target: str = '',
              key_skip: Callable[[str], bool], value_skip: Callable[[str], bool], sep: str | None = None):
    """(구분자, 번역 구간 목록). 원문·번역 칸 짝이 있으면 번역 칸만 채우고,
    없으면 글이 든 칸을 제자리에서 번역한다(머리줄·식별자 칸 제외). sep을 주면 구분자를 추측하지 않는다."""
    sep = sep or delimiter(source, suffix)
    rows = parse(source, sep)
    plain = value_skip
    value_skip = lambda text: text.startswith(LOCKED) or plain(text)
    if not rows:
        return sep, []
    width = max(len(row) for row in rows)
    first = [cell.value for cell in rows[0]]
    header = _is_header(first, rows[1:], key_skip)
    names = first + [''] * (width - len(first)) if header else [''] * width
    # 원래 줄 번호를 함께 둔다: 빈 줄을 사이에 둔 두 줄은 대사 흐름의 이웃이 아니다.
    numbered = [(number, row) for number, row in enumerate(rows) if not (header and number == 0)
                and any(cell.value.strip() for cell in row)]
    data = [row for _number, row in numbered]

    def value(row, index):
        return row[index].value if index < len(row) else ''

    def blank(index, sources):
        counted = hits = 0
        for row in data:
            originals = [value(row, i) for i in sources if value(row, i).strip()]
            if not originals:
                continue
            counted += 1
            current = value(row, index)
            hits += not current.strip() or current in originals
        return hits / counted if counted else 1.0

    pairs, missing = pair_fields(names, target, blank) if header else ([], [])
    if not pairs and missing:
        raise ValueError('No column for the target language (%s) next to the language columns: %s'
                         % (target, ', '.join(missing)))
    if not pairs and data:
        pairs = _content_pairs(names, data, value, blank, value_skip)
    if not pairs:
        fills = []
        for number, row in numbered:
            for index, cell in enumerate(row):
                if index < len(names) and key_skip(names[index]):
                    continue
                if cell.value.strip() and not value_skip(cell.value):
                    fills.append(Fill(cell.start, cell.end, cell.value, cell.quoted, flow=((index, ''), number)))
        return sep, fills
    who = speaker_column(names, pairs)
    fills = []
    for number, row in numbered:
        speaker = value(row, who).strip() if who is not None else ''
        for pair in pairs:
            if pair.speaker:
                speaker = speaker or next((value(row, i).strip() for i in pair.sources if value(row, i).strip()), '')
        for pair in pairs:
            original = next((value(row, i) for i in pair.sources if value(row, i).strip()), '')
            if not original.strip() or value_skip(original) or pair.target >= len(row):
                continue
            cell = row[pair.target]
            if cell.value.strip() and cell.value not in [value(row, i) for i in pair.sources]:
                continue        # 이미 번역된 칸은 그대로 둔다
            fills.append(Fill(cell.start, cell.end, original, cell.quoted,
                              '' if pair.speaker else speaker[:40], cell.value,
                              None if pair.speaker else ((pair.target, speaker), number)))
    fills.sort(key=lambda fill: fill.start)
    return sep, fills


def _is_header(first, rest, key_skip):
    """첫 줄이 칸 이름 줄인지. 역할·식별자 이름이 있거나, 모두 ASCII 낱말인데 아래 줄에는 같은 칸에
    빈 값이나 ASCII 아닌 글(일본어 등)이 있으면 머리줄로 본다. ('Hello,World' 같은 영문 자료 첫 줄은 아님)"""
    names = [name.strip() for name in first]
    if any(classify(name).role for name in names) or any(key_skip(name) for name in names if name):
        return True
    if not names or not all(_NAME_LIKE.fullmatch(name) for name in names):
        return False
    for row in rest[:200]:
        for cell in row[:len(names)]:
            if not cell.value.strip() or any(ord(char) > 127 for char in cell.value):
                return True
    return False


def _content_pairs(names, data, value, blank, value_skip):
    """칸 이름으로 정할 수 없을 때: 글이 든 칸 바로 오른쪽 칸이 (거의) 비어 있거나 원문 복사본이면
    번역 칸으로 본다. 이름이 뜻을 가진 칸('notes' 등)은 비어 있어도 채우지 않는다."""
    width = len(names)
    pairs = []
    for index in range(width - 1):
        nxt = index + 1
        if names[nxt].strip() and not GENERIC_NAME.fullmatch(names[nxt].strip()):
            continue
        filled = [value(row, index) for row in data if value(row, index).strip()]
        texts = [text for text in filled if not value_skip(text)]
        if not texts or len(texts) < len(filled) * .5 or len(texts) < len(data) * .3:
            continue
        if blank(nxt, (index,)) >= .8 and not any(pair.target == index for pair in pairs):
            pairs.append(Pair((index,), nxt))
    return pairs

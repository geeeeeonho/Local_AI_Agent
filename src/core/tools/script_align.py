"""대본 맞추기: 이미 있는 대본의 글을 그대로 쓰고, 시각만 음성 인식 결과에서 가져온다.

흐름
  1. 대본을 줄로 나눈다(빈 줄·통째로 괄호인 지문 줄은 말하지 않으므로 뺀다). SRT·WebVTT를 주면
     큐 글을 한 줄씩 쓴다. 번역의 대본 판정(core.tools.translation)으로 말하지 않을 수 있는 글을 찾는다:
     장면 제목·인물 이름 줄('INT. HOUSE - DAY', 'ALICE'), 화자 이름표('BOB: …'). 이런 글은 음성에서
     들리지 않을 때만 자막에서 뺀다(내레이터가 장면 제목을 읽는 영상도 있다). 문장이 다음 줄로 이어지는
     줄('we should have left' / 'before the storm hit.')은 한 문장으로 보고 새 큐를 강제하지 않는다.
  2. 대본과 인식 결과를 글자 단위로 맞춘다. 대소문자·문장부호·공백·전각/반각 차이는 무시한다.
     인식이 틀린 글자가 있어도 앞뒤가 맞으면 그 사이 대본 글자는 앞뒤 시각 사이에 고르게 놓는다.
  3. 대본 낱말마다 시각을 정해 자막 단어(Word)로 돌려준다. 대본 한 줄은 새 큐에서 시작하도록
     줄 첫 단어 위치(boundaries)를 함께 돌려준다. 줄 나눔·표시 시간은 자막 규칙이 그대로 맡는다.

대본 전체를 한 번에 맞추면 글이 길 때 느리다(흔한 글자가 수천 번 나온다). 대본을 몇 줄씩 묶어
아직 맞추지 않은 인식 구간의 앞부분과만 비교해, 순서를 지키면서 길이에 거의 비례해 끝낸다.
음성에서 찾지 못한 줄은 시각을 추정했다고 알린다(검토 목록). 다만 그 자리에서 대본과 다르게 말했으면
(대본 글은 거의 들리지 않고, 맞지 않는 또렷한 인식 글이 있고, 인식 글 없는 말소리가 없으면) 들리지 않은
대본 글로 실제 말을 덮지 않고 인식한 글을 쓴다. 대본 밖 말은 묶음 평균 확신도로 거르고, 말소리(VAD) 안이면
흐릿해도 남긴다(대본 없이 만든 자막과 같게). 글자가 없는 구분선('-----')은 읽지 않고, 꾸민 제목·회차·표지
줄('=== 1부 ===' '1화 오프닝' '제목: …')은 말하지 않을 수 있는 줄로 본다.
외부 의존이 없고 화면·실행 파일을 모른다.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from difflib import Match, SequenceMatcher

from core.tools import subtitles, translation
from core.tools.subtitles import Word

CHUNK_CHARS = 240          # 한 번에 맞출 대본 글자 수(줄 단위로 끊는다)
WINDOW_FACTOR = 3          # 인식 쪽은 대본 묶음의 이만큼 + 여유를 본다(대본에 없는 말·애드리브)
WINDOW_EXTRA = 400
WIDE_FACTOR = 20           # 가까운 곳에서 못 찾았을 때 한 번 더 볼 넓이
WIDE_EXTRA = 4000
WIDE_BLOCK = 4
FAR_BLOCK = 6              # 남은 음성 전체를 훑을 때 증거로 쓰는 조각 길이
FAR_ACCEPT = 0.4
JUMP_BLOCK = 4             # 크게 건너뛴 자리에서 이보다 짧게 맞은 조각은 우연으로 본다
JUMP_SLACK = 12
MIN_BLOCK = 2              # 이보다 짧게 맞은 조각은 우연으로 보고 쓰지 않는다
ACCEPT = 0.3               # 묶음 글자가 이만큼 맞아야 그 묶음의 맞춤을 쓴다
FOUND = 0.5                # 줄의 글자가 이만큼 맞아야 '음성에서 찾음'
GUESSED_PROB = 0.3         # 시각을 추정한 단어의 확신도(자막 검토의 '확신도 낮음' 기준 아래)
DEFAULT_MS_PER_CHAR = 180

_STAGE = re.compile(r'^\s*(?:\[[^\]]*\]|\([^)]*\)|（[^）]*）|【[^】]*】|〔[^〕]*〕)\s*$')
# 말하지 않을 수 있는 줄(음성에서 들리지 않으면 자막에서 뺀다).
# 장면 제목: 'INT. HOUSE - DAY' 'EXT/INT CAR' 'I/E' 'EST.', 한국 대본 'S#12.' '씬 3', 'SCENE 4'.
_HEADING = re.compile(r'^(?:(?:INT|EXT|EST|INT\.?/EXT|EXT\.?/INT|I/E)(?:\.|\s)|S\s*#\s*\d|씬\s*\d|scene\s+\d)',
                      re.IGNORECASE)
# Fountain 표기: 강제 장면 제목('.FLASHBACK'), 절('# 1막')·개요('= …'), 쪽 나눔('==='), 가운데 정렬('> 끝 <')
_FOUNTAIN = re.compile(r'^(?:\.(?=[^.\s])|#|=|>.*<$)')
# 화면 전환: 'CUT TO:' 'SMASH CUT TO:' 'FADE IN:' 'FADE OUT.' 'FADE TO BLACK.'
_TRANSITION = re.compile(r'^(?:[^a-z]*\bTO:|FADE (?:IN|OUT|TO BLACK)[.:]?)$')
# 인물 이름 줄의 덧붙임: 'ALICE (V.O.)' 'BOB (CONT'D)', Fountain 강제 인물 이름 '@McCLANE', 동시 대사 '^'
_CUE_EXTENSION = re.compile(r'\s*\([^)]*\)\s*\^?$')
_CUE_ENDINGS = '!?.。！？…'
_NOTE = re.compile(r'\[\[.*?\]\]')        # Fountain 메모 [[…]]는 읽지 않는다
CUE_WORDS = 4                               # 인물 이름 줄의 최대 낱말 수
SCREENPLAY_CUES = 3                         # 인물 이름 줄이 이만큼 있으면 시나리오 형식으로 본다
_EMPHASIS = re.compile(r'\*+|(?<!\w)_+|_+(?!\w)')   # 시나리오의 강조 표기 *기울임* **굵게** _밑줄_
# 구분선('-----' '***' '=== 1부 ===' '--- 장면 전환')과 제목·회차·표지 줄. 말하지 않을 수 있는 줄로 본다
# (음성에서 들리면 남는다: 내레이터가 '1화 오프닝'을 읽는 영상도 있다).
_RULE_CHARS = '-=*~_#+·•─━═■□◆◇★☆※'
_RULE = re.compile(r'^[%s\s]+$' % re.escape(_RULE_CHARS))
_DECORATED = re.compile(r'^(?:[{0}]{{2,}}\s*\S.*?\s*[{0}]{{2,}}|[-=*~_─━═]{{3,}}\s*\S.*)$'.format(
    re.escape(_RULE_CHARS)))
_TITLE_KEY = re.compile(r'^(?:제목|부제|작가|극본|각본|연출|감독|등장\s*인물|출연|원작|기획|작성자|회차|'
                        r'title|subtitle|author|written by|credits?|draft date|source|contact)\s*[:：]', re.IGNORECASE)
_EPISODE = re.compile(r'^(?:(?:제\s*)?\d+\s*(?:화|회|부|막|장|편|씬|신)(?=$|[\s.:：\-–—)\]])|'
                      r'(?:ep|episode|part|chapter|act|season)\.?\s*\d+\b)', re.IGNORECASE)
_SECTION = re.compile(r'^(?:오프닝|엔딩|인트로|아웃트로|프롤로그|에필로그|opening|ending|intro|outro|prologue|epilogue)$',
                      re.IGNORECASE)
_BRACKETED_TITLE = re.compile(r'^(?:<[^<>/]+>|《[^》]+》|〈[^〉]+〉|≪[^≫]+≫)$')


def _rule_line(line):
    """글자·숫자가 하나도 없는 줄('-----' '***' '…' '♪'): 읽을 글이 없다."""
    return not any(unicodedata.category(char)[:1] in 'LN' for char in line)


def _title_line(line):
    """구분선으로 꾸민 줄·표지 항목·회차 표시·제목 괄호 줄. 회차 표시는 짧고 문장으로 끝나지 않을 때만
    ('3장 남았어?'는 대사)."""
    if _DECORATED.match(line) or _TITLE_KEY.match(line) or _SECTION.match(line) or _BRACKETED_TITLE.match(line):
        return True
    return bool(_EPISODE.match(line)) and len(line.split()) <= CUE_WORDS and not line.endswith(
        tuple(_CUE_ENDINGS + '?,'))


@dataclass(frozen=True)
class Alignment:
    words: tuple            # 대본 낱말(Word), 시각은 음성에서
    boundaries: tuple       # 새 문장으로 시작하는 줄의 첫 단어 위치(첫 줄 제외) — 이 앞에서 큐를 끊는다
    lines: tuple            # 자막에 쓴 대본 줄
    coverage: tuple         # 줄마다 음성에서 찾은 글자 비율(0~1)
    line_starts: tuple      # 줄마다 첫 단어 위치
    unscripted: tuple = ()  # 대본에 없는 말(애드리브 등)로 보이는 인식 단어 묶음 ((Word, …), …)
    continued: tuple = ()   # 앞 줄의 문장이 이어지는 줄 번호(0부터) — 이 줄은 새 큐를 강제하지 않는다
    asides: tuple = ()      # 음성에서 들리지 않아 뺀 장면 제목·인물 이름 줄의 글
    unread_labels: int = 0  # 음성에서 들리지 않아 뺀 화자 이름표 수
    replaced: tuple = ()    # 그 자리에서 대본과 다르게 말해(또렷한 인식 글이 있어) 인식한 글로 바꾼 대본 줄의 글

    @property
    def missed(self):
        """음성에서 거의 찾지 못해 시각을 추정한 줄 번호(1부터)."""
        return tuple(number for number, value in enumerate(self.coverage, 1) if value < FOUND)


@dataclass(frozen=True)
class ScriptLine:
    """대본 한 줄. text는 자막에 쓸 글, label은 그 앞의 화자 이름표('BOB: ')."""
    text: str
    label: str = ''
    aside: bool = False         # 장면 제목·인물 이름·화면 전환처럼 말하지 않을 수 있는 줄
    continues: bool = False     # 앞 줄의 문장이 이 줄로 이어진다(새 큐를 강제하지 않는다)
    speaker: str = ''           # 인물 이름 줄이면 그 이름, 이름표가 있으면 이름표의 이름


def _kind(line, before_blank, next_line):
    """'mark'(장면 제목·화면 전환·Fountain 표기), 'cue'(인물 이름 줄) 또는 ''(글). 인물 이름 줄은 Fountain
    규칙대로 앞이 빈 줄이고 바로 다음 줄에 대사가 있어야 한다. 대소문자가 없는 글(한중일)은 대문자
    판정을 쓰지 않는다."""
    if _HEADING.match(line) or _FOUNTAIN.match(line) or _TRANSITION.match(line) or _title_line(line):
        return 'mark'
    if not before_blank or not next_line:
        return ''
    name = _CUE_EXTENSION.sub('', line)
    if line.startswith('@') or (translation.shouting(name) and len(name.split()) <= CUE_WORDS
                                and not name.endswith(tuple(_CUE_ENDINGS))):
        return 'cue'
    return ''


def _blocks_of(text):
    """대본 글 → (줄 묶음 [[(줄, 종류), …], …], 자막 파일인가). 종류는 ''(대사) 또는 말하지 않을 수 있는
    줄의 'mark'·'cue'·'action'. 빈 줄·지문 줄·말하지 않을 수
    있는 줄이 묶음을 나눈다(그 너머로는 문장이 이어진다고 보지 않는다). SRT·WebVTT는 큐 하나가 한 묶음.

    인물 이름 줄이 여럿인 시나리오 형식(Fountain 등)이면 대사는 인물 이름 줄 바로 밑의 묶음뿐이다.
    나머지 글(지문·표지의 'Title: …')도 말하지 않을 수 있는 줄로 본다."""
    cues = subtitles.parse(text) if '-->' in text else []
    if cues:
        joined = (' '.join(line.strip() for line in cue.lines if line.strip()) for cue in cues)
        return [[(line, '')] for line in joined if line and not _rule_line(line)], True
    raw = [' '.join(_NOTE.sub(' ', line).split()) for line in text.splitlines()]
    kinds, blank = [], True
    for index, line in enumerate(raw):
        if not line or _STAGE.match(line) or _rule_line(line):
            # 구분선은 빈 줄처럼 묶음을 끝내고, '…'·'♪'처럼 읽을 글이 없는 줄은 지문처럼 건너뛴다
            kinds.append('blank' if not line or _RULE.match(line) else 'stage')
            blank = not line or blank
            continue
        kinds.append(_kind(line, blank, raw[index + 1] if index + 1 < len(raw) else ''))
        blank = False
    screenplay = kinds.count('cue') >= SCREENPLAY_CUES
    blocks, current, speaking = [], [], False
    for line, kind in zip(raw, kinds):
        if kind in ('blank', 'stage'):
            if current:
                blocks.append(current)
            current = []
            speaking = speaking and kind == 'stage'      # 대사 중간의 '(beat)'는 대사를 끝내지 않는다
            continue
        if kind or (screenplay and not speaking):
            if current:
                blocks.append(current)
            blocks.append([(line, kind or 'action')])
            current, speaking = [], kind == 'cue'
            continue
        current.append((_EMPHASIS.sub('', line) if screenplay else line, ''))
    if current:
        blocks.append(current)
    return blocks, False


def parse_script(text):
    """대본 글 → [ScriptLine, …]. 빈 줄·통째로 괄호인 지문 줄은 뺀다. SRT·WebVTT면 큐마다 한 줄.

    이어짐은 번역의 대사 이어짐 판정(translation.runs_on)과 같다: 쉼표·소문자 시작 같은 분명한 신호는
    언제나, 끝맺음 기호 없이 끝난 줄은 빈틈 없이 붙은 묶음의 마지막 줄이 끝맺음 기호로 끝날 때만
    (글쓴이가 문장 끝에 기호를 찍는 흐름). 큐와 큐 사이는 분명한 신호만 쓴다."""
    text = (text or '').lstrip('\ufeff')
    blocks, cued = _blocks_of(text)
    lines = []
    previous = None                     # 이어질 수 있는 앞 줄(큐 사이면 묶음이 달라도)
    for block in blocks:
        weak = not cued and translation.closes_sentence(block[-1][0])
        for position, (line, kind) in enumerate(block):
            if kind:
                name = _CUE_EXTENSION.sub('', line).lstrip('@').rstrip('^ ').strip() if kind == 'cue' else ''
                lines.append(ScriptLine(line, aside=True, speaker=name))
                previous = None
                continue
            speaker = translation.speaker_prefix(line)
            label, spoken = (line[:speaker.end()], line[speaker.end():].strip()) if speaker else ('', line)
            if not spoken:
                lines.append(ScriptLine(line, aside=True))       # 'ALICE:'만 있는 줄
                previous = None
                continue
            joined = (previous is not None and not label and (position > 0 or cued)
                      and translation.runs_on(previous, spoken, weak and position > 0))
            lines.append(ScriptLine(spoken, label, continues=joined, speaker=speaker.group(1).strip() if speaker else ''))
            previous = spoken
        if not cued:
            previous = None             # 빈 줄·지문 너머로는 잇지 않는다
    return lines


def script_lines(text):
    """대본 글 → 자막에 쓸 줄(이름표 포함). SRT·WebVTT면 큐마다 한 줄."""
    return [line.label + line.text for line in parse_script(text)]


def _key(text):
    """맞출 때 비교하는 글자: 글자·숫자만, 호환 문자는 같은 모양으로, 대소문자 무시."""
    return [char for char in unicodedata.normalize('NFKC', text).casefold()
            if unicodedata.category(char)[:1] in 'LN']


def _tokens(line, spaced):
    """대본 한 줄 → 자막 단어 글. 줄 나눔 규칙과 같은 조각(띄어 쓰는 언어는 낱말, 아니면 글자)."""
    pieces = subtitles._pieces(line, spaced)
    if spaced and pieces:
        pieces[0] = ' ' + pieces[0].lstrip()        # 줄끼리 이어 붙여도 띄어 쓰인다
    return [piece for piece in pieces if piece.strip()]


def _heard(words):
    """인식 결과 → (글자, 시작 ms, 끝 ms) 목록. 한 단어의 시간은 글자 수대로 나눈다."""
    chars = []
    for word in words:
        keys = _key(word.text)
        span = max(0, word.end - word.start)
        for index, char in enumerate(keys):
            start = word.start + span * index // len(keys)
            end = word.start + span * (index + 1) // len(keys)
            chars.append((char, start, max(end, start + 1)))
    return chars


def _chunk_from(line_keys, first):
    """first 줄부터 CHUNK_CHARS 안팎이 되도록 줄을 묶는다(줄을 가르지 않는다)."""
    lines, size = [], 0
    for index in range(first, len(line_keys)):
        lines.append(index)
        size += len(line_keys[index])
        if size >= CHUNK_CHARS:
            break
    return lines


def _committed(chunk, line_keys, last):
    """묶음 가운데 이번에 확정할 앞쪽 줄들(글자 절반 이상, 적어도 한 줄). 끝 묶음은 모두.
    묶음 끝의 줄은 다음 줄의 음성과 우연히 겹쳐 맞기 쉬우므로, 다음 묶음과 함께 다시 맞춘다."""
    if last:
        return chunk
    total = sum(len(line_keys[line]) for line in chunk)
    size = 0
    for count, line in enumerate(chunk, 1):
        size += len(line_keys[line])
        if size * 2 >= total:
            return chunk[:count]
    return chunk


def _plausible(blocks):
    """앞 조각에서 크게 건너뛴 자리의 짧은 조각은 우연한 겹침으로 보고 뺀다(긴 조각은 실제로 건너뛴 것)."""
    kept, previous = [], None
    for block in blocks:
        if not block.size:
            continue
        if previous is None:
            jump, skipped = block.b, block.a
        else:
            jump = block.b - (previous.b + previous.size)
            skipped = block.a - (previous.a + previous.size)
        if block.size < JUMP_BLOCK and jump > 2 * skipped + JUMP_SLACK:
            continue
        kept.append(block)
        previous = block
    return kept


def _blocks(text, keys, position):
    """대본 묶음과 인식 글자(position부터)의 맞은 조각. 충분히 맞지 않으면 빈 목록."""
    # 가까운 곳부터 본다. 없으면 한 번 더 넓게(대본 앞에 긴 인사말·대본에 없는 장면이 있을 때).
    # 넓게 볼수록 우연히 겹칠 곳이 많으므로 더 긴 조각만 증거로 쓴다.
    for factor, extra, least in ((WINDOW_FACTOR, WINDOW_EXTRA, MIN_BLOCK), (WIDE_FACTOR, WIDE_EXTRA, WIDE_BLOCK)):
        window = keys[position:position + len(text) * factor + extra]
        blocks = _plausible(block for block in
                            SequenceMatcher(None, text, window, autojunk=False).get_matching_blocks()
                            if block.size >= least)
        if sum(block.size for block in blocks) >= len(text) * ACCEPT:
            return blocks
        if len(window) < len(text) * factor + extra:
            return []                    # 이미 끝까지 봤다: 이 묶음은 음성에 없다
    # 넓게 봐도 없으면 남은 음성 전체를 구간별로 훑는다(대본에 없는 말이 30분 넘게 이어진 뒤에도 다시
    # 찾도록). 멀리서 찾는 만큼 긴 조각(FAR_BLOCK 글자 이상)이 FAR_ACCEPT 넘게 맞아야 쓴다 — 우연히 겹친
    # 몇 글자로 앞을 건너뛰면 그 뒤 대본 전체가 밀린다.
    span = len(text) * WIDE_FACTOR + WIDE_EXTRA
    step = span // 2
    for offset in range(step, max(step, len(keys) - position), step):
        window = keys[position + offset:position + offset + span]
        if len(window) < len(text):
            break
        blocks = _plausible(block for block in
                            SequenceMatcher(None, text, window, autojunk=False).get_matching_blocks()
                            if block.size >= FAR_BLOCK)
        if sum(block.size for block in blocks) >= len(text) * FAR_ACCEPT:
            return [Match(block.a, block.b + offset, block.size) for block in blocks]
    return []                            # 이 묶음은 음성에 없다(우연히 겹친 두세 글자로 건너뛰지 않는다)


def _match(script, heard):
    """대본 글자 위치 → 인식 글자 위치. 순서를 지키며, 묶음마다 아직 쓰지 않은 인식 구간과 맞춘다."""
    found = {}
    keys = [char for char, _start, _end in heard]
    position, first = 0, 0
    while first < len(script) and position < len(keys):
        chunk = _chunk_from(script, first)
        commit = _committed(chunk, script, chunk[-1] == len(script) - 1)
        first = commit[-1] + 1
        piece = [(line, offset) for line in chunk for offset in range(len(script[line]))]
        if not piece:
            continue
        blocks = _blocks([script[line][offset] for line, offset in piece], keys, position)
        settled = set(commit)
        advance = None
        for block in blocks:
            for step in range(block.size):
                where = piece[block.a + step]
                if where[0] in settled:
                    found[where] = position + block.b + step
                    advance = block.b + step + 1
        if advance is not None:
            position += advance
    return found


def _rate(timed):
    """맞춘 단어들로 잰 글자당 말하는 시간(ms)."""
    spans = [(end - start, size) for start, end, size in timed if size]
    total = sum(size for _, size in spans)
    return max(40, min(600, sum(span for span, _ in spans) // total)) if total else DEFAULT_MS_PER_CHAR


def _match_asides(found, line_keys, skip, heard):
    """대사를 맞춘 뒤(found), 각 줄 앞부분 skip 글자(이름표, 또는 말하지 않을 수 있는 줄 전체)를 앞뒤 대사가
    맞은 자리 사이의 아직 쓰지 않은 음성에서 찾아 found에 더한다. 바로 다음 대사 앞의 음성부터 본다
    (이름표·장면 제목을 읽는다면 그 대사 직전에 읽는다)."""
    used = set(found.values())
    keys = [char for char, _start, _end in heard]
    first, last = [len(keys)] * len(skip), [-1] * len(skip)      # 줄마다 대사가 맞은 처음·끝 위치
    for (line, _offset), position in found.items():
        first[line], last[line] = min(first[line], position), max(last[line], position)
    after = [len(keys)] * (len(skip) + 1)                       # 이 줄부터 끝까지 맞은 가장 앞 위치
    for line in range(len(skip) - 1, -1, -1):
        after[line] = min(after[line + 1], first[line])
    before = -1                                                 # 앞 줄들에서 맞은 가장 뒤 위치
    for line, cut in enumerate(skip):
        low, high = before + 1, after[line]
        before = max(before, last[line])
        if not cut:
            continue
        reach = cut * WINDOW_FACTOR + MIN_BLOCK * 4
        free = [position for position in range(max(low, high - reach), high) if position not in used]
        if not free:
            continue
        target = line_keys[line][:cut]
        blocks = [block for block in SequenceMatcher(None, target, [keys[position] for position in free],
                                                     autojunk=False).get_matching_blocks() if block.size >= MIN_BLOCK]
        if sum(block.size for block in blocks) < cut * FOUND:
            continue
        for block in blocks:
            for step in range(block.size):
                found[(line, block.a + step)] = free[block.b + step]
                used.add(free[block.b + step])
                before = max(before, free[block.b + step])


def align(text, words, *, spaced=True, speech=(), said_otherwise=True):
    """대본 글과 인식 단어 → Alignment. 대본이 음성과 전혀 맞지 않으면 ValueError.
    speech: 말소리 구간 [(시작 ms, 끝 ms)](VAD). 인식이 놓친 대본 줄을 무음이 아니라 말소리에 놓는 데 쓴다.
    said_otherwise: 못 찾은 줄 자리에서 대본과 다르게 말했으면 대본 대신 인식한 글을 쓴다(_said_otherwise).
    끄면 예전처럼 대본 글을 추정한 시각에 놓는다(대본 줄 다시 듣기에서 다시 들을 곳을 고를 때)."""
    parsed = parse_script(text)
    if not parsed:
        raise ValueError('The script has no lines to place')
    if all(line.aside for line in parsed):
        parsed = [replace(line, aside=False) for line in parsed]     # 대사가 하나도 없으면 쓴 그대로 맞춘다
    heard = _heard(words)
    labels = [_tokens(line.label, spaced) if line.label else [] for line in parsed]
    tokens = [label + _tokens(line.text, spaced) for label, line in zip(labels, parsed)]
    token_keys = [[_key(token) for token in line] for line in tokens]
    line_keys = [[char for keys in line for char in keys] for line in token_keys]
    # 먼저 대사만 맞춘다. 시나리오의 긴 지문을 함께 맞추면 묶음 대부분이 음성에 없는 글이라 그 묶음의
    # 대사까지 못 찾는다(실측: Brick & Steel 대사 23줄 중 9줄). 이름표·말하지 않을 수 있는 줄은 그다음
    # 앞뒤 대사 사이의 남은 음성에서 찾는다: 실제로 들리는지는 음성이 정한다.
    skip = [len(line_keys[index]) if line.aside else sum(len(keys) for keys in token_keys[index][:len(labels[index])])
            for index, line in enumerate(parsed)]
    spoken = _match([keys[cut:] for keys, cut in zip(line_keys, skip)], heard)
    if not spoken:
        raise ValueError('The script does not match the speech in this file')
    found = {(line, offset + skip[line]): position for (line, offset), position in spoken.items()}
    _match_asides(found, line_keys, skip, heard)

    # 낱말마다: [줄, 글, 맞은 글자의 시각(없으면 None), 비교 글자 수(1 이상), 맞았나, 맞은 인식 글자 위치,
    #           비교 글자 수]
    per_line = []
    for line_index, line in enumerate(token_keys):
        offset, row = 0, []
        for token_index, keys in enumerate(line):
            hits = [found[(line_index, offset + i)] for i in range(len(keys)) if (line_index, offset + i) in found]
            span = (heard[hits[0]][1], heard[hits[-1]][2]) if hits else None
            row.append([line_index, tokens[line_index][token_index], span, max(1, len(keys)), bool(hits), hits,
                        len(keys)])
            offset += len(keys)
        per_line.append(row)

    def heard_share(row):
        """낱말들의 글자 가운데 음성에서 찾은 비율(비교할 글자가 없으면 1)."""
        size = sum(item[6] for item in row)
        return sum(len(item[5]) for item in row) / size if size else 1.0

    # 음성에서 들리지 않는 이름표·말하지 않을 수 있는 줄은 자막에서 뺀다. 모두 빠지면 대본 그대로 쓴다.
    dropped = {index for index, line in enumerate(parsed) if line.aside and heard_share(per_line[index]) < FOUND}
    unread = 0
    shown_of = {}
    for index, line in enumerate(parsed):
        if index in dropped:
            continue
        row = per_line[index]
        count = len(labels[index])
        shown = line.label + line.text
        if count and heard_share(row[:count]) < FOUND and len(row) > count:
            row, shown = row[count:], line.text
            unread += 1
        shown_of[index] = shown
        per_line[index] = row
    # 대본과 다르게 말한 곳: 못 찾은 줄 자리에 대본과 맞지 않는 또렷한 인식 글이 그만큼 있으면, 들리지 않은
    # 대본 글로 실제 말을 덮지 않고 인식한 글을 쓴다(대본에 없는 말로 채운다).
    replaced = (_said_otherwise(list(shown_of), per_line, heard_share, _char_probs(words), heard, speech)
                if said_otherwise else set())
    kept, lines, coverage, continued = [], [], [], []
    for index, shown in shown_of.items():
        if index in replaced:
            continue
        if parsed[index].continues and kept and kept[-1] == index - 1:
            continued.append(len(lines))
        kept.append(index)
        lines.append(shown)
        coverage.append(heard_share(per_line[index]))
    items = []
    for number, index in enumerate(kept):
        items += [[number, *item[1:5]] for item in per_line[index]]
    rate = _rate([(span[0], span[1], size) for _line, _text, span, size, hit in items if hit])
    # 말소리가 있던 시간: VAD 구간 + 대본과 맞지 않은 인식 단어(인식은 했지만 글이 틀린 곳)
    used = {position for index in kept for item in per_line[index] for position in item[5]}
    voiced = list(speech or ()) + [(start, end) for index, (_char, start, end) in enumerate(heard)
                                   if index not in used]
    _fill(items, rate, _merge_spans(voiced))

    out, starts, previous = [], [], None
    for line_index, text_, span, _size, hit in items:
        if line_index != previous:
            starts.append(len(out))
            previous = line_index
        start, end = span
        out.append(Word(start, max(end, start + 1), text_, 1.0 if hit else GUESSED_PROB))
    joined = set(continued)
    opening = [start for number, start in enumerate(starts) if number and number not in joined]
    return Alignment(tuple(out), tuple(opening), tuple(lines), tuple(coverage), tuple(starts),
                     _unscripted(words, used, out, speech), tuple(continued),
                     tuple(parsed[index].text for index in sorted(dropped)), unread,
                     tuple(shown_of[index] for index in sorted(replaced)))


SAID_OTHERWISE_PROB = 0.45 # 이만큼 들은 인식 글을 '대본과 다르게 말했다'는 증거로 쓴다(speech.LOW_PROB과 같은 기준)
SAID_OTHERWISE_SHARE = 0.5 # 못 찾은 줄들의 글자 수의 이만큼 그런 인식 글이 있어야 대본 대신 쓴다
SAID_OTHERWISE_HEARD = 0.1 # 못 찾은 줄들의 글자가 이보다 적게 들렸을 때만(대본과 다른 말) 대본 대신 쓴다


def _char_probs(words):
    """_heard와 같은 순서로, 인식 글자마다 그 단어의 확신도."""
    return [word.prob for word in words for _char in _key(word.text)]


def _said_otherwise(order, per_line, heard_share, probs, heard, speech):
    """음성에서 찾지 못한 대사 줄 묶음 가운데 그 자리에서 대본과 다르게 말한 묶음의 줄 번호들. 셋 다 맞아야 한다.
      - 대본 글이 거의 들리지 않았다(SAID_OTHERWISE_HEARD 미만: 조금이라도 들렸으면 인식이 틀린 것).
      - 앞뒤로 찾은 줄 사이에 대본과 맞지 않는 또렷한 인식 글이 그 줄들 글자의 SAID_OTHERWISE_SHARE 이상 있다.
      - 그 사이에 인식 글이 없는 말소리(VAD)가 그 줄들을 말할 시간의 절반도 없다. 있으면 whisper가 그 줄을
        통째로 건너뛴 것이므로 대본 글을 그 말소리에 놓는다. 말소리 구간을 모르면 바꾸지 않는다."""
    if not speech:
        return set()
    timed = [(heard[item[5][0]][1], heard[item[5][-1]][2], item[6]) for index in order for item in per_line[index]
             if item[5]]
    rate = _rate(timed)
    recognized = _merge_spans([(start, end) for _char, start, end in heard], join=0)
    voiced = _merge_spans(speech, join=0)
    missed = [heard_share(per_line[index]) < FOUND for index in order]
    hits = [[position for item in per_line[index] for position in item[5]] for index in order]
    taken = {position for row in hits for position in row}
    replaced, number = set(), 0
    while number < len(order):
        if not missed[number]:
            number += 1
            continue
        stop = number
        while stop < len(order) and missed[stop]:
            stop += 1
        low = max((max(hits[k]) for k in range(number) if hits[k] and not missed[k]), default=-1)
        high = min((min(hits[k]) for k in range(stop, len(order)) if hits[k] and not missed[k]),
                   default=len(probs))
        own = {position for k in range(number, stop) for position in hits[k]}
        clear = sum(1 for position in range(low + 1, high)
                    if (position not in taken or position in own) and probs[position] >= SAID_OTHERWISE_PROB)
        need = sum(item[6] for k in range(number, stop) for item in per_line[order[k]])
        heard_chars = sum(len(hits[k]) for k in range(number, stop))
        # 대본 글이 조금이라도 들렸으면(SAID_OTHERWISE_HEARD 이상) 인식이 틀린 것으로 보고 대본을 지킨다
        if need and heard_chars < need * SAID_OTHERWISE_HEARD and clear >= need * SAID_OTHERWISE_SHARE:
            begin = heard[low][2] if low >= 0 else 0
            end = heard[high][1] if high < len(heard) else max([begin] + [stop_ for _s, stop_ in voiced])
            room = sum(stop_ - start for start, stop_ in _voiced_between(voiced, begin, end, least=0))
            room -= sum(stop_ - start for start, stop_ in _voiced_between(
                _intersect(recognized, voiced), begin, end, least=0))
            if room >= need * rate * 0.5:
                number = stop
                continue
            replaced.update(order[number:stop])
        number = stop
    return replaced


UNSCRIPTED_MIN_MS = 700    # 이보다 짧은 대본 밖 말(맞장구 한 마디·잡음)은 자막으로 만들지 않는다
UNSCRIPTED_MIN_PROB = 0.5  # 묶음 평균 확신도가 이만큼이면 쓴다
UNSCRIPTED_VOICED_PROB = 0.35  # 말소리 구간(VAD) 안이면 이만큼 흐릿해도 쓴다(대본 없이 만든 자막과 같게).
                               # 이보다 흐릿한 낱말 하나는 잡음으로 보고 묶음에 넣지 않는다
UNSCRIPTED_VOICED_SHARE = 0.5


def _unscripted(words, used, placed, speech=(), join=600):
    """대본과 한 글자도 맞지 않은 인식 단어 가운데, 대본 글을 놓은 시간과 겹치지 않는 것(대본에 없는 말).
    가까운 단어끼리 묶고, 너무 짧거나 흐릿한 묶음(잡음·환각)은 뺀다. 확신도는 낱말 하나가 아니라 묶음
    평균으로 본다(배경음·작은 목소리 구간은 낱말마다 확신도가 낮게 나와 말 전체가 사라졌다). 흐릿한 묶음도
    VAD가 말소리로 본 시간 안이면 남긴다: 대본 없이 만든 자막은 이런 말도 보여 준다(검토 목록에 알린다)."""
    taken = _merge_spans([(word.start, word.end) for word in placed], join=0)
    runs, index, cursor = [], 0, 0
    for word in words:
        size = len(_key(word.text))
        hit = any(position in used for position in range(index, index + size))
        index += size
        if not size or hit or not word.text.strip() or word.prob < UNSCRIPTED_VOICED_PROB:
            continue
        while cursor < len(taken) and taken[cursor][1] <= word.start:
            cursor += 1
        if cursor < len(taken) and taken[cursor][0] < word.end:
            continue                                   # 대본 글이 이미 이 시간을 덮는다
        if runs and word.start - runs[-1][-1].end <= join:
            runs[-1].append(word)
        else:
            runs.append([word])
    voiced = _merge_spans(speech or (), join=0)
    keep = []
    for run in runs:
        prob = sum(word.prob for word in run) / len(run)
        span = run[-1].end - run[0].start
        if span < UNSCRIPTED_MIN_MS or prob < UNSCRIPTED_VOICED_PROB:
            continue
        inside = sum(end - start for start, end in _voiced_between(voiced, run[0].start, run[-1].end, least=0))
        if prob >= UNSCRIPTED_MIN_PROB or inside >= span * UNSCRIPTED_VOICED_SHARE:
            keep.append(tuple(run))
    return tuple(keep)


def with_unscripted(placed):
    """대본 낱말과 대본에 없는 말(인식 글)을 시간 순으로 합친다 →
    (단어, 끊을 위치, 언제나 지킬 경계(대본 글 ↔ 인식 글), 대본 밖 묶음의 시간 구간).
    대본 밖 묶음과 대본 줄은 서로 다른 큐에서 시작하고 한 큐로 합치지 않는다."""
    items = [(word.start, 0, index, word) for index, word in enumerate(placed.words)]
    line_start = set(placed.boundaries) | set(placed.line_starts[:1])     # 이어지는 줄은 새 큐를 열지 않는다
    for number, run in enumerate(placed.unscripted):
        items += [(word.start, 1, (number, position), word) for position, word in enumerate(run)]
    items.sort(key=lambda item: (item[0], item[1]))
    words, boundaries, strict, previous_kind = [], [], [], None
    for _start, kind, key, word in items:
        switched = previous_kind is not None and kind != previous_kind
        opens = (kind == 0 and key in line_start) or (kind == 1 and key[1] == 0) or switched
        if words and opens:
            boundaries.append(len(words))
            if switched or kind == 1:
                strict.append(len(words))
        words.append(word)
        previous_kind = kind
    spans = tuple((run[0].start, run[-1].end) for run in placed.unscripted)
    return words, tuple(sorted(set(boundaries))), tuple(sorted(set(strict))), spans


def _merge_spans(spans, join=250):
    """겹치거나 join ms보다 가까운 구간을 합쳐 시간 순으로."""
    out = []
    for start, end in sorted((int(s), int(e)) for s, e in spans if e > s):
        if out and start <= out[-1][1] + join:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [tuple(span) for span in out]


def _intersect(first, second):
    """두 구간 목록(각각 시간 순, 겹침 없음)이 함께 덮는 구간들."""
    out, i, j = [], 0, 0
    while i < len(first) and j < len(second):
        start, end = max(first[i][0], second[j][0]), min(first[i][1], second[j][1])
        if start < end:
            out.append((start, end))
        if first[i][1] < second[j][1]:
            i += 1
        else:
            j += 1
    return out


def _voiced_between(voiced, low, high, least=150):
    """[low, high] 안의 말소리 구간(너무 짧은 조각은 뺀다)."""
    spans = [(max(start, low), min(end, high)) for start, end in voiced if end > low and start < high]
    return [(start, end) for start, end in spans if end - start >= least]


def _along(spans, sizes, offset=0.0, length=None):
    """구간들을 이어 붙인 시간선의 [offset, offset+length]에 낱말을 글자 수대로 놓는다 → [(시작, 끝)]."""
    total = sum(end - start for start, end in spans)
    length = total - offset if length is None else length

    def at(position):
        position = min(max(position, 0.0), total)
        for start, end in spans:
            if position <= end - start:
                return int(start + position)
            position -= end - start
        return int(spans[-1][1])

    out, cursor, weight = [], offset, sum(sizes)
    for size in sizes:
        step = length * size / weight
        start = at(cursor)
        out.append((start, max(at(cursor + step), start + 1)))
        cursor += step
    return out


def _fill(items, rate, voiced=()):
    """시각을 모르는 낱말(인식이 놓쳤거나 틀린 곳)을 앞뒤 맞은 낱말 사이에 놓는다.

    사이에 말소리(VAD·맞지 않은 인식 단어)가 있으면 그 말소리 시간에만 글자 수대로 놓는다. 예전에는
    사이가 길면 앞 낱말 바로 뒤에 몰아 놓아, 긴 무음·음악 뒤에 시작한 줄이 무음 동안 보이고 실제로
    말할 때는 자막이 비었다. 말소리가 놓을 글보다 훨씬 길면(대본에 없는 말이 섞였다) 줄 첫머리는
    다음 맞은 낱말 바로 앞, 그 밖에는 앞 낱말 바로 뒤의 말소리를 쓴다.
    말소리를 모르면 사이에 고르게, 사이가 너무 길면 같은 규칙으로 말하는 속도만큼만 놓는다."""
    index = 0
    previous_end = None
    while index < len(items):
        if items[index][4]:
            start, end = items[index][2]
            if previous_end is not None:
                start = max(start, previous_end)
            items[index][2] = (start, max(end, start + 1))
            previous_end = items[index][2][1]
            index += 1
            continue
        stop = index
        while stop < len(items) and not items[stop][4]:
            stop += 1
        sizes = [items[i][3] for i in range(index, stop)]
        need = sum(sizes) * rate
        following = items[stop][2][0] if stop < len(items) else None
        opens_line = index == 0 or items[index][0] != items[index - 1][0]
        before_next = following is not None and opens_line and items[stop][0] == items[index][0]
        low = previous_end if previous_end is not None else max(0, (following or need) - need * 4)
        high = following if following is not None else low + need * 4
        spans = _voiced_between(voiced, low, high)
        heard = sum(end - start for start, end in spans)
        if spans and heard >= need * 0.25:
            if heard <= need * 3:
                placed = _along(spans, sizes)
            elif before_next or previous_end is None:
                placed = _along(spans, sizes, offset=heard - need, length=need)
            else:
                placed = _along(spans, sizes, offset=0.0, length=need)
        else:
            if previous_end is None:                   # 앞에 맞은 낱말이 없다: 다음 낱말 앞으로
                begin = max(0, (following if following is not None else need) - need)
                room = (following if following is not None else begin + need) - begin
            elif following is None or following - previous_end > need * 3:
                begin, room = (following - need, need) if before_next else (previous_end, need)
            else:
                begin, room = previous_end, max(0, following - previous_end)
            placed = _along([(begin, begin + max(1, room))], sizes)
        for i, span in zip(range(index, stop), placed):
            items[i][2] = span
        previous_end = items[stop - 1][2][1]
        index = stop

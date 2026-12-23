"""음성 인식 검증: 오류 의심 구간 찾기, 다시 인식한 후보 고르기, 발언 누락 찾기.

원칙(원문 보존)
  * 반복·감탄사·말 더듬기·비문은 그 자체로 오류가 아니다. 지우거나 바꾸려면 둘 이상의 근거
    (낮은 확신도, 높은 압축률, 사람이 낼 수 없는 발화 속도, 무음 구간 등)가 겹쳐야 한다.
  * 최초 인식 결과는 바꾸지 않고 보관한다. 다시 인식한 후보는 명확히 나을 때만 채택하고,
    근거가 부족하면 원래 결과를 유지한 채 '확인 필요'로 기록한다.
  * 비슷한 이름은 알려 주기만 하고 하나로 통일하지 않는다(다른 호칭일 수 있다).

외부 의존이 없다(difflib).
"""
from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter
from itertools import accumulate
from dataclasses import dataclass
from difflib import SequenceMatcher

from core.tools import speech, subtitles

from core.tools.speech import COMPRESSION_LIMIT, LOW_PROB, MAX_RATE, compression_ratio, speech_rate, too_slow

MISSING_PROB = 0.7              # 누락 복구 후보의 최소 확신도(실측 후 0.55에서 올림)


@dataclass(frozen=True)
class Evidence:
    prob: float
    compression: float
    rate: float
    loop: bool
    filler: bool
    plausible_rate: bool
    slow: bool = False

    @property
    def signals(self):
        """오류를 뒷받침하는 근거 이름들."""
        found = []
        if self.prob < LOW_PROB:
            found.append('low confidence')
        if self.compression > COMPRESSION_LIMIT:
            found.append('high compression ratio')
        if not self.plausible_rate:
            found.append('implausible speech rate')
        if self.loop:
            found.append('repetition loop')
        if self.filler:
            found.append('typical hallucination')
        if self.slow:
            found.append('long segment with little text')
        return tuple(found)


def evidence(segment):
    norm = speech.normalize(segment.text)
    rate = speech_rate(segment)
    return Evidence(segment.prob, compression_ratio(segment.text), rate,
                    bool(speech.LOOP.search(norm)) and len(norm) >= 6,
                    speech.is_filler(segment.text), rate <= MAX_RATE, too_slow(segment))


# ── 발언 누락 ──
def unrecognized_speech(segments, vad_map, *, min_ms=1000, coverage=0.3):
    """VAD가 말소리라고 판단했는데 인식된 단어가 거의 없는 구간: 발언 누락 후보 [(시작 ms, 끝 ms)].

    실측: 소리 에너지로 찾으면 음량이 작은 화자는 놓치고 음악만 잡아, 다시 인식할 때 음악에서
    문장을 지어냈다. VAD(Silero)는 음악을 말소리로 보지 않으므로 그 판단을 근거로 쓴다.
    전형적인 원인은 다른 언어로 말한 구간을 Whisper가 건너뛰는 것이다(파일 언어로 고정됨)."""
    if not vad_map:
        return []
    # Integral of the number of active words. Preserve overlapping word durations
    # and handle VAD entries in any order, just like the original overlap sum.
    events = []
    for segment in segments:
        for word in segment.words:
            if word.end > word.start:
                events.append((word.start, 1))
                events.append((word.end, -1))
    events.sort()
    times = [at for at, _ in events]
    rates = list(accumulate(delta for _, delta in events))
    areas = list(accumulate(((b-a)*rate for a,b,rate in zip(times,times[1:],rates)), initial=0))

    def area(at):
        i = bisect_left(times, at) - 1
        return areas[i] + (at-times[i])*rates[i] if i >= 0 else 0

    found = []
    for orig_start, orig_end, _vad_start, _vad_end in vad_map or ():
        length = orig_end - orig_start
        if length < min_ms:
            continue
        heard = area(orig_end) - area(orig_start)
        if heard < length * coverage:
            found.append((orig_start, orig_end))
    return found


# ── 다시 인식할 구간 ──
@dataclass(frozen=True)
class Range:
    start: int
    end: int
    reason: str


def merge_ranges(ranges, *, pad=300, join=1000, minimum=1500, limit=24, total=None):
    """가까운 구간을 합치고 앞뒤를 조금 넓힌다. 이유는 앞의 것을 쓴다. 최대 limit개."""
    merged = []
    for item in sorted(ranges, key=lambda value: value.start):
        start = max(0, item.start - pad)
        end = item.end + pad if total is None else min(total, item.end + pad)
        if end - start < minimum:
            middle = (start + end) // 2
            start, end = max(0, middle - minimum // 2), max(minimum, middle + minimum // 2)
        if total is not None and end > total:          # 끝을 넘으면 앞으로 당긴다
            start, end = max(0, start - (end - total)), total
        if merged and start - merged[-1].end <= join:
            last = merged[-1]
            merged[-1] = Range(last.start, max(last.end, end), last.reason)
        else:
            merged.append(Range(start, end, item.reason))
    return merged[:limit]


def suspicious_ranges(segments, *, mismatched=()):
    """근거가 하나라도 있는 구간(다시 인식해 비교할 대상). mismatched: 언어가 다른 구간의 시작 ms."""
    found = []
    mismatched = set(mismatched)
    for segment in segments:
        signals = evidence(segment).signals
        if segment.start in mismatched:
            signals = signals + ('language mismatch',)
        if signals:
            found.append(Range(segment.start, segment.end, signals[0]))
    return found


# ── 후보 고르기 ──
@dataclass(frozen=True)
class Decision:
    range: Range
    original: str
    candidate: str
    accepted: bool
    why: str


def _quality(segments):
    """여러 구간의 대표 근거: 확신도는 글자 수 가중 평균, 나머지는 하나라도 나쁘면 나쁨."""
    if not segments:
        return None
    weights = [max(1, len(speech.normalize(item.text))) for item in segments]
    prob = sum(item.prob * weight for item, weight in zip(segments, weights)) / sum(weights)
    found = [evidence(item) for item in segments]
    return Evidence(prob, max(item.compression for item in found), max(item.rate for item in found),
                    any(item.loop for item in found), any(item.filler for item in found),
                    all(item.plausible_rate for item in found), any(item.slow for item in found))


# 잡음 섞인 짧은 토막에서 whisper가 높은 확신도로 지어내는 인사말. 실제로도 쓰는 말이라 그 자체로 지우지는
# 않지만, 이 말뿐인 후보로 다른 말을 덮지는 않는다.
STOCK_REPLIES = frozenset(speech.normalize(text) for text in (
    '감사합니다', '고맙습니다', '네 감사합니다', 'Thank you', 'Thanks', 'Thank you very much', 'Bye', 'You',
    'ありがとうございました', 'ありがとうございます', '谢谢', '謝謝', '谢谢大家', 'Gracias', 'Merci', 'Danke'))
SHORTER = 0.5                   # 후보 글이 원래 글의 이만큼도 안 되면 말을 잃은 것으로 본다


def choose(range_, original, candidate, *, margin=0.08):
    """원래 구간들과 다시 인식한 후보 중 하나를 고른다. 후보는 근거가 깨끗하고 명확히 나을 때만.
    원래 글이 반복·정형 문구로 부풀려진 것이 아니면, 훨씬 짧은 후보는 말을 놓친 것이므로 쓰지 않는다
    (실측: 잡음 섞인 문장이 확신도 높은 '감사합니다.' 한마디로 바뀌었다)."""
    original_text = ' '.join(item.text for item in original).strip()
    candidate_text = ' '.join(item.text for item in candidate).strip()
    new = _quality(candidate)
    if new is None or not speech.normalize(candidate_text):
        return Decision(range_, original_text, candidate_text, False, 'no candidate text')
    if new.signals:
        return Decision(range_, original_text, candidate_text, False,
                        'candidate also suspicious: ' + ', '.join(new.signals))
    old = _quality(original)
    if old is None:                       # 발언 누락 후보: 깨끗하고 확신도가 높을 때만 넣는다
        accepted = new.prob >= MISSING_PROB
        return Decision(range_, '', candidate_text, accepted,
                        'recovered missing speech' if accepted else 'candidate confidence too low')
    if speech.normalize(candidate_text) == speech.normalize(original_text):
        return Decision(range_, original_text, candidate_text, False, 'same text')
    inflated = old.loop or old.filler or old.compression > COMPRESSION_LIMIT
    if not inflated and speech.text_units(candidate_text) < speech.text_units(original_text) * SHORTER:
        return Decision(range_, original_text, candidate_text, False, 'candidate lost speech')
    if speech.normalize(candidate_text) in STOCK_REPLIES and not inflated:
        return Decision(range_, original_text, candidate_text, False,
                        'candidate also suspicious: typical hallucination')
    broken = bool(old.signals and set(old.signals) - {'low confidence'})
    if broken or new.prob >= old.prob + margin:
        return Decision(range_, original_text, candidate_text, True,
                        'original had ' + ', '.join(old.signals) if broken else 'clearly higher confidence')
    return Decision(range_, original_text, candidate_text, False, 'not clearly better; kept original')


def covered(segments, range_, *, total=None):
    """range_의 오디오가 처음부터 끝까지 담은 구간들: 다시 들은 결과로 바꿔도 되는 구간. 앞뒤 여유분에 조금
    걸친 이웃은 빠진다(다시 들은 오디오에 일부만 있어, 바꾸면 나머지 말이 사라진다).
    total: 오디오 길이. range_가 오디오 끝까지면 끝 시각이 그보다 조금 뒤로 나온 마지막 구간도 담은 것으로 본다."""
    to_end = total is not None and range_.end >= total
    return [item for item in segments if range_.start <= item.start < range_.end
            and (item.end <= range_.end or to_end)]


def within(segments, range_, candidate, *, total=None):
    """후보에서 range_ 안의 말만 남긴다. 그대로 두는 이웃 구간의 시간에 든 단어는 이웃의 말이 여유분에
    섞인 것이므로 뺀다."""
    replaced = {id(item) for item in covered(segments, range_, total=total)}
    beside = [item for item in segments if id(item) not in replaced
              and item.end > range_.start and item.start < range_.end]
    clipped = []
    for item in candidate:
        words = tuple(word for word in item.words if range_.start <= word.start < range_.end
                      and not any(near.start <= (word.start + word.end) / 2 < near.end for near in beside))
        if words:
            clipped.append(speech.Segment(words[0].start, min(words[-1].end, range_.end),
                                          ''.join(word.text for word in words).strip(), words, item.prob))
    return clipped


def replace_range(segments, range_, candidate, *, total=None):
    """range_에 온전히 든 원래 구간(covered)을 후보로 바꾼다. 일부만 걸친 이웃 구간은 그대로 둔다."""
    replaced = {id(item) for item in covered(segments, range_, total=total)}
    kept = [item for item in segments if id(item) not in replaced]
    return sorted(kept + within(segments, range_, candidate, total=total), key=lambda item: item.start)


def insert_range(segments, range_, candidate, *, margin=150):
    """발언 누락 복구: 원래 구간은 그대로 두고, 이미 인식된 단어와 겹치지 않는 후보 단어만 range_ 안에 넣는다.
    (실측: 앞뒤 여유분 때문에 이웃 문장을 '원래 결과'로 잘못 보고 복구를 기각했다.)"""
    taken = [(word.start - margin, word.end + margin) for item in segments for word in item.words]
    added = []
    for item in candidate:
        words = tuple(word for word in item.words if range_.start <= word.start < range_.end
                      and not any(a < word.end and word.start < b for a, b in taken))
        if words:
            added.append(speech.Segment(words[0].start, words[-1].end,
                                        ''.join(word.text for word in words).strip(), words, item.prob))
    return sorted(list(segments) + added, key=lambda item: item.start)


def shift(segments, offset):
    """잘라 낸 오디오로 인식한 구간의 시각을 원래 오디오 기준으로 옮긴다."""
    out = []
    for item in segments:
        words = tuple(speech.Word(word.start + offset, word.end + offset, word.text, word.prob)
                      for word in item.words)
        out.append(speech.Segment(item.start + offset, item.end + offset, item.text, words, item.prob))
    return out


# ── 비슷한 이름 ──
_LATIN_NAME = re.compile(r'(?<![\w\'])([A-Z][a-z]{2,}(?:[-\'][A-Z]?[a-z]+)?)')
_KATAKANA_NAME = re.compile(r'[ァ-ヺー]{3,}')


def similar_names(segments, *, threshold=0.8, limit=20):
    """철자가 비슷한 고유명사 후보 쌍(예: Katherine / Catherine, シュタイン / シュタインズ).
    자동으로 통일하지 않고 확인용으로만 돌려준다. 문장 첫 단어는 고유명사로 보지 않는다."""
    counts = {}
    for item in segments:
        text = item.text.strip()
        for match in _LATIN_NAME.finditer(text):
            before = text[:match.start()].rstrip()
            if not before or before[-1] in '.?!"':
                continue
            counts[match.group(1)] = counts.get(match.group(1), 0) + 1
        for match in _KATAKANA_NAME.finditer(text):
            counts[match.group()] = counts.get(match.group(), 0) + 1
    names = sorted(counts, key=lambda name: (-counts[name], name))[:200]
    pairs = []
    for index, first in enumerate(names):
        for second in names[index + 1:]:
            if first.lower() == second.lower():
                continue
            if SequenceMatcher(None, first.lower(), second.lower()).ratio() >= threshold:
                pairs.append((first, counts[first], second, counts[second]))
    return pairs[:limit]


def _name_counts(texts):
    """글들에서 고유명사 후보와 횟수. 문장 첫 낱말은 고유명사로 보지 않는다."""
    counts = {}
    for text in texts:
        text = text.strip()
        for match in _LATIN_NAME.finditer(text):
            before = text[:match.start()].rstrip()
            if not before or before[-1] in '.?!"':
                continue
            counts[match.group(1)] = counts.get(match.group(1), 0) + 1
        for match in _KATAKANA_NAME.finditer(text):
            counts[match.group()] = counts.get(match.group(), 0) + 1
    return counts


# ── 믿을 만한 표기(용어집·대본)로 인식 돕기 ──
# 용어집의 원어 표기와 대본의 인물 이름·고유명사는 그 영상에서 실제로 쓰는 철자다. 인식 전에는 힌트로
# 주고(whisper --prompt), 인식 뒤에는 철자가 아주 비슷하게 틀린 이름만 그 표기로 맞춘다.
HINT_CHARS = 220            # 힌트 프롬프트 길이(길면 whisper가 힌트 글을 지어내기도 한다)
NAME_MATCH = 0.84           # 이름 교정에 필요한 철자 유사도
_TOKEN = re.compile(r'^(\W*)([\w\'\-]+|[ァ-ヺー]+)(\W*)$', re.UNICODE)


def script_names(lines, labels=()):
    """대본에서 인물 이름·고유명사: 화자 이름표·인물 이름 줄(대문자면 첫 글자만 대문자로)과 문장 속 고유명사."""
    names = []
    for label in labels:
        name = label.strip().rstrip(':：').strip()
        if name:
            names.append(name.title() if name.isupper() else name)
    counts = _name_counts(lines)
    names += sorted(counts, key=lambda name: (-counts[name], name))
    seen, out = set(), []
    for name in names:
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def recognition_hint(terms, limit=HINT_CHARS):
    """whisper 힌트: 표기 목록을 한 줄로(앞의 것부터, limit 글자 안에서)."""
    picked, size = [], 0
    for term in terms:
        term = ' '.join(str(term).split())
        if not term or size + len(term) + 2 > limit:
            continue
        picked.append(term)
        size += len(term) + 2
    return ', '.join(picked) + '.' if picked else ''


# 이름 뒤에 붙는 말. 이름만 비교하고 이 말은 그대로 둔다('김민수가'의 조사, "Johnson's"의 소유격).
_POSSESSIVE = re.compile(r"(?:'s|')$", re.IGNORECASE)
_ATTACHED = re.compile(r'^[가-힣ぁ-ゖ]+$')
_PARTICLES = tuple(sorted(subtitles.KO_PARTICLES, key=len, reverse=True))


def _name_forms(core, exact):
    """낱말 → 비교할 (이름, 뒤에 붙은 말)들. 이미 믿을 만한 표기면 빈 목록(고치지 않는다)."""
    lowered = core.lower()
    if lowered in exact or (lowered.endswith('s') and lowered[:-1] in exact):
        return []                                   # 'Smiths'는 'Smith'의 오타가 아니라 복수형이다
    for size in range(len(core) - 1, 1, -1):
        if lowered[:size] in exact and _ATTACHED.match(core[size:]):
            return []                               # '김민수가' '김민수씨는' 'iPhone이': 표기가 맞고 뒷말이 붙었다
    owner = _POSSESSIVE.search(core)
    if owner:
        name = core[:owner.start()]
        return [] if name.lower() in exact else [(name, owner.group())]
    # 조사로 끝나는 것처럼 보여도 이름의 일부일 수 있다('제주특별자치도'). 둘 다 비교해 더 비슷한 쪽을 쓴다.
    particle = next((item for item in _PARTICLES if core.endswith(item) and len(core) - len(item) >= 3), '')
    return [(core, '')] + ([(core[:-len(particle)], particle)] if particle else [])


def _closest(core, terms):
    """core와 철자가 아주 비슷한 표기 하나와 유사도(Katherine → Catherine). 없으면 (None, 0.0).
    terms: ((표기, 소문자, 글자 수), …). 길이가 2자 넘게 다르거나, 둘 이상이 똑같이 비슷하면 고르지 않는다."""
    best, score, tie = None, 0.0, False
    lowered = core.lower()
    letters = Counter(lowered)
    matcher = SequenceMatcher(None, '', lowered)
    for term, low, counts in terms:
        if term == core or abs(len(term) - len(core)) > 2:
            continue
        # 같은 글자 수로 잰 유사도 상한이 기준에 못 미치면 정밀 비교를 하지 않는다(용어집이 클 때 대부분)
        shared = sum(min(count, letters[char]) for char, count in counts.items())
        if 2.0 * shared < NAME_MATCH * (len(low) + len(lowered)):
            continue
        matcher.set_seq1(low)
        ratio = matcher.ratio()
        if ratio > score + 1e-9:
            best, score, tie = term, ratio, False
        elif abs(ratio - score) <= 1e-9:
            tie = True
    return (best, score) if best is not None and score >= NAME_MATCH and not tie else (None, 0.0)


def correct_names(segments, terms):
    """인식한 이름 가운데 믿을 만한 표기와 철자가 아주 비슷하게 다른 것만 그 표기로 바꾼다(단어 시각 그대로).
    한 낱말짜리 표기(라틴 문자 4자 이상·가타카나 3자 이상)만 쓴다. 이름에 붙은 조사·소유격은
    지킨다. → (구간들, ((시작 ms, 전, 후), …))."""
    single = [term for term in dict.fromkeys(terms) if _TOKEN.match(term)
              and (len(term) >= 4 if term[0].isascii() else len(term) >= 3)]
    if not single:
        return list(segments), ()
    exact = {term.lower() for term in single}
    known = tuple((term, term.lower(), Counter(term.lower())) for term in single)
    answers = {}                        # 같은 낱말은 한 번만 비교한다

    def corrected(core):
        if core not in answers:
            best, answers[core] = 0.0, None
            for name, rest in _name_forms(core, exact):
                term, score = _closest(name, known)
                if term and score > best:
                    best, answers[core] = score, term + rest
        return answers[core]
    out, changes = [], []
    for segment in segments:
        words, changed = [], False
        for word in segment.words:
            match = _TOKEN.match(word.text.strip())
            core = match.group(2) if match else ''
            term = corrected(core) if core and (core[:1].isupper() or not core[:1].isascii()) else None
            if term:
                lead = word.text[:len(word.text) - len(word.text.lstrip())]
                words.append(speech.Word(word.start, word.end, lead + match.group(1) + term + match.group(3),
                                         word.prob))
                changes.append((word.start, core, term))
                changed = True
            else:
                words.append(word)
        out.append(speech.Segment(segment.start, segment.end, ''.join(w.text for w in words).strip(),
                                  tuple(words), segment.prob) if changed else segment)
    return out, tuple(changes)


def retext(segment, text):
    """구간 글을 text로 바꾸면서 단어 시각을 지킨다: 그대로인 글자는 원래 단어에, 바뀐 글자는 그 자리 단어에
    붙인다(덧붙인 글은 앞 단어에). 단어 안에 공백이 생기면 그 단어의 시간을 글자 수대로 나눈다."""
    words = segment.words
    old = ''.join(word.text for word in words)
    if not words or not text.strip():
        return segment
    new = old[:len(old) - len(old.lstrip())] + text.strip()
    owner = [index for index, word in enumerate(words) for _char in word.text]
    parts, ends, last = [''] * len(words), [word.end for word in words], 0
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == 'equal':
            for step in range(i2 - i1):
                last = owner[i1 + step]
                parts[last] += new[j1 + step]
        elif tag == 'replace':
            last = owner[i1]
            parts[last] += new[j1:j2]
            ends[last] = max(ends[last], words[owner[i2 - 1]].end)
        elif tag == 'insert':
            parts[last] += new[j1:j2]
    out = []
    for index, word in enumerate(words):
        if not parts[index].strip():
            continue
        if out and not any(char.isalnum() for char in parts[index]):
            last_word = out[-1]                          # 문장부호만 남은 단어는 앞 단어에 붙인다
            out[-1] = speech.Word(last_word.start, last_word.end, last_word.text + parts[index].strip(),
                                  last_word.prob)
            continue
        pieces = re.findall(r'\s*\S+', parts[index]) if ' ' in parts[index].strip() else [parts[index]]
        start, end = word.start, max(ends[index], word.start + 1)
        total = sum(len(piece.strip()) for piece in pieces) or 1
        cursor = start
        for piece in pieces:
            length = (end - start) * len(piece.strip()) // total
            out.append(speech.Word(cursor, max(cursor + max(1, length), cursor + 1), piece, word.prob))
            cursor += max(1, length)
    for index in range(len(out) - 1):                     # 넓힌 단어가 다음 단어와 겹치지 않게
        if out[index].end > out[index + 1].start:
            out[index] = speech.Word(out[index].start, max(out[index].start + 1, out[index + 1].start),
                                     out[index].text, out[index].prob)
    return speech.Segment(out[0].start, max(word.end for word in out), new.strip(), tuple(out), segment.prob)

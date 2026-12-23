"""자막 만들기: 영상·음성 → (음성 인식) → 자막 문법에 맞는 SRT·WebVTT → (선택) 번역 자막.

흐름
  1. ffmpeg로 첫 오디오 트랙을 16kHz 모노 WAV로 뽑는다(영상이 아니고 ffmpeg가 없으면 원본 사본).
  2. whisper.cpp로 인식한다(GPU 빌드 → 실패 시 CPU). 결과는 개인 작업 폴더에 보관해, 번역만
     다시 하거나 형식만 바꿀 때 다시 인식하지 않는다.
  3. 반복·환각·소리 표기를 정리하고, 단어 시각으로 큐를 만든다(core.tools.subtitles 규칙).
  4. 원본 옆에 원본과 같은 이름 '이름.srt'로 쓴다(재생기가 자동으로 불러온다). 원본과 기존 파일은
     덮어쓰지 않는다. 여러 파일·폴더는 옆에 자막이 이미 있는 파일을 건너뛴다.
  5. 번역을 함께 고르면, 큐마다 한 줄로 합친 사본을 기존 번역 도구(TranslationService)로 번역한 뒤
     번역 언어의 줄 길이 규칙으로 다시 나눠 '이름.<번역 언어>.srt'로 쓴다(원어 자막과 이름이 겹치지 않게).

모델·엔진 설치와 삭제는 공용 모델 저장소와 같은 규칙으로 LocalAI 관리자만 할 수 있다.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
import hashlib
from itertools import accumulate
import json
import os
import re
import shutil
import threading
import time
import wave
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from core.tools import asr_review, restoration, script_align, speech, subtitle_sync, subtitles
from core.tools.translation import read_source
from integrations.speech.engine import EngineMissing, PartialTranscription, SpeechEngine
from services.tools.languages import LANGUAGES, detect_language
from services.tools.translation import (folder_output, language_suffix, mapped_dir, natural_key, parse_glossary,
                                       set_aside, unique_path)

AUTO = ('auto', '자동 감지', '')
CACHE_DAYS = 14
CACHE_ENTRIES = 30
MAX_FILES = 500


@dataclass(frozen=True)
class Options:
    model: str
    language: str = 'auto'          # 화면 언어 이름(한국어·日本語 …) 또는 'auto'
    formats: tuple = ('srt',)
    quality: str = 'best'
    vad: bool = True
    keep_sounds: bool = False
    prompt: str = ''
    max_chars: int | None = None
    max_lines: int | None = None
    gpu: bool = True
    sensitive_vad: bool = False     # 작은 목소리 우선(누락 줄이기). 깨끗한 녹음은 오히려 나빠질 수 있다.
    script: str = ''                # 대본 파일(선택). 주면 자막 글은 대본 그대로, 시각만 인식에서 가져온다.
    auto_review: bool = True        # 만든 뒤 바로 검수(조각 합치기·어색한 끊김·줄 나눔·겹침)하고 번역한다
    # 용어집('원문 = 번역' 줄). 원문 표기를 인식 힌트·이름 교정·AI 원문 복원의 근거로 쓴다.
    glossary: str = ''
    # AI 원문 복원에 쓸 Ollama 모델. 비우면 하지 않는다. 대본이나 용어집이 있을 때만 묻는다(근거 없는
    # 추측 교정은 평가에서 지어낸 교정이 나왔다).
    restore_model: str = ''


@dataclass(frozen=True)
class Translate:
    target: str                     # 화면 언어 이름
    model: str                      # Ollama 모델
    style: str = 'natural'          # 정보 생략 없이(줄 길이는 자막 규칙이 다시 나눈다)
    glossary: str = ''
    precise: bool = False
    keep_failed: bool = True
    # True: 번역 자막을 원본 이름(영상.srt)으로, 원어 자막은 영상.<원어>.srt로(재생기가 번역 자막을 바로 불러옴).
    # False: 원어 자막이 영상.srt, 번역 자막은 영상.<번역 언어>.srt.
    main_name: bool = True
    # True: 영상·음성 파일 이름을 번역 이름으로 바꾸고 자막도 그 이름을 쓴다(이미 번역 언어인 이름은 그대로).
    translate_name: bool = False
    # True: 번역을 시작하기 전에 용어를 추론 모드로 검토해 고친 뒤 번역한다([번역 후 AI 용어 검토 자동 진행]).
    pre_review: bool = False


@dataclass(frozen=True)
class Result:
    source: Path
    outputs: tuple
    language: str                   # Whisper 언어 코드(ko, ja …)
    language_label: str
    cues: tuple
    text: str
    review: tuple = ()              # ((큐 번호, 이유), …)
    removed: tuple = ()             # ((시작 ms, 글, 이유), …)
    build: str = ''
    seconds: float = 0.0
    duration_ms: int | None = None
    reused: bool = False            # 보관한 인식 결과를 다시 썼는지
    decisions: tuple = ()           # 다시 인식한 구간의 판단 기록(asr_review.Decision)
    names: tuple = ()               # 비슷한 이름 후보 ((이름, 횟수, 이름, 횟수), …) — 통일하지 않음
    review_note: str = ''
    translated: object = None       # services.tools.translation.Result
    translated_outputs: tuple = ()
    translated_text: str = ''
    translation_skipped: str = ''
    translation_error: str = ''     # 번역만 실패(원어 자막은 만들었음). 다시 실행하면 번역만 다시 한다.
    script: str = ''                # 글을 가져온 대본 파일(없으면 인식한 글)
    script_missed: tuple = ()       # 음성에서 찾지 못해 시각을 추정한 대본 줄 번호(대본 기준, 1부터)
    script_asides: tuple = ()       # 음성에 없어 자막에서 뺀 장면 제목·인물 이름 줄의 글
    script_labels: int = 0          # 음성에 없어 자막에서 뺀 화자 이름표('BOB: ') 수
    names_fixed: tuple = ()         # 용어집·대본 표기로 맞춘 이름 ((시작 ms, 전, 후), …)
    restored: tuple = ()            # AI 원문 복원으로 고친 곳 ((시작 ms, 전, 후, 유형), …)
    restore_flags: tuple = ()       # AI가 확인을 권한 곳(고치지 않음) ((시작 ms, 전, 후, 판정), …)
    restore_note: str = ''          # AI 원문 복원을 하지 못한 이유
    set_aside: tuple = ()           # 대본 자막에 이름을 내주고 '이름.<언어>.확장자'로 보관한 기존 자막
    renamed_from: Path | None = None    # 이름을 번역한 사본을 만들었으면 원본 경로(source가 사본, 원본은 그대로)
    untranslated: tuple = ()        # 번역 자막에서 원문으로 남은 큐 ((큐 번호, 시작 ms, 원문), …)
    relistened: tuple = ()          # 대본 줄을 못 찾아 다시 들은 구간 ((시작, 끝, 반영 여부), …)
    unscripted: tuple = ()          # 대본에 없는 말을 인식 글로 채운 구간 ((시작, 끝), …)
    fixes: tuple = ()               # 자동 검수로 고친 곳(subtitle_sync.Fix, 번호는 고치기 전 큐 번호)
    sync: object = None             # 기존 자막을 다시 맞춘 결과(subtitle_sync.Sync)


@dataclass(frozen=True)
class SyncResult:
    """기존 자막 다시 맞추기·검수 결과."""
    subtitle: Path                  # 고친 자막(원래 이름)
    kept: Path | None               # 고치기 전 자막을 보관한 곳(이름.og.srt)
    media: Path | None
    cues: tuple
    text: str
    sync: object = None             # core.tools.subtitle_sync.Sync(다시 맞추지 않았으면 None)
    fixes: tuple = ()               # (subtitle_sync.Fix, …)
    language: str = ''              # 자막 글의 언어 이름(영어 이름, 모르면 '')
    same_language: bool = False     # 자막이 음성과 같은 언어(글자까지 맞춤)
    changed: bool = True


@dataclass(frozen=True)
class Batch:
    results: tuple = ()             # ((파일, Result), …)
    failed: tuple = ()              # ((파일, 오류), …)
    skipped: tuple = ()             # ((파일, 이미 있는 자막), …) — 다시 인식하지 않음
    unmatched: tuple = ()           # 대본 폴더에 같은 이름의 대본이 없어 건너뛴 파일
    output: Path | None = None      # 결과 폴더('폴더명.ko')에 만들었으면 그 폴더


def language_label(code, text=''):
    """Whisper 언어 코드 → 화면 언어 이름. 중국어는 글자로 간체·번체를 가른다. 없으면 코드."""
    code = speech.whisper_code(code)
    if code == 'zh':
        name = detect_language(text) if text else ''
        return '繁體中文' if name == 'Traditional Chinese' else '简体中文'
    found = next((item for item in LANGUAGES if item.code.split('-')[0] == code), None)
    return found.label if found else code


def language_code(label):
    """화면 언어 이름 → 파일 접미사·규칙 코드(zh-Hant 등). 자동 감지면 'auto'."""
    if label in AUTO:
        return 'auto'
    found = next((item for item in LANGUAGES if item.label == label or item.name == label), None)
    if found is None:
        raise ValueError('Unsupported language: ' + str(label))
    return found.code


def numbered(path):
    """이미 있으면 '이름 (2).srt'처럼 번호를 붙인 새 경로."""
    path = Path(path)
    candidate, number = path, 2
    while candidate.exists() and number < 1000:
        candidate = path.with_name('%s (%d)%s' % (path.stem, number, path.suffix))
        number += 1
    return candidate


# 재생기가 영상과 함께 불러오는 자막 확장자(이미 자막이 있는지 볼 때)
SUBTITLE_SUFFIXES = ('.srt', '.vtt', '.ass', '.ssa', '.sub', '.smi')


def subtitle_name(media, fmt, folder=None, code=None):
    """번호를 붙이기 전 자막 이름: '영상.srt' 또는 '영상.<code>.srt'(원본 옆이나 folder 안)."""
    media = Path(media)
    name = media.stem + ('.' + code if code else '') + subtitles.FORMATS[fmt][0]
    return (Path(folder) / name) if folder is not None else media.with_name(name)


def original_path(media, fmt, folder=None):
    """원어 자막: 원본과 같은 이름(영상.mp4 → 영상.srt). 재생기가 자동으로 불러온다."""
    return numbered(subtitle_name(media, fmt, folder))


def claim(path):
    """대본으로 만든 자막이 이 이름을 쓴다. 이미 있는 자막은 파일 번역의 '원본 이름으로 저장'과 같은
    규칙으로 '이름.<그 자막의 언어>.확장자'(모르면 .og)로 이름을 바꿔 보관한다. 보관한 경로(없으면 None)."""
    path = Path(path)
    if not path.exists():
        return None
    return set_aside(path, language_suffix(subtitle_language(path)))


def subtitle_language(path):
    """자막 파일 글의 언어(영어 이름). 읽지 못하거나 알 수 없으면 ''."""
    try:
        text = Path(path).read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return ''
    return detect_language(' '.join(cue.text for cue in subtitles.parse(text)) or text) or ''


WARM_BATCH = 8                                     # 여러 파일 인식: whisper 한 번에 이만큼
EXTRACT_WORKERS = 3                                # 오디오 추출(ffmpeg)을 동시에 이만큼
RELISTEN_LIMIT = {'best': 24, 'balanced': 12}      # 대본 줄을 못 찾아 다시 들을 구간 수(품질별)
RELISTEN_ACCEPT = 0.5                              # 다시 들은 글이 못 찾은 줄을 이만큼 담아야 반영
RELISTEN_PROMPT_CHARS = 400                        # 힌트로 넘길 대본 글 길이(whisper 프롬프트 한도 안)


def _cut(source, params, item, path):
    """WAV에서 item 구간만 잘라 새 파일로."""
    first = min(params.nframes, item.start * params.framerate // 1000)
    source.setpos(first)
    piece = source.readframes(max(0, item.end * params.framerate // 1000 - first))
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(params.nchannels)
        handle.setsampwidth(2)
        handle.setframerate(params.framerate)
        handle.writeframes(piece)
    return path


def _closeness(lines, segments):
    """대본 줄들의 글자 가운데 인식 구간 글에서 순서대로 찾은 비율(0~1). 구간에 이웃 줄의 글이 함께
    들어 있어도 찾으려는 줄을 얼마나 들었는지만 본다."""
    from difflib import SequenceMatcher
    want = ''.join(char for line in lines for char in script_align._key(line))
    got = ''.join(char for segment in segments for char in script_align._key(segment.text))
    if not want or not got:
        return 0.0
    blocks = SequenceMatcher(None, want, got, autojunk=False).get_matching_blocks()
    return sum(block.size for block in blocks if block.size >= 3) / len(want)


def relisten_batches(ranges, wanted, limit=None):
    """다시 들을 구간을 힌트(그 구간의 못 찾은 대본 줄)가 한 프롬프트(limit 글자)에 드는 만큼 묶는다.
    → [[(구간, 줄들), …], …]. 묶음마다 whisper를 한 번 띄운다(모델을 구간마다 다시 올리지 않게)."""
    limit = limit or RELISTEN_PROMPT_CHARS
    batches, current, size = [], [], 0
    for item in ranges:
        lines = [text for range_, text in wanted if range_.end > item.start and range_.start < item.end]
        hint = len(' '.join(lines)) + 1
        if current and size + hint > limit:
            batches.append(current)
            current, size = [], 0
        current.append((item, lines))
        size += hint
    if current:
        batches.append(current)
    return batches


def _relistened_better(item, lines, answer, rules, segments):
    """다시 들은 결과가 그 구간을 바꿀 만한가 → 바꿀 인식 구간들(구간 시간으로 옮김) 또는 None.
    다시 들은 글이 못 찾은 줄을 절반 이상 담고, 원래 인식보다 분명히 가까울 때만 바꾼다
    (우연히 겹친 몇 글자로 이웃 구간까지 바꾸지 않게)."""
    if isinstance(answer, Exception) or answer is None:
        return None
    _, candidate = speech.parse_result(answer.data, spaced=rules.spaced)
    candidate = asr_review.shift(candidate, item.start)
    original = [segment for segment in segments if segment.end > item.start and segment.start < item.end]
    score = _closeness(lines, candidate)
    return candidate if score >= RELISTEN_ACCEPT and score > _closeness(lines, original) + 0.15 else None


def _whole_segments(ranges, segments):
    """다시 들을 구간이 인식 구간의 중간을 자르지 않게 걸친 구간 전체로 넓힌다(바꿀 때 구간 밖 낱말을
    잃지 않게). 넓혀서 겹치면 합친다."""
    out = []
    for item in ranges:
        start, end = item.start, item.end
        for segment in segments:
            if segment.end > start and segment.start < end:
                start, end = min(start, segment.start), max(end, segment.end)
        if out and start <= out[-1].end:
            out[-1] = asr_review.Range(out[-1].start, max(out[-1].end, end), out[-1].reason)
        else:
            out.append(asr_review.Range(start, end, item.reason))
    return out


SCRIPT_SUFFIXES = ('.txt', '.md', '.srt', '.vtt')     # 같은 이름이 여럿이면 이 순서로 고른다


def match_scripts(media, script_folder, media_root=None):
    """대본 폴더에서 영상·음성마다 같은 이름의 대본을 찾는다 {영상: 대본 또는 None}.
    media_root 기준 상대 경로가 같은 대본(장1/영상 ↔ 장1/영상.txt)을 먼저, 없으면 이름만 같은 대본이
    폴더 전체에 하나뿐일 때 그것을 쓴다(같은 이름이 여러 곳에 있으면 어느 것인지 모르므로 쓰지 않는다)."""
    folder = Path(script_folder)
    by_path, by_stem = {}, {}
    rank = {suffix: index for index, suffix in enumerate(SCRIPT_SUFFIXES)}
    for root, dirs, names in os.walk(folder):
        here = Path(root)
        dirs[:] = sorted(name for name in dirs if not name.startswith('.'))
        for name in sorted(names):
            path = here / name
            if name.startswith('.') or path.suffix.lower() not in rank or not path.is_file():
                continue
            key = str(path.relative_to(folder).with_suffix('')).casefold()
            if key not in by_path or rank[path.suffix.lower()] < rank[by_path[key].suffix.lower()]:
                by_path[key] = path
    for key, path in by_path.items():
        by_stem.setdefault(Path(key).name, []).append(path)
    found = {}
    for item in media:
        item = Path(item)
        relative = None
        if media_root is not None:
            try:
                relative = str(item.relative_to(media_root).with_suffix('')).casefold()
            except ValueError:
                relative = None
        same = by_stem.get(item.stem.casefold(), [])
        script = by_path.get(relative) if relative in by_path else (same[0] if len(same) == 1 else None)
        # 대본과 영상이 한 폴더에 있으면 영상 옆 '영상.srt'는 그 영상의 기존 자막이지 대본이 아니다.
        if script is not None and script.parent == item.parent and script.suffix.lower() in ('.srt', '.vtt'):
            script = None
        found[item] = script
    return found


def kept_cues(source_srt, kept_lines):
    """번역 도구가 원문으로 남긴 줄 번호(자막 파일의 줄) → ((큐 번호, 시작 ms, 원문), …).
    번역 도구는 파일 줄 번호로 알려 주므로, 사람이 찾을 수 있게 자막 번호와 시각으로 바꾼다."""
    kept = set(kept_lines or ())
    if not kept:
        return ()
    found, number, start = [], 0, 0
    for line_number, line in enumerate(Path(source_srt).read_text(encoding='utf-8-sig').splitlines(), 1):
        match = subtitles._CUE_TIME.match(line)
        if match:
            number += 1
            start = subtitles._ms(*match.groups()[:4])
        elif line_number in kept and line.strip() and number:
            found.append((number, start, line.strip()))
    return tuple(found)


REVIEW_CACHE = 2             # 재확인 규칙이 바뀌면 올린다(옛 규칙으로 만든 보관본을 다시 쓰지 않게)


def _review_cache(options):
    """재확인 결과 보관 파일 이름(작업 폴더 안)."""
    return 'review-%d-%s.json' % (REVIEW_CACHE, options.quality)


def _code_rules(data, options):
    """인식 결과와 옵션 → (자막 언어 코드, 자막 규칙). 고른 언어가 있으면 그것, 없으면 감지한 언어."""
    detected = speech.whisper_code(str(((data.get('result') or {}).get('language')) or ''))
    chosen = language_code(options.language)
    code = chosen if chosen != 'auto' else (detected if detected not in ('', 'auto') else 'und')
    return code, subtitles.rules_for(code, max_chars=options.max_chars, max_lines=options.max_lines)


def _base_stem(subtitle):
    """자막 이름에서 언어 표시를 뗀 이름: '영상.ja.srt' → '영상', '영상.srt' → '영상', '영상.og.srt' → '영상'."""
    stem = Path(subtitle).stem
    head, _, tail = stem.rpartition('.')
    known = {item.code.lower() for item in LANGUAGES} | {item.code.split('-')[0].lower() for item in LANGUAGES}
    if head and (tail.lower() in known or tail.lower() in ('og', 'und', 'zh-hant')):
        return head
    return stem


def media_for_subtitle(subtitle):
    """자막과 이름이 같은 영상·음성(영상.srt·영상.ko.srt ↔ 영상.mp4). 없거나 여럿이면 None."""
    subtitle = Path(subtitle)
    stems = {subtitle.stem, _base_stem(subtitle)}
    folder = subtitle.parent
    found = [path for path in folder.iterdir()
             if path.is_file() and path.suffix.lower() in speech.MEDIA and path.stem in stems] \
        if folder.is_dir() else []
    return found[0] if len(found) == 1 else None


def scan_subtitles(folder, exclude=None):
    """폴더(하위 포함)의 자막 파일. 숨김 항목·보관본('.og')·결과 폴더는 빼고 사람이 읽는 순서로."""
    folder = Path(folder)
    found = []
    for root, dirs, names in os.walk(folder):
        here = Path(root)
        dirs[:] = sorted(name for name in dirs if not name.startswith('.')
                         and not (exclude is not None and (here / name).resolve() == Path(exclude).resolve()))
        for name in names:
            path = here / name
            if name.startswith('.') or path.suffix.lower() not in ('.srt', '.vtt') or path.stem.endswith('.og'):
                continue
            found.append(path)
        if len(found) > MAX_FILES:
            raise ValueError('Too many subtitle files in the folder (maximum %d)' % MAX_FILES)
    return sorted(found, key=lambda path: natural_key(path.relative_to(folder)))


def place_copy(source, target):
    """원본을 target에 복사한다(임시 이름으로 다 쓴 뒤 옮겨, 중간에 멈춰도 반쯤 쓴 파일이 남지 않게).
    target이 이미 있으면 그대로 둔다."""
    source, target = Path(source), Path(target)
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name('.%s.%d.part' % (target.name, os.getpid()))
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _write_claimed(path, text, aside):
    """claim한 이름에 새로 쓴다. 쓰지 못하면 보관한 자막을 제 이름으로 되돌린다."""
    kept = claim(path)
    try:
        written = _write_new(path, text)
    except OSError:
        if kept is not None and not Path(path).exists():
            os.replace(kept, path)
        raise
    if kept is not None:
        aside.append(kept)
    return written


def existing_subtitles(media):
    """원본 옆에 이미 있는 자막: 영상.srt, 영상.ko.srt, 영상.en.vtt, 영상.ass 등."""
    media = Path(media)
    found = []
    for path in media.parent.glob(glob_escape(media.stem) + '*'):
        if path.suffix.lower() not in SUBTITLE_SUFFIXES or not path.is_file():
            continue
        middle = path.name[len(media.stem):-len(path.suffix)]
        if middle == '' or (middle.startswith('.') and 0 < len(middle) <= 12 and ' ' not in middle):
            found.append(path)
    return sorted(found)


def glob_escape(text):
    return ''.join('[%s]' % char if char in '[]*?' else char for char in text)


def output_path(media, code, fmt, folder=None):
    """원본 옆(또는 folder 안)의 '이름.<언어>.srt'. 이미 있으면 번호를 붙인다."""
    media = Path(media)
    return numbered(subtitle_name(media, fmt, folder, code))


def _format_of(path):
    return next(fmt for fmt, (suffix, _) in subtitles.FORMATS.items() if Path(path).suffix.lower() == suffix)


def language_label_from(answer):
    """번역 결과(Result)에 기록된 번역 언어의 화면 이름."""
    return answer.revision['target'] if getattr(answer, 'revision', None) else '한국어'


def scan(folder):
    """폴더(하위 포함)의 영상·음성 파일. 숨김 항목·바로가기는 건너뛰고 사람이 읽는 순서로."""
    folder = Path(folder)
    found = []
    for root, dirs, names in os.walk(folder):
        here = Path(root)
        dirs[:] = sorted(name for name in dirs if not name.startswith('.') and not (here / name).is_symlink())
        for name in names:
            path = here / name
            if not name.startswith('.') and not path.is_symlink() and path.suffix.lower() in speech.MEDIA:
                found.append(path)
        if len(found) > MAX_FILES:
            raise ValueError('Too many media files in the folder (maximum %d)' % MAX_FILES)
    return sorted(found, key=lambda path: natural_key(path.relative_to(folder)))


def _write_new(path, text):
    """새 파일로만 쓴다(같은 이름이 생겼으면 실패). 반쯤 쓴 파일이 남지 않게 임시 이름 → 이동."""
    path = Path(path)
    temporary = path.with_name('.%s.%d.tmp' % (path.name, os.getpid()))
    temporary.write_text(text, encoding='utf-8-sig', newline='')
    try:
        if path.exists():
            raise FileExistsError('Subtitle file already exists: ' + str(path))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _language_name(code):
    """'ko' → 'Korean'(번역 도구의 언어 이름). 모르면 ''."""
    base = str(code or '').split('-')[0]
    found = next((item for item in LANGUAGES if item.code == code), None) or \
        next((item for item in LANGUAGES if item.code.split('-')[0] == base), None)
    return found.name if found else ''


_HANGUL = re.compile(r'[\uac00-\ud7a3]')
_KANA = re.compile(r'[\u3040-\u30ff]')
_HAN = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')


def fits_language(term, code):
    """용어집 원문 표기가 이 언어의 음성에 나올 법한 글자인가. 모르는 언어('auto')면 쓰지 않는다.
    라틴 문자 이름은 어느 언어에서나 나올 수 있다(한국어 방송의 'iPhone'). 한글·가나·한자는 그 언어만."""
    base = str(code or '').split('-')[0]
    if not base or base == 'auto':
        return False
    if _HANGUL.search(term):
        return base == 'ko'
    if _KANA.search(term):
        return base == 'ja'
    if _HAN.search(term):
        return base in ('zh', 'ja', 'yue')
    return any(char.isalpha() for char in term)


def trusted_terms(glossary_text, script):
    """(용어집 원문 표기들, 대본의 인물 이름·고유명사들). 둘 다 그 영상에서 실제로 쓰는 철자다."""
    try:
        glossary = list(parse_glossary(glossary_text)) if glossary_text else []
    except ValueError:
        glossary = []
    characters = []
    if script is not None:
        parsed = script_align.parse_script(script)
        characters = asr_review.script_names([line.text for line in parsed if not line.aside],
                                             [line.speaker for line in parsed if line.speaker])
    return glossary, characters


def _recognition_options(options, glossary, characters):
    code = language_code(options.language)
    hint = asr_review.recognition_hint(characters + [term for term in glossary if fits_language(term, code)])
    return replace(options, prompt=(options.prompt + ' ' + hint).strip()) if hint else options


def _overlapping(segments, runs):
    """대본에 없는 말 묶음(단어들)과 시간이 겹치는 인식 구간 번호."""
    spans = sorted((run[0].start, run[-1].end) for run in runs if run)
    starts = [a for a, _ in spans]
    ends = list(accumulate((b for _, b in spans), max))
    return [index for index, segment in enumerate(segments)
            if (pos := bisect_left(starts, segment.end)) and segment.start < ends[pos-1]]


RESTORE_BATCH = 20          # AI 원문 복원 한 요청의 최대 구간 수(앞뒤 문맥이 되도록 이어진 구간끼리)
RESTORE_CHARS = 900         # 한 요청의 구간 글 길이 상한. 짧은 구간이 많으면 한 요청에 더 담아 요청 수를 줄인다
RESTORE_SCRIPT_MS = 20000   # 대본에 없는 말 앞뒤로 근거로 보여 줄 대본 줄의 시간 범위
RESTORE_SCRIPT_LINES = 10


def _grounded(finding):
    """근거 없이 '확정'한 교정은 보류로 낮춘다: 자막은 사람이 말한 그대로가 기본이다. 모의 검증에서 작은
    모델이 구어 '그쵸'를 근거 없이(evidence 'none') '그렇죠'로 고쳤다. 근거는 용어집·대본·요약·다른 구간."""
    if finding.verdict == 'confirmed' and finding.evidence.strip().lower() in ('', 'none', 'reading'):
        return replace(finding, verdict='hold')
    return finding


def restoration_requests(segments, targets, *, glossary=(), characters=(), placed=None):
    """AI 원문 복원 요청들과 요청마다의 {구간 ID: 구간 번호}. 이어진 구간끼리 묶어 앞뒤 문맥을 함께 보인다.
    대본이 있으면(placed) 그 구간 근처 대본 줄을 'script' 근거로 붙인다."""
    groups, current, size, previous = [], [], 0, None
    for index in targets:
        text = segments[index].text
        follows, previous = previous is not None and index == previous + 1, index
        if not any(char.isalpha() for char in text):
            continue                  # 글자가 없는 구간(숫자·♪)은 고칠 말이 없다(이어진 흐름은 끊지 않는다)
        if current and (not follows or len(current) >= RESTORE_BATCH or size + len(text) > RESTORE_CHARS):
            groups.append(current)
            current, size = [], 0
        current.append(index)
        size += len(text)
    if current:
        groups.append(current)
    starts = []
    if placed is not None:
        starts = [(placed.words[start].start, line) for start, line in zip(placed.line_starts, placed.lines)]
    times = [start for start,_ in starts]
    ordered = all(a<=b for a,b in zip(times,times[1:]))
    requests = []
    for group in groups:
        ids = {'s%d' % index: index for index in group}
        shown = {'segments': [{'id': key, 'text': segments[index].text} for key, index in ids.items()]}
        if glossary:
            shown['glossary'] = [{'term': term} for term in list(glossary)[:80]]
        if characters:
            shown['characters'] = list(characters)[:40]
        if starts:
            low = segments[group[0]].start - RESTORE_SCRIPT_MS
            high = segments[group[-1]].end + RESTORE_SCRIPT_MS
            if ordered:
                first = bisect_left(times,low)
                near = [line for start,line in starts[first:first+RESTORE_SCRIPT_LINES] if start<=high]
            else:
                near = [line for start,line in starts if low<=start<=high][:RESTORE_SCRIPT_LINES]
            if near:
                shown['script'] = near
        requests.append((shown, ids))
    return requests


def _segment_dict(segment):
    return {'start': segment.start, 'end': segment.end, 'text': segment.text, 'prob': segment.prob,
            'words': [[word.start, word.end, word.text, word.prob] for word in segment.words]}


def _segments_from(items):
    return [speech.Segment(int(item['start']), int(item['end']), str(item['text']),
                           tuple(speech.Word(int(a), int(b), str(t), float(p)) for a, b, t, p in item['words']),
                           float(item['prob'])) for item in items]


def _decision_dict(decision):
    return {'start': decision.range.start, 'end': decision.range.end, 'reason': decision.range.reason,
            'original': decision.original, 'candidate': decision.candidate,
            'accepted': decision.accepted, 'why': decision.why}


def _decision_from(item):
    return asr_review.Decision(asr_review.Range(int(item['start']), int(item['end']), str(item['reason'])),
                               str(item['original']), str(item['candidate']), bool(item['accepted']),
                               str(item['why']))


class SubtitleService:
    def __init__(self, translator, *, work_dir, store_dir, engine=None, access=None):
        self.translator = translator
        self.engine = engine or SpeechEngine()
        self.work_dir = Path(work_dir)
        self.store_dir = Path(store_dir)
        self._access = access
        self._abort = threading.Event()
        self._pending_work = set()

    # ── 상태·관리 ──
    def status(self):
        return self.engine.status(verify_runtime=True)

    def management(self, refresh=False):
        """{'allowed', 'admin', 'reason'}: 엔진·모델 설치/삭제 권한(공용 모델 저장소와 같은 규칙)."""
        if self._access is not None:
            return dict(self._access(refresh))
        from integrations import model_access
        return model_access.management_access(self.store_dir, refresh=refresh)

    def _require_management(self):
        answer = self.management(refresh=True)
        if not answer.get('allowed'):
            from integrations import model_access
            raise PermissionError(answer.get('reason') or model_access.DENIED)

    @staticmethod
    def supported():
        from integrations.speech import install
        return install.supported()

    def install_engine(self, *, log=None, cancelled=None):
        self._require_management()
        from integrations.speech import install
        return install.install(self.engine.root, log=log, cancelled=cancelled, raise_on_error=True)

    def install_model(self, key, *, progress=None, cancelled=None):
        self._require_management()
        from integrations.speech import install
        return install.install_model(key, self.engine.models_dir, progress=progress, cancelled=cancelled)

    def remove_model(self, key):
        self._require_management()
        from integrations.speech import install
        install.remove_model(key, self.engine.models_dir)

    def recommend_model(self, installed, last=''):
        """지난번 모델 → 설치된 모델 중 가장 정확한 모델."""
        installed = tuple(installed)
        if last in installed:
            return last
        return next((item.key for item in speech.MODELS if item.key in installed), '')

    def media_info(self, path):
        """(재생 시간 ms 또는 None, 오디오 트랙 여부 또는 None)."""
        return self.engine.duration_ms(path), self.engine.has_audio(path)

    def abort(self):
        self._abort.set()
        self.engine.abort()
        if hasattr(self.translator, 'abort'):
            self.translator.abort()

    # ── 작업 폴더(개인) ──
    def _key(self, path, options):
        info = Path(path).stat()
        raw = json.dumps([str(Path(path).resolve()), info.st_size, info.st_mtime_ns, options.model,
                          speech.whisper_code(language_code(options.language)), options.quality,
                          options.vad, ' '.join(options.prompt.split())]
                         + (['sensitive'] if options.sensitive_vad else []), ensure_ascii=False)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]

    def _use_work(self, work):
        # Do not evict the next file from a batch larger than CACHE_ENTRIES.
        if work in self._pending_work:
            self._pending_work.remove(work)
            if self._pending_work:
                return
        self._prune(protect={work})

    def _prune(self, protect=()):
        if not self.work_dir.is_dir():
            return
        entries = sorted((item for item in self.work_dir.iterdir() if item.is_dir()
                          and re.fullmatch(r'(?:[a-f0-9]{24}|review-[a-f0-9]{16})', item.name)
                          and item not in self._pending_work and item not in protect),
                         key=lambda item: item.stat().st_mtime, reverse=True)
        limit = time.time() - CACHE_DAYS * 86400
        for index, item in enumerate(entries):
            if index >= max(0,CACHE_ENTRIES-len(protect)) or item.stat().st_mtime < limit:
                shutil.rmtree(item, ignore_errors=True)

    def _audio(self, media, work, duration, report, cancelled):
        suffix = media.suffix.lower()
        if self.engine.ffmpeg_available(verify=True):
            return self.engine.extract_audio(media, work / 'audio.wav', duration_ms=duration,
                                             progress=lambda f: report('audio', f, ''), cancelled=cancelled)
        if suffix in speech.NATIVE_AUDIO:
            # whisper.cpp가 직접 읽는 형식. 경로 문자 문제를 피하려고 ASCII 작업 폴더로 복사한다.
            target = work / ('input' + suffix)
            shutil.copyfile(media, target)
            return target
        raise EngineMissing('ffmpeg is not installed; only WAV, MP3 and FLAC can be read')

    @staticmethod
    def _save_transcript(work, transcript):
        # A review is valid only for the transcript it was generated from.
        for review in work.glob('review-*.json'):
            review.unlink(missing_ok=True)
        (work / 'transcript.json').write_text(json.dumps({'data': transcript.data, 'build': transcript.build,
                                     'seconds': transcript.seconds}, ensure_ascii=False),
                         encoding='utf-8')

    def _recognize(self, media, options, work, duration, report, cancelled, on_text):
        """(최초 인식 JSON, 빌드, 걸린 초, 보관본 재사용 여부). 최초 결과는 바꾸지 않고 보관한다."""
        cache = work / 'transcript.json'
        if cache.is_file():
            try:
                saved = json.loads(cache.read_text(encoding='utf-8'))
                if not isinstance(saved['data'], dict):
                    raise ValueError('Invalid cached transcript')
                return saved['data'], saved.get('build', ''), float(saved.get('seconds', 0)), True
            except (OSError, ValueError, KeyError, TypeError):
                cache.unlink(missing_ok=True)
        audio = self._prepared_audio(media, work, duration, report, cancelled)
        report('speech', 0.0, '')
        transcript = self.engine.transcribe(
            audio, options.model, work=work, language=language_code(options.language),
            quality=options.quality, vad=options.vad, prompt=options.prompt, gpu=options.gpu,
            progress=lambda f: report('speech', f, ''), cancelled=cancelled, on_text=on_text,
            sensitive=options.sensitive_vad)
        self._save_transcript(work, transcript)
        return transcript.data, transcript.build, transcript.seconds, False

    def _prepared_audio(self, media, work, duration, report, cancelled):
        """작업 폴더의 인식용 오디오(있으면 재사용). 작업이 끝나면 make가 지운다."""
        for name in ('audio.wav',) + tuple('input' + suffix for suffix in sorted(speech.NATIVE_AUDIO)):
            if (work / name).is_file():
                return work / name
        report('audio', 0.0, '')
        return self._audio(media, work, duration, report, cancelled)

    # ── 선택적 재인식 ──
    def _review(self, media, options, work, segments, code, rules, duration, report, cancelled, vad_map=()):
        """오류 의심·발언 누락 구간만 다시 인식해, 명확히 나은 후보만 반영한다.
        (구간, 판단 기록, 비슷한 이름). 판단 기록은 작업 폴더에 보관해 다시 계산하지 않는다."""
        cache = work / _review_cache(options)
        names = tuple(asr_review.similar_names(segments))
        if options.quality == 'fast':
            return segments, (), names, ''
        if cache.is_file():
            try:
                saved = json.loads(cache.read_text(encoding='utf-8'))
                return (_segments_from(saved['segments']), tuple(_decision_from(item) for item in saved['decisions']),
                        names, saved.get('note', ''))
            except (OSError, ValueError, KeyError, TypeError):
                cache.unlink(missing_ok=True)
        audio = self._prepared_audio(media, work, duration, report, cancelled)
        try:
            source = wave.open(str(audio), 'rb')
        except (wave.Error, EOFError, OSError):
            return segments, (), names, 'audio is not PCM WAV; selective re-recognition skipped'
        with source:
            return self._review_audio(source, options, work, segments, code, rules, report, cancelled,
                                      cache, names, vad_map)

    def _review_audio(self, source, options, work, segments, code, rules, report, cancelled, cache, names,
                      vad_map):
        plan = self._review_plan(source, options, work, segments, code, vad_map)
        if isinstance(plan, str):
            return segments, (), names, plan
        try:
            answers = self._recognize_snippets(plan['snippets'], plan['languages'], plan['model'], options,
                                               plan['retry'], report, cancelled)
        finally:
            shutil.rmtree(plan['retry'], ignore_errors=True)
        return self._review_apply(plan, answers, segments, rules, report, cache, names)

    def _review_plan(self, source, options, work, segments, code, vad_map):
        """다시 들을 의심 구간을 정하고 그 구간의 오디오를 잘라 둔다 → 계획(dict) 또는 건너뛴 이유(str)."""
        params = source.getparams()
        if params.sampwidth != 2:
            return 'audio is not 16-bit PCM; selective re-recognition skipped'
        total = int(params.nframes * 1000 / params.framerate)
        main = _language_name(code)
        mismatched = []
        for segment in segments:
            if len(speech.normalize(segment.text)) >= 12 and main:
                found = detect_language(segment.text)
                if found and found != main and not ('Chinese' in found and 'Chinese' in main):
                    mismatched.append(segment.start)
        found = asr_review.suspicious_ranges(segments, mismatched=mismatched)
        found += [asr_review.Range(start, end, 'possible missing speech')
                  for start, end in asr_review.unrecognized_speech(segments, vad_map)]
        ranges = asr_review.merge_ranges(found, limit=24 if options.quality == 'best' else 12, total=total)
        installed = self.engine.status().models
        retry_model = ('large-v3' if options.quality == 'best' and 'large-v3' in installed
                       else options.model)
        chosen = language_code(options.language)
        retry = work / 'retry'
        shutil.rmtree(retry, ignore_errors=True)
        retry.mkdir(parents=True, exist_ok=True)
        snippets, languages = [], []
        for index, item in enumerate(ranges):
            snippets.append(_cut(source, params, item, retry / ('%d.wav' % index)))
            # 다른 언어로 의심되는 구간과 건너뛴 말소리(대개 다른 언어)는 그 구간만 언어를 다시 감지한다.
            languages.append('auto' if item.reason in ('language mismatch', 'possible missing speech')
                             or chosen == 'auto' and code == 'und'
                             else chosen if chosen != 'auto' else speech.whisper_code(code))
        return {'ranges': ranges, 'snippets': snippets, 'languages': languages, 'model': retry_model,
                'retry': retry, 'total': total}

    def _review_apply(self, plan, answers, segments, rules, report, cache, names):
        """다시 들은 결과 가운데 명확히 나은 후보만 반영하고 판단 기록과 함께 보관한다."""
        ranges, retry_model, total = plan['ranges'], plan['model'], plan['total']
        decisions = []
        for item, answer in zip(ranges, answers):
            missing = item.reason == 'possible missing speech'
            # 다시 들은 오디오가 온전히 담은 구간만 비교하고 바꾼다(여유분에 걸친 이웃 문장은 그대로).
            original = [] if missing else asr_review.covered(segments, item, total=total)
            if isinstance(answer, Exception) or answer is None:
                decisions.append(asr_review.Decision(item, ' '.join(s.text for s in original), '', False,
                                                     'retry failed: ' + str(answer)[:120]))
                continue
            _, candidate = speech.parse_result(answer.data, spaced=rules.spaced)
            candidate = asr_review.shift(candidate, item.start)
            if not missing:
                candidate = asr_review.within(segments, item, candidate, total=total)
                if not original:
                    decisions.append(asr_review.Decision(item, '', ' '.join(s.text for s in candidate), False,
                                                         'not clearly better; kept original'))
                    continue
            decision = asr_review.choose(item, original, candidate)
            decisions.append(decision)
            if decision.accepted:
                segments = (asr_review.insert_range(segments, item, candidate) if missing
                            else asr_review.replace_range(segments, item, candidate, total=total))
        report('review', 1.0, '')
        note = ('re-recognized with ' + retry_model) if ranges else ''
        cache.write_text(json.dumps({'segments': [_segment_dict(item) for item in segments],
                                     'decisions': [_decision_dict(item) for item in decisions],
                                     'note': note}, ensure_ascii=False), encoding='utf-8')
        return segments, tuple(decisions), names, note

    def resync_file(self, subtitle, media=None, options: Options | None = None, *, sync=True, fix=True,
                    progress=None, cancelled=None) -> SyncResult:
        """이미 시각이 있는 자막을 다시 맞추고(media·options 필요) 끊김·겹침을 검수·교정한다.
        고친 자막이 원래 이름을 쓰고, 고치기 전 자막은 '이름.og.확장자'로 보관한다. 바뀐 것이 없으면 쓰지 않는다."""
        self._abort.clear()
        user_cancelled = cancelled
        cancelled = lambda: self._abort.is_set() or bool(user_cancelled and user_cancelled())
        subtitle = Path(subtitle)
        if sync and (media is None or options is None):
            raise ValueError('Choose the video or audio file to resync against')
        checked = self._check_subtitle(subtitle, media if sync else None, options, fix=fix,
                                       report=progress or (lambda stage, fraction, note: None),
                                       cancelled=cancelled)
        cues, original_text = checked['cues'], checked['original']
        fmt = _format_of(subtitle)
        text = subtitles.render(cues, fmt)
        changed = subtitles.parse(text) != subtitles.parse(original_text)
        kept = None
        if changed:
            kept = set_aside(subtitle, 'og')
            try:
                _write_new(subtitle, text)
            except OSError:
                if not subtitle.exists():
                    os.replace(kept, subtitle)      # 쓰지 못했으면 원래 자막을 되돌린다
                raise
        return SyncResult(subtitle, kept, Path(media) if media else None, tuple(cues), text, checked['sync'],
                          checked['fixes'], checked['name'], checked['same'], changed)

    def _check_subtitle(self, subtitle, media, options, *, fix, report, cancelled):
        """자막 하나를 (media가 있으면) 다시 맞추고 검수한다. 파일은 쓰지 않는다 →
        {'cues', 'original', 'sync', 'fixes', 'name', 'code', 'same', 'rules'}."""
        subtitle = Path(subtitle)
        if subtitle.suffix.lower() not in ('.srt', '.vtt'):
            raise ValueError('Choose an .srt or .vtt subtitle file to resync')
        original_text = read_source(subtitle)[0]
        cues = subtitles.parse(original_text)
        if not cues:
            raise ValueError('The subtitle file has no timed lines')
        joined = ' '.join(cue.text for cue in cues)
        name = detect_language(joined)
        found = next((item for item in LANGUAGES if item.name == name), None)
        sub_code = found.code if found else 'und'
        rules = subtitles.rules_for(sub_code, max_chars=getattr(options, 'max_chars', None),
                                    max_lines=getattr(options, 'max_lines', None))
        result_sync, same, words = None, False, ()
        if media is not None:
            media = Path(media)
            if options.model not in speech.BY_KEY:
                raise ValueError('Unknown speech model: ' + options.model)
            self.work_dir.mkdir(parents=True, exist_ok=True)
            work = self.work_dir / self._key(media, options)
            self._use_work(work)
            work.mkdir(parents=True, exist_ok=True)
            duration = self.engine.duration_ms(media)
            try:
                data, _build, _seconds, _reused = self._recognize(media, options, work, duration, report,
                                                                  cancelled, None)
            finally:
                for item in ('audio.wav',) + tuple('input' + suffix for suffix in sorted(speech.NATIVE_AUDIO)):
                    (work / item).unlink(missing_ok=True)
            if cancelled():
                raise InterruptedError('Cancelled')
            audio_code = speech.whisper_code(str(((data.get('result') or {}).get('language')) or ''))
            chosen = language_code(options.language)
            audio_code = chosen if chosen != 'auto' else audio_code
            _, segments = speech.parse_result(data, spaced=rules.spaced)
            words = speech.words_of(speech.clean(segments).segments)
            voiced = [(int(item[0]), int(item[1])) for item in (data.get(speech.VAD_MAP_KEY) or ()) if len(item) >= 2]
            voiced += [(word.start, word.end) for word in words]
            same = bool(audio_code) and sub_code.split('-')[0] == audio_code.split('-')[0]
            report('write', 0.0, '')
            result_sync = subtitle_sync.resync(cues, voiced, words=words if same else (), same_language=same,
                                               total_ms=duration)
            cues = list(result_sync.cues)
        fixes = ()
        if fix:
            # 음성과 같은 언어면 인식 단어 시각으로 경계를 옮긴다
            cues, fixes = subtitle_sync.review(cues, rules, words=words if same else ())
        return {'cues': list(cues), 'original': original_text, 'sync': result_sync, 'fixes': tuple(fixes),
                'name': name, 'code': sub_code, 'same': same, 'rules': rules}

    def review_many(self, paths, options: Options | None, *, sync=True, fix=True, translate: Translate | None = None,
                    folder=None, progress=None, on_file=None, cancelled=None) -> Batch:
        """기존 자막 여러 개(또는 폴더)를 다시 맞추고·검수한 뒤, translate가 있으면 번역까지 한다.
        folder를 주면 원본 폴더는 그대로 두고 '폴더명.<번역 언어>'에 같은 구조로 검수한 자막·번역 자막·영상·음성
        사본을 둔다. folder가 없으면(파일 하나·여러 개) 자막을 제자리에서 고치고(원래 자막은 '.og'로 보관)
        번역 자막은 옆에 '이름.<번역 언어>.srt'로 쓴다. 싱크는 이름이 같은 영상·음성이 있을 때만 맞춘다."""
        self._abort.clear()
        user_cancelled = cancelled
        stop = lambda: self._abort.is_set() or bool(user_cancelled and user_cancelled())
        report = progress or (lambda stage, fraction, note: None)
        paths = [Path(path) for path in paths]
        root = Path(folder).resolve() if folder is not None else None
        output = folder_output(root, (translate.target if translate else '한국어')).resolve() if root else None
        if output is not None:
            paths = [path for path in paths if output not in path.resolve().parents]
        media_of = {path: (media_for_subtitle(path) if sync else None) for path in paths}
        if sync and options is not None:
            self.warm([media for media in dict.fromkeys(media_of.values()) if media is not None], options,
                      progress=report, cancelled=stop, sync_only=True)
        results, failed, skipped = [], [], []
        for index, path in enumerate(paths, 1):
            if stop():
                break
            if on_file:
                on_file(index, len(paths), path)
            try:
                media = media_of.get(path) if options is not None else None
                if output is None:
                    answer = self.resync_file(path, media, options, sync=media is not None, fix=fix,
                                              progress=report, cancelled=stop)
                    result = self._reviewed_result(path, answer.cues, answer.sync, answer.fixes, answer.language)
                    if translate is not None:
                        result = self._translate_reviewed(result, replace(translate, main_name=False),
                                                          path.parent, path, report, stop)
                    results.append((path, replace(result, outputs=(answer.subtitle,))))
                    continue
                out_dir = output / path.resolve().relative_to(root).parent
                base = _base_stem(path)
                checked = self._check_subtitle(path, media, options, fix=fix, report=report, cancelled=stop)
                result = self._reviewed_result(out_dir / (base + '.media'), checked['cues'], checked['sync'],
                                               checked['fixes'], checked['name'])
                translating = translate is not None and not self.same_language(result, translate.target)
                reviewed_name = (base + '.' + checked['code'] + path.suffix) if translating and translate.main_name \
                    else path.name
                reviewed = out_dir / reviewed_name
                if reviewed.exists():
                    skipped.append((path, reviewed))
                    continue
                out_dir.mkdir(parents=True, exist_ok=True)
                _write_new(reviewed, subtitles.render(checked['cues'], _format_of(path)))
                result = replace(result, outputs=(reviewed,))
                if translate is not None:
                    result = self._translate_reviewed(result, translate, out_dir, path, report, stop)
                if media is not None:
                    place_copy(media, out_dir / media.name)
                results.append((path, result))
            except InterruptedError:
                raise
            except (OSError, ValueError, RuntimeError) as exc:
                failed.append((path, exc))
        return Batch(tuple(results), tuple(failed), tuple(skipped), (), output)

    def _reviewed_result(self, source, cues, sync, fixes, name):
        found = next((item for item in LANGUAGES if item.name == name), None)
        code = found.code if found else 'und'
        text = subtitles.render(cues, 'srt')
        return Result(Path(source), (), code, found.label if found else '?', tuple(cues), text, (), (),
                      fixes=tuple(fixes), sync=sync)

    def _translate_reviewed(self, result, translate, out_dir, subtitle, report, stop):
        """검수한 자막을 번역한다(만들기의 번역과 같은 길: 한 줄 자막 → 번역 도구 → 번역 언어 규칙으로 다시 나눔)."""
        key = hashlib.sha256(str(Path(subtitle).resolve()).encode('utf-8')).hexdigest()[:16]
        work = self.work_dir / ('review-' + key)
        work.mkdir(parents=True, exist_ok=True)
        try:
            return self._translate(result, translate, (_format_of(subtitle),), work, report, stop, out_dir)
        except InterruptedError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            return replace(result, translation_error=str(exc) or exc.__class__.__name__)

    def _script_relisten(self, media, options, work, segments, script, code, rules, duration, voiced, report,
                         cancelled):
        """대본 줄을 음성에서 찾지 못한 구간만, 그 줄들의 글을 힌트(--prompt)로 다시 듣는다.
        whisper는 들을 말을 미리 알면 훨씬 잘 받아 적는다. 다시 들은 글이 그 대본 줄과 더 비슷할 때만
        그 구간의 인식 결과를 바꾼다. (구간들, ((시작, 끝, 반영 여부), …)). 결과는 작업 폴더에 보관한다."""
        if options.quality == 'fast':
            return segments, ()
        cleaned = speech.clean(segments, keep_sounds=options.keep_sounds)
        try:
            placed = script_align.align(script, speech.words_of(cleaned.segments), spaced=rules.spaced,
                                        speech=voiced)
        except ValueError:
            return segments, ()
        if not placed.missed:
            return segments, ()
        key = hashlib.sha256(('%s|%s|%s' % (script, options.quality, options.prompt)).encode('utf-8')).hexdigest()
        cache = work / ('script-relisten-%s.json' % key[:16])
        if cache.is_file():
            try:
                saved = json.loads(cache.read_text(encoding='utf-8'))
                return _segments_from(saved['segments']), tuple(tuple(item) for item in saved['ranges'])
            except (OSError, ValueError, KeyError, TypeError):
                cache.unlink(missing_ok=True)
        starts = list(placed.line_starts) + [len(placed.words)]
        wanted = []
        for line in placed.missed:
            line_words = placed.words[starts[line - 1]:starts[line]]
            wanted.append((asr_review.Range(line_words[0].start, line_words[-1].end, 'script line not heard'),
                           placed.lines[line - 1]))
        limit = RELISTEN_LIMIT.get(options.quality, 6)
        ranges = _whole_segments(asr_review.merge_ranges([item for item, _text in wanted], pad=700, limit=limit,
                                                         total=duration or None), segments)
        audio = self._prepared_audio(media, work, duration, report, cancelled)
        try:
            source = wave.open(str(audio), 'rb')
        except (wave.Error, EOFError, OSError):
            return segments, ()
        # 다시 듣기는 사용자가 고른 모델·품질 그대로(더 큰 모델은 느리고, 정확도는 대본 힌트가 맡는다).
        model = options.model
        chosen = language_code(options.language)
        language = chosen if chosen != 'auto' else speech.whisper_code(code)
        # 구간마다 whisper를 따로 띄우면 모델을 매번 다시 올린다. 힌트가 한 프롬프트에 드는 만큼 묶어
        # 한 번에 듣는다(보통 한두 번).
        batches = relisten_batches(ranges, wanted)
        folder = work / 'relisten'
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, exist_ok=True)
        done = []
        try:
            with source:
                params = source.getparams()
                if params.sampwidth != 2:
                    return segments, ()
                for number, batch in enumerate(batches):
                    if cancelled():
                        raise InterruptedError('Cancelled')
                    hint = ' '.join(' '.join(lines) for _item, lines in batch)[:RELISTEN_PROMPT_CHARS]
                    snippets = [_cut(source, params, item, folder / ('%d-%d.wav' % (number, index)))
                                for index, (item, _lines) in enumerate(batch)]
                    answers = self._recognize_snippets(snippets, [language] * len(snippets), model,
                                                       replace(options, prompt=(options.prompt + ' ' + hint).strip()),
                                                       folder, report, cancelled, quality=options.quality)
                    for (item, lines), answer in zip(batch, answers):
                        candidate = _relistened_better(item, lines, answer, rules, segments)
                        if candidate is not None:
                            segments = asr_review.replace_range(segments, item, candidate)
                        done.append((item.start, item.end, candidate is not None))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        cache.write_text(json.dumps({'segments': [_segment_dict(item) for item in segments], 'ranges': done},
                                    ensure_ascii=False), encoding='utf-8')
        return segments, tuple(done)

    def _restore(self, work, segments, targets, model, code, glossary, characters, placed, report, cancelled):
        """AI 원문 복원(core.tools.restoration): 확정 교정만 단어 시각을 지켜 반영하고, 재추출·보류는 확인 목록에
        남긴다. 모델을 쓸 수 없으면 원래 구간 그대로와 이유. 답은 작업 폴더에 보관해 다시 묻지 않는다.
        → (구간들, ((시작, 전, 후, 유형), …), ((시작, 전, 후, 판정), …), 하지 못한 이유)."""
        requests = restoration_requests(segments, targets, glossary=glossary, characters=characters, placed=placed)
        review_source = getattr(self.translator, 'review_source', None)
        if not requests:
            return segments, (), (), ''
        if review_source is None:
            return segments, (), (), 'AI review is not available'
        key = hashlib.sha256(json.dumps([model, [shown for shown, _ids in requests]], ensure_ascii=False,
                                        sort_keys=True).encode('utf-8')).hexdigest()
        cache = work / ('restore-%s.json' % key[:16])
        found = None
        if cache.is_file():
            try:
                found = [[restoration.Finding(**item) for item in row]
                         for row in json.loads(cache.read_text(encoding='utf-8'))]
            except (OSError, ValueError, TypeError):
                cache.unlink(missing_ok=True)
        if found is None or len(found) != len(requests):
            report('review', 0.0, 'AI 원문 검수')
            try:
                found = review_source(model, [shown for shown, _ids in requests], language=_language_name(code),
                                      cancelled=cancelled,
                                      progress=lambda done, total: report('review', done / total,
                                                                          'AI 원문 검수 %d/%d' % (done, total)))
            except InterruptedError:
                raise
            except Exception as exc:                # 모델이 없거나 서버 오류: 자막은 인식 글 그대로 만든다
                return segments, (), (), str(exc) or exc.__class__.__name__
            cache.write_text(json.dumps([[restoration.record(item) for item in row] for row in found],
                                        ensure_ascii=False), encoding='utf-8')
        segments, applied, flagged = list(segments), [], []
        for (shown, ids), findings in zip(requests, found):
            findings = [_grounded(finding) for finding in findings if finding.before.strip() != finding.after.strip()]
            result = restoration.apply({key: segments[index].text for key, index in ids.items()}, findings)
            for finding in result.applied:
                index = ids[finding.segment]
                applied.append((segments[index].start, finding.before, finding.after, finding.type))
            for key, index in ids.items():
                if result.segments[key] != segments[index].text:
                    segments[index] = asr_review.retext(segments[index], result.segments[key])
            for finding in result.flagged:
                flagged.append((segments[ids[finding.segment]].start, finding.before, finding.after,
                                finding.verdict))
        return segments, tuple(applied), tuple(flagged), ''

    def _recognize_snippets(self, snippets, languages, model, options, work, report, cancelled, quality='best'):
        """재인식 구간들을 언어별로 묶어 whisper-cli 한 번에 인식한다(모델을 구간마다 다시 올리지 않는다).
        묶음이 실패하면 그 묶음만 구간별로 다시 시도해, 한 구간의 문제가 다른 구간을 막지 않게 한다.
        구간 순서대로 Transcript 또는 그 구간의 예외."""
        answers = [None] * len(snippets)
        groups = {}
        for index, language in enumerate(languages):
            groups.setdefault(language, []).append(index)
        finished = 0

        def run(indexes, language):
            done = finished

            def progress(fraction):
                report('review', (done + fraction * len(indexes)) / max(1, len(snippets)),
                       '%d/%d' % (min(len(snippets), done + 1 + int(fraction * len(indexes))), len(snippets)))
            return self.engine.transcribe_many([snippets[index] for index in indexes], model, work=work,
                                               language=language, quality=quality, vad=False,
                                               prompt=options.prompt, gpu=options.gpu, progress=progress,
                                               cancelled=cancelled)
        for language, indexes in groups.items():
            if cancelled():
                raise InterruptedError('Cancelled')
            try:
                for index, answer in zip(indexes, run(indexes, language)):
                    answers[index] = answer
            except InterruptedError:
                raise
            except (OSError, RuntimeError, ValueError) as exc:
                if isinstance(exc, PartialTranscription):       # 끝난 구간은 그대로 쓰고 실패한 구간만 다시
                    for index, answer in zip(indexes, exc.transcripts):
                        answers[index] = answer
                if len(indexes) == 1:
                    answers[indexes[0]] = exc
                else:
                    for index in [index for index in indexes if answers[index] is None]:
                        try:
                            answers[index] = run([index], language)[0]
                        except InterruptedError:
                            raise
                        except (OSError, RuntimeError, ValueError) as single:
                            answers[index] = single
            finished += len(indexes)
        return answers

    # ── 만들기 ──
    def make(self, path, options: Options, *, translate: Translate | None = None,
             progress: Callable[[str, float, str], None] | None = None,
             cancelled: Callable[[], bool] | None = None,
             on_text: Callable[[str], None] | None = None, output_dir=None,
             existing_original=None, naming: Translate | None = None, name_as=None) -> Result:
        """progress(단계, 0~1, 설명): 단계는 'audio'·'speech'·'review'·'write'·'translate'.
        output_dir를 주면 원본 옆 대신 그 폴더에 자막을 쓴다(폴더 번역의 결과 폴더).
        existing_original: 앞선 실행이 만든 원어 자막(번역만 실패했던 경우). 다시 쓰지 않고 번역만 한다.
        naming: 번역은 다른 곳(폴더 번역)이 하지만 원어 자막 이름은 번역 이름 규칙을 따를 때."""
        self._abort.clear()
        user_cancelled = cancelled
        cancelled = lambda: self._abort.is_set() or bool(user_cancelled and user_cancelled())
        report = progress or (lambda stage, fraction, note: None)
        media = Path(path)
        if not media.is_file():
            raise FileNotFoundError('File not found: ' + str(media))
        if media.suffix.lower() not in speech.MEDIA:
            raise ValueError('Unsupported media file: ' + media.suffix)
        if options.model not in speech.BY_KEY:
            raise ValueError('Unknown speech model: ' + options.model)
        formats = tuple(fmt for fmt in options.formats if fmt in subtitles.FORMATS) or ('srt',)
        # 대본은 긴 인식을 시작하기 전에 읽어 본다(없는 파일·빈 대본이면 바로 알린다).
        script = read_source(Path(options.script))[0] if options.script else None
        if script is not None and not script_align.script_lines(script):
            raise ValueError('The script has no lines to place')
        glossary, characters = trusted_terms(options.glossary, script)
        typed = options.prompt               # 사용자가 적은 힌트(대본 줄 다시 듣기는 이름 대신 대본 글을 힌트로 쓴다)
        options = _recognition_options(options,glossary,characters)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        work = self.work_dir / self._key(media, options)
        self._use_work(work)
        work.mkdir(parents=True, exist_ok=True)
        os.utime(work)
        duration = self.engine.duration_ms(media)
        data, build, seconds, reused = self._recognize(media, options, work, duration, report,
                                                       cancelled, on_text)
        if cancelled():
            raise InterruptedError('Cancelled')

        code, rules = _code_rules(data, options)
        _, segments = speech.parse_result(data, spaced=rules.spaced)
        voiced = tuple((int(item[0]), int(item[1])) for item in (data.get(speech.VAD_MAP_KEY) or ())
                       if len(item) >= 2)
        relistened = ()
        try:
            segments, decisions, names, review_note = self._review(
                media, options, work, segments, code, rules, duration, report, cancelled,
                data.get(speech.VAD_MAP_KEY) or ())
            if script is not None:
                # 대본 줄을 음성에서 찾지 못한 구간만, 그 줄 글을 힌트로 다시 듣는다(오디오가 남아 있을 때).
                # 엔진은 힌트를 600자에서 자르므로, 이름 힌트를 빼야 대본 줄 힌트가 잘리지 않는다(대본 글에 이름이 있다)
                segments, relistened = self._script_relisten(media, replace(options, prompt=typed), work, segments,
                                                             script, code, rules, duration, voiced, report, cancelled)
        finally:
            for name in ('audio.wav',) + tuple('input' + suffix for suffix in sorted(speech.NATIVE_AUDIO)):
                (work / name).unlink(missing_ok=True)       # 큰 임시 오디오는 끝나면 지운다
        cleaned = speech.clean(segments, keep_sounds=options.keep_sounds)
        trusted = characters + [term for term in glossary if fits_language(term, code)]
        cleaned.segments, names_fixed = asr_review.correct_names(cleaned.segments, trusted)
        placed, unscripted = None, ()

        def place():
            # 대본이 있으면 글은 대본 그대로, 시각만 인식 결과에서. 대본 한 줄은 새 큐에서 시작한다.
            # VAD가 찾은 말소리 구간(원래 시간)을 함께 넘겨, 인식이 놓친 줄을 무음이 아닌 말소리에 놓는다.
            return script_align.align(script, speech.words_of(cleaned.segments), spaced=rules.spaced,
                                      speech=voiced)

        if script is not None:
            placed = place()
        restored, restore_flags, restore_note = (), (), ''
        if options.restore_model and (script is not None or trusted):
            # AI 원문 복원: 대본이 있으면 대본에 없는 말(인식 글이 자막에 남는 곳)만, 없으면 전체를 묻는다.
            targets = (_overlapping(cleaned.segments, placed.unscripted) if placed is not None
                       else range(len(cleaned.segments)))
            cleaned.segments, restored, restore_flags, restore_note = self._restore(
                work, cleaned.segments, tuple(targets), options.restore_model, code,
                [term for term in glossary if fits_language(term, code)], characters, placed, report, cancelled)
            if placed is not None and restored:
                placed = place()
        report('write', 0.0, '')
        if script is not None:
            # 대본에 없는 말(애드리브 등)은 인식한 글로 채운다(검토 목록에 알린다).
            timing, boundaries, strict, unscripted = script_align.with_unscripted(placed)
            cues = subtitles.build_cues(timing, rules, boundaries=boundaries, strict=strict)
        else:
            timing = speech.words_of(cleaned.segments)
            cues = subtitles.build_cues(timing, rules)
        if not cues:
            raise ValueError('No speech was recognized in the file')
        fixes = ()
        if options.auto_review:
            # 자동 검수: 번역하기 전에 조각 큐·어색한 끊김·줄 나눔·겹침을 고친다(번역은 고친 자막으로).
            # 새로 만든 자막은 단어 시각을 알므로, 경계를 옮길 때 실제 시각을 쓴다(글자 수 비율이 아니라)
            cues, fixes = subtitle_sync.review(cues, rules, words=timing)
            cues = list(cues)
        joined = ' '.join(cue.text for cue in cues)
        label = language_label(code, joined)
        if code == 'zh' and label == '繁體中文':
            code = 'zh-Hant'
        review = list(subtitles.review(cues, rules))
        # 대본을 쓰면 인식 글의 문제(환각·반복)는 자막에 없다. 대신 시각을 추정한 대본 줄을 알린다.
        flagged = (tuple((placed.words[placed.line_starts[line - 1]].start, '', 'script line not heard')
                         for line in placed.missed)
                   + tuple((start, '', 'not in script') for start, _end in unscripted)
                   if placed is not None else cleaned.flagged)
        flagged += tuple((start, '', 'AI suggests a check') for start, *_rest in restore_flags)
        cue_ends = list(accumulate((cue.end for cue in cues), max))
        for start, text, reason in flagged:
            number = min(len(cues),bisect_right(cue_ends,start)+1)
            review.append(subtitles.Review(number, reason))
        review = tuple(sorted({(item.index, item.reason) for item in review}))
        if output_dir is not None:
            Path(output_dir).mkdir(parents=True, exist_ok=True)
        probe = Result(media, (), code, label, tuple(cues), '')
        # 번역 자막이 원본 이름을 쓰면 원어 자막은 영상.<원어>.srt로 비켜 준다(번역이 생략되면 그대로 영상.srt).
        rule = translate or naming
        translated_main = bool(rule and rule.main_name and not self.same_language(probe, rule.target))
        aside = []
        # 이름 번역: 원본은 그대로 두고, 번역 이름의 사본을 원본 옆에 만든다(자막은 사본 이름을 쓴다).
        # name_as를 주면(결과 폴더) 그 이름으로 자막을 쓰고, 사본은 부르는 쪽이 만든다.
        renamed = None
        if name_as is None and translate is not None and translate.translate_name and existing_original is None \
                and output_dir is None:
            renamed = self._translated_copy(media, translate, cancelled)
        source = Path(name_as) if name_as is not None else (renamed or media)
        if name_as is not None and output_dir is None:
            output_dir = source.parent
        try:
            if existing_original is not None:
                outputs = (Path(existing_original),)
            elif placed is not None:
                # 대본 자막은 정해진 이름을 그대로 쓰고, 그 이름의 기존 자막은 '이름.<언어>.확장자'로 보관한다.
                outputs = tuple(_write_claimed(subtitle_name(source, fmt, output_dir,
                                                             code if translated_main else None),
                                               subtitles.render(cues, fmt), aside)
                                for fmt in formats)
            else:
                outputs = tuple(_write_new(output_path(source, code, fmt, output_dir) if translated_main
                                           else original_path(source, fmt, output_dir), subtitles.render(cues, fmt))
                                for fmt in formats)
        except OSError:
            if renamed is not None:
                renamed.unlink(missing_ok=True)     # 자막을 쓰지 못했으면 사본도 지운다(원본은 그대로)
            raise
        result = Result(source, outputs, code, label, tuple(cues), subtitles.render(cues, formats[0]),
                        review, tuple(cleaned.removed) if placed is None else (), build, seconds, duration,
                        reused, decisions=decisions, names=names if placed is None else (),
                        review_note=review_note,
                        script=str(options.script) if placed is not None else '',
                        script_missed=placed.missed if placed is not None else (),
                        script_asides=placed.asides if placed is not None else (),
                        script_labels=placed.unread_labels if placed is not None else 0,
                        names_fixed=names_fixed, restored=restored, restore_flags=restore_flags,
                        restore_note=restore_note,
                        set_aside=tuple(aside), renamed_from=media if renamed is not None else None,
                        relistened=relistened, unscripted=unscripted if placed is not None else (),
                        fixes=tuple(fixes))
        if translate is None:
            return result
        try:
            return self._translate(result, translate, formats, work, report, cancelled, output_dir)
        except InterruptedError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            # 인식과 원어 자막은 끝났다. 번역 실패(예: Ollama가 막 켜지는 중) 때문에 그 결과를 버리지 않는다.
            return replace(result, translation_error=str(exc) or exc.__class__.__name__)

    def translated_stem(self, media, translate, cancelled):
        """영상·음성의 번역 이름(확장자 제외). 이미 번역 언어인 이름·번역할 낱말이 없는 이름·번역하지 못한
        이름은 None(원래 이름을 쓴다)."""
        target = next((item for item in LANGUAGES if item.label == translate.target), None)
        if target is not None and detect_language(media.stem) == target.name:
            return None                             # 이미 번역 언어인 이름은 묻지도 않는다
        names = getattr(self.translator, 'translated_names', None)
        if names is None:
            return None
        try:
            return names([media], translate.model, translate.target, terms=parse_glossary(translate.glossary),
                         cancelled=cancelled).get(media) or None
        except InterruptedError:
            raise
        except (OSError, ValueError, RuntimeError):
            return None                             # 이름은 못 옮겨도 자막은 만든다

    def _translated_copy(self, media, translate, cancelled):
        """원본 옆에 번역 이름의 사본을 만든다(원본은 그대로). 사본 경로, 이름을 옮기지 않았으면 None."""
        stem = self.translated_stem(media, translate, cancelled)
        if not stem:
            return None
        copy = unique_path(media.with_name(stem + media.suffix), avoid=(media,))
        try:
            place_copy(media, copy)
        except OSError:
            return None
        return copy

    @staticmethod
    def same_language(result, target_label):
        """번역할 필요가 없는지(같은 언어). 간체 ↔ 번체 중국어는 다른 자막으로 본다."""
        target = language_code(target_label)
        same_base = target.split('-')[0] == result.language.split('-')[0]
        return target == result.language or (same_base and target.split('-')[0] != 'zh')

    @staticmethod
    def translation_source(result, path):
        """번역 도구에 넘길 사본: 큐마다 한 줄(번역 도구는 줄 단위로 번역하므로 두 줄로 나뉜 문장을 잇는다).
        번역 도구에 알려 줄 원문 언어(화면 이름 또는 'auto')를 돌려준다."""
        rules = subtitles.rules_for(result.language)
        single = [subtitles.Cue(cue.start, cue.end, ((' ' if rules.spaced else '').join(cue.lines),),
                                cue.confidence) for cue in result.cues]
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(subtitles.to_srt(single), encoding='utf-8', newline='')
        return result.language_label if any(item.label == result.language_label for item in LANGUAGES) else 'auto'

    @staticmethod
    def finish_translation(translated, target_label, destinations, *, overwrite=False):
        """번역된 한 줄 자막을 번역 언어 규칙으로 다시 나눠 형식별 경로 {fmt: Path}에 쓴다.
        (쓴 경로들, 첫 형식의 글). overwrite는 이 도구가 만든 번역 자막을 고쳐 쓸 때만."""
        rules = subtitles.rules_for(language_code(target_label))
        cues = subtitles.reflow(subtitles.parse(Path(translated).read_text(encoding='utf-8-sig')), rules)
        written = []
        for fmt, path in destinations.items():
            text = subtitles.render(cues, fmt)
            if overwrite:
                temporary = Path(path).with_name('.%s.%d.tmp' % (Path(path).name, os.getpid()))
                temporary.write_text(text, encoding='utf-8-sig', newline='')
                os.replace(temporary, path)
                written.append(Path(path))
            else:
                written.append(_write_new(path, text))
        return tuple(written), subtitles.render(cues, next(iter(destinations)))

    def _translate(self, result, options, formats, work, report, cancelled, output_dir=None):
        if self.same_language(result, options.target):
            return replace(result, translation_skipped='same language')
        target = language_code(options.target)
        source = work / 'translate-source.srt'
        source_language = self.translation_source(result, source)
        translated = work / ('translate-%s.srt' % target)
        translated.unlink(missing_ok=True)
        report('translate', 0.0, '')

        def translation_progress(done, total):
            report('translate', done / total if total else 0.0, '%d/%d' % (done, total))

        translation_progress.on_activity = getattr(report, 'on_activity', None)
        translation_progress.on_generation = lambda channel, seconds, rate, requests: report(
            'activity', None, '%s · %d초 · %.1f자/초 · 누적 HTTP 요청 %d회' % (
                '추론 중' if channel == 'thinking' else '답변 생성 중', seconds, rate, requests))
        answer = self.translator.translate_file(
            source, model=options.model, target=options.target, kind='subtitle', style=options.style,
            output_path=translated, resume=True, keep_failed=options.keep_failed,
            glossary=options.glossary, precise=options.precise, source_language=source_language,
            pre_review=options.pre_review,
            phase=lambda key, done, total: report(key, done / total if total else 0.0,
                                                  '%d/%d' % (done, total) if total else ''),
            progress=translation_progress,
            cancelled=cancelled)
        aside, claimed, taken = list(result.set_aside), {}, ()     # taken: 기존 자막이 비켜 줄 이름
        if result.script:
            # 대본 자막의 번역본도 같은 규칙: 정해진 이름을 쓰고 그 이름의 기존 자막은 보관한다.
            destinations = {fmt: subtitle_name(result.source, fmt, output_dir, None if options.main_name else target)
                            for fmt in formats}
            taken = tuple(destinations.values())
        else:
            destination = (original_path if options.main_name else
                           lambda media, fmt, folder: output_path(media, target, fmt, folder))
            destinations = {fmt: destination(result.source, fmt, output_dir) for fmt in formats}
            if options.main_name:
                # 앞서 번역 없이 만든 원어 자막(영상.srt)이 번역 자막의 이름을 쓰고 있으면 '영상.<원어>.srt'로 비킨다.
                plain = {fmt: subtitle_name(result.source, fmt, output_dir) for fmt in formats}
                if any(path in result.outputs for path in plain.values()):
                    destinations, taken = plain, tuple(plain.values())
        try:
            for path in taken:
                claimed[path] = claim(path)
            outputs, text = self.finish_translation(translated, options.target, destinations)
        except Exception:
            for path, kept in claimed.items():
                if kept is not None and not path.exists():
                    os.replace(kept, path)          # 쓰지 못했으면 보관한 자막을 되돌린다
            raise
        aside += [kept for kept in claimed.values() if kept is not None]
        if not result.script:
            result = replace(result, outputs=tuple(claimed.get(path) or path for path in result.outputs))
        # 원문으로 남은 큐: 검토 목록(원어 자막 번호)에 넣어 어디인지 바로 찾게 한다.
        untranslated = kept_cues(source, getattr(answer, 'kept_lines', ()))
        review = tuple(sorted(set(result.review) | {(number, 'kept in source language')
                                                    for number, _start, _text in untranslated}))
        for item in (source, translated):
            item.unlink(missing_ok=True)
        return replace(result, translated=answer, translated_outputs=outputs, translated_text=text,
                       set_aside=tuple(aside), untranslated=untranslated, review=review)

    def revise_terms(self, result, changes, *, progress=None, cancelled=None):
        """번역 자막의 용어를 고친다: 그 용어가 든 큐만 다시 번역하고 번역 자막 파일을 고쳐 쓴다."""
        if result.translated is None or not result.translated_outputs:
            raise ValueError('There is no translated subtitle to revise')
        scratch = self.work_dir / 'revise'
        scratch.mkdir(parents=True, exist_ok=True)
        temporary = scratch / ('revise-%d.srt' % os.getpid())
        try:
            answer = self.translator.revise_terms(result.translated, changes, output_path=temporary,
                                                  progress=progress, cancelled=cancelled)
            target = language_label_from(answer)
            outputs, text = self.finish_translation(
                temporary, target, {_format_of(path): path for path in result.translated_outputs}, overwrite=True)
        finally:
            temporary.unlink(missing_ok=True)
        return replace(result, translated=answer, translated_outputs=outputs, translated_text=text)

    def folder_media(self, options: Options, *, main_name=True):
        """번역 도구의 폴더 번역이 영상·음성 파일에 쓰는 처리기(FolderMedia).
        main_name이면 결과 폴더에서 번역 자막이 영상.srt, 원어 자막이 영상.<원어>.srt가 된다."""
        return FolderMedia(self, options, main_name=main_name)

    @staticmethod
    def already_done(media, options, translate):
        """(건너뛸 근거가 되는 자막 또는 None, 다시 쓸 원어 자막 또는 None).
        번역도 만들 때는 번역 자막까지 있어야 끝난 것으로 본다. 원어 자막만 있으면(앞선 실행에서 번역만
        실패) 인식 결과를 재사용해 번역만 한다. 번역 자막이 원본 이름을 쓸 때 영상.srt가 다른 언어이고
        옆에 '영상.<언어>.srt'도 없으면 번역 없이 만든 원어 자막이므로 끝난 것으로 보지 않는다(번역까지 끝난
        실행은 원어 자막을 그 이름으로 남긴다). 언어를 알 수 없으면 끝난 것으로 본다."""
        existing = existing_subtitles(media)
        if not existing:
            return None, None
        if translate is None:
            return existing[0], None
        fmt = next((fmt for fmt in options.formats if fmt in subtitles.FORMATS), 'srt')
        suffix = subtitles.FORMATS[fmt][0]
        media = Path(media)
        main = media.with_name(media.stem + suffix)
        tagged = media.with_name('%s.%s%s' % (media.stem, language_code(translate.target), suffix))
        if translate.main_name:
            if main.exists():
                beside = any(path.suffix.lower() == suffix and path != main for path in existing)
                found = '' if beside else subtitle_language(main)
                if not found or found == _language_name(language_code(translate.target)):
                    return main, None
                return None, main
            others = [path for path in existing if path.suffix.lower() == suffix and path != tagged]
            return None, (others[0] if others else None)
        if tagged.exists():
            return tagged, None
        return None, (main if main.exists() else None)

    def warm(self, paths, options: Options, *, progress=None, cancelled=None, scripts=None, sync_only=False):
        """여러 파일을 단계별로 미리 처리한다(결과는 파일별 작업 폴더에 보관되어 make가 그대로 다시 쓴다).

        파일마다 '오디오 추출 → 인식 → 재확인 → 번역'을 차례로 하면 whisper 모델을 파일마다 두 번 올리고,
        번역 LLM과 whisper가 번갈아 GPU를 차지해 서로 느려졌다. 여러 파일이면
          1) 오디오 추출을 CPU에서 병렬로(EXTRACT_WORKERS개씩),
          2) 인식을 whisper 한 번에 여러 파일씩(WARM_BATCH개),
          3) 의심 구간 재확인을 모든 파일의 구간을 모아 whisper 한 번에
        한 뒤 번역으로 넘어간다. 실패한 파일은 여기서 건너뛰고 make가 따로 다시 시도·보고한다."""
        report = progress or (lambda stage, fraction, note: None)
        stop = cancelled or (lambda: False)
        self._pending_work.clear()
        grouped = {}
        paths = list(dict.fromkeys(map(Path,paths)))
        if len(paths)<2:
            return 0
        base = options if sync_only else _recognition_options(options,*trusted_terms(options.glossary,None))
        for media in paths:
            if stop():
                raise InterruptedError('Cancelled')
            if not media.is_file() or media.suffix.lower() not in speech.MEDIA:
                continue
            effective = base
            if options.script and not sync_only:
                script_path = scripts.get(media) if scripts else Path(options.script)
                if not script_path or not script_path.is_file():
                    continue
                try:
                    script = read_source(script_path)[0]
                except (OSError, ValueError):
                    continue
                effective = _recognition_options(options,*trusted_terms(options.glossary,script))
            work = self.work_dir / self._key(media, effective)
            grouped.setdefault(effective.prompt,[]).append({'media':media,'work':work})
        items = [item for batch in grouped.values() for item in batch]
        if len(items)<2:
            return 0
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._pending_work = {item['work'] for item in items}
        self._prune()
        done = 0
        try:
            for prompt, batch in grouped.items():
                effective = replace(options,prompt=prompt)
                for start in range(0,len(batch),WARM_BATCH):
                    if stop():
                        raise InterruptedError('Cancelled')
                    chunk = batch[start:start+WARM_BATCH]
                    def relay(stage,fraction,note):
                        report(stage,(done+fraction*len(chunk))/len(items),note)
                    self._warm_chunk(chunk,effective,relay,stop,sync_only)
                    done += len(chunk)
        except BaseException:
            self._pending_work.clear()
            raise
        return len(items)

    def _warm_chunk(self,items,options,report,stop,sync_only):
        # Limit extracted audio and retry WAVs to one recognition batch.
        recognize = [item for item in items if not (item['work'] / 'transcript.json').is_file()]
        recheck = [item for item in items if not sync_only and options.quality != 'fast' and
                   (item in recognize or not (item['work'] / _review_cache(options)).is_file())]
        need_audio = {item['work']:item for item in recognize+recheck}
        try:
            self._warm_audio(list(need_audio.values()),report,stop)
            self._warm_recognize([item for item in recognize if item.get('audio')], options, report, stop)
            self._warm_review([item for item in recheck if item.get('audio') and
                               (item['work'] / 'transcript.json').is_file()], options, report, stop)
        finally:
            for item in need_audio.values():
                for name in ('audio.wav',) + tuple('input' + suffix for suffix in sorted(speech.NATIVE_AUDIO)):
                    (item['work'] / name).unlink(missing_ok=True)

    def _warm_audio(self, items, report, stop):
        """오디오 추출(ffmpeg, CPU)을 여러 파일 동시에."""
        if not items:
            return
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def one(item):
            if stop():
                raise InterruptedError('Cancelled')
            item['work'].mkdir(parents=True, exist_ok=True)
            item['duration'] = self.engine.duration_ms(item['media'])
            item['audio'] = self._prepared_audio(item['media'], item['work'], item['duration'],
                                                 lambda *a: None, stop)
        done = 0
        with ThreadPoolExecutor(max_workers=EXTRACT_WORKERS) as pool:
            futures = [pool.submit(one, item) for item in items]
            for future in as_completed(futures):
                try:
                    future.result()
                except InterruptedError:
                    raise
                except (OSError, ValueError, RuntimeError):
                    pass                                   # 이 파일은 make가 다시 시도하고 오류를 알린다
                done += 1
                report('audio', done / len(items), '%d/%d' % (done, len(items)))

    def _warm_recognize(self, items, options, report, stop):
        """whisper 한 번에 WARM_BATCH개씩 인식해 파일별 transcript.json으로 보관한다."""
        for start in range(0, len(items), WARM_BATCH):
            if stop():
                raise InterruptedError('Cancelled')
            chunk = items[start:start + WARM_BATCH]
            folder = self.work_dir / 'warm'
            shutil.rmtree(folder, ignore_errors=True)
            try:
                answers = self.engine.transcribe_many(
                    [item['audio'] for item in chunk], options.model, work=folder,
                    language=language_code(options.language), quality=options.quality, vad=options.vad,
                    prompt=options.prompt, gpu=options.gpu, sensitive=options.sensitive_vad, cancelled=stop,
                    progress=lambda f, base=start, size=len(chunk): report(
                        'speech', min(1.0, (base + f * size) / len(items)), '%d/%d' % (
                            min(len(items), base + 1 + int(f * size)), len(items))))
            except InterruptedError:
                raise
            except PartialTranscription as exc:
                answers = exc.transcripts                  # 실패한 파일만 make가 다시 인식한다
            except (OSError, RuntimeError, ValueError):
                continue                                   # 이 묶음은 make가 파일마다 다시 인식한다
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            for item, answer in zip(chunk, answers):
                if answer is not None:
                    self._save_transcript(item['work'], answer)

    def _warm_review(self, items, options, report, stop):
        """모든 파일의 의심 구간을 모아 whisper 한 번에(언어·모델별로) 다시 듣고, 파일마다 반영해 보관한다."""
        plans = []
        for item in items:
            try:
                data = json.loads((item['work'] / 'transcript.json').read_text(encoding='utf-8'))['data']
                code, rules = _code_rules(data, options)
                _, segments = speech.parse_result(data, spaced=rules.spaced)
            except (ValueError,KeyError,TypeError,OSError,AttributeError):
                continue
            try:
                source = wave.open(str(item['audio']), 'rb')
            except (wave.Error, EOFError, OSError):
                continue
            with source:
                plan = self._review_plan(source, options, item['work'], segments, code,
                                         data.get(speech.VAD_MAP_KEY) or ())
            if isinstance(plan, str):
                continue
            plans.append((item, plan, segments, rules))
        if not plans:
            return
        snippets = [snippet for _item, plan, _s, _r in plans for snippet in plan['snippets']]
        languages = [language for _item, plan, _s, _r in plans for language in plan['languages']]
        models = {plan['model'] for _item, plan, _s, _r in plans}
        folder = self.work_dir / 'warm-review'
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            answers = []
            if snippets and len(models) == 1:
                answers = self._recognize_snippets(snippets, languages, models.pop(), options, folder, report, stop)
            position = 0
            for item, plan, segments, rules in plans:
                count = len(plan['snippets'])
                part = answers[position:position + count] if answers else [None] * count
                position += count
                if not answers and count:
                    continue                               # 모델이 섞였으면 make가 파일마다 재확인한다
                self._review_apply(plan, part, segments, rules, lambda *a: None,
                                   item['work'] / _review_cache(options), ())
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            for _item, plan, _s, _r in plans:
                shutil.rmtree(plan['retry'], ignore_errors=True)

    def make_folder(self, folder, options: Options, *, translate: Translate, translate_dirs=False,
                    progress=None, on_file=None, cancelled=None, on_text=None) -> Batch:
        """폴더의 영상·음성을 '폴더명.<번역 언어>' 결과 폴더에 정리한다. 원본 폴더는 건드리지 않는다.
        결과 폴더에는 같은 구조로 원어 자막·번역 자막과 영상·음성 사본(이름 번역을 고르면 번역 이름)을 둔다.
        translate_dirs면 결과 폴더 안의 하위 폴더 이름도 번역한다. 이미 번역 자막이 있는 파일은 건너뛴다."""
        folder = Path(folder).resolve()
        output = folder_output(folder, translate.target).resolve()
        if output == folder or output in folder.parents:
            raise ValueError('Output folder cannot be the source folder or one of its parents')
        paths = [path for path in scan(folder) if output not in path.parents]
        if not paths:
            raise ValueError('No video or audio files in the folder')
        terms = parse_glossary(translate.glossary)
        dir_names = {}
        if translate_dirs and getattr(self.translator, 'translated_dir_names', None):
            relatives = {str(parent.as_posix()) for path in paths for parent in path.relative_to(folder).parents
                         if str(parent) != '.'}
            dir_names = self.translator.translated_dir_names(folder, relatives, translate.model, translate.target,
                                                             terms=terms, cancelled=cancelled)
        names = {}
        if translate.translate_name and getattr(self.translator, 'translated_names', None):
            names = self.translator.translated_names(paths, translate.model, translate.target, terms=terms,
                                                     cancelled=cancelled)
        scripts = {}
        if options.script:
            if not Path(options.script).is_dir():
                raise ValueError('A script file can be placed on one media file at a time; choose a script folder')
            scripts = match_scripts(paths, options.script, folder)
        job = replace(translate, translate_name=False)
        code = language_code(translate.target)
        results, failed, skipped, unmatched, taken = [], [], [], [], set()
        formats = tuple(fmt for fmt in options.formats if fmt in subtitles.FORMATS) or ('srt',)
        suffix = subtitles.FORMATS[formats[0]][0]

        def finished(path):
            out_dir = output / mapped_dir(path.relative_to(folder).parent, dir_names)
            stem = names.get(path) or path.stem
            return (out_dir / ('%s%s%s' % (stem, '' if translate.main_name else '.' + code, suffix))).exists()
        self.warm([path for path in paths if not finished(path) and (not scripts or scripts.get(path) is not None)],
                  options, progress=progress, cancelled=cancelled, scripts=scripts)
        for index, path in enumerate(paths, 1):
            if cancelled and cancelled():
                break
            out_dir = output / mapped_dir(path.relative_to(folder).parent, dir_names)
            copy = out_dir / ((names.get(path) or path.stem) + path.suffix)
            number = 2
            while str(copy).lower() in taken:               # 번역 이름이 겹치면 '이름 (2)'
                copy = copy.with_name('%s (%d)%s' % (Path(names.get(path) or path.stem).name, number, path.suffix))
                number += 1
            taken.add(str(copy).lower())
            file_options = options
            if scripts:
                if scripts.get(path) is None:
                    unmatched.append(path)
                    continue
                file_options = replace(options, script=str(scripts[path]))
            wanted = [out_dir / ('%s%s%s' % (copy.stem, '' if translate.main_name else '.' + code,
                                             subtitles.FORMATS[fmt][0])) for fmt in formats]
            if all(item.exists() for item in wanted):
                place_copy(path, copy)
                skipped.append((path, wanted[0]))
                continue
            # 번역만 실패했던 지난 실행: 원어 자막은 다시 만들지 않고 번역만
            reuse = next((item for item in existing_subtitles(copy) if item not in wanted), None) \
                if out_dir.is_dir() else None
            if on_file:
                on_file(index, len(paths), path)
            try:
                results.append((path, self.make(path, file_options, translate=job, progress=progress,
                                                cancelled=cancelled, on_text=on_text, existing_original=reuse,
                                                output_dir=out_dir, name_as=copy)))
                place_copy(path, copy)
            except InterruptedError:
                raise
            except (OSError, ValueError, RuntimeError) as exc:
                failed.append((path, exc))
        return Batch(tuple(results), tuple(failed), tuple(skipped), tuple(unmatched), output)

    def make_many(self, paths, options: Options, *, translate: Translate | None = None,
                  progress=None, on_file=None, cancelled=None, on_text=None, skip_existing=True) -> Batch:
        """여러 파일을 차례로 만든다. 한 파일이 실패해도 나머지는 계속한다(취소는 즉시 멈춤).
        skip_existing이면 옆에 자막이 이미 있는 파일은 인식하지 않고 건너뛴다(폴더를 다시 돌려도 새 파일만)."""
        results, failed, skipped = [], [], []
        paths = [Path(path) for path in paths]
        scripts, unmatched = {}, []
        if options.script and Path(options.script).is_dir():
            # 대본 폴더: 영상·음성마다 같은 이름의 대본을 쓴다. 대본이 없는 파일은 건너뛴다
            # (이미 자막이 있으면 지난 실행에서 만든 것으로 보고 '이미 있음'으로 알린다).
            try:
                root = Path(os.path.commonpath([str(path.parent) for path in paths])) if paths else None
            except ValueError:          # 다른 드라이브에 흩어진 파일: 이름만으로 찾는다
                root = None
            scripts = match_scripts(paths, options.script, root)
        elif options.script and len(paths) > 1:
            raise ValueError('A script file can be placed on one media file at a time; choose a script folder')
        if options.script:
            skip_existing = False       # 옆에 인식 자막이 있어도 대본으로 새로 만든다
        # 여러 파일: 오디오 추출·인식·재확인을 먼저 묶어서(모델을 한 번만 올리고 LLM과 GPU를 번갈아 쓰지 않게)
        todo = [path for path in paths if (not scripts or scripts.get(path) is not None)
                and not (skip_existing and self.already_done(path, options, translate)[0] is not None)]
        self.warm(todo, options, progress=progress, cancelled=cancelled, scripts=scripts)
        for index, path in enumerate(paths, 1):
            if cancelled and cancelled():
                break
            file_options = options
            if scripts:
                if scripts.get(path) is None:
                    done = existing_subtitles(path)
                    if done:
                        skipped.append((path, done[0]))
                    else:
                        unmatched.append(path)
                    continue
                file_options = replace(options, script=str(scripts[path]))
            reuse = None
            if skip_existing:
                done, reuse = self.already_done(path, options, translate)
                if done is not None:
                    skipped.append((path, done))
                    continue
            if on_file:
                on_file(index, len(paths), path)
            try:
                results.append((path, self.make(path, file_options, translate=translate, progress=progress,
                                                cancelled=cancelled, on_text=on_text, existing_original=reuse)))
            except InterruptedError:
                raise
            except (OSError, ValueError, RuntimeError) as exc:
                failed.append((path, exc))
        return Batch(tuple(results), tuple(failed), tuple(skipped), tuple(unmatched))


@dataclass
class MediaJob:
    """폴더 번역에서 영상·음성 하나: 원어 자막을 만든 뒤 번역 도구가 번역할 한 줄 자막(source)."""
    media: Path
    result: Result | None
    source: Path | None
    language: str                   # 번역 도구에 알려 줄 원문 언어
    destinations: dict              # {형식: 결과 폴더의 번역 자막 경로}
    target: str = ''                # 번역 언어(화면 이름)
    skip: str = ''


class FolderMedia:
    """TranslationService.translate_folder가 영상·음성 파일을 다루는 방법.

    prepare: 결과 폴더에 원어 자막을 만들고, 번역 도구에 넘길 한 줄 자막을 작업 폴더에 둔다.
             번역 자막이 이미 있으면(중단 후 다시 실행) 인식하지 않고 건너뛴다.
    finish : 번역된 한 줄 자막을 번역 언어 규칙으로 다시 나눠 결과 폴더에 쓴다.
    """
    suffixes = speech.MEDIA

    def __init__(self, service, options, *, main_name=True):
        self.service = service
        self.options = options
        self.main_name = main_name
        self.formats = tuple(fmt for fmt in options.formats if fmt in subtitles.FORMATS) or ('srt',)

    def warm(self, paths, *, cancelled=None, progress=None):
        """폴더의 영상·음성을 미리 묶어서 인식·재확인한다(SubtitleService.warm)."""
        return self.service.warm(paths, self.options, progress=progress, cancelled=cancelled)

    def destinations(self, copy, target_label):
        code = language_code(target_label)
        name = (lambda fmt: '%s%s' % (copy.stem, subtitles.FORMATS[fmt][0])) if self.main_name else \
            (lambda fmt: '%s.%s%s' % (copy.stem, code, subtitles.FORMATS[fmt][0]))
        return {fmt: copy.parent / name(fmt) for fmt in self.formats}

    def finished(self, copy, target_label):
        return any(path.exists() for path in self.destinations(copy, target_label).values())

    def prepare(self, media, out_dir, target_label, *, cancelled=None, progress=None, name_as=None):
        """name_as: 결과 폴더에 둘 영상·음성 사본의 경로(이름 번역). 자막은 이 이름을 쓰고, 사본도 만든다."""
        media, out_dir = Path(media), Path(out_dir)
        copy = Path(name_as) if name_as is not None else out_dir / media.name
        destinations = self.destinations(copy, target_label)
        if any(path.exists() for path in destinations.values()):
            place_copy(media, copy)                # 지난 실행이 사본을 만들기 전에 멈췄으면 지금 만든다
            return MediaJob(media, None, None, 'auto', destinations, target_label, 'already translated')
        # 앞선 실행이 원어 자막만 남긴 경우(번역 실패): 다시 쓰지 않고 그 자막으로 번역만 한다.
        mirror = copy
        reuse = next((path for path in existing_subtitles(mirror) if path not in destinations.values()), None) \
            if out_dir.is_dir() else None
        translate = Translate(target=target_label, model='', main_name=self.main_name)
        result = self.service.make(media, self.options, output_dir=out_dir, cancelled=cancelled,
                                   progress=progress, existing_original=reuse,
                                   naming=translate, name_as=copy)
        place_copy(media, copy)                    # 결과 폴더에 영상·음성 사본(원본은 그대로)
        if self.service.same_language(result, target_label):
            return MediaJob(media, result, None, result.language_label, destinations, target_label,
                            'already in the target language')
        key = hashlib.sha256(str(media.resolve()).encode('utf-8')).hexdigest()[:16]
        source = self.service.work_dir / 'folder' / (key + '.srt')
        language = self.service.translation_source(result, source)
        return MediaJob(media, result, source, language, destinations, target_label)

    def finish(self, job, translated):
        outputs, _ = self.service.finish_translation(translated, job.target, job.destinations)
        job.source.unlink(missing_ok=True)
        return outputs

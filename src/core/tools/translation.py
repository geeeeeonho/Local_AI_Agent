"""문서 크기를 제한하면서 구조를 보존하는 번역 전처리·복원 규칙."""
from __future__ import annotations

from collections import Counter
from functools import cached_property
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path

from . import bilingual, encodings, markup, xlsx

SUPPORTED = frozenset({'.txt', '.json', '.md', '.markdown', '.srt', '.vtt', '.csv', '.tsv', '.xlsx'}) | markup.SUFFIXES
TABLES = frozenset({'.csv', '.tsv', '.xlsx'})
MARKUP = markup.SUFFIXES   # HTML 계열·전자책: 블록 요소 안의 글을 번역하고 태그는 그대로(core.tools.markup)
WORKBOOK = 'xlsx'      # read_source가 돌려주는 '인코딩': 본문은 통합 문서의 보기 텍스트(core.tools.xlsx)
EBOOK = markup.EPUB    # read_source가 돌려주는 '인코딩': 본문은 전자책의 보기 텍스트(core.tools.markup)
TYPES = frozenset({'auto', 'general', 'novel', 'script', 'subtitle', 'code', 'structured'})
MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_UNIT_CHARS = 1400
MAX_SEGMENTS = 80000
TIMESTAMP = re.compile(r'^\s*(?:\d{2}:)?\d{2}:\d{2}[,.]\d{3}\s*-->')
# 대본·회의록의 줄머리 시간표시: [00:01:23.456] / [01:23] / 00:01:23,456 (뒤에 공백)
TIMECODE_PREFIX = re.compile(r'^\s*(?:\[\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?\]|\d{1,2}:\d{2}:\d{2}(?:[.,]\d{1,3})?(?=\s))\s*')
NONBLANK_LINE = re.compile(r'[^\r\n]+')
LINE = re.compile(r'[^\r\n]*(?:\r\n|\n|\r|$)')
# 화자 이름: 숫자로 시작하지 않고, 반각 ': ' 또는 전각 '：' 뒤에 대사가 온다.
# 게임 대사처럼 이름이 제어 코드로 감싸여 있어도('\C[3]하린\C[0]: …') 이름만 화자로 잡는다.
_NAME_CODES = r'(?:\\[A-Za-z]{1,8}(?:\[[^\]\r\n]*\])?)*'
# 대사 앞 식별자 꼬리표('[CHAT_045.toxic] 준호: …')도 이름 앞에 둘 수 있다. 숫자·_·.가 든 꼬리표만:
# '[Party] Alice:'의 '[Party]'처럼 낱말 꼬리표는 예전처럼 대사와 함께 번역한다.
_ID_TAG = r'(?:\[(?=[^\]\r\n]*[\d_.])[A-Za-z0-9_.-]{1,40}\]\s*)?'
SPEAKER = re.compile(r'^\s*(?:[-*]\s*)?' + _ID_TAG + _NAME_CODES + r'([^\W\d_][\w .\'-]{0,30}?)' + _NAME_CODES +
                     r'\s*(?::[ \t]+|：\s*)', re.UNICODE)
# 'Note:' 'Step 1:' 같은 문서 라벨은 화자가 아니다.
NOT_SPEAKER = re.compile(
    r'(?:note|notes|warning|caution|tip|tips|important|example|examples|todo|fixme|info|'
    r'error|see|source|step(?:\s*\d+)?|chapter(?:\s*\d+)?|part(?:\s*\d+)?|q|a|re|fw|'
    r'https?|ftp|mailto|참고|주의|경고|예시|예|단계|注意|参考|例)',
    re.IGNORECASE)
# 따옴표로 시작하는 대사 줄(“…”, 「…」, 『…』, "…"). 인용 부호 하나로 끝까지 감싼 낱말 목록·CSV는 아니다:
# 따옴표 안에 문장 끝 부호가 있거나, 닫는 따옴표 뒤로 서술이 이어져야 한다.
SPOKEN_LINE = re.compile(r'^\s*(?:“[^”]*(?:[.!?…—,]”|”\s*\S)|"[^"]*(?:[.!?…—,]"|"\s+[^\W\d_])|[「『][^」』]+[」』])')
# 일본어·중국어 희곡의 대사 줄: 이름「대사」. '彼は「はい」'처럼 조사로 끝나는 서술은 화자 이름이 아니다.
CAST_LINE = re.compile(r'^\s*([^\W\d_][^\s「」『』“”。、，,.!?！？：:（()）]{0,11})(?:[（(][^（）()]{1,20}[)）])?[ \u3000]*'
                       r'(?<![はがもをにでと])[「『].+[」』]\s*$')
FENCE = re.compile(r'^\s*(`{3,}|~{3,})')
MARKDOWN_PREFIX = re.compile(r'^\s*(?:>\s*)*(?:#{1,6}\s+|[-*+]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)?')
MARKDOWN_HEADING = re.compile(r'^\s{0,3}#{1,6}\s')
LIST_ITEM = re.compile(r'^\s*(?:>\s*)*(?:[-*+]|\d+[.)])\s+\S')
STAGE = re.compile(r'^\s*\[([^\]\r\n]+)\]\s*$')
# 한중일 글자·전각 문장부호(한글 음절, 가나, 한자, 전각 기호)
_WIDE = '\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3\uf900-\ufaff\uff00-\uffef'
PROTECT = re.compile(
    # 게임·메시지 제어 코드: RPG Maker \N[2] \V[23] \C[4] \I[64] \FS[24] \.  \|  \!  \>  \<  \^  \{  \$ …
    # (문서 설명에 쓰인 '\\N[n]'처럼 역슬래시가 겹친 경우도 통째로)
    r'\\+[A-Za-z]{1,8}(?:\[[^\]\r\n]*\]|<[^>\r\n]*>)?|\\[^\sA-Za-z0-9]|'
    # 줄머리·스위치 키: [BTL_001.enemy] [MENU_001.help] [祭りの手掛かり_01]=ON
    r'\[[^\[\]\s]*?(?:_\d+|[A-Za-z0-9]\.[A-Za-z]\w*)[^\[\]\s]*\](?:=[A-Za-z0-9_.-]+)?|'
    # 시스템 태그와 내부 식별자: [SYSTEM] [SCENE 01] [BGM:battle1] PENDING_REVIEW MAX_HP MK-04 CELOG-001
    # 경계는 ASCII로 판단한다(파이썬 \w는 한중일 글자도 포함해 'CELOG-001を'를 놓쳤다).
    r'\[[A-Z][A-Z0-9_]*(?:[ -][A-Z0-9][A-Z0-9_]*)*(?:\s*[:=][^\]\r\n]*)?\]|'
    r'(?<![A-Za-z0-9_-])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?![A-Za-z0-9-])|'
    r'(?<![A-Za-z0-9_-])[A-Z]{1,6}-\d+[A-Z0-9-]*(?![A-Za-z0-9_-])|'
    # 설정·시스템 값: archive_session=MK-04, status=PENDING_REVIEW, mode="fast"
    # 값은 ASCII 식별자 문자까지만(전각 쉼표·한중일 글자가 이어져도 삼키지 않는다)
    # 문장 끝의 마침표·쌍점은 값에 넣지 않는다(번역문이 'LW-19。'를 'LW-19.'로 끝맺어도 같은 값).
    r'(?<![A-Za-z0-9_.-])[A-Za-z_][A-Za-z0-9_.-]*=(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|[A-Za-z0-9_.:/@+%-]*[A-Za-z0-9_/@+%-])|'
    # 치환 토큰과 RPG Maker 인자: %%TOKEN%%  %1 %2  printf %0.3f %-5d
    r'%%[A-Za-z_]\w*%%|(?<![A-Za-z0-9%])%\d+(?![\d$.A-Za-z])|'
    r'`[^`\r\n]+`|'
    # HTML 주석, Markdown 각주·참조 정의 라벨, 수식
    r'<!--.*?-->|\[\^[^\]\r\n]+\]|^\[[^\]\r\n]+\]:|'
    r'(?<![\w$])\$(?=[^\s$\d])[^$\r\n]*?[^\s$]\$(?![\w$])|'
    # i18n 변수: Ruby %{x}, vue-i18n @:key, i18next $t(key), [[x]], Laravel :name, react-i18next <0>
    r'%\{[\w.]+\}|@:[\w.]+|\$t\([^)\r\n]*\)|\[\[[^\[\]\r\n]+\]\]|'
    r'(?<![\w:/@.]):[A-Za-z_]\w*(?!:)|</?\d+\s*/?>|'
    # Markdown 링크/이미지 대상: [글자](대상 "제목") 과 참조형 [글자][id]
    r'(?<=\])\((?:[^()\s]|\([^()\s]*\))+(?:\s+"[^"\r\n]*")?\)|(?<=\])\[[^\[\]\r\n]{1,60}\]|'
    # 끝의 문장부호와 바로 붙은 한중일 글자(번역문 조사 '…/help에', 일본어 '…jp）で作られました')는
    # 주소가 아니다. 주소 속 한중일 글자는 보통 퍼센트 인코딩된다.
    r'https?://[^\s<>\]）)' + _WIDE + r']*[^\s<>\]).,;:!?' + _WIDE + r']|'
    # 자막 서식 태그 {\an8} {\i1}
    r'\{\\[^{}\r\n]*\}|'
    r'\{\{[^{}\r\n]+\}\}|\$\{[^{}\r\n]+\}|(?<!\{)\{[\w.:-]+\}(?!\})|'
    r'%\([\w.:-]+\)[sdif]|(?<!%)%(?:\d+\$)?[-+ #0]*\d*(?:\.\d+)?[sdifeEgGxXu](?![A-Za-z])|'
    # 인라인 코드·후리가나 요소는 내용까지 통째로(HTML·Markdown 속 <code>x()</code>, <rt>かんじ</rt>)
    r'<(?P<raw>(?i:code|kbd|samp|var|rt|rp))\b[^<>\r\n]*>[^<\r\n]*</(?P=raw)>|'
    r'<\/?[A-Za-z][^<>\r\n]*>|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|'
    r'&(?:[A-Za-z][\w]+|#(?:\d+|x[\da-fA-F]+));|'
    r'(?:[A-Za-z]:\\|\.\.?/)(?:(?![가-힣])[\w.\\/\-])*(?:(?![가-힣])[\w\\/\-])|'
    # 비밀번호·코드명·좌석/게이트 번호처럼 글자 뒤에 숫자가 붙은 낱말: X7-Delta R2-D2 hunter2 B12 PS5
    # (음역하면 'X7-델타'처럼 값이 바뀐다). 서수 1st·단위 5km·Q3·A4처럼 숫자로 시작하거나 두 글자인
    # 말은 번역될 수 있으므로 넣지 않는다. 경계는 ASCII로 판단해 'X7-Deltaを'도 잡는다.
    r'(?<![A-Za-z0-9_@./\\-])(?=[A-Za-z0-9-]{3})[A-Za-z]+\d[A-Za-z0-9]*(?:-[A-Za-z0-9]+)*'
    r'(?![A-Za-z0-9_@\\-]|\.[A-Za-z0-9])', re.UNICODE)
# 자막의 시각 표기(6:45, 18:30, 1:02:03)는 원문 그대로 둔다: 자막 줄이 짧게 유지되고 '오후 6시'처럼
# 원문에 없는 오전·오후를 지어내는 일이 없다. 큐 시간 줄(00:00:01,000 -->)은 애초에 번역 대상이 아니다.
CLOCK_TIME = re.compile(r'(?<![\d:.,])\d{1,2}:\d{2}(?::\d{2})?(?![\d:]|[.,]\d)')


def keeps_clock_times(doc) -> bool:
    """자막 문서인가(시각 표기를 원문 그대로 보호할 대상)."""
    return doc.suffix in ('.srt', '.vtt') or doc.selected == 'subtitle'
# ICU MessageFormat({n, plural, one {...} other {...}}): 뼈대(머리·선택자·닫는 괄호·#)만 보호하고
# 안쪽 문장은 번역한다. 선택자(one/other/male…)를 번역하면 메시지가 깨진다.
ICU_HEADER = re.compile(r'\{\s*\w+\s*,\s*(?:plural|select|selectordinal)\s*,')
ICU_PROTECT = re.compile(
    r'\{\s*\w+\s*,\s*(?:plural|select|selectordinal)\s*,(?:\s*offset:\d+)?|'
    r'(?:=\d+|[A-Za-z_]\w*)\s*\{(?=[^{}]*\})|\}|#|' + PROTECT.pattern, re.UNICODE)
PROTECTED_TOKEN = re.compile(r'__LOCALAI_KEEP_[0-9a-f]{8}_\d{4}__')
# 원문이 한중일 언어일 때: 라틴 문자가 든 토큰(필드명·식별자·장비명·버전·단위)은 모두 원형 유지.
# 예) frame_id  HX-ASTRAL-GNSS/TS-07  R3.2  TAI+00:00  σ_phase  μGal  m/s²  0x04  Nereid-C4  TRACKING
# 그리스 문자(α β Δ σ μ …)와 마이크로 기호(µ)는 수식·단위 기호로 함께 다룬다.
_SYMBOL = 'A-Za-z0-9_\u0370-\u03ff\u00b5'
CJK_LATIN = re.compile(
    r'(?<![' + _SYMBOL + r'])(?=[' + _SYMBOL + r'.+/:^²³-]*[A-Za-z\u0370-\u03ff\u00b5])'
    r'[' + _SYMBOL + r']+(?:[.+/:^-][' + _SYMBOL + r'²³]+)*[²³]?')
SYSTEM_TAG = re.compile(r'\[[A-Z][A-Z0-9_]*(?:[ -][A-Z0-9][A-Z0-9_]*)*(?:\s*[:=][^\]\r\n]*)?\]')
IDENTIFIER = re.compile(r'[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[A-Z]{1,6}-\d+[A-Z0-9-]*')


def system_context(source: str, term: str) -> bool:
    """식별자가 문서 어딘가에서 시스템 값 자리(=, :, 괄호·꺾쇠 안, JSON 값 전체)에 쓰였는가.
    그런 식별자는 용어집에 있어도 번역하지 않는다(문장 속 고유명사로만 쓰인 것만 번역 허용)."""
    word = re.escape(term)
    return bool(re.search(r'(?:[=:：]\s*|[\[<{(/]\s*)' + word + r'(?![\w-])', source)
                or re.search(r'(?<![\w-])' + word + r'\s*[=\]>)}/]', source)
                or re.search(r'"\s*' + word + r'\s*"', source))
# 번역 전후 개수가 같아야 하는 구조 기호(괄호·꺾쇠·강조·코드·수식 표시)
STRUCTURE_MARKS = ('{', '}', '[', ']', '<', '>', '**', '~~', '`', '\\')  # $는 '$5→5달러'처럼 정상 변환이 있어 제외
SAFE_JSON_KEYS = frozenset({
    'id', 'uuid', 'guid', 'key', 'api_key', 'url', 'uri', 'href', 'link', 'path', 'filename', 'file',
    'command', 'cmd', 'code', 'source', 'src', 'script', 'hash', 'checksum', 'version',
    'type', 'kind', 'mime', 'language', 'lang', 'locale', 'model', 'token', 'slug', 'reference',
    'regex', 'pattern', 'expression', 'query', 'sql', 'function', 'method', 'status', 'state',
    'mode', 'color', 'colour', 'icon', 'image', 'img', 'class', 'classname', 'style', 'format',
    'unit', 'encoding', 'charset', 'timezone', 'date', 'time', 'timestamp', 'email', 'phone',
    'action', 'event', 'role', 'permission', 'scope', 'target', 'route', 'template', 'variant',
    'note', 'meta', 'plugin', 'plugins', 'filename', 'battleback1name', 'battleback2name',
    'charactername', 'facename', 'battlername', 'parallaxname', 'tilesetnames', 'animationname',
})
# RPG Maker MV/MZ 이벤트 명령: 화면에 보이는 문장만 번역한다. 그 밖의 명령(스크립트 355/655,
# 플러그인 356/357, 주석 108/408, 그림·소리 파일 이름 등)의 parameters는 절대 건드리지 않는다.
# 값: 번역할 parameters 위치(None = 모든 문자열)
LABEL_KEYS = ('name', 'title', 'displayName', 'questName', 'itemName')
RPG_TEXT_COMMANDS = {401: None, 405: None, 102: (0,), 402: (1,), 101: (4,), 320: (1,), 324: (1,), 325: (1,)}
# 'user_id' 'imageUrl' 'file-path' 처럼 식별자 성격의 접미사가 붙은 키
SAFE_JSON_KEY_SUFFIX = re.compile(
    r'(?:^|[_\-.])(?:id|ids|url|urls|uri|path|paths|key|hash|code|type|slug|token|ref|src|file|dir|'
    r'ext|mime|class|color|icon|at|date|time|format|status|mode)$'
    r'|[a-z0-9](?:Id|Ids|URL|Url|Uri|Path|Key|Hash|Code|Type|Slug|Token|Ref|Src|File|Dir|Class|'
    r'Color|Icon|At|Date|Time|Format|Status|Mode)$')
# 열거형·식별자처럼 보이는 값: active, dark-mode, en_US, fontSize, MAX_SIZE, #fff, 2026-01-01, v1.2.3, text/plain
IDENTIFIER_VALUE = re.compile(
    r'[a-z0-9]+(?:[_\-.][a-z0-9]+)*|[a-z]+(?:[A-Z][a-z0-9]*)+|[A-Za-z]{2}[_-][A-Z]{2}|'
    r'[A-Z0-9]+(?:_[A-Z0-9]+)+|#[0-9a-fA-F]{3,8}|v?\d+(?:\.\d+)+[\w.-]*|'
    r'\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?|[\w.+-]+/[\w.+-]+')
_STOPWORDS = frozenset({'the', 'a', 'an', 'is', 'are', 'was', 'of', 'to', 'and', 'or', 'what',
                        'he', 'she', 'it', 'you', 'i', 'we', 'they', 'that', 'this', 'in', 'on'})
_CODE_LINE = re.compile(
    r'\s*(?:#!|#include\b|//|/\*|\*/'
    r'|(?:async\s+)?def\s+[A-Za-z_]\w*\s*\(|class\s+[A-Za-z_]\w*\s*[(:{]'
    r'|from\s+[\w.]+\s+import\s+\S|import\s+[\w.]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+)*\s*;?\s*$'
    r'|import\s+.+\s+from\s+[\'"]|(?:const|let|var)\s+[\w$]+\s*=|function\s*[\w$]*\s*\('
    r'|return\b[^\r\n]*;\s*$|return\s*$|(?:public|private|protected|static)\b[^\r\n]*[;{]\s*$'
    r'|(?:>>>|\$|PS [A-Za-z]:\\[^>\r\n]*>)\s|(?:\./|~/)\S'
    r'|[A-Za-z_][\w.]*\([^\r\n]*\)\s*;?\s*$|[{}\[\]()<>;,]+\s*$)')
_CONTROL = re.compile(r'\s*(if|elif|while|for|with|try|except|else|catch|switch|finally|do)\b([^\r\n]*?)([:{])\s*$')
_SHELL = re.compile(r'\s*(?:pip3?|uv|npm|npx|yarn|pnpm|git|docker|curl|wget|python3?|node|sudo|'
                    r'powershell|winget|choco|ollama|cd|mkdir)\s+(\S.*)$')
_ASSIGN = re.compile(r'\s*[A-Za-z_][\w.\[\]\'"]*\s*(?:[+\-*/%]?=)(?!=)\s*(\S.*)$')


def looks_like_code(line: str) -> bool:
    """한 줄이 코드/명령처럼 보이는지 보수적으로 판단한다. 문장(산문)은 False가 되도록 한다."""
    if _CODE_LINE.match(line):
        return True
    control = _CONTROL.match(line)
    if control:
        keyword, rest, end = control.groups()
        rest = rest.strip()
        # 'for example:' 'if you want:' 같은 문장은 연산자/괄호가 없다.
        if not rest or end == '{' or re.search(r'[()=<>!\[\].]|\bin\b|\bas\b', rest) or \
                rest in ('True', 'False', '1'):
            return True
    # JSON/설정 조각의 "키": 값 줄
    if re.match(r'\s*"[^"\r\n]+"\s*:\s*(?:"|-?\d|true\b|false\b|null\b|\{|\[)', line):
        return True
    shell = _SHELL.match(line)
    if shell and re.search(r'&&|\|\||(?:^|\s)\|(?:\s|$)|(?:^|\s)(?:\.{1,2}|~)/|(?:^|\s)--?[A-Za-z]|\$\w',
                           shell.group(1)):
        return True                      # 셸 연산자·경로·옵션이 있으면 문장 길이와 무관하게 명령
    if shell:
        rest = shell.group(1).rstrip()
        if not rest.endswith(('.', '!', '?')) and (rest.startswith('-') or len(rest.split()) <= 4) \
                and not any(word.lower() in _STOPWORDS for word in rest.split()):
            return True
    assign = _ASSIGN.match(line)
    if assign:
        rest = assign.group(1).rstrip()
        words = rest.split()
        if rest.endswith((';', ',', '{', '[', '(')) or (
                len(words) <= 3 and not rest.endswith(('.', '!', '?'))
                and not any(word.lower().strip('.,') in _STOPWORDS for word in words)):
            return True
    return False


def cast(source: str) -> frozenset:
    """이름「대사」 줄로 적은 대본의 등장인물. 되풀이해 말하는 인물이 없으면 대본으로 보지 않는다."""
    lines = [line for line in source.splitlines() if line.strip()]
    names = Counter(match[1] for match in map(CAST_LINE.match, lines) if match)
    return frozenset(names) if sum(names.values()) >= max(3, len(lines) * .3) and max(names.values()) > 1 else frozenset()


def speaker_prefix(text: str):
    """대본 화자 접두어(예: 'Alice: ')의 match를 반환한다. 문서 라벨이면 None."""
    match = SPEAKER.match(text)
    if not match or NOT_SPEAKER.fullmatch(match.group(1).strip()):
        return None
    return match


@dataclass(frozen=True)
class Segment:
    start: int
    end: int
    text: str
    json_string: bool = False
    # 모델에 함께 보낼 문맥(구조에서 얻은 것): JSON 대사의 화자, 아이템·퀘스트 등 소속 항목 이름
    speaker: str = ''
    section: str = ''
    # 원문·번역 칸 짝: start~end(번역 칸)에 text(옆 원문 칸)의 번역을 쓴다. 값은 그 칸의 기존 내용.
    # None이면 제자리 번역(start~end의 원문을 번역문으로 바꾼다).
    replaces: str | None = None
    # CSV/TSV 칸: 구분자(쓸 때 필요한 만큼 따옴표로 감싼다)와 원래 따옴표로 감싸져 있었는지
    cell: str = ''
    quoted: bool = False
    # 구조상 대사 흐름: (무리, 순번). 무리가 같고 순번이 하나 차이인 이웃 구간은 한 문장이 이어질 수
    # 있다(RPG Maker 한 메시지 창의 401 줄들, 대사 객체 배열의 같은 칸, 표의 같은 열·같은 화자 줄).
    # 무리의 첫 값이 STRONG_ONLY_FLOW면 쉼표·소문자 시작처럼 분명한 신호가 있을 때만 잇는다.
    flow: tuple | None = None


# 절 제목: Markdown 제목, Chapter/Scene, 추출 텍스트의 '===== [BTL_001] 廃機関区 =====' 같은 구획 줄.
# '◆第二章'은 제목이지만 RPG 이벤트 추출의 '◆顔グラフィック：…'·'◆文章：…'(명령 이름 + 쌍점)은 줄마다 붙는
# 명령이라 절 제목이 아니다(예전에는 대사마다 바로 앞 명령 줄이 절 이름으로 들어갔다).
_HEADING=re.compile(r'^\s*(?:#{1,6}\s+|={3,}|-{3,}\s*\S|◆(?![^\r\n:：]{1,24}[:：])|Chapter\s+\d+|Scene\s+\d+'
                    r'|\[Scene\s+\d+\])',re.I)


@dataclass(frozen=True)
class Document:
    source: str
    suffix: str
    detected: str
    selected: str
    segments: tuple[Segment, ...]
    # 대본·자막 줄머리의 화자 이름표('ハロルド：'의 'ハロルド'). 대사와 따로 번역한다(같은 이름은 한 번).
    labels: tuple[Segment, ...] = ()


    @cached_property
    def headings(self):
        # Keep positions and short labels only, scoped to this document.
        return [(match.end(), match.start(), match[0].strip(' =-#\t')[:120])
                for match in NONBLANK_LINE.finditer(self.source) if _HEADING.match(match[0])]

    @cached_property
    def cast(self):
        return cast(self.source)

    @cached_property
    def text_command(self):
        counts = Counter(m[1] for m in re.finditer(r'(?m)^[ \t]*◆([^\r\n:：]{1,24})[:：]', self.source))
        return counts.most_common(1)[0][0] if counts else None


def speaker_of(doc, segment) -> str:
    """구간을 말하는 인물: 구조에 적힌 화자, 줄머리 'Alice: ', 이름「대사」 순으로 찾는다. 없으면 ''."""
    if getattr(segment, 'speaker', ''):
        return segment.speaker
    if not hasattr(segment, 'start'):
        return ''
    start = doc.source.rfind('\n', 0, segment.start) + 1
    match = speaker_prefix(doc.source[start:segment.start])
    if not match and getattr(doc, 'cast', None):
        match = CAST_LINE.match(segment.text)
    return match.group(1).strip() if match else ''


@dataclass(frozen=True)
class Piece:
    segment_index: int
    text: str
    after: str
    # 문장이 joins만큼 뒤의 단위로 이어진다 / joined만큼 앞의 단위에서 이어져 온다(0이면 없음, 대개 1).
    # following: 이어지는 단위의 글(보호 토큰은 뺀 문맥용). 줄 구조는 그대로 두고 번역 때 문맥으로만
    # 쓴다(continuations).
    joins: int = 0
    joined: int = 0
    following: str = ''


def detect(source: str, suffix: str) -> str:
    suffix = suffix.lower()
    if suffix == '.json' or suffix in TABLES:
        return 'structured'
    lines = []
    for match in NONBLANK_LINE.finditer(source):
        if match.group().strip():
            lines.append(match.group())
            if len(lines) >= 180:
                break
    if suffix in ('.srt', '.vtt') or sum(bool(TIMESTAMP.match(x)) for x in lines) >= 2 or \
            sum(bool(TIMECODE_PREFIX.match(x)) for x in lines) >= max(2, len(lines) // 2):
        return 'subtitle'
    speakers = sum(bool(speaker_prefix(line)) for line in lines)
    if speakers >= 2 and speakers / max(1, len(lines)) >= .16:
        return 'script'
    if speakers == 1 and any(STAGE.fullmatch(x) for x in lines):
        return 'script'
    codes = sum(bool(looks_like_code(x) or FENCE.match(x)) for x in lines)
    if codes >= 3 and codes / max(1, len(lines)) >= .25:
        return 'code'
    # 따옴표로 시작하는 대사 줄이 이어지는 글은 이야기다. 일반 문서로 보면 말투·욕설 보존 지침이 빠지고,
    # 상황이 다른 짧은 대답("Fine.")이 같은 번역으로 재사용된다.
    spoken = sum(bool(SPOKEN_LINE.match(x)) for x in lines)
    if spoken >= 3 and spoken / max(1, len(lines)) >= .15 or cast(source):
        return 'novel'
    return 'general'


def _trim_span(source: str, start: int, end: int, code_filter: bool = True) -> Segment | None:
    value = source[start:end]
    left = len(value) - len(value.lstrip(' \t'))
    start += left
    end = start + len(value[left:].rstrip(' \t'))
    value = source[start:end]
    if value and any(x.isalpha() for x in value) and not (code_filter and looks_like_code(value)):
        return Segment(start, end, value)
    return None


def _table_cells(source: str, start: int, end: int, code_filter: bool):
    line = source[start:end]
    if re.fullmatch(r'\s*\|?\s*[:\- ]+\|[:\-| ]+\s*\|?\s*', line):
        return []
    # 인라인 코드 안의 '|'는 칸 구분자가 아니다.
    ticks = [False] * len(line)
    for code in re.finditer(r'`[^`]*`', line):
        for i in range(code.start(), code.end()):
            ticks[i] = True
    positions = ([-1] + [i for i, char in enumerate(line)
                         if char == '|' and not ticks[i] and (i == 0 or line[i - 1] != '\\')]
                 + [len(line)])
    items = []
    for i in range(len(positions) - 1):
        candidate = _trim_span(source, start + positions[i] + 1, start + positions[i + 1], code_filter)
        if candidate:
            items.append(candidate)
    return items


def _plain(source: str, suffix: str, stage: bool, kind: str, labels=None, auto=False) -> list[Segment]:
    segments = []
    fenced = None
    markdown = suffix in ('.md', '.markdown')
    subtitle_file = suffix in ('.srt', '.vtt')
    in_frontmatter = markdown and source.startswith(('---\n', '---\r\n'))
    block = None
    # 코드 판별은 코드가 섞일 수 있는 문서에만 쓴다. 자막·대본·소설의 대사를 코드로 오인하지 않는다.
    # 자동 감지로 소설이 된 글은 코드가 섞인 문서일 수 있어 일반 문서처럼 코드 줄을 거른다(auto).
    code_filter = (kind in ('general', 'code', 'structured') or auto and kind == 'novel') and not subtitle_file
    dialogue = kind in ('script', 'subtitle') or subtitle_file
    last_blank, in_list, in_comment = True, False, False
    json_block = None

    def add(segment):
        if segment:
            segments.append(segment)
            if len(segments) > MAX_SEGMENTS:
                raise ValueError('Document contains too many translation segments')

    for line_match in LINE.finditer(source):
        raw = line_match.group()
        if not raw:
            continue
        line = raw.rstrip('\r\n')
        stripped = line.strip()
        previous_blank, last_blank = last_blank, not stripped
        if in_frontmatter:
            if line_match.start() > 0 and stripped in ('---', '...'):
                in_frontmatter = False
            continue
        if subtitle_file and not stripped:
            block = None
            continue
        if suffix == '.vtt':
            # Only a block's first line can be metadata or a cue identifier.
            # Never search across the blank separator into the following cue.
            if previous_blank and (stripped in ('STYLE', 'REGION', 'NOTE') or
                                   stripped.startswith(('NOTE ', 'NOTE\t'))):
                block = stripped
            if block:
                continue
            if line_match.start() == 0 and stripped.split(maxsplit=1)[0] == 'WEBVTT':
                continue
            if previous_blank and not TIMESTAMP.match(line):
                next_line = NONBLANK_LINE.match(source, line_match.end())
                if next_line and TIMESTAMP.match(next_line.group()):
                    continue
        if suffix in ('.txt', '.md', '.markdown'):
            fence = FENCE.match(line)
            if fence:
                marker = fence.group(1)
                if fenced is None:
                    fenced = marker
                    # ```json 블록은 JSON 규칙으로: 키·식별자 값은 그대로, 설명 문장 값만 번역한다.
                    json_block = line_match.end() if line[fence.end():].strip().lower() == 'json' else None
                elif marker[0] == fenced[0] and len(marker) >= len(fenced):
                    fenced = None
                    if json_block is not None:
                        body = source[json_block:line_match.start()]
                        try:
                            json.loads(body)
                            parser = _JSON(source)
                            parser.value(json_block + len(body) - len(body.lstrip()))
                            for item in parser.result:
                                add(item)
                        except (ValueError, IndexError, RecursionError):
                            pass           # 올바른 JSON이 아니면 코드로 보고 그대로 둔다
                continue
            if fenced:
                continue
        if not stripped or TIMESTAMP.match(line) or (suffix == '.srt' and stripped.isdecimal()):
            continue
        # 줄머리 시간표시는 구조로 보고 번역 대상에서 뺀다(모델이 숫자를 바꾸지 못하게).
        base = line_match.start()
        timecode = TIMECODE_PREFIX.match(line)
        if timecode:
            base += timecode.end()
            line = line[timecode.end():]
            stripped = line.strip()
            if not stripped:
                continue
        if markdown:
            # 여러 줄에 걸친 HTML 주석은 통째로 건너뛴다(한 줄 주석은 보호 토큰으로 처리).
            if in_comment:
                if '-->' in line:
                    in_comment = False
                continue
            if '<!--' in line and '-->' not in line[line.index('<!--'):]:
                in_comment = True
                if not line[:line.index('<!--')].strip():
                    continue
                line = line[:line.index('<!--')].rstrip()
                stripped = line.strip()
            indented = line.startswith(('    ', '\t'))
            if LIST_ITEM.match(line):
                in_list = True
            elif indented:
                # 목록 밖에서 빈 줄 뒤에 오는 들여쓰기만 코드 블록이다. 하위 목록·이어지는 문단은 번역한다.
                if not in_list and previous_blank:
                    continue
            elif previous_blank or MARKDOWN_HEADING.match(line):
                in_list = False
            if '|' in line and line.count('|') >= 2:
                for cell in _table_cells(source, base, base + len(line),
                                         code_filter):
                    add(cell)
                continue
        direction = STAGE.fullmatch(line)
        if direction and SYSTEM_TAG.fullmatch(line.strip()):
            continue                     # '[SCENE 01]' '[SYSTEM]' 같은 시스템 태그 줄은 번역하지 않는다
        if direction and dialogue and not stage:
            continue
        if kind == 'code' and not (markdown and MARKDOWN_HEADING.match(line)) and \
                re.match(r'^\s*(?:#|//|/\*|\*(?!\*)|--|;)', line):
            continue
        if not direction and code_filter and looks_like_code(line):
            continue
        start, end = base, base + len(line)
        if direction:
            start += line.index('[') + 1
            end = base + line.rindex(']')
        else:
            prefix = MARKDOWN_PREFIX.match(line) if markdown else None
            if prefix:
                start += prefix.end()
            speaker = speaker_prefix(source[start:end]) if dialogue else None
            if speaker:
                if labels is not None:
                    name_start = start + speaker.start(1)
                    labels.append(Segment(name_start, name_start + len(speaker.group(1)), speaker.group(1)))
                start += speaker.end()
        add(_trim_span(source, start, end, code_filter and not direction))
    if fenced:
        raise ValueError('Unclosed Markdown/code fence; refusing ambiguous translation')
    return segments


def _json_skip(key: str, value: str) -> bool:
    """번역하면 프로그램 동작이 바뀔 수 있는 JSON 문자열 값인지 판단한다."""
    return _key_skip(key) or _value_skip(value)


def _key_skip(key: str) -> bool:
    """식별자·경로·설정 성격의 키(칸 이름)."""
    return key.lower() in SAFE_JSON_KEYS or bool(SAFE_JSON_KEY_SUFFIX.search(key))


def _value_skip(value: str) -> bool:
    """글자가 없거나 식별자·코드처럼 생긴 값."""
    value = value.strip()
    if not any(x.isalpha() for x in value):
        return True
    return bool(PROTECT.fullmatch(value) or IDENTIFIER_VALUE.fullmatch(value))


class _JSON:
    def __init__(self, source, target=''):
        self.source, self.decoder, self.result = source, json.JSONDecoder(), []
        self.target = target      # 번역 언어 코드: {"jp": …, "ko": ""} 에서 채울 칸을 고른다
        self.labels = []          # 객체마다 이름표(name/title/displayName) — 안쪽 문장의 소속 문맥
        self.speaker = ''         # RPG Maker: 직전 101(대화 시작)의 화자
        self.message, self.line = 0, 0   # RPG Maker: 메시지 창 번호와 그 안의 줄 번호(401·405)
        self.element = None       # 지금 읽는 값이 배열의 몇 번째 원소인가: (배열 위치, 순번)

    def space(self, pos):
        while pos < len(self.source) and self.source[pos].isspace():
            pos += 1
        return pos

    def value(self, pos, key=''):
        pos = self.space(pos)
        source = self.source
        element, self.element = self.element, None
        if source[pos] == '{':
            start = pos
            pos = self.space(pos + 1)
            code, parameters = None, None
            self.labels.append('')
            first, fields = len(self.result), []
            while source[pos] != '}':
                name, pos = self.decoder.raw_decode(source, pos)
                pos = self.space(pos)
                if source[pos] != ':':
                    raise ValueError('Invalid JSON field separator')
                if name == 'parameters' and self.source[self.space(pos + 1)] == '[':
                    pos, parameters = self.parameters(pos + 1)
                else:
                    if name == 'code':
                        literal, _end = self.decoder.raw_decode(source, self.space(pos + 1))
                        code = literal if isinstance(literal, int) and not isinstance(literal, bool) else None
                    value_start = self.space(pos + 1)
                    begin = len(self.result)
                    pos = self.value(pos + 1, str(name))
                    fields.append((str(name), value_start, pos, begin, len(self.result)))
                    if name in LABEL_KEYS and source[value_start] == '"':
                        label = json.loads(source[value_start:pos])
                        if isinstance(label, str) and label.strip():
                            self.labels[-1] = label.strip()[:80]
                pos = self.space(pos)
                if source[pos] != ',':
                    break
                pos = self.space(pos + 1)
            self.labels.pop()
            if parameters is not None and code is not None:
                self.filter_command(code, parameters)
                self.message_flow(code, parameters)
                if code == 101:            # 대화 시작: 이후 401 대사의 화자(MZ 이름 칸, 없으면 첫 값)
                    values = json.loads(source[start:pos + 1]).get('parameters') or []
                    # 이름 칸은 앞사람의 대사가 아니다: 화자를 떼어 같은 이름을 한 번만 번역하게 한다.
                    for _index, begin, end in parameters:
                        for number in range(begin, min(end, len(self.result))):
                            self.result[number] = replace(self.result[number], speaker='')
                    names = [v for v in (values[4:5] + values[:1]) if isinstance(v, str) and v.strip()]
                    self.speaker = names[0].strip()[:40] if names else ''
                elif code == 0:                # 이벤트 명령 목록 끝: 화자 초기화
                    self.speaker = ""
            if len(fields) >= 2:
                self.pair(fields, first)
            if element is not None and code is None:
                self.object_flow(fields, first, element)
            return pos + 1
        if source[pos] == '[':
            array, index = pos, 0
            pos = self.space(pos + 1)
            while source[pos] != ']':
                self.element = (array, index)
                index += 1
                pos = self.value(pos, key)
                pos = self.space(pos)
                if source[pos] != ',':
                    break
                pos = self.space(pos + 1)
            return pos + 1
        literal, end = self.decoder.raw_decode(source, pos)
        if isinstance(literal, str) and not _json_skip(key, literal):
            section = next((label for label in reversed(self.labels) if label and label != literal), '')
            # 문자열 배열의 이웃 원소({"lines": ["…if he", "came back…"]}). 선택지·태그 목록일 수도 있어
            # 분명한 신호가 있을 때만 잇는다. RPG Maker 명령 인자는 message_flow가 다시 정한다.
            flow = ((STRONG_ONLY_FLOW, element[0], key), element[1]) if element and key != 'parameters' else None
            self.result.append(Segment(pos, end, literal, True, self.speaker if key == 'parameters' else '',
                                       section, flow=flow))
            if len(self.result) > MAX_SEGMENTS:
                raise ValueError('Document contains too many JSON string values')
        return end


    def pair(self, fields, first):
        """한 객체 안의 원문 → 번역 칸 짝({"Original": "…", "Translate": ""}): 원문은 그대로 두고
        번역 칸에 원문의 번역을 쓴다. 이미 번역이 들어 있는 칸은 원문·번역 모두 건드리지 않는다."""
        source = self.source
        # 문자열·null 값만 짝 후보(객체·배열·숫자 칸은 이름이 맞아도 번역 칸이 아니다)
        names = [name if source[start] == '"' or source.startswith('null', start) else ''
                 for name, start, _end, _b, _e in fields]
        if not any(bilingual.classify(name).role for name in names):
            return
        values = {}

        def literal(index):
            if index not in values:
                _name, start, end, _b, _e = fields[index]
                values[index] = json.loads(source[start:end]) if names[index] else None
            return values[index]

        def blank(index, sources):
            current = literal(index)
            return 1.0 if not current or not current.strip() or current in [literal(i) for i in sources] else 0.0

        pairs, _missing = bilingual.pair_fields(names, self.target, blank)
        if not pairs:
            return
        speaker = next((text.strip()[:40] for pair in pairs if pair.speaker for i in pair.sources
                        if isinstance(text := literal(i), str) and text.strip()), '') or self.speaker
        section = next((label for label in reversed(self.labels) if label), '')
        drop, added = set(), []
        for pair in pairs:
            original = next((text for i in pair.sources if isinstance(text := literal(i), str) and text.strip()), '')
            if not original or _value_skip(original):
                continue
            # 원문 칸이 제자리 번역되지 않게, 번역 칸의 기존 구간도 함께 뺀다.
            for index in pair.sources + (pair.target,):
                drop.update(range(fields[index][3], fields[index][4]))
            current = literal(pair.target)
            if current and current.strip() and current not in [literal(i) for i in pair.sources]:
                continue
            _name, start, end, _b, _e = fields[pair.target]
            added.append(Segment(start, end, original, True, '' if pair.speaker else speaker, section,
                                 replaces=current or ''))
        if drop or added:
            kept = [item for number, item in enumerate(self.result[first:], first) if number not in drop]
            self.result[first:] = sorted(kept + added, key=lambda item: item.start)

    def parameters(self, pos):
        """'parameters' 배열을 읽으며 각 위치에서 나온 번역 구간 범위를 기억한다."""
        pos = self.space(pos)
        spans, index = [], 0
        pos = self.space(pos + 1)
        while self.source[pos] != ']':
            begin = len(self.result)
            pos = self.value(pos, 'parameters')
            spans.append((index, begin, len(self.result)))
            index += 1
            pos = self.space(pos)
            if self.source[pos] != ',':
                break
            pos = self.space(pos + 1)
        return pos + 1, spans

    def message_flow(self, code, spans):
        """RPG Maker: 한 메시지 창(101 뒤의 401 줄들, 105 뒤의 405 줄들)의 줄을 한 흐름으로 묶는다.
        다른 명령이 끼면 흐름이 끊긴다. 선택지(102) 같은 다른 명령의 문자열은 흐름에 넣지 않는다."""
        if code in (401, 405):
            flow = ('message', self.message)
            for _index, begin, end in spans:
                for number in range(begin, min(end, len(self.result))):
                    self.result[number] = replace(self.result[number], flow=(flow, self.line))
                    self.line += 1
            return
        self.message, self.line = self.message + 1, 0
        for _index, begin, end in spans:
            for number in range(begin, min(end, len(self.result))):
                if self.result[number].flow is not None:
                    self.result[number] = replace(self.result[number], flow=None)

    def object_flow(self, fields, first, element):
        """대사 객체 배열([{"speaker": "A", "text": "…"}, …]): 이웃 객체의 같은 문자열 칸은 같은 화자일 때
        한 흐름이다. 이름표 칸(name·title …)은 흐름이 아니다."""
        source = self.source
        speaker = ''
        for name, start, end, _begin, _end in fields:
            if source[start] == '"' and bilingual.classify(name).speaker:
                value = json.loads(source[start:end])
                speaker = value.strip()[:40] if isinstance(value, str) else ''
                break
        for number in range(first, len(self.result)):
            item = self.result[number]
            for name, start, end, _begin, _end in fields:
                if start <= item.start < end and name not in LABEL_KEYS and \
                        (source[start] == '"' or source.startswith('null', start)):
                    self.result[number] = replace(item, flow=(('object', element[0], name, speaker), element[1]))
                    break

    def filter_command(self, code, spans):
        """RPG Maker 이벤트 명령이면 화면 문장 위치만 남기고 나머지 구간은 번역 대상에서 뺀다."""
        allowed = RPG_TEXT_COMMANDS.get(code, ())
        if allowed is None:
            return
        drop = set()
        for index, begin, end in spans:
            if index not in allowed:
                drop.update(range(begin, end))
        if drop:
            self.result[:] = [item for number, item in enumerate(self.result) if number not in drop]


def prepare(source: str, suffix: str, *, kind='auto', stage=False, target: str = '') -> Document:
    """target: 번역 언어 코드('ko'). 언어별 칸('jp'·'ko')에서 채울 칸을 고를 때만 쓴다."""
    suffix = suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError('Unsupported file extension: ' + suffix)
    if kind not in TYPES:
        raise ValueError('Unsupported content type: ' + kind)
    if suffix in MARKUP:
        segments = []
        for offset, text in _markup_blocks(source, suffix):
            segments += [Segment(start, end, value) for start, end, value in markup.segments(text, PROTECT, offset)]
            if len(segments) > MAX_SEGMENTS:
                raise ValueError('Document contains too many translation segments')
        # 유형은 태그를 뺀 글로 판단한다(태그 줄이 코드로 보이지 않게).
        detected = detect('\n'.join(segment.text for segment in segments[:400]), '.txt')
        return Document(source, suffix, detected, detected if kind == 'auto' else kind, tuple(segments))
    detected = detect(source, suffix)
    selected = detected if kind == 'auto' else kind
    if suffix == '.json':
        try:
            json.loads(source)
            parser = _JSON(source, target)
            parser.value(0)
        except (RecursionError, IndexError) as exc:
            raise ValueError('Invalid or excessively nested JSON') from exc
        segments = parser.result
    elif suffix in TABLES:
        segments = []
        for offset, text, sep in _tables(source, suffix):
            sep, fills = bilingual.csv_fills(text, suffix, target=target, key_skip=_key_skip,
                                             value_skip=_value_skip, sep=sep)
            segments += [Segment(offset + fill.start, offset + fill.end, fill.text, speaker=fill.speaker,
                                 replaces=fill.replaces, cell=sep, quoted=fill.quoted,
                                 flow=((offset,) + fill.flow[:1], fill.flow[1]) if fill.flow else None)
                         for fill in fills]
            if len(segments) > MAX_SEGMENTS:
                raise ValueError('Document contains too many table cells to translate')
    else:
        labels = []
        segments = _plain(source, suffix, stage, selected, labels, auto=kind == 'auto')
        return Document(source, suffix, detected, selected, tuple(segments), tuple(labels))
    return Document(source, suffix, detected, selected, tuple(segments))


# ── 이어지는 대사 ──
# 자막 큐·대본 줄·게임 메시지 창 줄은 구조를 지키려 한 줄씩 번역하지만, 한 문장이 여러 줄에 걸친 경우가
# 많다('I told him that if he' / 'came back, I'd leave.'). 그런 줄은 따로 옮기면 어순이 다른 언어에서
# 어색하게 끊긴다. 구조상 이웃(같은 문단·큐·메시지 창·대사 흐름)이면서 문장이 끝나지 않은 줄을 찾아
# 번역 때 '다음 줄로 이어짐'을 알린다. 줄 구조(줄 수·칸·큐)는 그대로이고 문맥만 더한다.
STRONG_ONLY_FLOW = 'list'
_CLOSERS = '.!?\u3002\uff01\uff1f\u203c\u2049\u266a\u266b~\uff5e\u300d\u300f\u201d"\u2019\')\uff09]\u3011\u3009\u300b'
_JOINERS = ',\uff0c\u3001;\uff1b'
_TRAILERS = ('...', '\u2026', '\u2025', '\u2014', '\u2013', '--', '-')
_DIALOGUE_DASH = re.compile(r'[-\u2013\u2014]\s')
_LINE_BREAK = re.compile(r'\r\n|\n|\r')


def _bare(text: str) -> str:
    """앞뒤 공백과 보호 토큰(제어 코드 자리)을 뺀 글: 문장이 어떻게 끝나고 시작하는지 볼 때 쓴다."""
    return PROTECTED_TOKEN.sub(' ', text).strip()


def _wordy(text: str) -> bool:
    """문장 조각일 만한 길이인가(낱말 둘 이상 또는 한중일 글자 넷 이상). 'Sword'·'Options' 같은 이름은 아니다."""
    return len(text.split()) >= 2 or len(re.findall('[' + _WIDE + ']', text)) >= 4


def _ending(text: str) -> str:
    """'close'(끝맺음·닫는 인용), 'join'(쉼표·읽점), 'trail'(말줄임·줄표), 'label'(쌍점), 'open'(기호 없음)."""
    if text.endswith(_TRAILERS):
        return 'trail'
    if text[-1] in _JOINERS:
        return 'join'
    if text[-1] in ':\uff1a':
        return 'label'
    return 'close' if text[-1] in _CLOSERS else 'open'


def runs_on(text: str, following: str, weak: bool) -> bool:
    """text 다음에 following이 오면 한 문장이 이어지는가(문장부호·대소문자로만 판단, 낱말 목록 없음).
    weak: 끝맺음 기호 없이 끝난 것만으로도 이어진다고 볼 수 있는가(글쓴이가 문장 끝에 기호를 찍는 흐름)."""
    end, start = _bare(text), _bare(following)
    if not end or not start or _DIALOGUE_DASH.match(start) or SPEAKER.match(start):
        return False                  # '- 응.'처럼 줄표로 시작하거나 'Author: …'처럼 이름표가 붙은 줄은 새 말이다
    kind = _ending(end)
    lower = start[0].isalpha() and start[0].islower()
    resumed = start.startswith(('...', '\u2026', '\u2025'))
    if kind == 'join':
        return True
    if kind == 'trail':
        return lower or resumed       # 'I was going to...' / '...say it.' — 말줄임 뒤 대문자면 말이 끊긴 것
    if kind != 'open':
        return False
    if lower or resumed:
        return True
    # 대본의 인물 이름·장면 제목('STEEL', 'INT. HOUSE - DAY') 뒤의 보통 대사 줄은 이어지는 문장이 아니다.
    # 둘 다 대문자인 줄('CE FILM RELATE DES ÉVÉNEMENTS' / 'QUI ONT EXISTÉ.')은 이어질 수 있다.
    return weak and _wordy(end) and not (shouting(end) and not shouting(start))


def closes_sentence(text: str) -> bool:
    """줄이 끝맺음 기호(마침표·물음표·닫는 인용 등)로 끝나는가. 줄 묶음의 마지막 줄이 이렇게 끝나면 글쓴이가
    문장 끝에 기호를 찍는 흐름이라, 묶음 안의 기호 없는 줄 끝을 이어지는 문장으로 볼 수 있다(runs_on의 weak)."""
    text = _bare(text)
    return bool(text) and _ending(text) == 'close'


def shouting(text: str) -> bool:
    """글자가 둘 이상이고 모두 대문자인가(대본의 인물 이름·장면 제목 줄). 대소문자가 없는 글은 아니다."""
    letters = [char for char in text if char.isalpha()]
    return len(letters) >= 2 and all(char.isupper() for char in letters)


def _plain_links(doc: Document) -> dict[int, tuple[int, bool, bool]]:
    """줄 단위 문서: {구간 i: (i + 1, 빈틈 없이 붙은 줄인가, 약한 신호도 쓰는가)} — i와 i+1이 이웃인 경우만.
    같은 문단의 다음 줄(빈 줄·화자 이름표·목록 기호·제목·지문 없이 바로 이어진 줄)과,
    자막이면 다음 큐(사이에 빈 줄·큐 번호·시간 줄만 있는 경우)가 이웃이다."""
    source, segments = doc.source, doc.segments
    subtitle = doc.suffix in ('.srt', '.vtt') or doc.selected == 'subtitle'
    links = {}
    for index in range(len(segments) - 1):
        current, following = segments[index], segments[index + 1]
        lines = _LINE_BREAK.split(source[current.end:following.start])
        if len(lines) < 2 or lines[0].strip():
            continue                  # 같은 줄의 다음 칸(표) 또는 지문 괄호 ']' 같은 뒷부분이 있다
        # '\r'은 '\n' 뒤에서만 찾는다: CR이 없는 파일에서 처음까지 거슬러 훑으면 줄 수의 제곱으로 느려진다
        # (8만 줄에서 구간 나누기만 1분).
        newline = source.rfind('\n', 0, current.start)
        line_start = max(newline, source.rfind('\r', newline + 1, current.start)) + 1
        if MARKDOWN_HEADING.match(source[line_start:current.start]):
            continue
        lead, cue = lines[-1], False
        timecode = TIMECODE_PREFIX.match(lead)
        if timecode:
            lead, cue = lead[timecode.end():], True
        if not re.fullmatch(r'[\s>]*', lead):
            continue                  # 다음 줄 앞에 화자 이름표·목록 기호·지문 괄호가 있다
        middle = lines[1:-1]
        if middle:
            if not subtitle or not any(TIMESTAMP.match(line) for line in middle):
                continue              # 빈 줄(문단 나눔)이나 건너뛴 줄(지문·코드)이 사이에 있다
            boundary = all(not line.strip() or line.strip().isdecimal() or TIMESTAMP.match(line) or
                           (doc.suffix == '.vtt' and number + 1 < len(middle) and TIMESTAMP.match(middle[number + 1]))
                           for number, line in enumerate(middle))
            if not boundary:
                continue
            cue = True
        links[index] = (index + 1, not (cue and subtitle), True)
    return links


FLOW_LOOKAHEAD = 8   # 대사 객체의 다른 칸(화자 이름 값 등)이 사이에 끼어도 다음 대사를 찾는 거리


def _flow_links(doc: Document) -> dict[int, tuple[int, bool, bool]]:
    """구조에서 정한 흐름(JSON·표): {구간 i: (j, True, 약한 신호도 쓰는가)} — j는 무리가 같고 순번이 하나
    뒤인 구간. 대사 객체의 화자 이름 값처럼 다른 칸이 사이에 낄 수 있어 몇 구간 앞까지 찾는다."""
    links, segments = {}, doc.segments
    for index, segment in enumerate(segments):
        if not segment.flow:
            continue
        for later in range(index + 1, min(len(segments), index + 1 + FLOW_LOOKAHEAD)):
            flow = segments[later].flow
            if flow and flow[0] == segment.flow[0]:
                if flow[1] == segment.flow[1] + 1:
                    links[index] = (later, True, segment.flow[0][0] != STRONG_ONLY_FLOW)
                break
    return links


def continuations(doc: Document, units) -> dict[int, int]:
    """번역 단위(Piece) 가운데 문장이 다른 단위로 이어지는 것: {단위 번호: 이어지는 단위 번호}.
    이어지는 단위는 대개 바로 다음 단위이고, 대사 객체에서는 화자 이름 값 같은 단위를 건너뛸 수 있다.

    구조상 이웃이어야 한다: 한 구간 안에서 줄바꿈 하나로 나뉜 단위(빈 줄은 문단 나눔), 길이 때문에 나뉜
    단위, 그리고 이웃 구간(_plain_links·_flow_links). 그다음 문장부호로 판단한다(runs_on).
    끝맺음 기호 없이 끝난 줄을 이어지는 줄로 보는 것은 빈틈 없이 붙은 줄 묶음(문단·메시지 창·한 큐)
    안에서, 그 묶음의 마지막 줄이 끝맺음 기호로 끝날 때(글쓴이가 문장 끝에 기호를 찍는다)뿐이다.
    가사·안내문처럼 줄마다 기호 없이 끊어 쓴 묶음, 일본어 자막처럼 기호를 거의 안 쓰는 글, 그리고 큐와
    큐 사이(제목 카드·화면 전환에서 끊기는 일이 많다)는 쉼표·소문자 시작 같은 분명한 신호만 쓴다."""
    if doc.suffix in MARKUP:
        return {}                     # HTML·전자책은 블록 하나가 이미 한 구간(줄바꿈을 이어 붙였다)
    segment_links = _flow_links(doc) if doc.suffix == '.json' or doc.suffix in TABLES else _plain_links(doc)
    first = {}
    for number, unit in enumerate(units):
        first.setdefault(unit.segment_index, number)
    neighbours = {}                   # {단위: (다음 단위, 빈틈 없이 붙었나, 약한 신호도 쓰나)}
    for number, unit in enumerate(units):
        if number + 1 < len(units) and units[number + 1].segment_index == unit.segment_index:
            breaks = unit.after.count('\n') + unit.after.count('\r') - unit.after.count('\r\n')
            if breaks <= 1:
                neighbours[number] = (number + 1, True, True)
        elif unit.segment_index in segment_links:
            later, tight, weak = segment_links[unit.segment_index]
            if later in first:
                neighbours[number] = (first[later], tight, weak)
    # 묶음의 끝(빈틈 없이 붙은 다음 줄이 없는 단위)이 끝맺음 기호로 끝나는가: 뒤에서부터 묶음을 따라간다
    closes = [False] * len(units)
    for number in range(len(units) - 1, -1, -1):
        later, tight, _weak = neighbours.get(number, (None, False, False))
        if tight:
            closes[number] = closes[later]
        else:
            closes[number] = closes_sentence(units[number].text)
    return {number: later for number, (later, tight, weak) in neighbours.items()
            if runs_on(units[number].text, units[later].text, weak and tight and closes[number])}


def _markup_blocks(source: str, suffix: str):
    """HTML 계열은 문서 하나, 전자책은 본문 파일마다 한 블록: [(시작 위치, 텍스트)]."""
    return markup.blocks(source) if suffix == markup.EPUB_SUFFIX else [(0, source)]


def _tables(source: str, suffix: str):
    """표 문서의 블록: [(시작 위치, CSV 텍스트, 구분자)]. 통합 문서는 시트마다 한 블록(쉼표 구분)."""
    if suffix == '.xlsx':
        return [(offset, text, ',') for offset, text in xlsx.blocks(source)]
    return [(0, source, bilingual.delimiter(source, suffix))]


def _table_values(source: str, suffix: str):
    """표 문서의 (블록별 줄마다 칸 수, 모든 칸 값)."""
    shape, values = [], []
    for _offset, text, sep in _tables(source, suffix):
        rows = bilingual.parse(text, sep)
        shape.append([len(row) for row in rows])
        values += [cell.value for row in rows for cell in row]
    return shape, values


def protect(text: str, allow=(), cjk=False, times=False):
    """보호할 부분을 토큰으로 바꾼다. allow(사용자 고정 용어집의 원문)에 있는 말은 식별자 모양이어도
    번역하라는 뜻이므로 보호하지 않는다."""
    mapping = {}
    nonce = hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]
    suffix = 0
    while f'__LOCALAI_KEEP_{nonce}_' in text:
        suffix += 1
        nonce = hashlib.sha256((text + str(suffix)).encode('utf-8')).hexdigest()[:8]
    def replace(match):
        if match.group() in allow:
            return match.group()
        token = f'__LOCALAI_KEEP_{nonce}_{len(mapping):04d}__'
        mapping[token] = match.group()
        return token
    pattern = ICU_PROTECT if ICU_HEADER.search(text) else PROTECT
    return _pattern(pattern, cjk, times).sub(replace, text), mapping


def _pattern(base, cjk=False, times=False):
    """보호 규칙에 한중일 원문의 라틴 토큰·자막 시각 규칙을 더한다(protect와 code_changes가 같은 기준)."""
    extra = ([CLOCK_TIME.pattern] if times else []) + ([CJK_LATIN.pattern] if cjk else [])
    return re.compile('|'.join([base.pattern] + extra), re.UNICODE) if extra else base


def restore(text: str, mapping: dict):
    for token, value in mapping.items():
        if text.count(token) != 1:
            raise ValueError('Protected code/variable token was changed: ' + token)
        text = text.replace(token, value)
    return text


def _safe_boundary(text: str, start: int, limit: int) -> int:
    if len(text) - start <= limit:
        return len(text)
    end = start + limit
    begin = start + limit // 3
    whitespace = max(text.rfind(' ', begin, end), text.rfind('\t', begin, end), text.rfind('\n', begin, end))
    if whitespace > start:
        end = whitespace
    else:
        punct = max((text.rfind(char, begin, end) for char in '.!?;,:.\u3002\uff01\uff1f'), default=-1)
        if punct > start:
            end = punct + 1
    for token in PROTECTED_TOKEN.finditer(text, start, min(len(text), end + 80)):
        if token.start() >= end:
            break
        if token.start() < end < token.end():
            if token.start() > start:
                end = token.start()
            elif token.end() - start <= limit:
                end = token.end()
            else:
                raise ValueError('A single protected token exceeds the chunk limit')
            break
    if end <= start:
        raise ValueError('Unable to safely divide translation text')
    if end < len(text) and unicodedata.combining(text[end]):
        while end > start and unicodedata.combining(text[end]):
            end -= 1
    return end


def split_masked(masked: str, *, limit=MAX_UNIT_CHARS):
    if limit < 50:
        raise ValueError('Unreasonably small translation chunk limit')
    left = len(masked) - len(masked.lstrip())
    prefix = masked[:left]
    cursor = left
    pieces = []
    while cursor < len(masked):
        cutoff = _safe_boundary(masked, cursor, limit)
        newline = masked.find('\n', cursor, cutoff)
        carriage = masked.find('\r', cursor, cutoff)
        boundaries = [value for value in (newline, carriage) if value >= cursor]
        if boundaries:
            cutoff = min(boundaries)
        body = masked[cursor:cutoff].rstrip()
        if not body:
            raise ValueError('Untranslatable chunk boundary')
        separator_start = cursor + len(body)
        next_cursor = cutoff
        while next_cursor < len(masked) and masked[next_cursor].isspace():
            next_cursor += 1
        pieces.append((body, masked[separator_start:next_cursor]))
        cursor = next_cursor
    return prefix, pieces


def render(doc: Document, outputs: list[str], names: dict | None = None) -> str:
    """names: 화자 이름표 번역({원문 이름: 번역}). 없는 이름은 원문 그대로 둔다."""
    if len(outputs) != len(doc.segments):
        raise ValueError('Number of translated segments differs from input')
    pieces = []
    cursor = 0
    pairs = list(zip(doc.segments, outputs))
    if names:
        pairs += [(label, names[label.text]) for label in doc.labels if names.get(label.text)]
        pairs.sort(key=lambda pair: pair[0].start)
    for segment, translated in pairs:
        if not isinstance(translated, str) or not translated.strip():
            raise ValueError('Empty translated segment')
        if not (segment.json_string or segment.cell) and ('\r' in translated or '\n' in translated):
            raise ValueError('Translation changed the original line boundaries')
        pieces.append(doc.source[cursor:segment.start])
        if segment.json_string:
            pieces.append(json.dumps(translated, ensure_ascii=False))
        elif doc.suffix in MARKUP:
            pieces.append(markup.escape_text(translated))
        elif segment.cell:
            if doc.suffix == '.xlsx':
                translated = xlsx.XML_ILLEGAL.sub('', translated)    # 셀에 쓸 수 없는 제어 문자
            pieces.append(bilingual.encode_cell(translated, segment.cell, segment.quoted))
        else:
            pieces.append(translated)
        cursor = segment.end
    pieces.append(doc.source[cursor:])
    result = ''.join(pieces)
    if doc.suffix == '.json':
        old, new = json.loads(doc.source), json.loads(result)
        fills = any(segment.replaces is not None for segment in doc.segments)
        def same(a, b):
            if fills and a is None and isinstance(b, str):
                return True       # 번역 칸이 null이던 짝: 번역문 문자열이 들어간다
            if type(a) is not type(b):
                return False
            if isinstance(a, dict):
                return a.keys() == b.keys() and all(same(a[key], b[key]) for key in a)
            if isinstance(a, list):
                return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
            return isinstance(a, str) or a == b
        if not same(old, new):
            raise ValueError('Translation modified the JSON structure')
    elif doc.suffix in TABLES:
        if _table_values(doc.source, doc.suffix)[0] != _table_values(result, doc.suffix)[0]:
            raise ValueError('Translation modified the table structure')
    elif doc.suffix in MARKUP:
        before, after = _markup_blocks(doc.source, doc.suffix), _markup_blocks(result, doc.suffix)
        if len(before) != len(after) or not all(markup.same_structure(old, new)
                                                for (_a, old), (_b, new) in zip(before, after)):
            raise ValueError('Translation modified the HTML/XHTML markup structure')
    return result


def read_source(path: Path, limit=MAX_SOURCE_BYTES):
    path = Path(path)
    if path.suffix.lower() not in SUPPORTED:
        raise ValueError('Unsupported file extension')
    if path.suffix.lower() == markup.EPUB_SUFFIX:
        limit = max(limit, markup.MAX_BOOK_BYTES)     # 전자책은 그림·글꼴이 대부분: 글 크기는 따로 본다
    with path.open('rb') as input_file:
        raw = input_file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Source file is too large (%d MiB maximum)' % (limit // (1024 * 1024)))
    if path.suffix.lower() == '.xlsx':
        return xlsx.read(raw), WORKBOOK
    if path.suffix.lower() == markup.EPUB_SUFFIX:
        view = markup.read_epub(raw)
        if len(view) > MAX_SOURCE_BYTES:
            raise ValueError('E-book text is too large (32 MiB maximum)')
        return view, EBOOK
    # UTF-8/UTF-16(BOM 유무)과 레거시(CP949·Shift-JIS·EUC-JP·GBK·Big5·CP1252)를 내용으로 판별한다.
    return encodings.decode(raw)


def output_bytes(doc: Document, text: str, encoding: str, source_path: Path) -> bytes:
    """번역 결과를 파일에 쓸 바이트. 통합 문서는 원본에 바뀐 셀만 써 넣고, 레거시 인코딩 원본은
    번역 언어 글자를 담을 수 있게 UTF-8로 쓴다."""
    if encoding == WORKBOOK:
        return xlsx.write(Path(source_path).read_bytes(), doc.source, text)
    if encoding == EBOOK:
        return markup.write_epub(Path(source_path).read_bytes(), doc.source, text)
    codec = encodings.output_encoding(encoding, doc.suffix)
    if doc.suffix in MARKUP and codec != encoding:
        text = markup.declare_encoding(text, codec)     # <meta charset="euc-kr"> → UTF-8
    return text.encode(codec)


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


LATIN_TARGET = 'latin-target'


def code_changes(before: str, after: str, allow=(), cjk=False, times=False):
    """원문과 번역문의 제어 코드·태그·변수·식별자 목록 차이: (빠진 것, 늘어난 것) Counter.
    저장 직전 문서 전체 검사와 줄 단위 검사가 같은 기준을 쓰도록 한곳에 둔다.
    cjk=LATIN_TARGET: 한중일 원문을 라틴 문자 언어로 옮길 때. 원문의 라틴 토큰은 빠지면 안 되지만
    번역문의 보통 낱말(I, home …)이나 번역으로 다시 생긴 원문 낱말('부검 소견서' → 'Autopsy Report')은
    늘어난 식별자가 아니므로 라틴 토큰은 빠진 것만 센다."""
    from collections import Counter
    def codes(text):
        found = Counter(match.group() for match in PROTECT.finditer(text) if match.group() not in allow)
        found.update(match.group() for match in re.finditer(r'\\[A-Za-z]{1,8}(?:\[[^\]\r\n]*\])?', text))
        if times:
            found.update(match.group() for match in CLOCK_TIME.finditer(text))
        return found
    def latin(text):
        return Counter(match.group() for match in CJK_LATIN.finditer(text) if match.group() not in allow)
    old, new = codes(before), codes(after)
    if cjk:
        old_latin, new_latin = latin(before), latin(after)
        if cjk == LATIN_TARGET:
            new_latin &= old_latin      # 원문 횟수까지만 센다: 빠진 것은 남고 늘어난 것은 없다
        old, new = old + old_latin, new + new_latin
    return old - new, new - old


def verify_codes(doc: Document, output: str, allow=(), cjk=False):
    """저장 직전 문서 전체 검사: 원문과 번역문의 제어 코드·태그·변수·식별자 목록이 같아야 한다.
    (구간 검증을 통과했더라도 조립·인코딩 과정의 실수까지 막는 마지막 안전장치)"""
    if doc.suffix == '.json':
        before, after = list(_strings(json.loads(doc.source))), list(_strings(json.loads(output)))
    elif doc.suffix in TABLES:
        before, after = _table_values(doc.source, doc.suffix)[1], _table_values(output, doc.suffix)[1]
    elif doc.suffix in MARKUP:
        # 구간의 공백을 모은 원문(번역에 보낸 글)과 비교한다: 줄바꿈이 한 칸이 되며 생긴 차이는 무시.
        # '&amp;'는 글자 '&' 하나일 뿐이고, 번역문에 새로 쓴 '&'도 저장할 때 '&amp;'가 된다(markup.escape_text).
        # 그래서 세지 않는다('&amp;amp;'처럼 이어진 글이 번역으로 갈라져도 다른 코드가 생기지 않게 지운다).
        before, after = [render(doc, [segment.text for segment in doc.segments]).replace('&amp;', '')], \
            [output.replace('&amp;', '')]
    else:
        before, after = [doc.source], [output]
    # 번역 칸 짝: 원문은 그대로 남고 번역 칸의 기존 값이 번역문으로 바뀐다.
    # 양쪽에 (원문 텍스트 ↔ 번역 칸의 기존 값)을 더하면 번역문과 원문 텍스트만 비교하게 된다.
    fills = [segment for segment in doc.segments if segment.replaces is not None]
    before = '\n'.join(before + [segment.text for segment in fills])
    after = '\n'.join(after + [segment.replaces for segment in fills])
    missing, extra = code_changes(before, after, allow, cjk, keeps_clock_times(doc))
    if missing or extra:
        missing, extra = list(missing.elements())[:5], list(extra.elements())[:5]
        raise ValueError('Control codes/tags changed during translation; not saved (missing %s, extra %s)'
                         % (missing, extra))

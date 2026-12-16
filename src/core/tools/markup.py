"""HTML 계열(.html·.htm·.xhtml) 문서와 전자책(.epub)을 번역 구간으로 나누고 되돌려 쓴다(표준 라이브러리만).

번역 과정은 텍스트 문서를 다룬다. HTML은 그대로 텍스트이고, EPUB은 엑셀(core.tools.xlsx)처럼
"보기 텍스트"로 펼친다: 읽는 순서(spine)의 본문 XHTML과 목차(nav·NCX)를 DOC_BREAK로 이어 붙인 것.
저장할 때는 바뀐 본문 파일만 원본 압축 파일에 고쳐 쓰고 나머지(그림·글꼴·CSS·OPF)는 바이트 그대로 둔다.

번역 구간 규칙
  - 문단·제목·목록 항목·표 칸처럼 블록 요소 안의 글을 한 구간으로 번역한다. 그 안의 인라인 태그
    (<b>·<a href>·<span>·<br/> 등)는 구간에 함께 들어가 보호 토큰(core.tools.translation.PROTECT)이
    되므로 문장이 태그에서 끊기지 않고, 태그는 원문 그대로 남는다.
  - <script>·<style>·<pre>·<svg>·<math>·<textarea>·<template>와 translate="no"(또는 class="notranslate")
    요소는 통째로 건너뛴다. 주석·DOCTYPE·XML 선언·CDATA도 그대로 둔다.
  - 구간의 글은 HTML처럼 공백을 한 칸으로 모은다(줄바꿈 포함). 그래서 번역문은 한 줄이고, 결과 문서는
    원문과 태그 순서가 같아야 저장된다(same_tags).
  - 루비(<ruby>漢字<rt>かんじ</rt></ruby>)는 바탕 글자(漢字)만 번역에 보내고 결과에서는 루비 표시를 뺀다.
    번역문 위에 원어 읽기를 달 수는 없다.
  - 구간 안의 여러 줄 태그(<a\\n href=…>, 보기 좋게 줄을 나눈 전자책에 흔하다)는 속성 사이 공백을 한 칸으로
    모아 한 줄로 보낸다(tag_text). 따옴표 안 값은 그대로다.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree

from . import encodings

HTML_SUFFIXES = frozenset({'.html', '.htm', '.xhtml'})
EPUB_SUFFIX = '.epub'
SUFFIXES = HTML_SUFFIXES | {EPUB_SUFFIX}
EPUB = 'epub'               # read_source가 돌려주는 '인코딩': 본문은 전자책의 보기 텍스트
DOC_BREAK = '\f\n'          # XML 1.0 문서에는 \f가 들어갈 수 없다(xlsx.SHEET_BREAK와 같은 약속)
MAX_UNPACKED_BYTES = 512 * 1024 * 1024        # 압축 해제 크기 상한(압축 폭탄 방지)
MAX_BOOK_BYTES = 256 * 1024 * 1024            # .epub 파일 크기 상한(그림·글꼴 포함)

# 태그·주석·선언. 속성값 안의 '>'는 따옴표로 건너뛴다.
TOKEN = re.compile(r'<!--.*?-->|<!\[CDATA\[.*?\]\]>|<![^>]*>|<\?.*?\?>|'
                   r'</?[A-Za-z][^\s/>]*(?:"[^"]*"|\'[^\']*\'|[^\'">])*>', re.S)
_NAME = re.compile(r'</?([A-Za-z][^\s/>]*)')
_NO_TRANSLATE = re.compile(r'\btranslate\s*=\s*["\']?no\b|\bclass\s*=\s*["\'][^"\']*\bnotranslate\b', re.I)
# 문장 속에 머무는 인라인 요소(구간을 끊지 않는다)
INLINE = frozenset({
    'a', 'abbr', 'b', 'bdi', 'bdo', 'big', 'br', 'cite', 'code', 'data', 'del', 'dfn', 'em', 'font', 'i',
    'img', 'ins', 'kbd', 'label', 'mark', 'q', 's', 'samp', 'small', 'span',
    'strike', 'strong', 'sub', 'sup', 'time', 'tt', 'u', 'var', 'wbr'})
# 내용을 번역하지 않는 요소(목차 NCX의 저자 이름 포함). 이름은 소문자로 비교한다.
SKIP = frozenset({'script', 'style', 'pre', 'svg', 'math', 'textarea', 'template', 'object', 'docauthor'})
# 루비(후리가나): 번역문 위에 원어 읽기를 달 수 없으므로 바탕 글자만 번역하고 루비 표시는 뺀다.
# 읽기(rt)·괄호(rp)는 내용까지, ruby·rb·rtc는 태그만 빠진다. 문장이 낱말마다 토큰으로 끊기지도 않는다.
RUBY = frozenset({'ruby', 'rb', 'rtc'})
RUBY_TEXT = frozenset({'rt', 'rp'})
# 내용이 HTML이 아닌 글인 요소: 안의 '<'를 태그로 읽지 않는다
RAW_TEXT = frozenset({'script', 'style', 'textarea'})
_STRAY_AMP = re.compile(r'&(?!(?:[A-Za-z][\w]*|#\d+|#x[\da-fA-F]+);)')
_SPACE = re.compile(r'\s+')


def _name(tag: str) -> str:
    match = _NAME.match(tag)
    return match.group(1).rsplit(':', 1)[-1].lower() if match else ''


def _skip_end(source: str, tag, name: str) -> int:
    """건너뛸 요소의 끝(닫는 태그 뒤) 위치. 같은 이름이 안에 겹쳐 있어도 짝을 맞춘다."""
    if tag.group().endswith('/>'):
        return tag.end()
    if name in RAW_TEXT:        # 안의 '<'는 태그가 아니다: 닫는 태그만 찾는다
        close = re.compile(r'</%s\s*>' % re.escape(name), re.I).search(source, tag.end())
        return close.end() if close else len(source)
    depth = 1
    for match in TOKEN.finditer(source, tag.end()):
        text = match.group()
        if text.startswith('<!') or text.startswith('<?') or _name(text) != name:
            continue
        if text.startswith('</'):
            depth -= 1
            if not depth:
                return match.end()
        elif not text.endswith('/>'):
            depth += 1
    return len(source)          # 닫히지 않은 요소: 문서 끝까지 건너뛴다(원문 그대로)


def _walk(source: str):
    """('text', 시작, 끝) · ('inline', 시작, 끝) · ('break', 시작, 끝) 차례. break는 구간 경계(블록 태그,
    주석·선언, 건너뛴 요소 전체)."""
    pos = 0
    while True:
        # 건너뛴 요소 뒤에서 다시 찾는다(그 안에서 잘못 잡힌 태그가 밖으로 이어지지 않게).
        match = TOKEN.search(source, pos)
        if match is None:
            break
        if match.start() > pos:
            yield 'text', pos, match.start()
        text = match.group()
        name = '' if text.startswith(('<!', '<?')) else _name(text)
        if name and not text.startswith('</') and (name in SKIP or _NO_TRANSLATE.search(text)):
            end = _skip_end(source, match, name)
            yield 'break', match.start(), end
            pos = end
            continue
        if name in RUBY_TEXT and not text.startswith('</'):
            end = _skip_end(source, match, name)       # 읽기·괄호 요소는 내용까지 한 덩어리
            yield 'ruby', match.start(), end
            pos = end
            continue
        kind = 'ruby' if name in RUBY else 'inline' if name in INLINE else 'break'
        yield kind, match.start(), match.end()
        pos = match.end()
    if pos < len(source):
        yield 'text', pos, len(source)


def tags(source: str) -> list[str]:
    """문서의 태그·건너뛴 요소를 차례로(번역 전후 구조 비교용). 구간 안 태그는 공백을 모아 번역에
    보내므로(tag_text) 비교도 그 모양으로 한다."""
    return [tag_text(source[start:end]) if kind == 'inline' else source[start:end]
            for kind, start, end in _walk(source) if kind not in ('text', 'ruby')]


_LINE_BREAK = re.compile(r'[\r\n\t]')
_TAG_PART = re.compile(r'"[^"]*"|\'[^\']*\'|\s+')


def tag_text(tag: str) -> str:
    """여러 줄에 걸친 태그(<a\\n   href="…">)를 한 줄로: 속성 사이 공백만 한 칸으로 모으고 따옴표 안
    값은 줄바꿈·탭만 공백으로 바꾼다(XML은 속성값의 줄바꿈을 원래 공백으로 읽는다). HTML·XML에서 뜻이
    같고, 보호 규칙(PROTECT)은 한 줄 태그만 알아본다."""
    return _TAG_PART.sub(lambda m: _LINE_BREAK.sub(' ', m.group()) if m.group()[0] in '"\'' else ' ', tag)


def _normalize(source: str, start: int, end: int, protected) -> str:
    """구간 원문 → 번역에 보낼 글: 태그는 그대로, 글 부분의 공백(줄바꿈 포함)은 한 칸으로, 루비(후리가나)는
    바탕 글자만 남긴다."""
    pieces = []
    for kind, begin, finish in _walk(source[start:end]):
        value = source[start + begin:start + finish]
        pieces.append(_SPACE.sub(' ', value) if kind == 'text' else tag_text(value) if kind == 'inline' else '')
    text = ''.join(pieces)
    # 글자가 보호 대상(태그·코드·식별자) 밖에 하나도 없으면 번역할 것이 없다.
    words = protected.sub(' ', text)
    return text if any(char.isalpha() for char in words) else ''


def segments(source: str, protected, offset: int = 0):
    """[(시작, 끝, 번역할 글)]. protected: 보호 규칙(core.tools.translation.PROTECT)."""
    result, run = [], None

    def flush():
        if run is None:
            return
        start, end = run
        while start < end and source[start].isspace():
            start += 1
        while end > start and source[end - 1].isspace():
            end -= 1
        text = _normalize(source, start, end, protected) if end > start else ''
        if text:
            result.append((offset + start, offset + end, text))

    for kind, start, end in _walk(source):
        if kind == 'break':
            flush()
            run = None
        elif kind != 'text' or source[start:end].strip() or run is not None:
            run = (start if run is None else run[0], end)
    flush()
    return result


def escape_text(text: str) -> str:
    """모델이 번역문에 넣은 맨 '&'(엔터티가 아닌 것)는 '&amp;'로: 문서가 깨지지 않게."""
    return _STRAY_AMP.sub('&amp;', text)


def same_structure(before: str, after: str) -> bool:
    """태그 순서가 같고, 원문이 올바른 XML(XHTML)이었다면 결과도 올바른 XML이다."""
    if tags(before) != tags(after):
        return False
    try:
        _parse_xml(before)
    except ElementTree.ParseError:
        return True             # 원문이 XML이 아닌 HTML(또는 DTD 엔터티 사용): 태그 순서만 본다
    try:
        _parse_xml(after)
    except ElementTree.ParseError:
        return False
    return True


def _parse_xml(text: str):
    # 글은 이미 해독했다: XML 선언의 인코딩(EUC-KR·UTF-16 등)과 상관없이 UTF-8로 읽힌다.
    return ElementTree.fromstring(re.sub(r'^\ufeff?\s*<\?xml\b[^>]*\?>', '', text).encode('utf-8'))


_CHARSET = re.compile(r'(<meta\b[^>]*?charset\s*=\s*["\']?)([\w.:-]+)', re.I)
_XML_ENCODING = re.compile(r'(<\?xml\b[^>]*?\bencoding\s*=\s*["\'])([\w.:-]+)', re.I)


def declare_encoding(text: str, codec: str) -> str:
    """레거시 인코딩(EUC-KR·Shift_JIS…) 원본을 UTF-8로 쓸 때 문서 안의 인코딩 선언도 맞춘다."""
    name = 'UTF-8' if codec.lower().replace('_', '-').startswith('utf-8') else codec
    text = _XML_ENCODING.sub(lambda m: m.group(1) + name, text, count=1)
    return _CHARSET.sub(lambda m: m.group(1) + name, text)


# ── EPUB ──────────────────────────────────────────────────────────────────────

_CONTENT_TYPES = ('application/xhtml+xml', 'text/html')
_NCX_TYPE = 'application/x-dtbncx+xml'


def _local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1]


class Book:
    """전자책 한 권: 번역할 본문 파일 목록(읽는 순서)과 그 글."""

    def __init__(self, raw: bytes):
        try:
            self.archive = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as exc:
            raise ValueError('Not a valid .epub file') from exc
        if sum(item.file_size for item in self.archive.infolist()) > MAX_UNPACKED_BYTES:
            raise ValueError('E-book is too large when unpacked')
        names = set(self.archive.namelist())
        if 'META-INF/container.xml' not in names:
            raise ValueError('Not an EPUB (META-INF/container.xml missing)')
        container = ElementTree.fromstring(self.archive.read('META-INF/container.xml'))
        package = next((element.get('full-path') for element in container.iter()
                        if _local(element.tag) == 'rootfile' and element.get('full-path')), None)
        if not package or package not in names:
            raise ValueError('EPUB package document (.opf) not found')
        folder = posixpath.dirname(package)
        opf = ElementTree.fromstring(self.archive.read(package))
        manifest, spine, toc = {}, [], None
        for element in opf.iter():
            name = _local(element.tag)
            if name == 'item' and element.get('href'):
                href = posixpath.normpath(posixpath.join(folder, element.get('href').split('#', 1)[0]))
                manifest[element.get('id')] = (href, element.get('media-type', ''))
            elif name == 'itemref':
                spine.append(element.get('idref'))
            elif name == 'spine':
                toc = element.get('toc')
        ordered = []
        # 읽는 순서 → 순서 밖 본문(nav 등) → NCX 목차
        candidates = ([manifest[i] for i in spine if i in manifest] + list(manifest.values()) +
                      ([manifest[toc]] if toc in manifest else []))
        for href, media in candidates:
            href = unquote(href)
            wanted = media in _CONTENT_TYPES or media == _NCX_TYPE
            if wanted and href in names and href not in ordered:
                ordered.append(href)
        # 글꼴 난독화(흔함)는 괜찮지만 본문이 암호화된 책(DRM)은 읽을 수 없다.
        if 'META-INF/encryption.xml' in names:
            locked = {unquote(element.get('URI', '')) for element in
                      ElementTree.fromstring(self.archive.read('META-INF/encryption.xml')).iter()
                      if _local(element.tag) == 'CipherReference'}
            if locked & set(ordered):
                raise ValueError('This e-book is encrypted (DRM); its text cannot be translated')
        self.parts = ordered
        self.texts, self.codecs = [], []
        for part in self.parts:
            text, codec = encodings.decode(self.archive.read(part))
            if '\f' in text:
                raise ValueError('Unsupported e-book content (form feed in %s)' % part)
            self.texts.append(text)
            self.codecs.append(codec)


def read_epub(raw: bytes) -> str:
    """전자책 → 보기 텍스트(본문 파일들을 DOC_BREAK로 이은 것)."""
    return DOC_BREAK.join(Book(raw).texts)


def blocks(view: str):
    """보기 텍스트의 파일 블록: [(시작 위치, 블록 텍스트)]."""
    result, start = [], 0
    for part in view.split(DOC_BREAK):
        result.append((start, part))
        start += len(part) + len(DOC_BREAK)
    return result


def write_epub(raw: bytes, old_view: str, new_view: str) -> bytes:
    """보기 텍스트에서 바뀐 본문 파일만 원본 전자책에 고쳐 쓴 새 .epub 바이트.
    mimetype(무압축·맨 앞)과 나머지 파일은 순서·압축 방식까지 그대로 둔다."""
    book = Book(raw)
    old, new = old_view.split(DOC_BREAK), new_view.split(DOC_BREAK)
    if len(old) != len(book.parts) or len(new) != len(old):
        raise ValueError('E-book documents changed during translation; not saved')
    if old != book.texts:
        raise ValueError('Source e-book changed while translating; result was not saved')
    patched = {}
    for part, codec, before, after in zip(book.parts, book.codecs, old, new):
        if before != after:
            if codec in encodings.LEGACY:
                after = declare_encoding(after, encodings.output_encoding(codec, '.xhtml'))
            patched[part] = after.encode(encodings.output_encoding(codec, '.xhtml'))
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as target:
        for item in book.archive.infolist():
            target.writestr(item, patched.get(item.filename) or book.archive.read(item.filename))
    return output.getvalue()

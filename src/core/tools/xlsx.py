"""엑셀 통합 문서(.xlsx)를 표 텍스트로 읽고, 바뀐 셀만 원본에 고쳐 쓴다(표준 라이브러리만 사용).

번역 과정은 텍스트 문서를 다룬다. 그래서 통합 문서를 시트마다 CSV 블록으로 펼친 "보기 텍스트"로
읽어 CSV와 같은 규칙(원문 → 번역 칸 짝, 식별자 칸 제외)으로 번역하고, 저장할 때는 보기 텍스트의
바뀐 셀만 원본 시트 XML에 써 넣는다. 서식·수식·다른 시트·그림 등 나머지 부분은 바이트 그대로 둔다.

보기 텍스트 규칙
  - 시트 블록은 SHEET_BREAK('\\f\\n')로 나눈다(XML 1.0 문서에는 \\f가 들어갈 수 없다).
  - 각 블록은 쉼표 구분 CSV이며 시트의 A1부터 마지막 셀까지 빈칸 없이 직사각형이다.
  - 수식·참/거짓·오류 셀은 bilingual.LOCKED로 시작한다: 번역하지도, 번역 칸으로 채우지도 않는다.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from . import bilingual

SHEET_BREAK = '\f\n'
MAX_CELLS = 4_000_000
MAX_XML_BYTES = 512 * 1024 * 1024        # 압축 해제 크기 상한(압축 폭탄 방지)
# XML 1.0에 쓸 수 없는 제어 문자(번역문에 섞여 들어오면 지운다)
XML_ILLEGAL = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]')
_REF = re.compile(r'([A-Z]{1,3})(\d+)$')


def _local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1]


def _text(node) -> str:
    """<si>·<is>의 글자. 일본어 문서의 후리가나(rPh) 안 글자는 뺀다."""
    parts = []

    def walk(element):
        name = _local(element.tag)
        if name == 'rPh':
            return
        if name == 't':
            parts.append(element.text or '')
        for child in element:
            walk(child)
    walk(node)
    return ''.join(parts)


def column_number(letters: str) -> int:
    number = 0
    for char in letters:
        number = number * 26 + ord(char) - 64
    return number


def column_letters(number: int) -> str:
    letters = ''
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _split_ref(ref: str):
    match = _REF.match(ref or '')
    if not match:
        raise ValueError('Unsupported workbook: a cell has no A1 reference (%r)' % ref)
    return int(match.group(2)), column_number(match.group(1))


class Workbook:
    """통합 문서 한 개: 시트 경로 목록, 셀 값, 셀 종류."""

    def __init__(self, raw: bytes):
        try:
            self.archive = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as exc:
            raise ValueError('Not a valid .xlsx workbook') from exc
        if sum(item.file_size for item in self.archive.infolist()) > MAX_XML_BYTES:
            raise ValueError('Workbook is too large when unpacked')
        names = set(self.archive.namelist())
        if 'xl/workbook.xml' not in names:
            raise ValueError('Not an .xlsx workbook (xl/workbook.xml missing; .xls/.xlsb are not supported)')
        rels = self._rels('xl/workbook.xml')
        shared_path = next((target for _id, (kind, target) in rels.items() if kind == 'sharedStrings'), None)
        self.shared = []
        if shared_path and shared_path in names:
            root = ElementTree.fromstring(self.archive.read(shared_path))
            self.shared = [_text(item) for item in root if _local(item.tag) == 'si']
        root = ElementTree.fromstring(self.archive.read('xl/workbook.xml'))
        self.sheets = []        # (시트 이름, 압축 안 경로)
        for element in root.iter():
            if _local(element.tag) != 'sheet':
                continue
            rid = next((value for key, value in element.attrib.items() if _local(key) == 'id'), None)
            kind, target = rels.get(rid, ('', ''))
            if kind == 'worksheet' and target in names:     # 차트 시트 등은 건너뛴다
                self.sheets.append((element.get('name', ''), target))

    def _rels(self, part: str) -> dict:
        folder, name = posixpath.split(part)
        path = posixpath.join(folder, '_rels', name + '.rels')
        if path not in self.archive.namelist():
            return {}
        result = {}
        for element in ElementTree.fromstring(self.archive.read(path)):
            target = element.get('Target', '')
            if element.get('TargetMode') == 'External':
                continue
            target = target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join(folder, target))
            result[element.get('Id')] = (element.get('Type', '').rsplit('/', 1)[-1], target)
        return result

    def cells(self, path: str) -> dict:
        """{(행, 열): (보기 값, 바꿔도 되는 셀인지)}"""
        result = {}
        root = ElementTree.fromstring(self.archive.read(path))
        for cell in root.iter():
            if _local(cell.tag) != 'c':
                continue
            position = _split_ref(cell.get('r'))
            kind = cell.get('t', 'n')
            parts = {_local(child.tag): child for child in cell}
            raw = parts['v'].text or '' if 'v' in parts else ''
            if 'f' in parts or kind in ('b', 'e'):
                if kind == 'b':
                    raw = 'TRUE' if raw == '1' else 'FALSE'
                result[position] = (bilingual.LOCKED + XML_ILLEGAL.sub('', raw), False)
            elif kind == 's':
                try:
                    result[position] = (self.shared[int(raw)], True)
                except (ValueError, IndexError) as exc:
                    raise ValueError('Broken shared string reference in workbook') from exc
            elif kind == 'inlineStr':
                result[position] = (_text(parts['is']) if 'is' in parts else '', True)
            else:       # 숫자·날짜·'str'(수식 없는 문자열)
                result[position] = (raw, kind == 'str' or not raw)
        return result


def _block(cells: dict) -> str:
    if not cells:
        return ''
    rows = max(row for row, _col in cells)
    cols = max(col for _row, col in cells)
    if rows * cols > MAX_CELLS:
        raise ValueError('Worksheet is too large to translate (%d x %d cells)' % (rows, cols))
    lines = []
    for row in range(1, rows + 1):
        lines.append(','.join(bilingual.encode_cell(cells.get((row, col), ('', True))[0], ',', False)
                              for col in range(1, cols + 1)))
    return '\n'.join(lines) + '\n'


def read(raw: bytes) -> str:
    """통합 문서 → 보기 텍스트."""
    book = Workbook(raw)
    return SHEET_BREAK.join(_block(book.cells(path)) for _name, path in book.sheets)


def blocks(view: str):
    """보기 텍스트의 시트 블록: [(시작 위치, 블록 텍스트)]."""
    result, start = [], 0
    for part in view.split(SHEET_BREAK):
        result.append((start, part))
        start += len(part) + len(SHEET_BREAK)
    return result


def _grid(text: str) -> dict:
    return {(r, c): cell.value for r, row in enumerate(bilingual.parse(text, ','), 1)
            for c, cell in enumerate(row, 1)}


def write(raw: bytes, old_view: str, new_view: str) -> bytes:
    """보기 텍스트에서 바뀐 셀만 원본 통합 문서에 써 넣은 새 .xlsx 바이트."""
    book = Workbook(raw)
    old_blocks, new_blocks = old_view.split(SHEET_BREAK), new_view.split(SHEET_BREAK)
    if len(old_blocks) != len(book.sheets) or len(new_blocks) != len(old_blocks):
        raise ValueError('Workbook sheets changed during translation; not saved')
    patched = {}
    for (_name, path), old, new in zip(book.sheets, old_blocks, new_blocks):
        cells = book.cells(path)
        if old != _block(cells):
            raise ValueError('Source workbook changed while translating; result was not saved')
        before, after = _grid(old), _grid(new)
        if before.keys() != after.keys():
            raise ValueError('Translation modified the worksheet layout')
        changes = {}
        for position, value in after.items():
            if value == before[position]:
                continue
            if not cells.get(position, ('', True))[1]:
                raise ValueError('Translation tried to change a formula or value cell')
            changes[position] = XML_ILLEGAL.sub('', value)
        if changes:
            patched[path] = _patch(book.archive.read(path).decode('utf-8-sig'), changes).encode('utf-8')
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as target:
        for item in book.archive.infolist():
            target.writestr(item, patched.get(item.filename) or book.archive.read(item.filename))
    return output.getvalue()


def _patch(xml: str, changes: dict) -> str:
    """시트 XML에서 바뀐 셀만 인라인 문자열 셀로 바꾼다(없는 셀은 열 순서에 맞춰 끼워 넣는다)."""
    prefix_match = re.search(r'<(\w+:)?sheetData\b', xml)
    if not prefix_match:
        raise ValueError('Worksheet has no sheetData')
    p = prefix_match.group(1) or ''
    by_row = {}
    for (row, col), value in changes.items():
        by_row.setdefault(row, {})[col] = value
    row_pattern = re.compile(r'<%srow\b[^>]*?\br="(\d+)"[^>]*?(/>|>(.*?)</%srow>)' % (p, p), re.S)
    cell_pattern = re.compile(r'<%sc\b([^>]*?)\br="([A-Z]+)(\d+)"([^>]*?)(?:/>|>.*?</%sc>)' % (p, p), re.S)
    pieces, cursor, seen = [], 0, set()
    for match in row_pattern.finditer(xml):
        number = int(match.group(1))
        if number not in by_row:
            continue
        seen.add(number)
        wanted = dict(by_row[number])
        body = match.group(3) or ''
        out, position = [], 0
        for cell in cell_pattern.finditer(body):
            col = column_number(cell.group(2))
            for missing in sorted(c for c in wanted if c < col):
                out.append(body[position:cell.start()])
                position = cell.start()
                out.append(_cell(p, missing, number, wanted.pop(missing), ''))
            if col in wanted:
                out.append(body[position:cell.start()])
                # 종류(t)·값 메타데이터(cm·vm)는 인라인 문자열과 맞지 않아 뺀다. 서식(s) 등은 그대로.
                attributes = re.sub(r'\s\b(?:t|cm|vm)="[^"]*"', '', cell.group(1) + cell.group(4))
                out.append(_cell(p, col, number, wanted.pop(col), attributes))
                position = cell.end()
        out.append(body[position:])
        out.extend(_cell(p, col, number, wanted.pop(col), '') for col in sorted(wanted))
        opening = xml[match.start():match.end()]
        opening = opening[:opening.index('>') + 1]
        if opening.endswith('/>'):
            opening = opening[:-2].rstrip() + '>'
        pieces.append(xml[cursor:match.start()])
        pieces.append(opening + ''.join(out) + '</%srow>' % p)
        cursor = match.end()
    if seen != set(by_row):
        raise ValueError('Cannot place translated cells: worksheet rows are missing')
    pieces.append(xml[cursor:])
    return ''.join(pieces)


def _cell(prefix: str, col: int, row: int, value: str, attributes: str) -> str:
    attributes = re.sub(r'\s+', ' ', attributes).strip()
    attributes = (' ' + attributes) if attributes else ''
    return ('<{p}c r="{ref}"{attrs} t="inlineStr"><{p}is><{p}t xml:space="preserve">{text}</{p}t></{p}is></{p}c>'
            .format(p=prefix, ref=column_letters(col) + str(row), attrs=attributes, text=escape(value)))

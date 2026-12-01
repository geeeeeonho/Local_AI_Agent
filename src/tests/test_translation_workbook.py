"""엑셀(.xlsx) 번역과 레거시 인코딩 자동 판별을 네트워크·외부 라이브러리 없이 검증한다."""
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from core.tools import encodings, xlsx
from core.tools.translation import output_bytes, prepare, read_source, render, verify_codes
from services.tools.translation import TranslationService
from tests.test_translation_bilingual import FakeInference, FakeModel

MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'

SHARED = ['index', 'Original', 'Translate', 'NameOriginal', 'NameTranslate',
          'こんにちは', 'ハロルド', '既に', '訳した', 'さようなら']
SHEET1 = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<worksheet xmlns="%s"><dimension ref="A1:F4"/><sheetData>'
    '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c>'
    '<c r="D1" t="s"><v>3</v></c><c r="E1" t="s"><v>4</v></c><c r="F1"><f>SUM(A2:A4)</f><v>3</v></c></row>'
    # C2(번역 칸)는 셀 자체가 없고, E2(이름 번역 칸)는 서식만 있는 빈 셀
    '<row r="2" spans="1:5"><c r="A2"><v>0</v></c><c r="B2" s="1" t="s"><v>5</v></c>'
    '<c r="D2" t="s"><v>6</v></c><c r="E2" s="2"/></row>'
    '<row r="3"><c r="A3"><v>1</v></c><c r="B3" t="s"><v>7</v></c><c r="C3" t="s"><v>8</v></c></row>'
    '<row r="4"><c r="A4"><v>2</v></c><c r="B4" t="inlineStr"><is><t>さようなら</t></is></c>'
    '<c r="C4" t="s"><v>9</v></c><c r="D4" t="b"><v>1</v></c></row>'
    '</sheetData><mergeCells count="0"/></worksheet>' % MAIN)
SHEET2 = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="%s"><sheetData>'
          '<row r="1"><c r="A1" t="inlineStr"><is><t>勇者</t><rPh sb="0" eb="2"><t>ゆうしゃ</t></rPh></is></c></row>'
          '</sheetData></worksheet>' % MAIN)


def workbook() -> bytes:
    """openpyxl 없이 만드는 최소 통합 문서(공유 문자열·인라인 문자열·수식·참거짓·후리가나)."""
    shared = ''.join('<si><t>%s</t></si>' % text for text in SHARED)
    parts = {
        '[Content_Types].xml': '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        'xl/workbook.xml': ('<workbook xmlns="%s" xmlns:r="%s"><sheets><sheet name="Dialog" sheetId="1" r:id="rId1"/>'
                            '<sheet name="Words" sheetId="2" r:id="rId2"/></sheets></workbook>' % (MAIN, REL)),
        'xl/_rels/workbook.xml.rels': (
            '<Relationships xmlns="%s">'
            '<Relationship Id="rId1" Type="%s/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="%s/worksheet" Target="/xl/worksheets/sheet2.xml"/>'
            '<Relationship Id="rId3" Type="%s/sharedStrings" Target="sharedStrings.xml"/></Relationships>'
            % (PKG, REL, REL, REL)),
        'xl/sharedStrings.xml': '<sst xmlns="%s">%s</sst>' % (MAIN, shared),
        'xl/worksheets/sheet1.xml': SHEET1,
        'xl/worksheets/sheet2.xml': SHEET2,
        'xl/styles.xml': '<styleSheet xmlns="%s"/>' % MAIN,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def cells(raw: bytes, part: str) -> dict:
    root = ElementTree.fromstring(zipfile.ZipFile(io.BytesIO(raw)).read(part))
    return {cell.get('r'): cell for cell in root.iter('{%s}c' % MAIN)}


class WorkbookTests(unittest.TestCase):
    def test_view_marks_formulas_and_drops_furigana(self):
        view = xlsx.read(workbook())
        sheets = view.split(xlsx.SHEET_BREAK)
        self.assertEqual(sheets[1], '勇者\n')
        self.assertIn('\x013', sheets[0])                 # 수식 셀(값 3)은 잠금 표시
        self.assertIn('\x01TRUE', sheets[0])

    def test_fills_only_translate_cells_and_keeps_the_rest(self):
        raw = workbook()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'game.xlsx'
            path.write_bytes(raw)
            source, encoding = read_source(path)
            doc = prepare(source, '.xlsx', target='ko')
            self.assertEqual([s.text for s in doc.segments], ['こんにちは', 'ハロルド', 'さようなら', '勇者'])
            self.assertEqual(doc.segments[0].speaker, 'ハロルド')
            output = render(doc, ['번역:' + s.text for s in doc.segments])
            verify_codes(doc, output)
            result = output_bytes(doc, output, encoding, path)
        after = cells(result, 'xl/worksheets/sheet1.xml')
        def text(ref):
            return ''.join(t.text or '' for t in after[ref].iter('{%s}t' % MAIN))
        self.assertEqual((text('C2'), text('E2'), text('C4')), ('번역:こんにちは', '번역:ハロルド', '번역:さようなら'))
        self.assertEqual(after['E2'].get('s'), '2')                         # 서식 유지
        self.assertEqual([c.get('r') for c in after.values()][:9],
                         ['A1', 'B1', 'C1', 'D1', 'E1', 'F1', 'A2', 'B2', 'C2'])  # 열 순서대로 끼워 넣음
        self.assertEqual(after['C3'].get('t'), 's')                         # 이미 번역된 칸은 그대로
        self.assertIsNotNone(after['F1'].find('{%s}f' % MAIN))              # 수식 유지
        self.assertEqual(after['B2'].get('t'), 's')                         # 원문 칸 그대로
        words = cells(result, 'xl/worksheets/sheet2.xml')['A1']
        self.assertEqual(''.join(t.text for t in words.iter('{%s}t' % MAIN)), '번역:勇者')  # 시트 제자리 번역
        before, now = zipfile.ZipFile(io.BytesIO(raw)), zipfile.ZipFile(io.BytesIO(result))
        self.assertEqual(before.namelist(), now.namelist())
        self.assertEqual([n for n in before.namelist() if before.read(n) != now.read(n)],
                         ['xl/worksheets/sheet1.xml', 'xl/worksheets/sheet2.xml'])
        self.assertIn('<mergeCells count="0"/>', now.read('xl/worksheets/sheet1.xml').decode())

    def test_changing_a_formula_cell_is_refused(self):
        raw = workbook()
        view = xlsx.read(raw)
        with self.assertRaises(ValueError):
            xlsx.write(raw, view, view.replace('\x013', 'x', 1))
        with self.assertRaises(ValueError):
            xlsx.write(raw, view.replace('既に', 'x'), view)                  # 원본이 바뀌었으면 저장 거부

    def test_service_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'game.xlsx'
            path.write_bytes(workbook())
            service = TranslationService(FakeInference(), lambda endpoint: FakeModel())
            done = service.translate_file(path, model='test-local:1', output_path=Path(tmp) / 'out.xlsx')
            after = cells(done.output.read_bytes(), 'xl/worksheets/sheet1.xml')
            self.assertEqual(''.join(t.text for t in after['C2'].iter('{%s}t' % MAIN)), '안녕하세요')
            self.assertEqual(''.join(t.text for t in after['E2'].iter('{%s}t' % MAIN)), '해럴드')


class EncodingTests(unittest.TestCase):
    TEXTS = {'cp932': 'こんにちは、勇者よ。魔王を倒してくれ！', 'euc_jp': 'ありがとう',
             'cp949': '안녕하세요. 오늘은 날씨가 좋네요 ㅋㅋ', 'gb18030': '你好世界。今天天气很好。',
             'big5': '你好世界。今天天氣很好。', 'cp1252': 'Élève café, ça va très bien.'}

    def test_legacy_encodings(self):
        for codec, text in self.TEXTS.items():
            self.assertEqual(encodings.decode(('Original,Translate\n' + text).encode(codec))[1], codec, codec)

    def test_utf16_without_bom_and_utf8(self):
        text = 'Original\tTranslate\nこんにちは\t\n'
        self.assertEqual(encodings.decode(text.encode('utf-16-le')), (text, 'utf-16-le'))
        self.assertEqual(encodings.decode(text.encode('utf-16-be')), (text, 'utf-16-be'))
        self.assertEqual(encodings.decode(b'\xef\xbb\xbf' + text.encode()), (text, 'utf-8-sig'))

    def test_legacy_source_is_written_as_utf8(self):
        self.assertEqual(encodings.output_encoding('cp932', '.csv'), 'utf-8-sig')
        self.assertEqual(encodings.output_encoding('cp932', '.txt'), 'utf-8')
        self.assertEqual(encodings.output_encoding('utf-16-le', '.csv'), 'utf-16-le')

    def test_shift_jis_csv_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'export.csv'
            path.write_bytes('index,Original,Translate\r\n0,こんにちは,\r\n'.encode('cp932'))
            service = TranslationService(FakeInference(), lambda endpoint: FakeModel())
            done = service.translate_file(path, model='test-local:1', output_path=Path(tmp) / 'out.csv')
            self.assertEqual(done.output.read_bytes().decode('utf-8-sig'),
                             'index,Original,Translate\r\n0,こんにちは,안녕하세요\r\n')


if __name__ == '__main__':
    unittest.main()

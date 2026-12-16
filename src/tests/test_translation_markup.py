"""HTML 계열(.html·.htm·.xhtml)과 전자책(.epub) 번역을 네트워크·외부 라이브러리 없이 검증한다."""
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.tools import markup
from core.tools.translation import (PROTECT, SUPPORTED, output_bytes, prepare, protect, read_source, render,
                                    restore, verify_codes)
from services.tools.translation import TranslationService, scan_folder
from tests.test_translation_bilingual import FakeInference, FakeModel, fake_translate

PAGE = '''<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8"><title>ねこの本</title>
<style>p { color: red; }</style><script>if (a<b) { x = "<p>ねこ</p>"; }</script></head>
<body>
<h1 class="t">こんにちは</h1>
<p>今日は<b>晴れ</b>です。
   <a href="https://example.com/a">ハロルド</a>と<code>run()</code>。</p>
<pre>ねこ   ねこ</pre>
<p translate="no">こんにちは</p>
<ul><li>おはよう</li><li><img src="a.png" alt="ねこ"/></li></ul>
<!-- ねこ -->
<table><tr><td>さようなら</td><td>42</td></tr></table>
<p><a
   href="x.html">ねこ</a>です</p>
<p><ruby>猫<rt>ねこ</rt></ruby>です</p>
</body></html>
'''


def chapter(title, body):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            '<head><title>%s</title><link rel="stylesheet" href="../style.css"/></head>\n'
            '<body>%s</body></html>\n' % (title, body))


def epub(parts=None) -> bytes:
    """최소 EPUB 3(목차 nav와 EPUB 2 NCX 함께). 읽는 순서는 ch2보다 ch1이 먼저다(파일 이름 순서와 다름)."""
    parts = parts or {
        'OEBPS/text/b.xhtml': chapter('第一章', '<h1>第一章</h1>\n<p>こんにちは、<em>ハロルド</em>。</p>'
                                      '<span epub:type="pagebreak" id="p1" title="1"/>'),
        'OEBPS/text/a.xhtml': chapter('第二章', '<p>さようなら</p>\n<p>おはよう &amp; ねこ</p>'),
        'OEBPS/nav.xhtml': chapter('目次', '<nav epub:type="toc"><ol><li><a href="text/b.xhtml">第一章</a></li>'
                                   '<li><a href="text/a.xhtml">第二章</a></li></ol></nav>'),
        'OEBPS/toc.ncx': ('<?xml version="1.0" encoding="UTF-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" '
                          'version="2005-1"><head><meta name="dtb:uid" content="x"/></head>'
                          '<docTitle><text>ねこの本</text></docTitle><docAuthor><text>ハロルド</text></docAuthor>'
                          '<navMap><navPoint id="n1" playOrder="1"><navLabel><text>こんにちは</text></navLabel>'
                          '<content src="text/b.xhtml"/></navPoint></navMap></ncx>'),
    }
    opf = ('<?xml version="1.0" encoding="UTF-8"?>\n<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>ねこの本</dc:title>'
           '<dc:language>ja</dc:language></metadata><manifest>'
           '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
           '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
           '<item id="c2" href="text/a.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="c1" href="text/b.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="css" href="style.css" media-type="text/css"/>'
           '<item id="img" href="cover.png" media-type="image/png"/>'
           '</manifest><spine toc="ncx"><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
    files = {
        'META-INF/container.xml': ('<?xml version="1.0"?><container version="1.0" '
                                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                                   '<rootfile full-path="OEBPS/content.opf" '
                                   'media-type="application/oebps-package+xml"/></rootfiles></container>'),
        'OEBPS/content.opf': opf, 'OEBPS/style.css': 'p { margin: 0; }', 'OEBPS/cover.png': b'\x89PNG\r\n',
    }
    files.update(parts)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo('mimetype'), 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def translate_all(doc):
    """모델 대신: 보호 토큰은 그대로 두고 글만 바꾼다(서비스와 같은 보호·복원 단계)."""
    outputs = []
    for segment in doc.segments:
        masked, tokens = protect(segment.text)
        outputs.append(restore(fake_translate(masked), tokens))
    return render(doc, outputs)


class HtmlSegmentTests(unittest.TestCase):
    def test_blocks_are_segments_and_inline_tags_stay_inside(self):
        doc = prepare(PAGE, '.html')
        texts = [segment.text for segment in doc.segments]
        self.assertIn('ねこの本', texts)                                     # <title>
        self.assertIn('こんにちは', texts)
        # 줄바꿈으로 나뉜 문단은 한 구간(공백 한 칸), 인라인 태그·인라인 코드는 구간 안에 그대로
        self.assertIn('今日は<b>晴れ</b>です。 <a href="https://example.com/a">ハロルド</a>と<code>run()</code>。',
                      texts)
        self.assertIn('おはよう', texts)
        self.assertIn('さようなら', texts)
        self.assertNotIn('42', texts)                                        # 글자 없는 칸
        joined = '\n'.join(texts)
        for skipped in ('color', 'x = ', 'ねこ   ねこ', '<!--'):                # style·script·pre·주석
            self.assertNotIn(skipped, joined)
        self.assertEqual(texts.count('こんにちは'), 1)                        # translate="no"는 건너뜀
        # 여러 줄 태그도 문장 안에 남는다(속성 사이 공백만 한 칸으로)
        self.assertIn('<a href="x.html">ねこ</a>です', texts)
        # 루비는 바탕 글자만: 낱말이 토큰으로 쪼개지지 않는다
        self.assertIn('猫です', texts)

    def test_inline_code_and_ruby_readings_are_protected_whole(self):
        masked, tokens = protect('<ruby>猫<rt>ねこ</rt></ruby>と<code>run()</code>')
        self.assertIn('<rt>ねこ</rt>', tokens.values())
        self.assertIn('<code>run()</code>', tokens.values())
        self.assertNotIn('ねこ', masked)

    def test_pretty_printed_inline_tags_keep_the_sentence_together(self):
        # 전자책 도구가 보기 좋게 줄을 나눈 태그(실제 EPUB에서 흔함): 예전에는 여기서 문장이 끊겼다.
        source = ('<p>Online editions are available (<a class="ulink"\n\t\thref="http://x.com/?a=1"\n\t\t'
                  'target="_top">x.com</a>). Wrap <code\n\tclass="literal">div</code> and it'
                  '<span epub:type="pagebreak" title="228"\n\t/> is called a tide.</p>')
        doc = prepare(source, '.xhtml')
        self.assertEqual([segment.text for segment in doc.segments],
                         ['Online editions are available (<a class="ulink" href="http://x.com/?a=1" target="_top">'
                          'x.com</a>). Wrap <code class="literal">div</code> and it<span epub:type="pagebreak" '
                          'title="228" /> is called a tide.'])
        masked, _tokens = protect(doc.segments[0].text)
        self.assertNotIn('<', masked)                                       # 태그는 모두 보호 토큰
        out = translate_all(doc)
        self.assertTrue(markup.same_structure(source, out))
        verify_codes(doc, out)

    def test_ruby_readings_are_dropped_from_the_translation(self):
        source = '<p><ruby>二声<rp>(</rp><rt>ふたこえ</rt><rp>)</rp></ruby>で<ruby>鶏<rt>にわとり</rt></ruby>を追う。</p>'
        doc = prepare(source, '.html')
        self.assertEqual([segment.text for segment in doc.segments], ['二声で鶏を追う。'])
        out = render(doc, ['두 번 소리쳐 닭을 쫓는다.'])
        self.assertEqual(out, '<p>두 번 소리쳐 닭을 쫓는다.</p>')
        verify_codes(doc, out)

    def test_a_url_before_japanese_text_does_not_swallow_the_sentence(self):
        masked, tokens = protect('青空文庫（http://www.aozora.gr.jp）で作られました。入力、校正')
        self.assertEqual(list(tokens.values()), ['http://www.aozora.gr.jp'])
        self.assertIn('で作られました', masked)
        _masked, tokens = protect('자세한 내용은 https://example.com/help에 있다')
        self.assertEqual(list(tokens.values()), ['https://example.com/help'])

    def test_render_keeps_markup_and_escapes_bare_ampersands(self):
        doc = prepare(PAGE, '.html')
        out = translate_all(doc)
        self.assertIn('<title>고양이の本</title>', out)
        self.assertIn('<b>맑음</b>', out)
        self.assertIn('<pre>ねこ   ねこ</pre>', out)
        self.assertIn('<script>if (a<b) { x = "<p>ねこ</p>"; }</script>', out)
        self.assertEqual(markup.tags(PAGE), markup.tags(out))
        verify_codes(doc, out)
        outputs = [segment.text.replace('おはよう', 'R&D') for segment in doc.segments]
        self.assertIn('<li>R&amp;D</li>', render(doc, outputs))
        # 원문의 '&amp;amp;'가 번역으로 갈라져도 저장 검사에 걸리지 않는다(실제 EPUB에서 발견)
        doc = prepare('<p>an &amp;amp; entity</p>', '.html')
        verify_codes(doc, render(doc, ['an &amp; amp; entity']))

    def test_a_changed_tag_is_refused(self):
        doc = prepare(PAGE, '.html')
        outputs = [segment.text.replace('<b>', '<i>') for segment in doc.segments]
        with self.assertRaises(ValueError):
            render(doc, outputs)

    def test_broken_xhtml_is_refused(self):
        source = chapter('t', '<p>ねこ</p>')
        doc = prepare(source, '.xhtml')
        self.assertTrue(markup.same_structure(source, translate_all(doc)))
        self.assertFalse(markup.same_structure(source, source.replace('<p>ねこ', '<p>ねこ & ')))

    def test_legacy_encoded_page_is_written_as_utf8_with_its_declaration(self):
        source = '<html><head><meta charset="euc-kr"></head><body><p>안녕하세요. 오늘은 날씨가 좋네요.</p></body></html>'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'page.htm'
            path.write_bytes(source.encode('cp949'))
            text, codec = read_source(path)
            self.assertEqual(codec, 'cp949')
            data = output_bytes(prepare(text, '.htm'), text, codec, path)
        self.assertIn('<meta charset="UTF-8">', data.decode('utf-8'))

    def test_markup_suffixes_are_supported_and_found_in_folders(self):
        self.assertTrue({'.html', '.htm', '.xhtml', '.epub'} <= SUPPORTED)
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('a.html', 'b.epub', 'c.css'):
                (Path(tmp) / name).write_text('x')
            files, others = scan_folder(Path(tmp))[:2]
            self.assertEqual(sorted(p.name for p in files), ['a.html', 'b.epub'])

    def test_service_end_to_end_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'page.html'
            path.write_text(PAGE, encoding='utf-8')
            service = TranslationService(FakeInference(), lambda endpoint: FakeModel())
            done = service.translate_file(path, model='test-local:1', output_path=Path(tmp) / 'out.html')
            out = done.output.read_text(encoding='utf-8')
        self.assertIn('<h1 class="t">안녕하세요</h1>', out)
        self.assertIn('<td>안녕히</td>', out)
        self.assertEqual(markup.tags(PAGE), markup.tags(out))


class EpubTests(unittest.TestCase):
    def test_view_follows_reading_order_then_nav_and_ncx(self):
        book = markup.Book(epub())
        self.assertEqual(book.parts, ['OEBPS/text/b.xhtml', 'OEBPS/text/a.xhtml', 'OEBPS/nav.xhtml',
                                      'OEBPS/toc.ncx'])
        doc = prepare(markup.read_epub(epub()), '.epub')
        texts = [segment.text for segment in doc.segments]
        self.assertEqual(texts[:3], ['第一章', '第一章', 'こんにちは、<em>ハロルド</em>。'])
        self.assertIn('おはよう &amp; ねこ', texts)
        self.assertNotIn('ハロルド', texts)                    # NCX의 저자 이름(docAuthor)은 그대로
        self.assertIn('ねこの本', texts)                       # NCX 책 제목

    def test_only_changed_documents_are_rewritten(self):
        raw = epub()
        view = markup.read_epub(raw)
        doc = prepare(view, '.epub')
        new = translate_all(doc)
        verify_codes(doc, new)
        data = markup.write_epub(raw, view, new)
        before, after = zipfile.ZipFile(io.BytesIO(raw)), zipfile.ZipFile(io.BytesIO(data))
        self.assertEqual(before.namelist(), after.namelist())
        first = after.infolist()[0]
        self.assertEqual((first.filename, first.compress_type), ('mimetype', zipfile.ZIP_STORED))
        changed = [name for name in before.namelist() if before.read(name) != after.read(name)]
        self.assertEqual(sorted(changed), ['OEBPS/text/a.xhtml', 'OEBPS/text/b.xhtml', 'OEBPS/toc.ncx'])
        self.assertIn('<p>안녕하세요、<em>해럴드</em>。</p>', after.read('OEBPS/text/b.xhtml').decode())
        self.assertIn('<docAuthor><text>ハロルド</text></docAuthor>', after.read('OEBPS/toc.ncx').decode())

    def test_changed_source_or_documents_are_refused(self):
        raw = epub()
        view = markup.read_epub(raw)
        with self.assertRaises(ValueError):
            markup.write_epub(raw, view.replace('さようなら', 'x'), view)
        with self.assertRaises(ValueError):
            markup.write_epub(raw, view, view + markup.DOC_BREAK + 'extra')

    def test_not_an_epub(self):
        with self.assertRaises(ValueError):
            markup.Book(b'not a zip')
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('mimetype', 'application/epub+zip')
        with self.assertRaises(ValueError):
            markup.Book(buffer.getvalue())

    def test_encrypted_text_is_refused_but_obfuscated_fonts_are_fine(self):
        def encryption(uri):
            return ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
                    'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:CipherData>'
                    '<enc:CipherReference URI="%s"/></enc:CipherData></enc:EncryptedData></encryption>' % uri)
        base = {'OEBPS/text/b.xhtml': chapter('t', '<p>ねこ</p>'), 'OEBPS/text/a.xhtml': chapter('t', '<p>x</p>')}
        markup.Book(epub(dict(base, **{'META-INF/encryption.xml': encryption('OEBPS/fonts/a.otf')})))
        with self.assertRaises(ValueError):
            markup.Book(epub(dict(base, **{'META-INF/encryption.xml': encryption('OEBPS/text/b.xhtml')})))

    def test_service_end_to_end_epub(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'book.epub'
            path.write_bytes(epub())
            service = TranslationService(FakeInference(), lambda endpoint: FakeModel())
            done = service.translate_file(path, model='test-local:1')
            self.assertEqual(done.output.suffix, '.epub')
            archive = zipfile.ZipFile(done.output)
            self.assertIn('<p>안녕히</p>', archive.read('OEBPS/text/a.xhtml').decode())
            self.assertEqual(archive.read('OEBPS/cover.png'), b'\x89PNG\r\n')


if __name__ == '__main__':
    unittest.main()

"""Tests for mif2md, mif2adoc and mif2rtf. Run from the repository root:

    python3 -m unittest discover tests

The expected outputs in samples/sample/expected/ are rewritten instead of compared when
the environment variable UPDATE_EXPECTED=1 is set. Tests that need pandoc or Asciidoctor
are skipped when the program is not installed.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mifdoc import mif, model as m  # noqa: E402
from mifdoc.asciidoc import AsciiDocWriter, protect_line_start  # noqa: E402
from mifdoc.builder import Builder, drawing_name, split_index  # noqa: E402
from mifdoc.dump import dump  # noqa: E402
from mifdoc.frameimage import MAGIC, to_png  # noqa: E402
from mifdoc.formats import list_marker, numbering, read_colors, symbol_bullet  # noqa: E402
from mifdoc.markdown import MarkdownWriter, escape, escape_line_start  # noqa: E402
from mifdoc.roles import Mapping, is_sub, tag_number, tag_role  # noqa: E402
from mifdoc.rtf import RtfWriter, esc as rtf_esc  # noqa: E402

SAMPLE = os.path.join(ROOT, 'samples', 'sample')
EXPECTED = os.path.join(SAMPLE, 'expected')
OUTPUTS = {'sample.md': ('mif2md.py', []), 'sample-gfm.md': ('mif2md.py', ['--flavor', 'gfm']),
           'sample.adoc': ('mif2adoc.py', []), 'sample.rtf': ('mif2rtf.py', [])}
EXTENSIONS = {'mif2adoc.py': '.adoc', 'mif2rtf.py': '.rtf'}

# Text that is markup somewhere in Markdown or AsciiDoc; each must come out unchanged.
TRICKY = [
    'a * b *c* d', 'snake_case and _under_ __x__', '`tick` and ``x``', '# hash at start', 'x#y#z',
    '^sup^ ~sub~ ~~strike~~', 'C++ and a+b+c', '[x] [[id]] [a](b) link:foo[bar]',
    '{author} {#id}', 'a|b', 'C:\\path\\ and back\\slash', 'a -- b a--b --x', '<<ref>> <tag>',
    'x -> y => z <- w <= v', '100$ and $x$ & &amp; &#169;', '@cite', '1. not a list',
    '1) nor this', 'a. nor this', '- or this', '+ this', '> quote', '= title', '% title',
    ': def', '(1) list', 'a::b term:: c;; d', '((idx)) (((idx2)))', '(C) (R) (TM)',
    'footnote:[x] image:a.png[] pass:[x]', 'NOTE: not an admonition', 'include::x[]',
    'ends with backslash\\',
]


def tricky_table(code_cell):
    """A table with one row per TRICKY string; the second column holds inline code with a
    vertical bar, or (code_cell=True) a paragraph and a code block with one."""
    rows = []
    for t in TRICKY:
        if code_cell:
            second = m.Cell([m.Paragraph([m.Text('x')]), m.CodeBlock('a | b')])
        else:
            second = m.Cell([m.Paragraph([m.Text('a|b', frozenset({m.CODE}))])])
        rows.append(m.Row('body', [m.Cell([m.Paragraph([m.Text(t)])]), second]))
    return m.Document(blocks=[m.Table([72.0, 72.0], rows)])


def html_cells(html_text):
    """The text of every table cell in an HTML page, tags removed."""
    import html
    cells = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', html_text, re.S)
    return [html.unescape(re.sub(r'<[^>]+>', '', c)).strip() for c in cells]


def build(path, warnings=None):
    root, _ = mif.load(path)
    return Builder(root, path, warn=(warnings.append if warnings is not None else lambda s: None)).build()


def run_tool(script, args, mif_path, out_dir):
    out = os.path.join(out_dir, 'out' + EXTENSIONS.get(script, '.md'))
    p = subprocess.run([sys.executable, os.path.join(ROOT, script), mif_path, out] + args,
                       capture_output=True, text=True)
    if p.returncode:
        raise AssertionError(p.stderr)
    with open(out, encoding='utf-8') as f:
        return f.read(), p.stderr


class ParserTest(unittest.TestCase):
    def test_tree_and_strings(self):
        root = mif.parse("<A <B `x\\>y \\q\\Q'> <C 1.5 mm> # comment\n <D <E `'>>>")
        a = root.get('A')
        self.assertEqual(a.str('B'), "x>y '`")
        self.assertEqual(a.val('C'), '1.5 mm')
        self.assertEqual(a.get('D').str('E'), '')
        self.assertEqual([n.name for n in root.find('E')], ['E'])

    def test_frameroman_table(self):
        """Codes where FrameRoman differs from Mac Roman (Adobe's character set tables)."""
        got = mif.unescape('\\xba \\xb0 \\xb2 \\xca \\xdb \\xfb \\xb8 \\x92 \\x93 ')
        self.assertEqual(got, '\N{VULGAR FRACTION ONE HALF}\N{MULTIPLICATION SIGN}'
                              '\N{LATIN SMALL LETTER ETH}\N{LATIN SMALL LETTER THORN}'
                              '\N{CURRENCY SIGN}\N{DEGREE SIGN}\N{SUPERSCRIPT THREE}'
                              '\N{LATIN SMALL LETTER I WITH ACUTE}\N{LATIN SMALL LETTER I WITH GRAVE}')

    def test_frameroman_forced_return(self):
        root = mif.parse("<Para <ParaLine <String `one\\x09 two'>>>")
        doc = Builder(root, 'x.mif', warn=lambda s: None).build()
        inl = doc.blocks[0].inlines
        self.assertEqual([type(i).__name__ for i in inl], ['Text', 'LineBreak', 'Text'])

    def test_frameroman(self):
        self.assertEqual(mif.unescape('Gr\\x9f\\xa7e \\x11 x'), 'Grüße \N{NO-BREAK SPACE}x')

    def test_not_mif(self):
        with tempfile.NamedTemporaryFile('w', suffix='.mif', delete=False) as f:
            f.write('hello')
        try:
            with self.assertRaises(ValueError):
                mif.load(f.name)
        finally:
            os.unlink(f.name)


class RulesTest(unittest.TestCase):
    def test_numbering(self):
        self.assertEqual(numbering('S:<n+>.\t'), ('ordered', False))
        self.assertEqual(numbering('<n=1>.\\t'), ('ordered', True))
        self.assertEqual(numbering('B:\u2022\\t'), ('bullet', None))
        self.assertEqual(numbering('T:Table <n+>: '), (None, None))
        self.assertEqual(numbering('Caution: '), (None, None))
        self.assertEqual(numbering(None), (None, None))

    def test_index_entries(self):
        self.assertEqual(split_index('a;b:c<$nopage>;[sort]d'), [['a'], ['b', 'c'], ['d']])

    def test_hed_and_head_headings(self):
        headings = ['H-Hed', 'H2-SubHed', '1Hed', '2Hed', 'Hed', 'ChapHead', 'ChapterHead',
                    'PartHead', 'SideHead', 'Head1', 'Head 2', 'Head_3', 'Head.1', 'HEAD',
                    'SUBHEAD', 'head-2', 'sub-head', 'Subhead', 'Subhed', 'Heading1', 'Headline',
                    'AfterwordHeading', 'NachwortHeading', 'NachtragHeading']
        others = ['Header', 'HEADER', 'Attached', 'Finished', 'Shed', 'Ahead', 'Hedge', 'Overhead',
                  'Forehead', 'Bulkhead', 'Masthead', 'Heads', 'TableHead', 'CellHead',
                  'ColumnHead', 'RunInHead', 'BodyAfterHead', 'BodyAfterHed', 'FirstAfterHead',
                  'BodyAfterHeading', 'HeadNote', 'HeadRule', 'RunningHead', 'RunHead', 'FigHead',
                  '1c-1HedContinue']
        self.assertEqual([t for t in headings if tag_role(t) != 'heading'], [])
        self.assertEqual([t for t in others if tag_role(t) == 'heading'], [])

    def test_tag_number_and_sub(self):
        numbers = {'Heading2': 2, 'Title2': 2, 'title.0': 0, '2Hed': 2, '1c-1HedContinue': 1,
                   'H-Hed': None, 'ChapHead': None}
        self.assertEqual({t: tag_number(t) for t in numbers}, numbers)
        self.assertEqual([t for t in ('SubHeading', 'H2-SubHed', 'sub-head', 'SUBHEAD', 'Subhed')
                          if not is_sub(t)], [])
        self.assertEqual([t for t in ('Heading', 'H-Hed', 'ChapHead') if is_sub(t)], [])


class SampleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.warnings = []
        cls.doc = build(os.path.join(SAMPLE, 'sample.mif'), cls.warnings)

    def blocks(self, kind):
        return [b for b in self.doc.blocks if isinstance(b, kind)]

    def test_title_language_headings(self):
        self.assertEqual(m.plain(self.doc.title), 'Sample Document')
        self.assertEqual(self.doc.lang, 'en-US')
        self.assertEqual([(h.level, m.plain(h.inlines)) for h in self.blocks(m.Heading)],
                         [(1, 'Introduction'), (2, 'Lists'), (2, 'Tables and graphics'),
                          (2, 'More structures'), (3, 'Lists with references'),
                          (4, 'Formatting and quotes')])  # 12 pt Heading3 before 12 pt Subsection
        self.assertEqual(self.blocks(m.Heading)[0].anchors, ['introduction'])

    def test_lists(self):
        bullets, first, second = self.blocks(m.ListBlock)[:3]
        self.assertFalse(bullets.ordered)
        self.assertEqual(len(bullets.items), 2)
        self.assertIsInstance(bullets.items[0][1], m.ListBlock)  # nested bullet
        self.assertEqual(m.plain(bullets.items[1][1].inlines),   # continuation paragraph
                         'A paragraph that continues the second bullet.')
        self.assertEqual((first.ordered, len(first.items)), (True, 2))
        self.assertEqual(len(second.items), 1)  # <n=1> started a new list

    def test_code_merged(self):
        self.assertEqual(self.blocks(m.CodeBlock)[0].text, 'for x in range(3):\n    print(x * 2)')

    def test_inline_styles(self):
        para = self.blocks(m.Paragraph)[1]
        styles = {i.text: i.style for i in para.inlines if isinstance(i, m.Text)}
        self.assertEqual(styles['italic'], {m.ITALIC})
        self.assertEqual(styles['bold'], {m.BOLD})
        self.assertEqual(styles['code_text()'], {m.CODE})
        self.assertEqual(styles['2'], {m.SUPER})
        self.assertTrue(any(isinstance(i, m.FootnoteRef) for i in para.inlines))
        terms = [i.levels for i in self.blocks(m.Heading)[0].inlines if isinstance(i, m.IndexTerm)]
        self.assertEqual(terms, [['Introduction'], ['Sample', 'first entry']])

    def test_hidden_condition_and_variables(self):
        texts = [m.plain(p.inlines) for p in self.blocks(m.Paragraph)]
        self.assertIn('Hidden text follows.', texts)
        # a page variable stays in the model for RTF; Markdown leaves it out with a warning
        self.assertIn('Version 1.2, pages: ', texts)
        var = next(i for p in self.blocks(m.Paragraph) for i in p.inlines if isinstance(i, m.PageVariable))
        self.assertEqual((var.name, var.parts), ('Page Count', [m.FieldCode('pages', '', '1')]))
        warnings = []
        MarkdownWriter('pandoc', warnings.append).write(self.doc)
        self.assertTrue(any('Page Count' in w for w in warnings))

    def test_cross_reference(self):
        link = next(i for p in self.blocks(m.Paragraph) for i in p.inlines if isinstance(i, m.Link))
        self.assertEqual(link.target, 'introduction')
        self.assertEqual(m.plain(link.children), '\u201cIntroduction\u201d on page 2')
        self.assertTrue(any(isinstance(i, m.PageRef) for i in link.children))

    def test_table(self):
        t = self.blocks(m.Table)[0]
        self.assertEqual(m.plain(t.title), 'Sample table')
        self.assertEqual(t.label, 'Table 1: ')
        self.assertEqual([r.kind for r in t.rows], ['head', 'body', 'body'])
        span2, covered, tall = t.rows[1].cells
        self.assertEqual((span2.colspan, covered, tall.rowspan), (2, None, 2))
        self.assertEqual(len(tall.blocks), 2)
        self.assertIsNone(t.rows[2].cells[2])

    def test_image(self):
        img = self.blocks(m.ImageBlock)[0].image
        self.assertTrue(img.source.endswith(os.path.join('Graphics', 'dot.png')))
        self.assertEqual(img.width_pct, 50)

    def test_list_with_reference_table_and_inline_image(self):
        steps, more = self.blocks(m.ListBlock)[3:5]
        self.assertEqual((steps.ordered, steps.start, len(steps.items)), (True, 1, 3))
        link = next(i for i in steps.items[0][0].inlines if isinstance(i, m.Link))
        self.assertEqual(link.target, 'tables-and-graphics')
        self.assertIsInstance(steps.items[1][1], m.Table)      # anchored in the list item
        self.assertTrue(any(isinstance(i, m.Image) for i in steps.items[2][0].inlines))
        self.assertEqual(more.start, 4)                         # the list goes on after a paragraph

    def test_second_table(self):
        t = self.blocks(m.ListBlock)[3].items[1][1]
        self.assertEqual(m.plain(t.title), 'Parts')
        self.assertTrue(t.title_below)
        self.assertEqual([r.kind for r in t.rows], ['head', 'head', 'body', 'body', 'foot'])
        self.assertEqual(t.rows[0].cells[0].colspan, 2)
        numbered = t.rows[2].cells[0].blocks[0]
        self.assertEqual((numbered.ordered, len(numbered.items)), (True, 2))
        self.assertTrue(any(isinstance(i, m.FootnoteRef) for i in t.rows[2].cells[1].blocks[0].inlines))
        self.assertIsInstance(t.rows[3].cells[0].blocks[0], m.ImageBlock)
        self.assertFalse(t.rows[3].cells[1].blocks[0].ordered)

    def test_more_styles_quote_and_overlapping_graphics(self):
        para = next(p for p in self.blocks(m.Paragraph) if m.plain(p.inlines).startswith('Underlined'))
        styles = [i.style for i in para.inlines if isinstance(i, m.Text) and i.style]
        self.assertEqual(styles, [{m.UNDERLINE}, {m.STRIKE}, {m.SUB}])
        quote = self.blocks(m.Quote)[0]
        self.assertEqual(len(quote.blocks), 2)
        self.assertEqual(len(self.blocks(m.ImageBlock)), 3)  # one frame with two graphics
        self.assertTrue(any('overlapping graphics' in w for w in self.warnings))

    def test_committed_sample_is_up_to_date(self):
        """make_sample.py must reproduce the committed files exactly (written into a
        temporary folder, so that running the tests changes nothing)."""
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, os.path.join(SAMPLE, 'make_sample.py'), tmp], check=True)
            for name in ('sample.mif', 'sample-mif7.mif', os.path.join('Graphics', 'dot.png')):
                with open(os.path.join(tmp, name), 'rb') as a, open(os.path.join(SAMPLE, name), 'rb') as b:
                    self.assertEqual(a.read(), b.read(), name)

    def test_mif7_same_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            for script, args in OUTPUTS.values():
                a, _ = run_tool(script, args, os.path.join(SAMPLE, 'sample.mif'), tmp)
                b, _ = run_tool(script, args, os.path.join(SAMPLE, 'sample-mif7.mif'), tmp)
                self.assertEqual(a, b, script + ' ' + ' '.join(args))

    def test_expected_output(self):
        update = os.environ.get('UPDATE_EXPECTED') == '1'
        with tempfile.TemporaryDirectory() as tmp:
            for name, (script, args) in OUTPUTS.items():
                text, _ = run_tool(script, args, os.path.join(SAMPLE, 'sample.mif'), tmp)
                if script != 'mif2rtf.py':  # RTF embeds its pictures instead
                    self.assertTrue(os.path.isfile(os.path.join(tmp, 'images', 'dot.png')))
                path = os.path.join(EXPECTED, name)
                if update:
                    os.makedirs(EXPECTED, exist_ok=True)
                    with open(path, 'w', encoding='utf-8', newline='\n') as f:
                        f.write(text)
                    continue
                with open(path, encoding='utf-8') as f:
                    self.assertEqual(text, f.read(), name)


BODY_CATALOG = "<PgfCatalog <Pgf <PgfTag `Body'> <PgfFont <FFamily `Times'> <FSize 10 pt>>>>"


def doc_from(body, extra='', rect='<ShapeRect 0 0 400 600>', catalog=BODY_CATALOG):
    """Build a document from MIF snippets: `extra` goes before the pages (catalogs, tables,
    frames), `body` into the text flow. Returns (document, warnings)."""
    text = ("<MIFFile 2015>\n" + catalog + "\n"
            + extra + "\n<Page <PageType BodyPage> <TextRect <ID 1> " + rect + ">>\n"
            "<TextFlow <Para <PgfTag `Body'> <ParaLine <TextRectID 1> <String `start'>>>\n"
            + body + "\n>\n")
    warnings = []
    root = mif.parse(text)
    doc = Builder(root, os.path.join(SAMPLE, 'snippet.mif'), warn=warnings.append).build()
    return doc, warnings


def para(*items):
    return "<Para <ParaLine " + ' '.join(items) + ">>"


def table_mif(rows, ncols=2, title='', fmt='', tag='Format A'):
    return (f"<Tbls <Tbl <TblID 1> <TblTag `{tag}'> {fmt} <TblNumColumns {ncols}> {title} "
            f"<TblBody {rows}>>>")


def cell(text, extra=''):
    return f"<Cell {extra} <CellContent <Para <ParaLine <String `{text}'>>>>>"


class ReferenceTest(unittest.TestCase):
    """Rules of Adobe's MIF Reference that the sample document does not exercise."""

    def blocks(self, doc, kind):
        return [b for b in doc.blocks if isinstance(b, kind)]

    def test_embedded_graphic_facets(self):
        frame = ("<AFrames <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 100 100>\n"
                 " <ImportObject <ImportObEditor `x'> <ImportObFile `2.0 internal inset'>\n"
                 "=EPSI\n&%v\n&<< /a (b) >> def # not a comment `x\n&\\x\n&3E3C\n&\\x\n=EndInset\n"
                 " <ShapeRect 0 0 100 100>>>>")
        doc, warnings = doc_from(para('<AFrame 1>') + para("<String `after'>"), frame)
        self.assertEqual([m.plain(p.inlines) for p in self.blocks(doc, m.Paragraph)],
                         ['start', 'after'])
        self.assertFalse(self.blocks(doc, m.ImageBlock))
        self.assertTrue(any('EPSI' in w for w in warnings))
        ob = mif.parse(frame).find('ImportObject')[0]
        self.assertIsNotNone(ob.get('ShapeRect'))  # the data did not swallow the statement

    def test_table_title_footnote(self):
        title = ("<TblTitle <TblTitleContent <Notes <FNote <ID 7> "
                 "<Para <ParaLine <String `the note'>>>>> "
                 "<Para <ParaLine <String `Title'> <FNote 7>>>>>")
        doc, _ = doc_from(para('<ATbl 1>'), table_mif('<Row ' + cell('a') + cell('b') + '>',
                                                      title=title))
        t = self.blocks(doc, m.Table)[0]
        self.assertEqual(m.plain(t.title), 'Title')
        self.assertTrue(any(isinstance(i, m.FootnoteRef) for i in t.title))

    def test_title_placement_from_catalog(self):
        catalog = ("<TblCatalog <TblFormat <TblTag `Hidden'> <TblTitlePlacement None>> "
                   "<TblFormat <TblTag `Below'> <TblTitlePlacement InFooter>>>")
        title = "<TblTitle <TblTitleContent <Para <ParaLine <String `Title'>>>>>"
        row = '<Row ' + cell('a') + cell('b') + '>'
        doc, _ = doc_from(para('<ATbl 1>'), catalog + table_mif(row, title=title, tag='Hidden'))
        self.assertIsNone(self.blocks(doc, m.Table)[0].title)
        doc, _ = doc_from(para('<ATbl 1>'), catalog + table_mif(row, title=title, tag='Below'))
        self.assertTrue(self.blocks(doc, m.Table)[0].title_below)

    def test_extra_and_missing_cells(self):
        rows = '<Row ' + cell('a') + cell('b') + cell('extra') + '> <Row ' + cell('c') + '>'
        doc, _ = doc_from(para('<ATbl 1>'), table_mif(rows))
        t = self.blocks(doc, m.Table)[0]
        self.assertEqual(len(t.widths), 2)
        self.assertEqual([len(r.cells) for r in t.rows], [2, 2])
        self.assertEqual(t.rows[1].cells[1].blocks, [])  # missing cell: empty

    def test_hidden_row_inside_straddle(self):
        catalog = "<ConditionCatalog <Condition <CTag `Secret'> <CState CHidden>>>"
        rows = ('<Row ' + cell('A', '<CellRows 2>') + cell('b') + '>'
                "<Row <Conditional <InCondition `Secret'>> " + cell('') + cell('hidden') + '>'
                '<Row ' + cell('C') + cell('d') + '>')
        doc, _ = doc_from(para('<ATbl 1>'), catalog + table_mif(rows))
        t = self.blocks(doc, m.Table)[0]
        self.assertEqual(len(t.rows), 2)
        self.assertEqual(t.rows[0].cells[0].rowspan, 1)
        self.assertEqual(m.plain(t.rows[1].cells[0].blocks[0].inlines), 'C')

    def test_cell_that_shows_only_its_autonumber(self):
        """Column titles can be fixed labels in the format, with nothing typed in the cell."""
        def label(text, pgf=''):
            return "<Cell <CellContent " + tagged(pgf + "<PgfNumString `" + text + "'>") + ">>"
        head = '<TblH <Row ' + label('Left') + cell('Mid') + label('Right\\t') + '>>'
        counter = r"<Pgf <PgfAutoNum Yes> <PgfNumFormat `<n+\>.'>>"
        rows = '<Row ' + cell('b') + label('\N{BULLET}\\t') + label('1.', counter) + '>'
        doc, _ = doc_from(para('<ATbl 1>'), table_mif(rows, 3, title=head))
        t = self.blocks(doc, m.Table)[0]
        shown = [[m.plain(c.blocks[0].inlines).strip() for c in r.cells] for r in t.rows]
        self.assertEqual(shown, [['Left', 'Mid', 'Right'], ['b', '\N{BULLET}', '1.']])
        self.assertIn('Left', '\n'.join(dump(doc)))
        self.assertIn('Right', RtfWriter(lambda w: None).write(doc))
        self.assertIn('Right', MarkdownWriter('pandoc', lambda w: None).write(doc))

    def test_cell_without_autonumber_stays_empty(self):
        rows = "<Row <Cell <CellContent <Para <PgfNumString ` \\t'> <ParaLine >>>>>"
        doc, _ = doc_from(para('<ATbl 1>'), table_mif(rows, 1))
        self.assertEqual(self.blocks(doc, m.Table)[0].rows[0].cells[0].blocks, [])

    def test_paragraph_that_shows_only_its_autonumber(self):
        doc, _ = doc_from(tagged("<PgfNumString `Note:'>"))
        self.assertEqual(m.plain(self.blocks(doc, m.Paragraph)[-1].inlines).strip(), 'Note:')

    def test_counter_of_a_paragraph_holding_a_figure_left_out(self):
        frames = "".join(f"<Frame <ID {n}> <FrameType {kind}> <ShapeRect 0 0 100 100>"
                         " <ImportObject <ImportObFileDI `<c\\>Graphics<c\\>dot.png'>"
                         " <ShapeRect 0 0 100 50>>>" for n, kind in ((1, 'Below'), (2, 'Inline'),
                                                                      (3, 'Below')))
        body = (tagged("<PgfTag `Body'> <PgfNumString `8'>", "<AFrame 1>")
                + tagged("<PgfTag `Body'> <PgfNumString `9 '>", "<AFrame 2>")
                + tagged("<PgfTag `Body'> <PgfNumString `Figure 3: '>", "<AFrame 3>"))
        doc, _ = doc_from(body, "<AFrames " + frames + ">")
        texts = [m.plain(b.inlines) for b in doc.blocks if isinstance(b, m.Paragraph)]
        self.assertEqual(texts, ['start', '', 'Figure 3: '])   # a label is kept
        self.assertEqual(len(list(m.walk_images(doc.blocks))), 3)

    def test_autonumber_without_text_left_out(self):
        catalog = "<ConditionCatalog <Condition <CTag `Secret'> <CState CHidden>>>"
        body = (tagged("<PgfTag `Heading1'> <PgfNumString `Chapter 1'>")
                + tagged("<Pgf <PgfAutoNum Yes> <PgfNumFormat `\N{BULLET}\\t'>> "
                         "<PgfNumString `\N{BULLET}\\t'>")
                + tagged("<PgfNumString `Note:'>", "<Conditional <InCondition `Secret'>>",
                         "<String `hidden'>", "<Unconditional >"))
        doc, _ = doc_from(body, catalog)
        self.assertEqual([m.plain(b.inlines) for b in doc.blocks], ['start'])

    def test_markers_by_name(self):
        body = para("<Marker <MType 25> <MTypeName `Index'> <MText `term'>>",
                    "<Marker <MType 2> <MTypeName `Comment'> <MText `not an index entry'>>",
                    "<String `x'>")
        doc, _ = doc_from(body)
        terms = [i.levels for i in self.blocks(doc, m.Paragraph)[1].inlines
                 if isinstance(i, m.IndexTerm)]
        self.assertEqual(terms, [['term']])

    def test_tracked_changes_accepted(self):
        catalog = ("<ConditionCatalog <Condition <CTag `FM8_TRACK_CHANGES_ADDED'> <CState CHidden>>"
                   " <Condition <CTag `FM8_TRACK_CHANGES_DELETED'> <CState CShown>>>")
        body = para("<String `a '>",
                    "<Conditional <InCondition `FM8_TRACK_CHANGES_DELETED'>> <String `old'>",
                    "<Conditional <InCondition `FM8_TRACK_CHANGES_ADDED'>> <String `new'>",
                    "<Unconditional> <String ` b'>")
        doc, warnings = doc_from(body, catalog)
        self.assertEqual(m.plain(self.blocks(doc, m.Paragraph)[1].inlines), 'a new b')
        self.assertTrue(any('tracked changes' in w for w in warnings))

    def test_language_names(self):
        extra = "<Document <DLanguage German1996>>"
        doc, _ = doc_from(para("<String `x'>"), extra)
        self.assertEqual(doc.lang, 'de')

    def test_special_characters_in_strings(self):
        doc, _ = doc_from(para("<String `Sil\N{SOFT HYPHEN}be one\N{LINE SEPARATOR}two'>"))
        inl = self.blocks(doc, m.Paragraph)[1].inlines
        self.assertEqual(m.plain(inl), 'Silbe one two')
        self.assertTrue(any(isinstance(i, m.LineBreak) for i in inl))

    def test_units(self):
        from mifdoc.formats import lengths
        got = lengths('1 millimeter 1 centimeter 1 cicero 1 didot 1 px 1 pica 1.0"')
        want = [72 / 25.4, 72 / 2.54, 12 * 0.01483 * 72, 0.01483 * 72, 0.75, 12.0, 72.0]
        for g, w in zip(got, want):
            self.assertAlmostEqual(g, w)

    def test_image_rotation_alt_text_and_columns(self):
        frame = ("<AFrames <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 300 300>"
                 " <ObjectAttribute <Tag `Alt Text'> <Value `A grey square'>>"
                 " <ImportObject <ImportObFileDI `<c\\>Graphics<c\\>dot.png'> <Angle 90.0>"
                 " <ShapeRect 0 0 100 50>>>>")
        rect = '<ShapeRect 0 0 420 600> <TRNumColumns 2> <TRColumnGap 20>'
        doc, _ = doc_from(para('<AFrame 1>'), frame, rect)
        img = self.blocks(doc, m.ImageBlock)[0].image
        self.assertEqual(img.width_pt, 50)       # turned by 90 degrees: the height
        self.assertEqual(img.width_pct, 25)      # of a 200 pt column
        self.assertEqual(img.alt, 'A grey square')


class HandWrittenMifTest(unittest.TestCase):
    """MIF as other programs or people write it: partial statements, macros, no pages."""

    def paras(self, doc):
        return [b for b in doc.blocks if isinstance(b, m.Paragraph)]

    def test_font_statements_build_on_the_current_font(self):
        doc, _ = doc_from(para("<Font <FAngle `Italic'>> <String `a'>",
                               "<Font <FWeight `Bold'>> <String `b'>",
                               "<Font <FTag `'>> <String `c'>"))
        styles = {i.text: i.style for i in self.paras(doc)[1].inlines}
        self.assertEqual(styles, {'a': {m.ITALIC}, 'b': {m.BOLD, m.ITALIC}, 'c': frozenset()})

    def test_filter_font_properties(self):
        doc, _ = doc_from(para("<Font <FBold Yes>> <String `bold'>",
                               "<Font <FTag `'> <FUnderlining NoUnderlining>> <String ` plain'>"))
        styles = {i.text: i.style for i in self.paras(doc)[1].inlines}
        self.assertEqual(styles, {'bold': {m.BOLD}, ' plain': frozenset()})

    def test_pgf_with_tag_loads_the_catalog_format(self):
        catalog = ("<PgfCatalog <Pgf <PgfTag `Body'> <PgfFont <FFamily `Times'>>>"
                   " <Pgf <PgfTag `Sample'> <PgfFont <FFamily `Courier'>>>>")
        body = "<Para <Pgf <PgfTag `Sample'> <PgfFont <FSize 9 pt>>> <ParaLine <String `x = 1'>>>"
        doc, _ = doc_from(body, catalog=catalog)
        self.assertEqual([b.text for b in doc.blocks if isinstance(b, m.CodeBlock)], ['x = 1'])

    def test_catalog_formats_inherit_from_the_one_above(self):
        catalog = ("<PgfCatalog <Pgf <PgfTag `Body'> <PgfFont <FFamily `Times'>>>"
                   " <Pgf <PgfTag `Sample'> <PgfFont <FFamily `Courier'>>> <Pgf <PgfTag `More'>>>")
        doc, _ = doc_from("<Para <PgfTag `More'> <ParaLine <String `y'>>>", catalog=catalog)
        self.assertEqual([b.text for b in doc.blocks if isinstance(b, m.CodeBlock)], ['y'])

    def test_syntax_details(self):
        doc, _ = doc_from("< Para < ParaLine < String `pilcrow \\u00B6'>>>"
                          "<Comment <Para <ParaLine <String `commented out'>>>>")
        self.assertEqual([m.plain(p.inlines) for p in self.paras(doc)],
                         ['start', 'pilcrow \N{PILCROW SIGN}'])

    def test_hed_heading_levels(self):
        catalog = ("<PgfCatalog <Pgf <PgfTag `Body'> <PgfFont <FSize 10 pt>>>"
                   " <Pgf <PgfTag `H-Hed'> <PgfFont <FSize 14 pt>>>"
                   " <Pgf <PgfTag `H2-SubHed'> <PgfFont <FSize 14 pt>>>"
                   " <Pgf <PgfTag `1Hed'> <PgfFont <FSize 12 pt>>>"
                   " <Pgf <PgfTag `2Hed'> <PgfFont <FSize 12 pt>>>>")
        body = ''.join(f"<Para <PgfTag `{tag}'> <ParaLine <String `{text}'>>>" for tag, text in
                       [('H-Hed', 'Usage'), ('H2-SubHed', 'Options'), ('1Hed', 'Overview'),
                        ('2Hed', 'Details')])
        doc, _ = doc_from(body, catalog=catalog)
        self.assertEqual([(h.level, m.plain(h.inlines)) for h in doc.blocks
                          if isinstance(h, m.Heading)],
                         [(1, 'Usage'), (2, 'Options'), (3, 'Overview'), (4, 'Details')])

    def test_body_after_head_is_a_paragraph(self):
        catalog = ("<PgfCatalog <Pgf <PgfTag `Body'> <PgfFont <FSize 10 pt>>>"
                   " <Pgf <PgfTag `H-Hed'> <PgfFont <FSize 12 pt>>>"
                   " <Pgf <PgfTag `BodyAfterHead'> <PgfFont <FSize 12 pt>>>>")
        body = ("<Para <PgfTag `H-Hed'> <ParaLine <String `Usage'>>>"
                "<Para <PgfTag `BodyAfterHead'> <ParaLine <String `Run the tool.'>>>")
        doc, _ = doc_from(body, catalog=catalog)
        self.assertEqual([m.plain(h.inlines) for h in doc.blocks if isinstance(h, m.Heading)],
                         ['Usage'])
        self.assertIn('Run the tool.', [m.plain(p.inlines) for p in self.paras(doc)])

    def test_no_pages(self):
        for text in ("<MIFFile 2015>\n<Para <ParaLine <String `hello'>>>",
                     "<MIFFile 2015>\n<TextFlow <Para <ParaLine <String `hello'>>>>"):
            root = mif.parse(text)
            doc = Builder(root, 'x.mif', warn=lambda s: None).build()
            self.assertEqual([m.plain(p.inlines) for p in self.paras(doc)], ['hello'])

    def test_cross_reference_without_text(self):
        extra = "<XRefFormats <XRefFormat <XRefName `Page'> <XRefDef `See <$paratext\\> on page<$pagenum\\>'>>>"
        body = (para("<Marker <MType 9> <MText `1: Body: Target'> <MCurrPage `4'>>", "<String `Target'>")
                + para("<XRef <XRefName `Page'> <XRefSrcText `1: Body: Target'>> <XRefEnd>"))
        doc, _ = doc_from(body, extra)
        link = self.paras(doc)[2].inlines[0]
        self.assertEqual((link.target, m.plain(link.children)), ('target', 'See Target on page4'))
        self.assertTrue(any(isinstance(i, m.PageRef) for i in link.children))

    def test_macros(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'defs.mif'), 'w') as f:
                f.write("define (Em, <Font <FAngle `Italic'>>)\n"
                        "define (Plain, <Font <FTag `'>>)\n")
            with open(os.path.join(tmp, 'doc.mif'), 'w') as f:
                f.write("<MIFFile 2015>\ninclude (defs.mif)\n"
                        "<Para <ParaLine <String `a '> <Em> <String `b'> <Plain>"
                        " <String ` include (not a file)'>>>\n")
            warnings = []
            root, _ = mif.load(os.path.join(tmp, 'doc.mif'), warnings.append)
            doc = Builder(root, os.path.join(tmp, 'doc.mif'), warn=warnings.append).build()
        styles = [(i.text, i.style) for i in self.paras(doc)[0].inlines]
        self.assertEqual(styles, [('a ', frozenset()), ('b', {m.ITALIC}),
                                  (' include (not a file)', frozenset())])
        self.assertFalse(warnings)


class RareFeaturesTest(unittest.TestCase):
    """Features of structured documents, condition expressions and other rare cases."""

    def paras(self, doc):
        return [m.plain(b.inlines) for b in doc.blocks if isinstance(b, m.Paragraph)]

    def test_boolean_expression_parser(self):
        from mifdoc.builder import bool_condition
        f = bool_condition('"comment"OR"summary"OR"detail\N{RIGHT DOUBLE QUOTATION MARK}')
        self.assertTrue(f({'summary'}))
        self.assertFalse(f({'other'}))
        g = bool_condition('NOT "a" AND ("b" OR "c")')
        self.assertEqual([g(t) for t in ({'b'}, {'a', 'b'}, {'c'}, set())], [True, False, True, False])
        for bad in ('"a" AND', '("a"', 'a OR "b"', '"a" "b"'):
            self.assertIsNone(bool_condition(bad), bad)

    def test_active_boolean_expression(self):
        catalog = ("<ConditionCatalog <Condition <CTag `a'> <CState CShown>>"
                   " <Condition <CTag `b'> <CState CShown>>>"
                   "<BoolCondCatalog <BoolCond <BoolCondTag `X'> <BoolCondExpr `\"a\" AND NOT \"b\"'>"
                   " <BoolCondState `Active'>>>")
        body = para("<String `0'>",
                    "<Conditional <InCondition `a'>> <String `1'>",
                    "<Conditional <InCondition `b'>> <String `2'>",
                    "<Conditional <InCondition `a'> <InCondition `b'>> <String `3'>",
                    "<Unconditional> <String `4'>")
        doc, _ = doc_from(body, catalog)
        self.assertEqual(self.paras(doc)[1], '014')

    def test_banner_text_and_element_cross_references(self):
        body = para("<String `a'> <BannerTextBegin> <String `Type the title here'>"
                    " <BannerTextEnd> <String `b '>",
                    "<XRef <XRefName `X'> <XRefSrcText `e1'> <XRefSrcIsElem Yes>> <String `see'>"
                    " <XRefEnd>")
        doc, warnings = doc_from(body)
        self.assertEqual(self.paras(doc)[1], 'ab see')
        self.assertTrue(any('elements of a structured document' in w for w in warnings))

    def test_hidden_table_column(self):
        catalog = "<ConditionCatalog <Condition <CTag `Secret'> <CState CHidden>>>"
        fmt = ("<TblFormat <TblColumn <TblColumnNum 1> <TableColumn <Conditional"
               " <InCondition `Secret'>>>>>")
        rows = ('<Row ' + cell('wide', '<CellColumns 2>') + cell('') + cell('c') + '>'
                '<Row ' + cell('a') + cell('secret') + cell('c2') + '>')
        doc, _ = doc_from(para('<ATbl 1>'), catalog + table_mif(rows, ncols=3, fmt=fmt))
        t = [b for b in doc.blocks if isinstance(b, m.Table)][0]
        self.assertEqual(len(t.widths), 2)
        self.assertEqual([[m.plain(c.blocks[0].inlines) for c in r.cells] for r in t.rows],
                         [['wide', 'c'], ['a', 'c2']])
        self.assertEqual(t.rows[0].cells[0].colspan, 1)

    def test_number_at_end(self):
        body = ("<Para <Pgf <PgfNumAtEnd Yes>> <PgfNumString ` (1)'>"
                " <ParaLine <String `Equation'>>>")
        doc, _ = doc_from(body)
        self.assertEqual(self.paras(doc)[1], 'Equation (1)')

    def test_graphic_by_url(self):
        frame = ("<AFrames <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 100 100>"
                 " <ImportObject <ImportURL `https://example.com/a.png'> <ShapeRect 0 0 100 100>>>>")
        doc, warnings = doc_from(para('<AFrame 1>'), frame)
        img = [b for b in doc.blocks if isinstance(b, m.ImageBlock)][0].image
        self.assertEqual(img.href, 'https://example.com/a.png')
        self.assertFalse(warnings)

    def test_text_flow_inside_text_frame(self):
        text = ("<MIFFile 2015>\n<Page <PageType BodyPage> <TextRect <ID 3> <ShapeRect 0 0 400 600>"
                " <TextFlow <Para <ParaLine <TextRectID 3> <String `nested'>>>>>>")
        doc = Builder(mif.parse(text), 'x.mif', warn=lambda s: None).build()
        self.assertEqual(self.paras(doc), ['nested'])

    def test_graphic_url_must_be_plain(self):
        frame = ("<AFrames <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 100 100>"
                 " <ImportObject <ImportURL `https://example.com/a.png[]pass:[x]'>>>>")
        doc, warnings = doc_from(para('<AFrame 1>'), frame)
        self.assertFalse([b for b in doc.blocks if isinstance(b, m.ImageBlock)])
        self.assertTrue(any('not a plain' in w for w in warnings))

    def test_book_file(self):
        with tempfile.NamedTemporaryFile('w', suffix='.mif', delete=False) as f:
            f.write('<Book 2015>\n<BookComponent <FileName `<c\\>ch1.fm\'>>\n')
        try:
            with self.assertRaisesRegex(ValueError, 'book file'):
                mif.load(f.name)
        finally:
            os.unlink(f.name)


class StyleTest(unittest.TestCase):
    """--style: page size, margins and formats taken from the MIF file."""

    @classmethod
    def setUpClass(cls):
        cls.style = build(os.path.join(SAMPLE, 'sample.mif')).style

    def test_style_values(self):
        st = self.style
        mm = 72 / 25.4
        self.assertAlmostEqual(st.page_width, 210 * mm, places=1)
        self.assertEqual([round(v / mm) for v in st.margins], [20, 30, 27, 20])
        self.assertEqual((st.body.family, st.body.size, st.body.leading, st.body.space_after),
                         ('Times', 11.0, 2.0, 6.0))
        self.assertEqual({n: (h.size, h.bold, h.italic) for n, h in st.headings.items()},
                         {1: (18.0, True, False), 2: (14.0, True, False),
                          3: (12.0, True, False), 4: (12.0, True, True)})
        self.assertEqual((st.title.size, st.code.family), (24.0, 'Courier New'))

    def test_margins_from_dmargins_without_pages(self):
        root = mif.parse('<MIFFile 2015>\n<Document <DPageSize 7.5" 9.0"> <DMargins 2" 1" .5" .5">>\n'
                         "<TextFlow <Para <ParaLine <String `x'>>>>")
        st = Builder(root, 'x.mif', warn=lambda s: None).build().style
        self.assertEqual([round(v) for v in st.margins], [72, 36, 36, 144])  # top right bottom left

    def test_style_files(self):
        from mifdoc.style import asciidoctor_theme, pandoc_defaults
        p = pandoc_defaults(self.style, 'sample')
        for needle in ('paperwidth=210.0mm', 'left=20.0mm', 'right=30.0mm', 'fontsize: 11pt',
                       '# mainfont: "Times"', '\\setlength{\\parskip}{6pt}',
                       '\\setkomafont{section}{\\fontsize{18pt}{21.6pt}\\selectfont\\sffamily\\bfseries}'):
            self.assertIn(needle, p)
        a = asciidoctor_theme(self.style, 'sample')
        for needle in ('size: [210.0mm, 297.0mm]', 'margin: [20.0mm, 30.0mm, 27.0mm, 20.0mm]',
                       'line-height: 1.18', '  h2:\n    font-size: 18\n    font-style: bold',
                       '  h5:\n    font-size: 12\n    font-style: bold_italic'):
            self.assertIn(needle, a)

    @unittest.skipUnless(shutil.which('pandoc'), 'pandoc not installed')
    def test_pandoc_reads_the_defaults_file(self):
        from mifdoc.style import pandoc_defaults
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'sample.pandoc.yaml')
            with open(path, 'w') as f:
                f.write(pandoc_defaults(self.style, 'sample'))
            p = subprocess.run(['pandoc', '-f', 'markdown', '-t', 'latex', '-s', '--defaults', path],
                               input='# Heading\n\nText\n', capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        for needle in ('{scrartcl}', 'paperwidth=210.0mm', '\\setkomafont{section}', '\\setlength{\\parskip}{6pt}'):
            self.assertIn(needle, p.stdout)

    @unittest.skipUnless(shutil.which('asciidoctor-pdf'), 'asciidoctor-pdf not installed')
    def test_asciidoctor_pdf_uses_the_theme(self):
        from mifdoc.style import asciidoctor_theme
        with tempfile.TemporaryDirectory() as tmp:
            theme = os.path.join(tmp, 'sample-theme.yml')
            with open(theme, 'w') as f:
                f.write(asciidoctor_theme(self.style, 'sample'))
            with open(os.path.join(tmp, 'x.adoc'), 'w') as f:
                f.write('= Title\n\n== Heading\n\nText.\n')
            p = subprocess.run(['asciidoctor-pdf', '-v', '--failure-level', 'WARN', '-a',
                                f'pdf-theme={theme}', os.path.join(tmp, 'x.adoc')],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(os.path.join(tmp, 'x.pdf'), 'rb') as f:
                pdf = f.read()
        box = re.search(rb'/MediaBox \[0 0 ([0-9.]+) ([0-9.]+)\]', pdf)
        self.assertEqual((round(float(box.group(1))), round(float(box.group(2)))), (595, 842))


def write_mif(folder, body, extra=''):
    """A small MIF file in `folder` with `body` in its text flow; returns its path."""
    path = os.path.join(folder, 'x.mif')
    with open(path, 'w', encoding='utf-8') as f:
        f.write("<MIFFile 2015>\n" + BODY_CATALOG + "\n" + extra +
                "\n<Page <PageType BodyPage> <TextRect <ID 1> <ShapeRect 0 0 400 600>>>\n"
                "<TextFlow <Para <PgfTag `Body'> <ParaLine <TextRectID 1> <String `start'>>>\n"
                + body + "\n>\n")
    return path


def run_cli(script, *args):
    return subprocess.run([sys.executable, os.path.join(ROOT, script), *args],
                          capture_output=True, text=True)


class RegressionTest(unittest.TestCase):
    """Problems found in a review, each reproduced with generated MIF."""

    def test_image_copies_never_overwrite(self):
        frames = ("<AFrames"
                  " <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 100 50>"
                  "  <ImportObject <ImportObFileDI `<c\\>Graphics<c\\>a.png'> <ShapeRect 0 0 100 50>>>"
                  " <Frame <ID 2> <FrameType Below> <ShapeRect 0 0 100 50>"
                  "  <ImportObject <ImportObFileDI `<c\\>images<c\\>a.png'> <ShapeRect 0 0 100 50>>>"
                  " <Frame <ID 3> <FrameType Below> <ShapeRect 0 0 100 50>"
                  "  <ImportObject <ImportObFileDI `<c\\>Graphics<c\\>..<c\\>Graphics<c\\>a.png'>"
                  "   <ShapeRect 0 0 100 50>>>>")
        with tempfile.TemporaryDirectory() as tmp:
            for folder, content in (('Graphics', b'graphic one'), ('images', b'the user\'s file')):
                os.makedirs(os.path.join(tmp, folder))
                with open(os.path.join(tmp, folder, 'a.png'), 'wb') as f:
                    f.write(content)
            mif_path = write_mif(tmp, para('<AFrame 1>') + para('<AFrame 2>') + para('<AFrame 3>'), frames)
            out = os.path.join(tmp, 'out.md')
            for _ in range(2):  # a second run must reuse the copies, not add new ones
                p = run_cli('mif2md.py', mif_path, out)
                self.assertEqual(p.returncode, 0, p.stderr)
            with open(os.path.join(tmp, 'images', 'a.png'), 'rb') as f:
                self.assertEqual(f.read(), b"the user's file")
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, 'images'))), ['a-2.png', 'a.png'])
            with open(out, encoding='utf-8') as f:
                links = re.findall(r'\]\(([^)]+)\)', f.read())
        self.assertEqual(links, ['images/a-2.png', 'images/a.png', 'images/a-2.png'])

    def test_line_breaks_at_start_and_end_are_dropped(self):
        doc, _ = doc_from(para("<Char HardReturn> <String `text'> <Char HardReturn>"))
        inl = [b for b in doc.blocks if isinstance(b, m.Paragraph)][1].inlines
        self.assertEqual([type(i).__name__ for i in inl], ['Text'])

    def test_emphasis_ends_before_a_no_break_space(self):
        doc, _ = doc_from(para("<String `See '> <Font <FWeight `Bold'>> <String `page'>",
                               "<Char HardSpace> <Font <FTag `'>> <String `2.'>"))
        for flavor in ('gfm', 'pandoc'):
            text = MarkdownWriter(flavor, lambda s: None).write(doc)
            self.assertIn('**page**\N{NO-BREAK SPACE}2.', text, flavor)
        self.assertIn('**page**\N{NO-BREAK SPACE}2.', AsciiDocWriter(lambda s: None).write(doc))

    def test_markdown_rules_and_attributes_stay_text(self):
        doc = m.Document(blocks=[
            m.Paragraph([m.Text('Name'), m.LineBreak(), m.Text('====')]),
            m.Paragraph([m.Text('----------')]),
            m.Paragraph([m.Link('x', [m.Text('Target')]), m.Text('{.big}')])])
        for flavor in ('pandoc', 'gfm'):
            text = MarkdownWriter(flavor, lambda s: None).write(doc)
            # no line of only = or - (a heading underline or a horizontal rule)
            self.assertFalse([line for line in text.splitlines() if line and set(line) <= set('-= ')])
        self.assertIn('\\{.big}', MarkdownWriter('pandoc', lambda s: None).write(doc))

    def test_variables(self):
        extra = ("<VariableFormats"
                 " <VariableFormat <VariableName `Seconds'> <VariableDef `<$second00\\>'>>"
                 " <VariableFormat <VariableName `Day'> <VariableDef `<$shortdayname\\>'>>"
                 " <VariableFormat <VariableName `Path'> <VariableDef `C:\\\\dir'>>>")
        body = para("<Variable <VariableName `Seconds'>> <String ` '>"
                    "<Variable <VariableName `Day'>> <String ` '> <Variable <VariableName `Path'>>")
        doc, warnings = doc_from(body, extra)
        text = m.plain([b for b in doc.blocks if isinstance(b, m.Paragraph)][1].inlines)
        self.assertRegex(text, r'^[0-9]{2} [A-Z][a-z]{2} C:\\dir$')
        self.assertFalse([w for w in warnings if 'not supported' in w])

    def test_unique_heading_ids(self):
        body = (para("<String `Results'>").replace("<Para", "<Para <PgfTag `Heading1'>", 1)
                + para("<Marker <MType 9> <MText `7: Body: Results'>> <String `Results'>")
                + para("<String `Results'>").replace("<Para", "<Para <PgfTag `Heading1'>", 1))
        catalog = BODY_CATALOG.replace(">>>>", ">>> <Pgf <PgfTag `Heading1'> <PgfFont <FSize 18 pt>>>>")
        doc, _ = doc_from(body, catalog=catalog)
        ids = [b.id or b.anchors[0] for b in doc.blocks if isinstance(b, m.Heading)]
        anchors = [i.id for b in doc.blocks if isinstance(b, m.Paragraph) for i in b.inlines
                   if isinstance(i, m.Anchor)]
        self.assertEqual(len(set(ids + anchors)), 3)

    def test_cli_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            mif_path = write_mif(tmp, para("<String `x'>"))
            p = run_cli('mif2md.py', mif_path, mif_path)
            self.assertIn('would overwrite the MIF file', p.stderr)
            p = run_cli('mif2md.py', mif_path, os.path.join(tmp, 'missing', 'out.md'))
            self.assertIn('does not exist', p.stderr)
            for content, message in (('{"paragraphs": ', 'not valid JSON'), ('[1, 2]', 'expected an object')):
                with open(os.path.join(tmp, 'map.json'), 'w') as f:
                    f.write(content)
                p = run_cli('mif2md.py', '--map', os.path.join(tmp, 'map.json'), mif_path)
                self.assertIn(message, p.stderr)
                self.assertIn('map.json', p.stderr)
                self.assertNotIn('Traceback', p.stderr)

    def test_encoding_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'x.mif')
            with open(path, 'wb') as f:
                f.write(b"<MIFFile 2015>\n<Para <ParaLine <String `caf\xe9'>>>\n")
            warnings = []
            mif.load(path, warnings.append)
            self.assertTrue(any('not valid UTF-8' in w for w in warnings))
            with open(path, 'w') as f:
                f.write("<MIFFile 2015>\n<MIFEncoding `x'>\n")
            warnings = []
            mif.load(path, warnings.append)
            self.assertTrue(any('MIFEncoding' in w for w in warnings))


class FolderTest(unittest.TestCase):
    """A folder as input: every .mif file in it is converted."""

    def make_folder(self, tmp):
        """in/a.mif, in/b.MIF, in/bad.mif, in/book.mif, in/notes.txt, in/sub/c.mif"""
        folder = os.path.join(tmp, 'in')
        os.makedirs(os.path.join(folder, 'sub'))
        for name in ('a.mif', 'b.MIF', os.path.join('sub', 'c.mif')):
            os.rename(write_mif(tmp, para(f"<String `text of {name}'>")), os.path.join(folder, name))
        for name, text in (('bad.mif', 'no MIF'), ('book.mif', '<Book 2015>\n'), ('notes.txt', 'x')):
            with open(os.path.join(folder, name), 'w') as f:
                f.write(text)
        return folder

    def test_folder_next_to_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_folder(tmp)
            p = run_cli('mif2rtf.py', '--style', folder)
            self.assertEqual(p.returncode, 1)  # bad.mif failed, the others are still converted
            self.assertEqual(sorted(os.listdir(folder)), ['a.mif', 'a.rtf', 'b.MIF', 'b.rtf',
                             'bad.mif', 'book.mif', 'notes.txt', 'sub'])
            with open(os.path.join(folder, 'b.rtf'), encoding='utf-8') as f:
                self.assertIn('text of b.MIF', f.read())
            self.assertIn('error: bad.mif: ', p.stderr)
            self.assertIn('skipped book.mif', p.stderr)
            self.assertIn('converted 2 of 3 files, skipped 1 book file; failed: bad.mif', p.stdout)
            for name in ('a.mif', 'b.MIF'):  # each file warns again, with its name in front
                self.assertIn(f'WARNING: {name}: --style', p.stderr)
            self.assertNotIn('Traceback', p.stderr)

    def test_recursive_into_output_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_folder(tmp)
            os.remove(os.path.join(folder, 'bad.mif'))
            out = os.path.join(tmp, 'out')
            os.mkdir(out)
            p = run_cli('mif2md.py', '-r', folder, out)
            self.assertEqual(p.returncode, 0, p.stderr)
            found = sorted(os.path.relpath(os.path.join(d, f), out)
                           for d, _, files in os.walk(out) for f in files)
            self.assertEqual(found, ['a.md', 'b.md', os.path.join('sub', 'c.md')])
            self.assertIn('converted 3 of 3 files', p.stdout)
            self.assertFalse([f for f in os.listdir(folder) if f.endswith('.md')])

    def test_same_output_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, 'in')
            os.mkdir(folder)
            for name in ('x.MIF', 'x.mif'):
                os.rename(write_mif(tmp, para(f"<String `{name}'>")), os.path.join(folder, name))
            if len(os.listdir(folder)) < 2:
                self.skipTest('file names are not case-sensitive here')
            p = run_cli('mif2adoc.py', folder)
            self.assertEqual(p.returncode, 1)
            self.assertIn('error: x.mif: its output', p.stderr)
            with open(os.path.join(folder, 'x.adoc'), encoding='utf-8') as f:
                self.assertIn('x.MIF', f.read())

    def test_list_tags_per_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_folder(tmp)
            p = run_cli('mif2md.py', '--list-tags', '-r', folder)
            for name in ('a.mif', 'b.MIF', os.path.join('sub', 'c.mif')):
                self.assertIn(f'== {name} ==', p.stdout)
            self.assertEqual(p.stdout.count('TAG '), 3)
            self.assertNotIn('converted', p.stdout)
            self.assertFalse([f for f in os.listdir(folder) if f.endswith('.md')])

    def test_folder_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_folder(tmp)
            p = run_cli('mif2rtf.py', os.path.join(folder, 'sub'), os.path.join(tmp, 'missing'))
            self.assertIn('the output must be an existing folder', p.stderr)
            empty = os.path.join(tmp, 'empty')
            os.makedirs(os.path.join(empty, 'deeper'))
            p = run_cli('mif2rtf.py', empty)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('no .mif files', p.stderr)
            self.assertIn('--recursive', p.stderr)
            p = run_cli('mif2rtf.py', os.path.join(folder, 'book.mif'))
            self.assertIn('is a MIF book file', p.stderr)
            self.assertNotIn('Traceback', p.stderr)


def frameimage(width, height, depth, pixels, kind=1, colors=b''):
    """FrameImage data as described in the MIF Reference."""
    return struct.pack('>8I', MAGIC, width, height, depth, 0, kind, 2 if colors else 0,
                       len(colors)) + colors + pixels


def read_png(data):
    """(width, height, bit depth, colour type, palette, rows without the filter byte)."""
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    i, chunks = 8, {}
    while i < len(data):
        size, kind = struct.unpack('>I4s', data[i:i + 8])
        body = data[i + 8:i + 8 + size]
        assert struct.unpack('>I', data[i + 8 + size:i + 12 + size])[0] == zlib.crc32(kind + body)
        chunks[kind] = body
        i += 12 + size
    width, height, depth, color = struct.unpack('>IIBB', chunks[b'IHDR'][:10])
    raw = zlib.decompress(chunks[b'IDAT'])
    stride = len(raw) // height
    assert all(raw[y * stride] == 0 for y in range(height))
    return (width, height, depth, color, chunks.get(b'PLTE'),
            [raw[y * stride + 1:(y + 1) * stride] for y in range(height)])


def facet_frame(data, extra=''):
    """An anchored frame holding `data` as a stored graphic, with hexadecimal facet lines."""
    digits = data.hex()
    lines = ''.join(f'&{digits[i:i + 64]}\n' for i in range(0, len(digits), 64))
    return ("<AFrames <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 100 100>\n"
            " <ImportObject <ImportObFile `2.0 internal inset'>\n"
            f"{extra}=FrameImage\n&%v\n&\\x\n{lines}&\\x\n=EndInset\n"
            " <ShapeRect 0 0 72 36>>>>")


class DrawnFrameTest(unittest.TestCase):
    """Frames with drawing objects: a PNG from the image folder can replace them."""

    FRAME = ("<AFrames <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 100 50>"
             " <Rectangle <ID 7> <Unique 11> <ShapeRect 0 0 80 40>>"
             " <TextLine <ID 8> <Unique 12> <String `Box one'>> %s>>")

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.mif = write_mif(self.folder, para('<AFrame 1>'), self.FRAME % '')
        self.images = os.path.join(self.folder, 'images')

    def name(self, warning):
        return re.search(r'drawing-[0-9a-f]{12}\.png', warning).group()

    def picture(self, name, data=None):
        os.makedirs(self.images, exist_ok=True)
        with open(os.path.join(self.images, name), 'wb') as f:
            f.write(data or to_png(frameimage(8, 4, 1, b'\x00\xee' * 4)))

    def test_warning_names_the_file_and_the_first_text(self):
        p = run_cli('mif2rtf.py', self.mif)
        self.assertIn('was left out', p.stderr)
        self.assertIn("'Box one'", p.stderr)
        self.name(p.stderr)
        with open(self.mif[:-4] + '.rtf', encoding='utf-8') as f:
            self.assertNotIn('\\pict', f.read())

    def test_picture_replaces_the_frame_at_its_width(self):
        self.picture(self.name(run_cli('mif2rtf.py', self.mif).stderr))
        p = run_cli('mif2rtf.py', self.mif)
        self.assertNotIn('left out', p.stderr)
        with open(self.mif[:-4] + '.rtf', encoding='utf-8') as f:
            text = f.read()
        self.assertIn('\\pngblip', text)
        self.assertIn('\\picwgoal2000', text)

    def test_picture_in_markdown(self):
        name = self.name(run_cli('mif2md.py', self.mif).stderr)
        self.picture(name)
        p = run_cli('mif2md.py', self.mif)
        self.assertNotIn('left out', p.stderr)
        with open(self.mif[:-4] + '.md', encoding='utf-8') as f:
            self.assertIn('images/' + name, f.read())

    def test_picture_replaces_a_frame_that_also_has_a_graphic(self):
        mixed = self.FRAME % "<ImportObject <ImportObFile `a.png'> <ShapeRect 0 0 10 10>>"
        path = write_mif(self.folder, para('<AFrame 1>'), mixed)
        self.picture(self.name(run_cli('mif2rtf.py', path).stderr))
        self.assertNotIn('warning', run_cli('mif2rtf.py', path).stderr.lower())

    def test_file_that_is_no_png_is_not_used(self):
        name = self.name(run_cli('mif2rtf.py', self.mif).stderr)
        self.picture(name, b'not a picture')
        p = run_cli('mif2rtf.py', self.mif)
        self.assertIn('is not a PNG file', p.stderr)
        self.assertIn('was left out', p.stderr)

    def test_name_ignores_numbers_but_not_the_drawing(self):
        def name(frame):
            return drawing_name(mif.parse(frame).get('AFrames').all('Frame')[0])
        same = self.FRAME.replace('<ID 7>', '<ID 70>').replace('<Unique 12>', '<Unique 99>')
        self.assertEqual(name(self.FRAME % ''), name(same % ''))
        self.assertNotEqual(name(self.FRAME % ''), name(self.FRAME.replace('one', 'two') % ''))


class FrameImageTest(unittest.TestCase):
    """Graphics stored inside the MIF file."""

    def test_monochrome_rows_are_padded_and_one_is_black(self):
        # 17 pixels are 3 bytes, padded to 4
        png = to_png(frameimage(17, 2, 1, b'\xff\xff\x80\xee' + b'\x00\x00\x00\xee'))
        width, height, depth, color, palette, rows = read_png(png)
        self.assertEqual((width, height, depth, color, palette), (17, 2, 1, 0, None))
        self.assertEqual(rows, [b'\x00\x00\x7f', b'\xff\xff\xff'])

    def test_colour_map_is_all_red_then_green_then_blue(self):
        red, green, blue = bytes(range(256)), bytes(256), bytes([9]) * 256
        png = to_png(frameimage(3, 1, 8, b'\x05\x06\x07\xee', colors=red + green + blue))
        _, _, depth, color, palette, rows = read_png(png)
        self.assertEqual((depth, color), (8, 3))
        self.assertEqual(palette[5 * 3:5 * 3 + 3], bytes([5, 0, 9]))
        self.assertEqual(rows, [b'\x05\x06\x07'])

    def test_run_length_encoding(self):
        # 01, four times 55, one 80, two times 80, 02, 09
        data = b'\x01\x80\x03\x55\x80\x00\x80\x01\x80\x02\x09'
        png = to_png(frameimage(10, 1, 8, data, kind=2))
        self.assertEqual(read_png(png)[5], [b'\x01\x55\x55\x55\x55\x80\x80\x80\x02\x09'])

    def test_bad_data_is_refused(self):
        good = frameimage(8, 1, 1, b'\xff\x00')
        for data, message in ((good[:20], 'header'), (b'x' * 40, 'FrameImage number'),
                              (frameimage(8, 1, 24, b'x' * 24), '24 bits'),
                              (frameimage(8, 1, 1, b'x', kind=3), 'data type'),
                              (frameimage(0, 1, 1, b''), 'size'),
                              (frameimage(100000, 100000, 1, b''), 'size'),
                              (frameimage(8, 2, 1, b'\xff\x00'), 'incomplete'),
                              (frameimage(8, 2, 8, b'\x80', kind=2), 'ends early'),
                              (frameimage(8, 2, 8, b'\x80\x05', kind=2), 'ends early')):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                to_png(data)

    def test_in_a_document(self):
        frame = facet_frame(frameimage(8, 1, 1, b'\xf0\x00'), '=EPSI\n&%v\n&<< a > `b\n')
        doc, warnings = doc_from(para('<AFrame 1>') + para("<String `after'>"), frame)
        image = doc.blocks[1].image
        self.assertEqual(read_png(image.data)[5], [b'\x0f'])
        self.assertEqual(image.width_pt, 72)
        self.assertRegex(image.name, r'^graphic-[0-9a-f]{12}\.png$')
        self.assertEqual(m.plain(doc.blocks[2].inlines), 'after')
        self.assertEqual(image.other_formats, 'EPSI')
        out = RtfWriter(lambda s: None).write(doc)
        self.assertIn(r'\pngblip', out)
        self.assertIn(image.data.hex(), out)

    def test_no_warning_without_other_versions(self):
        _, warnings = doc_from(para('<AFrame 1>'), facet_frame(frameimage(8, 1, 1, b'\xf0\x00')))
        self.assertFalse([w for w in warnings if 'stored inside' in w])

    def test_broken_graphics_are_left_out_with_a_warning(self):
        for data, message in ((frameimage(8, 1, 24, b'x' * 24), '24 bits'), (b'nonsense', 'header')):
            doc, warnings = doc_from(para('<AFrame 1>'), facet_frame(data))
            self.assertFalse([b for b in doc.blocks if isinstance(b, m.ImageBlock)])
            self.assertTrue(any(message in w for w in warnings), warnings)

    def test_written_to_the_image_folder(self):
        frame = facet_frame(frameimage(8, 1, 1, b'\xf0\x00'))
        with tempfile.TemporaryDirectory() as tmp:
            path = write_mif(tmp, para('<AFrame 1>'), frame)
            for script, ext, options in (('mif2md.py', '.md', []), ('mif2adoc.py', '.adoc', []),
                                         ('mif2md.py', '.md', ['--no-copy-images'])):
                p = run_cli(script, path, *options)
                self.assertEqual(p.returncode, 0, p.stderr)
                name = os.listdir(os.path.join(tmp, 'images'))[0]
                with open(os.path.join(tmp, 'x' + ext), encoding='utf-8') as f:
                    self.assertIn('images/' + name, f.read())
                with open(os.path.join(tmp, 'images', name), 'rb') as f:
                    self.assertEqual(read_png(f.read())[5], [b'\x0f'])
            self.assertEqual(len(os.listdir(os.path.join(tmp, 'images'))), 1)

    def test_extract_eps_and_replace_the_preview(self):
        eps = '=EPSI\n&%v\n&%!PS-Adobe-2.0 EPSF-2.0\\n\n&%%BoundingBox: 0 0 18 18\\n\n&a\\\\b\\n\n'
        frame = facet_frame(frameimage(8, 1, 1, b'\xf0\x00'), eps)
        better = to_png(frameimage(16, 2, 1, b'\xff\xff\xff\xff'))
        with tempfile.TemporaryDirectory() as tmp:
            path = write_mif(tmp, para('<AFrame 1>'), frame)
            images = os.path.join(tmp, 'images')

            p = run_cli('mif2rtf.py', path)  # without the option: only the RTF file
            self.assertFalse(os.path.exists(images))
            self.assertIn('--extract-eps gets the better version', p.stderr)

            p = run_cli('mif2rtf.py', '--extract-eps', path)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn('wrote 1 EPS file', p.stdout)
            name = os.listdir(images)[0]
            self.assertRegex(name, r'^graphic-[0-9a-f]{12}\.eps$')
            with open(os.path.join(images, name), 'rb') as f:
                self.assertEqual(f.read(), b'%!PS-Adobe-2.0 EPSF-2.0\n%%BoundingBox: 0 0 18 18\na\\b\n')

            png = os.path.join(images, name[:-4] + '.png')
            with open(png, 'wb') as f:
                f.write(better)
            for script, ext in (('mif2rtf.py', '.rtf'), ('mif2md.py', '.md')):
                p = run_cli(script, path)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertNotIn('screen preview', p.stderr)
            with open(os.path.join(tmp, 'x.rtf'), encoding='utf-8') as f:
                self.assertIn(better.hex(), f.read())
            with open(png, 'rb') as f:
                self.assertEqual(f.read(), better)  # not overwritten by the preview

            with open(png, 'wb') as f:
                f.write(b'not a png')
            p = run_cli('mif2rtf.py', path)
            self.assertIn('is not a PNG file', p.stderr)
            with open(os.path.join(tmp, 'x.rtf'), encoding='utf-8') as f:
                self.assertIn(r'\pngblip', f.read())

    def test_extract_eps_without_eps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_mif(tmp, para("<String `x'>"))
            p = run_cli('mif2rtf.py', '--extract-eps', path)
            self.assertIn('wrote 0 EPS files', p.stdout)
            self.assertFalse(os.path.exists(os.path.join(tmp, 'images')))

    def test_facet_data_forms(self):
        self.assertEqual(mif.facet_bytes(['ab\\\\c', '\\xFF', '00\\x', 'd']), b'ab\\c\xff\x00d')
        self.assertEqual(mif.facet_bytes(['\\x0', '1\\x']), b'\x01')  # digits over two lines
        self.assertEqual(mif.facet_bytes(['a\\n', 'b\\\\n\\r\\t']), b'a\nb\\n\r\t')
        self.assertIsNone(mif.facet_bytes(['\\xzz\\x']))
        self.assertIsNone(mif.facet_bytes(['\\x00']))  # never switched off


class DumpTest(unittest.TestCase):
    def test_dump_shows_tags_and_structure(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, 'mif2md.py'), '--dump',
                            os.path.join(SAMPLE, 'sample.mif')], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        for needle in ('TITLE  Sample Document', 'H1 [Heading1]', '#introduction',
                       '  - P  [Bulleted] First bullet', '(covered by a merged cell)',
                       '<link #introduction:', 'FOOTNOTE 1'):
            self.assertIn(needle, p.stdout)


class SnippetTest(unittest.TestCase):
    def test_troubleshooting_example(self):
        """The minimal-document example in docs/troubleshooting.md must keep working."""
        with open(os.path.join(ROOT, 'docs', 'troubleshooting.md'), encoding='utf-8') as f:
            code = re.search(r'```python\n(.*?)```', f.read(), re.S).group(1)
        code = '\n'.join(line[5:] if line.startswith('     ') else line for line in code.split('\n'))
        scope = {}
        exec(code, scope)
        self.assertEqual(m.plain(scope['doc'].blocks[0].inlines), 'x')


@unittest.skipUnless(shutil.which('pandoc'), 'pandoc not installed')
class PandocTest(unittest.TestCase):
    def pandoc(self, text, fmt, to):
        p = subprocess.run(['pandoc', '-f', fmt, '-t', to, '--wrap=none'], input=text,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_escaping_roundtrip(self):
        for pandoc, fmt in ((True, 'markdown'), (False, 'gfm')):
            src = '\n\n'.join(escape_line_start(escape(t, pandoc), pandoc) for t in TRICKY)
            out = self.pandoc(src, fmt, 'plain').split('\n\n')
            for want, got in zip(TRICKY, out):
                self.assertEqual(got.strip(), want, fmt)

    def test_escaping_in_table_cells(self):
        for pandoc, fmt in ((True, 'markdown'), (False, 'gfm')):
            text = MarkdownWriter('pandoc' if pandoc else 'gfm', lambda s: None).write(tricky_table(False))
            cells = html_cells(self.pandoc(text, fmt, 'html'))
            self.assertEqual(cells[0::2], TRICKY, fmt)
            self.assertEqual(set(cells[1::2]), {'a|b'}, fmt)

    def test_sample_structure(self):
        doc = build(os.path.join(SAMPLE, 'sample.mif'))
        text = MarkdownWriter('pandoc', lambda s: None).write(doc)
        native = self.pandoc(text, 'markdown', 'native')
        for needle in ('RowSpan 2', 'ColSpan 2', 'Note', 'Superscript', 'RawInline (Format "tex") '
                       '"\\\\pageref{introduction}"', '"introduction"', 'OrderedList'):
            self.assertIn(needle, native)
        meta = json.loads(self.pandoc(text, 'markdown', 'json'))['meta']
        self.assertEqual(meta['lang']['c'][0]['c'], 'en-US')


@unittest.skipUnless(shutil.which('asciidoctor'), 'asciidoctor not installed')
class AsciidoctorTest(unittest.TestCase):
    def render(self, text):
        p = subprocess.run(['asciidoctor', '-v', '--failure-level', 'WARN', '-s', '-o', '-', '-'],
                           input=text, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_escaping_roundtrip(self):
        w = AsciiDocWriter()
        out = self.render('\n\n'.join(protect_line_start(w.escape(t)) for t in TRICKY))
        import html
        paras = [html.unescape(p) for p in re.findall(r'<p>(.*?)</p>', out, re.S)]
        self.assertEqual(len(paras), len(TRICKY))
        for want, got in zip(TRICKY, paras):
            self.assertEqual(got, want)

    def test_escaping_in_table_cells(self):
        for code_cell in (False, True):
            out = self.render(AsciiDocWriter(lambda s: None).write(tricky_table(code_cell)))
            cells = html_cells(out)
            self.assertEqual(cells[0::2], TRICKY)
            want = 'x\na | b' if code_cell else 'a|b'
            self.assertEqual({re.sub(r'\s*\n\s*', '\n', c) for c in cells[1::2]}, {want})

    def test_macros_followed_by_formatting(self):
        doc, _ = doc_from(para("<Marker <MType 2> <MText `datatype'>> <Font <FWeight `Bold'>>",
                               "<String `datatype'> <Font <FTag `'>> <String ` is bold.'> <FNote 1>",
                               "<Font <FWeight `Bold'>> <String `Bold'> <Font <FTag `'>> <String ` after.'>"),
                          "<Notes <FNote <ID 1> <Para <ParaLine <String `n'>>>>>")
        out = self.render(AsciiDocWriter(lambda s: None).write(doc))
        self.assertNotRegex(out, 'indexterm:|footnote:')
        self.assertIn('<strong>datatype</strong>', out)
        self.assertIn('<strong>Bold</strong>', out)

    def test_line_breaks_in_cells_and_titles(self):
        title = [m.Text('Title')]
        rows = [m.Row('body', [m.Cell([m.Paragraph([m.Text('one'), m.LineBreak(), m.Text('two')])]),
                               m.Cell([m.Paragraph([m.Text('p|q')])])]),
                m.Row('body', [m.Cell([m.Paragraph([m.Text('wide')])], colspan=2), None])]
        doc = m.Document(blocks=[m.Table([72.0, 72.0], rows, title)])
        out = self.render(AsciiDocWriter(lambda s: None).write(doc))
        self.assertEqual(out.count('<tr>'), 2)
        self.assertIn('one<br>', out.replace('\n', ''))
        self.assertNotIn(' + ', out)

    def test_directives_in_code_blocks_stay_text(self):
        doc = m.Document(blocks=[m.CodeBlock('include::secret.txt[]\n  ifdef::x[]\nendif::[]')])
        out = self.render(AsciiDocWriter(lambda s: None).write(doc))
        self.assertIn('include::secret.txt[]', out)
        self.assertIn('ifdef::x[]', out)
        self.assertNotIn('\\include', out)  # the escaping backslash is removed

    def test_sample_renders_without_warnings(self):
        doc = build(os.path.join(SAMPLE, 'sample.mif'))
        out = self.render(AsciiDocWriter(lambda s: None).write(doc))
        self.assertIn('rowspan="2"', out)
        self.assertIn('colspan="2"', out)
        self.assertIn('href="#introduction"', out)
        self.assertIn('class="footnote"', out)


def rtf_groups_balanced(text):
    """Do the braces of an RTF text balance, ignoring escaped ones?"""
    depth = 0
    i = 0
    while i < len(text):
        c = text[i]
        if c == '\\':
            i += 2
            continue
        if c in '{}':
            depth += 1 if c == '{' else -1
            if depth < 0:
                return False
        i += 1
    return depth == 0


RTF_CATALOG = """<ColorCatalog
 <Color <ColorTag `Black'> <ColorCyan 0> <ColorMagenta 0> <ColorYellow 0> <ColorBlack 100>>
 <Color <ColorTag `Ocean'> <ColorCyan 100> <ColorMagenta 50> <ColorYellow 0> <ColorBlack 0>>
 <Color <ColorTag `Ocean 50%'> <ColorTint 50> <ColorTintBaseColor `Ocean'>
        <ColorCyan 99> <ColorMagenta 99> <ColorYellow 99> <ColorBlack 99>>
 <Color <ColorTag `Lost tint'> <ColorTint 50> <ColorTintBaseColor `Nowhere'>>>
<PgfCatalog
 <Pgf <PgfTag `Body'> <PgfFont <FFamily `Times'> <FSize 10 pt>> <PgfLIndent 36 pt> <PgfFIndent 36 pt>
      <PgfSpAfter 6 pt> <PgfLeading 2 pt> <PgfLineSpacing Fixed>>
 <Pgf <PgfTag `ChapterTitle'> <PgfFont <FFamily `Arial'> <FSize 16 pt> <FWeight `Bold'> <FColor `Ocean'>>
      <PgfAlignment Center> <PgfWithNext Yes> <PgfPlacement PageTop> <PgfNumFormat `<n+>.\\t'>>
 <Pgf <PgfTag `Prices'> <PgfFont <FFamily `Times'> <FSize 10 pt>> <PgfNumTabs 2>
      <TabStop <TSX 72 pt> <TSType Left> <TSLeaderStr `.'>> <TabStop <TSX 144 pt> <TSType Decimal>>>>
<FontCatalog <Font <FTag `Warning'> <FColor `Ocean 50%'> <FWeight `Bold'> <FCase FSmallCaps>>>"""


def tagged(pgf, *items):
    """A Para with paragraph statements `pgf` (PgfTag, Pgf, PgfNumString) and line items."""
    return "<Para " + pgf + " <ParaLine " + ' '.join(items) + ">>"


PAGES_MIF = r"""<MIFFile 2015>
<ColorCatalog <Color <ColorTag `Black'> <ColorBlack 100>>>
<PgfCatalog
 <Pgf <PgfTag `Body'> <PgfFont <FFamily `Times'> <FSize 10 pt>>>
 <Pgf <PgfTag `Heading1'> <PgfFont <FFamily `Arial'> <FSize 16 pt> <FWeight `Bold'>>>
 <Pgf <PgfTag `Header'> <PgfFont <FFamily `Arial'> <FSize 8 pt>> <TabStop <TSX 400 pt> <TSType Right>>>
 <Pgf <PgfTag `Alpha'> <PgfFont <FFamily `Times'> <FSize 10 pt>> <PgfFIndent 0 pt> <PgfLIndent 18 pt>
      <PgfAutoNum Yes> <PgfNumFormat `(<a+\>)\\t'>>
 <Pgf <PgfTag `Dots'> <PgfFont <FFamily `Times'> <FSize 10 pt>> <PgfFIndent 0 pt> <PgfLIndent 18 pt>
      <PgfAutoNum Yes> <PgfNumFormat `l\\t'> <PgfNumberFont `Ding'>>
 <Pgf <PgfTag `Roman'> <PgfFont <FFamily `Times'> <FSize 10 pt>> <PgfFIndent 0 pt> <PgfLIndent 18 pt>
      <PgfAutoNum Yes> <PgfNumFormat `<R+\>.'>>>
<FontCatalog <Font <FTag `Ding'> <FFamily `Zapf Dingbats'> <FWeight `Bold'>>>
<VariableFormats
 <VariableFormat <VariableName `Current Page #'> <VariableDef `<$curpagenum\>'>>
 <VariableFormat <VariableName `Running'> <VariableDef `<$paratext[Heading1]\>'>>
 <VariableFormat <VariableName `Pages'> <VariableDef `<$lastpagenum\>'>>>
<Document <DPageSize 595 pt 842 pt> <DTwoSides Yes> <DStartPage 5> <DPageNumStyle LCRoman>>
<Page <PageType RightMasterPage> <PageTag `Right'>
 <TextRect <ID 10> <ShapeRect 72 pt 20 pt 450 pt 20 pt>>
 <TextRect <ID 11> <ShapeRect 72 pt 72 pt 450 pt 650 pt>>
 <TextRect <ID 12> <ShapeRect 72 pt 750 pt 450 pt 20 pt>>>
<Page <PageType LeftMasterPage> <PageTag `Left'>
 <TextRect <ID 20> <ShapeRect 72 pt 20 pt 450 pt 20 pt>>
 <TextRect <ID 21> <ShapeRect 72 pt 72 pt 450 pt 650 pt>>>
<Page <PageType OtherMasterPage> <PageTag `Title'>
 <TextRect <ID 30> <ShapeRect 72 pt 72 pt 450 pt 650 pt>>
 <TextRect <ID 31> <ShapeRect 72 pt 750 pt 450 pt 20 pt>>>
<Page <PageType BodyPage> <PageBackground `Title'> <TextRect <ID 1> <ShapeRect 72 pt 72 pt 450 pt 650 pt>>>
<Page <PageType BodyPage> <PageBackground `Default'> <TextRect <ID 2> <ShapeRect 72 pt 72 pt 450 pt 650 pt>>>
<TextFlow <TFTag `A'> <TFAutoConnect Yes>
 <Para <PgfTag `Heading1'> <ParaLine <TextRectID 1> <String `Intro'>>>
 <Para <PgfTag `Body'> <ParaLine <String `Text with '> <Variable <VariableName `Pages'>> <String ` pages.'>>>
 <Para <PgfTag `Alpha'> <ParaLine <String `first'>>>
 <Para <PgfTag `Body'> <ParaLine <String `between'>>>
 <Para <PgfTag `Dots'> <ParaLine <String `dot'>>>
 <Para <PgfTag `Body'> <ParaLine <String `between'>>>
 <Para <PgfTag `Roman'> <ParaLine <TextRectID 2> <String `one'>>>>
<TextFlow <TFTag `A'> <TFAutoConnect Yes> <Para <PgfTag `Body'> <ParaLine <TextRectID 11>>>>
<TextFlow <TFTag `A'> <TFAutoConnect Yes> <Para <PgfTag `Body'> <ParaLine <TextRectID 21>>>>
<TextFlow <TFTag `A'> <TFAutoConnect Yes> <Para <PgfTag `Body'> <ParaLine <TextRectID 30>>>>
<TextFlow <Para <PgfTag `Header'> <ParaLine <TextRectID 10> <String `Guide'> <Char Tab>
  <Variable <VariableName `Running'>>>>>
<TextFlow <Para <PgfTag `Header'> <ParaLine <TextRectID 12> <String `Page '> <Variable <VariableName `Current Page #'>>>>>
<TextFlow <Para <PgfTag `Header'> <ParaLine <TextRectID 20> <String `Left side'>>>>
<TextFlow <Para <PgfTag `Header'> <ParaLine <TextRectID 31> <String `Confidential'>>>>
"""


def pages_doc():
    """A two-sided document with master pages, a title page and three list formats."""
    warnings = []
    root = mif.parse(PAGES_MIF)
    return Builder(root, os.path.join(SAMPLE, 'pages.mif'), warn=warnings.append, pages=True).build(), warnings


class RtfTest(unittest.TestCase):
    """mif2rtf: FrameMaker's formats as styles, the structure as Word structure."""

    def rtf(self, body, extra=''):
        doc, _ = doc_from(body, extra, catalog=RTF_CATALOG)
        warnings = []
        return RtfWriter(warnings.append).write(doc), doc, warnings

    def test_vertical_cell_text(self):
        rows = ("<Row <RowHeight 60 pt> " + cell('up', '<CellAngle 270>') + cell('down', '<CellAngle 90>') + ">"
                "<Row <RowHeight 12 pt> " + cell('a') + cell('b') + ">")
        text, doc, warnings = self.rtf(para('<ATbl 1>'), table_mif(rows))
        first, second = text.split('\\row\n')[:2]
        self.assertIn('\\trrh1200', first)
        self.assertLess(first.index('\\cltxbtlr'), first.index('\\cltxtbrl'))
        self.assertNotIn('\\trrh', second)
        self.assertNotIn('\\cltx', second)
        self.assertEqual(warnings, [])
        self.assertIn('turned by 270 degrees', '\n'.join(dump(doc)))

    def test_vertical_text_in_merged_cell_keeps_all_row_heights(self):
        rows = ("<Row <RowHeight 30 pt> " + cell('up', '<CellAngle 270> <CellRows 2>') + cell('a') + ">"
                "<Row <RowHeight 40 pt> " + cell('') + cell('b') + ">"
                "<Row <RowHeight 50 pt> " + cell('c') + cell('d') + ">")
        text, _, _ = self.rtf(para('<ATbl 1>'), table_mif(rows))
        self.assertEqual(re.findall(r'\\trrh(\d+)', text), ['600', '800'])
        self.assertIn('\\cltxbtlr\\clvmgf', text)

    def test_upside_down_cell_text_is_horizontal_with_a_warning(self):
        rows = "<Row <RowHeight 30 pt> " + cell('x', '<CellAngle 180>') + cell('a') + ">"
        text, _, warnings = self.rtf(para('<ATbl 1>'), table_mif(rows))
        self.assertNotIn('\\cltx', text)
        self.assertNotIn('\\trrh', text)
        self.assertEqual(len(warnings), 1)
        self.assertIn('180 degrees', warnings[0])

    def test_tables_in_a_row_stay_separate(self):
        """Rows that touch are one table in RTF, so a paragraph must stand between tables."""
        def tbl(n, rows=1, title=''):
            return (f"<Tbl <TblID {n}> <TblTag `Format A'> <TblNumColumns 1> {title} <TblBody "
                    + f"<Row {cell(f'cell{n}')}>" * rows + ">>")
        touching = '\\row\n\\trowd'
        cases = (
            (para('<ATbl 1>') + para('<ATbl 2>'), 'anchored in empty paragraphs'),
            (para('<ATbl 1>', '<ATbl 2>'), 'anchored in one paragraph'),
        )
        for body, name in cases:
            with self.subTest(name):
                out, doc, _ = self.rtf(body, f'<Tbls {tbl(1, 2)}{tbl(2, 3)}>')
                self.assertEqual([type(b) for b in doc.blocks[1:]], [m.Table, m.Table])
                self.assertEqual(out.count(touching), 1 + 2)  # only the rows inside each table
                gap = out[out.rindex('cell1'):out.index('cell2')]
                self.assertNotIn(touching, gap)
                self.assertRegex(gap, r'\\row\n\\pard\\plain[^\n]*\\par\n\\trowd')
                self.assertNotIn('\\intbl', gap.split('\\row\n')[1].split('\\trowd')[0])
                self.assertTrue(rtf_groups_balanced(out))
        # a title above the second table: an empty line too, so that it does not touch the first
        title = "<TblTitle <TblTitleContent <Para <ParaLine <String `Caption'>>>>>"
        out, _, _ = self.rtf(para('<ATbl 1>') + para('<ATbl 2>'),
                             f'<Tbls {tbl(1)}{tbl(2, title=title)}>')
        self.assertNotIn(touching, out)
        self.assertRegex(out, r'\\row\n\\pard[^\n]* \\par\n\\pard[^\n]*Caption')
        # no empty line where the table does not follow a table
        out, _, _ = self.rtf(para("<String `text'>", '<ATbl 2>'), f'<Tbls {tbl(2, title=title)}>')
        self.assertNotRegex(out, r'\\pard[^\n]* \\par\n\\pard[^\n]*Caption')

    # ---- captions ----

    @staticmethod
    def caption_doc():
        """Two chapters with figures and a table numbered per chapter, and cross-references."""
        def cap(n, text):
            marker = f"<Marker <MType 9> <MText `{n}: FigureTitle: {text}'>>"
            return tagged(f"<PgfTag `FigureTitle'> <PgfNumString `Figure {n}: '>", marker,
                          f"<String `{text}'>")

        def ref(src, shown):
            return (f"<XRef <XRefName `Figure'> <XRefSrcText `{src}'>> <String `{shown}'> <XRefEnd>")
        tmarker = "<Marker <MType 9> <MText `2-1: TableTitle: Prices'>>"
        title = (f"<TblTitle <TblTitleContent <Notes > <Para <PgfTag `TableTitle'> "
                 f"<PgfNumString `Table 2-1: '> <ParaLine {tmarker} <String `Prices'>>>>>")
        frame = ("<AFrames <Frame <ID 1> <FrameType Below> <ShapeRect 0 0 100 50>"
                 " <ImportObject <ImportObFile `Graphics/dot.png'> <ShapeRect 0 0 100 50>>>>")
        extra = frame + table_mif(
            "<Row <Cell <CellContent <Para <PgfTag `Body'> <ParaLine <String `a'>>>>>>", 1, title)
        end = RTF_CATALOG.index('\n<FontCatalog') - 1   # the end of the PgfCatalog
        catalog = (RTF_CATALOG[:end] + "\n <Pgf <PgfTag `TableTitle'> <PgfFont <FFamily `Arial'> "
                   "<FSize 9 pt> <FAngle `Italic'>>>" + RTF_CATALOG[end:])
        body = (tagged("<PgfTag `Heading1'>", "<String `One'>")
                + para('<AFrame 1>') + cap('1-1', 'Overview')
                + tagged("<PgfTag `Heading1'>", "<String `Two'>")
                + cap('2-1', 'Detail') + para('<ATbl 1>')
                + tagged("<PgfTag `Body'>", "<String `See '>", ref('2-1: FigureTitle: Detail', 'Figure 2-1'),
                         "<String ` and '>", ref('2-1: TableTitle: Prices', 'Table 2-1 on page 5'),
                         "<String `; typed: Figure 2-1.'>"))
        return body, extra, catalog

    def test_caption_roles_from_names_and_autonumbers(self):
        for tag in ('FigureTitle', 'FigureTitleWide', 'TableTitle', 'Fig_Caption', 'Caption',
                    'Abbildungstitel', 'Bildunterschrift', 'Figure', 'Subcaption'):
            self.assertEqual(tag_role(tag), 'caption', tag)
        for tag in ('FigureBody', 'TableBody', 'CellHeading', 'Body', 'Figures', 'Heading1'):
            self.assertNotEqual(tag_role(tag), 'caption', tag)
        auto = tagged("<PgfTag `Bildtext'> <Pgf <PgfAutoNum Yes> "
                      "<PgfNumFormat `F:Abbildung <$chapnum\\>-<n+\\>: '>> <PgfNumString `Abbildung 3-1: '>",
                      "<String `Aufbau'>")
        doc, _ = doc_from(auto)
        self.assertTrue(doc.blocks[-1].caption)

    def test_map_sets_or_removes_the_caption_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'map.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'paragraphs': {'Legend': 'caption', 'FigureTitle': 'paragraph'}}, f)
            mapping = Mapping(path)
        body = tagged("<PgfTag `Legend'>", "<String `a'>") + tagged("<PgfTag `FigureTitle'>", "<String `b'>")
        root = mif.parse("<MIFFile 2015>\n<TextFlow " + body + ">")
        doc = Builder(root, 'x.mif', mapping, warn=lambda s: None).build()
        self.assertEqual([b.caption for b in doc.blocks], [True, False])

    def test_heading_levels_down_to_nine(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'map.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'paragraphs': {f'Sub{n}': f'heading{n}' for n in range(1, 8)}}, f)
            mapping = Mapping(path)
        body = ''.join(tagged(f"<PgfTag `Sub{n}'>", f"<String `level {n}'>") for n in range(1, 8))
        doc = Builder(mif.parse("<MIFFile 2015>\n<TextFlow " + body + ">"), 'x.mif', mapping,
                      warn=lambda s: None).build()
        self.assertEqual([b.level for b in doc.blocks], [1, 2, 3, 4, 5, 6, 7])
        self.assertIn('\\outlinelevel6', RtfWriter(lambda w: None).write(doc))
        md = MarkdownWriter('pandoc', lambda w: None).write(doc)
        self.assertIn('###### level 7', md)             # Markdown has six levels
        from mifdoc.builder import rank_headings
        keys = {f'H{n}': (0, False, n) for n in range(1, 13)}
        self.assertEqual(rank_headings(keys)['H12'], 9)  # never deeper than Word's nine

    def test_captions_use_words_caption_style(self):
        body, extra, catalog = self.caption_doc()
        doc, _ = doc_from(body, extra, catalog=catalog)
        out = RtfWriter(lambda w: None).write(doc)
        style = re.search(r'\{\\s(\d+)[^{}]*\\snext0 caption;\}', out)
        self.assertIsNotNone(style)
        self.assertEqual(len(re.findall(re.escape(r'\pard\plain\s' + style.group(1)) + r'[^0-9]', out)), 3)
        # the table title in its own format (Arial 9 pt italic), not plain bold
        line = next(ln for ln in out.split('\n') if 'Prices' in ln and 'bkmkstart' in ln)
        self.assertRegex(line, r'\\f\d+\\fs18\\b\\i')
        self.assertNotIn(r'{\b ', line)
        # the figure stays with the caption below it
        self.assertRegex(out, r'\\pard\\plain\\keepn[^\n]*\\pict')
        # chapter numbers stay as text
        self.assertIn('Figure 2-1: Detail', out)
        self.assertNotIn('SEQ', out)
        self.assertIn('CAPTION [FigureTitle] <anchor #overview>Figure 1-1: ', '\n'.join(dump(doc)))

    def test_simple_caption_numbers(self):
        body, extra, catalog = self.caption_doc()
        doc, _ = doc_from(body, extra, catalog=catalog)
        out = RtfWriter(lambda w: None, 'simple').write(doc)
        seq = re.findall(r'SEQ (\w+) \\\\\* ARABIC \}\}\{\\fldrslt\{(\d+)\}', out)
        self.assertEqual(seq, [('Figure', '1'), ('Figure', '2'), ('Table', '1')])
        text = out[out.index('See '):]
        self.assertIn('Figure 2}', text)
        self.assertIn('Table 1 on page', text)
        self.assertIn('typed: Figure 2-1.', text)   # not a cross-reference: unchanged
        self.assertIn('Figure 2-1', m.plain(doc.blocks[-1].inlines))  # write() works on a copy

    def test_simple_numbers_leave_longer_numbers_alone(self):
        def p(text):
            return m.Paragraph([m.Text(text)])
        doc = m.Document()
        doc.blocks = [m.Paragraph([m.Anchor('a'), m.Text('Figure 1-1: x')], caption=True),
                      m.Paragraph([m.Link('a', [m.Text('Figure 1-1 (not 1-10, 11-1)')])]), p('rest')]
        new = m.simple_caption_numbers(doc)
        self.assertEqual(m.plain(new.blocks[1].inlines), 'Figure 1 (not 1-10, 11-1)')
        self.assertEqual(new.blocks[0].inlines[1:], [m.Text('Figure '), m.FieldCode('seq', 'Figure', '1'),
                                                     m.Text(': x')])

    def test_caption_numbers_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            body, extra, _ = self.caption_doc()
            path = write_mif(tmp, body, extra)
            p = run_cli('mif2rtf.py', '--caption-numbers', 'simple', path)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(path[:-4] + '.rtf', encoding='utf-8') as f:
                self.assertIn('SEQ Figure', f.read())
            self.assertNotEqual(run_cli('mif2md.py', '--caption-numbers', 'simple', path).returncode, 0)

    def test_table_title_with_and_without_tbltitle(self):
        """TblTitleContent can be in a TblTitle or directly in the Tbl."""
        marker = "<Marker <MType 9> <MText `77: Cap: Table 1'>>"
        content = ("<TblTitleContent <Notes > <Para <PgfNumString `Table 1: '> "
                   f"<ParaLine {marker} <String `Caption'>>>>")
        ref = "<XRef <XRefName `x'> <XRefSrcText `77: Cap: Table 1'>> <String `see'> <XRefEnd>"
        for title in (f'<TblTitle {content}>', content):
            with self.subTest(title[:12]):
                tables = table_mif(f"<Row {cell('c')}>", 1, title)
                out, doc, _ = self.rtf(para('<ATbl 1>') + para(ref), tables)
                table = doc.blocks[1]
                self.assertEqual((table.label, m.plain(table.title)), ('Table 1: ', 'Caption'))
                self.assertEqual(len(table.anchors), 1)
                self.assertIn('Table 1: Caption', out)
                link = [i for i in doc.blocks[2].inlines if isinstance(i, m.Link)][0]
                self.assertEqual(link.target, table.anchors[0])
                self.assertIn(r'\bkmkstart', out)

    def test_tables_in_a_row_inside_a_list_item_stay_separate(self):
        tables = ''.join(f"<Tbl <TblID {n}> <TblTag `Format A'> <TblNumColumns 1> "
                         f"<TblBody <Row {cell('x')}>>>" for n in (1, 2))
        doc, _ = doc_from(para('<ATbl 1>') + para('<ATbl 2>'), f'<Tbls {tables}>', catalog=RTF_CATALOG)
        doc.blocks = [m.ListBlock(False, [[m.Paragraph([m.Text('item')]), *doc.blocks[1:]]])]
        out = RtfWriter(lambda s: None).write(doc)
        self.assertNotIn('\\row\n\\trowd', out)

    def test_sample_is_valid_rtf_with_styles_and_structure(self):
        doc = build(os.path.join(SAMPLE, 'sample.mif'))
        out = RtfWriter(lambda s: None).write(doc)
        self.assertTrue(out.startswith('{\\rtf1'))
        self.assertTrue(rtf_groups_balanced(out))
        out.encode('ascii')  # every other character is a \u escape
        for tag in ('Body', 'Heading1', 'Heading2', 'Bulleted', 'Code', 'CellBody'):
            self.assertRegex(out, r'\{\\s\d+[^{};]* %s;\}' % tag)
        self.assertRegex(out, r'\\outlinelevel0[^;]* Heading1;')
        self.assertIn('\\additive\\i Emphasis;', out)       # character formats as styles
        self.assertIn('{\\*\\listtable', out)
        self.assertEqual(out.count('{\\footnote '), 2)
        self.assertIn('\\trhdr', out)                        # heading rows repeat
        self.assertIn('\\clvmgf', out)                       # merged cells
        self.assertIn('\\pngblip', out)                      # the graphic is embedded
        # every field target is a bookmark
        marks = set(re.findall(r'\\bkmkstart (\w+)', out))
        targets = set(re.findall(r'(?:PAGEREF|HYPERLINK \\\\l "?)(\w+)', out))
        self.assertTrue(targets)
        self.assertLessEqual(targets, marks)

    def test_formats_come_from_the_catalog(self):
        out, doc, _ = self.rtf(
            tagged("<PgfTag `ChapterTitle'> <PgfNumString `3.\\t'>", "<String `Getting started'>")
            + tagged("<Pgf <PgfTag `Body'> <PgfLIndent 0 pt>>", "<String `local override'>"))
        style = re.search(r'\{\\s\d+([^{};]*) Body;\}', out).group(1)
        self.assertIn('\\li720\\fi0', style)                 # 36 pt, from the catalog
        self.assertIn('\\sa120\\sl-240\\slmult0', style)     # space after, exactly 10 + 2 pt
        # the local override changes that paragraph only, not the style
        local = out.split('local override')[0].rsplit('\\pard', 1)[1]
        self.assertIn('\\li0\\fi720', local)          # left 0, first line still at 36 pt
        title = re.search(r'\{\\s\d+([^{};]*) ChapterTitle;\}', out).group(1)
        for word in ('\\qc', '\\keepn', '\\pagebb', '\\b', '\\fs32'):
            self.assertIn(word, title)
        ocean = re.search(r'\\colortbl;(.*?)\}', out).group(1).split(';')
        self.assertIn('\\red0\\green128\\blue255', ocean)     # CMYK 100/50/0/0
        self.assertIn('\\cf1', title)
        self.assertRegex(out, r'3\. \{\\\*\\bkmkstart \w+\}Getting started')   # FrameMaker's number

    def test_heading_numbers_tabs_and_character_formats(self):
        out, doc, _ = self.rtf(
            tagged("<PgfTag `Prices'>", "<String `Tea'> <Char Tab> <String `2.50'>")
            + para("<Font <FTag `Warning'>> <String `Careful'> <Font <FTag `'>> <String ` now'>"))
        style = re.search(r'\{\\s\d+([^{};]*) Prices;\}', out).group(1)
        self.assertIn('\\tldot\\tx1440', style)
        self.assertIn('\\tqdec\\tx2880', style)
        self.assertIn('Tea\\tab 2.50', out)
        cs = re.search(r'\{\\\*\\cs(\d+)\\additive([^;]*) Warning;\}', out)
        self.assertIn('\\b', cs.group(2))
        self.assertIn('\\scaps', cs.group(2))
        self.assertIn('{\\cs%s' % cs.group(1), out)
        self.assertIn('Careful}', out)

    def test_colors_and_tints(self):
        root = mif.parse(RTF_CATALOG)
        colors = read_colors(root)
        self.assertEqual(colors['Ocean'], (0, 128, 255))
        self.assertEqual(colors['Ocean 50%'], (128, 192, 255))   # own CMYK values ignored
        self.assertEqual(colors['Lost tint'], (128, 128, 128))   # missing base: black
        self.assertEqual(colors['Black'], (0, 0, 0))

    def test_escaping(self):
        self.assertEqual(rtf_esc('a{b}c\\d'), 'a\\{b\\}c\\\\d')
        # Unicode with the Windows-1252 byte as fallback, as Word writes it; '?' as \\'3f
        self.assertEqual(rtf_esc('caf\u00e9 \u20ac'), "caf\\u233\\'e9 \\u8364\\'80")
        self.assertEqual(rtf_esc('x\u00a0y\tz'), 'x\\~y\\tab z')
        self.assertEqual(rtf_esc('\U0001F600'), "\\u-10179\\'3f\\u-8704\\'3f")   # surrogate pair
        self.assertEqual(rtf_esc('\uffff'), "\\u-1\\'3f")

    def test_merged_cells(self):
        rows = [m.Row('head', [m.Cell([m.Paragraph([m.Text('A')])], colspan=2), None, m.Cell([m.Paragraph([m.Text('B')])])]),
                m.Row('body', [m.Cell([m.Paragraph([m.Text('tall')])], rowspan=2), m.Cell([]), m.Cell([])]),
                m.Row('body', [None, m.Cell([m.Paragraph([m.Text('x')])]), m.Cell([])])]
        out = RtfWriter(lambda s: None).write(m.Document(blocks=[m.Table([50.0, 50.0, 50.0], rows)]))
        self.assertTrue(rtf_groups_balanced(out))
        rows_rtf = out.split('\\row')[:-1]
        self.assertEqual(len(rows_rtf), 3)
        self.assertEqual(re.findall(r'\\cellx(\d+)', rows_rtf[0]), ['2000', '3000'])  # A spans two
        self.assertIn('\\trhdr', rows_rtf[0])
        self.assertIn('\\clvmgf', rows_rtf[1])
        self.assertIn('\\clvmrg', rows_rtf[2])
        for r in rows_rtf:  # as many cells as cell definitions
            self.assertEqual(r.count('\\cellx'), len(re.findall(r'\\cell\n', r)))

    def test_lists_restart_and_nest(self):
        doc = m.Document(blocks=[
            m.ListBlock(True, [[m.Paragraph([m.Text('one')]), m.ListBlock(False, [[m.Paragraph([m.Text('sub')])]])]]),
            m.ListBlock(True, [[m.Paragraph([m.Text('again')])]], start=5)])
        out = RtfWriter(lambda s: None).write(doc)
        self.assertIn('\\levelstartat5', out)
        self.assertRegex(out, r'\\ls1\\ilvl0[^ ]* one')
        self.assertRegex(out, r'\\ls2\\ilvl1[^ ]* sub')
        self.assertRegex(out, r'\\ls3\\ilvl0[^ ]* again')

    def test_bookmark_names_are_valid_and_unique(self):
        w = RtfWriter(lambda s: None)
        w.bookmarks = {}
        names = [w.bookmark(i) for i in ('1-intro', 'a b', 'a_b', 'x' * 60, 'x' * 61)]
        for n in names:
            self.assertRegex(n, r'^[A-Za-z]\w{0,39}$')
        self.assertEqual(len(set(names)), len(names))
        self.assertEqual(w.bookmark('a b'), names[1])

    def test_nested_list_keeps_its_start(self):
        inner = m.ListBlock(True, [[m.Paragraph([m.Text('x')])]], start=5)
        doc = m.Document(blocks=[m.ListBlock(True, [[m.Paragraph([m.Text('a')]), inner]], start=3)])
        out = RtfWriter(lambda s: None).write(doc)
        lists = re.findall(r'\{\\list\\listtemplateid(\d)\\listhybrid(.*?)\\listid\d\}', out)
        starts = {n: re.findall(r'\\levelstartat(\d+)', body)[:2] for n, body in lists}
        self.assertEqual(starts['1'][0], '3')   # outer list, level 1
        self.assertEqual(starts['2'][1], '5')   # inner list, written at level 2

    def test_field_texts_are_escaped(self):
        doc = m.Document(blocks=[m.Paragraph([
            m.Link('file:\\\\srv\\{x}\\\u00e4 "q"', [m.Text('link')], internal=False),
            m.IndexTerm(['C:\\path', 'say "hi": now'])])])
        out = RtfWriter(lambda s: None).write(doc)
        self.assertTrue(rtf_groups_balanced(out))
        out.encode('ascii')
        # a backslash is doubled for Word's field parser, then escaped for RTF
        self.assertIn('HYPERLINK "file:' + '\\\\' * 4 + 'srv' + '\\\\' * 2 + '\\{x\\}', out)
        self.assertIn('%22q%22', out)
        self.assertIn('XE "C;' + '\\\\' * 2 + 'path:say ', out)   # ':' in a level -> ';'

    def test_empty_uncovered_cell_keeps_its_column(self):
        rows = [m.Row('body', [None, m.Cell([m.Paragraph([m.Text('a')])])])]
        out = RtfWriter(lambda s: None).write(m.Document(blocks=[m.Table([50.0, 50.0], rows)]))
        self.assertEqual(re.findall(r'\\cellx(\d+)', out), ['1000', '2000'])

    def test_footnote_starting_with_a_list_is_numbered(self):
        note = m.FootnoteRef([m.ListBlock(False, [[m.Paragraph([m.Text('point')])]])])
        out = RtfWriter(lambda s: None).write(m.Document(blocks=[m.Paragraph([m.Text('x'), note])]))
        self.assertEqual(out.count('\\chftn'), 2)
        self.assertTrue(rtf_groups_balanced(out))

    def test_heading_tag_in_a_cell_is_body_text(self):
        cell = m.Cell([m.Paragraph([m.Text('in cell')], 'Head1')])
        doc = m.Document(blocks=[m.Heading(1, [m.Text('Top')], tag='Head1'),
                                 m.Table([50.0], [m.Row('body', [cell])])],
                         formats={'Head1': m.ParaFormat(size=14, bold=True)})
        out = RtfWriter(lambda s: None).write(doc)
        self.assertRegex(out, r'\\outlinelevel0[^ ]* Top')
        self.assertRegex(out, r'\\outlinelevel9[^ ]* in cell')

    def test_awkward_tag_names(self):
        doc = m.Document(blocks=[m.Paragraph([m.Text('a')], 'Normal'), m.Paragraph([m.Text('b')], 'x;y,z')],
                         formats={'Normal': m.ParaFormat(), 'x;y,z': m.ParaFormat()})
        out = RtfWriter(lambda s: None).write(doc)
        self.assertIn(' Normal (FrameMaker);}', out)
        self.assertIn(' x.y.z;}', out)
        self.assertEqual(out.count(' Normal;}'), 1)   # only RTF's own default style

    def test_tint_of_a_later_tint(self):
        root = mif.parse("<ColorCatalog <Color <ColorTag `Light'> <ColorTint 50> <ColorTintBaseColor `Mid'>>"
                         " <Color <ColorTag `Mid'> <ColorTint 50> <ColorTintBaseColor `Black'>>>")
        colors = read_colors(root)
        self.assertEqual(colors['Mid'], (128, 128, 128))
        self.assertEqual(colors['Light'], (192, 192, 192))

    def test_list_markers(self):
        self.assertEqual(list_marker('S:<n+>.\\t'), ('decimal', '', '.', '', True))
        self.assertEqual(list_marker('(<a+>)\\t'), ('lower-alpha', '(', ')', '', True))
        self.assertEqual(list_marker('<R+>.'), ('upper-roman', '', '.', '', False))
        self.assertEqual(list_marker('<$chapnum>-<n+>\\t'), ('decimal', '', '', '', True))
        self.assertEqual(list_marker('<Emphasis><n+>)<Default ¶ Font>\\t')[:3], ('decimal', '', ')'))
        self.assertEqual(list_marker('–\\t'), ('bullet', '', '', '–', True))
        self.assertEqual(symbol_bullet('l', 'Zapf Dingbats'), '\N{BLACK CIRCLE}')
        self.assertEqual(symbol_bullet('l', 'Times'), 'l')

    def test_pages_headers_footers_and_list_formats(self):
        doc, warnings = pages_doc()
        pl = doc.pages
        self.assertEqual((pl.start, pl.number_style, pl.first_page_own), (5, 'lower-roman', True))
        self.assertEqual(round(pl.header_top), 20)
        self.assertEqual(round(pl.footer_bottom), 72)          # 842 - 750 - 20
        def page_var(paragraph):
            return next(i for i in paragraph.inlines if isinstance(i, m.PageVariable))
        self.assertEqual(m.plain(pl.header[0].inlines), 'Guide\t')
        self.assertEqual(page_var(pl.header[0]).parts, [m.FieldCode('styleref', 'Heading1')])
        self.assertEqual(page_var(pl.footer[0]).parts, [m.FieldCode('page', '', '1')])
        self.assertEqual(m.plain(pl.header_left[0].inlines), 'Left side')
        self.assertIsNone(pl.header_first)                     # the title page has no header
        self.assertEqual(m.plain(pl.footer_first[0].inlines), 'Confidential')
        lists = [b for b in doc.blocks if isinstance(b, m.ListBlock)]
        alpha, dots, roman = (l.marker for l in lists)
        self.assertEqual((alpha.style, alpha.prefix, alpha.suffix), ('lower-alpha', '(', ')'))
        self.assertEqual((dots.style, dots.bullet, dots.font.family, dots.font.bold), ('bullet', '\N{BLACK CIRCLE}', None, True))
        self.assertEqual((roman.style, roman.tab), ('upper-roman', False))

        out = RtfWriter(lambda s: None).write(doc)
        self.assertTrue(rtf_groups_balanced(out))
        self.assertIn('\\pgnstarts5\\pgnrestart\\pgnlcrm', out)
        self.assertIn('\\titlepg', out)
        for word in ('headerr', 'headerl', 'footerr', 'headerf', 'footerf'):
            self.assertIn('{\\%s ' % word, out)
        self.assertIn('{\\headerf \\pard\\plain\\par}', out)   # explicitly empty
        self.assertRegex(out, r'STYLEREF "Heading1" \}\}')
        self.assertIn('fldinst{ PAGE }', out)
        # (a): lower-alpha, text "(" + number + ")", the number at position 2
        self.assertIn("\\levelnfc4\\leveljc0\\levelfollow0\\levelstartat1{\\leveltext\\'03(\\'00);}"
                      "{\\levelnumbers\\'02;}", out)
        self.assertIn("\\levelnfc23\\leveljc0\\levelfollow0\\levelstartat1{\\leveltext\\'01\\u9679\\'3f;}"
                      "{\\levelnumbers;}\\b", out)                # Zapf Dingbats 'l', bold number font
        self.assertIn('\\levelnfc1\\leveljc0\\levelfollow2', out)   # roman, no tab after it
        # Markdown has no pages: the variables are left out with a warning
        md_warnings = []
        md = MarkdownWriter('pandoc', md_warnings.append).write(doc)
        self.assertNotIn('Guide', md)                          # headers are not part of Markdown
        self.assertIn('Text with  pages.', md)                  # left out, as before
        self.assertTrue(any("'Pages'" in w for w in md_warnings))
        self.assertIn('Text with {\\field{\\*\\fldinst{ NUMPAGES }}', out)

    def test_without_heading_numbers(self):
        doc = m.Document(blocks=[m.Heading(1, [m.Text('Intro')], tag='Heading1', number='2.1 ')])
        self.assertIn('2.1 Intro', RtfWriter(lambda w: None).write(doc))
        out = RtfWriter(lambda w: None, heading_numbers=False).write(doc)
        self.assertNotIn('2.1', out)
        self.assertRegex(out, r'\\outlinelevel0[^\n]* Intro\\par')

    def test_soft_breaks_join_the_text_between_headings(self):
        def p(text, **kw):
            return m.Paragraph([m.Text(text)], 'Body', **kw)
        doc = m.Document(blocks=[
            m.Heading(1, [m.Text('One')], tag='Heading1'), p('a'), p('b'), p('c'),
            m.ListBlock(False, [[p('item')]]), p('d'), p('Figure 1', caption=True), p('e'),
            m.ImageBlock(m.Image(None, 'x.png')), p('f'), p('g'),
            m.Heading(1, [m.Text('Two')], tag='Heading1'), p('h')])
        def texts(**kw):
            joined = m.join_paragraphs(doc, **kw)
            return [m.plain(b.inlines) if isinstance(b, m.Paragraph) else type(b).__name__
                    for b in joined.blocks if not isinstance(b, (m.Heading, m.ImageBlock))]
        self.assertEqual(texts(), ['a b c \N{BULLET} item d', 'Figure 1', 'e', 'f g', 'h'])
        self.assertEqual(texts(lists=False), ['a b c', 'ListBlock', 'd', 'Figure 1', 'e', 'f g', 'h'])
        self.assertEqual(texts(paragraphs=False), ['a', 'b', 'c', '\N{BULLET} item', 'd',
                                                   'Figure 1', 'e', 'f', 'g', 'h'])
        self.assertEqual(len(doc.blocks), 13)                  # the original is unchanged
        out = RtfWriter(lambda w: None, soft_breaks=True).write(doc)
        self.assertIn('a\\line b\\line c\\par', out.replace('}{', ''))
        self.assertIn('\\ls', out)                             # the list stays a Word list
        both = RtfWriter(lambda w: None, soft_breaks=True, soft_break_lists=True).write(doc)
        self.assertIn('c\\line \\u8226', both.replace('}{', ''))
        self.assertNotIn('\\ls', both)
        self.assertEqual(both.count('\\par\n'), RtfWriter(lambda w: None).write(doc).count('\\par\n') - 5)

    def test_soft_breaks_write_lists_as_lines(self):
        def p(text):
            return m.Paragraph([m.Text(text)], 'Numbered')
        inner = m.ListBlock(False, [[p('x')], [p('y')]], marker=m.ListMarker('bullet', bullet='-'))
        outer = m.ListBlock(True, [[p('one'), p('more'), inner], [p('two')]], start=3,
                            marker=m.ListMarker('lower-alpha', '(', ')'))
        lines = m.plain(m.join_paragraphs(m.Document(blocks=[outer])).blocks[0].inlines)
        nb = '\N{NO-BREAK SPACE}' * 4
        self.assertEqual(lines.split(' ', 0)[0], f'(c) one {nb}more {nb}- x {nb}- y (d) two')
        table = m.Table([100], [m.Row('body', [m.Cell([p('t')])])])
        with_table = m.ListBlock(False, [[p('a'), table]])
        joined = m.join_paragraphs(m.Document(blocks=[m.Paragraph([m.Text('b')]), with_table]))
        self.assertIsInstance(joined.blocks[1], m.ListBlock)   # kept as a Word list

    def test_missing_and_unsupported_graphics_become_placeholders(self):
        img = m.Image(None, 'Graphics/missing.png')
        svg = m.Image(os.path.join(SAMPLE, 'make_sample.py'), 'drawing.svg')
        warnings = []
        out = RtfWriter(warnings.append).write(m.Document(blocks=[m.ImageBlock(img), m.ImageBlock(svg)]))
        self.assertIn('[missing.png]', out)
        self.assertNotIn('\\pict', out)
        self.assertEqual(len(warnings), 2)


class ConfigTest(unittest.TestCase):
    """--config: options (and tags) from a JSON file."""

    def run_with(self, tmp, config, *args, script='mif2rtf.py'):
        path = os.path.join(tmp, 'settings.json')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(config if isinstance(config, str) else json.dumps(config))
        src = write_mif(tmp, tagged("<PgfTag `Heading1'> <PgfNumString `2.1 '>", "<String `Intro'>")
                        + tagged("<PgfTag `Body'>", "<String `one'>")
                        + tagged("<PgfTag `Note'>", "<String `two'>")
                        + tagged("<PgfTag `Body'>", "<String `three'>"))
        out = os.path.join(tmp, 'x.rtf')
        p = run_cli(script, '--config', path, src, out, *args)
        text = ''
        if os.path.exists(out):
            with open(out, encoding='utf-8') as f:
                text = f.read()
        return p, text

    def test_options_and_tags_from_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, out = self.run_with(tmp, {'options': {'soft-breaks': True, 'no-heading-numbers': True},
                                         'paragraphs': {'Note': 'skip'}})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn('settings.json: soft-breaks, no-heading-numbers, tags', p.stderr)
            self.assertNotIn('2.1', out)
            self.assertNotIn('two', out)                       # the tags of the file are used
            self.assertIn('one\\line three', out.replace('}{', ''))

    def test_command_line_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, out = self.run_with(tmp, {'options': {'caption-numbers': 'simple'}},
                                   '--caption-numbers', 'chapter', '--dump')
            self.assertEqual(p.returncode, 0, p.stderr)
            tags = os.path.join(tmp, 'tags.json')
            with open(tags, 'w') as f:
                json.dump({'paragraphs': {'Note': 'skip'}}, f)
            p, out = self.run_with(tmp, {'options': {'map': 'tags.json'}})  # next to the file
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn('two', out)

    def test_mistakes_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            for config, message in (
                    ({'options': {'soft-brakes': True}}, "'soft-brakes' is no option of mif2rtf"),
                    ({'options': {'soft-breaks': 'yes'}}, "'soft-breaks' must be true or false"),
                    ({'options': {'caption-numbers': 'none'}}, "must be one of: chapter, simple"),
                    ({'option': {}}, "unknown section 'option'"),
                    ('{"options": ', 'not valid JSON'),
                    ({'options': {'map': 'a.json'}, 'paragraphs': {'X': 'skip'}}, 'not both')):
                p, _ = self.run_with(tmp, config)
                self.assertEqual(p.returncode, 2, config)
                self.assertIn(message, p.stderr)
                self.assertNotIn('Traceback', p.stderr)
            p, _ = self.run_with(tmp, {'options': {'soft-breaks': True}}, script='mif2md.py')
            self.assertIn("'soft-breaks' is no option of mif2md", p.stderr)


class CombineTest(unittest.TestCase):
    """mif2rtf --combine: all MIF files of a folder in one RTF file; and --no-headers."""

    def test_order_by_name_with_appendices_last(self):
        from mifdoc.combine import file_order
        names = ['app_c113.mif', 'ch_10.mif', 'app_a2.mif', 'ch_2.mif', 'app_b.mif', 'ch_1.mif',
                 'app_a.mif', 'app_c.mif', 'application.mif', 'AppD.mif', 'Anhang_A.mif']
        self.assertEqual(sorted(names, key=file_order),
                         ['application.mif', 'ch_1.mif', 'ch_2.mif', 'ch_10.mif', 'Anhang_A.mif',
                          'app_a.mif', 'app_a2.mif', 'app_b.mif', 'app_c.mif', 'app_c113.mif',
                          'AppD.mif'])

    def make_book(self, tmp):
        """ch_1 (a cross-reference to ch_2), ch_2 (only Heading2, its own 'Intro'), app_a."""
        folder = os.path.join(tmp, 'book')
        os.mkdir(folder)
        files = {
            'ch_1.mif': (tagged("<PgfTag `Heading1'>", "<String `Intro'>")
                         + tagged("<PgfTag `Body'>", "<String `See '> <XRef <XRefName `X'> "
                                  "<XRefSrcText `t1'> <XRefSrcFile `<c\\>ch_2.fm'>> "
                                  "<String `Details'> <XRefEnd> <String ` and '> <XRef <XRefName `X'> "
                                  "<XRefSrcText `t9'> <XRefSrcFile `<c\\>other.fm'>> "
                                  "<String `Elsewhere'> <XRefEnd>")),
            'ch_2.mif': (tagged("<PgfTag `Heading2'>", "<String `Intro'>")
                         + tagged("<PgfTag `Heading2'>", "<Marker <MType 9> <MText `t1'>> "
                                  "<String `Details'>")),
            'app_a.mif': tagged("<PgfTag `Heading1'>", "<String `Appendix'>"),
        }
        for name, body in files.items():
            os.rename(write_mif(tmp, body), os.path.join(folder, name))
        return folder

    def test_combine_folder_into_one_rtf(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_book(tmp)
            p = run_cli('mif2rtf.py', folder, '--combine')
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn('combining 3 files in this order:\n  ch_1.mif\n  ch_2.mif\n  app_a.mif',
                          p.stdout)
            self.assertIn("cross-references to the file 'other' are kept as text", p.stderr)
            with open(folder + '.rtf', encoding='utf-8') as f:
                out = f.read()
            self.assertTrue(rtf_groups_balanced(out))
            self.assertEqual(out.count('\\sect\\sectd\\sbkpage'), 2)
            self.assertLess(out.index('Intro'), out.index('Details'))
            self.assertLess(out.index('Details'), out.index('Appendix'))
            # the link goes to the heading in ch_2, whose id differs from ch_1's 'Intro'
            self.assertIn('HYPERLINK \\\\l "details"', out)
            self.assertIn('bkmkstart intro}', out)
            self.assertIn('bkmkstart intro_2}', out)
            self.assertNotIn('\0', out)
            self.assertIn('Elsewhere', out)
            # ch_2 alone would make Heading2 level 1; combined it stays below Heading1
            p = run_cli('mif2rtf.py', folder, '--combine', '--dump')
            self.assertIn('H2 [Heading2] Intro', p.stdout)
            self.assertIn('== NEXT FILE ch_2.mif (new page) ==', p.stdout)

    def test_order_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_book(tmp)
            order = os.path.join(tmp, 'order.txt')
            with open(order, 'w') as f:
                f.write('# my order\napp_a\n\nch_1.mif\n')
            out = os.path.join(tmp, 'all.rtf')
            p = run_cli('mif2rtf.py', '--combine', '--order', order, folder, out)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn('in this order:\n  app_a.mif\n  ch_1.mif\n', p.stdout)
            self.assertIn('not in the order file, left out: ch_2.mif', p.stderr)
            self.assertIn("file 'ch_2' are kept as text: it is not among the combined", p.stderr)
            with open(order, 'w') as f:
                f.write('ch_3\n')
            p = run_cli('mif2rtf.py', '--combine', '--order', order, folder, out)
            self.assertEqual(p.returncode, 1)
            self.assertIn("'ch_3' is no .mif file of the folder", p.stderr)
            p = run_cli('mif2rtf.py', '--order', order, folder)
            self.assertIn('--order only applies with --combine', p.stderr)
            p = run_cli('mif2rtf.py', '--combine', os.path.join(folder, 'ch_1.mif'))
            self.assertIn('--combine needs a folder', p.stderr)
            p = run_cli('mif2rtf.py', '--combine', folder, tmp)
            self.assertIn('the output is one file, not a folder', p.stderr)

    def test_following_files_get_their_own_or_empty_headers(self):
        doc, _ = pages_doc()
        plain_doc = m.Document(blocks=[m.Paragraph([m.Text('x')], 'Body')], pages=m.PageLayout(start=1))
        from mifdoc.combine import combine
        both = combine([('a.mif', doc, {}), ('b.mif', plain_doc, {})], lambda w: None)
        out = RtfWriter(lambda s: None).write(both)
        self.assertTrue(rtf_groups_balanced(out))
        # roman pages, then decimal: the second file starts again at 1
        self.assertIn('\\sect\\sectd\\sbkpage\\pgnstarts1\\pgnrestart\\pgndec', out)
        rest = out[out.index('\\sbkpage'):]
        for word in ('headerr', 'headerl', 'footerr', 'footerl'):  # not the first file's
            self.assertIn('{\\%s \\pard\\plain\\par}' % word, rest)
        same = combine([('a.mif', pages_doc()[0], {}), ('b.mif', pages_doc()[0], {})], lambda w: None)
        self.assertIn('\\sbkpage\\pgncont\\pgnlcrm', RtfWriter(lambda s: None).write(same))

    def test_file_that_ends_with_a_table(self):
        table = m.Table([100], [m.Row('body', [m.Cell([m.Paragraph([m.Text('in')], 'Body')])])])
        first = m.Document(blocks=[table], pages=m.PageLayout())
        second = m.Document(blocks=[m.Paragraph([m.Text('after')], 'Body')], pages=m.PageLayout())
        from mifdoc.combine import combine
        out = RtfWriter(lambda s: None).write(combine([('a.mif', first, {}), ('b.mif', second, {})],
                                                      lambda w: None))
        # the section break is a paragraph of its own, outside the table (\pard ends \intbl)
        self.assertIn('\\row\n\\pard\\plain\\sect\\sectd', out)

    def test_no_headers(self):
        root = mif.parse(PAGES_MIF)
        doc = Builder(root, os.path.join(SAMPLE, 'pages.mif'), warn=lambda w: None, pages=True,
                      headers=False).build()
        self.assertEqual((doc.pages.start, doc.pages.number_style), (5, 'lower-roman'))
        self.assertIsNone(doc.pages.header)
        self.assertIsNone(doc.pages.footer_first)
        out = RtfWriter(lambda s: None).write(doc)
        self.assertNotIn('Guide', out)
        self.assertNotIn('Confidential', out)
        self.assertNotIn('\\header', out)
        self.assertNotIn('\\titlepg', out)
        self.assertIn('\\pgnstarts5', out)


# Runs a script with an audit hook that ends the process as soon as it tries to use the
# network or start another program (Python reports these attempts as audit events).
NO_NETWORK = r"""
import os, runpy, sys
BLOCKED = ('socket.', 'urllib.Request', 'http.client.', 'ftplib.', 'smtplib.', 'poplib.',
           'imaplib.', 'nntplib.', 'telnetlib.', 'webbrowser.', 'subprocess.Popen',
           'os.system', 'os.exec', 'os.posix_spawn', 'os.spawn', 'os.fork')

def hook(event, args):
    if event.startswith(BLOCKED):
        os.write(2, ('BLOCKED ' + event + '\n').encode())
        os._exit(97)

sys.addaudithook(hook)
script = sys.argv[1]
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
runpy.run_path(script, run_name='__main__')
"""


class NoNetworkTest(unittest.TestCase):
    """The converters never use the network and never start other programs."""

    def run_guarded(self, script, *args):
        return subprocess.run([sys.executable, '-c', NO_NETWORK, script] + list(args),
                              capture_output=True, text=True)

    def test_the_guard_catches_a_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = os.path.join(tmp, 'probe.py')
            with open(probe, 'w') as f:
                f.write("import socket\nsocket.create_connection(('192.0.2.1', 80), timeout=1)\n")
            p = self.run_guarded(probe)
        self.assertEqual(p.returncode, 97)
        self.assertIn('BLOCKED socket.', p.stderr)

    def test_converters_stay_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, (script, args) in OUTPUTS.items():
                out = os.path.join(tmp, name)
                p = self.run_guarded(os.path.join(ROOT, script),
                                     os.path.join(SAMPLE, 'sample.mif'), out, *args)
                self.assertEqual(p.returncode, 0, f'{script} {args}: {p.stderr}')
                self.assertNotIn('BLOCKED', p.stderr)
                self.assertTrue(os.path.getsize(out) > 0)
            for option in ('--list-tags', '--dump', '--version'):
                p = self.run_guarded(os.path.join(ROOT, 'mif2rtf.py'), os.path.join(SAMPLE, 'sample.mif'), option)
                self.assertEqual(p.returncode, 0, f'{option}: {p.stderr}')


if __name__ == '__main__':
    unittest.main()

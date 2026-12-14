# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.11.0] - 2026-12-14

### Added

- `mif2rtf --soft-break-lists`: write each list as one paragraph of lines, its bullets
  and numbers as text; with `--soft-breaks`, joined with the text around it.

### Changed

- `mif2rtf --soft-breaks` joins only the normal paragraphs again; lists are turned into
  lines only with `--soft-break-lists`. The joined parts are separated by one line break
  instead of an empty line.

## [0.10.1] - 2026-12-14

### Changed

- `mif2rtf --soft-breaks` also joins lists into the text around them: each item becomes a
  line with its bullet or number as text, so that a Polarion import makes no object of
  each item. Lists that hold tables, pictures or code stay Word lists, as do lists in
  table cells.

## [0.10.0] - 2026-12-14

### Added

- `mif2rtf --no-heading-numbers`: leave out FrameMaker's heading numbers, for tools that
  number headings themselves.
- `--config FILE`: options (and tags) from a JSON settings file, so that they need not
  be typed each time; options on the command line win.
- `mif2rtf --soft-breaks`: join the normal paragraphs between headings, lists, tables and
  figures into one paragraph, with an empty line between them, for importers that make
  one object of every paragraph (Polarion).

## [0.9.0] - 2026-11-19

### Added

- Heading levels 7 to 9: `heading7` … `heading9` in the mapping file, and automatically
  ranked headings go down to level 9 (Word's outline levels; Markdown and AsciiDoc still
  stop at 6). Deeper automatic levels become 9 instead of normal text in Word.

### Fixed

- A bare autonumber ("8") of a paragraph that holds only a figure or table, typically a
  counter of the anchoring format, is left out again; it appeared in front of figures
  since 0.6.1. Labels such as "Figure 8:" are kept.

## [0.8.1] - 2026-11-19

### Fixed

- `mif2rtf --combine`: when a file ended with a table, the text of the next file could
  end up in that table in Word; the section break now has a paragraph of its own.

## [0.8.0] - 2026-11-19

### Added

- A `caption` paragraph role. Figure and table titles are recognised from their tag
  name (`FigureTitle…`, `TableTitle`, `Caption`, FrameMaker's standard `Figure` …) or an
  autonumber that starts with Figure, Table, Abbildung or Tabelle; the mapping file can set
  or remove it. In RTF, captions and table titles get Word's built-in Caption style, and a
  figure stays on the page of the caption below it.
- `mif2rtf --caption-numbers simple`: figures and tables are counted through the document
  (Figure 7) instead of per chapter (Figure 2-3), as Word `SEQ` fields, and
  cross-references to them get the new number.
- `mif2rtf --no-headers`: leave out the headers and footers of the master pages.
- `mif2rtf --combine`: all MIF files of a folder in one RTF file, each starting on a new
  page with its own headers and footers, in the order of their names (appendices
  `app_…` last) or of a list file given with `--order`. Cross-references between the
  files become links, heading levels are the same in all files, and with
  `--caption-numbers simple` figures and tables are counted through the whole book.

### Changed

- `mif2rtf`: table titles are written in their FrameMaker paragraph format instead of
  plain bold.
- Paragraphs with the tag `Figure` and other caption tags are listed with the role
  `caption` by `--list-tags`, and as `CAPTION` by `--dump`.
- Options may also come between the input and the output file
  (`mif2rtf in.mif --map map.json out.rtf`).

## [0.7.0] - 2026-11-05

### Added

- `mif2rtf`: vertical text in table cells (`CellAngle` 90 and 270) stays vertical, and the
  row keeps its height. Text turned by 180 degrees is written horizontally with a warning,
  because RTF has no such direction. Markdown and AsciiDoc keep the text horizontal.
- A PNG in the image folder can replace a frame drawn in FrameMaker, which is not
  converted. The warning for the frame gives the file name.

## [0.6.1] - 2026-11-05

### Fixed

- Paragraphs that show only their autonumber, with no typed text, are kept instead of left
  out. This brings back table column titles that are fixed labels in the paragraph format,
  and number or bullet cells. In the text flow, empty headings and list items stay out, as
  do paragraphs whose text is hidden.

## [0.6.0] - 2026-11-04

### Added

- `--extract-eps`: writes the EPS version of graphics stored inside the MIF file to the
  image folder. A PNG of the same name there replaces the graphic, in every run, for
  graphics whose FrameImage version is only a coarse preview.

### Changed

- `mif2rtf`: a table with a title that follows another table now has an empty line above
  its title, like tables without a title, instead of touching the table above.

## [0.5.0] - 2026-11-04

### Added

- Graphics stored inside the MIF file are converted from their `FrameImage` version to
  PNG, in all three tools: embedded in RTF, written to the images folder for Markdown and
  AsciiDoc. A warning says when the graphic also has another version such as EPSI, because
  the FrameImage can then be a lower-quality preview. Graphics without a `FrameImage` are
  still left out with a warning.

### Fixed

- `mif2rtf`: tables that follow each other without a paragraph between them, such as
  tables anchored in empty paragraphs, stay separate tables instead of becoming one.
- Table titles are also read when `TblTitleContent` is directly in the `Tbl`, without a
  `TblTitle` around it; they were left out without a warning.
- A cross-reference to a marker in a table title now has its target.

## [0.4.0] - 2026-11-03

### Added

- A folder as input: `mif2md`, `mif2adoc` and `mif2rtf` convert every `.mif` file in it,
  next to each file or into an output folder; `-r`/`--recursive` includes the
  subfolders. Warnings start with the file name; a file that fails is reported and the
  others are still converted, with a summary at the end and exit status 1 if any failed.
  `--list-tags` and `--dump` print one section per file. MIF book files in the folder are
  skipped.

### Fixed

- A MIF book file given as the input ends with an error message instead of a Python
  traceback.

## [0.3.0] - 2026-10-22

### Added

- `mif2rtf`: MIF to RTF for Word and LibreOffice Writer. FrameMaker's paragraph and
  character formats become styles of the same name, defined from the catalogs (fonts,
  sizes, colours, alignment, indents, spacing, line spacing, tab stops); local overrides
  are kept as direct formatting. Headings get outline levels and keep FrameMaker's
  numbers; lists are Word lists; tables keep merged cells and repeating heading rows;
  footnotes are Word footnotes; cross-references are links with `PAGEREF` fields; index
  markers are `XE` fields; PNG and JPEG graphics are embedded; page size and margins are
  set.
- The colour catalog is read (CMYK and tints), and tab stops are part of the paragraph
  formats.
- `mif2rtf`: headers and footers from the master pages (left and right pages, a first
  page with its own master page), with page numbers, the number of pages and running
  headers as Word fields; page numbering from FrameMaker's first page number and style.
  Page variables in the text become fields too.
- `mif2rtf`: lists keep FrameMaker's number format: counter style, the text around the
  number, the bullet character and the number's character format.
- A test (`NoNetworkTest`) that fails if a converter opens a network connection or starts
  another program, and a section in `SECURITY.md` on how to check this yourself.

### Fixed

- Bullets typed in a symbol font (`l` in Zapf Dingbats, `n` in Wingdings) are recognised
  as bulleted lists; before, the letter appeared in front of plain paragraphs.

## [0.2.0] - 2026-10-02

### Added

- Paragraph tags ending in the abbreviations *Hed*/*Head* (`H-Hed`, `2Hed`, `ChapHead`,
  `SubHead`) are recognised as headings; *Head* followed by another word (`HeadNote`,
  `HeadRule`) is not.

### Changed

- Heading levels: a number at the start of a tag name counts (`2Hed`, `2Heading`), *Sub*
  in the name ranks a tag one level lower (`H2-SubHed`), and a tag without a number ranks
  like number 1 instead of last. Formerly `1Heading`, `2Heading` and `3Heading` of the
  same size were all level 1.
- No longer headings: names with *Column* or *Spalte* (`ColumnHead`), with *After*,
  *Nach* or *Following* (`BodyAfterHead`, `BodyAfterHeading`; but `AfterwordHeading`,
  `NachwortHeading` and `NachtragHeading` stay headings), with *Running* or *RunHead*
  (running headers), and `FigHead` (figure captions).

## [0.1.0] - 2026-10-02

First release.

### Added

- `mif2md`: FrameMaker MIF (7.0 to 2026) to Markdown, in two flavours: pandoc's Markdown
  for conversion to PDF (grid tables, `\pageref` page numbers, YAML title and language)
  and GitHub Flavored Markdown.
- `mif2adoc`: MIF to AsciiDoc for Asciidoctor and asciidoctor-pdf.
- Headings, paragraphs, bulleted and numbered lists (nested, with continuation
  paragraphs), code blocks, quotes, bold, italic, monospaced, superscript, subscript,
  underline and strikethrough.
- Tables with titles, heading and footing rows, merged cells, and lists, graphics and
  footnotes in cells.
- Footnotes, cross-references with anchors, index entries (AsciiDoc), variables,
  conditional text including Boolean condition expressions, tracked changes shown as
  accepted, and imported graphics copied next to the output.
- MIF 7.0 FrameRoman text decoded with Adobe's character set tables; `define` and
  `include` macro statements; MIF files without pages.
- Paragraph roles guessed from tag names, numbering and fonts, with a JSON mapping file
  (`--map`) to correct them; `--list-tags` and `--dump` to see what the converter
  understood.
- `--style`: a pandoc defaults file or an asciidoctor-pdf theme with the page size,
  margins, font sizes and spacing of the MIF file, as a starting point for the PDF.
- Documentation for maintainers (`docs/`), a generated sample document with expected
  outputs, and tests.

[Unreleased]: https://github.com/Jeanluc304/mifport/compare/v0.11.0...HEAD
[0.11.0]: https://github.com/Jeanluc304/mifport/compare/v0.10.1...v0.11.0
[0.10.1]: https://github.com/Jeanluc304/mifport/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/Jeanluc304/mifport/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/Jeanluc304/mifport/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/Jeanluc304/mifport/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/Jeanluc304/mifport/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/Jeanluc304/mifport/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/Jeanluc304/mifport/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/Jeanluc304/mifport/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Jeanluc304/mifport/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Jeanluc304/mifport/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Jeanluc304/mifport/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Jeanluc304/mifport/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Jeanluc304/mifport/releases/tag/v0.1.0

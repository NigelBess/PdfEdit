# PDF Text Editor

Change the text of ordinary ("flat", printable) PDFs while everything else on the page stays as it
was. Click a piece of text, type the new text, press Enter. The replacement is drawn on the same
baseline in the same font, size and colour. Runs entirely on your own computer.

## Use it

Double-click `run.bat` (or run `python -m pdfedit`). Your browser opens the editor.

1. Drop one or more PDFs onto the page, or use **Open PDFs…**
2. Click any text, edit it, press **Enter** (Esc cancels, Ctrl+Z undoes).
3. **Download edited PDF** saves a copy named `name-edited.pdf`. Originals are never modified.

**Find** (Ctrl+F) highlights every match in the file as you type and shows the count; Enter and
Shift+Enter (or the arrows) step through them, Esc closes. The same bar has **Replace all**, for
the current file or for all open files.

When text gets longer or shorter, the little bar under the edit box chooses which edge stays put:
*Keep left* (default; text that follows on the same line slides along), *Centre* or *Keep right*
(useful for right-aligned numbers).

### Many files at once

```
python -m pdfedit replace "Acme Corporation" "Initech LLC" invoices\*.pdf
python -m pdfedit replace -i "draft" "FINAL" *.pdf --out-dir done
```

Writes `name-edited.pdf` next to each original (or into `--out-dir`; `--in-place` overwrites).

## How the font is kept

A PDF usually embeds only the characters it actually uses from each font. So for each edit the
tool picks, in this order:

1. **The font embedded in the PDF** — used whenever it contains every character you typed.
2. **The same font installed on this computer** (matched by name) — used when you type a
   character the PDF's copy lacks. Same typeface, so the look is the same.
3. **A look-alike** (sans / serif / mono, bold / italic) — only if the font is neither complete
   in the PDF nor installed. The editor warns you when this happens; Undo if it looks off, or
   install the font and retry.

Characters you did not change are redrawn with their original glyphs at their original
positions, so kerning, justification, letter-spacing and ligatures survive.

## What it does not do

- **No reflow.** Each line is edited on its own; a longer line does not wrap into the next one.
- **Scanned pages.** If the page is a picture of text, there is no text to edit. Scans with an
  invisible OCR layer show a dashed orange outline on hover: editing changes the hidden layer,
  not the picture.
- **Find** matches within a line (not across a line break). **Replace all** is stricter: it only
  changes matches that sit in a single same-font run, so it can replace fewer than Find shows.
- Text that was converted to vector outlines is a drawing, not text, so it is not clickable.
  If a piece of text cannot be removed cleanly, the edit is refused rather than done wrongly.
- Tagged-PDF accessibility structure and digital signatures are not updated (any edit
  invalidates a signature).

## Layout of this folder

- `pdfedit/engine.py` – finding text on a page, erasing it, drawing the replacement
- `pdfedit/fonts.py` – choosing the font (embedded / installed / look-alike)
- `pdfedit/server.py`, `pdfedit/ui.html` – the local web interface (bound to 127.0.0.1 only)
- `tests/test_engine.py` – regression tests: `python tests/test_engine.py`
- `tests/roundtrip.py` – try the engine on your own files: `python tests/roundtrip.py some.pdf`

Requires Python 3.9+ and [PyMuPDF](https://pymupdf.readthedocs.io) (`pip install -r requirements.txt`).
PyMuPDF is AGPL-licensed, which matters if you ever distribute this tool outside your organisation.

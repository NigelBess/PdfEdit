# PDF Text Editor

Change the text of ordinary ("flat", printable) PDFs while everything else on the page stays as it
was. Click a piece of text, type the new text, press Enter. The replacement is drawn on the same
baseline in the same font, size and colour.

It comes in two forms that share one engine and one interface:

- **A website with nothing to install.** The PDF engine runs inside your browser tab. Your
  documents are never uploaded; the site is only static files.
- **A desktop tool** (`python -m pdfedit`) that also has a command line for changing many files
  at once.

## Using it

1. Drop one or more PDFs onto the page, or use **Open PDFs…**
2. Click any text, edit it, press **Enter** (Esc cancels, Ctrl+Z undoes).
3. **Download edited PDF** saves a copy named `name-edited.pdf`. Originals are never modified.

**Find** (Ctrl+F) highlights every match in the file as you type and shows the count; Enter and
Shift+Enter (or the arrows) step through them, Esc closes. The same bar has **Replace all**, for
the current file or for all open files.

When text gets longer or shorter, the little bar under the edit box chooses which edge stays put:
*Keep left* (default; text that follows on the same line slides along), *Centre* or *Keep right*
(useful for right-aligned numbers).

## How the font is kept

A PDF usually embeds only the characters it actually uses from each font. Characters you do not
change are redrawn with their original glyphs at their original positions, so kerning,
justification, letter-spacing and ligatures survive. For characters you type, the tool picks, in
this order:

1. **The font embedded in the PDF**, whenever it contains every character you typed.
2. **Your own copy of the same font**, matched by name.
   - Desktop tool: fonts installed on the computer.
   - Website: fonts installed on your computer, after you click **Use my installed fonts** and
     allow it (Chrome and Edge on desktop), or a font file you add by hand (any browser).
3. **The same font from the site's open font library** (website only): openly licensed
   families such as Roboto, Open Sans and Lato.
4. **A free stand-in with identical letter widths** (website only), for common commercial fonts:
   Carlito for Calibri, Arimo for Arial, Liberation Serif for Times New Roman, Cousine for Courier New,
   Caladea for Cambria, Gelasio for Georgia. Spacing is unchanged; letter shapes differ slightly.
   The editor tells you when this happens.
5. **A look-alike** (sans / serif / mono, bold / italic), with a warning. Undo if it looks off.

Commercial fonts are never hosted or distributed by the website; they only ever come from the
user's own computer.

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

## Desktop tool

Requires Python 3.9+ and [PyMuPDF](https://pymupdf.readthedocs.io).

```
pip install -r requirements.txt
python -m pdfedit                 # opens the editor in your browser (Windows: run.bat)
```

Many files at once:

```
python -m pdfedit replace "Acme Corporation" "Initech LLC" invoices/*.pdf
python -m pdfedit replace -i "draft" "FINAL" *.pdf --out-dir done
```

This writes `name-edited.pdf` next to each original (or into `--out-dir`; `--in-place` overwrites).

## Website

The site is a folder of static files; there is no server-side code.

```
pip install fonttools
python tools/build_fonts.py                                   # once: downloads the open font library into web/fonts
python tools/build_site.py --source-url https://github.com/YOU/REPO   # writes dist/
python -m http.server 8000 --directory dist                   # try it at http://localhost:8000
```

How it works: `index.html` starts `worker.js`, which loads [Pyodide](https://pyodide.org)
(Python compiled to WebAssembly, fetched from the jsDelivr CDN together with PyMuPDF) and then
the same `engine.py` and `fonts.py` the desktop tool uses. The first visit downloads about
30 MB from the CDN; after that the browser has it cached.

To publish, upload `dist/` to any static host that serves HTTPS. HTTPS matters: browsers only
allow reading installed fonts on secure pages.

### Automatic deployment to AWS

Every push to `master` is published by [.github/workflows/deploy.yml](.github/workflows/deploy.yml)
to a private S3 bucket served by CloudFront. One-time setup:

1. In the AWS console open CloudFormation, choose *Create stack*, and upload
   [infra/aws.yml](infra/aws.yml). If the account already has a GitHub identity provider
   (IAM > Identity providers > `token.actions.githubusercontent.com`), paste its ARN into
   `GitHubOidcProviderArn`; otherwise leave it empty. Tick the box acknowledging that the
   stack creates IAM resources.
2. When the stack is complete, copy its *Outputs* into the `env` block near the top of
   [.github/workflows/deploy.yml](.github/workflows/deploy.yml) (none of them is a secret):

   | `env` name | Stack output |
   | --- | --- |
   | `SITE_BUCKET` | `BucketName` |
   | `CLOUDFRONT_DISTRIBUTION_ID` | `DistributionId` |
   | `AWS_DEPLOY_ROLE_ARN` | `DeployRoleArn` |
   | `AWS_REGION` | `Region` |

3. Push to `master`, or run the *Deploy website* workflow by hand. The site is at the stack's
   `SiteUrl` output.

No AWS keys are stored in GitHub: the workflow assumes a role that only this repository's
`master` branch may use, and that may only write to this bucket and refresh this distribution.
The first run builds the font library and takes a while; later runs reuse it.

(`build_fonts.py --families a,b,c` builds a different set of families; names are the folder
names in the [Google Fonts repository](https://github.com/google/fonts).)

## Layout of this repository

- `pdfedit/engine.py` – finding text on a page, erasing it, drawing the replacement
- `pdfedit/fonts.py` – choosing the font (embedded / own copy / library / stand-in / look-alike)
- `pdfedit/ui.html` – the interface, used by both forms
- `pdfedit/server.py`, `pdfedit/__main__.py` – desktop tool: local server (127.0.0.1 only) and CLI
- `pdfedit/webapi.py`, `web/worker.js` – website: the engine's entry point in the browser
- `tools/build_fonts.py`, `tools/build_site.py` – build the font library and the site
- `tests/test_engine.py` – regression tests: `python tests/test_engine.py`
- `tests/roundtrip.py` – try the engine on your own files: `python tests/roundtrip.py some.pdf`

## Licence

GNU Affero General Public License v3.0 (see `LICENSE`), because the engine is built on PyMuPDF,
which is AGPL-licensed. If you run a modified version of the website for others, the AGPL
requires you to offer them your source; `build_site.py --source-url` puts that link on the page.

The fonts in the open font library are not part of this project. Each family keeps its own
licence (SIL Open Font License or Apache License 2.0), included next to its files.

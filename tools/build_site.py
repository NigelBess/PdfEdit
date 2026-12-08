"""Assemble the static website into a folder that can be uploaded as it is.

    python tools/build_site.py [--out dist] [--source-url https://github.com/you/repo]

The site has no server side: the PDF engine (the Python files in pdfedit/) runs in the
visitor's browser. The folder produced here contains

    index.html            the editor page (pdfedit/ui.html)
    worker.js             loads the engine in a background thread
    py/pdfedit/*.py       the engine itself
    fonts/                the open font library, if tools/build_fonts.py has been run

--source-url is the public address of this project's source code. The engine's licence
(AGPL) requires that visitors can get the source, so the page links to it.
"""
import argparse
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = ["__init__.py", "engine.py", "fonts.py", "webapi.py"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--source-url", default="")
    args = ap.parse_args(argv)
    if args.source_url and not args.source_url.startswith(("https://", "http://")):
        sys.exit("--source-url must be a web address")

    out = os.path.abspath(args.out)
    os.makedirs(os.path.join(out, "py", "pdfedit"), exist_ok=True)

    with open(os.path.join(ROOT, "pdfedit", "ui.html"), encoding="utf-8") as f:
        page = f.read()
    marker = 'window.PDFEDIT_SOURCE = "";'
    if marker not in page:
        sys.exit("ui.html no longer contains the source-link marker")
    url = args.source_url.replace("\\", "").replace('"', "")
    page = page.replace(marker, 'window.PDFEDIT_SOURCE = "%s";' % url)
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(page)

    shutil.copyfile(os.path.join(ROOT, "web", "worker.js"), os.path.join(out, "worker.js"))
    for name in ENGINE:
        shutil.copyfile(os.path.join(ROOT, "pdfedit", name), os.path.join(out, "py", "pdfedit", name))
    for name in ("LICENSE",):
        if os.path.exists(os.path.join(ROOT, name)):
            shutil.copyfile(os.path.join(ROOT, name), os.path.join(out, name + ".txt"))

    fonts_src, fonts_out = os.path.join(ROOT, "web", "fonts"), os.path.join(out, "fonts")
    count = 0
    if os.path.isdir(fonts_src):
        if os.path.isdir(fonts_out):
            shutil.rmtree(fonts_out)
        shutil.copytree(fonts_src, fonts_out)
        count = sum(len([f for f in files if f.lower().endswith((".ttf", ".otf"))])
                    for _, _, files in os.walk(fonts_out))

    print("Site written to %s" % out)
    print("  open font library: %s" % ("%d fonts" % count if count else "none (run tools/build_fonts.py first)"))
    if not args.source_url:
        print("  note: no --source-url given, so the page has no link to the source code")
    return 0


if __name__ == "__main__":
    sys.exit(main())

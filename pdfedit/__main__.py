"""PDF text editor.

  python -m pdfedit                          open the editor in your browser
  python -m pdfedit replace OLD NEW FILES    change text in many PDFs at once
"""
import argparse
import glob
import os
import sys

from .engine import Document, EditError


def _replace(args):
    files = []
    for pattern in args.files:
        hits = glob.glob(pattern, recursive=True)
        files += hits if hits else [pattern]
    failures = 0
    for path in files:
        try:
            with open(path, "rb") as f:
                doc = Document(f.read(), os.path.basename(path), args.password)
            info = doc.replace_all(args.old, args.new, not args.ignore_case)
        except PermissionError:
            print("%s: password required (use --password)" % path)
            failures += 1
            continue
        except (OSError, EditError, RuntimeError, ValueError) as e:
            print("%s: FAILED - %s" % (path, e))
            failures += 1
            continue
        if not info["count"]:
            print("%s: no matches" % path)
            continue
        if args.in_place:
            out = path
        else:
            out_dir = args.out_dir or os.path.dirname(path)
            if args.out_dir:
                os.makedirs(out_dir, exist_ok=True)
                out = os.path.join(out_dir, os.path.basename(path))
            else:
                root, ext = os.path.splitext(path)
                out = root + "-edited" + ext
        data = doc.save_bytes()
        with open(out, "wb") as f:
            f.write(data)
        note = ""
        if info["substituted"]:
            note = "  [font substituted: %s]" % ", ".join(
                "%s -> %s" % (s["wanted"], s["used"]) for s in info["substituted"])
        print("%s: %d replaced on page(s) %s -> %s%s" % (
            path, info["count"], ",".join(map(str, info["pages"])), out, note))
    return 1 if failures else 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pdfedit", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd")
    ui = sub.add_parser("ui", help="open the editor in your browser (default)")
    for p in (parser, ui):
        p.add_argument("--port", type=int, default=8765)
        p.add_argument("--no-browser", action="store_true")
    rp = sub.add_parser("replace", help="replace text in one or more PDFs")
    rp.add_argument("old")
    rp.add_argument("new")
    rp.add_argument("files", nargs="+", help="PDF files or glob patterns (e.g. invoices/*.pdf)")
    rp.add_argument("-i", "--ignore-case", action="store_true")
    rp.add_argument("--out-dir", help="write edited files here (default: NAME-edited.pdf next to each original)")
    rp.add_argument("--in-place", action="store_true", help="overwrite the original files")
    rp.add_argument("--password")
    args = parser.parse_args(argv)
    if args.cmd == "replace":
        return _replace(args)
    from .server import serve
    serve(args.port, not args.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())

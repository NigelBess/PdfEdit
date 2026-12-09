"""Build the website's open font library into web/fonts/.

    python tools/build_fonts.py [--families roboto,lato,...] [--out web/fonts]

Downloads openly licensed font families from the Google Fonts collection
(https://github.com/google/fonts) and writes, per family, one ordinary font file per
weight and slant, the family's licence text, and a manifest.json the editor uses to find
a font by the name a PDF calls it.

Only families published under the SIL Open Font License or the Apache License 2.0 are
taken. Both allow hosting the fonts and embedding them in documents free of charge, as
long as the licence text travels with the font files (it does: see each folder).

Many families are published as a single "variable" font covering every weight. PDFs name
one fixed style ("Roboto-Medium"), so those are split into fixed-style files here.

Needs: pip install fonttools
"""
import argparse
import io
import json
import os
import re
import sys
import tarfile
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from pdfedit.fonts import _name_keys, _read_names  # noqa: E402

REPO_TREE = "https://api.github.com/repos/google/fonts/git/trees/main?recursive=1"
RAW = "https://raw.githubusercontent.com/google/fonts/main/"
LICENCE_DIRS = {"ofl": "SIL Open Font License 1.1", "apache": "Apache License 2.0"}

# Free fonts with the same letter widths as common commercial fonts; the editor offers
# them when a PDF uses the commercial font and the visitor does not have it.
STANDINS = ["arimo", "cousine", "carlito", "caladea", "gelasio"]
# The stand-in for Times New Roman comes from the Liberation project instead: the Google
# Fonts folder of its twin (Tinos) carries no licence text, and every font here must.
LIBERATION = ("https://github.com/liberationfonts/liberation-fonts/files/7261482/"
              "liberation-fonts-ttf-2.1.5.tar.gz")
# Widely used open families.
POPULAR = [
    "roboto", "opensans", "lato", "montserrat", "notosans", "notoserif", "sourcesans3",
    "poppins", "inter", "raleway", "nunito", "merriweather", "ptsans", "ptserif", "oswald",
    "robotocondensed", "robotomono", "robotoslab", "playfairdisplay", "worksans", "firasans",
    "ibmplexsans", "ibmplexserif", "ibmplexmono", "librebaskerville", "librefranklin",
    "ebgaramond", "sourceserif4", "sourcecodepro", "dmsans", "barlow", "mulish", "rubik",
    "quicksand", "karla", "cabin", "inconsolata", "bitter", "crimsontext",
]
WEIGHTS = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium",
           600: "SemiBold", 700: "Bold", 800: "ExtraBold", 900: "Black"}


def fetch(url, cache_path=None):
    if cache_path and os.path.exists(cache_path):
        with open(cache_path, "rb") as f:
            return f.read()
    headers = {"User-Agent": "font-library-builder"}
    # The GitHub API allows very few anonymous requests per address, and build machines
    # share addresses; a token (GitHub Actions provides one) lifts that limit.
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    if cache_path:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "wb") as f:
            f.write(data)
    return data


def split_variable(data, italic):
    """Yield (file name, bytes) of fixed-style fonts cut from a variable font."""
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer

    probe = TTFont(io.BytesIO(data))
    axes = {a.axisTag: a for a in probe["fvar"].axes}
    family = probe["name"].getDebugName(16) or probe["name"].getDebugName(1)
    family = re.sub(r"\s+(Italic|Regular)$", "", family)
    weights = [w for w in WEIGHTS if "wght" in axes and axes["wght"].minValue <= w <= axes["wght"].maxValue]
    for weight in weights or [400]:
        font = TTFont(io.BytesIO(data))
        pins = {tag: a.defaultValue for tag, a in axes.items()}
        if "wght" in axes:
            pins["wght"] = weight
        font = instancer.instantiateVariableFont(font, pins)

        wname = WEIGHTS[weight]
        style = (wname + " Italic" if wname != "Regular" else "Italic") if italic else wname
        ribbi = style in ("Regular", "Italic", "Bold", "Bold Italic")
        names = {
            1: family if ribbi else "%s %s" % (family, wname),
            2: style if ribbi else ("Italic" if italic else "Regular"),
            4: "%s %s" % (family, style),
            6: "%s-%s" % (family.replace(" ", ""), style.replace(" ", "")),
        }
        if not ribbi:
            names[16], names[17] = family, style
        table = font["name"]
        table.names = [n for n in table.names if n.nameID not in (1, 2, 3, 4, 6, 16, 17, 21, 22, 25)]
        for name_id, text in names.items():
            table.setName(text, name_id, 3, 1, 0x409)
            table.setName(text, name_id, 1, 0, 0)
        table.setName("%s;%s" % (names[6], "pdfedit-library"), 3, 3, 1, 0x409)
        font["OS/2"].usWeightClass = weight
        sel = font["OS/2"].fsSelection & ~0b1100001
        sel |= (0b1 if italic else 0) | (0b100000 if weight >= 700 else 0)
        font["OS/2"].fsSelection = sel | (0b1000000 if not italic and weight == 400 else 0)
        font["head"].macStyle = (1 if weight >= 700 else 0) | (2 if italic else 0)
        for tag in ("STAT", "MVAR", "HVAR", "avar"):
            if tag in font:
                del font[tag]
        out = io.BytesIO()
        font.save(out)
        yield names[6] + ".ttf", out.getvalue()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--families", help="comma-separated Google Fonts folder names (default: a curated set)")
    ap.add_argument("--out", default=os.path.join(ROOT, "web", "fonts"))
    ap.add_argument("--cache", default=os.path.join(ROOT, "tools", ".fontcache"))
    args = ap.parse_args(argv)

    import fitz  # the editor's own font loader: every file must load in it

    wanted = [f.strip().lower() for f in args.families.split(",")] if args.families else STANDINS + POPULAR
    tree = json.loads(fetch(REPO_TREE, os.path.join(args.cache, "tree.json")))
    if tree.get("truncated"):
        sys.exit("The repository listing came back incomplete; try again later.")
    paths = [e["path"] for e in tree["tree"] if e["type"] == "blob"]

    os.makedirs(args.out, exist_ok=True)
    manifest, summary, taken = {}, [], set()
    for fam in wanted:
        base = next((d + "/" + fam for d in LICENCE_DIRS if any(p.startswith(d + "/" + fam + "/") for p in paths)), None)
        if not base:
            print("skip %-18s not found under an open licence" % fam)
            continue
        files = [p for p in paths if p.startswith(base + "/") and p.count("/") == 2]
        fonts = [p for p in files if p.lower().endswith(".ttf")]
        licence = next((p for p in files if os.path.basename(p) in ("OFL.txt", "LICENSE.txt", "LICENCE.txt")), None)
        if not fonts or not licence:
            print("skip %-18s no font files or no licence text" % fam)
            continue
        fam_dir = os.path.join(args.out, fam)
        os.makedirs(fam_dir, exist_ok=True)
        with open(os.path.join(fam_dir, os.path.basename(licence)), "wb") as f:
            f.write(fetch(RAW + urllib.parse.quote(licence), os.path.join(args.cache, licence)))

        count = 0
        for path in sorted(fonts):
            data = fetch(RAW + urllib.parse.quote(path), os.path.join(args.cache, path))
            name = os.path.basename(path)
            try:
                pieces = list(split_variable(data, "italic" in name.lower())) if "[" in name else [(name, data)]
            except Exception as e:
                print("  %s: could not split (%s)" % (name, e))
                continue
            for out_name, out_data in pieces:
                keys, display = _name_keys(_read_names(io.BytesIO(out_data), 0), out_name)
                keys = [k for k in dict.fromkeys(keys) if k not in taken]
                try:
                    fitz.Font(fontbuffer=out_data)
                except Exception as e:
                    print("  %s: unreadable (%s)" % (out_name, e))
                    continue
                if not keys:
                    continue
                taken.update(keys)
                with open(os.path.join(fam_dir, out_name), "wb") as f:
                    f.write(out_data)
                manifest["%s/%s" % (fam, out_name)] = {"names": keys, "display": display}
                count += 1
        summary.append((fam, count, LICENCE_DIRS[base.split("/")[0]]))
        print("ok   %-18s %2d fonts" % (fam, count))

    if not args.families:
        fam, count = "liberationserif", 0
        fam_dir = os.path.join(args.out, fam)
        os.makedirs(fam_dir, exist_ok=True)
        archive = fetch(LIBERATION, os.path.join(args.cache, "liberation-fonts-ttf.tar.gz"))
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for member in tar.getmembers():
                name = os.path.basename(member.name)
                if not member.isfile() or not (name == "LICENSE" or name.startswith("LiberationSerif-")):
                    continue
                data = tar.extractfile(member).read()
                if name == "LICENSE":
                    with open(os.path.join(fam_dir, "LICENSE.txt"), "wb") as f:
                        f.write(data)
                    continue
                keys, display = _name_keys(_read_names(io.BytesIO(data), 0), name)
                keys = [k for k in dict.fromkeys(keys) if k not in taken]
                fitz.Font(fontbuffer=data)
                taken.update(keys)
                with open(os.path.join(fam_dir, name), "wb") as f:
                    f.write(data)
                manifest["%s/%s" % (fam, name)] = {"names": keys, "display": display}
                count += 1
        if not os.path.exists(os.path.join(fam_dir, "LICENSE.txt")):
            sys.exit("The Liberation archive has no licence file; not shipping its fonts.")
        summary.append((fam, count, LICENCE_DIRS["ofl"]))
        print("ok   %-18s %2d fonts" % (fam, count))

    with open(os.path.join(args.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"fonts": manifest}, f, separators=(",", ":"), sort_keys=True)
    with open(os.path.join(args.out, "README.txt"), "w", encoding="utf-8") as f:
        f.write("Open font library for the PDF text editor.\n\n"
                "These fonts come from the Google Fonts collection (https://github.com/google/fonts),\n"
                "except Liberation Serif (https://github.com/liberationfonts/liberation-fonts).\n"
                "Each folder holds one family together with its licence text. Families published\n"
                "as variable fonts were split into one file per weight; nothing else was changed.\n\n")
        for fam, count, lic in summary:
            f.write("%-20s %3d fonts   %s\n" % (fam, count, lic))
    total = sum(os.path.getsize(os.path.join(dp, fn)) for dp, _, fns in os.walk(args.out) for fn in fns)
    print("\n%d fonts in %d families, %.0f MB, written to %s" % (len(manifest), len(summary), total / 1e6, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

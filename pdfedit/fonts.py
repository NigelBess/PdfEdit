"""Font resolution: find a usable font program for a piece of PDF text.

Order of preference for a span set in font "X":
  1. the font program embedded in the PDF itself (exact match, if it has the glyphs needed)
  2. one of the 14 standard PDF fonts, if "X" is one of them
  3. a font installed on this machine with the same name
  4. a generic look-alike (sans / serif / mono, bold / italic)
"""
import hashlib
import io
import os
import re
import statistics
import struct

import fitz

_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")

_BASE14 = {
    "helvetica": "helv", "helveticabold": "hebo", "helveticaoblique": "heit",
    "helveticaboldoblique": "hebi", "timesroman": "tiro", "timesbold": "tibo",
    "timesitalic": "tiit", "timesbolditalic": "tibi", "courier": "cour",
    "courierbold": "cobo", "courieroblique": "coit", "courierboldoblique": "cobi",
    "symbol": "symb", "zapfdingbats": "zadb",
}
_GENERIC = {
    "sans": ("helv", "hebo", "heit", "hebi"),
    "serif": ("tiro", "tibo", "tiit", "tibi"),
    "mono": ("cour", "cobo", "coit", "cobi"),
}
# Wide-coverage fonts tried last, when nothing else has the characters typed.
_LAST_RESORT = ("segoeui", "arialunicodems", "arial", "msgothic", "segoeuisymbol")


def strip_subset(name):
    return _SUBSET_PREFIX.sub("", name or "")


def norm(name):
    return re.sub(r"[^a-z0-9]", "", strip_subset(name).lower())


def covers(font, text):
    """True if the font has a glyph for every non-blank character of text."""
    return all(ch.isspace() or ch == "\u00a0" or font.has_glyph(ord(ch)) for ch in text)


# ---------------------------------------------------------------- system fonts

def _font_dirs():
    dirs = []
    if os.name == "nt":
        dirs.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(os.path.join(local, "Microsoft", "Windows", "Fonts"))
    else:
        dirs += ["/Library/Fonts", "/System/Library/Fonts", "/System/Library/Fonts/Supplemental",
                 os.path.expanduser("~/Library/Fonts"), "/usr/share/fonts",
                 "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
                 os.path.expanduser("~/.local/share/fonts")]
    return [d for d in dirs if os.path.isdir(d)]


def _read_names(f, face_offset):
    """Return {nameID: str} for the sfnt face starting at face_offset."""
    f.seek(face_offset + 4)
    (num_tables,) = struct.unpack(">H", f.read(2))
    f.seek(face_offset + 12)
    records = f.read(16 * num_tables)
    for i in range(num_tables):
        tag, _, off, length = struct.unpack_from(">4sIII", records, 16 * i)
        if tag == b"name":
            break
    else:
        return {}
    f.seek(off)
    table = f.read(length)
    _, count, string_off = struct.unpack_from(">HHH", table, 0)
    best = {}
    for i in range(count):
        pid, eid, lid, nid, ln, so = struct.unpack_from(">HHHHHH", table, 6 + 12 * i)
        if nid not in (1, 2, 4, 6, 16, 17):
            continue
        raw = table[string_off + so: string_off + so + ln]
        if pid == 3 or pid == 0:
            text, rank = raw.decode("utf-16-be", "ignore"), (2 if lid == 0x409 else 1)
        elif pid == 1 and lid == 0:
            text, rank = raw.decode("latin-1", "ignore"), 0
        else:
            continue
        if text and rank >= best.get(nid, (-1, ""))[0]:
            best[nid] = (rank, text)
    return {k: v[1] for k, v in best.items()}


def _face_offsets(f):
    f.seek(0)
    head = f.read(12)
    if head[:4] == b"ttcf":
        (n,) = struct.unpack(">I", head[8:12])
        return list(struct.unpack(">%dI" % n, f.read(4 * n)))
    if head[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        return [0]
    return []


def _extract_face(path, face_offset):
    """Copy one face out of a .ttc collection into a standalone sfnt buffer."""
    with open(path, "rb") as f:
        f.seek(face_offset)
        head = f.read(12)
        (num_tables,) = struct.unpack(">H", head[4:6])
        records = [struct.unpack(">4sIII", f.read(16)) for _ in range(num_tables)]
        out = io.BytesIO()
        out.write(head)
        out.write(b"\0" * (16 * num_tables))
        new_records = []
        for tag, checksum, off, length in records:
            f.seek(off)
            data = f.read(length)
            pos = out.tell()
            out.write(data + b"\0" * (-len(data) % 4))
            new_records.append((tag, checksum, pos, length))
        out.seek(12)
        for rec in new_records:
            out.write(struct.pack(">4sIII", *rec))
        return out.getvalue()


class SystemFonts:
    """Lazy index of installed fonts, keyed by normalised name."""

    def __init__(self):
        self._index = None
        self._loaded = {}

    def _build(self):
        index = {}
        for d in _font_dirs():
            for root, _, files in os.walk(d):
                for fn in files:
                    if not fn.lower().endswith((".ttf", ".otf", ".ttc", ".otc")):
                        continue
                    path = os.path.join(root, fn)
                    try:
                        with open(path, "rb") as f:
                            for off in _face_offsets(f):
                                n = _read_names(f, off)
                                family = n.get(16) or n.get(1) or ""
                                style = n.get(17) or n.get(2) or ""
                                keys = [n.get(6), n.get(4), family + style]
                                if style.lower() in ("regular", "normal", "roman", "book", ""):
                                    keys.append(family)
                                display = n.get(4) or family or fn
                                for k in keys:
                                    k = norm(k or "")
                                    if k:
                                        index.setdefault(k, (path, off, display))
                    except (OSError, struct.error):
                        continue
        self._index = index

    def find(self, name):
        """Return (fitz.Font, display_name) for an installed font called name, or None."""
        if self._index is None:
            self._build()
        key = norm(name)
        # PostScript names are indexed directly; these cover looser spellings such as
        # "TimesNewRomanPS-BoldMT" or "Arial,Bold" when only family/style names match.
        candidates = [key, re.sub(r"mt$", "", key), re.sub(r"mt$", "", key).replace("ps", "")]
        for k in candidates:
            hit = self._index.get(k)
            if not hit:
                continue
            path, off, display = hit
            if (path, off) not in self._loaded:
                try:
                    if path.lower().endswith((".ttc", ".otc")):
                        font = fitz.Font(fontbuffer=_extract_face(path, off))
                    else:
                        font = fitz.Font(fontfile=path)
                except Exception:
                    font = None
                self._loaded[(path, off)] = font
            font = self._loaded[(path, off)]
            if font is not None:
                return font, display
        return None


SYSTEM_FONTS = SystemFonts()
_builtin_cache = {}


def _builtin(code):
    if code not in _builtin_cache:
        _builtin_cache[code] = fitz.Font(code)
    return _builtin_cache[code]


class Resolved:
    def __init__(self, font, kind, label, same_glyphs=False):
        self.font = font
        self.kind = kind      # "embedded" | "standard" | "system" | "fallback"
        self.label = label    # human-readable name of the font actually used
        # True when this is the very font program that drew the original text, so the
        # original glyph numbers can be reused as they are.
        self.same_glyphs = same_glyphs

    @property
    def exact(self):
        """True when the font is the document's own or a same-named installed copy."""
        return self.kind != "fallback"


class FontResolver:
    """Per-document resolver; caches font programs extracted from the PDF."""

    def __init__(self, doc):
        self.doc = doc
        self._embedded = {}
        self._by_content = {}   # identical font programs share one Font object
        self.pdf_widths = {}    # xref -> glyph widths of fonts this tool embedded
        self.unusable = set()   # id() of fonts that could not be embedded

    def _embedded_font(self, xref):
        if xref not in self._embedded:
            font = None
            try:
                _, ext, _, buf = self.doc.extract_font(xref)
                if buf and ext != "n/a":
                    digest = hashlib.md5(buf).digest()
                    if digest not in self._by_content:
                        self._by_content[digest] = fitz.Font(fontbuffer=buf)
                    font = self._by_content[digest]
            except Exception:
                font = None
            self._embedded[xref] = font
        return self._embedded[xref]

    @staticmethod
    def _drew(font, glyphs, size):
        """Could this font program be the one that drew the given original glyphs?"""
        offsets = []
        for text, gid, advance in glyphs:
            if len(text) == 1:
                labelled = font.has_glyph(ord(text))
                if labelled and labelled != gid:
                    return False
            if advance is not None:
                try:
                    offsets.append(advance - fitz.mupdf.fz_advance_glyph(font.this, gid, 0) * size)
                except Exception:
                    return False
        if len(offsets) >= 2:
            # glyph widths must explain the original spacing (up to uniform letter-spacing
            # and the odd kerning pair)
            mid = statistics.median(offsets)
            if sum(1 for o in offsets if abs(o - mid) < 0.03 * size) < 0.7 * len(offsets):
                return False
        return True

    def resolve(self, page, fontname, flags, text, fresh=None, glyphs=(), size=1.0, avoid=()):
        """Pick a font for a span.

        text    the full text the span will show
        fresh   the part of it that is newly typed (defaults to all of it)
        glyphs  (text, glyph number, advance) of the original span's glyphs, used to
                recognise the exact font program that drew it
        avoid   id()s of fonts already found unusable for this edit
        """
        if fresh is None:
            fresh = text
        want = norm(fontname)
        skip = self.unusable | set(avoid)

        def ok(font):
            return font is not None and id(font) not in skip

        # 1. embedded in the PDF
        candidates = []
        for entry in page.get_fonts(full=True):
            if norm(entry[3]) == want:
                font = self._embedded_font(entry[0])
                if ok(font) and font not in candidates:
                    candidates.append(font)
        # Reusing original glyph numbers is only safe when exactly one embedded font can
        # have drawn the span; several same-named subsets on a page make that ambiguous.
        same = [f for f in candidates if self._drew(f, glyphs, size)] if glyphs else []
        if len(same) == 1 and covers(same[0], fresh):
            return Resolved(same[0], "embedded", strip_subset(fontname), same_glyphs=True)
        for font in candidates:
            if covers(font, text):
                return Resolved(font, "embedded", strip_subset(fontname))

        # 2. standard 14
        if want in _BASE14:
            font = _builtin(_BASE14[want])
            if ok(font) and covers(font, text):
                return Resolved(font, "standard", strip_subset(fontname))

        # 3. installed font with the same name
        hit = SYSTEM_FONTS.find(fontname)
        if hit and ok(hit[0]) and covers(hit[0], text):
            return Resolved(hit[0], "system", hit[1])

        # 4. generic look-alike
        low = fontname.lower()
        bold = bool(flags & 16) or bool(re.search(r"bold|black|heavy|demi", low))
        italic = bool(flags & 2) or bool(re.search(r"italic|oblique", low))
        family = "mono" if flags & 8 else ("serif" if flags & 4 else "sans")
        code = _GENERIC[family][(1 if bold else 0) + (2 if italic else 0)]
        font = _builtin(code)
        if ok(font) and covers(font, text):
            return Resolved(font, "fallback", font.name)

        # 5. anything that has the characters
        for name in _LAST_RESORT:
            hit = SYSTEM_FONTS.find(name)
            if hit and ok(hit[0]) and covers(hit[0], text):
                return Resolved(hit[0], "fallback", hit[1])
        font = _builtin("cjk")
        if ok(font) and covers(font, text):
            return Resolved(font, "fallback", font.name)

        missing = sorted({ch for ch in text if not ch.isspace() and not font.has_glyph(ord(ch))})
        raise LookupError("No available font has the character(s): " + " ".join(missing[:10]))

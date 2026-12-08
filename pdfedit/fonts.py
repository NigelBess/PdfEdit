"""Font resolution: find a usable font program for a piece of PDF text.

Order of preference for a span set in font "X":
  1. the font program embedded in the PDF itself (exact match, if it has the glyphs needed)
  2. one of the 14 standard PDF fonts, if "X" is one of them
  3. a font with the same name from outside the PDF: installed on this machine, or (in
     the browser build) supplied by the user or taken from the site's open font library
  4. a free stand-in with identical spacing (browser build: e.g. Carlito for Calibri)
  5. a generic look-alike (sans / serif / mono, bold / italic)

Where outside fonts come from is pluggable: SOURCE is a SystemFonts on the desktop and a
WebFonts in the browser build.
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
    # the names those fonts carry once embedded, as found in files this tool has saved
    "nimbussansregular": "helv", "nimbussansbold": "hebo", "nimbussansitalic": "heit",
    "nimbussansbolditalic": "hebi", "nimbusromanregular": "tiro", "nimbusromanbold": "tibo",
    "nimbusromanitalic": "tiit", "nimbusromanbolditalic": "tibi",
    "nimbusmonopsregular": "cour", "nimbusmonopsbold": "cobo", "nimbusmonopsitalic": "coit",
    "nimbusmonopsbolditalic": "cobi", "standardsymbolspsregular": "symb",
    "dingbatsregular": "zadb",
}
_GENERIC = {
    "sans": ("helv", "hebo", "heit", "hebi"),
    "serif": ("tiro", "tibo", "tiit", "tibi"),
    "mono": ("cour", "cobo", "coit", "cobi"),
}
# Wide-coverage fonts tried last, when nothing else has the characters typed.
_LAST_RESORT = ("segoeui", "arialunicodems", "arial", "notosans", "msgothic", "segoeuisymbol")


def strip_subset(name):
    return _SUBSET_PREFIX.sub("", name or "")


def norm(name):
    return re.sub(r"[^a-z0-9]", "", strip_subset(name).lower())


def _drawable(font, gid):
    """False if the glyph is an empty shell. Subsetting a font keeps every glyph number
    but hollows out the glyphs the document did not use, and such a font still claims to
    have them."""
    try:
        m = fitz.mupdf
        path = m.fz_outline_glyph(font.this, gid, m.FzMatrix())
        if not path.m_internal:
            return True                     # not an outline font (bitmaps, colour)
        box = m.fz_bound_path(path, m.FzStrokeState(), m.FzMatrix())
        return box.x1 > box.x0 or box.y1 > box.y0
    except Exception:
        return True


def _same_program(a, b):
    """Is b the same font program as a, possibly with glyphs hollowed out?"""
    try:
        if a.glyph_count != b.glyph_count:
            return False
        adv, checked = fitz.mupdf.fz_advance_glyph, 0
        for gid in range(1, min(a.glyph_count, 400)):
            if _drawable(a, gid) and _drawable(b, gid):
                if abs(adv(a.this, gid, 0) - adv(b.this, gid, 0)) > 1e-4:
                    return False
                checked += 1
        return checked > 0
    except Exception:
        return False


def covers(font, text):
    """True if the font can really draw every non-blank character of text."""
    for ch in set(text):
        if ch.isspace() or ch == "\u00a0":
            continue
        gid = font.has_glyph(ord(ch))
        if not gid or not _drawable(font, gid):
            return False
    return True


class Taught:
    """An embedded font plus what the document itself shows about it.

    Many PDFs embed a font without the table that says which glyph is which letter. The
    page still records it: every letter already drawn names its glyph. With that, new
    text can be set in the document's own font using any letter it has used before."""

    def __init__(self, font, table):
        self.raw = font
        self._table = table

    def has_glyph(self, codepoint, *args, **kwargs):
        return self.raw.has_glyph(codepoint, *args, **kwargs) or self._table.get(codepoint, 0)

    def __getattr__(self, name):
        return getattr(self.raw, name)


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


def _name_keys(names, fallback=""):
    """(search keys, display name) for a face, from its name table."""
    family = names.get(16) or names.get(1) or ""
    style = names.get(17) or names.get(2) or ""
    keys = [names.get(6), names.get(4), family + style]
    if style.lower() in ("regular", "normal", "roman", "book", ""):
        keys.append(family)
    return [k for k in (norm(k or "") for k in keys) if k], names.get(4) or family or fallback


def _loose_keys(name):
    """Spellings to look a PDF font name up under. PostScript names are indexed directly;
    the others cover e.g. "TimesNewRomanPS-BoldMT" or "Arial,Bold" when only family and
    style names match."""
    key = norm(name)
    return [key, re.sub(r"mt$", "", key), re.sub(r"mt$", "", key).replace("ps", "")]


def _face_offsets(f):
    f.seek(0)
    head = f.read(12)
    if head[:4] == b"ttcf":
        (n,) = struct.unpack(">I", head[8:12])
        return list(struct.unpack(">%dI" % n, f.read(4 * n)))
    if head[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        return [0]
    return []


def _extract_face(source, face_offset):
    """Copy one face out of a .ttc collection (a path or bytes) into a standalone sfnt buffer."""
    with (io.BytesIO(source) if isinstance(source, bytes) else open(source, "rb")) as f:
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
                                keys, display = _name_keys(_read_names(f, off), fn)
                                for k in keys:
                                    index.setdefault(k, (path, off, display))
                    except (OSError, struct.error):
                        continue
        self._index = index

    def candidates(self, name, flags=0):
        """Yield (fitz.Font, display name, kind) for installed fonts called name."""
        if self._index is None:
            self._build()
        for k in _loose_keys(name):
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
            if self._loaded[(path, off)] is not None:
                yield self._loaded[(path, off)], display, "system"
                return


# ---------------------------------------------------------------- browser build

class FontWanted(Exception):
    """A font that is known but whose data has not been fetched yet. Whoever drives the
    engine fetches it, hands it to SOURCE.add(key, data) and retries the edit."""

    def __init__(self, key):
        super().__init__("font wanted: " + key)
        self.key = key


# Commercial fonts and the free, metrically identical fonts that can stand in for them.
_STANDINS = {"arial": "Arimo", "timesnewroman": "Liberation Serif", "couriernew": "Cousine",
             "calibri": "Carlito", "cambria": "Caladea", "georgia": "Gelasio"}


class WebFonts:
    """Fonts available to the browser build.

    local    fonts on the user's computer (the browser's installed-fonts permission, or
             font files the user picked); key "local:<PostScript name>" / "file:<name>"
    library  the site's open-licensed font library; key "lib:<path under fonts/>"

    Only names are known up front. Data arrives on demand: candidates() raises FontWanted
    for a font whose data is needed and missing.
    """

    def __init__(self):
        self.local = {}       # search key -> (font key, display name)
        self.library = {}
        self.loaded = {}      # font key -> fitz.Font, or None if it could not be had

    def set_local(self, fonts):
        """fonts: [{"postscriptName", "fullName", "family", "style"}] from the browser."""
        self.local = {k: v for k, v in self.local.items() if v[0].startswith("file:")}
        for f in fonts:
            ps = f.get("postscriptName") or ""
            if not ps:
                continue
            family, style = f.get("family") or "", f.get("style") or ""
            names = {6: ps, 4: f.get("fullName") or "", 1: family, 2: style}
            keys, display = _name_keys(names, ps)
            for k in keys:
                self.local.setdefault(k, ("local:" + ps, display))
        return len({v[0] for v in self.local.values()})

    def set_library(self, manifest):
        """manifest: {"fonts": {path: {"names": [search keys], "display": str}}}."""
        self.library = {}
        for path, info in manifest.get("fonts", {}).items():
            for k in info.get("names", []):
                self.library.setdefault(k, ("lib:" + path, info.get("display") or path))
        return len(manifest.get("fonts", {}))

    @staticmethod
    def _faces(data):
        """[(names, standalone font buffer)] for a font file, which may be a collection."""
        out = []
        f = io.BytesIO(data)
        offsets = _face_offsets(f)
        for off in offsets:
            names = _read_names(f, off)
            out.append((names, data if len(offsets) == 1 else _extract_face(data, off)))
        return out

    def add(self, key, data):
        """Supply the data of a wanted font; data None means it could not be fetched."""
        font = None
        if data:
            try:
                faces = self._faces(data)
                wanted = norm(key.split(":", 1)[1])
                # a collection holds several faces: take the one that was asked for
                pick = next((buf for names, buf in faces if norm(names.get(6, "")) == wanted),
                            faces[0][1] if faces else data)
                font = fitz.Font(fontbuffer=pick)
            except Exception:
                font = None
        self.loaded[key] = font
        return font is not None

    def add_file(self, data, filename):
        """Register a font file the user picked. Returns the display names it provides."""
        added = []
        for names, buf in self._faces(data):
            keys, display = _name_keys(names, filename)
            if not keys:
                continue
            key = "file:" + (names.get(6) or display)
            try:
                self.loaded[key] = fitz.Font(fontbuffer=buf)
            except Exception:
                continue
            for k in keys:
                self.local[k] = (key, display)      # a picked file wins over anything else
            added.append(display)
        if not added:
            # not a TrueType/OpenType container (or one without names): go by what the
            # font loader itself calls it
            try:
                font = fitz.Font(fontbuffer=data)
                name = font.name
            except Exception:
                return []
            if norm(name) and font.glyph_count > 1:
                self.loaded["file:" + name] = font
                self.local[norm(name)] = ("file:" + name, name)
                added.append(name)
        return added

    def _get(self, key):
        if key not in self.loaded:
            raise FontWanted(key)
        return self.loaded[key]

    def candidates(self, name, flags=0):
        seen = set()
        for table, kind in ((self.local, "system"), (self.library, "library")):
            for k in _loose_keys(name):
                hit = table.get(k)
                if hit and hit[0] not in seen:
                    seen.add(hit[0])
                    font = self._get(hit[0])
                    if font is not None:
                        yield font, hit[1], kind
        # a free stand-in for a commercial font, in the matching weight and slant
        key = norm(name)
        base = re.sub(r"(ps)?$", "", re.sub(r"mt$", "", re.sub(r"bold|italic|oblique|regular", "", key)))
        family = _STANDINS.get(base)
        if family:
            bold = "bold" in key or bool(flags & 16)
            italic = "italic" in key or "oblique" in key or bool(flags & 2)
            style = ("bold" if bold else "") + ("italic" if italic else "")
            hit = self.library.get(norm(family) + (style or "regular")) or \
                self.library.get(norm(family) + style)
            if hit and hit[0] not in seen:
                font = self._get(hit[0])
                if font is not None:
                    yield font, hit[1], "standin"


SOURCE = SystemFonts()      # the browser build replaces this with a WebFonts
_builtin_cache = {}


def _builtin(code):
    if code not in _builtin_cache:
        _builtin_cache[code] = fitz.Font(code)
    return _builtin_cache[code]


class Resolved:
    def __init__(self, font, kind, label, same_glyphs=False):
        self.font = font
        # "embedded" | "standard" | "system" (the user's own copy) | "library" (same font
        # from the site's library) | "standin" (metric-compatible substitute) | "fallback"
        self.kind = kind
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
        self._seen = {}         # font name -> {codepoint: set of glyphs seen drawing it}
        self._scanned = set()   # page numbers already read for that
        self._taught = {}       # id(font) -> Taught

    _SCAN_PAGES = 80

    def _learn(self, page, names, candidates):
        """Same fonts, now also knowing the glyphs the document has drawn with them."""
        doc = self.doc
        pages = [page.number] + [n for n in range(min(len(doc), self._SCAN_PAGES))
                                 if n != page.number]
        for pno in pages:
            if pno in self._scanned:
                continue
            self._scanned.add(pno)
            try:
                for sp in doc[pno].get_texttrace():
                    seen = self._seen.setdefault(norm(sp.get("font", "")), {})
                    for ch in sp["chars"]:
                        if ch[1] > 0 and ch[0] > 32:
                            seen.setdefault(ch[0], set()).add(ch[1])
            except Exception:
                pass
        seen = {}
        for name in names:
            for c, g in self._seen.get(name, {}).items():
                seen.setdefault(c, set()).update(g)
        table = {c: next(iter(g)) for c, g in seen.items() if len(g) == 1}
        out = []
        for font in candidates:
            raw = getattr(font, "raw", font)
            taught = self._taught.get(id(raw))
            if taught is None:
                taught = self._taught[id(raw)] = Taught(raw, {})
            taught._table.update(table)
            out.append(taught)
        return out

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
        candidates, ours, names = [], [], {want}
        listed = page.get_fonts(full=True)
        for entry in listed:
            if norm(entry[3]) == want:
                font = self._embedded_font(entry[0])
                if ok(font) and font not in candidates:
                    candidates.append(font)
                    if entry[4].startswith("PE"):
                        ours.append(font)
        if ours and len(ours) == len(candidates):
            # Text this tool wrote in an earlier session, in a copy of one of the
            # document's fonts that saving renamed and cut down: find the original.
            for entry in listed:
                if not entry[4].startswith("PE"):
                    font = self._embedded_font(entry[0])
                    if ok(font) and (font in ours or any(_same_program(font, f) for f in ours)):
                        names.add(norm(entry[3]))
                        if font not in candidates:
                            candidates.append(font)
        # Copies this tool made of the document's own font in an earlier session (cut
        # down when that session saved) add nothing over the original they came from.
        originals = [f for f in candidates if f not in ours]
        if ours and len(originals) == 1 and all(_same_program(originals[0], f) for f in ours):
            candidates = originals
        # Reusing original glyph numbers is only safe when exactly one embedded font can
        # have drawn the span; several same-named subsets on a page make that ambiguous.
        same = [f for f in candidates if self._drew(f, glyphs, size)] if glyphs else []
        if len(same) == 1 and covers(same[0], fresh):
            return Resolved(same[0], "embedded", strip_subset(fontname), same_glyphs=True)
        for font in candidates:
            if covers(font, text):
                return Resolved(font, "embedded", strip_subset(fontname))
        # The font's own tables do not reach: go by the glyphs the document has drawn.
        # Only when one font program carries this name, so glyph numbers cannot be mixed up.
        if len(candidates) == 1:
            for font in self._learn(page, names, candidates):
                if not ok(font):
                    continue
                if glyphs and self._drew(font, glyphs, size) and covers(font, fresh):
                    return Resolved(font, "embedded", strip_subset(fontname), same_glyphs=True)
                if covers(font, text):
                    return Resolved(font, "embedded", strip_subset(fontname))

        # 2. standard 14
        if want in _BASE14:
            font = _builtin(_BASE14[want])
            if ok(font) and covers(font, text):
                return Resolved(font, "standard", strip_subset(fontname))

        # 3. the same font from outside the PDF, else 4. a stand-in with identical spacing
        for font, label, kind in SOURCE.candidates(fontname, flags):
            if ok(font) and covers(font, text):
                return Resolved(font, kind, label)

        # 5. generic look-alike
        low = fontname.lower()
        bold = bool(flags & 16) or bool(re.search(r"bold|black|heavy|demi", low))
        italic = bool(flags & 2) or bool(re.search(r"italic|oblique", low))
        if re.search(r"sans|helvet|arial|grotesk|gothic|verdana|tahoma|calibri", low):
            family = "sans"                 # the serif flag in PDFs is often wrong
        else:
            family = "mono" if flags & 8 else ("serif" if flags & 4 else "sans")
        code = _GENERIC[family][(1 if bold else 0) + (2 if italic else 0)]
        font = _builtin(code)
        if ok(font) and covers(font, text):
            return Resolved(font, "fallback", font.name)

        # 6. anything that has the characters
        for name in _LAST_RESORT:
            for font, label, _ in SOURCE.candidates(name):
                if ok(font) and covers(font, text):
                    return Resolved(font, "fallback", label)
        font = _builtin("cjk")
        if ok(font) and covers(font, text):
            return Resolved(font, "fallback", font.name)

        missing = sorted({ch for ch in text if not ch.isspace() and not font.has_glyph(ord(ch))})
        raise LookupError("No available font has the character(s): " + " ".join(missing[:10]))

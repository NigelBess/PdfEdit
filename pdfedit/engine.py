"""Text editing engine.

A PDF page has no "text boxes": text is a stream of glyph-drawing commands. To change a
piece of text we (1) delete exactly the glyphs of that piece from the page's content,
leaving images, vector graphics and all other text untouched, and (2) draw the new text
on the same baseline, in the same font, size and colour.

Only the characters that actually changed are typeset afresh. Untouched characters of the
same run are redrawn with the very same glyphs at the very same positions.
"""
import hashlib
import math
import re
import statistics

import fitz

from .fonts import FontResolver, strip_subset

TEXT_FLAGS = fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP
_SPACES = " " + chr(0xA0) + chr(9)
_LIGATURES = {"ffi": chr(0xFB03), "ffl": chr(0xFB04), "ff": chr(0xFB00),
              "fi": chr(0xFB01), "fl": chr(0xFB02)}
MAX_UNDO = 25


class EditError(Exception):
    """An edit that cannot be carried out; the message is shown to the user."""


class _FontProblem(Exception):
    """A chosen font turned out to be unusable; pick another one and retry."""

    def __init__(self, font, permanent=False):
        super().__init__("font unusable")
        self.font, self.permanent = font, permanent


# ------------------------------------------------------------------ reading the page

def _plain(c):
    return {chr(0xAD): "-", chr(0xA0): " "}.get(c, c) if c >= " " else " "


class Char:
    __slots__ = ("c", "ox", "oy", "bbox", "gid")

    def __init__(self, c, origin, bbox, gid):
        # A soft hyphen is drawn as a hyphen but would be invisible in an edit box; a
        # no-break space or a stray control character is just a space as far as editing goes.
        self.c = _plain(c)
        self.ox, self.oy, self.bbox = origin[0], origin[1], bbox
        # Glyph number in the span's own font; 0 if unknown; None if no glyph of its own
        # is drawn here (the later letters of a ligature, or an invented space).
        self.gid = gid


class Span:
    """A run of text in one font, as found on the page."""

    def __init__(self, idx, line_key, raw, direction, hidden_origins, gids):
        self.id = idx
        self.line = line_key
        rc = raw["chars"]

        def invented(i):
            return bool(rc[i].get("synthetic")) and rc[i]["c"] in _SPACES

        def real_space(i):
            return 0 <= i < len(rc) and rc[i]["c"] in _SPACES and not rc[i].get("synthetic")

        # Extraction invents a space wherever it sees a wide gap. Next to a real space
        # (justified text) that would show up as a double space, so drop the invented one.
        keep = [c for i, c in enumerate(rc)
                if not (invented(i) and (real_space(i - 1) or real_space(i + 1)))]
        self.chars = [
            Char(c["c"], c["origin"], c["bbox"],
                 None if c.get("synthetic") else gids.get(_key(c["origin"])))
            for c in keep]
        # without a trace of the page's glyphs, nothing can be said about any of them
        if all(c.gid is None for c in self.chars):
            for c in self.chars:
                c.gid = 0
        self.text = "".join(c.c for c in self.chars)
        self.font = raw["font"]
        self.size = raw["size"]
        self.flags = raw["flags"]
        self.color = raw["color"]
        self.alpha = raw.get("alpha", 255)
        self.bbox = tuple(raw["bbox"])
        n = math.hypot(*direction) or 1.0
        self.dir = (direction[0] / n, direction[1] / n)
        self.hidden = _key(raw["chars"][0]["origin"]) in hidden_origins

    @property
    def horizontal(self):
        return abs(self.dir[0] - 1) < 1e-3 and abs(self.dir[1]) < 1e-3

    @property
    def blank(self):
        return not self.text.strip(_SPACES)

    def along(self, x, y):
        """Distance of point (x, y) from the span start, measured along the baseline."""
        c = self.chars[0]
        return (x - c.ox) * self.dir[0] + (y - c.oy) * self.dir[1]

    def end(self):
        """Distance from the span start to the end of its last character."""
        last = self.chars[-1]
        if self.horizontal:
            return last.bbox[2] - self.chars[0].ox
        # axis-aligned bbox of a rotated glyph: project its far corner
        corners = [(last.bbox[0], last.bbox[1]), (last.bbox[2], last.bbox[1]),
                   (last.bbox[0], last.bbox[3]), (last.bbox[2], last.bbox[3])]
        return max(self.along(x, y) for x, y in corners)

    def glyphs(self):
        """(text, glyph number, advance) of each glyph, used to recognise which font
        program drew this span. The advance is None where it cannot be measured."""
        units = _units(self)
        return [(u[0], u[4], units[k + 1][1] - u[1] if k + 1 < len(units) else None)
                for k, u in enumerate(units) if u[4] and u[0] not in _SPACES]

    def to_json(self, rotation_matrix):
        # bbox is reported as displayed, i.e. with the page's rotation applied
        box = (fitz.Rect(self.bbox) * rotation_matrix).normalize()
        return {
            "id": self.id, "text": self.text, "bbox": [round(v, 2) for v in box],
            "font": strip_subset(self.font), "size": round(self.size, 2), "flags": self.flags,
            "color": "#%06x" % self.color, "hidden": self.hidden,
        }


def _key(origin):
    return round(origin[0], 2), round(origin[1], 2)


def _trace(page):
    """Low-level view of the page's text: which glyph sits at each position, and which
    characters are drawn invisibly (e.g. the OCR layer of a scanned page)."""
    hidden, gids = set(), {}
    try:
        for s in page.get_texttrace():
            invisible = s.get("type") == 3 or s.get("opacity", 1) == 0
            for ch in s["chars"]:
                k = _key(ch[2])
                gids[k] = max(ch[1], 0)
                if invisible:
                    hidden.add(k)
    except Exception:
        pass
    return hidden, gids


def extract_spans(page):
    hidden, gids = _trace(page)
    raw = page.get_text("rawdict", flags=TEXT_FLAGS)
    spans = []
    for bi, block in enumerate(raw["blocks"]):
        if block["type"] != 0:
            continue
        for li, line in enumerate(block["lines"]):
            for s in line["spans"]:
                if s["chars"]:
                    spans.append(Span(len(spans), (bi, li), s, line["dir"], hidden, gids))
    return spans


# ------------------------------------------------------------------ layout
# A "piece" is (x, text, glyph, width): text to draw at distance x along the baseline.
# For untouched original text, glyph is its original glyph number and width the room it
# took up; for newly typed text they are 0 and None.

def _units(span):
    """Split a span into drawing units: (text, x, first_char_index, end_char_index, glyph).

    Usually one unit per character. A ligature is the exception: one "fi" glyph is
    extracted as "f" plus an "i" that has no glyph of its own; those form one unit.
    """
    cs = span.chars
    xs = [span.along(c.ox, c.oy) for c in cs] + [span.end()]
    units, i = [], 0
    while i < len(cs):
        j = i + 1
        if cs[i].c not in _SPACES:
            while j < len(cs) and cs[j].c not in _SPACES and (
                    cs[j].gid is None or abs(xs[j + 1] - xs[j]) < 1e-3):
                j += 1
        units.append(("".join(c.c for c in cs[i:j]), xs[i], i, j, cs[i].gid or 0))
        i = j
    return units


def _spacing(span, font, exact, advance):
    """Recover the letter-spacing and word-spacing the original text was set with."""
    size = span.size
    natural_space = advance(" ") if font.has_glyph(32) else size * 0.25
    if not exact or len(span.chars) < 2:
        return 0.0, natural_space
    xs = [span.along(c.ox, c.oy) for c in span.chars]
    extra, spaces = [], []
    for i in range(len(span.chars) - 1):
        ch, adv = span.chars[i].c, xs[i + 1] - xs[i]
        if ch in _SPACES:
            if adv > 0:
                spaces.append(adv)
        elif font.has_glyph(ord(ch)):
            extra.append(adv - advance(ch))
    track = statistics.median(extra) if len(extra) >= 2 else 0.0
    if abs(track) < 0.005 * size or abs(track) > 0.5 * size:
        track = 0.0
    space = statistics.median(spaces) if spaces else natural_space + track
    if not (0.05 * size < space < 2.0 * size):
        space = natural_space + track
    return track, space


def _common(old, new):
    """Lengths of the common prefix and (non-overlapping) common suffix of two strings."""
    limit = min(len(old), len(new))
    p = 0
    while p < limit and old[p] == new[p]:
        p += 1
    q = 0
    while q < limit - p and old[-1 - q] == new[-1 - q]:
        q += 1
    return p, q


def _layout_same(span):
    """Unchanged text: every glyph at its original position."""
    units = _units(span) + [("", span.end(), 0, 0, 0)]
    return [(u[1], u[0], u[4], units[k + 1][1] - u[1]) for k, u in enumerate(units[:-1])]


def _layout_edit(span, new_text, font, exact, advance):
    """Lay out edited text. Returns (pieces, new_width).

    Characters before the change stay exactly where they were, and characters after it
    keep their spacing and simply slide along, so kerning, justification and ligatures of
    the untouched text are preserved.
    """
    old = span.text
    units = _units(span)
    p, q = _common(old, new_text)
    prefix = [u for u in units if u[3] <= p]
    suffix = [u for u in units if u[2] >= len(old) - q]
    p = prefix[-1][3] if prefix else 0
    q = len(old) - suffix[0][2] if suffix else 0

    track, space = _spacing(span, font, exact, advance)
    ends = [u[1] for u in units[1:]] + [span.end()]      # where each unit stops
    width_of = {u[2]: ends[k] - u[1] for k, u in enumerate(units)}
    pieces = [(x, text, gid, width_of[i]) for text, x, i, _, gid in prefix]
    x = units[len(prefix)][1] if len(prefix) < len(units) else span.end()
    middle = new_text[p:len(new_text) - q]
    for ch in middle:
        pieces.append((x, ch, 0, None))
        if ch in _SPACES or (ch.isspace() and not font.has_glyph(ord(ch))):
            x += space
        else:
            x += advance(ch) + track
    if suffix:
        offset = x - suffix[0][1]
        pieces += [(ux + offset, text, gid, width_of[i]) for text, ux, i, _, gid in suffix]
        width = span.end() + offset
    else:
        width = x - (track if middle and middle[-1] not in _SPACES else 0.0)
    return pieces, width


def _choose_glyphs(pieces, res, advance):
    """Turn pieces into [(x, glyph number, text)].

    An x of None means "continue right after the previous glyph". Raises _FontProblem
    if the font cannot draw something.
    """
    font, out, slip = res.font, [], 0.0
    for x, text, gid, width in pieces:
        x += slip
        if gid and res.same_glyphs:
            out.append((x, gid, text))      # the document's own glyph, reused as is
            continue
        if len(text) > 1 and text in _LIGATURES and font.has_glyph(ord(_LIGATURES[text])):
            text = _LIGATURES[text]
        elif len(text) > 1 and width is not None:
            # A ligature this font cannot reproduce: spell it out, and let the rest of
            # the run give way by however much wider the separate letters are.
            slip += sum(advance(ch) for ch in text) - width
        placed = False
        for ch in text:
            g = font.has_glyph(ord(" " if ch in _SPACES else ch))
            if not g:
                if ch.isspace() or ch in _SPACES:
                    continue                # a gap: nothing to draw
                raise _FontProblem(font)
            out.append((None if placed else x, g, ch))
            placed = True
    return out


# ------------------------------------------------------------------ writing the page

def _deref(doc, obj, key):
    kind, val = doc.xref_get_key(obj, key)
    if kind == "xref":
        target = int(val.split()[0])
        return kind, doc.xref_object(target, compressed=True), target
    return kind, val, None


def _cid_widths(doc, xref):
    """Glyph widths ({glyph: width}, default), in 1/1000 em, of an embedded CID font."""
    _, val, _ = _deref(doc, xref, "DescendantFonts")
    match = re.search(r"(\d+) 0 R", val)
    if not match:
        raise ValueError("not a CID font")
    desc = int(match.group(1))
    kind, val, _ = _deref(doc, desc, "DW")
    default = float(val) if kind in ("int", "float", "real") else 1000.0
    widths = {}
    kind, val, _ = _deref(doc, desc, "W")
    if kind != "null":
        tok = re.findall(r"\[|\]|-?\d+\.?\d*", val)[1:-1]
        i = 0
        while i < len(tok):
            first = int(tok[i])
            if tok[i + 1] == "[":
                i += 2
                while tok[i] != "]":
                    widths[first] = float(tok[i])
                    first += 1
                    i += 1
                i += 1
            else:
                for gid in range(first, int(tok[i + 1]) + 1):
                    widths[gid] = float(tok[i + 2])
                i += 3
    return widths, default


def _embed(page, font, cache):
    """Make font available on the page. Returns (resource name, xref, widths, default)."""
    try:
        buf = font.buffer
        name = "PE" + hashlib.md5(buf).hexdigest()[:12]
        # A file this tool saved before carries cut-down copies of the fonts under the
        # same names. Those lack most glyphs, so they must not be picked up again.
        doc = page.parent
        present = {entry[4]: entry[0] for entry in page.get_fonts()}
        while name in present:
            key = ("whole", present[name])
            if key not in cache:
                try:
                    cache[key] = doc.extract_font(present[name])[3] == buf
                except Exception:
                    cache[key] = False
            if cache[key]:
                break
            name += "x"
        xref = page.insert_font(fontname=name, fontbuffer=buf)
        if xref not in cache:
            cache[xref] = _cid_widths(page.parent, xref)
    except Exception:
        raise _FontProblem(font, permanent=True)
    return (name, xref) + cache[xref]


def _advance_fn(font, embedded, size):
    """How far a viewer moves on after drawing a character, per the embedded font's own
    width table. Laying text out with these makes what we write and what is read back
    agree exactly."""
    _, _, widths, default = embedded
    return lambda ch: widths.get(font.has_glyph(ord(ch)), default) / 1000 * size


def _teach_unicode(doc, font_xref, mapping):
    """Record what text the given glyphs stand for, so the result stays searchable and
    copyable even for glyphs the font itself does not label (e.g. unnamed ligatures)."""
    lines = []
    kind, _, stream = _deref(doc, font_xref, "ToUnicode")
    data = doc.xref_stream(stream).decode("latin-1") if kind == "xref" else ""
    for gid, text in sorted(mapping.items()):
        code = "<%04X>" % gid
        if code + " <" not in data:
            lines.append("%s <%s>" % (code, text.encode("utf-16-be").hex().upper()))
    if not lines:
        return
    nl = chr(10)
    blocks = "".join("%d beginbfchar%s%s%sendbfchar%s" % (
        len(lines[i:i + 100]), nl, nl.join(lines[i:i + 100]), nl, nl)
        for i in range(0, len(lines), 100))
    if "endcmap" in data:
        data = data.replace("endcmap", blocks + "endcmap", 1)
    else:
        data = nl.join([
            "/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
            "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
            "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange",
            blocks + "endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end", ""])
        stream = doc.get_new_xref()
        doc.update_object(stream, "<<>>")
        doc.xref_set_key(font_xref, "ToUnicode", "%d 0 R" % stream)
    doc.update_stream(stream, data.encode("latin-1"))


def _num(v):
    text = ("%.4f" % v).rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _operators(page, span, glyphs, shift, font, embedded):
    """PDF operators drawing the chosen glyphs along the span's baseline.

    The text is written as one text object whose glyph positions are set explicitly, to
    a ten-thousandth of the font size, so nothing depends on how a viewer rounds widths.
    """
    name, _, widths, default = embedded
    size = span.size
    items, pen, first = [], None, None       # pen: where a viewer draws the next glyph
    for x, gid, _ in glyphs:
        if x is None:
            x = pen
        if first is None:
            first = pen = x
        adjust = (pen - x) / size * 1000
        if abs(adjust) >= 0.05:
            items.append(_num(adjust))
            pen = x
        if items and items[-1].startswith("<"):
            items[-1] = items[-1][:-1] + "%04X>" % gid
        else:
            items.append("<%04X>" % gid)
        pen += widths.get(gid, default) / 1000 * size
    if not items:
        return ""

    ux, uy = span.dir
    start = fitz.Point(span.chars[0].ox + (first + shift) * ux,
                       span.chars[0].oy + (first + shift) * uy) * ~page.transformation_matrix
    r, g, b = (span.color >> 16) & 255, (span.color >> 8) & 255, span.color & 255
    if r == g == b:                           # keep grey/black text in DeviceGray
        color = "%s g" % _num(r / 255)
    else:
        color = "%s %s %s rg" % (_num(r / 255), _num(g / 255), _num(b / 255))
    ops = ["q"]
    if span.alpha < 255:
        try:
            ops.append("/%s gs" % page._set_opacity(CA=span.alpha / 255, ca=span.alpha / 255))
        except Exception:
            pass
    ops += ["BT", color, "/%s %s Tf" % (name, _num(size))]
    if span.hidden:
        ops.append("3 Tr")
    # baseline direction (ux, uy) is in top-left-origin space; PDF space has y pointing up
    ops.append("%s %s %s %s %s %s Tm" % (_num(ux), _num(-uy), _num(uy), _num(ux),
                                         _num(start.x), _num(start.y)))
    ops += ["[%s] TJ" % "".join(items), "ET", "Q", ""]
    return chr(10).join(ops)


def _append_content(page, text):
    """Add operators to the end of the page's content, on top of what is there."""
    doc = page.parent
    if not page.is_wrapped:
        page.wrap_contents()                  # isolate from any state the page leaves behind
    last = page.get_contents()[-1]
    doc.update_stream(last, doc.xref_stream(last) + (chr(10) + text).encode("ascii"))


def _erase(page, spans):
    """Remove the glyphs of the given spans from the page; nothing else is touched."""
    targets = set()
    for sp in spans:
        for ch in sp.chars:
            x0, y0, x1, y1 = ch.bbox
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            h = max(0.2, min(x1 - x0, y1 - y0, sp.size) * 0.2)
            page.add_redact_annot(fitz.Rect(cx - h, cy - h, cx + h, cy + h), fill=False)
            if ch.c not in _SPACES:
                targets.add((ch.c,) + _key((ch.ox, ch.oy)))
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                          graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                          text=fitz.PDF_REDACT_TEXT_REMOVE)
    for sp in extract_spans(page):
        for ch in sp.chars:
            if (ch.c,) + _key((ch.ox, ch.oy)) in targets:
                raise EditError("This text could not be removed from the page (it is probably "
                                "stored inside a shared form object or drawn as vector shapes).")


# ------------------------------------------------------------------ editing

def _followers(spans, span):
    """Spans that continue the same line right after span (e.g. a bold word, then the rest)."""
    out, prev = [], span
    line = [s for s in spans if s.line == span.line and s.dir == span.dir]
    line.sort(key=lambda s: span.along(s.chars[0].ox, s.chars[0].oy))
    for s in line[line.index(span) + 1:]:
        gap = span.along(s.chars[0].ox, s.chars[0].oy) - \
              (span.along(prev.chars[0].ox, prev.chars[0].oy) + prev.end())
        if not (-0.5 * s.size < gap < 0.75 * max(s.size, prev.size)):
            break
        out.append(s)
        prev = s
    return out


def _plan(page, resolver, spans, span, new_text, anchor, avoid):
    """Decide what to erase and draw. Returns a list of jobs, the edited span first."""
    p, q = _common(span.text, new_text)
    # characters the font must be able to produce from scratch (with a margin, since the
    # changed region is widened to whole ligatures)
    fresh = new_text[max(0, p - 3):len(new_text) - max(0, q - 3)]
    res = resolver.resolve(page, span.font, span.flags, new_text, fresh, span.glyphs(),
                           span.size, avoid)
    emb = _embed(page, res.font, resolver.pdf_widths)
    advance = _advance_fn(res.font, emb, span.size)
    pieces, new_width = _layout_edit(span, new_text, res.font, res.exact, advance)
    delta = new_width - span.end()
    shift = {"left": 0.0, "center": -delta / 2, "right": -delta}.get(anchor, 0.0)
    jobs = [(span, _choose_glyphs(pieces, res, advance), shift, res, emb)]
    if anchor == "left" and abs(delta) > 0.001:
        for f in _followers(spans, span):
            if f.blank:
                continue
            fres = resolver.resolve(page, f.font, f.flags, f.text, "", f.glyphs(), f.size, avoid)
            femb = _embed(page, fres.font, resolver.pdf_widths)
            glyphs = _choose_glyphs(_layout_same(f), fres, _advance_fn(fres.font, femb, f.size))
            jobs.append((f, glyphs, delta, fres, femb))
    return jobs


def apply_edit(doc, resolver, pno, span_id, new_text, anchor="left", expect=None):
    """Replace the text of one span. Mutates doc; caller is responsible for undo snapshots.

    Returns a dict describing which font was used.
    """
    page = doc[pno]
    spans = extract_spans(page)
    if not (0 <= span_id < len(spans)):
        raise EditError("That text no longer exists on the page; reload and try again.")
    span = spans[span_id]
    if expect is not None and span.text != expect:
        raise EditError("The page changed since it was loaded; reload and try again.")
    new_text = "".join(ch if ch >= " " else " " for ch in new_text.replace("\r", ""))
    if new_text == span.text:
        return {"changed": False}

    rotation = page.rotation
    if rotation:
        page.set_rotation(0)    # extracted positions are in unrotated page coordinates
    try:
        avoid = set()
        for _ in range(6):
            try:
                jobs = _plan(page, resolver, spans, span, new_text, anchor, avoid)
                break
            except _FontProblem as e:
                (resolver.unusable if e.permanent else avoid).add(id(e.font))
            except LookupError as e:
                raise EditError(str(e))
        else:
            raise EditError("No usable font was found for this text.")

        _erase(page, [j[0] for j in jobs])
        try:
            # erasing tidies the page and drops fonts it no longer uses: attach them again
            jobs = [j[:4] + (_embed(page, j[3].font, resolver.pdf_widths),) for j in jobs]
            _append_content(page, "".join(
                _operators(page, sp, glyphs, shift, res.font, emb)
                for sp, glyphs, shift, res, emb in jobs))
            for sp, glyphs, shift, res, emb in jobs:
                # glyphs whose meaning the font's own tables may not record
                own = getattr(res.font, "raw", res.font)
                odd = {g: t for _, g, t in glyphs if len(t) > 1 or own.has_glyph(ord(t)) != g}
                if odd:
                    _teach_unicode(doc, emb[1], odd)
        except Exception as e:
            raise EditError("Could not write the new text (%s)." % e)
    finally:
        if rotation:
            page.set_rotation(rotation)

    res = jobs[0][3]
    return {
        "changed": True, "font": res.label, "fontSource": res.kind,
        "substituted": [{"wanted": strip_subset(j[0].font), "used": j[3].label}
                        for j in jobs if j[3].kind == "fallback"],
        "standins": [{"wanted": strip_subset(j[0].font), "used": j[3].label}
                     for j in jobs if j[3].kind == "standin"],
        "moved": len(jobs) - 1,
    }


# ------------------------------------------------------------------ document

class Document:
    """An open PDF with undo history."""

    def __init__(self, data, name, password=None):
        self.name = name
        self.password = password
        self.undo_stack = []
        self.rev = 0
        self.dirty = False
        self._original = data
        self._lines = (None, {})    # (rev, {page: [(text, [char boxes])]}) for searching
        self._open(data)

    def _open(self, data):
        doc = fitz.open(stream=data, filetype="pdf")
        if doc.needs_pass and not (self.password and doc.authenticate(self.password)):
            raise PermissionError("password required")
        self.doc = doc
        self.resolver = FontResolver(doc)

    def _snapshot(self):
        self.undo_stack.append(self.doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP))
        del self.undo_stack[:-MAX_UNDO]

    def _restore(self, data):
        self.doc.close()
        self._open(data)

    @property
    def page_count(self):
        return self.doc.page_count

    def page_sizes(self):
        return [[round(p.rect.width, 2), round(p.rect.height, 2)] for p in self.doc]

    def spans(self, pno):
        return [s for s in extract_spans(self.doc[pno]) if not s.blank]

    def spans_json(self, pno):
        m = self.doc[pno].rotation_matrix
        return [s.to_json(m) for s in self.spans(pno)]

    def _page_lines(self, pno):
        """Each line of a page as (text, [box of each character]), cached until an edit."""
        if self._lines[0] != self.rev:
            self._lines = (self.rev, {})
        cache = self._lines[1]
        if pno not in cache:
            lines = []
            raw = self.doc[pno].get_text("rawdict", flags=TEXT_FLAGS)
            for block in raw["blocks"]:
                for line in block.get("lines", []):
                    chars = [c for s in line["spans"] for c in s["chars"]]
                    lines.append(("".join(_plain(c["c"]) for c in chars),
                                  [c["bbox"] for c in chars]))
            cache[pno] = lines
        return cache[pno]

    def search(self, query, match_case=False, limit=5000):
        """Find query on every page. A match may run across font changes within a line,
        but not across lines. Returns ([{"page", "rect"}], truncated) with rects as
        displayed (page rotation applied)."""
        hits = []
        if not query:
            return hits, False
        needle = query if match_case else query.lower()
        for pno in range(self.doc.page_count):
            matrix = self.doc[pno].rotation_matrix
            for text, boxes in self._page_lines(pno):
                hay = text if match_case else text.lower()
                if len(hay) != len(text):       # rare: lower-casing changed the length
                    hay = text
                at = hay.find(needle)
                while at >= 0:
                    box = fitz.Rect()
                    for b in boxes[at:at + len(needle)]:
                        box |= fitz.Rect(b)
                    box = (box * matrix).normalize()
                    hits.append({"page": pno, "rect": [round(v, 2) for v in box]})
                    if len(hits) >= limit:
                        return hits, True
                    at = hay.find(needle, at + len(needle))
        return hits, False

    def render(self, pno, zoom):
        return self.doc[pno].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("png")

    def edit(self, pno, span_id, text, anchor="left", expect=None):
        self._snapshot()
        try:
            info = apply_edit(self.doc, self.resolver, pno, span_id, text, anchor, expect)
        except Exception:
            self._restore(self.undo_stack.pop())
            raise
        if info["changed"]:
            self.rev += 1
            self.dirty = True
        else:
            self.undo_stack.pop()
        return info

    def replace_all(self, find, repl, match_case=True):
        """Replace every occurrence of find (within a single run of text). Returns a summary."""
        if not find:
            raise EditError("Nothing to search for.")
        pattern = re.compile(re.escape(find), 0 if match_case else re.IGNORECASE)

        def sub(text):
            return pattern.sub(lambda m: repl, text)

        self._snapshot()
        count, pages, substituted, standins = 0, set(), {}, {}
        try:
            for pno in range(self.doc.page_count):
                done = set()
                while True:
                    target = None
                    for sp in extract_spans(self.doc[pno]):
                        k = _key((sp.chars[0].ox, sp.chars[0].oy))
                        if k not in done and pattern.search(sp.text) and sub(sp.text) != sp.text:
                            target = sp
                            done.add(k)
                            break
                    if target is None:
                        break
                    info = apply_edit(self.doc, self.resolver, pno, target.id, sub(target.text))
                    count += len(pattern.findall(target.text))
                    pages.add(pno)
                    for s in info.get("substituted", []):
                        substituted[s["wanted"]] = s["used"]
                    for s in info.get("standins", []):
                        standins[s["wanted"]] = s["used"]
        except Exception:
            self._restore(self.undo_stack.pop())
            raise
        if count:
            self.rev += 1
            self.dirty = True
        else:
            self.undo_stack.pop()
        return {"count": count, "pages": sorted(p + 1 for p in pages),
                "substituted": [{"wanted": k, "used": v} for k, v in substituted.items()],
                "standins": [{"wanted": k, "used": v} for k, v in standins.items()]}

    def undo(self):
        if not self.undo_stack:
            return False
        self._restore(self.undo_stack.pop())
        self.rev += 1
        self.dirty = bool(self.undo_stack)
        return True

    def save_bytes(self):
        """The PDF as it should be written to disk."""
        if not self.dirty:
            return self._original
        # Work on a copy, and drop the duplicates left behind by edits. Fonts added by
        # edits stay whole: cutting them down to the letters in use would leave the saved
        # file unable to take further edits in the same font.
        out = fitz.open(stream=self.doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP), filetype="pdf")
        if out.needs_pass:
            out.authenticate(self.password)
        data = out.tobytes(garbage=4, deflate=True, encryption=fitz.PDF_ENCRYPT_KEEP)
        out.close()
        return data

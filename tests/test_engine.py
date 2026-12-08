"""Regression tests for the edit engine. Run: python tests/test_engine.py  (or pytest)."""
import os
import sys

import fitz

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from pdfedit.engine import Document, EditError  # noqa: E402

SAMPLES = os.path.join(ROOT, "tests", "samples")


def load(name):
    with open(os.path.join(SAMPLES, name), "rb") as f:
        return Document(f.read(), name)


def span(doc, pno, needle):
    return next(s for s in doc.spans(pno) if needle in s.text)


def changed_rows(a, b):
    """Rows of the rendered page that differ between two pixmaps."""
    stride, sa, sb = a.stride, a.samples, b.samples      # .samples copies; fetch once
    return [y for y in range(a.height)
            if sa[y * stride:(y + 1) * stride] != sb[y * stride:(y + 1) * stride]]


def test_edit_only_touches_its_own_line():
    d = load("edge.pdf")
    before = d.doc[0].get_pixmap(dpi=144)
    s = span(d, 0, "Acme")
    info = d.edit(0, s.id, "Globex Widgets Ltd", expect=s.text)
    assert info["changed"] and not info["substituted"] and info["moved"] == 1
    after = d.doc[0].get_pixmap(dpi=144)
    rows = changed_rows(before, after)
    assert rows, "nothing changed"
    lo, hi = (s.bbox[1] - 2) * 2, (s.bbox[3] + 2) * 2
    assert lo <= min(rows) and max(rows) <= hi, (min(rows), max(rows), lo, hi)
    texts = [x.text.strip() for x in d.spans(0)]
    assert "Globex Widgets Ltd" in texts
    assert ", 500 Main Street, Springfield." in texts          # follower moved, text intact
    assert "This agreement is made between the parties on the first day of" in texts


def test_font_size_colour_and_position_kept():
    d = load("edge.pdf")
    s = span(d, 0, "$1,250.00")
    d.edit(0, s.id, "$9,876.54")
    n = span(d, 0, "$9,876.54")
    assert n.font == s.font and abs(n.size - s.size) < 0.01 and n.color == s.color == 0xCC0000
    assert abs(n.chars[0].ox - s.chars[0].ox) < 0.05 and abs(n.chars[0].oy - s.chars[0].oy) < 0.05
    assert abs(n.bbox[2] - s.bbox[2]) < 0.1      # same digits' widths -> same extent


def test_same_text_is_a_no_op_and_roundtrip_is_pixel_identical():
    d = load("edge.pdf")
    before = d.doc[0].get_pixmap(dpi=144)
    s = span(d, 0, "March and")
    assert d.edit(0, s.id, s.text) == {"changed": False} and not d.dirty
    # change and change back: justified spacing, letter spacing and ligatures must survive
    for needle in ("March and", "TRACKED", "Springfield"):
        s = span(d, 0, needle)
        d.edit(0, s.id, s.text + "X")
        t = span(d, 0, needle)
        assert t.text == s.text + "X"
        d.edit(0, t.id, s.text)
    after = d.doc[0].get_pixmap(dpi=144)
    assert not changed_rows(before, after)


def test_rotated_pages_rotated_text_and_hidden_text():
    d = load("rotations.pdf")
    for pno in range(d.page_count):
        for needle, new in (("Helvetica", "Edited Helvetica line!"), ("Times", "Times italic, still blue"),
                            ("Vertical", "Vertical (edited)"), ("shape", "On the shape"),
                            ("Hidden", "Hidden changed")):
            s = span(d, pno, needle)
            d.edit(pno, s.id, new, expect=s.text)
            n = span(d, pno, new)
            assert n.text == new and n.dir == s.dir and n.hidden == s.hidden, (pno, needle)
            assert abs(n.chars[0].ox - s.chars[0].ox) < 0.05 and abs(n.chars[0].oy - s.chars[0].oy) < 0.05
        assert d.doc[pno].rotation == pno * 90
        assert len(d.doc[pno].get_drawings()) == 1          # the rectangle is still there


def test_undo_restores_everything():
    d = load("edge.pdf")
    before = d.doc[0].get_pixmap(dpi=100)
    for needle in ("Invoice", "Widget", "gradient"):
        s = span(d, 0, needle)
        d.edit(0, s.id, "changed " + needle)
    while d.undo():
        pass
    assert d.doc[0].get_pixmap(dpi=100).samples == before.samples and not d.dirty


def test_replace_all_and_save():
    d = load("rotations.pdf")
    info = d.replace_all("standard", "Regular", match_case=False)
    assert info["count"] == 4 and info["pages"] == [1, 2, 3, 4]
    assert d.replace_all("no such text", "x")["count"] == 0
    saved = fitz.open(stream=d.save_bytes(), filetype="pdf")
    assert all("Regular Helvetica line" in p.get_text() for p in saved)

    d = load("edge.pdf")
    s = span(d, 0, "Invoice")
    d.edit(0, s.id, "Invoice #99871-ZQ")                    # needs glyphs the subset lacks
    saved = fitz.open(stream=d.save_bytes(), filetype="pdf")
    # the font added for the edit is kept whole, so the saved file can be edited again
    whole = [f for f in saved[0].get_fonts() if f[4].startswith("PE")]
    assert whole and all(fitz.Font(fontbuffer=saved.extract_font(f[0])[3]).has_glyph(ord("w"))
                         for f in whole)


def test_editing_a_file_this_tool_saved_before():
    # Files saved by older versions carry cut-down fonts, and other tools cut fonts down
    # too. New letters must never be drawn with glyphs a font no longer has.
    d = load("edge.pdf")
    d.edit(0, span(d, 0, "Invoice").id, "Invoice #99871-ZQ")
    again = Document(d.save_bytes(), "again.pdf")
    text = "Wavy Kumquat 4455 Mixed"
    again.edit(0, span(again, 0, "Invoice").id, text)
    final = fitz.open(stream=again.save_bytes(), filetype="pdf")
    page = final[0]
    assert text in page.get_text().replace(chr(160), " ")
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            for sp in line["spans"]:
                if "".join(c["c"] for c in sp["chars"]).replace(chr(160), " ") != text:
                    continue
                for c in sp["chars"]:
                    if c["c"].strip():
                        pix = page.get_pixmap(dpi=150, clip=fitz.Rect(c["bbox"]), colorspace=fitz.csGRAY)
                        assert min(pix.samples) < 128, "blank glyph for %r" % c["c"]
                return
    raise AssertionError("edited span not found")


def test_stale_edit_is_rejected_and_document_untouched():
    d = load("edge.pdf")
    s = span(d, 0, "Widget")
    try:
        d.edit(0, s.id, "x", expect="something else")
    except EditError:
        pass
    else:
        raise AssertionError("expected EditError")
    assert not d.dirty and not d.undo_stack


def test_search_finds_every_match_and_follows_edits():
    d = load("edge.pdf")
    hits, truncated = d.search("the")
    assert len(hits) == 3 and not truncated
    assert len(d.search("The")[0]) == 3 and len(d.search("The", match_case=True)[0]) == 0
    assert len(d.search("Corporation, 500")[0]) == 1          # runs across a font change
    assert d.search("")[0] == [] and d.search("no such text")[0] == []
    s = span(d, 0, "Widget")
    x0, y0, x1, y1 = d.search("Widget")[0][0]["rect"]
    assert abs(x0 - s.bbox[0]) < 0.5 and abs(x1 - s.bbox[2]) < 0.5 and y0 < y1
    d.edit(0, s.id, "the widget")
    assert len(d.search("the")[0]) == 4                       # results track edits
    d.undo()
    assert len(d.search("the")[0]) == 3
    r = load("rotations.pdf")
    hits = r.search("vertical")[0]
    assert [h["page"] for h in hits] == [0, 1, 2, 3]
    for h, (w, hgt) in zip(hits, r.page_sizes()):             # rects are in displayed space
        assert 0 <= h["rect"][0] < h["rect"][2] <= w and 0 <= h["rect"][1] < h["rect"][3] <= hgt


def test_browser_font_sources():
    """The browser build gets outside fonts on demand: the engine asks for one by key, the
    page fetches it, and the edit is retried. Order: the user's own font, the open
    library, then a free stand-in with identical spacing."""
    from pdfedit import fonts
    from pdfedit.fonts import FontWanted, WebFonts

    stand_in_for_test = fitz.Font("hebo").buffer      # any real font program will do
    saved, web = fonts.SOURCE, WebFonts()
    fonts.SOURCE = web
    try:
        web.set_library({"fonts": {"carlito/Carlito-Bold.ttf": {"names": ["carlitobold"], "display": "Carlito Bold"}}})
        web.set_local([{"postscriptName": "Calibri-Bold", "fullName": "Calibri Bold",
                        "family": "Calibri", "style": "Bold"}])
        d = load("edge.pdf")
        before = d.doc[0].get_pixmap(dpi=80).samples
        s = span(d, 0, "Acme")

        def attempt():
            try:
                return d.edit(0, span(d, 0, "Acme").id, "Initech Holdings LLC")
            except FontWanted as w:
                return w.key

        # characters the PDF already embeds need nothing from outside
        assert d.edit(0, s.id, "Acme Corp")["fontSource"] == "embedded"
        d.undo()
        # new characters: the user's own copy is asked for first...
        assert attempt() == "local:Calibri-Bold"
        assert not d.dirty and d.doc[0].get_pixmap(dpi=80).samples == before   # nothing half-done
        web.add("local:Calibri-Bold", None)               # ...it cannot be had...
        assert attempt() == "lib:carlito/Carlito-Bold.ttf"  # ...so the free stand-in is
        assert web.add("lib:carlito/Carlito-Bold.ttf", stand_in_for_test)
        info = attempt()
        assert info["fontSource"] == "standin" and info["standins"] == [{"wanted": "Calibri-Bold", "used": "Carlito Bold"}]
        assert "Initech Holdings LLC" in [x.text for x in d.spans(0)]
        d.undo()
        # once the user's own font is supplied it wins
        web.loaded.pop("local:Calibri-Bold")
        assert attempt() == "local:Calibri-Bold"
        web.add("local:Calibri-Bold", stand_in_for_test)
        assert attempt()["fontSource"] == "system"
        d.undo()
        # a font file picked by hand is used under the names it carries
        web = fonts.SOURCE = WebFonts()
        added = web.add_file(stand_in_for_test, "x.ttf")
        assert added and next(web.candidates(added[0]))[2] == "system"
        assert web.add_file(b"not a font", "x.ttf") == []
    finally:
        fonts.SOURCE = saved


def test_password_protected():
    src = fitz.open(os.path.join(SAMPLES, "rotations.pdf"))
    data = src.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    try:
        Document(data, "locked.pdf")
    except PermissionError:
        pass
    else:
        raise AssertionError("expected PermissionError")
    d = Document(data, "locked.pdf", "secret")
    s = span(d, 0, "Helvetica")
    d.edit(0, s.id, "Still locked")
    d.undo()
    s = span(d, 0, "Helvetica")
    d.edit(0, s.id, "Still locked")
    out = fitz.open(stream=d.save_bytes(), filetype="pdf")
    assert out.needs_pass and out.authenticate("secret") and "Still locked" in out[0].get_text()


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok   ", name)
            except Exception as e:
                failed += 1
                print("FAIL ", name, "-", type(e).__name__, e)
    sys.exit(1 if failed else 0)

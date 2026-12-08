"""Entry point for the browser build.

The same engine runs inside the browser tab (Python compiled to WebAssembly). The page's
worker script calls call(method, json_arguments, binary_data) and gets back
(json_result, binary_data). Nothing here talks to a network.
"""
import json
import re

from . import fonts
from .engine import Document, EditError
from .fonts import FontWanted

WEB = fonts.WebFonts()
fonts.SOURCE = WEB

_docs = {}
_counter = [0]


def _info(doc_id):
    doc = _docs[doc_id]
    return {"id": doc_id, "name": doc.name, "pages": doc.page_sizes(), "rev": doc.rev,
            "dirty": doc.dirty, "canUndo": bool(doc.undo_stack)}


def _open(a, data):
    try:
        doc = Document(data, a.get("name") or "document.pdf", a.get("password"))
    except PermissionError:
        raise
    except Exception as e:
        raise EditError("Could not open this file as a PDF (%s)." % e)
    _counter[0] += 1
    doc_id = "d%d" % _counter[0]
    _docs[doc_id] = doc
    return _info(doc_id), None


def _close(a, data):
    doc = _docs.pop(a["id"], None)
    if doc:
        doc.doc.close()
    return {"closed": True}, None


def _image(a, data):
    zoom = max(0.2, min(6.0, float(a.get("zoom", 2))))
    return {}, _docs[a["id"]].render(int(a["page"]), zoom)


def _spans(a, data):
    return _docs[a["id"]].spans_json(int(a["page"])), None


def _search(a, data):
    hits, truncated = _docs[a["id"]].search(a.get("q", ""), bool(a.get("matchCase")))
    return {"hits": hits, "truncated": truncated}, None


def _edit(a, data):
    info = _docs[a["id"]].edit(int(a["page"]), int(a["span"]), str(a["text"]),
                               a.get("anchor", "left"), a.get("expect"))
    return dict(info, doc=_info(a["id"])), None


def _replace(a, data):
    info = _docs[a["id"]].replace_all(str(a["find"]), str(a.get("replace", "")),
                                      bool(a.get("matchCase", True)))
    return dict(info, doc=_info(a["id"])), None


def _undo(a, data):
    return {"undone": _docs[a["id"]].undo(), "doc": _info(a["id"])}, None


def _download(a, data):
    doc = _docs[a["id"]]
    base = re.sub(r"\.pdf$", "", doc.name, flags=re.I)
    return {"filename": base + "-edited.pdf"}, doc.save_bytes()


def _set_local_fonts(a, data):
    return {"count": WEB.set_local(a.get("fonts", []))}, None


def _set_library(a, data):
    return {"count": WEB.set_library(a)}, None


def _add_font(a, data):
    return {"usable": WEB.add(a["key"], data)}, None


def _add_font_file(a, data):
    added = WEB.add_file(data, a.get("name") or "font")
    if not added:
        raise EditError("That file is not a font this tool can read (TrueType or OpenType).")
    return {"added": added}, None


_METHODS = {
    "open": _open, "close": _close, "image": _image, "spans": _spans, "search": _search,
    "edit": _edit, "replace": _replace, "undo": _undo, "download": _download,
    "setLocalFonts": _set_local_fonts, "setLibrary": _set_library,
    "addFont": _add_font, "addFontFile": _add_font_file,
}


def call(method, payload, data=None):
    """Run one request. Returns (json text, bytes or None).

    The JSON is {"ok": result}, {"error": message, "status": code}, or
    {"needFont": key}: the caller should fetch that font, pass it to "addFont" and repeat
    the request.
    """
    try:
        args = json.loads(payload) if payload else {}
        if data is not None and not isinstance(data, (bytes, bytearray)):
            data = bytes(data.to_py())          # a JavaScript Uint8Array
        result, out = _METHODS[method](args, data)
        return json.dumps({"ok": result}), out
    except FontWanted as w:
        return json.dumps({"needFont": w.key}), None
    except PermissionError:
        return json.dumps({"error": "password required", "status": 401}), None
    except EditError as e:
        return json.dumps({"error": str(e), "status": 422}), None
    except KeyError as e:
        return json.dumps({"error": "not found: %s" % e, "status": 404}), None
    except Exception as e:          # keep the page alive whatever a strange PDF does
        return json.dumps({"error": "%s: %s" % (type(e).__name__, e), "status": 500}), None

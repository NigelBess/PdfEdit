"""Local web UI: a tiny HTTP server bound to localhost, serving one HTML page and a JSON API."""
import json
import os
import re
import threading
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import Document, EditError

_UI = os.path.join(os.path.dirname(__file__), "ui.html")
_docs = {}
_lock = threading.Lock()  # MuPDF is not thread-safe; one request at a time touches documents


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    # -- helpers
    def _send(self, code, body, ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code, message):
        self._send(code, {"error": message})

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _local_only(self):
        # Refuse requests that reach us under another host name (DNS rebinding) or that
        # another website makes the browser send on its behalf.
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            return False
        return True

    def _route(self, method):
        if not self._local_only():
            return self._error(403, "forbidden")
        url = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(url.query)
        parts = [p for p in url.path.split("/") if p]
        try:
            with _lock:
                self._dispatch(method, parts, query)
        except EditError as e:
            self._error(422, str(e))
        except PermissionError:
            self._error(401, "password required")
        except (KeyError, IndexError, ValueError) as e:
            self._error(404, "not found: %s" % e)
        except Exception as e:  # keep the server alive whatever a strange PDF does
            self._error(500, "%s: %s" % (type(e).__name__, e))

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    # -- routes
    def _dispatch(self, method, parts, query):
        if method == "GET" and not parts:
            with open(_UI, "rb") as f:
                # the same page is also published as a static site; tell it to use this server
                page = f.read().replace(b'PDFEDIT_MODE = "web"', b'PDFEDIT_MODE = "local"')
                return self._send(200, page, "text/html; charset=utf-8")

        if parts[:1] != ["api"]:
            return self._error(404, "not found")

        if method == "POST" and parts[1:] == ["open"]:
            name = urllib.parse.unquote(self.headers.get("X-Filename") or "document.pdf")
            password = self.headers.get("X-Password")
            password = urllib.parse.unquote(password) if password else None
            try:
                doc = Document(self._body(), name, password)
            except PermissionError:
                raise
            except Exception as e:
                return self._error(422, "Could not open this file as a PDF (%s)." % e)
            doc_id = uuid.uuid4().hex[:12]
            _docs[doc_id] = doc
            return self._send(200, self._info(doc_id))

        doc_id = parts[2]
        doc = _docs[doc_id]
        action = parts[3] if len(parts) > 3 else ""

        if method == "GET" and action == "page":
            pno = int(parts[4])
            if parts[5] == "image":
                zoom = max(0.2, min(6.0, float(query.get("zoom", ["2"])[0])))
                return self._send(200, doc.render(pno, zoom), "image/png")
            if parts[5] == "spans":
                return self._send(200, doc.spans_json(pno))
        if method == "GET" and action == "search":
            hits, truncated = doc.search(query.get("q", [""])[0],
                                         query.get("case", ["0"])[0] == "1")
            return self._send(200, {"hits": hits, "truncated": truncated})
        if method == "GET" and action == "download":
            base = re.sub(r"\.pdf$", "", doc.name, flags=re.I)
            fname = urllib.parse.quote(base + "-edited.pdf")
            return self._send(200, doc.save_bytes(), "application/pdf", {
                "Content-Disposition": "attachment; filename*=UTF-8''" + fname})

        if method == "POST":
            data = json.loads(self._body() or b"{}")
            if action == "edit":
                info = doc.edit(int(data["page"]), int(data["span"]), str(data["text"]),
                                data.get("anchor", "left"), data.get("expect"))
                return self._send(200, dict(info, doc=self._info(doc_id)))
            if action == "replace":
                info = doc.replace_all(str(data["find"]), str(data.get("replace", "")),
                                       bool(data.get("matchCase", True)))
                return self._send(200, dict(info, doc=self._info(doc_id)))
            if action == "undo":
                return self._send(200, {"undone": doc.undo(), "doc": self._info(doc_id)})
            if action == "close":
                _docs.pop(doc_id).doc.close()
                return self._send(200, {"closed": True})
        self._error(404, "not found")

    @staticmethod
    def _info(doc_id):
        doc = _docs[doc_id]
        return {"id": doc_id, "name": doc.name, "pages": doc.page_sizes(), "rev": doc.rev,
                "dirty": doc.dirty, "canUndo": bool(doc.undo_stack)}


def serve(port=8765, open_browser=True):
    server = None
    for p in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    if server is None:
        raise SystemExit("No free port found near %d." % port)
    url = "http://127.0.0.1:%d/" % server.server_address[1]
    print("PDF text editor running at %s  (Ctrl+C to stop)" % url)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")

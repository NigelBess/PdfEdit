// Runs the PDF engine inside the browser, off the main thread.
//
// The engine is the same Python code as the desktop tool, executed by Pyodide (Python
// compiled to WebAssembly). Documents are processed here, in the user's own browser tab;
// they are never uploaded anywhere.
"use strict";

// Pyodide release that bundles PyMuPDF. Loaded from a public CDN so that the site itself
// only has to serve a few small files.
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.29.0/full/";
const SOURCES = ["__init__.py", "engine.py", "fonts.py", "webapi.py"];

let api = null;
const status = (state, detail) => postMessage({ status: state, detail: detail || "" });

const ready = (async () => {
  status("loading", "Downloading the PDF engine…");
  importScripts(PYODIDE + "pyodide.js");
  const pyodide = await loadPyodide({ indexURL: PYODIDE });
  await pyodide.loadPackage("pymupdf");
  status("loading", "Starting the PDF engine…");

  pyodide.FS.mkdirTree("/app/pdfedit");
  await Promise.all(SOURCES.map(async name => {
    const r = await fetch("py/pdfedit/" + name, { cache: "no-cache" });
    if (!r.ok) throw new Error("could not load " + name);
    pyodide.FS.writeFile("/app/pdfedit/" + name, new Uint8Array(await r.arrayBuffer()));
  }));
  pyodide.runPython("import sys; sys.path.insert(0, '/app')");
  api = pyodide.pyimport("pdfedit.webapi");

  // The open font library is optional: without it, edits fall back to look-alikes sooner.
  let library = 0;
  try {
    const r = await fetch("fonts/manifest.json", { cache: "no-cache" });
    if (r.ok) library = JSON.parse(invoke("setLibrary", await r.text(), null).json).ok.count;
  } catch (e) { /* no library */ }
  status("ready", String(library));
})();
ready.catch(e => status("failed", String(e && e.message || e)));

function invoke(method, payload, data) {
  const result = api.call(method, payload, data || undefined);
  const [json, bytes] = result.toJs();
  result.destroy();
  return { json, data: bytes || null };
}

onmessage = async ev => {
  const { id, method, payload, data } = ev.data;
  try {
    await ready;
    const out = invoke(method, payload, data ? new Uint8Array(data) : null);
    postMessage({ id, json: out.json, data: out.data }, out.data ? [out.data.buffer] : []);
  } catch (e) {
    postMessage({ id, json: JSON.stringify({ error: "The PDF engine failed: " + (e && e.message || e), status: 500 }), data: null });
  }
};

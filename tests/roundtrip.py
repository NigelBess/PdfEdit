"""Check the engine against any PDFs you have:  python tests/roundtrip.py file.pdf [more.pdf ...]

For a sample of text runs on page 1 of each file, appends a letter and then removes it again,
and reports how many pixels of the page differ afterwards (0 means a perfect round trip).
"""
import collections
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pdfedit.engine import Document, EditError  # noqa: E402


def key(s):
    return round(s.chars[0].ox, 1), round(s.chars[0].oy, 1), s.dir


def main(paths, samples=40):
    for path in paths:
        with open(path, "rb") as f:
            d = Document(f.read(), os.path.basename(path))
        before = d.doc[0].get_pixmap(dpi=110).samples
        spans = [s for s in d.spans(0) if not s.hidden]
        picked = [key(s) for s in spans[::max(1, len(spans) // samples)]]
        sources, problems, t = collections.Counter(), [], time.time()
        for k in picked:
            try:
                s = next(x for x in d.spans(0) if key(x) == k)
                info = d.edit(0, s.id, s.text + "e", expect=s.text)
                sources[info["fontSource"]] += 1
                n = next(x for x in d.spans(0) if key(x) == k)
                if n.text != s.text + "e":
                    problems.append("read back %r, wanted %r" % (n.text, s.text + "e"))
                d.edit(0, n.id, s.text, expect=n.text)
            except (EditError, StopIteration) as e:
                problems.append("%s: %s" % (type(e).__name__, e))
        after = d.doc[0].get_pixmap(dpi=110).samples
        differing = sum(1 for i in range(0, len(before), 3) if before[i:i + 3] != after[i:i + 3])
        print("%s: %d runs on page 1, %d round-tripped %s, %d problems, %d of %d pixels differ, %.1fs" % (
            os.path.basename(path), len(spans), len(picked), dict(sources), len(problems),
            differing, len(before) // 3, time.time() - t))
        for p in problems[:8]:
            print("   ", p)


if __name__ == "__main__":
    main(sys.argv[1:])

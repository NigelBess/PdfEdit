"""Build extra sample PDFs covering rotation, standard fonts and hidden (OCR-style) text."""
import os, fitz
here = os.path.join(os.path.dirname(__file__), "samples")
doc = fitz.open()
for rot in (0, 90, 180, 270):
    p = doc.new_page(width=400, height=300)
    p.insert_text((40, 60), "Standard Helvetica line", fontname="helv", fontsize=14)
    p.insert_text((40, 90), "Times italic in blue", fontname="tiit", fontsize=12, color=(0, 0, 1))
    p.insert_text((300, 250), "Vertical label", fontname="cobo", fontsize=11, rotate=90)
    p.insert_text((40, 130), "Hidden OCR layer", fontname="helv", fontsize=12, render_mode=3)
    p.draw_rect((30, 150, 200, 200), color=(1, 0, 0), fill=(1, 1, 0))
    p.insert_text((40, 180), "Over a shape", fontname="hebo", fontsize=12)
    p.set_rotation(rot)
doc.save(os.path.join(here, "rotations.pdf"))

# -*- coding: utf-8 -*-
"""Process the uploaded WS card-back: remove the surrounding background and
save a clean PNG to assets/cardback.png."""
import os
import sys
import tkinter as tk

SRC = sys.argv[1] if len(sys.argv) > 1 else None
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "cardback.png")

root = tk.Tk()
root.withdraw()
img = tk.PhotoImage(file=SRC)
w, h = img.width(), img.height()
print("size:", w, h)


def parse_color(c):
    if isinstance(c, str):
        s = c.strip()
        if s.startswith("("):
            return tuple(int(p.strip()) for p in s.strip("()").split(","))
        if s.startswith("#") and len(s) == 7:
            return tuple(int(s[i:i + 2], 16) for i in (1, 3, 5))
        if len(s) == 6:
            return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
    if isinstance(c, (tuple, list)):
        return tuple(int(x) for x in c[:3])
    return (0, 0, 0)


def near(c1, c2, tol=28):
    a, b = parse_color(c1), parse_color(c2)
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def lum(c):
    r, g, b = parse_color(c)
    return (r * 299 + g * 587 + b * 114) // 1000


bg = parse_color(img.get(2, 2))
print("corner bg:", bg)


# the card back (incl. its silver chain border) is brighter than the dark
# surround; find the bright-content bounding box along the mid axes
def bright(c):
    return lum(c) > 110


x0 = next((x for x in range(w) if bright(img.get(x, h // 2))), 0)
x1 = next((x for x in range(w - 1, -1, -1) if bright(img.get(x, h // 2))), w - 1)
y0 = next((y for y in range(h) if bright(img.get(w // 2, y))), 0)
y1 = next((y for y in range(h - 1, -1, -1) if bright(img.get(w // 2, y))), h - 1)
# expand a little to keep the border
x0 = max(0, x0 - 2); y0 = max(0, y0 - 2)
x1 = min(w - 1, x1 + 2); y1 = min(h - 1, y1 + 2)
print("card rect:", x0, y0, x1, y1)

# 1) make everything outside the card rectangle transparent
for y in range(h):
    for x in range(w):
        if x < x0 or x > x1 or y < y0 or y > y1:
            try:
                img.transparency_set(x, y, True)
            except Exception:
                pass
# 2) rounded corners: inside the rect but near a corner, transparent if bg-colored
corner_r = 26
for y in range(y0, y1 + 1):
    for x in range(x0, x1 + 1):
        dx = min(x - x0, x1 - x)
        dy = min(y - y0, y1 - y)
        if dx < corner_r and dy < corner_r and (corner_r - dx) ** 2 + (corner_r - dy) ** 2 > corner_r ** 2:
            if near(img.get(x, y), bg, tol=20):
                try:
                    img.transparency_set(x, y, True)
                except Exception:
                    pass

os.makedirs(os.path.dirname(OUT), exist_ok=True)
# crop to the card-body rectangle (no transparent margins) so it hugs the frame
cw, chh = x1 - x0 + 1, y1 - y0 + 1
crop = tk.PhotoImage(width=cw, height=chh)


def to_str(c):
    if isinstance(c, tuple):
        return "#%02x%02x%02x" % (c[0], c[1], c[2])
    return c


rows = []
for y in range(y0, y1 + 1):
    row = " ".join(to_str(img.get(x, y)) for x in range(x0, x1 + 1))
    rows.append(row)
crop.put("{" + "} {".join(rows) + "}")
crop.write(OUT, format="png")
print("saved (cropped %dx%d):" % (cw, chh), OUT)
root.destroy()

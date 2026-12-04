"""Build the drawing set in CADCraft over MCP from out/model.json.

One DWG: model space in metres (1 unit = 1 m) for the site and details, nine A1 layouts in mm.
The single line diagram is drawn straight on its A1 layout (paper space, no viewport scale).
Viewport scale = paper mm per model metre: 1:1000 -> 1.0, 1:500 -> 2.0, 1:250 -> 4.0, 1:50 -> 20.0, 1:20 -> 50.0.
Every sheet's title block carries a short hash of model.json; the build checks the file did not change while drawing.

Refuses to run if the model has a failed design check. Builds into out/_build and moves the
files into out/ only when the drawing has been checked against the model, so out/ never holds
a half-built set. A failure writes out/BUILD-FAILED.txt.

Run:  uv run python cad/build.py
"""
from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

from shapely.geometry import Polygon, box
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).parent))
from mcp_cad import Cad, CadError  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
TMP = OUT / "_build"
FAILED = OUT / "BUILD-FAILED.txt"
DWG = "KAVIR-5MW"
REV = "C"
REV_HISTORY = [("A", "2026-12-04", "ISSUED FOR REVIEW"),
               ("B", "2026-12-04", "REVIEW COUNCIL COMMENTS INCORPORATED"),
               ("C", "2026-12-04", "STRING MAPS E-102/103, DC DIAGRAM E-202; 2ND REVIEW")]
REV_DATE = REV_HISTORY[-1][1]


def _fail(kind, exc, tb):
    FAILED.write_text("".join(traceback.format_exception(kind, exc, tb)))
    sys.__excepthook__(kind, exc, tb)


sys.excepthook = _fail


def die(msg):
    """Stop the build and leave the reason in out/BUILD-FAILED.txt (SystemExit skips the excepthook)."""
    FAILED.write_text(msg + "\n")
    raise SystemExit(msg)


MODEL_BYTES = (OUT / "model.json").read_bytes()
MODEL_ID = hashlib.sha256(MODEL_BYTES).hexdigest()[:10]
M = json.loads(MODEL_BYTES)
failed_checks = [ch["check"] for ch in M["checks"] if not ch["ok"]]
if failed_checks:
    die(f"model.json has failed design checks, not drawing them: {failed_checks}")

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)

c = Cad()
atexit.register(c.close)
X = c.x

# ------------------------------------------------------------------ model shortcuts
G, S, SUM, EN, MVD = M["geometry"], M["site"], M["summary"], M["energy"], M["mv"]
LI, MOD, INV, SZ = M["layout_inputs"], M["module"], M["inverter"], M["sizing"]
TL, TD, PITCH = G["table_len_m"], G["depth_m"], G["pitch_m"]
XC = S["xc"]
RW = LI["central_road_w_m"]
MPS = LI["modules_per_string"]
tables, invs, stns, poc = M["tables"], M["inverters"], M["stations"], M["poc"]
cab_lv = {c_["from"]: c_ for c_ in M["cables"]["lv"]}
n_checks = len(M["checks"])
TILT = LI["tilt_deg"]
INV_KW = INV["p_ac_kw"]
KWP_INV = SUM["kwp_per_inverter"]
STRS = M["cables"]["strings"]

# viewport scales (paper mm per model metre) and their ratio text, used for titles, sheet scales and bars
SC_KEY, SC_SITE, SC_STR, SC_DET, SC_PLAN, SC_SEC, SC_TR = 0.5, 1.0, 2.0, 4.0, 10.0, 20.0, 50.0


def ratio(scale):
    return f"1:{round(1000 / scale)}"


def sc(scale):
    return f"SCALE {ratio(scale)}"


def fmt(v, nd=0):
    return f"{v:,.{nd}f}"


def vstr(v):
    return ", ".join(map(str, v)) if isinstance(v, list) else str(v)


# ------------------------------------------------------------------ helpers
_cur_layer = None


def layer(name, color=7, lt="Continuous", lw=0.25, plot=True):
    X("layer.new", name=name, color=color, linetype=lt, lineweight=lw)
    if not plot:
        X("layer.set", name=name, plot=False)


def on(name):
    global _cur_layer
    if name != _cur_layer:
        X("layer.current", name=name)
        _cur_layer = name


def color(col="ByLayer"):
    X("color", color=col)


def style(name):
    X("style", name=name, current=True)


def pl(pts, closed=False, width=None):
    kw = {"vertices": [[round(x, 4), round(y, 4)] for x, y in pts], "closed": closed}
    if width:
        kw["width"] = width
    return X("pline", **kw)["handle"]


def ln(a, b):
    return X("line", points=[list(a), list(b)])["handles"][0]


def rect(x0, y0, x1, y1):
    return X("rectang", p1=[x0, y0], p2=[x1, y1])["handle"]


def circ(cx, cy, r):
    return X("circle", center=[cx, cy], radius=r)["handle"]


def arc(cx, cy, r, a0, a1):
    return X("arc", center=[cx, cy], radius=r, start=a0, end=a1)


def tx(x, y, s, h, just="BL", rot=0):
    return X("text", at=[x, y], text=str(s), height=h, justify=just, rotation=rot)["handle"]


def mt(x, y, s, h, width, just="TL"):
    return X("mtext", at=[x, y], text=s, height=h, width=width, justify=just)["handle"]


def bold(x, y, s, h, just="BL"):
    style("ENGB")
    hd = tx(x, y, s, h, just)
    style("ENG")
    return hd


def hatch(handles, pattern="SOLID", scale=1.0, angle=0):
    return X("hatch", handles=handles, pattern=pattern, scale=scale, angle=angle)


def mask(x0, y0, x1, y1):
    X("wipeout", points=[[x0, y0], [x1, y0], [x1, y1], [x0, y1]])


def dim(p1, p2, at, text=None):
    kw = {"p1": list(p1), "p2": list(p2), "at": list(at)}
    if text:
        kw["text"] = text
    return X("dimlinear", **kw)


def lead(arrow, landing, text, h, lay="G-ANNO", wipe=False):
    """Leader sized for its viewport scale: h = text height in model units. wipe masks what lies under the text."""
    on(lay)
    ax, ay = arrow
    lx, ly = landing
    pl([arrow, landing])
    d = math.hypot(lx - ax, ly - ay) or 1.0
    ux, uy = (lx - ax) / d, (ly - ay) / d
    a = h * 1.1
    bx, by = ax + ux * a, ay + uy * a
    X("solid", points=[[ax, ay], [bx - uy * a * 0.3, by + ux * a * 0.3], [bx + uy * a * 0.3, by - ux * a * 0.3]])
    sgn = 1 if lx >= ax else -1
    pl([landing, (lx + sgn * h, ly)])
    x0 = lx + sgn * h * 1.4
    if wipe:
        lines = text.split("\\P")
        w = max(len(s) for s in lines) * h * 0.8
        hh = len(lines) * h * 1.55
        xa, xb = (x0 - 0.3 * h, x0 + w) if sgn > 0 else (x0 - w, x0 + 0.3 * h)
        mask(xa, ly - hh / 2 - 0.3 * h, xb, ly + hh / 2 + 0.3 * h)
    return mt(x0, ly, text, h, h * 60, "ML" if sgn > 0 else "MR")


def poly_pts(geom):
    return [(x, y) for x, y in geom.exterior.coords][:-1]


def grid_table(x, y, widths, rows, h=2.5, row_h=6.0, header_rows=1, just=None, bold_last=False):
    """Paper-space table drawn with lines and text. rows: list of lists of str. Returns bottom y."""
    total_w = sum(widths)
    n = len(rows)
    y_bot = y - n * row_h
    rect(x, y_bot, x + total_w, y)
    for i in range(1, n):
        ln((x, y - i * row_h), (x + total_w, y - i * row_h))
    xx = x
    for w in widths[:-1]:
        xx += w
        ln((xx, y), (xx, y_bot))
    for i, row in enumerate(rows):
        strong = i < header_rows or (bold_last and i == n - 1)
        if strong:
            style("ENGB")
        xx = x
        for j, cell in enumerate(row):
            ja = (just[j] if just else "L") if i >= header_rows else "L"
            yy = y - (i + 0.5) * row_h
            if ja == "R":
                tx(xx + widths[j] - 1.5, yy, cell, h, "MR")
            elif ja == "C":
                tx(xx + widths[j] / 2, yy, cell, h, "MC")
            else:
                tx(xx + 1.5, yy, cell, h, "ML")
            xx += widths[j]
        if strong:
            style("ENG")
    return y_bot


def scalebar(x, y, ppm, step, n):
    """Paper-space scale bar: n segments of `step` metres at ppm paper mm per metre."""
    on("P-NOTE")
    seg = step * ppm
    for k in range(n):
        h = rect(x + k * seg, y, x + (k + 1) * seg, y + 1.6)
        if k % 2 == 0:
            hatch([h], "SOLID")
        tx(x + k * seg, y - 1.2, f"{k * step:g}", 2.0, "TC")
    tx(x + n * seg, y - 1.2, f"{n * step:g} m", 2.0, "TC")


# ------------------------------------------------------------------ drawing setup
c.tool("new_drawing", metric=True)
X("units", lunits=2, luprec=2, insunits=6)
X("style", name="ENG", font="NotoSans-Regular.ttf")
X("style", name="ENGB", font="NotoSans-Bold.ttf")
style("ENG")
X("linetype", load="*")
X("setvar", name="PSLTSCALE", value=1)
X("setvar", name="LTSCALE", value=0.6)
X("setvar", name="MIRRTEXT", value=0)
X("wipeout", frames="off")
DIMSTYLES = (("D-1000", 1.0), ("D-250", 0.25), ("D-100", 0.1), ("D-50", 0.05), ("D-20", 0.02))
for nm, s in DIMSTYLES:
    X("dimstyle", name=nm, DIMSCALE=s, DIMTXT=2.2, DIMASZ=1.8, DIMEXO=1.0, DIMEXE=1.2,
      DIMGAP=0.8, DIMDEC=2, DIMTAD=1, DIMTXSTY="ENG", DIMCLRD=8, DIMCLRE=8, DIMCLRT=7)

LAYERS = [
    ("C-PROP", "180,30,30", "PHANTOM", 0.5), ("C-FENC", 8, "Continuous", 0.35),
    ("C-SETB", "200,120,0", "DASHED", 0.18), ("C-ROAD", "150,140,120", "Continuous", 0.18),
    ("C-ROAD-HATCH", "215,205,185", "Continuous", 0.09), ("C-EXST", "110,110,110", "DASHED2", 0.25),
    ("C-DRAIN", "0,110,190", "DASHED", 0.35),
    ("E-PV-TABL", "40,70,140", "Continuous", 0.18), ("E-PV-MODL", "150,170,205", "Continuous", 0.05),
    ("E-PV-BLK", 7, "Continuous", 0.5), ("E-PV-TXT", 7, "Continuous", 0.18),
    ("E-INV", "200,30,30", "Continuous", 0.25), ("E-MVS", "120,20,120", "Continuous", 0.35),
    ("A-BLDG", "60,60,60", "Continuous", 0.35), ("E-TRCH-LV", "230,120,0", "Continuous", 0.6),
    ("E-TRCH-MV", "200,0,60", "DASHED", 0.7), ("E-DC", "0,150,170", "Continuous", 0.09),
    ("E-UTIL", "70,70,70", "PHANTOM2", 0.5), ("E-TAPE", "230,190,0", "Continuous", 0.35),
    ("E-GRND", "0,130,60", "DASHDOT2", 0.18), ("G-GRID", "170,170,170", "Continuous", 0.09),
    ("G-ANNO", 7, "Continuous", 0.18), ("G-DIM", 8, "Continuous", 0.13),
    ("G-ANNO-D", 7, "Continuous", 0.18), ("G-DIM-D", 8, "Continuous", 0.13),
    ("G-ANNO-E", 7, "Continuous", 0.18), ("G-ANNO-C", 7, "Continuous", 0.18), ("G-SECT", 7, "Continuous", 0.35), ("G-DETAIL", 7, "DASHED", 0.35),
    ("S-STRC", 7, "Continuous", 0.35), ("S-HIDN", 8, "HIDDEN2", 0.18), ("S-GRND", "120,90,50", "Continuous", 0.35),
    ("S-SUN", "230,150,0", "DASHED2", 0.25), ("E-SLD", 7, "Continuous", 0.35), ("E-SLD-THIN", 7, "Continuous", 0.18),
    ("E-SLD-COM", 8, "DASHED", 0.18), ("E-SLD-TXT", 7, "Continuous", 0.18),
    ("TB", 7, "Continuous", 0.35), ("TB-THIN", 7, "Continuous", 0.13),
    ("P-NOTE", 7, "Continuous", 0.18), ("P-LEG", 7, "Continuous", 0.25),
]
# string-map layers: frozen in every viewport by default, thawed only on E-102 / E-103
STR_LAYERS = [("E-STR-FILL", 7, "Continuous", 0.0), ("E-STR-TXT", 7, "Continuous", 0.13),
              ("E-STR-TAG", "110,110,110", "Continuous", 0.09), ("E-STR-END", 7, "Continuous", 0.13)]
for nm, col, lt, lw in LAYERS + STR_LAYERS:
    layer(nm, col, lt, lw)
for nm, *_ in STR_LAYERS:
    X("layer.set", name=nm, newVpFreeze=True)
STR_LAYER_NAMES = [nm for nm, *_ in STR_LAYERS]
layer("VPORT", 8, "Continuous", 0.13, plot=False)

BLOCK_COLS = ["31,119,180", "255,127,14", "44,160,44", "214,39,40", "148,103,189",
              "140,86,75", "227,119,194", "127,127,127", "188,189,34"]

# ================================================================== MODEL: SITE (origin 0,0)
site = Polygon(S["boundary"])
fence = Polygon(S["fence"])
zone = Polygon(S["array_zone"])
gate = S["gate"]
gy = gate["y"]
oh_y = S["ohl_y"]
tap = S["tap"]

on("C-PROP")
pl(S["boundary"], closed=True)
for k, (x, y) in enumerate(S["boundary"]):
    tx(x + (-3 if x < XC else 3), y + (-4 if y < 100 else 2.5), f"P{k + 1}", 2.5, "BR" if x < XC else "BL")
on("C-FENC")
pl(poly_pts(fence), closed=True)
on("C-SETB")
pl(poly_pts(zone), closed=True)

# roads: perimeter ring 1-5 m inside fence + central spine from south ring to gate
ring = fence.buffer(-1.0, join_style="mitre").difference(fence.buffer(-5.0, join_style="mitre"))
spine = box(XC - RW / 2, 1.0, XC + RW / 2, gy - 0.5).intersection(fence.buffer(-1.0, join_style="mitre"))
roads = unary_union([ring, spine, box(XC - RW / 2, gy - 6, XC + RW / 2, gy)])
on("C-ROAD")
road_h = [pl([(x, y) for x, y in roads.exterior.coords][:-1], closed=True)]
for hole in roads.interiors:
    road_h.append(pl([(x, y) for x, y in hole.coords][:-1], closed=True))
on("C-ROAD-HATCH")
hatch(road_h, "AR-SAND", scale=0.08)

# drainage: cut-off ditch on the assumed uphill (south and west) sides, culvert under the spine road
inner = site.buffer(-7.0, join_style="mitre")
ip = poly_pts(inner)


def nearest(pt):
    return min(ip, key=lambda q: math.hypot(q[0] - pt[0], q[1] - pt[1]))


ditch = [nearest(S["boundary"][5]), nearest(S["boundary"][0]), nearest(S["boundary"][1])]
on("C-DRAIN")
pl(ditch)
yd = ditch[1][1]
pl([(XC - RW / 2 - 1.5, yd - 0.6), (XC + RW / 2 + 1.5, yd - 0.6)])
pl([(XC - RW / 2 - 1.5, yd + 0.6), (XC + RW / 2 + 1.5, yd + 0.6)])
lead((95, yd), (60, -22),
     "CUT-OFF DITCH, V-SECTION 0.5 m DEEP, ON THE ASSUMED UPHILL SIDES (S, W);\\PFALL AND SIZE FROM THE HYDROLOGY STUDY", 2.2, "G-ANNO-C")
lead((XC + RW / 2 + 1.5, yd), (XC + 12, -24), "CULVERT UNDER SPINE ROAD (2 x Ø600 RCP, TBC)", 2.2, "G-ANNO-C")

# external access road, public road, 20 kV overhead line (assumed)
on("C-EXST")
pl([(XC - 3, gy), (XC - 3, gy + 22)])
pl([(XC + 3, gy), (XC + 3, gy + 22)])
pl([(-25, gy + 22), (XC - 3, gy + 22)])
pl([(XC + 3, gy + 22), (480, gy + 22)])
pl([(-25, gy + 30), (480, gy + 30)])
on("G-ANNO")
tx(40, gy + 25, "EXISTING ACCESS ROAD (ASSUMED)", 2.5, "BL")
on("E-UTIL")
pl([(-25, oh_y), (480, oh_y)])
for px in list(range(-20, 481, 50)) + [tap["x"]]:
    circ(px, oh_y, 1.2)
on("G-ANNO")
tx(-20, oh_y + 3, "EXISTING 20 kV OVERHEAD LINE - REGIONAL DISTRIBUTION CO. (ROUTE ASSUMED, TO BE SURVEYED)", 2.5, "BL")
tx(tap["x"] + 3, oh_y + 3, "NEW TAP POLE: LOAD-BREAK SWITCH, SURGE ARRESTERS, CABLE RISER", 2.2, "BL")

# gate
on("C-FENC")
pl([(XC - 3, gy - 0.5), (XC, gy - 3.5)])
pl([(XC + 3, gy - 0.5), (XC, gy - 3.5)])
on("G-ANNO")
tx(XC + 4, gy + 1, "MAIN GATE 6 m", 2.2, "BL")

# coordinate grid crosses every 50 m, labels clear of the boundary points
on("G-GRID")
for gx in range(0, 451, 50):
    for gy_ in range(0, 251, 50):
        ln((gx - 1.5, gy_), (gx + 1.5, gy_))
        ln((gx, gy_ - 1.5), (gx, gy_ + 1.5))
for gx in range(0, 451, 50):
    tx(gx, -12, f"E {gx:+d}", 2.0, "TC")
for gy_ in range(0, 251, 50):
    tx(-14, gy_, f"N {gy_:+d}", 2.0, "MR")

# PV tables + module grid
on("E-PV-TABL")
for t in tables:
    rect(t["x"], t["y"], t["x"] + TL, t["y"] + TD)
on("E-PV-MODL")
mw = MOD["width_m"] + LI["module_gap_m"]
for t in tables:
    ln((t["x"], t["y"] + TD / 2), (t["x"] + TL, t["y"] + TD / 2))
    for k in range(1, MPS):
        xx = t["x"] + k * mw - LI["module_gap_m"] / 2
        ln((xx, t["y"]), (xx, t["y"] + TD))

# inverter block outlines (from the model: tables closed across the aisles) + inverters + labels
for inv in invs:
    on("E-PV-BLK")
    color(BLOCK_COLS[(inv["no"] - 1) % len(BLOCK_COLS)])
    pl(inv["outline"], closed=True)
    color()
on("E-INV")
for inv in invs:
    h = rect(inv["x"] - 0.6, inv["y"] - 0.35, inv["x"] + 0.6, inv["y"] + 0.35)
    hatch([h], "SOLID")
on("E-PV-TXT")
style("ENGB")
LBL = {}
for inv in invs:
    LBL[inv["tag"]] = (inv["x"] + 1.0, inv["y_trench"] + 0.6)
    tx(*LBL[inv["tag"]], inv["tag"], 2.2, "BL")
style("ENG")

# MV stations, switchgear building, tanks
on("E-MVS")
for st in stns:
    h = rect(st["x"] - st["w"] / 2, st["y"] - st["h"] / 2, st["x"] + st["w"] / 2, st["y"] + st["h"] / 2)
    hatch([h], "ANSI31", scale=0.25)
on("A-BLDG")
bx0, by0 = poc["x"] - poc["w"] / 2, poc["y"] - poc["h"] / 2
h = rect(bx0, by0, bx0 + poc["w"], by0 + poc["h"])
hatch([h], "ANSI37", scale=0.25)
for tk in S["tanks"]:
    circ(tk["x"], tk["y"], tk["r"])

on("G-ANNO")
style("ENGB")
for st in stns:
    sgn = -1 if st["side"] == "W" else 1
    tx(st["x"] + sgn * (st["w"] / 2 + 1.0), st["y"] + 3.2, st["tag"], 1.8, "BR" if sgn < 0 else "BL")
style("ENG")
lead((poc["x"] + poc["w"] / 2, poc["y"]), (poc["x"] + 22, poc["y"] - 6),
     "MV SWITCHGEAR & CONTROL BUILDING: POC SWITCHGEAR, SCADA/PPC\\P"
     "METERING ROOM WITH OUTSIDE ACCESS FOR THE DISTRIBUTION CO. (TBC)", 2.2)
tk0 = S["tanks"][-1]
lead((tk0["x"], tk0["y"] - tk0["r"]), (tk0["x"] - 17, tk0["y"] - 8), "CLEANING WATER TANKS 2 x 50 m³", 2.2)

# detail A window (from the C-101 detail viewport) and its marker on the site plan
DET_VP = ((25, 34), (440, 232))
DET_SCALE = 4.0
st_a, st_b = stns
det_c = (XC, st_a["y"] + 2)
det_w = (DET_VP[1][0] - DET_VP[0][0]) / DET_SCALE
det_h = (DET_VP[1][1] - DET_VP[0][1]) / DET_SCALE
dwin = (det_c[0] - det_w / 2, det_c[1] - det_h / 2, det_c[0] + det_w / 2, det_c[1] + det_h / 2)
on("G-DETAIL")
rect(*dwin)
circ(dwin[0] - 4, dwin[3] + 4, 4)
bold(dwin[0] - 4, dwin[3] + 4, "A", 3.5, "MC")
mask(dwin[0] + 0.5, dwin[3] + 1.4, dwin[0] + 30, dwin[3] + 5)
tx(dwin[0] + 1, dwin[3] + 2, "DETAIL A, THIS SHEET", 2.2, "BL")

# detail A annotations (1:250) on their own layers, masked so lines do not strike them through
h_d = 0.55
lead((st_a["x"] - 2, st_a["y"] - 1), (st_a["x"] - 9, st_a["y"] - 11),
     f"MVS-A: {MVD['tx_kva']} kVA 0.8/20 kV SKID\\P(LV BOARD + TRANSFORMER + RMU)\\PON {st_a['w']:.1f} x {st_a['h']:.1f} m CONCRETE PAD", h_d, "G-ANNO-D", wipe=True)
lead((st_b["x"] + 2, st_b["y"] - 1), (st_b["x"] + 9, st_b["y"] - 13),
     f"MVS-B: {MVD['tx_kva']} kVA 0.8/20 kV SKID\\PEARTH RING Cu 50 mm² AT 1.5 m", h_d, "G-ANNO-D", wipe=True)
lead((XC, st_a["y"] + 14), (XC + 9, st_a["y"] + 19), f"SPINE ROAD {RW:.0f} m, GRAVEL 200 mm", h_d, "G-ANNO-D", wipe=True)
on("G-ANNO-D")
for inv in invs:
    lx_, ly_ = inv["x"] + 0.9, inv["y"] + 0.6
    if dwin[0] + 1 < lx_ < dwin[2] - 4 and dwin[1] + 1 < ly_ < dwin[3] - 1:
        mask(lx_ - 0.1, ly_ - 0.1, lx_ + 3.0, ly_ + 0.7)
        bold(lx_, ly_, inv["tag"], 0.55, "BL")
        on("G-ANNO-D")

# LV trenches: the routes the model measured (inverter -> aisle -> road edge -> station)
on("E-TRCH-LV")
for cl in M["cables"]["lv"]:
    pl(cl["route"])
# DC string cable routes (string end -> along table -> inverter)
on("E-DC")
for pth in M["cables"]["dc_paths"]:
    pl(pth)
# string map (E-102 / E-103): every string a filled band, coloured by inverter, two tints alternating by MPPT
def tint(rgb, t):
    r_, g_, b_ = (int(v) for v in rgb.split(","))
    return f"{round(r_ + (255 - r_) * t)},{round(g_ + (255 - g_) * t)},{round(b_ + (255 - b_) * t)}"


inv_no = {i["tag"]: i["no"] for i in invs}
fills = []
on("E-STR-FILL")
for st_ in STRS:
    hue = BLOCK_COLS[(inv_no[st_["inv"]] - 1) % len(BLOCK_COLS)]
    color(tint(hue, 0.55 if st_["mppt"] % 2 else 0.78))
    hb = rect(st_["x0"], st_["y0"], st_["x1"], st_["y1"])
    fills.append(hatch([hb], "SOLID")["handle"])
    fills.append(hb)
color()
X("draworder", handles=fills, order="back")
on("E-STR-TXT")
for st_ in STRS:
    tx(st_["x0"] + 0.3 * (st_["x1"] - st_["x0"]), (st_["y0"] + st_["y1"]) / 2, st_["id"], 0.9, "MC")   # clear of the inverter at mid-table
on("E-STR-END")
for st_ in STRS:
    ye = (st_["y0"] + st_["y1"]) / 2
    xe_ = st_["end"] + (0.45 if st_["end"] <= st_["x0"] + 0.01 else -0.45)
    hatch([circ(xe_, ye, 0.28)], "SOLID")
on("E-STR-TAG")
for t in tables:
    tx(t["x"] + 0.3, t["y"] + TD + 0.35, t["tag"], 0.7, "BL")

# MV: the routes the model measured (station -> road-side T2 -> control building; tap pole riser)
on("E-TRCH-MV")
for mvc in MVD["mv"]:
    pl(mvc["route"])
# road crossing duct where feeder A crosses the spine road
rcy = MVD["mv"][0]["route"][3][1]
h = rect(XC - RW / 2 - 0.5, rcy - 0.5, XC + RW / 2 + 0.5, rcy + 0.5)
lead((XC - 1, rcy + 0.5), (XC - 50, S["gate"]["y"] + 12), "ROAD CROSSING: 2 x HDPE Ø160 DUCTS\\PIN CONCRETE SURROUND (1 SPARE)", 2.2, "G-ANNO-E")
lead((tap["x"], (oh_y + by0 + poc["h"]) / 2), (tap["x"] + 20, (oh_y + by0 + poc["h"]) / 2 + 4),
     "MV CABLE TAP POLE -> POC (T2)", 2.2, "G-ANNO-E")

# earthing rings around MV stations and the building
on("E-GRND")
for st in stns:
    rect(st["x"] - st["w"] / 2 - 1.5, st["y"] - st["h"] / 2 - 1.5, st["x"] + st["w"] / 2 + 1.5, st["y"] + st["h"] / 2 + 1.5)
rect(bx0 - 1.5, by0 - 1.5, bx0 + poc["w"] + 1.5, by0 + poc["h"] + 1.5)

# section markers T1 (shared LV trench beside the road) and T2 (MV trench) for E-101
on("G-SECT")


def sect_mark(x0, x1, y, tag):
    pl([(x0, y), (x1, y)])
    for xe, sg in ((x0, -1), (x1, 1)):
        circ(xe + sg * 2.4, y, 2.4)
        bold(xe + sg * 2.4, y, tag, 2.0, "MC")
        on("G-SECT")


t1y = st_a["y"] - 14
sect_mark(XC - RW / 2 - 4.5, XC - RW / 2 + 2.5, t1y, "T1")
t2y = st_b["y"] + 24
sect_mark(XC + RW / 2 - 1.5, XC + RW / 2 + (LI["mv_trench_off_m"] + LI["lv_trench_off_m"]) / 2, t2y, "T2")

# dimensions on the site plan (1:1000)
X("dimstyle.current", name="D-1000")
on("G-DIM")
w_rows = sorted({t["y"] for t in tables if t["side"] == "W"})
w_edge = max(t["x"] for t in tables if t["side"] == "W") + TL
dim((w_edge, w_rows[0]), (w_edge, w_rows[1]), (XC - RW / 2 + 0.8, (w_rows[0] + w_rows[1]) / 2), f"{PITCH:.2f}")
t0 = next(t for t in tables if t["side"] == "W" and t["y"] == w_rows[0])
dim((t0["x"], t0["y"] + TD), (t0["x"] + TL, t0["y"] + TD), (t0["x"] + TL / 2, t0["y"] + TD + 2.4), f"{TL:.2f}")
dim((XC - RW / 2, 40), (XC + RW / 2, 40), (XC, 44), f"{RW:.2f}")
# detail A dimensions (1:250), all inside the detail window
X("dimstyle.current", name="D-250")
on("G-DIM-D")
sw2, sh2 = st_a["w"] / 2, st_a["h"] / 2
dim((st_a["x"] - sw2, st_a["y"] + sh2), (st_a["x"] + sw2, st_a["y"] + sh2), (st_a["x"], st_a["y"] + sh2 + 1.6), f"{st_a['w']:.2f}")
dim((st_a["x"] - sw2, st_a["y"] - sh2), (st_a["x"] - sw2, st_a["y"] + sh2), (st_a["x"] - sw2 - 1.5, st_a["y"]), f"{st_a['h']:.2f}")
dim((XC - RW / 2, st_a["y"] - 16), (XC + RW / 2, st_a["y"] - 16), (XC, st_a["y"] - 14.5), f"{RW:.2f}")
r_near = sorted({t["y"] for t in tables if t["side"] == "E" and abs(t["y"] - st_a["y"]) < 14})
if len(r_near) >= 2:
    xe = XC + RW / 2 + LI["road_strip_m"] + 30
    dim((xe, r_near[0] + TD), (xe, r_near[1]), (xe - 2, (r_near[0] + TD + r_near[1]) / 2), f"{G['aisle_m']:.2f}")
    dim((xe, r_near[0]), (xe, r_near[0] + TD), (xe - 2, r_near[0] + TD / 2), f"{TD:.2f}")

# ================================================================== MODEL: DETAILS (origin 600, 0)
DX, DY = 600.0, 0.0
beta = math.radians(TILT)
clr = G["lower_edge_m"]
mod_l = MOD["length_m"]
emb = LI["pile_embed_m"]
S_FRONT, S_REAR = LI["front_post_m"], LI["rear_post_m"]
F_N, F_OV = LI["frames_per_table"], LI["frame_overhang_m"]
F_SP = (TL - 2 * F_OV) / (F_N - 1)


def section_row(x0):
    """Side view of one fixed 2P table, lower edge at x0 (south = left). Returns lower, top, brace ends."""
    on("S-STRC")
    ca, sa = math.cos(beta), math.sin(beta)

    def P(s, off=0.0):  # point along the module plane at slope distance s, offset below the plane
        return (DX + x0 + s * ca + off * sa, DY + clr + s * sa - off * ca)
    for k in range(2):
        s0 = k * (mod_l + 0.02)
        pl([P(s0), P(s0 + mod_l), P(s0 + mod_l, 0.035), P(s0, 0.035)], closed=True)
    slope = G["slope_len_m"]
    for s in (0.45, mod_l - 0.45, mod_l + 0.47, slope - 0.45):
        a, b = P(s - 0.05, 0.04), P(s + 0.05, 0.12)
        rect(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    pl([P(0.15, 0.13), P(slope - 0.15, 0.13)])
    pl([P(0.15, 0.2), P(slope - 0.15, 0.2)])
    fx, rx = S_FRONT * ca, S_REAR * ca
    for px in (fx, rx):
        top = P(px / ca, 0.2)
        pl([(top[0] - 0.05, top[1]), (top[0] - 0.05, DY), (top[0] + 0.05, DY), (top[0] + 0.05, top[1])])
        on("S-HIDN")
        pl([(top[0] - 0.05, DY), (top[0] - 0.05, DY - emb), (top[0] + 0.05, DY - emb), (top[0] + 0.05, DY)])
        on("S-STRC")
    a = P(rx / ca, 0.2)
    b0, b1 = (DX + x0 + fx + 0.05, DY + 0.35), (a[0] - 0.05, a[1] - 0.05)
    pl([b0, b1])
    return P(0), P(slope), b0, b1


sec_x1 = DX + PITCH + TD + 2.5
on("S-GRND")
pl([(DX - 1.5, DY), (sec_x1, DY)])
h_g = pl([(DX - 1.5, DY), (sec_x1, DY), (sec_x1, DY - 0.25), (DX - 1.5, DY - 0.25)], closed=True)
hatch([h_g], "EARTH", scale=0.01)
low1, top1, br0, br1 = section_row(0.0)
low2, top2, _, _ = section_row(PITCH)
# sun ray in the N-S section plane: profile angle for 21 Dec 09:00 solar time
prof = math.radians(G["profile_angle_deg"])
run = (top1[1] - low2[1]) / math.tan(prof)
on("S-SUN")
pl([(top1[0] - 3.0, top1[1] + 3.0 * math.tan(prof)), (top1[0] + run, low2[1])])
X("dimstyle.current", name="D-50")
on("G-DIM")
dim((low1[0], DY), (low2[0], DY), ((low1[0] + low2[0]) / 2, DY - 2.6), f"PITCH {PITCH:.2f}")
dim((low1[0], DY), (top1[0], DY), ((low1[0] + top1[0]) / 2, DY - 1.6))
dim((top1[0], DY), (low2[0], DY), ((top1[0] + low2[0]) / 2, DY - 1.6), f"AISLE {G['aisle_m']:.2f}")
dim((low1[0], DY), low1, (low1[0] - 0.6, DY + clr / 2), f"{clr:.2f}")
dim((top1[0], DY), top1, (top1[0] + 0.5, DY + top1[1] / 2), f"{G['top_edge_m']:.2f}")
fpx = DX + S_FRONT * math.cos(beta)
dim((fpx + 0.05, DY), (fpx + 0.05, DY - emb), (fpx - 0.6, DY - emb / 2), f"{emb:.2f}*")
# tilt angle: reference line, arc and value clear of the post and module
on("G-ANNO")
ln(low1, (low1[0] + 1.25, low1[1]))
arc(low1[0], low1[1], 1.0, 0, TILT)
tx(low1[0] + 1.32, low1[1] + 0.03, f"{TILT:.0f}°", 0.15, "BL")
lead((low1[0] + 1.6 * math.cos(beta), low1[1] + 1.6 * math.sin(beta) + 0.02), (DX - 1.0, DY + 3.0),
     f"PV MODULE {MOD['pmax_w']} W BIFACIAL\\P2P PORTRAIT, 2 x {MPS} PER TABLE", 0.12, wipe=True)
lead((fpx + 0.05, DY - 0.6), (DX - 1.0, DY - 1.2), "STEEL POST / DRIVEN PILE, HDG\\PEMBEDMENT SHOWN HIDDEN", 0.12, wipe=True)
lead((top1[0] + run * 0.55, top1[1] - (top1[1] - low2[1]) * 0.55), (top1[0] + 2.0, DY + 3.6),
     f"SUN RAY 21 DEC 09:00 SOLAR TIME: ELEV. {G['sun_el_0900_deg']}°, AZIMUTH {G['sun_az_0900_deg']}° FROM S\\P"
     f"PROFILE ANGLE {G['profile_angle_deg']:.1f}° (IN THIS N-S SECTION)\\P"
     f"SHADOW AT LOWER-EDGE HEIGHT ENDS {G['shadow_ns_m']:.2f} m NORTH OF THE TOP EDGE\\P"
     f"(AT GROUND: {G['shadow_ground_m']:.2f} m FROM THE TOP EDGE)", 0.12, wipe=True)
bm = ((br0[0] + br1[0]) / 2, (br0[1] + br1[1]) / 2)
lead(bm, (bm[0] + 1.6, DY + 0.45), "DIAGONAL BRACE", 0.12, wipe=True)
on("G-ANNO")
tx(DX - 1.5, DY + 0.1, "S", 0.25, "BL")
tx(sec_x1 - 0.1, DY + 0.1, "N", 0.25, "BR")

# plan of one table (origin 600, 20), 1:100
PX, PY = 600.0, 20.0
on("S-STRC")
rect(PX, PY, PX + TL, PY + TD)
on("E-PV-MODL")
ln((PX, PY + TD / 2), (PX + TL, PY + TD / 2))
for k in range(1, MPS):
    xx = PX + k * mw - LI["module_gap_m"] / 2
    ln((xx, PY), (xx, PY + TD))
on("S-STRC")
for k in range(F_N):
    fx_ = PX + F_OV + k * F_SP
    for fy in (PY + S_FRONT * math.cos(beta), PY + S_REAR * math.cos(beta)):
        circ(fx_, fy, 0.08)
    on("S-HIDN")
    ln((fx_, PY), (fx_, PY + TD))
    on("S-STRC")
lead((PX + 0.3, PY + TD * 0.25), (PX - 2.0, PY + TD * 0.25 - 0.6), f"STRING 1: LOWER ROW, {MPS} MODULES", 0.25)
lead((PX + 0.3, PY + TD * 0.75), (PX - 2.0, PY + TD * 0.75 + 0.6), f"STRING 2: UPPER ROW, {MPS} MODULES", 0.25)
lead((PX + F_OV, PY + S_REAR * math.cos(beta)), (PX - 2.0, PY + TD + 1.5), f"POST, {F_N} FRAMES x {LI['posts_per_frame']} POSTS", 0.25)
X("dimstyle.current", name="D-100")
on("G-DIM")
dim((PX, PY), (PX + TL, PY), (PX + TL / 2, PY - 1.6), f"{TL:.2f}")
dim((PX + F_OV, PY), (PX + F_OV + F_SP, PY), (PX + F_OV + F_SP / 2, PY - 0.8))
dim((PX, PY), (PX + F_OV, PY), (PX + F_OV / 2, PY - 0.8), f"{F_OV:.2f}")
# section S1 cut through the table plan (section looks west: south on the left)
X_CUT = PX + F_OV + 2.5 * F_SP
on("G-SECT")
pl([(X_CUT, PY - 2.6), (X_CUT, PY + TD + 1.0)])
for yy_, d_ in ((PY - 2.6, -1), (PY + TD + 1.0, 1)):
    circ(X_CUT, yy_ + d_ * 0.6, 0.6)
    bold(X_CUT, yy_ + d_ * 0.6, "S1", 0.4, "MC")
    on("G-SECT")
    X("solid", points=[[X_CUT - 0.6, yy_ + d_ * 1.4], [X_CUT - 1.6, yy_ + d_ * 1.4 + 0.4], [X_CUT - 1.6, yy_ + d_ * 1.4 - 0.4]])
dim((PX + TL, PY), (PX + TL, PY + TD), (PX + TL + 1.2, PY + TD / 2), f"{TD:.2f} (PLAN)")

# trench sections (origin 600, -20), 1:25, built from the cable model
TX0, TY0 = 600.0, -20.0
n_grp = M["cables"]["lv_group_max"]
sp = M["cables"]["lv_derating"]["spacing_m"]
lv_sizes = sorted({c_["size"] for c_ in M["cables"]["lv"]})
SECTIONS = [
    {"name": "T1", "depth": 0.9, "n": n_grp, "spacing": sp, "r": 0.021, "ox": TX0,
     "cable": f"Al XLPE {' / '.join(lv_sizes)}, {n_grp} CIRCUITS {sp:.2f} m APART"},
    {"name": "T2", "depth": 1.2, "n": 1, "spacing": 0.0, "r": 0.019, "ox": TX0 + 10.0,
     "cable": f"Al XLPE 12/20(24) kV 3x(1x{MVD['mv_size_mm2']}) TREFOIL, Cu SCREEN"},
]
X("dimstyle.current", name="D-20")
for sec in SECTIONS:
    ox, depth, n, s_, r_ = sec["ox"], sec["depth"], sec["n"], sec["spacing"], sec["r"]
    w = (n - 1) * s_ + 0.5
    sec["w"] = w
    bot = TY0 - depth
    # soil around the trench
    on("S-GRND")
    for xa, xb, ya, yb in ((ox - 0.35, ox, bot - 0.15, TY0), (ox + w, ox + w + 0.35, bot - 0.15, TY0), (ox, ox + w, bot - 0.15, bot)):
        hatch([pl([(xa, ya), (xb, ya), (xb, yb), (xa, yb)], closed=True)], "EARTH", scale=0.006)
    pl([(ox - 0.35, TY0), (ox + w + 0.35, TY0)])
    on("S-STRC")
    pl([(ox, TY0), (ox, bot), (ox + w, bot), (ox + w, TY0)])
    # sand bed 0.30 m, cover tiles on top of it
    on("C-ROAD-HATCH")
    hs = pl([(ox, bot), (ox + w, bot), (ox + w, bot + 0.3), (ox, bot + 0.3)], closed=True)
    hatch([hs], "AR-SAND", scale=0.004)
    on("S-STRC")
    rect(ox + 0.02, bot + 0.3, ox + w - 0.02, bot + 0.35)
    # cables: trefoil groups
    on("E-SLD")
    for j in range(n):
        cx = ox + 0.25 + j * s_
        cy = bot + 0.12
        for ddx, ddy in ((-r_, 0), (r_, 0), (0, r_ * math.sqrt(3))):
            circ(cx + ddx, cy + ddy, r_)
    on("E-TAPE")
    ln((ox + 0.05, TY0 - 0.3), (ox + w - 0.05, TY0 - 0.3))
    on("E-GRND")
    circ(ox + 0.06, bot + 0.04, 0.012)
    on("G-DIM")
    dim((ox, TY0), (ox + w, TY0), (ox + w / 2, TY0 + 0.12), f"{w:.2f}")
    dim((ox + w + 0.35, TY0), (ox + w + 0.35, bot), (ox + w + 0.5, TY0 - depth / 2), f"{depth:.2f}")
    dim((ox - 0.35, bot), (ox - 0.35, bot + 0.3), (ox - 0.5, bot + 0.15), "0.30")
    if n > 1:
        dim((ox + 0.25, bot + 0.2), (ox + 0.25 + s_, bot + 0.2), (ox + 0.25 + s_ / 2, bot + 0.22), f"{s_:.2f}")
    hl = 0.044
    lx0 = ox + w + 0.95
    labels = [((ox + w - 0.15, TY0 - 0.3), "WARNING TAPE 0.3 m BELOW GROUND"),
              ((ox + w * 0.5, TY0 - 0.5), "SELECTED BACKFILL, COMPACTED IN LAYERS"),
              ((ox + w - 0.15, bot + 0.33), "PE COVER TILES OVER SAND"),
              ((ox + 0.25 + (n - 1) * s_ + r_, bot + 0.12), sec["cable"] + "\\PIN 0.30 m SAND BED"),
              ((ox + 0.06, bot + 0.04), "BARE Cu 50 mm² EARTH CONDUCTOR (ALSO PE, IT SYSTEM)")]
    for q, (arrow, text) in enumerate(labels):
        lead(arrow, (lx0, TY0 - 0.1 - q * 0.22), text, hl)


# ================================================================== title block block (defined at 0,0 then blocked)
on("TB")
tb = [rect(20, 10, 831, 584), ln((651, 10), (651, 584))]
for yy in (150, 130, 115, 85, 65, 50, 35, 180, 186):
    tb.append(ln((651, yy), (831, yy)))
for a_, b_ in (((771, 65), (771, 85)), ((711, 50), (711, 65)), ((771, 50), (771, 65)), ((711, 35), (711, 50)), ((771, 35), (771, 50))):
    tb.append(ln(a_, b_))
for xx in (666, 696, 806):
    tb.append(ln((xx, 150), (xx, 186)))
on("TB-THIN")
small = [((653, 147), "PROJECT"), ((653, 127), "CLIENT"), ((653, 112), "DRAWING TITLE"), ((653, 82), "DRAWING NO."),
         ((773, 82), "REV"), ((653, 62), "SCALE (A1)"), ((713, 62), "SHEET"), ((773, 62), "DATE"),
         ((653, 47), "DRAWN"), ((713, 47), "CHECKED"), ((773, 47), "APPROVED"),
         ((653, 183), "REV"), ((668, 183), "DATE"), ((698, 183), "DESCRIPTION"), ((808, 183), "BY")]
for (x_, y_), s_ in small:
    tb.append(tx(x_, y_, s_, 2.0, "TL"))
for k, (r_, d_, desc) in enumerate(REV_HISTORY):
    yy = 176 - k * 6
    for x_, s_ in ((653, r_), (668, d_), (698, desc), (808, "CC")):
        tb.append(tx(x_, yy, s_, 2.0, "TL"))
tb.append(tx(653, 41, "CLAUDE CODE", 2.5, "TL"))
tb.append(tx(713, 41, "NOT CHECKED", 2.5, "TL"))
tb.append(tx(773, 41, "-", 2.5, "TL"))
style("ENGB")
attdefs = [("PROJECT", (653, 134), 4.0), ("CLIENT", (653, 118), 3.0), ("TITLE1", (653, 100), 3.6),
           ("TITLE2", (653, 90), 3.6), ("DWGNO", (653, 68), 6.0), ("REV", (773, 68), 6.0),
           ("SCALE", (653, 52), 3.0), ("SHEET", (713, 52), 3.0), ("DATE", (773, 52), 3.0),
           ("STATUS", (741, 22), 4.0), ("MODELID", (653, 13), 1.8)]
for tag, (x_, y_), h_ in attdefs:
    tb.append(X("attdef", tag=tag, prompt=tag, default="-", at=[x_, y_], height=h_,
                justify="MC" if tag == "STATUS" else "BL")["handle"])
style("ENG")
X("block", name="TB-A1", base=[0, 0], handles=tb, keep="delete")

on("P-LEG")
na = [circ(0, 0, 9), pl([(0, 8), (-4, -6), (0, -3)], closed=True)]
na.append(pl([(0, 8), (4, -6), (0, -3)], closed=True))
na.append(hatch([na[1]], "SOLID")["handle"])
style("ENGB")
na.append(tx(0, 11, "N", 4, "BC"))
style("ENG")
X("block", name="NORTH", base=[0, 0], handles=na, keep="delete")

# ================================================================== LAYOUTS
SHEETS = [
    ("G-001", "COVER SHEET, DRAWING INDEX", "AND DESIGN BASIS", "AS SHOWN"),
    ("C-101", "GENERAL ARRANGEMENT", "PV PLANT LAYOUT", f"{ratio(SC_SITE)}, {ratio(SC_DET)}"),
    ("E-001", "SINGLE LINE DIAGRAM", "20 kV CONNECTION TO PV STRINGS", "NTS"),
    ("E-101", "CABLE ROUTING, TRENCHES", "AND EARTHING PLAN", f"{ratio(SC_SITE)}, {ratio(SC_TR)}"),
    ("E-102", "STRING MAP, WEST HALF", "MVS-A: INV-01 TO INV-09", ratio(SC_STR)),
    ("E-103", "STRING MAP, EAST HALF", "MVS-B: INV-10 TO INV-18", ratio(SC_STR)),
    ("E-201", "INVERTER, CABLE AND", "DESIGN CHECK SCHEDULES, BOM", "NTS"),
    ("E-202", "DC STRING CONNECTION", "DIAGRAM, ALL INVERTERS", "NTS"),
    ("S-101", "MOUNTING STRUCTURE", "SECTION, PLAN AND ROW SPACING", f"{ratio(SC_SEC)}, {ratio(SC_PLAN)}"),
]
SHEET_NO = {s[0]: i for i, s in enumerate(SHEETS)}


def new_sheet(no):
    i = SHEET_NO[no]
    _, t1, t2, scale = SHEETS[i]
    X("layout.new", name=no, viewport=False)
    X("layout.set", name=no)
    X("pagesetup", paper="A1", landscape=True, paperUnits="mm", device="CADCraft PDF", lineweights=True,
      plotStyleTable="None")
    on("TB")
    X("insert", name="TB-A1", at=[0, 0], attribs={
        "PROJECT": M["project"]["name"].upper(), "CLIENT": "DEMO - FICTIONAL SITE, YAZD PROVINCE",
        "TITLE1": t1, "TITLE2": t2, "DWGNO": f"{DWG}-{no}", "REV": REV, "SCALE": scale,
        "SHEET": f"{i + 1} OF {len(SHEETS)}", "DATE": REV_DATE,
        "STATUS": "PRELIMINARY - NOT FOR CONSTRUCTION",
        "MODELID": f"DESIGN MODEL {MODEL_ID} - {n_checks} CHECKS PASS"})


def vport(p1, p2, scale, center, freeze=(), colors=None, title=None, bar=None, frame=False, thaw=()):
    on("VPORT")
    v = X("mview", p1=list(p1), p2=list(p2))["viewports"][0]
    kw = {"handle": v, "scale": scale, "center": list(center), "locked": True}
    if freeze:
        kw["freeze"] = list(freeze)
    if thaw:
        kw["thaw"] = list(thaw)
    if colors:
        kw["colors"] = colors
    X("viewport.set", **kw)
    if frame:
        on("P-NOTE")
        rect(p1[0], p1[1], p2[0], p2[1])
    if title:
        on("P-NOTE")
        bold(p1[0] + 2, p1[1] - 2.5, title[0], 3.5, "TL")
        tx(p1[0] + 2, p1[1] - 8, title[1], 2.5, "TL")
    if bar:
        scalebar(p2[0] - bar[0] * bar[1] * scale - 12, p1[1] - 6, scale, *bar)
    return v


def notes_column(y_top, title, body, h=2.2):
    on("P-NOTE")
    bold(655, y_top, title, 3.0, "TL")
    return mt(655, y_top - 6, body, h, 172)


def legend(y_top, items, x0=655):
    """items: (layer, kind, label[, colour])"""
    on("P-LEG")
    bold(x0, y_top, "LEGEND", 3.0, "TL")
    y = y_top - 9
    for it in items:
        lay, kind, label = it[:3]
        col = it[3] if len(it) > 3 else None
        on(lay)
        if col:
            color(col)
        if kind == "line":
            ln((x0 + 2, y), (x0 + 22, y))
        elif kind == "rect":
            rect(x0 + 2, y - 2, x0 + 22, y + 2)
        elif kind == "solid":
            hatch([rect(x0 + 9, y - 1, x0 + 15, y + 1)], "SOLID")
        elif kind == "sand":
            hh = rect(x0 + 2, y - 2, x0 + 22, y + 2)
            on("C-ROAD-HATCH")
            hatch([hh], "AR-SAND", scale=0.08)
        elif kind == "hatch31":
            hatch([rect(x0 + 6, y - 2, x0 + 18, y + 2)], "ANSI31", scale=0.25)
        elif kind == "hatch37":
            hatch([rect(x0 + 6, y - 2, x0 + 18, y + 2)], "ANSI37", scale=0.25)
        elif kind == "circle":
            circ(x0 + 12, y, 2.2)
        elif kind == "pole":
            ln((x0 + 2, y), (x0 + 22, y))
            circ(x0 + 12, y, 1.2)
        elif kind == "gate":
            pl([(x0 + 6, y + 1.5), (x0 + 12, y - 1.5), (x0 + 18, y + 1.5)])
        elif kind == "blocks":
            for k in range(3):
                color(BLOCK_COLS[k])
                rect(x0 + 2 + k * 7, y - 2, x0 + 7 + k * 7, y + 2)
            color()
        elif kind == "bubble":
            ln((x0 + 6, y), (x0 + 18, y))
            circ(x0 + 4, y, 2.0)
            circ(x0 + 20, y, 2.0)
        elif kind == "detail":
            rect(x0 + 2, y - 2, x0 + 22, y + 2)
        elif kind == "callout":
            circ(x0 + 12, y, 2.6)
            bold(x0 + 12, y, "A", 2.4, "MC")
        elif kind == "cross":
            ln((x0 + 10, y), (x0 + 14, y))
            ln((x0 + 12, y - 2), (x0 + 12, y + 2))
        elif kind == "dash2":
            ln((x0 + 2, y - 1.2), (x0 + 22, y - 1.2))
            ln((x0 + 2, y + 1.2), (x0 + 22, y + 1.2))
        elif kind == "culvert":
            ln((x0 + 8, y - 1.2), (x0 + 16, y - 1.2))
            ln((x0 + 8, y + 1.2), (x0 + 16, y + 1.2))
        elif kind == "dot":
            hatch([circ(x0 + 12, y, 0.6)], "SOLID")
        elif kind == "fill":
            hatch([rect(x0 + 2, y - 2, x0 + 22, y + 2)], "SOLID")
        if col:
            color()
        on("P-LEG")
        tx(x0 + 27, y, label, 2.2, "ML")
        y -= 7
    return y


FRZ_COMMON = ["E-TRCH-LV", "E-TRCH-MV", "E-GRND", "E-DC", "G-ANNO-E", "G-SECT"]
FRZ_CIVIL = ["C-DRAIN", "G-ANNO-C"]
FRZ_DETAIL_ONLY = ["G-ANNO-D", "G-DIM-D"]
site_ctr = (XC - 4, 118)

# ---- G-001
new_sheet("G-001")
on("P-NOTE")
bold(30, 560, M["project"]["name"].upper(), 12, "TL")
tx(30, 543, f"{SUM['export_mw']:.1f} MWac EXPORT / {SUM['p_dc_mwp']:.3f} MWp GROUND-MOUNTED PV PLANT - BASIC DESIGN DRAWING SET", 5, "TL")
tx(30, 535, "Yazd Province, Iran (fictional parcel for demonstration). Generated automatically from the project design model.", 3, "TL")
vport((380, 358), (640, 520), SC_KEY, site_ctr,
      freeze=["E-PV-MODL", "G-GRID", "G-DIM", "G-ANNO", "E-PV-TXT", "G-DETAIL"] + FRZ_CIVIL + FRZ_COMMON + FRZ_DETAIL_ONLY,
      title=("KEY PLAN", sc(SC_KEY)), bar=(50, 2))
on("P-NOTE")
bold(30, 515, "PROJECT DATA", 3.5, "TL")
data_rows = [
    ["ITEM", "VALUE"],
    ["Location", f"{M['project']['location']}, {M['project']['lat']}° N {M['project']['lon']}° E"],
    ["Elevation / site area", f"{M['project']['elevation_m']} m / {S['area_ha']} ha"],
    ["Design temperatures", f"{SZ['t_min_c']:.0f} °C min (Voc, assumed record low), {M['climate']['t_max_amb_c']:.0f} °C max ambient"],
    ["Irradiation (TMY)", f"GHI {EN['ghi_kwh_m2']:,} kWh/m², POA {EN['poa_kwh_m2']:,} kWh/m² ({M['climate']['tmy_source']})"],
    ["Grid connection", f"{M['project']['grid']}, export limit {SUM['export_mw']} MW"],
    ["DC / AC capacity", f"{SUM['p_dc_mwp']} MWp / {SUM['p_ac_mw']} MW inverters: DC/AC {SUM['dc_ac_inv']} (inverter), {SUM['dc_ac_export']} (export)"],
    ["Modules", f"{SUM['n_modules']:,} x {MOD['pmax_w']} W bifacial TOPCon, {SUM['n_strings']} strings of {MPS}"],
    ["Structure", f"{SUM['n_tables']} fixed tables 2P, tilt {TILT:.0f}°, pitch {PITCH} m, GCR {G['gcr']}"],
    ["Inverters", f"{SUM['n_inverters']} x {INV_KW} kW string inverters, {INV['v_dc_max_v']} V, {INV['n_mppt']} MPPT"],
    ["MV", f"{len(stns)} x {MVD['tx_kva']} kVA 0.8/20 kV skids, 24 kV switchgear at POC"],
    ["Energy year 1 (P50 / P90)", f"{EN['p50_mwh']:,} / {EN['p90_mwh']:,} MWh"],
    ["Specific yield / PR", f"{EN['specific_yield']:,} kWh/kWp / PR {EN['pr']:.1%} (on POA; {EN['pr_excl_bifacial']:.1%} without rear gain)"],
]
grid_table(30, 508, [70, 270], data_rows, h=2.4, row_h=7)
bold(30, 405, "DRAWING INDEX", 3.5, "TL")
idx = [["DRAWING NO.", "TITLE", "SCALE", "REV"]] + [[f"{DWG}-{s[0]}", f"{s[1]} {s[2]}", s[3], REV] for s in SHEETS]
grid_table(30, 398, [55, 200, 45, 15], idx, h=2.3, row_h=6.0)
bold(30, 331, "WHAT HAS TO BE DESIGNED FOR A 5 MW PLANT - AND WHAT THIS SET COVERS", 3.5, "TL")
disc = [
    ["DISCIPLINE", "DELIVERABLES", "INPUTS NEEDED", "IN THIS SET", "AUTOMATION"],
    ["Site & survey", "Topo survey, cadastre, geotech + soil chemistry, hydrology/flood, land allocation (Natural Resources)", "Field survey, boreholes, rainfall", "Assumed", "Field work; import scripted"],
    ["Layout & stringing", "Array layout, setbacks, row pitch, roads, fire breaks, inverter blocks, string map", "Boundary, topo, module & inverter data", "C-101, E-102/103, S-101", "Scripted"],
    ["Energy yield", "Hourly simulation, loss tree, P50/P90, clipping and export limit", "TMY weather, layout, losses", "G-001, E-201", "Scripted (pvlib)"],
    ["DC electrical", "String sizing, fusing check, DC cables, SPD, isolation", "Datasheets, design temperatures", "E-001, E-201, E-202", "Scripted"],
    ["AC / MV electrical", "LV cables, transformers, RMU, MV switchgear, aux supply, DC battery", "Blocks, grid voltage, cable data", "E-001, E-101, E-201", "Scripted"],
    ["Grid connection", "POC, metering, protection settings, short-circuit / load-flow / PQ study", "Distribution co. network data", "Assumed values", "Scripted study, utility approves"],
    ["Earthing & lightning", "Earth grid (IEEE 80), bonding, LPS risk (IEC 62305-2), SPD coordination", "Soil resistivity test", "Concept (E-101)", "Scripted after tests"],
    ["Civil", "Grading, drainage and culverts, roads, fence, trenches, pads, sand-drift protection", "Topo, geotech, hydrology", "Concept (C-101, E-101)", "Scripted + engineer"],
    ["Structural", "Mounting and piles: Topic 6 wind, Standard 2800 seismic, corrosion", "Geotech, pile tests, wind data", "Concept (S-101)", "Vendor tool + engineer"],
    ["Buildings & aux", "Control building, water tanks, lighting, HVAC, aux power", "Owner brief", "Shown, not designed", "Templates"],
    ["SCADA & security", "Plant controller, monitoring, telemetry to distribution co., CCTV, intrusion", "Utility SCADA requirements", "PPC on E-001 only", "Templates + engineer"],
    ["Documents & permits", "Calc book, specs, BOM, SATBA / Tavanir / DoE, water-use permit, IFC, as-built", "All of the above", "Schedules + BOM", "AI drafts, engineer signs"],
    ["Commissioning", "IEC 62446-1 test plan and sheets, handover dossier", "As-built data", "Not included", "Forms scripted, tests on site"],
]
grid_table(30, 324, [40, 250, 105, 50, 75], disc, h=2.1, row_h=6.2)
bold(30, 229, "MONTHLY ENERGY, P50 YEAR 1 (MWh)", 3.5, "TL")
on("P-LEG")
base_y, bar_w, k_ = 120.0, 17.0, 0.075
ln((30, base_y), (30 + 12 * 24 + 6, base_y))
for mi, val in enumerate(EN["monthly_mwh"]):
    x0 = 36 + mi * 24
    color("70,110,170")
    hatch([rect(x0, base_y, x0 + bar_w, base_y + val * k_)], "SOLID")
    color()
    tx(x0 + bar_w / 2, base_y + val * k_ + 2, f"{val:,.0f}", 2.0, "BC")
    tx(x0 + bar_w / 2, base_y - 3, "JFMAMJJASOND"[mi], 2.4, "TC")
mt(340, 222, f"ANNUAL P50: {EN['p50_mwh']:,} MWh\\PP90 (1 YEAR, σ {EN['sigma']:.0%}): {EN['p90_mwh']:,} MWh\\P"
   f"SPECIFIC YIELD: {EN['specific_yield']:,} kWh/kWp\\PPR: {EN['pr']:.1%} INCL. REAR GAIN, {EN['pr_excl_bifacial']:.1%} WITHOUT\\P"
   f"CLIPPING: EXPORT LIMIT {EN['export_clipping_mwh']} MWh, INVERTERS {EN['inverter_clipping_mwh']} MWh\\P"
   f"ROW SHADING {EN['near_shading_loss']:.1%}, REAR GAIN +{EN['bifacial_gain']:.1%} (INFINITE-SHEDS VIEW FACTORS)\\P"
   f"TMY: {M['climate']['tmy_source']}", 2.6, 280)
check_line = f"{n_checks} DESIGN RULE CHECKS, ALL PASSING (E-201); MODEL {MODEL_ID} IN EVERY TITLE BLOCK"
notes_column(575, "GENERAL NOTES",
             "1. ALL DIMENSIONS IN METRES UNLESS NOTED. LOCAL GRID; TIE TO UTM ZONE 40N AFTER SURVEY.\\P"
             "2. STANDARDS: IEC 62548-1, IEC 60364-7-712, IEC 60364-5-52, IEC 60909, IEC 62271, IEC 60076, "
             "IEC 62446-1, IEC 61215/61730, IEC 62109, IEC 62116, IEC 62305; NATIONAL BUILDING REGULATIONS "
             "TOPICS 6 (LOADS), 7 (FOUNDATIONS), 9 (CONCRETE), 10 (STEEL) AND 13 (ELECTRICAL); STANDARD 2800.\\P"
             "3. MODULE AND INVERTER ARE GENERIC DATASHEETS. RERUN THE DESIGN MODEL WITH THE PURCHASED EQUIPMENT.\\P"
             "4. GRID FAULT LEVEL, POC LOCATION, OHL ROUTE AND PROTECTION SETTINGS ARE ASSUMPTIONS UNTIL THE "
             "DISTRIBUTION COMPANY ISSUES ITS CONNECTION STUDY. FLOOD LEVELS, DRAINAGE AND SOIL DATA ARE ASSUMED "
             "UNTIL THE HYDROLOGY STUDY AND GEOTECHNICAL REPORT.\\P"
             f"5. EVERY NUMBER IN THIS SET COMES FROM THE PROJECT DESIGN MODEL: {check_line}. "
             "THE DRAWINGS ARE REBUILT FROM THE MODEL, NOT EDITED BY HAND.\\P"
             "6. THIS IS A DEMONSTRATION OF AUTOMATED DESIGN. IT HAS NOT BEEN CHECKED OR SIGNED BY A LICENSED ENGINEER.")
X("insert", name="NORTH", at=[628, 505], scale=1.0)

# ---- C-101
new_sheet("C-101")
vport((25, 254), (646, 580), SC_SITE, site_ctr, freeze=FRZ_COMMON + FRZ_DETAIL_ONLY)
on("P-NOTE")
bold(30, 252, "PV PLANT LAYOUT", 3.5, "TL")
tx(95, 252, sc(SC_SITE), 2.5, "TL")
scalebar(130, 248.5, SC_SITE, 25, 4)
vport(*DET_VP, DET_SCALE, det_c,
      freeze=["G-GRID", "G-ANNO", "G-DIM", "E-PV-TXT", "G-DETAIL"] + FRZ_CIVIL + [f for f in FRZ_COMMON if f != "E-GRND"],
      title=("DETAIL A - CENTRAL ROAD AND MV STATIONS", sc(DET_SCALE)), bar=(5, 4), frame=True)
X("insert", name="NORTH", at=[628, 560], scale=1.0)
on("P-NOTE")
bold(450, 230, "BLOCK SUMMARY", 3.0, "TL")
rows = [["BLOCK", "MV", "TABLES", "kWp"]] + [[i["tag"], i["station"], str(i["tables"]),
                                              fmt(i["strings"] * SZ["string_kwp"], 2)] for i in invs]
rows.append(["TOTAL", "", str(SUM["n_tables"]), fmt(sum(i["strings"] * SZ["string_kwp"] for i in invs), 2)])
grid_table(450, 224, [45, 25, 40, 50], rows, h=2.0, row_h=5.0, just=["L", "C", "R", "R"], bold_last=True)
SITE_LEGEND = [
    ("C-PROP", "line", "SITE BOUNDARY (PARCEL)"), ("C-FENC", "line", "FENCE 2.4 m CHAIN-LINK"),
    ("C-FENC", "gate", "GATE 6 m"),
    ("C-SETB", "line", f"ARRAY SETBACK {LI['array_setback_m']:.0f} m"),
    ("C-ROAD", "sand", "GRAVEL ROAD"), ("C-EXST", "dash2", "EXISTING ACCESS ROAD (ASSUMED)"),
    ("C-DRAIN", "line", "CUT-OFF DITCH (DRAINAGE)"), ("C-DRAIN", "culvert", "CULVERT UNDER ROAD"),
    ("E-PV-TABL", "rect", f"PV TABLE 2P x {MPS} ({2 * MPS} MODULES)"),
    ("E-PV-BLK", "blocks", f"INVERTER BLOCK, ONE COLOUR EACH ({M['plant']['tables_per_inverter']} TABLES)"),
    ("E-INV", "solid", f"STRING INVERTER {INV_KW} kW, ON REAR POSTS"),
    ("E-MVS", "hatch31", "MV STATION SKID"), ("A-BLDG", "hatch37", "MV SWITCHGEAR & CONTROL BUILDING"),
    ("A-BLDG", "circle", "WATER TANK"), ("E-UTIL", "pole", "20 kV OHL (EXISTING) AND POLES"),
    ("G-DETAIL", "detail", "DETAIL WINDOW"), ("G-DETAIL", "callout", "DETAIL CALLOUT (DETAIL A, THIS SHEET)"),
    ("G-GRID", "cross", "LOCAL GRID, 50 m"), ("E-GRND", "line", "EARTH RING Cu 50 mm² (DETAIL A ONLY)"),
]
y_ = legend(575, SITE_LEGEND)
y_ = notes_column(y_ - 3, "NOTES",
                  f"1. {SUM['n_tables']} TABLES, {SUM['n_modules']:,} MODULES, {SUM['p_dc_mwp']} MWp, {SUM['n_inverters']} INVERTERS.\\P"
                  f"2. ROW PITCH {PITCH} m: SHADE-FREE 21 DEC 09:00-15:00 NEEDS {G['pitch_min_m']} m; "
                  f"{G['aisle_m']} m AISLE FOR THE CLEANING TRUCK.\\P"
                  f"3. ROADS: SPINE {RW:.0f} m, PERIMETER {LI['perimeter_road_w_m']:.0f} m, GRAVEL 200 mm ON COMPACTED SUBGRADE. "
                  "THE PERIMETER ROAD DOUBLES AS A FIRE BREAK.\\P"
                  "4. DRAINAGE IS CONCEPTUAL: UPHILL SIDE, DITCH SIZE, CULVERTS AND SCOUR PROTECTION AT PILES FROM THE HYDROLOGY STUDY.\\P"
                  "5. BOUNDARY POINTS BELOW ARE ILLUSTRATIVE; USE THE TITLE DEED COORDINATES.")
on("P-NOTE")
bold(450, 112, "BOUNDARY POINTS (LOCAL GRID, m)", 3.0, "TL")
prow = [["POINT", "E", "N"]] + [[f"P{k + 1}", fmt(x, 2), fmt(y, 2)] for k, (x, y) in enumerate(S["boundary"])]
grid_table(450, 106, [40, 60, 60], prow, h=2.0, row_h=5.0, just=["L", "R", "R"])

# ---- E-001: single line diagram, drawn on the sheet in paper mm
new_sheet("E-001")


def cb(x, y, label=None, left=False, h=2.2):
    """Circuit breaker: square with a cross. Occupies y-3..y+3."""
    on("E-SLD")
    rect(x - 3, y - 3, x + 3, y + 3)
    ln((x - 3, y - 3), (x + 3, y + 3))
    ln((x - 3, y + 3), (x + 3, y - 3))
    if label:
        on("E-SLD-TXT")
        tx(x + (-5 if left else 5), y, label, h, "MR" if left else "ML")


def ds(x, y, label=None, left=False, lbs=False):
    """Disconnector / load-break switch: open blade. Occupies y-3..y+3."""
    on("E-SLD")
    ln((x - 1.8, y + 3), (x + 1.8, y + 3))
    ln((x, y - 3), (x + 3.2, y + 2.4))
    if lbs:
        circ(x, y + 3, 0.8)
    if label:
        on("E-SLD-TXT")
        tx(x + (-5 if left else 5), y, label, 2.2, "MR" if left else "ML")


def earth(x, y):
    on("E-SLD")
    for k, w_ in enumerate((4.0, 2.6, 1.2)):
        ln((x - w_ / 2, y - k * 1.0), (x + w_ / 2, y - k * 1.0))


def es(x, y, d=-1):
    """Earthing switch on a branch to the side d (-1 left, +1 right)."""
    on("E-SLD")
    xe = x + d * 7
    ln((x, y), (xe, y))
    ln((xe, y), (xe, y - 1.5))
    ln((xe, y - 6.5), (xe + 2.8 * d, y - 1.8))
    ln((xe - 1.5, y - 1.5), (xe + 1.5, y - 1.5))
    ln((xe, y - 6.5), (xe, y - 8))
    earth(xe, y - 8)


def sa(x, y, d=1):
    """Surge arrester on a branch to the side d."""
    on("E-SLD")
    xa = x + d * 8
    ln((x, y), (xa, y))
    ln((xa, y), (xa, y - 2))
    rect(xa - 1.4, y - 7, xa + 1.4, y - 2)
    ln((xa, y - 2.5), (xa, y - 6))
    X("solid", points=[[xa, y - 6.5], [xa - 0.8, y - 5], [xa + 0.8, y - 5]])
    ln((xa, y - 7), (xa, y - 8))
    earth(xa, y - 8)


def ct_(x, y):
    on("E-SLD-THIN")
    circ(x, y, 1.8)


def vt(x, y, d=1, label=None, fuse=False):
    on("E-SLD")
    xv = x + d * 10
    ln((x, y), (xv, y))
    if fuse:
        rect(x + d * 3.5 - 1.6, y - 0.8, x + d * 3.5 + 1.6, y + 0.8)
    ln((xv, y), (xv, y - 2))
    circ(xv, y - 4.2, 2.2)
    circ(xv, y - 7.4, 2.2)
    if label:
        on("E-SLD-TXT")
        mt(xv + d * 4, y - 3, label, 2.0, 60, "TL" if d > 0 else "TR")


def tx_sym(x, y, label, left=False):
    on("E-SLD")
    circ(x, y + 4, 6)
    circ(x, y - 4, 6)
    on("E-SLD-TXT")
    if left:
        mt(x - 9, y + 6, label, 2.2, 45, "TR")
    else:
        mt(x + 9, y + 6, label, 2.2, 60)


def inv_sym(cx, cy, w=14, h=16):
    on("E-SLD")
    rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    ln((cx - w / 2, cy - h / 2), (cx + w / 2, cy + h / 2))
    on("E-SLD-TXT")
    tx(cx - w / 2 + 1.8, cy + h / 2 - 3.5, "~", 3, "ML")
    tx(cx + w / 2 - 1.8, cy - h / 2 + 3, "=", 3, "MR")


def box_txt(x0, y0, x1, y1, text, h=2.0, dashed=False):
    on("E-SLD-COM" if dashed else "E-SLD-THIN")
    rect(x0, y0, x1, y1)
    on("E-SLD-TXT")
    mt((x0 + x1) / 2, (y0 + y1) / 2, text, h, x1 - x0 - 2, "MC")


on("E-SLD-TXT")
bold(335, 568, f"SINGLE LINE DIAGRAM - {SUM['export_mw']:.1f} MWac EXPORT / {SUM['p_dc_mwp']:.3f} MWp", 5, "MC")
# grid, tap pole, POC
XP = 335
on("E-SLD")
pl([(185, 548), (485, 548)], width=0.8)
on("E-SLD-TXT")
tx(XP, 552, f"REGIONAL DISTRIBUTION CO. 20 kV NETWORK, 50 Hz - Sk'' {MVD['sk_grid_mva']:.0f} MVA (ASSUMED, TO BE CONFIRMED)", 2.5, "BC")
on("E-SLD")
ln((XP, 548), (XP, 537))
ds(XP, 534, "TAP POLE LOAD-BREAK SWITCH", lbs=True)
sa(XP, 541, d=-1)
poc_cbl = MVD["mv"][-1]
ln((XP, 531), (XP, 503))
on("E-SLD-TXT")
tx(XP + 4, 522, f"UG CABLE {poc_cbl['cable']}", 2.2, "ML")
tx(XP + 4, 517, f"TAP POLE RISER -> POC, L = {poc_cbl['length_m']} m", 2.2, "ML")
sa(XP, 512, d=1)
on("E-SLD-COM")
ln((XP - 60, 500), (XP + 60, 500))
on("E-SLD-TXT")
bold(XP + 62, 500, "POC - OWNERSHIP BOUNDARY", 2.4, "ML")
on("E-SLD")
ln((XP, 503), (XP, 492))
ds(XP, 489, "Q0 INCOMING DISCONNECTOR")
es(XP, 495, d=-1)
ln((XP, 486), (XP, 462))
ct_(XP, 480)
vt(XP, 472, d=1, label=f"VT {MVD['vt_ratio']}, HRC FUSES\\P2 x cl. 0.2 (M1, M2) + OPEN DELTA (59N)", fuse=True)
on("E-SLD-TXT")
tx(XP - 4, 481, f"CT {MVD['ct_ratio']}, 3 CORES:", 2.2, "MR")
tx(XP - 4, 477, "2 x cl. 0.2S (M1, M2), cl. 0.5 (PPC)", 2.0, "MR")
# main and check meters: each on its own CT core and VT winding
MX0 = XP + 110
on("E-SLD-THIN")
pl([(XP + 1.8, 480), (MX0 + 32, 480), (MX0 + 32, 478)])
ln((MX0 + 6, 480), (MX0 + 6, 478))
pl([(XP + 10, 462.6), (MX0 + 38, 462.6), (MX0 + 38, 466)])
pl([(MX0 + 12, 462.6), (MX0 + 12, 466)])
for k, lab in enumerate(("M1 MAIN", "M2 CHECK")):
    mx0 = MX0 + k * 26
    rect(mx0, 466, mx0 + 22, 478)
    on("E-SLD-TXT")
    tx(mx0 + 11, 474, "kWh", 2.4, "MC")
    tx(mx0 + 11, 469, lab, 2.0, "MC")
    on("E-SLD-THIN")
on("E-SLD-TXT")
mt(MX0 + 54, 478, "BI-DIRECTIONAL, CL. 0.2S,\\PREMOTE READING BY THE\\PDISTRIBUTION CO.\\PPPC MEASURES ON ITS OWN\\PCT/VT CORE (CL. 0.5)", 2.0, 60)
cb(XP, 459, f"Q1 INCOMER VCB 630 A")
ln((XP, 456), (XP, 438))
ct_(XP, 449)
on("E-SLD-TXT")
tx(XP + 4, 449, f"CT {MVD['ct_prot']} (PROTECTION)", 2.0, "ML")
# POC relay: CT and VT inputs drawn to it
RLX0, RLY0 = 196, 500
box_txt(RLX0, RLY0, RLX0 + 34, RLY0 + 13, "POC RELAY\\PTRIPS Q1", h=2.2)
on("E-SLD-THIN")
pl([(XP - 1.8, 449), (RLX0 + 10, 449), (RLX0 + 10, RLY0)])
pl([(RLX0 + 24, RLY0), (RLX0 + 24, 490)])
X("solid", points=[[RLX0 + 24, RLY0], [RLX0 + 23, RLY0 - 3], [RLX0 + 25, RLY0 - 3]])
on("E-SLD-TXT")
tx(RLX0 + 11, 480, "I", 2.0, "ML")
tx(RLX0 + 25, 489, "U: FROM VT (STAR + OPEN DELTA)", 2.0, "TL")
mt(60, 532, "POC PROTECTION RELAY (Q1):\\P50/51, 50N/51N, 27/59, 59N (OPEN-DELTA VT),\\P81O/81U, df/dt, VECTOR SHIFT\\P"
   f"EXPORT LIMIT {SUM['export_mw']:.1f} MW BY THE PPC\\PSETTINGS FROM THE DISTRIBUTION CO. GRID STUDY", 2.2, 130)
# MV busbar
on("E-SLD")
pl([(75, 438), (595, 438)], width=0.8)
on("E-SLD-TXT")
tx(77, 441, f"MV SWITCHGEAR 24 kV, 630 A, {MVD['mv_swg_ka']} kA {MVD['mv_fault_s']:.0f} s (IEC 62271-200), IN CONTROL BUILDING", 2.5, "BL")
# aux feeder, DC battery, PPC in the gap between the station boxes
AXX = 325
on("E-SLD")
ln((AXX, 438), (AXX, 429))
cb(AXX, 426, "Q4 AUX", left=True)
ln((AXX, 423), (AXX, 414))
tx_sym(AXX, 404, f"AUX TX\\P20/0.4 kV\\P{MVD['aux_tx_kva']} kVA")
ln((AXX, 394), (AXX, 386))
pl([(AXX - 16, 386), (AXX + 16, 386)], width=0.5)
on("E-SLD-TXT")
mt(AXX, 382, "AUX LV BOARD 400/230 V:\\PSCADA, CCTV, LIGHTING,\\PWATER PUMPS, UPS", 2.0, 46, "TC")
box_txt(288, 330, 362, 352, "110 V DC BATTERY + CHARGER\\P(MV SWITCHGEAR TRIP SUPPLY)")
box_txt(288, 300, 362, 322, "PPC / SCADA\\P(EXPORT LIMIT, Q CONTROL)", dashed=True)
on("E-SLD-COM")
pl([(288, 311), (279, 311)])
pl([(362, 311), (371, 311)])
on("E-SLD-THIN")
pl([(300, 352), (300, 424)])
X("solid", points=[[300, 427], [298.8, 423.5], [301.2, 423.5]])
on("E-SLD-TXT")
tx(298.5, 360, "110 V DC TO Q1-Q4 TRIP / CLOSE COILS", 2.0, "BL", rot=90)

cab_by = cab_lv
for k, st in enumerate(stns):
    fx = 175 if k == 0 else 475
    mvc = MVD["mv"][k]
    bx = fx - 100
    on("E-SLD")
    ln((fx, 438), (fx, 429))
    cb(fx, 426, f"Q{2 + k} FEEDER {st['tag'][-1]} VCB 630 A", left=(k == 0))
    ln((fx, 423), (fx, 338))
    ct_(fx, 416)
    on("E-SLD-TXT")
    j_, dx_ = ("MR", -4) if k == 0 else ("ML", 4)
    tx(fx + dx_, 413, f"CT {MVD['ct_feeder']} + CORE-BALANCE CT", 2.0, j_)
    tx(fx + dx_, 409, "50/51, 50N/51N", 2.0, j_)
    es(fx, 402, d=1 if k == 0 else -1)
    tx(fx + dx_, 380, mvc["cable"], 2.2, j_)
    tx(fx + dx_, 375, f"L = {mvc['length_m']} m, Ib = {mvc['i_a']} A", 2.2, j_)
    on("E-SLD-THIN")
    pl([(bx, 120), (bx + 200, 120), (bx + 200, 338), (bx, 338)], closed=True)
    on("E-SLD-TXT")
    bold(bx + 3, 335, f"{st['tag']} (OUTDOOR SKID)", 2.8, "TL")
    sa(fx, 334, d=1 if k == 0 else -1)
    on("E-SLD")
    ln((fx, 338), (fx, 329))
    ds(fx, 326, "RMU CABLE SWITCH" if k == 1 else None, left=False, lbs=True)
    if k == 0:
        on("E-SLD-TXT")
        tx(fx - 5, 326, "RMU CABLE SWITCH", 2.2, "MR")
    on("E-SLD")
    ln((fx, 323), (fx, 316))
    cb(fx, 313)
    on("E-SLD-TXT")
    mt(fx + (-6 if k == 0 else 6), 316, "RMU VCB, SELF-POWERED RELAY\\P50/51, 50N/51N\\PTX PROTECTION: TEMP. + DGPT2 TRIP", 2.0, 70, "TR" if k == 0 else "TL")
    on("E-SLD")
    ln((fx, 310), (fx, 302))
    tx_sym(fx, 292, f"{MVD['tx_kva']} kVA ONAN\\P20 / 0.8 kV {MVD['tx_vector'].split(' ')[0]}\\Puk {MVD['tx_uk'] * 100:.0f} %")
    ln((fx, 282), (fx, 279))
    cb(fx, 276, f"LV INCOMER ACB {MVD['lv_busbar_a']} A", left=True, h=2.0)
    ln((fx, 273), (fx, 262))
    pl([(fx - 95, 262), (fx + 95, 262)], width=0.8)
    on("E-SLD-TXT")
    tx(fx - 95, 263.5, f"LV BOARD 800 V, {MVD['lv_busbar_a']} A", 2.0, "BL")
    tx(fx + 95, 263.5, f"{MVD['lv_board_ka']} kA / {MVD['lv_board_peak_ka']} kA PEAK (Ik'' {MVD['ik_lv_ka']} kA)", 2.0, "BR")
    on("E-SLD")
    for xb_, lab in ((fx - 62, f"SKID AUX\\P{MVD['skid_aux_kva']} kVA"), (fx + 18, "IMD\\P(IT SYSTEM)")):
        ln((xb_ + 9, 262), (xb_ + 9, 269))
        box_txt(xb_, 269, xb_ + 18, 281, lab, h=2.0)
    st_invs = [i for i in invs if i["station"] == st["tag"][-1]]
    n_i = len(st_invs)
    step = min(20.0, 170.0 / max(n_i - 1, 1))
    for j, inv in enumerate(st_invs):
        ix = fx - step * (n_i - 1) / 2 + j * step
        cl = cab_by[inv["tag"]]
        on("E-SLD")
        ln((ix, 262), (ix, 256.5))
        rect(ix - 2, 252.5, ix + 2, 256.5)
        ln((ix - 2, 252.5), (ix + 2, 256.5))
        ln((ix - 2, 256.5), (ix + 2, 252.5))
        ln((ix, 252.5), (ix, 230))
        on("E-SLD-TXT")
        tx(ix + 1.0, 246, cl["size"].replace(" trefoil", "").replace("3x(1x", "3(1x"), 2.0, "ML")
        tx(ix + 1.0, 241.5, f"{cl['length_m']} m", 2.0, "ML")
        inv_sym(ix, 222)
        on("E-SLD")
        ln((ix, 214), (ix, 196))
        ln((ix - 4, 196), (ix + 4, 196))
        for q in (-4, 0, 4):
            ln((ix + q, 196), (ix + q, 186))
            rect(ix + q - 1.4, 178, ix + q + 1.4, 186)
        on("E-SLD-TXT")
        bold(ix, 175, inv["tag"], 2.0, "TC")
        tx(ix, 171, f"{INV_KW} kW", 2.0, "TC")
        tx(ix, 167, f"{inv['strings']} STR", 2.0, "TC")
    on("E-SLD-COM")
    pl([(279 if k == 0 else 371, 311), (bx + 200 if k == 0 else bx, 311)])
    on("E-SLD-TXT")
    spi = INV["n_mppt"] * INV["inputs_per_mppt"]
    mt(bx + 3, 158, f"EACH INVERTER: {INV['n_mppt']} MPPT x {INV['inputs_per_mppt']} STRINGS = {spi} STRINGS (STRING IDs ON E-202)\\P"
       f"MCCB {INV['lv_breaker_frame_a']} A FRAME, {INV['lv_breaker_ue_v']} V AC, Icu {INV['lv_breaker_icu_ka']} kA, Ir {INV['lv_breaker_ir_a']} A\\P"
       f"STRING = {MPS} MODULES x {MOD['pmax_w']} W = {SZ['string_kwp']:.2f} kWp\\P"
       f"INVERTER DC = {KWP_INV:.2f} kWp, DC/AC {KWP_INV / INV_KW:.2f}\\P"
       f"DC CABLE H1Z2Z2-K 1x6 mm² Cu, LEAPFROG WIRING\\P"
       f"NO STRING FUSES: (Np-1)·1.25·Isc = {SZ['reverse_current_a']} A <= {MOD['max_series_fuse_a']} A\\P"
       f"Voc({SZ['t_min_c']:.0f} °C) = {SZ['voc_cold_v']} V <= {INV['v_dc_max_v']} V", 2.1, 194)

on("E-SLD-TXT")
mt(40, 112, "NOTES\\P"
   f"1. PLANT EXPORT LIMITED TO {SUM['export_mw']:.1f} MW AT POC BY THE POWER PLANT CONTROLLER; Q CAPABILITY 0.95 LEAD/LAG (TO BE CONFIRMED WITH DISTRIBUTION CO.).\\P"
   f"2. FAULT LEVEL AT POC ASSUMED {MVD['sk_grid_mva']:.0f} MVA (Ik'' = {MVD['ik_mv_ka']} kA). REPLACE WITH DISTRIBUTION CO. DATA BEFORE PROTECTION SETTINGS.\\P"
   "3. 800 V LV SIDE: IT SYSTEM PER INVERTER MANUFACTURER (NEUTRAL NOT DISTRIBUTED), INSULATION MONITORING ON EACH LV BOARD. DC SIDE FLOATING, MONITORED IN INVERTERS.\\P"
   "4. TRANSFORMERS: ALTITUDE 1,300 m, AMBIENT 45 °C - TEMPERATURE-RISE CORRECTION PER IEC 60076-2 TO BE SPECIFIED.\\P"
   "5. SURGE ARRESTERS AT TAP POLE, POC CABLE END AND EACH RMU CABLE END; SPD TYPE 1+2 ON LV BOARDS, TYPE 2 DC IN INVERTERS.\\P"
   "6. ANTI-ISLANDING PER IEC 62116 IN INVERTERS PLUS POC RELAY FUNCTIONS ABOVE.", 2.2, 560)
# legend
on("P-LEG")
bold(655, 575, "LEGEND", 3.0, "TL")
LX, yy = 663, 563


def leg_label(s):
    on("P-LEG")
    tx(682, yy, s, 2.2, "ML")


cb(LX, yy); leg_label("CIRCUIT BREAKER (VCB, ACB, MCCB)"); yy -= 11
ds(LX, yy); leg_label("DISCONNECTOR"); yy -= 11
ds(LX, yy, lbs=True); leg_label("LOAD-BREAK SWITCH"); yy -= 13
es(LX + 7, yy + 4, d=-1); leg_label("EARTHING SWITCH"); yy -= 15
sa(LX - 8, yy + 4, d=1); leg_label("SURGE ARRESTER"); yy -= 13
tx_sym(LX, yy - 2, ""); leg_label("TRANSFORMER (2 WINDINGS)"); yy -= 18
ct_(LX, yy); leg_label("CURRENT TRANSFORMER"); yy -= 9
vt(LX - 10, yy + 3, d=1); leg_label("VOLTAGE TRANSFORMER"); yy -= 15
inv_sym(LX, yy); leg_label("INVERTER DC/AC"); yy -= 13
on("E-SLD"); rect(LX - 1.4, yy - 4, LX + 1.4, yy + 4); leg_label(f"PV STRING ({MPS} MODULES)"); yy -= 11
on("E-SLD-THIN"); rect(LX - 7, yy - 4, LX + 7, yy + 4); on("E-SLD-TXT"); tx(LX, yy, "kWh", 2.0, "MC"); leg_label("ENERGY METER"); yy -= 10
on("E-SLD"); pl([(LX - 7, yy), (LX + 7, yy)], width=0.8); leg_label("BUSBAR"); yy -= 8
on("E-SLD-COM"); ln((LX - 7, yy), (LX + 7, yy)); leg_label("COMMUNICATION / OWNERSHIP BOUNDARY"); yy -= 6
n_st = MVD["n_inv_per_station"]
notes_column(yy - 4, "KEY DATA",
             f"Transformers: {len(stns)} x {MVD['tx_kva']} kVA, uk {MVD['tx_uk'] * 100:.0f} % (IEC 60076-5 min {MVD['tx_uk_min'] * 100:.0f} %); "
             f"required {max(MVD['s_required_kva'].values())} kVA ({max(n_st.values())} x {INV['s_max_kva']} kVA).\\P"
             f"Ik'' at POC {MVD['ik_mv_ka']} kA (assumed grid); at 800 V board {MVD['ik_lv_ka']} kA, ip {MVD['ip_lv_ka']} kA -> "
             f"{MVD['lv_board_ka']} kA / {MVD['lv_board_peak_ka']} kA peak board.\\P"
             f"MV cable sized to the switchgear rating, {MVD['mv_swg_ka']} kA {MVD['mv_fault_s']:.0f} s: {MVD['mv_min_mm2']} mm² Al minimum -> "
             f"{MVD['mv_size_mm2']} mm² used; {MVD['mv_screen']}.\\P"
             f"Export current at {SUM['export_mw']:.1f} MW, pf 0.95: {MVD['poc_export_a']} A -> CT {MVD['ct_ratio']}.\\P"
             f"String: Voc({SZ['t_min_c']:.0f} °C) {SZ['voc_cold_v']} V, Vmp({SZ['t_cell_hot_c']:.0f} °C cell) {SZ['vmp_hot_v']} V, "
             f"allowed length {SZ['n_min']}-{SZ['n_max']} modules.", h=2.1)

# ---- E-101
new_sheet("E-101")
grey = {"E-PV-TABL": "200,200,200", "E-INV": "120,120,120", "C-ROAD-HATCH": "230,230,230", "E-MVS": "150,150,150", "A-BLDG": "150,150,150"}
vport((25, 254), (646, 580), SC_SITE, site_ctr, freeze=["E-PV-MODL", "E-PV-BLK", "G-DIM", "G-DETAIL"] + FRZ_CIVIL + FRZ_DETAIL_ONLY, colors=grey)
on("P-NOTE")
bold(30, 252, "CABLE ROUTING AND EARTHING PLAN", 3.5, "TL")
tx(150, 252, sc(SC_SITE), 2.5, "TL")
scalebar(185, 248.5, SC_SITE, 25, 4)
X("insert", name="NORTH", at=[628, 560], scale=1.0)
T1, T2 = SECTIONS
vport((25, 50), (330, 225), SC_TR, (T1["ox"] + T1["w"] / 2 + 1.25, TY0 - 0.5), frame=True,
      title=(f"SECTION T1 - LV TRENCH BESIDE THE ROAD ({T1['n']} CIRCUITS)", sc(SC_TR)), bar=(0.25, 4))
vport((341, 50), (646, 225), SC_TR, (T2["ox"] + T2["w"] / 2 + 1.25, TY0 - 0.62), frame=True,
      title=("SECTION T2 - MV TRENCH, ROAD SIDE OF T1", sc(SC_TR)), bar=(0.25, 4))
y_ = legend(575, [("E-TRCH-LV", "line", "LV AC TRENCH T1 (ONE CIRCUIT PER INVERTER)"), ("E-TRCH-MV", "line", "MV TRENCH T2"),
                  ("E-DC", "line", "DC STRING CABLE ROUTE (UNDER TABLES, DUCT IN AISLES)"),
                  ("E-GRND", "line", "EARTH RING Cu 50 mm²"), ("E-UTIL", "pole", "20 kV OHL (EXISTING)"),
                  ("E-PV-TABL", "rect", "PV TABLE (GREYED)", "200,200,200"), ("E-INV", "solid", "INVERTER", "120,120,120"),
                  ("E-MVS", "hatch31", "MV STATION", "150,150,150"), ("A-BLDG", "hatch37", "CONTROL BUILDING", "150,150,150"),
                  ("G-SECT", "bubble", "SECTION CUT (T1, T2: THIS SHEET)")])
rows = [["CABLE", "SIZE Al", "L m", "n", "Iz A", "VD %"]] + [
    [c_["from"], c_["size"].replace(" trefoil", ""), str(c_["length_m"]), str(c_["n_group"]), str(c_["iz_a"]), f"{c_['vd_pct']:.2f}"]
    for c_ in M["cables"]["lv"]]
on("P-NOTE")
bold(655, y_ - 3, "LV AC CABLES (XLPE 0.6/1 kV)", 3.0, "TL")
yb = grid_table(655, y_ - 9, [26, 46, 20, 14, 22, 22], rows, h=2.0, row_h=5.0, just=["L", "L", "R", "R", "R", "R"])
d_ = M["cables"]["lv_derating"]
notes_column(yb - 5, "CABLE ROUTING RULES APPLIED BY THE MODEL",
             f"- DC: H1Z2Z2-K 1x6 mm² Cu FROM EACH STRING END TO ITS INVERTER, CLIPPED UNDER THE TABLES, LEAPFROG WIRING "
             f"(NO LOOP AREA), AISLE CROSSINGS IN HDPE DUCT. LONGEST RUN {M['cables']['dc_max_m']} m, MAX VD {M['cables']['dc_vd_max_pct']} %.\\P"
             "- LV AC: ONE CIRCUIT PER INVERTER IN T1, ALONG ITS AISLE TO THE SPINE ROAD, THEN ALONG THE ROAD EDGE TO ITS STATION. "
             f"Iz = TABLE VALUE x {d_['k_temp']} (SOIL 35 °C) x {d_['k_rho']} (3.0 K·m/W) x GROUPING (n CIRCUITS {d_['spacing_m']} m APART); "
             f"Ib {INV['i_ac_max_a']} A <= Ir {INV['lv_breaker_ir_a']} A <= Iz; VD AT pf 0.95 <= 1.5 %.\\P"
             f"- MV: TWO RADIAL FEEDERS IN T2 FROM THE CONTROL BUILDING; DUCTED ROAD CROSSING. T2 RUNS {LI['mv_trench_off_m']:.2f} m FROM THE ROAD "
             f"EDGE, T1 {LI['lv_trench_off_m']:.2f} m (0.30 m CLEAR), SO NO LV LEG CROSSES THE MV CABLES; NORTH OF EACH STATION THE MV "
             "FEEDER IS COUNTED IN THE T1 GROUPING.\\P"
             "- EARTHING: BARE Cu 50 mm² IN EVERY TRENCH, RINGS AROUND STATIONS AND BUILDING, ALL TABLES BONDED. "
             "FINAL DESIGN AFTER SOIL RESISTIVITY TEST (WENNER, IEEE 81) AND IEEE 80 STEP/TOUCH CHECK.", h=2.0)

# ---- E-102 / E-103: string maps, 1:500
STR_FRZ = ["G-ANNO", "G-DIM", "G-DETAIL", "C-ROAD-HATCH", "E-TRCH-LV", "E-TRCH-MV", "E-GRND", "G-ANNO-E", "G-SECT"] + FRZ_CIVIL + FRZ_DETAIL_ONLY
STR_COLS = {"E-PV-TABL": "60,60,60", "E-PV-MODL": "120,120,120", "E-DC": "0,120,150", "E-PV-TXT": "0,0,0"}
VW = 250.0   # model metres across the viewport (500 mm at 1:500)
for no, side, st_tag in (("E-102", "W", "A"), ("E-103", "E", "B")):
    new_sheet(no)
    x_lo = XC + 1 - VW if side == "W" else XC - 1
    vport((25, 70), (25 + VW * SC_STR, 580), SC_STR, (x_lo + VW / 2, 100.0), freeze=STR_FRZ, thaw=STR_LAYER_NAMES, colors=STR_COLS)
    side_invs = [i for i in invs if i["station"] == st_tag]
    on("P-NOTE")
    bold(30, 66, f"STRING MAP - {'WEST' if side == 'W' else 'EAST'} HALF, MVS-{st_tag} ({side_invs[0]['tag']} TO {side_invs[-1]['tag']})", 3.5, "TL")
    tx(30, 60, sc(SC_STR), 2.5, "TL")
    scalebar(60, 57.5, SC_STR, 10, 5)
    X("insert", name="NORTH", at=[630, 92], scale=1.0)
    # inverter key: hue swatch, MPPT tints, tables, strings, longest string run
    xk = 532
    bold(xk, 575, "INVERTER BLOCKS", 3.0, "TL")
    yk = 566
    for i in side_invs:
        hue = BLOCK_COLS[(i["no"] - 1) % len(BLOCK_COLS)]
        on("P-LEG")
        for q, t_ in enumerate((0.55, 0.78)):
            color(tint(hue, t_))
            hatch([rect(xk + q * 7, yk - 2.5, xk + 6 + q * 7, yk + 2.5)], "SOLID")
        color(hue)
        rect(xk, yk - 2.5, xk + 13, yk + 2.5)
        color()
        own = [s_ for s_ in STRS if s_["inv"] == i["tag"]]
        bold(xk + 16, yk + 1.2, i["tag"], 2.4, "BL")
        tx(xk + 16, yk - 3.2, f"{i['tables']} TABLES, {len(own)} STRINGS, MAX RUN {max(s_['run_m'] for s_ in own):.0f} m", 2.0, "BL")
        yk -= 12
    on("P-NOTE")
    bold(xk, yk - 2, "STRING ID", 3.0, "TL")
    on("E-SLD-THIN")
    color(tint(BLOCK_COLS[0], 0.55))
    hatch([rect(xk, yk - 18, xk + 60, yk - 10)], "SOLID")
    color()
    rect(xk, yk - 18, xk + 60, yk - 10)
    on("P-NOTE")
    tx(xk + 30, yk - 14, "01.03.2", 3.0, "MC")
    mt(xk, yk - 22, "01 = INVERTER INV-01\\P03 = MPPT 03 (ONE TABLE = ONE MPPT)\\P2 = INPUT 2 = UPPER MODULE ROW\\P"
       "     (1 = LOWER MODULE ROW)\\PTABLE TAG W03-04: WEST HALF, ROW 03\\PFROM SOUTH, 4th TABLE FROM WEST", 2.2, 120)
    yl = legend(575, [("E-STR-FILL", "fill", "STRING, ODD MPPT (DARKER TINT)", tint(BLOCK_COLS[0], 0.55)),
                      ("E-STR-FILL", "fill", "STRING, EVEN MPPT (LIGHTER TINT)", tint(BLOCK_COLS[0], 0.78)),
                      ("E-PV-BLK", "blocks", "INVERTER BLOCK OUTLINE, ONE COLOUR EACH"),
                      ("E-STR-END", "dot", "STRING END: + AND - TO THE HOMERUN (LEAPFROG)"),
                      ("E-DC", "line", "DC HOMERUN, UNDER TABLE THEN DUCTED", "0,120,150"),
                      ("E-INV", "solid", f"STRING INVERTER {INV_KW} kW ON REAR POSTS"),
                      ("E-MVS", "hatch31", "MV STATION SKID")])
    notes_column(yl - 3, "STRINGING RULES (FROM THE DESIGN MODEL)",
                 f"1. {MPS} MODULES PER STRING = ONE MODULE ROW OF ONE TABLE; {LI['strings_per_table']} STRINGS PER TABLE.\\P"
                 f"2. BOTH STRINGS OF A TABLE SHARE ONE MPPT (SAME ORIENTATION AND SHADING). MPPT 01 IS THE TABLE NEAREST THE "
                 f"INVERTER; {INV['n_mppt']} MPPT x {INV['inputs_per_mppt']} = {INV['n_mppt'] * INV['inputs_per_mppt']} STRINGS PER INVERTER.\\P"
                 "3. LEAPFROG WIRING: BOTH POLES END AT THE TABLE END NEAREST THE INVERTER, NO LOOP AREA.\\P"
                 f"4. DC CABLE {M['cables']['dc_cable']}; LONGEST RUN {M['cables']['dc_max_m']} m, MAX VD {M['cables']['dc_vd_max_pct']} %.\\P"
                 "5. LABEL EVERY STRING CABLE AT BOTH ENDS WITH ITS STRING ID. POLARITY, Voc, Isc AND INSULATION TEST PER "
                 "IEC 62446-1 BEFORE CLOSING ANY MPPT INPUT.\\P"
                 "6. MPPT INPUT, TABLE AND RUN LENGTH FOR EVERY STRING: E-202.", h=2.1)

# ---- E-201
new_sheet("E-201")
on("P-NOTE")
bold(30, 575, "INVERTER SCHEDULE", 3.5, "TL")
inv_rows = [["TAG", "MV", "TABLES", "STRINGS", "MODULES", "kWp", "DC/AC", "LV CABLE Al", "L m", "Iz A", "VD %"]]
tot_kwp = 0.0
for i in invs:
    cl = cab_lv[i["tag"]]
    kwp = i["strings"] * SZ["string_kwp"]
    tot_kwp += kwp
    inv_rows.append([i["tag"], i["station"], str(i["tables"]), str(i["strings"]), str(i["strings"] * MPS),
                     fmt(kwp, 2), f"{kwp / INV_KW:.2f}", cl["size"].replace(" trefoil", ""), str(cl["length_m"]),
                     str(cl["iz_a"]), f"{cl['vd_pct']:.2f}"])
inv_rows.append(["TOTAL", "", str(SUM["n_tables"]), str(SUM["n_strings"]), fmt(SUM["n_modules"]),
                 fmt(tot_kwp, 2), f"{tot_kwp / (SUM['n_inverters'] * INV_KW):.2f}", "",
                 fmt(sum(c_["length_m"] for c_ in M["cables"]["lv"])), "", ""])
yb = grid_table(30, 568, [24, 12, 18, 21, 22, 26, 18, 44, 18, 18, 18], inv_rows, h=2.1, row_h=6.0,
                just=["L", "C", "R", "R", "R", "R", "R", "L", "R", "R", "R"], bold_last=True)
bold(30, yb - 8, "MV CABLE SCHEDULE", 3.5, "TL")
mv_rows = [["FROM", "TO", "CABLE", "L m", "I A"]] + [[c_["from"], c_["to"], c_["cable"], str(c_["length_m"]), str(c_["i_a"])] for c_ in MVD["mv"]]
yb = grid_table(30, yb - 14, [42, 40, 95, 18, 18], mv_rows, h=2.1, row_h=6.0, just=["L", "L", "L", "R", "R"])
bold(30, yb - 8, "BILL OF MATERIALS (MAIN ITEMS)", 3.5, "TL")
bom_rows = [["ITEM", "DESCRIPTION", "QTY", "UNIT"]] + [[b[0], b[1], fmt(b[2]), b[3]] for b in M["bom"]]
grid_table(30, yb - 14, [36, 152, 24, 24], bom_rows, h=2.1, row_h=6.0, just=["L", "L", "R", "L"])
bold(300, 575, "DESIGN RULE CHECKS (PROJECT DESIGN MODEL)", 3.5, "TL")
chk_rows = [["#", "CHECK", "VALUE", "LIMIT", "OK"]] + [
    [str(k + 1), ch["check"], vstr(ch["value"]), vstr(ch["limit"]), "PASS" if ch["ok"] else "FAIL"] for k, ch in enumerate(M["checks"])]
grid_table(300, 568, [9, 200, 38, 34, 16], chk_rows, h=2.0, row_h=5.6, just=["R", "L", "R", "R", "C"])
LS = M["losses"]
loss_txt = ", ".join(f"{k.replace('_', ' ')} {v * 100:.1f} %" for k, v in LS.items())
notes_column(575, "ENERGY YIELD (pvlib, PVGIS TMY)",
             f"POA {EN['poa_kwh_m2']:,} kWh/m² open field, tilt {TILT:.0f}°, {EN['transposition']}: GCR {G['gcr']}, centre height "
             f"{G['lower_edge_m'] + G['height_m'] / 2:.2f} m, pitch {PITCH} m, albedo {EN['albedo']}. PVsyst thermal model (Uc 29, module "
             f"efficiency {MOD['efficiency'] * 100:.1f} %), sun position at TMY time + {M['climate']['tmy_shift_min']} min.\\P"
             f"Row shading and sky masking {EN['near_shading_loss']:.2%} incl. the 2P-portrait electrical effect (half-cell: a shaded "
             f"cell row costs the lower string half its beam). Rear gain +{EN['bifacial_gain']:.1%} after bifaciality "
             f"{MOD['bifaciality']}, structure shading 2 % and rear mismatch {EN['rear_mismatch']:.0%}.\\P"
             f"MPPT current limit {INV['i_mppt_max_a']:.0f} A: peak {EN['i_mppt_peak_a']} A, energy loss {EN['mppt_limit_loss_pct']} %.\\P"
             f"Losses: {loss_txt}.\\P"
             f"Clipping: export limit {EN['export_clipping_mwh']} MWh/yr, inverters {EN['inverter_clipping_mwh']} MWh/yr.\\P"
             f"P50 year 1: {EN['p50_mwh']:,} MWh;  P90 (σ {EN['sigma']:.0%}): {EN['p90_mwh']:,} MWh.\\P"
             f"Specific yield {EN['specific_yield']:,} kWh/kWp. PR {EN['pr']:.1%} on front POA incl. rear gain; "
             f"{EN['pr_excl_bifacial']:.1%} without it.\\P"
             "Monthly P50 (MWh): " + ", ".join(f"{m_}" for m_ in EN["monthly_mwh"]) + "\\P"
             "For a bank-grade estimate: measured soiling and albedo, site-adapted irradiance, a multi-year P90 "
             "and the purchased module's IAM and low-light data.", h=2.1)

# ---- E-202: DC string connection diagram, every inverter
new_sheet("E-202")
on("E-SLD-TXT")
bold(335, 577, "DC STRING CONNECTION DIAGRAM - STRING -> MPPT INPUT, ALL INVERTERS", 4.5, "MC")
CW, CH, CX0, CY0 = 103.0, 176.0, 27.0, 566.0
for n_, i in enumerate(invs):
    cx, cy = CX0 + (n_ % 6) * CW, CY0 - (n_ // 6) * CH
    own = sorted([s_ for s_ in STRS if s_["inv"] == i["tag"]], key=lambda s_: (s_["mppt"], s_["input"]))
    on("E-SLD-THIN")
    rect(cx, cy - CH + 4, cx + CW - 3, cy)
    on("E-SLD-TXT")
    bold(cx + 3, cy - 3, f"{i['tag']}  (MVS-{i['station']})", 2.8, "TL")
    tx(cx + 3, cy - 9, f"{INV_KW} kW, {INV['n_mppt']} MPPT x {INV['inputs_per_mppt']}, {KWP_INV:.2f} kWp", 2.0, "TL")
    y_top, step = cy - 16, 12.4
    on("E-SLD")
    hb = rect(cx + 16, y_top - INV["n_mppt"] * step + 2, cx + 20, y_top + 2)
    hatch([hb], "SOLID")
    for m_ in range(INV["n_mppt"]):
        ym = y_top - m_ * step
        on("E-SLD-TXT")
        tx(cx + 14, ym - 2.2, f"MPPT {m_ + 1:02d}", 2.0, "MR")
        for q in range(INV["inputs_per_mppt"]):
            s_ = own[m_ * INV["inputs_per_mppt"] + q]
            yy_ = ym - q * 4.4
            on("E-SLD")
            ln((cx + 20, yy_), (cx + 34, yy_))
            rect(cx + 34, yy_ - 1.3, cx + 42, yy_ + 1.3)
            on("E-SLD-TXT")
            tx(cx + 44, yy_, f"{s_['id']}  {s_['table']}  {s_['run_m']:.0f} m", 2.0, "ML")
    on("E-SLD-TXT")
    run_sum = sum(s_["run_m"] for s_ in own)
    tx(cx + 3, cy - CH + 7, f"DC CABLE {2 * run_sum:,.0f} m (+ AND -), LONGEST {max(s_['run_m'] for s_ in own):.0f} m", 2.0, "BL")
y_ = legend(575, [])
LX, yy = 663, 563
on("E-SLD"); hatch([rect(LX - 2, yy - 5, LX + 2, yy + 5)], "SOLID")
on("P-LEG"); tx(682, yy, "INVERTER DC INPUT (MPPT TRACKERS)", 2.2, "ML"); yy -= 12
on("E-SLD"); ln((LX - 9, yy), (LX - 2, yy)); rect(LX - 2, yy - 1.3, LX + 6, yy + 1.3)
on("P-LEG"); tx(682, yy, f"PV STRING, {MPS} MODULES (+ AND - PAIR)", 2.2, "ML"); yy -= 10
notes_column(yy - 4, "HOW TO READ",
             "STRING ID ii.mm.s: INVERTER ii, MPPT mm, INPUT s. INPUT 1 = LOWER MODULE ROW OF THE TABLE, INPUT 2 = UPPER.\\P"
             "TABLE TAG Wrr-cc / Err-cc: HALF OF THE SITE, ROW rr FROM THE SOUTH, TABLE cc FROM THE WEST (E-102, E-103).\\P"
             "LENGTH: ONE-WAY CABLE RUN FROM THE STRING END TO THE INVERTER, INCLUDING 4 m FOR TERMINATIONS; "
             "THE CABLE SCHEDULE COUNTS IT TWICE (+ AND -).\\P"
             f"NO STRING FUSES: (Np-1)·1.25·Isc = {SZ['reverse_current_a']} A <= {MOD['max_series_fuse_a']} A.\\P"
             f"MPPT SHORT-CIRCUIT CURRENT 2 x 1.25·Isc(BNPI) = {2 * SZ['isc_design_a']:.1f} A <= {INV['isc_mppt_max_a']:.0f} A.\\P"
             "THIS SHEET AND THE STRING MAPS ARE GENERATED FROM THE SAME STRING TABLE IN THE DESIGN MODEL.", h=2.1)

# ---- S-101
new_sheet("S-101")
vport((25, 334), (646, 580), SC_SEC, (DX + 6.4, DY + 0.9))
on("P-NOTE")
bold(30, 332, "SECTION S1 - TWO ROWS AND SHADING CHECK (LOOKING WEST)", 3.5, "TL")
tx(30, 326.5, sc(SC_SEC), 2.5, "TL")
scalebar(185, 327, SC_SEC, 1, 5)
vport((25, 156), (646, 306), SC_PLAN, (PX + TL / 2 - 4.0, PY + TD / 2 + 0.3),
      title=(f"PLAN - ONE TABLE (2 x {MPS} MODULES)", sc(SC_PLAN)), bar=(2, 5))
X("insert", name="NORTH", at=[628, 286], scale=0.8)
on("P-NOTE")
mt(30, 128, "STRUCTURE DATA\\P"
   f"- Fixed tilt {TILT:.0f}°, facing south; 2 modules in portrait, {MPS} across; table {TL:.2f} x {G['slope_len_m']:.2f} m (slope).\\P"
   f"- Lower edge {clr:.2f} m above finished ground (sand drift, flash-flood margin, rear-side gain): confirm against the flood level; "
   f"top edge {G['top_edge_m']:.2f} m.\\P"
   f"- {F_N} frames per table at {F_SP:.2f} m, {LI['posts_per_frame']} posts per frame: {SUM['piles']:,} piles in total.\\P"
   "- Wind: National Building Regulations Topic 6 basic wind speed for Yazd and site exposure; pressure coefficients for tilted "
   "arrays from wind-tunnel data (Topic 6 has none), edge rows checked separately. Seismic per Standard 2800 for skids, tanks and "
   "building (Yazd: hazard zone and design acceleration to confirm).\\P"
   "- *Embedment 2.0 m is a placeholder: set by pile pull-out and lateral load tests; allow pre-drilling where cemented gravel refuses driving.\\P"
   "- Corrosion: atmosphere ISO 9223 C3-C4 (desert dust); buried piles to a soil corrosivity class (EN 12501 / DIN 50929-3) "
   "from soil chemistry (chloride, sulfate, pH, resistivity), zinc thickness to suit. Stainless fasteners isolated from galvanized "
   "steel. Sulfate-resistant cement for pads where gypsum or sulfates are found.", 2.4, 610)
notes_column(575, "ROW SPACING CALCULATION",
             f"Slope length L = 2 x {mod_l} + {LI['module_gap_m']} = {G['slope_len_m']} m\\P"
             f"Plan depth D = L·cos{TILT:.0f}° = {TD:.3f} m;  height H = L·sin{TILT:.0f}° = {G['height_m']:.3f} m\\P"
             f"Sun 21 Dec 09:00 solar time at {M['project']['lat']}° N: elevation {G['sun_el_0900_deg']}°, "
             f"azimuth {G['sun_az_0900_deg']}° from south; profile angle {G['profile_angle_deg']}°\\P"
             f"Shadow length N-S = H·cos(az)/tan(el) = {G['shadow_ns_m']} m\\P"
             f"Minimum pitch = D + shadow = {G['pitch_min_m']} m\\P"
             f"Chosen pitch = {PITCH} m (cleaning aisle {G['aisle_m']} m >= {LI['cleaning_aisle_min_m']} m)\\P"
             f"GCR = L / pitch = {G['gcr']}", h=2.4)

for L_ in ("Layout1", "Layout2"):
    try:
        X("layout.delete", name=L_)
    except CadError as e:      # a fresh drawing may not have them; anything else is a real failure
        if "not found" not in str(e).lower() and "no layout" not in str(e).lower():
            raise
X("layout.set", name="Model")
X("zoom", mode="extents")
X("purge", type="all")

# ------------------------------------------------------------------ verify against the model
problems = []
n_tab = c.tool("query_entities", layer="E-PV-TABL", type="Polyline", limit=0)["count"]
if n_tab != SUM["n_tables"]:
    problems.append(f"tables drawn {n_tab} != model {SUM['n_tables']}")
labels = c.tool("find_text", contains="INV-", layer="E-PV-TXT", limit=200)
if labels["count"] != SUM["n_inverters"]:
    problems.append(f"inverter labels {labels['count']} != model {SUM['n_inverters']}")
at_by = {t_["text"]: t_["at"] for t_ in labels["texts"]}
for tag, (lx_, ly_) in LBL.items():
    at = at_by.get(tag)
    if at is None or math.hypot(at[0] - lx_, at[1] - ly_) > 0.5:
        problems.append(f"label {tag} missing or misplaced: {at}")
n_lv = c.tool("query_entities", layer="E-TRCH-LV", limit=0)["count"]
if n_lv != len(M["cables"]["lv"]):
    problems.append(f"LV routes drawn {n_lv} != cables {len(M['cables']['lv'])}")
n_fill = c.tool("query_entities", layer="E-STR-FILL", type="Hatch", limit=0)["count"]
if n_fill != SUM["n_strings"]:
    problems.append(f"string fills {n_fill} != model strings {SUM['n_strings']}")
n_sid = c.tool("query_entities", layer="E-STR-TXT", limit=0)["count"]
if n_sid != SUM["n_strings"]:
    problems.append(f"string labels {n_sid} != model strings {SUM['n_strings']}")
if len({s_["id"] for s_ in STRS}) != SUM["n_strings"]:
    problems.append("string IDs are not unique")
n_mv = c.tool("query_entities", layer="E-TRCH-MV", type="Polyline", limit=0)["count"] - 1   # minus the road-crossing duct
if n_mv != len(MVD["mv"]):
    problems.append(f"MV routes drawn {n_mv} != schedule {len(MVD['mv'])}")
if hashlib.sha256((OUT / "model.json").read_bytes()).hexdigest()[:10] != MODEL_ID:
    problems.append("model.json changed while the set was being drawn")
if problems:
    die(f"drawing does not match the model: {problems}")
print(f"verify: OK (tables, inverter labels, LV and MV routes, {n_fill} strings; model {MODEL_ID})")

# ------------------------------------------------------------------ save + plot into _build, then move into out/
c.tool("save", path=str(TMP / f"{DWG}.dwg"))
c.tool("save", path=str(TMP / f"{DWG}.dxf"))
pub = X("publish", path=str(TMP / f"{DWG}.pdf"), layouts=[s[0] for s in SHEETS])
c.render_png(str(TMP / "model-space.png"), background="white", width=2400)
c.close()
sheets = [s_["path"] for s_ in pub["sheets"]]
subprocess.run(["pdfunite", *sheets, str(TMP / f"{DWG}-set.pdf")], check=True)
for old in list(OUT.glob(f"{DWG}*.pdf")) + list(OUT.glob("*.bak")):
    old.unlink()
for f in TMP.iterdir():
    if f.suffix == ".bak":
        continue
    os.replace(f, OUT / f.name)
shutil.rmtree(TMP, ignore_errors=True)
FAILED.unlink(missing_ok=True)
print("sheets:", *[OUT / Path(s_).name for s_ in sheets], sep="\n  ")

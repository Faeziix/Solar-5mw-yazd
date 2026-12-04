"""Build the drawing set in CADCraft over MCP from out/model.json.

One DWG: model space in metres (1 unit = 1 m) for the site and details, seventeen A1 layouts in mm.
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
REV = "D"
REV_HISTORY = [("A", "2026-12-04", "ISSUED FOR REVIEW"),
               ("B", "2026-12-04", "REVIEW COUNCIL COMMENTS INCORPORATED"),
               ("C", "2026-12-04", "STRING MAPS E-102/103, DC DIAGRAM E-202; 2ND REVIEW"),
               ("D", "2026-12-04", "ADDED G-002, C-102/103, E-002/003, E-401, E-501, S-102")]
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
DIMSTYLES = (("D-1000", 1.0), ("D-250", 0.25), ("D-200", 0.2), ("D-100", 0.1), ("D-50", 0.05), ("D-25", 0.025),
             ("D-20", 0.02), ("D-5", 0.005))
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
    ("E-EQP", 7, "Continuous", 0.35), ("E-EQP-THIN", 7, "Continuous", 0.18), ("E-EQP-HID", 8, "HIDDEN2", 0.18),
    ("E-CBL", "230,120,0", "DASHED", 0.35),
]
# string-map layers: frozen in every viewport by default, thawed only on E-102 / E-103
STR_LAYERS = [("E-STR-FILL", 7, "Continuous", 0.0), ("E-STR-TXT", 7, "Continuous", 0.13),
              ("E-STR-TAG", "110,110,110", "Continuous", 0.09), ("E-STR-END", 7, "Continuous", 0.13)]
for nm, col, lt, lw in LAYERS + STR_LAYERS:
    layer(nm, col, lt, lw)
for nm, *_ in STR_LAYERS:
    X("layer.set", name=nm, newVpFreeze=True)
STR_LAYER_NAMES = [nm for nm, *_ in STR_LAYERS]
# overlays for one sheet each (setting-out, piles, label locations): frozen in every viewport unless thawed
OVL_LAYERS = [("C-SETOUT", "190,0,110", "Continuous", 0.25), ("C-SETOUT-TXT", "190,0,110", "Continuous", 0.13),
              ("S-PILE", "140,70,20", "Continuous", 0.13), ("S-PILE-TXT", 7, "Continuous", 0.09),
              ("S-PILE-DIM", 8, "Continuous", 0.13), ("G-LABEL", "225,110,0", "Continuous", 0.3)]
for nm, col, lt, lw in OVL_LAYERS:
    layer(nm, col, lt, lw)
    X("layer.set", name=nm, newVpFreeze=True)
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


# ================================================================== MODEL: REV D SHEETS (C-102, C-103, E-002, E-501, S-102)
from shapely.geometry import LineString, Point  # noqa: E402
from shapely.ops import linemerge  # noqa: E402

ca_, sa_ = math.cos(beta), math.sin(beta)
RAF_OFF = 0.2      # underside of the rafter below the module plane, as on S-101: post tops sit there
POST_TOP = {fr: clr + s_ * sa_ - RAF_OFF * ca_ for fr, s_ in (("F", S_FRONT), ("R", S_REAR))}
PILE_DY = {"F": S_FRONT * ca_, "R": S_REAR * ca_}

# ---- piles: every post of every table; ID <table>-<frame><F|R>, frames numbered from the west
piles = []
for t in tables:
    for k in range(F_N):
        for fr in ("F", "R"):
            piles.append({"id": f"{t['tag']}-{k + 1}{fr}", "table": t["tag"], "inv": f"INV-{t['inv']:02d}", "type": fr,
                          "x": round(t["x"] + F_OV + k * F_SP, 3), "y": round(t["y"] + PILE_DY[fr], 3)})
if len(piles) != SUM["piles"]:
    die(f"piles generated {len(piles)} != model {SUM['piles']}")
on("S-PILE")
for p_ in piles:
    hatch([circ(p_["x"], p_["y"], 0.22)], "SOLID")
on("S-PILE-TXT")
for p_ in piles:
    if p_["type"] == "F":
        tx(p_["x"], p_["y"] - 0.42, p_["id"], 0.3, "TC")
    else:
        tx(p_["x"], p_["y"] + 0.42, p_["id"], 0.3, "BC")
# typical bay dimensions (C-103, 1:200) on W01-01 and its neighbours
X("dimstyle.current", name="D-200")
on("S-PILE-DIM")
t0 = min((t for t in tables if t["side"] == "W" and t["row"] == 0), key=lambda t: t["x"])
t0n = min((t for t in tables if t["side"] == "W" and t["row"] == 0 and t["x"] > t0["x"]), key=lambda t: t["x"])
t0r = min((t for t in tables if t["side"] == "W" and t["row"] == 1), key=lambda t: t["x"])
px0, py0 = t0["x"], t0["y"]
yd_ = py0 - 1.6
yu_ = py0 + TD + 1.6
dim((px0, py0 + TD), (px0 + F_OV, py0 + TD), (px0 + F_OV / 2, yu_), f"{F_OV:.2f}")
for k in range(F_N - 1):
    xa = px0 + F_OV + k * F_SP
    dim((xa, py0), (xa + F_SP, py0), (xa + F_SP / 2, yd_), f"{F_SP:.2f}")
dim((px0 + TL - F_OV, py0 + TD), (px0 + TL, py0 + TD), (px0 + TL - F_OV / 2, yu_), f"{F_OV:.2f}")
dim((px0 + TL, py0 + TD), (t0n["x"], py0 + TD), ((px0 + TL + t0n["x"]) / 2, yu_ + 1.6), f"GAP {t0n['x'] - px0 - TL:.2f}")
dim((px0, py0), (px0 + TL, py0), (px0 + TL / 2, py0 - 3.4), f"TABLE {TL:.2f}")
xv_ = px0 - 1.4
dim((px0, py0), (px0, py0 + PILE_DY["F"]), (xv_, py0 - 1.1), f"{PILE_DY['F']:.2f}")
dim((px0, py0 + PILE_DY["F"]), (px0, py0 + PILE_DY["R"]), (xv_, py0 + (PILE_DY["F"] + PILE_DY["R"]) / 2), f"{PILE_DY['R'] - PILE_DY['F']:.2f}")
dim((px0, py0 + PILE_DY["R"]), (px0, py0 + TD), (xv_, py0 + (PILE_DY["R"] + TD) / 2), f"{TD - PILE_DY['R']:.2f}")
dim((px0, py0), (px0, t0r["y"]), (px0 - 3.4, (py0 + t0r["y"]) / 2), f"PITCH {PITCH:.2f}")

# ---- setting-out: control points, table SW corners, key points
CPS = [("CP1", -5.0, -5.0), ("CP2", 441.0, -5.0), ("CP3", 436.0, 191.0), ("CP4", -5.0, 145.0)]
on("C-SETOUT")
for nm, x_, y_ in CPS:
    circ(x_, y_, 2.0)
    pl([(x_, y_ + 1.6), (x_ - 1.4, y_ - 0.8), (x_ + 1.4, y_ - 0.8)], closed=True)
for t in tables:
    ln((t["x"] - 0.9, t["y"]), (t["x"] + 0.9, t["y"]))
    ln((t["x"], t["y"] - 0.9), (t["x"], t["y"] + 0.9))
on("C-SETOUT-TXT")
for nm, x_, y_ in CPS:
    bold(x_ + (3.0 if x_ < XC else -3.0), y_ + 2.5, nm, 2.4, "BL" if x_ < XC else "BR")


def table_at(x_, y_):
    for t in tables:
        if t["x"] - 0.1 <= x_ <= t["x"] + TL + 0.1 and t["y"] - 0.1 <= y_ <= t["y"] + TD + 0.1:
            return t["tag"]
    return "-"


KEYP = [(nm, "SURVEY CONTROL POINT, CONCRETE MONUMENT (TO BE SET)", x_, y_) for nm, x_, y_ in CPS]
for k, (nm, xx, yy) in enumerate((("SW", bx0, by0), ("SE", bx0 + poc["w"], by0), ("NE", bx0 + poc["w"], by0 + poc["h"]),
                                   ("NW", bx0, by0 + poc["h"]))):
    KEYP.append((f"B{k + 1}", f"MV SWITCHGEAR & CONTROL BUILDING, {nm} CORNER (WALL OUTSIDE)", xx, yy))
for st in stns:
    KEYP.append((st["tag"], f"MV STATION SKID, CENTRE ({st['w']:.1f} x {st['h']:.1f} m, LONG SIDE E-W)", st["x"], st["y"]))
for k, tk in enumerate(S["tanks"]):
    KEYP.append((f"TK{k + 1}", f"WATER TANK, CENTRE (Ø {2 * tk['r']:.1f} m)", tk["x"], tk["y"]))
KEYP += [("G1", "MAIN GATE, CENTRE OF OPENING", XC, gy), ("TP", "NEW 20 kV TAP POLE, CENTRE", tap["x"], tap["y"]),
         ("R1", "SPINE ROAD CENTRELINE, SOUTH END", XC, 1.0), ("R2", "SPINE ROAD CENTRELINE, NORTH END AT GATE", XC, gy - 0.5)]
for i in invs:
    KEYP.append((i["tag"], f"STRING INVERTER, CENTRE, ON REAR POSTS OF {table_at(i['x'], i['y'])}", i["x"], i["y"]))
on("C-SETOUT")
for nm, _, x_, y_ in KEYP[len(CPS):]:
    circ(x_, y_, 1.1)

# ---- label locations (E-501 key plan)
fence_ring = LineString(S["fence"])
n_fence_signs = math.ceil(fence_ring.length / 50.0)
trench_lines = [LineString(c_["route"]) for c_ in M["cables"]["lv"]] + [LineString(m_["route"]) for m_ in MVD["mv"]]
trench_union = linemerge(unary_union(trench_lines))
trench_parts = list(trench_union.geoms) if hasattr(trench_union, "geoms") else [trench_union]
marker_pts = []
for ls in trench_parts:
    cand = [ls.interpolate(d_) for d_ in [k * 50.0 for k in range(int(ls.length // 50) + 1)] + [ls.length]]
    cand += [Point(q) for q in ls.coords]
    for q in cand:
        if all(q.distance(p_) > 8.0 for p_ in marker_pts):
            marker_pts.append(q)
on("G-LABEL")
for i in invs:
    hatch([pl([(i["x"], i["y"] + 3.2), (i["x"] - 2.8, i["y"] - 1.6), (i["x"] + 2.8, i["y"] - 1.6)], closed=True)], "SOLID")
for st in stns:
    rect(st["x"] - 7, st["y"] - 5, st["x"] + 7, st["y"] + 5)
pcx, pcy = poc["x"], poc["y"]
pl([(pcx - 11, pcy), (pcx, pcy + 8), (pcx + 11, pcy), (pcx, pcy - 8)], closed=True)
pl([(XC - 6, gy + 2), (XC - 6, gy + 12), (XC + 2, gy + 9), (XC - 6, gy + 6)])
for k in range(n_fence_signs):
    q = fence_ring.interpolate(k * fence_ring.length / n_fence_signs)
    hatch([circ(q.x, q.y, 1.8)], "SOLID")
for q in marker_pts:
    rect(q.x - 1.2, q.y - 1.2, q.x + 1.2, q.y + 1.2)

# ---- earthing quantities (E-401), from the routes the model measured
earth_lv_m = unary_union([LineString(c_["route"]) for c_ in M["cables"]["lv"]]).length
earth_mv_m = unary_union([LineString(m_["route"]) for m_ in MVD["mv"]]).length
ring_st_m = sum(2 * ((st["w"] + 3.0) + (st["h"] + 3.0)) for st in stns)
ring_bl_m = 2 * ((poc["w"] + 3.0) + (poc["h"] + 3.0))
rows_xy = {}
for t in tables:
    rows_xy.setdefault((t["side"], t["row"]), []).append(t["x"])
row_cond_m = sum(max(v) + TL - min(v) + 2.0 for v in rows_xy.values())
n_jumpers = sum(len(v) - 1 for v in rows_xy.values())

# ================================================================== MODEL: S-102 TABLE DETAILS (origin 700, 0)
EX0 = 700.0
on("S-GRND")
ln((EX0 - 1.0, 0), (EX0 + TL + 1.0, 0))
hatch([pl([(EX0 - 1.0, 0), (EX0 + TL + 1.0, 0), (EX0 + TL + 1.0, -0.3), (EX0 - 1.0, -0.3)], closed=True)], "EARTH", scale=0.02)
z_lo, z_mid, z_up = clr, clr + mod_l * sa_, clr + (mod_l + LI["module_gap_m"]) * sa_
z_top = G["top_edge_m"]
on("E-PV-MODL")
for k in range(MPS):
    xa = EX0 + k * mw
    rect(xa, z_lo, xa + MOD["width_m"], z_mid)
    rect(xa, z_up, xa + MOD["width_m"], z_top)
on("S-STRC")
rect(EX0, z_lo, EX0 + TL, z_top)
for k in range(F_N):
    xf = EX0 + F_OV + k * F_SP
    pl([(xf - 0.075, z_lo), (xf - 0.075, 0), (xf + 0.075, 0), (xf + 0.075, z_lo)])
    on("S-HIDN")
    pl([(xf - 0.075, 0), (xf - 0.075, -emb), (xf + 0.075, -emb), (xf + 0.075, 0)])
    ln((xf - 0.075, z_lo), (xf - 0.075, POST_TOP["R"]))
    ln((xf + 0.075, z_lo), (xf + 0.075, POST_TOP["R"]))
    on("S-STRC")
X("dimstyle.current", name="D-100")
on("G-DIM")
dim((EX0, z_top), (EX0 + TL, z_top), (EX0 + TL / 2, z_top + 0.9), f"{TL:.2f}")
xf0 = EX0 + F_OV
dim((EX0, -emb), (xf0, -emb), (EX0 + F_OV / 2, -emb - 0.6), f"{F_OV:.2f}")
for k in range(F_N - 1):
    dim((xf0 + k * F_SP, -emb), (xf0 + (k + 1) * F_SP, -emb), (xf0 + (k + 0.5) * F_SP, -emb - 0.6), f"{F_SP:.2f}")
dim((EX0 + TL - F_OV, -emb), (EX0 + TL, -emb), (EX0 + TL - F_OV / 2, -emb - 0.6), f"{F_OV:.2f}")
dim((EX0 + TL, 0), (EX0 + TL, z_lo), (EX0 + TL + 0.9, z_lo / 2), f"{clr:.2f}")
dim((EX0 + TL, 0), (EX0 + TL, z_top), (EX0 + TL + 2.0, z_top / 2), f"{z_top:.2f}")
dim((EX0 - 0.3, 0), (EX0 - 0.3, -emb), (EX0 - 1.0, -emb / 2), f"{emb:.2f}*")
lead((EX0 + 3 * mw + 0.5, (z_up + z_top) / 2), (EX0 - 2.2, z_top + 0.9), f"PV MODULES, 2 ROWS x {MPS} ({2 * MPS}) PORTRAIT", 0.22)
lead((xf0 + 2 * F_SP, 0.4), (EX0 + TL * 0.42, -emb - 1.6), f"FRAME (TYP. x {F_N}): FRONT AND REAR POST IN LINE, REAR SHOWN HIDDEN", 0.22)

# ---- section at 1:20 (origin 745, 0), looking west: south on the left
SX = 760.0


def SP(s, off=0.0):
    """Point on the module plane at slope distance s from the lower edge, `off` below the plane."""
    return (SX + s * ca_ + off * sa_, clr + s * sa_ - off * ca_)


slope_ = G["slope_len_m"]
on("S-GRND")
ln((SX - 0.6, 0), (SX + TD + 0.9, 0))
hatch([pl([(SX - 0.6, 0), (SX + TD + 0.9, 0), (SX + TD + 0.9, -0.15), (SX - 0.6, -0.15)], closed=True)], "EARTH", scale=0.006)
on("S-STRC")
for k in range(2):
    s0 = k * (mod_l + LI["module_gap_m"])
    pl([SP(s0), SP(s0 + mod_l), SP(s0 + mod_l, 0.035), SP(s0, 0.035)], closed=True)
PURL = (0.45, mod_l - 0.45, mod_l + 0.47, slope_ - 0.45)
for s_ in PURL:
    pl([SP(s_ - 0.03, 0.035), SP(s_ + 0.03, 0.035), SP(s_ + 0.03, 0.115), SP(s_ - 0.03, 0.115)], closed=True)
pl([SP(0.1, 0.115), SP(slope_ - 0.1, 0.115), SP(slope_ - 0.1, RAF_OFF), SP(0.1, RAF_OFF)], closed=True)
post_x = {}
for fr, s_ in (("F", S_FRONT), ("R", S_REAR)):
    top_ = SP(s_, RAF_OFF)
    post_x[fr] = top_[0]
    pl([(top_[0] - 0.075, top_[1] - 0.075 * math.tan(beta)), (top_[0] - 0.075, 0), (top_[0] + 0.075, 0),
        (top_[0] + 0.075, top_[1] + 0.075 * math.tan(beta))])
    on("S-HIDN")
    pl([(top_[0] - 0.075, 0), (top_[0] - 0.075, -emb), (top_[0], -emb - 0.12), (top_[0] + 0.075, -emb), (top_[0] + 0.075, 0)])
    on("S-STRC")
    for dz in (0.05, 0.11):
        circ(top_[0], top_[1] - dz - 0.03, 0.012)
bb0 = (post_x["F"] + 0.075, 0.35)
bb1 = (post_x["R"] - 0.075, POST_TOP["R"] - 0.25)
ux_, uy_ = bb1[0] - bb0[0], bb1[1] - bb0[1]
ll_ = math.hypot(ux_, uy_)
nx_, ny_ = -uy_ / ll_ * 0.025, ux_ / ll_ * 0.025
pl([(bb0[0] + nx_, bb0[1] + ny_), (bb1[0] + nx_, bb1[1] + ny_), (bb1[0] - nx_, bb1[1] - ny_), (bb0[0] - nx_, bb0[1] - ny_)], closed=True)
for q in (bb0, bb1):
    circ(q[0] + ux_ / ll_ * 0.04, q[1] + uy_ / ll_ * 0.04, 0.012)
# detail callouts on the section
on("G-ANNO")
for no_, q in (("1", SP(PURL[2], 0.0)), ("2", SP(S_REAR, RAF_OFF + 0.05)), ("3", (post_x["F"], 0.0))):
    circ(q[0], q[1], 0.16)
    bold(q[0] - 0.24, q[1] + 0.2, no_, 0.09, "MC")
    circ(q[0] - 0.24, q[1] + 0.2, 0.08)
X("dimstyle.current", name="D-20")
on("G-DIM")
low_ = SP(0)
top_e = SP(slope_)
dim((post_x["F"], -emb - 0.35), (post_x["R"], -emb - 0.35), ((post_x["F"] + post_x["R"]) / 2, -emb - 0.5), f"{post_x['R'] - post_x['F']:.2f}")
dim((low_[0], -emb - 0.35), (post_x["F"], -emb - 0.35), ((low_[0] + post_x["F"]) / 2, -emb - 0.5), f"{post_x['F'] - low_[0]:.2f}")
dim((post_x["R"], -emb - 0.35), (top_e[0], -emb - 0.35), ((post_x["R"] + top_e[0]) / 2, -emb - 0.5), f"{top_e[0] - post_x['R']:.2f}")
dim((low_[0], -emb - 0.8), (top_e[0], -emb - 0.8), ((low_[0] + top_e[0]) / 2, -emb - 0.95), f"{TD:.2f}")
dim((SX - 0.35, 0), (SX - 0.35, low_[1]), (SX - 0.5, low_[1] / 2), f"{clr:.2f}")
dim((SX - 0.35, 0), (SX - 0.35, -emb), (SX - 0.5, -emb / 2), f"{emb:.2f}*")
for fr in ("F", "R"):
    dim((post_x[fr] + 0.075, 0), (post_x[fr] + 0.075, POST_TOP[fr]), (post_x[fr] + 0.32, POST_TOP[fr] / 2), f"{POST_TOP[fr]:.2f}")
dim((top_e[0] + 0.25, 0), (top_e[0] + 0.25, top_e[1]), (top_e[0] + 0.45, top_e[1] / 2), f"{G['top_edge_m']:.2f}")
on("G-ANNO")
ln(low_, (low_[0] + 0.7, low_[1]))
arc(low_[0], low_[1], 0.55, 0, TILT)
tx(low_[0] + 0.6, low_[1] + 0.04, f"{TILT:.0f}°", 0.07, "BL")
hs_ = 0.05
lx_r = SX + TD + 0.6
lead(SP(slope_ * 0.85, 0.0), (lx_r, top_e[1] + 0.35), f"PV MODULE {MOD['pmax_w']} W, {mod_l:.3f} x {MOD['width_m']:.3f} m, FRAME 35 mm", hs_)
lead(SP(PURL[3], 0.08), (lx_r, top_e[1] - 0.05), "PURLIN, Z-SECTION, 4 LINES PER TABLE (CLAMP ZONES)", hs_)
lead(SP(slope_ - 0.35, 0.16), (lx_r, top_e[1] - 0.4), "RAFTER, C-SECTION, ONE PER FRAME", hs_)
lead((post_x["R"] + 0.075, 1.2), (lx_r, 1.25), "REAR POST / DRIVEN PILE, C-SECTION, HDG", hs_)
lead(((bb0[0] + bb1[0]) / 2, (bb0[1] + bb1[1]) / 2), (lx_r, 0.75), "DIAGONAL BRACE, BOLTED BOTH ENDS", hs_)
lead((post_x["F"] - 0.075, 0.55), (SX - 0.25, 1.3), "FRONT POST / PILE", hs_)
lead((post_x["R"], -emb * 0.6), (lx_r, -emb * 0.55), f"*EMBEDMENT {emb:.1f} m PLACEHOLDER:\\PFROM PILE PULL-OUT AND LATERAL TESTS", hs_)
on("G-ANNO")
tx(SX - 0.55, 0.06, "S", 0.1, "BL")
tx(SX + TD + 0.85, 0.06, "N", 0.1, "BR")

# ---- 1:5 details
D1X, D2X, D3X = 775.0, 778.0, 781.0
gap_ = LI["module_gap_m"] / 2
on("S-STRC")
for sg in (-1, 1):                                          # two module frames either side of the mid clamp
    xa, xb = D1X + sg * gap_, D1X + sg * 0.2
    rect(min(xa, xb), 0.0, max(xa, xb), 0.035)
    ln((min(xa, xb), 0.031), (max(xa, xb), 0.031))
    ln((xa + sg * 0.03, 0.0), (xa + sg * 0.03, 0.031))
rect(D1X - 0.022, 0.035, D1X + 0.022, 0.043)               # mid clamp cap and stem
rect(D1X - 0.006, 0.0, D1X + 0.006, 0.035)
rect(D1X - 0.04, -0.003, D1X + 0.04, 0.0)                  # purlin top flange, web, bottom flange
rect(D1X - 0.04, -0.1, D1X - 0.037, -0.003)
rect(D1X - 0.09, -0.103, D1X - 0.037, -0.1)
on("S-HIDN")
ln((D1X, 0.043), (D1X, -0.016))
on("S-STRC")
rect(D1X - 0.009, -0.013, D1X + 0.009, -0.003)
xe_ = D1X + 0.5                                            # end clamp
rect(xe_ - 0.2, 0.0, xe_, 0.035)
ln((xe_ - 0.2, 0.031), (xe_, 0.031))
pl([(xe_ - 0.012, 0.043), (xe_ + 0.03, 0.043), (xe_ + 0.03, 0.0), (xe_ + 0.004, 0.0), (xe_ + 0.004, 0.035), (xe_ - 0.012, 0.035)], closed=True)
rect(xe_ - 0.1, -0.003, xe_ + 0.08, 0.0)
on("S-HIDN")
ln((xe_ + 0.017, 0.043), (xe_ + 0.017, -0.016))
hd_ = 0.011
lead((D1X, 0.043), (D1X + 0.05, 0.2), "MID CLAMP, Al, M8 A2-70 BOLT,\\PSERRATED FLANGE NUT (BONDS FRAMES)", hd_)
lead((D1X - 0.12, 0.035), (D1X - 0.07, 0.12), "MODULE FRAME 35 mm", hd_)
lead((D1X - 0.038, -0.06), (D1X + 0.02, -0.15), "PURLIN, Z-SECTION, HDG", hd_)
lead((xe_ + 0.03, 0.03), (xe_ + 0.06, 0.1), "END CLAMP, Al", hd_)
lead((D1X + 0.12, 0.033), (D1X + 0.17, -0.22), "CLAMP ZONE PER MODULE MANUAL\\P(TYP. 0.20-0.25 L FROM ENDS)", hd_)
X("dimstyle.current", name="D-5")
on("G-DIM")
dim((D1X - gap_, 0.0), (D1X + gap_, 0.0), (D1X, -0.035), f"{1000 * LI['module_gap_m']:.0f} mm")
# detail 2: rafter to rear post
on("S-STRC")
rect(D2X - 0.075, -0.32, D2X + 0.075, 0.0)
rx_, ry_ = ca_, sa_
nxr, nyr = -sa_, ca_
d_raf = RAF_OFF - 0.115
pl([(D2X - 0.4 * rx_, -0.4 * ry_), (D2X + 0.4 * rx_, 0.4 * ry_), (D2X + 0.4 * rx_ + d_raf * nxr, 0.4 * ry_ + d_raf * nyr),
    (D2X - 0.4 * rx_ + d_raf * nxr, -0.4 * ry_ + d_raf * nyr)], closed=True)
on("E-EQP-THIN")
pl([(D2X - 0.07, -0.16), (D2X + 0.07, -0.16), (D2X + 0.07, 0.07 * math.tan(beta)), (D2X - 0.07, -0.07 * math.tan(beta))], closed=True)
on("S-STRC")
for q in ((D2X, -0.06), (D2X, -0.12)):
    circ(*q, 0.007)
for s_ in (-0.045, 0.045):
    cx_, cy_ = D2X + s_ * rx_ + d_raf / 2 * nxr, s_ * ry_ + d_raf / 2 * nyr
    circ(cx_, cy_, 0.007)
    ln((cx_ - 0.012 * rx_, cy_ - 0.012 * ry_ - 0.007), (cx_ + 0.012 * rx_, cy_ + 0.012 * ry_ - 0.007))
    ln((cx_ - 0.012 * rx_, cy_ - 0.012 * ry_ + 0.007), (cx_ + 0.012 * rx_, cy_ + 0.012 * ry_ + 0.007))
lead((D2X + 0.3 * rx_ + d_raf * nxr, 0.3 * ry_ + d_raf * nyr), (D2X + 0.45, 0.22), f"RAFTER (SLOPE {TILT:.0f}°)", hd_)
lead((D2X + 0.045 * rx_ + d_raf / 2 * nxr, 0.045 * ry_ + d_raf / 2 * nyr), (D2X + 0.42, 0.05),
     "2 x M12 8.8 HDG IN SLOTTED HOLES\\P(±20 mm ALONG THE SLOPE)", hd_)
lead((D2X + 0.07, -0.1), (D2X + 0.2, -0.08), "BRACKET PLATE, BOLTED TO THE POST WEB:\\P2 x M12 8.8 HDG (HEIGHT ADJUSTMENT ±30 mm)", hd_)
lead((D2X + 0.075, -0.25), (D2X + 0.15, -0.23), "POST, C-SECTION", hd_)
# detail 3: post at ground level
on("S-GRND")
ln((D3X - 0.45, 0), (D3X + 0.45, 0))
hatch([pl([(D3X - 0.45, 0), (D3X + 0.45, 0), (D3X + 0.45, -0.22), (D3X - 0.45, -0.22)], closed=True)], "EARTH", scale=0.002)
on("S-STRC")
h_p = rect(D3X - 0.075, -0.24, D3X + 0.075, 0.24)
X("draworder", handles=[h_p], order="front")
pl([(D3X - 0.1, 0.24), (D3X - 0.03, 0.24), (D3X - 0.01, 0.27), (D3X + 0.01, 0.21), (D3X + 0.03, 0.24), (D3X + 0.1, 0.24)])
pl([(D3X - 0.1, -0.24), (D3X - 0.03, -0.24), (D3X - 0.01, -0.21), (D3X + 0.01, -0.27), (D3X + 0.03, -0.24), (D3X + 0.1, -0.24)])
on("E-EQP-THIN")
hatch([rect(D3X - 0.075, -0.2, D3X + 0.075, 0.2)], "ANSI31", scale=0.004)
on("E-GRND")
pl([(D3X + 0.075, 0.12), (D3X + 0.25, 0.12), (D3X + 0.25, -0.15), (D3X + 0.45, -0.15)])
lead((D3X - 0.075, 0.15), (D3X - 0.17, 0.22), "ZONE ±0.2 m AT GROUND LEVEL:\\PEXTRA COATING (SOIL CLASS)", hd_)
lead((D3X + 0.2, 0.12), (D3X + 0.2, 0.21), "BONDING: Cu 16 mm² CLAMP\\PTO THE ROW EARTH CONDUCTOR", hd_)
lead((D3X + 0.075, -0.1), (D3X + 0.1, -0.22), "DRIVEN, NO CONCRETE.\\PPRE-DRILL + GROUT ONLY ON REFUSAL", hd_, wipe=True)

# ================================================================== MODEL: E-002 MV STATION (origin 800, 0)
EQX = 800.0
SL = M["station_layout"]
swd, shd = stns[0]["w"], stns[0]["h"]
xr0 = EQX - swd / 2
xr1, xt1 = xr0 + SL["rmu_len_m"], xr0 + SL["rmu_len_m"] + SL["tx_len_m"]
xl1 = xt1 + SL["lv_len_m"]
ys0, ys1 = -shd / 2, shd / 2
xtc = (xr1 + xt1) / 2
h50 = 0.055
on("E-EQP")
rect(xr0, ys0, xl1, ys1)
rect(xr0 + 0.05, ys0 + 0.05, xl1 - 0.05, ys1 - 0.05)
for xx in (xr1, xt1):
    rect(xx - 0.03, ys0 + 0.05, xx + 0.03, ys1 - 0.05)
on("E-EQP-THIN")
rmu_p = [("C", "CABLE\\PSWITCH"), ("V", "VCB TO\\PTX")]
for k, (cd, lab_) in enumerate(rmu_p):
    xa = xr0 + 0.3 + k * 0.6
    rect(xa, ys1 - 0.85, xa + 0.6, ys1 - 0.1)
    mt(xa + 0.3, ys1 - 0.47, lab_, 0.06, 0.55, "MC")
rect(xtc - 1.1, -0.7, xtc + 1.1, 0.7)
for sg in (-1, 1):
    rect(xtc - 1.0, sg * 0.7, xtc + 1.0, sg * 0.95)
    for k in range(11):
        ln((xtc - 0.9 + k * 0.18, sg * 0.7), (xtc - 0.9 + k * 0.18, sg * 0.95))
for k in range(3):
    circ(xtc - 0.75, -0.3 + k * 0.3, 0.07)
for k in range(3):
    circ(xtc + 0.75, -0.3 + k * 0.3, 0.07)
mt(xtc, 0.0, f"{MVD['tx_kva']} kVA\\PONAN", 0.08, 1.2, "MC")
lv_p = ["ACB\\PINCOMER", "FEEDERS\\PQ-01..05", "FEEDERS\\PQ-06..09", "AUX, IMD\\PSPD"]
for k, lab_ in enumerate(lv_p):
    xa = xt1 + 0.2 + k * 0.6
    rect(xa, ys1 - 0.9, xa + 0.6, ys1 - 0.1)
    mt(xa + 0.3, ys1 - 0.5, lab_, 0.05, 0.58, "MC")
on("E-EQP-HID")
rect(xtc - 1.4, -1.3, xtc + 1.4, 1.3)
rect(xr0, ys0 - 1.0, xl1, ys0)
on("E-CBL")
pl([(xtc + 0.75, 0.0), (xt1 + 0.5, 0.0), (xt1 + 0.5, ys1 - 0.9)])
pl([(xr0 + 1.2, ys1 - 0.85), (xr0 + 1.2, 0.0), (xtc - 0.75, 0.0)])
mvx = xr0 + SL["rmu_off_m"]
pl([(mvx, ys1 - 0.85), (mvx, ys1 + 1.0)])
X("solid", points=[[mvx, ys1 + 1.25], [mvx - 0.09, ys1 + 0.95], [mvx + 0.09, ys1 + 0.95]])
pl([(xl1 + 1.6, -0.8), (xl1 - 0.35, -0.8)])
X("solid", points=[[xl1 - 0.35, -0.8], [xl1 - 0.1, -0.71], [xl1 - 0.1, -0.89]])
on("E-EQP-THIN")
hatch([rect(xl1 - 0.7, -1.5, xl1 - 0.15, -0.2)], "ANSI31", scale=0.02)
hatch([rect(mvx - 0.25, ys1 - 0.85 - 0.5, mvx + 0.25, ys1 - 0.85)], "ANSI31", scale=0.02)
for xa_ in (xr0 + 1.6, xtc + 1.2, xl1 - 0.9):
    rect(xa_ - 0.2, ys0 + 0.15, xa_ + 0.2, ys0 + 0.25)
# doors, swinging out to the south
on("E-EQP-THIN")
for hx, w_, a0, a1, sg in ((xr0 + 0.3, 0.9, 270, 0, 1), (xr1 + 0.25, 1.35, 270, 0, 1), (xt1 - 0.25, 1.35, 180, 270, -1),
                          (xt1 + 0.3, 1.1, 270, 0, 1), (xl1 - 0.3, 1.1, 180, 270, -1)):
    ln((hx, ys0), (hx, ys0 - w_))
    arc(hx, ys0, w_, a0, a1)
on("G-ANNO")
style("ENGB")
for xm, lab_ in (((xr0 + xr1) / 2, "RMU"), (xtc, "TRANSFORMER"), ((xt1 + xl1) / 2, "LV BOARD")):
    tx(xm, ys0 + 0.45, lab_, 0.09, "BC")
style("ENG")
lead((xtc + 1.3, -1.25), (xl1 + 0.5, -2.35), "OIL CONTAINMENT UNDER THE TRANSFORMER,\\P110 % OF THE OIL VOLUME", h50)
lead((xr0 + 1.2, -0.5), (xr0 - 0.5, -1.4), "MV CABLE RMU -> TRANSFORMER\\P3 x 1 x 50 mm² Cu, 12/20 kV", h50)
lead((xt1 + 0.5, 0.4), (xl1 + 0.5, 1.6), "LV LINK TRANSFORMER -> ACB\\P(BUSDUCT OR 4 x 3(1x630) Al)", h50)
lead((mvx, ys1 + 0.7), (xr0 - 0.5, ys1 + 1.0), f"MV CABLE TO MV SWITCHGEAR, IN T2\\P{MVD['mv'][0]['cable']}", h50)
lead((xl1 - 0.4, -1.2), (xl1 + 0.5, -1.4), "GLAND PLATE: LV CABLES FROM T1,\\P9 CIRCUITS 3(1x500) Al, VIA BASE VOID", h50)
lead((xl1 - 0.9, ys0 + 0.25), (xl1 + 0.5, ys0 + 0.15), "EARTH BAR IN EACH COMPARTMENT,\\PTIED TO THE RING (FOUNDATION PLAN)", h50)
lead((xr0 + 0.6, ys0 - 0.6), (xr0 - 0.5, ys0 - 0.25), "KEEP CLEAR 1.0 m: DOOR SWING\\PAND OPERATING SPACE", h50)
lead((xr0 + 0.4, ys1 - 0.4), (xr0 - 0.5, ys1 - 0.2), "RMU 24 kV, 630 A, 16 kA 1 s\\PSELF-POWERED RELAY", h50)
X("dimstyle.current", name="D-25")
on("G-DIM")
dim((xr0, ys1), (xl1, ys1), (EQX, ys1 + 1.65), f"{swd:.2f}")
dim((xr0, ys1), (xr1, ys1), ((xr0 + xr1) / 2, ys1 + 0.6), f"{SL['rmu_len_m']:.2f}")
dim((xr1, ys1), (xt1, ys1), (xtc, ys1 + 0.6), f"{SL['tx_len_m']:.2f}")
dim((xt1, ys1), (xl1, ys1), ((xt1 + xl1) / 2, ys1 + 0.6), f"{SL['lv_len_m']:.2f}")
dim((xl1, ys0), (xl1, ys1), (xl1 + 0.3, 0.0), f"{shd:.2f}")
dim((xr0, ys0), (xr0, ys0 - 1.0), (xr0 - 0.25, ys0 - 0.5), "1.00")
# south elevation, ground at y = -9
YE = -9.0
on("S-GRND")
ln((xr0 - 0.6, YE), (xl1 + 0.6, YE))
hatch([pl([(xr0 - 0.6, YE), (xl1 + 0.6, YE), (xl1 + 0.6, YE - 0.15), (xr0 - 0.6, YE - 0.15)], closed=True)], "EARTH", scale=0.012)
on("E-EQP")
rect(xr0 - 0.3, YE, xl1 + 0.3, YE + 0.2)
rect(xr0, YE + 0.2, xl1, YE + 0.4)
rect(xr0, YE + 0.4, xl1, YE + 2.9)
rect(xr0 - 0.1, YE + 2.9, xl1 + 0.1, YE + 3.0)
on("E-EQP-THIN")
for xa, xb, split in ((xr0 + 0.3, xr0 + 1.2, False), (xr1 + 0.25, xt1 - 0.25, True), (xt1 + 0.3, xl1 - 0.3, True)):
    rect(xa, YE + 0.5, xb, YE + 2.6)
    if split:
        ln(((xa + xb) / 2, YE + 0.5), ((xa + xb) / 2, YE + 2.6))
hatch([rect(xr1 + 0.4, YE + 0.7, xt1 - 0.4, YE + 1.4)], "ANSI31", scale=0.02)
hatch([rect(xr1 + 0.4, YE + 1.8, xt1 - 0.4, YE + 2.45)], "ANSI31", scale=0.02)
for xa_ in (xr0 + 0.75, xtc, (xt1 + xl1) / 2):
    color("220,40,40")
    rect(xa_ - 0.2, YE + 1.55, xa_ + 0.2, YE + 1.85)
    color()
on("G-ANNO")
for xm, lab_ in (((xr0 + 0.3 + xr0 + 1.2) / 2, "RMU"), ((xt1 + xl1) / 2, "LV BOARD")):
    mt(xm, YE + 1.2, lab_, h50, 1.6, "MC")
mt((xr1 + 0.4 + xtc - 0.2) / 2 - 0.05, YE + 1.6, "LOUVRED DOORS\\P(SAND TRAP)", h50, 1.0, "MC")
X("dimstyle.current", name="D-25")
on("G-DIM")
dim((xl1 + 0.3, YE), (xl1 + 0.3, YE + 3.0), (xl1 + 0.6, YE + 1.5), "3.00")
dim((xr0 - 0.3, YE), (xr0 - 0.3, YE + 0.2), (xr0 - 0.55, YE + 0.1), "0.20")
# foundation and earthing plan at 1:100 (origin 830, 0)
FX = 830.0
on("E-EQP")
rect(FX - swd / 2 - 0.3, ys0 - 0.3, FX + swd / 2 + 0.3, ys1 + 0.3)
on("E-EQP-HID")
rect(FX - swd / 2, ys0, FX + swd / 2, ys1)
fxt = FX + (xtc - EQX)
rect(fxt - 1.4, -1.3, fxt + 1.4, 1.3)
on("E-EQP-THIN")
hatch([rect(FX + swd / 2 - 0.9, -1.6, FX + swd / 2 - 0.15, -0.1)], "ANSI31", scale=0.04)
hatch([rect(FX - swd / 2 + SL["rmu_off_m"] - 0.3, 0.3, FX - swd / 2 + SL["rmu_off_m"] + 0.3, 1.8)], "ANSI31", scale=0.04)
on("E-GRND")
rx0_, rx1_, ry0_, ry1_ = FX - swd / 2 - 1.5, FX + swd / 2 + 1.5, ys0 - 1.5, ys1 + 1.5
rect(rx0_, ry0_, rx1_, ry1_)
for q in ((rx0_, ry0_), (rx1_, ry0_), (rx1_, ry1_), (rx0_, ry1_)):
    circ(q[0], q[1], 0.18)
    ln((q[0] - 0.25, q[1]), (q[0] + 0.25, q[1]))
    ln((q[0], q[1] - 0.25), (q[0], q[1] + 0.25))
pl([(FX - 1.0, ry0_), (FX - 1.0, ys0 + 0.2)])
pl([(FX + 2.5, ry0_), (FX + 2.5, ys0 + 0.2)])
pl([(rx1_, 0.6), (rx1_ + 3.0, 0.6)])
pl([(rx0_ + 1.0, ry1_), (rx0_ + 1.0, ry1_ + 2.5)])
h100 = 0.22
lead((rx0_ + 2.0, ry0_), (rx0_ + 3.0, ry0_ - 1.2), "EARTH RING, BARE Cu 50 mm², 0.6 m DEEP", h100)
lead((rx0_, ry0_), (rx0_ + 1.0, ry0_ - 2.4), "4 RODS Ø16 x 2.4 m, Cu-BONDED STEEL, AT THE CORNERS", h100)
lead((fxt + 1.4, 1.0), (fxt + 2.0, ry1_ + 1.1), "OIL SUMP UNDER THE TRANSFORMER", h100)
lead((FX - swd / 2 - 0.3, ys1 + 0.1), (FX - swd / 2 + 0.7, ry1_ + 2.1), "CONCRETE PAD, CABLE VOIDS HATCHED", h100)
lead((rx1_ + 1.5, 0.6), (rx1_ + 0.8, ry1_ + 3.1), "TO THE T1 / T2 EARTH CONDUCTORS", h100)
X("dimstyle.current", name="D-100")
on("G-DIM")
dim((rx0_, ry0_), (FX - swd / 2 - 0.3, ry0_), ((rx0_ + FX - swd / 2) / 2, ry0_ - 0.8), "1.20")
dim((FX - swd / 2 - 0.3, ys1 + 0.3), (FX + swd / 2 + 0.3, ys1 + 0.3), (FX, ys1 + 0.9), f"{swd + 0.6:.2f}")
dim((FX + swd / 2 + 0.3, ys0 - 0.3), (FX + swd / 2 + 0.3, ys1 + 0.3), (FX + swd / 2 + 0.9, 0.0), f"{shd + 0.6:.2f}")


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
    ("G-002", "ENERGY YIELD REPORT", "LOSS DIAGRAM, MONTHLY, P-VALUES", "NTS"),
    ("C-101", "GENERAL ARRANGEMENT", "PV PLANT LAYOUT", f"{ratio(SC_SITE)}, {ratio(SC_DET)}"),
    ("C-102", "SETTING-OUT PLAN", "CONTROL POINTS, TABLE COORDINATES", ratio(SC_SITE)),
    ("C-103", "PILE LAYOUT PLAN", "PILE IDs, SCHEDULE, TYPICAL BAY", f"{ratio(SC_SITE)}, 1:200"),
    ("E-001", "SINGLE LINE DIAGRAM", "20 kV CONNECTION TO PV STRINGS", "NTS"),
    ("E-002", "MV STATION LAYOUT", "PLAN, ELEVATION, FOUNDATION, EARTHING", "1:25, 1:100"),
    ("E-003", "TYPICAL DC SCHEMATIC", "STRINGS, PROTECTION, EARTHING", "NTS"),
    ("E-101", "CABLE ROUTING, TRENCHES", "AND EARTHING PLAN", f"{ratio(SC_SITE)}, {ratio(SC_TR)}"),
    ("E-102", "STRING MAP, WEST HALF", "MVS-A: INV-01 TO INV-09", ratio(SC_STR)),
    ("E-103", "STRING MAP, EAST HALF", "MVS-B: INV-10 TO INV-18", ratio(SC_STR)),
    ("E-201", "INVERTER, CABLE AND", "DESIGN CHECK SCHEDULES, BOM", "NTS"),
    ("E-202", "DC STRING CONNECTION", "DIAGRAM, ALL INVERTERS", "NTS"),
    ("E-401", "CABLE SCHEDULE", "DC, LV, MV AND EARTHING", "NTS"),
    ("E-501", "LABELLING PLAN", "LABELS, SIGNS AND LOCATIONS", "1:1500"),
    ("S-101", "MOUNTING STRUCTURE", "SECTION, PLAN AND ROW SPACING", f"{ratio(SC_SEC)}, {ratio(SC_PLAN)}"),
    ("S-102", "MOUNTING TABLE DETAILS", "ELEVATION, SECTION, CONNECTIONS", "1:100, 1:20, 1:5"),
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
grid_table(30, 398, [55, 200, 45, 15], idx, h=2.0, row_h=4.2)
bold(30, 316, "WHAT HAS TO BE DESIGNED FOR A 5 MW PLANT - AND WHAT THIS SET COVERS", 3.5, "TL")
disc = [
    ["DISCIPLINE", "DELIVERABLES", "INPUTS NEEDED", "IN THIS SET", "AUTOMATION"],
    ["Site & survey", "Topo survey, cadastre, geotech + soil chemistry, hydrology/flood, land allocation (Natural Resources)", "Field survey, boreholes, rainfall", "Assumed; C-102 grid", "Field work; import scripted"],
    ["Layout & stringing", "Array layout, setbacks, row pitch, roads, fire breaks, inverter blocks, string map", "Boundary, topo, module & inverter data", "C-101, E-102/103, S-101", "Scripted"],
    ["Energy yield", "Hourly simulation, loss tree, P50/P90, clipping and export limit", "TMY weather, layout, losses", "G-002", "Scripted (pvlib)"],
    ["DC electrical", "String sizing, fusing check, DC cables, SPD, isolation", "Datasheets, design temperatures", "E-001, E-003, E-202, E-401", "Scripted"],
    ["AC / MV electrical", "LV cables, transformers, RMU, MV switchgear, aux supply, DC battery", "Blocks, grid voltage, cable data", "E-001, E-002, E-101, E-401", "Scripted"],
    ["Grid connection", "POC, metering, protection settings, short-circuit / load-flow / PQ study", "Distribution co. network data", "Assumed values", "Scripted study, utility approves"],
    ["Earthing & lightning", "Earth grid (IEEE 80), bonding, LPS risk (IEC 62305-2), SPD coordination", "Soil resistivity test", "Concept (E-002, E-401)", "Scripted after tests"],
    ["Civil", "Grading, drainage and culverts, roads, fence, trenches, pads, sand-drift protection", "Topo, geotech, hydrology", "C-101/102/103 (concept)", "Scripted + engineer"],
    ["Structural", "Mounting and piles: Topic 6 wind, Standard 2800 seismic, corrosion", "Geotech, pile tests, wind data", "S-101, S-102, C-103", "Vendor tool + engineer"],
    ["Buildings & aux", "Control building, water tanks, lighting, HVAC, aux power", "Owner brief", "Shown, not designed", "Templates"],
    ["SCADA & security", "Plant controller, monitoring, telemetry to distribution co., CCTV, intrusion", "Utility SCADA requirements", "PPC on E-001 only", "Templates + engineer"],
    ["Documents & permits", "Calc book, specs, BOM, SATBA / Tavanir / DoE, water-use permit, IFC, as-built", "All of the above", "Schedules, BOM, E-401", "AI drafts, engineer signs"],
    ["Commissioning", "IEC 62446-1 test plan and sheets, handover dossier", "As-built data", "Labels E-501", "Forms scripted, tests on site"],
]
grid_table(30, 309, [40, 235, 100, 85, 70], disc, h=2.0, row_h=5.8)
bold(30, 219, "MONTHLY ENERGY, P50 YEAR 1 (MWh) - DETAIL ON G-002", 3.5, "TL")
on("P-LEG")
base_y, bar_w, k_ = 120.0, 17.0, 0.065
ln((30, base_y), (30 + 12 * 24 + 6, base_y))
for mi, val in enumerate(EN["monthly_mwh"]):
    x0 = 36 + mi * 24
    color("70,110,170")
    hatch([rect(x0, base_y, x0 + bar_w, base_y + val * k_)], "SOLID")
    color()
    tx(x0 + bar_w / 2, base_y + val * k_ + 2, f"{val:,.0f}", 2.0, "BC")
    tx(x0 + bar_w / 2, base_y - 3, "JFMAMJJASOND"[mi], 2.4, "TC")
mt(340, 214, f"ANNUAL P50: {EN['p50_mwh']:,} MWh\\PP90 (1 YEAR, σ {EN['sigma']:.0%}): {EN['p90_mwh']:,} MWh\\P"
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

# ---- C-102: setting-out plan
SITE_FRZ_D = ["E-PV-MODL", "G-DIM", "G-DETAIL"] + FRZ_COMMON + FRZ_CIVIL + FRZ_DETAIL_ONLY
grey_t = {"E-PV-TABL": "175,175,175", "E-PV-BLK": "200,200,200", "C-ROAD-HATCH": "235,235,235", "E-INV": "120,120,120"}
new_sheet("C-102")
vport((25, 254), (646, 580), SC_SITE, site_ctr, freeze=SITE_FRZ_D + ["E-PV-BLK"], thaw=["C-SETOUT", "C-SETOUT-TXT"], colors=grey_t)
on("P-NOTE")
bold(30, 252, "SETTING-OUT PLAN", 3.5, "TL")
tx(100, 252, sc(SC_SITE), 2.5, "TL")
scalebar(135, 248.5, SC_SITE, 25, 4)
X("insert", name="NORTH", at=[628, 560], scale=1.0)
bold(30, 241, "TABLE SETTING-OUT POINTS: SW CORNER OF EACH TABLE (LOCAL GRID, m)", 3.0, "TL")
so_rows = sorted(tables, key=lambda t: (t["side"], t["row"], t["x"]))
per_col = 54
for g in range(math.ceil(len(so_rows) / per_col)):
    chunk = so_rows[g * per_col:(g + 1) * per_col]
    rows = [["TABLE", "E", "N", "INV"]] + [[t["tag"], f"{t['x']:.3f}", f"{t['y']:.3f}", f"{t['inv']:02d}"] for t in chunk]
    grid_table(25 + g * 71, 234, [17, 19, 19, 14], rows, h=1.75, row_h=3.95, just=["L", "R", "R", "C"])
bold(318, 241, "KEY POINTS (LOCAL GRID, m)", 3.0, "TL")
kp_rows = [["POINT", "DESCRIPTION", "E", "N"]] + [[nm, d_, f"{x_:.2f}", f"{y_:.2f}"] for nm, d_, x_, y_ in KEYP]
grid_table(318, 234, [16, 128, 21, 21], kp_rows, h=1.75, row_h=4.3, just=["L", "L", "R", "R"])
notes_ = (f"TABLE CORNERS FROM THE SW CORNER (E0, N0):\\P"
          f"SE = (E0 + {TL:.3f}, N0)\\PNE = (E0 + {TL:.3f}, N0 + {TD:.3f})\\PNW = (E0, N0 + {TD:.3f})\\P"
          f"ALL TABLES FACE DUE SOUTH; LONG SIDES ALONG THE LOCAL E AXIS.\\P\\P"
          f"PILES OF A TABLE, FRAME k = 1..{F_N} FROM THE WEST:\\P"
          f"E = E0 + {F_OV:.3f} + (k - 1) x {F_SP:.3f}\\P"
          f"N = N0 + {PILE_DY['F']:.3f} (FRONT)  /  N0 + {PILE_DY['R']:.3f} (REAR)\\P"
          f"PILE IDs AND THE PILE SCHEDULE: C-103.")
mt(510, 234, notes_, 2.0, 132)
SO_LEG = [("C-SETOUT", "cp", "SURVEY CONTROL POINT CP1-CP4"), ("C-SETOUT", "cross", "TABLE SETTING-OUT POINT (SW CORNER)"),
          ("C-SETOUT", "circle", "KEY POINT (TABLE OF KEY POINTS)"), ("C-PROP", "line", "SITE BOUNDARY"),
          ("E-PV-TABL", "rect", "PV TABLE (GREYED)", "175,175,175")]
on("P-LEG")
bold(655, 575, "LEGEND", 3.0, "TL")
yy = 566
for lay, kind, lab_, *col_ in SO_LEG:
    on(lay)
    if col_:
        color(col_[0])
    if kind == "cp":
        circ(667, yy, 2.0)
        pl([(667, yy + 1.6), (665.6, yy - 0.8), (668.4, yy - 0.8)], closed=True)
    elif kind == "cross":
        ln((665, yy), (669, yy))
        ln((667, yy - 2), (667, yy + 2))
    elif kind == "circle":
        circ(667, yy, 1.1)
    elif kind == "line":
        ln((657, yy), (677, yy))
    else:
        rect(657, yy - 2, 677, yy + 2)
    color()
    on("P-LEG")
    tx(682, yy, lab_, 2.2, "ML")
    yy -= 7
notes_column(yy - 3, "SETTING-OUT NOTES",
             "1. LOCAL GRID: ORIGIN AT BOUNDARY POINT P1, +N = GRID NORTH (TAKEN AS TRUE NORTH). THE SURVEYOR TIES "
             "CP1-CP4 TO UTM ZONE 40N (STATIC GNSS, 2 h PER POINT) AND ISSUES THE TRANSFORMATION BEFORE ANY SETTING-OUT.\\P"
             "2. TOLERANCES: TABLE CORNERS ±20 mm IN PLAN; PILES ±25 mm IN PLAN, ±20 mm IN LEVEL, PLUMB WITHIN 1 %; "
             "ROW STRAIGHTNESS ±10 mm OVER ONE TABLE.\\P"
             "3. NO LEVELS ON THIS SHEET: GRADING AND PILE-TOP LEVELS FOLLOW THE TOPOGRAPHIC SURVEY. KEEP THE TABLE PLANE "
             "FLAT; TAKE GROUND UNDULATION IN THE PILE EMBEDMENT, NOT IN THE TILT.\\P"
             "4. CHECK EVERY ROW FROM TWO CONTROL POINTS BEFORE PILING. RECORD AS-BUILT PILE POSITIONS AGAINST THE PILE IDs (C-103).\\P"
             f"5. EVERY TABLE AND PILE COORDINATE IS ALSO IN {DWG}-setting-out.csv AND {DWG}-piles.csv, WRITTEN BY THE SAME BUILD.")

# ---- C-103: pile layout plan
new_sheet("C-103")
vport((25, 300), (646, 580), SC_SITE, site_ctr, freeze=SITE_FRZ_D + ["E-PV-TXT"], thaw=["S-PILE"], colors=grey_t)
on("P-NOTE")
bold(30, 298, f"PILE LAYOUT - {SUM['piles']:,} PILES", 3.5, "TL")
tx(100, 298, sc(SC_SITE), 2.5, "TL")
scalebar(135, 294.5, SC_SITE, 25, 4)
X("insert", name="NORTH", at=[628, 560], scale=1.0)
SC_BAY = 5.0
vport((25, 45), (420, 278), SC_BAY, (px0 + 34.5, py0 + 16.5),
      freeze=SITE_FRZ_D + ["E-PV-TXT", "G-ANNO", "G-GRID", "C-PROP"], thaw=["S-PILE", "S-PILE-TXT", "S-PILE-DIM"],
      colors={"E-PV-TABL": "150,150,150", "E-PV-MODL": "215,215,215", "E-PV-BLK": "200,200,200"},
      title=(f"TYPICAL BAY - {t0['tag']}, {t0n['tag']}, {t0r['tag']} (PILE IDs)", sc(SC_BAY)), bar=(5, 4), frame=True)
on("P-NOTE")
bold(430, 290, "PILES PER INVERTER BLOCK", 3.0, "TL")
pr_rows = [["BLOCK", "TABLES", "FRONT", "REAR", "TOTAL"]]
for i in invs:
    own = [p_ for p_ in piles if p_["inv"] == i["tag"]]
    pr_rows.append([i["tag"], str(i["tables"]), str(sum(p_["type"] == "F" for p_ in own)), str(sum(p_["type"] == "R" for p_ in own)), str(len(own))])
pr_rows.append(["TOTAL", str(SUM["n_tables"]), str(sum(p_["type"] == "F" for p_ in piles)), str(sum(p_["type"] == "R" for p_ in piles)), fmt(len(piles))])
grid_table(430, 284, [24, 22, 22, 22, 24], pr_rows, h=1.9, row_h=4.4, just=["L", "R", "R", "R", "R"], bold_last=True)
bold(552, 290, "PILE TYPES", 3.0, "TL")
pt_rows = [["TYPE", "ABOVE GL", "EMBED", "LENGTH", "QTY"]] + [
    [fr, f"{POST_TOP[fr]:.2f}", f"{emb:.2f}*", f"{POST_TOP[fr] + emb:.2f}", fmt(sum(p_['type'] == fr for p_ in piles))] for fr in ("F", "R")]
grid_table(552, 284, [14, 20, 18, 20, 20], pt_rows, h=1.9, row_h=5.0, just=["L", "R", "R", "R", "R"])
mt(552, 266, "F = FRONT (SOUTH) POST, R = REAR POST.\\PABOVE GL: FINISHED GROUND TO THE\\PRAFTER SEAT (S-102), IN m.\\P"
   f"*EMBEDMENT {emb:.1f} m IS A PLACEHOLDER\\PUNTIL THE PILE TESTS.\\P\\P"
   "PILE ID = TABLE TAG - FRAME - F/R\\PE.G. W03-04-2R: WEST HALF, ROW 03,\\PTABLE 04, FRAME 2 FROM THE WEST,\\PREAR POST.", 2.0, 92)
mt(430, 188, f"SETTING OUT (C-102): FROM THE TABLE SW CORNER (E0, N0), PILE k (1..{F_N}) IS AT "
   f"E = E0 + {F_OV:.3f} + (k-1) x {F_SP:.3f};  N = N0 + {PILE_DY['F']:.3f} (F) OR N0 + {PILE_DY['R']:.3f} (R).\\P"
   f"ALL {len(piles):,} PILE COORDINATES: {DWG}-piles.csv.", 2.1, 212)
on("P-LEG")
bold(655, 575, "LEGEND", 3.0, "TL")
on("S-PILE")
hatch([circ(667, 566, 0.9)], "SOLID")
on("P-LEG")
tx(682, 566, "PILE (DRIVEN STEEL POST)", 2.2, "ML")
on("E-PV-TABL")
color("150,150,150")
rect(657, 557, 677, 561)
color()
on("P-LEG")
tx(682, 559, "PV TABLE (GREYED)", 2.2, "ML")
notes_column(548, "PILING NOTES",
             "1. DRIVEN STEEL PILES, NO CONCRETE. WHERE CEMENTED GRAVEL STOPS THE DRIVING ABOVE 80 % OF THE EMBEDMENT, "
             "PRE-DRILL A SMALLER HOLE AND REDRIVE, OR GROUT; RECORD EVERY CASE AGAINST THE PILE ID.\\P"
             "2. TEST PILES BEFORE PRODUCTION: PULL-OUT AND LATERAL LOAD TESTS ON AT LEAST 3 PILES PER SOIL ZONE "
             "FROM THE GEOTECHNICAL REPORT. THE TESTS SET THE EMBEDMENT AND THE PILE SECTION.\\P"
             "3. LOADS: NATIONAL BUILDING REGULATIONS TOPIC 6 WIND (YAZD BASIC SPEED, EXPOSURE), TILTED-ARRAY PRESSURE "
             "COEFFICIENTS FROM WIND-TUNNEL DATA, EDGE ROWS CHECKED SEPARATELY; STANDARD 2800 SEISMIC.\\P"
             "4. CORROSION: HOT-DIP GALVANIZED TO THE SOIL CORROSIVITY CLASS FROM THE SOIL CHEMISTRY; EXTRA COATING "
             "AT GROUND LEVEL (S-102, DETAIL 3).\\P"
             "5. TOLERANCES ±25 mm PLAN, ±20 mm LEVEL, PLUMB WITHIN 1 %. LEVELS FROM THE TOPOGRAPHIC SURVEY.\\P"
             "6. SCOUR: GRAVEL AROUND THE PILES IN THE DRAINAGE PATHS, TO THE HYDROLOGY STUDY.")

# ---- E-002: MV station layout
new_sheet("E-002")
SC_EQ = 40.0
vport((25, 255), (646, 580), SC_EQ, (EQX + 0.3, 0.05),
      title=(f"EQUIPMENT PLAN - {stns[0]['tag']} (WEST OF THE ROAD; {stns[1]['tag']} IS ITS MIRROR IMAGE)", sc(SC_EQ)), bar=(0.5, 4))
X("insert", name="NORTH", at=[628, 560], scale=1.0)
vport((25, 85), (470, 232), SC_EQ, (EQX + 0.3, YE + 1.35), title=("SOUTH ELEVATION", sc(SC_EQ)), bar=(0.5, 4))
vport((480, 85), (646, 232), 10.0, (FX + 0.5, 0.3), title=("FOUNDATION AND EARTHING PLAN", sc(10.0)), bar=(2, 3), frame=True)
on("P-NOTE")
bold(655, 575, "EQUIPMENT", 3.0, "TL")
eq_rows = [["ITEM", "DESCRIPTION"],
           ["TRANSFORMER", f"{MVD['tx_kva']} kVA ONAN 20/0.8 kV {MVD['tx_vector'].split(' ')[0]}, uk {MVD['tx_uk'] * 100:.0f} %"],
           ["", "ALTITUDE 1,300 m, AMBIENT 45 °C (IEC 60076-2)"],
           ["RMU", f"24 kV 630 A {MVD['mv_swg_ka']} kA 1 s: CABLE SWITCH + VCB"],
           ["", "SELF-POWERED RELAY 50/51, 50N/51N; TX TEMP TRIP"],
           ["LV BOARD", f"800 V IT, {MVD['lv_busbar_a']} A, {MVD['lv_board_ka']} kA / {MVD['lv_board_peak_ka']} kA PEAK"],
           ["", f"ACB INCOMER + {max(MVD['n_inv_per_station'].values())} MCCB {INV['lv_breaker_frame_a']} A, Ir {INV['lv_breaker_ir_a']} A"],
           ["", "SPD TYPE 1+2, IMD (IT SYSTEM), METERING"],
           ["SKID AUX", f"{MVD['skid_aux_kva']} kVA 800/400 V: LIGHTS, FANS, HEATERS"],
           ["ENCLOSURE", "STEEL, IP54, C4 COATING, SAND-TRAP LOUVRES"],
           ["PAD", f"CONCRETE {swd + 0.6:.1f} x {shd + 0.6:.1f} m, OIL SUMP, CABLE VOIDS"],
           ["EARTHING", "Cu 50 mm² RING + 4 RODS, BARS PER ROOM"]]
yb_ = grid_table(655, 569, [30, 142], eq_rows, h=1.85, row_h=5.0)
notes_column(yb_ - 5, "NOTES",
             "1. LAYOUT FROM THE DESIGN MODEL: RMU AT THE OUTER END, LV BOARD AT THE ROAD END NEXT TO THE LV TRENCH T1, "
             f"SO THE {max(MVD['n_inv_per_station'].values())} LV CIRCUITS ARE AS SHORT AS POSSIBLE. THE MV CABLE LEAVES THE RMU END TO THE NORTH (E-101).\\P"
             "2. OPERATING SPACE IN FRONT OF EVERY DOOR, MIN. 1.0 m, KEPT FREE OF CABLE PITS AND KERBS (IEC 61936-1).\\P"
             "3. TRANSFORMER: OIL SUMP FOR 110 % OF THE OIL, FLAME TRAP TO THE SUMP. NO OTHER EQUIPMENT WITHIN 3 m OF THE "
             "TRANSFORMER DOORS EXCEPT THE SKID ITSELF.\\P"
             "4. EARTHING: FINAL RING AND ROD DESIGN AFTER THE SOIL RESISTIVITY TEST AND THE IEEE 80 STEP AND TOUCH CHECK.\\P"
             "5. SIGNS AND LABELS: E-501 (L05-L09, L11).\\P"
             "6. SKID MAKER'S TYPE-TESTED DESIGN (IEC 62271-202) GOVERNS; THIS SHEET FIXES THE INTERFACES: "
             "CABLE ENTRIES, PAD, EARTHING AND ACCESS.", h=2.0)

# ---- E-003: typical DC schematic, INV-01
new_sheet("E-003")
inv1 = invs[0]
own1 = sorted([s_ for s_ in STRS if s_["inv"] == inv1["tag"]], key=lambda s_: (s_["mppt"], s_["input"]))
on("E-SLD-TXT")
bold(335, 577, f"TYPICAL DC SCHEMATIC - {inv1['tag']} (MVS-{inv1['station']}), {len(own1)} STRINGS OF {MPS} MODULES, "
     f"{inv1['strings'] * SZ['string_kwp']:.2f} kWp", 4.0, "MC")
MW_, MP_ = 3.4, 4.3
XM0 = 54.0
for n_, s_ in enumerate(own1):
    m_, q_ = s_["mppt"] - 1, s_["input"] - 1
    y = 556 - m_ * 21.5 - q_ * 9.0
    on("E-SLD-TXT")
    bold(30, y + 0.8, s_["id"], 1.8, "ML")
    tx(30, y - 2.6, f"{s_['table']} {'LOW' if q_ == 0 else 'UP'}", 1.6, "ML")
    on("E-SLD-THIN")
    for k in range(MPS):
        xa = XM0 + k * MP_
        rect(xa, y - 1.7, xa + MW_, y + 1.7)
        ln((xa, y - 1.7), (xa + MW_, y + 1.7))
        if k:
            ln((xa - MP_ + MW_, y), (xa, y))
    xe2 = XM0 + (MPS - 1) * MP_ + MW_
    on("E-SLD")
    ln((xe2, y), (178, y))
    pl([(XM0, y), (XM0 - 2.5, y), (XM0 - 2.5, y - 3.3), (178, y - 3.3)])
    for yy_ in (y, y - 3.3):
        pl([(178, yy_ + 0.9), (179.6, yy_), (178, yy_ - 0.9)])
        pl([(180.4, yy_ + 0.9), (182, yy_), (180.4, yy_ - 0.9)])
        ln((182, yy_), (250, yy_))
    on("E-SLD-TXT")
    tx(186, y + 0.5, f"+  {s_['run_m']:.0f} m", 1.6, "BL")
    tx(186, y - 2.8, "-", 1.6, "BL")
INVX0, INVX1, INVY0, INVY1 = 250.0, 432.0, 292.0, 566.0
on("E-SLD")
rect(INVX0, INVY0, INVX1, INVY1)
on("E-SLD-TXT")
bold(INVX1 - 2, INVY1 - 3, f"{inv1['tag']}: {INV_KW} kW, {INV['v_dc_max_v']} V DC, {INV['n_mppt']} MPPT x {INV['inputs_per_mppt']}", 2.4, "TR")
for m_ in range(INV["n_mppt"]):
    yA = 556 - m_ * 21.5
    yp, yn = yA - 4.5, yA - 7.75
    on("E-SLD")
    ln((256, yA), (256, yA - 9.0))
    ln((260, yA - 3.3), (260, yA - 12.3))
    for q in ((256, yA), (256, yA - 9.0), (260, yA - 3.3), (260, yA - 12.3)):
        hatch([circ(q[0], q[1], 0.5)], "SOLID")
    ln((250, yA), (256, yA))
    ln((250, yA - 9.0), (256, yA - 9.0))
    ln((250, yA - 3.3), (260, yA - 3.3))
    ln((250, yA - 12.3), (260, yA - 12.3))
    ln((256, yp), (270, yp))
    ln((260, yn), (270, yn))
    for yy_ in (yp, yn):
        ln((270, yy_), (275.5, yy_ + 1.8))
        ln((276.5, yy_), (284, yy_))
    on("E-SLD-COM")
    ln((272.5, yp + 0.8), (272.5, yn + 0.8))
    on("E-SLD-THIN")
    rect(284, yA - 10.5, 302, yA - 1.8)
    on("E-SLD-TXT")
    tx(293, yA - 6.1, f"MPPT {m_ + 1:02d}", 1.7, "MC")
    on("E-SLD")
    ln((302, yp), (316, yp))
    ln((302, yn), (320, yn))
    hatch([circ(316, yp, 0.5)], "SOLID")
    hatch([circ(320, yn, 0.5)], "SOLID")
y_top_bus, y_bot_bus = 556 - 4.5, 556 - 11 * 21.5 - 7.75
on("E-SLD")
pl([(316, y_top_bus), (316, y_bot_bus)], width=0.6)
pl([(320, y_top_bus - 3.25), (320, y_bot_bus)], width=0.6)
on("E-SLD-TXT")
tx(318, y_top_bus + 2, "DC LINK", 1.8, "BC")
YB_ = 430.0
on("E-SLD")
ln((316, YB_ + 5), (335, YB_ + 5))
ln((320, YB_ - 5), (335, YB_ - 5))
inv_sym(352, YB_, w=34, h=24)
on("E-SLD-TXT")
tx(352, YB_ - 15, "DC/AC BRIDGE", 1.8, "TC")
on("E-SLD")
ln((369, YB_), (378, YB_))
rect(378, YB_ - 5, 394, YB_ + 5)
on("E-SLD-TXT")
tx(386, YB_, "LCL", 1.8, "MC")
tx(386, YB_ - 7, "FILTER", 1.6, "TC")
on("E-SLD")
ln((394, YB_), (400, YB_))
for xr_ in (400, 408):
    ln((xr_, YB_), (xr_ + 5.5, YB_ + 2.2))
    ln((xr_ + 6, YB_), (xr_ + 8, YB_))
on("E-SLD-TXT")
mt(408, YB_ + 12, "GRID RELAY, 2 IN SERIES\\P(ANTI-ISLANDING, IEC 62116)", 1.6, 30, "BC")
on("E-SLD")
ln((416, YB_), (INVX1, YB_))
sa(422, YB_, d=1)
on("E-SLD-TXT")
tx(432, YB_ - 11, "AC SPD T2", 1.6, "TL")
on("E-SLD")
ln((INVX1, YB_), (530, YB_))
for k in range(3):
    ln((470 + k * 1.6, YB_ - 1.5), (472 + k * 1.6, YB_ + 1.5))
cl1 = cab_lv[inv1["tag"]]
on("E-SLD-TXT")
tx(440, YB_ + 2.5, f"{cl1['cable']}", 1.8, "BL")
tx(440, YB_ - 3.0, f"L = {cl1['length_m']} m, Ib {cl1['i_a']} A, VD {cl1['vd_pct']} % (E-401)", 1.8, "TL")
cb(533, YB_)
on("E-SLD-TXT")
tx(533, YB_ - 6, f"Q-01 MCCB {INV['lv_breaker_frame_a']} A FRAME", 1.7, "TC")
tx(533, YB_ - 9.5, f"Ir {INV['lv_breaker_ir_a']} A, Icu {INV['lv_breaker_icu_ka']} kA @ 800 V", 1.7, "TC")
on("E-SLD")
ln((536, YB_), (570, YB_))
pl([(570, YB_ - 40), (570, YB_ + 40)], width=0.8)
on("E-SLD-TXT")
mt(573, YB_ + 40, f"MVS-{inv1['station']} LV BOARD\\P800 V, IT SYSTEM\\P(E-001, E-002)", 2.0, 45, "TL")
on("E-SLD-THIN")
rect(332, 330, 426, 352)
on("E-SLD-TXT")
mt(379, 341, "INSULATION MONITORING (Riso) BEFORE EVERY START,\\PRESIDUAL CURRENT MONITOR (IEC 62109-2):\\PALARM / DISCONNECT", 1.7, 90, "MC")
on("E-SLD-THIN")
rect(332, 360, 426, 380)
on("E-SLD-TXT")
mt(379, 370, "TYPE 2 DC SPD ON EVERY MPPT INPUT (+/PE, -/PE),\\PDC SWITCH IEC 60947-3 PER MPPT GROUP\\P(DRAWN PER MPPT FOR CLARITY)", 1.7, 90, "MC")
on("E-SLD")
ln((340, INVY0), (340, INVY0 - 6))
earth(340, INVY0 - 6)
on("E-SLD-TXT")
tx(343, INVY0 - 3, "PE TERMINAL -> STRUCTURE, Cu 16 mm²", 1.7, "ML")
# earthing and bonding diagram
on("E-SLD-TXT")
bold(30, 280, "EARTHING AND BONDING (IEC 60364-7-712, IEC 62548-1)", 3.0, "TL")
EB = {"MOD": (30, 236, 112, 262, "MODULE FRAMES\\PBONDED BY SERRATED\\PCLAMPS (S-102 DET. 1)"),
      "TAB": (132, 236, 214, 262, "TABLE STRUCTURE\\PTABLE TO TABLE\\PCu 16 mm² JUMPERS"),
      "ROW": (234, 236, 330, 262, "ROW EARTH CONDUCTOR\\PBARE Cu 35 mm²\\P+ PILES AS ELECTRODES"),
      "INV": (132, 180, 214, 206, "INVERTER PE TERMINAL\\P(ENCLOSURE, SPDs)"),
      "TRE": (234, 180, 330, 206, "TRENCH EARTH CONDUCTOR\\PBARE Cu 50 mm²\\PIN T1 AND T2"),
      "MET": (234, 124, 330, 150, "MAIN EARTH TERMINAL\\PMVS-A: RING + 4 RODS\\P(E-002)")}
for k_eb, (x0_, y0_, x1_, y1_, t_) in EB.items():
    box_txt(x0_, y0_, x1_, y1_, t_, h=1.9)
on("E-SLD")
for a_, b_ in (((112, 249), (132, 249)), ((214, 249), (234, 249)), ((282, 236), (282, 206)), ((282, 180), (282, 150)), ((173, 206), (173, 236))):
    ln(a_, b_)
on("E-SLD-TXT")
tx(175, 221, "Cu 16 mm²", 1.7, "ML")
tx(284, 221, "AT BOTH ROW ENDS", 1.7, "ML")
tx(284, 165, "VIA T1 TO THE STATION", 1.7, "ML")
mt(30, 165, "DC SIDE FLOATING (NO FUNCTIONAL EARTH OF + OR -);\\PINSULATION MONITORED BY THE INVERTER.\\P"
   "THE ARRAY STRUCTURE IS BONDED FOR TOUCH\\PVOLTAGE AND LIGHTNING CURRENT, NOT FOR\\PDC CURRENT.", 1.9, 95)
# values
bold(350, 280, "STRING AND MPPT VALUES (FROM THE DESIGN MODEL)", 3.0, "TL")
voc_stc = MPS * MOD["voc_v"]
val_rows = [["QUANTITY", "VALUE", "LIMIT / CHECK"],
            ["String Voc at STC", f"{voc_stc:.1f} V", ""],
            [f"String Voc at {SZ['t_min_c']:.0f} °C (design low)", f"{SZ['voc_cold_v']} V", f"<= {INV['v_dc_max_v']} V INVERTER, {MOD['max_system_v']} V MODULE"],
            ["String Vmp at STC", f"{SZ['vmp_stc_v']} V", ""],
            [f"String Vmp at {SZ['t_cell_hot_c']:.0f} °C cell", f"{SZ['vmp_hot_v']} V", f">= {INV['v_mppt_full_min_v']} V MPPT FULL-POWER RANGE"],
            [f"String Vmp at {SZ['t_min_c']:.0f} °C", f"{SZ['vmp_cold_v']} V", f"<= {INV['v_mppt_full_max_v']} V MPPT FULL-POWER RANGE"],
            ["Isc STC / at BNPI (bifacial)", f"{MOD['isc_a']} / {SZ['isc_bnpi_a']} A", "BNPI: 1,000 W/m² FRONT + 135 W/m² REAR"],
            ["Design current 1.25 x Isc(BNPI)", f"{SZ['isc_design_a']} A", "CABLE Iz, SWITCH AND SPD RATINGS"],
            ["MPPT operating current 2 x Imp", f"{2 * MOD['imp_a']:.1f} A", f"<= {INV['i_mppt_max_a']:.0f} A (PEAK {EN['i_mppt_peak_a']} A, LOSS {EN['mppt_limit_loss_pct']} %)"],
            ["MPPT short-circuit 2 x 1.25 x Isc", f"{2 * SZ['isc_design_a']:.1f} A", f"<= {INV['isc_mppt_max_a']:.0f} A"],
            ["Reverse current (Np-1) x 1.25 x Isc", f"{SZ['reverse_current_a']} A", f"<= {MOD['max_series_fuse_a']} A MODULE FUSE RATING: NO FUSES"],
            ["Inverter DC / DC-AC ratio", f"{KWP_INV:.2f} kWp / {KWP_INV / INV_KW:.2f}", ""]]
grid_table(350, 273, [86, 44, 120], val_rows, h=1.85, row_h=5.2, just=["L", "R", "L"])
on("P-LEG")
bold(655, 575, "LEGEND", 3.0, "TL")
LX, yy = 666, 563
on("E-SLD-THIN"); rect(LX - 1.7, yy - 1.7, LX + 1.7, yy + 1.7); ln((LX - 1.7, yy - 1.7), (LX + 1.7, yy + 1.7))
on("P-LEG"); tx(682, yy, f"PV MODULE {MOD['pmax_w']} W (ONE OF {MPS} IN SERIES)", 2.1, "ML"); yy -= 9
on("E-SLD"); pl([(LX - 2, yy + 0.9), (LX - 0.4, yy), (LX - 2, yy - 0.9)]); pl([(LX + 0.4, yy + 0.9), (LX + 2, yy), (LX + 0.4, yy - 0.9)])
on("P-LEG"); tx(682, yy, "DC CONNECTOR PAIR, SAME MAKER AND TYPE", 2.1, "ML"); yy -= 9
on("E-SLD"); ln((LX - 4, yy), (LX - 2.5, yy)); ln((LX - 2.5, yy), (LX + 2.5, yy + 1.8)); ln((LX + 3, yy), (LX + 4, yy))
on("P-LEG"); tx(682, yy, "DC SWITCH, 2-POLE", 2.1, "ML"); yy -= 9
on("E-SLD-THIN"); rect(LX - 5, yy - 2.5, LX + 5, yy + 2.5)
on("P-LEG"); tx(682, yy, "MPPT INPUT STAGE", 2.1, "ML"); yy -= 9
cb(LX, yy); on("P-LEG"); tx(682, yy, "CIRCUIT BREAKER (MCCB)", 2.1, "ML"); yy -= 11
earth(LX, yy + 1); on("P-LEG"); tx(682, yy, "EARTH", 2.1, "ML"); yy -= 8
notes_column(yy - 2, "NOTES",
             f"1. STRING ID ii.mm.s = INVERTER, MPPT, INPUT (1 = LOWER MODULE ROW). RUN = ONE-WAY CABLE LENGTH; "
             f"ALL INVERTERS: E-202 AND E-401.\\P"
             f"2. DC CABLE {M['cables']['dc_cable']} (EN 50618), + AND - IN THE SAME ROUTE (LEAPFROG), NO LOOPS.\\P"
             "3. CONNECTORS: ONLY MATED PAIRS OF ONE MAKER AND TYPE (IEC 62852); NO CROSS-MATING.\\P"
             "4. NO STRING FUSES: TWO STRINGS PER MPPT AND THE REVERSE CURRENT IS BELOW THE MODULE FUSE RATING "
             "(IEC 62548-1 §6.5).\\P"
             "5. TESTS BEFORE CONNECTING EACH STRING: POLARITY, Voc, Isc AND INSULATION RESISTANCE (IEC 62446-1).\\P"
             "6. THE OTHER 17 INVERTERS ARE WIRED THE SAME WAY; THEIR STRING TABLES ARE ON E-202.", h=2.0)

# ---- E-401: cable schedule
new_sheet("E-401")
on("P-NOTE")
bold(30, 578, f"DC STRING CABLES - {M['cables']['dc_cable']}, {len(STRS)} CIRCUITS (+ AND -)", 3.2, "TL")
dc_sorted = sorted(STRS, key=lambda s_: (s_["inv"], s_["mppt"], s_["input"]))
cable_csv = [["cable", "kind", "from", "to", "type", "length_m", "conductor_m"]]
for s_ in dc_sorted:
    cable_csv.append([f"DC-{s_['id']}", "DC string", s_["table"], f"{s_['inv']} MPPT {s_['mppt']:02d} input {s_['input']}",
                      M["cables"]["dc_cable"], s_["run_m"], round(2 * s_["run_m"], 1)])
per_g = 72
for g in range(math.ceil(len(dc_sorted) / per_g)):
    chunk = dc_sorted[g * per_g:(g + 1) * per_g]
    rows = [["CABLE", "FROM", "TO", "L m", "2L m"]] + [
        [f"DC-{s_['id']}", s_["table"], f"{s_['inv']} {s_['mppt']:02d}.{s_['input']}", f"{s_['run_m']:.1f}", f"{2 * s_['run_m']:.1f}"] for s_ in chunk]
    grid_table(25 + g * 88, 571, [20, 15, 27, 11, 13], rows, h=1.65, row_h=4.25, just=["L", "L", "L", "R", "R"])
bold(560, 578, "DC TOTALS", 3.2, "TL")
dct_rows = [["INVERTER", "STRINGS", "2L m"]]
for i in invs:
    own = [s_ for s_ in STRS if s_["inv"] == i["tag"]]
    dct_rows.append([i["tag"], str(len(own)), fmt(sum(2 * s_["run_m"] for s_ in own))])
dct_rows.append(["TOTAL", str(len(STRS)), fmt(sum(2 * s_["run_m"] for s_ in STRS))])
grid_table(560, 571, [28, 22, 34], dct_rows, h=1.75, row_h=4.25, just=["L", "R", "R"], bold_last=True)
bold(30, 252, "LV AC CABLES - XLPE 0.6/1 kV, ONE CIRCUIT PER INVERTER", 3.2, "TL")
lv_rows = [["CABLE", "FROM", "TO", "TYPE", "L m", "Ib A", "Ir A", "Iz A", "VD %", "n"]]
for k, c_ in enumerate(M["cables"]["lv"]):
    lv_rows.append([f"LV-{k + 1:02d}", c_["from"], c_["to"].replace(" LV board", " LV BOARD"), c_["cable"].replace(" trefoil", ""),
                    str(c_["length_m"]), f"{c_['i_a']:.0f}", str(c_["ir_a"]), str(c_["iz_a"]), f"{c_['vd_pct']:.2f}", str(c_["n_group"])])
    cable_csv.append([f"LV-{k + 1:02d}", "LV AC", c_["from"], c_["to"], c_["cable"], c_["length_m"], c_["length_m"]])
lv_rows.append(["TOTAL", "", "", "", fmt(sum(c_["length_m"] for c_ in M["cables"]["lv"])), "", "", "", "", ""])
yb_ = grid_table(25, 245, [15, 15, 28, 46, 12, 11, 11, 11, 12, 8], lv_rows, h=1.75, row_h=4.25,
                 just=["L", "L", "L", "L", "R", "R", "R", "R", "R", "R"], bold_last=True)
bold(30, yb_ - 5, "MV CABLES - Al XLPE 12/20(24) kV", 3.2, "TL")
mv_rows = [["CABLE", "FROM", "TO", "TYPE", "L m", "I A"]]
for k, c_ in enumerate(MVD["mv"]):
    mv_rows.append([f"MV-{k + 1:02d}", c_["from"], c_["to"], c_["cable"], str(c_["length_m"]), str(c_["i_a"])])
    cable_csv.append([f"MV-{k + 1:02d}", "MV", c_["from"], c_["to"], c_["cable"], c_["length_m"], c_["length_m"]])
grid_table(25, yb_ - 11, [15, 36, 30, 76, 12, 12], mv_rows, h=1.75, row_h=4.25, just=["L", "L", "L", "L", "R", "R"])
bold(228, 252, "EARTHING CONDUCTORS (CONCEPT)", 3.2, "TL")
earth_rows_ = [
    ("E-01", "BARE Cu 50 mm²", "IN EVERY LV TRENCH T1 (ALSO PE OF THE IT SYSTEM)", round(earth_lv_m), "m"),
    ("E-02", "BARE Cu 50 mm²", "IN THE MV TRENCH T2 AND THE POC RISER TRENCH", round(earth_mv_m), "m"),
    ("E-03", "BARE Cu 50 mm²", f"RINGS AROUND {len(stns)} MV STATIONS, 1.5 m FROM THE PAD", round(ring_st_m), "m"),
    ("E-04", "BARE Cu 50 mm²", "RING AROUND THE MV SWITCHGEAR & CONTROL BUILDING", round(ring_bl_m), "m"),
    ("E-05", "BARE Cu 35 mm²", f"ROW EARTH CONDUCTORS, {len(rows_xy)} ROWS, CLAMPED TO THE PILES", round(row_cond_m), "m"),
    ("E-06", "Cu 16 mm² G/Y", f"TABLE-TO-TABLE JUMPERS, {n_jumpers} x 2.0 m", 2 * n_jumpers, "m"),
    ("E-07", "Cu 16 mm² G/Y", f"INVERTER PE TO STRUCTURE, {len(invs)} x 3.0 m", 3 * len(invs), "m"),
    ("E-08", "ROD Ø16 x 2.4 m", "Cu-BONDED STEEL, 4 PER STATION + 4 AT THE BUILDING", 4 * (len(stns) + 1), "pcs")]
er_rows = [["ID", "CONDUCTOR", "USE", "QTY", "UNIT"]] + [[a, b, c_, fmt(d), e] for a, b, c_, d, e in earth_rows_]
for a, b, c_, d, e in earth_rows_:
    cable_csv.append([a, "earthing", "", "", f"{b}: {c_}", d, d])
yb2 = grid_table(228, 245, [13, 30, 112, 16, 10], er_rows, h=1.75, row_h=4.25, just=["L", "L", "L", "R", "L"])
bold(228, yb2 - 5, "TOTALS BY CABLE TYPE", 3.2, "TL")
lv_by = {}
for c_ in M["cables"]["lv"]:
    lv_by[c_["cable"].replace(" trefoil", "")] = lv_by.get(c_["cable"].replace(" trefoil", ""), 0) + c_["length_m"]
tot_rows = [["TYPE", "QTY", "UNIT"], [M["cables"]["dc_cable"], fmt(M["cables"]["dc_total_m"]), "m single core"]]
tot_rows += [[k, fmt(v), "m circuit"] for k, v in lv_by.items()]
tot_rows += [[MVD["mv"][0]["cable"], fmt(sum(c_["length_m"] for c_ in MVD["mv"])), "m circuit"],
             ["Bare Cu 50 mm²", fmt(round(earth_lv_m + earth_mv_m + ring_st_m + ring_bl_m)), "m"],
             ["Bare Cu 35 mm²", fmt(round(row_cond_m)), "m"], ["Cu 16 mm² G/Y", fmt(2 * n_jumpers + 3 * len(invs)), "m"]]
grid_table(228, yb2 - 11, [118, 26, 37], tot_rows, h=1.75, row_h=4.25, just=["L", "R", "L"])
on("P-NOTE")
bold(655, 575, "CABLE TYPES", 3.0, "TL")
ct_rows = [["CODE", "TYPE", "STANDARD"], ["DC", "H1Z2Z2-K 1x6 mm² Cu, 1.5 kV DC", "EN 50618"],
           ["LV", "Al XLPE 0.6/1 kV, 1-CORE TREFOIL", "IEC 60502-1"], ["MV", "Al XLPE 12/20(24) kV, Cu SCREEN", "IEC 60502-2"],
           ["E", "BARE / G-Y Cu EARTH CONDUCTOR", "IEC 62561-2"]]
yb3 = grid_table(655, 569, [14, 108, 50], ct_rows, h=1.85, row_h=5.0)
notes_column(yb3 - 5, "NOTES",
             "1. CABLE ID = TYPE + CIRCUIT: DC-ii.mm.s IS THE STRING ii.mm.s (E-202); THE + AND - CORES CARRY THE SAME ID "
             "WITH + OR - (LABEL L01, E-501).\\P"
             "2. L = ONE-WAY ROUTE LENGTH MEASURED BY THE DESIGN MODEL ON THE DRAWN ROUTE, INCLUDING 4 m (DC) OR 10 m "
             "(LV, MV) FOR RISERS AND TERMINATIONS. ORDER WITH 3 % EXTRA.\\P"
             "3. Ib = INVERTER MAX. AC CURRENT; Ir = MCCB SETTING; Iz = RATING AFTER SOIL TEMPERATURE, THERMAL "
             "RESISTIVITY AND GROUPING (n CIRCUITS IN THE TRENCH); VD AT Ib, pf 0.95.\\P"
             "4. EARTHING QUANTITIES ARE A CONCEPT: FINAL AFTER THE SOIL RESISTIVITY TEST AND IEEE 80 STUDY.\\P"
             f"5. THE SCHEDULE IS ALSO WRITTEN TO {DWG}-cables.csv BY THE SAME BUILD.", h=2.0)

# ---- E-501: labelling plan
new_sheet("E-501")
n_markers = len(marker_pts)
YEL, RED, WHT, GRN = "255,205,0", "215,30,35", "255,255,255", "0,125,60"
LBL_SET = [
    ("L01", "STRING CABLE MARKER", [f"{own1[2]['id']} +"], WHT, "0,0,0", None, "UV-STABLE SLEEVE 30 x 10 mm, PRINTED",
     "Each DC core, both ends: + and - with the string ID", "EVERY DC STRING CABLE, AT THE MODULE END AND THE INVERTER", len(STRS) * 4, "PRINTED PVC SLEEVE", "IEC 62446-1"),
    ("L02", "TABLE ID PLATE", [f"{own1[2]['table']}   {inv1['tag']}   MPPT {own1[2]['mppt']:02d}"], WHT, "0,0,0", None,
     "Al PLATE 120 x 40 mm, ENGRAVED, ON THE EAST POST",
     "Table tag, inverter and MPPT", "EAST REAR POST OF EVERY TABLE", SUM["n_tables"], "ENGRAVED Al 120 x 40", "-"),
    ("L03", "INVERTER ID", [inv1["tag"], f"-> MVS-{inv1['station']}  FEEDER Q-01"], WHT, "0,0,0", None, "ENGRAVED 150 x 60 mm",
     "Inverter tag and its LV feeder", "FRONT OF EVERY INVERTER", len(invs), "ENGRAVED 150 x 60", "-"),
    ("L04", "PV DC WARNING", ["WARNING: PV DC", f"LIVE IN DAYLIGHT - UP TO {INV['v_dc_max_v']} V DC"], YEL, "0,0,0", None,
     "ISO 7010 W012 + TEXT, 150 x 75 mm",
     f"Warning: PV DC, live in daylight, up to {INV['v_dc_max_v']} V DC; isolate AC and DC before work",
     "EVERY INVERTER, DC SIDE", len(invs), "UV PVC 150 x 75, YELLOW", "IEC 60364-7-712 §514"),
    ("L05", "DUAL SUPPLY", ["DUAL SUPPLY", "ISOLATE INVERTER AND LV FEEDER"], YEL, "0,0,0", None, "150 x 75 mm",
     "Dual supply: isolate the inverter and the LV board feeder before work",
     "INVERTER AC TERMINALS AND EVERY LV FEEDER", 2 * len(invs), "UV PVC 150 x 75, YELLOW", "IEC 60364-7-712"),
    ("L06", "LV FEEDER", ["Q-01 -> INV-01", f"{cl1['cable'].split('kV ')[-1].replace(' trefoil', '')} Al  {cl1['length_m']} m"], WHT, "0,0,0", None,
     "ENGRAVED 100 x 30 mm",
     "Feeder, inverter, cable size and length", "EVERY MCCB ON THE LV BOARDS", len(invs), "ENGRAVED 100 x 30", "-"),
    ("L07", "HV DANGER", ["20,000 V", "KEEP OUT"], WHT, "0,0,0", (RED, "DANGER"), "ISO 7010 W012, 300 x 200 mm",
     "Danger 20,000 V, keep out", "4 FACES OF EACH SKID, BUILDING DOORS, TAP POLE", 4 * len(stns) + 3, "Al 300 x 200", "IEC 61936-1"),
    ("L08", "TRANSFORMER ID", [f"MVS-A  {MVD['tx_kva']} kVA", f"20 / 0.8 kV  {MVD['tx_vector'].split(' ')[0]}"], WHT, "0,0,0", None,
     "ENGRAVED 200 x 80 mm",
     "Station, rating, ratio, vector group", "TRANSFORMER COMPARTMENT DOOR", len(stns), "ENGRAVED 200 x 80", "IEC 60076-1"),
    ("L09", "MV FEEDER", ["FEEDER A", "-> MVS-A RMU"], WHT, "0,0,0", None, "ENGRAVED 120 x 40 mm",
     "Feeder ID at both ends", "MV SWITCHGEAR PANELS AND EACH RMU", 2 * len(stns) + 1, "ENGRAVED 120 x 40", "-"),
    ("L10", "CABLE ROUTE MARKER", ["CABLE BELOW", "LV / MV 20 kV"], YEL, "0,0,0", None, "POST 1.0 m, PLATE 200 x 100 mm",
     "Cable below: LV or MV 20 kV", f"EVERY 50 m ALONG T1 / T2 AND AT EVERY BEND ({n_markers} POINTS)", n_markers, "STEEL POST + PLATE", "-"),
    ("L11", "MAIN EARTH TERMINAL", ["MAIN EARTH TERMINAL", "DO NOT DISCONNECT"], GRN, "255,255,255", None, "ENGRAVED 120 x 40 mm",
     "Main earth terminal, do not disconnect", "EARTH BAR OF EACH SKID AND THE BUILDING", len(stns) + 1, "ENGRAVED 120 x 40, GREEN", "-"),
    ("L12", "FENCE DANGER", ["ELECTRICITY", "NO ENTRY"], WHT, "0,0,0", (RED, "DANGER"), "400 x 300 mm",
     "Danger electricity, no entry", f"FENCE, EVERY 50 m ({n_fence_signs} SIGNS)", n_fence_signs, "Al 400 x 300", "-"),
    ("L13", "SITE ENTRANCE BOARD", ["KAVIR 5 MW SOLAR PLANT", "EMERGENCY CONTACT, SITE MAP"], WHT, "0,0,0", ("0,85,160", "PV PLANT"),
     "1200 x 800 mm",
     "Plant name, owner, emergency phone, site map, shutdown procedure", "MAIN GATE", 1, "Al 1200 x 800", "-"),
    ("L14", "POC AND METERING", ["POINT OF CONNECTION", "DISTRIBUTION CO. METERING"], WHT, "0,0,0", None, "ENGRAVED 300 x 100 mm",
     "Point of connection and metering, distribution company access", "METERING ROOM DOOR, POC PANEL", 2, "ENGRAVED 300 x 100", "-"),
    ("L15", "SHUTDOWN PROCEDURE", ["EMERGENCY SHUTDOWN", "1 PPC STOP  2 Q1 OPEN"], YEL, "0,0,0", None, "A3 FRAMED",
     "Emergency shutdown sequence and isolation points", "CONTROL ROOM AND EACH SKID", len(stns) + 1, "A3, FRAMED", "-"),
]
for n_, (lid, name, lines, bg, fg, band, cap, *_rest) in enumerate(LBL_SET):
    c_, r_ = n_ % 5, n_ // 5
    x0_, y0_ = 27 + c_ * 124, 576 - r_ * 54
    on("P-NOTE")
    bold(x0_, y0_, f"{lid}  {name}", 2.3, "TL")
    on("P-LEG")
    ax0, ay0, ax1, ay1 = x0_, y0_ - 33, x0_ + 112, y0_ - 6
    color(bg)
    hatch([rect(ax0, ay0, ax1, ay1)], "SOLID")
    color()
    rect(ax0, ay0, ax1, ay1)
    top_ = ay1
    if band:
        color(band[0])
        hatch([rect(ax0, ay1 - 8, ax1, ay1)], "SOLID")
        color("255,255,255")
        bold((ax0 + ax1) / 2, ay1 - 4, band[1], 4.0, "MC")
        color()
        top_ = ay1 - 8
    nl = len(lines)
    for k, s_ in enumerate(lines):
        yy_ = top_ - (top_ - ay0) * (k + 1) / (nl + 1)
        color(fg)
        if k == 0:
            bold((ax0 + ax1) / 2, yy_, s_, 3.4, "MC")
        else:
            tx((ax0 + ax1) / 2, yy_, s_, 2.6, "MC")
        color()
    on("P-NOTE")
    tx(x0_, y0_ - 36, cap, 1.8, "TL")
vport((25, 222), (385, 410), 1 / 1.5, (site_ctr[0] + 4, site_ctr[1] - 14),
      freeze=SITE_FRZ_D + ["E-PV-MODL", "E-PV-TXT", "G-ANNO", "G-GRID", "C-PROP"], thaw=["G-LABEL"],
      colors={"E-PV-TABL": "190,190,190", "E-PV-BLK": "215,215,215", "C-ROAD-HATCH": "238,238,238", "E-INV": "150,150,150"},
      title=("WHERE THE LABELS GO", sc(1 / 1.5)), bar=(50, 2), frame=True)
X("insert", name="NORTH", at=[372, 395], scale=0.7)
on("P-NOTE")
bold(395, 405, "KEY PLAN SYMBOLS", 3.0, "TL")
yy = 395
for sym, lab_ in (("tri", "INVERTER: L01, L03, L04, L05 (L02 ON EVERY TABLE)"), ("sq", "MV STATION: L05-L09, L11, L15"),
                  ("dia", "CONTROL BUILDING: L07, L09, L11, L14, L15"), ("flag", "MAIN GATE: L13"),
                  ("dot", f"FENCE SIGN L12, EVERY 50 m ({n_fence_signs})"), ("box", f"CABLE ROUTE MARKER L10 ({n_markers})")):
    on("G-LABEL")
    if sym == "tri":
        hatch([pl([(402, yy + 1.8), (400.3, yy - 1.0), (403.7, yy - 1.0)], closed=True)], "SOLID")
    elif sym == "sq":
        rect(398.5, yy - 2, 405.5, yy + 2)
    elif sym == "dia":
        pl([(398, yy), (402, yy + 2.2), (406, yy), (402, yy - 2.2)], closed=True)
    elif sym == "flag":
        pl([(400, yy - 2), (400, yy + 2.5), (404, yy + 1.2), (400, yy)])
    elif sym == "dot":
        hatch([circ(402, yy, 0.9)], "SOLID")
    else:
        rect(401.4, yy - 0.6, 402.6, yy + 0.6)
    on("P-NOTE")
    tx(410, yy, lab_, 2.1, "ML")
    yy -= 7
mt(395, yy - 4, "LABEL MATERIALS: UV-STABLE FOR 25 YEARS IN DESERT SUN (ISO 4892-2), LEGIBLE AT 1 m; "
   "ENGRAVED OR PRINTED, NEVER HANDWRITTEN. FIX WITH STAINLESS RIVETS OR CABLE TIES; NO ADHESIVE ON HOT STEEL.\\P"
   "WORDING SHOWN IN ENGLISH; EVERY SIGN CARRIES THE SAME TEXT IN PERSIAN ABOVE IT.", 2.0, 245)
bold(30, 200, "LABEL SCHEDULE", 3.2, "TL")
ls_rows = [["ID", "LABEL", "TEXT", "LOCATION", "QTY", "MATERIAL / SIZE", "REF."]] + [
    [r[0], r[1], r[7], r[8], fmt(r[9]), r[10], r[11]] for r in LBL_SET]
ls_rows.append(["", "TOTAL", "", "", fmt(sum(r[9] for r in LBL_SET)), "", ""])
grid_table(27, 194, [12, 44, 192, 168, 18, 64, 116], ls_rows, h=1.85, row_h=5.0, just=["L", "L", "L", "L", "R", "L", "L"], bold_last=True)
notes_column(575, "NOTES",
             "1. LABEL TEXTS COME FROM THE DESIGN MODEL: STRING IDs (E-202), TABLE TAGS (E-102/103), FEEDERS AND CABLE "
             "LENGTHS (E-401). RE-ISSUE THE LABEL LIST WITH EVERY MODEL REVISION.\\P"
             "2. IEC 60364-7-712 AND IEC 62446-1: PV DC WARNING AND DUAL-SUPPLY LABELS AT EVERY POINT WHERE BOTH "
             "SOURCES CAN BE PRESENT; STRING CABLES LABELLED AT BOTH ENDS.\\P"
             "3. HV DANGER SIGNS ON EVERY ACCESSIBLE FACE OF EQUIPMENT ABOVE 1 kV (IEC 61936-1) AND ON THE FENCE.\\P"
             "4. THE COMMISSIONING CHECKLIST (IEC 62446-1) VERIFIES EVERY LABEL IN THIS SCHEDULE.\\P"
             "5. QUANTITIES COUNTED FROM THE MODEL: FENCE LENGTH, TRENCH ROUTES AND BENDS, TABLES, STRINGS.")

# ---- G-002: energy yield report
new_sheet("G-002")
IRR, TREE = EN["irradiation_kwh_m2"], EN["loss_tree"]
B200, B450, B600, RLOSS = "157,200,247", "37,125,224", "23,87,172", "236,70,71"
RAMP = ["204,227,253", "157,200,247", "106,171,241", "51,140,237", "35,112,205", "23,87,172", "14,61,126"]
on("P-NOTE")
bold(30, 578, f"ENERGY YIELD - YEAR 1: P50 {EN['p50_mwh']:,} MWh, {EN['specific_yield']:,} kWh/kWp, PR {EN['pr']:.1%}", 4.0, "TL")
BX0, BW = 152.0, 148.0


def wf(y, label, v, prev, vmax, unit, strong=False):
    on("P-LEG")
    (bold if strong else tx)(30, y, label, 2.0, "ML")
    if prev is None:
        color(B600 if strong else B200)
        hatch([rect(BX0, y - 2.2, BX0 + BW * v / vmax, y + 2.2)], "SOLID")
    else:
        lo, hi = min(v, prev), max(v, prev)
        color(B200)
        if lo > 0:
            hatch([rect(BX0, y - 2.2, BX0 + BW * lo / vmax, y + 2.2)], "SOLID")
        color(RLOSS if v < prev else B450)
        if hi - lo > 1e-9:
            hatch([rect(BX0 + BW * lo / vmax, y - 2.2, BX0 + BW * hi / vmax, y + 2.2)], "SOLID")
    color()
    (bold if strong else tx)(BX0 + BW + 3, y, f"{v:,.0f} {unit}" if unit != "kWh/m²" else f"{v:,.1f}", 1.9, "ML")
    if prev:
        tx(370, y, f"{(v / prev - 1) * 100:+.2f} %", 1.9, "MR")


bold(30, 569, "IRRADIATION ON THE MODULES, kWh/m² PER YEAR", 2.8, "TL")
y = 561.0
irr_rows = [("Global horizontal (TMY)", IRR["ghi"], None), ("Plane of array, open field", IRR["poa_open"], IRR["ghi"]),
            ("Front, after row shading", IRR["front_eff"], IRR["poa_open"]), ("Front + rear (bifacial)", IRR["poa_eff"], IRR["front_eff"])]
vmax_i = max(r[1] for r in irr_rows)
for lab_, v, prev in irr_rows:
    wf(y, lab_, v, prev, vmax_i, "kWh/m²")
    y -= 6.6
bold(30, y - 2, "ENERGY, MWh PER YEAR (EACH STEP AFTER THE ONE ABOVE)", 2.8, "TL")
y -= 10
vmax_e = max(v for _, v in TREE)
prev = None
for lab_, v in TREE:
    wf(y, lab_, v, prev, vmax_e, "MWh", strong=prev is None)
    prev = v
    y -= 6.6
wf(y, "ENERGY TO THE GRID, P50 YEAR 1", EN["p50_mwh"], None, vmax_e, "MWh", strong=True)
y_wf_bot = y - 4
on("P-LEG")
ln((BX0, 565), (BX0, y_wf_bot))
lx_ = 30
for lab_, col_ in (("REMAINING", B200), ("GAIN", B450), ("LOSS", RLOSS), ("TOTAL", B600)):
    color(col_)
    hatch([rect(lx_, y_wf_bot - 6, lx_ + 6, y_wf_bot - 2.5)], "SOLID")
    color()
    tx(lx_ + 8, y_wf_bot - 4.25, lab_, 1.9, "ML")
    lx_ += 40
bold(390, 569, "MONTHLY RESULTS (P50)", 2.8, "TL")
mrows = [["MONTH", "GHI kWh/m²", "POA kWh/m²", "T AMB °C", "E MWh", "kWh/kWp", "PR %"]]
MN = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
for k, mo_ in enumerate(EN["months"]):
    mrows.append([MN[k], f"{mo_['ghi']:.1f}", f"{mo_['poa']:.1f}", f"{mo_['tamb']:.1f}", f"{mo_['e_mwh']:,.1f}", f"{mo_['yield']:.1f}", f"{mo_['pr'] * 100:.1f}"])
mrows.append(["YEAR", f"{sum(m_['ghi'] for m_ in EN['months']):,.1f}", f"{sum(m_['poa'] for m_ in EN['months']):,.1f}",
              f"{sum(m_['tamb'] for m_ in EN['months']) / 12:.1f}", f"{sum(m_['e_mwh'] for m_ in EN['months']):,.1f}",
              f"{sum(m_['yield'] for m_ in EN['months']):,.1f}", f"{EN['pr'] * 100:.1f}"])
grid_table(390, 562, [22, 36, 36, 30, 36, 34, 26], mrows, h=1.9, row_h=5.2, just=["L", "R", "R", "R", "R", "R", "R"], bold_last=True)
bold(390, 480, "MONTHLY ENERGY TO THE GRID, MWh (P50)", 2.8, "TL")
base_m, kk = 398.0, 62.0 / max(m_["e_mwh"] for m_ in EN["months"])
on("P-LEG")
ln((392, base_m), (644, base_m))
for k, mo_ in enumerate(EN["months"]):
    x0_ = 396 + k * 20.8
    color(B450)
    hatch([rect(x0_, base_m, x0_ + 14, base_m + mo_["e_mwh"] * kk)], "SOLID")
    color()
    tx(x0_ + 7, base_m + mo_["e_mwh"] * kk + 1.5, f"{mo_['e_mwh']:,.0f}", 1.8, "BC")
    tx(x0_ + 7, base_m - 2, MN[k], 1.8, "TC")
bold(30, y_wf_bot - 14, "MEAN EXPORT BY MONTH AND HOUR, MW (IRAN STANDARD TIME, UTC+3:30)", 2.8, "TL")
HX0, HCW, HCH = 52.0, 12.4, 8.4
hy0 = y_wf_bot - 26
on("P-LEG")
for h_ in range(24):
    tx(HX0 + (h_ + 0.5) * HCW, hy0 + 2.5, f"{h_:02d}", 1.7, "BC")
EDGES = [0.5, 1.5, 2.5, 3.5, 4.25, 4.75, 99]
for k, row_ in enumerate(EN["heat_mw"]):
    yy_ = hy0 - (k + 1) * HCH
    tx(HX0 - 2, yy_ + HCH / 2, MN[k], 1.8, "MR")
    for h_, v in enumerate(row_):
        x0_ = HX0 + h_ * HCW
        if v < 0.005:
            on("P-LEG")
            color("225,225,225")
            rect(x0_ + 0.4, yy_ + 0.4, x0_ + HCW - 0.4, yy_ + HCH - 0.4)
            color()
            continue
        bi = next(j for j, e_ in enumerate(EDGES) if v <= e_)
        color(RAMP[bi])
        hatch([rect(x0_ + 0.4, yy_ + 0.4, x0_ + HCW - 0.4, yy_ + HCH - 0.4)], "SOLID")
        color("255,255,255" if bi >= 4 else "25,25,25")
        tx(x0_ + HCW / 2, yy_ + HCH / 2, f"{v:.2f}", 1.6, "MC")
        color()
hy_b = hy0 - 12 * HCH - 6
lbl_bins = ["0-0.5", "0.5-1.5", "1.5-2.5", "2.5-3.5", "3.5-4.25", "4.25-4.75", "4.75-5.0"]
for j, lab_ in enumerate(lbl_bins):
    color(RAMP[j])
    hatch([rect(HX0 + j * 40, hy_b - 2, HX0 + j * 40 + 8, hy_b + 2)], "SOLID")
    color()
    tx(HX0 + j * 40 + 10, hy_b, f"{lab_} MW", 1.8, "ML")
bold(390, 385, "PROBABILITY OF EXCEEDANCE, YEAR 1", 2.8, "TL")
sig = EN["sigma"]
pv_rows = [["LEVEL", "MWh", "kWh/kWp"]]
for lab_, z_ in (("P50", 0.0), ("P75", 0.674), ("P90", 1.282), ("P99", 2.326)):
    e_ = EN["p50_mwh"] * (1 - z_ * sig)
    pv_rows.append([lab_, f"{e_:,.0f}", f"{e_ * 1e3 / SUM['p_dc_kwp']:,.0f}"])
grid_table(390, 378, [20, 30, 30], pv_rows, h=1.9, row_h=5.2, just=["L", "R", "R"])
bold(490, 385, f"LIFETIME P50 (-{EN['degradation_pct_yr']} %/YEAR AFTER YEAR 1)", 2.8, "TL")
dg = EN["degradation_pct_yr"] / 100
lt_rows = [["YEAR", "MWh", "kWh/kWp"]]
for yr in (1, 5, 10, 15, 20, 25):
    e_ = EN["p50_mwh"] * (1 - dg * (yr - 1))
    lt_rows.append([str(yr), f"{e_:,.0f}", f"{e_ * 1e3 / SUM['p_dc_kwp']:,.0f}"])
tot25 = sum(EN["p50_mwh"] * (1 - dg * (yr - 1)) for yr in range(1, 26))
lt_rows.append(["1-25", f"{tot25:,.0f}", ""])
grid_table(490, 378, [20, 34, 30], lt_rows, h=1.9, row_h=5.2, just=["L", "R", "R"], bold_last=True)
bold(30, hy_b - 8, "WHAT EACH STEP IS BASED ON", 2.8, "TL")
basis = {"Nominal at STC, open-field POA": f"{SUM['p_dc_kwp']:,.0f} kWp x POA {IRR['poa_open']:,.0f} kWh/m² (Hay-Davies, albedo {EN['albedo']})",
         "Row shading and sky masking": "pvlib infinite sheds + half-cell 2P electrical effect (computed)",
         "Rear-side gain (bifacial)": f"bifaciality {MOD['bifaciality']}, rear mismatch {EN['rear_mismatch']:.0%} (computed)",
         "Module temperature": f"PVsyst model Uc 29, hourly TMY, γ {MOD['gamma_pmax_pct']} %/°C (computed)",
         "Incidence angle (IAM)": "assumed; replace with the module IAM table",
         "Spectral": "assumed", "Low irradiance": "assumed; module low-light data",
         "Soiling": "assumed, monthly cleaning; measure on site",
         "Module mismatch": "assumed", "DC wiring": f"design limit; worst string {M['cables']['dc_vd_max_pct']} % VD",
         "LID / LeTID": "TOPCon year 1, assumed", "MPPT current limit": f"hourly, {INV['i_mppt_max_a']:.0f} A per MPPT (computed)",
         "Inverter efficiency": f"Euro efficiency {INV['eff_euro'] * 100:.1f} %, pvwatts curve",
         "Inverter clipping (AC rating)": f"{SUM['n_inverters']} x {INV_KW} kW (computed)",
         "LV AC cables": "from the LV cable schedule, load factor 0.5 (computed)",
         "MV transformer": "assumed, no-load + load losses",
         "Auxiliaries and night losses": "assumed", "Availability": "assumed"}
bs_rows = [["STEP", "BASIS"]] + [[k_, v_] for k_, v_ in basis.items()] + [[TREE[-2][0], "hourly cap at the POC (computed)"]]
grid_table(30, hy_b - 14, [62, 194], bs_rows, h=1.65, row_h=4.15)
cf_ = EN["p50_mwh"] / (SUM["export_mw"] * 87.6)
mt(390, 325, f"KEY FIGURES\\PINSTALLED {SUM['p_dc_mwp']:.3f} MWp DC / {SUM['p_ac_mw']:.1f} MW INVERTERS / {SUM['export_mw']:.1f} MW EXPORT\\P"
   f"P50 YEAR 1: {EN['p50_mwh']:,} MWh;  P90: {EN['p90_mwh']:,} MWh\\P"
   f"SPECIFIC YIELD {EN['specific_yield']:,} kWh/kWp; PR {EN['pr']:.1%} ({EN['pr_excl_bifacial']:.1%} WITHOUT THE REAR SIDE)\\P"
   f"CAPACITY FACTOR AT THE {SUM['export_mw']:.0f} MW EXPORT LIMIT: {cf_:.1f} %\\P"
   f"ENERGY LOST TO CLIPPING: INVERTERS {EN['inverter_clipping_mwh']} MWh, EXPORT LIMIT {EN['export_clipping_mwh']} MWh "
   f"({(EN['inverter_clipping_mwh'] + EN['export_clipping_mwh']) / EN['p50_mwh']:.1%} OF P50)", 2.2, 250)
notes_column(575, "METHOD",
             f"1. HOURLY SIMULATION OVER THE TMY ({M['climate']['tmy_source']}) WITH pvlib: SUN POSITION AT TMY TIME "
             f"+ {M['climate']['tmy_shift_min']} min, HAY-DAVIES TRANSPOSITION, INFINITE-SHEDS VIEW FACTORS FOR ROW SHADING "
             f"AND REAR IRRADIANCE (GCR {G['gcr']}, PITCH {PITCH} m), PVsyst THERMAL MODEL, PVWATTS DC AND INVERTER MODELS.\\P"
             "2. THE LOSS DIAGRAM IS THE SAME CALCULATION, READ OUT AFTER EACH STEP; THE LAST BAR IS THE P50 IN THE TITLE BLOCK OF "
             "EVERY SHEET'S DATA.\\P"
             f"3. P-VALUES: ONE-YEAR, NORMAL DISTRIBUTION, COMBINED UNCERTAINTY σ = {sig:.0%} (RESOURCE, MODEL, LOSSES); "
             "A BANK CASE NEEDS A SITE-ADAPTED RESOURCE STUDY AND A SEPARATE 10-YEAR σ.\\P"
             f"4. DEGRADATION {EN['degradation_pct_yr']} %/YEAR LINEAR AFTER YEAR 1 IS AN ASSUMPTION: USE THE PURCHASED MODULE'S WARRANTY.\\P"
             "5. MONTHS ARE TMY MONTHS (UTC); THE HEAT MAP USES IRAN STANDARD TIME. THE FLAT TOP AT ABOUT 4.95 MW IS THE "
             f"{SUM['export_mw']:.0f} MW EXPORT LIMIT AFTER AVAILABILITY.\\P"
             "6. ASSUMED LOSSES (TABLE) ARE TO BE REPLACED WITH MEASURED OR DATASHEET VALUES BEFORE FINANCIAL CLOSE.", h=2.0)

# ---- S-102: mounting table details
new_sheet("S-102")
vport((25, 468), (646, 580), 10.0, (EX0 + TL / 2 + 0.6, 0.9),
      title=(f"FRONT ELEVATION, LOOKING NORTH - ONE TABLE ({2 * MPS} MODULES, {F_N} FRAMES)", sc(10.0)), bar=(2, 5))
vport((25, 92), (420, 440), 50.0, (SX + 3.0, 0.35), title=("SECTION THROUGH A FRAME (LOOKING WEST)", sc(50.0)), bar=(0.25, 4), frame=True)
for (p1_, p2_, cx_, ttl) in (((430, 330), (646, 440), (D1X + 0.24, 0.0), "DETAIL 1 - MODULE CLAMPS ON THE PURLIN"),
                             ((430, 210), (646, 315), (D2X + 0.33, -0.02), "DETAIL 2 - RAFTER TO POST"),
                             ((430, 92), (646, 195), (D3X - 0.02, 0.0), "DETAIL 3 - POST AT GROUND LEVEL")):
    vport(p1_, p2_, 200.0, cx_, title=(ttl, sc(200.0)), bar=(0.05, 4), frame=True)
on("P-NOTE")
bold(655, 575, "PARTS PER TABLE", 3.0, "TL")
n_t = SUM["n_tables"]
parts = [("PV module", 2 * MPS), ("Post / pile, front", F_N), ("Post / pile, rear", F_N), ("Rafter", F_N),
         ("Diagonal brace", F_N), ("Purlin line (table length)", 4), ("Mid clamp", 4 * (MPS - 1)), ("End clamp", 8),
         ("Rafter bracket", F_N), ("Bolt set M12 8.8 HDG", F_N * 6)]
pt_rows = [["ITEM", "TABLE", "PLANT"]] + [[a, str(b), fmt(b * n_t)] for a, b in parts]
yb_ = grid_table(655, 569, [92, 32, 48], pt_rows, h=1.85, row_h=5.0, just=["L", "R", "R"])
notes_column(yb_ - 5, "STRUCTURE NOTES",
             f"1. FIXED TILT {TILT:.0f}°, 2P PORTRAIT, TABLE {TL:.2f} x {G['slope_len_m']:.2f} m, LOWER EDGE {clr:.2f} m, "
             f"TOP EDGE {G['top_edge_m']:.2f} m ABOVE FINISHED GROUND (S-101).\\P"
             "2. MEMBER SECTIONS ARE INDICATIVE. THE STRUCTURE SUPPLIER DESIGNS AND CERTIFIES THE TABLE FOR: TOPIC 6 WIND "
             "(TILTED-ARRAY COEFFICIENTS FROM WIND-TUNNEL DATA, EDGE ROWS), SAND AND DUST, STANDARD 2800 SEISMIC, "
             "MODULE CLAMP LOADS FROM THE MODULE MANUAL.\\P"
             "3. STEEL S350GD OR S355, HOT-DIP GALVANIZED (ISO 1461 / EN 10346 ZM) TO THE ATMOSPHERE CLASS C3-C4; "
             "FASTENERS HDG OR A2/A4 WITH ISOLATING WASHERS ON GALVANIZED STEEL.\\P"
             "4. MODULE CLAMPS ONLY IN THE MAKER'S CLAMP ZONES, TORQUE TO THE MODULE MANUAL. SERRATED CLAMPS BOND THE "
             "FRAMES TO THE PURLINS (IEC 62548-1); OTHERWISE ADD A BONDING JUMPER PER MODULE.\\P"
             f"5. POST TOPS: FRONT {POST_TOP['F']:.2f} m, REAR {POST_TOP['R']:.2f} m ABOVE GROUND; SLOTTED HOLES TAKE "
             "PILE-DRIVING TOLERANCE (C-103).", h=2.0)
mt(30, 74, "LOADS AND DESIGN BASIS: SELF-WEIGHT OF MODULES AND STEEL; WIND TO NATIONAL BUILDING REGULATIONS TOPIC 6 WITH "
   "THE YAZD BASIC WIND SPEED AND EXPOSURE C; NO SNOW CASE GOVERNS AT THIS SITE (CHECK TOPIC 6 MAP); SEISMIC TO STANDARD 2800 "
   "(TABLES ARE LIGHT, WIND GOVERNS). DEFLECTION LIMIT L/200 FOR PURLINS AND RAFTERS UNDER SERVICE WIND, SO MODULES STAY "
   "WITHIN THE MAKER'S ALLOWED BENDING.", 2.1, 390)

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
n_pile = c.tool("query_entities", layer="S-PILE", type="Circle", limit=0)["count"]
if n_pile != SUM["piles"]:
    problems.append(f"piles drawn {n_pile} != model {SUM['piles']}")
n_dc = sum(1 for r_ in cable_csv if r_[1] == "DC string")
if n_dc != SUM["n_strings"]:
    problems.append(f"DC cable schedule rows {n_dc} != model strings {SUM['n_strings']}")
if len(so_rows) != SUM["n_tables"]:
    problems.append(f"setting-out rows {len(so_rows)} != model tables {SUM['n_tables']}")
if hashlib.sha256((OUT / "model.json").read_bytes()).hexdigest()[:10] != MODEL_ID:
    problems.append("model.json changed while the set was being drawn")
if problems:
    die(f"drawing does not match the model: {problems}")
print(f"verify: OK (tables, inverter labels, LV and MV routes, {n_fill} strings, {n_pile} piles; model {MODEL_ID})")

# ------------------------------------------------------------------ CSV schedules, written beside the drawings
import csv  # noqa: E402


def write_csv(name, rows):
    with open(TMP / f"{DWG}-{name}.csv", "w", newline="", encoding="utf-8") as f_:
        csv.writer(f_).writerows(rows)


write_csv("setting-out", [["table", "inverter", "sw_e", "sw_n", "se_e", "ne_n", "model_id"]] + [
    [t["tag"], f"INV-{t['inv']:02d}", t["x"], t["y"], round(t["x"] + TL, 3), round(t["y"] + TD, 3), MODEL_ID] for t in so_rows]
    + [[nm, d_, round(x_, 3), round(y_, 3), "", "", MODEL_ID] for nm, d_, x_, y_ in KEYP])
write_csv("piles", [["pile", "table", "inverter", "type", "e", "n", "above_ground_m", "embedment_m"]] + [
    [p_["id"], p_["table"], p_["inv"], p_["type"], p_["x"], p_["y"], round(POST_TOP[p_["type"]], 3), emb] for p_ in piles])
write_csv("cables", cable_csv)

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

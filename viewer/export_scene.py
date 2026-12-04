"""Export the design model to viewer/scene.json for the 3D site viewer.

Same geometry rules as cad/build.py (roads, ditch, access road), so the 3D
view and the drawings come from one model. Run after design/model.py:

    uv run python viewer/export_scene.py
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

from shapely.geometry import Polygon, box
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "out" / "model.json"
OUTS = [Path(a).resolve() for a in sys.argv[1:]] or [ROOT / "viewer" / "scene.json", ROOT / "web" / "public" / "scene.json"]

raw = SRC.read_bytes()
M = json.loads(raw)
S, LI, G = M["site"], M["layout_inputs"], M["geometry"]
XC, RW = S["xc"], LI["central_road_w_m"]
gy = S["gate"]["y"]

BLOCK_COLS = ["31,119,180", "255,127,14", "44,160,44", "214,39,40", "148,103,189",
              "140,86,75", "227,119,194", "127,127,127", "188,189,34"]


def r2(v):
    return round(v, 2)


def pts(seq):
    return [[r2(x), r2(y)] for x, y in seq]


# roads, exactly as drawn on C-101
fence = Polygon(S["fence"])
ring = fence.buffer(-1.0, join_style="mitre").difference(fence.buffer(-5.0, join_style="mitre"))
spine = box(XC - RW / 2, 1.0, XC + RW / 2, gy - 0.5).intersection(fence.buffer(-1.0, join_style="mitre"))
roads = unary_union([ring, spine, box(XC - RW / 2, gy - 6, XC + RW / 2, gy)])
road_polys = list(roads.geoms) if roads.geom_type == "MultiPolygon" else [roads]

# cut-off ditch on the assumed uphill sides (S, W)
inner = Polygon(S["boundary"]).buffer(-7.0, join_style="mitre")
ip = list(inner.exterior.coords)[:-1]


def nearest(pt):
    return min(ip, key=lambda q: math.hypot(q[0] - pt[0], q[1] - pt[1]))


ditch = [nearest(S["boundary"][5]), nearest(S["boundary"][0]), nearest(S["boundary"][1])]

inv_no = {v["tag"]: v["no"] for v in M["inverters"]}
scene = {
    "model_id": hashlib.sha256(raw).hexdigest()[:10],
    "project": M["project"],
    "colours": BLOCK_COLS,
    "geom": {
        "tilt": LI["tilt_deg"], "pitch": G["pitch_m"], "gcr": G["gcr"], "lower": G["lower_edge_m"],
        "top": G["top_edge_m"], "slope": G["slope_len_m"], "depth": G["depth_m"], "len": G["table_len_m"],
        "mod_l": M["module"]["length_m"], "mod_w": M["module"]["width_m"], "per_string": LI["modules_per_string"],
        "frames": LI["frames_per_table"], "overhang": LI["frame_overhang_m"], "front_post": LI["front_post_m"],
        "rear_post": LI["rear_post_m"], "embed": LI["pile_embed_m"], "aisle": G["aisle_m"],
        "sun_el_0900": G["sun_el_0900_deg"], "sun_az_0900": G["sun_az_0900_deg"],
    },
    "site": {
        "boundary": pts(S["boundary"]), "fence": pts(S["fence"]), "zone": pts(S["array_zone"]),
        "roads": [{"outer": pts(list(p.exterior.coords)[:-1]),
                   "holes": [pts(list(h.coords)[:-1]) for h in p.interiors]} for p in road_polys],
        "ditch": pts(ditch), "gate": S["gate"], "tap": S["tap"], "ohl_y": S["ohl_y"],
        "tanks": S["tanks"], "access_y": [r2(gy + 22), r2(gy + 30)], "xc": XC, "rw": RW,
        "area_ha": S["area_ha"],
    },
    "tables": [[t["x"], t["y"], t["inv"], t["tag"]] for t in M["tables"]],
    "strings": [[s["id"], r2(s["x0"]), r2(s["x1"]), r2(s["y0"]), r2(s["y1"]), inv_no[s["inv"]], s["mppt"],
                 s["input"], s["table"], s["run_m"]] for s in M["cables"]["strings"]],
    "inverters": [{"tag": v["tag"], "no": v["no"], "st": v["station"], "x": v["x"], "y": v["y"],
                   "outline": pts(v["outline"])} for v in M["inverters"]],
    "stations": M["stations"],
    "poc": M["poc"],
    "lv": [{"from": c["from"], "size": c["size"], "len": c["length_m"], "route": pts(c["route"])}
           for c in M["cables"]["lv"]],
    "mv": [{"from": c["from"], "to": c["to"], "len": c["length_m"], "route": pts(c["route"])}
           for c in M["mv"]["mv"]],
    "dc": [pts(p) for p in M["cables"]["dc_paths"]],
    "summary": M["summary"],
    "energy": {k: M["energy"][k] for k in ("p50_mwh", "specific_yield", "pr", "near_shading_loss",
                                           "bifacial_gain", "poa_kwh_m2")},
    "checks": {"n": len(M["checks"]), "pass": sum(1 for c in M["checks"] if c["ok"])},
    "cables": {"dc_total_m": M["cables"]["dc_total_m"], "mv_mm2": M["mv"]["mv_size_mm2"],
               "tx_kva": M["mv"]["tx_kva"]},
}
data = json.dumps(scene, separators=(",", ":"), ensure_ascii=False)
for out in OUTS:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(data)
    print(f"{out} {out.stat().st_size / 1024:.0f} KB")
print(f"model {scene['model_id']}, {len(scene['tables'])} tables, {len(scene['strings'])} strings")

"""5 MWac ground-mount PV plant, Yazd Province (fictional site).

Deterministic design model: every number on the drawings comes from here.
Run:  uv run python design/model.py   ->  out/model.json
Exit code 1 if any design rule check fails (the drawing build then refuses to run).
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pvlib
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)

# ---------------------------------------------------------------- inputs
PROJECT = {
    "name": "Kavir 5 MW Solar Plant",
    "client": "Demo client (fictional)",
    "location": "Yazd Province, Iran (fictional parcel)",
    "lat": 31.80, "lon": 54.40, "elevation_m": 1254,
    "grid": "20 kV, 50 Hz, regional distribution company",
    "export_limit_mw": 5.0,
}

CLIMATE = {
    "t_min_c": -16.0,      # design minimum for Voc: assumed record low for Yazd, confirm with IRIMO station data
    "t_max_amb_c": 45.0,   # design maximum ambient
    "tmy_source": "PVGIS-SARAH3 / ERA5 TMY (2005-2023)",
    # PVGIS TMY hourly values are centred close to the hour: morning and afternoon clear-sky
    # indices match at about +8 min (checked against Ineichen clear sky), so sun position uses +8 min.
    "tmy_shift_min": 8,
}

# Generic 580 W bifacial TOPCon module (not a specific product)
MODULE = {
    "name": "Generic 580 W bifacial TOPCon (144 half-cell)",
    "pmax_w": 580, "voc_v": 52.10, "vmp_v": 43.60, "isc_a": 14.05, "imp_a": 13.30,
    "beta_voc_pct": -0.25, "beta_vmp_pct": -0.30, "gamma_pmax_pct": -0.29,
    "nmot_c": 45.0, "length_m": 2.278, "width_m": 1.134,
    "max_series_fuse_a": 30, "max_system_v": 1500, "bifaciality": 0.80,
}
MODULE["efficiency"] = round(MODULE["pmax_w"] / (MODULE["length_m"] * MODULE["width_m"] * 1000), 4)

# Generic 300 kW 1500 V string inverter, 12 MPPT x 2 inputs
INVERTER = {
    "name": "Generic 300 kW string inverter, 1500 V",
    "p_ac_kw": 300, "s_max_kva": 330, "v_ac_v": 800, "i_ac_max_a": 238.2,
    "v_dc_max_v": 1500, "v_mppt_full_min_v": 860, "v_mppt_full_max_v": 1300,
    "n_mppt": 12, "inputs_per_mppt": 2, "i_mppt_max_a": 30.0, "isc_mppt_max_a": 50.0,
    "eff_euro": 0.985,
    # LV feeder MCCB on the skid board: 800 V AC rated, 400 A frame. Ir 260 A is the setting after the
    # maker's derating for 50 °C inside the skid; Icu at 800 V must cover Ik'' at the board.
    "lv_breaker_ir_a": 260, "lv_breaker_frame_a": 400, "lv_breaker_ue_v": 800, "lv_breaker_icu_ka": 50,
}

LAYOUT = {
    "tilt_deg": 25.0, "azimuth_deg": 180.0,
    "modules_per_string": 26, "strings_per_table": 2,  # 2P portrait, one string per module row
    "module_gap_m": 0.02, "table_gap_m": 1.0,
    "fence_inset_m": 0.5, "array_setback_m": 9.0, "perimeter_road_w_m": 4.0,
    "central_road_w_m": 6.0, "lower_edge_clearance_m": 0.80,  # 0.8 m: sand drift, flash-flood margin, rear-side gain
    "shade_free": "21 Dec, 09:00-15:00 solar time",
    "cleaning_aisle_min_m": 4.0,
    "pitch_m": 9.0,            # chosen; uses the land the 8.5 m pitch left empty
    "frames_per_table": 6, "frame_overhang_m": 1.4, "posts_per_frame": 2,
    # strip between the spine road edge and the first table, each side: MV trench T2 on the road side,
    # LV trench T1 (1.5 m wide) next to it, so LV legs from the array never cross the MV cables
    "road_strip_m": 2.6, "mv_trench_off_m": 0.3, "lv_trench_off_m": 1.6,   # T2 0.05-0.55 m, T1 0.85-2.35 m: 0.30 m clear
    # structure: post positions as slope distance from the lower edge; pile embedment is a placeholder for pull-out tests
    "front_post_m": 0.9, "rear_post_m": 3.4, "pile_embed_m": 2.0,
}

PLANT = {"n_inverters": 18, "n_mv_stations": 2, "tables_per_inverter": 12}
# MV station skid, west to east for the west station (mirrored on the east): RMU | transformer | LV board.
# The LV board sits at the road end, next to the LV trench; the MV cable leaves the RMU end to the north.
STATION = {"rmu_len_m": 2.0, "tx_len_m": 3.2, "lv_len_m": 2.8, "rmu_off_m": 1.0}
DEGRADATION_PCT_YR = 0.4   # linear module degradation after year 1 (LID in year 1 is in the loss tree); from the module warranty

# Site boundary, local grid in metres (origin = SW corner, +y = north)
SITE = [(0, 0), (436, 0), (452, 100), (431, 186), (34, 192), (0, 140)]

LOSSES = {  # fractions, energy model
    "iam": 0.025, "spectral": 0.010, "low_irradiance": 0.01, "soiling": 0.04,
    "near_shading": None,   # computed: infinite-sheds row shading + 2P-portrait electrical effect
    "mismatch": 0.01, "dc_wiring": 0.01, "lid_letid": 0.01,
    "ac_lv": None,          # computed from the LV cable schedule
    "transformer": 0.010, "aux_mv_night": 0.004, "availability": 0.01,
}
ALBEDO = 0.25          # desert soil; measure with an albedometer before financial close
REAR_MISMATCH = 0.05   # rear irradiance non-uniformity and electrical mismatch (structure shading is in shade_factor)
REAR_IRR_BNPI = 135   # W/m2 rear irradiance for bifacial nameplate (IEC 62548-1:2023, IEC TS 60904-1-2)

# Cable data: Al XLPE 0.6/1 kV, 3 loaded conductors, direct in ground (method D2), 20 C ground, 2.5 K.m/W.
# Indicative values in the style of IEC 60364-5-52 Table B.52.5 / maker data: CONFIRM WITH THE CABLE MAKER
# (400 and 500 mm² single-core trefoil lie outside the IEC table range).
# The protective conductor is the bare Cu 50 mm² earth conductor laid in every trench (IT system).
# name: (base ampacity A, R90 ohm/km, X ohm/km)
AL_LV = {
    "3x240": (300, 0.160, 0.080),
    "3x300": (335, 0.128, 0.080),
    "3x(1x400) trefoil": (420, 0.100, 0.090),
    "3x(1x500) trefoil": (475, 0.078, 0.088),
    "3x(1x630) trefoil": (545, 0.060, 0.085),
}
K_SOIL_TEMP = 0.89      # ground 35 C, XLPE (IEC 60364-5-52 Table B.52.15)
K_SOIL_RHO = 0.90       # dry desert soil assumed 3.0 K.m/W (B.52.16); confirm by thermal resistivity test
GROUP_SPACING_M = 0.25  # circuits laid 0.25 m apart in shared trenches
K_GROUP = {1: 1.00, 2: 0.90, 3: 0.80, 4: 0.75, 5: 0.70, 6: 0.70}  # B.52.18, multi-core direct in ground, 0.25 m
LV_VD_LIMIT = 1.5       # % at Ib and pf 0.95, inverter -> LV board
LV_PF = 0.95
LV_LOSS_LOAD_FACTOR = 0.5  # annual energy loss / full-load loss (PV load profile)
CU_DC = {4: (55, 5.09), 6: (70, 3.39), 10: (98, 1.95)}  # H1Z2Z2-K (EN 50618), single cable in air: A, R20 ohm/km
DC_DUCT_CIRCUITS = 24    # worst DC installation: one inverter's 24 strings bunched in one HDPE duct at an aisle crossing
K_DC_BUNCHED = 0.38      # IEC 60364-5-52 Table B.52.17, item 1, 20 or more circuits bunched

TX_STD_KVA = [1600, 2000, 2500, 3150, 4000, 5000]
TX_UK = 0.07            # chosen impedance
UK_MIN = [(630, 0.04), (1250, 0.05), (2500, 0.06), (6300, 0.07)]  # IEC 60076-5 Table 1 minimum uk
LV_BUSBAR_A = 3200
LV_BOARD_KA, LV_BOARD_PEAK_KA = 50, 105
MV_SWG_KA = 16          # MV switchgear short-time rating; cables are sized to it, not to the assumed grid level
MV_FAULT_S = 1.0        # MV fault duration for cable thermal check
MV_SIZE_MM2 = 185
MV_SCREEN = "Cu screen 35 mm² (earth-fault current and duration from the distribution co.)"
SK_GRID_MVA = 250       # assumed fault level at POC, to be given by the distribution company

checks: list[dict] = []


def check(name, ok, value, limit, ref):
    checks.append({"check": name, "ok": bool(ok), "value": value, "limit": limit, "ref": ref})
    return ok


# ---------------------------------------------------------------- 1. string sizing
def string_sizing():
    m, inv, n = MODULE, INVERTER, LAYOUT["modules_per_string"]
    t_cell_hot = CLIMATE["t_max_amb_c"] + (m["nmot_c"] - 20) * 1000 / 800
    k_cold = 1 + m["beta_voc_pct"] / 100 * (CLIMATE["t_min_c"] - 25)
    k_vmp_cold = 1 - m["beta_vmp_pct"] / 100 * (25 - CLIMATE["t_min_c"])
    k_hot = 1 + m["beta_vmp_pct"] / 100 * (t_cell_hot - 25)
    voc_cold = n * m["voc_v"] * k_cold
    vmp_cold = n * m["vmp_v"] * k_vmp_cold
    vmp_hot = n * m["vmp_v"] * k_hot
    n_max = min(math.floor(inv["v_dc_max_v"] / (m["voc_v"] * k_cold)),
                math.floor(inv["v_mppt_full_max_v"] / (m["vmp_v"] * k_vmp_cold)))
    n_min = math.ceil(inv["v_mppt_full_min_v"] / (m["vmp_v"] * k_hot))
    isc_bnpi = m["isc_a"] * (1 + REAR_IRR_BNPI / 1000 * m["bifaciality"])
    isc_design = 1.25 * isc_bnpi
    np_mppt = inv["inputs_per_mppt"]
    reverse_i = (np_mppt - 1) * isc_design
    check(f"Voc at {CLIMATE['t_min_c']:.0f} °C <= {inv['v_dc_max_v']} V", voc_cold <= inv["v_dc_max_v"], round(voc_cold, 1), inv["v_dc_max_v"], "IEC 62548-1, inverter datasheet")
    check("Vmp hot >= full-power MPPT min", vmp_hot >= inv["v_mppt_full_min_v"], round(vmp_hot, 1), inv["v_mppt_full_min_v"], "inverter datasheet")
    check("Vmp cold <= full-power MPPT max", vmp_cold <= inv["v_mppt_full_max_v"], round(vmp_cold, 1), inv["v_mppt_full_max_v"], "inverter datasheet")
    check("Modules per string within allowed range", n_min <= n <= n_max, n, f"{n_min}-{n_max}", "IEC 62548-1")
    check("MPPT short-circuit current (1.25·Isc BNPI)", np_mppt * isc_design <= inv["isc_mppt_max_a"], round(np_mppt * isc_design, 1), inv["isc_mppt_max_a"], "inverter datasheet")
    fuses_needed = reverse_i > m["max_series_fuse_a"]
    check("String fuses not required ((Np-1)·1.25·Isc <= max series fuse)", not fuses_needed, round(reverse_i, 1), m["max_series_fuse_a"], "IEC 62548-1 §6.5")
    return {
        "modules_per_string": n, "n_min": n_min, "n_max": n_max,
        "t_min_c": CLIMATE["t_min_c"], "t_cell_hot_c": round(t_cell_hot, 1),
        "voc_cold_v": round(voc_cold, 1), "vmp_cold_v": round(vmp_cold, 1),
        "vmp_hot_v": round(vmp_hot, 1), "vmp_stc_v": round(n * m["vmp_v"], 1),
        "isc_bnpi_a": round(isc_bnpi, 2), "isc_design_a": round(isc_design, 2), "strings_per_mppt": np_mppt,
        "reverse_current_a": round(reverse_i, 1), "string_fuses": fuses_needed,
        "string_kwp": round(n * m["pmax_w"] / 1000, 2),
    }


# ---------------------------------------------------------------- 2. table geometry & row pitch
def row_pitch():
    m, L = MODULE, LAYOUT
    slope = 2 * m["length_m"] + L["module_gap_m"]
    beta = math.radians(L["tilt_deg"])
    depth, height = slope * math.cos(beta), slope * math.sin(beta)
    table_len = L["modules_per_string"] * m["width_m"] + (L["modules_per_string"] - 1) * L["module_gap_m"]
    # winter solstice, solar time 09:00 to 12:00 (hour angle -45..0; symmetric afternoon)
    lat, dec = math.radians(PROJECT["lat"]), math.radians(-23.44)
    worst, el9, az9 = 0.0, 0.0, 0.0
    for h_deg in (-45, -30, -15, 0):
        h = math.radians(h_deg)
        sin_el = math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * math.cos(h)
        el = math.asin(sin_el)
        cos_az = (math.sin(dec) - math.sin(el) * math.sin(lat)) / (math.cos(el) * math.cos(lat))
        az_from_south = math.pi - math.acos(max(-1, min(1, cos_az)))
        shadow_ns = height * math.cos(az_from_south) / math.tan(el)
        worst = max(worst, shadow_ns)
        if h_deg == -45:
            el9, az9 = math.degrees(el), math.degrees(az_from_south)
    profile = math.degrees(math.atan(math.tan(math.radians(el9)) / math.cos(math.radians(az9))))
    pitch_min = depth + worst
    pitch = L["pitch_m"]
    check("Row pitch >= shade-free pitch (21 Dec 09-15 h)", pitch >= pitch_min, round(pitch, 2), round(pitch_min, 2), "design criterion")
    check("Clear aisle for cleaning truck", pitch - depth >= L["cleaning_aisle_min_m"], round(pitch - depth, 2), L["cleaning_aisle_min_m"], "O&M requirement")
    lower = L["lower_edge_clearance_m"]
    return {
        "slope_len_m": round(slope, 3), "depth_m": round(depth, 3), "height_m": round(height, 3),
        "table_len_m": round(table_len, 3), "sun_el_0900_deg": round(el9, 1), "sun_az_0900_deg": round(az9, 1),
        "profile_angle_deg": round(profile, 1),
        "shadow_ns_m": round(worst, 2), "shadow_ground_m": round((height + lower) / math.tan(math.radians(profile)), 2),
        "pitch_min_m": round(pitch_min, 2), "pitch_m": pitch,
        "gcr": round(slope / pitch, 3), "aisle_m": round(pitch - depth, 2),
        "top_edge_m": round(lower + height, 2), "lower_edge_m": lower,
    }


# ---------------------------------------------------------------- 3. site furniture, layout
def site_furniture(site, xc):
    """Gate on the boundary straight north of the spine road, control building and tanks inside the fence."""
    vert = LineString([(xc, site.bounds[1] - 10), (xc, site.bounds[3] + 10)]).intersection(site.exterior)
    pts = [vert] if vert.geom_type == "Point" else list(vert.geoms)
    gate_y = max(p.y for p in pts)
    poc = {"tag": "MV-SWG / control building", "x": round(xc + 16, 2), "y": round(gate_y - 12, 2), "w": 12.0, "h": 6.0}
    tanks = [{"x": round(xc - 14 - k * 7, 2), "y": poc["y"], "r": 2.6} for k in range(2)]
    oh_y = round(gate_y + 40, 2)
    tap = {"x": round(poc["x"] + 2, 2), "y": oh_y}
    return gate_y, poc, tanks, tap, oh_y


def layout(geo, xc, poc, tanks):
    L = LAYOUT
    site = Polygon(SITE)
    fence = site.buffer(-L["fence_inset_m"], join_style="mitre")
    array_zone = site.buffer(-L["array_setback_m"], join_style="mitre")
    minx, miny, maxx, maxy = array_zone.bounds
    edge = L["central_road_w_m"] / 2 + L["road_strip_m"]
    road = box(xc - edge, miny - 50, xc + edge, maxy + 50)
    tl, td, gap, pitch = geo["table_len_m"], geo["depth_m"], L["table_gap_m"], geo["pitch_m"]
    tpi = PLANT["tables_per_inverter"]
    n_inv = {"W": math.ceil(PLANT["n_inverters"] / 2), "E": PLANT["n_inverters"] // 2}
    # MV station pockets beside the spine road, in the aisle nearest the middle of the array
    per_row = math.floor((xc - edge - (minx + 0.5) + gap) / (tl + gap))
    rows_needed = math.ceil(n_inv["W"] * tpi / max(per_row, 1))
    k_st = max(rows_needed // 2 - 1, 0)
    y_st = miny + 0.5 + k_st * pitch + td + (pitch - td) / 2
    pockets = [box(xc - edge - 17, y_st - 5.5, xc - edge, y_st + 5.5),
               box(xc + edge, y_st - 5.5, xc + edge + 17, y_st + 5.5)]
    keep_out = [box(poc["x"] - poc["w"] / 2 - 3, poc["y"] - poc["h"] / 2 - 3, poc["x"] + poc["w"] / 2 + 3, poc["y"] + poc["h"] / 2 + 3)]
    keep_out += [Point(t["x"], t["y"]).buffer(t["r"] + 3) for t in tanks]
    zone = array_zone.difference(road).difference(unary_union(pockets + keep_out))
    tables = []
    for side in ("W", "E"):
        target = n_inv[side] * tpi
        placed, row, y = 0, 0, miny + 0.5
        while placed < target and y + td <= maxy:
            row_tables = []
            if side == "W":
                x = minx + 0.5
                while x + tl <= xc - edge:
                    if zone.contains(box(x, y, x + tl, y + td)):
                        row_tables.append((x, y))
                        x += tl + gap
                    else:
                        x += 0.5
            else:
                x = maxx - 0.5 - tl
                while x >= xc + edge:
                    if zone.contains(box(x, y, x + tl, y + td)):
                        row_tables.append((x, y))
                        x -= tl + gap
                    else:
                        x -= 0.5
                row_tables.sort()
            for (x0, y0) in row_tables:
                if placed >= target:
                    break
                tables.append({"side": side, "row": row, "x": round(x0, 3), "y": round(y0, 3)})
                placed += 1
            row += 1
            y += pitch
        check(f"Tables placed, {side} half", placed == target, placed, target, "layout")
    for side in ("W", "E"):
        for r in sorted({t["row"] for t in tables if t["side"] == side}):
            for k, t in enumerate(sorted([t for t in tables if t["side"] == side and t["row"] == r], key=lambda t: t["x"])):
                t["tag"] = f"{side}{r + 1:02d}-{k + 1:02d}"
    return site, fence, array_zone, tables, y_st, n_inv


def block_outline(ts, tl, td, pitch):
    """Outline of a block = its table rectangles closed across the aisles between them (0.8 m margin)."""
    g = (pitch - td) / 2 + 0.6
    u = unary_union([box(t["x"], t["y"], t["x"] + tl, t["y"] + td) for t in ts])
    return u.buffer(g, join_style="mitre").buffer(-(g - 0.8), join_style="mitre")


def blocks(tables, xc, geo, y_st, n_inv):
    """Group tables into inverter blocks (serpentine) and check that every block is one compact area."""
    tl, td, pitch = geo["table_len_m"], geo["depth_m"], geo["pitch_m"]
    tpi = PLANT["tables_per_inverter"]
    inverters, outlines = [], {}
    inv_no = 0
    for side in ("W", "E"):
        side_t = [t for t in tables if t["side"] == side]
        rows = sorted({t["row"] for t in side_t})
        order = []
        for k, r in enumerate(rows):
            order += sorted([t for t in side_t if t["row"] == r], key=lambda t: t["x"], reverse=(k % 2 == 1))
        for g in range(0, len(order), tpi):
            grp = order[g:g + tpi]
            inv_no += 1
            for t in grp:
                t["inv"] = inv_no
            ylo = min(t["y"] for t in grp)
            low = [t for t in grp if t["y"] == ylo]
            xmid = float(np.median([t["x"] + tl / 2 for t in grp]))
            host = min(low, key=lambda t: abs(t["x"] + tl / 2 - xmid))
            # inverter on the rear posts, under the table's north edge: out of the aisle and in shade
            x_inv, y_inv = host["x"] + tl / 2, host["y"] + td - 0.6
            y_tr = ylo + td + 0.6   # LV trench: just north of the drip edge, clear of the truck lane
            outlines[inv_no] = block_outline(grp, tl, td, pitch)
            inverters.append({"no": inv_no, "tag": f"INV-{inv_no:02d}", "station": "A" if side == "W" else "B",
                              "x": round(x_inv, 2), "y": round(y_inv, 2), "y_trench": round(y_tr, 2), "tables": len(grp),
                              "strings": len(grp) * LAYOUT["strings_per_table"]})
    n_expected = PLANT["n_inverters"]
    check("Inverter count = plant design", len(inverters) == n_expected, len(inverters), n_expected, "plant design")
    spi = INVERTER["n_mppt"] * INVERTER["inputs_per_mppt"]
    check(f"Each inverter has {spi} strings ({INVERTER['n_mppt']} MPPT x {INVERTER['inputs_per_mppt']})",
          all(i["strings"] == spi for i in inverters), sorted({i["strings"] for i in inverters}), spi, "inverter datasheet")
    bad = 0
    for i in inverters:
        o = outlines[i["no"]]
        if o.geom_type != "Polygon":
            bad += 1
            continue
        others = [t for t in tables if t["inv"] != i["no"]]
        if any(o.contains(Point(t["x"] + tl / 2, t["y"] + td / 2)) for t in others):
            bad += 1
    check("Inverter blocks compact, none overlaps another", bad == 0, bad, 0, "layout")
    for i in inverters:
        o = outlines[i["no"]]
        geom = o if o.geom_type == "Polygon" else max(o.geoms, key=lambda p: p.area)
        i["outline"] = [[round(x, 2), round(y, 2)] for x, y in geom.exterior.coords][:-1]
    edge = LAYOUT["central_road_w_m"] / 2 + LAYOUT["road_strip_m"]
    stations = [
        {"tag": "MVS-A", "x": round(xc - edge - 4.5, 2), "y": round(y_st, 2), "w": 8.0, "h": 4.0, "side": "W"},
        {"tag": "MVS-B", "x": round(xc + edge + 4.5, 2), "y": round(y_st, 2), "w": 8.0, "h": 4.0, "side": "E"},
    ]
    return inverters, stations


# ---------------------------------------------------------------- 4. cables
def lv_route(inv, st, xc):
    """LV trench route: inverter -> north to trench line -> along aisle to road edge -> along road edge -> station."""
    rw = LAYOUT["central_road_w_m"]
    sgn = -1 if inv["station"] == "A" else 1
    ex = xc + sgn * (rw / 2 + LAYOUT["lv_trench_off_m"])
    st_face = st["x"] - sgn * st["w"] / 2
    return [(inv["x"], inv["y"]), (inv["x"], inv["y_trench"]), (ex, inv["y_trench"]), (ex, st["y"]), (st_face, st["y"])]


def cables(tables, inverters, stations, geo, sizing, xc):
    m = MODULE
    tl = geo["table_len_m"]
    inv_by = {i["no"]: i for i in inverters}
    td = geo["depth_m"]
    dc_runs, dc_paths, strings = [], [], []
    for t in tables:
        inv = inv_by[t["inv"]]
        near_end = t["x"] if abs(t["x"] - inv["x"]) < abs(t["x"] + tl - inv["x"]) else t["x"] + tl
        ym = t["y"] + td / 2
        t["run_m"] = abs(near_end - inv["x"]) + abs(ym - inv["y"]) + 4.0
        t["near_end"] = round(near_end, 2)
        dc_paths.append([[round(near_end, 2), round(ym, 2)], [inv["x"], round(ym, 2)], [inv["x"], inv["y"]]])
    # MPPT assignment: each table's two strings share one MPPT (same orientation and shading);
    # MPPT 1 = the table nearest the inverter. String 1 = lower module row, string 2 = upper.
    n_mppt = INVERTER["n_mppt"]
    for inv in inverters:
        own = sorted([t for t in tables if t["inv"] == inv["no"]], key=lambda t: (t["run_m"], t["x"]))
        for k, t in enumerate(own):
            mppt = k % n_mppt + 1
            for s in range(LAYOUT["strings_per_table"]):
                run = t["run_m"] + s * 1.5
                dc_runs.append(run)
                y0 = t["y"] + s * td / 2
                strings.append({"id": f"{inv['no']:02d}.{mppt:02d}.{s + 1}", "inv": inv["tag"], "mppt": mppt,
                                "input": s + 1, "table": t["tag"], "row": "lower" if s == 0 else "upper",
                                "x0": t["x"], "x1": round(t["x"] + tl, 3), "y0": round(y0, 3), "y1": round(y0 + td / 2, 3),
                                "end": t["near_end"], "run_m": round(run, 1)})
    for t in tables:
        t.pop("run_m")
    r70 = CU_DC[6][1] * (1 + 0.00393 * (70 - 20))
    vmp_str = sizing["vmp_stc_v"]
    dc_max = max(dc_runs)
    dc_vd_max = 2 * dc_max / 1000 * r70 * m["imp_a"] / vmp_str * 100
    dc_vd_avg = 2 * np.mean(dc_runs) / 1000 * r70 * m["imp_a"] / vmp_str * 100
    iz_dc = CU_DC[6][0] * K_DC_BUNCHED
    check(f"DC string cable 6 mm², worst case {DC_DUCT_CIRCUITS} circuits bunched in duct (k {K_DC_BUNCHED}) >= 1.25·Isc BNPI",
          iz_dc >= sizing["isc_design_a"], round(iz_dc, 1), sizing["isc_design_a"], "IEC 62548-1, 60364-5-52 B.52.17")
    check("DC voltage drop, longest string", dc_vd_max <= 1.5, round(dc_vd_max, 2), 1.5, "design limit")

    st_by = {s["tag"][-1]: s for s in stations}
    # circuits sharing the road-edge trench: per station, per branch (cables arriving from north or south)
    # the MV feeder (T2) runs beside the north branch from the station to the control building: count it in the group
    branch = {}
    for inv in inverters:
        st = st_by[inv["station"]]
        b = (inv["station"], "N" if inv["y_trench"] >= st["y"] else "S")
        branch.setdefault(b, []).append(inv["tag"])
    ib = INVERTER["i_ac_max_a"]
    ir = INVERTER["lv_breaker_ir_a"]
    sin_phi = math.sqrt(1 - LV_PF ** 2)
    lv, loss_w = [], 0.0
    for inv in inverters:
        st = st_by[inv["station"]]
        route = lv_route(inv, st, xc)
        length = LineString(route).length + 10.0  # + risers and terminations
        b = (inv["station"], "N" if inv["y_trench"] >= st["y"] else "S")
        n_grp = len(branch[b]) + (1 if b[1] == "N" else 0)
        k_g = K_GROUP.get(n_grp, 0.65)  # beyond 6 circuits: extrapolated, flagged by the check value
        k_all = K_SOIL_TEMP * K_SOIL_RHO * k_g
        chosen = None
        for name, (amp0, r, x) in AL_LV.items():
            iz = amp0 * k_all
            vd = math.sqrt(3) * ib * length / 1000 * (r * LV_PF + x * sin_phi) / INVERTER["v_ac_v"] * 100
            chosen = (name, amp0, r, x, iz, vd)
            if ib <= ir <= iz and vd <= LV_VD_LIMIT:
                break
        name, amp0, r, x, iz, vd = chosen
        loss_w += 3 * ib ** 2 * r * length / 1000
        lv.append({"from": inv["tag"], "to": f"MVS-{inv['station']} LV board", "cable": f"Al XLPE 0.6/1 kV {name}",
                   "size": name.split("+")[0], "length_m": round(length), "vd_pct": round(vd, 2),
                   "i_a": ib, "ir_a": ir, "iz0_a": amp0, "k_total": round(k_all, 3), "n_group": n_grp,
                   "iz_a": round(iz), "route": [[round(a, 2), round(b_, 2)] for a, b_ in route]})
    check("LV AC cables: Ib <= Ir <= Iz (soil 35 °C, ρ 3.0, grouping)", all(c["i_a"] <= c["ir_a"] <= c["iz_a"] for c in lv),
          min(c["iz_a"] for c in lv), ir, "IEC 60364-5-52, 60364-4-43")
    check(f"LV AC voltage drop at Ib, pf {LV_PF} <= {LV_VD_LIMIT} %", all(c["vd_pct"] <= LV_VD_LIMIT for c in lv),
          max(c["vd_pct"] for c in lv), LV_VD_LIMIT, "IEC 60364-5-52 §525")
    p_ac = len(inverters) * INVERTER["p_ac_kw"] * 1e3
    full_load_loss = loss_w / p_ac
    return {"dc_runs_m": [round(v, 1) for v in dc_runs], "dc_max_m": round(dc_max, 1),
            "dc_total_m": round(2 * sum(dc_runs)), "dc_vd_max_pct": round(dc_vd_max, 2),
            "dc_vd_avg_pct": round(dc_vd_avg, 2), "dc_cable": "H1Z2Z2-K 1x6 mm² Cu, 1500 V DC",
            "dc_paths": dc_paths, "strings": strings, "lv": lv,
            "lv_branches": {f"{k[0]}-{k[1]}": v for k, v in branch.items()},
            "lv_group_max": max(len(v) + (1 if k[1] == "N" else 0) for k, v in branch.items()),
            "lv_derating": {"k_temp": K_SOIL_TEMP, "k_rho": K_SOIL_RHO, "spacing_m": GROUP_SPACING_M},
            "lv_full_load_loss_pct": round(full_load_loss * 100, 2),
            "lv_energy_loss": round(full_load_loss * LV_LOSS_LOAD_FACTOR, 4)}


# ---------------------------------------------------------------- 5. MV, transformer, short circuit
def mv_route(st, poc, xc):
    """Station top -> road-side MV trench -> north to the building; feeder A crosses the road in ducts."""
    rw = LAYOUT["central_road_w_m"]
    sgn = -1 if st["side"] == "W" else 1
    mx = xc + sgn * (rw / 2 + LAYOUT["mv_trench_off_m"])
    top = st["y"] + st["h"] / 2
    yb = poc["y"] - 0.8 if st["side"] == "W" else poc["y"] + 0.8
    bx0 = poc["x"] - poc["w"] / 2
    rx = st["x"] + sgn * (st["w"] / 2 - STATION["rmu_off_m"])   # RMU at the skid's outer end, LV board at the road end
    return [(rx, top), (rx, top + 1.5), (mx, top + 1.5), (mx, yb), (bx0, yb)]


def mv_and_sc(inverters, stations, poc, tap, xc):
    n_per = {s["tag"][-1]: sum(1 for i in inverters if i["station"] == s["tag"][-1]) for s in stations}
    s_req = {s: n * INVERTER["s_max_kva"] for s, n in n_per.items()}
    fits = [k for k in TX_STD_KVA if k >= max(s_req.values())]
    tx_kva = fits[0] if fits else TX_STD_KVA[-1]
    uk_min = next(u for lim, u in UK_MIN if tx_kva <= lim)
    uk = TX_UK
    un_mv, un_lv = 20e3, INVERTER["v_ac_v"]
    sk_grid = SK_GRID_MVA * 1e6
    c = 1.1
    ik_mv = c * un_mv / (math.sqrt(3) * (c * un_mv ** 2 / sk_grid))
    zq_lv = c * un_lv ** 2 / sk_grid
    zt_lv = uk * un_lv ** 2 / (tx_kva * 1e3)
    ik_lv_grid = c * un_lv / (math.sqrt(3) * (zq_lv + zt_lv))
    ik_lv_inv = max(n_per.values()) * 1.2 * INVERTER["i_ac_max_a"]
    ik_lv = ik_lv_grid + ik_lv_inv
    kappa = 1.8   # R/X ~ 0.1 for a 3 MVA transformer (IEC 60909-0 §8.1)
    ip_lv = kappa * math.sqrt(2) * ik_lv
    i_tx_lv = tx_kva * 1e3 / (math.sqrt(3) * un_lv)
    i_mv_feeder = tx_kva * 1e3 / (math.sqrt(3) * un_mv)
    s_min = MV_SWG_KA * 1e3 * math.sqrt(MV_FAULT_S) / 94      # Al XLPE k = 94, at the switchgear rating
    mv = []
    for st in stations:
        route = mv_route(st, poc, xc)
        length = LineString(route).length + 10   # + skid and building risers, terminations
        mv.append({"from": f"MV SWG feeder {st['tag'][-1]}", "to": f"{st['tag']} RMU",
                   "cable": f"Al XLPE 12/20(24) kV 3x(1x{MV_SIZE_MM2}) mm²", "length_m": round(length),
                   "i_a": round(i_mv_feeder, 1), "route": [[round(a, 2), round(b, 2)] for a, b in route]})
    riser = [(tap["x"], tap["y"] - 1.2), (tap["x"], poc["y"] + poc["h"] / 2)]
    poc_len = round(LineString(riser).length + 12)   # trench + pole riser + terminations
    mv.append({"from": "Tap pole (riser)", "to": "MV SWG incomer", "cable": f"Al XLPE 12/20(24) kV 3x(1x{MV_SIZE_MM2}) mm²",
               "length_m": poc_len, "i_a": round(PROJECT["export_limit_mw"] * 1e6 / (math.sqrt(3) * un_mv * 0.95), 1),
               "route": [[round(a, 2), round(b, 2)] for a, b in riser]})
    check("Transformer kVA >= sum of inverter kVA", tx_kva >= max(s_req.values()), tx_kva, max(s_req.values()), "IEC 60076-1")
    check("Transformer uk >= IEC 60076-5 minimum", uk >= uk_min, uk, uk_min, "IEC 60076-5 Table 1")
    check(f"LV busbar >= 1.1 x transformer current", LV_BUSBAR_A >= 1.1 * i_tx_lv, LV_BUSBAR_A, round(1.1 * i_tx_lv), "IEC 61439-2")
    check(f"LV board Ik'' <= {LV_BOARD_KA} kA", ik_lv / 1e3 <= LV_BOARD_KA, round(ik_lv / 1e3, 1), LV_BOARD_KA, "IEC 60909 (simplified)")
    check(f"LV board peak ip <= {LV_BOARD_PEAK_KA} kA", ip_lv / 1e3 <= LV_BOARD_PEAK_KA, round(ip_lv / 1e3, 1), LV_BOARD_PEAK_KA, "IEC 60909, IEC 61439-2")
    check(f"MV switchgear {MV_SWG_KA} kA rating", ik_mv / 1e3 <= MV_SWG_KA, round(ik_mv / 1e3, 2), MV_SWG_KA, "IEC 62271-1")
    check(f"MV cable {MV_SIZE_MM2} mm² thermal withstand at {MV_SWG_KA} kA, {MV_FAULT_S:.0f} s", MV_SIZE_MM2 >= s_min, MV_SIZE_MM2, round(s_min, 1), "IEC 60949 (adiabatic, k 94)")
    inv = INVERTER
    check(f"LV MCCB Icu at {inv['lv_breaker_ue_v']} V >= Ik'' at the board", inv["lv_breaker_icu_ka"] >= ik_lv / 1e3,
          inv["lv_breaker_icu_ka"], round(ik_lv / 1e3, 1), "IEC 60947-2")
    export_a = PROJECT["export_limit_mw"] * 1e6 / (math.sqrt(3) * un_mv * 0.95)
    return {"tx_kva": tx_kva, "tx_uk": uk, "tx_uk_min": uk_min, "tx_vector": "Dy11 (20 kV delta / 0.8 kV star)",
            "tx_note": "ONAN, specify altitude 1,300 m and 45 °C ambient (IEC 60076-2 rise correction)",
            "n_inv_per_station": n_per, "s_required_kva": s_req, "sk_grid_mva": SK_GRID_MVA, "ik_mv_ka": round(ik_mv / 1e3, 2),
            "ik_lv_ka": round(ik_lv / 1e3, 1), "ip_lv_ka": round(ip_lv / 1e3, 1), "i_tx_lv_a": round(i_tx_lv),
            "lv_busbar_a": LV_BUSBAR_A, "lv_board_ka": LV_BOARD_KA, "lv_board_peak_ka": LV_BOARD_PEAK_KA,
            "i_mv_feeder_a": round(i_mv_feeder, 1), "mv_fault_s": MV_FAULT_S,
            "mv_min_mm2": round(s_min, 1), "mv_size_mm2": MV_SIZE_MM2, "mv_swg_ka": MV_SWG_KA, "mv_screen": MV_SCREEN, "mv": mv,
            "poc_export_a": round(export_a, 1), "ct_ratio": "200/5 A", "ct_prot": "300/1 A 5P20", "ct_feeder": "150/1 A 5P20",
            "vt_ratio": "20/√3 : 0.1/√3 : 0.1/3 kV", "aux_tx_kva": 50, "skid_aux_kva": 10}


# ---------------------------------------------------------------- 6. energy
def energy(n_modules, n_inv, ac_lv_loss, geo):
    """Hourly yield on the PVGIS TMY.

    Front and rear irradiance from pvlib's infinite-sheds view-factor model (Hay-Davies sky), so row-to-row
    shading, sky masking and rear gain come from the real geometry (GCR, centre height, pitch). 2P portrait
    with half-cell modules: once a row's shadow covers a cell row of the lower string, that string loses
    about half its beam (the shaded half-cells drop out), and all of it past mid-module; this electrical
    effect is added to the geometric loss. The inverter limits each MPPT to its rated current.
    """
    tmy = pd.read_csv(ROOT / "design" / "pvgis_tmy_31.80_54.40.csv", index_col=0, parse_dates=True)
    tmy.index = pd.to_datetime(tmy.index, utc=True)
    loc = pvlib.location.Location(PROJECT["lat"], PROJECT["lon"], altitude=PROJECT["elevation_m"])
    times = tmy.index + pd.Timedelta(minutes=CLIMATE["tmy_shift_min"])
    sp = loc.get_solarposition(times)
    dni_extra = pvlib.irradiance.get_extra_radiation(times)
    tilt, azi = LAYOUT["tilt_deg"], LAYOUT["azimuth_deg"]
    z, az = sp["apparent_zenith"].values, sp["azimuth"].values
    ghi, dhi, dni = tmy["ghi"].values, tmy["dhi"].values, tmy["dni"].values
    idx = tmy.index
    op = pvlib.irradiance.get_total_irradiance(tilt, azi, z, az, dni, ghi, dhi, dni_extra=dni_extra.values,
                                               model="haydavies", albedo=ALBEDO)
    poa_open = pd.Series(op["poa_global"], index=idx).fillna(0).clip(lower=0)
    beam_open = pd.Series(op["poa_direct"], index=idx).fillna(0).clip(lower=0)
    h_centre = geo["lower_edge_m"] + geo["height_m"] / 2
    sh = pvlib.bifacial.infinite_sheds.get_irradiance(
        tilt, azi, z, az, geo["gcr"], h_centre, geo["pitch_m"], ghi, dhi, dni, ALBEDO, model="haydavies",
        dni_extra=dni_extra.values, bifaciality=MODULE["bifaciality"])
    front = pd.Series(sh["poa_front"], index=idx).fillna(0).clip(lower=0)
    rear = (pd.Series(sh["poa_global"], index=idx).fillna(0) - front).clip(lower=0) * (1 - REAR_MISMATCH)
    sf = pd.Series(sh["shaded_fraction_front"], index=idx).fillna(0).clip(0, 1)
    f_low, f_up = (2 * sf).clip(upper=1), (2 * sf - 1).clip(lower=0)
    cell_row = 1 / 24   # one half-cell row of a 144 half-cell module, as a fraction of its length

    def elec(f):
        return 0.5 * (f > cell_row).astype(float) + 0.5 * (f > 0.5 + cell_row).astype(float)

    extra = 0.5 * beam_open * ((elec(f_low) - f_low).clip(lower=0) + (elec(f_up) - f_up).clip(lower=0))
    front_eff = (front - extra).clip(lower=0)
    near_shading = 1 - front_eff.sum() / poa_open.sum()
    bif_gain = rear.sum() / front_eff.sum()
    poa_eff = front_eff + rear
    t_cell = pvlib.temperature.pvsyst_cell(poa_eff, tmy["temp_air"].values, tmy["wind_speed"].values,
                                           u_c=29.0, u_v=0.0, module_efficiency=MODULE["efficiency"], alpha_absorption=0.9)
    p_stc = n_modules * MODULE["pmax_w"]
    pdc = pvlib.pvsystem.pvwatts_dc(poa_eff, t_cell, p_stc, MODULE["gamma_pmax_pct"] / 100)
    mwh = lambda s_: float(s_.sum()) / 1e6   # noqa: E731
    tree = [["Nominal at STC, open-field POA", p_stc * poa_open.sum() / 1e9],
            ["Row shading and sky masking", p_stc * front_eff.sum() / 1e9],
            ["Rear-side gain (bifacial)", p_stc * poa_eff.sum() / 1e9],
            ["Module temperature", mwh(pdc)]]
    dc_keys = ("iam", "spectral", "low_irradiance", "soiling", "mismatch", "dc_wiring", "lid_letid")
    dc_names = {"iam": "Incidence angle (IAM)", "spectral": "Spectral", "low_irradiance": "Low irradiance",
                "soiling": "Soiling", "mismatch": "Module mismatch", "dc_wiring": "DC wiring", "lid_letid": "LID / LeTID"}
    run_ = tree[-1][1]
    for k in dc_keys:
        run_ *= 1 - LOSSES[k]
        tree.append([dc_names[k], run_])
    pdc = pdc * float(np.prod([1 - LOSSES[k] for k in dc_keys]))
    # MPPT current limit: 2 strings per MPPT, current scales with effective irradiance (after soiling)
    i_mppt = INVERTER["inputs_per_mppt"] * MODULE["imp_a"] * poa_eff / 1000 * (1 - LOSSES["soiling"])
    pdc_lim = pdc * (INVERTER["i_mppt_max_a"] / i_mppt.where(i_mppt > 0)).clip(upper=1).fillna(1)
    mppt_loss = 1 - pdc_lim.sum() / pdc.sum()
    pdc = pdc_lim
    tree.append(["MPPT current limit", mwh(pdc)])
    eta = INVERTER["eff_euro"]
    pac_nom = n_inv * INVERTER["p_ac_kw"] * 1e3
    pac = pvlib.inverter.pvwatts(pdc, pac_nom / eta, eta_inv_nom=eta).clip(lower=0)  # pdc0 = DC input at rated AC
    inv_clip = float((pdc * eta - pac_nom).clip(lower=0).sum()) / 1e6
    tree.append(["Inverter efficiency", mwh(pac) + inv_clip])
    tree.append(["Inverter clipping (AC rating)", mwh(pac)])
    pac = pac * (1 - ac_lv_loss)
    tree.append(["LV AC cables", mwh(pac)])
    pac = pac * (1 - LOSSES["transformer"])
    tree.append(["MV transformer", mwh(pac)])
    pac = pac * (1 - LOSSES["aux_mv_night"])
    tree.append(["Auxiliaries and night losses", mwh(pac)])
    clip_export = pac.clip(upper=PROJECT["export_limit_mw"] * 1e6)
    tree.append([f"Export limit {PROJECT['export_limit_mw']:.0f} MW at POC", mwh(clip_export)])
    e = clip_export.sum() / 1e6 * (1 - LOSSES["availability"])  # MWh
    tree.append(["Availability", e])
    poa_kwh = poa_open.sum() / 1e3
    pr = e * 1e3 / (p_stc / 1e3 * poa_kwh)
    check("MPPT current-limit energy loss <= 0.5 %", mppt_loss <= 0.005, round(mppt_loss * 100, 2), 0.5, "inverter datasheet, hourly TMY")
    sigma = 0.06
    e_hour = clip_export * (1 - LOSSES["availability"])
    monthly = e_hour.groupby(clip_export.index.month).sum() / 1e6
    mo = idx.month
    tamb = pd.Series(tmy["temp_air"].values, index=idx)
    month_rows = []
    for m_ in range(1, 13):
        sel = mo == m_
        poa_m = float(poa_open[sel].sum()) / 1e3
        e_m = float(e_hour[sel].sum()) / 1e6
        month_rows.append({"ghi": round(float(ghi[sel].sum()) / 1e3, 1), "poa": round(poa_m, 1),
                           "tamb": round(float(tamb[sel].mean()), 1), "e_mwh": round(e_m, 1),
                           "yield": round(e_m * 1e3 / (p_stc / 1e3), 1), "pr": round(e_m * 1e3 / (p_stc / 1e3 * poa_m), 3)})
    # mean power export by month and hour, Iran standard time (UTC+3:30, no daylight saving since 2022)
    loc_t = idx + pd.Timedelta(hours=3.5)
    hm = (pd.Series(e_hour.values, index=loc_t).groupby([loc_t.month, loc_t.hour]).mean() / 1e6).unstack(fill_value=0.0)
    heat = [[round(float(hm.loc[m_].get(h_, 0.0)), 3) for h_ in range(24)] for m_ in range(1, 13)]
    return {"ghi_kwh_m2": round(ghi.sum() / 1e3), "poa_kwh_m2": round(poa_kwh),
            "front_eff_kwh_m2": round(front_eff.sum() / 1e3), "rear_eff_kwh_m2": round(rear.sum() / 1e3),
            "transposition": "Hay-Davies; infinite-sheds view factors (pvlib)",
            "near_shading_loss": round(near_shading, 4), "bifacial_gain": round(bif_gain, 4),
            "albedo": ALBEDO, "rear_mismatch": REAR_MISMATCH,
            "mppt_limit_loss_pct": round(mppt_loss * 100, 2), "i_mppt_peak_a": round(float(i_mppt.max()), 1),
            "p50_mwh": round(e), "p90_mwh": round(e * (1 - 1.282 * sigma)),
            "specific_yield": round(e * 1e3 / (p_stc / 1e3)),
            "pr": round(pr, 3), "pr_excl_bifacial": round(pr / (1 + bif_gain), 3),
            "export_clipping_mwh": round((pac.sum() - clip_export.sum()) / 1e6, 1),
            "inverter_clipping_mwh": round(float((pdc * eta - pac_nom).clip(lower=0).sum()) / 1e6, 1),
            "monthly_mwh": [round(v, 1) for v in monthly.values], "sigma": sigma,
            "tmy_tmin_c": round(float(tmy["temp_air"].min()), 1), "tmy_tmax_c": round(float(tmy["temp_air"].max()), 1),
            "irradiation_kwh_m2": {"ghi": round(ghi.sum() / 1e3, 1), "poa_open": round(poa_kwh, 1),
                                   "front_eff": round(front_eff.sum() / 1e3, 1), "poa_eff": round(poa_eff.sum() / 1e3, 1)},
            "loss_tree": [[k_, round(v_, 1)] for k_, v_ in tree], "months": month_rows, "heat_mw": heat,
            "temperature_loss": round(1 - tree[3][1] / tree[2][1], 4), "degradation_pct_yr": DEGRADATION_PCT_YR}


# ---------------------------------------------------------------- run
def main():
    sizing = string_sizing()
    geo = row_pitch()
    site = Polygon(SITE)
    xc = (site.bounds[0] + site.bounds[2]) / 2
    gate_y, poc, tanks, tap, oh_y = site_furniture(site, xc)
    site, fence, array_zone, tables, y_st, n_inv_side = layout(geo, xc, poc, tanks)
    inverters, stations = blocks(tables, xc, geo, y_st, n_inv_side)
    cab = cables(tables, inverters, stations, geo, sizing, xc)
    LOSSES["ac_lv"] = cab["lv_energy_loss"]
    mv = mv_and_sc(inverters, stations, poc, tap, xc)
    n_inv = len(inverters)
    n_tables = len(tables)
    n_strings = n_tables * LAYOUT["strings_per_table"]
    n_modules = n_strings * LAYOUT["modules_per_string"]
    p_dc = n_modules * MODULE["pmax_w"] / 1e6
    p_ac = n_inv * INVERTER["p_ac_kw"] / 1e3
    check("DC/AC ratio (to export limit) 1.2-1.4", 1.2 <= p_dc / PROJECT["export_limit_mw"] <= 1.4,
          round(p_dc / PROJECT["export_limit_mw"], 2), "1.2-1.4", "economic optimum")
    en = energy(n_modules, n_inv, LOSSES["ac_lv"], geo)
    LOSSES["near_shading"] = en["near_shading_loss"]
    fence_len = fence.exterior.length
    L = LAYOUT
    piles_per_table = L["frames_per_table"] * L["posts_per_frame"]
    lv_by_size = {}
    for cbl in cab["lv"]:
        lv_by_size[cbl["cable"]] = lv_by_size.get(cbl["cable"], 0) + cbl["length_m"]
    mps = L["modules_per_string"]
    bom = [
        ["PV module", MODULE["name"], n_modules, "pcs"],
        ["Mounting table", f"Fixed 2P portrait, {L['tilt_deg']:.0f}°, 2x{mps} modules", n_tables, "pcs"],
        ["Piles", f"Driven steel C/sigma, ~{L['pile_embed_m']:.1f} m embedment (pull-out test)", n_tables * piles_per_table, "pcs"],
        ["String inverter", INVERTER["name"], n_inv, "pcs"],
        ["MV station", f"Skid: LV board {LV_BUSBAR_A} A + {mv['tx_kva']} kVA 0.8/20 kV + RMU", len(stations), "pcs"],
        ["MV switchgear", "24 kV, 16 kA: incomer, metering, 2 feeders, aux", 1, "lot"],
        ["Aux transformer", f"20/0.4 kV {mv['aux_tx_kva']} kVA", 1, "pcs"],
        ["DC cable", cab["dc_cable"], cab["dc_total_m"], "m (single core)"],
    ] + [["LV AC cable", k, v, "m (circuit)"] for k, v in lv_by_size.items()] + [
        ["MV cable", mv["mv"][0]["cable"] + ", " + MV_SCREEN.split(" (")[0], sum(c["length_m"] for c in mv["mv"]), "m (circuit)"],
        ["Fence", "2.4 m chain-link + barbed wire", round(fence_len), "m"],
        ["Gate", "6 m double-leaf", 1, "pcs"],
        ["Cleaning water tanks", "2 x 50 m³", len(tanks), "pcs"],
    ]
    model = {
        "project": PROJECT, "climate": CLIMATE, "module": MODULE, "inverter": INVERTER,
        "layout_inputs": LAYOUT, "plant": PLANT, "losses": LOSSES, "bifacial_gain": en["bifacial_gain"],
        "site": {"boundary": SITE, "area_ha": round(site.area / 1e4, 2),
                 "fence": [[round(v, 2) for v in p] for p in fence.exterior.coords],
                 "array_zone": [[round(v, 2) for v in p] for p in array_zone.exterior.coords],
                 "fence_len_m": round(fence_len), "xc": xc, "gate": {"x": xc, "y": round(gate_y, 2), "w": 6.0},
                 "tanks": tanks, "tap": tap, "ohl_y": oh_y},
        "sizing": sizing, "geometry": geo, "tables": tables, "inverters": inverters,
        "stations": stations, "station_layout": STATION, "poc": poc, "cables": cab, "mv": mv, "energy": en,
        "summary": {"n_tables": n_tables, "n_strings": n_strings, "n_modules": n_modules, "n_inverters": n_inv,
                    "p_dc_kwp": round(n_modules * MODULE["pmax_w"] / 1000, 2),
                    "p_dc_mwp": round(p_dc, 3), "p_ac_mw": p_ac, "export_mw": PROJECT["export_limit_mw"],
                    "dc_ac_inv": round(p_dc / p_ac, 2), "dc_ac_export": round(p_dc / PROJECT["export_limit_mw"], 2),
                    "kwp_per_inverter": round(PLANT["tables_per_inverter"] * L["strings_per_table"] * sizing["string_kwp"], 2),
                    "piles": n_tables * piles_per_table},
        "bom": bom, "checks": checks,
    }
    (OUT / "model.json").write_text(json.dumps(model, indent=1, ensure_ascii=False))
    bad = [c for c in checks if not c["ok"]]
    print(json.dumps(model["summary"]), "\nchecks:", len(checks), "failed:", len(bad))
    for c in checks:
        print(("OK  " if c["ok"] else "FAIL"), c["check"], c["value"], "/", c["limit"])
    print("energy:", {k: en[k] for k in ("poa_kwh_m2", "p50_mwh", "specific_yield", "pr", "pr_excl_bifacial", "near_shading_loss",
                                         "bifacial_gain", "mppt_limit_loss_pct", "i_mppt_peak_a", "export_clipping_mwh", "inverter_clipping_mwh")})
    return model, bad


if __name__ == "__main__":
    _, failed = main()
    sys.exit(1 if failed else 0)

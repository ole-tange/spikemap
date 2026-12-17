#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Ole Tange
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
make_spikedata.py - steps of the spike map data pipeline. Called from the Makefile.

  aggregate ZIP KM OUT.npz          1 km GHSL raster (read straight from the zip) -> KM km cells
  cities GEOJSON MINPOP OUT.json    Natural Earth cities with at least MINPOP people
  countries GEOJSON GRID.npz OUT.npz   Natural Earth countries rasterised to the same grid (uint8 id)
  coast GEOJSON OUT.json            Natural Earth 10m land polygons -> coastline rings
  borders GEOJSON OUT.json          Natural Earth 10m land borders -> border polylines
  pack OUT.zip CITIES.json COUNTRIES.npz|- COAST.json|- A.npz [B.npz ...]   packs everything into one zip for the web map
                                    (coastal country fill, Antarctica; Natural Earth land added to land.bin)
  web ZIP DIR                       splits the zip into files an artifact can serve (base64 .txt)
  standalone WEBDIR THREE.js FONTDIR OUT.html   one HTML file with all data, three.js and fonts inside: works offline from disk
                                    (FONTDIR: the woff2 files of index.html's <style id="fonts">, saved under their jsDelivr @fontsource/ path)
  fixdata DIR                       applies Crimea, Perekop and the 'pack' fixes to an existing web data dir, in place,
                                    and renames data built with the old (Danish) file and key names

Requires: numpy, pillow, rasterio (only for 'aggregate').
Data: GHSL GHS-POP R2023A, EC JRC (CC BY 4.0). Cities, countries, coast, borders: Natural Earth (public domain).
"""
import base64
import json
import math
import re
import sys
import zipfile
from pathlib import Path

import numpy as np


# Names used by data built before the identifiers were translated from Danish (December 2026).
# Only read, never written: pop_*.npz files are reused across script changes, and 'fixdata' renames old web data.
LEGACY_NPZ_YEAR = "aar"
LEGACY_GRID = {"celle_m": "cell_m", "bredde": "width", "hoejde": "height"}
LEGACY_FILES = {"maske.bin": "mask.bin", "byer.json": "cities.json", "lande.bin": "countries.bin", "lande.json": "countries.json",
                "kyst.json": "coast.json", "graenser.json": "borders.json"}
LEGACY_META = {"kilde": "source", "gitter": "grid", "aar": "years", "antal_celler": "cell_count",
               "kvantisering": "quantisation", "totaler": "totals", "filer": "files", "kystfyld": "coastal_fill"}


META_FILES = {"mask": "mask.bin - np.packbits (big-endian), height*width bits, row by row from the north",
              "pop": "pop_<year>.bin - uint8 per inhabited cell in mask order; first year is q, "
                     "later years are (q_year - q_previous) mod 256 (delta=true)",
              "land": "land.bin - like mask.bin; 1 = land (GHSL non-nodata or Natural Earth 10m land)",
              "cities": "cities.json",
              "countries": "countries.bin - uint8 country id per cell (0 = none), names in countries.json[id]"}


def grid_info(npz):
    """The 'info' grid description stored in a pop_*.npz, with legacy key names translated."""
    info = json.loads(str(npz["info"]))
    return {LEGACY_GRID.get(k, k): v for k, v in info.items()}


def write_atomic(path, write):
    """Write to a temp file and rename, so make never sees half-written files."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    write(tmp)
    tmp.replace(path)


def aggregate(zip_path, km, out):
    import rasterio
    factor = int(km)
    with zipfile.ZipFile(zip_path) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".tif"))
    year = int(re.search(r"E(\d{4})", name).group(1))
    with rasterio.open(f"zip://{Path(zip_path).resolve()}!{name}") as src:
        h, w, t = src.height, src.width, src.transform
        H, W = math.ceil(h / factor), math.ceil(w / factor)
        grid = np.zeros((H, W), dtype=np.float64)
        land = np.zeros((H, W), dtype=bool)
        pad = np.zeros((factor, W * factor))
        pad_land = np.zeros((factor, W * factor), dtype=bool)
        for R in range(H):
            r0 = R * factor
            n = min(factor, h - r0)
            block = src.read(1, window=((r0, r0 + n), (0, w))).astype(np.float64)
            valid = np.isfinite(block) & (block >= 0)              # nodata (-200) = sea
            block[~valid] = 0.0
            pad_land[:] = False
            pad_land[:n, :w] = valid
            land[R] = pad_land.reshape(factor, W, factor).any(axis=(0, 2))
            pad[:] = 0.0
            pad[:n, :w] = block
            grid[R] = pad.reshape(factor, W, factor).sum(axis=(0, 2))
            if R % 200 == 0:
                print(f"\r  {year}: row {R}/{H}", end="", file=sys.stderr, flush=True)
    print(f"\r  {year}: {grid.sum()/1e9:.3f} billion people", file=sys.stderr)
    info = {"x0": t.c, "y0": t.f, "cell_m": t.a * factor, "width": W, "height": H,
            "crs": "ESRI:54009 (Mollweide)"}
    write_atomic(out, lambda p: np.savez(open(p, "wb"), grid=grid.astype(np.float32),
                                         land=land, year=year, info=json.dumps(info)))


def cities(geojson, min_pop, out):
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    res = []
    for f in gj["features"]:
        p = f["properties"]
        pop = p.get("pop_max") or 0          # pop_other is the hinterland - gives e.g. Muzaffarpur 21 million
        if pop >= int(min_pop):
            lon, lat = f["geometry"]["coordinates"][:2]
            res.append({"name": p.get("name") or p.get("nameascii"), "country": p.get("adm0name"),
                        "lon": round(lon, 4), "lat": round(lat, 4), "pop": int(pop)})
    res.sort(key=lambda b: -b["pop"])
    print(f"  {len(res)} cities with at least {int(min_pop):,} people", file=sys.stderr)
    write_atomic(out, lambda p: Path(p).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8"))


def moll(lon, lat):
    """Mollweide (ESRI:54009, WGS84 a) for numpy arrays in degrees."""
    R = 6378137.0
    phi = np.radians(np.clip(lat, -90, 90))
    lam = np.radians(lon)
    t = phi.copy()
    for _ in range(25):
        d = 2 + 2 * np.cos(2 * t)
        ok = np.abs(d) > 1e-12
        t = np.where(ok, t - (2 * t + np.sin(2 * t) - np.pi * np.sin(phi)) / np.where(ok, d, 1), t)
    return 2 * np.sqrt(2) / np.pi * R * lam * np.cos(t), np.sqrt(2) * R * np.sin(t)


def imoll(x, y):
    """Inverse of moll(): Mollweide metres -> lon, lat in degrees."""
    R = 6378137.0
    t = np.arcsin(np.clip(np.asarray(y, np.float64) / (np.sqrt(2) * R), -1, 1))
    return np.degrees(np.pi * np.asarray(x, np.float64) / (2 * np.sqrt(2) * R * np.cos(t))), np.degrees(np.arcsin((2 * t + np.sin(2 * t)) / np.pi))


def crimea(arr, isos, info):
    """Crimea is Ukrainian; Natural Earth's default file shows it de facto as Russian. RUS cells in the box move to UKR,
    except those 4-connected (via RUS cells east of 36.5°E) to Russia outside the box: Taman, east of the Kerch strait, stays Russian."""
    if "RUS" not in isos or "UKR" not in isos:
        return 0
    W, H, x0, y0, cell = info["width"], info["height"], info["x0"], info["y0"], info["cell_m"]
    rus, ukr = isos.index("RUS"), isos.index("UKR")
    lo, la = np.meshgrid(np.arange(32.3, 36.62, 0.01), np.arange(44.2, 46.25, 0.01))
    x, y = moll(lo.ravel(), la.ravel())
    gx, gy = ((x - x0) // cell).astype(int), ((y0 - y) // cell).astype(int)
    ok = (gx >= 0) & (gx < W) & (gy >= 0) & (gy < H)
    gx, gy = gx[ok], gy[ok]
    if not gx.size:
        return 0
    a, b, A, B = max(gx.min() - 1, 0), max(gy.min() - 1, 0), min(gx.max() + 2, W), min(gy.max() + 2, H)   # window: box + 1 cell
    box = np.zeros((B - b, A - a), bool); box[gy - b, gx - a] = True
    r = arr[b:B, a:A] == rus
    cx, cy = np.meshgrid(x0 + (np.arange(a, A) + .5) * cell, y0 - (np.arange(b, B) + .5) * cell)
    reach = r & (~box | (imoll(cx, cy)[0] > 36.5))         # only east of Kerch city (36.47°E): coarse grids may bridge the strait
    mainland = r & ~box                                      # Russia outside the box
    while True:                                           # grow it through RUS cells
        g = mainland.copy(); g[1:] |= mainland[:-1]; g[:-1] |= mainland[1:]; g[:, 1:] |= mainland[:, :-1]; g[:, :-1] |= mainland[:, 1:]; g &= reach
        if (g == mainland).all():
            break
        mainland = g
    m = r & box & ~mainland
    arr[b:B, a:A][m] = ukr
    print(f"  Crimea: {int(m.sum())} cells moved to Ukraine, {int((r & box & mainland).sum())} in the box kept (Taman)", file=sys.stderr)
    return int(m.sum())


def perekop(lon, lat):
    """Perekop/Chonhar line: Crimea is Ukrainian, so no country border here."""
    return bool(np.all((lon > 33.2) & (lon < 35.4) & (lat > 45.7) & (lat < 46.35)))


COASTAL_FILL = 8     # steps (cells) of the coastal country fill


def coastal_fill(c, land, steps=COASTAL_FILL):
    """Land cells without a country get the nearest country's id, up to 'steps' cells: 4-neighbour multi-source BFS from
    all country cells with a 0-neighbour, in index order (first parent in queue order wins), so coasts are not faded as
    "other country". Same result as the page's old JS queue. c (H, W) uint8 is changed in place."""
    H, W = c.shape
    z = c == 0
    nb = np.zeros_like(z); nb[:, 1:] |= z[:, :-1]; nb[:, :-1] |= z[:, 1:]; nb[1:] |= z[:-1]; nb[:-1] |= z[1:]
    g, F, n = land.ravel(), np.flatnonzero(~z & nb), 0
    assert c.flags.c_contiguous; c = c.reshape(-1)        # a view: changed in place
    for _ in range(steps):
        x = F % W
        j = np.stack([np.where(x > 0, F - 1, -1), np.where(x < W - 1, F + 1, -1), F - W, F + W], 1).ravel()
        i = np.repeat(F, 4)
        ok = (j >= 0) & (j < c.size)
        j, i = j[ok], i[ok]
        ok = (c[j] == 0) & g[j]
        j, i = j[ok], i[ok]
        if not j.size:
            break
        o = np.sort(np.unique(j, return_index=True)[1])  # first occurrence of each cell, in queue order
        F = j[o]; c[F] = c[i[o]]; n += F.size
    print(f"  coastal fill: {n} land cells got the nearest country", file=sys.stderr)
    return n


def antarctica(c, isos, info):
    """The 50 m country polygon misses ice shelves and coast that the 10 m land has -> cells south of 60°S
    without a country belong to Antarctica."""
    if "ATA" not in isos:
        return 0
    gy0 = max(0, int((info["y0"] - moll(np.zeros(1), np.full(1, -60.0))[1][0]) // info["cell_m"]))
    m = c[gy0:] == 0
    c[gy0:][m] = isos.index("ATA")
    print(f"  Antarctica: {int(m.sum())} cells", file=sys.stderr)
    return int(m.sum())


def ne_land(coast_json, info):
    """Natural Earth 10m land rings (from 'coast', even-odd) rasterised onto the grid: GHSL has no Antarctica and misses islands."""
    from PIL import Image, ImageDraw
    W, H, x0, y0, cell = info["width"], info["height"], info["x0"], info["y0"], info["cell_m"]
    k = json.loads(Path(coast_json).read_text(encoding="utf-8"))
    m = np.zeros((H, W), bool)
    for d in k["rings"]:
        q = np.cumsum(np.asarray(d, np.int64).reshape(-1, 2), axis=0) * k["unit_m"]
        px, py = (q[:, 0] - x0) / cell - .5, (y0 - q[:, 1]) / cell - .5      # PIL: pixel centres at integers
        a, b = max(int(np.floor(px.min())), 0), max(int(np.floor(py.min())), 0)
        A, B = min(int(np.ceil(px.max())) + 1, W), min(int(np.ceil(py.max())) + 1, H)
        if A <= a or B <= b:
            continue
        img = Image.new("1", (A - a, B - b), 0)
        ImageDraw.Draw(img).polygon(list(zip((px - a).tolist(), (py - b).tolist())), fill=1)
        m[b:B, a:A] ^= np.asarray(img, bool)              # XOR per ring = even-odd
    return m


def countries(geojson, grid_npz, out):
    """Rasterises country polygons onto the grid. Big countries are drawn first so enclaves
    (Lesotho, Vatican ...) end up on top. 0 = no country."""
    from PIL import Image, ImageDraw
    info = grid_info(np.load(grid_npz))
    W, H, x0, y0, cell = info["width"], info["height"], info["x0"], info["y0"], info["cell_m"]
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    feats = []
    for f in gj["features"]:
        g = f.get("geometry")
        if not g:
            continue
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        rings = []
        area = 0.0
        for poly in polys:
            a = np.asarray(poly[0], dtype=np.float64)[:, :2]
            x, y = moll(a[:, 0], a[:, 1])
            px, py = (x - x0) / cell, (y0 - y) / cell
            area += abs(np.dot(px, np.roll(py, 1)) - np.dot(py, np.roll(px, 1))) / 2
            rings.append(list(zip(px.tolist(), py.tolist())))
        p = f["properties"]
        name = p.get("NAME") or p.get("ADMIN") or "?"
        iso = p.get("ISO_A3") if p.get("ISO_A3") not in (None, "-99") else p.get("ADM0_A3")
        feats.append((area, name, iso, rings))
    feats.sort(key=lambda f: -f[0])
    if len(feats) > 255:
        sys.exit(f"{len(feats)} countries - too many for uint8")
    img = Image.new("L", (W, H), 0)
    dr = ImageDraw.Draw(img)
    names = [None]
    for i, (_, name, iso, rings) in enumerate(feats, 1):
        for r in rings:
            if len(r) >= 3:
                dr.polygon(r, fill=i)
        names.append({"name": name, "iso": iso})
    print(f"  {len(feats)} countries rasterised", file=sys.stderr)
    arr = np.asarray(img, dtype=np.uint8).copy()
    crimea(arr, [n["iso"] if n else None for n in names], info)
    write_atomic(out, lambda p: np.savez(open(p, "wb"), countries=arr,
                                         names=json.dumps(names, ensure_ascii=False)))


def coast(geojson, out):
    """Natural Earth land polygons -> Mollweide integer rings (250 m units), delta-encoded."""
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    rings, n = [], 0
    for f in gj["features"]:
        g = f.get("geometry")
        if not g:
            continue
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        for poly in polys:
            for ring in poly:
                a = np.asarray(ring, dtype=np.float64)[:, :2]
                x, y = moll(a[:, 0], a[:, 1])
                q = np.rint(np.stack([x, y], 1) / 250).astype(np.int64)
                keep = np.ones(len(q), bool)
                keep[1:] = np.any(q[1:] != q[:-1], axis=1)
                q = q[keep]
                if len(q) < 3:
                    continue
                d = np.diff(q, axis=0, prepend=np.zeros((1, 2), np.int64))
                rings.append(d.ravel().tolist())
                n += len(q)
    print(f"  {len(rings)} coastline rings, {n:,} points", file=sys.stderr)
    write_atomic(out, lambda p: Path(p).write_text(json.dumps({"unit_m": 250, "rings": rings}, separators=(",", ":")), encoding="utf-8"))


def borders(geojson, out):
    """Natural Earth land borders (lines) -> Mollweide integer polylines (250 m units), delta-encoded."""
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    lines, n = [], 0
    for f in gj["features"]:
        g = f.get("geometry")
        if not g:
            continue
        ls = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        for line in ls:
            a = np.asarray(line, dtype=np.float64)[:, :2]
            x, y = moll(a[:, 0], a[:, 1])
            q = np.rint(np.stack([x, y], 1) / 250).astype(np.int64)
            keep = np.ones(len(q), bool)
            keep[1:] = np.any(q[1:] != q[:-1], axis=1)
            q = q[keep]
            if len(q) < 2:
                continue
            if perekop(a[:, 0], a[:, 1]):
                continue
            d = np.diff(q, axis=0, prepend=np.zeros((1, 2), np.int64))
            lines.append(d.ravel().tolist())
            n += len(q)
    print(f"  {len(lines)} border lines, {n:,} points", file=sys.stderr)
    write_atomic(out, lambda p: Path(p).write_text(json.dumps({"unit_m": 250, "lines": lines}, separators=(",", ":")), encoding="utf-8"))


def pack(out, cities_json, countries_npz, coast_json, *npz):
    layers, info, land = {}, None, None
    for f in npz:
        d = np.load(f)
        inf = grid_info(d)
        if info and (inf["width"], inf["height"], inf["cell_m"]) != (info["width"], info["height"], info["cell_m"]):
            sys.exit(f"{f}: different grid from the others - aborting.")
        info = inf
        layers[int(d["year"] if "year" in d.files else d[LEGACY_NPZ_YEAR])] = d["grid"]
        if "land" in d.files:
            land = d["land"] if land is None else (land | d["land"])
    years = sorted(layers)

    mask = np.zeros(layers[years[0]].shape, dtype=bool)
    for g in layers.values():
        mask |= g > 0
    idx = np.flatnonzero(mask)
    maxpop = float(max(g.max() for g in layers.values()))
    L = math.log1p(maxpop)

    def quantise(g):
        v = g.ravel()[idx].astype(np.float64)
        q = np.rint(255.0 * np.log1p(v) / L)
        q[(v > 0) & (q == 0)] = 1
        return q.astype(np.uint8)

    ctry = None
    if countries_npz != "-":
        ld = np.load(countries_npz)
        ctry, names = ld["countries"].copy(), str(ld["names"])
        if ctry.shape != mask.shape:
            sys.exit("country grid does not match the population grid")
        isos = [n["iso"] if n else None for n in json.loads(names)]
        coastal_fill(ctry, mask if land is None else land | mask)   # GHSL land, before the Natural Earth land is added
        antarctica(ctry, isos, info)
    land_out = mask if land is None else land | mask
    if coast_json != "-":
        ne = ne_land(coast_json, info)
        print(f"  Natural Earth land: {int((ne & ~land_out).sum())} cells added", file=sys.stderr)
        land_out = land_out | ne

    totals = {y: float(layers[y].sum(dtype=np.float64)) for y in years}
    meta = {
        "version": 2,
        "delta": True,
        "source": "GHSL GHS-POP R2023A, EC JRC (CC BY 4.0); city names: Natural Earth",
        "grid": info, "years": years, "cell_count": int(idx.size),
        "quantisation": {"type": "log1p", "maxpop": maxpop,
                          "decode": "pop = expm1(q / 255 * ln(1 + maxpop))"},
        "totals": totals,
        "files": META_FILES,
    }
    if ctry is not None:
        meta["coastal_fill"] = COASTAL_FILL                       # coastal fill done: 'fixdata' must not repeat it

    def write(p):
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=1))
            zf.writestr("mask.bin", np.packbits(mask.ravel()).tobytes())
            zf.writestr("land.bin", np.packbits(land_out.ravel()).tobytes())
            prev = None
            for y in years:
                q = quantise(layers[y])
                out_q = q if prev is None else (q.astype(np.int16) - prev).astype(np.uint8)  # mod 256
                zf.writestr(f"pop_{y}.bin", out_q.tobytes())
                prev = q
            zf.write(cities_json, "cities.json")
            if ctry is not None:
                zf.writestr("countries.bin", ctry.tobytes())
                zf.writestr("countries.json", names)
    write_atomic(out, write)

    mb = Path(out).stat().st_size / 1e6
    steps = L / 255
    print(f"  {idx.size:,} inhabited cells ({idx.size/mask.size:.1%}), "
          f"hover precision ±{(math.exp(steps/2)-1)*100:.1f} %", file=sys.stderr)
    for y in years:
        print(f"  {y}: {totals[y]/1e9:.3f} billion", file=sys.stderr)
    print(f"  {out}: {mb:.1f} MB", file=sys.stderr)
    if mb > 60:
        print("  WARNING: over 60 MB - try 'make KM=10' or fewer years.", file=sys.stderr)


FONT_CDN = "https://cdn.jsdelivr.net/npm/@fontsource/"


def standalone(webdir, threejs, fontdir, out):
    """index.html + every file in data/ + three.js + fonts -> one HTML file that works offline, straight from disk (file://)."""
    webdir = Path(webdir); files = {}
    for f in sorted((webdir / "data").iterdir()):
        if f.is_file():
            files["data/" + f.name] = f.read_text(encoding="utf-8")
    three = Path(threejs).read_bytes()
    if re.search(rb"""from\s*['"]\./""", three):
        sys.exit(f"{threejs} imports other files; use a three.js build that is a single module (0.170 or older)")
    html = (webdir / "index.html").read_text(encoding="utf-8")
    imp = re.search(r'import \* as THREE from "[^"]+";', html)
    if not imp:
        sys.exit("could not find the three.js import in index.html")
    # fonts: each jsDelivr woff2 URL in <style id="fonts"> -> data: URL from FONTDIR/<path after @fontsource/>
    fm = re.search(r'<style id="fonts">.*?</style>', html, re.S)
    if not fm:
        sys.exit('could not find <style id="fonts"> in index.html')
    urls = re.findall(r"url\(([^)]+)\)", fm.group(0))
    missing = [u for u in urls if not u.startswith(FONT_CDN) or not (Path(fontdir) / u[len(FONT_CDN):]).is_file()]
    if not urls:
        sys.exit('no font URLs in <style id="fonts"> in index.html')
    if missing:  # never leave a network URL in the offline file
        sys.exit(f"font files missing in {fontdir} (run 'make standalone' to download them), or URL not under {FONT_CDN}:\n  " + "\n  ".join(f"{u} -> {Path(fontdir) / u[len(FONT_CDN):]}" for u in missing))
    fonts = fm.group(0)
    for u in urls:
        fonts = fonts.replace(f"url({u})", 'url("data:font/woff2;base64,' + base64.b64encode((Path(fontdir) / u[len(FONT_CDN):]).read_bytes()).decode() + '")')
    html = html.replace(fm.group(0), fonts)
    # three.js as base64 text -> blob URL -> dynamic import (works from file://, no network)
    html = html.replace(imp.group(0), 'const THREE = await import(URL.createObjectURL(new Blob([atob(document.getElementById("three-src").textContent.trim())], { type: "text/javascript" })));')
    blob = json.dumps(files, separators=(",", ":")).replace("</", "<\\/")
    tags = ('<script id="embedded-data" type="application/json">' + blob + "</script>\n"
            '<script id="three-src" type="text/plain">' + base64.b64encode(three).decode() + "</script>\n")
    i = html.index("<script>")
    html = html[:i] + tags + html[i:]
    write_atomic(out, lambda p: Path(p).write_text(html, encoding="utf-8"))
    print(f"  {out}: {len(files)} data files + three.js + {len(urls)} fonts embedded, {Path(out).stat().st_size / 1e6:.1f} MB", file=sys.stderr)


def web(zip_path, folder):
    """Each zip entry -> <name>.txt with base64 of the raw (deflate) bytes + data.json as index."""
    import base64
    import struct
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    raw = Path(zip_path).read_bytes()
    files = {}
    with zipfile.ZipFile(zip_path) as zf:
        for i in zf.infolist():
            lo = i.header_offset
            nl, xl = struct.unpack("<HH", raw[lo + 26:lo + 30])
            data = raw[lo + 30 + nl + xl: lo + 30 + nl + xl + i.compress_size]
            txt = base64.b64encode(data)
            (folder / (i.filename + ".txt")).write_bytes(txt)
            files[i.filename] = {"file": i.filename + ".txt", "deflate": i.compress_type == zipfile.ZIP_DEFLATED,
                                 "bytes": len(txt)}
    (folder / "data.json").write_text(json.dumps(files, indent=1), encoding="utf-8")
    total = sum(f["bytes"] for f in files.values()) / 1e6
    print(f"  {len(files)} files in {folder}/ ({total:.1f} MB)", file=sys.stderr)


def migrate_names(folder):
    """A web data dir built before the names were translated (LEGACY_*): renames its files and JSON keys in place."""
    import zlib
    ix = json.loads((folder / "data.json").read_text(encoding="utf-8"))
    old_side = [o for o in ("kyst.json", "graenser.json") if (folder / o).exists()]
    if not old_side and not any("fil" in v or k in LEGACY_FILES for k, v in ix.items()):
        return
    rename = lambda d, m: {m.get(k, k): v for k, v in d.items()}
    new = {}
    for name, v in ix.items():
        old = folder / (v.get("fil") or v["file"])
        b = base64.b64decode(old.read_bytes())
        data = zlib.decompress(b, -15) if v["deflate"] else b
        name = LEGACY_FILES.get(name, name)
        if name == "meta.json":
            m = rename(json.loads(data), LEGACY_META)
            m["grid"] = rename(m["grid"], LEGACY_GRID)
            m["quantisation"] = rename(m["quantisation"], {"afkod": "decode"})
            m["files"] = META_FILES
            data = json.dumps(m, ensure_ascii=False, indent=1).encode("utf-8")
        elif name == "cities.json":
            data = json.dumps([rename(c, {"navn": "name", "land": "country"}) for c in json.loads(data)], ensure_ascii=False).encode("utf-8")
        elif name == "countries.json":
            data = json.dumps([c and rename(c, {"navn": "name"}) for c in json.loads(data)], ensure_ascii=False).encode("utf-8")
        if v["deflate"]:
            z = zlib.compressobj(9, zlib.DEFLATED, -15); data = z.compress(data) + z.flush()
        txt = base64.b64encode(data)
        write_atomic(folder / (name + ".txt"), lambda t: Path(t).write_bytes(txt))
        if old.name != name + ".txt":
            old.unlink()
        new[name] = {"file": name + ".txt", "deflate": v["deflate"], "bytes": len(txt)}
    for o in old_side:
        k = rename(json.loads((folder / o).read_text(encoding="utf-8")), {"enhed_m": "unit_m", "ringe": "rings", "linjer": "lines"})
        write_atomic(folder / LEGACY_FILES[o], lambda t: Path(t).write_text(json.dumps(k, separators=(",", ":")), encoding="utf-8"))
        (folder / o).unlink()
    write_atomic(folder / "data.json", lambda t: Path(t).write_text(json.dumps(new, indent=1), encoding="utf-8"))
    print(f"  legacy names: {len(new)} data files and {len(old_side)} line files renamed", file=sys.stderr)


def fixdata(folder):
    """Existing web data dir, in place (when the sources are gone): legacy names, Crimea, Perekop, coastal country fill,
    Antarctica and Natural Earth land, as 'countries', 'borders' and 'pack' now do. Idempotent; only changed files are rewritten."""
    import zlib
    folder = Path(folder)
    migrate_names(folder)
    ix = json.loads((folder / "data.json").read_text(encoding="utf-8"))

    def read(n):
        b = base64.b64decode((folder / ix[n]["file"]).read_bytes())
        return zlib.decompress(b, -15) if ix[n]["deflate"] else b

    def save(p, data):
        p.chmod(p.stat().st_mode | 0o200)                 # some files are read-only
        write_atomic(p, lambda t: Path(t).write_bytes(data))

    def write(n, data):
        if data == read(n):
            return
        if ix[n]["deflate"]:
            z = zlib.compressobj(9, zlib.DEFLATED, -15); data = z.compress(data) + z.flush()
        txt = base64.b64encode(data)
        save(folder / ix[n]["file"], txt)
        ix[n]["bytes"] = len(txt)
        print(f"  {ix[n]['file']}: rewritten", file=sys.stderr)

    meta = json.loads(read("meta.json")); info = meta["grid"]
    W, H = info["width"], info["height"]
    ctry = np.frombuffer(read("countries.bin"), np.uint8).reshape(H, W).copy()
    isos = [n["iso"] if n else None for n in json.loads(read("countries.json"))]
    land = np.unpackbits(np.frombuffer(read("land.bin"), np.uint8), count=W * H).reshape(H, W).astype(bool)
    crimea(ctry, isos, info)
    if not meta.get("coastal_fill"):                          # not repeatable: a second run would grow 8 more steps
        coastal_fill(ctry, land)
        meta["coastal_fill"] = COASTAL_FILL
    antarctica(ctry, isos, info)
    if (folder / "coast.json").exists():
        ne = ne_land(folder / "coast.json", info)
        print(f"  Natural Earth land: {int((ne & ~land).sum())} cells added", file=sys.stderr)
        land |= ne
    write("countries.bin", ctry.tobytes())
    write("land.bin", np.packbits(land.ravel()).tobytes())
    write("meta.json", json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    gp = folder / "borders.json"
    if gp.exists():
        k = json.loads(gp.read_text(encoding="utf-8")); e = k["unit_m"]
        keep = [d for d in k["lines"] if not perekop(*imoll(*(np.cumsum(np.asarray(d, np.int64).reshape(-1, 2), axis=0) * e).T))]
        print(f"  Perekop: {len(k['lines']) - len(keep)} border lines dropped", file=sys.stderr)
        if len(keep) < len(k["lines"]):
            k["lines"] = keep
            save(gp, json.dumps(k, separators=(",", ":")).encode("utf-8"))
    new_index = json.dumps(ix, indent=1)
    if new_index != (folder / "data.json").read_text(encoding="utf-8"):
        save(folder / "data.json", new_index.encode("utf-8"))


COMMANDS = {"aggregate": (aggregate, 3), "cities": (cities, 3), "countries": (countries, 3), "coast": (coast, 2), "borders": (borders, 2), "pack": (pack, 5), "web": (web, 2), "standalone": (standalone, 4), "fixdata": (fixdata, 1)}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    fn, min_args = COMMANDS[sys.argv[1]]
    if len(sys.argv) - 2 < min_args:
        sys.exit(__doc__)
    fn(*sys.argv[2:])

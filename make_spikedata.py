#!/usr/bin/env python3
"""
make_spikedata.py - steps of the spike map data pipeline. Called from the Makefile.

  aggreger ZIP KM OUT.npz           1 km GHSL raster (read straight from the zip) -> KM km cells
  byer GEOJSON MINPOP OUT.json      Natural Earth cities with at least MINPOP people
  lande GEOJSON GRID.npz OUT.npz    Natural Earth countries rasterised to the same grid (uint8 id)
  kyst GEOJSON OUT.json             Natural Earth 10m land polygons -> coastline rings
  graenser GEOJSON OUT.json         Natural Earth 10m land borders -> border polylines
  pak OUT.zip CITIES.json COUNTRIES.npz|- COAST.json|- A.npz [B.npz ...]   packs everything into one zip for the web map
                                    (coastal country fill, Antarctica; Natural Earth land added to land.bin)
  web ZIP DIR                       splits the zip into files an artifact can serve (base64 .txt)
  standalone WEBDIR THREE.js FONTDIR OUT.html   one HTML file with all data, three.js and fonts inside: works offline from disk
                                    (FONTDIR: the woff2 files of index.html's <style id="fonts">, saved under their jsDelivr @fontsource/ path)
  fixdata DIR                       applies Crimea, Perekop and the 'pak' fixes to an existing web data dir, in place

Requires: numpy, pillow, rasterio (only for 'aggreger').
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


def skriv_atomisk(sti, skriv):
    """Write to a temp file and rename, so make never sees half-written files."""
    sti = Path(sti)
    sti.parent.mkdir(parents=True, exist_ok=True)
    tmp = sti.with_name(sti.name + ".tmp")
    skriv(tmp)
    tmp.replace(sti)


def aggreger(zip_sti, km, ud):
    import rasterio
    faktor = int(km)
    with zipfile.ZipFile(zip_sti) as zf:
        navn = next(n for n in zf.namelist() if n.lower().endswith(".tif"))
    aar = int(re.search(r"E(\d{4})", navn).group(1))
    with rasterio.open(f"zip://{Path(zip_sti).resolve()}!{navn}") as src:
        h, w, t = src.height, src.width, src.transform
        H, W = math.ceil(h / faktor), math.ceil(w / faktor)
        grid = np.zeros((H, W), dtype=np.float64)
        land = np.zeros((H, W), dtype=bool)
        pad = np.zeros((faktor, W * faktor))
        padl = np.zeros((faktor, W * faktor), dtype=bool)
        for R in range(H):
            r0 = R * faktor
            n = min(faktor, h - r0)
            blok = src.read(1, window=((r0, r0 + n), (0, w))).astype(np.float64)
            gyldig = np.isfinite(blok) & (blok >= 0)              # nodata (-200) = sea
            blok[~gyldig] = 0.0
            padl[:] = False
            padl[:n, :w] = gyldig
            land[R] = padl.reshape(faktor, W, faktor).any(axis=(0, 2))
            pad[:] = 0.0
            pad[:n, :w] = blok
            grid[R] = pad.reshape(faktor, W, faktor).sum(axis=(0, 2))
            if R % 200 == 0:
                print(f"\r  {aar}: row {R}/{H}", end="", file=sys.stderr, flush=True)
    print(f"\r  {aar}: {grid.sum()/1e9:.3f} billion people", file=sys.stderr)
    info = {"x0": t.c, "y0": t.f, "celle_m": t.a * faktor, "bredde": W, "hoejde": H,
            "crs": "ESRI:54009 (Mollweide)"}
    skriv_atomisk(ud, lambda p: np.savez(open(p, "wb"), grid=grid.astype(np.float32),
                                         land=land, aar=aar, info=json.dumps(info)))


def byer(geojson, min_pop, ud):
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    res = []
    for f in gj["features"]:
        p = f["properties"]
        pop = p.get("pop_max") or 0          # pop_other is the hinterland - gives e.g. Muzaffarpur 21 million
        if pop >= int(min_pop):
            lon, lat = f["geometry"]["coordinates"][:2]
            res.append({"navn": p.get("name") or p.get("nameascii"), "land": p.get("adm0name"),
                        "lon": round(lon, 4), "lat": round(lat, 4), "pop": int(pop)})
    res.sort(key=lambda b: -b["pop"])
    print(f"  {len(res)} cities with at least {int(min_pop):,} people", file=sys.stderr)
    skriv_atomisk(ud, lambda p: Path(p).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8"))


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


def krim(arr, isos, info):
    """Crimea is Ukrainian; Natural Earth's default file shows it de facto as Russian. RUS cells in the box move to UKR,
    except those 4-connected (via RUS cells east of 36.5°E) to Russia outside the box: Taman, east of the Kerch strait, stays Russian."""
    if "RUS" not in isos or "UKR" not in isos:
        return 0
    W, H, x0, y0, cell = info["bredde"], info["hoejde"], info["x0"], info["y0"], info["celle_m"]
    rus, ukr = isos.index("RUS"), isos.index("UKR")
    lo, la = np.meshgrid(np.arange(32.3, 36.62, 0.01), np.arange(44.2, 46.25, 0.01))
    x, y = moll(lo.ravel(), la.ravel())
    gx, gy = ((x - x0) // cell).astype(int), ((y0 - y) // cell).astype(int)
    ok = (gx >= 0) & (gx < W) & (gy >= 0) & (gy < H)
    gx, gy = gx[ok], gy[ok]
    if not gx.size:
        return 0
    a, b, A, B = max(gx.min() - 1, 0), max(gy.min() - 1, 0), min(gx.max() + 2, W), min(gy.max() + 2, H)   # window: box + 1 cell
    boks = np.zeros((B - b, A - a), bool); boks[gy - b, gx - a] = True
    r = arr[b:B, a:A] == rus
    cx, cy = np.meshgrid(x0 + (np.arange(a, A) + .5) * cell, y0 - (np.arange(b, B) + .5) * cell)
    vej = r & (~boks | (imoll(cx, cy)[0] > 36.5))         # only east of Kerch city (36.47°E): coarse grids may bridge the strait
    fast = r & ~boks                                      # Russia outside the box
    while True:                                           # grow it through RUS cells
        g = fast.copy(); g[1:] |= fast[:-1]; g[:-1] |= fast[1:]; g[:, 1:] |= fast[:, :-1]; g[:, :-1] |= fast[:, 1:]; g &= vej
        if (g == fast).all():
            break
        fast = g
    m = r & boks & ~fast
    arr[b:B, a:A][m] = ukr
    print(f"  Crimea: {int(m.sum())} cells moved to Ukraine, {int((r & boks & fast).sum())} in the box kept (Taman)", file=sys.stderr)
    return int(m.sum())


def perekop(lon, lat):
    """Perekop/Chonhar line: Crimea is Ukrainian, so no country border here."""
    return bool(np.all((lon > 33.2) & (lon < 35.4) & (lat > 45.7) & (lat < 46.35)))


KYSTFYLD = 8     # steps (cells) of the coastal country fill


def kystfyld(c, land, trin=KYSTFYLD):
    """Land cells without a country get the nearest country's id, up to 'trin' steps: 4-neighbour multi-source BFS from
    all country cells with a 0-neighbour, in index order (first parent in queue order wins), so coasts are not faded as
    "other country". Same result as the page's old JS queue. c (H, W) uint8 is changed in place."""
    H, W = c.shape
    z = c == 0
    nb = np.zeros_like(z); nb[:, 1:] |= z[:, :-1]; nb[:, :-1] |= z[:, 1:]; nb[1:] |= z[:-1]; nb[:-1] |= z[1:]
    g, F, n = land.ravel(), np.flatnonzero(~z & nb), 0
    assert c.flags.c_contiguous; c = c.reshape(-1)        # a view: changed in place
    for _ in range(trin):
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


def antarktis(c, isos, info):
    """The 50 m country polygon misses ice shelves and coast that the 10 m land has -> cells south of 60°S
    without a country belong to Antarctica."""
    if "ATA" not in isos:
        return 0
    gy0 = max(0, int((info["y0"] - moll(np.zeros(1), np.full(1, -60.0))[1][0]) // info["celle_m"]))
    m = c[gy0:] == 0
    c[gy0:][m] = isos.index("ATA")
    print(f"  Antarctica: {int(m.sum())} cells", file=sys.stderr)
    return int(m.sum())


def ne_land(kyst_json, info):
    """Natural Earth 10m land rings (from 'kyst', even-odd) rasterised onto the grid: GHSL has no Antarctica and misses islands."""
    from PIL import Image, ImageDraw
    W, H, x0, y0, cell = info["bredde"], info["hoejde"], info["x0"], info["y0"], info["celle_m"]
    k = json.loads(Path(kyst_json).read_text(encoding="utf-8"))
    m = np.zeros((H, W), bool)
    for d in k["ringe"]:
        q = np.cumsum(np.asarray(d, np.int64).reshape(-1, 2), axis=0) * k["enhed_m"]
        px, py = (q[:, 0] - x0) / cell - .5, (y0 - q[:, 1]) / cell - .5      # PIL: pixel centres at integers
        a, b = max(int(np.floor(px.min())), 0), max(int(np.floor(py.min())), 0)
        A, B = min(int(np.ceil(px.max())) + 1, W), min(int(np.ceil(py.max())) + 1, H)
        if A <= a or B <= b:
            continue
        img = Image.new("1", (A - a, B - b), 0)
        ImageDraw.Draw(img).polygon(list(zip((px - a).tolist(), (py - b).tolist())), fill=1)
        m[b:B, a:A] ^= np.asarray(img, bool)              # XOR per ring = even-odd
    return m


def lande(geojson, gitter_npz, ud):
    """Rasterises country polygons onto the grid. Big countries are drawn first so enclaves
    (Lesotho, Vatican ...) end up on top. 0 = no country."""
    from PIL import Image, ImageDraw
    info = json.loads(str(np.load(gitter_npz)["info"]))
    W, H, x0, y0, cell = info["bredde"], info["hoejde"], info["x0"], info["y0"], info["celle_m"]
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    feats = []
    for f in gj["features"]:
        g = f.get("geometry")
        if not g:
            continue
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        ringe = []
        areal = 0.0
        for poly in polys:
            a = np.asarray(poly[0], dtype=np.float64)[:, :2]
            x, y = moll(a[:, 0], a[:, 1])
            px, py = (x - x0) / cell, (y0 - y) / cell
            areal += abs(np.dot(px, np.roll(py, 1)) - np.dot(py, np.roll(px, 1))) / 2
            ringe.append(list(zip(px.tolist(), py.tolist())))
        p = f["properties"]
        navn = p.get("NAME_DA") or p.get("name_da") or p.get("NAME") or p.get("ADMIN") or "?"
        iso = p.get("ISO_A3") if p.get("ISO_A3") not in (None, "-99") else p.get("ADM0_A3")
        feats.append((areal, navn, iso, ringe))
    feats.sort(key=lambda f: -f[0])
    if len(feats) > 255:
        sys.exit(f"{len(feats)} countries - too many for uint8")
    img = Image.new("L", (W, H), 0)
    dr = ImageDraw.Draw(img)
    navne = [None]
    for i, (_, navn, iso, ringe) in enumerate(feats, 1):
        for r in ringe:
            if len(r) >= 3:
                dr.polygon(r, fill=i)
        navne.append({"navn": navn, "iso": iso})
    print(f"  {len(feats)} countries rasterised", file=sys.stderr)
    arr = np.asarray(img, dtype=np.uint8).copy()
    krim(arr, [n["iso"] if n else None for n in navne], info)
    skriv_atomisk(ud, lambda p: np.savez(open(p, "wb"), lande=arr,
                                         navne=json.dumps(navne, ensure_ascii=False)))


def kyst(geojson, ud):
    """Natural Earth land polygons -> Mollweide integer rings (250 m units), delta-encoded."""
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    ringe, n = [], 0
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
                ringe.append(d.ravel().tolist())
                n += len(q)
    print(f"  {len(ringe)} coastline rings, {n:,} points", file=sys.stderr)
    skriv_atomisk(ud, lambda p: Path(p).write_text(json.dumps({"enhed_m": 250, "ringe": ringe}, separators=(",", ":")), encoding="utf-8"))


def graenser(geojson, ud):
    """Natural Earth land borders (lines) -> Mollweide integer polylines (250 m units), delta-encoded."""
    gj = json.loads(Path(geojson).read_text(encoding="utf-8"))
    linjer, n = [], 0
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
            linjer.append(d.ravel().tolist())
            n += len(q)
    print(f"  {len(linjer)} border lines, {n:,} points", file=sys.stderr)
    skriv_atomisk(ud, lambda p: Path(p).write_text(json.dumps({"enhed_m": 250, "linjer": linjer}, separators=(",", ":")), encoding="utf-8"))


def pak(ud, byer_json, lande_npz, kyst_json, *npz):
    lag, info, land = {}, None, None
    for f in npz:
        d = np.load(f)
        inf = json.loads(str(d["info"]))
        if info and (inf["bredde"], inf["hoejde"], inf["celle_m"]) != (info["bredde"], info["hoejde"], info["celle_m"]):
            sys.exit(f"{f}: different grid from the others - aborting.")
        info = inf
        lag[int(d["aar"])] = d["grid"]
        if "land" in d.files:
            land = d["land"] if land is None else (land | d["land"])
    aar = sorted(lag)

    maske = np.zeros(lag[aar[0]].shape, dtype=bool)
    for g in lag.values():
        maske |= g > 0
    idx = np.flatnonzero(maske)
    maxpop = float(max(g.max() for g in lag.values()))
    L = math.log1p(maxpop)

    def kvant(g):
        v = g.ravel()[idx].astype(np.float64)
        q = np.rint(255.0 * np.log1p(v) / L)
        q[(v > 0) & (q == 0)] = 1
        return q.astype(np.uint8)

    lnd = None
    if lande_npz != "-":
        ld = np.load(lande_npz)
        lnd, navne = ld["lande"].copy(), str(ld["navne"])
        if lnd.shape != maske.shape:
            sys.exit("country grid does not match the population grid")
        isos = [n["iso"] if n else None for n in json.loads(navne)]
        kystfyld(lnd, maske if land is None else land | maske)   # GHSL land, before the Natural Earth land is added
        antarktis(lnd, isos, info)
    landud = maske if land is None else land | maske
    if kyst_json != "-":
        ne = ne_land(kyst_json, info)
        print(f"  Natural Earth land: {int((ne & ~landud).sum())} cells added", file=sys.stderr)
        landud = landud | ne

    totaler = {y: float(lag[y].sum(dtype=np.float64)) for y in aar}
    meta = {
        "version": 2,
        "delta": True,
        "kilde": "GHSL GHS-POP R2023A, EC JRC (CC BY 4.0); city names: Natural Earth",
        "gitter": info, "aar": aar, "antal_celler": int(idx.size),
        "kvantisering": {"type": "log1p", "maxpop": maxpop,
                          "afkod": "pop = expm1(q / 255 * ln(1 + maxpop))"},
        "totaler": totaler,
        "filer": {"maske": "maske.bin - np.packbits (big-endian), height*width bits, row by row from the north",
                  "pop": "pop_<year>.bin - uint8 per inhabited cell in mask order; first year is q, "
                         "later years are (q_year - q_previous) mod 256 (delta=true)",
                  "land": "land.bin - like maske.bin; 1 = land (GHSL non-nodata or Natural Earth 10m land)",
                  "byer": "byer.json",
                  "lande": "lande.bin - uint8 country id per cell (0 = none), names in lande.json[id]"},
    }
    if lnd is not None:
        meta["kystfyld"] = KYSTFYLD                       # coastal fill done: 'fixdata' must not repeat it

    def skriv(p):
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=1))
            zf.writestr("maske.bin", np.packbits(maske.ravel()).tobytes())
            zf.writestr("land.bin", np.packbits(landud.ravel()).tobytes())
            forrige = None
            for y in aar:
                q = kvant(lag[y])
                ud_q = q if forrige is None else (q.astype(np.int16) - forrige).astype(np.uint8)  # mod 256
                zf.writestr(f"pop_{y}.bin", ud_q.tobytes())
                forrige = q
            zf.write(byer_json, "byer.json")
            if lnd is not None:
                zf.writestr("lande.bin", lnd.tobytes())
                zf.writestr("lande.json", navne)
    skriv_atomisk(ud, skriv)

    mb = Path(ud).stat().st_size / 1e6
    trin = L / 255
    print(f"  {idx.size:,} inhabited cells ({idx.size/maske.size:.1%}), "
          f"hover precision ±{(math.exp(trin/2)-1)*100:.1f} %", file=sys.stderr)
    for y in aar:
        print(f"  {y}: {totaler[y]/1e9:.3f} billion", file=sys.stderr)
    print(f"  {ud}: {mb:.1f} MB", file=sys.stderr)
    if mb > 60:
        print("  WARNING: over 60 MB - try 'make KM=10' or fewer years.", file=sys.stderr)


FONT_CDN = "https://cdn.jsdelivr.net/npm/@fontsource/"


def standalone(webdir, threejs, fontdir, ud):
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
    mangler = [u for u in urls if not u.startswith(FONT_CDN) or not (Path(fontdir) / u[len(FONT_CDN):]).is_file()]
    if not urls:
        sys.exit('no font URLs in <style id="fonts"> in index.html')
    if mangler:  # never leave a network URL in the offline file
        sys.exit(f"font files missing in {fontdir} (run 'make standalone' to download them), or URL not under {FONT_CDN}:\n  " + "\n  ".join(f"{u} -> {Path(fontdir) / u[len(FONT_CDN):]}" for u in mangler))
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
    skriv_atomisk(ud, lambda p: Path(p).write_text(html, encoding="utf-8"))
    print(f"  {ud}: {len(files)} data files + three.js + {len(urls)} fonts embedded, {Path(ud).stat().st_size / 1e6:.1f} MB", file=sys.stderr)


def web(zip_sti, mappe):
    """Each zip entry -> <name>.txt with base64 of the raw (deflate) bytes + data.json as index."""
    import base64
    import struct
    mappe = Path(mappe)
    mappe.mkdir(parents=True, exist_ok=True)
    raw = Path(zip_sti).read_bytes()
    filer = {}
    with zipfile.ZipFile(zip_sti) as zf:
        for i in zf.infolist():
            lo = i.header_offset
            nl, xl = struct.unpack("<HH", raw[lo + 26:lo + 30])
            data = raw[lo + 30 + nl + xl: lo + 30 + nl + xl + i.compress_size]
            txt = base64.b64encode(data)
            (mappe / (i.filename + ".txt")).write_bytes(txt)
            filer[i.filename] = {"fil": i.filename + ".txt", "deflate": i.compress_type == zipfile.ZIP_DEFLATED,
                                 "bytes": len(txt)}
    (mappe / "data.json").write_text(json.dumps(filer, indent=1), encoding="utf-8")
    total = sum(f["bytes"] for f in filer.values()) / 1e6
    print(f"  {len(filer)} files in {mappe}/ ({total:.1f} MB)", file=sys.stderr)


def fixdata(mappe):
    """Existing web data dir, in place (when the sources are gone): Crimea, Perekop, coastal country fill, Antarctica and
    Natural Earth land, as 'lande', 'graenser' and 'pak' now do. Idempotent; only changed files are rewritten."""
    import zlib
    mappe = Path(mappe)
    ix = json.loads((mappe / "data.json").read_text(encoding="utf-8"))

    def laes(n):
        b = base64.b64decode((mappe / ix[n]["fil"]).read_bytes())
        return zlib.decompress(b, -15) if ix[n]["deflate"] else b

    def gem(p, data):
        p.chmod(p.stat().st_mode | 0o200)                 # some files are read-only
        skriv_atomisk(p, lambda t: Path(t).write_bytes(data))

    def skriv(n, data):
        if data == laes(n):
            return
        if ix[n]["deflate"]:
            z = zlib.compressobj(9, zlib.DEFLATED, -15); data = z.compress(data) + z.flush()
        txt = base64.b64encode(data)
        gem(mappe / ix[n]["fil"], txt)
        ix[n]["bytes"] = len(txt)
        print(f"  {ix[n]['fil']}: rewritten", file=sys.stderr)

    meta = json.loads(laes("meta.json")); info = meta["gitter"]
    W, H = info["bredde"], info["hoejde"]
    lnd = np.frombuffer(laes("lande.bin"), np.uint8).reshape(H, W).copy()
    isos = [n["iso"] if n else None for n in json.loads(laes("lande.json"))]
    land = np.unpackbits(np.frombuffer(laes("land.bin"), np.uint8), count=W * H).reshape(H, W).astype(bool)
    krim(lnd, isos, info)
    if not meta.get("kystfyld"):                          # not repeatable: a second run would grow 8 more steps
        kystfyld(lnd, land)
        meta["kystfyld"] = KYSTFYLD
    antarktis(lnd, isos, info)
    if (mappe / "kyst.json").exists():
        ne = ne_land(mappe / "kyst.json", info)
        print(f"  Natural Earth land: {int((ne & ~land).sum())} cells added", file=sys.stderr)
        land |= ne
    skriv("lande.bin", lnd.tobytes())
    skriv("land.bin", np.packbits(land.ravel()).tobytes())
    skriv("meta.json", json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    gp = mappe / "graenser.json"
    if gp.exists():
        k = json.loads(gp.read_text(encoding="utf-8")); e = k["enhed_m"]
        keep = [d for d in k["linjer"] if not perekop(*imoll(*(np.cumsum(np.asarray(d, np.int64).reshape(-1, 2), axis=0) * e).T))]
        print(f"  Perekop: {len(k['linjer']) - len(keep)} border lines dropped", file=sys.stderr)
        if len(keep) < len(k["linjer"]):
            k["linjer"] = keep
            gem(gp, json.dumps(k, separators=(",", ":")).encode("utf-8"))
    nyt = json.dumps(ix, indent=1)
    if nyt != (mappe / "data.json").read_text(encoding="utf-8"):
        gem(mappe / "data.json", nyt.encode("utf-8"))


KOMMANDOER = {"aggreger": (aggreger, 3), "byer": (byer, 3), "lande": (lande, 3), "kyst": (kyst, 2), "graenser": (graenser, 2), "pak": (pak, 5), "web": (web, 2), "standalone": (standalone, 4), "fixdata": (fixdata, 1)}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in KOMMANDOER:
        sys.exit(__doc__)
    fn, min_args = KOMMANDOER[sys.argv[1]]
    if len(sys.argv) - 2 < min_args:
        sys.exit(__doc__)
    fn(*sys.argv[2:])

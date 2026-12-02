"""Build the 3D map of the heat network: one HTML page (CesiumJS) with the model's pipes, sites and data centers on
GSI aerial photos, terrain and 3D buildings, plus weather effects.

Inputs
  out/heat_network_v2/plans.json         model v2 plans, from scripts/export_heat_network_v2.py
  data/cache/ishikari/gsi_buildings.json GSI building outlines (BldA, optimal_bvmap-v1, z16) with ground heights
                                         from the GSI DEM; downloaded on first run (about 240 tiles, 1-2 minutes)
Output
  out/map/index.html                     open through a local web server (CesiumJS workers do not start from file://):
                                         uv run python -m http.server -d out/map 8000  ->  http://localhost:8000/

No Google services and no Cesium ion: imagery, terrain and buildings come from 国土地理院 (GSI). Building heights
are not in GSI's data; the page estimates them from the building class. Live weather (optional button) comes from
Open-Meteo in the visitor's browser.

Run: uv run python scripts/export_heat_network_v2.py   (once, a few minutes)
     uv run python scripts/export_map.py [--radius 800] [--refresh]
"""
from __future__ import annotations

import argparse
import io
import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from PIL import Image

from dcopt.common import mvt

ROOT = Path(__file__).resolve().parents[1]
PLANS = ROOT / "out" / "heat_network_v2" / "plans.json"
CACHE = ROOT / "data" / "cache" / "ishikari" / "gsi_buildings.json"
TEMPLATE = ROOT / "web" / "map" / "template.html"
OUT = ROOT / "out" / "map" / "index.html"
GSI = "https://cyberjapandata.gsi.go.jp/xyz/"
BBOX = (141.268, 43.145, 141.352, 43.200)                   # lon0, lat0, lon1, lat1: port area and pipe network
Z = 16                                                       # deepest zoom of GSI's building layer
UA = {"User-Agent": "team-data-center (https://github.com/ggnsjp/team-data-center)"}


class DownloadError(RuntimeError):
    """A tile could not be fetched after retries (not the same as a 404, which means GSI has no tile there)."""


def get(url: str) -> bytes | None:
    """The tile's bytes, or None when GSI has no tile there (404). Raises DownloadError after three failed tries,
    so a broken download is never saved as a finished cache."""
    last: Exception | None = None
    for attempt in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except requests.RequestException as e:
            last = e
            time.sleep(1 + attempt)
    raise DownloadError(f"{url}: {last}")


class Dem:
    """Ground height from GSI DEM PNG tiles: 5 m laser DEM (dem5a, z15) where it exists, else the 10 m DEM (z14).
    Height = (R*65536 + G*256 + B) * 0.01 m; 2^23 means no data (sea)."""

    def __init__(self) -> None:
        self.tiles: dict[tuple, object] = {}

    def _tile(self, kind: str, z: int, x: int, y: int):
        key = (kind, z, x, y)
        if key not in self.tiles:
            b = get(f"{GSI}{kind}/{z}/{x}/{y}.png")
            self.tiles[key] = Image.open(io.BytesIO(b)).convert("RGB").load() if b else None
        return self.tiles[key]

    def height(self, lon: float, lat: float) -> float:
        for kind, z in (("dem5a_png", 15), ("dem_png", 14)):
            n = 2 ** z
            fx = (lon + 180) / 360 * n
            fy = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
            px = self._tile(kind, z, int(fx), int(fy))
            if px is None:
                continue
            r, g, b = px[min(255, int((fx % 1) * 256)), min(255, int((fy % 1) * 256))]  # type: ignore[index]
            v = r * 65536 + g * 256 + b
            if v != 8388608:
                return round((v - 16777216 if v > 8388608 else v) * 0.01, 1)
        return 0.0


def _tile_buildings(xy: tuple[int, int]) -> list[tuple[int, list[tuple[float, float]]]]:
    x, y = xy
    b = get(f"{GSI}optimal_bvmap-v1/{Z}/{x}/{y}.pbf")
    if not b:
        return []
    extent, polys = mvt.polygons(b, "BldA")
    return [(int(a.get("vt_code", 3101)), [mvt.tile_to_lonlat(Z, x, y, px, py, extent) for px, py in ring])
            for a, ring in polys]


def download_buildings(bbox=BBOX) -> dict:
    """Every GSI building outline in `bbox`, each as [vt_code, ground height m, lon0, lat0, lon1, lat1, ...]."""
    x0, y1 = mvt.lonlat_to_tile(bbox[0], bbox[1], Z)
    x1, y0 = mvt.lonlat_to_tile(bbox[2], bbox[3], Z)
    tiles = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    with ThreadPoolExecutor(6) as ex:
        feats = [f for chunk in ex.map(_tile_buildings, tiles) for f in chunk]
    dem, rows = Dem(), []
    for code, pts in feats:
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        rows.append([code, dem.height(cx, cy), *[round(c, 6) for p in pts[:-1] for c in p]])
    return {"bbox": list(bbox), "source": "GSI optimal_bvmap-v1 BldA z16; ground height from GSI DEM (dem5a / dem)",
            "downloaded": time.strftime("%Y-%m-%d"), "b": rows}


def near_network(plans: dict, rows: list[list], radius_m: float) -> list[list]:
    """Buildings whose first corner lies within `radius_m` of a pipe vertex, a connected site or a data center.
    Batched Cesium polygons for every building in the box stall slower laptops."""
    pts = {(d["lon"], d["lat"]) for d in plans["dcs"]}
    for p in plans["plans"].values():
        pts |= {tuple(c) for pipe in p["pipes"] for c in pipe["path"]}
        pts |= {(s["lon"], s["lat"]) for s in p["sites"] if s["dc"]}
    cell = radius_m / 111320
    kx = math.cos(math.radians(43.17))
    grid: dict[tuple[int, int], list] = {}
    for x, y in pts:
        grid.setdefault((int(x * kx / cell), int(y / cell)), []).append((x, y))

    def near(lon: float, lat: float) -> bool:
        gx, gy = int(lon * kx / cell), int(lat / cell)
        return any(((lon - x) * kx) ** 2 + (lat - y) ** 2 < cell * cell
                   for dx in (-1, 0, 1) for dy in (-1, 0, 1) for x, y in grid.get((gx + dx, gy + dy), ()))

    return [r for r in rows if near(r[2], r[3])]


def script_safe(json_text: str) -> str:
    """JSON text that can sit inside <script>: every "<" becomes \\u003c, so a name containing </script> or <!--
    cannot close the tag or inject markup. In JSON "<" only occurs inside strings, where the escape means the same."""
    return json_text.replace("<", "\\u003c")


def build_page(plans_text: str, buildings: dict, template: str) -> str:
    for marker in ("__PLANS__", "__BLD__"):
        if template.count(marker) != 1:
            raise ValueError(f"template must contain {marker} exactly once")
    bld = script_safe(json.dumps(buildings, separators=(",", ":")))
    return template.replace("__PLANS__", script_safe(plans_text)).replace("__BLD__", bld)


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--radius", type=float, default=800, help="keep buildings within this many metres of the network")
    ap.add_argument("--refresh", action="store_true", help="download the GSI buildings again")
    args = ap.parse_args()
    if not PLANS.exists():
        sys.exit(f"{PLANS.relative_to(ROOT)} is missing: run `uv run python scripts/export_heat_network_v2.py` first")
    plans_text = PLANS.read_text(encoding="utf-8")
    if args.refresh or not CACHE.exists():
        print("downloading GSI buildings and ground heights ...", file=sys.stderr)
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = download_buildings()
        except DownloadError as e:
            sys.exit(f"download failed, nothing cached (run again later): {e}")
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        tmp.replace(CACHE)                                   # only a complete download becomes the cache
    cached = json.loads(CACHE.read_text(encoding="utf-8"))
    rows = near_network(json.loads(plans_text), cached["b"], args.radius)
    page = build_page(plans_text, {"bbox": cached["bbox"], "radius_m": args.radius, "b": rows},
                      TEMPLATE.read_text(encoding="utf-8"))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(page, encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: {len(rows)} of {len(cached['b'])} buildings, {len(page) / 1e6:.1f} MB\n"
          f"open it with: uv run python -m http.server -d out/map 8000  ->  http://localhost:8000/")


if __name__ == "__main__":
    main()

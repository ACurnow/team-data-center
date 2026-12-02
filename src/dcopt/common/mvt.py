"""Minimal Mapbox Vector Tile reader: polygon outlines and their attributes, nothing else.

Enough for GSI's building layer (BldA in optimal_bvmap-v1) without adding a dependency. Coordinates stay in
tile units with y pointing down (the tile's own frame); `tile_to_lonlat` turns them into degrees.
Spec: https://github.com/mapbox/vector-tile-spec/tree/master/2.1
"""
from __future__ import annotations

import itertools
import math
import struct
from collections.abc import Iterator
from typing import Any

POLYGON = 3


def _varint(b: bytes, i: int) -> tuple[int, int]:
    out = shift = 0
    while True:
        c = b[i]
        i += 1
        out |= (c & 0x7F) << shift
        if c < 0x80:
            return out, i
        shift += 7


def _fields(b: bytes) -> Iterator[tuple[int, int, Any]]:
    """Yield (field number, wire type, value) for one protobuf message; length-delimited values are bytes."""
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        yield f, wt, v


def _packed(b: bytes) -> list[int]:
    out, i = [], 0
    while i < len(b):
        v, i = _varint(b, i)
        out.append(v)
    return out


def _zigzag(n: int) -> int:
    return (n >> 1) ^ -(n & 1)


def _value(b: bytes):
    for f, _, v in _fields(b):
        if f == 1:
            return v.decode("utf-8")
        if f == 2:
            return struct.unpack("<f", v)[0]
        if f == 3:
            return struct.unpack("<d", v)[0]
        if f in (4, 5):
            return v
        if f == 6:
            return _zigzag(v)
        if f == 7:
            return bool(v)
    return None


def _rings(cmds: list[int]) -> list[list[tuple[int, int]]]:
    rings, ring, x, y, i = [], [], 0, 0, 0
    while i < len(cmds):
        cid, count = cmds[i] & 7, cmds[i] >> 3
        i += 1
        if cid in (1, 2):                                    # MoveTo / LineTo
            for _ in range(count):
                x += _zigzag(cmds[i])
                y += _zigzag(cmds[i + 1])
                i += 2
                if cid == 1 and ring:
                    rings.append(ring)
                    ring = []
                ring.append((x, y))
        elif cid == 7 and ring:                              # ClosePath
            ring.append(ring[0])
            rings.append(ring)
            ring = []
    if ring:
        rings.append(ring)
    return rings


def _area(ring: list[tuple[int, int]]) -> float:
    return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in itertools.pairwise(ring)) / 2


def polygons(tile: bytes, layer: str) -> tuple[int, list[tuple[dict, list[tuple[int, int]]]]]:
    """(extent, [(attributes, outer ring), ...]) for every polygon in `layer`. Holes are dropped.

    In tile coordinates (y down) an outer ring has a positive surveyor's-formula area (spec 4.3.4.4)."""
    for f, _, lb in _fields(tile):
        if f != 3:
            continue
        name, extent = None, 4096
        keys: list[str] = []
        values: list[Any] = []
        feats: list[bytes] = []
        for lf, _, v in _fields(lb):
            if lf == 1:
                name = v.decode("utf-8")
            elif lf == 2:
                feats.append(v)
            elif lf == 3:
                keys.append(v.decode("utf-8"))
            elif lf == 4:
                values.append(_value(v))
            elif lf == 5:
                extent = v
        if name != layer:
            continue
        out = []
        for fb in feats:
            tags, gtype, geom = [], 0, []
            for ff, _, v in _fields(fb):
                if ff == 2:
                    tags = _packed(v)
                elif ff == 3:
                    gtype = v
                elif ff == 4:
                    geom = _packed(v)
            if gtype != POLYGON:
                continue
            attrs = {keys[tags[k]]: values[tags[k + 1]] for k in range(0, len(tags) - 1, 2)}
            out.extend((attrs, r) for r in _rings(geom) if len(r) >= 4 and _area(r) > 0)
        return extent, out
    return 4096, []


def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def tile_to_lonlat(z: int, x: int, y: int, px: float, py: float, extent: int = 4096) -> tuple[float, float]:
    """A point in tile units (y down) to (lon, lat) in degrees, Web Mercator."""
    n = 2 ** z
    fx, fy = (x + px / extent) / n, (y + py / extent) / n
    return fx * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * fy))))

"""Coordinate frames of SPADRA geometry, in one place: world (metres), element-local, sketch/work-plane, drawing (project units) and viewer (pixels).

Everything here is a pure function of numbers, so a reference picked in a viewer, a point typed on a sketch and a vertex stored in an element's local frame can be
converted to each other without any module re-deriving a matrix its own way. Conventions (the same as ``common/transforms``):

* a transform is a row-major 16-tuple with the translation in entries 3, 7, 11; ``p_world = M · p_local``;
* world coordinates are metres, +z up; drawing coordinates are project units (``MM_PER``); viewer coordinates are pixels with the origin top-left and y down;
* a *mirrored* element (negative determinant) is allowed: points and normals convert correctly, and :func:`outward` says whether a stored winding still faces outward.

A sketch plane (:class:`Frame`) is an orthonormal right-handed origin/u/v/normal. Its 2D coordinates are in metres in the plane; ``to_units`` converts to drawing units.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from src.utils.spatial_formats.common import transforms as T
from .utils.spadra_helpers import MM_PER

Vec = tuple[float, float, float]


class CoordError(ValueError):
    """An impossible conversion (a singular transform, a degenerate frame, a pixel outside a viewport that was required)."""


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _unit(a: Sequence[float]) -> Vec:
    n = math.sqrt(_dot(a, a))
    if not math.isfinite(n) or n < 1e-12:
        raise CoordError("a zero-length vector has no direction")
    return (a[0] / n, a[1] / n, a[2] / n)


# ----------------------------------------------------------------------------------------------------------------------- world <-> local
def to_world(m: Sequence[float], p: Sequence[float]) -> Vec:
    return T.transform_point(m, p)


def to_local(m: Sequence[float], p: Sequence[float]) -> Vec:
    try:
        return T.transform_point(T.invert_transform(m), p)
    except Exception as exc:                                              # noqa: BLE001 - the transforms module raises its own error types
        raise CoordError(f"the transform cannot be inverted: {exc}") from exc


def normal_to_world(m: Sequence[float], n: Sequence[float]) -> Vec:
    return T.transform_normal(m, n)


def normal_to_local(m: Sequence[float], n: Sequence[float]) -> Vec:
    return T.transform_normal(T.invert_transform(m), n)


def outward(m: Sequence[float]) -> bool:
    """True when triangles keep their outward winding under ``m``. A mirror (negative determinant) turns every triangle inside out, which readers of ``m`` must undo."""
    return T.determinant(m) > 0.0


def convert_point(src: Sequence[float], dst: Sequence[float], p: Sequence[float]) -> Vec:
    """A point given in the frame of ``src`` (local→world matrix) expressed in the frame of ``dst``: element A's local coordinates to element B's."""
    return to_local(dst, to_world(src, p))


# ----------------------------------------------------------------------------------------------------------------------- units
def unit_scale(unit: str) -> float:
    """Metres per drawing unit."""
    if unit not in MM_PER:
        raise CoordError(f"unknown unit {unit!r}")
    return MM_PER[unit] / 1000.0


def to_units(metres: float, unit: str) -> float:
    return metres / unit_scale(unit)


def from_units(value: float, unit: str) -> float:
    return value * unit_scale(unit)


# ----------------------------------------------------------------------------------------------------------------------- sketch plane
@dataclass(frozen=True)
class Frame:
    """An orthonormal right-handed work plane: ``u × v = normal``. 2D sketch point (x, y) ↔ world ``origin + x·u + y·v``."""
    origin: Vec
    u: Vec
    v: Vec
    normal: Vec

    @staticmethod
    def from_normal(origin: Sequence[float], normal: Sequence[float], up: Sequence[float] = (0.0, 0.0, 1.0)) -> "Frame":
        """The plane through ``origin`` with this normal. ``u`` is the horizontal direction in the plane (so a vertical wall face has u along the wall and v = up);
        for a horizontal plane ``u`` is world +x. The choice depends only on the normal, so the same face always gets the same axes."""
        n = _unit(normal)
        u = _unit(_cross(up, n)) if abs(_dot(n, _unit(up))) < 1.0 - 1e-9 else (1.0, 0.0, 0.0)
        v = _cross(n, u)
        return Frame((float(origin[0]), float(origin[1]), float(origin[2])), u, v, n)

    @staticmethod
    def from_face(face: Mapping[str, Any]) -> "Frame":
        """The sketch plane of a face reference as ``georef.require_face`` returns it (origin and normal in world coordinates)."""
        return Frame.from_normal(face["origin"], face["normal"])

    def to_world(self, xy: Sequence[float]) -> Vec:
        return (self.origin[0] + xy[0] * self.u[0] + xy[1] * self.v[0], self.origin[1] + xy[0] * self.u[1] + xy[1] * self.v[1],
                self.origin[2] + xy[0] * self.u[2] + xy[1] * self.v[2])

    def to_sketch(self, p: Sequence[float], *, tolerance: float | None = 1e-6) -> tuple[float, float]:
        d = _sub(p, self.origin)
        if tolerance is not None and abs(_dot(d, self.normal)) > tolerance:
            raise CoordError(f"the point is {abs(_dot(d, self.normal)):.6g} m off the sketch plane")
        return (_dot(d, self.u), _dot(d, self.v))

    def project(self, p: Sequence[float]) -> tuple[float, float]:
        """Orthogonal projection of any world point onto the plane (no tolerance check)."""
        return self.to_sketch(p, tolerance=None)

    def as_transform(self) -> tuple[float, ...]:
        """The local→world matrix of the sketch (its x, y, z are u, v, normal)."""
        return (self.u[0], self.v[0], self.normal[0], self.origin[0], self.u[1], self.v[1], self.normal[1], self.origin[1],
                self.u[2], self.v[2], self.normal[2], self.origin[2], 0.0, 0.0, 0.0, 1.0)

    def ray_hit(self, origin: Sequence[float], direction: Sequence[float]) -> Vec | None:
        """Where a world ray meets the plane (None when parallel or behind the origin): lets a viewer place a sketch point by clicking."""
        d = _dot(direction, self.normal)
        if abs(d) < 1e-12:
            return None
        t = _dot(_sub(self.origin, origin), self.normal) / d
        if t < 0.0:
            return None
        return (origin[0] + direction[0] * t, origin[1] + direction[1] * t, origin[2] + direction[2] * t)


# ----------------------------------------------------------------------------------------------------------------------- viewer
@dataclass(frozen=True)
class Camera:
    """A viewer camera: perspective (``fov`` = vertical field of view in radians) or orthographic (``height`` = world height of the view in metres)."""
    eye: Vec
    target: Vec
    up: Vec = (0.0, 0.0, 1.0)
    fov: float = math.radians(50.0)
    height: float | None = None
    width_px: int = 1000
    height_px: int = 1000

    def basis(self) -> tuple[Vec, Vec, Vec]:
        forward = _unit(_sub(self.target, self.eye))
        right = _unit(_cross(forward, self.up))
        true_up = _cross(right, forward)
        return right, true_up, forward

    def ray(self, px: float, py: float) -> tuple[Vec, Vec]:
        """The world ray (origin, unit direction) under pixel (px, py); the origin is the top-left corner, y grows downward."""
        if self.width_px <= 0 or self.height_px <= 0:
            raise CoordError("the viewport has no size")
        right, up, forward = self.basis()
        aspect = self.width_px / self.height_px
        nx = (2.0 * px / self.width_px) - 1.0
        ny = 1.0 - (2.0 * py / self.height_px)
        if self.height is not None:                                       # orthographic: parallel rays, origin on the view plane
            half_h = self.height / 2.0
            o = tuple(self.eye[i] + right[i] * nx * half_h * aspect + up[i] * ny * half_h for i in range(3))
            return o, forward                                             # type: ignore[return-value]
        half_h = math.tan(self.fov / 2.0)
        d = tuple(forward[i] + right[i] * nx * half_h * aspect + up[i] * ny * half_h for i in range(3))
        return self.eye, _unit(d)

    def project(self, p: Sequence[float]) -> tuple[float, float, float]:
        """World point → (px, py, depth). Depth is the distance along the view direction (negative = behind the eye)."""
        right, up, forward = self.basis()
        d = _sub(p, self.eye)
        x, y, z = _dot(d, right), _dot(d, up), _dot(d, forward)
        aspect = self.width_px / self.height_px
        if self.height is not None:
            half_h = self.height / 2.0
            nx, ny = x / (half_h * aspect), y / half_h
        else:
            if z <= 1e-12:
                return (math.nan, math.nan, z)
            half_h = math.tan(self.fov / 2.0) * z
            nx, ny = x / (half_h * aspect), y / half_h
        return ((nx + 1.0) * 0.5 * self.width_px, (1.0 - ny) * 0.5 * self.height_px, z)


def camera_from_dict(d: Mapping[str, Any]) -> Camera:
    """A camera from plain JSON (what a viewer sends): ``eye``, ``target``, optional ``up``, ``fov_deg``, ``ortho_height``, ``width``, ``height``."""
    def vec(key: str, default: Sequence[float] | None = None) -> Vec:
        v = d.get(key, default)
        if not isinstance(v, (list, tuple)) or len(v) != 3 or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in v):
            raise CoordError(f"camera.{key} must be three finite numbers")
        return (float(v[0]), float(v[1]), float(v[2]))
    fov = float(d.get("fov_deg", 50.0))
    if not (1.0 <= fov <= 170.0):
        raise CoordError("fov_deg must be between 1 and 170")
    ortho = d.get("ortho_height")
    if ortho is not None and not (isinstance(ortho, (int, float)) and ortho > 0 and math.isfinite(ortho)):
        raise CoordError("ortho_height must be a positive number")
    w, h = int(d.get("width", 1000)), int(d.get("height", 1000))
    if w <= 0 or h <= 0:
        raise CoordError("the viewport size must be positive")
    eye, target = vec("eye"), vec("target")
    if _dot(_sub(target, eye), _sub(target, eye)) < 1e-18:
        raise CoordError("the eye and the target are the same point")
    cam = Camera(eye, target, vec("up", (0.0, 0.0, 1.0)), math.radians(fov), float(ortho) if ortho is not None else None, w, h)
    cam.basis()                                                           # raises if the up vector is parallel to the view direction
    return cam

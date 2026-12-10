"""Draw the robot's map on the owner's own floor plan picture.

The owner supplies a picture of the floor (any PNG or JPEG Home Assistant may read) and three reference
points, each a spot in metres on the robot's map and the same spot in pixels on the picture. Those fix an
affine transform (shift, rotation, scale, and a mirror if the picture has one), so the cleaned area, the
path, the robot and its dock land where they are in the home. Nothing else of the robot's own map is drawn:
the picture is the map.

Points are written ``x,y=u,v``, one per line or separated by semicolons.
"""
from __future__ import annotations

import io
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

from sharklocal.models import MapGrid, MapPose, VacuumMap

from .map_render import _target

CLEANED = (38, 166, 186)
CLEANED_ALPHA = 105  # of 255
PATH = (255, 255, 255, 255)
TARGET = (0x77, 0x00, 0xFF)
DOCK = (55, 59, 66, 255)
ROBOT_RING = (45, 49, 56, 255)
ROBOT_METRES = 0.34  # a Shark lidar robot's diameter (typical)
DOCK_METRES = 0.32
PATH_METRES = 0.025
SUPERSAMPLE = 2
# Share of the explored floor that has to land on the picture for the map to count as lined up with it
COVERAGE = 0.85

# Cell value -> mask value for cleaned cells (MapGrid.CLEANED is 0x00)
_CLEANED_TABLE = bytes(255 if value == MapGrid.CLEANED else 0 for value in range(256))
_NUMBER = r"\s*(-?\d+(?:\.\d+)?)\s*"
_POINT = re.compile(rf"^{_NUMBER},{_NUMBER}={_NUMBER},{_NUMBER}$")

Pair = tuple[tuple[float, float], tuple[float, float]]


@dataclass(frozen=True)
class Affine:
    """``(x, y) -> (a*x + b*y + c, d*x + e*y + f)``."""

    a: float
    b: float
    c: float
    d: float
    e: float
    f: float

    @classmethod
    def from_points(cls, pairs: Sequence[Pair]) -> Affine:
        """The transform taking each map point to its picture point (Cramer's rule)."""
        if len(pairs) != 3:
            raise ValueError("three reference points are needed")
        (x1, y1), (x2, y2), (x3, y3) = (p[0] for p in pairs)
        det = x1 * (y2 - y3) - y1 * (x2 - x3) + (x2 * y3 - x3 * y2)
        if abs(det) < 1e-9:
            raise ValueError("the three map points lie on one line")

        def solve(r1: float, r2: float, r3: float) -> tuple[float, float, float]:
            a = (r1 * (y2 - y3) - y1 * (r2 - r3) + (r2 * y3 - r3 * y2)) / det
            b = (x1 * (r2 - r3) - r1 * (x2 - x3) + (x2 * r3 - x3 * r2)) / det
            c = (x1 * (y2 * r3 - y3 * r2) - y1 * (x2 * r3 - x3 * r2) + r1 * (x2 * y3 - x3 * y2)) / det
            return a, b, c

        (u1, v1), (u2, v2), (u3, v3) = (p[1] for p in pairs)
        affine = cls(*solve(u1, u2, u3), *solve(v1, v2, v3))
        if abs(affine.det) < 1e-9:
            raise ValueError("the three picture points lie on one line")
        return affine

    def __call__(self, x: float, y: float) -> tuple[float, float]:
        return self.a * x + self.b * y + self.c, self.d * x + self.e * y + self.f

    @property
    def det(self) -> float:
        return self.a * self.e - self.b * self.d

    @property
    def scale(self) -> float:
        """Pixels per metre (the geometric mean, should the axes differ)."""
        return math.sqrt(abs(self.det))

    def scaled(self, k: float) -> Affine:
        return Affine(*(k * v for v in (self.a, self.b, self.c, self.d, self.e, self.f)))

    def after(self, other: Affine) -> Affine:
        """``self(other(p))``."""
        return Affine(
            self.a * other.a + self.b * other.d,
            self.a * other.b + self.b * other.e,
            self.a * other.c + self.b * other.f + self.c,
            self.d * other.a + self.e * other.d,
            self.d * other.b + self.e * other.e,
            self.d * other.c + self.e * other.f + self.f,
        )

    def inverse(self) -> Affine:
        det = self.det
        a, b, d, e = self.e / det, -self.b / det, -self.d / det, self.a / det
        return Affine(a, b, -(a * self.c + b * self.f), d, e, -(d * self.c + e * self.f))

    def direction(self, heading: float) -> tuple[float, float]:
        """A map heading (radians, anticlockwise from +x) as a unit vector on the picture."""
        dx, dy = math.cos(heading), math.sin(heading)
        u, v = self.a * dx + self.b * dy, self.d * dx + self.e * dy
        n = math.hypot(u, v) or 1.0
        return u / n, v / n


def parse_points(text: str) -> list[Pair]:
    """``x,y=u,v`` three times (lines or semicolons) -> map/picture pairs, checked not to lie on a line."""
    parts = [part for part in re.split(r"[;\n]", text or "") if part.strip()]
    if len(parts) != 3:
        raise ValueError("three reference points are needed")
    pairs: list[Pair] = []
    for part in parts:
        if (match := _POINT.match(part)) is None:
            raise ValueError(f"not x,y=u,v: {part.strip()!r}")
        x, y, u, v = (float(value) for value in match.groups())
        pairs.append(((x, y), (u, v)))
    Affine.from_points(pairs)
    return pairs


class FloorPlan:
    """A floor plan picture and where the robot's map sits on it."""

    def __init__(self, image: Image.Image, pairs: Sequence[Pair]) -> None:
        self.image = image.convert("RGBA")
        self.pairs = list(pairs)
        self.to_px = Affine.from_points(self.pairs)

    @classmethod
    def load(cls, path: str, points: str) -> FloorPlan:
        """Read the picture (blocking: run in an executor) and parse the points."""
        pairs = parse_points(points)
        with Image.open(path) as image:
            image.load()
            return cls(image.copy(), pairs)

    def calibration_points(self) -> list[dict[str, dict[str, float]]]:
        """The reference points, in the shape vacuum map cards read."""
        return [
            {"vacuum": {"x": x, "y": y}, "map": {"x": u, "y": v}}
            for (x, y), (u, v) in self.pairs
        ]

    def covers(self, vacuum_map: VacuumMap) -> bool:
        """Whether the map's explored floor lands on the picture.

        A robot that has not found its position (started away from the dock, say) maps in a frame of its own;
        drawn here, that floor would fall mostly off the plan.
        """
        grid = vacuum_map.grid
        width, height = self.image.size
        inside = total = 0
        for index in range(0, len(grid.cells), 3):
            if not grid.is_floor(grid.cells[index]):
                continue
            row, col = divmod(index, grid.width)
            u, v = self.to_px(grid.origin.x + (col + 0.5) * grid.resolution, grid.origin.y + (row + 0.5) * grid.resolution)
            total += 1
            inside += 0 <= u < width and 0 <= v < height
        return total > 0 and inside / total >= COVERAGE

    def render(
        self,
        vacuum_map: VacuumMap | None,
        *,
        rooms_from: VacuumMap | None = None,
        target: Any = None,
        robot: MapPose | None = None,
        dock: MapPose | None = None,
        lined_up: bool = True,
    ) -> bytes:
        """The plan with what the robot has cleaned and where it is; PNG bytes.

        ``lined_up`` False (the robot does not know where it is) leaves the path off and shows only the dock.
        """
        width, height = self.image.size
        ss = SUPERSAMPLE
        size = (width * ss, height * ss)
        to_px = self.to_px.scaled(ss)
        scale = to_px.scale
        over = Image.new("RGBA", size, (0, 0, 0, 0))

        if vacuum_map is not None and lined_up:
            over = Image.alpha_composite(over, self._targets(size, to_px, rooms_from or vacuum_map, target))
            over = Image.alpha_composite(over, self._cleaned(size, to_px, vacuum_map.grid))
            if len(vacuum_map.path) >= 2:
                ImageDraw.Draw(over).line(
                    [to_px(p.x, p.y) for p in vacuum_map.path],
                    fill=PATH,
                    width=max(1, round(PATH_METRES * scale)),
                    joint="curve",
                )
        if dock is not None:
            over = Image.alpha_composite(over, self._dock(size, to_px, dock))
        if robot is not None and (lined_up or robot == dock):
            over = Image.alpha_composite(over, self._robot(size, to_px, robot))

        out = Image.alpha_composite(self.image, over.resize((width, height), Image.Resampling.LANCZOS))
        buffer = io.BytesIO()
        out.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()

    # -- layers -------------------------------------------------------------------------------------

    @staticmethod
    def _cleaned(size: tuple[int, int], to_px: Affine, grid: MapGrid) -> Image.Image:
        """Cleaned cells, carried onto the picture by the transform itself (any rotation or scale)."""
        mask = Image.frombytes("L", (grid.width, grid.height), grid.cells.translate(_CLEANED_TABLE))
        # Grid pixel (i, j) has its corner at map (origin + i*res, origin + j*res).
        cell_to_px = to_px.after(Affine(grid.resolution, 0, grid.origin.x, 0, grid.resolution, grid.origin.y))
        inv = cell_to_px.inverse()
        mask = mask.transform(size, Image.Transform.AFFINE, (inv.a, inv.b, inv.c, inv.d, inv.e, inv.f),
                              resample=Image.Resampling.BILINEAR)
        mask = mask.filter(ImageFilter.GaussianBlur(max(0.5, 0.4 * grid.resolution * to_px.scale)))
        layer = Image.new("RGBA", size, CLEANED + (0,))
        layer.putalpha(mask.point(lambda value: value * CLEANED_ALPHA // 255))
        return layer

    @staticmethod
    def _targets(size: tuple[int, int], to_px: Affine, source: VacuumMap, target: Any) -> Image.Image:
        """The rooms or the spot zone a job was sent to clean, in the app's purple."""
        layer = Image.new("RGBA", size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        rooms, zone = _target(source, target)
        polygons = [room.polygon for room in source.named_rooms if room.name in rooms]
        if len(zone) >= 3:
            polygons.append(list(zone))
        for polygon in polygons:
            if len(polygon) >= 3:
                points = [to_px(p.x, p.y) for p in polygon]
                draw.polygon(points, fill=TARGET + (40,))
                draw.line(points + points[:1], fill=TARGET + (200,), width=max(1, round(0.02 * to_px.scale)))
        return layer

    @staticmethod
    def _dock(size: tuple[int, int], to_px: Affine, dock: MapPose) -> Image.Image:
        layer = Image.new("RGBA", size, (0, 0, 0, 0))
        du, dv = to_px.direction(dock.heading)
        cx, cy = to_px(dock.x, dock.y)
        back = 0.2 * to_px.scale
        x, y, r = cx - du * back, cy - dv * back, DOCK_METRES / 2 * to_px.scale
        ImageDraw.Draw(layer).rounded_rectangle([x - r, y - r, x + r, y + r], radius=r / 3, fill=DOCK)
        return layer

    @staticmethod
    def _robot(size: tuple[int, int], to_px: Affine, pose: MapPose) -> Image.Image:
        cx, cy = to_px(pose.x, pose.y)
        r = ROBOT_METRES / 2 * to_px.scale
        shadow = Image.new("L", size, 0)
        ImageDraw.Draw(shadow).ellipse([cx - r + 0.1 * r, cy - r + 0.25 * r, cx + r + 0.1 * r, cy + r + 0.25 * r], fill=110)
        layer = Image.new("RGBA", size, (40, 40, 40, 0))
        layer.putalpha(shadow.filter(ImageFilter.GaussianBlur(r * 0.35)))
        draw = ImageDraw.Draw(layer)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(252, 252, 252, 255), outline=ROBOT_RING,
                     width=max(1, round(r * 0.18)))
        inner = r * 0.38
        draw.ellipse([cx - inner, cy - inner, cx + inner, cy + inner], fill=ROBOT_RING)
        du, dv = to_px.direction(pose.heading)
        fx, fy, dot = cx + du * r * 0.72, cy + dv * r * 0.72, r * 0.16
        draw.ellipse([fx - dot, fy - dot, fx + dot, fy + dot], fill=CLEANED + (255,))
        return layer


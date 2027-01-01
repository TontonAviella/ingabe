"""What other fields leave of a drawn one (src/services/ground_area.py): whatever the lines, it can be stored."""

import math
import random

from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon, box

from src.services import ground_area


def _ring(rng: random.Random) -> Polygon:
    x, y, r = rng.uniform(-90, 90), rng.uniform(-90, 90), rng.uniform(15, 45)
    turns = sorted(rng.uniform(0, 2 * math.pi) for _ in range(rng.randint(4, 7)))
    # as far from zero as Rwanda's coordinates are in metres
    return Polygon([(3_282_000 + x + r * rng.uniform(.7, 1) * math.cos(t), -221_100 + y + r * rng.uniform(.7, 1) * math.sin(t)) for t in turns])


def test_any_field_drawn_beside_others_can_be_stored():
    """5 of 49,127 random fields ended in a server error and 35 were stored with a line that crosses itself (2027-01-01)."""
    rng = random.Random(1)
    for _ in range(150):
        kept: list[Polygon] = []
        for drawn in (_ring(rng) for _ in range(12)):
            if not drawn.is_valid:
                continue
            left = ground_area.beside(drawn, kept)
            assert all(piece.is_valid and ground_area.in_degrees(piece, -2.0).is_valid for piece in left)
            assert all(piece.difference(drawn.buffer(0.05)).area < 1 for piece in left)
            assert all(piece.intersection(other).area < 0.5 for piece in left for other in kept)
            kept += left[:1]


def test_lines_that_differ_by_hair_leave_one_field():
    left = ground_area.beside(box(0, 0, 50, 50), [Polygon([(-20, 0), (0.0004, 0), (0.3, 25), (-0.0003, 50), (-20, 50)])])
    assert len(left) == 1 and 2490 < left[0].area <= 2500


def test_pieces_finds_land_one_level_down():
    """A shape that had to be repaired can be a multipolygon beside a line; its land was lost."""
    small, large = box(0, 0, 1, 1), box(5, 5, 9, 9)
    assert ground_area.pieces(GeometryCollection([LineString([(0, 0), (9, 9)]), MultiPolygon([small, large])])) == [large, small]
    assert ground_area.pieces(LineString([(0, 0), (1, 1)])) == []

"""Local-X symmetry functions for add-ons and scripts."""

from operator import attrgetter
from typing import NamedTuple

from mathutils.kdtree import KDTree

__all__ = (
    "find_asymmetric_vertices",
    "has_asymmetric_coordinates",
    "find_mirror_pairs",
    "make_vertices_symmetric",
    "SymmetryResult",
)


CENTER_EPSILON = 1e-6
MATCH_DISTANCE = 1e-3
REPAIR_DISTANCE = 0.01


def _mirror_x(co):
    x, y, z = co
    return (-x, y, z)


_vertex_coordinate = attrgetter("co")


def _spatial_index(items, coordinate=_vertex_coordinate):
    tree = KDTree(len(items))
    for index, item in enumerate(items):
        tree.insert(coordinate(item), index)
    tree.balance()
    return tree


def _has_duplicate_positions(vertices):
    seen = set()
    for vertex in vertices:
        position = tuple(round(axis, 5) for axis in vertex.co)
        if position in seen:
            return True
        seen.add(position)
    return False


def find_asymmetric_vertices(vertices, *, match_distance=MATCH_DISTANCE, center_epsilon=CENTER_EPSILON):
    """Yield visible BMVerts that lack an opposite-side match in local X.

    Hidden vertices can serve as reference geometry. The input is a
    reiterable collection of BMVerts. Consume the result before editing
    geometry. Distances must be positive and are measured in local units.
    """
    yield from _find_asymmetric(
        vertices, _vertex_coordinate, attrgetter("hide"), match_distance, center_epsilon
    )


def has_asymmetric_coordinates(coordinates, *, match_distance=MATCH_DISTANCE, center_epsilon=CENTER_EPSILON):
    """Return whether any local XYZ position lacks a mirror across X.

    Coordinates may be an iterable of XYZ triples, including array rows.
    Centerline positions are skipped. Distances use a strict upper bound
    in local units, as in Find Asymmetric.
    """
    unmatched = _find_asymmetric(
        coordinates, _identity, None, match_distance, center_epsilon
    )
    return next(unmatched, None) is not None


def find_mirror_pairs(coordinates, *, match_distance=MATCH_DISTANCE, axis=0):
    """Return index pairs whose positions are mutual nearest mirrors on the given local axis.

    Each pair occurs once. Unmatched positions are omitted. Centerline
    positions can pair with themselves.
    """
    positions = [tuple(coordinate) for coordinate in coordinates]
    if not positions:
        return []
    tree = _spatial_index(positions, _identity)
    partners = []
    for position in positions:
        reflected = list(position)
        reflected[axis] *= -1
        _, index, distance = tree.find(reflected)
        partners.append(index if distance < match_distance else -1)
    return [(i, j) for i, j in enumerate(partners) if i <= j and partners[j] == i]


def _identity(coordinate):
    return coordinate


def _find_asymmetric(items, coordinate, hidden, match_distance, center_epsilon):
    negative, positive = [], []
    for item in items:
        x = float(coordinate(item)[0])
        if x <= 0:
            negative.append(item)
        if x >= 0:
            positive.append(item)

    # Reflection preserves distance. A successful query proves that both
    # endpoints have a match, including when several vertices overlap.
    matched = bytearray(len(negative))
    negative_tree = None
    for item in positive:
        if hidden is not None and hidden(item):
            continue
        position = coordinate(item)
        if float(position[0]) < center_epsilon:
            continue
        if negative:
            if negative_tree is None:
                negative_tree = _spatial_index(negative, coordinate)
            _, index, distance = negative_tree.find(_mirror_x(position))
            if distance < match_distance:
                matched[index] = 1
                continue
        yield item

    positive_tree = None
    for index, item in enumerate(negative):
        if matched[index] or (hidden is not None and hidden(item)):
            continue
        position = coordinate(item)
        if float(position[0]) > -center_epsilon:
            continue
        if positive:
            if positive_tree is None:
                positive_tree = _spatial_index(positive, coordinate)
            if positive_tree.find(_mirror_x(position))[2] < match_distance:
                continue
        yield item


def _pair_selected(positive, negative, repair_distance):
    if not positive or not negative:
        return
    tree = _spatial_index(negative)
    used = set()
    for source in positive:
        reflected = _mirror_x(source.co)
        _, index, distance = tree.find(reflected)
        if distance > repair_distance:
            continue
        # Resolve coincident candidates by mesh order. Search the full repair
        # radius only when an earlier source already claimed the nearest point.
        radius = repair_distance if index in used else min(repair_distance, distance + 1e-7)
        candidates = ((d, i) for _, i, d in tree.find_range(reflected, radius + 1e-9)
                      if i not in used and d <= repair_distance)
        match = min(candidates, default=None)
        if match is not None:
            _, index = match
            used.add(index)
            yield source, negative[index]


class SymmetryResult(NamedTuple):
    """Conditions callers can use to report ambiguous or skipped matches."""

    skipped_centerline: bool
    uneven_selection: bool
    overlapping_selection: bool


def make_vertices_symmetric(bm, selected=None, *, center_epsilon=CENTER_EPSILON,
                            repair_distance=REPAIR_DISTANCE, unmatched=None):
    """Mirror visible selected BMVerts in place and return a SymmetryResult.

    Pass an iterable of distinct BMVerts from bm, or omit it to use the
    BMesh selection. Positive X is authoritative for pairs in the selection.
    Unpaired vertices may use an unselected opposite-side reference within
    repair_distance. Supply a list as unmatched to collect skipped vertices.
    The caller owns the BMesh and handles mesh updates and undo.
    """
    if selected is None:
        selected = (vertex for vertex in bm.verts if vertex.select)
    selected = [vertex for vertex in selected if not vertex.hide]
    positive = [vertex for vertex in selected if vertex.co.x > center_epsilon]
    negative = [vertex for vertex in selected if vertex.co.x < -center_epsilon]

    result = SymmetryResult(
        skipped_centerline=len(selected) != len(positive) + len(negative),
        uneven_selection=bool(positive and negative and len(positive) != len(negative)),
        overlapping_selection=_has_duplicate_positions(positive) or _has_duplicate_positions(negative),
    )

    remaining = set(selected)
    for source, target in _pair_selected(positive, negative, repair_distance):
        target.co = _mirror_x(source.co)
        remaining.difference_update((source, target))

    # A leftover selection can read an unselected reference, including hidden
    # geometry. Never use a moved target or another vertex on the same side.
    selected_set = set(selected)
    for side, sign in ((positive, 1), (negative, -1)):
        pending = [v for v in side if v in remaining]
        if not pending:
            continue
        references = [v for v in bm.verts if v not in selected_set
                      and sign * v.co.x < -center_epsilon]
        tree = _spatial_index(references) if references else None
        for vertex in pending:
            if tree is not None:
                coordinate, _, distance = tree.find(_mirror_x(vertex.co))
                if distance <= repair_distance:
                    vertex.co = _mirror_x(coordinate)
                    continue
            if unmatched is not None:
                unmatched.append(vertex)
    return result

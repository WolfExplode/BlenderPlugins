"""Local-X BMesh symmetry functions for add-ons and scripts."""

from collections import defaultdict
from typing import NamedTuple

from mathutils.kdtree import KDTree

__all__ = ("find_asymmetric_vertices", "make_vertices_symmetric", "SymmetryResult")


CENTER_EPSILON = 1e-6
MATCH_DISTANCE = 1e-3


def _mirror_x(co):
    return (-co.x, co.y, co.z)


def _spatial_index(vertices):
    tree = KDTree(len(vertices))
    for index, vertex in enumerate(vertices):
        tree.insert(vertex.co, index)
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
    negative, positive = [], []
    for vertex in vertices:
        x = vertex.co.x
        if x <= 0:
            negative.append(vertex)
        if x >= 0:
            positive.append(vertex)

    # Reflection preserves distance. A successful query proves that both
    # endpoints have a match, including when several vertices overlap.
    matched = bytearray(len(negative))
    negative_tree = None
    for vertex in positive:
        if vertex.hide or vertex.co.x < center_epsilon:
            continue
        if negative:
            if negative_tree is None:
                negative_tree = _spatial_index(negative)
            _, index, distance = negative_tree.find(_mirror_x(vertex.co))
            if distance < match_distance:
                matched[index] = 1
                continue
        yield vertex

    positive_tree = None
    for index, vertex in enumerate(negative):
        if matched[index] or vertex.hide or vertex.co.x > -center_epsilon:
            continue
        if positive:
            if positive_tree is None:
                positive_tree = _spatial_index(positive)
            if positive_tree.find(_mirror_x(vertex.co))[2] < match_distance:
                continue
        yield vertex


def _pair_selected(positive, negative):
    # A stack per position preserves mesh order for coincident candidates.
    available = defaultdict(list)
    for index in reversed(range(len(negative))):
        available[tuple(negative[index].co)].append(index)

    tree = None
    for vertex in positive:
        if not available:
            break
        reflected = _mirror_x(vertex.co)
        position = reflected
        if position not in available:
            # KDTree is immutable. Drop consumed positions when half the
            # index is stale, keeping rebuild costs geometric.
            if tree is None or 2 * len(available) <= len(positions):
                positions = list(available)
                tree = KDTree(len(positions))
                for index, co in enumerate(positions):
                    tree.insert(co, index)
                tree.balance()

            count = min(2, len(positions))
            while True:
                neighbors = tree.find_n(reflected, count)
                live = [(distance, available[co][-1], co)
                        for _, index, distance in neighbors
                        if (co := positions[index]) in available]
                if live:
                    nearest = min(item[0] for item in live)
                    # Include nearby float-distance ties before applying the
                    # original squared-distance and mesh-order tie breakers.
                    limit = nearest * (1 + 1e-6)
                    if count == len(positions) or neighbors[-1][2] > limit:
                        reference = vertex.co.copy()
                        reference.x = -reference.x
                        _, _, position = min(
                            ((negative[i].co - reference).length_squared, i, co)
                            for distance, i, co in live if distance <= limit
                        )
                        break
                count = min(count * 2, len(positions))

        bucket = available[position]
        target = bucket.pop()
        if not bucket:
            del available[position]
        negative[target].co = reflected
        yield target


class SymmetryResult(NamedTuple):
    """Conditions callers can use to report ambiguous or skipped matches."""

    skipped_centerline: bool
    uneven_selection: bool
    overlapping_selection: bool


def make_vertices_symmetric(bm, selected=None, *, center_epsilon=CENTER_EPSILON):
    """Mirror visible selected BMVerts in place and return a SymmetryResult.

    Pass an iterable of distinct BMVerts from bm, or omit it to use the
    BMesh selection. Positive X is authoritative for pairs in the selection.
    Unpaired vertices use the nearest geometry around their reflected
    positions. The caller owns the BMesh and handles mesh updates and undo.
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

    # Keep +X positions for pairs selected on both sides.
    if positive and negative:
        paired = set(_pair_selected(positive, negative))
        if len(positive) >= len(negative):
            unmatched = positive[len(paired):]
        else:
            unmatched = [v for i, v in enumerate(negative) if i not in paired]
    else:
        unmatched = positive or negative

    # Keep the original snapshot and self-exclusion for leftover vertices.
    if unmatched:
        vertices = list(bm.verts)
        tree = _spatial_index(vertices)
        for vertex in unmatched:
            for _co, index, _distance in tree.find_n(_mirror_x(vertex.co), 2):
                target = vertices[index]
                if target != vertex:
                    vertex.co = _mirror_x(target.co)
                    break

    return result

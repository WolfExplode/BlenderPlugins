"""Local-X symmetry functions for add-ons and scripts."""

from collections import deque
from itertools import chain
from operator import attrgetter
from typing import NamedTuple

import numpy as np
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


def position_array(coordinates):
    """Return XYZ positions as an (n, 3) array without losing precision."""
    if isinstance(coordinates, np.ndarray):
        positions = coordinates if coordinates.dtype.kind == "f" else coordinates.astype(np.float64)
    else:
        rows = coordinates if isinstance(coordinates, (list, tuple)) else list(coordinates)
        positions = np.fromiter(chain.from_iterable(rows), np.float64)
        if positions.size != 3 * len(rows):
            raise ValueError("Coordinates must be XYZ triples")
        positions = positions.reshape(-1, 3)
    if positions.ndim != 2 or positions.shape[1] != 3:
        raise ValueError("Coordinates must be XYZ triples")
    return positions


def _reflect(positions, axis=0):
    reflected = np.array(positions)
    reflected[:, axis] *= -1
    return reflected


def _spatial_index(positions, indices=None):
    tree = KDTree(len(positions))
    if indices is None:
        indices = range(len(positions))
    deque(map(tree.insert, positions.tolist(), indices), maxlen=0)
    tree.balance()
    return tree


def _hash_rows(columns):
    # Unsigned arithmetic wraps. Callers verify every hit, so a collision only
    # costs a slower lookup.
    a, b, c = columns
    return (a * np.uint64(0x9E3779B97F4A7C15) + b * np.uint64(0xC2B2AE3D27D4EB4F)
            + c * np.uint64(0x165667B19E3779F9))


def _hash_positions(positions):
    return _hash_rows(np.ascontiguousarray(positions).view(np.uint32).astype(np.uint64).T)


def find_exact_positions(references, queries):
    """Return (indices, unique) of references at exactly the queried positions.

    Positions compare in single precision, like Blender's coordinates. An index
    is -1 without a hit. unique is False where other references may coincide.
    """
    if not len(references) or not len(queries):
        return np.full(len(queries), -1, np.intp), np.zeros(len(queries), bool)
    # Adding zero turns -0.0 into 0.0, so equal positions have equal bits.
    references = np.asarray(references, np.float32) + np.float32(0)
    queries = np.asarray(queries, np.float32) + np.float32(0)
    hashes = _hash_positions(references)
    order = np.argsort(hashes)
    hashes = hashes[order]
    wanted = _hash_positions(queries)
    slots = np.minimum(np.searchsorted(hashes, wanted), len(hashes) - 1)
    indices = order[slots]
    found = (references[indices] == queries).all(axis=1)
    following = np.minimum(slots + 1, len(hashes) - 1)
    unique = found & ((following == slots) | (hashes[following] != wanted))
    return np.where(found, indices, -1), unique


def _near_queries(references, queries, distance):
    """Return indices of references that could lie within distance of a query.

    Marks the grid cells each query can reach in a hashed table. The result can
    include extra references but never omits one in range.
    """
    everything = np.arange(len(references))
    extent = max(np.abs(references).max(), np.abs(queries).max())
    # Leave room for single-precision rounding in the tree's distances.
    reach = distance + 1e-6 * float(extent)
    cell = 2.5 * reach
    if len(queries) * 4 > len(references) or not 0 < cell < np.inf or not extent / cell < 2 ** 40:
        return everything
    bits = max(16, len(references).bit_length() + 3)
    shift = np.uint64(64 - bits)

    def slots(columns):
        return _hash_rows([column.astype(np.uint64) for column in columns]) >> shift

    # Each query reaches at most two cells per axis.
    low = np.floor((queries - reach) / cell).astype(np.int64).T
    high = np.floor((queries + reach) / cell).astype(np.int64).T
    reachable = np.zeros(1 << bits, bool)
    for x in (low[0], high[0]):
        for y in (low[1], high[1]):
            for z in (low[2], high[2]):
                reachable[slots((x, y, z))] = True
    return np.flatnonzero(reachable[slots(np.floor(references / cell).astype(np.int64).T)])


def _has_duplicate_positions(vertices):
    seen = set()
    for vertex in vertices:
        position = tuple(round(axis, 5) for axis in vertex.co)
        if position in seen:
            return True
        seen.add(position)
    return False


def find_asymmetric_vertices(vertices, *, match_distance=MATCH_DISTANCE, center_epsilon=CENTER_EPSILON,
                             coordinate=_vertex_coordinate):
    """Yield visible BMVerts that lack an opposite-side match in local X.

    Hidden vertices can serve as reference geometry. The input is a
    reiterable collection of BMVerts. Consume the result before editing
    geometry. Pass a coordinate function to check alternate positions for the
    same vertices. Distances must be positive and are measured in local units.
    """
    vertices = list(vertices)
    positions = position_array(list(map(coordinate, vertices)))
    for index in find_asymmetric_indices(
            positions, hidden=lambda index: vertices[index].hide,
            match_distance=match_distance, center_epsilon=center_epsilon):
        yield vertices[index]


def has_asymmetric_coordinates(coordinates, *, match_distance=MATCH_DISTANCE, center_epsilon=CENTER_EPSILON):
    """Return whether any local XYZ position lacks a mirror across X.

    Coordinates may be an iterable of XYZ triples, including array rows.
    Centerline positions are skipped. Distances use a strict upper bound
    in local units, as in Find Asymmetric.
    """
    unmatched = find_asymmetric_indices(
        position_array(coordinates), match_distance=match_distance, center_epsilon=center_epsilon
    )
    return next(unmatched, None) is not None


def find_mirror_pairs(coordinates, *, match_distance=MATCH_DISTANCE, axis=0):
    """Return index pairs whose positions are mutual nearest mirrors on the given local axis.

    Each pair occurs once. Unmatched positions are omitted. Centerline
    positions can pair with themselves.
    """
    positions = position_array(coordinates)
    if not len(positions):
        return []
    indices = np.arange(len(positions))
    partners = MirrorPartners(positions, axis, match_distance)(indices)
    paired = (indices <= partners) & (partners[partners] == indices)
    return list(zip(indices[paired].tolist(), partners[paired].tolist()))


class MirrorPartners:
    """Look up the nearest mirror of positions by index, with -1 for no match.

    Exact mirrors resolve in bulk. The k-d tree is built only when a queried
    position has an inexact mirror, or coincident ones to choose between.
    """

    def __init__(self, positions, axis, match_distance):
        self.positions = positions
        self.reflected = _reflect(positions, axis)
        self.match_distance = match_distance
        self._tree = None
        exact, unique = find_exact_positions(positions, self.reflected)
        self.has_exact = (exact >= 0) & (match_distance > 0)
        self._known = self.has_exact & unique
        self._partners = np.where(self._known, exact, -1)

    @property
    def tree(self):
        if self._tree is None:
            self._tree = _spatial_index(self.positions)
        return self._tree

    def __call__(self, indices):
        pending = np.unique(indices[~self._known[indices]])
        if len(pending):
            limit = self.match_distance
            self._partners[pending] = [
                index if distance < limit else -1
                for _, index, distance in map(self.tree.find, self.reflected[pending].tolist())
            ]
            self._known[pending] = True
        return self._partners[indices]


def find_asymmetric_indices(positions, *, hidden=None, match_distance=MATCH_DISTANCE,
                            center_epsilon=CENTER_EPSILON):
    """Yield indices into an (n, 3) array that lack a mirror across local X.

    Pass hidden, a function of an index, to leave positions out of the result.
    They still serve as references. Positive X comes first.
    """
    if not len(positions):
        return
    # Compare in double precision. NumPy would round the limits to the array's type.
    x = positions[:, 0].astype(np.float64)
    reflected = _reflect(positions)
    pending = ~((x < center_epsilon) & (x > -center_epsilon))
    if match_distance > 0:
        pending &= find_exact_positions(positions, reflected)[0] < 0

    def side(mask):
        indices = np.flatnonzero(mask & pending).tolist()
        return indices if hidden is None else [index for index in indices if not hidden(index)]

    # Reflection preserves distance. A successful query proves that both
    # endpoints have a match, including when several vertices overlap.
    matched = set()
    for queries, reference_mask in (
            (side((x >= 0) & ~(x < center_epsilon)), x <= 0),
            (side((x <= 0) & ~(x > -center_epsilon)), x >= 0)):
        queries = [index for index in queries if index not in matched]
        if not queries:
            continue
        targets = reflected[queries]
        references = np.flatnonzero(reference_mask)
        if len(references):
            references = references[_near_queries(positions[references], targets, match_distance)]
        if not len(references):
            yield from queries
            continue
        find = _spatial_index(positions[references], references.tolist()).find
        for query, (_, index, distance) in zip(queries, map(find, targets.tolist())):
            if distance < match_distance:
                matched.add(index)
            else:
                yield query


def _pair_selected(positive, negative, repair_distance):
    if not positive or not negative:
        return
    reflected = _reflect(position_array([vertex.co for vertex in positive]))
    references = position_array([vertex.co for vertex in negative])
    exact, unique = find_exact_positions(references, reflected)
    exact[~unique] = -1
    tree = None
    used = set()
    for source, position, index in zip(positive, reflected.tolist(), exact.tolist()):
        if index < 0 or index in used:
            if tree is None:
                tree = _spatial_index(references)
            _, index, distance = tree.find(position)
            if distance > repair_distance:
                continue
            # Resolve coincident candidates by mesh order. Search the full repair
            # radius only when an earlier source already claimed the nearest point.
            radius = repair_distance if index in used else min(repair_distance, distance + 1e-7)
            candidates = ((d, i) for _, i, d in tree.find_range(position, radius + 1e-9)
                          if i not in used and d <= repair_distance)
            match = min(candidates, default=None)
            if match is None:
                continue
            index = match[1]
        used.add(index)
        yield source, negative[index]


class SymmetryResult(NamedTuple):
    """Conditions callers can use to report ambiguous or skipped matches."""

    skipped_centerline: bool
    uneven_selection: bool
    overlapping_selection: bool


def make_vertices_symmetric(bm, selected=None, *, center_epsilon=CENTER_EPSILON,
                            repair_distance=REPAIR_DISTANCE, unmatched=None, coordinates=None):
    """Mirror visible selected BMVerts in place and return a SymmetryResult.

    Pass an iterable of distinct BMVerts from bm, or omit it to use the
    BMesh selection. Positive X is authoritative for pairs in the selection.
    Unpaired vertices may use an unselected opposite-side reference within
    repair_distance. Supply a list as unmatched to collect skipped vertices.
    If you already have the current positions of bm.verts as an (n, 3) array,
    pass it as coordinates to skip reading them again.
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
    x = None
    for side, sign in ((positive, 1), (negative, -1)):
        pending = [v for v in side if v in remaining]
        if not pending:
            continue
        if x is None:
            # Selected vertices are never references, so the ones moved above
            # don't matter here.
            if coordinates is None:
                coordinates = position_array([v.co for v in bm.verts])
            bm.verts.index_update()
            x = coordinates[:, 0].astype(np.float64)
            x[[v.index for v in selected]] = 0
        references = coordinates[sign * x < -center_epsilon]
        tree = _spatial_index(references) if len(references) else None
        for vertex in pending:
            if tree is not None:
                coordinate, _, distance = tree.find(_mirror_x(vertex.co))
                if distance <= repair_distance:
                    vertex.co = _mirror_x(coordinate)
                    continue
            if unmatched is not None:
                unmatched.append(vertex)
    return result

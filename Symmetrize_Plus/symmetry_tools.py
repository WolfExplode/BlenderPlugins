"""Edit Mesh symmetry commands inspired by Sergey Sharybin's Amaranth tools."""

from collections import defaultdict
from itertools import chain

import bmesh
import bpy
from mathutils.kdtree import KDTree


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


def _find_unmatched(vertices):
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
        if vertex.hide or vertex.co.x < CENTER_EPSILON:
            continue
        if negative:
            if negative_tree is None:
                negative_tree = _spatial_index(negative)
            _, index, distance = negative_tree.find(_mirror_x(vertex.co))
            if distance < MATCH_DISTANCE:
                matched[index] = 1
                continue
        yield vertex

    positive_tree = None
    for index, vertex in enumerate(negative):
        if matched[index] or vertex.hide or vertex.co.x > -CENTER_EPSILON:
            continue
        if positive:
            if positive_tree is None:
                positive_tree = _spatial_index(positive)
            if positive_tree.find(_mirror_x(vertex.co))[2] < MATCH_DISTANCE:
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


class MESH_OT_symmetrize_plus_find_asymmetric(bpy.types.Operator):
    """Select vertices without a matching position across the mesh's local X axis"""

    bl_idname = "mesh.symmetrize_plus_find_asymmetric"
    bl_label = "Find Asymmetric"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def execute(self, context):
        mesh = context.active_object.data
        bm = bmesh.from_edit_mesh(mesh)
        vertices = list(bm.verts)
        if not vertices:
            return {'FINISHED'}

        if context.tool_settings.mesh_select_mode[:] != (True, False, False):
            bpy.ops.mesh.select_mode(type='VERT')

        # Replace the previous selection, including edges and faces.
        for element in chain(bm.faces, bm.edges, vertices):
            if element.select:
                element.select = False
        bm.select_history.clear()
        for vertex in _find_unmatched(vertices):
            vertex.select = True

        bm.select_flush_mode()
        bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        return {'FINISHED'}


class MESH_OT_symmetrize_plus_make_symmetric(bpy.types.Operator):
    """Move selected vertices to mirrored positions across the mesh's local X axis"""

    bl_idname = "mesh.symmetrize_plus_make_symmetric"
    bl_label = "Make Symmetric"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        bm = bmesh.from_edit_mesh(mesh)
        selected = [vertex for vertex in bm.verts if vertex.select and not vertex.hide]
        positive = [vertex for vertex in selected if vertex.co.x > CENTER_EPSILON]
        negative = [vertex for vertex in selected if vertex.co.x < -CENTER_EPSILON]

        if mesh.shape_keys and obj.active_shape_key != mesh.shape_keys.reference_key:
            self.report({'WARNING'}, "Editing the active shape key only")
        if len(selected) != len(positive) + len(negative):
            self.report({'INFO'}, "Skipped selected vertices on the centerline")
        if positive and negative and len(positive) != len(negative):
            self.report({'WARNING'}, "Uneven selection across X may produce ambiguous matches")
        if _has_duplicate_positions(positive) or _has_duplicate_positions(negative):
            self.report({'WARNING'}, "Overlapping selected vertices may produce ambiguous matches")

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

        bmesh.update_edit_mesh(mesh, destructive=False)
        return {'FINISHED'}


class VIEW3D_MT_symmetrize_plus_tools(bpy.types.Menu):
    bl_label = "Symmetrize Plus"

    def draw(self, context):
        self.layout.operator(MESH_OT_symmetrize_plus_find_asymmetric.bl_idname, icon='ALIGN_CENTER')
        self.layout.operator(MESH_OT_symmetrize_plus_make_symmetric.bl_idname, icon='ALIGN_JUSTIFY')


def draw_mesh_menu(self, context):
    self.layout.menu(VIEW3D_MT_symmetrize_plus_tools.__name__)


classes = (
    MESH_OT_symmetrize_plus_find_asymmetric,
    MESH_OT_symmetrize_plus_make_symmetric,
    VIEW3D_MT_symmetrize_plus_tools,
)

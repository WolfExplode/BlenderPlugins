# SPDX-FileCopyrightText: 2019-2022 Blender Foundation
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""
Symmetry Tools: Find Asymmetric + Make Symmetric (by Sergey Sharybin)

Our character wasn’t completely symmetric in some parts where it was
supposed to, this could be by moving vertices by mistake or just reasons.
To fix this in a fast way, Sergey coded this two super useful tools:

* Find Asymmetric:
Selects vertices that don’t have the same position on the opposite side.

* Make Symmetric:
Move selected vertices to match the position of those on the other side.

This tools may not apply on every single model out there, but I tried it
in many different characters and it worked. So probably better use it on
those models that were already symmetric at some point, modeled with a
mirror modifier or so.
Search (spacebar) for "Find Asymmetric", and "Make Symmetric""Settings".

> Developed during Caminandes Open Movie Project
"""

import bpy
from ..utils import ui_append, ui_remove
import bmesh
from mathutils import Vector
from mathutils.kdtree import KDTree


def _has_overlapping_verts(verts, precision=5):
    """True if two or more verts in the list share (nearly) the same position.

    Overlapping verts on the same side are ambiguous for the nearest-mirror
    matching used by Make Symmetric: several equally-close candidates mean
    the greedy pick is essentially arbitrary.
    """
    seen = set()
    for v in verts:
        key = (round(v.co.x, precision), round(v.co.y, precision), round(v.co.z, precision))
        if key in seen:
            return True
        seen.add(key)
    return False


class AMTH_MESH_OT_find_asymmetric(bpy.types.Operator):

    """
    Find asymmetric vertices
    """

    bl_idname = "mesh.find_asymmetric"
    bl_label = "Find Asymmetric"
    bl_options = {"UNDO", "REGISTER"}

    @classmethod
    def poll(cls, context):
        object = context.object
        if object:
            return object.mode == "EDIT" and object.type == "MESH"
        return False

    def execute(self, context):
        threshold = 1e-6

        object = context.object
        bm = bmesh.from_edit_mesh(object.data)

        # Deselect all the vertices
        for v in bm.verts:
            v.select = False

        for v1 in bm.verts:
            if abs(v1.co[0]) < threshold:
                continue

            mirror_found = False
            for v2 in bm.verts:
                if v1 == v2:
                    continue
                if v1.co[0] * v2.co[0] > 0.0:
                    continue

                mirror_coord = Vector(v2.co)
                mirror_coord[0] *= -1
                if (mirror_coord - v1.co).length_squared < threshold:
                    mirror_found = True
                    break
            if not mirror_found:
                v1.select = True

        bm.select_flush_mode()

        bmesh.update_edit_mesh(object.data)

        return {"FINISHED"}


class AMTH_MESH_OT_make_symmetric(bpy.types.Operator):

    """
    Make symmetric
    """

    bl_idname = "mesh.make_symmetric"
    bl_label = "Make Symmetric"
    bl_options = {"UNDO", "REGISTER"}

    @classmethod
    def poll(cls, context):
        object = context.object
        if object:
            return object.mode == "EDIT" and object.type == "MESH"
        return False

    def execute(self, context):
        threshold = 1e-6

        object = context.object

        shape_keys = object.data.shape_keys
        if shape_keys and object.active_shape_key != shape_keys.reference_key:
            self.report(
                {"WARNING"},
                "Make Symmetric: active shape key is not the Basis, "
                "editing it directly won't affect other shape keys",
            )

        bm = bmesh.from_edit_mesh(object.data)
        bm.verts.ensure_lookup_table()

        # .select is used as internal bookkeeping below to track which
        # vertices are still unmatched; restore the original selection
        # once the algorithm is done.
        originally_selected = {v.index for v in bm.verts if v.select}

        # Pre-filter candidates once instead of rescanning every vertex in
        # the mesh for every comparison below.
        positive = [v for v in bm.verts if v.select and v.co[0] > threshold]
        negative = [v for v in bm.verts if v.select and v.co[0] < -threshold]

        # Verts exactly on the midline have no opposite side to pair with,
        # so leave them selected but untouched instead of letting pass 2
        # force them onto an unrelated mirror.
        midline = {
            v.index for v in bm.verts
            if v.select and -threshold <= v.co[0] <= threshold
        }
        if midline:
            self.report(
                {"INFO"},
                f"Make Symmetric: skipped {len(midline)} vertex/vertices on "
                "the midline (no opposite side to pair with)",
            )

        # Only ambiguous when both sides have a selection to pair up; a
        # single-sided selection is the normal "fix this side" workflow and
        # is handled entirely by pass 2 below.
        if positive and negative and len(positive) != len(negative):
            self.report(
                {"WARNING"},
                "Make Symmetric: selection is uneven across the X axis "
                f"({len(positive)} vs {len(negative)}), "
                "some vertices may be paired with the wrong mirror",
            )

        if _has_overlapping_verts(positive) or _has_overlapping_verts(negative):
            self.report(
                {"WARNING"},
                "Make Symmetric: overlapping vertices detected on the same "
                "side of the X axis, matching may be ambiguous and produce "
                "incorrect results",
            )

        # Pass 1: positive side is the source of truth. For each positive
        # vertex, snap the closest negative-selected vertex onto its mirror.
        for v1 in positive:
            closest_vert = None
            closest_distance = -1
            for v2 in negative:
                if not v2.select:
                    continue

                mirror_coord = Vector(v2.co)
                mirror_coord[0] *= -1
                distance = (mirror_coord - v1.co).length_squared
                if closest_vert is None or distance < closest_distance:
                    closest_distance = distance
                    closest_vert = v2

            if closest_vert:
                closest_vert.select = False
                closest_vert.co = Vector(v1.co)
                closest_vert.co[0] *= -1
                v1.select = False

        # Pass 2: any vertex still selected (unmatched leftovers) snaps to
        # the closest existing mirror position anywhere in the mesh. Minimizing
        # dist(mirror(v2), v1) is equivalent to minimizing dist(v2, mirror(v1)),
        # since negating one axis is a distance-preserving reflection, so a
        # KD-tree query against the mirrored point replaces the O(n) scan.
        leftover = [v for v in bm.verts if v.select and v.index not in midline]
        if leftover:
            tree = KDTree(len(bm.verts))
            for v in bm.verts:
                tree.insert(v.co, v.index)
            tree.balance()

            for v1 in leftover:
                mirror_co = Vector(v1.co)
                mirror_co[0] *= -1
                for _co, index, _dist in tree.find_n(mirror_co, 2):
                    if index != v1.index:
                        target = bm.verts[index]
                        v1.select = False
                        v1.co = Vector(target.co)
                        v1.co[0] *= -1
                        break

        for v in bm.verts:
            v.select = v.index in originally_selected

        bm.select_flush_mode()
        bmesh.update_edit_mesh(object.data)

        return {"FINISHED"}


def ui_symmetry_tools(self, context):
    if bpy.context.mode == 'EDIT_MESH':
     self.layout.separator()
     self.layout.operator(
     AMTH_MESH_OT_find_asymmetric.bl_idname,
     icon="ALIGN_CENTER", text="Find Asymmetric")
     self.layout.operator(
     AMTH_MESH_OT_make_symmetric.bl_idname,
     icon="ALIGN_JUSTIFY", text="Make Symmetric")


def register():
    bpy.utils.register_class(AMTH_MESH_OT_find_asymmetric)
    bpy.utils.register_class(AMTH_MESH_OT_make_symmetric)
    ui_append("VIEW3D_MT_edit_mesh", ui_symmetry_tools)


def unregister():
    bpy.utils.unregister_class(AMTH_MESH_OT_find_asymmetric)
    bpy.utils.unregister_class(AMTH_MESH_OT_make_symmetric)
    ui_remove("VIEW3D_MT_edit_mesh", ui_symmetry_tools)

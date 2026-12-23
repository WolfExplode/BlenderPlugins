"""Edit Mesh symmetry commands inspired by Sergey Sharybin's Amaranth tools."""

from operator import attrgetter

import bmesh
import bpy
import numpy as np

from .symmetry import REPAIR_DISTANCE, find_asymmetric_indices, make_vertices_symmetric, position_array


def _read_coordinates(points):
    coordinates = np.empty(len(points) * 3, np.float32)
    points.foreach_get("co", coordinates)
    return coordinates.reshape(-1, 3)


def _edit_coordinates(obj, vertices):
    """Return the live Edit Mode coordinates of all BMesh vertices."""
    if obj.data.shape_keys:
        # Flushing would be faster to read. After topology changes, though, an
        # extra flush alters the shape keys Blender saves.
        return position_array([vertex.co for vertex in vertices])
    obj.update_from_editmode()
    return _read_coordinates(obj.data.vertices)


def _shape_key_mix_coordinates(obj, bm):
    # Use Blender's own shape-key evaluation on an unlinked copy. Write a copy of
    # the live BMesh into it, because writing also updates the BMesh's shape-key
    # layers. This leaves the original keys, pin, and Edit Mode data untouched.
    snapshot_mesh = obj.data.copy()
    try:
        snapshot_bm = bm.copy()
        try:
            snapshot_bm.to_mesh(snapshot_mesh)
        finally:
            snapshot_bm.free()
        snapshot = obj.copy()
        try:
            snapshot.data = snapshot_mesh
            snapshot.show_only_shape_key = False
            mix = snapshot.shape_key_add(name="Symmetrize Plus Mix", from_mix=True)
            return _read_coordinates(mix.data)
        finally:
            bpy.data.objects.remove(snapshot)
    finally:
        bpy.data.meshes.remove(snapshot_mesh)


class MESH_OT_symmetrize_plus_find_asymmetric(bpy.types.Operator):
    """Select vertices without a matching position across the mesh's local X axis"""

    bl_idname = "mesh.symmetrize_plus_find_asymmetric"
    bl_label = "Find Asymmetric"
    bl_options = {'REGISTER', 'UNDO'}

    basis_only: bpy.props.BoolProperty(
        name="Ignore Shape Keys",
        description="Check Basis geometry without the enabled shape-key mix",
        default=False,
    )

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        bm = bmesh.from_edit_mesh(mesh)
        vertices = list(bm.verts)
        if not vertices:
            return {'FINISHED'}

        keys = mesh.shape_keys
        has_mix = keys is not None and not self.basis_only and (
            not keys.use_relative or any(
                key != keys.reference_key and key.value and not key.mute for key in keys.key_blocks
            )
        )
        if has_mix:
            coordinates = _shape_key_mix_coordinates(obj, bm)
            if len(coordinates) != len(vertices):
                self.report({'WARNING'}, "The shape-key mix does not match the Edit Mode mesh")
                return {'CANCELLED'}
        elif keys is not None:
            basis = bm.verts.layers.shape.get(keys.reference_key.name)
            if basis is None:
                self.report({'WARNING'}, "Could not read Basis coordinates in Edit Mode")
                return {'CANCELLED'}
            if obj.active_shape_key == keys.reference_key:
                coordinates = position_array([vertex.co for vertex in vertices])
            else:
                coordinates = position_array([vertex[basis] for vertex in vertices])
        else:
            coordinates = _edit_coordinates(obj, vertices)
        asymmetric = [vertices[index] for index in find_asymmetric_indices(
            coordinates, hidden=lambda index: vertices[index].hide
        )]

        if context.tool_settings.mesh_select_mode[:] != (True, False, False):
            bpy.ops.mesh.select_mode(type='VERT')

        # Replace the previous selection. Flushing in Vertex Select rebuilds
        # the edge and face selection.
        for vertex in filter(attrgetter("select"), vertices):
            vertex.select = False
        bm.select_history.clear()
        for vertex in asymmetric:
            vertex.select = True

        bm.select_flush_mode()
        bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        return {'FINISHED'}


class MESH_OT_symmetrize_plus_make_symmetric(bpy.types.Operator):
    """Move asymmetric selected vertices to mirrored positions across local X"""

    bl_idname = "mesh.symmetrize_plus_make_symmetric"
    bl_label = "Make Symmetric"
    bl_options = {'REGISTER', 'UNDO'}

    repair_distance: bpy.props.FloatProperty(
        name="Maximum Repair Distance", default=REPAIR_DISTANCE, min=0.0, precision=4,
        description="Maximum distance to an opposite-side reference in mesh-local units",
    )

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        bm = bmesh.from_edit_mesh(mesh)
        if mesh.shape_keys and obj.active_shape_key != mesh.shape_keys.reference_key:
            self.report({'WARNING'}, "Editing the active shape key only")

        vertices = list(bm.verts)
        coordinates = _edit_coordinates(obj, vertices)
        asymmetric = sorted(find_asymmetric_indices(
            coordinates, hidden=lambda index: vertices[index].hide
        ))
        selected = [vertex for vertex in map(vertices.__getitem__, asymmetric) if vertex.select]
        if not selected:
            return {'FINISHED'}

        unmatched = []
        result = make_vertices_symmetric(bm, selected=selected, repair_distance=self.repair_distance,
                                         unmatched=unmatched, coordinates=coordinates)
        if unmatched:
            self.report({'WARNING'}, f"No counterpart within repair distance for {len(unmatched)} vertices")
        if result.uneven_selection:
            self.report({'WARNING'}, "Uneven selection across X may produce ambiguous matches")
        if result.overlapping_selection:
            self.report({'WARNING'}, "Overlapping selected vertices may produce ambiguous matches")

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

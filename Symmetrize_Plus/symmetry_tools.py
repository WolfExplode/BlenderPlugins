"""Edit Mesh symmetry commands inspired by Sergey Sharybin's Amaranth tools."""

from itertools import chain

import bmesh
import bpy

from .symmetry import REPAIR_DISTANCE, find_asymmetric_vertices, make_vertices_symmetric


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
        for vertex in find_asymmetric_vertices(vertices):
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

        asymmetric = set(find_asymmetric_vertices(bm.verts))
        selected = [vertex for vertex in bm.verts if vertex.select and vertex in asymmetric]
        if not selected:
            return {'FINISHED'}

        unmatched = []
        result = make_vertices_symmetric(bm, selected=selected, repair_distance=self.repair_distance,
                                         unmatched=unmatched)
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

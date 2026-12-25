import sys
import traceback
from itertools import product
from math import atan2, cos, degrees, exp, pi, radians, sin

import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent
from bpy_extras.view3d_utils import (location_3d_to_region_2d, region_2d_to_location_3d,
                                     region_2d_to_origin_3d, region_2d_to_vector_3d)
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector
from mathutils.geometry import intersect_line_line

bl_info = {
    "name": "Gizmo Plus",
    "author": "WXP",
    "version": (3, 3, 0),
    "blender": (4, 0, 0),
    "location": "3D View, Alt+drag with the Move/Rotate/Scale/Transform tools; Ctrl+T in Sculpt Mode",
    "description": "Drag the transform gizmo out along a surface or edge, and keep it on screen when its object is not",
    "category": "3D View",
}

# Keep the pinned manipulator this many pixels away from the viewport edges.
EDGE_MARGIN = 130.0

# Which handle sets to show for each transform tool. The pinned manipulator
# only appears while the pivot is off-screen — on screen, the native tool
# gizmo is already visible and ours stays hidden.
TOOL_MODES = {
    "builtin.move": {'TRANSLATE'},
    "builtin.rotate": {'ROTATE'},
    "builtin.scale": {'SCALE'},
    "builtin.transform": {'TRANSLATE', 'ROTATE', 'SCALE'},
}

AXES = (
    ((1.0, 0.2, 0.32), Matrix.Rotation(radians(90), 4, 'Y')),   # X
    ((0.55, 0.86, 0.0), Matrix.Rotation(radians(-90), 4, 'X')),  # Y
    ((0.17, 0.56, 1.0), Matrix.Identity(4)),                     # Z
)


def active_tool_modes(context):
    try:
        tool = context.workspace.tools.from_space_view3d_mode(
            context.mode, create=False
        )
    except Exception:
        return None
    if tool is None:
        return None
    return TOOL_MODES.get(tool.idname)


def cursor_is_pivot(context):
    return context.scene.tool_settings.transform_pivot_point == 'CURSOR'


def gizmo_pivot(context):
    if context.mode == 'POSE':
        ob = context.object
        bones = context.selected_pose_bones
        if not bones:
            return None
        if cursor_is_pivot(context):
            return context.scene.cursor.location.copy()
        return sum(
            ((ob.matrix_world @ b.matrix).translation for b in bones), Vector()
        ) / len(bones)
    sel = context.selected_objects
    if not sel:
        return None
    if cursor_is_pivot(context):
        return context.scene.cursor.location.copy()
    return sum((o.matrix_world.translation for o in sel), Vector()) / len(sel)


def manipulator_position(region, rv3d, pivot):
    """Where to draw the manipulator: the pivot itself while it is on screen,
    otherwise a point clamped inside the viewport at the pivot's view depth.
    Returns (position, was_clamped)."""
    depth_ref = pivot
    # Behind the camera the pivot can't be projected; anchor the depth to a
    # point in front of the eye instead so the pinned gizmo stays visible.
    # Orthographic views have no eye point — everything projects, and the
    # view-space depth of an on-screen pivot is meaningless here.
    if rv3d.is_perspective and (rv3d.view_matrix @ pivot).z > -0.01:
        inv = rv3d.view_matrix.inverted()
        eye = inv.translation
        forward = -Vector((inv[0][2], inv[1][2], inv[2][2]))
        depth_ref = eye + forward * max((pivot - eye).length, 1.0)
        co2d = None
    else:
        co2d = location_3d_to_region_2d(region, rv3d, pivot)
    if co2d is None:
        co2d = Vector((region.width / 2, region.height / 2))
    x = min(max(co2d.x, EDGE_MARGIN), region.width - EDGE_MARGIN)
    y = min(max(co2d.y, EDGE_MARGIN), region.height - EDGE_MARGIN)
    if x == co2d.x and y == co2d.y and depth_ref is pivot:
        return pivot, False
    return region_2d_to_location_3d(region, rv3d, Vector((x, y)), depth_ref), True


class GIZMOPLUS_GGT_manipulator(bpy.types.GizmoGroup):
    bl_idname = "GIZMOPLUS_GGT_manipulator"
    bl_label = "Gizmo Plus Manipulator"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D', 'PERSISTENT', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        return (
            active_tool_modes(context) is not None
            and gizmo_pivot(context) is not None
        )

    # Layout constants from Blender's transform_gizmo_3d.cc for the combined
    # (Transform tool) gizmo: stemless move cones at 1.2, scale boxes
    # shortened to 0.9, center circle at 0.2.
    COMBINED_ARROW_LENGTH = 1.4
    COMBINED_SCALE_LENGTH = 0.8
    CENTER_SCALE = 0.2

    def setup(self, context):
        self.handles = {'TRANSLATE': [], 'ROTATE': [], 'SCALE': []}
        self.oriented = []

        # White center circle, shown only in the combined layout.
        gz = self.gizmos.new("GIZMO_GT_dial_3d")
        gz.scale_basis = self.CENTER_SCALE
        props = gz.target_set_operator("transform.translate")
        props.release_confirm = True
        self.center = gz
        gz.color = (0.85, 0.85, 0.85)
        gz.alpha = 0.7
        gz.color_highlight = (1.0, 1.0, 1.0)
        gz.alpha_highlight = 1.0
        gz.line_width = 2.0
        gz.use_draw_modal = True

        for i, (color, _rot) in enumerate(AXES):
            axis = tuple(j == i for j in range(3))

            gz = self.gizmos.new("GIZMO_GT_arrow_3d")
            props = gz.target_set_operator("transform.translate")
            props.constraint_axis = axis
            props.orient_type = 'GLOBAL'
            props.release_confirm = True
            self.oriented.append(props)
            self.handles['TRANSLATE'].append(gz)

            gz = self.gizmos.new("GIZMO_GT_dial_3d")
            gz.draw_options = {'CLIP'}
            props = gz.target_set_operator("transform.rotate")
            props.orient_axis = 'XYZ'[i]
            props.orient_type = 'GLOBAL'
            props.release_confirm = True
            self.oriented.append(props)
            self.handles['ROTATE'].append(gz)

            gz = self.gizmos.new("GIZMO_GT_arrow_3d")
            gz.draw_style = 'BOX'
            props = gz.target_set_operator("transform.resize")
            props.constraint_axis = axis
            props.orient_type = 'GLOBAL'
            props.release_confirm = True
            self.oriented.append(props)
            self.handles['SCALE'].append(gz)

            for mode in self.handles:
                gz = self.handles[mode][i]
                gz.color = color
                gz.alpha = 0.9
                gz.color_highlight = (1.0, 1.0, 0.5)
                gz.alpha_highlight = 1.0
                gz.line_width = 2.0
                gz.use_draw_modal = True

    def draw_prepare(self, context):
        # Don't restyle mid-drag; keep the manipulator as it was grabbed.
        if any(gz.is_modal for gz in self.gizmos):
            return
        modes = active_tool_modes(context)
        pivot = gizmo_pivot(context)
        if modes is None or pivot is None:
            return
        rv3d = context.region_data
        pos, clamped = manipulator_position(context.region, rv3d, pivot)
        place = Matrix.Translation(pos)
        orient = 'GLOBAL'
        if context.scene.transform_orientation_slots[0].type == 'CURSOR':
            orient = 'CURSOR'
            place = place @ cursor_frame(context.scene).to_3x3().to_4x4()
        for props in self.oriented:
            if props.orient_type != orient:
                props.orient_type = orient
        combined = modes == {'TRANSLATE', 'ROTATE', 'SCALE'}
        for mode, group in self.handles.items():
            shown = clamped and mode in modes
            for gz, (_color, rot) in zip(group, AXES):
                gz.hide = not shown
                gz.matrix_basis = place @ rot
                if mode == 'TRANSLATE':
                    # Combined layout: stemless cones pushed past the ring.
                    gz.draw_options = set() if combined else {'STEM'}
                    gz.length = self.COMBINED_ARROW_LENGTH if combined else 1.0
                elif mode == 'SCALE':
                    gz.length = self.COMBINED_SCALE_LENGTH if combined else 1.0
        self.center.hide = not (clamped and combined)
        self.center.matrix_basis = Matrix.Translation(pos) @ rv3d.view_rotation.to_matrix().to_4x4()


# --- Dashed leader line from the pinned manipulator back to the pivot -------

draw_handle = None


def draw_leader_line():
    context = bpy.context
    region = context.region
    rv3d = context.region_data
    if region is None or rv3d is None:
        return
    if active_tool_modes(context) is None:
        return
    pivot = gizmo_pivot(context)
    if pivot is None:
        return
    pos, clamped = manipulator_position(region, rv3d, pivot)
    if not clamped:
        return
    a = location_3d_to_region_2d(region, rv3d, pos)
    b = location_3d_to_region_2d(region, rv3d, pivot)
    if a is None or b is None:
        return
    span = b - a
    length = span.length
    if length < 1.0:
        return
    direction = span / length
    coords = []
    dash, gap = 7.0, 5.0
    t = 0.0
    while t < length:
        coords.append(a + direction * t)
        coords.append(a + direction * min(t + dash, length))
        t += dash + gap
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'LINES', {"pos": coords})
    gpu.state.blend_set('ALPHA')
    gpu.state.line_width_set(1.5)
    shader.uniform_float("color", (1.0, 1.0, 1.0, 0.8))
    batch.draw(shader)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


# --- Dragging the gizmo out ----------------------------------------------------
#
# The gizmo's place and direction are kept in the 3D cursor. Blender's own gizmo
# and shortcuts then use them too, through the 3D Cursor pivot and orientation.

SCULPT_TOOL = "gizmo_plus.sculpt"
SNAP_PX = 14.0        # how near an edge has to be
POINT_PX = 10.0       # how near a corner or the middle of an edge has to be
SHORT_DRAG_PX = 10.0  # shorter drags line up with the edge or surface instead
MIN_EDGE_PX = 30.0    # on dense meshes most edges are shorter: only the ones that mean something count
MAX_CORNERS = 16_000_000  # above this, finding those edges takes too long
SAVED = "gizmo_plus_previous"
FRAME = "gizmo_plus_frame"  # where the sculpt gizmo was at an undo step

RING = [Vector((0, 0))] + [Vector((cos(a), sin(a))) * SNAP_PX for a in (i * pi / 4 for i in range(8))]


def cursor_frame(scene):
    loc, rot, _scale = scene.cursor.matrix.decompose()
    return Matrix.Translation(loc) @ rot.to_matrix().to_4x4()


def is_sculpt_tool(context):
    if context.mode != 'SCULPT':
        return False
    tool = context.workspace.tools.from_space_view3d_mode('SCULPT', create=False)
    return tool is not None and tool.idname == SCULPT_TOOL


def native(context):
    """The interface of the NativeSculpt add-on while it does the sculpting, or None. Blender's mesh is empty then."""
    for name in ('native_sculpt', 'bl_ext.user_default.native_sculpt'):
        m = sys.modules.get(name + '.gizmo')
        if m is not None and m.ready(context):
            return m
    return None


placed = None  # session_uid of the object that the sculpt gizmo was put on


def place_sculpt_gizmo(context, matrix):
    global placed
    context.scene.cursor.matrix = matrix
    placed = context.object.session_uid


# Undo leaves the 3D cursor alone. So that the gizmo goes back together with the part it moved, the steps around a
# transform have its place in the scene.

def note_frame(scene):
    """Returns whether that was news."""
    now = [x for row in cursor_frame(scene) for x in row]
    if FRAME in scene and list(scene[FRAME]) == now:
        return False
    scene[FRAME] = now
    return True


noted = None


@persistent
def before_undo(*_):
    global noted
    noted = list(bpy.context.scene.get(FRAME, ()))


@persistent
def after_undo(*_):
    scene = bpy.context.scene
    v = list(scene.get(FRAME, ()))
    if v and v != noted and bpy.context.mode == 'SCULPT':
        scene.cursor.matrix = Matrix([v[i:i + 4] for i in range(0, 16, 4)])


def free_center(context):
    """The middle of the visible, unmasked part of the sculpt, or None."""
    n = native(context)
    if n:
        return n.center()
    ob = context.object
    co, weight = free_points(ob.data)
    co = co[weight > 0.5]
    if not len(co):
        return None
    return ob.matrix_world @ Vector(((co.min(axis=0) + co.max(axis=0)) / 2).tolist())


def read(items, prop, count, dtype):
    out = np.empty(count, dtype)
    items.foreach_get(prop, out)
    return out


def attribute(me, name, domain, count, dtype):
    a = me.attributes.get(name)
    if a is None or a.domain != domain or len(a.data) != count:
        return None
    return read(a.data, 'value', count, dtype)


def sculpt_mask(me):
    mask = attribute(me, '.sculpt_mask', 'POINT', len(me.vertices), np.float32)
    if mask is None and getattr(me, 'vertex_paint_masks', None):  # Blender 4.0
        mask = read(me.vertex_paint_masks[0].data, 'value', len(me.vertices), np.float32)
    return mask


def free_points(me):
    """All points, and how far each may move: 0 where masked or hidden."""
    co = read(me.vertices, 'co', len(me.vertices) * 3, np.float32).reshape(-1, 3)
    weight = np.ones(len(co), np.float32)
    mask = sculpt_mask(me)
    if mask is not None:
        weight -= np.clip(mask, 0, 1)
    hidden = attribute(me, '.hide_vert', 'POINT', len(co), bool)
    if hidden is not None:
        weight[hidden] = 0
    return co, weight


def marked_edges(me):
    """Vertex pairs of the edges worth snapping to on a dense mesh: open borders, sharp edges, seams,
    and the borders of face sets and masks."""
    ne, nl, nf = len(me.edges), len(me.loops), len(me.polygons)
    if not nf or nl > MAX_CORNERS:
        return np.empty((0, 2), np.int32)
    verts = read(me.edges, 'vertices', ne * 2, np.int32).reshape(-1, 2)
    edge = attribute(me, '.corner_edge', 'CORNER', nl, np.int32)  # much faster than through the loops
    if edge is None:
        edge = read(me.loops, 'edge_index', nl, np.int32)
    total = read(me.polygons, 'loop_total', nf, np.int32)
    face = np.repeat(np.arange(nf, dtype=np.int32), total)  # faces store their corners in order
    a, b = np.zeros(ne, np.int32), np.zeros(ne, np.int32)
    a[edge] = face
    b[edge[::-1]] = face[::-1]
    keep = np.bincount(edge, minlength=ne) == 1
    normal = read(me.polygons, 'normal', nf * 3, np.float32).reshape(-1, 3)
    keep |= np.einsum('ij,ij->i', normal[a], normal[b]) < cos(radians(40))
    for name in ('sharp_edge', 'uv_seam', '.uv_seam'):  # the seam's name depends on the Blender version
        marked = attribute(me, name, 'EDGE', ne, bool)
        if marked is not None:
            keep |= marked
    sets = attribute(me, '.sculpt_face_set', 'FACE', nf, np.int32)
    if sets is not None:
        keep |= sets[a] != sets[b]
    mask = sculpt_mask(me)
    if mask is not None:
        on = mask > 0.5
        keep |= on[verts[:, 0]] != on[verts[:, 1]]
    hidden = attribute(me, '.hide_poly', 'FACE', nf, bool)
    if hidden is not None:
        keep &= ~(hidden[a] & hidden[b])
    return verts[keep]


class Spot:
    """A place on a surface. edge: the two ends of the edge it snapped to."""

    def __init__(self, co, normal, edge=None):
        self.co, self.normal, self.edge = co, normal, edge


class Snapper:
    """Finds places under the mouse. Lives for one drag, during which the meshes do not change."""

    def __init__(self, context):
        self.region, self.rv3d = context.region, context.region_data
        if context.mode == 'SCULPT':
            context.object.data.update()  # picking would still see the shape from before the last brush strokes
        self.scene, self.depsgraph = context.scene, context.evaluated_depsgraph_get()
        self.meshes, self.marked, self.owners = {}, {}, []

    def free(self):
        for ob in self.owners:
            ob.to_mesh_clear()
        self.owners.clear()
        self.meshes.clear()

    def mesh(self, ob):
        key = ob.name_full
        if key not in self.meshes:
            me, final = None, ob.evaluated_get(self.depsgraph)
            if ob.type == 'MESH':
                me = final.data
                if not me.polygons:  # Edit Mode keeps its mesh elsewhere
                    me = final.to_mesh()
                    self.owners.append(final)
            self.meshes[key] = me
        return self.meshes[key]

    def project(self, co):
        return location_3d_to_region_2d(self.region, self.rv3d, co)

    def ray(self, xy):
        return (region_2d_to_origin_3d(self.region, self.rv3d, xy),
                region_2d_to_vector_3d(self.region, self.rv3d, xy).normalized())

    def cast(self, xy):
        """(place, normal, face or None, object, matrix) of the visible surface, or None."""
        start, direction = self.ray(xy)
        for _ in range(16):
            hit, co, normal, index, ob, matrix = self.scene.ray_cast(self.depsgraph, start, direction)
            if not hit:
                return None
            me = self.mesh(ob)
            face = me.polygons[index] if me is not None and 0 <= index < len(me.polygons) else None
            if face is None or not face.hide:
                return co, normal.normalized(), face, ob, matrix.copy()
            start = co + direction * max(1e-5, (co - start).length * 1e-5)
        return None

    def world_edges(self, ob, matrix):
        key = ob.name_full, tuple(x for row in matrix for x in row)
        if key not in self.marked:
            me = self.mesh(ob)
            pairs = marked_edges(me)
            co = np.empty((0, 2, 3))
            if len(pairs):
                co = read(me.vertices, 'co', len(me.vertices) * 3, np.float32).reshape(-1, 3)[pairs].astype(np.float64)
                m = np.array(matrix)
                co = co @ m[:3, :3].T + m[:3, 3]
            self.marked[key] = co
        return self.marked[key]

    def near_marked(self, co, xy):
        """The marked edges near the mouse, nearest first."""
        if not len(co):
            return []
        m = np.array(self.rv3d.perspective_matrix)
        p = co @ m[:3, :3].T + m[:3, 3]
        w = co @ m[3, :3] + m[3, 3]
        front = (w > 1e-6).all(axis=1)
        co, p, w = co[front], p[front], w[front]
        p = (p[..., :2] / w[..., None] + 1) * 0.5 * (self.region.width, self.region.height)
        a, d = p[:, 0], p[:, 1] - p[:, 0]
        q = np.array(xy) - a
        t = np.clip(np.einsum('ij,ij->i', q, d) / np.maximum(np.einsum('ij,ij->i', d, d), 1e-12), 0, 1)
        far = np.linalg.norm(q - d * t[:, None], axis=1)
        order = np.argsort(far)[:6]
        return [(far[i], Vector(co[i, 0]), Vector(co[i, 1])) for i in order if far[i] <= SNAP_PX]

    def visible(self, co):
        xy = self.project(co)
        if xy is None:
            return False
        hit = self.cast(xy)
        if hit is None:
            return True
        start, _ = self.ray(xy)
        depth = (co - start).length
        size = max((region_2d_to_location_3d(self.region, self.rv3d, xy + Vector((4, 0)), co) - co).length, depth * 1e-5)
        return (hit[0] - start).length >= depth - size

    def find(self, xy, snap=True):
        """The place under the mouse, or None beside everything."""
        xy = Vector(xy)
        center = self.cast(xy)
        if not snap:
            return center and Spot(center[0], center[1])
        for a, b, normal in self.edges(xy, center):
            co = self.on_edge(xy, a, b)
            if self.visible(co):
                return Spot(co, center[1] if center else normal, (a, b))
        return center and Spot(center[0], center[1])

    def edges(self, xy, center):
        """(end, end, normal) of the edges near the mouse, nearest first."""
        found, seen, marked = [], set(), set()
        for offset in RING:
            hit = center if not offset.length else self.cast(xy + offset)
            if hit is None or hit[2] is None:
                continue
            _co, normal, face, ob, matrix = hit
            me = self.mesh(ob)
            place = tuple(x for row in matrix for x in row)
            if (ob.name_full, place) not in marked:
                marked.add((ob.name_full, place))
                found += [(far, a, b, normal) for far, a, b in self.near_marked(self.world_edges(ob, matrix), xy)]
            if (ob.name_full, place, face.index) in seen:
                continue
            seen.add((ob.name_full, place, face.index))
            for i, j in face.edge_keys:
                a, b = matrix @ me.vertices[i].co, matrix @ me.vertices[j].co
                pa, pb = self.project(a), self.project(b)
                if pa is None or pb is None or (pb - pa).length < MIN_EDGE_PX:
                    continue
                d = pb - pa
                t = min(max((xy - pa).dot(d) / d.length_squared, 0), 1)
                far = (pa + d * t - xy).length
                if far <= SNAP_PX:
                    found.append((far, a, b, normal))
        found.sort(key=lambda f: f[0])
        return [f[1:] for f in found[:12]]

    def on_edge(self, xy, a, b):
        pa, pb = self.project(a), self.project(b)
        if pa is not None and pb is not None and (pb - pa).length >= MIN_EDGE_PX:
            middle = (a + b) / 2
            for co in (a, b, middle):
                p = self.project(co)
                if p is not None and (p - xy).length <= POINT_PX:
                    return co.copy()
        start, direction = self.ray(xy)
        points = intersect_line_line(start, start + direction, a, b)
        if points is None:
            return a.copy()
        d = b - a
        return a + d * min(max((points[1] - a).dot(d) / max(d.length_squared, 1e-20), 0), 1)


class NativeSnapper(Snapper):
    """The same on the sculpt of NativeSculpt, which finds the edges itself."""

    def __init__(self, context, api):
        self.region, self.rv3d = context.region, context.region_data
        self.picker = api.Picker(context)

    def free(self):
        pass

    def cast(self, xy):
        return self.picker.cast(xy)

    def visible(self, co):
        return True  # it only finds visible ones

    def edges(self, xy, center):
        ends = self.picker.edge(xy, SNAP_PX, MIN_EDGE_PX)
        if ends is None:
            return []
        hit = center or next((h for h in (self.cast(xy + offset) for offset in RING) if h), None)
        return [(*ends, hit[1])] if hit else []


def make_frame(spot, end, view_right, view_back):
    """X along the drag, or along the edge when end is None. Z out of the surface."""
    x, z = None, spot.normal
    if end is not None and (end - spot.co).length > 1e-9:
        x = end - spot.co
    elif spot.edge:
        x = spot.edge[1] - spot.edge[0]
        if x.dot(view_right) < 0:
            x = -x
    if x is None or x.length < 1e-12:
        x = view_right - z * view_right.dot(z)
        if x.length < 1e-4:
            x = z.orthogonal()
    x = x.normalized()
    for guide in (z, view_back, x.orthogonal()):  # the drag may lead straight out of the surface
        z = guide - x * guide.dot(x)
        if z.length > 0.05:
            break
    z = z.normalized()
    m = Matrix((x, z.cross(x), z)).transposed().to_4x4()
    m.translation = spot.co
    return m


def use_cursor(scene):
    """Let Blender's transforms use the cursor, and remember what they used before."""
    ts, slots = scene.tool_settings, scene.transform_orientation_slots
    active = [i for i, s in enumerate(slots) if i == 0 or s.use]
    if ts.transform_pivot_point == 'CURSOR' and all(slots[i].type == 'CURSOR' for i in active):
        return
    if SAVED not in scene:
        scene[SAVED] = {'pivot': ts.transform_pivot_point, 'cursor': [x for row in cursor_frame(scene) for x in row],
                        'slots': {str(i): slots[i].type for i in active}}
    ts.transform_pivot_point = 'CURSOR'
    for i in active:
        slots[i].type = 'CURSOR'


def restore_pivot(scene):
    if SAVED not in scene:
        return False
    old = scene[SAVED].to_dict()
    del scene[SAVED]
    scene.tool_settings.transform_pivot_point = old['pivot']
    for i, kind in old['slots'].items():
        try:
            scene.transform_orientation_slots[int(i)].type = kind
        except TypeError:  # a custom orientation that was deleted since
            scene.transform_orientation_slots[int(i)].type = 'GLOBAL'
    v = old['cursor']
    scene.cursor.matrix = Matrix([v[i:i + 4] for i in range(0, 16, 4)])
    return True


class GIZMOPLUS_OT_drag_out(bpy.types.Operator):
    bl_idname = "gizmo_plus.drag_out"
    bl_label = "Drag Out Gizmo"
    bl_description = ("Drag on a surface to put the gizmo there, with its X axis along the drag. "
                      "Snaps to edges unless Ctrl is held. A short drag follows the edge or surface")

    @classmethod
    def poll(cls, context):
        return (context.region_data is not None and context.region.type == 'WINDOW'
                and (active_tool_modes(context) is not None and context.mode != 'SCULPT' or is_sculpt_tool(context)))

    def invoke(self, context, event):
        self.sculpt = context.mode == 'SCULPT'
        self.button = event.type
        r = context.region
        # The drag is recognized a little late: begin where the button went down.
        self.first = Vector((event.mouse_prev_press_x - r.x, event.mouse_prev_press_y - r.y))
        api = native(context) if self.sculpt else None
        self.snapper = NativeSnapper(context, api) if api else Snapper(context)
        self.start = self.snapper.find(self.first, not event.ctrl)
        if self.start is None:
            self.snapper.free()
            if self.sculpt:
                bpy.ops.view3d.rotate('INVOKE_DEFAULT')
            elif restore_pivot(context.scene):
                self.report({'INFO'}, "Gizmo is back to its previous pivot")
                context.area.tag_redraw()
            return {'FINISHED'}
        self.region = r
        self.end = self.end_spot = None
        self.update(context, event)
        self.handler = bpy.types.SpaceView3D.draw_handler_add(self.draw_overlay, (), 'WINDOW', 'POST_PIXEL')
        context.area.header_text_set("Drag along the new X axis.   Ctrl: no snapping   Esc: cancel")
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def update(self, context, event):
        xy = Vector((event.mouse_x - self.region.x, event.mouse_y - self.region.y))
        self.end = self.end_spot = None
        if (xy - self.first).length >= SHORT_DRAG_PX:
            self.end_spot = self.snapper.find(xy, not event.ctrl)
            self.end = self.end_spot.co if self.end_spot else region_2d_to_location_3d(
                self.region, self.snapper.rv3d, xy, self.start.co)
        view = self.snapper.rv3d.view_matrix.inverted().to_3x3()
        self.frame = make_frame(self.start, self.end, view.col[0], view.col[2])
        context.area.tag_redraw()

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'LEFT_CTRL', 'RIGHT_CTRL'}:
            self.update(context, event)
        elif event.type == self.button and event.value == 'RELEASE':
            self.update(context, event)
            self.close(context)
            if self.sculpt:  # the sculpt tool always follows the cursor
                place_sculpt_gizmo(context, self.frame)
            else:
                use_cursor(context.scene)
                context.scene.cursor.matrix = self.frame
            return {'FINISHED'}
        elif event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self.close(context)
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        self.close(context)

    def close(self, context):
        if self.handler:
            bpy.types.SpaceView3D.draw_handler_remove(self.handler, 'WINDOW')
            self.handler = None
        self.snapper.free()
        if context.area:
            context.area.header_text_set(None)
            context.area.tag_redraw()

    def draw_overlay(self):
        if bpy.context.region != self.region:
            return
        try:
            rv3d, project = self.snapper.rv3d, self.snapper.project
            shader = gpu.shader.from_builtin('UNIFORM_COLOR')
            gpu.state.blend_set('ALPHA')

            def line(points, color, width):
                points = [project(p) for p in points]
                if None in points:
                    return
                gpu.state.line_width_set(width)
                shader.uniform_float("color", color)
                batch_for_shader(shader, 'LINES', {"pos": points}).draw(shader)

            for spot in (self.start, self.end_spot):
                if spot and spot.edge:
                    line(spot.edge, (1.0, 0.85, 0.2, 1.0), 4.0)
            origin = self.frame.translation
            a = project(origin)
            if a is not None:
                side = region_2d_to_location_3d(self.region, rv3d, a + Vector((70, 0)), origin)
                size = (side - origin).length
                for i, (color, _rot) in enumerate(AXES):
                    tip = origin + self.frame.to_3x3().col[i] * size
                    line((origin, tip), (*color, 1.0), 3.0)
                if self.end is not None:
                    line((origin, self.end), (1.0, 1.0, 1.0, 0.9), 2.0)
        except Exception:
            traceback.print_exc()
        finally:
            gpu.state.line_width_set(1.0)
            gpu.state.blend_set('NONE')


# --- Moving, rotating and scaling a sculpt ---------------------------------------
#
# Blender's own transform scales a sculpt along the axes of the object only, whatever
# the orientation, so the sculpt tool moves the points itself.

def why_not_sculpt(ob):
    if ob.use_dynamic_topology_sculpting:
        return "Turn off Dyntopo to use the gizmo"
    if any(m.type == 'MULTIRES' and m.show_viewport for m in ob.modifiers):
        return "The gizmo does not work on a Multires sculpt"
    if ob.data.shape_keys:
        return "The gizmo does not work on meshes with shape keys"
    return None


class SculptMove:
    """Moves the visible, unmasked points of a sculpt."""

    def __init__(self, ob, pivot):
        self.ob, me = ob, ob.data
        self.all, weight = free_points(me)
        self.index = np.flatnonzero(weight > 0)
        self.any = len(self.index) > 0
        self.changed = False
        self.weight = weight[self.index, None]
        self.co = self.all[self.index]
        # With symmetry on, points across the mirror plane get the mirrored transform.
        self.axes = [i for i, on in enumerate((me.use_mirror_x, me.use_mirror_y, me.use_mirror_z)) if on]
        pivot = ob.matrix_world.inverted() @ pivot
        self.other = [(self.co[:, i] < 0) != (pivot[i] < 0) for i in self.axes]
        self.middle = [np.abs(self.co[:, i]) < 2e-5 for i in self.axes]

    def apply(self, world):
        if not self.changed:
            # Blender cannot undo from here to one of its brush strokes, only to a step of this kind.
            bpy.ops.ed.undo_push(message="Before Gizmo Plus Transform")
            self.changed = True
        m = self.ob.matrix_world.inverted() @ world @ self.ob.matrix_world
        by = np.empty_like(self.co)
        for sides in product((False, True), repeat=len(self.axes)):
            flip = Matrix.Identity(4)
            here = np.ones(len(self.co), bool)
            for i, side, other in zip(self.axes, sides, self.other):
                flip[i][i] = -1 if side else 1
                here &= other == side
            part = np.array(flip @ m @ flip, np.float32)
            co = self.co if here.all() else self.co[here]
            by[here] = co @ part[:3, :3].T + part[:3, 3] - co
        for i, middle in zip(self.axes, self.middle):
            by[middle, i] = 0
        out = self.all.copy()
        out[self.index] = self.co + by * self.weight
        self.write(out)

    def write(self, co):
        me = self.ob.data
        me.vertices.foreach_set('co', co.ravel())
        me.update()

    def end(self, cancel=False):
        if cancel and self.changed:
            self.write(self.all)
        elif self.changed:
            bpy.ops.ed.undo_push(message="Gizmo Plus Transform")


class GIZMOPLUS_OT_sculpt_transform(bpy.types.Operator):
    bl_idname = "gizmo_plus.sculpt_transform"
    bl_label = "Gizmo Plus Transform"
    bl_description = "Transform the visible, unmasked part of the sculpt. Ctrl: steps"
    bl_options = {'INTERNAL'}  # the undo steps are made by what moves the points

    kind: bpy.props.EnumProperty(items=[('MOVE', "Move", ""), ('ROTATE', "Rotate", ""), ('SCALE', "Scale", "")])
    axis: bpy.props.IntProperty(default=-1, min=-1, max=2)

    @classmethod
    def poll(cls, context):
        return is_sculpt_tool(context) and context.region_data is not None

    def invoke(self, context, event):
        api = native(context)
        why = None if api else why_not_sculpt(context.object)
        if why:
            self.report({'WARNING'}, why)
            return {'CANCELLED'}
        self.region, self.rv3d = context.region, context.region_data
        self.saved = context.scene.cursor.matrix.copy()
        self.frame = cursor_frame(context.scene)
        self.pivot = self.frame.translation.copy()
        self.shown = manipulator_position(self.region, self.rv3d, self.pivot)[0]  # the gizmo may be pinned to the edge
        self.center = location_3d_to_region_2d(self.region, self.rv3d, self.shown)
        if self.center is None:
            return {'CANCELLED'}
        news = note_frame(context.scene)
        try:
            if news and api:
                api.push("Place Gizmo")
            self.move = api.Transform(context, self.pivot) if api else SculptMove(context.object, self.pivot)
        except (RuntimeError, MemoryError) as e:
            self.report({'WARNING'}, str(e) or "Not enough memory")
            return {'CANCELLED'}
        if not self.move.any:
            self.report({'WARNING'}, "Everything is masked or hidden")
            return {'CANCELLED'}
        self.first = self.mouse(event)
        self.angle, self.last = 0.0, self.first
        self.changed = False
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def mouse(self, event):
        return Vector((event.mouse_x - self.region.x, event.mouse_y - self.region.y))

    def along(self, xy):
        """How far along the axis the mouse is."""
        d = self.frame.to_3x3().col[self.axis]
        start = region_2d_to_origin_3d(self.region, self.rv3d, xy)
        points = intersect_line_line(start, start + region_2d_to_vector_3d(self.region, self.rv3d, xy),
                                     self.shown, self.shown + d)
        return (points[1] - self.shown).dot(d) if points else 0.0

    def world(self, xy, steps):
        """The transform in world space, and its text."""
        if self.kind == 'MOVE':
            if self.axis < 0:
                a, b = (region_2d_to_location_3d(self.region, self.rv3d, p, self.shown) for p in (self.first, xy))
                by = b - a
            else:
                by = self.frame.to_3x3().col[self.axis] * (self.along(xy) - self.along(self.first))
            return Matrix.Translation(by), f"Move {by.length:.4g}"
        if self.kind == 'ROTATE':
            a, b = self.last - self.center, xy - self.center
            if a.length > 2 and b.length > 2:
                self.angle += (atan2(b.y, b.x) - atan2(a.y, a.x) + pi) % (2 * pi) - pi
            self.last = xy
            back = self.rv3d.view_matrix.inverted().to_3x3().col[2]
            if self.rv3d.is_perspective:
                back = self.rv3d.view_matrix.inverted().translation - self.shown
            angle = self.angle if self.frame.to_3x3().col[self.axis].dot(back) >= 0 else -self.angle
            if steps:
                angle = radians(round(degrees(angle) / 5) * 5)
            local, text = Matrix.Rotation(angle, 4, 'XYZ'[self.axis]), f"Rotate {degrees(angle):.1f}\u00b0"
        else:
            a = self.first - self.center
            if self.axis < 0:
                size = exp((xy.x - self.first.x) / 150)
            else:
                size = (xy - self.center).dot(a) / max(a.length_squared, 1.0)
            if steps:
                size = round(size, 1)
            v = [size if self.axis in (-1, i) else 1.0 for i in range(3)]
            local, text = Matrix.Diagonal((*v, 1.0)), f"Scale {size:.3f}"
        return self.frame @ local @ self.frame.inverted(), text

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'LEFT_CTRL', 'RIGHT_CTRL'}:
            world, text = self.world(self.mouse(event), event.ctrl)
            self.changed = True
            self.move.apply(world)
            if self.kind != 'SCALE':  # the gizmo stays with the part it moves
                context.scene.cursor.matrix = world @ self.frame
            context.area.header_text_set(text + "    Ctrl: steps   Esc: cancel")
            context.area.tag_redraw()
        elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            context.area.header_text_set(None)
            if self.changed:
                note_frame(context.scene)
            self.move.end(not self.changed)
            return {'FINISHED'} if self.changed else {'CANCELLED'}
        elif event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self.cancel(context)
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        self.move.end(True)
        if self.changed:
            context.scene.cursor.matrix = self.saved
        if context.area:
            context.area.header_text_set(None)
            context.area.tag_redraw()


class GIZMOPLUS_OT_sculpt_center(bpy.types.Operator):
    bl_idname = "gizmo_plus.sculpt_center"
    bl_label = "Center on Unmasked"
    bl_description = "Put the gizmo in the middle of the visible, unmasked part of the sculpt"

    @classmethod
    def poll(cls, context):
        return context.mode == 'SCULPT' and context.object is not None

    def execute(self, context):
        co = free_center(context)
        if co is None:
            self.report({'INFO'}, "Everything is masked or hidden")
            return {'CANCELLED'}
        frame = cursor_frame(context.scene)
        frame.translation = co
        place_sculpt_gizmo(context, frame)
        return {'FINISHED'}


class GIZMOPLUS_OT_sculpt_toggle(bpy.types.Operator):
    bl_idname = "gizmo_plus.sculpt_toggle"
    bl_label = "Toggle Gizmo"
    bl_description = "Switch between the Gizmo Plus tool and the tool used before it"
    before = "builtin.brush"

    @classmethod
    def poll(cls, context):
        return context.mode == 'SCULPT' and context.area is not None and context.area.type == 'VIEW_3D'

    def execute(self, context):
        cls = GIZMOPLUS_OT_sculpt_toggle
        n = native(context)
        if n:
            n.rest()
        if is_sculpt_tool(context):
            if bpy.ops.wm.tool_set_by_id(name=cls.before) != {'FINISHED'}:
                bpy.ops.wm.tool_set_by_id(name="builtin.brush")
            return {'FINISHED'}
        tool = context.workspace.tools.from_space_view3d_mode('SCULPT', create=False)
        cls.before = tool.idname if tool else "builtin.brush"
        bpy.ops.wm.tool_set_by_id(name=SCULPT_TOOL)
        # The first time on an object the 3D cursor is anywhere. Later the gizmo stays where it was put.
        if placed != context.object.session_uid:
            co = free_center(context)
            if co is not None:
                turn = context.object.matrix_world.to_quaternion().to_matrix().to_4x4()
                place_sculpt_gizmo(context, Matrix.Translation(co) @ turn)
        return {'FINISHED'}


class GIZMOPLUS_GGT_sculpt(bpy.types.GizmoGroup):
    bl_idname = "GIZMOPLUS_GGT_sculpt"
    bl_label = "Gizmo Plus Sculpt"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D', 'PERSISTENT', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        return is_sculpt_tool(context)

    def handle(self, type_, kind, axis, color):
        gz = self.gizmos.new(type_)
        props = gz.target_set_operator("gizmo_plus.sculpt_transform")
        props.kind, props.axis = kind, axis
        gz.color, gz.alpha = color, 0.9
        gz.color_highlight, gz.alpha_highlight = (1.0, 1.0, 0.5), 1.0
        gz.line_width = 2.0
        gz.use_draw_modal = True
        return gz

    def setup(self, context):
        self.turned, self.flat = [], []
        for i, (color, rot) in enumerate(AXES):
            gz = self.handle("GIZMO_GT_arrow_3d", 'MOVE', i, color)
            gz.draw_options, gz.length = set(), 1.4
            self.turned.append((gz, rot))
            gz = self.handle("GIZMO_GT_dial_3d", 'ROTATE', i, color)
            gz.draw_options = {'CLIP'}
            self.turned.append((gz, rot))
            gz = self.handle("GIZMO_GT_arrow_3d", 'SCALE', i, color)
            gz.draw_style, gz.length = 'BOX', 0.8
            self.turned.append((gz, rot))
        for kind, size, color in (('MOVE', 0.2, (0.85, 0.85, 0.85)), ('SCALE', 0.38, (1.0, 0.8, 0.2))):
            gz = self.handle("GIZMO_GT_dial_3d", kind, -1, color)
            gz.scale_basis = size
            self.flat.append(gz)

    def draw_prepare(self, context):
        rv3d, frame = context.region_data, cursor_frame(context.scene)
        pos, _clamped = manipulator_position(context.region, rv3d, frame.translation)
        place = Matrix.Translation(pos)
        turn = frame.to_3x3().to_4x4()
        for gz, rot in self.turned:
            gz.matrix_basis = place @ turn @ rot
        for gz in self.flat:
            gz.matrix_basis = place @ rv3d.view_rotation.to_matrix().to_4x4()


class GizmoPlusSculptTool(bpy.types.WorkSpaceTool):
    bl_space_type = 'VIEW_3D'
    bl_context_mode = 'SCULPT'
    bl_idname = SCULPT_TOOL
    bl_label = "Gizmo Plus"
    bl_description = ("Drag on the sculpt to pull the gizmo out along a new axis, then move, rotate or scale "
                      "the unmasked part from there.\nDrag beside the sculpt to rotate the view. Ctrl+T: on and off")
    bl_icon = "ops.transform.transform"
    bl_keymap = (
        ("gizmo_plus.drag_out", {"type": 'LEFTMOUSE', "value": 'CLICK_DRAG', "any": True}, None),
    )

    def draw_settings(context, layout, _tool):
        why = why_not_sculpt(context.object) if context.object else None
        if why:
            layout.label(text=why, icon='INFO')
        layout.operator("gizmo_plus.sculpt_center", icon='PIVOT_BOUNDBOX')


# --- Registration ------------------------------------------------------------

CLASSES = (GIZMOPLUS_GGT_manipulator, GIZMOPLUS_OT_drag_out, GIZMOPLUS_OT_sculpt_transform, GIZMOPLUS_OT_sculpt_center,
           GIZMOPLUS_OT_sculpt_toggle, GIZMOPLUS_GGT_sculpt)
UNDO_HANDLERS = (("undo_pre", before_undo), ("redo_pre", before_undo), ("undo_post", after_undo), ("redo_post", after_undo))
keys = []


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.utils.register_tool(GizmoPlusSculptTool, after={"builtin.transform"}, separator=False)
    global draw_handle
    draw_handle = bpy.types.SpaceView3D.draw_handler_add(
        draw_leader_line, (), 'WINDOW', 'POST_PIXEL'
    )
    for handlers, fn in UNDO_HANDLERS:
        getattr(bpy.app.handlers, handlers).append(fn)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:
        km = kc.keymaps.new("3D View", space_type='VIEW_3D')
        for ctrl in (False, True):
            keys.append((km, km.keymap_items.new("gizmo_plus.drag_out", 'LEFTMOUSE', 'CLICK_DRAG', alt=True, ctrl=ctrl)))
        km = kc.keymaps.new("Sculpt", space_type='EMPTY')
        keys.append((km, km.keymap_items.new("gizmo_plus.sculpt_toggle", 'T', 'PRESS', ctrl=True)))


def unregister():
    global draw_handle
    for km, k in keys:
        km.keymap_items.remove(k)
    keys.clear()
    for handlers, fn in UNDO_HANDLERS:
        getattr(bpy.app.handlers, handlers).remove(fn)
    if draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(draw_handle, 'WINDOW')
        draw_handle = None
    bpy.utils.unregister_tool(GizmoPlusSculptTool)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()

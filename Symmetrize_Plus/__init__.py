bl_info = {
    "name": "Symmetrize Plus",
    "author": "WXP",
    "version": (0, 1, 8),
    "blender": (4, 0, 0),
    "location": "Edit Mesh / Sculpt / Weight Paint: hotkey is Alt+X",
    "description": "symmetrize with flick gizmo",
    "category": "Mesh",
}

import json
import time
from contextlib import contextmanager
from itertools import chain, filterfalse, groupby
from operator import attrgetter
from pathlib import Path
from tempfile import NamedTemporaryFile

import bpy
import bmesh
import blf
import gpu
import numpy as np
from bl_ui.space_statusbar import STATUSBAR_HT_header as statusbar
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    IntVectorProperty,
    PointerProperty,
    StringProperty,
)
from bpy_extras.view3d_utils import (
    location_3d_to_region_2d,
    region_2d_to_location_3d,
    region_2d_to_origin_3d,
    region_2d_to_vector_3d,
)
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
from mathutils.kdtree import KDTree

if __package__:
    from . import symmetry_tools
    from .symmetry import MirrorPartners
else:
    symmetry_tools = None

    class MirrorPartners:
        """Tree-only stand-in for symmetry.MirrorPartners when this file runs alone."""

        def __init__(self, positions, axis, match_distance):
            self.reflected = positions.copy()
            self.reflected[:, axis] *= -1
            self.has_exact = np.zeros(len(positions), bool)
            self.match_distance = match_distance
            self.tree = KDTree(len(positions))
            for index, position in enumerate(positions.tolist()):
                self.tree.insert(position, index)
            self.tree.balance()

        def __call__(self, indices):
            found = map(self.tree.find, self.reflected[indices].tolist())
            return np.array([index if distance < self.match_distance else -1 for _, index, distance in found], np.intp)

addon_keymaps = []

SUPPORTED_MODES = {'EDIT_MESH', 'PAINT_WEIGHT', 'SCULPT'}
KEYMAP_NAMES = ('Mesh', 'Sculpt', 'Weight Paint')

AXIS_ITEMS = [
    ('X', "X", ""),
    ('Y', "Y", ""),
    ('Z', "Z", ""),
]

DIRECTION_ITEMS = [
    ('POSITIVE', "+", ""),
    ('NEGATIVE', "-", ""),
]

CUSTOM_NORMAL_METHOD_ITEMS = [
    ('INDEX', "Index", ""),
    ('LOCATION', "Location", ""),
]

FIX_CENTER_METHOD_ITEMS = [
    ('CLEAR', "Clear Normals", ""),
    ('TRANSFER', "Transfer Normals", ""),
]

AXIS_MAPPING = {
    "X": Vector((1, 0, 0)),
    "Y": Vector((0, 1, 0)),
    "Z": Vector((0, 0, 1)),
}

RED = (1, 0.25, 0.25)
GREEN = (0.25, 1, 0.25)
BLUE = (0.2, 0.6, 1)
WHITE = (1, 1, 1)
YELLOW = (1, 0.9, 0.2)
NORMAL_COLOR = (0.5, 0.5, 1)

UNIFORM_SHADER = 'POINT_UNIFORM_COLOR' if bpy.app.version >= (4, 5, 0) else 'UNIFORM_COLOR'
FLICK_DISTANCE_DEFAULT = 75

SHAPE_KEY_SETTINGS = ('snap_shape_key_center', 'shape_key_center_distance', 'exclude_vertex_group')
OPERATION_SETTINGS = {
    'EDIT_MESH': (
        'partial', 'remove', 'shape_keys', 'remove_redundant_center', 'redundant_threshold',
        'mirror_custom_normals', 'custom_normal_method', 'fix_center', 'fix_center_method',
        'clear_sharps', 'mirror_vertex_groups', 'offset_uvs', 'uv_offset', 'keep_affected_selected',
        *SHAPE_KEY_SETTINGS,
    ),
    'SCULPT': SHAPE_KEY_SETTINGS,
    'PAINT_WEIGHT': ('use_topology', 'mirror_paired_bones', 'flick_direction'),
}

# flash draw state (set by symmetrize, read by draw operator)
_flash_draw = {'indices': [], 'custom_normals': False, 'remove': False}


def _addon_prefs():
    return bpy.context.preferences.addons.get(__name__)


def _pref(name, default):
    prefs = _addon_prefs()
    if prefs:
        return getattr(prefs.preferences, name, default)
    return default


def _hud_scale(context):
    return context.preferences.system.ui_scale * _pref('modal_hud_scale', 1.0)


def _read_array(collection, name, dtype, width=1):
    values = np.empty(len(collection) * width, dtype)
    collection.foreach_get(name, values)
    return values.reshape(-1, width) if width > 1 else values


def _vector_array(vectors):
    """Pack a list of 3D vectors into an (n, 3) single-precision array."""
    return np.fromiter(chain.from_iterable(vectors), np.float32, 3 * len(vectors)).reshape(-1, 3)


def _operation_settings_path(mode, *, create=False):
    directory = bpy.utils.user_resource('CONFIG', path='symmetrize_plus', create=create)
    if not directory:
        raise OSError("Blender user configuration directory is unavailable")
    return Path(directory) / f"{mode.lower()}.json"


def _restore_operation_settings(op, mode):
    try:
        settings = json.loads(_operation_settings_path(mode).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}

    restored = set()
    for name in ('axis', 'direction', 'threshold', *OPERATION_SETTINGS[mode]):
        if op.properties.is_property_set(name):
            if name in settings:
                restored.add(name)
            continue
        # Blender can carry implicit last-used values over from a different mode.
        if op.properties.is_property_set(name, ghost=False):
            op.properties.property_unset(name)
        if name not in settings:
            continue
        try:
            setattr(op, name, settings[name])
            restored.add(name)
        except (TypeError, ValueError, OverflowError):
            continue
    return {'axis', 'direction'} <= restored


def _save_operation_settings(op, mode):
    settings = {name: getattr(op, name) for name in ('axis', 'direction', 'threshold', *OPERATION_SETTINGS[mode])}
    if mode == 'EDIT_MESH':
        settings['uv_offset'] = tuple(settings['uv_offset'])
        if settings['shape_keys']:
            settings['remove'] = False

    path = _operation_settings_path(mode, create=True)
    content = json.dumps(settings, indent=2)
    try:
        if path.read_text(encoding='utf-8') == content:
            return
    except (OSError, ValueError):
        pass
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


# --- status bar (MESHmachine) -------------------------------------------------

def _icon_from_key(key):
    if key in ['LMB', 'MMB', 'RMB', 'LMB_DRAG', 'LMB_2X', 'MMB_DRAG', 'MMB_SCROLL', 'RMB_DRAG', 'MOVE']:
        if bpy.app.version < (4, 3, 0) and key == 'MMB_SCROLL':
            key = 'MMB'
        return f"MOUSE_{key}"
    if key in ['SPACE']:
        return f"EVENT_{key}KEY"
    return f"EVENT_{key}"


def _draw_key_icons(layout, key):
    keys = [key] if isinstance(key, str) else key
    for icon in keys:
        layout.label(text='', icon=icon)
        if bpy.app.version >= (4, 3, 0):
            if icon in ['KEY_EMPTY2', 'EVENT_CTRL', 'EVENT_ALT', 'EVENT_OS', 'EVENT_F10', 'EVENT_F11', 'EVENT_F12', 'EVENT_ESC', 'EVENT_PAUSE', 'EVENT_INSERT', 'EVENT_HOME', 'EVENT_END', 'EVENT_APP', 'EVENT_BACKSPACE', 'EVENT_DEL']:
                layout.separator(factor=1.5)
            elif icon in ['KEY_EMPTY3', 'EVENT_SPACEKEY']:
                layout.separator(factor=3)


def _draw_status_item(layout, active=True, alert=False, key=None, text="", gap=None):
    row = layout.row(align=True)
    row.active = active
    row.alert = alert
    keys = [key] if isinstance(key, str) else (key or [])
    if gap:
        row.separator(factor=gap)
    _draw_key_icons(row, [_icon_from_key(k) for k in keys])
    if text:
        row.label(text=text)


def _init_status(op, func):
    op._bar_orig = statusbar.draw
    statusbar.draw = func


def _finish_status(op):
    if getattr(op, '_bar_orig', None):
        statusbar.draw = op._bar_orig


def _force_ui_update(context):
    if context.mode == 'OBJECT':
        if active := context.active_object:
            active.select_set(True)
        elif visible := context.visible_objects:
            visible[0].select_set(visible[0].select_get())
    elif context.mode in {'EDIT_MESH', 'PAINT_WEIGHT'}:
        if context.active_object:
            context.active_object.select_set(True)
    for area in context.window.screen.areas:
        area.tag_redraw()


def _draw_symmetrize_status(op):
    def draw(self, context):
        layout = self.layout
        row = layout.row(align=True)

        if op.weight_paint:
            row.label(text='Mirror Weights')
            _draw_status_item(row, key='MOVE', text='Pick Axis')
            _draw_status_item(row, key='LMB', text='Mirror')
            _draw_status_item(row, key='RMB', text='Cancel')
            _draw_status_item(row, active=op.use_topology, key='T', text='Topology', gap=10)
            if op.has_vertex_groups:
                _draw_status_item(row, active=op.mirror_paired_bones, key='B', text='Mirror to Paired Bone', gap=2)
            return

        if op.sculpt_mode:
            row.label(text='Shape Keys')
            _draw_status_item(row, key='MOVE', text='Pick Axis')
            _draw_status_item(row, key='LMB', text='Symmetrize')
            _draw_status_item(row, key='RMB', text='Cancel')
            _draw_status_item(row, active=op.snap_shape_key_center, key='C', text='Snap Centerline', gap=10)
            return

        row.label(text='Symmetrize')
        _draw_status_item(row, key='MOVE', text='Pick Axis')
        _draw_status_item(row, key='LMB', text='Finish')
        _draw_status_item(row, key='RMB', text='Cancel')

        _draw_status_item(row, active=op.partial, key='S', text='Selected only', gap=10)
        _draw_status_item(row, active=op.remove and not (op.is_shift or op.is_ctrl), key='X', text='Remove', gap=2)

        if op.can_shape_keys or op.shape_keys:
            _draw_status_item(row, active=op.shape_keys, key='K', text='Shape Keys', gap=10)
            if op.shape_keys:
                _draw_status_item(row, active=op.snap_shape_key_center, key='C', text='Snap Centerline', gap=2)

        if not op.remove and not op.shape_keys:
            row.separator(factor=2)
            if op.has_uvs:
                _draw_status_item(row, active=op.offset_uvs, key='D', text='Offset UVs', gap=2)

            is_normal_mirror = not op.partial and op.has_custom_normals and op.mirror_custom_normals

            if not is_normal_mirror:
                _draw_status_item(row, active=op.remove_redundant_center, key='R', text='Remove Redundant Center', gap=2)
                if op.has_vertex_groups:
                    _draw_status_item(row, active=op.mirror_vertex_groups, key='V', text='Mirror Vertex Groups', gap=2)

            if op.has_custom_normals:
                _draw_status_item(row, active=op.mirror_custom_normals, key='N', text='Mirror Custom Normals', gap=2)

        is_exclusive = op.is_ctrl
        key = [] if op.is_ctrl or op.is_shift else ['CTRL', 'SHIFT']
        lock_mode = 'Exclusive ' if is_exclusive else 'Individual ' if op.is_ctrl or op.is_shift else ''
        _draw_status_item(row, key=key, text=f"{lock_mode}Axis Locks", gap=4)

        sp = op.active.symmetrize_plus
        _draw_status_item(row, active=sp.lock_x, key='X', text='', gap=1)
        _draw_status_item(row, active=sp.lock_y, key='Y', text='', gap=1)
        _draw_status_item(row, active=sp.lock_z, key='Z', text='', gap=1)

    return draw


# --- minimal GPU draw ---------------------------------------------------------

def _draw_line_2d(p0, p1, color, width=1, alpha=1.0):
    gpu.state.depth_test_set('NONE')
    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float("color", (*color, alpha))
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("viewportSize", gpu.state.scissor_get()[2:])
    batch = batch_for_shader(shader, 'LINES', {"pos": [p0, p1]})
    batch.draw(shader)


def _draw_circle_2d(center, radius, color, width=2, alpha=0.05):
    import math
    segments = max(int(radius), 16)
    coords = []
    for i in range(segments):
        t = 2 * math.pi * i / segments
        coords.append(Vector((center.x + radius * math.cos(t), center.y + radius * math.sin(t), 0)))
    indices = [(i, i + 1) if i < segments - 1 else (i, 0) for i in range(segments)]
    gpu.state.depth_test_set('NONE')
    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float("color", (*color, alpha))
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("viewportSize", gpu.state.scissor_get()[2:])
    batch = batch_for_shader(shader, 'LINES', {"pos": coords}, indices=indices)
    batch.draw(shader)


def _text_dimensions(context, text='', size=12):
    font_id = 1
    blf.size(font_id, int(size * _hud_scale(context)))
    return Vector(blf.dimensions(font_id, text))


def _draw_label(context, title='', coords=None, size=12, color=WHITE, alpha=1.0, center=True):
    if coords is None:
        region = context.region
        width = region.width / 2
        height = region.height / 2
    else:
        width, height = coords[0], coords[1]

    scale = _hud_scale(context)
    font_id = 1
    blf.size(font_id, int(size * scale))
    blf.color(font_id, *color, alpha)

    if center:
        dims = blf.dimensions(font_id, title)
        blf.position(font_id, width - (dims[0] / 2), height, 0)
    else:
        blf.position(font_id, width, height, 0)

    blf.draw(font_id, title)
    return Vector(blf.dimensions(font_id, title))


def _draw_point_3d(co, color=WHITE, size=5, alpha=0.8):
    gpu.state.depth_test_set('NONE')
    gpu.state.blend_set('ALPHA')
    gpu.state.point_size_set(size)
    shader = gpu.shader.from_builtin(UNIFORM_SHADER)
    shader.bind()
    shader.uniform_float("color", (*color, alpha))
    batch = batch_for_shader(shader, 'POINTS', {"pos": [co]})
    batch.draw(shader)


def _draw_points_3d(batch, color=WHITE, size=6, alpha=0.3):
    gpu.state.depth_test_set('LESS_EQUAL')
    gpu.state.blend_set('ALPHA')
    gpu.state.point_size_set(size)
    shader = gpu.shader.from_builtin(UNIFORM_SHADER)
    shader.bind()
    shader.uniform_float("color", (*color, alpha))
    batch.draw(shader)


def _draw_vector_3d(vector, origin, color=WHITE, width=1, alpha=1.0):
    coords = [origin, origin + vector]
    colors = [(*color, alpha), (*color, alpha)]
    gpu.state.depth_test_set('NONE')
    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('POLYLINE_SMOOTH_COLOR')
    shader.bind()
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("viewportSize", gpu.state.scissor_get()[2:])
    batch = batch_for_shader(shader, 'LINES', {"pos": coords, "color": colors})
    batch.draw(shader)


def _zoom_factor(context, depth_location, scale=10, ignore_obj_scale=False):
    center = Vector((context.region.width / 2, context.region.height / 2))
    offset = center + Vector((scale, 0))
    center_3d = region_2d_to_location_3d(context.region, context.region_data, center, depth_location)
    offset_3d = region_2d_to_location_3d(context.region, context.region_data, offset, depth_location)
    zoom_factor = (center_3d - offset_3d).length
    if context.active_object and not ignore_obj_scale:
        mx = context.active_object.matrix_world.to_3x3()
        zoom_vector = mx.inverted_safe() @ Vector((zoom_factor, 0, 0))
        zoom_factor = zoom_vector.length
    return zoom_factor


def _is_hyper_bevel(obj):
    return getattr(obj, 'HC', False) and getattr(obj.HC, 'ishyperbevel', False)


def _navigation_passthrough(event):
    return (
        event.type in {'MIDDLEMOUSE'}
        or event.type.startswith('NDOF')
        or (event.alt and event.type in {'LEFTMOUSE', 'RIGHTMOUSE'} and event.value == 'PRESS')
    )


def _get_flick_direction(op, context, locked_axes):
    def influence(axis_data):
        return axis_data['dot'] * 2 + axis_data['weight']

    origin_2d = location_3d_to_region_2d(
        context.region,
        context.region_data,
        op.init_mouse_3d,
        default=Vector((context.region.width / 2, context.region.height / 2)),
    )
    axes_2d = {}

    for direction, axis in op.axes.items():
        _, axis_name = direction.split('_')
        if axis_name not in locked_axes:
            continue
        axis_2d = location_3d_to_region_2d(
            context.region,
            context.region_data,
            op.init_mouse_3d + axis,
            default=origin_2d,
        )
        delta = axis_2d - origin_2d
        if not delta.length:
            continue
        axes_2d[direction] = {'axis': delta.normalized(), 'dot': 0.0, 'length': delta.length, 'weight': 1.0}

    if not axes_2d:
        return None

    max_length = max(d['length'] for d in axes_2d.values())
    flick_dir = op.flick_vector.xy.normalized()

    for data in axes_2d.values():
        data['weight'] = data['length'] / max_length
        data['dot'] = data['axis'].dot(flick_dir)

    return max(axes_2d.items(), key=lambda item: influence(item[1]))[0]


_LATERAL_VG_SUFFIXES = (
    ('.L', '.R'), ('.R', '.L'),
    ('_L', '_R'), ('_R', '_L'),
    ('.l', '.r'), ('.r', '.l'),
    ('_l', '_r'), ('_r', '_l'),
)


def _paired_vertex_group_name(name):
    """Return the L/R counterpart name (Blender-style .L/.R suffix)."""
    for left, right in _LATERAL_VG_SUFFIXES:
        if name.endswith(left):
            return name[:-len(left)] + right
    return None


def _vg_lateral_side(name):
    """Return 'L' or 'R' if name uses a lateral suffix, else None."""
    for left, right in _LATERAL_VG_SUFFIXES:
        if name.endswith(left):
            return 'L'
        if name.endswith(right):
            return 'R'
    return None


def _source_dest_vg_for_flick(vg_a, vg_b, flick_direction):
    """Copy toward flick: +X flick writes onto +X-side group from -X-side (.L is +X, .R is -X)."""
    flick_dir, _ = flick_direction.split('_', 1)
    toward_positive = flick_dir == 'POSITIVE'

    side_a = _vg_lateral_side(vg_a.name)
    side_b = _vg_lateral_side(vg_b.name)

    if side_a == 'L' and side_b == 'R':
        pos_vg, neg_vg = vg_a, vg_b
    elif side_a == 'R' and side_b == 'L':
        pos_vg, neg_vg = vg_b, vg_a
    else:
        return (vg_a, vg_b) if toward_positive else (vg_b, vg_a)

    if toward_positive:
        return neg_vg, pos_vg
    return pos_vg, neg_vg


def _vg_weights_snapshots(mesh, *groups):
    """Return a {vert_index: weight} dict of the assigned vertices for each group."""
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh, face_normals=False, vertex_normals=False)
        deform = bm.verts.layers.deform.active
        if deform is None:
            return [{} for _ in groups]
        weights = [vert[deform] for vert in bm.verts]
        return [{i: group[index] for i, group in enumerate(weights) if index in group}
                for index in (vg.index for vg in groups)]
    finally:
        bm.free()


def _assign_weights(vg, weights):
    # One call per distinct weight. Painted groups repeat 0 and 1 heavily.
    by_weight = {}
    for index, weight in weights:
        by_weight.setdefault(weight, []).append(index)
    for weight, indices in by_weight.items():
        vg.add(indices, weight, 'REPLACE')


def _apply_vg_snapshot(vg, mesh, snapshot):
    """Replace all weights in vg with those from snapshot."""
    vg.remove(list(range(len(mesh.vertices))))
    _assign_weights(vg, snapshot.items())


def _vertex_group_mirror_op(use_topology):
    """Same as Object Data > Vertex Groups specials menu mirror entries."""
    result = bpy.ops.object.vertex_group_mirror(
        mirror_weights=True,
        flip_group_names=False,
        all_groups=False,
        use_topology=use_topology,
    )
    if 'FINISHED' not in result:
        raise RuntimeError("Blender could not mirror the active vertex group")


def _paint_mask(mesh):
    """Return a per-vertex bool array of the paint mask, or None without one."""
    if mesh.use_paint_mask:
        totals = _read_array(mesh.polygons, 'loop_total', np.int32)
        corners = _read_array(mesh.loops, 'vertex_index', np.int32)
        mask = np.zeros(len(mesh.vertices), bool)
        mask[corners[np.repeat(_read_array(mesh.polygons, 'select', bool), totals)]] = True
        return mask
    if mesh.use_paint_mask_vertex:
        return _read_array(mesh.vertices, 'select', bool)
    return None


@contextmanager
def _weight_destinations(mesh, mask):
    # Blender 4.0 honors a vertex mask for one-way mirroring. Convert the
    # input to that form temporarily, including a mask painted on faces.
    vertex_mask, face_mask = mesh.use_paint_mask_vertex, mesh.use_paint_mask
    selected = _read_array(mesh.vertices, 'select', bool)
    faces = _read_array(mesh.polygons, 'select', bool) if face_mask else None
    try:
        if not vertex_mask:
            mesh.use_paint_mask_vertex = True
        mesh.vertices.foreach_set('select', mask)
        yield
    finally:
        if not vertex_mask:
            mesh.use_paint_mask_vertex = False
        if face_mask:
            mesh.use_paint_mask = True
            mesh.polygons.foreach_set('select', faces)
        mesh.vertices.foreach_set('select', selected)


def _mirror_vg_to_paired(obj, source_vg, dest_vg, use_topology):
    """Copy source assignments to the destination, then mirror the destination in place."""
    mesh = obj.data
    orig_active = obj.vertex_groups.active_index
    before, source = _vg_weights_snapshots(mesh, dest_vg, source_vg)
    try:
        obj.vertex_groups.active_index = dest_vg.index
        _apply_vg_snapshot(dest_vg, mesh, source)
        mask = _paint_mask(mesh)
        if mask is None:
            _vertex_group_mirror_op(use_topology)
        else:
            with _weight_destinations(mesh, mask):
                _vertex_group_mirror_op(use_topology)
            # The destination was seeded with the source so Blender could use
            # its topology map. Restore destination assignments outside the mask.
            unselected = np.flatnonzero(~mask).tolist()
            dest_vg.remove(unselected)
            _assign_weights(dest_vg, ((i, before[i]) for i in unselected if i in before))
    except Exception:
        _apply_vg_snapshot(dest_vg, mesh, before)
        raise
    finally:
        obj.vertex_groups.active_index = orig_active


def _mirror_vg_directional(obj, use_topology, symdir, threshold):
    mesh = obj.data
    mask = _paint_mask(mesh)
    sign = 1 if symdir == 'POSITIVE' else -1
    x = _read_array(mesh.vertices, 'co', np.float32, 3)[:, 0].astype(np.float64)
    dest = (sign * x < 0) & (np.abs(x) >= threshold)
    if mask is not None:
        dest &= mask
    with _weight_destinations(mesh, dest):
        _vertex_group_mirror_op(use_topology)


def _add_vgroup(obj, name, vert_ids, weight=1.0):
    vgroup = obj.vertex_groups.new(name=name)
    if vert_ids:
        vgroup.add(vert_ids, weight, 'ADD')
    return vgroup


def _add_normal_transfer_mod(obj, source, vgroup_name):
    mod = obj.modifiers.new("SymmetrizePlusNormalXfer", 'DATA_TRANSFER')
    mod.object = source
    mod.use_loop_data = True
    mod.loop_mapping = 'POLYINTERP_NEAREST'
    mod.vertex_group = vgroup_name
    mod.data_types_loops = {'CUSTOM_NORMAL'}
    mod.show_expanded = False
    mod.show_in_editmode = True
    mod.use_object_transform = False
    if bpy.app.version < (4, 1, 0):
        obj.data.use_auto_smooth = True
    return mod


def _normal_transfer_from_obj(active, source, vert_ids):
    active_index = active.vertex_groups.active_index
    group = _add_vgroup(active, "SymmetrizePlusNormalXfer", vert_ids)
    group_name = group.name
    try:
        mod = _add_normal_transfer_mod(active, source, group_name)
        name = mod.name
        try:
            if 'FINISHED' not in bpy.ops.object.modifier_apply(modifier=name):
                raise RuntimeError("Blender could not apply the seam normal transfer")
        finally:
            if leftover := active.modifiers.get(name):
                active.modifiers.remove(leftover)
    finally:
        if leftover_group := active.vertex_groups.get(group_name):
            active.vertex_groups.remove(leftover_group)
        if active_index >= 0:
            active.vertex_groups.active_index = active_index


# --- MESHmachine symmetrize core (ported) -------------------------------------

def _excluded_vertices(bm, obj, group_name):
    group = obj.vertex_groups.get(group_name) if group_name else None
    deform = bm.verts.layers.deform.active
    if group is None or deform is None:
        return set()
    group_index = group.index
    return {vert for vert in bm.verts if group_index in vert[deform]}


def _select_affected_vertices(context, bm, vertices):
    visible = [vert for vert in vertices if not vert.hide]
    if not visible:
        return

    if context.tool_settings.mesh_select_mode[:] != (True, False, False):
        bpy.ops.mesh.select_mode(type='VERT')
    # Flushing in Vertex Select rebuilds the edge and face selection.
    for vert in filter(attrgetter('select'), bm.verts):
        vert.select = False
    bm.select_history.clear()
    for vert in visible:
        vert.select = True
    bm.select_flush_mode()


def _symmetrize_region(bm, excluded, direction, threshold, partial):
    # Deleting a vertex also deletes its incident topology, even when that
    # topology wasn't passed to the operator. Keep the whole group boundary.
    protected = excluded.copy()
    for vert in excluded:
        protected.update(edge.other_vert(vert) for edge in vert.link_edges)
        protected.update(neighbor for face in vert.link_faces for neighbor in face.verts)

    if not partial:
        if protected:
            edges = {edge for vert in protected for edge in vert.link_edges}
            faces = {face for vert in protected for face in vert.link_faces}
            geometry = [*filterfalse(protected.__contains__, bm.verts),
                        *filterfalse(edges.__contains__, bm.edges),
                        *filterfalse(faces.__contains__, bm.faces)]
        else:
            geometry = [*bm.verts, *bm.edges, *bm.faces]
    else:
        is_selected = attrgetter('select')
        geometry = [vert for vert in filter(is_selected, bm.verts) if vert not in protected]
        eligible = set(geometry)
        for elements in (bm.edges, bm.faces):
            geometry.extend(elem for elem in filter(is_selected, elements) if eligible.issuperset(elem.verts))
    if not geometry:
        return (), (), ()

    side, axis = direction.split('_')
    bmesh_direction = ('-' if side == 'NEGATIVE' else '') + axis
    result = bmesh.ops.symmetrize(bm, input=geometry, direction=bmesh_direction, dist=threshold)
    geometry = result['geom']
    # Blender leaves the new faces and edges beside the center seam out of its
    # result. Every mirrored vertex is new, so whatever touches one is too.
    axis_index = "XYZ".index(axis)
    sign = 1 if side == 'POSITIVE' else -1
    known = set(geometry)
    mirrored = [vert for vert in geometry
                if isinstance(vert, bmesh.types.BMVert)
                and (offset := sign * vert.co[axis_index]) < 0 and -offset >= threshold]
    for links in ('link_edges', 'link_faces'):
        omitted = dict.fromkeys(filterfalse(known.__contains__, chain.from_iterable(map(attrgetter(links), mirrored))))
        geometry.extend(omitted)
    for elem in geometry if partial else filter(attrgetter('select'), geometry):
        elem.select = partial
    parts = {bmesh.types.BMVert: [], bmesh.types.BMEdge: [], bmesh.types.BMFace: []}
    for kind, elements in groupby(geometry, type):
        parts[kind].extend(elements)
    verts, edges, faces = parts.values()
    return verts, edges, faces


@contextmanager
def _active_object_mode(obj):
    # Mesh RNA and modifier application require Object Mode. Restore the
    # original multi-object Edit Mode membership after writing custom normals.
    context = bpy.context
    editing = list(context.objects_in_mode)
    selected = list(context.selected_objects)
    bpy.ops.object.mode_set(mode='OBJECT')
    try:
        for other in selected:
            if other != obj:
                other.select_set(False)
        yield
    finally:
        if obj.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for other in editing:
            other.select_set(True)
        bpy.ops.object.mode_set(mode='EDIT')
        for other in selected:
            if other not in editing:
                other.select_set(True)


def _seam_edges(edges, center):
    """Return the edges, in order, whose vertices all lie on the center seam."""
    seam = set(center)
    inside = {edge for vert in center for edge in vert.link_edges if edge.other_vert(vert) in seam}
    return list(filter(inside.__contains__, edges))


def _mirror_corner_normals(mesh, normals, partners, original_ids, face_ids, axis_index):
    """Copy normals from the faces of original vertices to their mirrored faces.

    A split normal belongs to a face corner. Match the reflected face first,
    then the corresponding corner within that face.
    """
    corner_verts = _read_array(mesh.loops, 'vertex_index', np.int32)
    starts = _read_array(mesh.polygons, 'loop_start', np.int32)[face_ids]
    totals = _read_array(mesh.polygons, 'loop_total', np.int32)[face_ids]
    if not len(face_ids):
        return

    # Flat corner list of the processed faces, with each corner's row in face_ids.
    rows = np.repeat(np.arange(len(face_ids)), totals)
    firsts = np.cumsum(totals) - totals
    corners = np.arange(len(rows)) - firsts[rows] + starts[rows]
    verts = corner_verts[corners]
    targets = partners[verts]

    # Summing a scrambled index per vertex (SplitMix64) gives a face key that
    # ignores winding.
    keys = np.arange(1, len(partners) + 1, dtype=np.uint64) * np.uint64(0x9E3779B97F4A7C15)
    keys = (keys ^ (keys >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    keys = (keys ^ (keys >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    keys ^= keys >> np.uint64(31)
    face_keys = np.add.reduceat(keys[verts], firsts)
    target_keys = np.add.reduceat(keys[targets], firsts)
    order = np.argsort(face_keys, kind='stable')
    sorted_keys = face_keys[order]

    def lookup(wanted):
        # The last of several faces sharing the same vertices wins.
        slots = np.searchsorted(sorted_keys, wanted, side='right') - 1
        return np.where((slots >= 0) & (sorted_keys[slots] == wanted), order[slots], -1)

    is_original = np.zeros(len(partners), bool)
    is_original[original_ids] = True
    target_rows = lookup(target_keys)
    usable = (np.logical_or.reduceat(is_original[verts], firsts)
              & np.logical_and.reduceat(targets >= 0, firsts)
              & (target_rows >= 0) & (totals[target_rows] == totals)
              & (lookup(face_keys) == np.arange(len(face_ids))))

    # Find the target corners by face and vertex. A face uses a vertex once.
    corner_keys = rows * len(partners) + verts
    corner_order = np.argsort(corner_keys)
    sorted_corners = corner_keys[corner_order]
    selected = usable[rows]
    wanted = target_rows[rows[selected]] * len(partners) + targets[selected]
    slots = np.minimum(np.searchsorted(sorted_corners, wanted), len(sorted_corners) - 1)
    found = sorted_corners[slots] == wanted
    mirrored = normals[corners[selected][found]]
    mirrored[:, axis_index] *= -1
    normals[corners[corner_order[slots[found]]]] = mirrored


def symmetrize_mesh(obj, data):
    bm = bmesh.from_edit_mesh(obj.data)
    excluded = _excluded_vertices(bm, obj, data.get('exclude_vertex_group', ''))
    is_normal_mirror = data['mirror_custom_normals'] and not (data['remove'] or data['partial'])
    fix_center = is_normal_mirror and data['fix_center'] and not excluded
    source = None
    try:
        if fix_center and data['fix_center_method'] == 'TRANSFER':
            obj.update_from_editmode()
            source = bpy.data.objects.new("SymmetrizePlusNormalSource", obj.data.copy())
            source.matrix_world = obj.matrix_world
            if bpy.app.version < (4, 1, 0):
                source.data.use_auto_smooth = True
        return _symmetrize_mesh_region(obj, bm, excluded, data, is_normal_mirror, fix_center, source)
    finally:
        if source:
            source_mesh = source.data
            bpy.data.objects.remove(source, do_unlink=True)
            if not source_mesh.users:
                bpy.data.meshes.remove(source_mesh)


def _symmetrize_mesh_region(obj, bm, excluded, data, is_normal_mirror, fix_center, normal_source_obj):
    direction = data['direction']
    threshold = data['threshold']
    partial = data['partial']
    remove = data['remove']
    remove_redundant_center = data['remove_redundant_center']
    redundant_threshold = data['redundant_threshold']
    uv_offset = data['uv_offset']
    mirror_vertex_groups = data['mirror_vertex_groups']
    custom_normal_method = data['custom_normal_method']
    fix_center_method = data['fix_center_method']
    clear_sharps = data['clear_sharps']

    symdir, axis = direction.split('_')
    verts, edges, faces = _symmetrize_region(bm, excluded, direction, threshold, partial)
    if not verts:
        return dict(original=[], mirror=[], center=[], custom_normal=False)
    axis_index = "XYZ".index(axis)
    sign = 1 if symdir == 'POSITIVE' else -1
    original, mirror, center = [], [], []
    for vert in verts:
        side = sign * vert.co[axis_index]
        if abs(side) < threshold or side == 0:
            vert.co[axis_index] = 0
            center.append(vert)
        elif side > 0:
            original.append(vert)
        else:
            mirror.append(vert)

    if obj.data.uv_layers and (uv_offset.x or uv_offset.y):
        mirrored = set(mirror)
        layers = list(bm.loops.layers.uv.values())
        for face in faces:
            if not mirrored.isdisjoint(face.verts):
                for loop in face.loops:
                    for layer in layers:
                        # The vector wraps the loop's data, so this edits it in place.
                        uv = loop[layer].uv
                        uv += uv_offset

    if not is_normal_mirror:
        deform = bm.verts.layers.deform.active
        if deform and not mirror_vertex_groups:
            for vert in mirror + center:
                vert[deform].clear()
        if remove:
            bmesh.ops.delete(bm, geom=mirror, context='VERTS')
        elif remove_redundant_center:
            bm.normal_update()
            redundant = [edge for edge in _seam_edges(edges, center) if edge.is_manifold
                         and round(edge.calc_face_angle(), 5) <= redundant_threshold]
            if redundant:
                bmesh.ops.dissolve_edges(bm, edges=redundant, use_verts=not excluded and not partial,
                                         use_face_split=False)

    bm.verts.index_update()
    sides = tuple([v.index for v in side if v.is_valid] for side in (original, mirror, center))
    if is_normal_mirror:
        if fix_center and clear_sharps:
            for edge in _seam_edges(edges, center):
                edge.smooth = True
        bm.faces.index_update()
        processed_faces = np.unique(np.array([face.index for face in faces], np.intp))
    bmesh.update_edit_mesh(obj.data)
    result = dict(original=sides[0], mirror=sides[1], center=sides[2], custom_normal=is_normal_mirror)
    if not is_normal_mirror:
        return result

    with _active_object_mode(obj):
        if bpy.app.version < (4, 1, 0) and not obj.data.use_auto_smooth:
            obj.data.use_auto_smooth = True

        if bpy.app.version < (4, 1, 0):
            obj.data.calc_normals_split()

        mesh = obj.data
        if bpy.app.version >= (4, 1, 0):
            normals = _read_array(mesh.corner_normals, 'vector', np.float32, 3)
        else:
            normals = _read_array(mesh.loops, 'normal', np.float32, 3)
        # Round like Vector.normalized(). Blender's encoding amplifies tiny differences.
        lengths = np.sqrt(np.square(normals.astype(np.float64)).sum(axis=1)).astype(np.float32)
        normals *= (1 / np.where(lengths > 0, lengths, np.float32(1)))[:, None]

        original_ids, mirror_ids, center_ids = sides
        partners = np.full(len(mesh.vertices), -1, np.intp)
        if custom_normal_method == "INDEX" and not excluded:
            count = min(len(original_ids), len(mirror_ids))
            partners[sorted(original_ids)[:count]] = sorted(mirror_ids)[:count]
        else:
            coordinates = _read_array(mesh.vertices, 'co', np.float32, 3)
            lookup = dict(zip(map(tuple, coordinates[mirror_ids].tolist()), mirror_ids))
            coordinates[:, axis_index] *= -1
            reflected = map(tuple, coordinates[original_ids].tolist())
            partners[original_ids] = [lookup.get(position, -1) for position in reflected]
        partners[center_ids] = center_ids
        _mirror_corner_normals(mesh, normals, partners, original_ids, processed_faces, axis_index)

        seam = fix_center and bool(center_ids)
        if seam and fix_center_method == 'CLEAR':
            # Zero vectors ask Blender to reuse the current corner normals.
            # Clear the existing custom layer first so those normals are automatic.
            bpy.ops.mesh.customdata_custom_splitnormals_clear()
            in_seam = np.zeros(len(mesh.vertices), bool)
            in_seam[center_ids] = True
            normals[in_seam[_read_array(mesh.loops, 'vertex_index', np.int32)]] = 0
        mesh.normals_split_custom_set(normals.tolist())
        if seam and fix_center_method == 'TRANSFER':
            _normal_transfer_from_obj(obj, normal_source_obj, center_ids)
    return result


# --- object props + flick operator --------------------------------------------

class SymmetrizePlusProps(bpy.types.PropertyGroup):
    lock_x: BoolProperty(name="Allow X", default=True)
    lock_y: BoolProperty(name="Allow Y", default=True)
    lock_z: BoolProperty(name="Allow Z", default=True)


class SymmetrizePlusPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    flick_distance: IntProperty(
        name="Flick Distance",
        default=FLICK_DISTANCE_DEFAULT,
        min=20,
        max=1000,
    )
    modal_hud_scale: FloatProperty(name="HUD Scale", default=1.0, min=0.5, max=10.0)
    modal_hud_timeout: FloatProperty(
        name="Timeout",
        description="Flash overlay duration factor (like MESHmachine)",
        default=1.0,
        min=0.5,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "flick_distance")
        layout.prop(self, "modal_hud_scale")
        layout.prop(self, "modal_hud_timeout")


def _locked_axes(obj):
    sp = obj.symmetrize_plus
    axes = []
    if sp.lock_x:
        axes.append('X')
    if sp.lock_y:
        axes.append('Y')
    if sp.lock_z:
        axes.append('Z')
    return axes


def _flick_axes(obj, weight_paint=False, sculpt_mode=False):
    if weight_paint or sculpt_mode:
        return ['X']
    return _locked_axes(obj)


def _ensure_default_lock(obj):
    sp = obj.symmetrize_plus
    if not any((sp.lock_x, sp.lock_y, sp.lock_z)):
        sp.lock_x = sp.lock_y = sp.lock_z = True


def _can_symmetrize_shape_keys(obj):
    sk = getattr(obj.data, "shape_keys", None)
    if not sk:
        return False
    active_kb = obj.active_shape_key
    if not active_kb:
        return False
    return active_kb != sk.reference_key


def _find_shape_key_updates(vertices, basis, coordinates, axis, source_sign, threshold, partial, *,
                            center_distance=None, excluded=()):
    """Return (vertex, coordinate) updates that mirror a shape key's deformation.

    basis and coordinates are (n, 3) single-precision arrays in vertex order.
    """
    if not len(vertices):
        return []
    # Compare in double precision. NumPy would round the limits to the array's type.
    offsets = basis[:, axis].astype(np.float64)
    on_source = ~(source_sign * offsets < 0)
    on_target = ~(source_sign * offsets > 0)
    moved = (coordinates != basis).any(axis=1)
    partners = MirrorPartners(basis, axis, threshold)

    def keep(indices, *, source=False):
        """Return the indices that are visible, not excluded, and selected if a source needs to be."""
        return np.array([
            index for index, vertex in zip(indices.tolist(), map(vertices.__getitem__, indices.tolist()))
            if not vertex.hide and vertex not in excluded and (not (source and partial) or vertex.select)
        ], np.intp)

    # A pair where neither vertex deforms already matches. Start from the moved
    # vertices and look up the sources of those on the target side.
    is_source = moved & on_source
    found = partners(np.flatnonzero(moved & on_target))
    is_source[found[found >= 0]] = True
    is_source &= on_source

    snapped = np.empty(0, np.intp)
    if center_distance is not None:
        near = np.abs(offsets) <= center_distance
        checked = np.flatnonzero(near & (is_source | (coordinates[:, axis] != 0)))
        # Check for an opposite-side candidate even when the vertex itself is nearer.
        has_partner = partners.has_exact[checked] & (offsets[checked] != 0)
        for slot in np.flatnonzero(~has_partner & (offsets[checked] != 0)).tolist():
            index = checked[slot]
            offset = float(offsets[index])
            has_partner[slot] = any(
                offset * position[axis] < 0 and distance < threshold
                for position, _, distance in partners.tree.find_range(partners.reflected[index].tolist(), threshold)
            )
        unpaired = checked[~has_partner]
        is_source[unpaired] = False
        snapped = keep(unpaired[coordinates[unpaired, axis] != 0], source=True)
    snapped_coordinates = coordinates[snapped]
    snapped_coordinates[:, axis] = 0

    sources = keep(np.flatnonzero(is_source), source=True)
    targets = partners(sources)
    paired = targets >= 0
    sources, targets = sources[paired], targets[paired]
    centered = targets == sources
    paired = centered | (on_target[targets] & (partners(targets) == sources))
    sources, targets, centered = sources[paired], targets[paired], centered[paired]

    delta = coordinates[sources] - basis[sources]
    delta[:, axis] *= -1
    expected = basis[targets] + delta
    # A self-mirrored vertex has no deformation along the mirror axis.
    expected[centered] = coordinates[sources[centered]]
    expected[centered, axis] = basis[sources[centered], axis]

    difference = coordinates[targets] - expected
    difference *= difference
    x, y, z = difference.astype(np.float64).T
    changed = np.flatnonzero(z + y + x > threshold * threshold)
    changed = changed[np.isin(targets[changed], keep(targets[changed]))]

    order = np.argsort(np.concatenate((snapped, sources[changed])), kind='stable')
    indices = np.concatenate((snapped, targets[changed]))[order]
    expected = np.concatenate((snapped_coordinates, expected[changed]))[order]
    return list(zip(map(vertices.__getitem__, indices.tolist()), expected.tolist()))


def _poll(context):
    obj = context.active_object
    return obj and obj.type == 'MESH' and context.mode in SUPPORTED_MODES


class MESH_OT_symmetrize_plus_draw(bpy.types.Operator):
    bl_idname = "mesh.symmetrize_plus_draw"
    bl_label = "Draw Symmetrize Flash"
    bl_options = {'INTERNAL'}

    time: FloatProperty(default=1.0)
    alpha: FloatProperty(default=0.3, min=0.1, max=1.0)
    normal_offset = 0.002

    def invoke(self, context, event):
        return self.execute(context)

    def execute(self, context):
        obj = context.active_object
        mx = obj.matrix_world
        offset = sum(obj.dimensions) / 3 * self.normal_offset
        indices = _flash_draw['indices']
        mesh = bmesh.from_edit_mesh(obj.data)
        mesh.verts.ensure_lookup_table()

        verts = [mesh.verts[i] for i in indices]
        coords = np.array([vert.co[:] for vert in verts], np.float32).reshape(-1, 3)
        if offset:
            coords += np.array([vert.normal[:] for vert in verts], np.float32).reshape(-1, 3) * offset
        matrix = np.array(mx, np.float32)
        self.coords = coords @ matrix[:3, :3].T + matrix[:3, 3]
        self.batch = None
        self.remove = _flash_draw['remove']
        if self.remove:
            self.color = RED
        elif _flash_draw['custom_normals']:
            self.color = NORMAL_COLOR
        else:
            self.color = WHITE

        self._timer_start = time.time()
        self._timer_duration = self.time * _pref('modal_hud_timeout', 1.0)
        self.area = context.area

        self._handler = bpy.types.SpaceView3D.draw_handler_add(
            self.draw_VIEW3D, (context,), 'WINDOW', 'POST_VIEW'
        )
        self._timer = context.window_manager.event_timer_add(0.05, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def draw_VIEW3D(self, context):
        if context.area != self.area:
            return
        elapsed = time.time() - self._timer_start
        progress = max(0.0, 1.0 - elapsed / self._timer_duration)
        alpha = progress * self.alpha * (10.0 if self.remove else 1.0)
        if self.batch is None:
            # The points stay fixed while the flash fades. Upload them once.
            shader = gpu.shader.from_builtin(UNIFORM_SHADER)
            self.batch = batch_for_shader(shader, 'POINTS', {"pos": self.coords})
        _draw_points_3d(self.batch, self.color, alpha=alpha)

    def modal(self, context, event):
        if context.area:
            context.area.tag_redraw()
        else:
            self._finish()
            return {'FINISHED'}

        if time.time() - self._timer_start >= self._timer_duration:
            self._finish()
            return {'FINISHED'}

        return {'PASS_THROUGH'}

    def _finish(self):
        wm = bpy.context.window_manager
        if getattr(self, '_timer', None):
            wm.event_timer_remove(self._timer)
        if getattr(self, '_handler', None):
            bpy.types.SpaceView3D.draw_handler_remove(self._handler, 'WINDOW')


class MESH_OT_symmetrize_plus_flick(bpy.types.Operator):
    """MESHmachine-style symmetrize flick gizmo"""
    bl_idname = "mesh.symmetrize_plus_flick"
    bl_label = "Symmetrize Plus"
    bl_description = "Symmetrize mesh or mirror vertex group weights (MESHmachine-style flick)"
    bl_options = {'REGISTER', 'UNDO'}

    has_custom_normals: BoolProperty(default=False)
    has_vertex_groups: BoolProperty(default=False)
    has_uvs: BoolProperty(default=False)

    passthrough = None

    axis: EnumProperty(items=AXIS_ITEMS, default='X')
    direction: EnumProperty(items=DIRECTION_ITEMS, default='POSITIVE')
    flick_direction: StringProperty(default="")

    threshold: FloatProperty(default=0.0001)
    partial: BoolProperty(default=False)
    remove: BoolProperty(default=False)
    keep_affected_selected: BoolProperty(
        name="Keep Affected Vertices Selected",
        description="In Edit Mode, select the mirrored vertices and center seam, or the vertices changed on the active shape key",
        default=False,
    )
    remove_redundant_center: BoolProperty(default=True)
    redundant_threshold: FloatProperty(default=0.05, min=0, max=1, step=0.1)

    mirror_custom_normals: BoolProperty(default=True)
    custom_normal_method: EnumProperty(items=CUSTOM_NORMAL_METHOD_ITEMS, default='INDEX')
    fix_center: BoolProperty(default=False)
    fix_center_method: EnumProperty(items=FIX_CENTER_METHOD_ITEMS, default='CLEAR')
    clear_sharps: BoolProperty(default=True)

    mirror_vertex_groups: BoolProperty(default=False)
    offset_uvs: BoolProperty(default=True)
    uv_offset: IntVectorProperty(default=(1, 0), size=2, min=-100, max=100)

    use_topology: BoolProperty(
        name="Topology Mirror",
        default=False,
        description="Use Mirror Vertex Group (Topology); off uses Mirror Vertex Group",
    )
    mirror_paired_bones: BoolProperty(
        name="Mirror to Paired Bone",
        default=False,
        description="Mirror weights from the active .L/.R vertex group into its paired group (e.g. Bone.L → Bone.R)",
    )
    shape_keys: BoolProperty(
        name="Shape Keys",
        default=False,
        description="Mirror asymmetric deformation on the active shape key using Basis vertex pairs",
    )
    snap_shape_key_center: BoolProperty(
        name="Snap Centerline",
        default=False,
        description="Snap unpaired vertices near the Basis centerline to the mirror plane on the active shape key",
    )
    shape_key_center_distance: FloatProperty(
        name="Center Distance",
        description="Maximum distance from the mirror plane in Basis local coordinates",
        default=0.001,
        min=0.0,
        precision=4,
        step=0.1,
    )
    exclude_vertex_group: StringProperty(
        name="Exclude Vertex Group",
        description="Skip vertices assigned to this group, including zero-weight assignments",
    )

    can_shape_keys: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})
    sculpt_mode: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _poll(context)

    def draw(self, context):
        layout = self.layout
        column = layout.column(align=True)

        row = column.row(align=True)
        if context.mode == 'PAINT_WEIGHT':
            row.label(text="Local X")
        else:
            row.prop(self, "axis", expand=True)
        row.prop(self, "direction", expand=True)

        if context.mode == 'PAINT_WEIGHT':
            column.separator()
            column.prop(self, "use_topology", text="Topology Mirror", toggle=True)
            if self.has_vertex_groups:
                column.separator()
                column.prop(self, "mirror_paired_bones", toggle=True)
            return

        row = column.row(align=True)
        row.prop(self, 'partial', text='Selected' if self.partial else 'All', toggle=True)
        row.prop(self, 'remove', text='Remove' if self.remove else 'Symmetrize', toggle=True)

        if self.can_shape_keys or self.shape_keys:
            column.separator()
            column.prop(self, "shape_keys", toggle=True)

        if context.mode == 'EDIT_MESH' and (self.shape_keys or not self.remove):
            column.prop(self, "keep_affected_selected")

        if self.shape_keys or self.sculpt_mode or context.mode == 'SCULPT':
            column.prop(self, "snap_shape_key_center", toggle=True)
            if self.snap_shape_key_center:
                column.prop(self, "shape_key_center_distance")

        obj = context.active_object
        if obj.vertex_groups or self.exclude_vertex_group:
            column.separator()
            column.prop_search(self, "exclude_vertex_group", obj, "vertex_groups", text="Exclude Vertex Group")

        is_normal_mirror = not self.partial and self.has_custom_normals and self.mirror_custom_normals

        if not self.remove and not self.shape_keys:
            if self.has_uvs:
                column.separator()
                column.prop(self, "offset_uvs", text="Offset UVs", toggle=True)
                if self.offset_uvs:
                    column.row(align=True).prop(self, "uv_offset", text="")

            if not self.partial:
                if not is_normal_mirror:
                    column.separator()
                    column.prop(self, "remove_redundant_center", toggle=True)
                    if self.remove_redundant_center:
                        column.row(align=True).prop(self, "redundant_threshold", text='Threshold', slider=True)
                    if self.has_vertex_groups:
                        column.separator()
                        column.prop(self, "mirror_vertex_groups", text="Mirror Vertex Groups", toggle=True)

                if self.has_custom_normals:
                    column.separator()
                    if self.mirror_custom_normals:
                        box = column.box()
                        col = box.column()
                        col.prop(self, "mirror_custom_normals", toggle=True)
                        b = col.box()
                        b.label(text="Custom Normal Pairing Method")
                        b.row().prop(self, "custom_normal_method", expand=True)
                        col.separator()
                        col.prop(self, "fix_center")
                        if self.fix_center:
                            bb = col.box()
                            bb.row().label(text="Fix Center Method")
                            bb.row().prop(self, "clear_sharps")
                            bb.row().prop(self, "fix_center_method", expand=True)
                    else:
                        column.prop(self, "mirror_custom_normals", toggle=True)

    def invoke(self, context, event):
        self.active = context.active_object
        self.weight_paint = context.mode == 'PAINT_WEIGHT'
        self.sculpt_mode = context.mode == 'SCULPT'
        self.repeat_operation = _restore_operation_settings(self, context.mode)
        self.repeat_weight_directional = self.weight_paint and self.repeat_operation and bool(self.flick_direction)

        if self.sculpt_mode:
            if not _can_symmetrize_shape_keys(self.active):
                self.report({'WARNING'}, "Select a shape key other than the basis")
                return {'CANCELLED'}
            self.shape_keys = True
            self.partial = False
            self.remove = False

        self.has_custom_normals = self.active.data.has_custom_normals
        self.has_vertex_groups = bool(self.active.vertex_groups)
        self.has_uvs = bool(self.active.data.uv_layers)
        self.can_shape_keys = (
            not self.weight_paint
            and _can_symmetrize_shape_keys(self.active)
        )
        if not self.weight_paint and self.shape_keys:
            self.remove = False

        self.flick_distance = int(_pref('flick_distance', FLICK_DISTANCE_DEFAULT) * _hud_scale(context))

        mx = self.active.matrix_world
        self.mousepos = Vector((event.mouse_region_x, event.mouse_region_y, 0))

        view_origin = region_2d_to_origin_3d(context.region, context.region_data, self.mousepos)
        view_dir = region_2d_to_vector_3d(context.region, context.region_data, self.mousepos)
        self.origin = view_origin + view_dir * 10

        self.is_ctrl = False
        self.is_shift = False
        self.passthrough = None
        self.zoom = _zoom_factor(context, self.origin, scale=self.flick_distance, ignore_obj_scale=True)

        self.init_mouse = self.mousepos.copy()
        self.init_mouse_3d = region_2d_to_location_3d(
            context.region, context.region_data, self.init_mouse, self.origin
        )

        self.flick_vector = self.mousepos - self.init_mouse
        self.flick_direction = ""

        quat = mx.to_quaternion()
        self.axes = {
            'POSITIVE_X': quat @ Vector((1, 0, 0)),
            'NEGATIVE_X': quat @ Vector((-1, 0, 0)),
            'POSITIVE_Y': quat @ Vector((0, 1, 0)),
            'NEGATIVE_Y': quat @ Vector((0, -1, 0)),
            'POSITIVE_Z': quat @ Vector((0, 0, 1)),
            'NEGATIVE_Z': quat @ Vector((0, 0, -1)),
        }
        self.colors = [RED, RED, GREEN, GREEN, BLUE, BLUE]

        _ensure_default_lock(self.active)
        self.init_locked_axes = _locked_axes(self.active)

        _init_status(self, _draw_symmetrize_status(self))
        self.active.select_set(True)

        self.area = context.area
        self.HUD = bpy.types.SpaceView3D.draw_handler_add(self.draw_HUD, (context,), 'WINDOW', 'POST_PIXEL')
        self.VIEW3D = bpy.types.SpaceView3D.draw_handler_add(self.draw_VIEW3D, (context,), 'WINDOW', 'POST_VIEW')

        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def draw_HUD(self, context):
        if context.area != self.area or self.passthrough:
            return

        scale = _hud_scale(context)
        p0 = self.init_mouse

        _draw_line_2d(p0, p0 + self.flick_vector, WHITE, width=1, alpha=0.99)

        color = RED if self.remove else WHITE
        circle_alpha = 0.2 if self.remove else 0.02
        _draw_circle_2d(p0, self.flick_distance, color, width=3, alpha=circle_alpha)

        top_y = p0.y + self.flick_distance
        bottom_y = p0.y - self.flick_distance + (15 * scale)

        if self.sculpt_mode:
            _draw_label(context, 'Shape Keys', (p0.x, top_y), center=True, color=YELLOW, alpha=0.8)
            top_y -= 12 * scale
        elif self.weight_paint:
            _draw_label(context, 'Mirror Weights', (p0.x, top_y), center=True, color=WHITE, alpha=0.8)
            top_y -= 12 * scale
            topo = 'Topology' if self.use_topology else 'Standard'
            tcolor, talpha = (BLUE, 1.0) if self.use_topology else (WHITE, 0.2)
            _draw_label(context, topo, (p0.x, top_y), center=True, color=tcolor, alpha=talpha)
            if self.has_vertex_groups:
                top_y -= 15 * scale
                active_vg = self.active.vertex_groups.active
                paired_name = _paired_vertex_group_name(active_vg.name) if active_vg else None
                has_pair = bool(
                    paired_name and self.active.vertex_groups.get(paired_name)
                )
                mirror_to_paired = self.mirror_paired_bones and has_pair
                paired = 'Paired Bone' if mirror_to_paired else 'Active Group'
                pcolor, palpha = (YELLOW, 1.0) if mirror_to_paired else (WHITE, 0.2)
                _draw_label(context, paired, (p0.x, top_y), center=True, color=pcolor, alpha=palpha)
                top_y -= 15 * scale
        elif not self.sculpt_mode:
            if self.partial:
                _draw_label(context, 'Selected', (p0.x, top_y), center=True, color=color, alpha=1.0)
                top_y -= 15 * scale

            title = 'Remove' if self.remove else 'Symmetrize'
            _draw_label(context, title, (p0.x, top_y), center=True, color=color, alpha=1.0 if self.remove else 0.8)
            top_y -= 12 * scale

        if not self.weight_paint:
            axes = _flick_axes(self.active, sculpt_mode=self.sculpt_mode)
            _draw_label(
                context,
                " ".join(axes) if axes else "None",
                (p0.x, top_y),
                center=True,
                size=10,
                color=WHITE if axes else RED,
                alpha=0.5 if axes else 1.0,
            )

        if self.flick_direction:
            flick_title = self.flick_direction.replace('_', ' ').title()
        elif self.repeat_operation:
            source, target = ('+', '-') if self.direction == 'POSITIVE' else ('-', '+')
            flick_title = f"Repeat {source}{self.axis} to {target}{self.axis}"
            if self.weight_paint and not self.repeat_weight_directional:
                flick_title = "Repeat Mirror"
        else:
            flick_title = "None"
        _draw_label(context, flick_title, (p0.x, bottom_y), center=True, alpha=0.4)

        if self.weight_paint or self.sculpt_mode or self.remove:
            return

        if self.shape_keys:
            bottom_y -= 15 * scale
            _draw_label(context, "Shape Keys", (p0.x, bottom_y), center=True, color=YELLOW, alpha=1.0)
            return

        if not self.remove:
            is_normal_mirror = not self.partial and self.has_custom_normals and self.mirror_custom_normals

            if self.has_uvs:
                bottom_y -= 15 * scale
                title = f"{'Offset' if self.offset_uvs else 'has'} UVs"
                ucolor, ualpha = (BLUE, 1.0) if self.offset_uvs else (WHITE, 0.2)
                dims = _text_dimensions(context, title)
                _draw_label(context, title, (p0.x - dims.x / 2, bottom_y), center=False, color=ucolor, alpha=ualpha)
                if not is_normal_mirror and self.remove_redundant_center:
                    _draw_label(context, " ⚠", (p0.x + dims.x / 2, bottom_y), center=False, size=18, color=YELLOW)

            if not is_normal_mirror:
                if self.remove_redundant_center:
                    bottom_y -= 15 * scale
                    _draw_label(context, "Remove Redundant Center", (p0.x, bottom_y), center=True, color=RED)

                if self.has_vertex_groups:
                    bottom_y -= 15 * scale
                    title = f"{'Mirror' if self.mirror_vertex_groups else 'has'} Vertex Groups"
                    gcolor, galpha = (GREEN, 1.0) if self.mirror_vertex_groups else (WHITE, 0.2)
                    _draw_label(context, title, (p0.x, bottom_y), center=True, color=gcolor, alpha=galpha)

            if self.has_custom_normals:
                bottom_y -= 15 * scale
                title = f"{'Mirror' if self.mirror_custom_normals else 'has'} Custom Normals"
                ncolor, nalpha = (NORMAL_COLOR, 1.0) if self.mirror_custom_normals else (WHITE, 0.2)
                _draw_label(context, title, (p0.x, bottom_y), center=True, color=ncolor, alpha=nalpha)

            if self.can_shape_keys:
                bottom_y -= 15 * scale
                title = "Shape Keys" if self.shape_keys else "has Shape Keys"
                skcolor, skalpha = (YELLOW, 1.0) if self.shape_keys else (WHITE, 0.2)
                _draw_label(context, title, (p0.x, bottom_y), center=True, color=skcolor, alpha=skalpha)

    def draw_VIEW3D(self, context):
        if context.area != self.area:
            return

        axes = _flick_axes(self.active, self.weight_paint, self.sculpt_mode)
        if not axes:
            return

        for direction, axis_vec, color in zip(self.axes.keys(), self.axes.values(), self.colors):
            dir_name, axis_name = direction.split('_')
            if axis_name in axes:
                is_positive = dir_name == 'POSITIVE'
                _draw_vector_3d(
                    axis_vec * self.zoom / 2,
                    self.init_mouse_3d,
                    color=color,
                    width=2 if is_positive else 1,
                    alpha=0.99 if is_positive else 0.3,
                )

        if self.flick_direction:
            tip = self.init_mouse_3d + self.axes[self.flick_direction] * self.zoom / 2 * 1.2
            _draw_point_3d(tip, color=WHITE, size=5, alpha=0.8)

    def modal(self, context, event):
        context.area.tag_redraw()
        self.mousepos = Vector((event.mouse_region_x, event.mouse_region_y, 0))
        self.is_ctrl = event.ctrl
        self.is_shift = event.shift

        sp = self.active.symmetrize_plus
        # Sculpt and Weight Paint always use X. Leave the Edit Mode locks alone there.
        uses_locks = not (self.weight_paint or self.sculpt_mode)
        if uses_locks and not self.is_ctrl and not self.is_shift and not any((sp.lock_x, sp.lock_y, sp.lock_z)):
            sp.lock_x = True

        can_finish = not uses_locks or bool(_locked_axes(self.active))

        events = ['MOUSEMOVE']
        if self.weight_paint:
            events.append('T')
            if self.has_vertex_groups:
                events.append('B')
        elif not self.sculpt_mode:
            events.extend(['X', 'Y', 'Z', 'S', 'P'])
            if self.can_shape_keys or self.shape_keys:
                events.append('K')
            if not self.remove and not self.shape_keys:
                if self.has_uvs:
                    events.append('D')
                is_normal_mirror = not self.partial and self.has_custom_normals and self.mirror_custom_normals
                if not is_normal_mirror:
                    events.append('R')
                    if self.has_vertex_groups:
                        events.append('V')
                if self.has_custom_normals:
                    events.extend(['N', 'C'])

        if self.sculpt_mode or self.shape_keys:
            events.append('C')

        if event.type in events:
            if self.passthrough:
                self.passthrough = False
                self.init_mouse = self.mousepos.copy()
                self.init_mouse_3d = region_2d_to_location_3d(
                    context.region, context.region_data, self.init_mouse, self.origin
                )
                self.zoom = _zoom_factor(
                    context, self.origin, scale=self.flick_distance, ignore_obj_scale=True
                )

            self._update_flick(context)

            if can_finish and self.flick_direction and self.flick_vector.length > self.flick_distance:
                self._apply_flick_direction()
                self.finish()
                return self.execute(context)

            if (
                not self.weight_paint
                and (self.is_shift or self.is_ctrl)
                and event.type in {'X', 'Y', 'Z'}
                and event.value == 'PRESS'
            ):
                if self.is_ctrl:
                    sp.lock_x = event.type == 'X'
                    sp.lock_y = event.type == 'Y'
                    sp.lock_z = event.type == 'Z'
                else:
                    setattr(sp, f'lock_{event.type.lower()}', not getattr(sp, f'lock_{event.type.lower()}'))
                self._update_flick(context)
                _force_ui_update(context)

            elif self.weight_paint and event.type == 'T' and event.value == 'PRESS':
                self.use_topology = not self.use_topology
                _force_ui_update(context)

            elif self.weight_paint and event.type == 'B' and event.value == 'PRESS':
                self.mirror_paired_bones = not self.mirror_paired_bones
                _force_ui_update(context)

            elif (self.sculpt_mode or self.shape_keys) and event.type == 'C' and event.value == 'PRESS':
                self.snap_shape_key_center = not self.snap_shape_key_center
                _force_ui_update(context)

            elif (
                not self.weight_paint
                and not self.sculpt_mode
                and event.type == 'X'
                and event.value == 'PRESS'
                and not (self.is_shift or self.is_ctrl)
            ):
                self.remove = not self.remove
                if self.remove:
                    self.shape_keys = False
                _force_ui_update(context)

            elif (
                not self.weight_paint
                and not self.sculpt_mode
                and (self.can_shape_keys or self.shape_keys)
                and event.type == 'K'
                and event.value == 'PRESS'
            ):
                self.shape_keys = not self.shape_keys
                if self.shape_keys:
                    self.remove = False
                _force_ui_update(context)

            elif not self.weight_paint and not self.sculpt_mode and event.type in {'S', 'P'} and event.value == 'PRESS':
                self.partial = not self.partial
                _force_ui_update(context)

            elif (
                not self.weight_paint
                and not self.shape_keys
                and event.type == 'D'
                and event.value == 'PRESS'
            ):
                self.offset_uvs = not self.offset_uvs
                _force_ui_update(context)

            elif (
                not self.weight_paint
                and not self.shape_keys
                and event.type == 'R'
                and event.value == 'PRESS'
            ):
                self.remove_redundant_center = not self.remove_redundant_center
                _force_ui_update(context)

            elif (
                not self.weight_paint
                and not self.shape_keys
                and event.type == 'V'
                and event.value == 'PRESS'
            ):
                self.mirror_vertex_groups = not self.mirror_vertex_groups
                _force_ui_update(context)

            elif (
                not self.weight_paint
                and not self.shape_keys
                and event.type in {'N', 'C'}
                and event.value == 'PRESS'
            ):
                self.mirror_custom_normals = not self.mirror_custom_normals
                _force_ui_update(context)

        elif _navigation_passthrough(event):
            self.passthrough = True
            return {'PASS_THROUGH'}

        elif can_finish and event.type in {'LEFTMOUSE', 'SPACE'} and event.value == 'PRESS':
            self.finish()
            if self.weight_paint or self.sculpt_mode or self.flick_direction or self.repeat_operation:
                if self.flick_direction:
                    self._apply_flick_direction()
                elif self.repeat_weight_directional:
                    toward = 'NEGATIVE' if self.direction == 'POSITIVE' else 'POSITIVE'
                    self.flick_direction = f"{toward}_{self.axis}"
                elif context.mode == 'EDIT_MESH' and self.axis not in _locked_axes(self.active):
                    self.report({'WARNING'}, "The saved axis is locked. Flick along an enabled axis.")
                    return {'CANCELLED'}
                return self.execute(context)
            return {'CANCELLED'}

        elif event.type in {'RIGHTMOUSE', 'ESC'}:
            self.finish()
            if _locked_axes(self.active) != self.init_locked_axes:
                self._restore_axis_locks()
            _force_ui_update(context)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}

    def _update_flick(self, context):
        self.flick_vector = self.mousepos - self.init_mouse
        minimum = 6 * _hud_scale(context) if self.repeat_operation else 0
        if self.flick_vector.length <= minimum:
            self.flick_direction = ""
            return
        direction = _get_flick_direction(
            self, context, _flick_axes(self.active, self.weight_paint, self.sculpt_mode),
        )
        self.flick_direction = direction or ""

    def _apply_flick_direction(self):
        direction, axis = self.flick_direction.split('_')
        self.axis = axis
        self.direction = 'POSITIVE' if direction == 'NEGATIVE' else 'NEGATIVE'

    def _restore_axis_locks(self):
        sp = self.active.symmetrize_plus
        sp.lock_x = 'X' in self.init_locked_axes
        sp.lock_y = 'Y' in self.init_locked_axes
        sp.lock_z = 'Z' in self.init_locked_axes

    def finish(self):
        if getattr(self, 'HUD', None):
            bpy.types.SpaceView3D.draw_handler_remove(self.HUD, 'WINDOW')
        if getattr(self, 'VIEW3D', None):
            bpy.types.SpaceView3D.draw_handler_remove(self.VIEW3D, 'WINDOW')
        _finish_status(self)

    def _execute_weight_paint(self, context):
        obj = context.active_object
        mesh = obj.data

        if not obj.vertex_groups or obj.vertex_groups.active_index < 0:
            self.report({'WARNING'}, "No active vertex group")
            return {'CANCELLED'}

        self.axis = 'X'
        active_vg = obj.vertex_groups.active
        paired_name = _paired_vertex_group_name(active_vg.name)
        paired_vg = obj.vertex_groups.get(paired_name) if paired_name else None

        if self.mirror_paired_bones:
            if paired_name and not paired_vg:
                self.report(
                    {'WARNING'},
                    "failed to find opposite bone pairing, nothing happened",
                )
                return {'CANCELLED'}
            if paired_vg:
                if self.flick_direction:
                    toward = 'NEGATIVE' if self.direction == 'POSITIVE' else 'POSITIVE'
                    source_vg, dest_vg = _source_dest_vg_for_flick(
                        active_vg, paired_vg, f"{toward}_{self.axis}",
                    )
                else:
                    source_vg, dest_vg = active_vg, paired_vg
                _mirror_vg_to_paired(obj, source_vg, dest_vg, self.use_topology)
                mesh.update_tag()
                return {'FINISHED'}

        if self.flick_direction:
            _mirror_vg_directional(
                obj, self.use_topology, self.direction, self.threshold,
            )
        else:
            _vertex_group_mirror_op(self.use_topology)

        mesh.update_tag()
        return {'FINISHED'}

    def _execute_shape_keys(self, context):
        obj = context.active_object
        if not _can_symmetrize_shape_keys(obj):
            self.report({'WARNING'}, "Select a shape key other than the basis")
            return {'CANCELLED'}

        orig_mode = obj.mode
        try:
            if orig_mode != 'EDIT' and 'FINISHED' not in bpy.ops.object.mode_set(mode='EDIT'):
                return {'CANCELLED'}

            mesh = obj.data
            bm = bmesh.from_edit_mesh(mesh)
            keys = mesh.shape_keys
            basis_layer = bm.verts.layers.shape.get(keys.reference_key.name)
            if basis_layer is None:
                self.report({'WARNING'}, "Could not read Basis coordinates in Edit Mode")
                return {'CANCELLED'}

            vertices = list(bm.verts)
            if orig_mode == 'EDIT':
                # Don't flush live edits to read them in bulk. After topology
                # changes, an extra flush alters the shape keys Blender saves.
                basis = _vector_array([vertex[basis_layer] for vertex in vertices])
                coordinates = _vector_array([vertex.co for vertex in vertices])
            else:
                basis = _read_array(keys.reference_key.data, 'co', np.float32, 3)
                coordinates = _read_array(obj.active_shape_key.data, 'co', np.float32, 3)
            updates = _find_shape_key_updates(
                vertices, basis, coordinates,
                "XYZ".index(self.axis), 1 if self.direction == 'POSITIVE' else -1,
                max(self.threshold, 0.00001), self.partial and orig_mode == 'EDIT',
                center_distance=self.shape_key_center_distance if self.snap_shape_key_center else None,
                excluded=_excluded_vertices(bm, obj, self.exclude_vertex_group),
            )
            for vertex, coordinate in updates:
                vertex.co = coordinate
            if updates:
                if self.keep_affected_selected and orig_mode == 'EDIT':
                    _select_affected_vertices(context, bm, (vertex for vertex, _ in updates))
                bmesh.update_edit_mesh(mesh, destructive=False)
        finally:
            if obj.mode != orig_mode:
                bpy.ops.object.mode_set(mode=orig_mode)

        return {'FINISHED'}

    def _execute_edit_mesh(self, context):
        obj = context.active_object
        data = {
            'direction': f"{self.direction}_{self.axis}",
            'threshold': self.threshold,
            'partial': self.partial,
            'remove': self.remove,
            'remove_redundant_center': self.remove_redundant_center and not _is_hyper_bevel(obj),
            'redundant_threshold': self.redundant_threshold,
            'uv_offset': Vector(self.uv_offset) if self.offset_uvs else Vector((0, 0)),
            'mirror_vertex_groups': self.mirror_vertex_groups,
            'mirror_custom_normals': obj.data.has_custom_normals and self.mirror_custom_normals,
            'custom_normal_method': self.custom_normal_method,
            'fix_center': self.fix_center,
            'fix_center_method': self.fix_center_method,
            'clear_sharps': self.clear_sharps,
            'exclude_vertex_group': self.exclude_vertex_group,
        }

        ret = symmetrize_mesh(obj, data)

        _flash_draw['custom_normals'] = ret['custom_normal']
        _flash_draw['remove'] = self.remove
        affected_indices = ret['center'] if self.remove else ret['mirror'] + ret['center']
        _flash_draw['indices'] = affected_indices

        if self.keep_affected_selected and not self.remove and affected_indices:
            bm = bmesh.from_edit_mesh(obj.data)
            bm.verts.ensure_lookup_table()
            _select_affected_vertices(context, bm, (bm.verts[i] for i in affected_indices))
            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)

        if _flash_draw['indices'] and context.area and context.area.type == 'VIEW_3D' and not bpy.app.background:
            bpy.ops.mesh.symmetrize_plus_draw('INVOKE_DEFAULT')

        return {'FINISHED'}

    def execute(self, context):
        mode = context.mode
        if mode == 'EDIT_MESH' and self.partial and not context.active_object.data.total_vert_sel:
            self.report({'WARNING'}, "Select vertices or switch to All")
            return {'CANCELLED'}
        if mode == 'PAINT_WEIGHT':
            result = self._execute_weight_paint(context)
        elif self.shape_keys or mode == 'SCULPT':
            result = self._execute_shape_keys(context)
        else:
            result = self._execute_edit_mesh(context)
        if 'FINISHED' in result:
            try:
                _save_operation_settings(self, mode)
            except OSError:
                self.report({'WARNING'}, "Could not save Symmetrize Plus settings")
        return result


classes = (
    SymmetrizePlusPreferences,
    SymmetrizePlusProps,
    MESH_OT_symmetrize_plus_draw,
    MESH_OT_symmetrize_plus_flick,
) + (symmetry_tools.classes if symmetry_tools else ())


def register_keymaps():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if not kc:
        return
    for name in KEYMAP_NAMES:
        km = kc.keymaps.new(name=name, space_type='EMPTY')
        kmi = km.keymap_items.new(
            MESH_OT_symmetrize_plus_flick.bl_idname,
            type='X',
            value='PRESS',
            alt=True,
        )
        addon_keymaps.append((km, kmi))


def unregister_keymaps():
    for km, kmi in addon_keymaps:
        km.keymap_items.remove(kmi)
    addon_keymaps.clear()


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.symmetrize_plus = PointerProperty(type=SymmetrizePlusProps)
    register_keymaps()
    if symmetry_tools:
        bpy.types.VIEW3D_MT_edit_mesh.append(symmetry_tools.draw_mesh_menu)


def unregister():
    if symmetry_tools:
        bpy.types.VIEW3D_MT_edit_mesh.remove(symmetry_tools.draw_mesh_menu)
    unregister_keymaps()
    del bpy.types.Object.symmetrize_plus
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()

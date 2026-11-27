import bpy
from math import acos, pi, sqrt
from mathutils import Quaternion, Vector

bl_info = {
    "name": "Cursor Orbit",
    "author": "WXP",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "3D View header, next to the View menu",
    "description": "Toggle button that makes viewport orbit rotate around the 3D cursor",
    "category": "3D View",
}

# Same as V3D_OP_TRACKBALLSIZE in Blender's view3d_navigate.hh.
TRACKBALL_SIZE = 1.1

# Events that orbit the view in the default keymap. Our items sit in the add-on
# keyconfig, which Blender puts ahead of the active keyconfig's items, and pass
# the event through while the toggle is off.
ORBIT_EVENTS = (
    ('MIDDLEMOUSE', 'PRESS'),
    ('TRACKPADPAN', 'ANY'),
)


def addon_prefs(context):
    return context.preferences.addons[__name__].preferences


class CursorOrbitPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    enabled: bpy.props.BoolProperty(
        name="Orbit Around 3D Cursor",
        description="Orbit the viewport around the 3D cursor instead of the view center",
        default=False,
    )

    def draw(self, context):
        self.layout.prop(self, "enabled")


def trackball_vec(region, x, y):
    """Port of calctrackballvec(): project a region-space point onto the trackball."""
    t = TRACKBALL_SIZE / sqrt(2.0)
    size_min = min(region.width, region.height)
    vx = (x - region.width / 2.0) / (size_min / 2.0)
    vy = (y - region.height / 2.0) / (size_min / 2.0)
    d = sqrt(vx * vx + vy * vy)
    vz = sqrt(TRACKBALL_SIZE ** 2 - d * d) if d < t else t * t / d
    return Vector((vx, vy, vz))


class VIEW3D_OT_cursor_orbit(bpy.types.Operator):
    """Orbit the view around the 3D cursor"""
    bl_idname = "view3d.cursor_orbit"
    bl_label = "Orbit Around Cursor"
    bl_options = {'BLOCKING', 'GRAB_CURSOR'}

    @classmethod
    def poll(cls, context):
        return context.region_data is not None

    def invoke(self, context, event):
        rv3d = context.region_data
        if (
            not addon_prefs(context).enabled
            # Leave camera view and locked quad-view regions to Blender.
            or rv3d.view_perspective == 'CAMERA'
            or rv3d.lock_rotation
        ):
            return {'PASS_THROUGH'}

        inputs = context.preferences.inputs
        self.trackball = inputs.view_rotate_method == 'TRACKBALL'
        self.sensitivity = (
            inputs.view_rotate_sensitivity_trackball if self.trackball
            else inputs.view_rotate_sensitivity_turntable / context.preferences.system.ui_scale
        )
        self.pivot = context.scene.cursor.location.copy()
        self.init_loc = rv3d.view_location.copy()
        self.init_rot = rv3d.view_rotation.copy()
        self.init_persp = rv3d.view_perspective
        self.rot = self.init_rot.copy()
        # Horizontal drag direction flips when the view is upside down.
        self.reverse = -1.0 if rv3d.perspective_matrix[1][2] < 0.0 else 1.0

        if inputs.use_auto_perspective and rv3d.is_orthographic_side_view:
            rv3d.view_perspective = 'PERSP'
        rv3d.is_orthographic_side_view = False

        if event.type == 'TRACKPADPAN':
            self.prev = (event.mouse_region_x, event.mouse_region_y)
            self.init_trackvec = trackball_vec(context.region, *self.prev)
            self.apply(context, event.mouse_prev_x - event.mouse_x + self.prev[0],
                       event.mouse_prev_y - event.mouse_y + self.prev[1])
            return {'FINISHED'}

        self.button = event.type
        self.prev = (event.mouse_region_x, event.mouse_region_y)
        self.init_trackvec = trackball_vec(context.region, *self.prev)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            self.apply(context, event.mouse_region_x, event.mouse_region_y)
        elif event.type == self.button and event.value == 'RELEASE':
            return {'FINISHED'}
        elif event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            rv3d = context.region_data
            rv3d.view_rotation = self.init_rot
            rv3d.view_location = self.init_loc
            rv3d.view_perspective = self.init_persp
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def apply(self, context, x, y):
        """Rotate like view3d.rotate, then swing the view location around the cursor."""
        rv3d = context.region_data
        if self.trackball:
            newvec = trackball_vec(context.region, x, y)
            angle = (newvec - self.init_trackvec).length / (2.0 * TRACKBALL_SIZE) * pi
            angle *= self.sensitivity
            axis = self.init_trackvec.cross(newvec)
            if axis.length_squared == 0.0:
                return
            # Trackball axis is in view space; express it in world space.
            world_axis = (self.init_rot @ axis).normalized()
            self.rot = Quaternion(world_axis, -angle) @ self.init_rot
        else:
            dx = x - self.prev[0]
            dy = y - self.prev[1]
            rot_mat = self.rot.to_matrix()
            view_x, view_z = rot_mat.col[0], rot_mat.col[2]
            up = Vector((0.0, 0.0, 1.0))
            # Blend horizons to escape gimbal lock, as view3d.rotate does.
            if (up - view_z).length_squared > 0.001:
                xaxis = up.cross(view_z)
                if xaxis.dot(view_x) < 0.0:
                    xaxis.negate()
                fac = abs(up.angle(view_z) / pi - 0.5) * 2.0
                xaxis = xaxis.lerp(view_x, fac * fac)
            else:
                xaxis = view_x
            pitch = Quaternion(xaxis.normalized(), self.sensitivity * dy)
            yaw = Quaternion(up, -self.sensitivity * self.reverse * dx)
            self.rot = yaw @ pitch @ self.rot
            self.rot.normalize()
        self.prev = (x, y)

        delta = self.rot @ self.init_rot.inverted()
        loc = self.pivot + delta @ (self.init_loc - self.pivot)

        if rv3d.view_perspective == 'ORTHO':
            # Pull the view center to the cursor's depth as the view turns,
            # so orthographic clipping doesn't drift (Blender #104385).
            z_init = self.init_rot @ Vector((0.0, 0.0, 1.0))
            z_curr = self.rot @ Vector((0.0, 0.0, 1.0))
            angle_cos = max(0.0, z_init.dot(z_curr))
            if angle_cos < 1.0:
                factor = acos(angle_cos) / (pi / 2.0)
                loc += z_curr * (z_curr.dot(self.pivot) - z_curr.dot(loc)) * factor

        rv3d.view_rotation = self.rot
        rv3d.view_location = loc


def draw_header_button(self, context):
    prefs = context.preferences.addons.get(__name__)
    if prefs is None:
        return
    self.layout.prop(prefs.preferences, "enabled", text="", icon='PIVOT_CURSOR')


classes = (
    CursorOrbitPreferences,
    VIEW3D_OT_cursor_orbit,
)

addon_keymaps = []


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_MT_editor_menus.append(draw_header_button)

    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:
        km = kc.keymaps.new(name="3D View", space_type='VIEW_3D')
        for event_type, value in ORBIT_EVENTS:
            kmi = km.keymap_items.new(VIEW3D_OT_cursor_orbit.bl_idname, event_type, value)
            addon_keymaps.append((km, kmi))


def unregister():
    for km, kmi in addon_keymaps:
        km.keymap_items.remove(kmi)
    addon_keymaps.clear()

    bpy.types.VIEW3D_MT_editor_menus.remove(draw_header_button)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()

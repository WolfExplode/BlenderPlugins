"""Movable X mirror line for 2D Image Editor painting.

Blender's Image Paint symmetry flags only tile the 2D canvas. A recorded paint
stroke is therefore replayed on each side of the line through Blender's own
paint operator, preserving the selected brush and its pressure samples.
"""

import time

import bpy
import gpu
from gpu_extras.batch import batch_for_shader


_draw_handle = None
_keymaps = []


def _image(context):
    area = context.area
    if area is None or area.type != "IMAGE_EDITOR":
        return None
    space = area.spaces.active
    if space.mode != "PAINT":
        return None
    image = space.image
    if image is None or image.size[0] == 0:
        return None
    return image


def _line_x(region, image):
    return region.view2d.view_to_region(image.bpaint_mirror_x, 0.0, clip=False)[0]


def _near_line(context, event, image):
    if image.bpaint_mirror_locked:
        return False
    region = context.region
    y0 = region.view2d.view_to_region(0.0, 0.0, clip=False)[1]
    y1 = region.view2d.view_to_region(0.0, 1.0, clip=False)[1]
    return (abs(event.mouse_region_x - _line_x(region, image)) <= 8
            and min(y0, y1) <= event.mouse_region_y <= max(y0, y1))


def _draw_line():
    context = bpy.context
    image = _image(context)
    if image is None or not image.bpaint_mirror_enabled or image.bpaint_mirror_hidden:
        return
    region = context.region
    x = _line_x(region, image)
    y0 = region.view2d.view_to_region(0.0, 0.0, clip=False)[1]
    y1 = region.view2d.view_to_region(0.0, 1.0, clip=False)[1]
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    gpu.state.blend_set("ALPHA")
    for offset, color in ((1.0, (0.0, 0.0, 0.0, 0.8)), (0.0, (1.0, 0.45, 0.15, 0.95))):
        batch = batch_for_shader(shader, "LINES", {"pos": ((x + offset, y0), (x + offset, y1))})
        shader.bind()
        shader.uniform_float("color", color)
        batch.draw(shader)
    gpu.state.blend_set("NONE")


def _redraw_image_editors(context):
    if context.window is None:
        return
    for area in context.window.screen.areas:
        if area.type == "IMAGE_EDITOR":
            area.tag_redraw()


def _stroke_elements(samples, line_x=None):
    """Build the native stroke only when painting, not for each mouse event."""
    result = []
    for index, (x, y, pressure, size, elapsed, x_tilt, y_tilt) in enumerate(samples):
        if line_x is not None:
            x = 2 * line_x - x
            x_tilt = -x_tilt
        mouse = (x, y)
        result.append({
            "name": "stroke",
            "location": (0.0, 0.0, 0.0),
            "mouse": mouse,
            "mouse_event": mouse,
            "pressure": pressure,
            "size": size,
            "time": elapsed,
            "is_start": index == 0,
            "x_tilt": x_tilt,
            "y_tilt": y_tilt,
        })
    return result


class IMAGE_OT_bpaint_mirror_toggle(bpy.types.Operator):
    bl_idname = "image.bpaint_mirror_toggle"
    bl_label = "Mirror X"
    bl_description = "Paint on both sides of the movable X mirror line"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return _image(context) is not None

    def execute(self, context):
        image = _image(context)
        image.bpaint_mirror_enabled = not image.bpaint_mirror_enabled
        _redraw_image_editors(context)
        return {"FINISHED"}


class IMAGE_OT_bpaint_mirror_option(bpy.types.Operator):
    bl_idname = "image.bpaint_mirror_option"
    bl_label = "Mirror Line Option"
    bl_options = {"INTERNAL"}

    option: bpy.props.EnumProperty(items=(
        ("HIDE", "Hide Mirror X Line", ""),
        ("LOCK", "Lock X Line", ""),
        ("CENTER", "Move to Canvas Center X", ""),
    ))

    @classmethod
    def poll(cls, context):
        return _image(context) is not None

    def execute(self, context):
        image = _image(context)
        if self.option == "HIDE":
            image.bpaint_mirror_hidden = not image.bpaint_mirror_hidden
        elif self.option == "LOCK":
            image.bpaint_mirror_locked = not image.bpaint_mirror_locked
        else:
            image.bpaint_mirror_x = 0.5
        _redraw_image_editors(context)
        return {"FINISHED"}


class IMAGE_OT_bpaint_mirror_drag(bpy.types.Operator):
    bl_idname = "image.bpaint_mirror_drag"
    bl_label = "Move X Mirror Line"
    bl_options = {"INTERNAL", "UNDO"}

    @classmethod
    def poll(cls, context):
        image = _image(context)
        return image is not None and image.bpaint_mirror_enabled and not image.bpaint_mirror_hidden

    def invoke(self, context, event):
        image = _image(context)
        if not _near_line(context, event, image):
            return {"PASS_THROUGH"}
        self._image = image
        self._initial_x = image.bpaint_mirror_x
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}:
            x = context.region.view2d.region_to_view(event.mouse_region_x, event.mouse_region_y)[0]
            self._image.bpaint_mirror_x = min(1.0, max(0.0, x))
            _redraw_image_editors(context)
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            return {"FINISHED"}
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            self._image.bpaint_mirror_x = self._initial_x
            _redraw_image_editors(context)
            return {"CANCELLED"}
        return {"RUNNING_MODAL"}


class IMAGE_OT_bpaint_mirror_stroke(bpy.types.Operator):
    bl_idname = "image.bpaint_mirror_stroke"
    bl_label = "Paint Mirrored Stroke"
    bl_description = "Paint the stroke and its reflection across the X mirror line"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        image = _image(context)
        return image is not None and image.bpaint_mirror_enabled

    def _sample(self, context, event):
        ip = context.tool_settings.image_paint
        ups = ip.unified_paint_settings
        brush = ip.brush
        size = ups.size if ups.use_unified_size else brush.size
        self._samples.append((
            event.mouse_region_x, event.mouse_region_y, event.pressure,
            float(size), time.monotonic() - self._started,
            event.tilt[0], event.tilt[1],
        ))

    def invoke(self, context, event):
        image = _image(context)
        if image is None:
            return {"PASS_THROUGH"}
        brush = context.tool_settings.image_paint.brush
        if brush is None or brush.stroke_method == "CURVE":
            return {"PASS_THROUGH"}
        from . import _stroke_setup
        _stroke_setup(context, event)
        if not bpy.ops.paint.image_paint.poll():
            return {"PASS_THROUGH"}
        # The drag keymap item runs first, so a click on the line never paints.
        self._line_x = _line_x(context.region, image)
        self._samples = []
        self._started = time.monotonic()
        self._mode = "INVERT" if event.alt else "NORMAL"
        self._sample(context, event)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}:
            self._sample(context, event)
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            # The native operator handles the brush blend, masks and stroke undo.
            original = _stroke_elements(self._samples)
            try:
                if "FINISHED" not in bpy.ops.paint.image_paint(stroke=original, mode=self._mode):
                    return {"CANCELLED"}
                # On the axis the reflected path is identical, so avoid a second
                # dab and a redundant native undo step.
                if all(abs(sample[0] - self._line_x) < 0.5 and sample[5] == 0.0
                       for sample in self._samples):
                    return {"FINISHED"}
                reflected = _stroke_elements(self._samples, self._line_x)
                if "FINISHED" not in bpy.ops.paint.image_paint(stroke=reflected, mode=self._mode):
                    return {"CANCELLED"}
            except RuntimeError as exc:
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}
            return {"FINISHED"}
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            return {"CANCELLED"}
        return {"RUNNING_MODAL"}


class IMAGE_MT_bpaint_mirror(bpy.types.Menu):
    bl_idname = "IMAGE_MT_bpaint_mirror"
    bl_label = "Bpaint Mirror X"

    def draw(self, context):
        image = _image(context)
        layout = self.layout
        layout.operator(
            "image.bpaint_mirror_toggle", text="Mirror X",
            icon="CHECKBOX_HLT" if image.bpaint_mirror_enabled else "CHECKBOX_DEHLT",
        )
        layout.separator()
        op = layout.operator(
            "image.bpaint_mirror_option",
            text="Show Mirror X Line" if image.bpaint_mirror_hidden else "Hide Mirror X Line",
        )
        op.option = "HIDE"
        op = layout.operator(
            "image.bpaint_mirror_option",
            text="Unlock X Line" if image.bpaint_mirror_locked else "Lock X Line",
        )
        op.option = "LOCK"
        op = layout.operator("image.bpaint_mirror_option", text="Move to Canvas Center X")
        op.option = "CENTER"


def _draw_header(self, context):
    image = _image(context)
    if image is None:
        return
    row = self.layout.row(align=True)
    row.operator(
        "image.bpaint_mirror_toggle", text="", icon="MOD_MIRROR",
        depress=image.bpaint_mirror_enabled,
    )
    row.menu("IMAGE_MT_bpaint_mirror", text="", icon="DOWNARROW_HLT")


_classes = (
    IMAGE_OT_bpaint_mirror_toggle,
    IMAGE_OT_bpaint_mirror_option,
    IMAGE_OT_bpaint_mirror_drag,
    IMAGE_OT_bpaint_mirror_stroke,
    IMAGE_MT_bpaint_mirror,
)


def register():
    global _draw_handle
    bpy.types.Image.bpaint_mirror_enabled = bpy.props.BoolProperty(name="Mirror X", default=False)
    bpy.types.Image.bpaint_mirror_hidden = bpy.props.BoolProperty(name="Hide Mirror X Line", default=False)
    bpy.types.Image.bpaint_mirror_locked = bpy.props.BoolProperty(name="Lock X Line", default=False)
    bpy.types.Image.bpaint_mirror_x = bpy.props.FloatProperty(
        name="Mirror X Position", default=0.5, min=0.0, max=1.0,
    )
    for cls in _classes:
        bpy.utils.register_class(cls)
    bpy.types.IMAGE_HT_header.append(_draw_header)
    _draw_handle = bpy.types.SpaceImageEditor.draw_handler_add(_draw_line, (), "WINDOW", "POST_PIXEL")
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc is not None:
        km = kc.keymaps.new(name="Image Paint", space_type="EMPTY")
        # Blender places each head item before the previous one: drag is checked first.
        for operator in ("image.bpaint_mirror_stroke", "image.bpaint_mirror_drag"):
            kmi = km.keymap_items.new(operator, "LEFTMOUSE", "PRESS", head=True)
            _keymaps.append((km, kmi))


def unregister():
    global _draw_handle
    for km, kmi in _keymaps:
        km.keymap_items.remove(kmi)
    _keymaps.clear()
    if _draw_handle is not None:
        bpy.types.SpaceImageEditor.draw_handler_remove(_draw_handle, "WINDOW")
        _draw_handle = None
    bpy.types.IMAGE_HT_header.remove(_draw_header)
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
    del bpy.types.Image.bpaint_mirror_x
    del bpy.types.Image.bpaint_mirror_locked
    del bpy.types.Image.bpaint_mirror_hidden
    del bpy.types.Image.bpaint_mirror_enabled

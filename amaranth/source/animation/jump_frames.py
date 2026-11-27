# SPDX-FileCopyrightText: 2019-2022 Blender Foundation
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""
Jump to Keyframe In-between

Jump to the frame halfway between the previous and next keyframes.

Find it in the Timeline's Playback Options popover.
"""

import bpy
from bpy.types import Operator
from bpy.props import BoolProperty
from ..utils import is_keyframe, ui_append, ui_remove

KEYMAPS = list()

PLAYBACK_PANEL = (
    "TIME_PT_playback_options" if hasattr(bpy.types, "TIME_PT_playback_options")
    else "TIME_PT_playback"
)

# monkey path is_keyframe function
bpy.types.Object.is_keyframe = is_keyframe


# FEATURE: Jump to frame in-between next and previous keyframe
class AMTH_SCREEN_OT_keyframe_jump_inbetween(Operator):
    """Jump to half in-between keyframes"""
    bl_idname = "screen.amth_keyframe_jump_inbetween"
    bl_label = "Jump to Keyframe In-between"

    backwards: BoolProperty()

    def execute(self, context):
        back = self.backwards

        scene = context.scene
        ob = bpy.context.object
        frame_start = scene.frame_start
        frame_end = scene.frame_end

        if not context.scene.get("amth_keyframes_jump"):
            context.scene["amth_keyframes_jump"] = list()

        keyframes_list = context.scene["amth_keyframes_jump"]

        for f in range(frame_start, frame_end):
            if ob.is_keyframe(f):
                keyframes_list = list(keyframes_list)
                keyframes_list.append(f)

        if keyframes_list:
            keyframes_list_half = []

            for i, item in enumerate(keyframes_list):
                try:
                    next_item = keyframes_list[i + 1]
                    keyframes_list_half.append(int((item + next_item) / 2))
                except:
                    pass

            if len(keyframes_list_half) > 1:
                if back:
                    v = (scene.frame_current == keyframes_list_half[::-1][-1],
                         scene.frame_current < keyframes_list_half[::-1][-1])
                    if any(v):
                        self.report({"INFO"}, "No keyframes behind")
                    else:
                        for i in keyframes_list_half[::-1]:
                            if scene.frame_current > i:
                                scene.frame_current = i
                                break
                else:
                    v = (scene.frame_current == keyframes_list_half[-1],
                         scene.frame_current > keyframes_list_half[-1])
                    if any(v):
                        self.report({"INFO"}, "No keyframes ahead")
                    else:
                        for i in keyframes_list_half:
                            if scene.frame_current < i:
                                scene.frame_current = i
                                break
            else:
                self.report({"INFO"}, "Object has only 1 keyframe")
        else:
            self.report({"INFO"}, "Object has no keyframes")

        return {"FINISHED"}


def ui_playback_controls_jump(self, _context):
    layout = self.layout

    layout.separator()
    split = layout.split(factor=getattr(layout, "property_split_factor", 0.4))
    col = split.column()
    col.alignment = 'RIGHT'
    col.label(text="Halfway Keys")
    col = split.column()
    row = col.row(align=True)
    row.operator(AMTH_SCREEN_OT_keyframe_jump_inbetween.bl_idname, text="Previous").backwards = True
    row.operator(AMTH_SCREEN_OT_keyframe_jump_inbetween.bl_idname, text="Next").backwards = False


def register():
    bpy.utils.register_class(AMTH_SCREEN_OT_keyframe_jump_inbetween)
    ui_append(PLAYBACK_PANEL, ui_playback_controls_jump)

    # register keyboard shortcuts
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if kc is not None:

        km = kc.keymaps.new(name="Frames")
        kmi = km.keymap_items.new('screen.amth_keyframe_jump_inbetween', 'UP_ARROW', 'PRESS', shift=True, ctrl=True)
        kmi.properties.backwards = False
        KEYMAPS.append((km, kmi))

        kmi = km.keymap_items.new('screen.amth_keyframe_jump_inbetween', 'DOWN_ARROW', 'PRESS', shift=True, ctrl=True)
        kmi.properties.backwards = True
        KEYMAPS.append((km, kmi))


def unregister():
    bpy.utils.unregister_class(AMTH_SCREEN_OT_keyframe_jump_inbetween)
    ui_remove(PLAYBACK_PANEL, ui_playback_controls_jump)

    for km, kmi in KEYMAPS:
        km.keymap_items.remove(kmi)
    KEYMAPS.clear()

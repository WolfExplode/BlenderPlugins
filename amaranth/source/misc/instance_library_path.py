# SPDX-FileCopyrightText: 2019-2022 Blender Foundation
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""
Instance Library Path

Display the library path of a linked collection instance, click it to open
that .blend in a new Blender instance.

Find it on the Instancing panel, Object Properties.
"""


import bpy
from ..utils import ui_append, ui_remove
from ..scene.debug import AMTH_SCENE_OT_blender_instance_open


# FEATURE: Dupli  Group Path
def ui_dupli_group_library_path(self, context):

    ob = context.object

    row = self.layout.row()
    row.alignment = "LEFT"

    if ob and ob.instance_collection and ob.instance_collection.library:
        lib = ob.instance_collection.library.filepath

        row.operator(AMTH_SCENE_OT_blender_instance_open.bl_idname,
                     text="Library: %s" % lib,
                     emboss=False,
                     icon="LINK_BLEND").filepath = lib
# // FEATURE: Dupli  Group Path


def register():
    ui_append("OBJECT_PT_instancing", ui_dupli_group_library_path)


def unregister():
    ui_remove("OBJECT_PT_instancing", ui_dupli_group_library_path)

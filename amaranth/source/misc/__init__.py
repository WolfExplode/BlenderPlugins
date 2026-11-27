from . import color_management
from . import instance_library_path
from . import sequencer_extra_info
from . import toggle_wire

def register():
    color_management.register()
    instance_library_path.register()
    sequencer_extra_info.register()
    toggle_wire.register()

def unregister():
    toggle_wire.unregister()
    sequencer_extra_info.unregister()
    instance_library_path.unregister()
    color_management.unregister()
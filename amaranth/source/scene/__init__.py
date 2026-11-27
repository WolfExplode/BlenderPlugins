from . import debug
from . import goto_library
from . import refresh
from . import save_reload
from . import stats

def register():
    refresh.register()
    save_reload.register()
    stats.register()
    debug.register()
    goto_library.register()

def unregister():
    goto_library.unregister()
    debug.unregister()
    stats.unregister()
    save_reload.unregister()
    refresh.unregister()

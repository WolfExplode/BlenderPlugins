from . import display_image
from . import node_stats
from . import normal_node
from . import simplify_nodes

def register():
    display_image.register()
    node_stats.register()
    normal_node.register()
    simplify_nodes.register()

def unregister():
    simplify_nodes.unregister()
    node_stats.unregister()
    normal_node.unregister()
    display_image.unregister()

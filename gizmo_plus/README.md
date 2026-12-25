Gizmo stays on viewport even when object is off viewport
Inspired by [@cvELD_info](https://x.com/cvELD_info/status/2078002795383509318)

https://github.com/user-attachments/assets/efd6072b-0f48-4ad9-bfd3-9589e44f3796

## Drag the gizmo out, as in ZBrush

Pull the gizmo out along an edge or surface, then move, rotate or scale from that place and along that axis.

**Object, Edit and Pose Mode**, with the Move, Rotate, Scale or Transform tool:

| Input | Action |
|---|---|
| Alt + drag on a surface | Put the gizmo where the drag starts, with X (red) along the drag and Z (blue) out of the surface |
| Short Alt + drag | The same, with X along the edge under the mouse |
| Hold Ctrl as well | No snapping |
| Alt + drag beside everything | Back to the pivot, orientation and 3D cursor from before |
| Esc or right click | Cancel |

The place is stored in the 3D cursor, and the pivot and orientation are set to 3D Cursor. Blender's own gizmo and
shortcuts then use it.

**Sculpt Mode:** press **Ctrl+T**, or choose the **Gizmo Plus** tool in the toolbar. Ctrl+T again goes back to the tool from before.

- The first time on an object the gizmo is in the middle of the visible, unmasked part. After that it stays where you put it.
  **Center on Unmasked** in the tool header brings it to the middle again.
- Drag or Alt + drag on the sculpt to pull the gizmo out. Start with Alt on top of a handle.
- Drag beside the sculpt to rotate the view.
- Cones move, rings rotate and boxes scale. The white circle moves freely, the yellow one scales evenly.
- Hold Ctrl while rotating or scaling for steps.
- Masked and hidden parts stay put, soft mask edges blend, and X/Y/Z symmetry works.
- Undoing a transform also brings the gizmo back.
- With the NativeSculpt add-on it works on the native sculpt, with its masks, polygroups, layers and subdivision levels.

This needs its own tool because Blender scales a sculpt along the object's axes only, whatever the orientation.

**Snapping:** corners, middles and any place along an edge. On dense meshes only edges that mean something count:
open borders, sharp edges, seams, and the borders of face sets and masks.

**Limits**

- The Sculpt Mode handles do not work with Dyntopo, Multires or shape keys.
- After a transform in Sculpt Mode, one extra Ctrl+Z is needed before earlier steps are undone. With NativeSculpt only when
  the gizmo was moved before.
- At 1M points the first snap of a drag takes about 0.6 s, and transforming about 0.2 s per frame. Above about 4M faces
  only edges that look long enough on screen are snapped to.
- With **Emulate 3 Button Mouse** on, Blender uses Alt + drag for the view. The Sculpt Mode tool still works.

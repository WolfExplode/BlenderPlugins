## Symmetrize Plus

The UI is taken from [Machin3tools symmetrize](https://machin3.io/MESHmachine/docs/symmetrize/)

Symmetrize with a flick gizmo. Unlike Machin3tools's symmetrize. This is made to work with weights and vertex groups. Works in Edit Mesh, Sculpt, and Weight Paint.

<img width="246" height="253" alt="symmetrize gizmo" src="https://github.com/user-attachments/assets/97bab205-5b57-4ac9-8c15-a3333f71daaf" />

## Edit mode usage

https://github.com/user-attachments/assets/38148eae-46a3-4b89-8f52-3f8f479f8bf8

In Edit Mode, use **Mesh → Symmetrize Plus** or the **F3** search for these tools:

- **Find Asymmetric** selects vertices on the active mesh with no matching position across its local X axis. It checks the mesh before modifiers with all enabled shape-key values applied, regardless of which key is selected. Enable **Ignore Shape Keys** in **F9** to check Basis geometry alone. The operator switches to Vertex Select to show the results.
- **Make Symmetric** checks the current Edit Mode coordinates across local X, including the active shape key when editing one. It moves only selected vertices found asymmetric by the same 0.001 local-unit tolerance as **Find Asymmetric**. For asymmetric pairs selected on both sides, positive X is the reference. Select one side to use the other geometry as the reference. **Maximum Repair Distance** in F9 defaults to 0.01 local units. Vertices without an opposite-side reference within that distance stay in place, and the operator reports how many it skipped.

Mesh operations affect only the active mesh in multi-object Edit Mode. In **Selected** mode, UV offsets apply only to mirrored faces produced by the operation.

After symmetrizing in Edit Mode, enable **Keep Affected Vertices Selected** in **Adjust Last Operation** (**F9**). This switches to Vertex Select and selects the mirrored side and center seam, or the vertices whose positions changed when using **Shape Keys**. The toggle is off by default and remembered for subsequent Edit Mode operations.

These commands were inspired by Sergey Sharybin's symmetry tools in Amaranth.

## Symmetrize the active shape key

Use **Alt+X → Shape Keys** with a non-Basis shape key active. Choose the local X, Y, or Z axis and the source side. In Sculpt Mode, the gizmo uses Shape Keys automatically.

The gizmo pairs vertices by their Basis positions and mirrors the source side's deformation relative to Basis. It updates visible counterparts whose deformation differs by more than the tolerance (0.0001 local units by default). For a vertex that mirrors to itself, it removes displacement along the mirror axis. In Edit Mode, partial operation uses the selected source vertices and can update their unselected counterparts.

Press **C** while Shape Keys is active, or enable **Snap Centerline** in the operator panel, to snap unpaired centerline vertices to the mirror plane. The **Center Distance** setting in the operator panel defaults to 0.001 local units from the plane in Basis. Snapping works on both sides and preserves the other two coordinates. In partial mode, only selected centerline vertices snap.

## Exclude a vertex group

After using **Alt+X**, open **Adjust Last Operation** (**F9**) and pick **Exclude Vertex Group**. The picker uses groups on the active mesh. Any vertex assigned to the group is protected, including assignments with zero weight. Clear the field to symmetrize without a group filter.

For shape keys, the operation skips mirror pairs with an excluded member and skips centerline snapping for excluded vertices. For mesh symmetrize and removal, it also preserves the edges and faces attached to excluded vertices. Custom normals on the processed mesh region use location pairing, and custom-normal center-seam repair is skipped when the group protects vertices.

## Repeat the last operation

Press **Alt+X**, then click or press **Space** to repeat the last operation for
the current mode. Flick in a new direction to change the axis or source side.
The add-on saves successful operations and **F9** adjustments in Blender's
user configuration, so they carry over to other files and Blender restarts.
Edit Mesh, Sculpt, and Weight Paint each remember their own settings.

A saved exclusion group applies when the active mesh has a group with that
name. To repeat an operation using **Selected**, select vertices first. To
repeat **Shape Keys**, activate a non-Basis key.

## Python API

Import the functions from the installed add-on's `symmetry` module. The
example uses the repository folder's package name. Use the actual installed
package name if it differs. The functions can be called without enabling
the add-on's operators.

```python
from Symmetrize_Plus.symmetry import find_asymmetric_vertices, make_vertices_symmetric

# bm is a BMesh supplied by the caller.
unmatched = list(find_asymmetric_vertices(bm.verts, match_distance=0.001))
result = make_vertices_symmetric(bm, selected=unmatched)
```

- `find_asymmetric_vertices` yields visible vertices that lack an opposite-side
  match within the distance threshold. Hidden vertices can serve as references.
- `make_vertices_symmetric` updates coordinates in place and returns
  `SymmetryResult` flags for skipped centerline vertices, uneven selections,
  and overlapping selections. Omit `selected` to use the BMesh selection.
- `has_asymmetric_coordinates` checks an iterable of local XYZ positions
  and returns as soon as it finds a position without a mirror. It accepts
  stored shape-key coordinates directly.
- `find_mirror_pairs` returns index pairs for mutual nearest mirrors across
  local X by default. Set `axis=1` for Y or `axis=2` for Z. It omits unmatched positions so callers can reuse the remaining
  pairs for shape-key comparisons.
- Both BMesh functions work in mesh-local X. The caller handles selection changes, mesh
  updates, and undo as needed.

## Symmetrize weight paints

https://github.com/user-attachments/assets/b8f7a2f3-0156-4679-845f-4998d819a115

Weight Paint uses local X. Directional mirroring copies into the destination side within the active paint mask. **Mirror to Paired Bone** preserves source-group membership, including zero-weight assignments.

**Basic usage**
1. Enter Edit Mesh, Sculpt, or Weight Paint mode.
2. Press **Alt+X** and flick toward the axis/direction you want to symmetrize from.
3. Release to confirm, or cancel with Esc/right-click.

**UI location**
- `Edit Mesh` / `Sculpt` / `Weight Paint` → hotkey **Alt+X**.

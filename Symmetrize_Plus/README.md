## Symmetrize Plus

The UI is taken from [Machin3tools symmetrize](https://machin3.io/MESHmachine/docs/symmetrize/)

Symmetrize with a flick gizmo. Unlike Machin3tools's symmetrize. This is made to work with weights and vertex groups. Works in Edit Mesh, Sculpt, and Weight Paint.

<img width="246" height="253" alt="symmetrize gizmo" src="https://github.com/user-attachments/assets/97bab205-5b57-4ac9-8c15-a3333f71daaf" />

## Edit mode usage

https://github.com/user-attachments/assets/38148eae-46a3-4b89-8f52-3f8f479f8bf8

In Edit Mode, use **Mesh → Symmetrize Plus** or the **F3** search for these tools:

- **Find Asymmetric** selects vertices on the active mesh with no matching position across its local X axis. Switches to Vertex Select to show the results.
- **Make Symmetric** moves selected vertices to matching positions across local X without changing topology. For pairs selected on both sides, the positive X side stays in place. Select one side to use the other geometry as the reference.

These commands were inspired by Sergey Sharybin's symmetry tools in Amaranth.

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
  local X. It omits unmatched positions so callers can reuse the remaining
  pairs for shape-key comparisons.
- Both BMesh functions work in mesh-local X. The caller handles selection changes, mesh
  updates, and undo as needed.

## Symmetrize weight paints

https://github.com/user-attachments/assets/b8f7a2f3-0156-4679-845f-4998d819a115

**Basic usage**
1. Enter Edit Mesh, Sculpt, or Weight Paint mode.
2. Press **Alt+X** and flick toward the axis/direction you want to symmetrize from.
3. Release to confirm, or cancel with Esc/right-click.

**UI location**
- `Edit Mesh` / `Sculpt` / `Weight Paint` → hotkey **Alt+X**.

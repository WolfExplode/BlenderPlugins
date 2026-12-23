# BlenderPlugins

A collection of Blender add-ons and scripts for rigging, weight painting, animation, and viewport tools.

**[Browse the add-on list →](https://wolfexplode.github.io/BlenderPlugins/)**

## Add-ons

| Add-on | Category | Description |
|---|---|---|
| [LateLoader](LateLoader) | System | Keeps slow add-ons out of Blender's startup, loading them once the window is up |
| [Bweight](Bweight) | Paint | Keyboard-driven weight smooth/sharpen/grow/shrink + scoped auto-normalize |
| [Cursor Orbit](cursor_orbit) | 3D View | Header toggle that orbits the viewport around the 3D cursor |
| [Cyclic Animation Baker](cyclic%20animation) | Animation | Bake cyclic animation with BPM-driven variable playback speed |
| [Gizmo Plus](gizmo_plus) | 3D View | Drag the transform gizmo out along an edge or surface, as in ZBrush, and keep it on screen when its object is off-view |
| [Guard Edit Mode for MACHIN3tools](Guard%20Edit%20Mode%20for%20MACHIN3tools) | System | Blocks Edit Mode on meshes over a vertex threshold |
| [HDRi Maker](hdri_maker) | 3D View | Browse and apply HDRIs with world controls |
| [Open Console on Startup](Open_console_on_startup.py) | System | Opens the system console on the second monitor at startup |
| [ScreenshotNodes](ScreenshotNodes) | Node | High-quality, auto-stitched screenshots of a node tree |
| [Symmetrize Plus](Symmetrize_Plus) | Mesh | Symmetrize with a flick gizmo (Edit Mesh / Sculpt / Weight Paint) |
| [Tracking Camera Rig](Tracking%20Camera%20Rig) | Camera | Tracking target with a smart orbit pivot for cameras/lights |
| [World-Space Brush](world-space%20brush) | Paint | Keeps texture-paint brush size constant in world units |

Older, unmaintained add-ons live in [`/Archive`](Archive) for reference.

## Installation

Each add-on is a single file or self-contained folder. Download it, then in Blender go to
`Edit → Preferences → Add-ons → Install…` and select it (zip the folder first if it has multiple
files). Enable the checkbox to activate.

[LateLoader](LateLoader) is the exception: it is a startup script, not an add-on, and has to be copied into
`scripts/startup/` so it runs before Blender loads add-ons. See its README.

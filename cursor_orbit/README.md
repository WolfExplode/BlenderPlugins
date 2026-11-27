# Cursor Orbit

Adds a toggle button to the 3D View header, right after the View/Select menus. While it is on,
middle-mouse orbit (and trackpad orbit) rotates the view around the 3D cursor instead of the
view center. Turn it off and Blender's own orbit takes over again, including Orbit Around Selection.

The orbit follows your Preferences → Navigation settings: Turntable or Trackball, orbit
sensitivity, and Auto Perspective. The cursor stays fixed on screen while you drag.
Esc or right-click during the drag puts the view back.

Camera view and locked quad-view regions are left to Blender's orbit.

The toggle is stored in the add-on's preferences, so it survives restarts when preferences are saved.

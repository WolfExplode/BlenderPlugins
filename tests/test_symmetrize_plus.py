"""Headless tests for Symmetrize Plus. Run them inside Blender 4.0 or newer:

    blender --background --factory-startup --python-exit-code 1 --python tests/test_symmetrize_plus.py

Saved operator settings go to a temporary folder, so your own are untouched.
"""
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True
# SYMMETRIZE_PLUS_ROOT can point to another folder that contains the package.
sys.path.insert(0, os.environ.get("SYMMETRIZE_PLUS_ROOT", str(Path(__file__).resolve().parent.parent)))

import bmesh
import bpy
import numpy as np
from mathutils import Vector

import Symmetrize_Plus as addon
from Symmetrize_Plus import symmetry

flick = bpy.ops.mesh.symmetrize_plus_flick
SETTINGS = tempfile.TemporaryDirectory()
addon._operation_settings_path = lambda mode, create=False: Path(SETTINGS.name) / f"{mode}.json"


def mode(name):
    bpy.ops.object.mode_set(mode=name)


def read(collection, name="co", width=3):
    values = np.empty(len(collection) * width, np.float32)
    collection.foreach_get(name, values)
    return values.reshape(-1, width)


class SymmetrizePlusTest(unittest.TestCase):
    def setUp(self):
        if bpy.context.object and bpy.context.object.mode != 'OBJECT':
            mode('OBJECT')
        bpy.data.batch_remove([*bpy.data.objects, *bpy.data.meshes])
        bpy.context.tool_settings.mesh_select_mode = (True, False, False)

    def grid(self, size=9, *, flat=False):
        """Add a grid that is exactly symmetric across X and has no other symmetry."""
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=size - 1, y_subdivisions=size - 1, size=2)
        self.obj = bpy.context.object
        self.mesh = self.obj.data
        self.base = read(self.mesh.vertices)
        self.base[:, :2] = np.round(self.base[:, :2] * 64) / 64
        if not flat:
            self.base[:, 2] = np.abs(self.base[:, 0]) * .3 + self.base[:, 1] ** 3 * .2
        self.mesh.vertices.foreach_set("co", self.base.ravel())
        self.mesh.update()
        self.partner = self.find_partners(self.base)
        self.positive = np.flatnonzero(self.base[:, 0] > 0)
        self.negative = self.partner[self.positive]
        return self.obj

    def find_partners(self, positions):
        lookup = {tuple(co): i for i, co in enumerate(positions.tolist())}
        return np.array([lookup[(-x, y, z)] for x, y, z in positions.tolist()])

    def select(self, indices):
        chosen = set(map(int, indices))
        self.mesh.polygons.foreach_set("select", [False] * len(self.mesh.polygons))
        self.mesh.edges.foreach_set("select", [False] * len(self.mesh.edges))
        self.mesh.vertices.foreach_set("select", [v.index in chosen for v in self.mesh.vertices])

    def selected(self):
        return {v.index for v in self.mesh.vertices if v.select}

    def move(self, index, offset):
        self.mesh.vertices[int(index)].co += Vector(offset)

    def add_keys(self, count=1):
        self.obj.shape_key_add(name="Basis")
        for number in range(count):
            self.obj.shape_key_add(name=f"Key {number}")
        self.obj.active_shape_key_index = 1

    def weights(self, group):
        return {v.index: g.weight for v in self.mesh.vertices for g in v.groups if g.group == group.index}

    def assert_symmetric(self, positions):
        rows = {tuple(np.round(co, 5) + 0.0) for co in positions.astype(float)}
        self.assertEqual(rows, {(-x + 0.0, y, z) for x, y, z in rows})


class CoreTest(unittest.TestCase):
    def test_pairs_match_brute_force(self):
        rng = np.random.default_rng(0)
        for axis in range(3):
            for limit in (1e-3, .1, .5):
                points = rng.uniform(-1, 1, (60, 3))
                mirrored = points[:30].copy()
                mirrored[:, axis] *= -1
                points[30:] = mirrored + rng.normal(0, 1e-3, mirrored.shape) * (rng.random((30, 1)) < .5)
                points = points.astype(np.float32)
                reflected = points.copy()
                reflected[:, axis] *= -1
                distance = np.linalg.norm(reflected[:, None] - points[None], axis=2)
                nearest = distance.argmin(axis=1)
                nearest[distance.min(axis=1) >= limit] = -1
                expected = [(i, int(j)) for i, j in enumerate(nearest) if i <= j and nearest[j] == i]
                for form in (points, points.tolist()):
                    self.assertEqual(symmetry.find_mirror_pairs(form, match_distance=limit, axis=axis), expected)

    def test_asymmetric_matches_brute_force(self):
        rng = np.random.default_rng(1)
        for noise in (0, .0005, .003):
            points = rng.uniform(-1, 1, (200, 3))
            points[100:] = points[:100] * (-1, 1, 1)
            points[:20] += rng.normal(0, 1, (20, 3)) * noise
            distance = np.linalg.norm((points * (-1, 1, 1))[:, None] - points[None], axis=2)
            expected = set(np.flatnonzero(distance.min(axis=1) >= symmetry.MATCH_DISTANCE).tolist())
            self.assertEqual(set(symmetry.find_asymmetric_indices(points)), expected)
            self.assertEqual(symmetry.has_asymmetric_coordinates(points), bool(expected))

    def test_empty_and_invalid(self):
        self.assertEqual(symmetry.find_mirror_pairs([]), [])
        self.assertFalse(symmetry.has_asymmetric_coordinates([]))
        with self.assertRaises(ValueError):
            symmetry.find_mirror_pairs([(0, 0), (1, 1), (2, 2)])


class EditToolsTest(SymmetrizePlusTest):
    def test_find_asymmetric(self):
        self.grid()
        moved = self.positive[5]
        self.move(moved, (0, 0, .05))
        self.select(range(len(self.base)))
        mode('EDIT')
        bpy.ops.mesh.symmetrize_plus_find_asymmetric()
        mode('OBJECT')
        self.assertEqual(self.selected(), {int(moved), int(self.partner[moved])})

    def test_find_asymmetric_in_mix(self):
        self.grid()
        self.add_keys()
        moved = self.positive[3]
        key = self.obj.active_shape_key
        key.data[int(moved)].co.z += .1
        for value, expected in ((0, set()), (1, {int(moved), int(self.partner[moved])})):
            key.value = value
            mode('EDIT')
            bpy.ops.mesh.symmetrize_plus_find_asymmetric()
            mode('OBJECT')
            self.assertEqual(self.selected(), expected)

    def test_find_asymmetric_keeps_shape_keys(self):
        for active in (0, 1):
            results = []
            for run in (False, True):
                self.setUp()
                self.grid()
                self.add_keys(2)
                self.obj.data.shape_keys.key_blocks[2].value = .5
                self.obj.active_shape_key_index = active
                mode('EDIT')
                bm = bmesh.from_edit_mesh(self.mesh)
                rng = random.Random(0)
                bmesh.ops.subdivide_edges(bm, edges=[e for e in bm.edges if rng.random() < .2], cuts=1)
                for vert in bm.verts:
                    vert.co.z += rng.uniform(-.1, .1)
                bmesh.update_edit_mesh(self.mesh)
                if run:
                    bpy.ops.mesh.symmetrize_plus_find_asymmetric()
                mode('OBJECT')
                results.append([read(self.mesh.vertices)] + [read(k.data) for k in self.mesh.shape_keys.key_blocks])
            for before, after in zip(*results):
                np.testing.assert_array_equal(before, after)

    def test_make_symmetric(self):
        self.grid()
        moved = self.negative[4]
        self.move(moved, (0, 0, .005))
        self.select([moved])
        mode('EDIT')
        bpy.ops.mesh.symmetrize_plus_make_symmetric()
        mode('OBJECT')
        np.testing.assert_allclose(read(self.mesh.vertices), self.base, atol=1e-6)

    def test_make_symmetric_respects_distance(self):
        self.grid()
        moved = self.negative[4]
        self.move(moved, (0, 0, .05))
        before = read(self.mesh.vertices)
        self.select([moved])
        mode('EDIT')
        bpy.ops.mesh.symmetrize_plus_make_symmetric()
        mode('OBJECT')
        np.testing.assert_array_equal(read(self.mesh.vertices), before)


class ShapeKeyTest(SymmetrizePlusTest):
    def run_key(self, in_mode, **options):
        """Deform the positive side, mirror it, and return the key's offsets from Basis."""
        self.grid()
        self.add_keys()
        self.offsets = np.zeros_like(self.base)
        self.offsets[self.positive] = np.random.default_rng(0).uniform(.01, .1, (len(self.positive), 3))
        key = self.obj.active_shape_key
        key.data.foreach_set("co", (self.base + self.offsets).ravel())
        if options.get("exclude_vertex_group"):
            self.obj.vertex_groups.new(name="Keep").add([int(self.negative[0])], 0, 'REPLACE')
        mode(in_mode)
        self.assertEqual(flick(shape_keys=True, direction='POSITIVE', axis='X', **options), {'FINISHED'})
        self.assertEqual(self.obj.mode, in_mode)
        mode('OBJECT')
        return read(self.obj.active_shape_key.data) - self.base

    def test_mirrors_deformation(self):
        for in_mode in ('EDIT', 'SCULPT'):
            with self.subTest(in_mode):
                self.setUp()
                result = self.run_key(in_mode)
                np.testing.assert_allclose(result[self.positive], self.offsets[self.positive], atol=1e-6)
                np.testing.assert_allclose(
                    result[self.negative], self.offsets[self.positive] * (-1, 1, 1), atol=2e-4)

    def test_exclude_group(self):
        result = self.run_key('EDIT', exclude_vertex_group="Keep")
        np.testing.assert_allclose(result[self.negative[0]], 0, atol=1e-6)
        self.assertGreater(np.abs(result[self.negative[1:]]).min(), .005)


class MeshTest(SymmetrizePlusTest):
    def symmetrize(self, **options):
        mode('EDIT')
        self.assertEqual(flick(axis='X', **{'direction': 'POSITIVE', **options}), {'FINISHED'})
        mode('OBJECT')

    def test_symmetrize(self):
        for direction, side in (('POSITIVE', 1), ('NEGATIVE', -1)):
            with self.subTest(direction):
                self.setUp()
                self.grid()
                index = int(self.positive[7] if side > 0 else self.negative[7])
                self.move(index, (0, 0, .4))
                peak = self.mesh.vertices[index].co.z
                self.symmetrize(direction=direction, remove_redundant_center=False)
                positions = read(self.mesh.vertices)
                self.assertEqual(len(positions), len(self.base))
                self.assert_symmetric(positions)
                self.assertEqual(int((np.abs(positions[:, 2] - peak) < 1e-5).sum()), 2)

    def test_remove(self):
        self.grid()
        self.symmetrize(remove=True)
        positions = read(self.mesh.vertices)
        self.assertGreaterEqual(positions[:, 0].min(), 0)
        self.assertEqual(len(positions), int((self.base[:, 0] >= 0).sum()))

    def test_redundant_center(self):
        self.grid(flat=True)
        before = len(self.mesh.polygons)
        self.symmetrize(remove_redundant_center=True)
        self.assertLess(len(self.mesh.polygons), before)

    # bmesh.ops.symmetrize leaves the faces beside the center seam out of its
    # result, so they get their own tests.
    def is_seam_face(self, face):
        return any(abs(self.mesh.vertices[i].co.x) < 1e-6 for i in face.vertices)

    def check_uv_offset(self, *, seam):
        self.grid()
        self.symmetrize(remove_redundant_center=False, offset_uvs=True, uv_offset=(3, 0))
        uvs = read(self.mesh.uv_layers.active.data, "uv", 2)
        faces = [face for face in self.mesh.polygons if self.is_seam_face(face) == seam]
        self.assertTrue(faces)
        for face in faces:
            self.assertEqual(bool(uvs[list(face.loop_indices), 0].min() >= 2.9), face.center.x < 0)

    def test_uv_offset(self):
        self.check_uv_offset(seam=False)

    def test_uv_offset_beside_seam(self):
        self.check_uv_offset(seam=True)

    def check_custom_normals(self, method, *, seam):
        self.setUp()
        self.grid()
        normals = np.random.default_rng(0).normal(0, .2, self.base.shape) + (0, 0, 1)
        normals /= np.linalg.norm(normals, axis=1, keepdims=True)
        self.mesh.normals_split_custom_set_from_vertices(normals.tolist())
        self.symmetrize(custom_normal_method=method)
        if bpy.app.version < (4, 1, 0):
            self.mesh.calc_normals_split()

        def key(co, sign=1):
            return tuple(round(c, 4) + 0.0 for c in (sign * co[0], co[1], co[2]))

        def corners(face):
            for loop in face.loop_indices:
                yield self.mesh.vertices[self.mesh.loops[loop].vertex_index].co, self.mesh.loops[loop].normal

        found = {(key(face.center), key(co)): normal.copy()
                 for face in self.mesh.polygons for co, normal in corners(face)}
        sources = [face for face in self.mesh.polygons if face.center.x > 0 and self.is_seam_face(face) == seam]
        self.assertTrue(sources)
        for face in sources:
            for co, normal in corners(face):
                other = found[key(face.center, -1), key(co, -1)]
                self.assertLess((other - Vector((-normal.x, normal.y, normal.z))).length, 2e-3)

    def test_custom_normals(self):
        for method in ('INDEX', 'LOCATION'):
            with self.subTest(method):
                self.check_custom_normals(method, seam=False)

    def test_custom_normals_beside_seam(self):
        for method in ('INDEX', 'LOCATION'):
            with self.subTest(method):
                self.check_custom_normals(method, seam=True)

    def test_partial_keeps_existing_uvs(self):
        self.grid()
        chosen = self.positive[self.base[self.positive, 1] > 0]
        self.select([*chosen, *np.flatnonzero((self.base[:, 0] == 0) & (self.base[:, 1] > 0))])
        for edge in self.mesh.edges:
            edge.select = all(self.mesh.vertices[i].select for i in edge.vertices)
        for face in self.mesh.polygons:
            face.select = all(self.mesh.vertices[i].select for i in face.vertices)
        faces, picked = len(self.mesh.polygons), sum(face.select for face in self.mesh.polygons)
        self.symmetrize(partial=True, offset_uvs=True, uv_offset=(3, 0))
        uvs = read(self.mesh.uv_layers.active.data, "uv", 2)
        offset = [bool(uvs[list(face.loop_indices), 0].min() >= 2.9) for face in self.mesh.polygons]
        self.assertEqual(len(offset), faces + picked)
        self.assertEqual(sum(offset), picked)
        self.assertEqual(sum(face.select for face in self.mesh.polygons), 2 * picked)


class WeightTest(SymmetrizePlusTest):
    def paint(self, name="Bone.L"):
        group = self.obj.vertex_groups.new(name=name)
        for number, index in enumerate(self.positive.tolist()):
            group.add([index], (number % 4) / 4, 'REPLACE')
        self.obj.vertex_groups.active_index = group.index
        return group

    def test_directional(self):
        self.grid()
        group = self.paint()
        before = self.weights(group)
        mode('WEIGHT_PAINT')
        flick(direction='POSITIVE', flick_direction='NEGATIVE_X')
        after = self.weights(group)
        for index, weight in before.items():
            self.assertEqual(after[index], weight)
            self.assertEqual(after.get(int(self.partner[index]), 0), weight)

    def test_directional_mask(self):
        self.grid()
        group = self.paint()
        allowed = set(self.negative[::2].tolist())
        self.select(allowed)
        self.mesh.use_paint_mask_vertex = True
        mode('WEIGHT_PAINT')
        flick(direction='POSITIVE', flick_direction='NEGATIVE_X')
        self.assertEqual(self.selected(), allowed)
        after = self.weights(group)
        for index in self.negative.tolist():
            expected = after[int(self.partner[index])] if index in allowed else 0
            self.assertEqual(after.get(index, 0), expected)

    def test_paired_bone(self):
        self.grid()
        source = self.paint()
        target = self.obj.vertex_groups.new(name="Bone.R")
        target.add(list(range(len(self.base))), .9, 'REPLACE')
        self.obj.vertex_groups.active_index = source.index
        before = self.weights(source)
        mode('WEIGHT_PAINT')
        flick(mirror_paired_bones=True)
        self.assertEqual(self.weights(source), before)
        self.assertEqual(self.weights(target), {int(self.partner[i]): w for i, w in before.items()})

    def test_topology(self):
        # Suzanne's edge flow is irregular enough for Blender's topology mirror to
        # pair most of her.
        # Moving her vertices leaves nothing to match by position.
        matched = {}
        for use_topology in (False, True):
            self.setUp()
            bpy.ops.mesh.primitive_monkey_add()
            self.obj = bpy.context.object
            self.mesh = self.obj.data
            base = read(self.mesh.vertices)
            self.partner = self.find_partners(base)
            self.positive = np.flatnonzero(base[:, 0] > 0)
            group = self.obj.vertex_groups.new(name="Bone.L")
            for index in self.positive.tolist():
                group.add([index], (index % 7 + 1) / 8, 'REPLACE')
            before = self.weights(group)
            moved = base + np.random.default_rng(0).uniform(-.02, .02, base.shape).astype(np.float32)
            self.mesh.vertices.foreach_set("co", moved.ravel())
            self.mesh.update()
            mode('WEIGHT_PAINT')
            flick(use_topology=use_topology, direction='POSITIVE', flick_direction='NEGATIVE_X')
            after = self.weights(group)
            matched[use_topology] = sum(after.get(int(self.partner[i]), 0) == w for i, w in before.items())
        self.assertEqual(matched[False], 0)
        self.assertGreater(matched[True], len(before) * .75)


class ModalTest(SymmetrizePlusTest):
    def start(self, context_mode):
        """Invoke the gizmo on a stand-in operator, since Blender has no viewport here."""
        self.grid()
        self.add_keys()
        cls = addon.MESH_OT_symmetrize_plus_flick
        op = SimpleNamespace(
            shape_keys=False, partial=False, remove=False, flick_direction="", direction='POSITIVE', axis='X',
            snap_shape_key_center=False, mirror_custom_normals=True,
            report=lambda *args: None, draw_HUD=lambda *args: None, draw_VIEW3D=lambda *args: None,
            executed=False, _update_flick=lambda context: None,
        )
        op.finish = lambda: cls.finish(op)
        op._restore_axis_locks = lambda: cls._restore_axis_locks(op)

        def execute(context):
            op.executed = True
            return {'FINISHED'}
        op.execute = execute
        self.context = SimpleNamespace(
            active_object=self.obj, mode=context_mode, region=None, region_data=None, preferences=bpy.context.preferences,
            area=SimpleNamespace(tag_redraw=lambda: None),
            window_manager=SimpleNamespace(modal_handler_add=lambda op: None),
        )
        point = lambda *args, **kwargs: Vector((0, 0, 0))
        with mock.patch.multiple(
                addon, region_2d_to_origin_3d=point, region_2d_to_vector_3d=point, region_2d_to_location_3d=point,
                _zoom_factor=lambda *args, **kwargs: 1, _restore_operation_settings=lambda *args: True):
            self.assertEqual(cls.invoke(op, self.context, self.event('X')), {'RUNNING_MODAL'})
        return op

    def event(self, kind):
        return SimpleNamespace(type=kind, value='PRESS', ctrl=False, shift=False, alt=False,
                               mouse_region_x=0, mouse_region_y=0)

    def send(self, op, kind):
        with mock.patch.object(addon, "_force_ui_update", lambda context: None):
            return addon.MESH_OT_symmetrize_plus_flick.modal(op, self.context, self.event(kind))

    def test_axis_locks_survive(self):
        for context_mode in ('SCULPT', 'PAINT_WEIGHT', 'EDIT_MESH'):
            for last in ('SPACE', 'ESC'):
                with self.subTest(context_mode, last=last):
                    self.setUp()
                    op = self.start(context_mode)
                    self.send(op, 'MOUSEMOVE')
                    self.send(op, last)
                    self.assertEqual(op.executed, last == 'SPACE')
                    self.assertEqual(addon._locked_axes(self.obj), ['X', 'Y', 'Z'])

    def test_shape_key_shortcut(self):
        for context_mode, before, after in (('SCULPT', True, True), ('EDIT_MESH', False, True)):
            with self.subTest(context_mode):
                self.setUp()
                op = self.start(context_mode)
                self.assertEqual(op.shape_keys, before)
                self.send(op, 'K')
                self.assertEqual(op.shape_keys, after)
                self.send(op, 'ESC')


if __name__ == "__main__":
    addon.register()
    try:
        result = unittest.main(argv=[__file__], exit=False, verbosity=1).result
    finally:
        addon.unregister()
        SETTINGS.cleanup()
    if not result.wasSuccessful():
        raise SystemExit(1)

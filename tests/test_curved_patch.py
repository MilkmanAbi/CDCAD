"""A hole removed from a curved surface leaves that surface, not a flat patch."""
import math

import numpy as np
import pytest
import trimesh

from cdcad.features import modify
from cdcad.mesh import boolean
from cdcad.surfaces import fit


def cylinder(radius, height, axis=(0, 0, 1), at=(0, 0, 0)):
    mesh = trimesh.creation.cylinder(radius, height, sections=96)
    mesh.apply_transform(trimesh.geometry.align_vectors([0, 0, 1], axis))
    mesh.apply_translation(at)
    return mesh


ROD = cylinder(20, 60)


@pytest.mark.parametrize("solid, hole", [
    (ROD, cylinder(6, 20, (1, 0, 0), (20, 0, 3))),
    (ROD, cylinder(5, 60, (1, 0, 0), (0, 0, 3))),
    (ROD, cylinder(4, 40, (1, 0, 0), (20, 8, 3))),
    (boolean("difference", [ROD, cylinder(15, 70)]), cylinder(5, 20, (1, 0, 0), (18, 0, 3))),
    (trimesh.creation.icosphere(5, 20), cylinder(5, 20, (0, .6, .8), (0, 12, 16))),
    (trimesh.creation.cone(30, 60, sections=128), cylinder(4, 20, (1, 0, 0), (20, 0, 20))),
], ids=["blind", "through", "off centre", "tube", "ball", "cone"])
def test_the_surface_comes_back(solid, hole):
    drilled, notes = boolean("difference", [solid, hole]), []
    size = 2*(hole.bounding_cylinder.primitive.radius)
    after = modify(drilled, [{"where": {"kind": "hole", "diameter": size}, "remove": True}], notes)
    assert after.is_volume and notes == []
    # Closed flat it would miss about a tenth of a percent to a few percent of the hole.
    assert abs(after.volume - solid.volume) < 3e-4*(solid.volume - drilled.volume)


@pytest.mark.parametrize("kind", ["plane", "cylinder", "sphere", "cone"])
def test_fit_finds_what_was_sampled(kind):
    rng = np.random.default_rng(3)
    a, h = rng.uniform(0, 2, 400), rng.uniform(-5, 5, 400)
    out = np.column_stack([np.cos(a), np.sin(a), 0*a])
    if kind == "plane":
        points, normals = np.column_stack([a, h, 0*a]), np.tile([0., 0, 1], (400, 1))
    elif kind == "cylinder":
        points, normals = 8*out + h[:, None]*[0, 0, 1], out
    elif kind == "sphere":
        normals = np.column_stack([np.cos(a)*np.cos(h/5), np.sin(a)*np.cos(h/5), np.sin(h/5)])
        points = 8*normals
    else:
        points = (8 - 0.5*h)[:, None]*out + h[:, None]*[0, 0, 1]
        normals = (out + [0, 0, 0.5])/math.hypot(1, 0.5)
    points[:20] += rng.normal(0, 3, (20, 3))  # strays
    found = fit(kind, points + rng.normal(0, 0.01, points.shape), normals, noise=0.01)
    assert np.abs(found.distance(points[20:])).max() < 0.02

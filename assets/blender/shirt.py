"""Generate two synthetic T-shirts in Blender. See README.md for the offline check."""

import argparse
import math
import statistics
import sys
from collections import defaultdict
from time import perf_counter

import bmesh
import bpy
from mathutils.bvhtree import BVHTree

# Panel grid in columns from centre and rows from hem. Distances in metres.
SIDE, CUFF, NECK = 12, 20, 4
UNDERARM, SHOULDER = 22, 32
CHEST = UNDERARM - 1
SIZES = {"M": 0.96, "L": 1.04}
BODY_CHEST = 0.98


def section(col):
    angle = math.pi * col / (2 * SIDE)
    return math.sin(angle), 0.72 * math.cos(angle)


# Scale against the polygonal section, including both panels.
UNIT_GIRTH = 2 * sum(math.dist(section(i), section(i + 1)) for i in range(-SIDE, SIDE))


def point(col, row, panel, radius):
    """Shape the two panels around an elliptical torso. Return position and seam flag."""
    c = abs(col)
    x, depth = section(min(c, SIDE))
    x *= radius
    depth *= radius
    z = 0.68 * row / SHOULDER
    sewn = c == SIDE and row <= UNDERARM
    if row >= UNDERARM:
        height = (row - UNDERARM) / (SHOULDER - UNDERARM)
        # Blend into the open neck and the two sleeve tubes.
        neck = max(0, math.cos(math.pi * min(c, NECK) / (2 * NECK)))
        depth = depth * (1 - height) + 0.06 * neck * height
        depth += 0.065 * math.sin(math.pi * height) * (min(c, SIDE) / SIDE) ** 4
        extension = max(0, c - SIDE) / (CUFF - SIDE)
        x += 0.17 * extension
        z -= 0.06 * extension + (0.07 if panel < 0 else 0.02) * neck * height
        sewn = (row == UNDERARM and c >= SIDE) or (row == SHOULDER and c >= NECK)
    return (math.copysign(x, col), 0 if sewn else panel * depth, z), sewn


def shirt(size):
    vertices, faces, uvs = [], [], []
    indices = {}
    chest = []
    radius = SIZES[size] / UNIT_GIRTH
    for panel in (-1, 1):
        grid = {}
        for row in range(SHOULDER + 1):
            width = SIDE if row < UNDERARM else CUFF
            for col in range(-width, width + 1):
                xyz, sewn = point(col, row, panel, radius)
                key = (col, row, 0 if sewn else panel)
                if key not in indices:
                    indices[key] = len(vertices)
                    vertices.append(xyz)
                grid[col, row] = indices[key]
                if (col - 1, row - 1) not in grid or (col, row - 1) not in grid:
                    continue
                quad = [(col - 1, row - 1), (col, row - 1), (col, row), (col - 1, row)]
                if panel > 0:
                    quad.reverse()
                faces.append([grid[p] for p in quad])
                # UVs live on loops so the shared seam can have two coordinates.
                uvs.extend((0.5 + panel * (0.25 - i * 0.23 / CUFF), 0.02 + j * 0.96 / SHOULDER) for i, j in quad)
        chest.extend(grid[-panel * i, CHEST] for i in range(-SIDE, SIDE))

    mesh = bpy.data.meshes.new(f"Cachivache shirt {size}")
    mesh.from_pydata(vertices, [], faces)
    layer = mesh.uv_layers.new(name="Panels")
    for loop, uv in zip(layer.data, uvs, strict=True):
        loop.uv = uv
    mesh.update()
    return mesh, chest


def openings(bm):
    neighbours = defaultdict(set)
    for edge in bm.edges:
        if edge.is_boundary:
            a, b = edge.verts
            neighbours[a].add(b)
            neighbours[b].add(a)
        else:
            assert edge.is_manifold and edge.is_contiguous, "broken seam or inconsistent winding"
    assert all(len(adjacent) == 2 for adjacent in neighbours.values())
    lengths = []
    while neighbours:
        todo = {next(iter(neighbours))}
        count = 0
        while todo:
            vertex = todo.pop()
            if vertex in neighbours:
                count += 1
                todo.update(neighbours.pop(vertex))
        lengths.append(count)
    return sorted(lengths)


def check(mesh, chest, size):
    assert not mesh.validate(), "Blender repaired invalid geometry"
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.faces.ensure_lookup_table()
        assert openings(bm) == [16, 20, 20, 48], "expected neck, two cuffs and hem"
        assert all(len(face.verts) == 4 and face.calc_area() > 1e-8 for face in bm.faces)
        tree = BVHTree.FromBMesh(bm)
        for i, j in tree.overlap(tree):
            if i < j:
                assert set(bm.faces[i].verts).intersection(bm.faces[j].verts), "non-adjacent faces intersect"
    finally:
        bm.free()

    layer = mesh.uv_layers["Panels"]
    for face in mesh.polygons:
        uv = [layer.data[i].uv for i in face.loop_indices]
        assert all(0 < v.y < 1 and 0 < v.x < 1 for v in uv)
        assert all(v.x < 0.49 for v in uv) or all(v.x > 0.51 for v in uv)
        assert (uv[1] - uv[0]).cross(uv[3] - uv[0]) > 0

    ring = [mesh.vertices[i].co for i in chest]
    girth = sum((p - ring[i - 1]).length for i, p in enumerate(ring))
    assert abs(girth - SIZES[size]) < 1e-5
    return girth - BODY_CHEST


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="validate and discard the meshes")
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
    if args.runs < 1 or (args.runs != 1 and not args.check):
        parser.error("use a positive run count and --check for repeated runs")
    timings = defaultdict(list)
    ease = {}
    for _ in range(args.runs):
        for size, offset in (("M", -0.4), ("L", 0.4)):
            start = perf_counter()
            mesh, ring = shirt(size)
            built = perf_counter()
            if args.check:
                try:
                    ease[size] = check(mesh, ring, size)
                    timings["build"].append((built - start) * 1000)
                    timings["check"].append((perf_counter() - built) * 1000)
                finally:
                    bpy.data.meshes.remove(mesh)
            else:
                obj = bpy.data.objects.new(mesh.name, mesh)
                bpy.context.collection.objects.link(obj)
                obj.location.x = offset
    if args.check:
        assert ease["M"] < 0 < ease["L"]
        for size, difference in ease.items():
            print(f"{size} chest ease {difference * 100:+.1f} cm")
        for stage, samples in timings.items():
            p95 = sorted(samples)[math.ceil(0.95 * len(samples)) - 1]
            print(f"{stage} n={len(samples)} median {statistics.median(samples):.2f} ms p95 {p95:.2f} ms")


if __name__ == "__main__":
    main()

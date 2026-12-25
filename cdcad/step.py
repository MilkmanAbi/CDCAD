"""STEP (ISO 10303-21, AP214) export of a mesh as a faceted boundary representation.

CDCAD works on triangle meshes, so the STEP file holds planar faces, not curved surfaces:
each face is a PLANE bounded by POLY_LOOPs inside a FACETED_BREP. Coplanar neighbouring
triangles are merged into one polygon face (with holes where needed), so a box comes out
as six faces and a plate with a hole as a handful, which is what CAD programs show as
faces you can pick and measure. Curved areas stay as many small flat faces.

The file is plain text and byte-identical for identical meshes.
"""
import numpy as np

from ._common import VERSION

# Coplanar triangles become one face only if their corners lie this close to its plane (mm).
FLATNESS = 1e-4
# Facets whose normals differ by less than this are merged (radians, about 0.06 degrees).
COPLANAR_ANGLE = 1e-3


def _number(value):
    """A STEP REAL: always has a decimal point; exponent written with E."""
    value = float(value)
    if value == 0:
        return "0."
    text = format(value, ".12g")
    if "e" in text:
        mantissa, exponent = text.split("e")
        if "." not in mantissa:
            mantissa += "."
        return f"{mantissa}E{int(exponent)}"
    return text if "." in text else text + "."


def _string(text):
    """A STEP string: quotes and backslashes doubled, anything outside ASCII as \\X2\\ UTF-16 codes."""
    out = []
    for c in str(text):
        if c in "'\\":
            out.append(c*2)
        elif " " <= c <= "~":
            out.append(c)
        else:
            out.append(f"\\X2\\{c.encode('utf-16-be').hex().upper()}\\X0\\")
    return "'" + "".join(out) + "'"


def _loops(faces):
    """Boundary loops (vertex index lists, wound like the faces) of a patch of triangles,
    or None when the boundary touches itself and cannot be split into simple loops."""
    edges = set()
    for a, b, c in faces:
        edges.update(((a, b), (b, c), (c, a)))
    boundary = [e for e in edges if (e[1], e[0]) not in edges]
    following = {}
    for start, end in boundary:
        if start in following:
            return None  # two boundary edges leave one vertex: a pinch point
        following[start] = end
    loops = []
    while following:
        start, current = next(iter(following.items()))
        loop = [start]
        del following[start]
        while current != start:
            if current not in following:
                return None
            loop.append(current)
            current = following.pop(current)
        loops.append(loop)
    return loops


def _corners(points, loop):
    """The vertices of a loop that do not lie on the straight line between their neighbours."""
    ring = points[loop]
    a, b = ring - np.roll(ring, 1, axis=0), np.roll(ring, -1, axis=0) - ring
    scale = np.maximum(np.linalg.norm(a, axis=1)*np.linalg.norm(b, axis=1), 1e-300)
    bends = (np.linalg.norm(np.cross(a, b), axis=1)/scale > 1e-9) | ((a*b).sum(axis=1) < 0)
    return [v for v, keep in zip(loop, bends) if keep]


def _signed_area(points, loop, normal):
    ring = points[loop]
    return 0.5*float(np.dot(np.cross(ring, np.roll(ring, -1, axis=0)).sum(axis=0), normal))


def planar_faces(mesh):
    """[(normal, [outer loop, *hole loops])] covering every triangle of ``mesh``."""
    vertices = np.asarray(mesh.vertices, dtype=float)
    triangles = np.asarray(mesh.faces)
    normals = np.asarray(mesh.face_normals, dtype=float)
    grouped = np.zeros(len(triangles), dtype=bool)
    result = []
    for facet in mesh.facets:
        normal = normals[facet].mean(axis=0)
        normal /= np.linalg.norm(normal)
        if np.arccos(np.clip(normals[facet] @ normal, -1, 1)).max() > COPLANAR_ANGLE:
            continue
        heights = vertices[np.unique(triangles[facet])] @ normal
        if np.ptp(heights) > FLATNESS:
            continue
        loops = _loops(triangles[facet].tolist())
        if not loops:
            continue
        areas = [_signed_area(vertices, loop, normal) for loop in loops]
        outer = [i for i, area in enumerate(areas) if area > 0]
        if len(outer) != 1:
            continue  # not one outline with holes; keep its triangles instead
        result.append((normal, [loops[outer[0]]] + [loop for i, loop in enumerate(loops) if i != outer[0]]))
        grouped[facet] = True
    # A point in the middle of a straight side goes only if no face needs it as a corner:
    # otherwise two neighbours would describe their common side with different points.
    needed = set(np.unique(triangles[~grouped]).tolist())
    for _, loops in result:
        for loop in loops:
            needed.update(_corners(vertices, loop))
    trimmed = []
    for normal, loops in result:
        short = [[v for v in loop if v in needed] for loop in loops]
        trimmed.append((normal, [new if len(new) >= 3 else old for new, old in zip(short, loops)]))
    for index in np.flatnonzero(~grouped):
        trimmed.append((normals[index], [triangles[index].tolist()]))
    return trimmed


def export_step(mesh, name="part", description=None, parts=None):
    """STEP text (bytes) for a closed mesh whose coordinates are millimetres. ``name`` names the
    product; ``description`` (the recipe's description) goes in the file header. ``parts``,
    (name, mesh) pairs, become products of their own instead."""
    from .commands.mesh import solid_bodies
    lines = []

    def add(text):
        lines.append(text)
        return f"#{len(lines)}"

    context = add("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
    add(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{context})")
    product_context = add(f"PRODUCT_CONTEXT('',{context},'mechanical')")
    definition_context = add(f"PRODUCT_DEFINITION_CONTEXT('part definition',{context},'design')")
    length = add("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
    angle = add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
    solid_angle = add("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
    uncertainty = add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-06),{length},'distance_accuracy_value',"
                      "'confusion accuracy')")
    geometry = add(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({uncertainty}))"
                   f"GLOBAL_UNIT_ASSIGNED_CONTEXT(({length},{angle},{solid_angle}))REPRESENTATION_CONTEXT('',''))")
    origin = add("CARTESIAN_POINT('',(0.,0.,0.))")
    z_axis = add("DIRECTION('',(0.,0.,1.))")
    x_axis = add("DIRECTION('',(1.,0.,0.))")
    placement = add(f"AXIS2_PLACEMENT_3D('',{origin},{z_axis},{x_axis})")

    def direction(v):
        return add(f"DIRECTION('',({_number(v[0])},{_number(v[1])},{_number(v[2])}))")

    def solid(body, label):
        """One body as a FACETED_BREP."""
        vertices = np.asarray(body.vertices, dtype=float)
        point_ids = {}

        def point(index):
            if index not in point_ids:
                x, y, z = vertices[index]
                point_ids[index] = add(f"CARTESIAN_POINT('',({_number(x)},{_number(y)},{_number(z)}))")
            return point_ids[index]

        faces = []
        for normal, loops in planar_faces(body):
            bounds = []
            for k, loop in enumerate(loops):
                poly = add(f"POLY_LOOP('',({','.join(point(i) for i in loop)}))")
                bounds.append(add(f"{'FACE_OUTER_BOUND' if k == 0 else 'FACE_BOUND'}('',{poly},.T.)"))
            first = vertices[loops[0][0]]
            reference = vertices[loops[0][1]] - first
            reference -= np.dot(reference, normal)*normal
            reference /= np.linalg.norm(reference)
            frame = add(f"AXIS2_PLACEMENT_3D('',{point(loops[0][0])},{direction(normal)},{direction(reference)})")
            plane = add(f"PLANE('',{frame})")
            faces.append(add(f"FACE_SURFACE('',({','.join(bounds)}),{plane},.T.)"))
        shell = add(f"CLOSED_SHELL('',({','.join(faces)}))")
        return add(f"FACETED_BREP({_string(label)},{shell})")

    for label, part in parts or [(name, mesh)]:
        product = add(f"PRODUCT({_string(label)},{_string(label)},'',({product_context}))")
        formation = add(f"PRODUCT_DEFINITION_FORMATION('','',{product})")
        definition = add(f"PRODUCT_DEFINITION('design','',{formation},{definition_context})")
        shape = add(f"PRODUCT_DEFINITION_SHAPE('','',{definition})")
        add(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,({product}))")
        solids = ",".join(solid(body, label) for body in solid_bodies(part))
        representation = add(f"FACETED_BREP_SHAPE_REPRESENTATION({_string(label)},({solids},{placement}),{geometry})")
        add(f"SHAPE_DEFINITION_REPRESENTATION({shape},{representation})")

    header = [
        "ISO-10303-21;", "HEADER;",
        f"FILE_DESCRIPTION(({_string(description or 'CDCAD faceted solid')}),'2;1');",
        f"FILE_NAME({_string(name)},'1970-01-01T00:00:00',(''),(''),'CDCAD {VERSION}','CDCAD','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));", "ENDSEC;", "DATA;",
    ]
    body = [f"#{i}={text};" for i, text in enumerate(lines, start=1)]
    return ("\n".join(header + body + ["ENDSEC;", "END-ISO-10303-21;"]) + "\n").encode("ascii")

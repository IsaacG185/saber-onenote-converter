"""Turn Saber strokes into the InkML dialect that OneNote accepts."""

import math

MAX_COORD = 32767
MAX_FORCE = 32767

_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<inkml:ink xmlns:emma="http://www.w3.org/2003/04/emma" xmlns:msink="http://schemas.microsoft.com/ink/2010/main" xmlns:inkml="http://www.w3.org/2003/InkML">
  <inkml:definitions>
    <inkml:context xml:id="ctxCoordinatesWithPressure">
      <inkml:inkSource xml:id="inkSrcCoordinatesWithPressure">
        <inkml:traceFormat>
          <inkml:channel name="X" type="integer" max="32767" units="himetric"/>
          <inkml:channel name="Y" type="integer" max="32767" units="himetric"/>
          <inkml:channel name="F" type="integer" max="32767" units="dev"/>
        </inkml:traceFormat>
        <inkml:channelProperties>
          <inkml:channelProperty channel="X" name="resolution" value="1" units="1/himetric"/>
          <inkml:channelProperty channel="Y" name="resolution" value="1" units="1/himetric"/>
          <inkml:channelProperty channel="F" name="resolution" value="1" units="1/dev"/>
        </inkml:channelProperties>
      </inkml:inkSource>
    </inkml:context>
"""


def width_factor(force):
    """How much a brush's width is scaled for a force between 0 and 1.

    This is the curve Microsoft's own ink renderer (WPF) uses. OneNote's isn't
    documented, so line widths may differ slightly from what is predicted here.
    """
    return 1.5 * force + 0.25


def _force_for_factor(factor):
    return min(1.0, max(0.0, (factor - 0.25) / 1.5))


def centerline(stroke, use_pressure=True):
    """Return [(x, y, force)] in Saber units, matching how Saber smooths ink."""
    middle = _force_for_factor(1.0)
    if stroke.shape == "circle":
        cx, cy, r = stroke.geometry
        return [
            (cx + r * math.cos(a), cy + r * math.sin(a), middle)
            for a in (2 * math.pi * i / 72 for i in range(73))
        ]
    if stroke.shape == "rect":
        x, y, w, h = stroke.geometry
        corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
        return [(px, py, middle) for px, py in corners]

    points = stroke.points
    simulate = stroke.simulate_pressure and stroke.pressure_enabled
    if len(points) <= 3 and not simulate:
        # Too few points to show a gradual change of width, so keep it even.
        known = [p for _, _, p in points if p is not None]
        average = sum(known) / len(known) if known else 0.5
        points = [(x, y, average) for x, y, _ in points]
    t = 0.15 + (1 - stroke.streamline) * 0.85
    x, y, p = points[0]
    smoothed = [(x, y, 0.5 if p is None else p)]
    last = len(points) - 1
    for i in range(1, len(points)):
        nx, ny, np = points[i]
        np = 0.5 if np is None else np
        if i == last:
            x, y, p = nx, ny, np
        else:
            px, py, pp = smoothed[-1]
            x, y, p = px + (nx - px) * t, py + (ny - py) * t, pp + (np - pp) * t
        smoothed.append((x, y, p))

    if simulate:
        smoothed = _simulate_pressure(smoothed, stroke.size)
    if stroke.tool != "ShapePen":
        smoothed = _round_corners(smoothed)
    thinning = stroke.thinning if use_pressure else 0
    return [
        (x, y, _force_for_factor(1 - 2 * thinning * (0.5 - p))) for x, y, p in smoothed
    ]


def _round_corners(points):
    """Saber draws curves through midpoints; add points where that would show."""
    if len(points) < 4:
        return points
    out = [points[0]]
    for a, b, c in zip(points, points[1:], points[2:]):
        ux, uy, vx, vy = b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]
        lengths = math.hypot(ux, uy) * math.hypot(vx, vy)
        cosine = (ux * vx + uy * vy) / lengths if lengths else 1
        bulge = math.hypot(vx - ux, vy - uy) / 8  # gap between corner and curve
        if bulge < 0.3 or cosine < 0:  # invisible, or a deliberate sharp turn
            out.append(b)
            continue
        start = tuple((p + q) / 2 for p, q in zip(a, b))
        end = tuple((p + q) / 2 for p, q in zip(b, c))
        steps = min(8, 2 + int(math.sqrt(bulge) * 2))
        for i in range(steps + 1):
            t = i / steps
            out.append(tuple(
                (1 - t) ** 2 * p + 2 * t * (1 - t) * q + t * t * r
                for p, q, r in zip(start, b, end)
            ))
    out.append(points[-1])
    return out


def _simulate_pressure(points, size):
    """Faster movement means a thinner line, as in perfect-freehand."""
    speeds = [0.0] + [
        min(1.0, math.hypot(b[0] - a[0], b[1] - a[1]) / size) if size else 0.0
        for a, b in zip(points, points[1:])
    ]

    def step(pressure, speed):
        return min(1.0, pressure + ((1 - speed) - pressure) * (speed * 0.275))

    # Start from a running average so that lines don't begin with a blob.
    pressure = points[0][2]
    for speed in speeds[: min(10, len(speeds) - 1)]:
        pressure = (pressure + step(pressure, speed)) / 2
    out = []
    for (x, y, _), speed in zip(points, speeds):
        pressure = step(pressure, speed)
        out.append((x, y, pressure))
    return out


def _mix(color, other, amount):
    return tuple(round(o + (c - o) * amount) for c, o in zip(color, other))


def brush_for(stroke, scale):
    """Return (width, height, color, transparency, raster op) for a stroke."""
    alpha = stroke.color >> 24
    rgb = (stroke.color >> 16 & 255, stroke.color >> 8 & 255, stroke.color & 255)
    raster, transparency = "copyPen", 255 - alpha
    if stroke.is_highlighter:
        # Saber lays highlighters down at 100/255 opacity whatever their alpha.
        # A pale opaque colour in "maskPen" mode looks the same on white paper
        # and still lets text below show through.
        rgb, raster, transparency = _mix(rgb, (255, 255, 255), 100 / 255), "maskPen", 0
    elif stroke.tool == "Pencil":
        rgb = _mix(rgb, (255, 255, 255), 0.6)  # Saber's own flat stand-in for graphite
    width = max(1, round(stroke.size * scale))
    return width, width, "#%02X%02X%02X" % rgb, transparency, raster


def _simplify(points, tolerance):
    """Douglas-Peucker, iterative so long strokes can't overflow the stack."""
    if len(points) < 3 or tolerance <= 0:
        return points
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = points[a][:2]
        dx, dy = points[b][0] - ax, points[b][1] - ay
        length2 = dx * dx + dy * dy
        worst, index = tolerance, None
        for i in range(a + 1, b):
            px, py = points[i][0] - ax, points[i][1] - ay
            u = min(1, max(0, (px * dx + py * dy) / length2)) if length2 else 0
            distance = math.hypot(px - u * dx, py - u * dy)
            if distance > worst:
                worst, index = distance, i
        if index is not None:
            keep.add(index)
            stack += [(a, index), (index, b)]
    return [points[i] for i in sorted(keep)]


def build_inkml(strokes, scale, left, top, use_pressure=True, tolerance=0):
    """scale is himetric per Saber unit; left/top are in himetric.

    Returns (xml, number of points that had to be moved onto the page).
    """
    brushes, traces, clamped = {}, [], 0
    for stroke in strokes:
        brush = brushes.setdefault(brush_for(stroke, scale), len(brushes))
        coords, previous = [], None
        for x, y, force in centerline(stroke, use_pressure):
            x, y = round(left + x * scale), round(top + y * scale)
            inside = (min(MAX_COORD, max(0, x)), min(MAX_COORD, max(0, y)))
            clamped += inside != (x, y)
            if inside != previous:
                coords.append((*inside, round(force * MAX_FORCE)))
                previous = inside
        if len(coords) == 1:  # a dot still needs somewhere to go
            x, y, f = coords[0]
            coords.append((x + 1 if x < MAX_COORD else x - 1, y, f))
        body = ",".join("%d %d %d" % c for c in _simplify(coords, tolerance))
        traces.append(
            f'    <inkml:trace xml:id="t{len(traces)}" '
            f'contextRef="#ctxCoordinatesWithPressure" brushRef="#br{brush}">'
            f"{body}</inkml:trace>\n"
        )

    out = [_HEADER]
    for (width, height, color, transparency, raster), index in brushes.items():
        out.append(f"""    <inkml:brush xml:id="br{index}">
      <inkml:brushProperty name="width" value="{width}" units="himetric"/>
      <inkml:brushProperty name="height" value="{height}" units="himetric"/>
      <inkml:brushProperty name="color" value="{color}"/>
      <inkml:brushProperty name="transparency" value="{transparency}"/>
      <inkml:brushProperty name="tip" value="ellipse"/>
      <inkml:brushProperty name="rasterOp" value="{raster}"/>
      <inkml:brushProperty name="ignorePressure" value="false"/>
      <inkml:brushProperty name="antiAliased" value="true"/>
      <inkml:brushProperty name="fitToCurve" value="false"/>
    </inkml:brush>
""")
    out.append("  </inkml:definitions>\n  <inkml:traceGroup>\n")
    out += traces
    out.append("  </inkml:traceGroup>\n</inkml:ink>\n")
    return "".join(out), clamped

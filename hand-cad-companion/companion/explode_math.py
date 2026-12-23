"""Explode directions. Pure Python: the Blender add-on and the SOLIDWORKS link share it."""

MAX_FACTOR = 2.0
SNAP = 0.04         # below this value the model is fully assembled
MAX_LENGTH = 4.0    # longest exploded stack, in assembly diagonals


def effective(raw):
    return 0.0 if raw < SNAP else raw


def clamp(raw):
    return max(0.0, min(MAX_FACTOR, raw))


def _overlap(a, b, axis, slack):
    return min(a[1][axis], b[1][axis]) - max(a[0][axis], b[0][axis]) > slack


def stack_axis(boxes, slack):
    """The axis along which most parts lie on top of each other, or None."""
    if len(boxes) > 300:                    # the largest parts are enough for the decision
        boxes = sorted(boxes, key=lambda b: -sum((b[1][i] - b[0][i]) ** 2 for i in range(3)))[:300]
    score = [0, 0, 0]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            for axis in range(3):
                apart = abs((a[0][axis] + a[1][axis]) - (b[0][axis] + b[1][axis])) / 2
                if apart > slack and all(_overlap(a, b, k, slack) for k in range(3) if k != axis):
                    score[axis] += 1
    best = max(range(3), key=lambda k: score[k])
    others = max(score[k] for k in range(3) if k != best)
    return best if score[best] >= len(boxes) - 1 and score[best] > others else None


def stack_offsets(boxes, axis, diag):
    """Move layers along one axis until no layer touches the next one (at factor 1)."""
    slack = 0.02 * diag
    layers = []                             # each: [centre, low, high, part indexes]
    mid = [(b[0][axis] + b[1][axis]) / 2 for b in boxes]
    size = [b[1][axis] - b[0][axis] for b in boxes]
    lateral = [k for k in range(3) if k != axis]
    for i in sorted(range(len(boxes)), key=lambda i: (round(mid[i] / slack), -size[i], i)):
        last = layers[-1] if layers else None
        if last and abs(mid[i] - last[0]) <= slack and not any(
                all(_overlap(boxes[i], boxes[j], k, 0) for k in lateral) for j in last[3]):
            last[1], last[2] = min(last[1], boxes[i][0][axis]), max(last[2], boxes[i][1][axis])
            last[3].append(i)               # side by side, for example a circle of bolts
        else:
            layers.append([mid[i], boxes[i][0][axis], boxes[i][1][axis], [i]])
    gap, shift, end = 0.06 * diag, [], None
    for _, low, high, _ in layers:
        s = 0.0 if end is None else max(end + gap - low, shift[-1] + 0.1 * diag)
        shift.append(s)
        end = high + s
    length = end - layers[0][1]
    scale = min(1.0, MAX_LENGTH * diag / max(length, 1e-9))
    centre = (shift[0] + shift[-1]) / 2
    out = [[0.0, 0.0, 0.0] for _ in boxes]
    for s, layer in zip(shift, layers):
        for i in layer[3]:
            out[i][axis] = (s - centre) * scale
    return out


def offsets(boxes, axis="auto"):
    """boxes: [(min_xyz, max_xyz)] in assembly space. Returns one offset per box, for factor 1."""
    lo = [min(b[0][i] for b in boxes) for i in range(3)]
    hi = [max(b[1][i] for b in boxes) for i in range(3)]
    diag = max(sum((h - l) ** 2 for h, l in zip(hi, lo)) ** 0.5, 1e-9)
    same_centre = len({tuple(round((b[0][i] + b[1][i]) / diag, 2) for i in range(3))
                       for b in boxes}) == 1
    if axis in ("x", "y", "z"):
        a = "xyz".index(axis)
    elif same_centre:                       # nested parts only: use the longest axis
        a = max(range(3), key=lambda i: hi[i] - lo[i])
    else:
        a = stack_axis(boxes, 0.02 * diag)
    if a is not None:
        return stack_offsets(boxes, a, diag)
    # No clear stack: each part moves away from the centre and keeps its direction.
    return [[(b[0][i] + b[1][i] - lo[i] - hi[i]) / 2 * 1.5 for i in range(3)] for b in boxes]

"""Impedance of a track or a pair, from its cross section: a small field solver, so that one method fits every stackup.

The cross section is cut into cells that are small near the copper. The capacitance per length with the dielectrics (C) and
with air instead (C0) gives the impedance, 1 / (c * sqrt(C * C0)). Only the right half is calculated. The left edge is a
mirror for a single track, and at 0 V for a pair with opposite signals."""
import functools
import math

WAVE = 376.73  # ohms, impedance of free space
FINEST, GROWTH = 0.06, 0.3  # size of the first cell as a part of the smallest dimension, and how fast the cells grow


def lines(marks, size, near):
    """Grid lines through all marks. Between them cells start at size next to the copper and grow with the distance from it."""
    marks, out = sorted(set(marks)), []
    for a, b in zip(marks, marks[1:]):
        x, part = a, [a]
        while x < b:
            away = min(abs(x - n) for n in near), min(abs(b - n) for n in near)
            x += min(size + GROWTH * away[0], max(size + GROWTH * away[1], (b - x) / 2))
            part.append(x)
        stretch = (b - a) / (part[-1] - a)
        out += [a + (p - a) * stretch for p in part[:-1]]
    return out + [marks[-1]]


def solve(rows, right):
    """Symmetric band matrix, given as the diagonal and what is right of it. Changes rows and right."""
    band, count = len(rows[0]), len(rows)
    for k, row in enumerate(rows):
        for i in range(1, min(band, count - k)):
            if row[i]:
                f = row[i] / row[0]
                below = rows[k + i]
                below[:band - i] = [a - f * b for a, b in zip(below, row[i:])]
                right[k + i] -= f * right[k]
    for k in range(count - 1, -1, -1):
        row = rows[k]
        right[k] = (right[k] - sum(row[i] * right[k + i] for i in range(1, min(band, count - k)))) / row[0]
    return right


def capacitance(xs, ys, er, fixed):
    """Per length and relative to vacuum, for 1 V on the copper. er(i, j) for a cell, fixed(i, j) the voltage of a point or None."""
    nx, ny = len(xs), len(ys)
    dx, dy = [b - a for a, b in zip(xs, xs[1:])], [b - a for a, b in zip(ys, ys[1:])]
    cells = [[er(i, j) for j in range(ny - 1)] for i in range(nx - 1)]
    links = []
    for i in range(nx):
        for j in range(ny):
            if i < nx - 1:
                links.append(((i, j), (i + 1, j), (cells[i][j - 1] * dy[j - 1] * (j > 0) + (cells[i][j] * dy[j] if j < ny - 1 else 0)) / 2 / dx[i]))
            if j < ny - 1:
                links.append(((i, j), (i, j + 1), (cells[i - 1][j] * dx[i - 1] * (i > 0) + (cells[i][j] * dx[i] if i < nx - 1 else 0)) / 2 / dy[j]))
    volts = {(i, j): fixed(i, j) for i in range(nx) for j in range(ny)}
    number = {p: n for n, p in enumerate(p for p, v in volts.items() if v is None)}
    rows, right = [[0.0] * (ny + 1) for _ in number], [0.0] * len(number)
    for p, q, k in links:
        a, b = number.get(p), number.get(q)
        if a is not None:
            rows[a][0] += k
            if b is None:
                right[a] += k * volts[q]
        if b is not None:
            rows[b][0] += k
            if a is None:
                right[b] += k * volts[p]
        if a is not None and b is not None:
            rows[a][b - a] -= k
    found = solve(rows, right)
    volts.update((p, found[n]) for p, n in number.items())
    return 2 * sum(k * (volts[p] - volts[q]) ** 2 for p, q, k in links)


@functools.lru_cache(None)
def impedance(width, copper, below, above, mask, gap=None):
    """Ohms, for a pair between its halves, and ps per mm. below and above: (thickness, er) up to the plane, seen from the
    track. above is empty on an outer layer, then mask is its (thickness, er) or None. All in mm."""
    low, high = sum(t for t, _ in below), sum(t for t, _ in above)
    size = FINEST * min([width, low] + ([gap] if gap else []) + ([high] if above else []))
    left = gap / 2 if gap else 0
    edges = [left, left + width] if gap else [width / 2]  # a single track is mirrored in its middle
    layers, y = [], 0
    for t, e in reversed(below):
        layers.append((y, y + t, e))
        y += t
    top = y + copper
    if above:
        layers.append((y, top, below[0][1]))
        y = top
        for t, e in above:
            layers.append((y, y + t, e))
            y += t
    else:
        y = top + 12 * low
    far = edges[-1] + 6 * (min(low, high) if above else low) + 2 * width
    coat, coat_er = mask if mask and not above else (0, 1)
    xs = lines([0, far] + edges + ([edges[-1] + coat] if coat else []), size, edges)
    ys = lines([0, y, low, top] + [v for l in layers for v in l[:2]] + ([low + coat, top + coat] if coat else []), min(size, copper / 2), (low, top))

    def er(i, j):
        x, h = (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2
        for a, b, e in layers:
            if a < h < b:
                return e
        beside = max(edges[0] - x if gap else 0, x - edges[-1], 0)
        return coat_er if h < low + coat or beside < coat and h < top + coat else 1

    def fixed(i, j):
        if j == 0 or j == len(ys) - 1 or i == len(xs) - 1 or gap and i == 0:
            return 0
        if (edges[0] - 1e-9 <= xs[i] if gap else True) and xs[i] <= edges[-1] + 1e-9 and low - 1e-9 <= ys[j] <= top + 1e-9:
            return 1
    c, c0 = capacitance(xs, ys, er, fixed), capacitance(xs, ys, lambda i, j: 1, fixed)
    if gap:
        c, c0 = c / 2, c0 / 2  # of one half to 0 V in the middle
    return WAVE / math.sqrt(c * c0) * (2 if gap else 1), math.sqrt(c / c0) / 0.299792458

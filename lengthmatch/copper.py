"""What is connected on a net, how long the way between two pads is, and where the shortest missing links are."""
import collections
import heapq
import math


def on_layers(x, copper):
    """Copper layers an item touches."""
    if x['t'] in ('track', 'fill'):
        return {x['layer']}
    if x['t'] == 'via':
        a, b = (copper.index(e) if e in copper else 0 for e in x['ends'])
        return set(copper[min(a, b):max(a, b) + 1])
    l = set(x['layers'])
    if '*.Cu' in l:
        return set(copper)
    if 'F&B.Cu' in l:
        return {copper[0], copper[-1]}
    return l & set(copper)


def in_poly(p, poly):
    inside, j = False, poly[-1]
    for i in poly:
        if (i[1] > p[1]) != (j[1] > p[1]) and p[0] < (j[0] - i[0]) * (p[1] - i[1]) / (j[1] - i[1]) + i[0]:
            inside = not inside
        j = i
    return inside


def in_pad(p, pad, extra=0.0):
    dx, dy = p[0] - pad['at'][0], p[1] - pad['at'][1]
    if pad['shape'] == 'circle':
        if math.hypot(dx, dy) <= pad['w'] + extra + 0.005:
            return True
    else:
        c, s = math.cos(pad['rot']), math.sin(pad['rot'])
        if abs(dx * c - dy * s) <= pad['w'] + extra + 0.005 and abs(dx * s + dy * c) <= pad['h'] + extra + 0.005:
            return True
    return any(in_poly(p, q) for q in pad['polys'])


def to_segment(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    q = dx * dx + dy * dy
    s = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / q)) if q else 0.0
    return math.hypot(p[0] - a[0] - s * dx, p[1] - a[1] - s * dy)


class Fill:
    """A filled zone with its edges sorted by height, so that hit tests stay quick on big pours."""

    def __init__(self, pts):
        self.y0, self.rows = min(p[1] for p in pts), collections.defaultdict(list)
        j = pts[-1]
        for i in pts:
            for r in range(int(min(i[1], j[1]) - self.y0), int(max(i[1], j[1]) - self.y0) + 1):
                self.rows[r].append((i, j))
            j = i

    def has(self, p):
        inside = False
        if p[1] < self.y0:
            return False
        for i, j in self.rows.get(int(p[1] - self.y0), ()):
            if (i[1] > p[1]) != (j[1] > p[1]) and p[0] < (j[0] - i[0]) * (p[1] - i[1]) / (j[1] - i[1]) + i[0]:
                inside = not inside
        return inside

    def meets(self, pad):
        """True if the copper reaches the pad, also when it only does so by thermal spokes."""
        if self.has(pad['at']):
            return True
        r = math.hypot(pad['w'], pad['h']) + max((math.dist(pad['at'], q) for g in pad['polys'] for q in g), default=0)
        for row in range(int(pad['at'][1] - r - self.y0) - 1, int(pad['at'][1] + r - self.y0) + 1):
            for i, _ in self.rows.get(row, ()):
                if abs(i[0] - pad['at'][0]) <= r and in_pad(i, pad):
                    return True
        return any(self.has(p) for p in rim(pad) + [q for g in pad['polys'] for q in g])


def rim(pad):
    """Points around the edge of a pad."""
    w, h, out = pad['w'] * 0.98, pad['h'] * 0.98, []
    c, s = math.cos(pad['rot']), math.sin(pad['rot'])
    for k in range(24):
        a = math.pi * k / 12
        x, y = math.cos(a), math.sin(a)
        if pad['shape'] not in ('circle', 'oval'):
            f = 1 / max(abs(x), abs(y))
            x, y = x * f * 0.98, y * f * 0.98
        x, y = x * w, y * h
        out.append((pad['at'][0] + x * c + y * s, pad['at'][1] - x * s + y * c))
    return out


def ends(x):
    return [x['at']] if x['t'] in ('pad', 'via') else [x['pts'][0], x['pts'][-1]] if x['t'] == 'track' else []


def touch(a, b):
    for a, b in ((a, b), (b, a)):
        r = a['r'] if a['t'] == 'via' else a['w'] / 2 if a['t'] == 'track' else 0
        for p in ends(a):
            if b['t'] == 'pad' and in_pad(p, b, r):
                return True
            if b['t'] == 'via' and math.dist(p, b['at']) <= b['r'] + r:
                return True
            if b['t'] == 'track' and min(to_segment(p, u, v) for u, v in zip(b['pts'], b['pts'][1:])) <= b['w'] / 2 + r + 0.001:
                return True
        if a['t'] == b['t'] == 'pad' and any(in_pad(p, b) for p in rim(a) + [q for g in a['polys'] for q in g]):
            return True
    return False


def islands(items, copper):
    """Pads grouped by what is connected. Returns a list of pad lists."""
    solid = [x for x in items if x['t'] != 'fill']
    fills = [x for x in items if x['t'] == 'fill']
    layers = [on_layers(x, copper) for x in solid]
    root = list(range(len(items)))

    def find(i):
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i

    cells = collections.defaultdict(list)
    for i, x in enumerate(solid):
        q = x['pts'] if x['t'] == 'track' else [x['at']]
        h = x['w'] / 2 if x['t'] == 'track' else x['r'] if x['t'] == 'via' else math.hypot(x['w'], x['h']) + max((math.dist(x['at'], p) for g in x['polys'] for p in g), default=0)
        pieces = zip(q, q[1:]) if len(q) > 1 else [(q[0], q[0])]
        seen = set()
        for u, v in pieces:
            n = max(1, int(math.dist(u, v)))  # walk long tracks in 1 mm steps
            for k in range(n):
                a = (u[0] + (v[0] - u[0]) * k / n, u[1] + (v[1] - u[1]) * k / n)
                b = (u[0] + (v[0] - u[0]) * (k + 1) / n, u[1] + (v[1] - u[1]) * (k + 1) / n)
                for cx in range(math.floor(min(a[0], b[0]) - h), math.floor(max(a[0], b[0]) + h) + 1):
                    for cy in range(math.floor(min(a[1], b[1]) - h), math.floor(max(a[1], b[1]) + h) + 1):
                        seen.add((cx, cy))
        for c in seen:
            cells[c].append(i)
    for c in cells.values():
        for k, a in enumerate(c):
            for b in c[k + 1:]:
                if find(a) != find(b) and layers[a] & layers[b] and touch(solid[a], solid[b]):
                    root[find(a)] = find(b)
    for k, f in enumerate(fills):
        z, area = len(solid) + k, Fill(f['pts'])
        for i, x in enumerate(solid):
            if f['layer'] in layers[i] and find(i) != find(z) and (area.meets(x) if x['t'] == 'pad' else any(area.has(p) for p in ends(x))):
                root[find(i)] = find(z)
    out = collections.defaultdict(list)
    for i, x in enumerate(solid):
        if x['t'] == 'pad':
            out[find(i)].append(x)
    return list(out.values())


def airwires(groups):
    """Shortest straight lines that would join the islands."""
    if len(groups) < 2:
        return []
    left = {i: (1e18, None, None) for i in range(1, len(groups))}
    new, out = 0, []
    while left:
        for i in left:
            best = left[i]
            for p in groups[new]:
                for q in groups[i]:
                    d = math.dist(p['at'], q['at'])
                    if d < best[0]:
                        best = (d, p['at'], q['at'])
            left[i] = best
        new = min(left, key=lambda i: left[i][0])
        _, a, b = left.pop(new)
        out.append((a, b))
    return out


def paths(items, source, copper, depth, ps, tol):
    """Shortest route from the source pad to every other pad of one net."""
    pads = [x for x in items if x['t'] == 'pad']
    nodes, where, graph = [], collections.defaultdict(list), collections.defaultdict(list)

    def node(p, l):
        cx, cy = math.floor(p[0] * 2), math.floor(p[1] * 2)
        for a in (cx - 1, cx, cx + 1):
            for b in (cy - 1, cy, cy + 1):
                for i in where.get((l, a, b), ()):
                    if math.dist(nodes[i][0], p) < min(tol, 0.03):
                        return i
        return add(p, l)

    def add(p, l, hidden=False):
        nodes.append((p, l))
        if not hidden:
            where[l, math.floor(p[0] * 2), math.floor(p[1] * 2)].append(len(nodes) - 1)
        return len(nodes) - 1

    def join(a, b, mm, l, shape):
        graph[a].append((b, mm, l, shape))
        graph[b].append((a, mm, l, shape[::-1]))

    def near(p, r, l):
        for a in range(math.floor((p[0] - r) * 2), math.floor((p[0] + r) * 2) + 1):
            for b in range(math.floor((p[1] - r) * 2), math.floor((p[1] + r) * 2) + 1):
                yield from where.get((l, a, b), ())

    tracks = [x for x in items if x['t'] == 'track']
    tips = [(node(x['pts'][0], x['layer']), node(x['pts'][-1], x['layer'])) for x in tracks]
    for x, (a, b) in zip(tracks, tips):
        p, l, run = x['pts'], x['layer'], [0.0]
        for u, v in zip(p, p[1:]):
            run.append(run[-1] + math.dist(u, v))
        reach = min(x['w'] / 2, tol)
        stops = [(0.0, a), (run[-1], b)]
        for k, (u, v) in enumerate(zip(p, p[1:])):
            d = run[k + 1] - run[k]
            if not d:
                continue
            mid, half = ((u[0] + v[0]) / 2, (u[1] + v[1]) / 2), d / 2 + 0.06
            for i in set(near(mid, half, l)):
                q = nodes[i][0]
                if i in (a, b):
                    continue
                s = ((q[0] - u[0]) * (v[0] - u[0]) + (q[1] - u[1]) * (v[1] - u[1])) / d / d
                if 0 <= s <= 1 and math.dist(q, (u[0] + s * (v[0] - u[0]), u[1] + s * (v[1] - u[1]))) < reach:
                    stops.append((run[k] + s * d, i))
        stops.sort()

        def at(s):
            for k in range(len(p) - 1):
                if s <= run[k + 1] + 1e-9:
                    f = (s - run[k]) / ((run[k + 1] - run[k]) or 1)
                    return (p[k][0] + f * (p[k + 1][0] - p[k][0]), p[k][1] + f * (p[k + 1][1] - p[k][1]))
            return p[-1]

        for (s, i), (t, j) in zip(stops, stops[1:]):
            if i != j:
                join(i, j, t - s, l, [at(s)] + [p[k] for k in range(1, len(p) - 1) if s < run[k] < t] + [at(t)])

    def barrel(centre, radius, layers, test):
        """Join everything that ends in a via or a pad to its middle, and its layers to each other."""
        mid = {}
        for l in sorted(layers, key=copper.index):
            hits = [i for i in set(near(centre, radius, l)) if test(nodes[i][0])]
            if hits:
                mid[l] = add(centre, l, True)
                for i in hits:
                    join(i, mid[l], math.dist(nodes[i][0], centre), l, [nodes[i][0], centre])
        order = list(mid.items())
        for k, (l1, a) in enumerate(order):
            for l2, b in order[k + 1:]:
                join(a, b, abs(depth[l2] - depth[l1]), 'via', [centre, centre])
        return mid

    for v in (x for x in items if x['t'] == 'via'):
        barrel(v['at'], v['r'], on_layers(v, copper), lambda q, v=v: math.dist(q, v['at']) < v['r'])
    mids = {}
    for k, x in enumerate(pads):
        r = math.hypot(x['w'], x['h']) + sum(max((math.dist(x['at'], q) for q in poly), default=0) for poly in x['polys'])
        mids[k] = set(barrel(x['at'], r, on_layers(x, copper), lambda q, x=x: in_pad(q, x)).values())
    first = next(k for k, x in enumerate(pads) if x is source)
    heap = [(0.0, 0.0, i, -1, None) for i in mids[first]]
    done = {}
    while heap:
        t, mm, i, back, edge = heapq.heappop(heap)
        if i in done:
            continue
        done[i] = (t, mm, back, edge)
        for j, w, l, shape in graph[i]:
            if j not in done:
                heapq.heappush(heap, (t + w * ps.get(l, 6.9), mm + w, j, i, (w, l, shape)))
    out = {}
    for k, x in enumerate(pads):
        hit = min((done[i][:2] + (i,) for i in mids[k] if i in done), default=None)
        if k == first or hit is None:
            continue
        t, mm, i = hit
        chain = []
        while done[i][3]:
            chain.append(done[i][3])
            i = done[i][2]
        route, run = [], 0.0
        for w, l, shape in reversed(chain):
            if l == 'via':
                run += w * ps['via']
                route.append((shape[0][0], shape[0][1], run, ''))
                continue
            for m, q in enumerate(shape):
                if m:
                    run += math.dist(shape[m - 1], q) * ps.get(l, 6.9)
                route.append((q[0], q[1], run, l))
        out[k] = (mm, t, route)
    return pads, out


def thin(route, eps=0.01):
    """Drop points on straight lines. Keeps layer changes."""
    def rdp(p):
        if len(p) < 3:
            return p
        a, b = p[0], p[-1]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n, far, at = math.hypot(dx, dy), 0.0, 0
        for i in range(1, len(p) - 1):
            q = p[i]
            h = abs((q[0] - a[0]) * dy - (q[1] - a[1]) * dx) / n if n > 1e-9 else math.dist(q[:2], a[:2])
            if h > far:
                far, at = h, i
        return rdp(p[:at + 1])[:-1] + rdp(p[at:]) if far > eps else [a, b]
    out, run = [], []
    for q in route:
        if run and q[3] != run[-1][3]:
            out += rdp(run)
            run = []
        if run and math.dist(q[:2], run[-1][:2]) < 1e-6:
            continue
        run.append(q)
    return out + rdp(run)

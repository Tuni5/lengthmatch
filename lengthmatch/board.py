"""Reads a .kicad_pcb file into plain dicts: tracks, vias, pads, filled zones and the stackup."""
import math
import re
import time

TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)')
MARK = re.compile(r'"(?:[^"\\]|\\.)*"|[()]')
START = re.compile(r'\n(?:\t|  )\((?=\w)')
KIND = re.compile(r'\((\w+)')
WANTED = {'segment', 'arc', 'via', 'footprint', 'module', 'zone', 'net', 'layers', 'setup', 'general',
          'gr_line', 'gr_arc', 'gr_rect', 'gr_circle', 'gr_poly', 'version'}


class NotReady(Exception):
    """The file is still being written."""


def parse(text):
    """One s-expression as nested lists."""
    stack, cur = [], []
    for quoted, bracket, word in TOKEN.findall(text):
        if bracket == '(':
            stack.append(cur)
            cur = []
        elif bracket == ')':
            if not stack:
                break
            stack[-1].append(cur)
            cur = stack.pop()
        else:
            cur.append(word or quoted.replace('\\"', '"').replace('\\\\', '\\'))
    return cur[0] if cur else []


def sub(node, name):
    for x in node:
        if isinstance(x, list) and x and x[0] == name:
            return x
    return None


def subs(node, name):
    return [x for x in node if isinstance(x, list) and x and x[0] == name]


def point(node, name):
    p = sub(node, name)
    return (float(p[1]), float(p[2])) if p else None


def number(node, name, default=0.0):
    p = sub(node, name)
    try:
        return float(p[1])
    except (TypeError, IndexError, ValueError):
        return default


def arc_points(a, m, b):
    d = 2 * (a[0] * (m[1] - b[1]) + m[0] * (b[1] - a[1]) + b[0] * (a[1] - m[1]))
    if abs(d) < 1e-9:
        return [a, b]
    q = [p[0] ** 2 + p[1] ** 2 for p in (a, m, b)]
    cx = (q[0] * (m[1] - b[1]) + q[1] * (b[1] - a[1]) + q[2] * (a[1] - m[1])) / d
    cy = (q[0] * (b[0] - m[0]) + q[1] * (a[0] - b[0]) + q[2] * (m[0] - a[0])) / d
    r = math.hypot(a[0] - cx, a[1] - cy)
    w = [math.atan2(p[1] - cy, p[0] - cx) for p in (a, m, b)]
    turn = (w[2] - w[0]) % (2 * math.pi)
    if (w[1] - w[0]) % (2 * math.pi) > turn:
        turn -= 2 * math.pi
    n = max(4, math.ceil(abs(turn) / math.radians(5)))
    return [a] + [(cx + r * math.cos(w[0] + turn * i / n), cy + r * math.sin(w[0] + turn * i / n)) for i in range(1, n)] + [b]


def net_of(node):
    n = sub(node, 'net')
    return n[-1] if n and len(n) > 1 else None


def shape_points(node):
    """Outline graphics as a list of points."""
    k = node[0].split('_')[-1]
    if k == 'line':
        return [point(node, 'start'), point(node, 'end')]
    if k == 'arc' and sub(node, 'mid'):
        return arc_points(point(node, 'start'), point(node, 'mid'), point(node, 'end'))
    if k == 'rect':
        (a, b), (c, d) = point(node, 'start'), point(node, 'end')
        return [(a, b), (c, b), (c, d), (a, d), (a, b)]
    if k == 'circle':
        c, e = point(node, 'center'), point(node, 'end')
        r = math.dist(c, e)
        return [(c[0] + r * math.cos(i * math.pi / 32), c[1] + r * math.sin(i * math.pi / 32)) for i in range(65)]
    if k == 'poly' and sub(node, 'pts'):
        p = [(float(q[1]), float(q[2])) for q in subs(sub(node, 'pts'), 'xy')]
        return p + p[:1]
    return None


def convert(kind, text):
    """One top level block as plain dicts, net names still as written in the file."""
    n = parse(text)
    if kind in ('segment', 'arc'):
        a, b = point(n, 'start'), point(n, 'end')
        layer = sub(n, 'layer')
        if not layer or not net_of(n):
            return []
        return [{'t': 'track', 'id': (sub(n, 'uuid') or [0, ''])[1], 'net': net_of(n), 'layer': layer[1], 'w': number(n, 'width', 0.2),
                 'pts': arc_points(a, point(n, 'mid'), b) if kind == 'arc' else [a, b]}]
    if kind == 'via':
        ends = sub(n, 'layers')
        return [{'t': 'via', 'id': (sub(n, 'uuid') or [0, ''])[1], 'net': net_of(n), 'at': point(n, 'at'), 'r': number(n, 'size', 0.4) / 2,
                 'ends': tuple(ends[1:3]) if ends else ('F.Cu', 'B.Cu')}] if net_of(n) else []
    if kind == 'zone':
        net = net_of(n) or (sub(n, 'net_name') or [None, None])[1]
        out = []
        for f in subs(n, 'filled_polygon'):
            layer = (sub(f, 'layer') or sub(n, 'layer') or [None, 'F.Cu'])[1]
            pts = [p for x in subs(f, 'pts') for q in x[1:] for p in (
                [(float(q[1]), float(q[2]))] if q[0] == 'xy' else
                arc_points(point(q, 'start'), point(q, 'mid'), point(q, 'end')) if q[0] == 'arc' else [])]
            if net and len(pts) > 2:
                out.append({'t': 'fill', 'net': net, 'layer': layer, 'pts': pts})
        return out
    if kind in ('footprint', 'module'):
        at = sub(n, 'at')
        fx, fy, fr = float(at[1]), float(at[2]), math.radians(float(at[3]) if len(at) > 3 else 0)
        ref = next((p[2] for p in subs(n, 'property') if p[1] == 'Reference'), None) or \
            next((p[2] for p in subs(n, 'fp_text') if p[1] == 'reference'), '?')
        value = next((p[2] for p in subs(n, 'property') if p[1] == 'Value'), '')
        c, s = math.cos(fr), math.sin(fr)
        out = []
        for p in subs(n, 'pad'):
            q, size, layers = sub(p, 'at'), sub(p, 'size'), sub(p, 'layers')
            x, y = float(q[1]), float(q[2])
            rot = math.radians(float(q[3]) if len(q) > 3 else 0)
            pad = {'t': 'pad', 'net': net_of(p), 'ref': ref, 'value': value, 'num': p[1], 'shape': p[3],
                   'at': (fx + x * c + y * s, fy - x * s + y * c), 'w': float(size[1]) / 2, 'h': float(size[2]) / 2,
                   'rot': rot, 'layers': tuple(layers[1:]) if layers else (), 'polys': [],
                   'die_mm': number(p, 'die_length'), 'die_ps': number(p, 'die_delay')}
            if p[3] == 'custom':
                cr, sr = math.cos(rot), math.sin(rot)
                for g in subs(sub(p, 'primitives') or [], 'gr_poly'):
                    pad['polys'].append([(pad['at'][0] + a * cr + b * sr, pad['at'][1] - a * sr + b * cr)
                                         for a, b in (shape_points(g) or [])[:-1]])
            out.append(pad)
        for g in n:
            if isinstance(g, list) and g and g[0].startswith('fp_') and (sub(g, 'layer') or [0, 0])[1] == 'Edge.Cuts':
                pts = shape_points(g)
                if pts:
                    out.append({'t': 'edge', 'net': None, 'pts': [(fx + a * c + b * s, fy - a * s + b * c) for a, b in pts]})
        return out
    if kind.startswith('gr_'):
        if (sub(n, 'layer') or [0, 0])[1] == 'Edge.Cuts':
            pts = shape_points(n)
            return [{'t': 'edge', 'net': None, 'pts': pts}] if pts else []
        return []
    return [{'t': 'raw', 'net': None, 'node': n}]


def stackup_rows(setup):
    """The physical stackup as it is entered in KiCad, from top to bottom: masks, copper and dielectrics."""
    st, rows = sub(setup, 'stackup') if setup else None, []
    for l in subs(st, 'layer') if st else []:
        kind = (sub(l, 'type') or ['', ''])[1]
        if 'silk' in kind.lower() or 'paste' in kind.lower():
            continue
        er = [float(x[1]) for x in subs(l, 'epsilon_r')]
        rows.append({'layer': l[1], 'type': kind, 'material': ' + '.join(x[1] for x in subs(l, 'material')),
                     'mm': sum(float(x[1]) for x in subs(l, 'thickness')), 'er': sum(er) / len(er) if er else None})
    return rows


def read_stackup(setup, layers):
    """Depth of every copper layer from the top (mm) and the dielectrics between them."""
    st = sub(setup, 'stackup') if setup else None
    copper, depth, diel, z = [], {}, [], 0.0
    for l in subs(st, 'layer') if st else []:
        kind = (sub(l, 'type') or ['', ''])[1]
        # a dielectric may be made of several sheets, all inside one block
        th = sum(float(x[1]) for x in subs(l, 'thickness'))
        if kind == 'copper':
            depth[l[1]] = (z, z + th)
            copper.append(l[1])
            z += th
        elif copper and 'solder' not in kind.lower() and 'silk' not in kind.lower():
            er = [float(x[1]) for x in subs(l, 'epsilon_r')]
            diel.append((len(copper) - 1, th, sum(er) / len(er) if er else 4.3))
            z += th
    if not copper:
        copper = layers
        for i, l in enumerate(layers):
            y = 1.6 * i / max(1, len(layers) - 1)
            depth[l] = (y, y)
        diel = [(i, 1.6 / max(1, len(layers) - 1), 4.3) for i in range(len(layers) - 1)]
    # KiCad measures a via from the middle of the inner layers and to the surface of the outer ones
    d = {}
    for i, l in enumerate(copper):
        a, b = depth[l]
        d[l] = a if i == 0 else b if i == len(copper) - 1 else (a + b) / 2
    return copper, d, diel


def cut(t):
    """The blocks inside (kicad_pcb ...). Quick when the file is indented the way KiCad does it."""
    cuts = [m.start() + 1 for m in START.finditer(t)] + [t.rstrip().rfind(')')]
    blocks = [t[a:b].strip() for a, b in zip(cuts, cuts[1:])]
    if all(b.endswith(')') for b in blocks) and all(b.count('(') == b.count(')') or '"' in b for b in blocks) and not re.search(r'\n\((?!kicad_pcb)', t):
        return blocks
    blocks, depth, start = [], 0, 0
    for m in MARK.finditer(t):
        c = m[0]
        if c == '(':
            depth += 1
            if depth == 2:
                start = m.start()
        elif c == ')':
            depth -= 1
            if depth == 1:
                blocks.append(t[start:m.end()])
    return blocks


class Reader:
    """Keeps parsed blocks, so that a save only costs what has changed."""

    def __init__(self, path):
        self.path = path
        self.live = None  # the board as text straight from KiCad, otherwise the file is read
        self.cache = {}

    def text(self):
        if self.live:
            return self.live.strip()
        for _ in range(25):
            with open(self.path, encoding='utf-8') as f:
                t = f.read()
            if t.rstrip().endswith(')') and t.startswith('(kicad_pcb'):
                return t
            time.sleep(0.2)
        raise NotReady('KiCad is still writing the file')

    def read(self):
        t = self.text()
        fresh, items, raw = {}, [], {}
        for block in cut(t):
            kind = KIND.match(block)
            if not kind or kind[1] not in WANTED:
                continue
            got = self.cache.get(block)
            if got is None:
                got = convert(kind[1], block)
            fresh[block] = got
            for x in got:
                if x['t'] == 'raw':
                    raw.setdefault(x['node'][0], []).append(x['node'])
                else:
                    items.append(x)
        self.cache = fresh
        numbers = {n[1]: n[2] for n in raw.get('net', []) if len(n) > 2}
        rows = [l for l in (raw.get('layers') or [[]])[0][1:] if l[1].endswith('.Cu')]
        layers = [l[1] for l in rows]
        layers.sort(key=lambda l: (l == 'B.Cu', int(re.sub(r'\D', '', l) or 0)))
        copper, depth, diel = read_stackup((raw.get('setup') or [None])[0], layers)
        name = {}
        for x in items:
            n = x.get('net')
            if n is None:
                continue
            if n not in name:
                name[n] = numbers.get(n, n).replace('{slash}', '/')
        general = (raw.get('general') or [None])[0]
        return {'stackup': stackup_rows((raw.get('setup') or [None])[0]), 'thickness': number(general, 'thickness', 0) if general else 0,
                'items': items, 'name': name, 'copper': copper, 'depth': depth, 'diel': diel,
                'layer_name': {l[1]: l[3] if len(l) > 3 and isinstance(l[3], str) and l[3] else l[1] for l in rows}, 'layer_type': {l[1]: l[2] for l in rows}}

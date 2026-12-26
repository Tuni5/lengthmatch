"""Turns a board into the table: length per net, how much is missing to the target, and what is still open."""
import collections
import functools
import math
import re
import statistics

from .board import Reader
from .copper import airwires, islands, paths, thin
from .project import Project
from .timing import package, track_delay, via_delay

WINDOW = 25.0  # ps a net may be away from the target of its net class
PAIR_WINDOW = 5.0  # ps between the two halves of a differential pair
MAX_PADS = 4  # nets with more pads are supplies and buses without a length
SMALL_PARTS = re.compile(r'(R|C|L|FB|TP|D|RN)\d')
# Slow signals, their length does not matter
STATIC = re.compile(r'RESET(#|_?N|_B)?$|LPDDR4.*(CKE\d?|ODT(_CA)?)(_[AB])?$', re.I)
CLOCKS = re.compile(r'DQS|CK_')


def partner(net):
    """The other half of a differential pair."""
    return net[:-1] + {'P': 'N', 'N': 'P'}.get(net[-1], '?')


def natural(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', text)]


def xy(points):
    return 'M' + 'L'.join('%g %g' % (round(p[0], 2), round(p[1], 2)) for p in points)


class Table:
    def __init__(self, path):
        self.path = path
        self.reader = Reader(path)
        self.last = {}  # net -> (missing, lengths), to mark what has just changed
        self.cache = {}  # net -> (signature, result), so that only changed nets are measured again

    def trace(self, items, board, speed):
        """Lengths, layers and drawing data of one net."""
        copper = board['copper']
        pads = [x for x in items if x['t'] == 'pad']
        groups = islands(items, copper)
        tracks = collections.defaultdict(str)
        for x in items:
            if x['t'] == 'track':
                tracks[copper.index(x['layer']), x['w']] += xy(thin([(a, b, 0, 1) for a, b in x['pts']]))
        out = {'pads': len(pads), 'missing': len(groups) - 1, 'ends': [], 'end_parts': (), 'drawing': {
            'tracks': [[layer, w, d] for (layer, w), d in tracks.items()],
            'vias': [[round(x['at'][0], 2), round(x['at'][1], 2), x['r']] for x in items if x['t'] == 'via'],
            'airwires': [[round(c, 2) for p in w for c in p] for w in airwires(groups)],
            'pad_at': [[round(c, 2) for c in p['at']] for p in pads]}}
        if len(pads) > MAX_PADS:
            return out

        # from the part with the most pads to every other part, passives do not count as an end
        start = max(pads, key=lambda p: (self.pad_count[p['ref']], p['ref']))
        others = [p for p in pads if p is not start]
        ends = [p for p in others if p['ref'] != start['ref'] and not SMALL_PARTS.match(p['ref'])] or others
        found = {}
        for tolerance in (0.004, 0.055):  # exact joints first, then ends that only overlap
            order, routes = paths(items, start, copper, board['depth'], speed, tolerance)
            for k, route in routes.items():
                found.setdefault(id(order[k]), route)
            if all(id(p) in found for p in ends):
                break

        # by part, and on the same part from left to right, or top to bottom if that is how the pads are arranged
        spread = lambda axis: max(p['at'][axis] for p in ends) - min(p['at'][axis] for p in ends)
        axis = 0 if spread(0) >= spread(1) else 1
        ends.sort(key=lambda p: (p['ref'], p['at'][axis]))
        out['end_parts'] = tuple(p['ref'] for p in ends)
        if len(ends) == 2 and all(id(p) in found for p in ends):
            out['link'] = self.link(ends, *(found[id(p)][2] for p in ends))
        for pad in ends:
            if id(pad) not in found:
                out['ends'].append(None)
                continue
            mm, ps, route = found[id(pad)]
            per_layer = collections.Counter()
            for a, b in zip(route, route[1:]):
                if a[3] and a[3] == b[3]:
                    per_layer[a[3]] += math.dist(a[:2], b[:2])
            inside = [package(start), package(pad)]
            out['ends'].append((mm + sum(i[0] for i in inside), ps + sum(i[1] for i in inside),
                                per_layer.most_common(1)[0][0] if per_layer else copper[0]))
        return out

    @staticmethod
    def link(ends, first, second):
        """The piece that only the second end uses: its name, layer and line."""
        i = 0
        while i < min(len(first), len(second)) and math.dist(first[i][:2], second[i][:2]) < 0.01 and first[i][3] == second[i][3]:
            i += 1
        route = second[max(i - 1, 0):]
        per_layer = collections.Counter()
        for a, b in zip(route, route[1:]):
            if a[3] == b[3]:
                per_layer[a[3]] += math.dist(a[:2], b[:2])
        key = 'num' if ends[0]['ref'] == ends[1]['ref'] else 'ref'
        return {'name': '%s\u2013%s' % (ends[0][key], ends[1][key]), 'layer': per_layer.most_common(1)[0][0] if per_layer else second[-1][3],
                'line': [[round(p[0], 2), round(p[1], 2)] for p in thin(route)]}

    def speeds(self, items, board, profile, on_layer, via):
        """ps per mm on every layer for one net. A tuning profile in KiCad wins over the stackup."""
        widths = collections.defaultdict(collections.Counter)
        for x in items:
            if x['t'] == 'track':
                widths[x['layer']][x['w']] += math.dist(x['pts'][0], x['pts'][-1])
        speed = {l: on_layer(l, widths[l].most_common(1)[0][0] if widths[l] else 0.15) for l in board['copper']}
        speed['via'] = via
        for entry in profile.get('layer_entries') or []:
            if entry.get('delay'):
                speed[entry['signal_layer']] = entry['delay'] / 1e6
        if profile.get('via_prop_delay'):
            speed['via'] = profile['via_prop_delay'] / 1e6
        return speed

    def update(self):
        """Measure and return everything the page needs."""
        board = self.reader.read()
        project = Project(self.path)
        on_layer = functools.lru_cache(None)(lambda layer, width: track_delay(board, layer, width))
        via = via_delay(board)
        nets, self.pad_count = collections.defaultdict(list), collections.Counter()
        for x in board['items']:
            if x['t'] == 'pad':
                self.pad_count[x['ref']] += 1
            if x['net'] and board['name'].get(x['net']):
                nets[board['name'][x['net']]].append(x)

        cache, classes = {}, collections.defaultdict(list)
        for name, items in nets.items():
            if sum(x['t'] == 'pad' for x in items) < 2:
                continue
            net_class = project.class_of(name)
            speed = self.speeds(items, board, project.profile.get(net_class) or {}, on_layer, via)
            signature = (tuple(id(x) for x in items), tuple(speed.items()))
            result = self.cache[name][1] if name in self.cache and self.cache[name][0] == signature else self.trace(items, board, speed)
            cache[name] = (signature, result)
            ends = result['ends']
            row = {'id': name, 'net': name.rsplit('/', 1)[-1] if name.startswith('/') else name, 'missing': result['missing'],
                   'mm': [round(e[0], 2) if e else None for e in ends], **result['drawing']}
            state = (row['missing'], row['mm'])
            row['changed'] = name in self.last and self.last[name] != state
            self.last[name] = state
            classes[net_class].append(Net(row, result, speed))
        self.cache = cache

        speeds = collections.defaultdict(set)
        out = []
        for name in project.classes:
            if name not in classes:
                continue
            group = classes[name]
            if name != 'Default' and all(n.pads <= MAX_PADS for n in group):
                self.set_targets(group)
                self.check_offsets(group)
            for n in group:
                for layer, *_ in n.row['tracks']:
                    speeds[layer].add(round(n.speed[board['copper'][layer]], 2))
            rows = sorted((n.row for n in group), key=lambda r: (r['missing'] == 0, natural(r['net'])))
            for r in rows:
                for x in (r, r.get('link') or {}):
                    if 'layer' in x:
                        x['layer'] = board['copper'].index(x['layer'])
            out.append({'name': name, 'two_ends': any(len(r['mm']) == 2 for r in rows), 'nets': rows})

        edges = [x['pts'] for x in board['items'] if x['t'] == 'edge']
        pads = [x for x in board['items'] if x['t'] == 'pad']
        corners = [p for e in edges for p in e] or [p['at'] for p in pads] or [(0, 0), (100, 100)]
        return {
            'classes': out,
            'layers': [{'file_name': l, 'name': board['layer_name'].get(l, l), 'speed': sorted(speeds[i])} for i, l in enumerate(board['copper'])],
            'outline': ''.join(xy(e) for e in edges),
            'box': [min(p[0] for p in corners), min(p[1] for p in corners), max(p[0] for p in corners), max(p[1] for p in corners)],
            'pads': [[round(p['at'][0], 2), round(p['at'][1], 2), round(p['w'], 2), round(p['h'], 2), round(p['rot'], 3), int(p['shape'] in ('circle', 'oval'))] for p in pads]}

    @staticmethod
    def set_targets(group):
        """A class of pairs: each half follows the longer one. A bus with two ends: the longest net. Otherwise: the median."""
        for n in group:
            n.row['static'] = n.static
        done = {n.name: n for n in group if n.longest and not n.static}
        names = {n.name for n in group}
        two_ends = any(len(n.row['mm']) > 1 for n in group)
        if all(partner(name) in names for name in names):
            targets = {name: max(n.longest[1], done[partner(name)].longest[1]) for name, n in done.items() if partner(name) in done}
        elif done:
            data = [n.longest[1] for n in done.values() if not CLOCKS.search(n.row['net'])] or [n.longest[1] for n in done.values()]
            targets = dict.fromkeys(done, max(data) if two_ends else statistics.median(data))
        else:
            return
        for name, target in targets.items():
            n = done[name]
            mm, ps, layer = n.longest
            add = round((target - ps) / n.speed[layer], 2)
            n.row.update(add=add, target=round(mm + add, 2), layer=layer, off=round(ps - target, 1))
        if two_ends and len(targets) > 1:
            max((done[name] for name in targets), key=lambda n: n.longest[1]).row['longest'] = True

    @staticmethod
    def check_offsets(group):
        """Nets that arrive twice, at two sides of one memory or at two memories in a row.

        Each end only compares its own signals with its own clock. So the delay from the first to the second end has to be
        similar for the whole class, and equal for both halves of a pair. A meander before the split cannot fix that."""
        routes = collections.defaultdict(dict)
        for n in group:
            if n.longest and not n.static and n.link:
                routes[n.end_parts][n.name] = n
        offset = lambda n: n.ends[1][1] - n.ends[0][1]
        for nets in routes.values():
            middle = statistics.median(offset(n) for n in nets.values())
            for name, n in nets.items():
                other = nets.get(partner(name))
                stray = len(nets) > 2 and abs(offset(n) - middle) > WINDOW
                if stray or other and abs(offset(n) - offset(other)) > PAIR_WINDOW:
                    goal = middle if len(nets) > 2 else (offset(n) + offset(other)) / 2
                    n.row['link'] = dict(n.link, add=round((goal - offset(n)) / n.speed[n.link['layer']], 2))


class Net:
    """A table row together with the figures behind it."""

    def __init__(self, row, result, speed):
        self.row, self.speed, self.name = row, speed, row['id']
        self.pads, self.ends, self.end_parts, self.link = result['pads'], result['ends'], result['end_parts'], result.get('link')
        self.static = bool(STATIC.search(row['net']))
        complete = self.ends and all(self.ends) and not result['missing']
        self.longest = max(self.ends, key=lambda e: e[1]) if complete else None

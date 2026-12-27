"""Turns a board into the table: length per net, how much is missing to the target, and what is still open."""
import collections
import functools
import math
import re
import statistics

from .board import Reader
from .copper import airwires, islands, paths, thin
from .project import Project
from .sheets import SHEETS
from .timing import package, package_source, track_delay, via_delay

PAIR_WINDOW = 5.0  # ps between the two halves of a differential pair
MAX_PADS = 4  # nets with more pads are supplies and buses without a length
MAX_CHAIN = 12  # except for a fly-by chain in a net class of its own, which has a pad on every memory
SMALL_PARTS = re.compile(r'(R|C|L|FB|TP|D|RN)\d')
CLOCKS = re.compile(r'DQS|CK_')
PAIR_NAME, OTHER_HALF = re.compile(r'(.*)([PN+-])([\d_]*)', re.S), {'P': 'N', 'N': 'P', '+': '-', '-': '+'}
# Plain names for common parts, by the start of the part number. Everything else is shown by its reference.


def partner(net):
    """The other half of a differential pair, by KiCad's rule: P and N or + and - at the end, also with digits behind."""
    m = PAIR_NAME.fullmatch(net)
    return m and m[1] + OTHER_HALF[m[2]] + m[3]


def natural(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', text)]


def xy(points):
    return 'M' + 'L'.join('%g %g' % (round(p[0], 2), round(p[1], 2)) for p in points)


class Table:
    def __init__(self, path):
        self.path = path
        self.reader = Reader(path)
        self.last = {}  # net -> (missing, lengths), to mark what has just changed
        self.rated = set()  # net classes whose lengths are compared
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
        out = {'pads': len(pads), 'missing': len(groups) - 1, 'ends': [], 'end_parts': (), 'islands': [0], 'drawing': {
            'tracks': [[layer, w, d] for (layer, w), d in tracks.items()],
            'vias': [[round(x['at'][0], 2), round(x['at'][1], 2), x['r']] for x in items if x['t'] == 'via'],
            'airwires': [[round(c, 2) for p in w for c in p] for w in airwires(groups)],
            'pad_at': [[round(c, 2) for c in p['at']] for p in pads]}}
        if len(pads) > MAX_CHAIN:
            return out

        # from the part with the most pads to every other part, passives do not count as an end
        start = max(pads, key=lambda p: (self.pad_count[p['ref']], p['ref']))
        others = [p for p in pads if p is not start]
        ends = [p for p in others if p['ref'] != start['ref'] and not SMALL_PARTS.match(p['ref'])] or others
        found = self.routes(items, start, ends, board, speed)

        # by part, and on the same part from left to right, or top to bottom if that is how the pads are arranged
        spread = lambda axis: max(p['at'][axis] for p in ends) - min(p['at'][axis] for p in ends)
        axis = 0 if spread(0) >= spread(1) else 1
        ends.sort(key=lambda p: (p['ref'], p['at'][axis]))
        out['end_parts'] = tuple(p['ref'] for p in ends)
        island = {id(p): i for i, g in enumerate(groups) for p in g}
        out['islands'] = [island[id(p)] for p in [start] + ends]
        out['between'] = functools.cache(lambda a, b: self.between(items, found, ends[a], ends[b], board, speed))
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
    def routes(items, start, ends, board, speed):
        """id of a pad -> mm, ps and route from the start."""
        found = {}
        for tolerance in (0.004, 0.055):  # exact joints first, then ends that only overlap
            order, routes = paths(items, start, board['copper'], board['depth'], speed, tolerance)
            for k, route in routes.items():
                found.setdefault(id(order[k]), route)
            if all(id(p) in found for p in ends):
                break
        return found

    def between(self, items, found, first, second, board, speed):
        """The piece from one end to the next: mm, ps, layer, line and time, or None if it is not there.

        It is rated by how much later the signal gets to the second end, but its length is given from pad to pad,
        because that is the number KiCad tunes it to. The time is shown from pad to pad as well."""
        # BUGFIX 0.8.1: the length was (start to second) - (start to first). That subtracts the via at the first pad from
        # the via at the second one, so both were missing: 5.57 instead of 9.78 mm. Now the piece is measured on its own,
        # from pad to pad. See docs/bugfix-via-length.md
        across = self.routes(items, first, [second], board, speed).get(id(second))
        if not across:
            return None
        mm, time = (across[i] + package(first)[i] + package(second)[i] for i in (0, 1))
        if id(first) not in found or id(second) not in found:
            later = self.bridge(items, first, second, board, speed)
            return later and (mm, *later, time)
        link = self.link(found[id(first)][2], found[id(second)][2])
        # the time is still a difference on purpose: it is how much later the signal arrives, and there the vias do cancel
        return mm, found[id(second)][1] - found[id(first)][1] + package(second)[1] - package(first)[1], link['layer'], link['line'], time

    def bridge(self, items, first, second, board, speed):
        """The piece between two ends that the start does not reach yet: ps, layer and line.

        What counts is how much later the signal gets to the second end. That depends on where the missing track will
        join, which is taken to be the via next to the first pad: from there one way goes up to it, the other on."""
        found = self.routes(items, first, [second], board, speed).get(id(second))
        if not found:
            return None
        _, ps, route = found
        i = next((i for i, p in enumerate(route[:-1]) if p[3] != route[0][3] and p[3] == route[i + 1][3]), 0)
        if i:
            joint = dict(first, at=tuple(route[i][:2]), layers=(route[i][3],), shape='circle', polys=[], w=0.01, h=0.01, rot=0)
            up = self.routes(items + [joint], first, [joint], board, speed).get(id(joint))
            if not up:
                return None
            ps -= 2 * up[1]
        link = self.link(route[:i + 1], route)
        return ps + package(second)[1] - package(first)[1], link['layer'], link['line']

    @staticmethod
    def link(first, second):
        """The piece that only the second end uses: its layer and line."""
        i = 0
        while i < min(len(first), len(second)) and math.dist(first[i][:2], second[i][:2]) < 0.01 and first[i][3] == second[i][3]:
            i += 1
        route = second[max(i - 1, 0):]
        per_layer = collections.Counter()
        for a, b in zip(route, route[1:]):
            if a[3] == b[3]:
                per_layer[a[3]] += math.dist(a[:2], b[:2])
        return {'layer': per_layer.most_common(1)[0][0] if per_layer else second[-1][3],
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

        csvs = SHEETS.look()
        cache, classes, chips = {}, collections.defaultdict(list), collections.defaultdict(dict)
        for name, items in nets.items():
            if sum(x['t'] == 'pad' for x in items) < 2:
                continue
            net_class, static = project.class_of(name)
            speed = self.speeds(items, board, project.profile.get(net_class) or {}, on_layer, via)
            signature = (tuple(id(x) for x in items), tuple(speed.items()), csvs)
            result = self.cache[name][1] if name in self.cache and self.cache[name][0] == signature else self.trace(items, board, speed)
            cache[name] = (signature, result)
            ends = result['ends']
            row = {'id': name, 'net': name.rsplit('/', 1)[-1] if name.startswith('/') else name, 'missing': result['missing'],
                   'mm': [round(e[0], 2) if e else None for e in ends], 'ps': [round(e[1], 2) if e else None for e in ends], **result['drawing']}
            state = (row['missing'], row['mm'])
            row['changed'] = name in self.last and self.last[name] != state
            self.last[name] = state
            classes[net_class].append(Net(row, result, speed, static))
            for x in items:
                if x['t'] == 'pad' and not static and not SMALL_PARTS.match(x['ref']):
                    chips[net_class].setdefault((x['ref'], x['value']), []).append(package_source(x))
        self.cache = cache

        speeds, self.rated = collections.defaultdict(set), set()
        out = []
        for name in project.classes:
            if name not in classes:
                continue
            group = classes[name]
            way = name != 'Default' and all(n.pads <= MAX_CHAIN for n in group) and 2 * sum(n.several_ends() for n in group) >= len(group)
            if way or name != 'Default' and all(n.pads <= MAX_PADS for n in group):
                if way:
                    self.set_pieces(group)
                else:
                    self.set_targets(group)
                for n in group:
                    n.row['static'] = n.static
                compare_pairs(group)
            for n in group:
                if n.pads > MAX_PADS and not way:
                    n.row['mm'] = n.row['ps'] = []
            for n in group:
                for layer, *_ in n.row['tracks']:
                    speeds[layer].add(round(n.speed[board['copper'][layer]], 2))
            rows = sorted((n.row for n in group), key=lambda r: (r['missing'] == 0, not r.get('longest'), r.get('static', False), natural(r['net'])))
            rows = side_by_side(rows)
            for r in rows:
                for x in [r] + r.get('pieces', []):
                    if x and 'layer' in x:
                        x['layer'] = board['copper'].index(x['layer'])
            rated = any('off' in r or any(r.get('pieces', [])) for r in rows)
            if rated:
                self.rated.add(name)
            out.append({'name': name, 'way': way, 'nets': rows, 'packages': packages(chips[name]) if rated else []})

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
        """A class with one pair, like a byte lane with its strobe: the pair, because it times the others.
        A class of pairs: each half follows the longer one. Otherwise: the median."""
        done = {n.name: n for n in group if n.longest and not n.static}
        names = {n.name for n in group}
        if all(partner(name) in names for name in names):
            targets = {name: max(n.longest[1], done[partner(name)].longest[1]) for name, n in done.items() if partner(name) in done}
        elif len(pairs := {frozenset((name, partner(name))) for name in names if partner(name) in names}) == 1 and all(name in done for name in min(pairs)):
            targets = dict.fromkeys(done, statistics.mean(done[name].longest[1] for name in min(pairs)))
        elif done:
            data = [n.longest[1] for n in done.values() if not CLOCKS.search(n.row['net'])] or [n.longest[1] for n in done.values()]
            targets = dict.fromkeys(done, statistics.median(data))
        else:
            return
        for name, target in targets.items():
            n = done[name]
            mm, ps, layer = n.longest
            add = round((target - ps) / n.speed[layer], 2)
            n.row.update(add=add, target=round(mm + add, 2), target_ps=round(target, 2), layer=layer, off=round(ps - target, 2))

    @staticmethod
    def set_pieces(group):
        """Nets that arrive several times, at two sides of one memory or at a row of memories.

        Each end only compares its own signals with its own clock. So everything has to reach the first end together, and
        every piece from one end to the next has to match as well. Tracks can only be made longer, so each piece has its
        own longest net, which the others follow. Changing one piece does not move the target of the next, and a piece
        counts as soon as it is there, even if another one is still missing."""
        same_way = collections.defaultdict(list)
        for n in group:
            if n.several_ends():
                same_way[n.end_parts].append(n)
        for nets in same_way.values():
            # the ends are numbered as the signal reaches them, or if no net is finished by how many nets have reached them
            done = [n for n in nets if all(n.ends) and not n.static]
            late = [statistics.median(n.ends[k][1] - n.ends[0][1] for n in done) if done else -sum(bool(n.ends[k]) for n in nets) for k in range(len(nets[0].ends))]
            for n in nets:
                n.reorder(sorted(range(len(late)), key=late.__getitem__))
        names = {n.name for n in group}
        pairs_only = all(partner(name) in names for name in names)
        for n in group:
            n.row['open'], n.row['pieces'] = n.open_pieces(), [None] * len(n.ends)
        rated = [n for n in group if not n.static and n.ends]
        rate_pieces([n for n in rated if n.ends[0]], pairs_only, 0, lambda n: (*n.ends[0], None, n.ends[0][1]))
        for nets in same_way.values():
            for k in range(1, len(nets[0].ends)):
                rate_pieces([n for n in nets if n in rated and n.piece(k)], pairs_only, k, lambda n: n.piece(k))
        for n in rated:
            n.row['longest'] = bool(n.row['pieces'][0] and n.row['pieces'][0]['longest'])


def packages(chips):
    """For every chip of a net class whether the delays inside its package are known, for how many pins, and from where."""
    return [{'ref': ref, 'value': value, 'sheet': bool(SHEETS.of(value)), 'pins': len(pins), 'known': sum(map(bool, pins)), 'by': ' and '.join(sorted(set(filter(None, pins))))}
            for (ref, value), pins in sorted(chips.items(), key=lambda c: (not any(c[1]), natural(c[0][0])))]


def rate_pieces(nets, pairs_only, k, piece):
    """Compare one piece of all nets with the longest one, or with the other half in a class of pairs."""
    nets = {n.name: n for n in nets}
    pieces = {name: piece(n) for name, n in nets.items()}
    first = max(pieces, key=lambda name: pieces[name][1], default=None)
    for name, (mm, ps, layer, line, time) in pieces.items():
        other = pieces.get(partner(name))
        goal = max(ps, other[1]) if pairs_only and other else ps if pairs_only else pieces[first][1]
        nets[name].row['pieces'][k] = {
            'mm': round(mm, 2), 'ps': round(ps, 2), 'time': round(time, 2), 'add': round((goal - ps) / nets[name].speed[layer], 2), 'off': round(ps - goal, 2), 'layer': layer, 'line': line,
            'longest': not pairs_only and len(pieces) > 1 and name == first,
            'unequal': other is not None and other[1] - ps > PAIR_WINDOW}  # the shorter half of a pair


def compare_pairs(group):
    """How far the halves of a differential pair are apart, for every piece: mm, whether that is fine, and which one is shorter."""
    nets = {n.name: n for n in group}
    for name, n in nets.items():
        other = nets.get(partner(name))
        if not other or n.static or other.static:
            continue
        halves = [[(x['mm'], x['ps'], x['layer']) if x else None for x in h.row['pieces']] if h.ends and 'pieces' in h.row else [h.longest] for h in (n, other)]
        difference = []
        for a, b in zip(*halves):
            if not a or not b:
                difference.append(None)
                continue
            short, (_, ps, layer), gap = (n, a, b[1] - a[1]) if a[1] <= b[1] else (other, b, a[1] - b[1])
            difference.append({'mm': round(gap / short.speed[layer], 2), 'ps': round(gap, 2), 'good': gap <= PAIR_WINDOW, 'shorter': PAIR_NAME.fullmatch(short.name)[2]})
        if any(difference):
            n.row.update(partner=other.name, difference=difference)


def side_by_side(rows):
    """The second half of a pair comes right after the first one."""
    by_id, out = {r['id']: r for r in rows}, []
    for r in rows:
        for x in (r, by_id.get(partner(r['id']))):
            if x and not any(x is y for y in out):
                out.append(x)
    return out


class Net:
    """A table row together with the figures behind it."""

    def __init__(self, row, result, speed, static=False):
        self.row, self.speed, self.name, self.static = row, speed, row['id'], static
        self.pads, self.ends, self.end_parts, self.islands = result['pads'], result['ends'], result['end_parts'], result['islands']
        self.between, self.order = result.get('between'), range(len(self.ends))
        complete = self.ends and all(self.ends) and not result['missing']
        self.longest = max(self.ends, key=lambda e: e[1]) if complete else None

    def several_ends(self):
        """Several chips or two sides of one chip, not a resistor and a capacitor along the way."""
        return len(self.end_parts) > 1 and not any(SMALL_PARTS.match(p) for p in self.end_parts)

    def reorder(self, order):
        """Number the ends in another order."""
        self.order, self.ends, self.end_parts = order, [self.ends[k] for k in order], tuple(self.end_parts[k] for k in order)
        self.islands = [self.islands[0]] + [self.islands[k + 1] for k in order]
        for unit in ('mm', 'ps'):
            self.row[unit] = [self.row[unit][k] for k in order]

    def open_pieces(self):
        """For every piece whether it is missing: from the start to end 1, from there to end 2 and so on."""
        return [a != b for a, b in zip(self.islands, self.islands[1:])]

    def piece(self, k):
        """mm, ps, layer, line and time from end k to the next one, or None."""
        return None if self.open_pieces()[k] else self.between(self.order[k - 1], self.order[k])

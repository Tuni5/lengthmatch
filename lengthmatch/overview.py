"""What the numbers are based on: the stackup, the impedance and speed of the tracks, and the package delays, each with where it
comes from and whether something is missing in KiCad."""
import collections
import math
import re

from .impedance import impedance
from .project import Project
from .sheets import SHEETS
from .table import MAX_CHAIN, SMALL_PARTS, natural, partner
from .timing import to_plane, track_delay

MASK_ER = 3.3  # KiCad's own value, it is not in the file unless it was changed
USUAL_ER = 4.5  # what KiCad fills in for every dielectric of a new board
SHARE = 0.1  # a width or a layer with less of the length is a short piece at a pad
WITHIN, NEAR = 0.10, 0.15  # of the target impedance. 10 % is what board makers promise
SAME = 0.05  # ps


def target_of(net, project):
    """(ohms, where it comes from) of a net: from a tuning profile, or from a net class like USB_90R."""
    names = project.classes_of(net) or ['Default']
    for name in names:
        ohms = (project.profile.get(name) or {}).get('target_impedance')
        if ohms:
            return ohms, 'tuning profile ' + project.profiles[name]
    for name in names:
        ohms = re.search(r'(?<![\d.])(\d{2,3})_?(?:R|OHMS?)(?![A-Z0-9])', name, re.I)
        if ohms:
            return int(ohms[1]), 'name of net class ' + name
    return None, ''


def gaps(tracks, others):
    """[(gap, mm)] between a half of a pair and the other one, for the tracks that run side by side."""
    out = []
    for x in tracks:
        (ax, ay), (bx, by) = x['pts'][0], x['pts'][-1]
        length = math.hypot(bx - ax, by - ay)
        if len(x['pts']) > 2 or length < 0.05:
            continue
        ux, uy, best = (bx - ax) / length, (by - ay) / length, None
        for o in others:
            (cx, cy), (dx, dy) = o['pts'][0], o['pts'][-1]
            other = math.hypot(dx - cx, dy - cy)
            if len(o['pts']) > 2 or other < 0.05 or abs(ux * (dy - cy) - uy * (dx - cx)) > 0.02 * other:
                continue
            ends = sorted(((p - ax) * ux + (q - ay) * uy) for p, q in ((cx, cy), (dx, dy)))
            along = min(length, ends[1]) - max(0, ends[0])
            gap = abs((cx - ax) * uy - (cy - ay) * ux) - (x['w'] + o['w']) / 2
            if along > 0.05 and gap > 0 and (best is None or gap < best[0]):
                best = gap, along
        if best and best[0] < 5 * x['w']:
            out.append(best)
    return out


def median(pairs):
    """Of [(value, weight)]."""
    half, total = sum(w for _, w in pairs) / 2, 0
    for value, weight in sorted(pairs):
        total += weight
        if total >= half:
            return value


def cross_section(board, layer, width, gap=None):
    """(ohms, planes) of a track."""
    copper = {r['layer']: r['mm'] for r in board['stackup'] if r['type'] == 'copper'}
    (up, over), (down, under) = to_plane(board, layer, -1), to_plane(board, layer, 1)
    planes = [p for p in (over, under) if p]
    outer = board['copper'].index(layer) in (0, len(board['copper']) - 1)
    near, far = (down, up) if under else (up, down)
    if not planes or not near:
        return None, planes
    if outer:
        cover = next((r for r in (board['stackup'][:1] if up == [] else board['stackup'][-1:]) if 'mask' in r['type'].lower()), None)
        mask = (cover['mm'], cover['er'] or MASK_ER) if cover and cover['mm'] else None
        return impedance(width, copper.get(layer) or 0.035, tuple(near), (), mask, gap)[0], planes
    if len(planes) < 2:
        far = far + [(12 * sum(t for t, _ in near), 1)]  # nothing but air on that side
    else:  # the copper sits on the core, the resin of the prepreg flows around it
        kinds = {r['layer']: r['type'] for r in board['stackup']}
        order = list(kinds)
        if layer in order and order.index(layer) + 1 < len(order) and kinds[order[order.index(layer) + 1]] == 'core':
            near, far = far, near
    return impedance(width, copper.get(layer) or 0.0152, tuple(near), tuple(far), None, gap)[0], planes


def tracks(board, project, rated):
    """Every width of the tracks that matter: on which layer, its impedance and its speed."""
    nets = collections.defaultdict(lambda: {'pads': 0, 'tracks': collections.defaultdict(list)})
    for x in board['items']:
        name = board['name'].get(x['net'])
        if name and x['t'] == 'pad':
            nets[name]['pads'] += 1
        elif name and x['t'] == 'track':
            nets[name]['tracks'][x['layer']].append(x)
    length, side = collections.Counter(), collections.defaultdict(list)
    classes, profile = collections.defaultdict(set), {}
    for name, net in nets.items():
        net_class, static = project.class_of(name)
        ohms, source = target_of(name, project)
        if not 2 <= net['pads'] <= MAX_CHAIN or not (ohms or net_class in rated and not static):
            continue
        pair = partner(name) in nets
        for layer, items in net['tracks'].items():
            for width in {x['w'] for x in items}:
                own = [x for x in items if x['w'] == width]
                key = pair, ohms, source, project.profiles.get(net_class, ''), layer, width
                length[key] += sum(math.dist(a, b) for x in own for a, b in zip(x['pts'], x['pts'][1:]))
                classes[key].add(net_class)
                profile[key] = project.profile.get(net_class) or {}
                if pair:
                    side[key] += gaps(own, nets[partner(name)]['tracks'].get(layer, []))
    total = collections.Counter()
    for key, mm in length.items():
        total[key[:4]] += mm
    rows = []
    for key, mm in length.items():
        pair, ohms, source, name, layer, width = key
        if mm < SHARE * total[key[:4]]:
            continue
        gap = round(median(side[key]), 3) if side[key] else None
        if pair and not gap:
            continue
        z, planes = cross_section(board, layer, width, gap)
        entry = next((e for e in profile[key].get('layer_entries') or [] if e.get('signal_layer') == layer and e.get('delay')), None)
        own = track_delay(board, layer, width)
        off = abs(z / ohms - 1) if ohms and z else None
        rows.append({'classes': sorted(classes[key], key=natural), 'pair': pair, 'layer': layer, 'width': width, 'gap': gap, 'mm': round(mm),
                     'planes': planes, 'ohms': z and round(z, 1), 'target': ohms, 'target_from': source,
                     'state': None if off is None else 'good' if off <= WITHIN else 'near' if off <= NEAR else 'bad',
                     'speed': round(entry['delay'] / 1e6 if entry else own, 2), 'stackup_speed': round(own, 2), 'profile': name if entry else ''})
    return sorted(rows, key=lambda r: ([natural(c) for c in r['classes']], r['pair'], board['copper'].index(r['layer']), -r['mm']))


def compare(sheet, pads):
    """The CSV of a chip against its pads in KiCad: {pin: 'same', 'differs' or 'missing'}, only for pins with a delay in the CSV."""
    return {pin: 'missing' if not (pads[pin]['die_ps'] or pads[pin]['die_mm']) else 'same' if abs(pads[pin]['die_ps'] - ps) <= SAME else 'differs'
            for pin, ps in sheet.ps.items() if pin in pads}


def packages(board, project, rated):
    """Every chip on the compared nets."""
    pads, on = collections.defaultdict(dict), collections.defaultdict(set)
    for x in board['items']:
        if x['t'] == 'pad' and x['num'] and not SMALL_PARTS.match(x['ref']):
            pads[x['ref']][x['num']] = x
            if x['net'] and project.class_of(board['name'][x['net']])[0] in rated:
                on[x['ref']].add(x['num'])
    rows = []
    for ref in sorted(on, key=natural):
        value = next(iter(pads[ref].values()))['value']
        sheet, in_kicad = SHEETS.of(value), sum(bool(p['die_ps'] or p['die_mm']) for p in pads[ref].values())
        states = collections.Counter(compare(sheet, pads[ref]).values()) if sheet else {}
        same, differs, missing = (states.get(s, 0) for s in ('same', 'differs', 'missing'))
        if sheet:
            state, text = ('bad', '%d pins differ between CSV and KiCad' % differs) if differs else ('good', 'the same in CSV and KiCad') if same and not missing else (
                'near', 'missing in KiCad on %d pins' % missing if same else 'only in the CSV, KiCad does not count them')
        else:
            state, text = ('good', 'set in KiCad on %d pins' % in_kicad) if in_kicad else ('', 'no values, counts as zero')
        rows.append({'ref': ref, 'value': value, 'sheet': sheet.name if sheet else '', 'state': state, 'text': text, 'same': same, 'differs': differs, 'missing': missing})
    return rows


def checks(board, project, rows, chips):
    """The checklist: [what, state, what was found, where it is set in KiCad]."""
    stack, out = board['stackup'], []
    where = 'Board Setup > Board Stackup > '
    sheets = [r for r in stack if r['type'] in ('core', 'prepreg')]
    total, copper = sum(r['mm'] for r in stack), sum(r['type'] == 'copper' for r in stack)
    if not stack:
        out.append(['Stackup', 'bad', 'Not entered. The numbers assume 1.6 mm of FR4 with \u03b5r 4.3', where + 'Physical Stackup'])
    elif any(not r['mm'] or not r['er'] for r in sheets):
        out.append(['Stackup', 'bad', 'A thickness or \u03b5r is missing', where + 'Physical Stackup'])
    elif all(r['er'] == USUAL_ER for r in sheets):
        out.append(['Stackup', 'near', 'Every dielectric has \u03b5r 4.5, which is what KiCad fills in. Take the values of the board maker', where + 'Physical Stackup'])
    elif board['thickness'] and abs(total - board['thickness']) > 0.02:
        out.append(['Stackup', 'near', 'The layers add up to %.2f mm, the board is set to %.2f mm' % (total, board['thickness']), where + 'Physical Stackup'])
    else:
        out.append(['Stackup', 'good', '%d copper layers, %.2f mm' % (copper, total), where + 'Physical Stackup'])

    planes = [l for l in board['copper'] if board['layer_type'].get(l) == 'power']
    if planes:
        out.append(['Planes', 'good', ', '.join(board['layer_name'].get(l, l) for l in planes), where + 'Board Editor Layers'])
    elif len(board['copper']) > 2:
        out.append(['Planes', 'near', 'No layer has the type "power plane", so the next copper layer counts as the plane', where + 'Board Editor Layers'])

    rated = [r for r in rows if r['state']]
    off = [r for r in rated if r['state'] != 'good']
    if not rows:
        pass
    elif not rated:
        out.append(['Impedance', 'near', 'No target set, so there is nothing to compare with', 'Board Setup > Design Rules > Tuning Profiles, or a net class like USB_90R'])
    else:
        out.append(['Impedance', 'bad' if any(r['state'] == 'bad' for r in off) else 'near' if off else 'good',
                    '%d of %d are more than 10 %% off their target' % (len(off), len(rated)) if off else 'All within 10 % of their target', 'Tracks, target from the tuning profile or net class'])
    if rows:
        used = sorted({r['profile'] for r in rows if r['profile']})
        far = [r for r in rows if abs(r['speed'] / r['stackup_speed'] - 1) > 0.05]
        text = ('tuning profile ' + ', '.join(used) if used else '') + (', the rest ' if used and any(not r['profile'] for r in rows) else '') + ('' if used and all(r['profile'] for r in rows) else 'calculated from the stackup')
        no_vias = sorted({name for name in used for p in project.profile.values() if p['profile_name'] == name and not p.get('via_prop_delay') and not p.get('via_overrides')})
        text += '. More than 5 % away from what the stackup gives' if far else ''
        text += '. The delay of vias is 0 in %s, so KiCad leaves them out. Here they count with the speed from the stackup' % ', '.join(no_vias) if no_vias else ''
        out.append(['Signal speed', 'near' if far or no_vias else 'good', text[0].upper() + text[1:],
                    'Board Setup > Design Rules > Tuning Profiles' if used else where + 'Physical Stackup'])
    if chips:
        state = max((c['state'] for c in chips if c['state']), key=('good', 'near', 'bad').index, default='near')  # a memory often has no values at all
        out.append(['Package delays', state, '; '.join('%s: %s' % (c['ref'], c['text']) for c in chips), 'Pad properties > Specify pad to die delay'])
    return out


def overview(table):
    board, project = table.reader.read(), Project(table.path)
    rows, chips = tracks(board, project, table.rated), packages(board, project, table.rated)
    name = lambda layer: board['layer_name'].get(layer, layer)
    index = {l: i for i, l in enumerate(board['copper'])}
    return {'checks': checks(board, project, rows, chips), 'chips': chips,
            'stackup': [dict(r, name=name(r['layer']) if r['type'] == 'copper' else '', plane=board['layer_type'].get(r['layer']) == 'power', copper=index.get(r['layer'])) for r in board['stackup']],
            'total': round(sum(r['mm'] for r in board['stackup']), 4),
            'tracks': [dict(r, layer=index[r['layer']], planes=[name(p) for p in r['planes']]) for r in rows]}

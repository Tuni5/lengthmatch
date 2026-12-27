"""Signal speed per layer from the stackup, and the delay inside chip packages."""
import fnmatch
import json
import math
import os

PS_PER_MM = 1 / 0.299792458  # light in vacuum
EPSILON = 4.3  # used when the board file has no stackup

with open(os.path.join(os.path.dirname(__file__), 'packages.json'), encoding='utf-8') as f:
    PACKAGES = json.load(f)


def track_delay(board, layer, width):
    """ps per mm of a track. Planes are the copper layers of type "power", or the next layer if there are none."""
    copper, kinds = board['copper'], board['layer_type']
    i, has_planes = copper.index(layer), 'power' in kinds.values()

    def to_plane(step):
        height = weighted = 0.0
        j = i
        while 0 <= j + step < len(copper):
            for k, thickness, er in board['diel']:
                if k == min(j, j + step):
                    height, weighted = height + thickness, weighted + thickness * er
            j += step
            if not has_planes or kinds.get(copper[j]) == 'power':
                break
        return height, weighted

    sides = [to_plane(-1), to_plane(1)]
    height = sum(h for h, _ in sides)
    if not height:
        return math.sqrt(EPSILON) * PS_PER_MM
    er = sum(w for _, w in sides) / height
    if 0 < i < len(copper) - 1:
        # Stripline: the nearer plane holds more of the field, so its dielectric counts more. The share of each side is
        # its capacitance in Cohn's stripline formula, width / height plus 0.88 for the fringes at the edges.
        share = [(width / h + 0.88, w / h) for h, w in sides if h]
        return math.sqrt(sum(c * e for c, e in share) / sum(c for c, _ in share)) * PS_PER_MM
    # Microstrip: part of the field runs in air, so the width matters. Copper thickness (faster) and solder mask
    # (slower) are left out, they cancel to within about 2 %.
    return math.sqrt((er + 1) / 2 + (er - 1) / 2 / math.sqrt(1 + 12 * height / width)) * PS_PER_MM


def via_delay(board):
    height = sum(t for _, t, _ in board['diel'])
    er = sum(t * er for _, t, er in board['diel']) / height if height else EPSILON
    return math.sqrt(er) * PS_PER_MM


def package(pad):
    """(mm, ps) from the pad to the die: the value set on the pad in KiCad, otherwise from packages.json."""
    if pad['die_ps'] or pad['die_mm']:
        return pad['die_mm'], pad['die_ps'] or pad['die_mm'] * math.sqrt(EPSILON) * PS_PER_MM
    for part, table in PACKAGES.items():
        if fnmatch.fnmatchcase(pad['value'].upper(), part + '*'):  # the speed grade is in the middle: XC7A35T-2FGG484I
            return 0, table['ps'].get(pad['num'], 0)
    return 0, 0


def package_source(pad):
    """Where the delay of a pad comes from, or None if there is none."""
    if pad['die_ps'] or pad['die_mm']:
        return 'KiCad'
    for part, table in PACKAGES.items():
        if fnmatch.fnmatchcase(pad['value'].upper(), part + '*') and pad['num'] in table['ps']:
            return table['by']
    return None

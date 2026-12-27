"""Signal speed per layer from the stackup, and the delay inside chip packages."""
import math

from .sheets import SHEETS

PS_PER_MM = 1 / 0.299792458  # light in vacuum
EPSILON = 4.3  # used when the board file has no stackup


def to_plane(board, layer, step):
    """From a layer up (-1) or down (1) to the next plane: [(thickness, epsilon)] in between, and the plane or None.
    Planes are the copper layers of type "power", or the next layer if there are none."""
    copper, kinds = board['copper'], board['layer_type']
    j, between, has_planes = copper.index(layer), [], 'power' in kinds.values()
    while 0 <= j + step < len(copper):
        between += [(thickness, er) for k, thickness, er in board['diel'] if k == min(j, j + step)][::step]
        j += step
        if not has_planes or kinds.get(copper[j]) == 'power':
            return between, copper[j]
    return between, None


def track_delay(board, layer, width):
    """ps per mm of a track."""
    copper = board['copper']
    i, sides = copper.index(layer), []
    for step in (-1, 1):
        between = to_plane(board, layer, step)[0]
        sides.append((sum(t for t, _ in between), sum(t * er for t, er in between)))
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
    """(mm, ps) from the pad to the die: the value set on the pad in KiCad, otherwise from the CSV of the chip."""
    if pad['die_ps'] or pad['die_mm']:
        return pad['die_mm'], pad['die_ps'] or pad['die_mm'] * math.sqrt(EPSILON) * PS_PER_MM
    sheet = SHEETS.of(pad['value'])
    return 0, sheet.ps.get(pad['num'], 0) if sheet else 0


def package_source(pad):
    """Where the delay of a pad comes from, or None if there is none."""
    if pad['die_ps'] or pad['die_mm']:
        return 'KiCad'
    sheet = SHEETS.of(pad['value'])
    return sheet.name if sheet and pad['num'] in sheet.ps else None

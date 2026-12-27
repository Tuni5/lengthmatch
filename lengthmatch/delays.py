"""Package delays from a table of the chip maker: finds the pins and the delays in a CSV, and the chip they belong to."""
import collections
import csv
import re

from .board import parse, sub, subs

PS = {'fs': 0.001, 'ps': 1, 'ns': 1000}
ENOUGH = 0.9  # share of the pins in the table that the chip has to have


def cells(text):
    """The table as rows of text. Comma, semicolon or tab, whichever splits it best. Lines with # are comments."""
    lines = [l for l in text.lstrip('\ufeff').splitlines() if l.strip() and not l.startswith('#')]
    best = max(',;\t', key=lambda d: sum(l.count(d) for l in lines[:50]))
    return [[c.strip() for c in row] for row in csv.reader(lines, delimiter=best)]


def value(text):
    try:
        return float(text.replace(',', '.'))
    except ValueError:
        return None


def find(text, chips):
    """chips: {reference: set of pad numbers}. Returns {'delays': {pin: ps}, 'part': name or '', 'chips': [references]}, the best one first.

    The columns with delays are found by their heading, the one with the pins by comparing it with the pads on the board."""
    rows = cells(text)
    delay = re.compile(r'delay|flight|dly', re.I)
    head = next((i for i, r in enumerate(rows[:30]) if any(delay.search(c) for c in r)), None)
    if head is None:
        raise ValueError('No column with a delay in this file')
    names, rows = rows[head], rows[head + 1:]
    columns = [i for i, n in enumerate(names) if delay.search(n)]
    if len(columns) > 1:
        ends = [i for i in columns if re.search(r'\bm(in|ax)', names[i], re.I)]
        if len(ends) != 2:
            raise ValueError('More than one column with a delay: ' + ', '.join(names[i] for i in columns))
        columns = ends
    units = {(re.search(r'\b(fs|ps|ns)\b', names[i], re.I) or [None, 'ps'])[1].lower() for i in columns}
    if len(units) > 1:
        raise ValueError('The delays have different units')
    factor = PS[units.pop()]
    timed = []
    for r in rows:
        found = [value(r[i]) for i in columns if i < len(r)]
        if len(found) == len(columns) and None not in found and any(found):
            timed.append((r, round(sum(found) / len(found) * factor, 3)))
    if not timed:
        raise ValueError('No delays in this file')
    pads = set().union(*chips.values()) if chips else set()
    pin = max(range(len(names)), key=lambda i: sum(i < len(r) and r[i] in pads for r, _ in timed))
    delays = {r[pin]: ps for r, ps in timed if pin < len(r) and r[pin]}
    part = re.search(r'^#.*\bPart:\s*(\S+)', text, re.M)
    hits = collections.Counter({ref: len(delays.keys() & numbers) for ref, numbers in chips.items()})
    fitting = [ref for ref, n in hits.most_common() if n >= ENOUGH * len(delays)]
    if not fitting:
        raise ValueError('These pins do not belong to any chip on this board')
    fitting.sort(key=lambda ref: (-hits[ref], len(chips[ref])))
    return {'delays': delays, 'part': part[1] if part else '', 'chips': fitting}


def pad_ids(board, ref):
    """(id of the footprint, {id of a pad: pad number}) from the text of a board."""
    for start in re.finditer(r'\n(?:\t|  )\(footprint ', board):
        end = re.compile(r'\n(?:\t|  )\)').search(board, start.end())
        block = board[start.start():end.end() if end else len(board)]
        name = re.search(r'\(property "Reference" "((?:[^"\\]|\\.)*)"', block)
        if name and name[1] == ref:
            footprint = parse(block)
            number = lambda node: (sub(node, 'uuid') or [None, None])[1]
            return number(footprint), {number(p): p[1] for p in subs(footprint, 'pad') if number(p)}
    raise ValueError('%s is not on this board' % ref)


def without_delays(board):
    """The text of a board without the delays of its pads, to see whether anything else has changed."""
    return re.sub(r'\s*\(die_delay [^()]*\)', '', board)

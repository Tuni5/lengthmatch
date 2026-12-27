"""Package delays from a table of the chip maker: finds the pins and the delays in a CSV, and the chip they belong to."""
import collections
import csv
import re

from .board import parse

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


Table = collections.namedtuple('Table', 'names rows columns ps')  # ps: number of a row -> delay


def read(text):
    """The table in a CSV. The columns with delays are found by their heading, Min and Max are averaged."""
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
    factor, ps = PS[units.pop()], {}
    for n, r in enumerate(rows):
        found = [value(r[i]) for i in columns if i < len(r)]
        if len(found) == len(columns) and None not in found and any(found):
            ps[n] = round(sum(found) / len(found) * factor, 3)
    if not ps:
        raise ValueError('No delays in this file')
    return Table(names, rows, columns, ps)


def pin_column(table, pads=None):
    """The column with the pins: the one that matches the pads on the board, or the one that looks like pins."""
    def score(i):
        column = [table.rows[n][i] for n in table.ps if i < len(table.rows[n])]
        fits = [c for c in column if (c in pads if pads else re.fullmatch(r'[A-Z]{0,2}\d{1,4}', c))]
        return len(set(fits)), bool(re.search(r'pin|ball|pad', table.names[i] if i < len(table.names) else '', re.I))
    return max((i for i in range(max(map(len, table.rows))) if i not in table.columns), key=score, default=0)


def by_pin(table, pin):
    return {table.rows[n][pin]: ps for n, ps in table.ps.items() if pin < len(table.rows[n]) and table.rows[n][pin]}


def find(text, chips):
    """chips: {reference: set of pad numbers}. Returns {'delays': {pin: ps}, 'part': name or '', 'chips': [references]}, the best one first."""
    table = read(text)
    delays = by_pin(table, pin_column(table, set().union(*chips.values())))
    part = re.search(r'^#.*\bPart:\s*(\S+)', text, re.M)
    hits = collections.Counter({ref: len(delays.keys() & numbers) for ref, numbers in chips.items()})
    fitting = [ref for ref, n in hits.most_common() if delays and n >= ENOUGH * len(delays)]
    if not fitting:
        raise ValueError('These pins do not belong to any chip on this board')
    fitting.sort(key=lambda ref: (-hits[ref], len(chips[ref])))
    return {'delays': delays, 'part': part[1] if part else '', 'chips': fitting}


def with_delays(board, ref, ps):
    """The text of a board with the delays on the pads of one chip, and on how many. Nothing else in the text changes."""
    for start in re.finditer(r'\n\t\(footprint ', board):
        end = board.index('\n\t)', start.end())
        block = board[start.start():end]
        name = re.search(r'\n\t\t\(property "Reference" "((?:[^"\\]|\\.)*)"', block)
        if not name or name[1] != ref:
            continue
        count = 0

        def pad(m):
            nonlocal count
            number = parse('(' + m[1] + ')')[0]
            if number not in ps:
                return m[0]
            count += 1
            rest, id = re.subn(r'(?=\n\t\t\t\(uuid )', '\n\t\t\t(die_delay %s)' % ('%.4f' % ps[number]).rstrip('0').rstrip('.'), without_delays(m[2]), count=1)
            if not id:
                raise ValueError('Pad %s has no id. Save the board with this version of KiCad first' % number)
            return '\n\t\t(pad ' + m[1] + rest + '\n\t\t)'
        new = re.sub(r'\n\t\t\(pad ("(?:[^"\\]|\\.)*")(.*?)\n\t\t\)', pad, block, flags=re.S)
        return board[:start.start()] + new + board[end:], count
    raise ValueError('%s is not on this board' % ref)


def same_board(a, b):
    """Whether two texts describe the same board. KiCad hands out an open board with other line breaks than in its file, with
    a version in every footprint, and some numbers one nanometre off."""
    def words(text):
        text = re.sub(r'\((?:version|generator|generator_version) (?:"[^"]*"|[^\s()]*)\)', '', text)
        return re.findall(r'"(?:\\.|[^"\\])*"|[()]|[^\s()"]+', text)

    def close(x, y):
        try:
            return abs(float(x) - float(y)) < 2e-6
        except ValueError:
            return False
    a, b = words(a), words(b)
    return len(a) == len(b) and all(x == y or close(x, y) for x, y in zip(a, b))


def without_delays(board):
    """The text of a board without the delays of its pads, to see whether anything else has changed."""
    return re.sub(r'\s*\(die_delay [^()]*\)', '', board)

"""The CSV files with package delays, one for each chip: those that come along, and those that were loaded."""
import fnmatch
import glob
import os
import re
import sys

from . import delays

BUILT_IN = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'packages')


class Sheet:
    """One file. Its name says for which chips it is: XC7A35T-FGG484.csv fits XC7A35T-2FGG484I, the speed grade in the middle does not matter."""

    def __init__(self, path):
        self.path, self.name = path, os.path.basename(path)
        with open(path, encoding='utf-8-sig', errors='replace') as f:
            self.text = f.read()
        self.pattern = glob.escape(os.path.splitext(self.name)[0].upper()).replace('-', '*').replace('_', '?') + '*'
        self.table = delays.read(self.text)
        self.pin = delays.pin_column(self.table)
        self.ps = delays.by_pin(self.table, self.pin)


class Sheets:
    def __init__(self):
        self.state, self.sheets, self.parts = None, [], {}

    @property
    def folder(self):
        return os.environ.get('LENGTHMATCH_PACKAGES') or os.path.join(os.path.expanduser('~'), 'lengthmatch')

    def look(self):
        """Read the files again if one has changed. Returns something that differs then."""
        files = []
        for folder in (self.folder, BUILT_IN):  # a file that was loaded wins over the one that comes along
            for path in sorted(glob.glob(os.path.join(glob.escape(folder), '*.csv')), key=lambda p: (-len(p), p)):
                try:
                    files.append((path, os.stat(path).st_mtime_ns))
                except OSError:
                    pass
        if files != self.state:
            known = {(s.path, s.time): s for s in self.sheets}
            self.state, self.sheets, self.parts = files, [], {}
            for path, time in files:
                try:
                    sheet = known.get((path, time)) or Sheet(path)
                    sheet.time = time
                    self.sheets.append(sheet)
                except (OSError, ValueError) as e:
                    print('%s: %s' % (path, e), file=sys.stderr)
        return tuple(files)

    def of(self, part):
        """The file for a chip, by the value of its footprint, or None."""
        if self.state is None:
            self.look()
        if part not in self.parts:
            self.parts[part] = next((s for s in self.sheets if part and fnmatch.fnmatchcase(part.upper(), s.pattern)), None)
        return self.parts[part]

    def save(self, part, text):
        """Keep a table for a chip, as it came."""
        name = re.sub(r'[^\w.+-]', '_', part).strip('._')
        if not name:
            raise ValueError('This chip has no value in KiCad to name the file after')
        os.makedirs(self.folder, exist_ok=True)
        path = os.path.join(self.folder, name + '.csv')
        with open(path + '.new', 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        os.replace(path + '.new', path)
        self.state = None
        self.look()


SHEETS = Sheets()

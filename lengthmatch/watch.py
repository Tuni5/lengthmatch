"""Keeps the table up to date: live from KiCad when its API is on, otherwise after every save."""
import collections
import os
import queue
import re
import threading
import time
import traceback

from . import delays, kicad_api, project
from .overview import compare, overview
from .sheets import SHEETS, BUILT_IN
from .table import Table

ALL_COPPER = ['F.Cu', 'B.Cu'] + ['In%d.Cu' % i for i in range(1, 31)]
LOOK_AGAIN = 3  # seconds between looks for another board or a running KiCad


def replace(path, content):
    """Write a file in one go, so that it is never half finished."""
    try:
        with open(path + '.new', 'wb') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + '.new', path)
    finally:
        if os.path.exists(path + '.new'):
            os.remove(path + '.new')


class Watch(threading.Thread):
    def __init__(self, only, publish):
        super().__init__(daemon=True)
        self.only, self.publish = only, publish
        self.table = self.live = self.state = None
        self.why = None  # why the table is not live
        self.next_look = self.next_text = 0
        self.jobs, self.wake = queue.Queue(), threading.Event()

    def run(self):
        while True:
            pause = 0.5
            self.wake.clear()
            try:
                self.work()
                pause = self.step()
            except kicad_api.Busy:
                pass
            except kicad_api.Refused as e:
                self.why = str(e)
                self.disconnect()
                pause = 1
            except OSError:
                if self.live:
                    self.disconnect()  # KiCad was closed, go on with the file
                else:
                    pause = 1  # the file is being replaced
            except Exception:
                traceback.print_exc()
                if self.table:
                    self.table.reader.live = None
                pause = 1
            self.wake.wait(pause)

    def call(self, job, *args):
        """Let this thread do something, because it owns the connection to KiCad, and wait for the answer."""
        done = queue.Queue()
        self.jobs.put((job, args, done))
        self.wake.set()
        answer = done.get(timeout=120)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def work(self):
        while not self.jobs.empty():
            job, args, done = self.jobs.get()
            try:
                done.put(job(self, *args))
            except Exception as e:
                done.put(e)

    def chips(self):
        """Pad numbers and name of every part with more than a few pads."""
        pads, names = collections.defaultdict(set), {}
        for x in self.table.reader.read()['items'] if self.table else []:
            if x['t'] == 'pad' and x['num']:
                pads[x['ref']].add(x['num'])
                names[x['ref']] = x['value']
        return {ref: numbers for ref, numbers in pads.items() if len(numbers) > 7}, names

    def setup(self):
        """The stackup, impedance, speed and package delays with their checklist."""
        if not self.table:
            raise ValueError('No board is open')
        return overview(self.table)

    def select(self, nets):
        """Select the tracks and vias of these nets in KiCad. Returns how many, 0 without a live connection."""
        if not self.live:
            return 0
        board = self.table.reader.read()
        ids = [x['id'] for x in board['items'] if x['t'] in ('track', 'via') and x['id'] and board['name'].get(x['net']) in nets]
        self.live[0].select(self.live[1], ids)
        return len(ids)

    def look_at(self, text):
        """What is in a table with package delays, and which chip it fits."""
        chips, names = self.chips()
        found = delays.find(text, chips)
        times = found['delays'].values()
        return {'part': found['part'], 'pins': len(times), 'from': min(times), 'to': max(times), 'chips': [
            {'ref': ref, 'value': names[ref], 'pins': len(chips[ref] & found['delays'].keys())} for ref in found['chips'][:6]]}

    def keep(self, text, ref):
        """Save the table as the CSV of one chip. The lengths use it from now on."""
        chips, names = self.chips()
        if ref not in delays.find(text, chips)['chips']:
            raise ValueError('These pins do not belong to %s' % ref)
        SHEETS.save(names[ref], text)
        return self.sheet(ref)

    def sheet(self, ref):
        """The CSV of one chip as a table, with the nets on its pins."""
        board = self.table.reader.read() if self.table else {'items': []}
        pads = {x['num']: x for x in board['items'] if x['t'] == 'pad' and x['ref'] == ref and x['num']}
        net = lambda pin: board['name'].get(pads[pin]['net']) or '' if pin in pads else ''
        part = next((x['value'] for x in pads.values()), '')
        sheet = SHEETS.of(part)
        if not sheet:
            raise ValueError('There is no CSV for %s' % ref)
        table = sheet.table
        used = [i for i in range(max(map(len, table.rows))) if any(i < len(r) and r[i] for r in table.rows)]  # without the empty columns
        cell = lambda row, i: row[i] if i < len(row) else ''
        states = compare(sheet, pads)
        in_kicad = lambda x: '%g' % round(x['die_ps'], 3) if x['die_ps'] else '%g mm' % x['die_mm'] if x['die_mm'] else ''
        rows = [{'cells': [cell(r, i) for i in used], 'ps': table.ps.get(n), 'net': re.sub('^unconnected-.*', '', net(cell(r, sheet.pin))),
                 'kicad': in_kicad(pads[cell(r, sheet.pin)]) if cell(r, sheet.pin) in pads else '', 'state': states.get(cell(r, sheet.pin), '')} for n, r in enumerate(table.rows) if any(r)]
        return {'ref': ref, 'value': part, 'file': sheet.name, 'folder': os.path.dirname(sheet.path), 'own': os.path.dirname(sheet.path) != BUILT_IN,
                'names': [cell(table.names, i) for i in used], 'rows': rows}

    def write(self, ref):
        """Write the delays from the CSV of one chip to its pads. Returns how many.

        KiCad's API can change pads, but in 10.0 they lose their BGA property on the way, and taking the change back can crash
        KiCad. So only the lines with the delays go into the saved file, and KiCad loads it again."""
        if not self.live:
            raise ValueError('The board has to be open in KiCad, with its API on')
        sheet = SHEETS.of(self.chips()[1].get(ref))
        if not sheet:
            raise ValueError('There is no CSV for %s' % ref)
        kicad, document, path = self.live
        kicad.fingerprint(document)  # raises Busy while a tool is active
        with open(path, 'rb') as f:
            old = f.read()
        before = old.decode('utf-8').replace('\r\n', '\n')
        if not delays.same_board(kicad.text(document) or '', before):
            raise ValueError('The board has unsaved changes. Save it in KiCad first')
        text, count = delays.with_delays(before, ref, sheet.ps)
        if delays.without_delays(text) != delays.without_delays(before) or text.count('(die_delay ') < count:
            raise ValueError('More than the delays would have changed, so nothing was written')
        if not count:
            raise ValueError('No pads of %s in this file' % ref)
        replace(path, text.replace('\n', '\r\n' if b'\r\n' in old else '\n').encode('utf-8'))
        try:
            kicad.reload(document)
        except (kicad_api.Busy, kicad_api.Refused):
            replace(path, old)
            raise
        self.state = None
        return count

    def disconnect(self):
        try:
            self.live[0].close()
        except OSError:
            pass
        self.live = None

    def look(self):
        """Find a running KiCad and the board that is open."""
        if not self.live:
            found = kicad_api.connect(self.only)
            self.live, self.why = (None, found) if isinstance(found, str) else (found, None)
        else:
            found = self.live[0].board()
            if found and (not self.only or os.path.normcase(found[1]) == os.path.normcase(self.only)):
                self.live = self.live[:1] + found
            else:
                self.disconnect()
        path = self.live[2] if self.live else self.only or project.open_board()
        if path and (not self.table or self.table.path != path):
            self.table = Table(path)

    def step(self):
        """One round. Returns the seconds to wait, long enough to take only a few percent of KiCad's time."""
        if time.time() > self.next_look:
            self.next_look = time.time() + LOOK_AGAIN
            self.look()
        if not self.table:
            return 0.5
        path = self.table.path
        settings = os.path.splitext(path)[0] + '.kicad_pro'
        saved = os.stat(path).st_mtime_ns
        files = (path, saved, self.why, os.path.exists(settings) and os.stat(settings).st_mtime_ns, tuple(project.layer_colours(ALL_COPPER)), SHEETS.look())
        state, pause = self.ask_kicad(files) if self.live else self.use_file(files)
        if state != self.state:
            self.measure(saved)
            self.state = state
        return pause

    def use_file(self, files):
        self.table.reader.live = None
        if files != self.state:
            time.sleep(0.3)  # let KiCad finish writing
        return files, 0.5

    def ask_kicad(self, files):
        kicad, document = self.live[:2]
        same_files = self.state is not None and self.state[:len(files)] == files
        state, pause, begin = self.state, 0.5, time.time()
        try:
            state = files + (kicad.fingerprint(document),)
            pause = max(0.6, 15 * (time.time() - begin))
            fetch = state != self.state
        except kicad_api.Busy:
            # While the router is active KiCad does not say whether anything changed, but it still hands out the board
            fetch = begin > self.next_text or not same_files
        if fetch:
            begin = time.time()
            try:
                text = kicad.text(document)
                self.why = None if text else 'KiCad sent an empty board'
            except kicad_api.Refused as e:
                text, self.why = None, str(e)
            took = time.time() - begin
            self.next_text = time.time() + max(2.5, 25 * took)
            if state != self.state:
                pause = max(pause, 10 * took)
            elif not same_files or text != self.table.reader.live:
                state = files + (hash(text),)
            self.table.reader.live = text
        return state, pause

    def measure(self, saved):
        data = self.table.update()
        for layer, colour in zip(data['layers'], project.layer_colours([l.pop('file_name') for l in data['layers']])):
            layer['colour'] = colour
        live = bool(self.table.reader.live)
        clock = time.strftime('%H:%M:%S', time.localtime(None if live else saved / 1e9))
        self.publish(dict(data, file=os.path.basename(self.table.path), path=self.table.path, live=live, why=self.why, time=clock))

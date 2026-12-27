"""Minimal client for KiCad's IPC API, standard library only. The only thing it ever changes are package delays, on request.

KiCad listens on an NNG request/reply socket and speaks Protocol Buffers. The few messages needed here are small
enough to write by hand, which keeps the tool free of dependencies inside KiCad's own Python."""
import collections
import glob
import os
import re
import socket
import time

COMMANDS = 'type.googleapis.com/kiapi.common.commands.'
OK, UNHANDLED, BUSY = 1, 5, 7
PCB, TRACKS, PADS = 3, 11, 2  # DOCTYPE_PCB, KOT_PCB_TRACE (KiCad adds arcs and vias), KOT_PCB_PAD
COMMIT, DROP = 1, 2
GREETING, PATIENCE = 4, 30  # seconds to wait for the first answer, and later, when KiCad may be filling zones
SILENT = 'KiCad does not answer, it is busy or hangs'
HELLO = b'\0SP\0\0\x30\0\0'  # NNG, request side


class Busy(Exception):
    """An interactive tool is active in KiCad."""


class Refused(Exception):
    """KiCad answered with an error."""


class Silent(OSError):
    """KiCad took the connection but does not answer."""


def server(pipe):
    """Who does not answer on Windows. Only one KiCad gets the pipe. One that hangs after it was closed keeps it."""
    import ctypes
    from ctypes import wintypes

    class Process(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('id', wintypes.DWORD), ('heap', ctypes.c_void_p),
                    ('module', wintypes.DWORD), ('threads', wintypes.DWORD), ('parent', wintypes.DWORD), ('priority', wintypes.LONG),
                    ('flags', wintypes.DWORD), ('name', wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL('kernel32')
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    owner, p, parents = wintypes.DWORD(), Process(size=ctypes.sizeof(Process)), {}
    if not kernel.GetNamedPipeServerProcessId(wintypes.HANDLE(pipe), ctypes.byref(owner)):
        return SILENT
    snapshot = wintypes.HANDLE(kernel.CreateToolhelp32Snapshot(2, 0))
    more = kernel.Process32FirstW(snapshot, ctypes.byref(p))
    while more:
        parents[p.id] = p.parent
        more = kernel.Process32NextW(snapshot, ctypes.byref(p))
    kernel.CloseHandle(snapshot)
    return blame(owner.value, parents, os.getpid())


def blame(owner, parents, me):
    """KiCad has started this program, so the process behind the pipe should be one of its ancestors."""
    family = set()
    while me in parents and me not in family:
        family.add(me)
        me = parents[me]
    if owner in family or 'KICAD_API_SOCKET' not in os.environ:
        return SILENT
    return 'an old KiCad hangs in the background, end process %d in the Task Manager and start KiCad again' % owner


def varint(n):
    out = b''
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def field(number, value):
    """One Protocol Buffers field, a number or bytes."""
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def fields(data):
    """Decode a message to {field number: [values]}."""
    i, out = 0, collections.defaultdict(list)

    def number():
        nonlocal i
        n = shift = 0
        while True:
            c = data[i]
            i, n, shift = i + 1, n | (c & 127) << shift, shift + 7
            if c < 128:
                return n
    while i < len(data):
        key = number()
        if key & 7 == 0:
            out[key >> 3].append(number())
        else:
            size = {1: 8, 5: 4}.get(key & 7) or number()
            out[key >> 3].append(data[i:i + size])
            i += size
    return out


class KiCad:
    def __init__(self, address):
        if os.name == 'nt':
            import _winapi as w
            h = w.CreateFile(address, w.GENERIC_READ | w.GENERIC_WRITE, 0, w.NULL, w.OPEN_EXISTING, 0, w.NULL)

            def read(n):
                while not w.PeekNamedPipe(h, 0)[0]:  # a plain read would wait forever for a KiCad that hangs
                    if time.time() > self.deadline:
                        raise Silent(server(h))
                    time.sleep(0.002)
                return w.ReadFile(h, n)[0]
            self.write, self.read, self.close = lambda b: w.WriteFile(h, b), read, lambda: w.CloseHandle(h)
        else:
            s = socket.socket(socket.AF_UNIX)
            s.connect(address)

            def read(n):
                s.settimeout(max(0.01, self.deadline - time.time()))
                try:
                    return s.recv(n)
                except TimeoutError:
                    raise Silent(SILENT) from None
            self.write, self.read, self.close = s.sendall, read, s.close
        self.count, self.deadline = 0, time.time() + GREETING
        self.write(HELLO)
        if self.exactly(8)[:4] != HELLO[:4]:
            raise OSError('not a KiCad API socket')

    def exactly(self, n):
        parts = []
        while n:
            b = self.read(min(n, 1 << 20))
            if not b:
                raise OSError('KiCad closed the connection')
            parts.append(b)
            n -= len(b)
        return b''.join(parts)

    def ask(self, command, body, patience=PATIENCE):
        """The answer as decoded fields, or None if no open editor feels responsible."""
        self.count += 1
        self.deadline = time.time() + patience
        request = (self.count | 1 << 31).to_bytes(4, 'big')
        message = request + field(1, field(2, 'lengthmatch-%d' % os.getpid())) + field(2, field(1, COMMANDS + command) + field(2, body))
        self.write(b'\1' + len(message).to_bytes(8, 'big') + message)
        while True:
            answer = self.exactly(int.from_bytes(self.exactly(9)[1:], 'big'))
            if answer[:4] == request:
                break
        answer = fields(answer[4:])
        status = fields(answer[2][0]) if answer[2] else fields(b'')
        code = status[1][0] if status[1] else 0
        if code == BUSY:
            raise Busy
        if code == UNHANDLED:
            return None
        if code != OK:
            raise Refused('%s: %s' % (command, status[2][0].decode('utf-8', 'replace') if status[2] else 'status %d' % code))
        payload = fields(answer[3][0])[2] if answer[3] else []
        return fields(payload[0] if payload else b'')

    def board(self, patience=PATIENCE):
        """(document, path) of the open board."""
        answer = self.ask('GetOpenDocuments', field(1, PCB), patience)
        for document in answer[1] if answer else []:
            d = fields(document)
            if d[4] and d[4][0]:
                folder = fields(d[5][0])[2] if d[5] else []
                return document, os.path.abspath(os.path.join(folder[0].decode() if folder else '', d[4][0].decode()))
        return None

    def fingerprint(self, document):
        """Changes whenever a track, via or pad does. Quick, but refused while an interactive tool is active."""
        answer = self.ask('GetItems', field(1, field(1, document)) + field(2, bytes([TRACKS, PADS])))
        return None if answer is None else hash(tuple(answer[3]))

    def text(self, document):
        """The board as it is in the editor, saved or not, in the format of a .kicad_pcb file."""
        answer = self.ask('SaveDocumentToString', field(1, document))
        return answer[2][0].decode('utf-8') if answer and answer[2] else None

    def set_delays(self, document, delays, unchanged):
        """Write the delay inside the package to pads, as one step that can be undone. delays: {footprint id: {pad id: ps}}.

        KiCad replaces the whole pad with what it is sent. So every pad goes back exactly as KiCad has handed it out, with the
        delay added, and unchanged(board text) has the last word. If it says no, KiCad takes everything back."""
        header = field(1, document)
        pads = {}
        for item in (self.ask('GetItems', field(1, header) + field(2, bytes([PADS]))) or {3: []})[3]:
            kind, raw = (fields(item)[k][0] for k in (1, 2))
            pads[fields(fields(raw)[1][0])[1][0].decode()] = kind, raw
        commit = self.ask('BeginCommit', field(1, header))
        if commit is None:
            raise Refused('no board is open')
        action = DROP
        try:
            for footprint, wanted in delays.items():
                items = b''
                for pad, ps in wanted.items():
                    if pad not in pads:
                        raise Refused('the board has changed, please try again')
                    kind, raw = pads[pad]
                    items += field(2, field(1, kind) + field(2, raw + field(11, field(1, round(ps * 1e6)))))  # in attoseconds
                answer = self.ask('UpdateItems', field(1, header + field(2, field(1, footprint))) + items)
                for result in answer[3] if answer else []:
                    status = fields(fields(result)[1][0])
                    if status[1] != [1]:
                        raise Refused(status[2][0].decode('utf-8', 'replace') if status[2] else 'KiCad did not take a pad')
                if not answer or len(answer[3]) != len(wanted):
                    raise Refused('KiCad did not take all pads')
            if not unchanged(self.text(document)):
                raise Refused('KiCad would have changed more than the delays, so nothing was written')
            action = COMMIT
        finally:
            self.ask('EndCommit', field(1, commit[1][0]) + field(2, action) + field(3, 'Package delays from lengthmatch') + field(4, header))


def addresses():
    pipes = '\\\\.\\pipe\\'
    given = os.environ.get('KICAD_API_SOCKET', '')  # set when KiCad starts us as a plugin
    if given:
        given = given[6:] if given.startswith('ipc://') else given
        return [pipes + given if os.name == 'nt' else given]
    if os.name != 'nt':
        return glob.glob('/tmp/kicad/api*.sock')
    try:
        return [pipes + n for n in os.listdir(pipes) if re.search(r'kicad[\\/]api[^\\/]*\.sock$', n, re.I)]
    except OSError:
        return []


def connect(only=None):
    """(connection, document, path) of a running KiCad with an open board. Otherwise a string that says why not."""
    why = 'the KiCad API is off (Preferences > Plugins)'
    for address in addresses():
        kicad = None
        try:
            kicad = KiCad(address)
            found = kicad.board(GREETING)
            if found and (not only or os.path.normcase(found[1]) == os.path.normcase(only)):
                return (kicad,) + found
            why = 'another board is open in KiCad' if found else 'no board is open in the PCB editor'
        except (OSError, Busy, Refused, IndexError) as e:
            why = str(e) if isinstance(e, Silent) else '%s: %s (%s)' % (type(e).__name__, e, address)
        if kicad:
            kicad.close()
    return why

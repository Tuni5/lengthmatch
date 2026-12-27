"""What KiCad knows outside the board file: net classes, layer colours and which board is open. Read only."""
import glob
import json
import os
import re

# KiCad's built-in copper colours, for when no theme of your own is set
DEFAULT = dict(x.split(':') for x in '''
    f:c83434 in1:7fc87f in2:ce7d2c in3:4fcbcb in4:db628b in5:a7a5c6 in6:28ccd9 in7:e8b2a7
    in8:f2eda1 in9:8dcb81 in10:ed7c33 in11:5bc3eb in12:f76f8e in13:a7a5c6 in14:28ccd9 in15:e8b2a7
    in16:f2eda1 in17:ed7c33 in18:5bc3eb in19:f76f8e in20:a7a5c6 in21:28ccd9 in22:e8b2a7 in23:f2eda1
    in24:ed7c33 in25:5bc3eb in26:f76f8e in27:a7a5c6 in28:28ccd9 in29:e8b2a7 in30:f2eda1 b:4d7fc4'''.split())
CLASSIC = dict(x.split(':') for x in '''
    f:840000 in1:c2c200 in2:c200c2 in3:c20000 in4:008484 in5:008400 in6:000084 in7:848484
    in8:840084 in9:c2c2c2 in10:840084 in11:840000 in12:848400 in13:c2c2c2 in14:000084 in15:008400
    in16:840000 in17:c2c200 in18:c200c2 in19:c20000 in20:008484 in21:008400 in22:000084 in23:848484
    in24:840084 in25:c2c2c2 in26:840084 in27:840000 in28:848400 in29:c2c2c2 in30:000084 b:008400'''.split())


def load(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def config_dir():
    """KiCad's settings folder, newest version."""
    home = os.path.expanduser('~')
    roots = [os.environ.get('KICAD_CONFIG_HOME') or '-'] + [
        os.path.join(base, 'kicad') for base in (os.environ.get('APPDATA') or '-', home + '/Library/Preferences', home + '/.config')]
    found = [d for r in roots for d in glob.glob(os.path.join(r, '*')) if re.fullmatch(r'\d+\.\d+', os.path.basename(d))]
    return max(found, key=lambda d: [int(x) for x in os.path.basename(d).split('.')], default='')


def layer_colours(layers):
    """Colours of the theme that is selected in the PCB editor."""
    folder = config_dir()
    name = (load(os.path.join(folder, 'pcbnew.json')).get('appearance') or {}).get('color_theme') or ''
    theme = {}
    if name and not name.startswith('_builtin'):
        theme = load(name if os.path.isabs(name) else os.path.join(folder, 'colors', name + '.json'))
    own = (theme.get('board') or {}).get('copper') or {}
    builtin = CLASSIC if name == '_builtin_classic' else DEFAULT
    out = []
    for layer in layers:
        key = layer[:-3].lower()
        value = str(own.get(key, ''))
        rgb = re.findall(r'[\d.]+', value) if value.startswith('rgb') else []
        if len(rgb) > 2:
            out.append('rgb(%s)' % ', '.join(rgb[:3]))
        elif re.fullmatch(r'#\w{6}', value):
            out.append(value)
        else:
            out.append('#' + builtin.get(key, 'b98be6'))
    return out


def open_board():
    """The board that is open in KiCad, which keeps a lock file next to it. Otherwise the one used last."""
    folder, recent = config_dir(), []
    for name in ('pcbnew.json', 'kicad.json'):
        s = load(os.path.join(folder, name)).get('system') or {}
        recent += [os.path.splitext(p)[0] + '.kicad_pcb' for p in (s.get('open_projects') or []) + (s.get('file_history') or []) if isinstance(p, str)]
    recent = [p for p in dict.fromkeys(recent) if os.path.exists(p)]
    # a new project is not in the list yet, but it usually sits next to one that is
    folders = {os.path.dirname(p) for p in recent} | {os.path.dirname(os.path.dirname(p)) for p in recent}
    locks = {x for d in folders for sub in ('', '*') for x in glob.glob(os.path.join(glob.escape(d), sub, '~*.kicad_pcb.lck'))}
    is_open = []
    for lock in locks:
        p = os.path.join(os.path.dirname(lock), os.path.basename(lock)[1:-4])
        if os.path.exists(p):
            is_open.append((os.path.getmtime(lock), p))
    if is_open:
        return os.path.abspath(max(is_open)[1])
    return os.path.abspath(recent[0]) if recent else None


class Project:
    """Net classes and tuning profiles from the .kicad_pro file."""

    def __init__(self, board_path):
        pro = load(os.path.splitext(board_path)[0] + '.kicad_pro')
        net = pro.get('net_settings') or {'classes': [{'name': 'Default'}]}
        profiles = {p['profile_name']: p for p in (pro.get('tuning_profiles') or {}).get('tuning_profiles_impedance_geometric') or []}
        rank = {c['name']: c.get('priority', 1e9) for c in net['classes']}
        rules = [(p['netclass'], p['pattern']) for p in net.get('netclass_patterns') or []]
        for name, classes in (net.get('netclass_assignments') or {}).items():
            rules += [(c, name) for c in (classes if isinstance(classes, list) else [classes])]
        self.classes = sorted(rank, key=rank.get)
        self.rules = sorted(rules, key=lambda r: rank.get(r[0], 1e9))
        self.profiles, self.settings = {c['name']: c.get('tuning_profile') or '' for c in net['classes']}, bool(pro)
        self.profile = {c['name']: profiles[c['tuning_profile']] for c in net['classes'] if c.get('tuning_profile') in profiles}

    def classes_of(self, net):
        return [name for name, pattern in self.rules if pattern == net or re.fullmatch(
            ''.join('.*' if c == '*' else '.' if c == '?' else re.escape(c) for c in pattern), net)]

    def class_of(self, net):
        """The net class that groups a net, and whether its length does not matter. A net can be in several classes: one
        whose name ends in STATIC takes it out of the matching, the first of the others says where it is listed."""
        names = self.classes_of(net)
        static = [name for name in names if name.upper().endswith('STATIC')]
        return next((name for name in names if name not in static), static[0] if static else 'Default'), bool(static)

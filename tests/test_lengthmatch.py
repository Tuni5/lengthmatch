import json
import math
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
from lengthmatch import delays, impedance, kicad_api, overview, project, sheets, timing  # noqa: E402
from lengthmatch.kicad_api import field, fields  # noqa: E402
from lengthmatch.watch import Watch  # noqa: E402
from lengthmatch.table import Net, Table, compare_pairs, partner, side_by_side  # noqa: E402
from make_board import board, both_sides, chain  # noqa: E402

VIA = 1.6  # mm, the whole board: KiCad counts the outer copper of a via as well


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'demo.kicad_pcb')

    def write(self, name, content):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return path


class Lengths(Folder):
    def setUp(self):
        super().setUp()
        self.write('demo.kicad_pcb', board())
        self.settings = {'net_settings': {'classes': [{'name': 'Default'}, {'name': 'BUS', 'priority': 0}],
                                          'netclass_patterns': [{'netclass': 'BUS', 'pattern': 'D?'}]}}
        self.write('demo.kicad_pro', self.settings)

    def rows(self, table=None):
        return {r['net']: r for c in (table or Table(self.path)).update()['classes'] for r in c['nets']}

    def test_lengths(self):
        r = self.rows()
        self.assertEqual(r['D0']['mm'], [20])
        self.assertEqual(r['D1']['mm'], [22])  # 2 mm inside the package
        self.assertEqual(r['D2']['mm'], [20 + 2 * VIA])

    def test_connections(self):
        r = self.rows()
        self.assertEqual({n: r[n]['missing'] for n in r}, {'D0': 0, 'D1': 0, 'D2': 0, 'D3': 1, 'GND': 0})
        self.assertEqual(r['D3']['mm'], [None])

    def test_target_is_the_median(self):
        r = self.rows()
        self.assertEqual(r['D1']['add'], 0)
        self.assertGreater(r['D0']['add'], 0)
        self.assertLess(r['D2']['add'], 0)

    def test_only_what_changed_is_marked(self):
        table = Table(self.path)
        self.rows(table)
        self.write('demo.kicad_pcb', board().replace('(end 10 6)', '(end 20 6)'))
        r = self.rows(table)
        self.assertEqual([n for n in r if r[n]['changed']], ['D3'])
        self.assertEqual(r['D3']['missing'], 0)

    def test_board_text_from_kicad_wins_over_the_file(self):
        table = Table(self.path)
        table.reader.live = board().replace('(end 10 6)', '(end 20 6)')
        self.assertEqual(self.rows(table)['D3']['missing'], 0)

    def test_tuning_profile_wins_over_the_stackup(self):
        self.settings['net_settings']['classes'][1]['tuning_profile'] = 'fast'
        self.settings['tuning_profiles'] = {'tuning_profiles_impedance_geometric': [
            {'profile_name': 'fast', 'via_prop_delay': 5000000, 'layer_entries': [{'signal_layer': 'F.Cu', 'delay': 4000000}]}]}
        self.write('demo.kicad_pro', self.settings)
        data = Table(self.path).update()
        self.assertEqual(data['layers'][0]['speed'], [4.0])

    def test_without_project_file(self):
        os.unlink(os.path.join(self.dir, 'demo.kicad_pro'))
        self.assertEqual(self.rows()['D0']['mm'], [20])


class SeveralEnds(unittest.TestCase):
    """Nets given as ps to the first end, ps from there to the second end and so on, at 6 ps/mm."""

    def pieces(self, backwards=False, cut={}, **nets):
        group = []
        for name, steps in nets.items():
            at = [sum(steps[:k + 1]) for k in range(len(steps))]
            if backwards:
                at.reverse()
            islands = cut.get(name, [0] * (len(at) + 1))
            ends = [(ps / 6, ps, 'F.Cu') if i == islands[0] else None for ps, i in zip(at, islands[1:])]
            group.append(Net({'id': name, 'net': name, 'mm': [e and e[0] for e in ends], 'ps': [e and e[1] for e in ends]},
                             {'pads': len(at) + 1, 'islands': islands, 'ends': ends, 'end_parts': ('U2',) * len(at), 'missing': len(set(islands)) - 1,
                              'between': lambda a, b, at=at: (abs(at[b] - at[a]) / 6, at[b] - at[a], 'F.Cu', ['%d to %d' % (a, b)], abs(at[b] - at[a]))}, {'F.Cu': 6}))
        Table.set_pieces(group)
        return {n.name: n.row for n in group}

    def test_first_piece_follows_the_longest(self):
        r = self.pieces(CA0=(120, 30), CA1=(180, 30), CA2=(150, 30))
        self.assertEqual([r[n]['pieces'][0]['add'] for n in r], [10, 0, 5])
        self.assertEqual([n for n in r if r[n]['longest']], ['CA1'])

    def test_second_piece_does_not_move_the_first(self):
        a, b = self.pieces(CA0=(120, 30), CA1=(180, 30)), self.pieces(CA0=(120, 60), CA1=(180, 30))
        self.assertEqual(a['CA0']['pieces'][0], b['CA0']['pieces'][0])

    def test_second_piece_follows_its_own_longest(self):
        r = self.pieces(CA0=(120, 30), CA1=(180, 18), CK_N=(150, 42))
        self.assertEqual([r[n]['pieces'][1]['add'] for n in r], [2, 4, 0])
        self.assertEqual([n for n in r if r[n]['pieces'][1]['longest']], ['CK_N'])
        self.assertEqual([n for n in r if r[n]['longest']], ['CA1'])

    def test_pieces_are_open_one_by_one(self):
        r = self.pieces(cut={'CS0': [0, 0, 1], 'CA2': [0, 1, 1], 'CA4': [0, 1, 2]}, CA0=(120, 30), CA1=(180, 18), CS0=(150, 30), CA2=(0, 60), CA4=(0, 0))
        self.assertEqual([r[n]['pieces'][1] and r[n]['pieces'][1]['add'] for n in r], [5, 7, None, 0, None])
        self.assertEqual({n: r[n]['open'] for n in r}, {'CA0': [False, False], 'CA1': [False, False], 'CS0': [False, True],
                                                        'CA2': [True, False], 'CA4': [True, True]})
        self.assertEqual([r['CS0']['pieces'][0]['add'], r['CS0']['pieces'][1], r['CA2']['pieces'][0]], [5, None, None])
        self.assertEqual([n for n in r if (r[n]['pieces'][1] or {}).get('longest')], ['CA2'])

    def test_shorter_half_of_a_pair_is_marked(self):
        r = self.pieces(CA0=(100, 45), CK_P=(100, 36), CK_N=(100, 42))
        self.assertEqual([n for n in r if r[n]['pieces'][1]['unequal']], ['CK_P'])

    def test_class_of_pairs_only(self):
        r = self.pieces(CK_P=(100, 36), CK_N=(100, 42))
        self.assertEqual([r[n]['pieces'][1]['add'] for n in r], [1, 0])
        self.assertFalse(any(p['longest'] for n in r for p in r[n]['pieces']))

    def test_end_one_is_the_one_reached_first(self):
        r = self.pieces(backwards=True, CA0=(120, 30), CA1=(180, 30), CA2=(180, 90))
        self.assertEqual([p['add'] for p in r['CA0']['pieces']], [10, 10])
        self.assertEqual(r['CA2']['pieces'][1]['line'], ['1 to 0'])

    def test_any_number_of_ends(self):
        r = self.pieces(backwards=True, cut={'CS0': [0, 0, 1, 1, 0]}, CA0=(120, 30, 30, 36), CA1=(180, 18, 42, 30), CS0=(150, 24, 36, 30))
        self.assertEqual([p['add'] for p in r['CA0']['pieces']], [10, 0, 2, 0])
        self.assertEqual([p['add'] for p in r['CA1']['pieces']], [0, 2, 0, 1])
        self.assertEqual([r['CS0']['open'], r['CS0']['pieces'][1], r['CS0']['pieces'][2]['add'], r['CS0']['pieces'][3]], [[False, True, False, True], None, 1, None])


class FlyBy(Folder):
    def rows(self, chips, **options):
        self.write('demo.kicad_pcb', chain(chips, **options))
        self.write('demo.kicad_pro', {'net_settings': {'classes': [{'name': 'Default'}, {'name': 'ADDR', 'priority': 0}], 'netclass_patterns': [{'netclass': 'ADDR', 'pattern': '*'}]}})
        table = Table(self.path).update()['classes'][0]
        self.assertTrue(table['way'])
        return {r['net']: r for r in table['nets']}

    def test_a_chain_of_memories(self):
        for chips in (2, 3, 4, 9):
            last = chips - 1
            r = self.rows(chips, longer={('A0', 0): 4, ('CK_P', last): 2, ('CK_N', last): 1})
            self.assertEqual([p['add'] for p in r['A0']['pieces']], [0] * last + [2])
            self.assertEqual([p['add'] for p in r['CK_N']['pieces']], [4] + [0] * (last - 1) + [1])
            self.assertEqual([p['mm'] for p in r['CK_P']['pieces']], [20] + [15] * (last - 1) + [17])
            self.assertEqual([d['mm'] for d in r['CK_N']['difference']], [0] * last + [1])

    def test_vias_of_the_second_piece(self):
        """Bugfix 0.8.1, see docs/bugfix-via-length.md: 0.8.0 showed 10 and 12 mm here."""
        self.write('demo.kicad_pcb', both_sides(longer=2))
        self.write('demo.kicad_pro', {'net_settings': {'classes': [{'name': 'Default'}, {'name': 'ADDR', 'priority': 0}], 'netclass_patterns': [{'netclass': 'ADDR', 'pattern': '*'}]}})
        r = {x['net']: x['pieces'][1] for x in Table(self.path).update()['classes'][0]['nets']}
        self.assertEqual({n: p['mm'] for n, p in r.items()}, {'A0': 1 + VIA + 10 + VIA + 1, 'A1': 1 + VIA + 12 + VIA + 1})
        self.assertEqual({n: p['add'] for n, p in r.items()}, {'A0': 2, 'A1': 0})
        self.assertAlmostEqual(r['A1']['time'] - r['A0']['time'], -r['A0']['off'], delta=.11)  # in ps from pad to pad as well

    def test_a_missing_piece_in_the_middle(self):
        r = self.rows(4, longer={('A0', 3): 3}, cut=[('A1', 1)])
        self.assertEqual(r['A1']['open'], [False, True, False, False])
        self.assertEqual([p and (p['mm'], p['add']) for p in r['A1']['pieces']], [(20, 0), None, (15, 0), (15, 3)])


class Pairs(Folder):
    def test_names_as_in_kicad(self):
        self.assertEqual([partner(n) for n in ('CK_P', '/ram/DQS0_N', 'USB+', 'D-', 'HDMI_P1', 'TX_N_2', 'CA0', '')],
                         ['CK_N', '/ram/DQS0_P', 'USB-', 'D+', 'HDMI_N1', 'TX_P_2', None, None])

    def test_halves_stand_side_by_side(self):
        rows = [{'id': n} for n in ('CK_P', 'CA0', 'CA1', 'CK_N', 'TX_P')]
        self.assertEqual([r['id'] for r in side_by_side(rows)], ['CK_P', 'CK_N', 'CA0', 'CA1', 'TX_P'])

    def test_difference(self):
        def net(name, ps, static=False):
            return Net({'id': name}, {'pads': 2, 'islands': [0, 0], 'ends': [(ps / 6, ps, 'F.Cu')] if ps else [None], 'end_parts': ('U2',), 'missing': 0 if ps else 1}, {'F.Cu': 6}, static)
        group = [net('A_P', 90), net('A_N', 120), net('B_P', 90), net('B_N', None), net('C+', 60), net('C-', 57), net('D_P', 60, True), net('D_N', 90, True), net('E', 5)]
        compare_pairs(group)
        self.assertEqual({n.name: n.row['difference'][0] for n in group if 'difference' in n.row}, {
            **dict.fromkeys(('A_P', 'A_N'), {'mm': 5, 'ps': 30, 'good': False, 'shorter': 'P'}), **dict.fromkeys(('C+', 'C-'), {'mm': .5, 'ps': 3, 'good': True, 'shorter': '-'})})


class Packages(Folder):
    def test_where_the_delays_come_from(self):
        self.write('demo.kicad_pcb', board())  # D1 has 2 mm inside U1
        self.write('demo.kicad_pro', {'net_settings': {'classes': [{'name': 'Default'}, {'name': 'BUS', 'priority': 0}], 'netclass_patterns': [{'netclass': 'BUS', 'pattern': 'D?'}]}})
        chips = {c['name']: c['packages'] for c in Table(self.path).update()['classes']}
        self.assertEqual([(p['ref'], p['known'], p['pins'], p['by']) for p in chips['BUS']], [('U1', 1, 4, 'KiCad'), ('U2', 0, 4, '')])
        self.assertEqual(chips['Default'], [])

    def test_built_in(self):
        pad = {'die_ps': 0, 'die_mm': 0, 'num': 'A1', 'value': 'XC7A35T-2FGG484I'}
        self.assertEqual([timing.package_source(p) for p in (pad, dict(pad, die_ps=3), dict(pad, value='XC7A100T'), dict(pad, num='XX'))], ['XC7A35T-FGG484.csv', 'KiCad', None, None])

    def test_a_loaded_csv_wins_and_can_be_edited(self):
        with mock.patch.dict(os.environ, LENGTHMATCH_PACKAGES=os.path.join(self.dir, 'csv')):
            store = sheets.Sheets()
            self.assertEqual(store.of('XC7A35T-2FGG484I').ps['A1'], 128.17)
            store.save('XC7A35T-2FGG484I', 'Pin,Delay (ps)\nA1,5\n')
            self.assertEqual((store.of('XC7A35T-2FGG484I').ps, store.of('XC7A35T-1FGG484C').ps['A1'], store.of('')), ({'A1': 5}, 128.17, None))
            before = store.look()
            path = self.write('csv/XC7A35T-2FGG484I.csv', 'Pin;Delay (ps)\nA1;7,5\n')
            os.utime(path, (1, 1))
            self.write('csv/broken.csv', 'nothing in here')
            with mock.patch('sys.stderr'):
                self.assertNotEqual(store.look(), before)
            self.assertEqual(store.of('XC7A35T-2FGG484I').ps, {'A1': 7.5})
            os.remove(os.path.join(self.dir, 'csv/broken.csv'))
            store.save('A/B<C', 'Pin,Delay (ps)\nA1,5\n')
            self.assertEqual(store.of('A/B<C').name, 'A_B_C.csv')
            with self.assertRaises(ValueError):
                store.save('', 'x')

    def test_pins_without_a_board(self):
        table = delays.read('Bank,Site,Pin Number,Name,Min Delay (ps),Max Delay (ps)\n14,IOB_X0Y45,R21,D03,10,12\n14,IOB_X0Y44,U22,D04,20,22\n')
        self.assertEqual(delays.by_pin(table, delays.pin_column(table)), {'R21': 11, 'U22': 21})


class Targets(unittest.TestCase):
    """Nets of a byte lane, given in ps at 6 ps/mm."""

    def add(self, **nets):
        group = [Net({'id': n, 'net': n}, {'pads': 2, 'islands': [0, 0], 'ends': [ps and (ps / 6, ps, 'F.Cu')], 'end_parts': ('U2',), 'missing': 0 if ps else 1}, {'F.Cu': 6}) for n, ps in nets.items()]
        Table.set_targets(group)
        return {n.name: n.row.get('add') for n in group}

    def test_data_follow_the_strobe(self):
        self.assertEqual(self.add(DQ0=90, DQ1=132, DQ2=126, DQS_P=123, DQS_N=117), {'DQ0': 5, 'DQ1': -2, 'DQ2': -1, 'DQS_P': -.5, 'DQS_N': .5})

    def test_median_without_a_finished_strobe(self):
        self.assertEqual(self.add(DQ0=90, DQ1=132, DQ2=126, DQS_P=150, DQS_N=None), {'DQ0': 6, 'DQ1': -1, 'DQ2': 0, 'DQS_P': -4, 'DQS_N': None})

    def test_median_with_two_pairs(self):
        self.assertEqual(self.add(D0=90, D1=132, D2=126, A_P=150, A_N=150, B_P=60, B_N=60)['D0'], 6)

    def test_pairs_only(self):
        self.assertEqual(self.add(A_P=90, A_N=120, B_P=60, B_N=60), {'A_P': 5, 'A_N': 0, 'B_P': 0, 'B_N': 0})


class Timing(unittest.TestCase):
    board = {'copper': ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu'], 'layer_type': {'In1.Cu': 'power', 'B.Cu': 'power'},
             'diel': [(0, 0.12, 4.29), (1, 0.2, 4.36), (2, 0.11, 4.29)]}

    def test_inner_layer(self):
        self.assertAlmostEqual(timing.track_delay(self.board, 'In2.Cu', 0.12), 6.93, 2)
        same = {'copper': ['a', 'b', 'c'], 'layer_type': {}, 'diel': [(0, 0.1, 4), (1, 0.5, 4)]}
        self.assertAlmostEqual(timing.track_delay(same, 'b', 0.1), 2 / 0.299792458)

    def test_inner_layer_close_to_one_plane(self):
        # a 2D field solver gives 6.94 ps/mm. Weighted by thickness it would be 7.10
        uneven = {'copper': ['a', 'b', 'c'], 'layer_type': {}, 'diel': [(0, 0.55, 4.6), (1, 0.1088, 4.16)]}
        self.assertAlmostEqual(timing.track_delay(uneven, 'b', 0.1), 6.94, delta=0.01)

    def test_package_with_any_speed_grade(self):
        pad = {'die_ps': 0, 'die_mm': 0, 'num': 'A1'}
        for value, ps in (('XC7A35T-2FGG484I', 128.17), ('XC7A35T-1FGG484C', 128.17), ('MPFS025T-FCVG484E', 0), ('XC7A35T-2CSG324I', 0)):
            self.assertEqual(timing.package(dict(pad, value=value))[1], ps)

    def test_outer_layer_is_faster(self):
        # a 2D field solver gives 5.85 ps/mm with copper thickness and 10 um of solder mask
        self.assertAlmostEqual(timing.track_delay(self.board, 'F.Cu', 0.12), 5.87, 2)


class Impedance(unittest.TestCase):
    # width, gap -> ohms from JLCPCB's impedance calculator, December 2026
    MASK = (0.01, 3.3)
    SIX = {(.1509, None): 50, (.1201, None): 55, (.0986, None): 60, (.0787, None): 65, (.1466, .1): 80, (.1064, .1): 90, (.0765, .1): 100, (.1392, .12): 85, (.1151, .14): 95}
    TEN = {(.186, None): 50, (.183, .15): 85, (.161, .15): 90, (.121, .15): 100}
    SIX_INNER, TEN_INNER = {(.142, None): 50, (.1135, None): 55, (.0922, None): 60}, {(.121, None): 50, (.185, None): 40, (.164, .203): 80, (.103, .203): 100}

    def test_against_the_board_maker(self):
        for table, copper, below, above in ((self.SIX, .035, ((.0994, 4.1),), ()), (self.TEN, .035, ((.1194, 4.29),), ()),
                                            (self.SIX_INNER, .0152, ((.1088, 4.16),), ((.55, 4.6),)), (self.TEN_INNER, .0152, ((.1118, 4.29),), ((.2, 4.36),))):
            for (width, gap), ohms in table.items():
                found = impedance.impedance(width, copper, below, above, None if above else self.MASK, gap)[0]
                self.assertLess(abs(found / ohms - 1), 0.06, (width, gap, ohms, found))

    def test_known_answers(self):
        ohms, speed = impedance.impedance(.4, .0005, ((.2, 1),), ((.1995, 1),), None)
        self.assertAlmostEqual(speed, timing.PS_PER_MM, 6)
        self.assertLess(abs(ohms / (94.15 / (1 + .4413)) - 1), 0.02)  # Cohn's formula for a thin strip
        self.assertAlmostEqual(impedance.impedance(.1, .0152, ((.2, 4.5),), ((.2, 4.5),), None)[1], 4.5 ** .5 * timing.PS_PER_MM, 6)
        far = impedance.impedance(.1, .0152, ((.1, 4),), ((.1, 4),), None, 2)[0]  # two halves that do not feel each other
        self.assertLess(abs(far / 2 / impedance.impedance(.1, .0152, ((.1, 4),), ((.1, 4),), None)[0] - 1), 0.01)


class Setup(Folder):
    def look(self, text=None, classes=(), **settings):
        self.write('demo.kicad_pcb', text or board())
        self.write('demo.kicad_pro', {'net_settings': {'classes': [{'name': 'Default'}, {'name': 'BUS_50R', 'priority': 0, **settings}], 'netclass_patterns': [{'netclass': 'BUS_50R', 'pattern': 'D?'}]},
                                      'tuning_profiles': {'tuning_profiles_impedance_geometric': [{'profile_name': 'P', 'target_impedance': 75, 'layer_entries': [{'signal_layer': 'F.Cu', 'delay': 7000000}]}]}})
        table = Table(self.path)
        table.update()
        return overview.overview(table)

    def test_checklist(self):
        found = self.look()
        state = {what: state for what, state, *_ in found['checks']}
        self.assertEqual(state, {'Stackup': 'near', 'Impedance': 'bad', 'Signal speed': 'good', 'Package delays': 'good'})  # every epsilon is KiCad's own 4.5
        self.assertEqual([(r['width'], r['target'], r['state'], r['planes']) for r in found['tracks'] if r['layer'] == 0], [(.2, 50, 'bad', ['B.Cu'])])
        self.assertAlmostEqual(found['total'], 1.6)
        state = {what: state for what, state, *_ in self.look(board().replace('(stackup', '(nothing'))['checks']}
        self.assertEqual(state['Stackup'], 'bad')

    def test_tuning_profile_wins(self):
        found = self.look(tuning_profile='P')
        row = next(r for r in found['tracks'] if r['layer'] == 0)
        self.assertEqual((row['target'], row['target_from'], row['speed'], row['profile']), (75, 'tuning profile P', 7, 'P'))
        self.assertLess(row['stackup_speed'], 6.6)
        speed = next(c for c in found['checks'] if c[0] == 'Signal speed')
        self.assertEqual(speed[1], 'near')
        self.assertIn('The delay of vias is 0 in P', speed[2])

    def test_gap_of_a_pair(self):
        track = lambda *p, w=.1: {'pts': p, 'w': w}
        self.assertEqual([(round(g, 3), round(l, 3)) for g, l in overview.gaps([track((0, 0), (10, 0)), track((10, 0), (10, 9))], [track((12, .25), (2, .25)), track((0, 5), (10, 5))])], [(.15, 8)])
        self.assertEqual(overview.median([(.1, 1), (.2, 5), (.9, 1)]), .2)

    def test_csv_against_kicad(self):
        sheet = mock.Mock(ps={'1': 5, '2': 5, '3': 5, '9': 5})
        pads = {'1': {'die_ps': 5.01, 'die_mm': 0}, '2': {'die_ps': 6, 'die_mm': 0}, '3': {'die_ps': 0, 'die_mm': 0}}
        self.assertEqual(overview.compare(sheet, pads), {'1': 'same', '2': 'differs', '3': 'missing'})


class Settings(Folder):
    def test_patterns_and_priority(self):
        self.write('demo.kicad_pro', {'net_settings': {
            'classes': [{'name': 'Default'}, {'name': 'B', 'priority': 1}, {'name': 'A', 'priority': 0}],
            'netclass_patterns': [{'netclass': 'B', 'pattern': '*CK*'}, {'netclass': 'A', 'pattern': '/ram/CK_?'}],
            'netclass_assignments': {'VBUS': ['B']}}})
        p = project.Project(self.path)
        self.assertEqual([p.class_of(n)[0] for n in ('/ram/CK_P', '/ram/CKE', 'VBUS', 'LED')], ['A', 'B', 'B', 'Default'])

    def test_static_class(self):
        self.write('demo.kicad_pro', {'net_settings': {
            'classes': [{'name': 'Default'}, {'name': 'RAM_STATIC', 'priority': 0}, {'name': 'ADDR', 'priority': 1}],
            'netclass_patterns': [{'netclass': 'ADDR', 'pattern': '/ram/*'}, {'netclass': 'RAM_STATIC', 'pattern': '/ram/CKE'},
                                  {'netclass': 'RAM_STATIC', 'pattern': 'RESET'}]}})
        p = project.Project(self.path)
        self.assertEqual([p.class_of(n) for n in ('/ram/CA0', '/ram/CKE', 'RESET', 'CKE')],
                         [('ADDR', False), ('ADDR', True), ('RAM_STATIC', True), ('Default', False)])

    def test_colours_of_the_selected_theme(self):
        self.write('10.0/pcbnew.json', {'appearance': {'color_theme': 'mine'}})
        self.write('10.0/colors/mine.json', {'board': {'copper': {'f': 'rgb(1, 2, 3)', 'in1': 'rgba(4, 5, 6, 0.8)'}}})
        self.write('9.0/pcbnew.json', {})
        with mock.patch.dict(os.environ, KICAD_CONFIG_HOME=self.dir):
            self.assertEqual(project.layer_colours(['F.Cu', 'In1.Cu', 'B.Cu']), ['rgb(1, 2, 3)', 'rgb(4, 5, 6)', '#4d7fc4'])

    def test_board_that_is_open_in_kicad(self):
        old, new = self.write('old/old.kicad_pcb', board()), self.write('new/new.kicad_pcb', board())
        self.write('10.0/pcbnew.json', {'system': {'file_history': [old]}})
        with mock.patch.dict(os.environ, KICAD_CONFIG_HOME=self.dir):
            self.assertEqual(project.open_board(), old)
            self.write('new/~new.kicad_pcb.lck', '')
            self.assertEqual(project.open_board(), new)


class PackageTables(unittest.TestCase):
    chips = {'U1': {'A1', 'A2', 'B1', 'B2', 'C1'}, 'U2': {'A1', 'X9'}}

    def test_vivado(self):
        found = delays.find('#Top: x   Part: xc7a35tfgg484-2\n\nIO Bank,Pin Number,Site,Min Trace Delay (ps),Max Trace Delay (ps)\n0,A1,x,10.0,12.0\n0,B2,,20,21\n,C1,,,\n', self.chips)
        self.assertEqual(found, {'delays': {'A1': 11, 'B2': 20.5}, 'part': 'xc7a35tfgg484-2', 'chips': ['U1']})

    def test_other_separators_and_units(self):
        self.assertEqual(delays.find('Ball;Name;Flight time [ns]\nA1;DQ0;0,05\nA2;DQ1;0,06\n', self.chips)['delays'], {'A1': 50, 'A2': 60})
        self.assertEqual(delays.find('Name\tPackage delay\tPad\nA1\t5\tB1\nDQ1\t6\tB2\n', self.chips)['delays'], {'B1': 5, 'B2': 6})

    def test_says_what_is_wrong(self):
        for text, why in (('Pin,Name\nA1,x\n', 'No column'), ('Pin,Delay (ps)\nZ1,5\nZ2,5\n', 'any chip'), ('Pin,Delay (ps)\nA1,\n', 'No delays'),
                          ('Pin,Delay A (ps),Delay B (ps)\nA1,1,2\n', 'More than one'), ('', 'No column')):
            with self.assertRaisesRegex(ValueError, why):
                delays.find(text, self.chips)

    def test_open_board_and_its_file(self):
        file = '(kicad_pcb\n\t(version 1)\n\t(footprint "a (b)"\n\t\t(at 1 33.37)\n\t)\n)'
        live = '(kicad_pcb (version 1) (footprint "a (b)" (version 1) (generator "pcbnew") (at 1 33.369999)))'
        self.assertTrue(delays.same_board(file, live))
        for other in (live.replace('a (b)', 'a  (b)'), live.replace('(at 1 ', '(at 1.0001 '), live.replace('33.369999', '33.369999 90')):
            self.assertFalse(delays.same_board(file, other))

    def test_delays_in_the_text_of_a_board(self):
        pad = lambda n, more='': '\t\t(pad "%s" smd circle\n\t\t\t(at 0 0)\n\t\t\t(property pad_prop_bga)%s\n\t\t\t(uuid "%s")\n\t\t)' % (n, more, n)
        chip = lambda ref, *pads: '\n'.join(['\t(footprint "x"', '\t\t(uuid "f")', '\t\t(property "Reference" "%s"' % ref, '\t\t\t(at 0 0)', '\t\t)', *pads, '\t)'])
        text = '\n'.join(['(kicad_pcb', chip('U1', pad('A1')), chip('U2', pad('A1'), pad('B2', '\n\t\t\t(die_delay 9)'), pad('C3')), ')'])
        new, count = delays.with_delays(text, 'U2', {'A1': 87.9, 'B2': 100.0, 'Z9': 1})
        self.assertEqual((count, new), (2, '\n'.join(['(kicad_pcb', chip('U1', pad('A1')), chip('U2', pad('A1', '\n\t\t\t(die_delay 87.9)'), pad('B2', '\n\t\t\t(die_delay 100)'), pad('C3')), ')'])))
        self.assertEqual(delays.without_delays(new), delays.without_delays(text))
        with self.assertRaises(ValueError):
            delays.with_delays(text, 'U3', {})


class Writing(Folder):
    """Package delays go into the saved file, then KiCad loads it again. If it does not, the file is as before."""

    def write_delays(self, live, reload=lambda document: None):
        text = '(kicad_pcb\r\n\t(footprint "x"\r\n\t\t(property "Reference" "U1"\r\n\t\t)\r\n\t\t(pad "A1" smd circle\r\n\t\t\t(uuid "p")\r\n\t\t)\r\n\t)\r\n)\r\n'
        with open(self.path, 'wb') as f:
            f.write(text.encode())
        watch = Watch(None, None)
        watch.live = mock.Mock(text=lambda document: text.replace('\r\n', '\n').replace('circle', live), reload=reload), b'', self.path
        with mock.patch.object(Watch, 'chips', lambda self: ({}, {'U1': 'X'})), mock.patch.object(sheets.SHEETS, 'of', lambda part: mock.Mock(ps={'A1': 5})):
            try:
                answer = watch.write('U1')
            except Exception as e:
                answer = type(e)
        with open(self.path, 'rb') as f:
            now = f.read().decode()
        self.assertEqual(os.listdir(self.dir), ['demo.kicad_pcb'])
        return answer, now == text, now.replace('\t\t\t(die_delay 5)\r\n', '') == text

    def test_written(self):
        self.assertEqual(self.write_delays('circle'), (1, False, True))

    def test_select(self):
        self.write('demo.kicad_pcb', both_sides().replace('(segment', '(segment (uuid "t")'))
        watch, kicad = Watch(None, None), mock.Mock()
        self.assertEqual(watch.select(['A0']), 0)
        watch.table, watch.live = Table(self.path), (kicad, b'doc', self.path)
        count = watch.select(['A0'])
        self.assertGreater(count, 0)
        kicad.select.assert_called_once_with(b'doc', ['t'] * count)

    def test_not_saved(self):
        self.assertEqual(self.write_delays('rect')[:2], (ValueError, True))

    def test_kicad_does_not_load_it(self):
        self.assertEqual(self.write_delays('circle', mock.Mock(side_effect=kicad_api.Refused('no')))[:2], (kicad_api.Refused, True))


@unittest.skipIf(os.name == 'nt', 'uses a Unix socket')
class Api(Folder):
    """The client against a small stand-in for KiCad."""

    def setUp(self):
        super().setUp()
        self.busy = self.silent = False
        self.server = socket.socket(socket.AF_UNIX)
        self.address = os.path.join(self.dir, 'api.sock')
        self.server.bind(self.address)
        self.server.listen()
        self.addCleanup(self.server.close)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        c = self.server.accept()[0]
        self.addCleanup(c.close)
        f = c.makefile('rwb')
        self.assertEqual(f.read(8), kicad_api.HELLO)
        f.write(b'\0SP\0\0\x31\0\0')
        f.flush()
        document = field(1, 3) + field(4, 'demo.kicad_pcb') + field(5, field(1, 'demo') + field(2, self.dir))
        while True:
            head = f.read(9)
            if len(head) < 9:
                return
            request = f.read(int.from_bytes(head[1:], 'big'))
            if self.silent:
                continue
            command = re.search(rb'commands\.(\w+)', request)[1].decode()
            answers = {'GetOpenDocuments': field(1, document), 'GetItems': field(3, b'track'), 'SaveDocumentToString': field(2, 'x' * 300000)}
            status = 7 if self.busy and command == 'GetItems' else 1
            body = request[:4] + field(2, field(1, status)) + field(3, field(1, 'type') + field(2, answers[command]))
            f.write(b'\1' + len(body).to_bytes(8, 'big') + body)
            f.flush()

    def test_conversation(self):
        with mock.patch.dict(os.environ, KICAD_API_SOCKET='ipc://' + self.address):
            kicad, document, path = kicad_api.connect()
        self.addCleanup(kicad.close)
        self.assertEqual(path, self.path)
        self.assertEqual(kicad.fingerprint(document), kicad.fingerprint(document))
        self.assertEqual(len(kicad.text(document)), 300000)
        self.busy = True
        with self.assertRaises(kicad_api.Busy):
            kicad.fingerprint(document)

    def test_silent_kicad(self):
        """A KiCad that hangs takes the connection but never answers."""
        self.silent = True
        with mock.patch.dict(os.environ, KICAD_API_SOCKET='ipc://' + self.address), mock.patch.object(kicad_api, 'GREETING', 0.2):
            self.assertEqual(kicad_api.connect(), kicad_api.SILENT)

    def test_old_kicad_in_the_background(self):
        parents = {30: 20, 20: 10, 10: 1, 99: 1}  # plugin 30, launcher 20, KiCad 10, another KiCad 99
        with mock.patch.dict(os.environ, KICAD_API_SOCKET='x'):
            self.assertEqual(kicad_api.blame(10, parents, 30), kicad_api.SILENT)
            self.assertIn('process 99 ', kicad_api.blame(99, parents, 30))

    def test_message_coding(self):
        self.assertEqual(fields(field(1, 300) + field(2, 'abc') + field(2, b'')), {1: [300], 2: [b'abc', b'']})


if __name__ == '__main__':
    unittest.main()

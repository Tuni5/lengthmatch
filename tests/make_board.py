"""A tiny board with known answers: four data nets of known length, one of them open."""


def board(tail=''):
    out = ['(kicad_pcb', '\t(version 20241229)', '\t(generator "pcbnew")',
           '\t(layers\n\t\t(0 "F.Cu" signal)\n\t\t(2 "B.Cu" signal)\n\t)',
           '\t(setup\n\t\t(stackup\n\t\t\t(layer "F.Cu"\n\t\t\t\t(type "copper")\n\t\t\t\t(thickness 0.035)\n\t\t\t)\n'
           '\t\t\t(layer "dielectric 1"\n\t\t\t\t(type "core")\n\t\t\t\t(thickness 1.53)\n\t\t\t\t(epsilon_r 4.5)\n\t\t\t)\n'
           '\t\t\t(layer "B.Cu"\n\t\t\t\t(type "copper")\n\t\t\t\t(thickness 0.035)\n\t\t\t)\n\t\t)\n\t)']
    nets = ['D%d' % i for i in range(4)] + ['GND']
    out += ['\t(net 0 "")'] + ['\t(net %d "%s")' % (i + 1, n) for i, n in enumerate(nets)]
    for ref, x, die in (('U1', 0, ' (die_length 2)'), ('U2', 20, '')):
        pads = ''.join('\n\t\t(pad "%d" smd rect\n\t\t\t(at 0 %d)\n\t\t\t(size 0.6 0.4)\n\t\t\t(layers "F.Cu")\n\t\t\t(net %d "%s")%s\n\t\t)'
                       % (i + 1, 2 * i, i + 1, n, die if n == 'D1' else '') for i, n in enumerate(nets))
        out.append('\t(footprint "x"\n\t\t(layer "F.Cu")\n\t\t(at %d 0)\n\t\t(property "Reference" "%s"\n\t\t\t(at 0 0)\n\t\t)%s\n\t)' % (x, ref, pads))

    def track(a, b, net, layer='F.Cu'):
        out.append('\t(segment\n\t\t(start %g %g)\n\t\t(end %g %g)\n\t\t(width 0.2)\n\t\t(layer "%s")\n\t\t(net %d)\n\t)' % (*a, *b, layer, net))

    def via(p, net):
        out.append('\t(via\n\t\t(at %g %g)\n\t\t(size 0.6)\n\t\t(drill 0.3)\n\t\t(layers "F.Cu" "B.Cu")\n\t\t(net %d)\n\t)' % (*p, net))
    track((0, 0), (20, 0), 1)                                              # D0: straight, 20 mm
    track((0, 2), (20, 2), 2)                                              # D1: the same, plus 2 mm inside the package
    track((0, 4), (5, 4), 3), via((5, 4), 3), track((5, 4), (15, 4), 3, 'B.Cu'), via((15, 4), 3), track((15, 4), (20, 4), 3)  # D2: two vias
    track((0, 6), (10, 6), 4)                                              # D3: stops half way
    # GND: a pour that only reaches the pads by thermal spokes
    out.append('\t(zone\n\t\t(net 5)\n\t\t(net_name "GND")\n\t\t(layer "F.Cu")\n\t\t(filled_polygon\n\t\t\t(layer "F.Cu")\n\t\t\t(pts\n\t\t\t\t'
               + ' '.join('(xy %g %g)' % p for p in ((0.2, 7.9), (0.2, 8.1), (1, 8.1), (1, 9), (19, 9), (19, 8.1), (19.8, 8.1), (19.8, 7.9), (19, 7.9), (19, 7.5), (1, 7.5), (1, 7.9)))
               + '\n\t\t\t)\n\t\t)\n\t)')
    return '\n'.join(out) + tail + '\n)\n'


def chain(chips=4, nets=('A0', 'A1', 'CK_P', 'CK_N'), longer={}, cut=()):
    """A fly-by bus: U1, then memories 15 mm apart, then a resistor. longer: (net, piece) -> mm, cut: (net, piece) that is missing."""
    out = [board().split('\t(net 0')[0].rstrip(), '\t(net 0 "")'] + ['\t(net %d "%s")' % (i + 1, n) for i, n in enumerate(nets)]
    at = [0] + [20 + 15 * k for k in range(chips)] + [20 + 15 * chips]
    for ref, x in zip(['U1'] + ['U%d' % (chips + 1 - k) for k in range(chips)] + ['R1'], at):  # not numbered as the signal reaches them
        pads = ''.join('\n\t\t(pad "%d" smd rect\n\t\t\t(at 0 %d)\n\t\t\t(size 0.4 0.4)\n\t\t\t(layers "F.Cu")\n\t\t\t(net %d "%s")\n\t\t)' % (i + 1, 9 * i, i + 1, n) for i, n in enumerate(nets))
        pads += ''.join('\n\t\t(pad "X%d" smd rect\n\t\t\t(at -2 %d)\n\t\t\t(size 0.4 0.4)\n\t\t\t(layers "F.Cu")\n\t\t)' % (i, i) for i in range(20 if ref == 'U1' else 0))
        out.append('\t(footprint "x"\n\t\t(layer "F.Cu")\n\t\t(at %d 0)\n\t\t(property "Reference" "%s"\n\t\t\t(at 0 0)\n\t\t)%s\n\t)' % (x, ref, pads))
    for i, n in enumerate(nets):
        y = 9 * i
        for k, (a, b) in enumerate(zip(at, at[1:])):
            if (n, k) in cut:
                continue
            h = longer.get((n, k), 0) / 2
            way = [(a, y), (a + 3, y), (a + 3, y + h), (a + 6, y + h), (a + 6, y), (b, y)] if h else [(a, y), (b, y)]
            out += ['\t(segment\n\t\t(start %g %g)\n\t\t(end %g %g)\n\t\t(width 0.2)\n\t\t(layer "F.Cu")\n\t\t(net %d)\n\t)' % (*p, *q, i + 1) for p, q in zip(way, way[1:])]
    return '\n'.join(out) + '\n)\n'


def both_sides(longer=0):
    """Two nets that come in on B.Cu, go up to one side of a memory and on to the other. Each pad has its own via and 1 mm of
    track, 10 mm lie between the vias. A1 is longer by that many mm between the vias."""
    out = [board().split('\t(net 0')[0].rstrip(), '\t(net 0 "")', '\t(net 1 "A0")', '\t(net 2 "A1")']
    pad = '\n\t\t(pad "%s" smd rect\n\t\t\t(at %g %g)\n\t\t\t(size 0.4 0.4)\n\t\t\t(layers "F.Cu")%s\n\t\t)'
    net = '\n\t\t\t(net %d "A%d")'
    source = ''.join(pad % (i + 1, 0, 9 * i, net % (i + 1, i)) for i in (0, 1)) + ''.join(pad % ('X%d' % i, -2, i, '') for i in range(20))
    memory = ''.join(pad % ('%d%s' % (i, side), x, 9 * i, net % (i + 1, i)) for i in (0, 1) for side, x in (('L', 11), ('R', 21)))
    for ref, pads in (('U1', source), ('U2', memory)):
        out.append('\t(footprint "x"\n\t\t(layer "F.Cu")\n\t\t(at 0 0)\n\t\t(property "Reference" "%s"\n\t\t\t(at 0 0)\n\t\t)%s\n\t)' % (ref, pads))
    for i in (0, 1):
        y, h = 9 * i, longer / 2 if i else 0
        middle = [(10, y), (13, y), (13, y + h), (16, y + h), (16, y), (20, y)] if h else [(10, y), (20, y)]
        for layer, way in (('F.Cu', [(0, y), (1, y)]), ('B.Cu', [(1, y), (10, y)]), ('F.Cu', [(10, y), (11, y)]), ('B.Cu', middle), ('F.Cu', [(20, y), (21, y)])):
            out += ['\t(segment\n\t\t(start %g %g)\n\t\t(end %g %g)\n\t\t(width 0.2)\n\t\t(layer "%s")\n\t\t(net %d)\n\t)' % (*p, *q, layer, i + 1) for p, q in zip(way, way[1:])]
        out += ['\t(via\n\t\t(at %g %g)\n\t\t(size 0.6)\n\t\t(drill 0.3)\n\t\t(layers "F.Cu" "B.Cu")\n\t\t(net %d)\n\t)' % (x, y, i + 1) for x in (1, 10, 20)]
    return '\n'.join(out) + '\n)\n'

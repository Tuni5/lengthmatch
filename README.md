# lengthmatch

A live trace length table for KiCad 10. It shows which net of a bus is the longest, how much the others are missing, and what is not connected yet, while you route.

**Built by [Tony Frank](https://tonyfrank.com).** I design, bring up and measure FPGA and memory boards. Got one that doesn't behave? [Write to me](https://tonyfrank.com/#contact).

![Table of an LPDDR4 address bus next to the board](docs/screenshot.png)

Why it exists: I was routing the LPDDR4 of [PolarSoCket](https://github.com/Tuni5/polarsocket) and kept measuring the same nets over and over to see how much length was still missing.

## Install

1. In KiCad, turn on **Preferences > Plugins > Enable KiCad API**.
2. Download [lengthmatch-0.16.4.zip](https://github.com/Tuni5/lengthmatch/raw/main/download/lengthmatch-0.16.4.zip).
3. **Plugin and Content Manager > Install from File…**, choose the zip and apply.
4. Open a board and click the **Length Match** button in the toolbar.

The table opens in its own window. Close the window and the program ends.

No dependencies besides the Python that KiCad brings along. To run it without KiCad's button: `python -m lengthmatch [board.kicad_pcb]`.

## What it shows

- **Net classes from your project.** Nothing to set up: names, layers, colours and classes come from KiCad.
- **Connected:** whether all pads of the net are joined, or how many links are missing.
- **Length:** pad to pad through tracks, arcs and vias, counted the way KiCad does.
- **To add** and **Target:** how much length is missing on the layer the net mostly runs on. Green is within the tolerance, yellow within twice of it. The slider at the top sets the tolerance in ps for the whole board. It starts at 5 ps.
- **Nets with several destinations,** like the address bus of a dual-channel LPDDR4 or a fly-by chain of memories, are drawn as their way from the source to destination 1, 2, 3 and so on, numbered in the order the signal reaches them. The source is the part with the most pads. Each piece shows its target length and, in brackets, how much of it still has to be added. Both are from pad to pad, as KiCad's length tuner counts them. Each piece has its own *longest*, which the others follow: either lengthen them, or shorten that one. Both halves of a clock pair have to be equal, otherwise the shorter one is red. A missing piece is marked on its own, the rest of the net keeps its numbers. If the way from the source is missing, the pieces behind it are measured as if the missing track joined at the via next to the destination before.
- **Differential pairs** stand next to each other, with their difference in between: how far they are apart and which one is shorter. Two halves of the same length can still differ, because the ways inside the package do. Green is within 5 ps. Pairs are found by name as in KiCad, `_P` and `_N` or `+` and `-`.
- **Length does not matter:** for nets in a net class whose name ends in `STATIC`, for example `LPDDR4_STATIC` for reset, CKE and ODT_CA. A net can be in several classes, so it stays listed with its bus and keeps its widths.

Click a net in the table or on the board to highlight it, Ctrl + click highlights several. A label on the board says where such a net is too short or too long, and by how much. Its tracks and vias are selected in KiCad at the same time. A click on a layer at the top right turns its tracks grey or gives them their colour back. The wheel zooms, the right mouse button moves the board, as in KiCad. The line between table and board can be dragged. Lengths are shown in mm, mil or ps. The time in ps includes the way inside the package, the length does not, unless *Pad to die* is set as a length.

## Setup page

**Setup** at the top shows what the numbers are based on, and a checklist of whether it is entered in KiCad:

- **Stackup** and **planes** as they are in Board Setup. It warns about missing values, about εr 4.5 everywhere, which is what KiCad fills in, and if no layer is marked as a power plane.
- **Impedance** of the tracks on the board, from their width, the gap of a pair and the stackup. The target comes from the tuning profile in KiCad, or from the name of a net class, like `USB_90R`. Green is within 10 % of it, yellow within 15 %.
- **Signal speed** of each layer, and whether it comes from the stackup or from a tuning profile. It warns if a tuning profile has no delay for vias, because KiCad then leaves them out.
- **Package delays** of each chip, and whether the CSV and KiCad say the same.

![Setup page of a DDR3 board with the checklist, impedance and speed of the tracks, and the package delays](docs/setup.png)

## How it works

- **Live:** the plugin asks KiCad for the board over its IPC API, so unsaved changes count. While the router is active KiCad does not report changes, so the table follows a few seconds behind. Without the API it updates on every save.
- **Matching in time, not in length.** Each layer gets its speed from the board stackup: stripline from the dielectrics around it, where the nearer plane counts more, microstrip from track width and height. A KiCad tuning profile wins over that.
- **Target:** if a class has exactly one differential pair, like a byte lane with its strobe, the pair, because it times the others. The longer half if a class consists of pairs only, the median if there is no finished pair, and for nets with several destinations the longest net of each piece.
- **Inside the package:** *Pad to die* from KiCad if it is set on the pad, otherwise a CSV for the chip. Two come along in [lengthmatch/packages](lengthmatch/packages): the PolarFire SoC MPFS025T-FCVG484, from Microchip's package pin table, and the Artix-7 XC7A35T in FGG484, exported from Vivado. The file name says for which chips it is and is compared with the value of the footprint, with any speed grade. Other chips count as zero. Below the table stands for every chip whether its delays are known and where they come from.
- **Loading package delays:** drop a CSV on the window, for example the one from Vivado's `write_csv`. The tool finds the columns and the chip, and after a click keeps the file as it is in the folder `lengthmatch` in your user folder. It is used right away, and read again whenever it changes. To keep the files somewhere else, set `LENGTHMATCH_PACKAGES` to that folder.
- **Looking at a CSV:** click its name below the table. It opens as a sheet that you can sort and search, with the net on each pin and the value in KiCad next to it, and says whether both are the same.
- **Writing to KiCad:** a button above the sheet sets the delays on the pads (*Specify pad to die delay* in their properties), so that KiCad counts them as well. The board has to be saved. Only the lines with the delays go into its file, then KiCad loads it again, which empties the undo list. It does not use the API to change pads, because in KiCad 10.0.x they lose their BGA property on the way.
- Apart from that it only reads, and selects in KiCad what you click.

## Not live?

The line at the top says why. On Windows a KiCad that hangs after you closed it keeps the connection, and the next one gets none. The table then names the process to end in the Task Manager.

## Limits

- Writing package delays is new. It is tested in KiCad 10.0 on Windows with two boards, in the PCB editor started on its own.
- The two halves of a pair always have to be within 5 ps, whatever the slider says.
- Targets need net classes. Nets in `Default` only get a length.
- The impedance comes from a small field solver for a rectangular track over a solid plane. On 20 widths it was within 6 % of JLCPCB's calculator. Order by the calculator of your board maker.
- The outer layer speed leaves out copper thickness and solder mask. They nearly cancel, but expect up to 3 % error.
- Nets with up to 12 pads are rated piece by piece. Two destinations are checked on real boards, longer chains so far only on generated ones.

## Status

- Lengths checked against KiCad's own length rule on 87 nets of two boards: median difference below 0.01 mm, worst 0.18 mm.
- Times of two DDR3 byte lanes checked against KiCad's time domain tuning, package delays and vias included: within 0.07 ps.
- A bug that this comparison missed, how it was found and fixed: [docs/bugfix-via-length.md](docs/bugfix-via-length.md).
- Version 0.16.4. Runs live on Windows with KiCad 10. macOS and Linux are not tested yet.
- Tests: `python -m unittest discover -s tests`. Build the zip: `python tools/make_package.py`.

## License

[MIT](LICENSE)

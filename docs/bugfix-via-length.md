# Bug: the vias were missing in the second piece

Fixed in 0.8.1, commit [b86ad63](https://github.com/Tuni5/lengthmatch/commit/b86ad631d044603d7d65966aa4d9d9b3a7f2903b).

## What was wrong

My address lines go from the FPGA to one side of the RAM (pin 1) and on to the other side (pin 2). The table showed a length for the piece from pin 1 to pin 2 that was too short.

Claude had calculated it as a difference:

```
(FPGA to pin 2) - (FPGA to pin 1)
```

Both ways end with a via up to the RAM and a short track to the pin. So the via at pin 1 was subtracted from the via at pin 2 and both were gone. The real track from pin 1 to pin 2 goes down one via and up the other, so both count.

## How I found it

I measured `LPDDR4_CS0` from pin 1 to pin 2 with KiCad's length tuner and compared it with the table.

| LPDDR4_CS0, pin 1 to pin 2 | Length | Target |
| --- | --- | --- |
| KiCad length tuner | 9.76 mm | |
| lengthmatch 0.8.0 | 5.57 mm | 6.84 mm |
| lengthmatch 0.8.1 and later | 9.78 mm | 11.05 mm |

The earlier comparison with KiCad on 87 nets did not catch it, because it only covered whole nets and not single pieces.

## The fix

The piece is now measured on its own, from pad to pad with everything in between. It is marked with `BUGFIX 0.8.1` in `between()` in [table.py](../lengthmatch/table.py).

The missing length was right before and after the fix, 1.27 mm for CS0. It says how much later the signal arrives at pin 2 than at pin 1. That is a difference on purpose, and there the via at pin 1 does cancel out.

## How it was checked

- Against KiCad's length tuner, see above.
- With a second calculation that does not use the code of the table: it reads the tracks from the board file and adds them up. Lengths agree within 0.01 mm, missing lengths within 0.02 mm, for the nine address, chip select and clock nets.
- With a test on a small board whose lengths are known: `test_vias_of_the_second_piece` in [test_lengthmatch.py](../tests/test_lengthmatch.py). The piece is 15.2 mm long there, 0.8.0 showed 10 mm.

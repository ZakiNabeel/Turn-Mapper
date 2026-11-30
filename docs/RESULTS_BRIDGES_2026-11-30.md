# Results: measured bridge lengths between blocks, and C-block storey height (2026-11-30)

Site measurement by the team on 2026-11-30, laser, in **inches** (first sent as feet by mistake; corrected
the same day, and the run below replaces the one with the wrong unit), in straight stretches along the path:

| Bridge (floors, from the config) | Stretches | Total | In config |
|---|---|---|---|
| A ↔ B (GF, F1, F2) | 187 + 64 in | 251 in = 20.9 ft | `length_m: 6.38` |
| B ↔ C (F1, F2) | 147 + 190 + 157 + 177 + 170 in | 841 in = 70.1 ft | `length_m: 21.36` |

The ends are still the drawing-edge estimate (`LINK_ENDPOINT_ESTIMATED`); check them in Studio.

**C-block stairs:** about 25 steps of 6 in per storey, so the storey height is about 150 in = 3.8 m (a
dog-leg stair with one landing, from the team's photos). The contract has no floor-height field, so this is
recorded here and in the venue config for the positioning app (barometric floor change).

Re-run: `turn-mapper run samples/private/fast_blocks.pdf --venue configs/venues/fast_isb.yaml --out runs/mf8`
(all 14 floors, classical), compared with `runs/mf6` (2026-11-15, estimated lengths). Venue checks use
200 sampled cross-floor routes, seed 0.

| | mf6 (estimated) | mf8 (measured) |
|---|---|---|
| Floors valid | 14/14 | 14/14 |
| Floor pairs connected | 182/182 | 182/182 |
| Sampled cross-floor routes found | 200/200 | 200/200 |
| … step-free | 86/200 | 86/200 |
| A-F1 Conference Hall → C-F2 C209 | 271 m, 3.7 min | 299 m, 4.1 min |

Connectivity is unchanged; the bridge parts of routes between blocks now use measured lengths.

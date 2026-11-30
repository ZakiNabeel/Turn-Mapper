# Results: measured bridge lengths between blocks, and C-block storey height (2026-11-30)

Site measurement by the team on 2026-11-30, laser, in **inches** (first sent as feet by mistake; corrected
the same day, and the run below replaces the one with the wrong unit), in straight stretches along the path:

| Bridge (floors, from the config) | Stretches | Total | In config |
|---|---|---|---|
| A ↔ B (GF, F1, F2) | 187 + 64 in | 251 in = 20.9 ft | `length_m: 6.38` |
| B ↔ C (F1, F2) | 147 + 190 + 157 + 177 + 170 in | 841 in = 70.1 ft | `length_m: 21.36` |

The ends are still the drawing-edge estimate (`LINK_ENDPOINT_ESTIMATED`); check them in Studio.

**Storey heights from the stairs** (team, same day; each block's stair has about 25 steps per storey, a
dog-leg with one landing):

| Block | Steps × height | Storey height |
|---|---|---|
| A | 25 × 6.3 in = 157.5 in | 4.0 m |
| B | 25 × 6 in = 150 in | 3.8 m |
| C | 25 × 6 in = 150 in | 3.8 m |

The contract has no floor-height field, so these are recorded here and in the venue config for the
positioning app (barometric floor change: about 0.45 hPa per storey near the ground).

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

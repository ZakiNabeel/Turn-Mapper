# Results: measured bridge lengths between blocks (2026-11-30)

Site measurement by the team on 2026-11-30, laser, in feet, in straight stretches along the walking path:

| Bridge (floors, from the config) | Stretches | Total | In config |
|---|---|---|---|
| A ↔ B (GF, F1, F2) | 187 + 64 ft | 251 ft | `length_m: 76.5` |
| B ↔ C (F1, F2) | 147 + 190 + 157 + 177 + 170 ft | 841 ft | `length_m: 256.3` |

The ends are still the drawing-edge estimate (`LINK_ENDPOINT_ESTIMATED`); check them in Studio.

Re-run: `turn-mapper run samples/private/fast_blocks.pdf --venue configs/venues/fast_isb.yaml --out runs/mf7`
(all 14 floors, classical), compared with `runs/mf6` (2026-11-15, estimated lengths). Venue checks use
200 sampled cross-floor routes, seed 0.

| | mf6 (estimated) | mf7 (measured) |
|---|---|---|
| Floors valid | 14/14 | 14/14 |
| Floor pairs connected | 182/182 | 182/182 |
| Sampled cross-floor routes found | 200/200 | 200/200 |
| … step-free | 86/200 | 86/200 |
| A-F1 Conference Hall → C-F2 C209 | 271 m, 3.7 min | 604 m, 8.0 min |

Connectivity is unchanged; route lengths and times between blocks are now based on measurements.

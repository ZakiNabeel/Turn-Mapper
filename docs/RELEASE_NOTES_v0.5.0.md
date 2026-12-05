# TURN-Mapper v0.5.0 — FYP-1 final

All 14 FAST-NUCES floors (A, B, C blocks) corrected by hand in TURN Studio and delivered to the app.

**Results on the final maps (5 Dec 2026, recorded runs).** `turn-mapper validate`: PASSED, 0 errors on 14/14
floors. 386 rooms, 504 doors, 412 destinations, 36 floor links (19 stairs, 12 lifts, 5 bridges). 182/182 floor
pairs connected; 500/500 random destination routes found (459/459 across floors); 303/500 step-free.
75% of the final map elements (5,078 of 6,797) are the pipeline's automatic output kept unchanged; 1,719 were
drawn or corrected by hand; 3,427 more (room nodes, straight edges, repair joins) are generated automatically.

**New since v0.4.0**
- Map contract 0.1.4: navigation nodes inside rooms (ADR-021), entry node when a wall cuts a room off its door.
- Studio: Repair floor (letters read as walls, unjoined graph parts, place names, straight edges), Remove wall,
  click an issue to go to it, live "rooms need a door" list, atomic saves with per-floor locks, faster saves.
- Straight shortcut edges across open areas: routes 11.5% shorter, 30% fewer turns.
- Map delivery: `scripts/publish_maps.py` builds a versioned manifest + per-floor VenuePackages; maps served
  from a private Supabase bucket to approved team accounts (docs/MAP_HOSTING.md, TURN_SUPABASE_SETUP.md).
- CD: this release is built and published by GitHub Actions (`.github/workflows/release.yml`) on the tag push.

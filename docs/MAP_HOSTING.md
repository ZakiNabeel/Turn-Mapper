# Map hosting on Firebase (free Spark plan)

How TURN maps get from TURN-Mapper / TURN Studio to the app. Adapted from the app team's
`MAP_HOSTING_FIREBASE.md`: same manifest and per-floor files, but served by **Firebase Hosting**
instead of Cloud Storage, because a new project needs the paid Blaze plan for a Storage bucket
([Firebase FAQ, Sept 2024 changes](https://firebase.google.com/docs/storage/faqs-storage-changes-announced-sept-2024)).
Hosting is free on Spark (10 GB stored, 360 MB/day downloads; one full campus is about 10 MB).

```
Studio → Export (venue.json) → scripts/publish_maps.py → firebase_site/ → firebase deploy → https://turn-maps.web.app
                                                                                   │
TURN app (on open + every few hours) ── GET /maps/manifest.json ───────────────────┘
   └─ newer version? → GET the file → check sha256 → import → "Map updated"
```

## Project

- Firebase project **turn-maps** (project number 205423401056), Spark plan.
- Android app registered: package `com.turn.fieldtest` ("TURN Field Test"). Its `google-services.json`
  comes from Project settings → Your apps → TURN Field Test. The app only needs it if it uses other
  Firebase features (Crashlytics, FCM); **downloading maps needs no Firebase SDK**, just HTTPS.
- Base URL: `https://turn-maps.web.app/` (also `https://turn-maps.firebaseapp.com/`).

## What is served

```
maps/manifest.json                        no-cache; the app reads this first
maps/<building>/<floor>/v<N>.json         one floor, TURN VenuePackage v1 (same as the C-F4 package)
maps/<building>/<floor>/plan-v<N>.png     that floor's plan image
maps/<building>/package-v<N>.json         whole building (floors + stairs/lift connectors)
maps/campus/venue-v<N>.json               full TURN-Mapper venue.json (contract 0.1.4, all links)
```

Buildings are `a-block`, `b-block`, `c-block`; floors `a-gf`, `a-f1`, …, `c-b1`, `c-gf`, `c-f1`…`c-f5`.
Version files never change once published (cached as immutable); a new version is a new file.

`manifest.json` is the app team's schema 1 (`schema, updatedAt, buildings[{id, name, floors[{id, name,
level, version, path, sha256, sizeBytes, frameChanged, notes}]}]`) with extra fields the app may ignore:
`contentSha256` (content without the time stamp; decides whether a new version is needed), `image`,
`scaleMPerPx`, `publishedAt`, `buildings[].package`, and top-level `campus`. A `path` is relative to the
base URL: download `https://turn-maps.web.app/` + `path`.

## Publishing (mapping module owner, on the laptop)

Once: install Node.js LTS (nodejs.org), then `npx firebase-tools login` (signs in with your Google
account in the browser).

Each time maps change:

```powershell
# 1. TURN Studio → Export → venue.json  (written to studio_projects/FAST-campus/exports/<time>/venue.json)
python scripts/publish_maps.py studio_projects/FAST-campus/exports/<time>/venue.json --site firebase_site --notes "C-F5 doors fixed"
# 2. upload
cd firebase_site
npx firebase-tools deploy --only hosting --project turn-maps
```

The script prints which floors got a new version ("Unchanged, nothing to publish." if none) and sets
`frameChanged` when a floor's size in metres moved. `firebase_site/` keeps every published version: keep it
(gitignored, contains the private plans). `--only A C` publishes some buildings only.
Rollback: copy an older version file's content into a new version (publish it again), or
`npx firebase-tools hosting:rollback` to restore the previous deploy as a whole.

## App side (Shehryar)

- `GET https://turn-maps.web.app/maps/manifest.json` (no cache) on open and every few hours (WorkManager).
- For each floor with a higher `version` than installed: `GET` base URL + `path`, check `sha256`, import
  with the existing VenuePackage importer in one transaction; on any failure keep the current map.
- Never swap during navigation; apply at the next session; keep the previous version for rollback.
- `frameChanged: true` → flag that floor's Wi-Fi recordings and floor links for re-checking.
- No Storage SDK needed (plain HTTPS, e.g. OkHttp/Retrofit).

## Privacy

Hosting is public: anyone with the URL can download the maps and plan images, as with the original design's
`allow read: if true`. FAST's permission to publish its plans is still pending. If the maps must stay
private, use Firestore with sign-in rules instead (free on Spark; each floor file is under Firestore's
1 MiB document limit) — ask the mapping module owner.

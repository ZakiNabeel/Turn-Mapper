"""Build the Firebase Hosting site that serves TURN maps to the app (docs/MAP_HOSTING.md).

The app reads ``https://<project>.web.app/maps/manifest.json`` and downloads each floor's newer version.
This script turns a venue export (Studio → Export → venue.json, or a pipeline run) into that site:

    maps/manifest.json                          what the app reads first (schema 1, see MAP_HOSTING.md)
    maps/<building>/<floor>/v<N>.json           one floor, TURN VenuePackage v1 (positioning export)
    maps/<building>/<floor>/plan-v<N>.png       that floor's plan image (the map's frame, y down)
    maps/<building>/package-v<N>.json           the whole building, floors joined by stairs/lifts
    maps/campus/venue-v<N>.json                 the full TURN-Mapper venue.json (contract 0.1.4)

A floor gets a new version only when its content changed (the package's ``revision`` time stamp is not
counted). Old versions are never overwritten, so a rollback is publishing the old file again.
``frameChanged`` is set when a floor's size in metres moved by more than 1 cm.

    python scripts/publish_maps.py studio_projects/FAST-campus/exports/<stamp>/venue.json \
        --site firebase_site [--notes "C-F5 doors fixed"] [--only A C]
    cd firebase_site && npx firebase-tools deploy --only hosting --project turn-maps

The site folder holds every published version: keep it (it is gitignored; it contains private plans).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

FIREBASE_JSON = {
    "hosting": {
        "public": "public",
        "ignore": ["firebase.json", "**/.*"],
        "headers": [
            {"source": "/maps/**", "headers": [{"key": "Access-Control-Allow-Origin", "value": "*"}]},
            {
                "source": "/maps/manifest.json",
                "headers": [{"key": "Cache-Control", "value": "no-cache, max-age=0"}],
            },
            {
                "source": "/maps/**/@(v|plan-v|package-v|venue-v)*",
                "headers": [{"key": "Cache-Control", "value": "public, max-age=31536000, immutable"}],
            },
        ],
    }
}


HAND, AUTO = "hand-corrected in TURN Studio", "automatic, not yet hand-corrected"


def _canon(pkg: dict) -> bytes:
    """Package content without its time-stamped revision: equal bytes = same map."""
    p = dict(pkg)
    p.pop("revision", None)
    return json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _slug(s: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in s.lower()).strip("-")


def _put(site: Path, rel: str, data: bytes) -> None:
    p = site / "public" / rel
    if p.exists() and p.read_bytes() != data:
        raise SystemExit(f"refusing to overwrite published file {rel}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def _size(pkg: dict) -> tuple[float, float]:
    f = pkg["floors"][0]
    return float(f["widthMetres"]), float(f["heightMetres"])


def publish(
    venue_json: Path, site: Path, notes: str = "", only: list[str] | None = None, project: str = "turn-maps"
) -> dict:
    from turn_mapper.positioning_export import export as export_positioning

    venue = json.loads(venue_json.read_text(encoding="utf-8"))
    site.mkdir(parents=True, exist_ok=True)
    (site / "firebase.json").write_text(json.dumps(FIREBASE_JSON, indent=2), encoding="utf-8")
    if not (site / ".firebaserc").exists():
        rc = json.dumps({"projects": {"default": project}}, indent=2)
        (site / ".firebaserc").write_text(rc, encoding="utf-8")
    mpath = site / "public" / "maps" / "manifest.json"
    manifest = {"schema": 1, "buildings": []}
    changed_encoding = False
    if mpath.exists():  # older Windows runs wrote it in the local code page: read that too, rewrite as UTF-8
        raw = mpath.read_bytes()
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError:
            manifest = json.loads(raw.decode("cp1252"))
            changed_encoding = True
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    changed: list[str] = []
    bnames = {b["id"]: b.get("name") or f"{b['id']} Block" for b in venue.get("buildings", [])}

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "pos"
        export_positioning(str(venue_json), str(out), floors=None, reachable_only=True)
        images = venue_json.parent / "images"
        for entry in venue["floors"]:
            fid, bid = entry["id"], entry["building_id"]
            if only and bid not in only and fid not in only:
                continue
            fd = entry["floor"]
            b_id, f_id = f"{_slug(bid)}-block", _slug(fid)
            b = next((x for x in manifest["buildings"] if x["id"] == b_id), None)
            if b is None:
                manifest["buildings"].append(b := {"id": b_id, "name": bnames.get(bid, bid), "floors": []})
            pkg = json.loads((out / "floors" / fid / "venue.package.json").read_text(encoding="utf-8"))
            content = _sha(_canon(pkg))
            f = next((x for x in b["floors"] if x["id"] == f_id), None)
            if f is not None and f.get("contentSha256") == content:
                continue
            version = (f["version"] + 1) if f else 1
            pkg["revision"] = f"{f_id}-v{version}"
            data = json.dumps(pkg, ensure_ascii=False, indent=1).encode()
            path = f"maps/{b_id}/{f_id}/v{version}.json"
            _put(site, path, data)
            frame_changed = False
            if f is not None:
                old = json.loads((site / "public" / f["path"]).read_text(encoding="utf-8"))
                frame_changed = any(abs(a - c) > 0.01 for a, c in zip(_size(old), _size(pkg), strict=True))
            img_rel = None
            img = images / Path((fd.get("image") or {}).get("file") or f"{fid}.png").name
            if img.exists():
                img_rel = f"maps/{b_id}/{f_id}/plan-v{version}.png"
                _put(site, img_rel, img.read_bytes())
            hand = any(
                (n.get("provenance") or {}).get("source") in ("manual", "corrected")
                for n in fd["graph"]["nodes"]
            )
            new = {
                "id": f_id,
                "name": entry.get("name") or fid,
                "level": int(entry["level"]),
                "version": version,
                "path": path,
                "sha256": _sha(data),
                "sizeBytes": len(data),
                "frameChanged": frame_changed,
                "notes": notes or (HAND if hand else AUTO),
                "contentSha256": content,
                "image": img_rel,
                "scaleMPerPx": (fd.get("transform") or {}).get("scale_m_per_px"),
                "publishedAt": now,
            }
            if f is None:
                b["floors"].append(new)
            else:
                f.clear()
                f.update(new)
            b["floors"].sort(key=lambda x: x["level"])
            changed.append(f"{b_id}/{f_id} v{version}{' (frame changed)' if frame_changed else ''}")

        # whole buildings and the whole venue, versioned the same way
        for b in manifest["buildings"]:
            bid = b["id"].removesuffix("-block").upper()
            src = out / bid / "venue.package.json"
            if not src.exists() or (only and bid not in only):
                continue
            pkg = json.loads(src.read_text(encoding="utf-8"))
            content = _sha(_canon(pkg))
            prev = b.get("package") or {}
            if prev.get("contentSha256") != content:
                v = prev.get("version", 0) + 1
                pkg["revision"] = f"{b['id']}-v{v}"
                data = json.dumps(pkg, ensure_ascii=False, indent=1).encode()
                path = f"maps/{b['id']}/package-v{v}.json"
                _put(site, path, data)
                b["package"] = {"version": v, "path": path, "sha256": _sha(data), "sizeBytes": len(data)}
                b["package"]["contentSha256"] = content
                changed.append(f"{b['id']} building package v{v}")
        raw = venue_json.read_bytes()
        content = _sha(raw)
        prev = manifest.get("campus") or {}
        if prev.get("contentSha256") != content:
            v = prev.get("version", 0) + 1
            path = f"maps/campus/venue-v{v}.json"
            _put(site, path, raw)
            manifest["campus"] = {
                "version": v,
                "path": path,
                "sha256": content,
                "contentSha256": content,
                "sizeBytes": len(raw),
                "format": f"TURN-Mapper venue.json {venue.get('schema_version')}",
                "imagesPrefix": "maps/{building}/{floor}/plan-v{version}.png (see each floor's image)",
            }
            changed.append(f"campus venue.json v{v}")

    if changed or changed_encoding:
        if changed:
            manifest["updatedAt"] = now
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    index = site / "public" / "index.html"
    if not index.exists():
        index.write_text(
            "<!doctype html><meta charset=utf-8><title>TURN maps</title>"
            "<p>TURN map hosting. The app reads <a href=maps/manifest.json>maps/manifest.json</a>.</p>"
        )
    return {"changed": changed, "manifest": str(mpath)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "venue_json",
        type=Path,
        nargs="?",
        help="a venue.json export; default: the newest studio_projects/*/exports/*/venue.json",
    )
    ap.add_argument("--site", type=Path, default=Path("firebase_site"))
    ap.add_argument("--notes", default="")
    ap.add_argument("--only", nargs="*", help="building ids (A B C) or floor ids to publish")
    a = ap.parse_args()
    if a.venue_json is None:
        exports = Path("studio_projects").glob("*/exports/*/venue.json")
        found = sorted(exports, key=lambda q: q.stat().st_mtime)
        if not found:
            raise SystemExit("no export found: in TURN Studio click Export → venue.json first")
        a.venue_json = found[-1]
        print(f"using the newest export: {a.venue_json}")
    r = publish(a.venue_json, a.site, a.notes, a.only)
    print("\n".join(r["changed"]) or "Unchanged, nothing to publish.")
    print(f"manifest: {r['manifest']}")
    print(f"next: cd {a.site} && npx firebase-tools deploy --only hosting --project turn-maps")


if __name__ == "__main__":
    main()

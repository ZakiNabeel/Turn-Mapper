"""Load a whole venue into one TURN Studio project, ready for a person to correct.

Runs the pipeline on the venue (so every floor gets the venue's measured scales, room-label patterns and
OCR), then creates one Studio project with every floor at the same pixels, seeds each floor's map with the
pipeline result, and copies the venue's connections between buildings (expanded per level). Open it with
`turn-mapper studio` and correct floor by floor. Do not press "Run" on a seeded floor: Studio's own run
does not know the venue's measured scale and would replace it with an estimate.

    python scripts/studio_from_venue.py samples/private/fast_blocks.pdf --venue configs/venues/fast_isb.yaml \
        --name "FAST campus" [--studio studio_projects] [--run runs/studio_seed]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from turn_mapper.api import convert, load_package
from turn_mapper.config import load_venue_config
from turn_mapper.studio.project import Studio, write_json_atomic


def expand_connections(cfg, floors: list[dict]) -> list[dict]:
    """Venue-config connections with building ends ('A@right', levels [..]) -> one per floor pair."""
    by_bl = {(f["building"], f["level"]): f["id"] for f in floors}
    ids = {f["id"] for f in floors}
    out = []
    for c in cfg.multifloor.get("connections", []):
        a, b = c["from"], c["to"]
        fa, sa = a.split("@", 1) if "@" in a else (a.split(":", 1)[0], None)
        fb, sb = b.split("@", 1) if "@" in b else (b.split(":", 1)[0], None)
        extra = {k: c[k] for k in ("type", "length_m") if k in c}
        if fa in ids and fb in ids:  # already floor-level
            out.append({"from": a, "to": b, **extra})
            continue
        levels = c.get("levels") or sorted(
            {lv for (bd, lv) in by_bl if bd == fa} & {lv for (bd, lv) in by_bl if bd == fb}
        )
        for lv in levels:
            if (fa, lv) in by_bl and (fb, lv) in by_bl:
                ea = f"{by_bl[(fa, lv)]}@{sa}" if sa else a.replace(fa, by_bl[(fa, lv)], 1)
                eb = f"{by_bl[(fb, lv)]}@{sb}" if sb else b.replace(fb, by_bl[(fb, lv)], 1)
                out.append({"from": ea, "to": eb, **extra})
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan")
    ap.add_argument("--venue", required=True)
    ap.add_argument("--name", default="venue")
    ap.add_argument("--studio", default="studio_projects")
    ap.add_argument("--run", default="runs/studio_seed", help="where the pipeline run is written")
    ap.add_argument(
        "--reuse-run", action="store_true", help="use an existing run in --run instead of converting"
    )
    a = ap.parse_args()

    run = Path(a.run)
    if not (a.reuse_run and (run / "venue.json").exists()):
        print("== converting the venue (all floors)", flush=True)
        convert(a.plan, venue_config=a.venue, out_dir=str(run))
    pkg = load_package(str(run / "venue.json"))
    cfg = load_venue_config(a.venue, input_file=a.plan)

    st = Studio(a.studio)
    pid = st.create_project(a.name)["id"]
    plan = Path(a.plan)
    st.add_file(pid, plan.name, plan.read_bytes())
    d = st.project(pid)
    d["buildings"] = list(cfg.buildings)
    st._save(d)

    floors = []
    for spec in cfg.floors:
        fid = spec.id
        body = {
            "source": plan.name,
            "id": fid,
            "building": spec.building,
            "level": spec.level,
            "name": spec.name,
        }
        if spec.page is not None:
            body["page"] = spec.page
        if spec.image_index is not None:
            body["image_index"] = spec.image_index
        st.add_floor(pid, body)
        st.run(pid, fid)  # masks + record; its map is replaced below
        fdict = pkg["floors"][fid]
        fdict = json.loads(json.dumps(fdict))
        fdict.setdefault("image", {})["file"] = "floorplan.png"
        base_w, base_h = st.floor(pid, fid)["size"]
        img = fdict.get("image", {})
        if img.get("width_px") and (img["width_px"], img.get("height_px")) != (base_w, base_h):
            raise SystemExit(
                f"{fid}: run image {img['width_px']}x{img.get('height_px')} != Studio {base_w}x{base_h}"
            )
        rec = st.floor(pid, fid)
        rec["auto_warnings"] = []
        st._put_floor(pid, rec)
        write_json_atomic(st.fdir(pid, fid) / "auto.json", fdict)
        r = st.save_floor_json(pid, fid, fdict)["record"]["summary"]
        floors.append({"id": fid, "building": spec.building, "level": spec.level})
        print(
            f"{fid:6s} rooms={r['rooms']:3d} doors={r['doors']:3d} destinations={r['pois']:3d} "
            f"scale={r['scale_m_per_px']:.4f} ({r['scale_source']})",
            flush=True,
        )

    conns = expand_connections(cfg, floors)
    L = st.set_manual_links(pid, [], conns)
    print(f"connections: {len(conns)}; links: {len(L['links'])}")
    print(f"\nStudio project '{pid}' in {a.studio}. Start: turn-mapper studio --dir {a.studio}")


if __name__ == "__main__":
    main()

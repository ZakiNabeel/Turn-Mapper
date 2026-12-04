"""TURN Studio projects: files on disk, pipeline runs, hand corrections and exports.

A project is a folder::

    <studio dir>/<project id>/
        project.json                 floors, settings
        input/<uploaded files>
        floors/<floor id>/base.png   the plan as loaded (after crop/rotate)
                         erase.png   input-level erase mask (white = erase)
                         masks.png   label map 0 outside, 1 wall, 2 floor (auto, or hand-corrected)
                         auto.json   last automatic floor.json (metres)
                         floor.json  current floor.json, including manual edits
                         floor.json.bak               the version before the last save
                         floor.before-run-<time>.json a hand-edited map that a Run replaced

Everything the app imports comes from ``floor.json``, so manual edits always survive export. Coordinates
in ``floor.json`` are metres (``px * scale``, y down, origin at the image's top-left), as in the contract.

The server answers requests on several threads, so every JSON file is written whole (temp file + rename)
and the edits of one floor run one at a time (``Studio.lock``).
"""

from __future__ import annotations

import functools
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import cv2
import networkx as nx
import numpy as np

from .. import __version__
from ..api import process_floor
from ..config import PipelineParams, VenueConfig
from ..export import floor_to_dict, png_bytes, venue_dict, write_json_package, write_package
from ..ingest import dwg_to_dxf, inspect_file, load_floor
from ..ir import FloorSpec, Segmentation
from ..learned.classes import BG, DOOR, ROOM, STAIRS, WALKABLE, WALL
from ..link import LINK_TYPES, link_venue
from ..room_graph import add_room_graphs
from ..route import VenueGraph, venue_checks
from ..segment import estimate_levels
from ..validate import route_lengths, validate_floor
from .repair import add_straight_edges, clear_walls_inside_drawn_rooms, join_loose_parts, sync_place_names

OUTSIDE, M_WALL, M_FLOOR = 0, 1, 2
MASK_RGB = {OUTSIDE: (255, 255, 255), M_WALL: (40, 40, 40), M_FLOOR: (120, 190, 240)}
ACCEPT = {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".dxf", ".svg", ".dwg"}


def _slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", s.strip()).strip("-")
    return s or "project"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json_atomic(path: Path, obj, backup: bool = False) -> None:
    """Write JSON so that no reader ever sees half a file: a temp file next to it, then one rename.
    ``backup`` first copies the current version to ``<name>.bak``."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1))
    if backup and path.exists():
        try:
            shutil.copyfile(path, path.with_name(path.name + ".bak"))
        except OSError:
            pass
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: a reader has the file open for a moment
            time.sleep(0.05 * (i + 1))
    os.replace(tmp, path)


def read_json(path: Path):
    """Read a Studio JSON file. A file damaged by two overlapping in-place writes (Studio before atomic
    writes) holds one complete document followed by the tail of the other: the complete one is kept,
    and the damaged file is copied aside as ``<name>.damaged-<time>``."""
    path = Path(path)
    raw = path.read_text()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        if e.msg != "Extra data":
            raise
    obj, end = json.JSONDecoder().raw_decode(raw, len(raw) - len(raw.lstrip()))
    path.with_name(f"{path.name}.damaged-{datetime.now(UTC):%Y%m%dT%H%M%S}").write_text(raw)
    write_json_atomic(path, obj)
    print(f"TURN Studio: repaired {path} (kept the first {end} of {len(raw)} characters)", file=sys.stderr)
    return obj


# warnings of the automatic run about rooms and doors; on an edited floor ROOM_NEEDS_DOOR replaces them
STALE_ROOM_WARNINGS = {"ROOM_NO_DOOR", "ROOM_NOT_REACHABLE"}


def room_door_warnings(fd: dict, room_ids: list[str]) -> list[dict]:
    """One warning per room that has no door on the graph (so no inside nodes and no route to it)."""
    rooms = {r["id"]: r for r in fd.get("rooms", [])}
    out = []
    for rid in room_ids:
        r = rooms.get(rid, {})
        name = r.get("label") or r.get("name")
        what = f"'{name}'" if name else "room"
        msg = f"{what} has no door on the graph, so routes cannot reach it"
        out.append({"code": "ROOM_NEEDS_DOOR", "ref": rid, "message": msg})
    return out


def live_auto_warnings(auto: list[dict], fd: dict) -> list[dict]:
    """The automatic run's warnings that still apply: none about elements since deleted, and none about
    rooms without doors (``room_door_warnings`` checks that on every save)."""
    ids = {x["id"] for k in ("rooms", "doors", "pois", "walls") for x in fd.get(k, [])}
    ids |= {x["id"] for k in ("nodes", "edges") for x in fd["graph"][k]}
    keep = [w for w in auto if w.get("code") not in STALE_ROOM_WARNINGS]
    return [w for w in keep if not w.get("ref") or w["ref"] in ids]


def _floor_op(fn):
    """Edits of one floor run one at a time; a request for the same floor waits for the one before."""

    @functools.wraps(fn)
    def wrap(self, pid, fid, *a, **k):
        with self.lock(pid, fid):
            return fn(self, pid, fid, *a, **k)

    return wrap


def _read_png(path: Path, flags=cv2.IMREAD_COLOR) -> np.ndarray:
    a = cv2.imread(str(path), flags)
    if a is None:
        raise FileNotFoundError(path)
    return a


class Studio:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[tuple[str, str | None], threading.RLock] = {}
        self._locks_guard = threading.Lock()

    def lock(self, pid: str, fid: str | None = None) -> threading.RLock:
        """Per-floor lock (``fid``) or per-project lock (``project.json``). Order: floor, then project."""
        key = (_slug(pid), _slug(fid) if fid else None)
        with self._locks_guard:
            return self._locks.setdefault(key, threading.RLock())

    # ---------------- projects ----------------
    def list_projects(self) -> list[dict]:
        out = []
        for p in sorted(self.root.glob("*/project.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            d = read_json(p)
            out.append(
                {"id": d["id"], "name": d["name"], "floors": len(d["floors"]), "updated": d.get("updated")}
            )
        return out

    def create_project(self, name: str) -> dict:
        with self.lock(""):
            pid = _slug(name)
            base, i = pid, 2
            while (self.root / pid).exists():
                pid, i = f"{base}-{i}", i + 1
            (self.root / pid / "input").mkdir(parents=True)
        d = {
            "id": pid,
            "name": name.strip() or pid,
            "venue_id": pid.lower(),
            "created": _now(),
            "updated": _now(),
            "files": [],
            "buildings": [],
            "floors": [],
        }
        self._save(d)
        return d

    def project(self, pid: str) -> dict:
        p = self.root / _slug(pid) / "project.json"
        if not p.exists():
            raise KeyError(f"no project {pid}")
        return read_json(p)

    def _save(self, d: dict) -> None:
        d["updated"] = _now()
        write_json_atomic(self.root / d["id"] / "project.json", d)

    def pdir(self, pid: str) -> Path:
        return self.root / _slug(pid)

    def fdir(self, pid: str, fid: str) -> Path:
        p = self.pdir(pid) / "floors" / _slug(fid)
        p.mkdir(parents=True, exist_ok=True)
        return p

    # ---------------- files ----------------
    def add_file(self, pid: str, filename: str, data: bytes) -> dict:
        name = Path(filename).name
        if Path(name).suffix.lower() not in ACCEPT:
            raise ValueError(f"unsupported file type {Path(name).suffix}; use PDF, image, DXF or SVG")
        dest = self.pdir(pid) / "input" / name
        dest.write_bytes(data)
        if dest.suffix.lower() == ".dwg":  # needs ODA converter or dwg2dxf
            dest = dwg_to_dxf(dest, dest.parent)
            name = dest.name
        info = inspect_file(str(dest))
        with self.lock(pid):
            d = self.project(pid)
            d["files"] = [f for f in d["files"] if f["name"] != name] + [{"name": name, "kind": info["kind"]}]
            self._save(d)
        return info

    def inspect(self, pid: str, name: str) -> dict:
        return inspect_file(str(self.pdir(pid) / "input" / Path(name).name))

    def thumbnail(
        self, pid: str, name: str, page: int = 1, image_index: int | None = None, w: int = 360
    ) -> bytes:
        path = self.pdir(pid) / "input" / Path(name).name
        spec = FloorSpec(
            id="thumb",
            building="B",
            level=0,
            name="",
            source_file=str(path),
            page=page,
            image_index=image_index,
        )
        suffix = path.suffix.lower()
        if suffix == ".pdf" and image_index is None:
            import pymupdf

            pg = pymupdf.open(path)[page - 1]
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(w / pg.rect.width, w / pg.rect.width), alpha=False)
            rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
        else:
            if suffix == ".dxf":
                spec = replace(spec, options={"target_px": 900})
            rgb = load_floor(spec).rgb
        f = w / rgb.shape[1]
        small = cv2.resize(rgb, (w, max(1, int(rgb.shape[0] * f))), interpolation=cv2.INTER_AREA)
        return png_bytes(small)

    # ---------------- floors ----------------
    def floor(self, pid: str, fid: str) -> dict:
        d = self.project(pid)
        for f in d["floors"]:
            if f["id"] == fid:
                return f
        raise KeyError(f"no floor {fid}")

    def _put_floor(self, pid: str, rec: dict) -> dict:
        with self.lock(pid):
            d = self.project(pid)
            d["floors"] = [f for f in d["floors"] if f["id"] != rec["id"]] + [rec]
            d["floors"].sort(key=lambda f: (f["building"], f["level"], f["id"]))
            if rec["building"] not in {b["id"] for b in d["buildings"]}:
                d["buildings"].append({"id": rec["building"], "name": f"{rec['building']} Block"})
            self._save(d)
        return rec

    def add_floor(self, pid: str, body: dict) -> dict:
        with self.lock(pid):
            d = self.project(pid)
            src = Path(body["source"]).name
            if src not in {f["name"] for f in d["files"]}:
                raise ValueError(f"upload {src} first")
            fid = _slug(body.get("id") or f"F{len(d['floors']) + 1}")
            if any(f["id"] == fid for f in d["floors"]):
                raise ValueError(f"floor id {fid} already exists")
            self._put_floor(pid, self._new_floor_record(fid, src, body))
        self.prepare(pid, fid)
        return self.floor(pid, fid)

    @staticmethod
    def _new_floor_record(fid: str, src: str, body: dict) -> dict:
        return {
            "id": fid,
            "building": _slug(body.get("building") or "B1"),
            "level": int(body.get("level", 0)),
            "name": body.get("name") or fid,
            "source": src,
            "page": body.get("page"),
            "image_index": body.get("image_index"),
            "options": body.get("options") or {},
            "crop": None,
            "rotate": 0,
            "segmenter": "classical",
            "scale_evidence": [],
            "status": "new",
            "source_meta": {},
            "stats": {},
        }

    @_floor_op
    def update_floor_meta(self, pid: str, fid: str, body: dict) -> dict:
        rec = self.floor(pid, fid)
        for k in ("name", "level", "building", "segmenter"):
            if k in body:
                rec[k] = int(body[k]) if k == "level" else body[k]
        return self._put_floor(pid, rec)

    @_floor_op
    def delete_floor(self, pid: str, fid: str) -> None:
        with self.lock(pid):
            d = self.project(pid)
            d["floors"] = [f for f in d["floors"] if f["id"] != fid]
            self._save(d)

    @_floor_op
    def prepare(
        self,
        pid: str,
        fid: str,
        crop: list[int] | None = None,
        rotate: int | None = None,
        options: dict | None = None,
    ) -> dict:
        """(Re)load the source file into ``base.png``; crop is in the *loaded, rotated* image's pixels."""
        rec = self.floor(pid, fid)
        if options is not None:
            rec["options"] = options
        if rotate is not None:
            rec["rotate"] = int(rotate) % 360
        rec["crop"] = crop if crop is None or len(crop) == 4 else None
        spec = FloorSpec(
            id=fid,
            building=rec["building"],
            level=rec["level"],
            name=rec["name"],
            source_file=str(self.pdir(pid) / "input" / rec["source"]),
            page=rec["page"],
            image_index=rec["image_index"],
            options=rec["options"],
        )
        img = load_floor(spec)
        rgb = img.rgb
        k = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        if k[rec["rotate"]] is not None:
            rgb = cv2.rotate(rgb, k[rec["rotate"]])
        if rec["crop"]:
            x0, y0, x1, y1 = (int(v) for v in rec["crop"])
            x0, x1 = sorted((max(0, x0), min(rgb.shape[1], x1)))
            y0, y1 = sorted((max(0, y0), min(rgb.shape[0], y1)))
            if x1 - x0 > 20 and y1 - y0 > 20:
                rgb = rgb[y0:y1, x0:x1]
        fd = self.fdir(pid, fid)
        cv2.imwrite(str(fd / "base.png"), cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2BGR))
        for stale in ("erase.png", "masks.png"):
            (fd / stale).unlink(missing_ok=True)
        from ..api import public_meta

        rec["source_meta"] = public_meta(img.source_meta)
        rec["size"] = [int(rgb.shape[1]), int(rgb.shape[0])]
        rec["status"] = "new"
        # the old scale points were in the old pixels
        rec["scale_evidence"] = []
        return self._put_floor(pid, rec)

    def plan_rgb(self, pid: str, fid: str) -> np.ndarray:
        fd = self.fdir(pid, fid)
        bgr = _read_png(fd / "base.png")
        er = fd / "erase.png"
        if er.exists():
            m = _read_png(er, cv2.IMREAD_GRAYSCALE) > 127
            if m.shape == bgr.shape[:2]:
                bgr[m] = 255
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

    @_floor_op
    def save_erase(self, pid: str, fid: str, png: bytes) -> None:
        m = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
        if m.ndim == 3:  # RGBA from a canvas: painted where alpha > 0
            m = m[:, :, 3] if m.shape[2] == 4 else cv2.cvtColor(m, cv2.COLOR_BGR2GRAY)
        cv2.imwrite(str(self.fdir(pid, fid) / "erase.png"), ((m > 127) * 255).astype(np.uint8))

    # ---------------- running the pipeline ----------------
    def _spec_cfg(self, pid: str, fid: str) -> tuple[FloorSpec, VenueConfig, Path]:
        d = self.project(pid)
        rec = self.floor(pid, fid)
        fd = self.fdir(pid, fid)
        plan = fd / "_plan.png"
        cv2.imwrite(str(plan), cv2.cvtColor(self.plan_rgb(pid, fid), cv2.COLOR_RGB2BGR))
        ev = list(rec["scale_evidence"])
        cad = rec.get("source_meta", {}).get("cad_m_per_px")
        if cad and not any(e.get("method") == "cad_units" for e in ev):
            ev.insert(0, {"method": "cad_units", "m_per_px": cad, "units": rec["source_meta"].get("units")})
        spec = FloorSpec(
            id=fid,
            building=rec["building"],
            level=rec["level"],
            name=rec["name"],
            source_file=str(plan),
            scale_evidence=ev,
        )
        cfg = VenueConfig(
            id=d["venue_id"],
            name=d["name"],
            buildings=d["buildings"],
            floors=[spec],
            params=PipelineParams(**d.get("params", {})),
        )
        return spec, cfg, fd

    @_floor_op
    def run(self, pid: str, fid: str, segmenter: str | None = None, from_masks: bool = False) -> dict:
        rec = self.floor(pid, fid)
        if segmenter:
            rec["segmenter"] = segmenter
        spec, cfg, fd = self._spec_cfg(pid, fid)
        override = None
        if from_masks:
            m = _read_png(fd / "masks.png", cv2.IMREAD_GRAYSCALE)
            gray = cv2.cvtColor(self.plan_rgb(pid, fid), cv2.COLOR_RGB2GRAY)
            if m.shape != gray.shape:
                raise ValueError("mask size does not match the plan; run the floor again")
            override = Segmentation(
                wall=m == M_WALL,
                floor=m == M_FLOOR,
                background=m == OUTSIDE,
                levels=estimate_levels(gray),
                method="corrected",
            )
        prev = self.floor_json(pid, fid)
        if prev is not None and rec.get("status") == "edited":  # a Run replaces hand edits: keep a copy
            write_json_atomic(fd / f"floor.before-run-{datetime.now(UTC):%Y%m%dT%H%M%S}.json", prev)
        t0 = time.perf_counter()
        fr = process_floor(spec, cfg, rec["segmenter"], seg_override=override)
        fdict = floor_to_dict(fr)
        fdict["image"]["file"] = "floorplan.png"
        fdict = keep_trusted_scale(fdict, prev)
        source = "corrected" if from_masks else "auto"
        if from_masks:
            for key in ("walkable",):
                fdict[key]["provenance"]["source"] = source
            for coll in ("walls", "doors", "rooms"):
                for x in fdict[coll]:
                    x["provenance"]["source"] = source
        lab = np.zeros(fr.seg.wall.shape, np.uint8)
        lab[fr.seg.floor] = M_FLOOR
        lab[fr.seg.wall] = M_WALL
        if not from_masks:
            cv2.imwrite(str(fd / "masks.png"), lab)
        write_json_atomic(fd / "auto.json", fdict)
        rec["status"] = "corrected" if from_masks else "auto"
        rec["stats"] = {
            "seconds": round(time.perf_counter() - t0, 2),
            "timings": {k: round(v, 2) for k, v in fr.timings.items() if not k.startswith("_")},
        }
        rec["auto_warnings"] = [w.to_dict() for w in fr.warnings]
        if fdict["transform"]["scale_source"] != fr.scale_source:  # kept the venue's scale
            rec["auto_warnings"] = [w for w in rec["auto_warnings"] if not w["code"].startswith("SCALE_")]
        self._put_floor(pid, rec)
        return self.save_floor_json(pid, fid, fdict)

    # ---------------- edits ----------------
    def floor_json(self, pid: str, fid: str) -> dict | None:
        p = self.fdir(pid, fid) / "floor.json"
        return read_json(p) if p.exists() else None

    @_floor_op
    def open_floor(self, pid: str, fid: str) -> dict:
        """Record and map for the editor. A floor that failed validation is re-checked with the current
        checker (its rules may have been fixed since it was saved), under the floor's lock."""
        rec = self.floor(pid, fid)
        fd = self.floor_json(pid, fid)
        if fd and not fd.get("validation", {}).get("passed", True):
            return self.save_floor_json(pid, fid, fd)
        return {"record": rec, "floor": fd}

    @_floor_op
    def save_masks(self, pid: str, fid: str, png: bytes) -> None:
        """Label map from the editor, as an RGB(A) image in ``MASK_RGB`` colours (nearest colour wins)."""
        a = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        rgb = cv2.cvtColor(a, cv2.COLOR_BGR2RGB).astype(np.int32)
        cols = np.array([MASK_RGB[k] for k in (OUTSIDE, M_WALL, M_FLOOR)], np.int32)
        d = ((rgb[:, :, None, :] - cols[None, None]) ** 2).sum(-1)
        cv2.imwrite(str(self.fdir(pid, fid) / "masks.png"), d.argmin(-1).astype(np.uint8))

    def mask_rgb(self, pid: str, fid: str) -> np.ndarray:
        m = _read_png(self.fdir(pid, fid) / "masks.png", cv2.IMREAD_GRAYSCALE)
        pal = np.array([MASK_RGB[k] for k in (OUTSIDE, M_WALL, M_FLOOR)] + [(255, 0, 255)] * 253, np.uint8)
        return pal[m]

    @_floor_op
    def save_floor_json(self, pid: str, fid: str, fdict: dict) -> dict:
        """Tidy an edited floor (drop dangling references, recompute edge lengths), validate and save."""
        edited = bool(fdict.pop("_edited", False))
        fdict = tidy_floor(fdict)
        relink_hand_drawn_doors(fdict)
        ensure_room_places(fdict)
        # room nodes are derived from the rooms and doors: rebuilt on every save (ADR-021)
        room_stats = add_room_graphs(fdict)
        errs, warns = validate_floor(fdict)
        rec = self.floor(pid, fid)
        routes = route_lengths(fdict, pairs=30)
        ok_routes = sum(1 for r in routes if r[2] is not None)
        g = nx.Graph([(e["from"], e["to"]) for e in fdict["graph"]["edges"]])
        g.add_nodes_from(n["id"] for n in fdict["graph"]["nodes"])
        fdict["validation"] = {
            "passed": not errs,
            "forced": False,
            "errors": [e.to_dict() for e in errs],
            "warnings": [w.to_dict() for w in warns]
            + room_door_warnings(fdict, room_stats["rooms_without_door_ids"])
            + live_auto_warnings(rec.get("auto_warnings", []), fdict),
        }
        write_json_atomic(self.fdir(pid, fid) / "floor.json", fdict, backup=True)
        rec["summary"] = {
            "passed": not errs,
            "rooms": len(fdict["rooms"]),
            "doors": len(fdict["doors"]),
            "nodes": len(fdict["graph"]["nodes"]),
            "edges": len(fdict["graph"]["edges"]),
            "pois": len(fdict["pois"]),
            "components": nx.number_connected_components(g) if len(g) else 0,
            "room_nodes": room_stats["nodes"],
            "rooms_with_nodes": room_stats["rooms"],
            "rooms_without_door_node": room_stats["rooms_without_door_node"],
            "routes_ok": ok_routes,
            "routes_tried": len(routes),
            "scale_m_per_px": fdict["transform"]["scale_m_per_px"],
            "scale_source": fdict["transform"]["scale_source"],
        }
        if rec["status"] in ("auto", "corrected") and edited:
            rec["status"] = "edited"
        self._put_floor(pid, rec)
        return {"floor": fdict, "record": rec}

    @_floor_op
    def set_scale(self, pid: str, fid: str, pairs: list[dict]) -> dict:
        """Operator two-point measurements in plan pixels. The first pair fits the scale, the others are
        held-out checks. Rescales the current floor.json in place (manual edits are kept)."""
        from ..scale import scale_from_evidence

        rec = self.floor(pid, fid)
        ev = [
            {
                "p1_px": [float(v) for v in p["p1_px"]],
                "p2_px": [float(v) for v in p["p2_px"]],
                "distance_m": float(p["distance_m"]),
                "used_for_fit": i == 0,
            }
            for i, p in enumerate(pairs)
        ]
        s_new, ev_out = scale_from_evidence(ev)
        rec["scale_evidence"] = ev
        self._put_floor(pid, rec)
        fdict = self.floor_json(pid, fid)
        if fdict is None:
            return {"scale_m_per_px": s_new, "evidence": ev_out}
        s_old = fdict["transform"]["scale_m_per_px"]
        fdict = rescale_floor(fdict, s_new / s_old)
        fdict["transform"].update(
            {
                "px_to_m": [[s_new, 0.0, 0.0], [0.0, s_new, 0.0]],
                "scale_m_per_px": s_new,
                "scale_source": "operator_two_point",
                "scale_evidence": ev_out,
            }
        )
        fdict["validation"]["warnings"] = [
            w for w in fdict["validation"]["warnings"] if not w["code"].startswith("SCALE_")
        ]
        rec["auto_warnings"] = [w for w in rec.get("auto_warnings", []) if not w["code"].startswith("SCALE_")]
        self._put_floor(pid, rec)
        return self.save_floor_json(pid, fid, fdict)

    @_floor_op
    def add_room(
        self, pid: str, fid: str, polygon: list[list[float]], label: str | None, category: str | None = None
    ) -> dict:
        """A room drawn by hand (metres): its area leaves the corridor, rooms it mostly covers are replaced,
        and it gets its inside nodes and a place once a door joins it to the corridor."""
        fdict = self.floor_json(pid, fid)
        if fdict is None:
            raise KeyError(f"floor {fid} has no map yet; run it first")
        return self.save_floor_json(pid, fid, room_add(fdict, polygon, label, category))

    @_floor_op
    def edit_walkable(self, pid: str, fid: str, polygon: list[list[float]], op: str) -> dict:
        """``op="remove"``: cut a polygon (metres) out of the walkable area (voids, shafts, blocked areas);
        graph nodes inside it and their edges go too. ``op="add"``: add walkable area."""
        fdict = self.floor_json(pid, fid)
        if fdict is None:
            raise ValueError("run the floor first")
        return self.save_floor_json(pid, fid, walkable_edit(fdict, polygon, op))

    @_floor_op
    def remove_wall(self, pid: str, fid: str, a: list[float], b: list[float]) -> dict:
        """Remove the stretch of wall between two points (metres) and make it walkable (``wall_remove``)."""
        fdict = self.floor_json(pid, fid)
        if fdict is None:
            raise ValueError("run the floor first")
        fdict = wall_remove(fdict, a, b)
        removed = fdict.pop("_wall_removed_m")
        return {**self.save_floor_json(pid, fid, fdict), "removed_m": removed}

    @_floor_op
    def repair(self, pid: str, fid: str) -> dict:
        """Check tab's Repair floor: remove letters read as walls inside drawn rooms, join graph parts
        that routes cannot reach, drop stray single nodes, give places the names of their renamed rooms
        (``studio.repair``); then save as usual."""
        fdict = self.floor_json(pid, fid)
        if fdict is None:
            raise ValueError("run the floor first")
        fdict = tidy_floor(fdict)
        relink_hand_drawn_doors(fdict)
        cw = clear_walls_inside_drawn_rooms(fdict)
        jl = join_loose_parts(fdict)
        names = sync_place_names(fdict)
        st = add_straight_edges(fdict)
        fdict["_edited"] = bool(cw["walls"] or jl["joined"] or jl["removed"] or names or st["added"])
        out = self.save_floor_json(pid, fid, fdict)
        rep = {
            "walls_removed": cw["walls"],
            "wall_m": cw["metres"],
            "joined": len(jl["joined"]),
            "nodes_removed": len(jl["removed"]),
            "parts_left": len(jl["left"]),
            "places_renamed": len(names),
            "straight_edges": st["added"],
        }
        return {**out, "repair": rep}

    @_floor_op
    def revert(self, pid: str, fid: str) -> dict:
        auto = self.fdir(pid, fid) / "auto.json"
        return self.save_floor_json(pid, fid, read_json(auto))

    # ---------------- exports ----------------
    def _ready_floors(self, pid: str, include_failed: bool = False) -> list[tuple[dict, dict]]:
        out = []
        for rec in self.project(pid)["floors"]:
            fdict = self.floor_json(pid, rec["id"])
            if fdict and (fdict["validation"]["passed"] or include_failed):
                out.append((rec, fdict))
        return out

    def links(self, pid: str) -> dict:
        """Cross-floor links: manual ones plus auto proposals, with candidate transition nodes per floor."""
        d = self.project(pid)
        floors = self._ready_floors(pid, include_failed=True)
        meta = [({**r, "building_id": r["building"]}, f) for r, f in floors]
        lv = link_venue(
            meta,
            d.get("manual_links", []),
            connections=d.get("connections", []),
            correct_scales=d.get("correct_scales", True),
        )
        links, warns = lv["transitions"], lv["warnings"]
        nodes = {
            r["id"]: [
                {"id": n["id"], "type": n["transition"]} for n in f["graph"]["nodes"] if n.get("transition")
            ]
            for r, f in floors
        }
        quality = {}
        if floors:
            vd = {
                "floors": [
                    {
                        "id": r["id"],
                        "building_id": r["building"],
                        "level": r["level"],
                        "name": r.get("name") or r["id"],
                    }
                    for r, _ in floors
                ],
                "transitions": links,
            }
            vc = venue_checks(VenueGraph(vd, {r["id"]: f for r, f in floors}), samples=0)
            quality = {fid: v["quality"] for fid, v in vc["floors"].items() if "quality" in v}
        return {
            "links": links,
            "quality": quality,
            "warnings": warns,
            "nodes": nodes,
            "manual": d.get("manual_links", []),
            "connections": d.get("connections", []),
            "floors": [r["id"] for r, _ in floors],
            "frames": lv["frames"],
            "rescaled": lv["rescaled"],
        }

    def places(self, pid: str) -> list[dict]:
        """Destinations of all floors, for the route panel."""
        out = []
        for r, f in self._ready_floors(pid, include_failed=True):
            for p in f.get("pois", []):
                out.append(
                    {"floor_id": r["id"], "node_id": p["node_id"], "name": p["name"], "label": p.get("label")}
                )
        return out

    def route(self, pid: str, src: str, dst: str, step_free: bool = False) -> dict:
        """A route across the project's floors. Node ids refer to the floors as stored (and shown) in Studio;
        lengths use the export's scales (estimated scales corrected by wall alignment when possible)."""
        floors = self._ready_floors(pid, include_failed=True)
        vd = self._venue(pid, floors)
        vg = VenueGraph(vd, {r["id"]: f for r, f in floors})
        r = vg.route(src, dst, step_free=step_free)
        if r is None:
            return {"found": False, "step_free": step_free}
        return {"found": True, **r.to_dict()}

    def set_manual_links(self, pid: str, manual: list[dict], connections: list[dict] | None = None) -> dict:
        """Manual stair/lift links, and (when given) connections between buildings or split levels.

        A connection has the venue-config form: ``{from, to, type, length_m?}`` with ends ``FLOOR:node``,
        ``FLOOR:label``, ``FLOOR:x,y`` or ``FLOOR@left|right|top|bottom``."""
        with self.lock(pid):
            d = self.project(pid)
            d["manual_links"] = [
                {"from": m["from"], "to": m["to"], **({"type": m["type"]} if m.get("type") else {})}
                for m in manual
            ]
            if connections is not None:
                clean = []
                for c in connections:
                    if not (isinstance(c.get("from"), str) and isinstance(c.get("to"), str)):
                        raise ValueError("a connection needs 'from' and 'to' (FLOOR:node or FLOOR@side)")
                    kind = c.get("type") or "walkway"
                    if kind not in LINK_TYPES:
                        raise ValueError(f"connection type must be one of {', '.join(LINK_TYPES)}")
                    item = {"from": c["from"], "to": c["to"], "type": kind}
                    if c.get("length_m") is not None:
                        item["length_m"] = float(c["length_m"])
                    clean.append(item)
                d["connections"] = clean
            d["updated"] = _now()
            self._save(d)
        return self.links(pid)

    def _venue(self, pid: str, floors: list[tuple[dict, dict]]) -> dict:
        d = self.project(pid)
        vfloors = [
            {
                "id": r["id"],
                "building_id": r["building"],
                "level": r["level"],
                "name": r["name"],
                "path": f"floors/{r['id']}/floor.json",
                "source": r.get("source_meta", {}),
                "validation_passed": f["validation"]["passed"],
            }
            for r, f in floors
        ]
        used = {r["building"] for r, _ in floors}
        return venue_dict(
            d["venue_id"],
            d["name"],
            [b for b in d["buildings"] if b["id"] in used],
            vfloors,
            f"studio-{_now()}",
            None,
            "studio",
            link_venue(
                [({**r, "building_id": r["building"]}, f) for r, f in floors],
                d.get("manual_links", []),
                connections=d.get("connections", []),
                correct_scales=d.get("correct_scales", True),
            )["transitions"],
        )

    def export(self, pid: str, fmt: str, include_failed: bool = False) -> tuple[bytes, str, str]:
        floors = self._ready_floors(pid, include_failed)
        for _, fdict in floors:  # straight shortcuts across open areas (derived, export only)
            add_straight_edges(fdict)
        if not floors and fmt != "annotations":
            raise ValueError("no floor passes validation yet; fix the errors or export with include_failed")
        pdir = self.pdir(pid)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        out_dir = pdir / "exports" / stamp
        out_dir.mkdir(parents=True, exist_ok=True)
        pngs = {r["id"]: png_bytes(self.plan_rgb(pid, r["id"])) for r, _ in floors}
        if fmt in ("venue.json", "json"):
            vd = self._venue(pid, floors)
            path = write_json_package(
                out_dir / "venue.json", vd, {r["id"]: (f, pngs[r["id"]]) for r, f in floors}
            )
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(path, "venue.json")
                for img in (out_dir / "images").glob("*.png"):
                    z.write(img, f"images/{img.name}")
            return buf.getvalue(), f"{pid}_venue_json.zip", "application/zip"
        if fmt == "turnmap":
            vd = self._venue(pid, floors)
            path = write_package(
                out_dir / "venue.turnmap", vd, {r["id"]: (f, pngs[r["id"]]) for r, f in floors}
            )
            return path.read_bytes(), f"{pid}.turnmap", "application/zip"
        if fmt == "geojson":
            gj = {
                "type": "FeatureCollection",
                "features": [],
                "properties": {
                    "crs": "local metres, origin top-left of each floor image, y down",
                    "generator": f"turn-mapper {__version__} studio",
                },
            }
            for r, f in floors:
                gj["features"] += floor_geojson(r["id"], f)
            data = json.dumps(gj, indent=1).encode()
            (out_dir / "venue.geojson").write_bytes(data)
            return data, f"{pid}.geojson", "application/geo+json"
        if fmt == "dxf":
            files = {}
            for r, f in floors:
                files[f"{pid}_{r['id']}.dxf"] = floor_dxf(f, str(out_dir / f"{pid}_{r['id']}.dxf"))
            if len(files) == 1:
                name, path = next(iter(files.items()))
                return Path(path).read_bytes(), name, "application/dxf"
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for name, path in files.items():
                    z.write(path, name)
            return buf.getvalue(), f"{pid}_dxf.zip", "application/zip"
        if fmt == "svg":
            if len(floors) == 1:
                data = floor_svg(floors[0][1]).encode()
                return data, f"{pid}_{floors[0][0]['id']}.svg", "image/svg+xml"
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for r, f in floors:
                    z.writestr(f"{r['id']}.svg", floor_svg(f))
            return buf.getvalue(), f"{pid}_svg.zip", "application/zip"
        if fmt == "annotations":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for rec in self.project(pid)["floors"]:
                    f = self.floor_json(pid, rec["id"])
                    mp = self.fdir(pid, rec["id"]) / "masks.png"
                    if f is None or not mp.exists():
                        continue
                    gray = cv2.cvtColor(self.plan_rgb(pid, rec["id"]), cv2.COLOR_RGB2GRAY)
                    lab = training_mask(_read_png(mp, cv2.IMREAD_GRAYSCALE), f)
                    name = f"{pid}_{rec['id']}"
                    z.writestr(f"images/{name}.png", cv2.imencode(".png", gray)[1].tobytes())
                    z.writestr(f"masks/{name}.png", cv2.imencode(".png", lab)[1].tobytes())
                z.writestr(
                    "README.txt",
                    "TURN segmentation annotations from TURN Studio. masks: class ids "
                    "(0 background, 1 wall, 2 room, 3 walkable, 4 door, 5 stairs); same format as "
                    "`turn-mapper ml bootstrap-masks`. Private data: never commit.\n",
                )
            return buf.getvalue(), f"{pid}_annotations.zip", "application/zip"
        raise ValueError(f"unknown export format {fmt}")


# ---------------- helpers (pure functions, unit-tested) ----------------
TRUSTED_SCALES = {
    "measured_room_size",
    "operator_two_point",
    "cad_units",
    "scale_bar",
    "ocr_dimension",
    "footprint_transfer",
    "door_width_calibrated",
}


def keep_trusted_scale(new: dict, prev: dict | None) -> dict:
    """Re-running a floor in Studio does not know the venue's measured scale (site room sizes, a measured
    floor of the same building, the venue's calibrated door width). If the floor had such a scale and the
    new run only estimated one, rescale the new map to the old scale instead of losing it."""
    if not prev:
        return new
    pt, nt = prev.get("transform", {}), new.get("transform", {})
    if pt.get("scale_source") not in TRUSTED_SCALES or nt.get("scale_source") in TRUSTED_SCALES:
        return new
    s_old, s_new = float(pt["scale_m_per_px"]), float(nt["scale_m_per_px"])
    if s_old <= 0 or s_new <= 0:
        return new
    out = rescale_floor(new, s_old / s_new)
    for k in ("px_to_m", "scale_m_per_px", "scale_source", "scale_evidence"):
        if k in pt:
            out["transform"][k] = pt[k]
    if prev.get("building_frame"):
        out["building_frame"] = prev["building_frame"]
    out["validation"]["warnings"] = [
        w for w in out["validation"].get("warnings", []) if not w["code"].startswith("SCALE_")
    ]
    return out


def relink_hand_drawn_doors(fd: dict) -> int:
    """A door added in Studio is linked to the nearest graph node, which may sit behind a wall or across a
    corner. If that link leaves the walkable area (plus the door's own opening), move it to the nearest
    corridor node the door can reach in a straight line; if there is none, add an entry node just inside the
    corridor in front of the door and link door -> entry -> nearest visible corridor node. Returns the number
    of links fixed."""
    from shapely.geometry import LineString, Point
    from shapely.ops import nearest_points, unary_union

    from ..validate import DOOR_ZONE_M, walkable_geom

    nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
    doors = {d["id"]: d for d in fd["doors"]}
    walk0 = walkable_geom(fd)
    walk = walk0.buffer(0.04)
    walls = [
        LineString([w["a"], w["b"]]).buffer(max(w.get("thickness_m", 0.1), 0.02) * 0.35) for w in fd["walls"]
    ]
    wall_u = unary_union(walls) if walls else None
    corridor = [n for n in nodes.values() if n.get("kind") in ("corridor", "junction")]

    def clear(seg, area, zone=None) -> bool:
        if not area.contains(seg):
            return False
        rest = seg.difference(zone) if zone is not None else seg
        return wall_u is None or rest.is_empty or not wall_u.intersects(rest)

    def nearest_visible(x, y, area, zone=None, max_m=8.0):
        for n in sorted(corridor, key=lambda n: (n["x"] - x) ** 2 + (n["y"] - y) ** 2)[:40]:
            if ((n["x"] - x) ** 2 + (n["y"] - y) ** 2) ** 0.5 > max_m:
                return None
            if clear(LineString([(x, y), (n["x"], n["y"])]), area, zone):
                return n
        return None

    def dist(a, b):
        return round(((a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2) ** 0.5, 3)

    fixed = 0
    for e in list(fd["graph"]["edges"]):
        if (e.get("provenance") or {}).get("source") != "manual" or e.get("type") not in ("door", "corridor"):
            continue
        ends = [nodes.get(e["from"]), nodes.get(e["to"])]
        dn = next((n for n in ends if n and n.get("kind") == "door" and n.get("door_id") in doors), None)
        other = next((n for n in ends if n and n is not dn), None)
        if dn is None or other is None or other.get("kind") in ("room", "door"):
            continue
        d = doors[dn["door_id"]]
        zone = LineString([d["a"], d["b"]]).buffer(DOOR_ZONE_M)
        area = walk.union(zone)
        if clear(LineString([(dn["x"], dn["y"]), (other["x"], other["y"])]), area, zone):
            continue
        target = nearest_visible(dn["x"], dn["y"], area, zone)
        if target is None and not walk0.is_empty:
            # entry node just inside the corridor, in front of the door
            p_in = nearest_points(walk0, Point(dn["x"], dn["y"]))[0]
            vx, vy = p_in.x - dn["x"], p_in.y - dn["y"]
            norm = (vx * vx + vy * vy) ** 0.5 or 1.0
            entry = {"x": round(p_in.x + vx / norm * 0.15, 3), "y": round(p_in.y + vy / norm * 0.15, 3)}
            if not clear(LineString([(dn["x"], dn["y"]), (entry["x"], entry["y"])]), area, zone):
                continue
            hub = nearest_visible(entry["x"], entry["y"], walk)
            if hub is None:
                continue
            i = 1
            while f"m{i}" in nodes:
                i += 1
            entry.update(
                {"id": f"m{i}", "kind": "junction", "door_id": None, "provenance": {"source": "manual"}}
            )
            fd["graph"]["nodes"].append(entry)
            nodes[entry["id"]] = entry
            corridor.append(entry)
            j = 1
            ids = {x["id"] for x in fd["graph"]["edges"]}
            while f"me{j}" in ids:
                j += 1
            fd["graph"]["edges"].append(
                {
                    "id": f"me{j}",
                    "from": entry["id"],
                    "to": hub["id"],
                    "length_m": dist(entry, hub),
                    "type": "corridor",
                    "bidirectional": True,
                    "accessible": None,
                    "provenance": {"source": "manual"},
                }
            )
            target = entry
        if target is None:
            continue
        if e["from"] == other["id"]:
            e["from"] = target["id"]
        else:
            e["to"] = target["id"]
        e["type"] = "door"
        e["length_m"] = dist(dn, target)
        fixed += 1
    return fixed


def _assign_door_rooms(fd: dict) -> None:
    """A door drawn by hand has no room yet: give it the room whose outline is nearest (within 0.5 m)."""
    from shapely.geometry import Point, Polygon

    polys = [
        (r["id"], Polygon(r["polygon"]).buffer(0)) for r in fd["rooms"] if len(r.get("polygon") or []) >= 3
    ]
    for d in fd["doors"]:
        if d.get("room_id") or not polys:
            continue
        mid = Point((d["a"][0] + d["b"][0]) / 2, (d["a"][1] + d["b"][1]) / 2)
        rid, poly = min(polys, key=lambda rp: rp[1].distance(mid))
        if poly.distance(mid) <= 0.5:
            d["room_id"] = rid


def tidy_floor(fd: dict) -> dict:
    fd = json.loads(json.dumps(fd))
    nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
    seen, edges = set(), []
    for e in fd["graph"]["edges"]:
        a, b = e["from"], e["to"]
        key = tuple(sorted((a, b)))
        if a == b or a not in nodes or b not in nodes or key in seen:
            continue
        seen.add(key)
        e["length_m"] = round(
            float(np.hypot(nodes[a]["x"] - nodes[b]["x"], nodes[a]["y"] - nodes[b]["y"])), 3
        )
        edges.append(e)
    fd["graph"]["edges"] = edges
    for e in edges:  # the link from a door node to the corridor passes the door opening: a door edge
        if e.get("type") == "corridor" and "door" in (
            nodes[e["from"]].get("kind"),
            nodes[e["to"]].get("kind"),
        ):
            e["type"] = "door"
    _assign_door_rooms(fd)
    door_ids = {d["id"] for d in fd["doors"]}
    for n in fd["graph"]["nodes"]:
        if n.get("door_id") and n["door_id"] not in door_ids:
            n["door_id"] = None
            if n["kind"] == "door":
                n["kind"] = "junction"
    room_ids = {r["id"] for r in fd["rooms"]}
    for d in fd["doors"]:
        if d.get("room_id") not in room_ids:
            d["room_id"] = None
    fd["pois"] = [p for p in fd["pois"] if p["node_id"] in nodes]
    for p in fd["pois"]:
        if p.get("room_id") not in room_ids:
            p["room_id"] = None
    return fd


def room_add(fd: dict, polygon: list[list[float]], label: str | None, category: str | None = None) -> dict:
    from shapely.geometry import Polygon

    if len(polygon) < 3:
        raise ValueError("draw at least 3 corners")
    poly = Polygon(polygon).buffer(0)
    if poly.is_empty or poly.area < 0.5:
        raise ValueError("the room is too small (under 0.5 m²)")
    if poly.geom_type == "MultiPolygon":
        poly = max(poly.geoms, key=lambda p: p.area)
    fd = walkable_edit(fd, [list(c) for c in poly.exterior.coords], "remove")  # a room is not corridor
    keep = []
    for r in fd["rooms"]:  # rooms mostly inside the new one are replaced by it
        rp = Polygon(r["polygon"]).buffer(0) if len(r.get("polygon") or []) >= 3 else None
        if rp is not None and rp.area > 0 and rp.intersection(poly).area / rp.area > 0.5:
            continue
        keep.append(r)
    ids = {r["id"] for r in keep}
    i = 1
    while f"mr{i}" in ids:
        i += 1
    keep.append(
        {
            "id": f"mr{i}",
            "polygon": [[round(x, 3), round(y, 3)] for x, y in poly.exterior.coords],
            "label": label or None,
            "name": label or None,
            "category": category,
            "provenance": {"source": "manual", "confidence": 1.0},
        }
    )
    fd["rooms"] = keep
    clear_walls_inside_drawn_rooms(fd)  # letters printed in the room were read as walls
    fd["_edited"] = True
    return fd


def ensure_room_places(fd: dict) -> int:
    """A named room whose door is on the graph but which has no place yet gets one at that door (rooms named
    in Studio, or rooms whose door was missing until a person added it). Returns how many were added."""
    from shapely.geometry import Point, Polygon

    door_node = {
        n["door_id"]: n for n in fd["graph"]["nodes"] if n.get("kind") == "door" and n.get("door_id")
    }
    has = {p.get("room_id") for p in fd["pois"]}
    added = 0
    for r in fd["rooms"]:
        name = r.get("name") or r.get("label")
        if (
            r["id"] in has
            or not name
            or name.lower().startswith("unlabelled")
            or len(r.get("polygon") or []) < 3
        ):
            continue
        if (r.get("category") or "") in ("stairs_or_lift", "stairs", "lift"):
            continue
        rp = Polygon(r["polygon"]).buffer(0)
        node = None
        for d in fd["doors"]:
            n = door_node.get(d["id"])
            mid = Point((d["a"][0] + d["b"][0]) / 2, (d["a"][1] + d["b"][1]) / 2)
            if n is not None and (d.get("room_id") == r["id"] or rp.distance(mid) < 0.5):
                node = n
                break
        if node is None:
            continue
        manual = (r.get("provenance") or {}).get("source") in ("manual", "corrected")
        ids = {p["id"] for p in fd["pois"]}
        i = 1
        while f"mp{i}" in ids:
            i += 1
        fd["pois"].append(
            {
                "id": f"mp{i}",
                "name": name,
                "label": r.get("label"),
                "node_id": node["id"],
                "room_id": r["id"],
                "category": r.get("category"),
                # a name typed by a person is trusted; an OCR label is flagged for a look
                "needs_review": not manual,
                "provenance": {"source": "manual" if manual else "auto"},
            }
        )
        added += 1
    return added


def walkable_edit(fd: dict, polygon: list[list[float]], op: str) -> dict:
    from shapely.geometry import MultiPolygon, Point, Polygon, mapping

    from ..validate import walkable_geom

    if len(polygon) < 3:
        raise ValueError("draw at least 3 points")
    fd = json.loads(json.dumps(fd))
    poly = Polygon(polygon).buffer(0)
    walk = walkable_geom(fd)
    new = walk.difference(poly) if op == "remove" else walk.union(poly)
    if new.geom_type == "Polygon":
        new = MultiPolygon([new])
    elif new.geom_type != "MultiPolygon":
        new = MultiPolygon([g for g in getattr(new, "geoms", []) if g.geom_type == "Polygon"])
    coords = mapping(new)["coordinates"]
    fd["walkable"]["coordinates"] = [
        [[[round(x, 3), round(y, 3)] for x, y in ring] for ring in p] for p in coords
    ]
    fd["walkable"]["provenance"] = {"source": "corrected", "confidence": 1.0}
    if op == "add":  # a room drawn over by corridor is corridor now
        keep = []
        for r in fd["rooms"]:
            rp = Polygon(r["polygon"]).buffer(0) if len(r.get("polygon") or []) >= 3 else None
            if rp is not None and rp.area > 0 and rp.intersection(poly).area / rp.area > 0.8:
                continue
            keep.append(r)
        fd["rooms"] = keep
    if op == "remove":
        gone = {n["id"] for n in fd["graph"]["nodes"] if poly.contains(Point(n["x"], n["y"]))}
        fd["graph"]["nodes"] = [n for n in fd["graph"]["nodes"] if n["id"] not in gone]
        fd["rooms"] = [
            r for r in fd["rooms"] if not poly.buffer(0.05).contains(Polygon(r["polygon"]).buffer(0))
        ]
    fd["_edited"] = True
    return fd


WALL_CUT_HALF_WIDTH_M = 0.6  # how far from the clicked line a wall may be and still be cut
WALL_CUT_MAX_ANGLE_DEG = 25.0  # walls at a larger angle to the line are crossing walls: kept


def wall_remove(fd: dict, a: list[float], b: list[float], half_width: float = WALL_CUT_HALF_WIDTH_M) -> dict:
    """Remove the stretch of wall between two points (metres) and join the two sides.

    Studio's Remove wall tool: the person clicks the two ends of a stretch of wall that is not really there
    (a plan line, a railing, an open side of a hall). Walls running along the line within ``half_width`` are
    cut back to exactly that stretch (pieces outside it stay); walls crossing it at a steeper angle are
    kept, unless they lie wholly inside the strip. The strip itself becomes walkable, so edges can cross.
    Returns the floor with ``_wall_removed_m`` set to the length of wall taken out."""
    import math

    from shapely.geometry import LineString

    fd = json.loads(json.dumps(fd))
    cut = LineString([a, b])
    if cut.length < 0.2:
        raise ValueError("click two points at least 20 cm apart along the wall")
    strip = cut.buffer(half_width, cap_style="flat")
    dx, dy = b[0] - a[0], b[1] - a[1]
    removed = 0.0
    walls, n = [], 0
    for w in fd["walls"]:
        wl = LineString([w["a"], w["b"]])
        if wl.length == 0 or not wl.intersects(strip):
            walls.append(w)
            continue
        wx, wy = w["b"][0] - w["a"][0], w["b"][1] - w["a"][1]
        cos = abs(dx * wx + dy * wy) / (math.hypot(dx, dy) * math.hypot(wx, wy))
        along = math.degrees(math.acos(min(1.0, cos))) <= WALL_CUT_MAX_ANGLE_DEG
        if not along and not strip.contains(wl):
            walls.append(w)
            continue
        rest = wl.difference(strip)
        parts = getattr(rest, "geoms", [rest])
        pieces = [g for g in parts if g.geom_type == "LineString" and g.length > 0.05]
        removed += wl.length - sum(g.length for g in pieces)
        for k, g in enumerate(pieces):
            (x0, y0), (x1, y1) = g.coords[0], g.coords[-1]
            n += 1
            walls.append(
                {
                    **w,
                    "id": w["id"] if k == 0 else f"{w['id']}.{k}",
                    "a": [round(x0, 3), round(y0, 3)],
                    "b": [round(x1, 3), round(y1, 3)],
                    "provenance": {"source": "corrected", "confidence": 1.0},
                }
            )
    if removed < 0.01:
        raise ValueError("no wall along that line: click the two ends of the stretch of wall to remove")
    fd["walls"] = walls
    strip_ring = [[round(x, 3), round(y, 3)] for x, y in strip.exterior.coords]
    fd = walkable_edit(fd, strip_ring, "add")
    fd["_wall_removed_m"] = round(removed, 2)
    return fd


def _scale_pts(v, k):
    if isinstance(v, (int, float)):
        return round(v * k, 3)
    return [_scale_pts(x, k) for x in v]


def rescale_floor(fd: dict, k: float) -> dict:
    """Multiply every metric coordinate by ``k`` (used when the scale changes)."""
    fd = json.loads(json.dumps(fd))
    fd["walkable"]["coordinates"] = _scale_pts(fd["walkable"]["coordinates"], k)
    for w in fd["walls"]:
        w["a"], w["b"] = _scale_pts(w["a"], k), _scale_pts(w["b"], k)
        w["thickness_m"] = round(w["thickness_m"] * k, 3)
    for d in fd["doors"]:
        d["a"], d["b"] = _scale_pts(d["a"], k), _scale_pts(d["b"], k)
    for r in fd["rooms"]:
        r["polygon"] = _scale_pts(r["polygon"], k)
    for n in fd["graph"]["nodes"]:
        n["x"], n["y"] = round(n["x"] * k, 3), round(n["y"] * k, 3)
    for e in fd["graph"]["edges"]:
        e["length_m"] = round(e["length_m"] * k, 3)
    b = fd["bounds_m"]
    for key in b:
        b[key] = round(b[key] * k, 3)
    return fd


def training_mask(lab3: np.ndarray, fd: dict) -> np.ndarray:
    """3-class editor mask + floor.json -> TURN learned classes (rooms vs walkable, doors, stairs)."""
    s = fd["transform"]["scale_m_per_px"]
    out = np.full(lab3.shape, BG, np.uint8)
    out[lab3 == M_FLOOR] = WALKABLE
    for r in fd["rooms"]:
        pts = (np.array(r["polygon"]) / s).round().astype(np.int32)
        cls = STAIRS if r.get("category") == "stairs_or_lift" else ROOM
        room = np.zeros(lab3.shape, np.uint8)
        cv2.fillPoly(room, [pts], 1)
        out[(room > 0) & (lab3 == M_FLOOR)] = cls
    out[lab3 == M_WALL] = WALL
    t = max(2, int(round(np.median([w["thickness_m"] for w in fd["walls"]] or [0.15]) / s)))
    for d in fd["doors"]:
        a = tuple(int(round(v / s)) for v in d["a"])
        b = tuple(int(round(v / s)) for v in d["b"])
        cv2.line(out, a, b, int(DOOR), t + 2)
    return out


def floor_geojson(fid: str, fd: dict) -> list[dict]:
    feats = []

    def feat(geom, **props):
        feats.append({"type": "Feature", "geometry": geom, "properties": {"floor": fid, **props}})

    feat({"type": "MultiPolygon", "coordinates": fd["walkable"]["coordinates"]}, layer="walkable")
    for w in fd["walls"]:
        feat(
            {"type": "LineString", "coordinates": [w["a"], w["b"]]},
            layer="wall",
            id=w["id"],
            thickness_m=w["thickness_m"],
        )
    for d in fd["doors"]:
        feat(
            {"type": "LineString", "coordinates": [d["a"], d["b"]]},
            layer="door",
            id=d["id"],
            room_id=d.get("room_id"),
        )
    for r in fd["rooms"]:
        feat(
            {"type": "Polygon", "coordinates": [r["polygon"]]},
            layer="room",
            id=r["id"],
            label=r.get("label"),
            name=r.get("name"),
            category=r.get("category"),
            source=r["provenance"]["source"],
        )
    nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
    for n in nodes.values():
        feat({"type": "Point", "coordinates": [n["x"], n["y"]]}, layer="node", id=n["id"], kind=n["kind"])
    for e in fd["graph"]["edges"]:
        a, b = nodes[e["from"]], nodes[e["to"]]
        feat(
            {"type": "LineString", "coordinates": [[a["x"], a["y"]], [b["x"], b["y"]]]},
            layer="edge",
            id=e["id"],
            length_m=e["length_m"],
        )
    for p in fd["pois"]:
        n = nodes[p["node_id"]]
        feat(
            {"type": "Point", "coordinates": [n["x"], n["y"]]},
            layer="poi",
            id=p["id"],
            name=p["name"],
            label=p.get("label"),
            category=p.get("category"),
        )
    return feats


def _orthogonal_walls(walls: list[dict], angle_deg: float = 4.0, tol_m: float = 0.12) -> list[list]:
    """Wall centre lines with near-horizontal/vertical ones snapped straight and collinear ones aligned
    (extraction from a drawing leaves ~cm skews that would misalign the two ends of a door opening)."""
    import math

    segs = [[list(w["a"]), list(w["b"])] for w in walls]
    for axis in (0, 1):  # 0: vertical walls share x; 1: horizontal walls share y
        idx = []
        for i, (a, b) in enumerate(segs):
            dx, dy = b[0] - a[0], b[1] - a[1]
            ang = math.degrees(
                math.atan2(abs(dx) if axis == 0 else abs(dy), abs(dy) if axis == 0 else abs(dx))
            )
            if math.hypot(dx, dy) > 0 and ang <= angle_deg:
                idx.append((((a[axis] + b[axis]) / 2), i))
        idx.sort()
        cluster: list[tuple[float, int]] = []
        for v, i in [*idx, (math.inf, -1)]:
            if cluster and v - cluster[-1][0] > tol_m:
                m = sum(c[0] for c in cluster) / len(cluster)
                for _, j in cluster:
                    segs[j][0][axis] = segs[j][1][axis] = m
                cluster = []
            cluster.append((v, i))
    return segs


def floor_dxf(fd: dict, path: str) -> str:
    """The extracted floor as an editable AutoCAD DXF, in metres (y up, origin bottom-left).

    ``A-WALL``: wall outlines (merged, closed polylines; openings are gaps) and ``A-AREA-IDEN``: room labels
    are what loading the DXF back reads. ``TURN-DOORS`` / ``TURN-ROOMS`` / ``TURN-GRAPH`` / ``TURN-PLACES``
    are for reference and are ignored on load (door openings = gaps in ``A-WALL``)."""
    import ezdxf
    from shapely.geometry import LineString, shape
    from shapely.ops import unary_union

    top = fd["bounds_m"]["max_y"]

    def P(p):
        return (float(p[0]), float(top - p[1]))

    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 6  # metres
    for name, color in (
        ("A-WALL", 7),
        ("A-AREA-IDEN", 3),
        ("TURN-DOORS", 3),
        ("TURN-ROOMS", 5),
        ("TURN-GRAPH", 1),
        ("TURN-PLACES", 4),
    ):
        doc.layers.add(name, color=color)
    msp = doc.modelspace()
    # walls = centre lines drawn as width polylines (easy to move/extend in CAD); every door is an opening
    # cut through them, so the file shows (and re-loading finds) the gap
    cuts = unary_union([LineString([d["a"], d["b"]]).buffer(0.3, cap_style=2) for d in fd["doors"]])
    for w, seg in zip(fd["walls"], _orthogonal_walls(fd["walls"]), strict=True):
        line = LineString(seg)
        if line.length <= 0:
            continue
        rest = line.difference(cuts) if not cuts.is_empty else line
        for piece in getattr(rest, "geoms", [rest]):
            if piece.geom_type == "LineString" and piece.length > 0.05:
                msp.add_lwpolyline(
                    [P(c) for c in piece.coords],
                    dxfattribs={"layer": "A-WALL", "const_width": max(w.get("thickness_m", 0.15), 0.05)},
                )
    for r in fd["rooms"]:
        pts = [P(c) for c in r["polygon"][:-1]]
        if len(pts) >= 3:
            msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": "TURN-ROOMS"})
        text = (r.get("label") or r.get("name") or "").strip()
        if text:
            c = shape({"type": "Polygon", "coordinates": [r["polygon"]]}).representative_point()
            t = msp.add_text(text, height=0.3, dxfattribs={"layer": "A-AREA-IDEN"})
            t.set_placement(P((c.x, c.y)), align=ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER)
    for d in fd["doors"]:
        msp.add_line(P(d["a"]), P(d["b"]), dxfattribs={"layer": "TURN-DOORS"})
    nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
    for e in fd["graph"]["edges"]:
        if e["from"] in nodes and e["to"] in nodes:
            a, b = nodes[e["from"]], nodes[e["to"]]
            msp.add_line(P((a["x"], a["y"])), P((b["x"], b["y"])), dxfattribs={"layer": "TURN-GRAPH"})
    for q in fd["pois"]:
        n = nodes.get(q["node_id"])
        if n:
            msp.add_text(q["name"], height=0.25, dxfattribs={"layer": "TURN-PLACES"}).set_placement(
                P((n["x"], n["y"]))
            )
    doc.saveas(path)
    return path


def floor_svg(fd: dict, px_per_m: float = 20.0) -> str:
    b = fd["bounds_m"]
    W, H = b["max_x"] * px_per_m, b["max_y"] * px_per_m

    def pt(p):
        return f"{p[0] * px_per_m:.1f},{p[1] * px_per_m:.1f}"

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W:.0f}" height="{H:.0f}" '
        f'viewBox="0 0 {W:.0f} {H:.0f}" font-family="sans-serif">',
        '<rect width="100%" height="100%" fill="white"/>',
    ]
    for poly in fd["walkable"]["coordinates"]:
        d = " ".join("M" + " L".join(pt(p) for p in ring) + " Z" for ring in poly)
        parts.append(f'<path d="{d}" fill="#dceefb" fill-rule="evenodd"/>')
    for r in fd["rooms"]:
        parts.append(
            f'<polygon points="{" ".join(pt(p) for p in r["polygon"])}" fill="#fff4d6" '
            'stroke="#c9a54a" stroke-width="1"/>'
        )
    for w in fd["walls"]:
        parts.append(
            f'<line x1="{w["a"][0] * px_per_m:.1f}" y1="{w["a"][1] * px_per_m:.1f}" '
            f'x2="{w["b"][0] * px_per_m:.1f}" y2="{w["b"][1] * px_per_m:.1f}" stroke="#333" '
            f'stroke-width="{max(1.5, w["thickness_m"] * px_per_m):.1f}"/>'
        )
    for d in fd["doors"]:
        parts.append(
            f'<line x1="{d["a"][0] * px_per_m:.1f}" y1="{d["a"][1] * px_per_m:.1f}" '
            f'x2="{d["b"][0] * px_per_m:.1f}" y2="{d["b"][1] * px_per_m:.1f}" stroke="#2e9d4f" '
            'stroke-width="3"/>'
        )
    nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
    for e in fd["graph"]["edges"]:
        a, b2 = nodes[e["from"]], nodes[e["to"]]
        parts.append(
            f'<line x1="{a["x"] * px_per_m:.1f}" y1="{a["y"] * px_per_m:.1f}" x2="{b2["x"] * px_per_m:.1f}"'
            f' y2="{b2["y"] * px_per_m:.1f}" stroke="#d33" stroke-width="1.5"/>'
        )
    for p in fd["pois"]:
        n = nodes[p["node_id"]]
        label = (p.get("label") or p["name"] or "").replace("&", "&amp;").replace("<", "&lt;")
        parts.append(
            f'<text x="{n["x"] * px_per_m + 4:.1f}" y="{n["y"] * px_per_m - 4:.1f}" font-size="11" '
            f'fill="#1b3f8b">{label}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)

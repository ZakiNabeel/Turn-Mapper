"""TURN Studio files under concurrent requests: whole-file writes, per-floor locks, repair, backups."""

import json
import threading

import cv2
import pytest

from turn_mapper.studio.project import Studio, read_json, write_json_atomic
from turn_mapper.synthetic import make_plan, render_style


@pytest.fixture(scope="module")
def floor(tmp_path_factory):
    st = Studio(tmp_path_factory.mktemp("studio"))
    pid = st.create_project("Locks")["id"]
    ok, buf = cv2.imencode(".png", render_style(make_plan("basic"), "blackwalls"))
    st.add_file(pid, "plan.png", buf.tobytes())
    st.add_floor(pid, {"source": "plan.png", "id": "F1", "building": "C", "level": 1})
    st.run(pid, "F1")
    return st, pid, "F1"


def test_concurrent_saves_and_opens_never_damage_the_file(floor):
    """The A-F1 failure: the editor's autosave and the re-check on opening a floor wrote floor.json at
    the same time, leaving one map followed by the tail of the other ("Extra data")."""
    st, pid, fid = floor
    base = st.floor_json(pid, fid)
    variants = []
    for i in range(8):  # maps of different lengths, so overlapping writes would leave a tail
        v = json.loads(json.dumps(base))
        v["pois"] = v["pois"][: max(0, len(v["pois"]) - i)]
        v["_edited"] = True
        variants.append(v)
    errors: list[BaseException] = []

    def work(fn, *a):
        try:
            fn(*a)
        except BaseException as e:  # noqa: BLE001 - reported below
            errors.append(e)

    threads = [threading.Thread(target=work, args=(st.save_floor_json, pid, fid, v)) for v in variants]
    threads += [threading.Thread(target=work, args=(st.open_floor, pid, fid)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    raw = (st.fdir(pid, fid) / "floor.json").read_text()
    saved = json.loads(raw)  # parses: exactly one whole document
    assert len(saved["pois"]) in {len(v["pois"]) for v in variants}
    assert "_edited" not in saved
    assert not list(st.fdir(pid, fid).glob(".*.tmp"))
    assert json.loads((st.pdir(pid) / "project.json").read_text())["floors"][0]["id"] == fid


def test_read_json_repairs_an_overlapped_write(tmp_path):
    p = tmp_path / "floor.json"
    a, b = {"rooms": [1, 2]}, {"rooms": [1, 2, 3, 4, 5, 6, 7, 8]}
    ta, tb = json.dumps(a, indent=1), json.dumps(b, indent=1)
    p.write_text(ta + tb[len(ta) :])  # what two overlapping in-place writes leave
    assert read_json(p) == a
    assert json.loads(p.read_text()) == a  # rewritten whole
    assert len(list(tmp_path.glob("floor.json.damaged-*"))) == 1  # the damaged file is kept
    p.write_text("{")
    with pytest.raises(json.JSONDecodeError):  # other damage is not guessed at
        read_json(p)


def test_save_keeps_the_previous_version(floor):
    st, pid, fid = floor
    before = (st.fdir(pid, fid) / "floor.json").read_text()
    st.save_floor_json(pid, fid, json.loads(before))
    assert (st.fdir(pid, fid) / "floor.json.bak").read_text() == before


def test_run_keeps_a_copy_of_a_hand_edited_map(floor):
    st, pid, fid = floor
    fd = st.floor_json(pid, fid)
    fd["_edited"] = True
    st.save_floor_json(pid, fid, fd)
    assert st.floor(pid, fid)["status"] == "edited"
    st.run(pid, fid)
    copies = list(st.fdir(pid, fid).glob("floor.before-run-*.json"))
    assert len(copies) == 1 and json.loads(copies[0].read_text())["rooms"] == fd["rooms"]


def test_write_json_atomic_roundtrip(tmp_path):
    p = tmp_path / "x.json"
    write_json_atomic(p, {"a": 1})
    write_json_atomic(p, {"a": 2}, backup=True)
    assert json.loads(p.read_text()) == {"a": 2}
    assert json.loads((tmp_path / "x.json.bak").read_text()) == {"a": 1}

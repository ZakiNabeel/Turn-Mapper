"""scripts/publish_maps.py: Firebase Hosting site for the app (docs/MAP_HOSTING.md)."""

import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("publish_maps", ROOT / "scripts" / "publish_maps.py")
pm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pm)


def test_versions_only_change_with_content_and_files_match_manifest(converted, tmp_path):
    res, _ = converted["basic"]
    venue = Path(res.package)
    site = tmp_path / "site"
    first = pm.publish(venue, site)
    assert any(c.endswith(" v1") for c in first["changed"])
    m = json.loads((site / "public/maps/manifest.json").read_text())
    floors = [f for b in m["buildings"] for f in b["floors"]]
    assert floors and m["schema"] == 1
    for f in floors:
        data = (site / "public" / f["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == f["sha256"] and len(data) == f["sizeBytes"]
        assert json.loads(data)["schemaVersion"] == 1
    assert pm.publish(venue, site)["changed"] == []  # same maps: nothing new
    # a changed map gets v2 next to v1, which stays
    v = json.loads(venue.read_text())
    v["floors"][0]["floor"]["pois"][0]["name"] = "Renamed place"
    edited = tmp_path / "venue.json"
    edited.write_text(json.dumps(v))
    out = pm.publish(edited, site)
    assert any(" v2" in c for c in out["changed"])
    f = json.loads((site / "public/maps/manifest.json").read_text())["buildings"][0]["floors"][0]
    assert f["version"] == 2 and not f["frameChanged"]
    assert (site / "public" / f["path"].replace("v2.json", "v1.json")).exists()
    assert json.loads((site / "firebase.json").read_text())["hosting"]["public"] == "public"


def test_manifest_is_utf8_and_a_cp1252_one_is_rewritten(converted, tmp_path):
    """Windows wrote the first manifests in its code page (an en dash became byte 0x96)."""
    res, _ = converted["basic"]
    site = tmp_path / "site"
    pm.publish(Path(res.package), site)
    mp = site / "public/maps/manifest.json"
    m = json.loads(mp.read_bytes().decode("utf-8"))
    m["buildings"][0]["name"] = "C Block – test"
    mp.write_bytes(json.dumps(m, ensure_ascii=False).encode("cp1252"))
    assert pm.publish(Path(res.package), site)["changed"] == []
    assert json.loads(mp.read_bytes().decode("utf-8"))["buildings"][0]["name"] == "C Block – test"

# Session Log — TURN-Mapper

Newest entry at the top. Every Claude Code session (and every human session that changes the module) adds one. `/handoff` writes it.

## Template

```markdown
## YYYY-MM-DD — <who> — <milestone/step>
**Goal:**
**Changed:** (files / modules)
**Verified:** (exact commands and real results; QA report paths)
**Not verified / unknown:**
**Broken or risky:**
**Decisions / ADRs proposed:**
**Next step:**
```

---

## 2026-10-17/18 — Zaki (+Claude) — S2 fine-tuning run and evaluation
**Goal:** fine-tune the segmenter (S2) and decide whether it replaces classical.
**Changed:**
- docs/RESULTS_ML_S2_2026-10-17.md (new).
- eval/evaluate_synthetic.py: routes tolerate destination nodes with no edges.
- notebooks/eval_s2_kaggle.ipynb (new).
- learned/train.py + cli: `--amp` and `--max-minutes`.
- scripts/kaggle_finetune_s2.sh: AMP plus a 420-min training budget by default.
- notebooks/finetune_s2_kaggle.ipynb: streams its log.
- MASTER_PLAN.

**Verified:**
- Kaggle `turn-segmenter-s2-finetune` v1 (commit 70a0a7e) succeeded in 38,364 s. Best epoch 16, val mIoU 0.809.
- Test mIoU, S1 → S2:
  - ResPlan: 0.431 → 0.781.
  - CubiCasa: 0.650 → 0.634.
  - Institutional val (also used for model selection): 0.343 → 0.770.
- Kaggle `turn-segmenter-s2-eval` v1 (CPU, 482 s), 12 synthetic cases, mean room/door recall and routes found:
  - S2: 0.979 / 0.986 / 0.818, 0 wall crossings.
  - S1: 0.833 / 0.819 / 0.667, 1.42 wall crossings.
- S2 ≥ recorded classical on 8/12 cases.
- Local tests: 91 passed. CPU smoke test of the time budget passed.

**Not verified / unknown:** S2 on the FAST A block (no measured ground truth yet); AMP on GPU (implemented, only exercised on CPU).
**Broken or risky:** the classical segmenter scores lower on Kaggle than locally with the same commit (likely OCR/Tesseract version), so pinning is needed. S2 adds extra rooms (precision 0.53–0.82) and still fails double-line.
**Decisions:** classical stays the default (promotion rule not met). S2 weights stay on Kaggle (sha256 146f1fcc…2407) and are not in git.
**Next step:** S3 with corrected FAST B/C floors from Studio; more double-line variety in `learned/styles.py`; pin OCR in evaluations.

---

## 2026-10-17 — Zaki (+Claude) — OCR without Tesseract, editable CAD export, S2 launch prep
**Goal:** rooms were "Unlabelled" on Zaki's Windows laptop; any input -> editable CAD; start S2 on Kaggle.
**Changed:** src/turn_mapper/ocr.py (new: engine choice Tesseract -> RapidOCR -> none, Windows Tesseract paths, `OCR_UNAVAILABLE` warning), preprocess.py, pois.py (page-level boxes per room for RapidOCR; label regex on spaced text first), api.py, studio (OCR badge; `Export -> Editable CAD (DXF)` via `floor_dxf`), pyproject (`.[studio]` adds rapidocr + onnxruntime), scripts/kaggle_finetune_s2.sh (never start from the misaligned run-1 checkpoint), tests (ocr, CAD round trip).
**Verified:** pytest 91 passed; ruff clean. Root cause: `run_ocr` swallowed the missing-Tesseract error. FAST dev floors, unlabelled destinations: Tesseract 5/140, RapidOCR 6/134; with RapidOCR room/door counts move on some floors (C-F5 30->23 rooms, B-F2 42->39), so Tesseract stays first when installed. CAD round trip (PNG -> DXF -> pipeline): identical rooms/doors/places on synthetic, C-F3, C-F4; B-F1 36/37 rooms; C-F5 16/30.
**Not verified / unknown:** RapidOCR on Zaki's Windows machine; real CAD edits by a person; S2 result (run pending).
**Broken or risky:** RapidOCR geometry shift above; C-F5 CAD round trip lossy.
**Next step:** S2 run on Kaggle; compare S1 vs S2 on CubiCasa/ResPlan/institutional test splits and the 12 synthetic cases.

---

## 2026-10-16 (later) — Zaki (+Claude) — multi-floor links, DWG, stairs filter, tests
**Goal:** execute the cloud-doable remainder of docs/MASTER_PLAN.md.
**Changed:** src/turn_mapper/link.py (new), export.py (`venue_dict(transitions=)`), api.py (links + `link_warnings` in manifest), transitions.py (min-area filter), ingest.py (`dwg_to_dxf`), studio/{project,server}.py + static (links tab, DWG upload), tests/test_link.py, tests/test_cli_links_studio.py, tests/test_adapters_cad.py, docs (MASTER_PLAN, STUDIO_GUIDE, MAP_PACKAGE_SCHEMA, contract/CHANGELOG note).
**Verified:** `pytest -q` 83 passed; ruff clean. FAST re-run (`runs` in /tmp): 10 floors valid, 12 auto stair links, same per-floor transition counts as before the stairs filter. Style stress 11/12 as recorded.
**Not verified / unknown:** links against real geometry (no ground truth; confidence is a distance heuristic); real DWG (only a stand-in converter); the learned-model door-arc false positive (not reproduced here); S2 training (needs Kaggle); Studio on Windows.
**Broken or risky:** D-10 not auto-fixed (2-4 graph parts on B-F1, C-GF, C-F2, C-F5); C-B1 vs C-GF footprints differ 39% so not linked; D-11 vector-PDF DPI sensitivity open.
**Decisions:** a fat-blob stair filter was tried and reverted (removed a real staircase on C-F2); only a 1 m2 minimum stays.
**Next step:** Zaki runs the Kaggle S2 notebook; correct B/C floors in Studio; team site measurements.

---

## 2026-10-16 — Zaki (+Claude) — master plan, TURN Studio, CAD inputs, S2 training data
**Goal:** a GUI to convert/correct/export maps on the laptop; CAD/vector inputs; plan and data for fine-tuning.
**Changed:** docs/MASTER_PLAN.md (new), src/turn_mapper/studio/* (new), ingest.py (DxfAdapter, SvgAdapter,
vector-aware PdfRasterPageAdapter), scale.py (cad_units), api.py (seg_override), ir.py (FloorSpec.options),
learned/styles.py, learned/resplan.py, learned/institutional.py, cli.py (studio, ml prepare-resplan,
ml make-institutional), scripts/kaggle_finetune_s2.sh, notebooks/finetune_s2_kaggle.ipynb, tests (+25).
**Verified:**
- `pytest -q` → all pass (73); ruff clean.
- Studio driven in headless Chromium on FAST C-F3: run → valid (13 rooms, 23 doors, 15 POIs, 1 graph part,
  30/30 routes, 4.5 s); node/edge/door/POI edits, void polygon, undo, scale (two points), mask paint + re-run,
  venue.json export (validates).
- DXF (synthetic plan written in mm and m): scale_source cad_units, exactly 0.02 m/px; 7 rooms/6 doors (basic),
  9/8 (L-shape); corridor length 29.7 m vs 30 m drawn. Vector PDF at 1:100 → 7 rooms/6 doors.
- ResPlan pickle opened with a restricted unpickler (only shapely from_wkb + numpy found); 300-plan and
  100-institutional-floor smoke datasets train through `ml train` on CPU.
**Not verified / unknown:** S2 training itself (needs the Kaggle GPU run); Studio on Windows (built with
cross-platform stack, not yet run there); DXF files from real AutoCAD drawings (only synthetic DXFs tested).
**Broken or risky:** vector PDFs without a drawing scale are sensitive to render DPI (at 130 dpi the test plan
merged rooms; default now chosen from the drawing scale) → log as D-11. Re-running from masks drops the
classical partition/stairs detectors (rooms 8 vs 7 on one synthetic case).
**Next step:** Zaki runs notebooks/finetune_s2_kaggle.ipynb on Kaggle (attach the S1 notebook output);
correct 8–10 B/C floors in Studio and export training annotations (S3); try Studio on the laptop.

---

## 2026-10-12 (evening) — Zaki (+Claude) — CubiCasa pre-training on Kaggle
**Goal:** train the learned segmenter.
**Changed:** scripts/kaggle_train.sh, Kaggle notebook (attached dataset qmarva/cubicasa5k), fix learned/cubicasa.py label alignment (+ regression test), docs/RESULTS_ML_2026-10-12.md, evidence files.
**Verified (Kaggle console output):** run 1 test mIoU 0.323 (labels misaligned); run 2 test mIoU 0.650 (wall 0.745, door 0.635); learned in-pipeline synthetic: room R 0.833, door R 0.819, 1.42 wall-crossing edges/case (classical: 1.0/1.0/0). Outputs saved in the Kaggle notebook version.
**Not verified / unknown:** learned model on FAST floors (no ground truth); weights not in git.
**Next step:** annotate B/C floors, fine-tune, add thin/double-line restyling.

---

## 2026-10-12 — Zaki (+Claude in claude.ai) — mid-evaluation package
**Goal:** verifiable evidence for every mid-eval rubric item (mapping module).
**Changed:** docs/mideval/* (index, action register, milestone log, requirements FR/NFR with acceptance tests, design + 7 diagrams from code, testing with failure cases, demo script, report sections, Q&A prep, task log), eval/evaluate_synthetic.py (Level B/C metrics vs exact truth), tests/test_edge_cases.py + tests/test_requirements.py, CLI clean errors, scripts/demo_prepare.py, notebooks/train_segmenter_kaggle.ipynb, contract 0.1.1 (embedded-floor JSON) + tool 0.3.0, CODEOWNERS, tags v0.1.0/v0.2.0/v0.3.0; removed unused style_hints from the venue config.
**Verified:** pytest 47 passed, 87 % coverage (docs/mideval/evidence/); synthetic eval: room/door recall 1.0, free-space IoU 0.983, 0 wall crossings, label acc 0.70, mean |scale err| 8.7 %; FAST 14/14 valid.
**Not verified / unknown:** FAST geometric accuracy (no ground truth), learned model accuracy (no GPU training yet), panel feedback rows PA-03+ (need the official sheet).
**Next step:** Kaggle pre-training; fill the action register; request site measurements; rehearse the demo.

---

## 2026-10-11 — Zaki (+Claude in claude.ai) — generality, JSON output, learned segmenter scaffold
**Goal:** verify the pipeline is generic, JSON output, start the CubiCasa-trained DL model.
**Changed:** api/export/cli/schema (venue.json default output, `--format`, embedded floors), segment.py/vectorize.py/preprocess.py (style-generic segmentation, ADR-017), synthetic.render_style + scripts/style_stress.py + tests/test_generality.py, src/turn_mapper/learned/* + `turn-mapper ml ...` + tests/test_learned.py + notebooks/train_segmenter_colab.ipynb, docs/ML_GUIDE.md, docs/RESULTS_GENERALITY_2026-10-11.md, ADR-017/018.
**Verified:**
- style stress: 11/12 synthetic style cases fully correct (was 2/12), runs/stress_v12.
- FAST 14/14 valid (runs/fast_regress_7); C-F1/F3/F4/B1, B-GF/F2 equal to reference.
- ML path offline: fake CubiCasa SVGs -> masks (transforms handled) -> CPU training -> `--segmenter learned` runs.
- pytest + ruff green.
**Not verified / unknown:** any accuracy of the learned model (no GPU training done; CubiCasa download blocked from this sandbox, must run on Colab).
**Broken or risky:** C-F2 now 4 graph pieces (was 1), B-F1 slightly fewer rooms/doors; one extra door on the "scanned" style; A block (test) has been run repeatedly as regression check.
**Next step:** Colab: prepare CubiCasa + pre-train; annotate 5–10 B/C floors with `ml bootstrap-masks`; fine-tune; compare classical vs learned on A.

---

## 2026-10-04 — Zaki (+Claude in claude.ai) — C-block pass
**Goal:** make all 7 C floors (main testing building) produce good graphs before site measurements.
**Changed:** segment (stairs, partitions), transitions.py (new), preprocess (3-orientation OCR, colour mask), vectorize (door-slab carving, partition/door-band logic, circulation by distinct neighbours), graph (validator-consistent region, greedy simplification, split lines, routed bridging), api (scale_like footprint transfer), schema (+transition, +footprint_transfer), config (door_max_width 1.2, splits dev=B+C/test=A), tests (+5).
**Verified:** `pytest -q` → 28 passed; ruff clean. `turn-mapper run … --split all --out runs/cblock_v1_all` (commit 801d5e4): 14/14 valid (A held-out 4/4). Visual check of all 7 C overlays (contact sheet) + A-F1.
**Not verified / unknown:** metric accuracy (no site measurements); geometry vs ground truth; app import; C-F2/C-F5 true scale (aspect differs ~7 % from C-F3).
**Broken or risky:** rooms without drawn doors unreachable (by design, reported); C-F1 C109/C104 classified walkable; voids walkable (A-F1); A-block OCR weak.
**Decisions / ADRs:** ADR-009 accepted (dev=B+C, test=A); ADR-014 stairs/lifts as transitions; ADR-015 scale_like; ADR-016 circulation rule.
**Next step:** site measurements on C-F3 (+C-F2/C-F5 if possible) → `scale_evidence`; then Android importer (A1/A2).

---

## 2026-10-04 — Zaki (+Claude in claude.ai) — M1 + first M2 built
**Goal:** working module end to end on the FAST PDF.
**Changed:** src/turn_mapper/* (all stages), contract/turnmap.schema.json + fixtures, tests/, scripts/make_fixtures.py, .github/workflows/ci.yml, configs/venues/fast_isb.yaml (splits), docs/RESULTS_2026-10-04.md.
**Verified:**
- `pytest -q` → 23 passed; `ruff check .` + `ruff format --check .` → clean.
- `turn-mapper run … --split all --out runs/all_v2_bugfix` (commit 2b99f5f): dev 3/3 valid, test 4/11 valid; `turn-mapper validate runs/all_v2_bugfix/venue.turnmap` → PASSED (7 floors packaged).
- Synthetic plans: exact room/door/POI counts; door-prior scale within 2% of truth.
**Not verified / unknown:** metric accuracy (no site measurements; all scales are door-width estimates); geometry accuracy vs ground truth (none exists yet); app import (no importer yet); coordinate frame vs app (ADR-007 open).
**Broken or risky:** stairwells/voids walkable; edited images C-F2/C-F5 fail; small-font OCR on A block; A/C now partly seen (see ADR-009 note).
**Decisions / ADRs proposed:** ADR-012 (door-width prior), ADR-013 (validators on metric JSON); dev=B/test=A+C written into config (still Proposed).
**Next step:** site measurements → `scale_evidence`; then stairs/void detection on B.

---

## 2026-10-04 — Zaki (+Claude in claude.ai) — FAST PDF first look
**Goal:** inspect Floor_Plans_2.pdf before planning.
**Changed:** docs/PLAN_INVENTORY.md, docs/img/proto_*.png, configs/venues/fast_isb.yaml (draft), ADR-009 proposal, ADR-011.
**Verified:** PyMuPDF inventory: 8 pages, 0 vector drawings, 16 embedded images (14 floors + site plan + logo). Grey levels floor≈238 / wall≈191,153 / bg 255 on all floors. Throwaway classical test on A-GF and B-F1: walls/floor separate trivially; many rooms merge with the corridor through open door gaps; text holes and wide areas break the skeleton.
**Not verified / unknown:** whether the drawings are to scale; image_index order on multi-image pages; permission to use the PDF.
**Next step:** team picks the ADR-009 split; measure distances on site; Prompt 1 (verify inventory) in Claude Code.

---

## 2026-10-04 — Zaki — Repo setup
**Goal:** create TURN-Mapper module repo with docs, contract plan, project skills/agents.
**Changed:** CLAUDE.md, docs/*, .claude/skills/*, .claude/agents/*, samples/README.md.
**Verified:** nothing run yet; docs only.
**Not verified / unknown:** whether the FAST A/B/C PDF is vector or raster; app coordinate frame; how the app stores walkable/graph/POIs.
**Next step:** Prompt 1 (inspect FAST PDF) in TURN-Mapper; Prompt A1 (app audit) in TURN-Field-Test.

## 2026-10-27 — real plans from 21 other institutions

- New: `scripts/eval_public_plans.py` (one generic config, CAD-aware PDF input, label recall vs PDF text layer); `docs/RESULTS_PUBLIC_PLANS_2026-10-27.md`.
- Result (classical as released, 24 plans): 20/24 structurally valid, visual grade A 0 / B 4 / C 20; 0 wall crossings; median 75 s/plan. Main causes: sheet border/title block (7), colour wayfinding maps (8), door swings/street fill (3), scan (1), campus map (1).
- New rule `sheet_frame_outside` (vectorize.py, default on): outdoors inside a drawing-sheet border is background. Synthetic, style stress (11/12), FAST 14/14 counts and scales unchanged; 109 tests pass. Grade B 4 → 5 (Cal Poly Engineering); 5 held-out plans unchanged (no frames).
- Learned S3a on CPU: 148 s on the smallest plan, 159 graph pieces; the 24-plan learned run needs Kaggle GPU.
- Next: annotate 10 public plans + A block; learned/hybrid on GPU; door-swing and legend/title-block rules; Studio crop/page picker; FloorPlanCAD fine-tune.

## 2026-10-28 — vector-PDF input and door-based corridors (real plans, round 2)

- Diagnosis: routes only on the outdoors (circulation = largest space), door swings sealing gaps, hatching shattering rooms, OCR used despite a PDF text layer. Industry comparison and plan: `docs/PLAN_REAL_PLANS_2026-10-28.md`.
- New: `vector_pdf.py` (PdfVectorAdapter), text-layer labels, known doors, circulation seed by doors, corridor-shape and link rules (vector sheets only), lazy region masks; `scripts/score_textlayer.py`.
- Results `docs/RESULTS_PUBLIC_PLANS_2026-10-28.md`: dev reachable 0.029 → 0.082, separated 0.214 → 0.421; held-out (9 plans) reachable 0.004 → 0.015; visual B 4 → 9 of 28, A 0. FAST/synthetic/style unchanged; 111 tests.
- Known fault: mid-grey fills of wayfinding maps drawn as wall (threshold 0.45). Next: annotation, FloorPlanCAD vector-entity classifier, fill threshold, fire-door corridor joining.

## 2026-10-28 (night) — round 3 fixes; learned vs classical on real plans

- Fixes: near-black fills only (0.2); flattened polyline arcs read as door swings (Bangor 63 → 102 doors, corridor ring connected); sheet-margin outline rule tried and kept off (cut Cal Poly's open-air walkways); Studio draws wall-gap doors dashed (confidence 0.7) vs drawn swings solid (0.95), no contract change; `scripts/make_annotation_drafts.py`.
- Classical round 3: dev reachable 0.082 → 0.096, held-out 0.015 → 0.061 (Warwick 0.08 → 0.34); visual B 9 → 11 of 28, A 0. FAST/synthetic/style unchanged; 112 tests.
- Kaggle T4, 28 plans, same code (16e50c8): reachable dev classical 0.082 / learned 0.163 / hybrid 0.138; held-out 0.015 / 0.055 / 0.011. Learned best on real plans; not promoted until the A block is annotated (rule in ML_IMPROVEMENT_PLAN).
- Kaggle version 2 (learned on 87941eb, with the arc fix) was still running at the time of writing.
- Not done: FloorPlanCAD classifier (HF copy is raster only; SVG release is a Google Drive download, CC BY-NC — needs the team's OK). Bern ExWi slow (26 min) in graph bridging.
- Deck updated: Round 3 slide, learning verdict, conclusions, next steps.

## 2026-11-10 — multi-floor and multi-building routing; contract 0.1.3

- Plan: `docs/PLAN_MULTIFLOOR_2026-11-10.md` (Track A routing, B per-floor quality, C needs the team). Results: `docs/RESULTS_MULTIFLOOR_2026-11-10.md`. ADR-019.
- New `route.py` (venue graph, find_place, time-based routes, step-free, turn-by-turn, venue checks, per-floor grade); `link.py` rewritten (wall-alignment building frames, estimated-scale correction from measured floors, Hungarian matching, shafts, `multifloor.connections`, `LINK_SHAFT_GAP`); `turn-mapper route`; Studio route panel + grades; graph bridging avoids wall pixels and nudges lone nodes ≤ 1 m; config `file:` resolves next to the YAML; contract 0.1.3 (typed transitions, `building_frame`, fixture `json_synthetic_multifloor`).
- FAST (classical): within-building floor pairs 8/60 → 60/60; links 6 → 18; floors with >1 graph piece 7 → 0; stranded stairs/lifts 7 → 0; grades 3/4/7 → 4/10/0 (ready/usable/needs work). Room/door/destination counts unchanged. Synthetic eval and style stress identical to HEAD; 131 tests pass.
- Not verified: wall-alignment scale corrections on C-GF (×1.257) and C-F1 (×1.157) — need a site measurement. Step-free routes 0 on FAST (lifts detected on 3 C floors only).
- Next (team): walkways between A/B/C into `fast_isb.yaml` `multifloor.connections`; mark the C lift on C-F3/C-F4 in Studio; floor height + one stair run per block; Android reads typed `transitions` (contract 0.1.3).

## 2026-11-15 — connections between buildings, lifts, real-CAD training stage S4

- Site facts from Zaki: A-GF joins B-GF; floors 1 and 2 join A, B, C; the rest stand alone. Entered in `fast_isb.yaml` (`multifloor.connections`, chain A–B–C from the site plan on page 1).
- Generic: connection ends by drawing edge (`FLOOR@side`, `BUILDING@side` + `levels`), `LINK_ENDPOINT_ESTIMATED`; Studio "Connections between buildings" panel; lifts from plan text and from the learned lift class; proposed lift stops (`LINK_SHAFT_INFERRED`); ADR-020. No contract change.
- FAST: floor pairs connected 60/182 → 182/182; sampled routes 58 → 200 of 200; step-free 0 → 86; lifts on 6 of 7 C floors. `docs/RESULTS_CONNECTIVITY_2026-11-15.md`. Synthetic eval and style stress unchanged; 145 tests pass.
- ML stage S4 (FloorPlanCAD, real CAD drawings): `learned/floorplancad.py`, partial labels (mask 254 = open space of unknown use, `open_space_loss`), `turn-mapper ml prepare-floorplancad`, `scripts/kaggle_finetune_s4.sh`, `notebooks/finetune_s4_kaggle.ipynb`. Tested on fake tiles only.
- Not verified: the walkway ends (estimates); S4 on real data (not run: needs Kaggle GPU); whether FloorPlanCAD's real SVGs have quirks the fake tiles do not.
- Next (team): run `finetune_s4_kaggle.ipynb` (attach the S3a output), copy the eval JSONs into a results doc; check the five walkway ends and mark the C-GF lift in Studio; site scale measurements.

## 2026-11-15 / 2026-11-21 — FloorPlanCAD label numbers; S4 restarted

- First real S4 run (Kaggle, 15 Nov, Version 1): FloorPlanCAD downloaded and converted (12,502 tiles read, 5,909 kept, 0 failed), but the counts looked wrong (173 tiles with stairs vs 1,267 "lift" and 1,450 "escalator"). Drawing real tiles by label (`scripts/fpc_preview.py`) showed the files use different numbers from the published list: wall 1, door 3, window 9, stairs 30, lift 31, escalator 32, toilets 28/29, parking 35. Run cancelled after ~1 GPU hour; fixed in fbc6157 + 93f6148.
- The October line classifier used the published numbers: its FloorPlanCAD numbers are invalid until retrained.
- S4 Version 2 started 2026-11-21 01:15 PKT with the corrected labels (~6 h). Results not yet collected.
- Next: when Version 2 finishes, copy `out_s4/eval_*.json` and the synthetic tables into `docs/RESULTS_ML_S4_<date>.md`; check the conversion log shows many more stair tiles than lift tiles.

- 2026-11-21 01:16 PKT: S4 Version 2 failed after 2.5 min (Google Drive daily download quota). Version 3 (commit 8da3bc8) reads the Kaggle copy `catwhisker/floorplancad-dataset` (same archives: 3,760 + 6,401 train, 5,502 test SVGs). Conversion with the corrected ids: 12,502 read, **11,278 kept** (was 5,909 with the wrong wall id), 0 failed, tiles with stairs 2,879 / lift 1,676 / escalator 143 (was 173 / 1,267 / 1,450), splits 10,530 train / 319 val / 4,891 test. Training follows (~5 h).

## 2026-11-27 — FYP-1 final checklist: S4 results, three-way comparison, release v0.4.0 prep

- Checklist `TURN_FYP1_Final_Eval_Checklist.pdf` mapped item by item: `docs/FYP1_FINAL_STATUS.md` (status, evidence, what is left, site sheet for scale checks, annotation steps, laptop comparison steps, C-F3 route-test printouts).
- S4 (Kaggle v3, 9.7 h, sha256 3f38249e…): FloorPlanCAD test mIoU 0.157 → 0.661 (stairs 0.001 → 0.852, lift 0 → 0.929, wall 0.626 → 0.862); ResPlan/institutional/CubiCasa unchanged within ±0.01; synthetic pipeline = S3a (thin-line failure kept). Promotion rule not met → classical stays default. `docs/RESULTS_ML_S4_2026-11-27.md`.
- `scripts/compare_fast_segmenters.py` (+ test): per-floor/venue map-quality comparison of methods without an answer key. The S4 weights could not be brought into the cloud session (in-app browser download truncated twice; no Kaggle/GCS egress), so the FAST run is for the laptop.
- `route.floor_quality`: a floor with no destinations is "needs work" (was "usable").
- Release v0.4.0 prepared: version bump, `docs/RELEASE_NOTES_v0.4.0.md`, fixtures regenerated, `scripts/create_release_tags.sh` now also tags v0.4.0 (tag pushes are refused from the cloud session).
- App repo read at 8c257c8: VenuePackage v1 single-floor importer done by Shehryar (his docs), multi-floor phases 3–4 landed.
- Next (team): run the tag script; site visit for scale checks (§A); correct 8 dev drafts + 3–4 A floors in Studio (§B); laptop FAST comparison (§C); C-F3 route test with an outside person (§D).


## 2026-11-30: measured bridge lengths

- Team measured the A–B (251 in) and B–C (841 in) bridges (first sent as feet; corrected to inches the same day);
  `length_m` 6.38 / 21.36 in fast_isb.yaml. Re-run `runs/mf8`: 14/14 valid, 182/182 pairs, 200/200 routes,
  86 step-free (unchanged); A-F1 Conference Hall → C-F2 C209 299 m / 4.1 min. Storey heights from stairs: A 25 × 6.3 in ≈ 4.0 m,
  B and C 25 × 6 in ≈ 3.8 m. docs/RESULTS_BRIDGES_2026-11-30.md.
- scripts/studio_from_venue.py: whole venue into one Studio project (copied to the laptop as FAST-campus).
- Report doc: proposal-defence comments (14 Sep email) added verbatim to Form 10 rows PA-02 / PA-02b and §3.1.
- Still open: bridge end points and C-GF lift stop (Studio); mid-evaluation feedback text; C-block check distances.
- Room graphs (ADR-021, contract 0.1.4): `room_graph.py` adds 1 node per 10 m² (1–8) inside every room with a door
  on the graph, MST + short Delaunay edges inside the room, door links through the door opening; rebuilt by the
  pipeline (and again for floors rescaled by linking) and on every Studio save. Routing uses room edges only in
  the start/end room; positioning export keeps one door link per room. Schema: node kind `room` (+`room_id`), edge
  type `room`; validator rules; fixtures regenerated; tests/test_room_graph.py. 151 tests pass.
  FAST `runs/mf9`: 14/14 valid, 182/182 pairs, 200/200 routes (86 step-free); 192 of 344 rooms have room nodes
  (1150 nodes, 2039 edges); the rest have no door on the graph yet (fixed by annotation in Studio).

- Studio fixes after first annotation: (1) Add door links the new door node to the corridor (never a room node)
  with a `door` edge, and the validator lets an edge from a door node use that door's opening (hand-drawn doors sit
  in the wall gap, outside walkable); tidy turns old corridor-typed door links into door edges and gives hand-drawn
  doors their nearest room. (2) Re-running a floor keeps a trusted venue scale (measured / transferred /
  calibrated / two-point) by rescaling the new map instead of falling back to the door-width estimate.
- Studio: hand-drawn door links that leave the corridor are moved to the nearest corridor node the door can see,
  or get an entry node just inside the corridor (`relink_hand_drawn_doors`); door opening allowance 0.7 m
  (`validate.DOOR_ZONE_M`, walls on FAST are ~0.54 m thick); a floor that failed validation is re-checked with
  the current rules when it is opened. Laptop A-GF: the user re-ran it (estimate 0.027 m/px) and then set a
  two-point scale (0.0569 m/px), which is kept.
- A block scaled from the 30 ft classroom length (`fit: long_side`, team instruction): A-GF 0.0529, A-F1 0.0541,
  A-F2/A-F3 0.0532 m/px (8–13 rooms, spread 7–9 %), ±7 % vs the user's A-GF two-point (0.0569). `runs/mf10`.
  Laptop Studio project: A-F1..A-F3, B-F2, C-B1, C-GF, C-F1 rescaled in place to mf10 (edits kept); A-GF keeps
  the user's two-point scale. S4 weights found intact in the user's Downloads (`turn_seg_s4.zip` is the .pt,
  sha256 3f38249e…) and copied to `weights/turn_seg.pt` on the laptop for Studio's learned/hybrid options.

- Studio: **Add room** tool (R): draw the corners, type the name; the area leaves the corridor, rooms it mostly
  covers are replaced, and once its door is added it gets inside nodes and a place (`room_add`,
  `ensure_room_places`: any named room with a door on the graph and no place gets one, flagged for review when the
  name came from OCR). Add walkable over a detected room turns it into corridor.

## 2026-11-30 — Studio: A-F1 floor.json damaged by two saves at once; fixed

- Symptom (laptop): every open of A-F1 failed with `JSONDecodeError: Extra data` in `get_floor`.
- Cause: opening a floor that had failed validation re-saved it (`get_floor` → `save_floor_json`), while
  the editor's autosave PUT saved the same floor. FastAPI runs both on threadpool threads; `write_text`
  writes in place, so the file held one map followed by the tail of the other. The old code also read
  `project.json` while another thread was writing it (reproduced: `JSONDecodeError: Expecting value`).
- Repair (laptop): kept the first complete document (162 061 of 164 336 chars): 31 rooms, 35 doors,
  7 manual doors, 4 manual rooms, scale 0.0541 (measured_room_size). All other JSON files parsed.
- Fix:
  - `write_json_atomic` (temp file + `os.replace`, retried on Windows sharing errors) for project.json,
    floor.json, auto.json; floor.json keeps the previous version as `floor.json.bak`.
  - `Studio.lock(pid, fid)`: edits of one floor run one at a time (`@_floor_op`); project.json
    read-modify-writes under the project lock (order: floor, then project).
  - `open_floor` does the re-check under the floor lock; `get_floor` calls it.
  - `read_json` repairs an "Extra data" file (keeps the first document, copies the damaged file aside).
  - Run on a hand-edited floor keeps `floor.before-run-<time>.json` and the editor asks first.
  - Editor: saves are chained one at a time, tied to the floor they came from; a reply no longer
    overwrites edits made while it was in flight; switching floor/project, Run, Revert, Scale, Export
    wait for pending saves (before, a save pending when switching floors could go to the wrong floor).
- Tests: tests/test_studio_concurrency.py (5). Full suite 162 passed; ruff clean.

## 2026-11-30 — Studio Check tab: click an issue to go to it

- User request: clicking an error should show where it is. Clicking already centred on nodes, doors
  and rooms, but A-F1's errors are edges (`me260` …), so nothing happened.
- Now every issue with a place goes there: edges, nodes, doors, rooms, places, walls; zooms to about
  15 m (or 3× the element), selects it (edges/doors drawn thick), flashes a ring, turns its layer on.
  GRAPH_DISCONNECTED steps through the parts not joined to the main graph.
- "Go to next error" button and the `.` key (any tab, so on Map you fix with the tools and press `.`
  again). The chosen issue gets "Edit on map" and "Delete this edge/node/door/place".
- ROOM_NEEDS_DOOR (live, every save) lists rooms without a door on the graph; it replaces the
  automatic run's ROOM_NO_DOOR / ROOM_NOT_REACHABLE, which never went away after a fix. Auto warnings
  about deleted elements are dropped too. `add_room_graphs` stats gain `rooms_without_door_ids`.
- Checked in Chromium (Playwright) on a test project: click → edge selected and centred; `.` → next
  error → rooms needing a door; delete from the fix bar → list updates; no console errors.
- Tests 163 passed; ruff clean.

## 2026-11-30 — Studio: saving was slow ("Saving and validating…" for seconds)

- Measured on a copy of the laptop's FAST project (A-F1: 217 nodes, 296 edges, 32 rooms, 154 walls):
  the save itself is 0.35 s (tidy 0.01, relink 0.04, room graphs 0.12, validate 0.15). After every
  save the editor also refreshes the venue links (`GET /links`), which took 4.2 s: 95% in
  `link.building_frames → register_floors` (FFT wall registration between the floors of a building,
  41 scales × 11 pairs). Quick edits started several of these at once, and CPU-bound threads slowed
  the next save.
- Fix: `register_floors` results are cached per pair of wall drawings (sha1 of bounds + walls; same
  result, checked): links 4.2 s → 0.05 s after the first call. The editor runs one links refresh at
  a time (edits meanwhile ask for one more), and a queued save with no new edits is skipped.
- Browser check on the FAST copy: 6 edits 250 ms apart → 1 PUT, 1 links call, "Saved" 1.1 s after the
  last edit (0.5 s of it is the autosave delay). Tests 163 passed; ruff clean.

## 2026-11-30 — Studio: Remove wall tool (C-B1 badminton court)

- User: the C-B1 badminton court is open to the hall and marked walkable, but edges into it fail with
  "edge intersects a wall". On the laptop's C-B1: wall `w50` (y ≈ 25.9 m, x 29.2–42.7) and part of
  `w51` run along the court's top; the court's graph was a separate part.
- `wall_remove(fd, a, b)` (+ `Studio.remove_wall`, `POST …/wall_remove`, tool `X` "Remove wall"): walls
  within 0.6 m of the clicked line and within 25° of its direction are cut back to exactly that stretch
  (flat-ended strip, so pieces outside it stay); crossing walls are kept unless wholly inside the strip;
  the strip is added to the walkable area. The tool turns the walls layer on.
- On a copy of the laptop's C-B1, clicks at (29.6, 25.75) and (45.8, 26.2) removed 16.2 m (w50 and
  w51's court part); a court→hall edge that failed with EDGE_CROSSES_WALL now validates; graph parts
  5 → 4. Browser check (Playwright): X, two clicks, Add edge → "Saved. Floor is valid.", no console errors.
- Test: test_studio_remove_wall_cuts_only_the_stretch_and_joins_both_sides. Suite 164 passed; ruff clean.

## 2026-11-30 — FAST A and C blocks annotated: backup, export, repair

- User finished annotating A and C in Studio (B partly). Backup on the laptop:
  `studio_backups/FAST-campus-20261130T182545Z/` (25 MB, all JSON parse) with an as-annotated export
  (`export-as-annotated/`: venue.json zip + .turnmap). `studio_backups/` added to .gitignore.
- As annotated: 0 errors on all 14 floors; 376/400 random place-to-place routes found; C-F5 had 6 graph
  parts (stairs wing behind a door linked on one side; C503 suite inside with no path) and 14 rooms whose
  drawn door did not attach, C-F2 11.
- Causes: (1) the big room letters (A-G) printed in the C-50x/C-20x offices were read as walls (3-4.6 m per
  room) and blocked the room graph; (2) doors linked only to their room; (3) C-203C: the plan's wall between
  the passage and the office; (4) places kept OCR names after the user renamed rooms (Studio never synced
  them); (5) C-GF s19/s17 are stairwells, not rooms.
- New `studio/repair.py` (+ Studio `repair`, `POST …/repair`, Check tab "Repair floor"):
  `clear_walls_inside_drawn_rooms`, `join_loose_parts` (routing parts, validator rules, no edge along a wall
  or along a door's own line beyond 1 m), `sync_place_names`. `room_add` clears letters in the new room.
  Room graph: entry-node fallback (ADR-021 addendum). Editor: renaming a room renames its places.
- Applied to A and C on a copy of the backup: letters removed C-F5 66 (30.2 m), C-F2 44 (20.3 m), A-F2 1;
  joins: C-F5 8, C-B1 2, A-GF 1, A-F2 1, C-F1 1; stray nodes removed 4; places renamed 15 (rooms the user
  named) + 13 corrections read from the plan (C506/C507/C508, C-F2 washrooms, CALL Lab 3, Elevator, merged
  111-F / 111E and A-111C / A-111B, A-308, C-F5 Ladies Room); C-GF s19/s17 → stairs_or_lift.
- Result: every A and C floor one routing part, 0 errors; rooms needing a door 0 except C-GF s13 (Ladies'
  Washroom: no door visible on the plan — user to decide); 400/400 random routes; validate PASSED;
  25 links, 182/182 floor pairs, cross-floor 100/100 (49 step-free). C-503E/F had no route before.
- Left for the user: C-GF s13 door; C-F5 s29 (plan: Mens' Washroom) named "C-514" by the user; B block.
- Tests: tests/test_studio_repair.py (4). Suite 168 passed; ruff clean.

## 2026-12-02 — CI red since 15 Nov: OpenCV 5.1

- GitHub Actions failed on every push after 15 Nov (22 runs): `test_style_basic[doubleline]` gives 9 rooms
  instead of 7. Last green run used opencv-python-headless 5.0.0.93; red runs install 5.1.0.95.
  Reproduced locally by installing 5.1.0.95 (1 failed, 4 passed). Pinned `<5.1` in pyproject.toml.
- TODO: find which 5.1 change splits doubleline rooms (morphology/connected components) and lift the pin.

## 2026-12-04 — straight routes (zigzag through the triangle mesh)

- Routes zigzagged in open areas: the graph there is a triangle mesh, so a route can only follow its edges.
  Smoothing only our route output would not help the app (it routes on the package's edges).
- `studio.repair.add_straight_edges`: shortcut edges between corridor/junction nodes ≤ 15 m apart when the
  straight line stays walkable, crosses no wall, keeps clear of wall lines, and beats the graph's path by
  ≥ 8%; shortest first against the updated graph; ids `st*`, rebuilt each time. Applied in Studio export
  only, so hand-edited floor.json files are untouched. Doors/stairs/lifts/rooms unchanged.
- FAST copy, 60 destination pairs per floor: route length −11.5%, turns >20° 5012 → 3521 (−30%),
  0 validation errors on all 14 floors; ~0.1 s per floor. Suite 170 passed.

## 2026-12-05 — final validation on the hand-corrected FAST maps

- Laptop Studio project (all 14 floors hand-corrected), exported here; `turn-mapper validate`: PASSED,
  0 errors on 14/14. 386 rooms, 504 doors, 412 destinations, 3,231 nodes; links 19 stairs / 12 lifts /
  5 walkways. 182/182 floor pairs; 500/500 random destination routes (459/459 cross-floor), median 158 m,
  p90 272 m; step-free 303/500. Rooms without a door: B-GF 2, B-F2 4. Numbers written to the report
  (Table 7.x paragraph and executive summary).
- Supabase `turn-maps` (private bucket, sign-ups off, read policy for 3 UIDs, 66 objects, UTF-8 manifest);
  signed-out, key-only and public-URL requests refused. Firebase site still public until
  `firebase hosting:disable` is run on the laptop.

## 2026-12-06 — FAST screenshots removed from the public repository

- Removed 7 documentation figures that showed real FAST floors (docs/img: proto_A_GF, proto_B_F1,
  result_A-F1_overlay, result_B-F1_overlay, result_C-F3_routes, result_C-F4_routes, result_C-F5_overlay);
  the three results/inventory docs now carry a note instead. They remain in git history (not rewritten, so
  cited commit ids stay valid).
- `test_no_private_data_in_git` now also fails on any tracked image named after a FAST floor (A-GF, C-F3, …).
- Report: release tags still to be pushed from the laptop (PowerShell `bash` starts WSL, not Git Bash).
- Tags v0.1.0–v0.5.0 pushed from the laptop (PowerShell). GitHub made no tag events (more than three tags in
  one push), so release.yml was started on v0.5.0 with workflow_dispatch: run 47632058112 green; release
  "TURN-Mapper v0.5.0" with turn_mapper-0.5.0 wheel + sdist + turnmap-contract.zip. Report §9.4 and §7.3.5
  (Supabase details) updated.
- Firebase Hosting turn-maps disabled by the owner (6 Dec): manifest, floor and venue URLs now fail. Report wording updated (§7.3.5, §9.4, Table 9.6, Form 13).

## 2026-12-06 — B-block walkways re-attached; report figures from Studio

- The Studio project stores the level-2 drawing as floor id B-F1 and the level-1 drawing as B-F2 (the PDF has
  them in the other order; the owner set the levels by hand). The walkways still used the ids, so A level 1
  joined B level 2. Fixed in the laptop project (backup `project.before-walkway-fix-20261206.json`):
  A-F1/C-F1 <-> B-F2 (level 1), A-F2/C-F2 <-> B-F1 (level 2).
- Final check re-run (export -> validate -> 500 POI pairs, seed 2026): PASSED 14/14; 500/500 (459/459
  cross-floor); median 161 m (was 158), p90 269 m (was 272); step-free 303/500; links 19/12/5 unchanged.
  The unfixed copy reproduces the 5 Dec numbers exactly.
- Known: configs/venues/fast_isb.yaml still maps B-F1 to the level-2 image; fix with the FYP-2 rerun.
- Report figures 7.1–7.3, 7.5, 7.6 captured with Playwright from a copy of the Studio project (before =
  auto.json, after = floor.json); A-GF's automatic map came from a hybrid-segmenter Studio run.

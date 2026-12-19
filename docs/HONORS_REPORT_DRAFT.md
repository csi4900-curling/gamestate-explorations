# Reconstructing Curling Stone Trajectories and Board States from Split-Screen Broadcast Video

**Honors Project Technical Report (Updated with Frozen Unseen-Match & OOD Transfer Runs)**  
**Scope:** Left/right split-screen curling broadcasts (1080p primary target; 480p dual-sheet club OOD stress test)  
**Status:** Frozen unseen-match evaluation complete on `CHN–ITA` (`9e2159a54f1c`, commit `5c0b770`, 7 December 2026: **96/96 TP, 0 FP, 0 FN -> 100.0% precision, 100.0% recall, 100.0% F1, 0 direction errors** against 96 hand-labelled throws in `China_Italy_labels.csv`; 96/96 resolved boards, 6/6 scoring teams and 5/6 exact end scores from reconstructed boards alone, 11/12 exact OCR totals) and zero-shot out-of-distribution (OOD) transfer complete on 480p dual-sheet club footage `proxy_01.mp4` (`8339a8e26948`, commit `3617536`, 7 December 2026: **92.0% F1** on calibrated Sheet 2 against 58 human-labelled throws, 0 spillover from Sheet 1). Validation (`KOR–EST`) and development (`NOR–CZE`, `LAT–SCO`, `SVK–CZE`) records are preserved separately; `NOR–SWE` remains withdrawn due to a dead right camera panel. Independent centimetre-level metric position ground truth and physical identity-switch scoring remain open.

---

## Abstract

Broadcast curling footage looks deceptively simple: two static cameras pointed at two ends of an ice sheet, with red and yellow granite stones sliding between them. Turning that video into accurate, metric-coordinate stone trajectories and end-by-end board states turns out to be a hard systems problem. Stones are occluded by players and wheelchairs, travel direction reverses every end, low camera angles create strong height-dependent parallax, same-colour stones look nearly identical at 1080p split-screen scale, and 30 fps streams often hide a 5 Hz capture judder.

This report presents a single, versioned five-stage pipeline (`app-workbench`) built for left/right split-screen curling broadcasts. Rather than training a monolithic black-box model or tuning per-video scripts, we compose established upstream vision components: YOLOv8 (`stones_v4`), ByteTrack, OpenCLIP (`ViT-B-32`), OpenCV SIFT + similarity RANSAC, YOLOv8n-seg foreground masking, and RapidOCR: inside a deterministic geometry and state-reconstruction framework that **abstains explicitly** whenever visual evidence is insufficient. Because no independently validated learned rink-pose detector exists for this format, camera calibration is exposed as an explicit, source-hash-bound operator step rather than hidden behind fragile automatic heuristics.

Following an ablation-first reporting style, we document not only how each stage works in enough detail to reimplement from scratch, but also what each component contributed, which approaches failed (including CPU dense point tracking with CoTracker3 and early colour-mask spin estimators), and where our evidence stops. On the 14-minute Norway–Czechia (`NOR–CZE`) development interval, the pipeline detects 10 throws, produces trajectory observations for 10/10, and generates settled board-change proposals for 9/10 (leaving 1 throw explicitly unresolved due to two competing receiving tracks). On the `KOR–EST` validation match (122 human-labelled throws), the initial frozen run recovered 64/122 deliveries because the left hog-line crossing was occluded by players and wheelchairs; a validation-informed rebuild that promotes calibrated receiving-panel crossings recovered all 122. The first-run failure is preserved in §5.4, and the rebuild is reported as development evidence, not as independent transfer. Earlier sealed-test candidates (`LAT–SCO`, `SVK–CZE`) were reclassified as development evidence after exposing bugs that were fixed in code (§5.5–§5.6), and `NOR–SWE` was withdrawn after its right camera panel was measured frozen for 24.9 minutes (§5.6).

On a fresh, untouched **frozen unseen match** (`CHN–ITA`, job `9e2159a54f1c`, commit `5c0b770`, zero per-video code changes), one-to-one scoring against 96 human-labelled throws (`China_Italy_labels.csv`) achieved **100.0% precision, 100.0% recall, and 100.0% F1** (`96/96` TP, `0` FP, `0` FN, `0` direction errors: `48/48` left-panel and `48/48` right-panel). Downstream, the pipeline recovered all 6 ends (`16×6 = 96`), resolved 96/96 board-change proposals with 0 unresolved camera crossings, and matched the official scoreboard on **6/6 scoring teams** and **5/6 exact end scores** (`11–2` vs. official `12–2`, off by 1 stone in End 4) purely from reconstructed stone positions and OpenCLIP handle colours (zero OCR input), while independent scoreboard OCR matched 11/12 team totals with 0 misreads (§5.3). On a **zero-shot out-of-distribution (OOD) club transfer** test (`proxy_01.mp4`, job `8339a8e26948`, commit `3617536`: 854×480 @ 15 fps, dual simultaneous sheets, diagonal club cameras), the pipeline achieved **92.0% F1** (`89.7%` recall, `94.5%` precision, `29/29` Right-to-Left recall, and `0` cross-sheet spillover) against 58 human-labelled throws on the calibrated sheet, while explicitly flagging downstream degradation (`39/55` resolved boards, `16/55` `unresolved`) at 480p oblique resolution (§5.3). Independent centimetre-level trajectory ground truth and physical identity-switch scoring remain unmeasured.

---

## 1. Introduction & Problem Framing

### 1.1 Why Split-Screen Curling Video Is Harder Than It Looks

A standard left/right split-screen curling broadcast shows both ends of a 34.747 m (tee-to-tee) ice sheet side by side in a single 1920×1080 frame: the left panel (960×1080) views one house, and the right panel (960×1080) views the opposite house. Six practical realities make naive tracking pipelines fail on this format:

1. **Direction flips every end.** Neither panel is permanently the "departure" or "receiving" camera. In odd ends stones leave the left panel and arrive in the right; in even ends they reverse.
2. **Perspective parallax breaks flat homographies.** A curling stone is not painted on the ice. Its body centre sits roughly 6.8 cm above the ice and its coloured cap sits at 13.6 cm. From a shallow overhead/end-wall broadcast angle, projecting a stone's image centre straight onto the ice plane shifts its apparent position backward by tens of centimetres.
3. **Stones disappear and swap identities.** Sweepers, throwers, and wheelchairs routinely cross in front of stones. At 5 Hz sampling, when a moving stone hits a stationary stone and transfers its momentum, a standard constant-velocity tracker naturally keeps the incoming ID on the newly launched stone and swaps the two identities.
4. **Identical-looking objects.** Up to eight red and eight yellow stones can occupy a house simultaneously. At split-screen resolution, handle numbers are unreadable, so tracker IDs alone do not establish physical identity across occlusions or across the mid-ice camera gap.
5. **Camera drift and framing shifts.** Even "fixed" broadcast cameras undergo slight zoom, pan, or vibration, and foreground people corrupt naive image-alignment features.
6. **Most of a match is idle.** A full 8- or 10-end game lasts 2–3 hours, but active stone motion occurs in bursts of ~20–30 seconds per throw. Running expensive per-frame registration on every frame wastes hours of compute.

### 1.2 Design Philosophy

Four engineering rules shaped the architecture:

- **Reuse maintained upstream components where possible.** Detection (YOLOv8), multi-object tracking (ByteTrack), colour classification (OpenCLIP), person masking (YOLOv8n-seg), feature registration (OpenCV SIFT/RANSAC), and scoreboard reading (RapidOCR) are all pinned upstream implementations. Custom code is reserved for curling-specific geometry, cross-view association, collision physics, and provenance tracking.
- **One pipeline, zero per-video code branches.** Every recording passes through the same entry point (`./curling-workbench`) and versioned configuration. When a step requires human input (camera calibration), it is exposed as an immutable, hashed operator record: never hidden in a recording-specific script.
- **Fail explicitly instead of guessing.** Missing camera alignment produces an explicit geometry gap, not a silently hallucinated coordinate. Two competing receiving tracks produce an `unresolved` throw result, not a coin flip. Unreadable scoreboard cells remain `unknown`, never `0`.
- **Separate measurements from inferences.** Observed pixels, height-corrected metric positions, provisional cross-view links, and model-inferred quantities are stored with distinct provenance fields.

### 1.3 Acceptance Contract & Provisional Targets

The system targets six user-visible outputs defined in [docs/LEFT_RIGHT_REQUIREMENTS.md](LEFT_RIGHT_REQUIREMENTS.md):

1. **Throw events** with observed passage/stop evidence (never mislabeling a hog-line crossing as exact release time when release is occluded).
2. **Persistent stone observations** with explicit ambiguity and swap-repair provenance.
3. **Timestamped rink-coordinate trajectories** with explicit gaps.
4. **Before/after board states** and radial house scoring.
5. **End segmentation & match score** comparing board-derived points against OCR scoreboard readings.
6. **Time-based kinematics** (speed and lateral curl on continuous calibrated intervals), with spin/revolutions treated strictly as a secondary, separately labelled research probe.

The provisional engineering accuracy targets agreed upon for position error are **10 cm median error** and **25 cm 95th-percentile (p95) error** against independent metric ground truth. **These are acceptance targets, not measured performance.**

---

## 2. System Overview

The public application (`./curling-workbench`, serving `http://127.0.0.1:8766`) snapshots the executable `prototype/` tree into the job directory with SHA-256 hashes before each run (45 files: 40 Python modules, 2 JS files, 2 HTML UIs, and 1 tracker YAML) and executes **five sequential stages**:

```mermaid
flowchart TD
    V["1080p Split-Screen MP4 + Operator Calibration Bundle"] --> S1
    subgraph S1["Stage 1: observations (learned_event_pipeline.py)"]
        P0["Source integrity scan<br/>Frozen-panel detection (frozen_panel.py)"]
        P1["Pass 1 (Intel iGPU / OpenVINO, 5 Hz)<br/>YOLOv8 stones_v4 + ByteTrack + Dual-Hog Scheduling"]
        P2["Pass 2 (CPU)<br/>1 Hz Background Probe + Active-Window SIFT Registration<br/>+ YOLOv8n-seg Foreground Mask + Height-Corrected Projection<br/>+ 20 s RapidOCR Scoreboard Polling"]
        P0 --> P1
        P1 --> P2
    end
    S1 --> S2["Stage 2: stone_colours (track_colours.py)<br/>GOP-Aware Sequential Decoding + OpenCLIP ViT-B-32 (Red vs Yellow)"]
    S2 --> S3["Stage 3: trajectories (product_pipeline.py --stage assemble)<br/>Calibrated Dual-Panel Hog Crossings + Cross-View Handoff<br/>+ Shared-Rink Transform + Quiet-Board Trajectory Trimming"]
    S3 --> S4["Stage 4: boards (product_pipeline.py --stage boards)<br/>Before/After Boards + Hard-Sphere Collision Swap Repair<br/>+ Radial House Scoring + End/OCR Score & Rock-Pair Analytics<br/>+ Secondary Crop-Period Spin Probe"]
    S4 --> S5["Stage 5: report (product_pipeline.py --stage finish)<br/>Summary JSON + Calibration Evidence Viewer + Synchronized HTML Viewers"]
```

### Component Inventory & Provenance

| Stage | Component | Type | Exact Model / Algorithm | Key Output |
| :--- | :--- | :--- | :--- | :--- |
| Setup | Camera Calibration | **Operator input** + classical pinhole | 7-DOF regulation rink template or direct 4-point outer-ring + hog homography (`rink_template.py`) | Immutable, hashed camera pose & homography |
| 1 (pre-pass) | Source Integrity | **Deterministic rules** | Per-panel ten-second frame-change scan (`frozen_panel.py`) | Diagnostic static-interval report in summary (`excluded_from_observations: false` as of `5c0b770`, §5.6) |
| 1 (Pass 1) | Stone Detection | **Learned model** | YOLOv8 (`stones_v4`, OpenVINO Intel GPU, conf `0.1`, 5 Hz) | Per-frame bounding boxes |
| 1 (Pass 1) | Multi-Object Tracking | **Upstream tracker** | ByteTrack (`bytetrack-5hz.yaml`, 3.0 s buffer) | Within-panel track IDs |
| 1 (Pass 2) | Foreground Masking | **Learned model** | YOLOv8n-seg (`yolov8n-seg.pt`, SHA-256 pinned) | Person/wheelchair exclusion mask |
| 1 (Pass 2) | Camera Registration | **Classical vision** | OpenCV SIFT + similarity RANSAC + 20% held-out gate | Frame-to-reference similarity matrix `A` |
| 1 (Pass 2) | Height Localization | **Classical geometry** | Conditional pinhole plane shift (`0.068 m` / `0.136 m`) | Height-adjusted local rink `(x, y)` in metres |
| 1 (Pass 2) | Scoreboard Reading | **Learned OCR** | RapidOCR (20 s polling, upper-right crop) | Raw OCR tokens & team totals (or `unknown`) |
| 2 | Stone Colour | **Learned VLM** | OpenCLIP `ViT-B-32` (`laion2b_s34b_b79k`, zero-shot) | Per-track timestamped `red` / `yellow` samples |
| 3 | Event & Handoff | **Deterministic rules** | Metric hog crossings (`±6.401 m`), same-crossing tolerance, temporal/colour pairing | Unified throws & shared-rink trajectories |
| 4 | Boards & Collisions | **Physics / rules** | Sliding-window quiet settle + hard-sphere swap repair | Before/after boards, points lying, kinematics |
| 4 (Probe) | Spin / Revolutions | **Development probe** | Registered crop-period autocorrelation (`throw_revolutions.py`) | Period estimate (`physical_revolutions: null`) |

---

## 3. Stage-by-Stage Technical Walkthrough

This section explains each stage in plain terms first, followed by the exact mathematical definitions and configuration parameters needed to reimplement it.

### 3.1 Explicit Camera Calibration & Height-Aware Projection

#### Why We Made Calibration Explicit
Early experiments attempted to fit rink homographies automatically from detected house rings and lines. In practice, players, stones, glare, and partial cropping of the rings made automatic calibration brittle across venues. Following the explicit calibration protocol adopted on 9 November 2026, the operator aligns a connected regulation rink template (12-foot, 8-foot, and 4-foot rings of radii `1.829 m`, `1.219 m`, `0.610 m`, plus the hog line at `±6.401 m` from the tee) onto one clear reference frame per panel.

#### Exact 7-DOF Camera Model (`prototype/rink_template.py`)
Rather than letting an operator drag four arbitrary corners into an impossible 3D geometry, the template is parameterized as a physical pinhole camera with seven bounded controls:
- Camera position $\mathbf{C} = (x_{\text{cam}}, d_{\text{cam}}, h_{\text{cam}})$ in metres, with $x_{\text{cam}} \in [-30, 30]$, distance $d_{\text{cam}} \in [2, 150]$, height $h_{\text{cam}} \in [0.5, 30]$.
- Focal length $f \in [200, 50000]$ pixels, principal point fixed at the panel centre $(480, 540)$ for left or $(1440, 540)$ for right, square pixels, zero skew, no lens distortion.
- Camera-axis rotations: yaw $\in [-45^\circ, 45^\circ]$, pitch $\in [-45^\circ, 45^\circ]$, roll $\in [-60^\circ, 60^\circ]$.

The camera looks from $\mathbf{C}$ toward the origin (the tee) and applies Rodrigues rotations in order (yaw, pitch, roll) to form rotation matrix $\mathbf{R}$ and projection matrix $\mathbf{P} = \mathbf{K}[\mathbf{R} \mid -\mathbf{R}\mathbf{C}]$. The ice-plane ($z = 0$) homography is simply the $3 \times 3$ submatrix $\mathbf{H}_{\text{plane}} = \mathbf{P}_{:, [0, 1, 3]}$, with inverse $\mathbf{H} = \mathbf{H}_{\text{plane}}^{-1}$ mapping image pixels to local rink metres.

A subtle UI problem arose when operators adjusted the distant hog line: tweaking focal length or pitch to align the hog line slightly shifted the already-aligned house rings. `edit_hog_handle()` solves this with constrained nonlinear optimization (`scipy.optimize`): it moves the projected hog-line handle toward the operator's cursor while enforcing symmetric normal-distance constraints on 181 sampled points per ring so the visible ellipses cannot drift by more than a user-specified pixel bound (`0.1–12 px`), and verifies the final result against exact OpenCV closest-ellipse distances on 721 points per ring.

**Direct 4-point outer-ring + hog homography mode (`3617536`).** For oblique or non-standard club cameras (such as the diagonal dual-sheet setup in `proxy_01.mp4`) where the bounded 7-DOF broadcast template is too restrictive, commit `3617536` added an alternative direct calibration mode in `rink_template.py` and `calibration_template.js`. The operator places four direct handles (outer 12-foot ring cardinal landmarks plus a hog-line anchor) to define the ice-plane homography directly, paired with an unconstrained pinhole fit so height-shifted stone projection remains available while preserving the same hashed calibration record schema.

#### Per-Frame Camera Registration (`prototype/calibrated_camera_geometry.py`)
Once confirmed, the reference frame's calibration is **never refitted** to stone paths or rings. Instead, each observed frame is aligned back to the reference frame via a 4-DOF image similarity transform (rotation, uniform scale, translation) using OpenCV SIFT and RANSAC:

1. **Per-panel feature extraction:** Left and right 960×1080 panels are extracted independently (so a textured receiving panel cannot starve the departure panel of its SIFT feature budget). An HSV ice-and-markings mask retains bright/low-saturation and blue-ring pixels (`V > 110` and `S < 110` or `85 < H < 135`).
2. **Fast pass with full-resolution fallback:** To keep CPU runtime practical, the pipeline first runs a fast pass at `registration_fast_scale = 0.5` with `1200` SIFT features per panel in parallel across 2 threads (`ThreadPoolExecutor`). If the fast pass fails any gate, it falls back to full 1080p resolution with `1800` features and runs a pinned `YOLOv8n-seg` person segmenter (`camera_foreground.py`) to mask out players and wheelchairs before SIFT extraction.
3. **Deterministic held-out verification gate:** Matched SIFT descriptors (Lowe's ratio `< 0.7`) are split deterministically by pixel coordinates: any keypoint satisfying `(int(x*8) + int(y*8)) % 5 == 0` (~20%) is **withheld** from RANSAC fitting. `cv2.estimateAffinePartial2D` (`ransacReprojThreshold = 4.5 px`, `maxIters = 2000`, `confidence = 0.995`) is fitted only on the remaining 80%. A frame is accepted (`source_calibration_registered`) **only if all five gates pass**:
   - At least `12` unique fit inliers;
   - At least `4` held-out matches;
   - Inlier horizontal span $\ge 25\%$ of panel width (`240 px`) and vertical span $\ge 12\%$ of panel height (`129.6 px`);
   - At least `50%` of held-out matches reproject within `4.5 px` at 1080p;
   - Positive determinant $\det(\mathbf{A}_{[:2,:2]}) > 0$.

If any gate fails, the frame is marked `alignment_unverified` and produces an explicit geometry gap.

#### Height-Adjusted Stone Localization (`prototype/body_localization.py`)
Projecting a stone's bounding-box centre onto the $z = 0$ ice plane introduces systematic radial bias because the stone's body centre sits at $h = 0.068\text{ m}$ (and its coloured cap at $h = 0.136\text{ m}$). Given the camera's projection matrix $\mathbf{P} = [\mathbf{p}_1, \mathbf{p}_2, \mathbf{p}_3, \mathbf{p}_4]$, a point at height $h$ above the ice projects via the shifted planar matrix:

$$\mathbf{M}_h = [\mathbf{p}_1,\; \mathbf{p}_2,\; \mathbf{p}_4 + h\,\mathbf{p}_3]$$

Inverting $\mathbf{M}_h$ maps the stone's image pixel directly onto the horizontal plane at height $h$, removing perspective parallax under the pinhole model. When the camera moves by an accepted similarity transform $\mathbf{A}$, the reference camera is transported via $\mathbf{P}' = \mathbf{A}\mathbf{P}$ rather than re-estimating focal length on noisy frames. Alongside every projected coordinate, the pipeline computes a one-at-a-time sensitivity indicator by perturbing feature height by $\pm 2\text{ cm}$ (and, for non-template homographies, pixel aspect by $\pm 10\%$ and principal point by $\pm 5\%$). Clipped boxes touching panel borders are flagged by `stone_measurement.py` (`body_point_support`) so truncated detections do not corrupt metric coordinates.

---

### 3.2 Stage 1: Two-Pass Detection, Tracking & Scheduled Geometry

Running SIFT registration on every frame of a 2-hour video at 5 Hz would require ~36,000 full-frame registrations. `learned_event_pipeline.py` splits Stage 1 into two passes:

- **Pass 1, Dense Detection & Tracking (5 Hz, Intel iGPU via OpenVINO):**
  - Runs the single-class YOLOv8 stone detector (`stones_v4_openvino_model`, exported from `stones_v4.pt`) at `5 Hz` (`0.2 s` step) with low confidence threshold `0.1` so small, distant, or partially occluded stones are not dropped prematurely.
  - Feeds detections into upstream **ByteTrack** (`prototype/config/bytetrack-5hz.yaml`):
    - `track_high_thresh: 0.25`, `track_low_thresh: 0.1`, `new_track_thresh: 0.25`
    - `track_buffer: 15` frames (`15 × 0.2 s = 3.0 s` occlusion memory, matching 30 frames at 10 Hz)
    - `match_thresh: 0.85` (slightly wider than the 10 Hz default of `0.80` to accommodate `0.2 s` displacement on fast-moving stones)
    - `fuse_score: True`
  - Watches for stone tracks crossing the calibrated hog lines to build an **active-event schedule**.
  - Execution uses explicit Intel OpenVINO GPU inference with a pinned local OpenCL runtime (`workbench.json`); there is no silent CPU fallback.

- **Pass 2, Scheduled Geometry & Scoreboard Polling (CPU):**
  - Uses `geometry_schedule.mode = "two_pass_probe_v1"`: runs camera registration at `1.0 Hz` during idle periods (to monitor board state and camera stability), and ramps up to full `5 Hz` registration inside active throw windows spanning `18.0 s` before to `35.0 s` after each scheduled crossing.
  - Polls the upper-right scoreboard region (`[0.5, 0.0, 1.0, 0.5]` normalized) every `20 s` using **RapidOCR** (`scoreboard_observation.py`, `score_grid.py`). Raw OCR tokens are retained; unreadable or conflicting digits remain `unknown`.

---

### 3.3 Stage 2: Unified Zero-Shot Stone Colour Classification

Hand-tuned HSV colour thresholds fail across venues because arena lighting, ice reflections, and white-balance shifts make yellow handles look orange or red handles look brown. Instead, Stage 2 (`track_colours.py`, `stone_colour_model.py`) uses a local-cached **OpenCLIP `ViT-B-32`** (`laion2b_s34b_b79k`) vision-language model with zero-shot text prompts:

- `"a photo of a curling stone with a red handle"`
- `"a photo of a curling stone with a yellow handle"`

To avoid random-seek overhead on large 1080p MP4 files, `track_colours.py` collects sample frame indices across all tracked stones and decodes them in sequential 180-frame GOP-aware batches. Every sample stores its timestamp and prediction separately rather than collapsing a track to one global colour. This matters downstream: if a tracker swaps stones during a collision, looking up a stone's colour *before* the collision (`not_after=True`) prevents post-collision crops from corrupting its pre-throw identity.

**Honest limitation:** Because this is a two-way cosine-similarity ranking between red and yellow prompts, it **cannot abstain** on non-stone crops or mixed-colour clusters (see Section 4.2).

---

### 3.4 Stage 3: Bidirectional Hog Crossings, Cross-View Handoff & Shared-Rink Trajectories

Stage 3 (`product_pipeline.py --stage assemble`, `directional_event_aggregate.py`, `directional_handoff.py`) turns raw per-panel tracks into unified throw events in shared rink coordinates:

1. **Stationary-panel geometry backfill:** When a panel's registration was skipped during an inactive interval (`geometry_skipped_inactive_interval`), `backfill_stationary_panel_geometry()` projects stationary detections using the nearest verified homography within `max_gap_s = 15.0 s` (never crossing a calibration-ID boundary), explicitly tagging those coordinates as backfilled (`geometry_backfilled: true`). (In the earlier `5c0b770` frozen run, backfill also covered 12 `alignment_unverified` samples on `CHN–ITA`; post-audit hardening restricts backfill strictly to scheduled inactive skips so failed SIFT registrations remain explicit gaps.)
2. **Calibrated metric hog crossings (`metric_crossings`):** Rather than relying on raw pixel lines, stone tracks are normalized against each panel's calibrated hog line (`left: y = -6.401 m`, `right: y = +6.401 m`, sheet half-width `2.375 m`). Crossing direction in local rink coordinates directly identifies the role: moving away from the house is a `departure`; moving toward the house is a `receiving` crossing. If a continuous image track suffers a brief geometry-only gap (`<= 4.5 s`), its last mapped position is preserved across the gap so the crossing is not missed. The crossing detector currently emits at most one crossing per `(line, tracker_id)` pair for the whole run, with no time bound and no suppression record; that limit is unfixed (§5.7).
3. **Same-crossing tolerance:** One crossing is observed twice, because the image-space event line is static and uses the raw box centre while the calibrated engine follows the per-frame registration and a height-adjusted position. A same-panel, same-tracker crossing within `SAME_CROSSING_TOLERANCE_S = 15.0 s` is treated as the same crossing and stays claimed by the pixel event; beyond that the tracker ID has been reused and the crossing belongs to a different stone. The bound was chosen from measurement: across 1,580 same-panel same-tracker pairs in the saved runs the offset is at most 10 s, the only genuinely different crossing was 536 s away, and the band between is empty.
4. **Unclaimed crossing promotion & flicker filtering:** Unclaimed calibrated receiving hog crossings are promoted to throw candidates (`M000xx`) so a throw whose departure was occluded still enters the match record; unclaimed calibrated departure crossings with no opposite-panel receiving event within the association window (`[3.0, 35.0] s`) are promoted the same way (`D000xx`), so a delivery leaving the panel without the pixel line is not left without a throw. Unconfirmed pixel-line flickers lasting `<= 2` frames are discarded.
5. **Bidirectional cross-view handoff:** Opposite-panel departures and receiving tracks are paired using temporal ordering, plausible transit time, and colour consistency. Two targeted recovery passes handle common curling edge cases:
   - **Short-of-hog (hogged) stones (`resolve_short_receiving_approaches`):** If a departure has no receiving hog crossing, the pipeline searches the opposite panel within `35.0 s` for a unique track arriving from far ice (`|y| >= hog + 2.0 m`), travelling at least `4.0 m` toward the house, and stopping within `1.5 m` of the hog line inside sheet width.
   - **Post-hog occluded departures (`resolve_post_hog_departures`):** Symmetrically links an unresolved receiving crossing to a unique departure track emerging past hog-line occlusion.
   - **Competing hypotheses survive:** Whenever two receiving tracks could plausibly match a departure (e.g., `L00002` in `NOR–CZE`), neither is silently discarded; the ambiguity is preserved explicitly.
6. **Shared-rink coordinate transform & far-field trimming:** Local panel coordinates are mapped into a single sheet coordinate frame (`rink_coordinates.py`, `TEE_DISTANCE_M = 34.747 m`). When both cameras briefly observe the same stone near mid-ice, `trim_far_field_overlap()` trims redundant far-field extrapolation tails beyond `17.5 m` from the departure tee once the receiving camera has near-field observations.

---

### 3.5 Stage 4: Per-Throw Boards, Collision ID-Swap Repair & Match Analytics

Stage 4 (`product_pipeline.py --stage boards`) reconstructs what actually happened on the ice for each throw.

#### Quiet-Board Settle Detection (`throw_effect.py`)
A receiving track does not stop when the stone stops: ByteTrack keeps tracking the resting stone until the next throw arrives or players clear the house. Naive velocity thresholds oscillate on pixel jitter. `quiet_interval()` solves this deterministically:
- Slide a `2.0 s` window forward from arrival in `0.5 s` steps (bounded by the next throw's crossing time).
- Split each window into two `1.0 s` halves (`>= 3` mapped samples per half).
- Compute the median `(x, y)` position of every in-play stone (between the hog line and back line, `|x| <= 2.375 m`, `-(house_radius + stone_radius) <= along <= |hog_y|`) in each half.
- The **earliest** window where no in-play stone (nor the delivered stone) moves by more than `0.05 m` between halves is chosen as the settled interval, with a `3.0 s` trailing tail (`quiet_tail_s = 3.0 s`).
- Choosing the *earliest* quiet window guarantees that later stone clearing or sweeping cannot pull the settled board later in time. If the delivered stone exits the house leaving an empty board, the window is still accepted provided camera registration supports both halves.

**Arrival anchor and struck-stone rejection.** The window is anchored at the delivered stone's arrival for *this* event, not at the first time its tracker ID was ever seen: tracker IDs are reused, so an ID first seen minutes earlier would drag the whole before/settle window away from the throw. A genuine delivery is first seen at most 14.8 s before its own crossing across the saved runs, so only a longer lead is re-anchored (`arrival_anchor_max_lead_s = 30.0 s`, chosen from that measurement). A tracker that shows a quiet window of in-play rest immediately before the event is a stone that was struck, not a delivery: the throw returns `unresolved` with reason `delivered_stone_already_in_play_before_event` instead of scoring the struck stone as a delivery and giving it a rock slot.

#### Hard-Sphere Collision ID-Swap Repair (`repair_collision_swaps`)
At 5 Hz, when an incoming stone hits a resting stone head-on, the resting stone shoots forward along the incoming velocity vector while the incoming stone stops near the impact point. ByteTrack's constant-velocity Kalman filter naturally assigns the incoming track ID to the struck stone and vice versa.

We repair these swaps using a simple physical invariant: **two rigid granite stones cannot pass through each other**. Between consecutive timestamps $t_{\text{prev}}$ and $t_{\text{cur}}$ ($\Delta t \le 0.65\text{ s}$) for any two tracks $a, b$ coming within $5 R_{\text{stone}}$ (`0.695 m`):

$$d_{\text{unswapped}} = \|a_{\text{prev}} - a_{\text{cur}}\| + \|b_{\text{prev}} - b_{\text{cur}}\|, \qquad d_{\text{swapped}} = \|a_{\text{prev}} - b_{\text{cur}}\| + \|b_{\text{prev}} - a_{\text{cur}}\|$$

If swapping their tails from $t_{\text{cur}}$ onward strictly reduces total step distance (`d_swapped < 0.75 * d_unswapped` and saving `>= 0.15 m`), the repair triggers under one of two provenance tiers:
1. **Opposite-colour + kinematic confirmation (`opposite_colour_and_kinematic_collision_swap`):** Both tracks had opposite pre-impact OpenCLIP colours and at least one track's post-impact colour flipped to match the other (with neither keeping its original colour).
2. **Same-colour / kinematic-only fallback (`kinematic_collision_swap_unverified`):** Stricter geometric gate requiring `d_swapped < 0.50 * d_unswapped`, saving `>= 0.30 m`, and at least one stone moving `>= 2 R_stone` (`0.278 m`) in that step, with no colour contradiction.

Both trajectory tails and post-impact colour samples are swapped together, and every repair is logged with full provenance.

#### Scoring, End Segmentation, Kinematics & Spin Probe
- **Radial house scoring (`house_points.py`):** Computes exact Euclidean distance from the tee `(0, 0)` for all settled stones within `house_radius_m + stone_radius_m` (`1.829 + 0.139 = 1.968 m`). Counts stones of the closest colour strictly closer than the opponent's closest stone. **Abstains** if any in-house stone lacks a colour classification.
- **End segmentation (`match_score_and_rocks.py`):** Groups chronological throws into ends by detecting sustained direction reversals (`left_to_right` vs `right_to_left`). Isolated single-throw direction glitches are smoothed: a reversal is confirmed only if the next known throw matches the new direction, or the current end already has `>= 10` throws (or `>= 4` at clip end). End-of-end board scores are displayed side by side with the latest OCR scoreboard reading.
- **Kinematics & rock pairs:** On continuous calibrated receiving segments prior to settle (`>= 4` samples, `dt > 0.3 s`), computes mean speed (`chord / dt`) and signed lateral curl (perpendicular deviation of the final point from the initial `1.0 s` heading ray). Summarizes throws by rule-based delivery order (`1–2 Lead`, `3–4 Second`, `5–6 Third`, `7–8 Fourth/Skip`), explicitly noting that handle numbers are unreadable.
- **Secondary spin probe (`throw_revolutions.py`):** Registers stone crops onto the cap rim and granite band (removing the 5 Hz stream judder), computes lag-based crop self-similarity to find the full-turn period, and renders a filmstrip. Because only ~1.2–1.7 turns are typically visible in the sending view, `physical_revolutions` is always kept `null` and any constant-rate whole-throw extrapolation is separately labelled.

---

## 4. Component Contributions, Ablations & Development Regressions

Every number in this section is traced to preserved artifacts in this repository. **Provenance rule:** development and assistant-annotated component checks are explicitly labelled as such and are **not** presented as independent test-set accuracy.

### 4.1 Detector Head Ablation: NMS-Free End-to-End vs. Conventional + Upstream NMS

The fine-tuned `stones_v4` checkpoint defaults to an end-to-end NMS-free YOLO head, which occasionally emits duplicate boxes on a single stone. Upstream Ultralytics also supports `end2end=False` (conventional head + standard NMS at IoU `0.7`). Paired evaluation on the same 10 assistant-annotated `640×360` development frames (`conf = 0.1`, input size `1280`; evidence in `validation/full-match-development-2026-10-23/detector-head-labelled-comparison/`):

| Detector Head Variant | Object Hits | Duplicate / Extra Boxes | Misses | Ignored Parked-Region Boxes | Median CPU Call Time* |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Default end-to-end (NMS-free) | 24 / 24 | **4** | 0 | 23 | 2.65 s |
| Conventional + upstream NMS (IoU 0.7) | 24 / 24 | **0** | 0 | 22 | 2.38 s |

*\*Recorded under concurrent full-match CPU load; not an isolated hardware benchmark. Annotations are assistant-created centre-in-extent checks, not independent ground truth.*

**Takeaway:** Switching to upstream NMS eliminated all 4 duplicate-box extras without losing any labelled stone on the development set. In Stage 4 (`post_throw_state.py`), the workbench also applies upstream OpenCV NMS (`duplicate_nms_iou = 0.7`) on board observations.

### 4.2 Zero-Shot Colour Component Evaluation (OpenCLIP `ViT-B-32`)

To avoid venue-specific HSV tuning, we evaluated zero-shot OpenCLIP (`ViT-B-32 / laion2b_s34b_b79k`) on saved detector crops from development footage (`validation/full-match-development-2026-10-23/stone-colour-component/` and `stone-colour-two-panel-component/`):

| Evaluation Set | Readable Crops Matched | Ambiguous / Mixed Crops | Clean Single-Stone Boxes | Median CPU Latency* |
| :--- | :---: | :--- | :---: | :---: |
| Set 1 (10 receiving frames) | **24 / 24** (100%) | 0 | n/a | 0.62 s / crop |
| Set 2 (39 detector crops: 3 left, 36 right) | **37 / 37** (100%) | **2 / 39** (forced to `yellow`) | 10 / 39 | 0.25 s / crop |

*\*Measured concurrently with CoTracker CPU load.*

**Takeaway & honest defect:** OpenCLIP is highly accurate on readable single-handle crops without any training or HSV tuning, but two-way prompt ranking **does not abstain**: the 2 mixed-colour cluster crops in Set 2 were forced to `yellow`. Furthermore, only 10/39 crops in Set 2 were clean individual stones (many detector boxes covered parked/stored stone clusters), confirming that colour accuracy alone does not validate in-play stone counts or physical identity.

### 4.3 Tracking Backend Feasibility: Why We Rejected CPU CoTracker3 for Full Matches

Before committing to 5 Hz ByteTrack + calibrated geometry, we benchmarked dense point tracking with upstream **CoTracker3** on CPU (no CUDA GPU is available in the project environment). On a single **14-second** reversed-direction clip (`924–938 s`, `validation/full-match-development-2026-10-23/directional-reversed-public/attempt-0000/`):

| Metric | Measured Value (14 s clip) | Implication for 2-Hour Match |
| :--- | :---: | :--- |
| Total elapsed process time (with cached detections) | **1,938.13 s** (~32.3 min) | Unusable for full-match runs on CPU |
| Fresh CoTracker3 model time alone | **1,557.46 s** (~26.0 min) | ~111× slower than real time |

**Takeaway:** Dense point tracking on CPU is roughly two orders of magnitude too slow for full-match processing without CUDA acceleration, and point tracking still does not establish cross-camera physical identity. Replacing dense tracking with 5 Hz Intel iGPU YOLOv8 + ByteTrack + scheduled SIFT registration made full-match processing feasible on local hardware.

### 4.4 End-to-End Development Regression (`NOR–CZE`, 0–840 s)

On the 14-minute Norway–Czechia development interval (`0–840 s`, existing operator calibration), we tracked the contribution of two downstream improvements across preserved workbench jobs (`cc2bd6112d28` original, `c013b35e34c3` unchanged-code rebuild, `0008786502d1` endpoint/quiet-evidence rebuild):

| Pipeline Version | Detected Throws | Throws with Trajectory Observations | Throws with Settled Board Proposals | Unresolved Throws & Root Cause | `L00010` Displayed Receiving Samples |
| :--- | :---: | :---: | :---: | :--- | :---: |
| Earlier throw-effect output | 10 | 10 / 10 | 8 / 10 | `L00002` (2 competing receiving tracks), `L00004` (no moving→stationary transition) | 405 (through `768.2 s`, leaked post-throw motion) |
| + Board-level quiet-window fallback & display trimming (`0008786502d1`) | 10 | 10 / 10 | **9 / 10** | `L00002` only (explicitly retained as ambiguous) | **170** (through `744.7 s`; quiet `739.7–741.7 s` + `3 s` tail; 235 later samples trimmed from display) |

- **Runtime breakdown:** Full Stage 1 observations on this 14-minute interval took ~5 hours in an earlier full-scan run (`7108bd93d2fc`); rebuilding all downstream stages from cached observations took `465–474 s` (overlapping runs).
- **Evidence boundary:** These counts measure *output availability* on the 10 detected throws. Missed throws were not independently counted on this interval, and 3 throws checked against source frames were inspected by the developing agent with predictions visible (not independent ground truth).
- **Source caveat (6 December 2026):** This interval contains frozen stretches measured on the source: 208–309 s on both panels and 773–804 s on the left panel. Those runs predate frozen-panel detection, so their observations include frames from a held picture and their summaries do not record it (§5.6). The comparison between the pipeline versions above is unaffected, because every version saw the same observations.

### 4.5 Camera Registration Design Choices (Component-by-Component Role)

| Registration Component | Failure Mode It Solves | Behaviour When Violated |
| :--- | :--- | :--- |
| Separate per-panel SIFT budgets (`1800` / `1200`) | Textured receiving panel starves departure panel of keypoints | Both panels guaranteed independent feature budgets |
| HSV ice-and-ring mask + `YOLOv8n-seg` person mask | Moving sweepers/wheelchairs hijack RANSAC similarity fit | Foreground pixels zeroed out before SIFT extraction |
| Fast half-res parallel pass (`0.5×`, `1200` pts) → full-res fallback | Full-res SIFT + seg on every frame is too slow on CPU | Clean static frames pass fast; hard frames trigger full-res + seg |
| Deterministic 20% held-out correspondence gate | Overfitted similarity matrices pass fit-inlier checks | Frame rejected (`alignment_unverified`) if `< 50%` held-out within `4.5 px` |
| Spatial support gate (`>= 25%` width, `>= 12%` height) | Clustered keypoints on one banner produce wild extrapolation | Frame rejected (`alignment_unverified`), leaving an explicit gap |

### 4.6 Spin / Revolution Probe Ablation (`NOR–CZE`, 0–840 s)

Three approaches were tested on the 10 detected `NOR–CZE` throws (`research/revolutions-2026-11-12/README.md`):

| Method | Outcome | Diagnosis |
| :--- | :--- | :--- |
| `handle_phase.py` (second moments of colour mask) | **Failed** | Circular cap dominates second moments; handle orientation washed out |
| `spin_estimate.py` (colour-centroid loop + harmonic / ellipse fit) | **Failed** | Locks onto harmonics with ~1.4 cycles; centroid path is not a stable ellipse |
| `period_probe.py` v2 (unregistered crop self-similarity) | **Degraded** | Dominated by 5 Hz repeated-frame judder in the 30 fps broadcast stream |
| `period_probe.py` v3 (cap-rim registered crop self-similarity) | **Partial (sending only)** | **8/10** clear full-turn peaks (`2.87–4.67 s/turn`), **2/10** doubled from half-turn bump; only **1/8** clear in receiving view (`L00009`: `3.2 s` vs `2.87 s` sending) |

**Takeaway:** Registering crops on the cap rim removed the 5 Hz judder and made sending-view period estimation workable, but receiving-view visibility remains too low for whole-throw revolution counts. Rotation is never inferred from translational curl or RK4 integration (`physical_revolutions: null`).

---

## 5. Evaluation Protocol & Held-Out Test Results

### 5.1 Strict Data Split (Declared 17 November 2026; revised 6–7 December 2026)

To prevent overfitting thresholds or calibration choices to test footage, recordings were partitioned **before** running inference on any reserved match ([docs/PLAYBOOK_DELIVERY.md](PLAYBOOK_DELIVERY.md)). The split was revised on 6–7 December 2026 after earlier test candidates (`LAT–SCO`, `SVK–CZE`) exposed defects that were fixed in code and `NOR–SWE` was withdrawn for a dead camera panel; a fresh unseen broadcast match (`CHN–ITA`) was then run frozen on commit `5c0b770`, followed by a zero-shot out-of-distribution (OOD) club transfer test (`proxy_01.mp4`) on commit `3617536`.

| Match | Recording ID | Role | Status |
| :--- | :--- | :--- | :--- |
| Canada–Sweden 2024 | n/a | Development footage | Used during pipeline development; not a transfer test |
| Norway–Czechia (`NOR–CZE`, `0–840 s`) | n/a | Development regression | Used for throw-effect, quiet-window & spin development |
| Korea–Estonia (`KOR–EST`) | `XOHzOtu7zZA` | **Full-match validation** | 122 human labels (`f63b51d8-source-labels.json`); initial frozen run `a5aeed917bb2`, validation-informed rebuild `2edc016d7c2a`, and association-fix run `803997c6ef9e` complete (see §5.4) |
| Latvia–Scotland (`LAT–SCO`) | `une4sqv_M-8` | ~~Sealed final test~~ → **Development** | Run `2149e5d7c662` completed; its failures drove the December 2026 association and throw-effect fixes. **No longer usable as a sealed test** (§5.5) |
| Norway–Sweden (`NOR–SWE`) | `yov_SlMngJo` | ~~Reserved backup test~~ → **Withdrawn** | Right panel frozen 87–1581 s (24.9 min), a dead camera, not a held frame. Unusable as a full-match evaluation (§5.6) |
| Slovakia–Czechia (`SVK–CZE`) | `5wm-7rDUzgs` | ~~Sealed final test~~ → **Development** | Run `8f731a52a4e4` on 7 December 2026: observations and colours complete, trajectories failed on a frozen-panel join defect. Inspected during the repair, so it can no longer serve as a blinded test; rebuilt after the fix as `141636dffe01` (§5.6) |
| **China–Italy (`CHN–ITA`)** | `cad2123b...` | **Frozen unseen test** | Run `9e2159a54f1c` on commit `5c0b770` (7 December 2026); untouched frozen pipeline, zero per-video code changes. **96/96 TP, 0 FP, 0 FN (100.0% F1, 0 direction errors)** vs. `China_Italy_labels.csv`; 96/96 resolved boards, 6/6 scoring teams and 5/6 exact end scores from boards alone (§5.3) |
| **Club Dual-Sheet (`proxy_01.mp4`)** | `ace86e66...` | **Zero-shot OOD transfer test** | Run `8339a8e26948` on commit `3617536` (7 December 2026); 854×480 @ 15 fps, dual simultaneous club sheets, diagonal cameras, 58 human-labelled Sheet 2 throws. **92.0% F1** (89.7% recall, 94.5% precision, 0 spillover) (§5.3) |

### 5.2 Direction-Stratified Event Scoring Protocol

Declared prior to validation inference:
1. Match reference deliveries and predicted events **one-to-one** on the common source timeline *before* grouping by panel.
2. Report **per-panel** (left, right, unknown) and **pooled** (summed raw counts, never averaged percentages) TP, FP, FN, Precision, Recall, and timing error.
3. A wrong-side match remains an event match; direction errors are reported separately in a reference-by-predicted confusion table.
4. Annotate visibility from source video alone (`prototype/source_label_tool.html`, `predictions_visible: false`) and stratify release-visible vs. release-occluded throws.
5. **Why total throw count is not recall:** On continuous unedited sheet streams without replays, `(ends - 1) × 16 + final_end_throws` gives a clean denominator $N_{\text{true}}$ for throw counts, but comparing $N_{\text{pred}}$ to $N_{\text{true}}$ alone hides cancelling false positives (duplicate triggers, between-end stone clearing) and false negatives. True recall requires one-to-one matching against blinded timestamped labels (or, at minimum, an explicit FP/duplicate audit of predictions to back out $\widehat{\text{TP}} = \hat{P} \cdot N_{\text{pred}}$).

### 5.3 Held-Out Evaluation Results (`CHN–ITA` Frozen Test & `proxy_01.mp4` Zero-Shot OOD Transfer)

After `LAT–SCO` and `SVK–CZE` were reclassified as development evidence (§5.5–§5.6), the pipeline was frozen at commit `5c0b770` and evaluated untouched on a fresh 1080p unseen match (`CHN–ITA`, job `9e2159a54f1c`). Separately, to test generalization well outside the 1080p broadcast distribution, the pipeline (with the direct 4-point outer-ring + hog homography calibration UI added in commit `3617536`) was run zero-shot on 480p 15 fps dual-sheet diagonal club footage (`proxy_01.mp4`, job `8339a8e26948`) and scored against 58 human-labelled Sheet 2 deliveries.

#### Table 5.1: Frozen & OOD Run Provenance Checklist

| Match | Git Commit | Pipeline Spec SHA-256 | Detector Weights SHA-256 | Calibration Record IDs | Label / Ground-Truth Basis | Reviewer Blinded? | Total Wall Time |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :---: |
| `KOR–EST` (Val) | `ae2db12` | `4dfa3ef2…` | `58c310cf…` | `f77e3e3b963c` (explicit operator template) | `f63b51d8…` (122 human throw labels) | Yes (source-only) | Initial 30,033.8 s; rebuild 447.3 s downstream (observations reused) |
| `SVK–CZE` (dev, formerly test) | `a7e81ed` + uncommitted | profile `7c939eb0…` | `58c310cf…` | `796d129a6bd9` (explicit operator markings) | n/a (inspected during join repair) | No | 15,523 s obs, 676 s colours, 29 s failed traj; rebuild `141636dffe01` downstream |
| `LAT–SCO` (dev, formerly test) | n/a | n/a | n/a | n/a | n/a (development run `2149e5d7c662`) | No | 24,339 s |
| `NOR–SWE` (withdrawn) | n/a | n/a | n/a | n/a | Withdrawn: dead right panel 87–1581 s | n/a | n/a |
| **`CHN–ITA` (Frozen unseen test)** | **`5c0b770`** | `801c4234…` | `58c310cf…` | `69dd23d4eb33` (explicit operator template; bundle `a98f59ba…`) | `China_Italy_labels.csv` (SHA-256 `10b8ca18…`, 96 human throw labels) + official end-by-end scoreboard | Yes (source playhead labels; zero per-video edits) | **19,678.4 s** (~5.47 h, 3.05× real time) |
| **`proxy_01.mp4` (Zero-shot OOD)** | **`3617536`** | `8788de4c…` | `58c310cf…` | `3bb39fd729d3` (direct 4-point outer-ring + hog; bundle `98a73c44…`) | External human release-time CSV (`direction = B`, 58 Sheet 2 throws) | Yes (independent CSV) | **15,830.1 s** (~4.40 h, 2.08× real time) |

#### Table 5.2: Direction-Stratified Throw Event Detection (`CHN–ITA` Frozen Unseen Test, Job `9e2159a54f1c`, Commit `5c0b770`)

Scored strictly per the §5.2 protocol: optimal one-to-one matching (`linear_sum_assignment`) on the common source timeline *before* grouping by departure panel against 96 human playhead labels (`China_Italy_labels.csv`, SHA-256 `10b8ca18…`) at `±20 s` (identical at `±25 s` and `±30 s`, accounting for release-to-receiving-hog transit time):

| Departure Panel | Reference Throws ($N_{\text{true}}$) | Predictions ($N_{\text{pred}}$) | TP | FP | FN | Precision | Recall | F1 | Median Crossing−Label Offset (s) | Direction Errors |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Left panel (`direction = A`) | 48 | 48 | **48** | **0** | **0** | **100.0%** | **100.0%** | **100.0%** | `+10.61` (`0.14–15.76`) | **0** |
| Right panel (`direction = B`) | 48 | 48 | **48** | **0** | **0** | **100.0%** | **100.0%** | **100.0%** | `+13.09` (`0.43–17.95`) | **0** |
| Unknown | 0 | 0 | 0 | 0 | 0 | n/a | n/a | n/a | n/a | 0 |
| **Pooled (summed)** | **96** | **96** (`48 L + 47 M + 1 D`) | **96** | **0** | **0** | **100.0%** | **100.0%** | **100.0%** | **`+12.16`** (`0.14–17.95`) | **0** |

*(Note on offset semantics: human labels mark stone release; 95 of 96 predicted events are receiving-panel hog crossings arriving 10–18 s after release, while the single promoted departure event `D00001` is at `+0.43 s`. At a tighter `±15 s` window, 89/96 match and the remaining 7 receiving crossings fall between `15.46` and `17.95 s` after release.)*

#### Table 5.3: Frozen Unseen-Match End-by-End Board Reconstruction (`CHN–ITA`, Job `9e2159a54f1c`, Commit `5c0b770`)

`CHN–ITA` (`cad2123b1d5541e6bf0f3d599c0e9b01-source-1080p.mp4`, 1920×1080 @ 30 fps, 6,444.1 s) was run end-to-end without modifying any pipeline code or thresholds. Board-derived scores (`provisional_end_score_from_board`) are computed **strictly from reconstructed stone distances to the button plus OpenCLIP handle colours (zero OCR input)** and cross-checked independently against both the official match score and RapidOCR scoreboard readings (`result/score-and-rocks.json`):

| End | Direction | Detected Throws | Official End Score | Pipeline Board-Only End Score (Zero OCR) | Official Running Total | Pipeline Board Total | Independent OCR Total |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **End 1** | `left → right` | **16** | `CHN +4` | **`CHN +4`** (exact) | `4–0` | `4–0` | `4–0` |
| **End 2** | `right → left` | **16** | `CHN +2` | **`CHN +2`** (exact) | `6–0` | `6–0` | `6–0` |
| **End 3** | `left → right` | **16** | `ITA +2` | **`ITA +2`** (exact) | `6–2` | `6–2` | `6–2` |
| **End 4** | `right → left` | **16** | `CHN +3` | `CHN +2` (off by 1 stone) | `9–2` | `8–2` | `9–2` |
| **End 5** | `left → right` | **16** | `CHN +1` | **`CHN +1`** (exact) | `10–2` | `9–2` | `10–None` |
| **End 6** | `right → left` | **16** | `CHN +2` | **`CHN +2`** (exact) | `12–2` | `11–2` | `12–2` |
| **Match Total** | **6 / 6 ends** | **96** (`48 L + 47 M + 1 D`) | **CHN 12 – ITA 2** | **6/6 scoring teams, 5/6 exact end scores (`11–2`)** | `12–2` | `11–2` | **11/12 exact digits, 0 misreads** |

**Provenance boundary for `CHN–ITA`:** Per-throw event detection (`96/96` TP, `0` FP, `0` FN, `0` direction errors) and end-of-end board scoring (`6/6` scoring teams, `5/6` exact end scores with zero OCR) are both independently verified on an untouched frozen match. Centimetre-level metric position error against ground-truth ice coordinates and physical identity-switch rate remain unmeasured.

#### Table 5.4: Zero-Shot OOD Transfer Event Detection (`proxy_01.mp4`, Job `8339a8e26948`, Commit `3617536`)

`proxy_01.mp4` (`validation/ood-transfer-2026-12-07/proxy_01.mp4`, 854×480 @ 15 fps, 7,622.3 s) is an extreme out-of-distribution stress test: half resolution, half frame rate, diagonal club cameras, no readable scoreboard, and **two simultaneous curling sheets** visible in frame. Only Sheet 2 (`direction = B` in the independent human release-time CSV, 58 throws) was calibrated using the direct 4-point outer-ring + hog UI (`3bb39fd729d3`); Sheet 1 (`direction = A`, 61 throws) was left uncalibrated. Predictions were matched one-to-one at `±20 s` (identical at `±25 s`, accounting for release-to-hog transit time):

| Direction (Sheet 2, `direction = B`) | Reference Throws ($N_{\text{true}}$) | Predictions ($N_{\text{pred}}$) | TP | FP | FN | Precision | Recall | F1 | Cross-Sheet Spillover (Sheet 1) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Right → Left (`sheet = 2`) | 29 | n/a | **29** | n/a | **0** | n/a | **100.0%** | n/a | 0 |
| Left → Right (`sheet = 1`) | 29 | n/a | **23** | n/a | **6** | n/a | **79.3%** | n/a | 0 |
| **Pooled (Sheet 2 total)** | **58** | **55** (`51 L + 4 M`) | **52** | **3** | **6** | **94.5%** | **89.7%** | **92.0%** | **0** |

**Honest OOD breakdown (what transferred vs. what degraded):**
- **Transferred zero-shot:** Stone detection (`stones_v4`), SIFT camera registration (**99.995%** left, **100.00%** right), single-sheet lateral isolation (**0** spillover from 61 throws on neighboring Sheet 1), end segmentation (6/6 ends; all three Right-to-Left ends recovered `10/10` throws), and event detection (**92.0% F1**, 100% recall into the left panel).
- **Degraded under 480p oblique club geometry:** Downstream board-change completeness fell to **39/55 resolved (70.9%)**, with **16/55 explicitly marked `unresolved`** (all `missing_or_ambiguous_receiving_segment`, concentrated in the Left-to-Right ends 2, 4, and 6). Tiny stone crops at 480p degraded handle-colour classification, cross-view linking (only `9/55` unique camera links; `46/55` without a unique link), trajectory geometry coverage (`13,060 / 37,425` samples without geometry), and spin estimation (`0` period estimates), and some resolved boards missed stones. *(Note: an earlier 10-minute smoke clip `31403ee2627d` succeeded with 6 events, 3/6 resolved, and 100%/100% registration; an earlier full-match attempt `ea8414cf60ee` failed on a calibration seal check before `3617536`.)*

#### Table 5.5: Downstream Pipeline Coverage & Runtime (`CHN–ITA` Frozen Test vs. `proxy_01.mp4` OOD Transfer)

| Metric | `CHN–ITA` Frozen Test (`9e2159a54f1c`, 1080p) | `proxy_01.mp4` OOD (`8339a8e26948`, 480p) |
| :--- | :---: | :---: |
| Event candidates (`L` / `M` / `D`) | **96** (`48 L` / `47 M` / `1 D`) | **55** (`51 L` / `4 M` / `0 D`) |
| Unambiguous settled board proposals | **96 / 96 (100.0%)** (`0` unresolved) | **39 / 55 (70.9%)** (`16` unresolved) |
| Unresolved camera crossings / fragments | **0 / 0** | **0 / 0** |
| Camera registration rate (scheduled frames, left / right) | **98.84%** (`25,310/25,608` of `32,221` total) / **99.07%** (`25,370/25,608`) | **99.995%** (`19,478/19,479` of `38,112` total) / **100.00%** (`19,479/19,479`) |
| Trajectory samples (missing geometry) | `62,410` (`250` missing, **0.40%**, after `4,511` inactive-skip + `12` unverified backfills) | `37,425` (`13,060` missing, `34.9%`, `0` backfilled in `3617536`) |
| Events without a unique camera link | `7 / 96` | `46 / 55` |
| Hard-sphere collision swap repairs | `6` across `5` throws (`4` opposite-colour + kinematic, `2` kinematic-only) | `0` |
| Board score vs. official / OCR | **6/6** scoring teams, **5/6** exact end scores (`11–2` vs `12–2`); OCR `11/12` exact | No scoreboard in frame (Ends 1, 3, 5 resolved `YEL +4` each; Ends 2, 4, 6 had unresolved final throws; `3617536` fell back to mid-end boards yielding `RED 4 – YEL 14`; post-audit fix marks them `incomplete_final_throw_unresolved`) |
| Frozen-panel probe (`excluded_from_observations: false`) | `9` intervals flagged (diagnostic only) | `23` intervals flagged (`17` left, `6` right; diagnostic only) |
| Stage wall times (Obs / Colours / Traj / Boards / Report) | `18,698.2` / `658.0` / `89.1` / `228.8` / `4.2 s` (**19,678.4 s** total) | `14,240.3` / `1,368.6` / `138.3` / `81.4` / `1.6 s` (**15,830.1 s** total) |

### 5.4 Validation Results: KOR–EST (not a sealed test)

KOR–EST was reserved for validation, not for the final blind test. The initial frozen run is preserved separately from the later repair so that the first failure remains visible.

#### Table 5.6: KOR–EST Validation Results

| Metric | Initial frozen run (`a5aeed917bb2`) | Validation-informed rebuild (`2edc016d7c2a`) |
| :--- | :---: | :---: |
| Human source labels | 122 throws / 8 ends | 122 throws / 8 ends |
| Event candidates | 65 | 122 (65 primary + 57 promoted receiving crossings) |
| Labelled throws recovered | 64/122, **52.46% recall** | 122/122, **100% event recall** |
| Per-end coverage | 58/58 even ends; 6/64 odd ends | 16/16 in ends 1–7; 10/10 in end 8 |
| Event precision | 64/65, **98.46%** (1 FP) | 122/122 in the ordered per-end alignment |
| Board changes resolved | 61/65, 93.85% | 122/122, 100% |
| Delivered-colour accuracy | 63/64 at crossing, 98.44%; 61/61 resolved throws, 100% | Not independently re-scored; 3 colour disagreements in the ordered alignment |
| Camera registration (left / right) | 98.43% / 99.54% | 98.43% / 99.54% |
| Wall time | 30,033.8 s (3.76× real time, full inference) | 447.3 s downstream rebuild; observations reused from `7862c79d6b8d`, no detector rerun |

**Failure and repair.** The initial frozen pipeline created events only from a single manually placed left-panel pixel line. Players and wheelchairs occluded 59/64 left-to-right odd-end departures at that line, so only 6/64 odd-end throws were detected, while even-end right-to-left recall was 58/58. The repair promotes calibrated receiving-panel hog crossings (`M` events) from the already-computed observations. The rebuild emits 122 candidates and 122 board changes, with per-end counts exactly matching the labels (16 in each of ends 1–7, 10 in end 8). Matching the rebuild's events to labels in time order within each end gives 122/122 pairs; crossing-minus-release offsets span 0.05–17.62 s (median 12.53 s). This alignment check is not independent adjudication.

**Provenance limit.** The repair was designed after inspecting the KOR–EST evaluation, so the 122/122 rebuild is validation-informed development evidence, not an independent frozen transfer result. The initial 64/122 run remains the frozen first pass. The rebuild output is marked `development: true`; physical stone identity, absolute metric trajectory accuracy and official scoring remain unverified.

**Association-fix run (`803997c6ef9e`, 6 December 2026).** A third KOR–EST run was produced after the association and throw-effect fixes described in §5.7. It reports 123 event candidates (67 primary pixel-line + 56 promoted calibrated receiving), 122 post-throw proposals, **zero unresolved camera crossings** and zero unresolved camera fragments over 39,970 observed board frames; 122 throws with a board change and one without (`L00040`). Trajectories: 109,192 samples, 220 without geometry (0.2%). Calibration reports gaps, 280 gap intervals on the left panel (11.8 s in total) and 143 on the right (0.0 s), with 2,164 unsupported stone points on the left against 364 on the right. Camera consistency over 563 paired samples: median 1.15 m, maximum 1.52 m, with absolute accuracy and feed synchronisation unverified. `trajectory_status` reads `incomplete` only because of the 220 samples and the single event without a unique camera link.

This run is development evidence on a validation recording. It is **not** an independent evaluation, and it is not scored against the 122 human labels here.

### 5.5 Development Results: LAT–SCO (formerly the sealed test)

`LAT–SCO` was run as `2149e5d7c662` on 5 December 2026 (wall time 24,339 s) and produced 125 event candidates, 124 post-throw proposals, one unresolved post-throw candidate and 41,070 observed board frames. One camera crossing remained unresolved.

**The defect it exposed.** Event `L00071` is a stone that arrived at 7299.55 s and stopped roughly 5 cm short of the single-panel pixel event line, so the pixel engine never saw it cross; the calibrated hog line did record the crossing. The same tracker ID was later struck across the line at 7835.98 s, and the untimed association rule let that later event claim the earlier crossing, so neither observation became a throw. The full evidence is in `validation/lat-sco-unresolved-crossing-2026-12-06/`.

**What changed as a result** (§5.7): the same-crossing tolerance, the calibrated departure promotion, and the throw-effect window anchor and struck-stone rejection were all derived from this recording. With those changes the rebuilt aggregate has 126 events, the missing throw recovered as `M00050`, and zero unresolved crossings; the throw-effect stage now returns `L00071` as `unresolved` with reason `delivered_stone_already_in_play_before_event` instead of scoring a struck stone as a delivery.

**Consequence for the evaluation.** Every one of those fixes was informed by `LAT–SCO`, so results on it measure code fitted to it. It is development evidence and **cannot serve as the sealed test**; the role passed to `SVK–CZE` (later spent during the frozen-row join repair, §5.6), and then to the fresh untouched `CHN–ITA` recording (§5.3). Nothing in this section is a transfer or generalisation claim.

### 5.6 Source Integrity: Frozen Camera Panels

The pipeline assumed the source recording was sound. It had no check for a frozen camera panel, and a frozen panel is not byte-identical frame to frame, scoreboard graphics, clocks and compression keep changing, so a consecutive-frame test misses it. The first detector written for this reported the broken recording as clean; that failure is recorded here because it shaped the design.

**Detector.** `prototype/frozen_panel.py` compares each frame sampled at 1 fps with the frame ten seconds earlier, per panel, and reports intervals where a panel's ten-second change stays below 3.0. Tests cover live panels, a dead right camera, and the still-picture-under-live-graphics case that a consecutive test misses.

**Measurements on every recording in the project:**

| Recording | Longest frozen run | Panel | Consequence |
| :--- | :---: | :--- | :--- |
| `NOR–SWE` | **24.9 min** (87–1581 s) | right | Withdrawn as a test recording |
| `NOR–CZE` | **5.3 min** (1052–1370 s) and 4.7 min (1470–1752 s) | both | Development recording; frames from a held frame are inside its runs |
| `CAN–SWE` | 3.6 min (3995–4209 s) | right | Development recording |
| `CAN–CZE` | 3.3 min (6415–6612 s) | right | Development recording |
| `LAT–SCO` | 1.1 min | left | Development recording; no long freeze |
| `KOR–EST` | 1.6 min | left | Validation recording; no long freeze |
| `SVK–CZE` (dev, formerly test) | 12.5 min (8132–8880 s) | both | Post-match segment; match ends ≈8100 s |

**Pipeline change.** The observation stage now scans the source before writing observations, stores `observations/frozen-panels.json`, and emits panel-frames inside a frozen interval with `registration.status = 'panel_frozen'`, no stones and no homography. Consumers treat that status as unregistered, coverage counts `frozen_frames`, and the run summary carries a `frozen_panels` section with the measured intervals. Existing runs predate this and still contain frames from dead cameras; their summaries do not say so.

**The exclusion broke the trajectory join, and is now tolerated (7 December 2026).** The first full-match run with these rows in place failed in the `trajectories` stage: `learned_event_aggregate.assemble()` required exactly one board stone for every tracked observation of an event track, and a frozen row has none. On `SVK–CZE` 3,782 tracked observations over 156 tracks hit that case and the first one aborted the stage. A frozen-panel observation is now excluded from the join with its interval recorded on the segment as `frozen_panel_excluded_points` and `frozen_panel_excluded_interval_s`; every other missing-stone case still raises, so a detector/board disagreement stays visible. Verified by running the saved observations through the public stages (129 event candidates, 47,111 board frames, 127 of 129 with a board change) and by an unchanged rebuild of the 120 s run `d88b7798685e`. See `validation/frozen-row-join-2026-12-07/`.

**The ten-second mean mislabels live wide shots (measured 7 December 2026).** The scan calls a panel frozen when the ten-second mean frame difference stays below 3.0, which a nearly empty wide shot can satisfy while a delivery is in progress. In the reported left interval 1,850–1,897 s the shipped mean is 1.14, while the maximum cell mean on an 8x8 grid at 1280x720 is 18.10 and 8,730 pixels change by more than 20: a stone that is at the far end at 1,860 s is at the near end by 1,890 s (source frames reviewed). Track 1709 moves 145 px inside that interval, and its crossing `L00011` loses 55 of its 89 samples to the exclusion, leaving it one of the two events without a unique camera link. 3,782 observations (1.3% of the run) are excluded on this evidence in total. Raising or thresholding the motion measure does not fix this: a real dead camera carrying a live overlay changes more pixels than a distant stone in a wide shot, so the two cases overlap in image-space motion. The separable signal is the pipeline's own detections, which repeat exactly on a dead panel and move on a live one; that veto belongs in `MatchObserver` and requires the observation stage to be re-run. It is not implemented.

**Switched to diagnostic-only mode (`5c0b770`, 7 December 2026).** Because the ten-second image-mean rule dropped valid live wide-shot observations (such as track 1709 above), commit `5c0b770` switched the frozen-panel scan to **diagnostic-only** (`excluded_from_observations: false`): it still scans the source and records all static intervals in `observations/frozen-panels.json` and `result/summary.json`, but no longer drops frames or strips stones from observations. A detection-based dead-panel veto in `MatchObserver` remains future work.

**Protocol deviation.** The evaluation protocol states that the format check happens only after the freeze. `SVK–CZE` was screened for frozen panels and layout *before* being selected, because a dead camera makes a recording unusable as a full-match evaluation and discovering that after blinded annotation wastes the reviewer's time. A source-integrity check is not a performance judgement, but the deviation is recorded in `validation/candidate-screening-2026-12-06/`.

**Input assumptions still unverified:** the panel layout at `x < w/2`; the `camera_cut_times_s` segment field, which is initialised empty and never written; non-rink content such as title cards and replays; and inactive intervals, which must be declared by an operator rather than detected.

### 5.7 December 2026 Fixes and Regression Evidence

A read-only audit on 6 December 2026 recorded 53 half-measures across four layers (`validation/half-measure-audit-2026-12-06/README.md`). The following were fixed in code:

| Change | Effect |
| :--- | :--- |
| Same-crossing tolerance (`SAME_CROSSING_TOLERANCE_S = 15.0`) | A crossing observed by both the static pixel line and the calibrated hog line stays one event. Measured: same-crossing offsets are ≤10 s across 1,580 same-panel same-tracker pairs; the only genuinely different crossing was 536 s away. |
| Calibrated departure promotion | A delivery departing from the panel without the pixel line is promoted instead of being left without a throw. |
| Promotion flight bound 30 s → 35 s | Matches the association window, so one throw cannot become two events. Measured: 0 of 695 receiving crossings fall in the 30–35 s gap. |
| Throw-window anchor and struck-stone rejection | A tracker already at rest in play before an event is a struck stone, not a delivery. Verified per event: only `L00071` changed on `LAT–SCO`; `KOR–EST` and `NOR–CZE` unchanged. |
| Calibration status split | A missing alignment now reports `alignment_unavailable`; only a point outside the calibrated region reports `outside_calibrated_region`, with separate counters. |
| Review provenance | `prediction_visible` is recorded only when the reviewer states it, instead of being asserted by the application. |
| Frozen-panel detection and exclusion | §5.6. It changes what the observation stage writes, so the rebuild sweep above cannot see it: every run in that sweep predates the scan and contains no `panel_frozen` rows. Its end-to-end check is the fresh smoke run `d88b7798685e`; see §5.6 for why that run did not reach the join. |
| Frozen-row join (7 December 2026) | A frozen-panel row is excluded from the trajectory join with its interval recorded, instead of aborting the trajectories stage. Seven segments of the `SVK–CZE` rebuild carry exclusions; the 120 s run `d88b7798685e` rebuilds to an identical event set. |
| Diagnostic-only frozen-panel probe & faststart seek (`5c0b770`, 7 December 2026) | Switched `frozen_panel.py` to diagnostic-only (`excluded_from_observations: false`) so live wide shots are no longer dropped, and added faststart seek handling for workbench playback. |
| Direct 4-point outer-ring + hog calibration UI (`3617536`, 7 December 2026) | Added direct 4-point outer-ring + hog homography mode and unconstrained pinhole fit in `rink_template.py` / `calibration_template.js`, enabling oblique club camera calibration (`proxy_01.mp4`). |

**Regression evidence.** Thirty saved runs were rebuilt with the current code and compared against the pre-fix rules: `LAT–SCO` 125 → 126 events (unresolved crossings 1 → 0), nine of ten `NOR–CZE` full-match runs 106 → 107 (1 → 0), the tenth unchanged, `KOR–EST` unchanged at 122/122/123, and fifteen short intervals unchanged. No event was removed or altered in any run. This check covers the association layer; the throw-effect change was verified separately on three full matches, and the calibration-status and review-provenance changes were verified by unit tests plus a search showing no other consumer reads the values they changed.

**Not fixed in `5c0b770`, addressed in the 19 December 2026 post-audit hardening pass.** A subsequent five-subsystem audit fixed the remaining defects across calibration/geometry (Z-up orientation and residual gating in `direct_homography_panel`, positive-depth cheirality checks, Euclidean $L_2$ reprojection gating, bundle `record_sha256` sealing, empty YOLO polygon guards, degenerate registration scale checks), observation/OCR (Pass 2 seek verification, non-overlapping Pass 1/Pass 2 progress files, `StoneDetector` device-fallback guards, raw-digit OCR gating and normalized team-label matching, `frozen_panel.py` exit-code and `fps` scaling, time-bounded crossing re-emission), aggregation/viewer (contiguous-episode clipping for reused IDs, no backfill on `alignment_unverified`, `build_state_timeline` active-end wiring and both-end house reporting, `render_rink_viewer` `null`-gap and `lateral_sign` fixes), downstream physics/scoring (positive similarity floors on `twice_half_turn_peak` spin peaks, time-binned lag curves, gap/swap-bounded kinematics, no mid-end substitution on unresolved final throws, complete-over-partial OCR snapshots), and workbench security/hygiene (upload cleanup, `/files/` restriction, external `--data` support, CSRF Origin check, cancellation locking, `validate.py` running the full `pytest` suite). The unit test suite expanded from 228 to **336 passed** (`ruff check` clean). Isolated downstream Stages 3–5 regression rebuilds on the saved `CHN–ITA` (`9e2159a54f1c`) and `proxy_01` (`8339a8e26948`) observations confirmed **zero event regression**: `CHN–ITA` preserved exact `96/96` TP (`100.0%` F1, `0` event diffs), `96/96` resolved boards, and identical `6/6` scoring teams / `5/6` exact board end scores while improving OCR agreement from `11/12` to `12/12` exact totals and rejecting all 26 negative-similarity sending spin estimates; `proxy_01` preserved exact `52/58` recall / `52/55` precision (`92.04%` F1, `0` event diffs), honestly abstained on unresolved Ends 2, 4, and 6 (`partial_unknown_ends`), and reduced missing trajectory geometry from `13,060` (`34.9%`) to `31` (`0.07%`) once oblique `Y < 0` cameras worked in stationary-skip backfill. The frozen `5c0b770` and `3617536` runs remain preserved untouched as the primary evaluation records.

---

## 6. Honest Limitations & What Remains Unsolved

In keeping with strict experimental reporting, the following limitations remain open in the current system:

1. **Physical stone identity is provisional (`physical_identity_verified: false`).** Within-panel ByteTrack IDs, cross-camera handoffs, and hard-sphere collision swap repairs improve trajectory continuity, but they have not yet been independently scored for identity-switch rate across dense clusters and same-colour collisions.
2. **Absolute metric position error is unmeasured.** Operator template alignment and SIFT held-out reprojection checks verify *internal geometric consistency*, not absolute centimetre error on the ice. Measuring against the 10 cm median / 25 cm p95 targets requires independent, source-bound metric stone annotations.
3. **Explicit operator calibration is required.** Each new recording (or unsupported camera pose change) requires an operator to align the rink template on one clear frame per panel. This is not calibration-free transfer.
4. **OpenCLIP colour classification cannot abstain.** Two-way prompt ranking forces every crop: including mixed-colour clusters or partial occlusions: to `red` or `yellow`.
5. **Ambiguous cross-view handoffs remain unresolved.** When two receiving tracks compete for one departure (such as `L00002` in `NOR–CZE`), the pipeline abstains on the throw result rather than guessing.
6. **Spin / revolution counting is unvalidated.** The sending-view crop-period probe observes only ~1.2–1.7 turns per delivery and fails on most receiving-view intervals (`1/8` clear). Whole-throw revolution counts are not reported.
7. **Compute runtime is heavy on local hardware.** Running full-match detection on Intel iGPU plus CPU SIFT registration takes hours per match, motivating overnight batch execution and verified detection-cache reuse.
8. **Single frozen 1080p test match and unmeasured centimetre position ground truth.** The frozen unseen-match run on `CHN–ITA` (`9e2159a54f1c`) validates direction-stratified event detection (`96/96` TP, `0` FP, `0` FN, `0` direction errors against `China_Italy_labels.csv`), end segmentation (`6/6`), board-state scoring (`6/6` scoring teams, `5/6` exact end scores with zero OCR), and independent OCR agreement (`11/12` digits), while `proxy_01.mp4` (`8339a8e26948`) validates zero-shot OOD event detection (`92.0%` F1 on 58 throws). Broad multi-match confidence intervals across additional unseen 1080p venues and centimetre-level metric position ground truth remain open.
9. **Source-integrity assumptions remain partly unchecked.** Frozen panels are currently flagged in **diagnostic-only** mode (`excluded_from_observations: false`, commit `5c0b770`) pending a detection-based dead-panel veto (§5.6). In addition, the panel layout at `x < w/2` is still assumed, the `camera_cut_times_s` field is never written, non-rink content is not detected, and inactive intervals must be declared rather than found.
10. **Pre-existing runs contain frames from dead cameras.** `NOR–CZE`, `CAN–SWE` and `CAN–CZE` runs were produced before frozen-panel detection existed, and their summaries do not record it. Numbers from those runs should be read with that in mind; the regression comparison in §5.7 is unaffected because both sides saw the same observations.
11. **Availability counts are not accuracy.** Event counts, resolved crossings and board-change proposals measure what the pipeline produced, not whether it is correct. Camera consistency (`absolute_accuracy_verified: false`, `camera_feed_synchronization_verified: false`) is a plausibility measure, not a geometric one.

---

## 7. Conclusion & Reproducibility

We built a transparent, modular five-stage pipeline for left/right split-screen curling broadcasts that combines pinned upstream vision models with explicit physical geometry, deterministic settle detection, and hard-sphere collision ID-swap repair. Every stage records its inputs, hashes, and failures explicitly so downstream analytics never silently fabricate missing boards, scores, or rotations.

On a fresh, untouched frozen unseen broadcast match (`CHN–ITA`, job `9e2159a54f1c`, commit `5c0b770`), one-to-one scoring against 96 human-labelled throws (`China_Italy_labels.csv`) achieved **100.0% precision, 100.0% recall, and 100.0% F1** (`96/96` TP, `0` FP, `0` FN, `0` direction errors). Downstream, the pipeline recovered all 6 ends (`16×6 = 96`), resolved 96/96 board-change proposals with 0 unresolved camera crossings, and matched the official match scoreboard on **6/6 scoring teams** and **5/6 exact end scores** (`11–2` vs. official `12–2`) purely from reconstructed board geometry and zero-shot OpenCLIP colours, corroborated independently by 11/12 exact RapidOCR scoreboard totals. Under an extreme zero-shot out-of-distribution stress test on 480p 15 fps dual-sheet diagonal club footage (`proxy_01.mp4`, job `8339a8e26948`, commit `3617536`), event detection achieved **92.0% F1** (89.7% recall, 94.5% precision, 29/29 Right-to-Left recall, 0 spillover from the neighboring sheet) while explicitly surfacing downstream board/linking degradation (`39/55` resolved, `16/55` unresolved). Remaining work to close the final evidence gaps consists of collecting centimetre-level metric position ground truth to measure against the 10 cm / 25 cm targets, evaluating physical identity-switch rates across dense clusters, and replacing the image-mean frozen-panel probe with a detection-based dead-panel veto.

### Reproducibility Quick Reference

- **Launch the workbench:** `./curling-workbench` (opens `http://127.0.0.1:8766`)
- **Active profile:** `prototype/config/workbench.json`
- **Detection & tracking config:** `prototype/config/line-events-5hz.json`, `prototype/config/bytetrack-5hz.yaml`
- **Geometry & OCR config:** `prototype/config/learned-directional-two-view-explicit-calibration.json`
- **Colour model config:** `prototype/config/stone-colour.example.json`
- **Run unit & behavioral test suite:**
  ```sh
  PYTHONPATH="$PWD" feasibility/scripts/python.sh -m pytest -q prototype/tests
  ```
- **Verify saved development rebuilds:**
  ```sh
  python scripts/check_throw_rebuild.py workbench-data/jobs/c013b35e34c3 workbench-data/jobs/0008786502d1
  ```

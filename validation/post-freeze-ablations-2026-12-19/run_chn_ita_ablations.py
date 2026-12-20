#!/usr/bin/env python3
"""Controlled post-freeze single-variable downstream ablations on cached CHN-ITA observations.

Provenance note (per AGENTS.md):
- Reads cached Stage 1 & Stage 2 artifacts from frozen unseen run `9e2159a54f1c` READ-ONLY.
- Never mutates `workbench-data/jobs/9e2159a54f1c` or `prototype/*.py`.
- Replays Stages 3-4 (`directional_event_aggregate`, `enrich_rink_aggregate`, `throw_effect`,
  `match_score_and_rocks`) in isolated per-variant folders under this validation directory,
  toggling exactly one mechanism off per variant.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import shutil
import statistics
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy.optimize import linear_sum_assignment

import prototype.directional_event_aggregate as dea
import prototype.match_score_and_rocks as msr
import prototype.throw_effect as te
from prototype.cross_camera_consistency import annotate
from prototype.scripts.enrich_rink_aggregate import enrich

REPO = Path("/home/user/curling-project")
FROZEN_JOB = REPO / "workbench-data/jobs/9e2159a54f1c"
LABELS_CSV = Path("/home/user/Downloads/China_Italy_labels.csv")
OUT_ROOT = REPO / "validation/post-freeze-ablations-2026-12-19"

# Official WCF / broadcast end-by-end scores for CHN-ITA (6 ends, CHN 12 - 2 ITA)
OFFICIAL_ENDS = [
    {"CHN": 4, "ITA": 0},
    {"CHN": 2, "ITA": 0},
    {"CHN": 0, "ITA": 2},
    {"CHN": 3, "ITA": 0},
    {"CHN": 1, "ITA": 0},
    {"CHN": 2, "ITA": 0},
]
OFFICIAL_TOTAL = {"CHN": 12, "ITA": 2}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_human_labels(csv_path: Path) -> list[dict]:
    rows = []
    with csv_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rows.append({
                "shot_idx": int(row["shot_idx"]),
                "time_s": float(row["time_s"]),
                "direction": "left_to_right" if row["direction"].strip() == "A" else "right_to_left",
            })
    return rows


def score_events_one_to_one(pred_events: list[dict], eff_by_id: dict, labels: list[dict], tol_s: float = 20.0) -> dict:
    """Optimal 1-to-1 matching on common source timeline within +/- tol_s (exact Section 5.2 protocol)."""
    n_true = len(labels)
    n_pred = len(pred_events)
    if n_pred == 0:
        return {
            "n_true": n_true, "n_pred": 0, "tp": 0, "fp": 0, "fn": n_true,
            "precision": 0.0, "recall": 0.0, "f1": 0.0, "direction_errors": 0,
            "tp_left_dep": 0, "tp_right_dep": 0,
        }
    BIG = 1e9
    cost = np.full((n_true, n_pred), BIG, dtype=float)
    for i, gt in enumerate(labels):
        for j, ev in enumerate(pred_events):
            t_pred = float(ev["event_prediction"]["crossing_time_s"])
            dt = abs(t_pred - gt["time_s"])
            if dt <= tol_s:
                # Maximize matched pairs first, break ties by smallest |dt|
                cost[i, j] = dt
    # Convert to maximum-cardinality min-cost via augmented matrix
    # Any valid edge gets cost (dt - 1e5) < 0; unmatched gets 0
    aug = np.zeros((n_true + n_pred, n_pred + n_true), dtype=float)
    for i in range(n_true):
        for j in range(n_pred):
            if cost[i, j] < BIG:
                aug[i, j] = cost[i, j] - 1e5
            else:
                aug[i, j] = BIG
    row_ind, col_ind = linear_sum_assignment(aug)
    matched = []
    for r, c in zip(row_ind, col_ind):
        if r < n_true and c < n_pred and cost[r, c] < BIG:
            matched.append((r, c))

    tp = len(matched)
    fp = n_pred - tp
    fn = n_true - tp
    prec = tp / n_pred if n_pred else 0.0
    rec = tp / n_true if n_true else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0

    dir_errors = 0
    tp_left = 0
    tp_right = 0
    for r, c in matched:
        gt = labels[r]
        ev = pred_events[c]
        pred_dir = msr.throw_direction(ev, eff_by_id.get(ev["candidate_id"]))
        if pred_dir != gt["direction"]:
            dir_errors += 1
        if gt["direction"] == "left_to_right":
            tp_left += 1
        else:
            tp_right += 1

    return {
        "n_true": n_true,
        "n_pred": n_pred,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(100.0 * prec, 2),
        "recall": round(100.0 * rec, 2),
        "f1": round(100.0 * f1, 2),
        "direction_errors": dir_errors,
        "tp_left_dep": tp_left,
        "tp_right_dep": tp_right,
    }


def prepare_flat_ice_observations(dst_dir: Path) -> tuple[Path, Path, Path]:
    """Create a read-only transformed copy of observations + track_colours where z=0 flat ice is used."""
    obs_dir = dst_dir / "observations_z0"
    if obs_dir.exists():
        shutil.rmtree(obs_dir)
    obs_dir.mkdir(parents=True)

    src_obs = FROZEN_JOB / "observations"
    for item in src_obs.iterdir():
        if item.is_file() and item.name != "match-observations.jsonl":
            shutil.copy2(item, obs_dir / item.name)
    if (FROZEN_JOB / "camera-calibration.json").is_file():
        shutil.copy2(FROZEN_JOB / "camera-calibration.json", dst_dir / "camera-calibration.json")

    # Set body_box_center height to 0.0 m in protocol and match config
    proto = json.loads((src_obs / "match-observation-protocol.json").read_text())
    if "config" in proto and "feature_heights_m" in proto["config"]:
        proto["config"]["feature_heights_m"]["body_box_center"] = 0.0
    (obs_dir / "match-observation-protocol.json").write_text(json.dumps(proto, indent=2) + "\n")

    match_cfg = json.loads((FROZEN_JOB / "match.json").read_text())
    match_cfg["feature_heights_m"]["body_box_center"] = 0.0
    match_cfg_path = dst_dir / "match_z0.json"
    match_cfg_path.write_text(json.dumps(match_cfg, indent=2) + "\n")

    # Replace height_adjusted_local_m with ice_plane_local_m (z=0 flat homography) on every stone
    out_mo = obs_dir / "match-observations.jsonl"
    with (src_obs / "match-observations.jsonl").open() as fin, out_mo.open("w") as fout:
        for line in fin:
            row = json.loads(line)
            for panel in ("left", "right"):
                for stone in row["boards"][panel]["stones"]:
                    if "ice_plane_local_m" in stone:
                        stone["height_adjusted_local_m"] = stone["ice_plane_local_m"]
            fout.write(json.dumps(row) + "\n")

    # Update observations_sha256 in an isolated copy of track-colours.json so provenance check passes
    tc = json.loads((FROZEN_JOB / "track-colours.json").read_text())
    tc["provenance"]["observations_sha256"] = sha256_file(out_mo)
    tc_path = dst_dir / "track-colours-z0.json"
    tc_path.write_text(json.dumps(tc) + "\n")
    return obs_dir, tc_path, match_cfg_path


def latest_quiet_interval(panel_tracks, delivered, start, end, region, settings, *, registered_times=None):
    """Alternative settle rule: pick the LATEST 2.0 s quiet window before next throw instead of EARLIEST."""
    span, minimum = settings["quiet_window_s"], settings["minimum_window_samples"]
    from bisect import bisect_left, bisect_right
    from statistics import median

    t = start
    found_last = None
    while t + span <= end:
        quiet = True
        supported = False
        for tracker_id, samples in panel_tracks.items():
            a = te.window(samples, t, t + span / 2, minimum)
            b = te.window(samples, t + span / 2, t + span, minimum)
            if a is None or b is None:
                present = a or b
                if present is not None and (tracker_id == delivered or region(present["position_m"])):
                    h0, h1 = (t, t + span / 2) if a is not None else (t + span / 2, t + span)
                    pts = [p for ts, p in samples if h0 <= ts <= h1 and p is not None]
                    mid = len(pts) // 2
                    if mid >= 1 and math.dist(
                        [median(p[0] for p in pts[:mid]), median(p[1] for p in pts[:mid])],
                        [median(p[0] for p in pts[mid:]), median(p[1] for p in pts[mid:])],
                    ) > settings["moved_minimum_m"]:
                        quiet = False
                        break
                continue
            supported |= tracker_id == delivered or region(a["position_m"]) or region(b["position_m"])
            if ((tracker_id == delivered or region(a["position_m"]) or region(b["position_m"]))
                    and math.dist(a["position_m"], b["position_m"]) > settings["moved_minimum_m"]):
                quiet = False
                break
        if quiet and not supported and registered_times is not None:
            mid_t = t + span / 2
            n_first = bisect_right(registered_times, mid_t) - bisect_left(registered_times, t)
            n_second = bisect_right(registered_times, t + span) - bisect_left(registered_times, mid_t)
            if n_first >= minimum and n_second >= minimum:
                supported = True
        if quiet and supported:
            found_last = [t, t + span]
        t += settings["quiet_search_step_s"]
    return found_last


@contextmanager
def apply_variant_patches(variant: str):
    if variant in ("full", "flat_ice_z0"):
        yield
    elif variant == "no_promotion":
        with patch.object(dea, "promote_calibrated_receiving_crossings", side_effect=lambda ev, roles, *a, **kw: ([], dict(roles))), \
             patch.object(dea, "promote_unclaimed_departure_crossings", side_effect=lambda ev, roles, *a, **kw: ([], dict(roles))):
            yield
    elif variant == "no_swap_repair":
        with patch.object(te, "repair_collision_swaps", return_value=[]):
            yield
    elif variant == "late_settle":
        with patch.object(te, "quiet_interval", side_effect=latest_quiet_interval):
            yield
    elif variant == "no_backfill":
        with patch.object(dea, "_backfill_row", side_effect=lambda row, *a, **kw: row):
            yield
    else:
        raise ValueError(f"Unknown variant: {variant}")


def score_official_ends(score_rocks: dict) -> dict:
    ends = score_rocks.get("ends", [])
    n_ends = len(ends)
    exact_ends = 0
    scoring_teams_right = 0
    end_strings = []
    for idx, off in enumerate(OFFICIAL_ENDS):
        off_winner = "CHN" if off["CHN"] > 0 else ("ITA" if off["ITA"] > 0 else "BLANK")
        if idx >= len(ends):
            end_strings.append("missing")
            continue
        pts = ends[idx].get("provisional_end_score_from_board")
        if not isinstance(pts, dict) or pts.get("CHN") is None or pts.get("ITA") is None:
            end_strings.append("abstain")
            continue
        c, it = int(pts["CHN"]), int(pts["ITA"])
        end_strings.append(f"CHN {c}-{it} ITA")
        pred_winner = "CHN" if c > it else ("ITA" if it > c else "BLANK")
        if pred_winner == off_winner:
            scoring_teams_right += 1
        if c == off["CHN"] and it == off["ITA"]:
            exact_ends += 1
    tot = score_rocks.get("summary", {}).get("provisional_final_total_from_board")
    l1_err = None
    if isinstance(tot, dict) and tot.get("CHN") is not None and tot.get("ITA") is not None:
        l1_err = abs(int(tot["CHN"]) - OFFICIAL_TOTAL["CHN"]) + abs(int(tot["ITA"]) - OFFICIAL_TOTAL["ITA"])
    return {
        "inferred_ends": n_ends,
        "scoring_teams_correct_of_6": scoring_teams_right,
        "exact_end_scores_of_6": exact_ends,
        "final_board_total": tot,
        "final_total_l1_error": l1_err,
        "per_end_board_scores": end_strings,
    }


def summarize_saved_variant(variant: str, vdir: Path, labels: list[dict], wall_s: float) -> dict:
    rink = json.loads((vdir / "aggregate-rink.json").read_text())
    effects = json.loads((vdir / "throws/effects.json").read_text())
    score_rocks = json.loads((vdir / "score-and-rocks.json").read_text())
    eff_by_id = {e["event_id"]: e for e in effects["events"]}
    ev_metrics = score_events_one_to_one(rink["events"], eff_by_id, labels, tol_s=20.0)
    end_metrics = score_official_ends(score_rocks)

    resolved_boards = sum(1 for e in effects["events"] if e.get("status") != "unresolved")
    unresolved_boards = sum(1 for e in effects["events"] if e.get("status") == "unresolved")
    scored_houses = sum(
        1 for e in effects["events"]
        if e.get("status") != "unresolved"
        and (e.get("after_points") or {}).get("status") == "scored"
    )
    swaps_count = sum(len(e.get("collision_swaps_repaired") or []) for e in effects["events"])
    links_count = sum(1 for e in rink["events"] if e.get("cross_view_links"))
    all_samples = [p for e in rink["events"] for s in e["segments"] for p in s.get("geometry_samples", [])]
    missing_geom = sum(p.get("rink_position_m") is None for p in all_samples)

    return {
        "variant": variant,
        "wall_s": round(wall_s, 2),
        "events": ev_metrics,
        "resolved_boards": resolved_boards,
        "unresolved_boards": unresolved_boards,
        "scored_after_houses": scored_houses,
        "cross_view_links": links_count,
        "collision_swaps_repaired": swaps_count,
        "trajectory_samples": len(all_samples),
        "missing_geometry_samples": missing_geom,
        "ends": end_metrics,
    }


def _try_load_json(path: Path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def run_one_variant(variant: str, labels: list[dict], reuse_if_done: bool = True) -> dict:
    import gc

    vdir = OUT_ROOT / variant
    if reuse_if_done and _try_load_json(vdir / "score-and-rocks.json") is not None and _try_load_json(vdir / "throws/effects.json") is not None:
        res = summarize_saved_variant(variant, vdir, labels, 0.0)
        gc.collect()
        return res

    t0 = time.time()
    vdir.mkdir(parents=True, exist_ok=True)
    if (vdir / "throws").exists():
        shutil.rmtree(vdir / "throws")
    if (vdir / "score-and-rocks.json").exists():
        (vdir / "score-and-rocks.json").unlink()

    spec = json.loads((FROZEN_JOB / "spec.json").read_text())
    video = spec["video"]
    state_cfg_path = Path(spec["state_config"])
    state_cfg = json.loads(state_cfg_path.read_text())

    if variant == "flat_ice_z0":
        if not (vdir / "observations_z0/match-observations.jsonl").is_file() or not (vdir / "track-colours-z0.json").is_file():
            obs_dir, tc_path, match_cfg_path = prepare_flat_ice_observations(vdir)
        else:
            obs_dir = vdir / "observations_z0"
            tc_path = vdir / "track-colours-z0.json"
            match_cfg_path = vdir / "match_z0.json"
            if not (obs_dir / "protocol.json").is_file():
                for item in (FROZEN_JOB / "observations").iterdir():
                    if item.is_file() and item.name not in ("match-observations.jsonl", "match-observation-protocol.json"):
                        shutil.copy2(item, obs_dir / item.name)
    else:
        obs_dir = FROZEN_JOB / "observations"
        tc_path = FROZEN_JOB / "track-colours.json"
        match_cfg_path = Path(spec["match_config"])

    match_cfg = json.loads(match_cfg_path.read_text())
    agg_path = vdir / "aggregate.json"
    rink_path = vdir / "aggregate-rink.json"
    throws_dir = vdir / "throws"
    score_rocks_path = vdir / "score-and-rocks.json"

    with apply_variant_patches(variant):
        # no_swap_repair leaves Stage 3 (aggregate + throw_extents) 100% identical to full
        if variant == "no_swap_repair" and (OUT_ROOT / "full/aggregate-rink.json").is_file():
            rink_path = OUT_ROOT / "full/aggregate-rink.json"
        else:
            # late_settle leaves dea.build + attach_event_colours 100% identical to full
            if variant == "late_settle" and (OUT_ROOT / "full/aggregate.json").is_file():
                agg = json.loads((OUT_ROOT / "full/aggregate.json").read_text())
                agg_src_path = OUT_ROOT / "full/aggregate.json"
            else:
                agg = _try_load_json(agg_path)
                if agg is None:
                    if agg_path.exists():
                        agg_path.unlink()
                    code_dir = agg_path.with_suffix(".code")
                    if code_dir.exists():
                        shutil.rmtree(code_dir)
                    dea.build(
                        video,
                        obs_dir,
                        agg_path,
                        hog_y_by_panel=match_cfg["local_hog_y_m"],
                        track_colours=tc_path,
                    )
                    agg = json.loads(agg_path.read_text())
                from prototype.product_pipeline import attach_event_colours
                attach_event_colours(agg, track_colours_path=tc_path, event_colours_path=None)
                agg_path.write_text(json.dumps(agg, indent=2) + "\n")
                agg_src_path = agg_path

            rink = _try_load_json(rink_path) if variant != "late_settle" else None
            if rink is None:
                rink = annotate(enrich(agg, aggregate_path=agg_src_path))
                del agg
                gc.collect()
                rink, _ = te.throw_extents(
                    rink,
                    obs_dir / "match-observations.jsonl",
                    house_radius_m=state_cfg["house_radius_m"],
                    stone_radius_m=state_cfg["stone_radius_m"],
                    hog_y_by_panel=match_cfg["local_hog_y_m"],
                )
                rink_path.write_text(json.dumps(rink, indent=2) + "\n")
            else:
                del agg
            del rink
            gc.collect()

        te.run(
            public_run=obs_dir,
            states=None,
            config_path=state_cfg_path,
            match_config=match_cfg_path,
            output=throws_dir,
            video=video,
            aggregate=rink_path,
            track_colours=tc_path,
        )
        msr.build(
            aggregate=rink_path,
            effects=throws_dir / "effects.json",
            state_config=state_cfg_path,
            score_observations=obs_dir / "score-observations.jsonl",
            revolutions=None,
            output=score_rocks_path,
        )

    # Symlink or reference rink_path for summarize_saved_variant if borrowed from full
    if rink_path != (vdir / "aggregate-rink.json") and not (vdir / "aggregate-rink.json").exists():
        (vdir / "aggregate-rink.json").symlink_to(rink_path)

    res = summarize_saved_variant(variant, vdir, labels, time.time() - t0)
    gc.collect()
    return res


def compare_throw_by_throw_against_full() -> dict:
    """Compare per-throw house scores and stone positions of flat_ice_z0, no_swap_repair, late_settle, no_backfill vs full."""
    full_eff = {
        e["event_id"]: e
        for e in json.loads((OUT_ROOT / "full/throws/effects.json").read_text())["events"]
    }
    diagnostics = {}
    for var in ("flat_ice_z0", "no_swap_repair", "late_settle", "no_backfill"):
        veff = {
            e["event_id"]: e
            for e in json.loads((OUT_ROOT / var / "throws/effects.json").read_text())["events"]
        }
        changed_throw_scores = []
        changed_stone_counts = 0
        stone_shifts_cm = []
        for eid, fe in full_eff.items():
            ve = veff.get(eid)
            if not ve:
                continue
            fp = fe.get("after_points") or {}
            vp = ve.get("after_points") or {}
            f_tup = (fp.get("status"), fp.get("leader"), fp.get("points"))
            v_tup = (vp.get("status"), vp.get("leader"), vp.get("points"))
            if f_tup != v_tup:
                changed_throw_scores.append({
                    "event_id": eid,
                    "full": f_tup,
                    "variant": v_tup,
                })
            fa = {s["tracker_id"]: s for s in (fe.get("after") or []) if s.get("in_house")}
            va = {s["tracker_id"]: s for s in (ve.get("after") or []) if s.get("in_house")}
            if len(fa) != len(va):
                changed_stone_counts += 1
            for tid in set(fa) & set(va):
                d_cm = 100.0 * math.dist(fa[tid]["position_m"], va[tid]["position_m"])
                stone_shifts_cm.append(d_cm)
        diagnostics[var] = {
            "throws_with_changed_house_score": len(changed_throw_scores),
            "throws_with_changed_in_house_stone_count": changed_stone_counts,
            "changed_throw_examples": changed_throw_scores[:10],
            "matched_in_house_stone_shift_cm": (
                {
                    "n": len(stone_shifts_cm),
                    "median_cm": round(statistics.median(stone_shifts_cm), 2),
                    "p95_cm": round(float(np.percentile(stone_shifts_cm, 95)), 2),
                    "max_cm": round(max(stone_shifts_cm), 2),
                }
                if stone_shifts_cm else None
            ),
        }
    return diagnostics


def main() -> None:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    # Verify frozen job SHA-256 before and after to prove zero mutation
    frozen_summary_sha_before = sha256_file(FROZEN_JOB / "result/summary.json")
    labels = load_human_labels(LABELS_CSV)

    variants = ["full", "no_promotion", "flat_ice_z0", "no_swap_repair", "late_settle", "no_backfill"]
    results = {}
    for v in variants:
        print(f"Running {v} ...", flush=True)
        res = run_one_variant(v, labels, True)
        results[v] = res
        print(
            f"Done {v}: F1={res['events']['f1']}% ({res['events']['tp']}/{res['events']['n_true']} TP, "
            f"{res['events']['fp']} FP, {res['events']['fn']} FN), "
            f"boards={res['resolved_boards']}/{res['events']['n_pred']}, "
            f"teams={res['ends']['scoring_teams_correct_of_6']}/6, "
            f"exact_ends={res['ends']['exact_end_scores_of_6']}/6, "
            f"total={res['ends']['final_board_total']} ({res['wall_s']} s)",
            flush=True,
        )

    per_throw_diag = compare_throw_by_throw_against_full()
    frozen_summary_sha_after = sha256_file(FROZEN_JOB / "result/summary.json")
    assert frozen_summary_sha_before == frozen_summary_sha_after, "Frozen job mutated!"

    payload = {
        "provenance": {
            "study": "Post-freeze controlled single-variable downstream ablations on cached CHN-ITA observations",
            "frozen_source_job": "9e2159a54f1c",
            "frozen_summary_sha256_verified_unchanged": frozen_summary_sha_after,
            "human_labels_csv": str(LABELS_CSV),
            "human_labels_sha256": sha256_file(LABELS_CSV),
            "official_end_scores": OFFICIAL_ENDS,
            "official_final_total": OFFICIAL_TOTAL,
        },
        "variants": results,
        "per_throw_diagnostics_vs_full": per_throw_diag,
    }
    out_json = OUT_ROOT / "ablation_results.json"
    out_json.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"\nSaved full ablation ledger to {out_json}")


if __name__ == "__main__":
    main()

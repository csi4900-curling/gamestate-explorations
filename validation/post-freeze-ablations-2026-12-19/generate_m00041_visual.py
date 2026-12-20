#!/usr/bin/env python3
"""Generate a visual worked-example figure (actual broadcast frames + metric reconstructions) for Throw M00041."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.gridspec import GridSpec
from matplotlib.patches import Circle, Rectangle

REPO = Path("/home/user/curling-project")
CHN_JOB = REPO / "workbench-data/jobs/9e2159a54f1c"
VIDEO_PATH = REPO / "workbench-data/uploads/cad2123b1d5541e6bf0f3d599c0e9b01-source-1080p.mp4"
OUT_PNG = REPO / "docs/report/fig_m00041_worked_example.png"

NAVY = "#1b4f72"
TEAL = "#117864"
CRIMSON = "#c0392b"
AMBER = "#d35400"
GOLD = "#f4d03f"
SLATE = "#5d6d7e"


def grab_frame_rgb(cap: cv2.VideoCapture, fps: float, time_s: float) -> np.ndarray:
    frame_idx = int(round(time_s * fps))
    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
    ok, frame = cap.read()
    if not ok or frame is None:
        raise RuntimeError(f"Failed to read frame at {time_s} s (frame {frame_idx})")
    return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)


def crop_clamped(img: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> tuple[np.ndarray, int, int]:
    h, w = img.shape[:2]
    cx0 = max(0, min(w - 1, x0))
    cy0 = max(0, min(h - 1, y0))
    cx1 = max(cx0 + 1, min(w, x1))
    cy1 = max(cy0 + 1, min(h, y1))
    return img[cy0:cy1, cx0:cx1], cx0, cy0


def draw_bbox(ax, bbox_xyxy, ox: int, oy: int, color: str, label: str, label_pos: str = "top", dx: float = 0.0) -> None:
    x0, y0, x1, y1 = bbox_xyxy
    rx, ry = x0 - ox, y0 - oy
    rw, rh = x1 - x0, y1 - y0
    ax.add_patch(Rectangle((rx, ry), rw, rh, fill=False, edgecolor=color, linewidth=2.1, zorder=5))
    ty = ry - 6 if label_pos == "top" else (ry + rh + 14)
    va = "bottom" if label_pos == "top" else "top"
    ax.text(
        rx + rw / 2 + dx,
        ty,
        label,
        color="#ffffff",
        fontsize=7.2,
        fontweight="bold",
        ha="center",
        va=va,
        zorder=6,
        bbox=dict(boxstyle="round,pad=0.20", facecolor=color, edgecolor="none", alpha=0.92),
    )


def main() -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "font.size": 8.5,
        "axes.titlesize": 9.3,
        "axes.titleweight": "bold",
        "axes.labelsize": 8.4,
    })

    # Load observations for the 4 video timestamps
    target_times = {4835.2, 4843.4, 4845.0, 4846.6}
    obs_by_t = {}
    raw_tracks = {6700: [], 7168: []}
    with (CHN_JOB / "observations/match-observations.jsonl").open() as fh:
        for line in fh:
            row = json.loads(line)
            t = round(row["time_s"], 2)
            if t in target_times:
                obs_by_t[t] = row
            if 4843.4 <= row["time_s"] <= 4846.6:
                for s in row["boards"]["right"]["stones"]:
                    tid = s.get("tracker_id")
                    if tid in raw_tracks and s.get("height_adjusted_local_m") is not None:
                        raw_tracks[tid].append((round(row["time_s"], 2), *s["height_adjusted_local_m"]))

    cap = cv2.VideoCapture(str(VIDEO_PATH))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frames = {t: grab_frame_rgb(cap, fps, t) for t in sorted(target_times)}
    cap.release()

    agg = json.loads((CHN_JOB / "result/aggregate-rink.json").read_text())
    ae = [e for e in agg["events"] if e["candidate_id"] == "M00041"][0]
    dep_seg = [s for s in ae["segments"] if s["role"] == "departure"][0]
    rec_seg = [s for s in ae["segments"] if s["role"] == "receiving"][0]

    TEE = 34.747
    dep_ha = np.array([p["rink_position_m"] for p in dep_seg["geometry_samples"] if p.get("rink_position_m")])
    dep_ice = np.array([[p["top_view_m"][0], -p["top_view_m"][1]] for p in dep_seg["geometry_samples"] if p.get("top_view_m")])
    rec_pts = [p for p in rec_seg["geometry_samples"] if p.get("rink_position_m") and p["time_s"] <= 4845.6]
    rec_ha = np.array([p["rink_position_m"] for p in rec_pts])
    rec_ice = np.array([[p["top_view_m"][0], TEE - p["top_view_m"][1]] for p in rec_pts])

    r67 = np.array(raw_tracks[6700])
    r71 = np.array(raw_tracks[7168])
    yel_rep = np.vstack([r71[r71[:, 0] < 4845.0], r67[r67[:, 0] >= 4845.0]])
    red_rep = np.vstack([r67[r67[:, 0] < 4845.0], r71[r71[:, 0] >= 4845.0]])

    fig = plt.figure(figsize=(12.4, 7.6), dpi=180)
    gs = GridSpec(2, 4, figure=fig, height_ratios=[0.88, 1.15], hspace=0.28, wspace=0.18)

    # --- Top Row: 4 Real Broadcast Frame Crops ---
    # (a) 4835.20 s: Left panel departure
    ax_a = fig.add_subplot(gs[0, 0])
    crop_a, ox, oy = crop_clamped(frames[4835.2], 230, 70, 690, 385)
    ax_a.imshow(crop_a)
    for s in obs_by_t[4835.2]["boards"]["left"]["stones"]:
        if s.get("tracker_id") == 7160:
            draw_bbox(ax_a, s["bbox_xyxy"], ox, oy, "#d4ac0d", "ID 7160 (Yel dep.)\ny = -9.98 m", "bottom")
    ax_a.set_title("(a) 4835.20 s: Left Departure", fontsize=8.8)
    ax_a.set_xticks([]); ax_a.set_yticks([])

    # (b) 4843.40 s: Right house approach
    ax_b = fig.add_subplot(gs[0, 1])
    crop_b, ox, oy = crop_clamped(frames[4843.4], 1175, 365, 1665, 715)
    ax_b.imshow(crop_b)
    for s in obs_by_t[4843.4]["boards"]["right"]["stones"]:
        tid = s.get("tracker_id")
        if tid == 7168:
            draw_bbox(ax_b, s["bbox_xyxy"], ox, oy, "#d4ac0d", "ID 7168 (Yel shooter)\n+59.7 cm parallax", "bottom")
        elif tid == 6700:
            draw_bbox(ax_b, s["bbox_xyxy"], ox, oy, CRIMSON, "ID 6700 (Red target)", "top", dx=-28)
        elif tid == 6949:
            draw_bbox(ax_b, s["bbox_xyxy"], ox, oy, "#922b21", "Red #2 (1.37 m)", "top", dx=18)
    ax_b.set_title("(b) 4843.40 s: House Approach", fontsize=8.8)
    ax_b.set_xticks([]); ax_b.set_yticks([])

    # (c) 4845.00 s: Head-on impact & raw ByteTrack ID swap
    ax_c = fig.add_subplot(gs[0, 2])
    crop_c, ox, oy = crop_clamped(frames[4845.0], 1175, 365, 1665, 715)
    ax_c.imshow(crop_c)
    for s in obs_by_t[4845.0]["boards"]["right"]["stones"]:
        tid = s.get("tracker_id")
        if tid == 6700:
            draw_bbox(ax_c, s["bbox_xyxy"], ox, oy, "#d4ac0d", "Raw ID 6700 (SWAPPED!)\nactually Yel shooter", "bottom")
        elif tid == 7168:
            draw_bbox(ax_c, s["bbox_xyxy"], ox, oy, CRIMSON, "Raw ID 7168 (SWAPPED!)\nactually struck Red", "top")
    ax_c.set_title("(c) 4845.00 s: 5 Hz Impact Swap", fontsize=8.8)
    ax_c.set_xticks([]); ax_c.set_yticks([])

    # (d) 4846.60 s: Quiet settle & repaired score
    ax_d = fig.add_subplot(gs[0, 3])
    crop_d, ox, oy = crop_clamped(frames[4846.6], 1175, 365, 1665, 715)
    ax_d.imshow(crop_d)
    for s in obs_by_t[4846.6]["boards"]["right"]["stones"]:
        tid = s.get("tracker_id")
        if tid == 6700:
            draw_bbox(ax_d, s["bbox_xyxy"], ox, oy, "#1e8449", "Repaired Yel (0.74 m)\nShot 1 -> ITA +1", "bottom")
        elif tid == 6949:
            draw_bbox(ax_d, s["bbox_xyxy"], ox, oy, "#922b21", "Red #2 (1.37 m)", "bottom", dx=24)
        elif tid == 7168:
            draw_bbox(ax_d, s["bbox_xyxy"], ox, oy, SLATE, "Struck Red (exited)", "top", dx=-20)
    ax_d.set_title("(d) 4846.60 s: Repaired Settle", fontsize=8.8)
    ax_d.set_xticks([]); ax_d.set_yticks([])

    # --- Bottom Left (cols 0..1): Full-sheet metric trajectory & parallax ---
    ax1 = fig.add_subplot(gs[1, 0:2])
    ax1.axhline(6.401, color=SLATE, ls=":", lw=1.0, alpha=0.75)
    ax1.axhline(TEE - 6.401, color=SLATE, ls=":", lw=1.0, alpha=0.75)
    ax1.axhline(TEE, color="#7f8c8d", ls="--", lw=0.9, alpha=0.7)
    ax1.text(0.42, 6.85, "Left hog (6.40 m)", fontsize=7.5, color=SLATE)
    ax1.text(0.42, TEE - 5.95, "Right hog (28.35 m, M00041)", fontsize=7.5, color=SLATE)
    ax1.text(0.42, TEE + 0.55, "Receiving tee (34.75 m)", fontsize=7.5, color=SLATE)

    ax1.plot(dep_ice[:, 0], dep_ice[:, 1], color="#7f8c8d", ls="--", lw=1.35, label="Flat ice projection (z = 0)")
    ax1.plot(rec_ice[:, 0], rec_ice[:, 1], color="#7f8c8d", ls="--", lw=1.35)
    ax1.plot(dep_ha[:, 0], dep_ha[:, 1], color=NAVY, lw=2.2, marker="o", ms=2.6, label="Height-shifted (h = 0.068 m): left panel")
    ax1.plot(rec_ha[:, 0], rec_ha[:, 1], color=AMBER, lw=2.2, marker="o", ms=2.3, label="Height-shifted (h = 0.068 m): right panel")

    p_dep_end = dep_ha[-1]
    p_rec_start = rec_ha[0]
    ax1.plot([p_dep_end[0], p_rec_start[0]], [p_dep_end[1], p_rec_start[1]], color=TEAL, ls=":", lw=2.1)
    ax1.annotate(
        "Cross-view handoff\n1.00 s gap, 4.72 m (4.72 m/s)\nLateral mismatch = 2.9 mm",
        xy=(p_dep_end[0], 0.5 * (p_dep_end[1] + p_rec_start[1])),
        xytext=(0.10, 17.0),
        fontsize=7.6,
        color=TEAL,
        bbox=dict(boxstyle="round,pad=0.28", fc="#e8f6f3", ec=TEAL, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.1),
    )

    idx_p = 24
    ax1.annotate(
        "Flat-ice parallax shift\n+59.7 cm approaching house",
        xy=(rec_ha[idx_p, 0], rec_ha[idx_p, 1]),
        xytext=(-1.40, 29.5),
        fontsize=7.6,
        color=CRIMSON,
        bbox=dict(boxstyle="round,pad=0.28", fc="#fdedec", ec=CRIMSON, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=CRIMSON, lw=1.1),
    )
    ax1.set_xlim(-1.50, 1.50)
    ax1.set_ylim(4.8, 37.8)
    ax1.grid(True, alpha=0.22)
    ax1.set_xlabel("Lateral sheet coordinate x (m)")
    ax1.set_ylabel("Longitudinal sheet coordinate y (m)")
    ax1.set_title("(e) Full-Sheet Trajectory, Cross-View Handoff & Height Parallax")
    ax1.legend(loc="lower left", frameon=True, framealpha=0.95, fontsize=7.4)

    # --- Bottom Right (cols 2..3): House top-view & hard-sphere collision swap repair ---
    ax2 = fig.add_subplot(gs[1, 2:4])
    for r_m, fc, ec in [(1.829, "#dceaf5", "#3b75a8"), (1.219, "#ffffff", "#7f8c8d"), (0.610, "#fadbd8", "#c0392b")]:
        ax2.add_patch(Circle((0, 0), r_m, facecolor=fc, edgecolor=ec, lw=1.0, alpha=0.58, zorder=0))
    ax2.axhline(0, color="#95a5a6", lw=0.7, ls=":", zorder=1)
    ax2.axvline(0, color="#95a5a6", lw=0.7, ls=":", zorder=1)

    p67_prev = r67[r67[:, 0] == 4844.8][0]
    p67_cur = r67[r67[:, 0] == 4845.0][0]
    p71_prev = r71[r71[:, 0] == 4844.8][0]
    p71_cur = r71[r71[:, 0] == 4845.0][0]
    ax2.plot([p67_prev[1], p67_cur[1]], [p67_prev[2], p67_cur[2]], color="#333333", ls="--", lw=1.6, zorder=3, label="Raw ByteTrack ID swap (d = 1.479 m)")
    ax2.plot([p71_prev[1], p71_cur[1]], [p71_prev[2], p71_cur[2]], color="#333333", ls="--", lw=1.6, zorder=3)

    ax2.plot(yel_rep[:, 1], yel_rep[:, 2], color=AMBER, lw=2.3, marker="o", ms=3.2, zorder=4, label="Repaired Yellow (delivered, sticks at 0.74 m)")
    ax2.plot(red_rep[:, 1], red_rep[:, 2], color=CRIMSON, lw=2.3, marker="s", ms=3.2, zorder=4, label="Repaired Red (struck, exits back line)")

    ax2.scatter([yel_rep[-1, 1]], [yel_rep[-1, 2]], s=95, facecolor=GOLD, edgecolor="#7d6608", lw=1.4, zorder=6)
    ax2.scatter([red_rep[-1, 1]], [red_rep[-1, 2]], s=85, facecolor=CRIMSON, edgecolor="#641e16", lw=1.3, zorder=6)
    ax2.scatter([0.255], [-1.347], s=75, facecolor="#e6b0aa", edgecolor=CRIMSON, lw=1.2, zorder=5)
    ax2.text(0.38, -1.42, "Red #2\n(r = 1.371 m)", fontsize=7.3, color=CRIMSON, fontweight="bold")

    ax2.annotate(
        "Hard-sphere repair (0.20 s)\n1.479 m -> 0.386 m (0.26x)\n+ OpenCLIP colour flip",
        xy=(-0.23, 0.38),
        xytext=(0.52, 1.38),
        fontsize=7.3,
        color="#1c2833",
        bbox=dict(boxstyle="round,pad=0.26", fc="#fef9e7", ec=AMBER, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=AMBER, lw=1.1),
    )
    ax2.annotate(
        "Yellow sticks\n(r = 0.740 m,\nITA +1)",
        xy=(yel_rep[-1, 1], yel_rep[-1, 2]),
        xytext=(-2.45, 1.15),
        fontsize=7.4,
        fontweight="bold",
        color="#9a5b00",
        arrowprops=dict(arrowstyle="->", color="#9a5b00", lw=1.0),
    )
    ax2.annotate(
        "Struck Red exits\n(y = -3.13 m)",
        xy=(red_rep[-1, 1], red_rep[-1, 2]),
        xytext=(-2.35, -2.55),
        fontsize=7.4,
        fontweight="bold",
        color=CRIMSON,
        arrowprops=dict(arrowstyle="->", color=CRIMSON, lw=1.0),
    )

    ax2.set_xlim(-2.65, 2.85)
    ax2.set_ylim(-4.75, 2.65)
    ax2.set_aspect("equal", adjustable="box")
    ax2.grid(True, alpha=0.20)
    ax2.set_xlabel("House local x (m)")
    ax2.set_ylabel("House local y (m, + toward hog line)")
    ax2.set_title("(f) House View: Hard-Sphere Collision Repair & Radial Score")
    ax2.legend(loc="lower right", frameon=True, framealpha=0.95, fontsize=6.8)

    OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT_PNG, bbox_inches="tight", facecolor="#ffffff")
    plt.close(fig)
    print(f"Wrote {OUT_PNG} ({OUT_PNG.stat().st_size} bytes)")


if __name__ == "__main__":
    main()

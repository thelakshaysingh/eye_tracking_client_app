"""Made-up trial recordings, in the same shape the Unity app writes (GazeTrialRecorder.cs):
the 27 protocol columns, then the 10 extra columns relative to the head. Used by tools/send_sample.py to try
the server without a headset, and by the tests.
"""
from __future__ import annotations

import math
import random

from relay.uploads import PROTOCOL_COLUMNS

EXTRA_COLUMNS = [
    "sample", "ball_head_x", "ball_head_y", "ball_head_z",
    "gaze_dir_head_l_x", "gaze_dir_head_l_y", "gaze_dir_head_l_z",
    "gaze_dir_head_r_x", "gaze_dir_head_r_y", "gaze_dir_head_r_z",
]


def make_csv(rows: int = 1000, trial: int = 1, eye_occluded: str = "right", extras: bool = True,
             bad_fraction: float = 0.04, seed: int = 1, hz: int = 60) -> str:
    """A ball sweeping side to side 1.2 m ahead, with gaze that follows it. About 4% of rows have gaze lost.
    hz = rows a second; the ball's path plays at 70 rows a second whatever hz is, as on the headset."""
    rng = random.Random(seed)
    header = PROTOCOL_COLUMNS + (EXTRA_COLUMNS if extras else [])
    lines = [",".join(header)]
    for k in range(rows):
        t_ms = k * 1000 / hz
        sample = k * 70 // hz
        x = 0.35 * math.sin(sample / 70 * 2 * math.pi * 0.5)
        ball = (x, 0.0, 1.2)
        lost = rng.random() < bad_fraction
        conf = 0.0 if lost else round(rng.uniform(0.7, 1.0), 3)
        norm = math.sqrt(x * x + 1.44)
        gaze = (round(x / norm + rng.gauss(0, 0.002), 5), 0.0, round(1.2 / norm, 5))
        eye_l = (-0.032, 0.0, 0.0)
        eye_r = (0.032, 0.0, 0.0)
        row = [f"{t_ms:.2f}", str(trial), eye_occluded, f"{ball[0]:.5f}", f"{ball[1]:.5f}", f"{ball[2]:.5f}"]
        for origin in (eye_l, eye_r):
            row += [f"{v:.5f}" for v in origin] + [f"{v:.5f}" for v in gaze] + [f"{conf}"]
        row += ["0", "1.15", "0", "0", "0", "0", "1"]   # head position and rotation
        if extras:
            row += [f"{sample:.2f}", f"{ball[0]:.5f}", f"{ball[1]:.5f}", f"{ball[2]:.5f}"]
            row += [f"{v:.5f}" for v in gaze] * 2
        lines.append(",".join(row))
    return "\n".join(lines) + "\n"

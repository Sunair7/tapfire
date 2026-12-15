"""Points for one answer: half base, half speed bonus (docs/CONTRACT.md section 4)."""

import math


def points_for(points, time_ms, time_limit_ms, correct):
    """A correct answer earns between points/2 (at the buzzer) and points (instant)."""
    if not correct:
        return 0
    t = min(max(time_ms, 0), time_limit_ms)
    return math.floor(points * (1 - t / (2 * time_limit_ms)) + 0.5)

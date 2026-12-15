"""Points for one answer: half base, half speed bonus (docs/CONTRACT.md section 4)."""


def points_for(points, time_ms, time_limit_ms, correct):
    """A correct answer earns between points/2 (at the buzzer) and points (instant)."""
    if not correct:
        return 0
    t = min(max(time_ms, 0), time_limit_ms)
    # floor(points * (1 - t / 2T) + 0.5) in integers, so exact .5 cases never round down.
    return (points * (2 * time_limit_ms - t) + time_limit_ms) // (2 * time_limit_ms)

"""Expected AC delivery for the Ford Puma and go-e. Current limits remain electrical ratings."""

from __future__ import annotations

from bisect import bisect_left
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .domain import Capabilities

PUMA_PROFILE = "puma-2026-12"
PUMA_VOLTAGE = 230

# Median AC kW at each integer setting from 6 through 16 A, before battery losses.
_PUMA_KW = {
    1: (1.1657, 1.3364, 1.5776, 1.8134, 2.0307, 2.2648, 2.4838, 2.6973, 2.9248, 3.1444, 3.3587),
    3: (4.0149, 4.5022, 5.1872, 5.8753, 6.5167, 7.2007, 7.8823, 8.5073, 9.1959, 9.8834, 10.5221),
}
# A replayed ramp can still be above its final command. Recover the electrical
# limit of that exact plateau, never infer authority from a live meter reading.
_RATED_KW = {
    kw: phase * amps * PUMA_VOLTAGE / 1000
    for phase, levels in _PUMA_KW.items()
    for amps, kw in enumerate(levels, 6)
}


def expected_kw(caps: Capabilities, phase: int, amps: int) -> float:
    """Forecast AC delivery before EV battery losses, with nominal power outside the measured range."""
    if caps.ev_power_profile and phase in _PUMA_KW and 6 <= amps <= 16:
        return _PUMA_KW[phase][amps - 6]
    return phase * amps * caps.voltage / 1000


def exposure_kw(caps: Capabilities, forecast_kw: float) -> float:
    """Reserve rated power for a planned plateau, including intermediate ramp steps."""
    # Reconstructing power from native LP energy and duration can introduce
    # floating-point noise. Only match at the meter's 0.1 W resolution.
    return _RATED_KW.get(round(forecast_kw, 4), forecast_kw) if caps.ev_power_profile else forecast_kw


def bracket_amps(caps: Capabilities, phase: int, kw: float) -> tuple[int, int]:
    """Bound a continuous guidance value by legal levels, including OFF below minimum."""
    if kw <= 0:
        return 0, 0
    levels = range(caps.minimum_current_a, caps.maximum_current_a + 1)
    i = bisect_left(levels, kw, key=lambda a: expected_kw(caps, phase, a))
    if i == len(levels):
        return levels[-1], levels[-1]
    high = levels[i]
    if expected_kw(caps, phase, high) == kw:
        return high, high
    return (levels[i - 1] if i else 0), high

"""Measured GA104 (driver 617.42) semantics of the public graphics V/F table.

Every row read from ``get-public-vftable`` carries three planes:

* ``delta_mhz``   the programmed offset. A global P0 core offset is folded into
                  every graphics row; individual point offsets are added to it.
* ``default_mhz`` the factory curve *at the current temperature*. It moves
                  (observed -45/+90 MHz) between readbacks with every delta at
                  zero, but stays non-decreasing in voltage.
* ``frequency_mhz`` the configured (effective) curve the driver will run.

Attended idle probes on the RTX 3070 FE (2026-12-06, 36 point/core/lock
writes at 450-1237.5 mV, 142 full readbacks) established that the effective
curve is exactly the *smallest* curve that

1. is at or above ``default + delta`` at every point,
2. never decreases with voltage (a lowered point is lifted to its lower-voltage
   neighbour; a raised point lifts every higher point below it), and
3. never rises by more than ``MAX_STEP_MHZ`` from one point to the next (a
   point raised by more than that also lifts its lower-voltage neighbours).

Both constraints only *raise* frequencies, so the smallest such curve is
unique and is obtained by a backward step-limit pass followed by a forward
running maximum. Any configured frequency that differs from this prediction
is an unexplained curve modification and is a control failure.
"""

from .safety import ControlFailure

MAX_STEP_MHZ = 60


def effective(raw, max_step=MAX_STEP_MHZ):
    """Effective curve for raw ``default + delta`` values, in index order."""
    out = list(raw)
    for i in range(len(out) - 1, 0, -1):
        out[i - 1] = max(out[i - 1], out[i] - max_step)
    for i in range(1, len(out)):
        out[i] = max(out[i], out[i - 1])
    return out


def predict(curve, deltas=None):
    """Predicted configured frequencies for ``curve`` (VfPoint rows in index
    order) if the programmed deltas were ``deltas`` (index -> MHz; omitted
    rows keep the delta they report)."""
    deltas = deltas or {}
    return effective([p.default_mhz + deltas.get(p.index, p.delta_mhz) for p in curve])


def unexplained_rows(curve):
    """Rows whose configured frequency the measured driver rule does not explain."""
    return [(p, mhz) for p, mhz in zip(curve, predict(curve), strict=True) if abs(p.frequency_mhz - mhz) > 1e-6]


def normalized_rows(curve):
    """Rows the driver legitimately lifted above their own default + delta."""
    return [p.index for p in curve if p.frequency_mhz > p.default_mhz + p.delta_mhz + 1e-6]


def check_planes(curve):
    """Default plane sane and the configured plane explained by the rule."""
    for previous, point in zip(curve, curve[1:]):
        if point.default_mhz < previous.default_mhz:
            raise ControlFailure(f"Driver default V/F curve decreases between points {previous.index} "
                                 f"({previous.default_mhz} MHz) and {point.index} ({point.default_mhz} MHz)")
    if bad := unexplained_rows(curve):
        point, expected = bad[0]
        raise ControlFailure(
            f"Unexplained V/F curve modification at point {point.index} ({point.voltage_mv} mV): configured "
            f"{point.frequency_mhz} MHz, but default {point.default_mhz} MHz + delta {point.delta_mhz} MHz "
            f"normalizes to {expected} MHz ({len(bad)} row(s) differ)")


def supporting_writes(curve, index, offset, step_mhz=15, max_step=MAX_STEP_MHZ):
    """Point offsets that make ``index`` run exactly ``default + offset``.

    A positive offset is always representable on its own (lower points may be
    lifted, which a voltage lock at ``index`` never uses). A negative offset
    is lifted by any lower-voltage point whose current default is above the
    target, and by any higher point more than ``max_step`` per point above
    it. Those points get the smallest underclock (in ``step_mhz`` steps) that
    removes the constraint; nothing is ever raised. Returns ``{index: offset}``
    plus the supporting rows.
    """
    target = next(p for p in curve if p.index == index).default_mhz + offset
    writes = {index: offset} if offset else {}
    if offset < 0:
        position = next(i for i, p in enumerate(curve) if p.index == index)
        for i, p in enumerate(curve):
            if i == position:
                continue
            limit = target if i < position else target + max_step * (i - position)
            if p.default_mhz > limit:
                # Round the underclock away from zero onto the offset grid.
                writes[p.index] = -step_mhz * -(-(p.default_mhz - limit) // step_mhz)
    return {key: int(value) for key, value in writes.items()}

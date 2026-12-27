"""Sample-resolution phase continuity measurement for the raw SSIF0 FT8 tap.

This consumes PCM, not an analytic signal produced by a smoothing/resampling
filter: such a filter can spread a dropped sample over many phase increments.
The eight samples surrounding every splice give two independent sine/cosine
fits, extrapolated to the same instant. Their phase difference
removes the ordinary carrier advance. No expected message or repaired samples
enter the measurement.
"""
from __future__ import annotations

import numpy as np

FS = 48000
SYMBOL = 7680
# 2.86 degrees; one missing/extra sample at 600 Hz advances/retards 0.07854 rad.
# This also allows the short fits' carrier-frequency error across an abrupt,
# continuous-phase change between the extreme 600/643.75 Hz FT8 tones, and PCM16
# quantisation. The behavioural tests exercise that worst-case transition.
PHASE_LIMIT_RAD = 0.05
BOUNDARY_RADIUS = FS // 50          # +/-20 ms, including onset/ramp uncertainty
FIT_SAMPLES = 4                    # each side; independent, no cross-splice smoothing


def measure_phase(x: np.ndarray, first: int, last: int,
                  frequencies: np.ndarray) -> dict:
    """Measure every splice between the measurable endpoint amplitude ramps.

    Boundary i is the transition from symbol i-1 to i (1-based). Report the
    maximum in its +/-20 ms neighbourhood and in each remaining symbol interior;
    together these regions cover *all* measured splices, without gaps. Locations
    are absolute WAV frame indices (the first sample on the right of a splice).
    Below max(1000, peak/3) PCM units, short-fit phase is poorly conditioned by
    PCM16 quantisation and amplitude slope. Trim only contiguous endpoint ramps
    and report their extent. Never exclude a low-amplitude interval inside TX.
    """
    x = np.asarray(x, dtype=float)
    frequencies = np.asarray(frequencies, dtype=float)
    if (not np.all(np.isfinite(x)) or not len(frequencies) or
            not np.all(np.isfinite(frequencies)) or
            first < 0 or last >= len(x) or last - first < 4):
        raise ValueError("invalid phase measurement input")
    carrier = float((np.min(frequencies) + np.max(frequencies)) / 2)
    if not 100 <= carrier <= 3000:
        raise ValueError(f"phase carrier outside 100..3000 Hz: {carrier}")
    w = 2 * np.pi * carrier / FS
    burst = x[first:last + 1]
    n = FIT_SAMPLES

    def fit(t):
        weights = np.linalg.pinv(np.column_stack((np.cos(w * t), np.sin(w * t))))
        return (np.convolve(burst, weights[0, ::-1], "valid") +
                1j * np.convolve(burst, weights[1, ::-1], "valid"))

    # Two samples amplify PCM rounding and the guest's 8 -> 48 kHz interpolation
    # corners into periodic >0.05-rad false alarms at ~2188 PCM peak. Four samples
    # per side suppress that bias while still detecting one lost/extra sample.
    left = fit(np.arange(-n, 0) + .5)[:-n]
    right = fit(np.arange(n) + .5)[n:]
    steps = np.abs(np.angle(left * np.conj(right)))
    frames = np.arange(first + n, last - n + 2)
    peak = float(np.max(np.abs(burst)))
    amplitude_floor = max(1000., peak / 3)
    level = np.minimum(np.abs(left), np.abs(right))
    # An endpoint ramp can cross the floor repeatedly by a few PCM units. Require
    # eight consecutive reliable splices to locate its end; retain every dip
    # between the two endpoint runs. This is a reported endpoint limitation.
    stable = 2 * FIT_SAMPLES
    measurable = np.flatnonzero(np.convolve((level >= amplitude_floor).astype(int),
                                            np.ones(stable, dtype=int), "valid") == stable)
    if not len(measurable):
        raise ValueError("insufficient amplitude for phase measurement")
    begin, end = int(measurable[0]), int(measurable[-1]) + stable
    excluded = dict(leading_splices=begin, trailing_splices=len(steps) - end)
    steps, frames, level = steps[begin:end], frames[begin:end], level[begin:end]
    # A zero/stale DMA buffer inside TX must not pass atan2(0, 0).
    lost = level < amplitude_floor

    def maximum(mask: np.ndarray) -> dict:
        indices = np.flatnonzero(mask)
        if not len(indices):
            raise ValueError("phase region has no samples")
        k = int(indices[np.argmax(steps[indices])])
        return dict(max_step_rad=float(steps[k]), frame=int(frames[k]))

    boundary_mask = np.zeros(len(steps), dtype=bool)
    boundaries = []
    for i in range(1, len(frequencies)):
        centre = first + i * SYMBOL
        mask = np.abs(frames - centre) <= BOUNDARY_RADIUS
        boundary_mask |= mask
        boundaries.append(dict(boundary=i, nominal_frame=centre, **maximum(mask)))
    interiors = []
    for i in range(len(frequencies)):
        mask = (~boundary_mask & (frames >= first + i * SYMBOL) &
                (frames < first + (i + 1) * SYMBOL))
        # The final interpolation tail belongs to the last symbol as well.
        if i == len(frequencies) - 1:
            mask = ~boundary_mask & (frames >= first + i * SYMBOL)
        interiors.append(dict(symbol=i, **maximum(mask)))
    failing = (steps > PHASE_LIMIT_RAD) | lost
    # Group neighbouring failing splices without discarding their maxima.
    edges = np.diff(np.r_[False, failing, False].astype(int))
    events = []
    for begin, end in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        k = begin + int(np.argmax(steps[begin:end]))
        events.append(dict(first_frame=int(frames[begin]), last_frame=int(frames[end - 1]),
                           frame=int(frames[k]), max_step_rad=float(steps[k]),
                           low_amplitude=bool(np.any(lost[begin:end]))))
    return dict(limit_rad=PHASE_LIMIT_RAD, carrier_hz=carrier,
                fit_samples_per_side=FIT_SAMPLES, endpoint_stable_splices=stable,
                amplitude_floor_pcm=amplitude_floor, endpoint_exclusions=excluded,
                measured_splices=len(steps), first_frame=int(frames[0]),
                last_frame=int(frames[-1]), **maximum(np.ones(len(steps), dtype=bool)),
                boundaries=boundaries, interiors=interiors, events=events,
                low_amplitude_splices=int(np.count_nonzero(lost)), passed=not np.any(failing))

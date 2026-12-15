"""Time axis, Dubai ambient temperature and building occupancy. All pure functions of absolute time,
so any window of the timeline gives the same values (needed for backfill/live continuity)."""
import numpy as np


class TimeAxis:
    """1-minute grid. tmin = minutes since 1970-01-01 UTC."""

    def __init__(self, start_min: int, end_min: int):
        self.tmin = np.arange(start_min, end_min, dtype="int64")
        self.grid = self.tmin.astype("datetime64[m]")
        self.n = len(self.tmin)
        day = self.tmin // 1440
        self.day = day
        self.minute_of_day = self.tmin % 1440
        self.hour = self.minute_of_day / 60.0
        self.dow = (day + 3) % 7          # Monday=0 (1970-01-01 was a Thursday)
        self.weekday = self.dow < 5


def ambient(ax: TimeAxis, seed: int) -> np.ndarray:
    """28-45 degC: daily sine peaking ~15:00 plus a smooth day-to-day offset (hot/cool spells)."""
    diurnal = 36.5 + 8.5 * np.sin(2 * np.pi * (ax.hour - 9.0) / 24.0)
    d0, d1 = int(ax.day[0]), int(ax.day[-1]) + 2
    offs = np.array([np.random.default_rng([seed, 9001, d]).normal(0, 1.6) for d in range(d0, d1 + 1)])
    offs = np.clip(offs, -3.0, 3.0)
    frac = ax.minute_of_day / 1440.0
    i = ax.day - d0
    spell = offs[i] * (1 - frac) + offs[i + 1] * frac
    return np.clip(diurnal + spell, 26.0, 46.0)


_WEEKDAY = ([0, 5, 7, 9, 12, 17, 19, 22, 24], [0.12, 0.12, 0.35, 0.90, 1.0, 0.95, 0.60, 0.20, 0.12])
_WEEKEND = ([0, 8, 11, 14, 20, 24], [0.10, 0.15, 0.50, 0.55, 0.40, 0.10])


def occupancy(ax: TimeAxis) -> np.ndarray:
    wd = np.interp(ax.hour, *_WEEKDAY)
    we = np.interp(ax.hour, *_WEEKEND)
    return np.where(ax.weekday, wd, we)

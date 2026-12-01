# The two notebooks use reflected Gaussian KDEs with different bandwidths and CDF grids.
from datetime import date, timedelta

import numpy as np
from scipy.integrate import cumulative_trapezoid
from scipy.stats import gaussian_kde

WEEK = timedelta(days=7)


def monday(day):
    return day - timedelta(days=day.weekday())


def complete_weeks(start, end, coverage):
    # The first and last Monday of weeks lying wholly inside the range and the source coverage.
    start = max(start, coverage[0])
    end = min(end, coverage[1])
    first = monday(start) + (WEEK if start.weekday() else timedelta())
    last = monday(end) - (WEEK if end.weekday() != 6 else timedelta())
    return first, last


def observations(family, totals, start, end, coverage):
    # Truncated boundary weeks are suitable for the activity chart, not a weekly demand sample.
    first, last = complete_weeks(start, end, coverage)
    if family == "Paperboard":
        # Final Data Transform takes the observed Y47 weeks directly from aggregate_orders().
        return [(d, tons) for d, tons in sorted(totals.items()) if first <= d <= last]
    weekly = []
    while first <= last:
        weekly.append((first, totals.get(first, 0.0)))
        first += WEEK
    return weekly


def holding_periods(weekly, weeks, first, last, skip=()):
    # Rolling sums of `weeks` consecutive calendar weeks: weeks 1..n, then 2..n+1, and so on.
    # Each sum is the demand the warehouse must cover while holding inventory for that long.
    # A week without a recorded value adds no demand; a period touching a skipped week is dropped.
    values = dict(weekly)
    periods = []
    while first + (weeks - 1) * WEEK <= last:
        span = [first + i * WEEK for i in range(weeks)]
        if not any(week in skip for week in span):
            periods.append((first, float(np.sum([values.get(week, 0.0) for week in span]))))
        first += WEEK
    return periods


def weeks_of_data(order_weeks, skip=()):
    # Calendar weeks from the first week with customer orders to the last, counting the weeks
    # without orders in between (demand was zero) but not skipped ones (demand unknown).
    if not order_weeks:
        return 0
    first, last = min(order_weeks), max(order_weeks)
    return (last - first).days // 7 + 1 - sum(1 for week in skip if first <= week <= last)


# A user-chosen bin size may not split the histogram into more bars than this.
MAX_BINS = 1000
# By default the observed range of demand is split into this many equal bars.
DEFAULT_BINS = 10


class DemandDistribution:
    def __init__(self, family, weekly, weeks=1, bandwidth=None, bin_size=None):
        # `weekly` holds one demand total per observation; with `weeks` > 1 each is an n-week sum.
        # `bandwidth` (KDE standard deviation, tons) and `bin_size` (histogram bar width, tons)
        # override the defaults when given.
        self.tons = tons = np.asarray([value for _, value in weekly], dtype=float)
        period = "demand weeks" if weeks == 1 else f"{weeks}-week replenishment periods"
        if len(tons) < 2 or max(tons) <= 0:
            raise ValueError(f"At least two complete {period} with observed activity are needed.")
        self.custom_bin_size = bin_size
        if family == "Containerboard":
            if np.std(tons, ddof=1) == 0:
                raise ValueError(f"The {period} have no variation for the Containerboard density fit.")
            reflected = np.concatenate((tons, -tons))
            std = np.std(reflected, ddof=1)
            self.default_bandwidth = 0.1 * std
            h = bandwidth or self.default_bandwidth
            # gaussian_kde's scalar bw_method is the bandwidth as a multiple of the data's std.
            kde = gaussian_kde(reflected, bw_method=h / std)
            self.x = np.linspace(0, max(tons.max(), 1) + 2 * h, 5000)
            self.density = 2 * kde(self.x)
            integral = cumulative_trapezoid(self.density, self.x, initial=0)
            self.density /= integral[-1]
            self.cdf = np.clip(integral / integral[-1], 0, 1)
        else:
            std = np.std(tons, ddof=1)
            spread = min(std, (np.percentile(tons, 75) - np.percentile(tons, 25)) / 1.34)
            spread = spread if spread > 0 else std
            self.default_bandwidth = 0.9 * spread * len(tons) ** (-0.2) if spread else 50 * weeks
            h = bandwidth or self.default_bandwidth
            self.x = np.linspace(0, tons.max() + 4 * h, 1000)
            self.density = np.zeros_like(self.x)
            for v in tons:
                self.density += (np.exp(-0.5 * ((self.x-v)/h)**2)
                                 + np.exp(-0.5 * ((self.x+v)/h)**2))
            self.density /= len(tons) * h * np.sqrt(2 * np.pi)
            integral = np.cumsum(self.density) * (self.x[1] - self.x[0])
            self.cdf = integral / integral[-1]
        self.cdf[-1] = 1.0
        self.bandwidth = float(h)

    def inventory(self, risk):
        return float(np.interp(1-risk/100, self.cdf, self.x))

    def risk(self, quantity):
        return float(100 * (1 - np.interp(quantity, self.x, self.cdf)))

    def chart(self, recommendation):
        # The default bars fit the smallest to the largest observation (from 0 if all are equal).
        # The page regroups these itself when its slider asks for another bin size.
        low, high = self.tons.min(), self.tons.max()
        edges = np.linspace(low if low < high else 0, high, DEFAULT_BINS + 1)
        default = edges[1] - edges[0]
        width = default
        if self.custom_bin_size:
            # Widen a very small chosen size so the chart stays a readable number of bars.
            low = edges[0]
            width = max(self.custom_bin_size, (high - low) / MAX_BINS)
            edges = low + width * np.arange(max(1, int(np.ceil((high - low) / width))) + 1)
            edges[-1] = max(edges[-1], high)
        counts, _ = np.histogram(self.tons, edges)
        # Use a shared density axis; each histogram bar's area is its observed probability.
        bars = [[float(lo), float(hi), int(n), n / (len(self.tons) * (hi-lo))]
                for lo, hi, n in zip(edges, edges[1:], counts)]
        x = np.unique(np.append(np.linspace(0, self.x[-1], 420), recommendation))
        curve = np.column_stack((x, np.interp(x, self.x, self.density))).tolist()
        return {"bins": bars, "curve": curve,
                "bin_size": float(width), "default_bin_size": float(default),
                "bandwidth": self.bandwidth, "default_bandwidth": float(self.default_bandwidth)}

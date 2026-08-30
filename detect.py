"""Detectors for a distributed capture fleet.

Design constraints that come from having run one of these in production rather than
from reading about them:

1. No per-device tuning. 314 devices today is 3,000 devices after two more Series B
   customers. Anything requiring a human to set a threshold per device is already dead.

2. Robust baselines, not means. A device that has been broken for a week poisons its own
   mean and stops alerting. Median and MAD over a trailing window do not.

3. Seasonal conditioning. Warehouse volume on a Sunday is a quarter of Monday. A flat
   threshold either pages every weekend or never fires at all.

4. Persistence before paging. Single-day dips are noise. Requiring k of the last n days
   to breach converts a noisy detector into a quiet one and costs a day of latency.

5. Severity in the customer's units. "Device FAC031-D2 is degraded" is not an incident.
   "FAC031 has 23% of its rack locations unscanned for four days" is, because that is
   the sentence the customer will say first.
"""
import statistics as st
from collections import defaultdict, deque
from fleet import ZONES

TRAIL_WEEKS  = 8      # same-weekday observations kept per device
REL_NOISE_FLOOR = 0.12   # a device's own day-to-day variation, as a share of median
ZONE_TRAIL   = 14     # trailing window for zone coverage
ZONE_EXPECT  = 0.70   # a zone seen on this share of trailing days is expected
ZONE_ABSENT  = 2      # consecutive days absent before it counts
MIN_HISTORY  = 6      # same-weekday observations before a device is scored. This is
                      # counted PER WEEKDAY BUCKET, not per device-day: bucketing by
                      # weekday means a device accrues one sample per bucket per week,
                      # so a threshold sized for raw device-days silently disables the
                      # detector forever
PERSIST_K    = 2      # breaches required...
PERSIST_N    = 3      # ...within this many days


def _mad(xs, med):
    m = st.median(abs(x - med) for x in xs)
    return m * 1.4826 if m > 0 else 0.0


def robust_z(value, history):
    """Deviation in robust sigmas against the same weekday's own history.

    Falls back to a Poisson sigma when MAD collapses, which it does on low-count
    devices where half the window is the same integer."""
    if len(history) < MIN_HISTORY:
        return None
    med = st.median(history)
    # Sigma is floored three ways. MAD over six observations is itself a noisy
    # statistic, and when it comes out small it manufactures enormous z-scores out of
    # ordinary days. The floors are the irreducible noise the process actually has:
    # counting noise, and the day-to-day variation no baseline can remove.
    sigma = max(_mad(history, med),
                max(med, 1.0) ** 0.5,        # Poisson
                REL_NOISE_FLOOR * med)       # process noise
    return (value - med) / sigma


# ------------------------------------------------------------------ detectors
def detect(rows, z_thresh=-3.0, stale_window=5, skew_tolerance_min=180,
           coverage_drop=0.25):
    """One pass over the fleet. Returns a signal per device-day.

    Four independent detectors, because the four expensive failure modes are
    independent and a volume check catches exactly one of them:

      volume    seasonal robust z on scan count
      stale     repeated content fingerprint inside a rolling window
      clock     ingest-time to event-time skew outside tolerance
      coverage  distinct locations touched against the device's own trailing norm
    """
    by_dev = defaultdict(list)
    for r in rows:
        by_dev[r["device_id"]].append(r)

    signals = []
    for dev, drows in by_dev.items():
        drows.sort(key=lambda r: r["day_index"])
        # trailing history bucketed by weekday so seasonality is conditioned out
        hist = defaultdict(lambda: deque(maxlen=TRAIL_WEEKS))
        cov_hist = defaultdict(lambda: deque(maxlen=TRAIL_WEEKS))
        seen_hashes = deque(maxlen=stale_window)
        breaches = deque(maxlen=PERSIST_N)
        zone_trail = deque(maxlen=ZONE_TRAIL)      # bitmaps of recent days
        zone_absent = defaultdict(int)

        for r in drows:
            wd = r["day_index"] % 7
            zv = robust_z(r["scans"], list(hist[wd]))
            zc = robust_z(r["locations_covered"], list(cov_hist[wd]))

            flags = []
            if zv is not None and zv <= z_thresh:
                flags.append("volume")
            if r["content_hash"] in seen_hashes:
                flags.append("stale")
            if abs(r["clock_skew_min"]) > skew_tolerance_min:
                flags.append("clock")
            # Coverage has to be judged against the same weekday, exactly like volume.
            # Judging it against a flat trailing median pages the whole fleet every
            # Saturday, which is how a monitoring system gets muted in week two.
            if zc is not None and zc <= z_thresh:
                flags.append("coverage")
            elif len(cov_hist[wd]) >= 3 and r["locations_covered"] < (
                    1 - coverage_drop) * st.median(cov_hist[wd]):
                flags.append("coverage")

            # Zone coverage. A route regression barely moves the scan count and does not
            # move it at all once the device redistributes its passes over what is left.
            # What it moves is the SET of zones touched, so watch the set. A zone that
            # was reliably covered and has now been dark two days running is a route
            # that changed, and it is also the exact sentence the customer will use.
            dark = []
            if len(zone_trail) >= ZONE_TRAIL // 2:
                for z in range(ZONES):
                    bit = 1 << z
                    seen = sum(1 for b in zone_trail if b & bit)
                    if seen >= ZONE_EXPECT * len(zone_trail):
                        if r["zone_bitmap"] & bit:
                            zone_absent[z] = 0
                        else:
                            zone_absent[z] += 1
                            if zone_absent[z] >= ZONE_ABSENT:
                                dark.append(z)
            if dark:
                flags.append("zone")

            breaches.append(1 if flags else 0)
            fires = sum(breaches) >= PERSIST_K

            signals.append({**r, "z_volume": zv, "z_coverage": zc,
                            "dark_zones": dark, "flags": flags,
                            "alert": bool(flags) and fires})

            # update AFTER scoring so a device never baselines against its own bad day
            if not flags:
                hist[wd].append(r["scans"])
                cov_hist[wd].append(r["locations_covered"])
            if r["scans"] > 0 and "zone" not in flags:
                zone_trail.append(r["zone_bitmap"])
            seen_hashes.append(r["content_hash"])
    signals.sort(key=lambda s: (s["day_index"], s["device_id"]))
    return signals


def detect_naive(rows, floor_ratio=0.5):
    """The baseline being compared against. Not a strawman: it is week-over-week, which
    is what a competent team builds first and what most fleets are actually running.

    Is the device reporting, and is today's count at least half of the same weekday last
    week. Seasonality handled, which is the hard part everyone gets right eventually.

    What it cannot do, at all, is see a device that is reporting a healthy volume of
    fabricated data. No count-based check can. That is the point of the comparison."""
    by_dev = defaultdict(list)
    for r in rows:
        by_dev[r["device_id"]].append(r)
    signals = []
    for dev, drows in by_dev.items():
        drows.sort(key=lambda r: r["day_index"])
        hist = {}
        for r in drows:
            wd = r["day_index"] % 7
            prev = hist.get(wd)
            alert = r["scans"] == 0 or (prev is not None and r["scans"] < floor_ratio * prev)
            signals.append({**r, "flags": ["naive"] if alert else [], "alert": alert})
            hist[wd] = r["scans"]
    signals.sort(key=lambda s: (s["day_index"], s["device_id"]))
    return signals


# ------------------------------------------------------------------ incidents
def to_incidents(signals, close_after=3):
    """Collapse alerting device-days into incidents.

    This is not cosmetic. A device that fails on day 40 and is still failing on day 90
    generates fifty alerts and one problem. Scoring per device-day flatters any detector
    that fires constantly and, more to the point, fifty pages for one problem is how a
    team learns to ignore the channel. An incident opens on the first alerting day and
    closes after `close_after` consecutive clean ones. Incidents-per-day is the number a
    human actually experiences, so it is the number the alert budget is set against."""
    by_dev = defaultdict(list)
    for s in signals:
        by_dev[s["device_id"]].append(s)
    incidents = []
    for dev, ss in by_dev.items():
        ss.sort(key=lambda s: s["day_index"])
        cur, clean = None, 0
        for s in ss:
            if s["alert"]:
                clean = 0
                if cur is None:
                    cur = {"device_id": dev, "facility_id": s["facility_id"],
                           "open_day": s["day_index"], "close_day": None,
                           "flags": set(s["flags"]), "days": 1}
                else:
                    cur["flags"] |= set(s["flags"])
                    cur["days"] += 1
            elif cur is not None:
                clean += 1
                if clean >= close_after:
                    cur["close_day"] = s["day_index"] - close_after + 1
                    incidents.append(cur)
                    cur, clean = None, 0
        if cur is not None:
            incidents.append(cur)
    incidents.sort(key=lambda i: i["open_day"])
    return incidents


# ------------------------------------------------------------------ scoring
def score(signals, truth, grace_days=14, days=None):
    """Three numbers that matter.

    detection latency  days from failure onset to the incident being opened. This is
                       what the customer experiences, and an uptime dashboard is
                       structurally unable to report it
    bad device-days    device-days of corrupted data shipped before anyone noticed.
                       This is what a customer's inventory accuracy is made of
    incidents per day  what a human actually sees. An alerting system nobody mutes
                       pages a few times a day, so precision only means anything
                       relative to that budget
    """
    days = days or (max(s["day_index"] for s in signals) + 1)
    incidents = to_incidents(signals)
    onset = {t["device_id"]: t for t in truth}

    matched, true_inc = {}, set()
    for idx, inc in enumerate(incidents):
        t = onset.get(inc["device_id"])
        if t and t["start_day"] <= inc["open_day"] <= t["start_day"] + grace_days:
            true_inc.add(idx)
            prev = matched.get(inc["device_id"])
            if prev is None or inc["open_day"] < prev:
                matched[inc["device_id"]] = inc["open_day"]
        elif t and inc["open_day"] > t["start_day"]:
            true_inc.add(idx)          # late but still a real failure, not a false page

    per_mode = defaultdict(lambda: {"n": 0, "caught": 0, "latency": [], "bad_days": 0})
    for t in truth:
        m = per_mode[t["mode"]]
        m["n"] += 1
        if t["device_id"] in matched:
            lat = matched[t["device_id"]] - t["start_day"]
            m["caught"] += 1
            m["latency"].append(lat)
            m["bad_days"] += lat
        else:
            m["bad_days"] += days - t["start_day"]     # never caught: bad all the way

    rows = []
    for mode, m in sorted(per_mode.items()):
        rows.append({"mode": mode, "n": m["n"], "caught": m["caught"],
                     "detection_rate": m["caught"] / m["n"],
                     "median_latency_days": st.median(m["latency"]) if m["latency"] else None,
                     "bad_device_days": m["bad_days"]})
    false_inc = len(incidents) - len(true_inc)
    return {"by_mode": rows, "caught": sum(r["caught"] for r in rows), "total": len(truth),
            "bad_device_days": sum(r["bad_device_days"] for r in rows),
            "incidents": len(incidents), "false_incidents": false_inc,
            "incidents_per_day": len(incidents) / days,
            "false_per_day": false_inc / days,
            "precision": 1 - false_inc / max(len(incidents), 1)}

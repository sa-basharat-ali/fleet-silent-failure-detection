"""A distributed capture fleet, 90 days, with failures injected at known times.

The model is a fleet of capture devices (drones, forklift-mounted cameras) deployed
across customer facilities. Each device produces scan records tied to rack locations.

Five failure modes are injected, with ground truth. Only the first one is easy:

  hard_offline    device stops producing records entirely
  partial_degrade volume falls to a third and stays there. Lens haze, a battery that
                  no longer holds a full flight, a route that quietly got shorter
  stale_repeat    volume looks perfectly normal and the CONTENT is yesterday's. Edge
                  store corruption. The device is healthy, the data is fiction
  clock_drift     device clock skews, records land in the wrong day partition. Two
                  days look wrong for one root cause and neither device is broken
  coverage_gap    device flies, volume is normal, and a block of rack locations has
                  silently dropped out of the route

Every one of these except the first is invisible to an uptime check, and the last three
are invisible to a volume check as well. That is the whole problem: the failures that
cost a customer their trust are the ones where the device says it is fine.

Deterministic seed. No customer data.
"""
import random, math, hashlib
from datetime import date, timedelta

SEED = 415
N_FACILITIES = 110
DAYS = 90
ZONES = 12          # zones per device route
START = date(2026, 5, 1)

FAILURES = ("hard_offline", "partial_degrade", "stale_repeat", "clock_drift", "coverage_gap")


def _shift_factor(d):
    """Warehouses do not scan evenly. Weekends are light, Monday is heavy."""
    return {0: 1.18, 1: 1.05, 2: 1.02, 3: 1.04, 4: 1.10, 5: 0.55, 6: 0.28}[d.weekday()]


def build(seed=SEED):
    rnd = random.Random(seed)
    facilities, devices = [], []
    for f in range(N_FACILITIES):
        n_loc = rnd.choice([800, 1200, 1600, 2400, 3200])
        n_dev = max(2, round(n_loc / 700))
        facilities.append({"facility_id": f"FAC{f:03d}", "n_locations": n_loc,
                           "n_devices": n_dev,
                           "customer": f"CUST{rnd.randrange(1, 14):02d}"})
        for d in range(n_dev):
            devices.append({
                "device_id": f"FAC{f:03d}-D{d}", "facility_id": f"FAC{f:03d}",
                "base_scans": rnd.randint(220, 520),
                "loc_lo": int(n_loc * d / n_dev), "loc_hi": int(n_loc * (d + 1) / n_dev),
            })

    # inject failures into ~14% of devices, never before day 25 so baselines can form
    truth = []
    picked = rnd.sample(devices, k=int(len(devices) * 0.14))
    for i, dev in enumerate(picked):          # round-robin so every mode is represented
        mode = FAILURES[i % len(FAILURES)]
        start = rnd.randrange(25, DAYS - 8)
        truth.append({"device_id": dev["device_id"], "mode": mode, "start_day": start,
                      "facility_id": dev["facility_id"]})
    by_dev = {t["device_id"]: t for t in truth}

    rows = []
    for dev in devices:
        f = by_dev.get(dev["device_id"])
        span = dev["loc_hi"] - dev["loc_lo"]
        for day in range(DAYS):
            d = START + timedelta(days=day)
            active = f and day >= f["start_day"]
            mode = f["mode"] if active else None

            mu = dev["base_scans"] * _shift_factor(d)
            mu *= rnd.gauss(1.0, 0.11)                       # ordinary day-to-day noise
            if mode == "hard_offline":
                mu = 0
            elif mode == "partial_degrade":
                mu *= 0.34
            n = max(0, int(rnd.gauss(mu, math.sqrt(max(mu, 1)) * 1.6)))

            # which rack locations did it actually touch, bucketed into the ZONES a
            # warehouse is actually organised by. A zone bitmap is what makes a route
            # regression visible: the count of locations barely moves, the set does.
            lo, hi = dev["loc_lo"], dev["loc_hi"]
            hi_eff = lo + int(span * 0.55) if mode == "coverage_gap" else hi
            locs, zones = set(), 0
            for _ in range(n):
                loc = rnd.randrange(lo, max(hi_eff, lo + 1))
                locs.add(loc)
                zones |= 1 << min(int((loc - lo) / max(span, 1) * ZONES), ZONES - 1)

            # content fingerprint. stale_repeat replays the previous day verbatim
            if mode == "stale_repeat":
                payload = f"{dev['device_id']}|{f['start_day'] - 1}"
            else:
                payload = f"{dev['device_id']}|{day}|{n}|{len(locs)}"
            digest = hashlib.sha1(payload.encode()).hexdigest()[:16]

            skew = rnd.gauss(0, 4)                           # minutes, ingest lag
            if mode == "clock_drift":
                skew += 60 * 26                              # just over a day
            rows.append({
                "date": d.isoformat(), "day_index": day,
                "device_id": dev["device_id"], "facility_id": dev["facility_id"],
                "scans": n, "locations_covered": len(locs), "zone_bitmap": zones,
                "content_hash": digest, "clock_skew_min": round(skew, 1),
            })
    return facilities, devices, rows, truth


if __name__ == "__main__":
    fac, dev, rows, truth = build()
    from collections import Counter
    print(f"{len(fac)} facilities, {len(dev)} devices, {len(rows):,} device-days")
    print(f"{len(truth)} injected failures: {dict(Counter(t['mode'] for t in truth))}")

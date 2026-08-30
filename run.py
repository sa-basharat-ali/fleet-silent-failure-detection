#!/usr/bin/env python3
"""Silent-failure detection for a distributed capture fleet.

    python3 run.py        stdlib only, no install, ~17s

Generated fleet, deterministic seed, no customer data. The failure taxonomy and the
detector design are the point; the numbers are illustrative.
"""
import os, sys, json, statistics as st
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))
from collections import defaultdict
import fleet, detect

line = lambda c="=", n=84: print(c * n)
fac, devs, rows, truth = fleet.build()
days = fleet.DAYS
MODES = ("hard_offline", "partial_degrade", "stale_repeat", "clock_drift", "coverage_gap")

print()
line()
print("  SILENT FAILURE DETECTION ACROSS A DISTRIBUTED CAPTURE FLEET")
line()
print(f"  {len(fac)} facilities   {len(devs)} devices   {len(rows):,} device-days   {days} days")
print(f"  {len(truth)} failures injected at known times, five modes, ground truth held out")

print("\n\n1. THE FAILURE TAXONOMY, AND WHY FOUR OF THE FIVE ARE INVISIBLE\n")
print("""   hard_offline      device stops producing records
                     caught by: an uptime check

   partial_degrade   volume falls to a third and stays there. Lens haze, a battery
                     that no longer holds a full flight, a route that got shorter
                     caught by: a volume check, once it knows about weekends

   stale_repeat      volume is perfectly normal and the CONTENT is yesterday's.
                     Edge store corruption. The device is healthy, the data is fiction
                     caught by: nothing that counts rows

   clock_drift       device clock skews and records land in the wrong day partition.
                     Two days look wrong, one device is at fault, neither is down
                     caught by: nothing that counts rows

   coverage_gap      device flies its route, volume is normal, and a block of rack
                     locations has silently dropped out of it
                     caught by: nothing that counts rows""")
print("\n   The first is an alert. The other four are a customer telling you their numbers")
print("   are wrong and nobody being able to say why. I met the third kind the hard way")
print("   on a retail vision fleet: branches reporting healthy row counts for weeks with")
print("   a corrupt edge store underneath, and an 80% data loss nobody had noticed.")

# ---- 2. head to head --------------------------------------------------------
base = detect.score(detect.detect_naive(rows), truth, days=days)
prop = detect.score(detect.detect(rows), truth, days=days)
bm = {r["mode"]: r for r in base["by_mode"]}
pm = {r["mode"]: r for r in prop["by_mode"]}

print("\n\n2. WEEK-OVER-WEEK VOLUME CHECK vs THE PROPOSED DETECTOR\n")
print("   The baseline is not a strawman. It compares each day to the same weekday last")
print("   week, so seasonality is handled, which is the part everyone gets right.\n")
hdr = "   {:<18}{:>4}{:>12}{:>12}{:>10}{:>13}{:>13}".format(
    "failure mode", "n", "baseline", "proposed", "latency", "bad d-days", "with detector")
print(hdr)
print("   " + "-" * 79)
for mode in MODES:
    b, p = bm[mode], pm[mode]
    lat = "{:.0f}d".format(p["median_latency_days"]) if p["median_latency_days"] is not None else "-"
    print("   {:<18}{:>4}{:>12}{:>12}{:>10}{:>13,}{:>13,}".format(
        mode, p["n"], "{}/{}".format(b["caught"], b["n"]),
        "{}/{}".format(p["caught"], p["n"]), lat,
        b["bad_device_days"], p["bad_device_days"]))
print("   " + "-" * 79)
print("   {:<18}{:>4}{:>12}{:>12}{:>10}{:>13,}{:>13,}".format(
    "TOTAL", base["total"], "{}/{}".format(base["caught"], base["total"]),
    "{}/{}".format(prop["caught"], prop["total"]), "",
    base["bad_device_days"], prop["bad_device_days"]))

cut = 1 - prop["bad_device_days"] / base["bad_device_days"]
print("\n   Bad device-days is the number that matters. It is device-days of corrupted or")
print("   missing data shipped into a customer's inventory numbers before anyone noticed,")
print("   and it is what their trust in the product is actually made of.")
print("   {:,} -> {:,}, down {:.0%}.".format(base["bad_device_days"], prop["bad_device_days"], cut))
print("\n   The baseline catches every failure that moves a row count and none of the three")
print("   that do not. That is not a tuning problem. No threshold on a count detects a")
print("   device that is reporting a healthy volume of fabricated data.")

# ---- 3. alert budget --------------------------------------------------------
print("\n\n3. THE ALERT BUDGET, WHICH IS THE REAL CONSTRAINT\n")
print("   {:<26}{:>14}{:>14}".format("", "baseline", "proposed"))
print("   " + "-" * 54)
for lbl, key, fmt in (("incidents opened / day", "incidents_per_day", "{:.2f}"),
                      ("false pages / day", "false_per_day", "{:.2f}"),
                      ("precision", "precision", "{:.0%}")):
    print("   {:<26}{:>14}{:>14}".format(lbl, fmt.format(base[key]), fmt.format(prop[key])))
mtbf = len(devs) * days / max(prop["false_incidents"], 1)
print("\n   Alerting on device-days rather than incidents is the mistake that kills these")
print("   systems. A device that fails on day 40 and is still failing on day 90 is one")
print("   problem and fifty pages, and fifty pages is how a team learns to mute a channel.")
print("   Incidents open on the first alerting day and close after three clean ones.")
print("\n   {:.0%} precision reads badly until you put it in fleet terms: one false page per".format(prop["precision"]))
print("   {:,.0f} device-days, about one every day and a half across {} devices. That is a".format(mtbf, len(devs)))
print("   budget a human can actually live inside, and it is the number to hold fixed when")
print("   the fleet triples. False pages scale with device count; attention does not.")

# ---- 4. worked example ------------------------------------------------------
sig = detect.detect(rows)
by_dev = defaultdict(list)
for s in sig:
    by_dev[s["device_id"]].append(s)
tgt = next(t for t in truth if t["mode"] == "stale_repeat")
print("\n\n4. ONE SILENT FAILURE, DAY BY DAY\n")
print("   {}, mode {}, onset day {}\n".format(tgt["device_id"], tgt["mode"], tgt["start_day"]))
print("   {:>5}{:>9}{:>7}{:>9}{:>11}   {}".format("day", "scans", "locs", "vol z", "content", "flags"))
print("   " + "-" * 62)
for s in sorted(by_dev[tgt["device_id"]], key=lambda x: x["day_index"]):
    if not (tgt["start_day"] - 3 <= s["day_index"] <= tgt["start_day"] + 4):
        continue
    z = "{:+.1f}".format(s["z_volume"]) if s["z_volume"] is not None else "-"
    mark = "  <-- onset" if s["day_index"] == tgt["start_day"] else ""
    print("   {:>5}{:>9,}{:>7,}{:>9}{:>11}   {}{}".format(
        s["day_index"], s["scans"], s["locations_covered"], z,
        s["content_hash"][:8], ",".join(s["flags"]) or "-", mark))
print("\n   Scan volume never moves. The volume z-score never breaches. Every count-based")
print("   check on that device stays green for as long as the corruption lasts. The only")
print("   thing that changes is that the content fingerprint stops changing.")

# ---- 5. customer-facing severity -------------------------------------------
print("\n\n5. SEVERITY IN THE CUSTOMER'S UNITS, NOT THE FLEET'S\n")
open_inc = [i for i in detect.to_incidents(sig) if i["close_day"] is None]
fac_by_id = {f["facility_id"]: f for f in fac}
dev_by_fac = defaultdict(list)
for d in devs:
    dev_by_fac[d["facility_id"]].append(d)
impact = defaultdict(lambda: {"devices": 0, "flags": set(), "oldest": 10**9})
for i in open_inc:
    e = impact[i["facility_id"]]
    e["devices"] += 1
    e["flags"] |= i["flags"]
    e["oldest"] = min(e["oldest"], i["open_day"])
ranked = []
for fid, e in impact.items():
    total_dev = len(dev_by_fac[fid])
    ranked.append({"facility_id": fid, "customer": fac_by_id[fid]["customer"],
                   "share": e["devices"] / total_dev, "devices": e["devices"],
                   "total_devices": total_dev, "days_open": days - e["oldest"],
                   "locations_at_risk": int(fac_by_id[fid]["n_locations"] * e["devices"] / total_dev),
                   "flags": sorted(e["flags"])})
ranked.sort(key=lambda r: -r["locations_at_risk"] * r["days_open"])
print("   {:<11}{:<11}{:>11}{:>9}{:>12}   {}".format(
    "facility", "customer", "rack locs", "days", "fleet share", "cause"))
print("   " + "-" * 79)
for r in ranked[:8]:
    print("   {:<11}{:<11}{:>11,}{:>9}{:>12}   {}".format(
        r["facility_id"], r["customer"], r["locations_at_risk"], r["days_open"],
        "{}/{}".format(r["devices"], r["total_devices"]), ",".join(r["flags"])))
top = ranked[0]
print("\n   '{}-D2 is degraded' is not an incident anyone can act on. '{} has".format(
    top["facility_id"], top["customer"]))
print("   {:,} rack locations unscanned for {} days' is, because it is the sentence the".format(
    top["locations_at_risk"], top["days_open"]))
print("   customer is going to say first, and it is the one that decides whether this")
print("   gets fixed today or next sprint. Same data, ranked by whose renewal it touches.")

print("\n\n6. IS THIS TUNED TO ITS OWN TEST SET\n")
print("   {:>10}{:>12}{:>16}{:>16}{:>14}".format(
    "vol z", "caught", "bad d-days", "incidents/day", "false/day"))
print("   " + "-" * 68)
sens = []
for zt in (-2.5, -3.0, -3.5, -4.0, -5.0):
    r = detect.score(detect.detect(rows, z_thresh=zt), truth, days=days)
    sens.append({"z": zt, **{k: r[k] for k in
                 ("caught", "bad_device_days", "incidents_per_day", "false_per_day")}})
    print("   {:>10.1f}{:>12}{:>16,}{:>16.2f}{:>14.2f}".format(
        zt, "{}/{}".format(r["caught"], r["total"]), r["bad_device_days"],
        r["incidents_per_day"], r["false_per_day"]))
print("\n   Detection does not move across the range, and that is a finding rather than a")
print("   reassurance: the volume detector is the redundant one. Everything it catches,")
print("   the coverage and zone detectors catch too. The three silent modes are carried")
print("   entirely by content fingerprinting, clock skew and zone coverage, none of which")
print("   has a threshold to tune in the first place.")
print("\n   Worth saying plainly, because the tempting version of this write-up is the one")
print("   where all four detectors look equally important.")

# --- run the whole thing again on a different fleet -------------------------
fac2, devs2, rows2, truth2 = fleet.build(seed=9182)
b2 = detect.score(detect.detect_naive(rows2), truth2, days=days)
p2 = detect.score(detect.detect(rows2), truth2, days=days)
print("\n   Second fleet, different seed, {} devices, {} injected failures, nothing retuned:".format(
    len(devs2), len(truth2)))
print("   baseline {}/{} and {:,} bad device-days, proposed {}/{} and {:,}.".format(
    b2["caught"], b2["total"], b2["bad_device_days"],
    p2["caught"], p2["total"], p2["bad_device_days"]))

json.dump({"sensitivity": sens, "second_fleet": {"baseline": b2, "proposed": p2},
           "baseline": base, "proposed": prop, "facility_impact": ranked,
           "devices": len(devs), "facilities": len(fac), "days": days},
          open("results.json", "w"), indent=2, default=str)
print("\n   -> results.json\n")
line()

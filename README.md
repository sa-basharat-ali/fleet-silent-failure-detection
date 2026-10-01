# Silent-failure detection for a distributed capture fleet

```
python3 run.py      # stdlib only, no install, ~17 seconds
```

110 facilities, 314 devices, 28,260 device-days, 43 failures injected at known times.
Generated data, deterministic seed, no customer data. The failure taxonomy and the
detector design are the point; the numbers are illustrative.

---

## The problem

An uptime check tells you a device stopped. That is the cheap failure. The expensive
ones are the failures where the device says it is fine:

| mode | what happens | caught by a row count? |
|---|---|---|
| `hard_offline` | device stops producing records | yes |
| `partial_degrade` | volume falls to a third. Lens haze, a battery that no longer holds a full flight, a route that quietly got shorter | yes, once the check knows about weekends |
| `stale_repeat` | volume is perfectly normal and the content is yesterday's. Edge store corruption. The device is healthy, the data is fiction | **no** |
| `clock_drift` | clock skews, records land in the wrong day partition. Two days look wrong, one device is at fault, neither is down | **no** |
| `coverage_gap` | device flies its route, volume is normal, a block of rack locations has silently dropped out of it | **no** |

The first is an alert. The other four are a customer telling you their numbers are wrong
and nobody being able to say why.

## Results

Against a week-over-week volume baseline. Not a strawman: it compares each day to the
same weekday last week, so seasonality is handled, which is the part everyone gets right
eventually.

| mode | baseline | proposed | median latency | bad device-days, baseline -> proposed |
|---|---|---|---|---|
| hard_offline | 9/9 | 9/9 | 1d | 0 -> 6 |
| partial_degrade | 9/9 | 9/9 | 1d | 1 -> 7 |
| stale_repeat | 0/9 | 9/9 | 2d | 376 -> 17 |
| clock_drift | 0/8 | 8/8 | 1d | 391 -> 6 |
| coverage_gap | 0/8 | 8/8 | 2d | 329 -> 14 |
| **total** | **18/43** | **43/43** | | **1,097 -> 58** |

At 1.12 incidents opened per day and 0.64 false pages per day across 314 devices.

**Bad device-days** is the number that matters. It is device-days of corrupted or missing
data shipped into a customer's inventory numbers before anyone noticed, and it is what
their trust in the product is actually made of. 1,097 to 58, down 95%.

Re-run on a second fleet with a different seed and nothing retuned: baseline 19/42 and
846 bad device-days, proposed 42/42 and 54.

## The four detectors

- **volume**: robust z against the same weekday's own history. Median and MAD, not mean
  and standard deviation, because a device that has been broken for a week poisons its
  own mean and stops alerting on itself.
- **stale**: repeated content fingerprint inside a rolling window. This is the one that
  catches a device reporting a healthy volume of fabricated data, which no count-based
  check can do at any threshold.
- **clock**: ingest-time to event-time skew outside tolerance.
- **zone**: a zone that was reliably covered and has now been dark two days running. A
  route regression barely moves the scan count and does not move it at all once the
  device redistributes its passes over what is left. What it moves is the *set* of zones
  touched, so watch the set.

## Design constraints that come from having run one of these

**No per-device tuning.** 314 devices today is 3,000 after two more Series B customers.
Anything needing a human to set a threshold per device is already dead.

**Alert on incidents, not on states.** A device that fails on day 40 and is still failing
on day 90 is one problem and fifty pages. Fifty pages is how a team learns to mute a
channel. Incidents open on the first alerting day and close after three clean ones, and
incidents-per-day is what the alert budget is set against because it is what a human
actually experiences.

**Never baseline against your own bad days.** History updates only on days that did not
flag. Without this a slow degradation walks its own baseline down and goes quiet.

**Severity in the customer's units.** `FAC065-D2 is degraded` is not an incident anyone
can act on. `CUST10 has 2,560 rack locations unscanned for 43 days` is, because it is the
sentence the customer is going to say first and it is the one that decides whether this
gets fixed today or next sprint. Same data, ranked by whose renewal it touches.

## Two things I got wrong while building this, both in the run output

**The volume detector was dead code for the first working version.** `MIN_HISTORY` was
set to 14 against a history bucketed by weekday, which accrues one observation per bucket
per week and tops out at 6. The condition could never be satisfied. Everything was being
caught by the other three detectors and the summary metrics looked fine, which is exactly
why it survived. A threshold sized in the wrong units silently disables a detector and
nothing in the output says so.

**Sweeping the volume threshold does nothing.** Section 6 of the run shows detection flat
at 43/43 from z = -2.5 to -5.0. That is not robustness, it is redundancy: the volume
detector catches nothing the coverage and zone detectors miss. The three silent modes are
carried entirely by content fingerprinting, clock skew and zone coverage, none of which
has a threshold to tune. The tempting version of this write-up is the one where all four
detectors look equally important.

## Files

| | |
|---|---|
| `fleet.py` | the simulated fleet and the injected failures, with ground truth |
| `detect.py` | four detectors, incident grouping, scoring |
| `run.py` | the report |
| `results.json` | everything above, machine-readable |

## Where this comes from

Through my own consulting practice I was the CEO's data person at a smart-retail vision
startup running YOLO on Jetson hardware against existing CCTV, across a 150-device fleet:
edge SQLite, Postgres, Airbyte, Snowflake, dbt.

The reason this project is about silent failures specifically is that I found one. An 80%
upstream data loss, 37,000 rows landing against 177,000 expected, root-caused to edge
store corruption plus 31 branches that had been silently dead while reporting healthy.
Then I built the ETL observability that would have caught it, and the first production
run caught two more real issues on day one.

The lesson was not that monitoring is good. It was that the monitoring everyone builds
first watches the wrong thing, because the failures that cost you a customer are the ones
where every dashboard stays green.

Syed Ahmed Basharat Ali. sabasharat.ali@gmail.com | basharat.net

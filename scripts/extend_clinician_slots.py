"""Extend one clinician's availability in a published SMART Scheduling sample.

Regenerating the whole sample over a longer window would multiply its size
(every clinician and site) and reshuffle every slot's busy/free draw. This
script instead appends Slots for a single clinician, picked by NPI, from the
day after their last published Slot through ``--until``, built with the same
generator code (slot ids, time zone offsets, booking deep links, narrative)
and the same day shape (weekdays, 30-minute slots, 09:00-16:00 local).
Busy slots carry no Appointment, as for any publisher whose bookings live
elsewhere. The clinician's Schedule.planningHorizon.end moves to match.

    python scripts/extend_clinician_slots.py \\
        samples/cms-connectathon-2026/scheduling --npi 1998760015 --until 2027-12-31

Idempotent: Slots already present (same id) are not added twice.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from parker_atlas.fhir.slot import build_slot_resource, slot_id
from parker_atlas.modules.runtime import Coding
from parker_atlas.scheduling.links import CLINIC_SITES, SchedulingConfig, _div, _slot_starts


def _read(path: Path) -> list[str]:
    return [line for line in path.read_text().splitlines() if line.strip()]


def _dump(resource: dict) -> str:
    # Match the sample's serialization: default separators, ASCII escapes.
    return json.dumps(resource)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sample_dir", type=Path)
    ap.add_argument("--npi", required=True)
    ap.add_argument("--until", required=True, type=date.fromisoformat, help="last day to publish (inclusive)")
    ap.add_argument("--booked-fraction", type=float, default=SchedulingConfig().booked_fraction)
    ap.add_argument("--seed", type=int, default=20261201)
    args = ap.parse_args()
    d: Path = args.sample_dir

    pracs = [json.loads(l) for l in _read(d / "Practitioner.ndjson")]
    prac = next(p for p in pracs if any(i.get("value") == args.npi for i in p.get("identifier", [])))
    n = prac["name"][0]
    who = " ".join([*n.get("given", []), n.get("family", "")]) + "".join(f", {x}" for x in n.get("suffix", []))
    role = next(
        r for r in (json.loads(l) for l in _read(d / "PractitionerRole.ndjson"))
        if r["practitioner"]["reference"] == f"Practitioner/{prac['id']}"
    )
    role_ref = f"PractitionerRole/{role['id']}"
    loc_id = role["location"][0]["reference"].split("/", 1)[1]
    loc = next(l for l in (json.loads(x) for x in _read(d / "Location.ndjson")) if l["id"] == loc_id)
    site = next(s for s in CLINIC_SITES if s.city == loc["address"]["city"] and s.state == loc["address"]["state"])

    sched_lines = _read(d / "Schedule.ndjson")
    schedules = [json.loads(l) for l in sched_lines]
    si = next(i for i, s in enumerate(schedules) if {"reference": role_ref} in s["actor"])
    sched = schedules[si]
    sched_id = sched["id"]
    svc_coding = sched["serviceType"][0]["coding"][0]
    label = f"{sched['serviceType'][0]['text']} with {who} at {loc['name']}"

    slot_lines = _read(d / "Slot.ndjson")
    existing = {json.loads(l)["id"]: l for l in slot_lines}
    mine = [json.loads(l) for l in slot_lines if f'"Schedule/{sched_id}"' in l]
    sample = mine[0]
    deep = next(e["valueUrl"] for e in sample["extension"] if e["url"].endswith("booking-deep-link"))
    base_url = deep.split(f"/{loc_id}/", 1)[0]
    svc_key = deep.split(f"/{loc_id}/", 1)[1].split("?", 1)[0]
    phone = next(e["valueString"] for e in sample["extension"] if e["url"].endswith("booking-phone"))
    last_day = max(date.fromisoformat(s["start"][:10]) for s in mine)

    coding = Coding(system=svc_coding["system"], code=svc_coding["code"], display=svc_coding["display"])

    cfg = SchedulingConfig()
    rng = random.Random(args.seed)
    added: list[str] = []
    day = last_day + timedelta(days=1)
    while day <= args.until:
        if day.weekday() < 5:
            for start_dt in _slot_starts(day, cfg, start_hour=cfg.clinician_day_start_hour, end_hour=cfg.clinician_day_end_hour, minutes=cfg.clinician_slot_minutes):
                end_dt = start_dt + timedelta(minutes=cfg.clinician_slot_minutes)
                start_s = start_dt.isoformat() + site.offset_on(start_dt)
                end_s = end_dt.isoformat() + site.offset_on(end_dt)
                status = "busy" if rng.random() < args.booked_fraction else "free"
                sid = slot_id(schedule_id=sched_id, start=start_s)
                if sid in existing:
                    continue
                slot = build_slot_resource(
                    schedule_id=sched_id,
                    service_type=coding,
                    start=start_s,
                    end=end_s,
                    status=status,
                    booking_deep_link=f"{base_url}/{loc_id}/{svc_key}?slot={sid}",
                    booking_phone=phone,
                    capacity=1,
                )
                slot["text"] = _div(f"{status.capitalize()}: {start_s} to {end_s[11:]}, {label}")
                added.append(_dump(slot))
                existing[sid] = added[-1]
        day += timedelta(days=1)

    if added:
        (d / "Slot.ndjson").write_text("\n".join(slot_lines + added) + "\n")
        end = datetime.combine(args.until + timedelta(days=1), datetime.min.time()).strftime("%Y-%m-%dT%H:%M:%SZ")
        if sched.get("planningHorizon", {}).get("end", "") < end:
            sched_lines[si] = sched_lines[si].replace(
                f'"end": "{sched["planningHorizon"]["end"]}"', f'"end": "{end}"', 1
            )
            (d / "Schedule.ndjson").write_text("\n".join(sched_lines) + "\n")
    print(f"{who}: {len(mine)} existing slots through {last_day}; added {len(added)} through {args.until}")


if __name__ == "__main__":
    main()

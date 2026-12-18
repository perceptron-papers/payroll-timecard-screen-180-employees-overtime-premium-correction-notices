"""Payroll timecard exception screen, run inside a Floo sandbox.

Phase 1 seeds 180 simulated employees with two weeks of punches as files,
recomputes paid hours and gross pay (weekly overtime at 1.5x after 40),
flags exceptions, and writes an approval queue. Phase 2, after an approval
file is copied in, writes one correction notice per flagged employee and
scores itself against the planted truth. Simulated data only, zero model calls.
"""
import hashlib, json, os, random, sys, time

PLANTED = {"overtime_premium_missing": 12, "hours_under_recorded": 10,
           "missing_out_punch": 6, "overlapping_shifts": 5, "long_shift_review": 8}

def gross(rate, weekly_hours):
    return round(sum(rate * min(h, 40) + 1.5 * rate * max(0.0, h - 40)
                     for h in weekly_hours), 2)

def seed():
    rng = random.Random(20261218)
    os.makedirs("/work/timecards", exist_ok=True)
    kinds = []
    for kind, n in PLANTED.items():
        kinds += [kind] * n
    rng.shuffle(kinds)
    planted = {}
    for i in range(180):
        kind = kinds[i] if i < len(kinds) else None
        rate = round(rng.uniform(17, 38), 2)
        shifts = []
        for week in range(2):
            days = 5 if kind == "overtime_premium_missing" or rng.random() < 0.7 else 4
            for d in range(days):
                hours = 9.5 if kind == "overtime_premium_missing" else rng.choice([7.5, 8, 8, 8.5])
                start = 8 * 60
                shifts.append({"week": week, "day": d, "in_min": start,
                               "out_min": int(start + hours * 60), "hours": hours})
        if kind == "long_shift_review":
            shifts[0].update({"out_min": 8 * 60 + int(13.5 * 60), "hours": 13.5})
        if kind == "overlapping_shifts":
            s = dict(shifts[1]); s["in_min"] += 120; s["out_min"] += 120
            shifts.append(s)
        if kind == "missing_out_punch":
            shifts[2]["out_min"] = None
        worked = [round(sum(s["hours"] for s in shifts
                             if s["week"] == w and s["out_min"] is not None), 2)
                  for w in range(2)]
        paid_hours = round(sum(worked), 2)
        paid_gross = gross(rate, worked)
        if kind == "overtime_premium_missing":
            paid_gross = round(rate * sum(worked), 2)  # straight time, no premium
        if kind == "hours_under_recorded":
            cut = rng.choice([0.5, 1.0, 1.5, 2.0])
            paid_hours = round(paid_hours - cut, 2)
            paid_gross = gross(rate, [worked[0] - cut, worked[1]])
        emp = {"employee": f"EMP-{1000+i}", "rate": rate, "shifts": shifts,
               "paid_hours": paid_hours, "paid_gross": paid_gross}
        if kind:
            planted[emp["employee"]] = kind
        json.dump(emp, open(f"/work/timecards/{emp['employee']}.json", "w"), indent=1)
    json.dump(planted, open("/work/planted.json", "w"), indent=1)

def screen_one(emp):
    reasons = []
    by_day = {}
    for s in emp["shifts"]:
        if s["out_min"] is None:
            reasons.append("missing_out_punch"); continue
        if s["hours"] > 12:
            reasons.append("long_shift_review")
        by_day.setdefault((s["week"], s["day"]), []).append(s)
    for day_shifts in by_day.values():
        day_shifts.sort(key=lambda s: s["in_min"])
        for a, b in zip(day_shifts, day_shifts[1:]):
            if b["in_min"] < a["out_min"]:
                reasons.append("overlapping_shifts")
    worked = [round(sum(s["hours"] for s in emp["shifts"]
                         if s["week"] == w and s["out_min"] is not None), 2)
              for w in range(2)]
    expected_hours = round(sum(worked), 2)
    expected_gross = gross(emp["rate"], worked)
    if emp["paid_hours"] < expected_hours - 0.01:
        reasons.append("hours_under_recorded")
    elif emp["paid_gross"] < expected_gross - 0.01:
        reasons.append("overtime_premium_missing")
    return sorted(set(reasons)), worked, expected_hours, expected_gross

def phase1():
    t0 = time.perf_counter(); seed()
    flagged = {}
    for fname in sorted(os.listdir("/work/timecards")):
        emp = json.load(open(f"/work/timecards/{fname}"))
        reasons, worked, exp_h, exp_g = screen_one(emp)
        if reasons:
            flagged[emp["employee"]] = {"reasons": reasons, "weekly_worked": worked,
                "paid_hours": emp["paid_hours"], "expected_hours": exp_h,
                "paid_gross": emp["paid_gross"], "expected_gross": exp_g,
                "shortfall": round(max(0.0, exp_g - emp["paid_gross"]), 2)}
    by_reason = {}
    for v in flagged.values():
        for r in v["reasons"]:
            by_reason[r] = by_reason.get(r, 0) + 1
    queue = {"screened": 180, "flagged": flagged, "flagged_count": len(flagged),
             "shortfall_total": round(sum(v["shortfall"] for v in flagged.values()), 2),
             "by_reason": by_reason, "screen_seconds": round(time.perf_counter() - t0, 4)}
    json.dump(queue, open("/work/approval_queue.json", "w"), indent=1)
    print(json.dumps({k: queue[k] for k in
          ("screened", "flagged_count", "shortfall_total", "by_reason", "screen_seconds")}))

def phase2():
    queue = json.load(open("/work/approval_queue.json"))
    approval = json.load(open("/work/approvals.json"))
    assert approval["decision"] == "issue_corrections", approval
    os.makedirs("/work/corrections", exist_ok=True)
    manifest = {}
    for emp_id, v in sorted(queue["flagged"].items()):
        notice = (f"Correction {emp_id}: {', '.join(v['reasons'])}. "
                  f"Paid {v['paid_hours']}h / ${v['paid_gross']:.2f}, "
                  f"expected {v['expected_hours']}h / ${v['expected_gross']:.2f}, "
                  f"shortfall ${v['shortfall']:.2f}.\n")
        open(f"/work/corrections/{emp_id}.txt", "w").write(notice)
        manifest[emp_id] = hashlib.sha256(notice.encode()).hexdigest()[:16]
    planted = json.load(open("/work/planted.json"))
    flagged, truth = set(queue["flagged"]), set(planted)
    score = {"correction_notices": len(manifest), "true_positives": len(flagged & truth),
             "false_positives": len(flagged - truth), "false_negatives": len(truth - flagged),
             "reason_match": sum(1 for i in flagged & truth
                                 if planted[i] in queue["flagged"][i]["reasons"]),
             "shortfall_total": queue["shortfall_total"], "manifest": manifest}
    json.dump(score, open("/work/score.json", "w"), indent=1)
    print(json.dumps({k: score[k] for k in score if k != "manifest"}))

if __name__ == "__main__":
    {"phase1": phase1, "phase2": phase2}[sys.argv[1]]()

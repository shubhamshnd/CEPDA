"""Panel summary for a location that pushes JSON (docs/port_feed) instead of
having mirrored views. Pure functions: app.py loads the stored feed, berth
layout and targets and passes them in.

Targets come only from the /data targets form, never from the feed: until one
is entered the panel shows actuals with "target not available".

The feed is not validated on the way in, so every field here is optional:
a missing or malformed section is skipped, never an error.
"""
import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta

# Feed cargo_group -> label shown in the cargo mix (panel.js colours these).
CARGO_LABELS = {
    "IRON_ORE": "Iron ore", "COAL": "Coal", "LIMESTONE_DOLOMITE": "Limestone & dolomite",
    "FERTILISER": "Fertiliser", "FERTILIZER": "Fertiliser", "STEEL": "Steel",
    "CEMENT_CLINKER": "Cement & clinker", "OTHER_BULK": "Other bulk", "CONTAINER": "Containers",
    "LIQUID": "Liquid", "AGRI": "Agri", "MINERALS": "Minerals",
}
TIER = {"A/S": 0, "D/B": 1, "T/B": 2}


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _d(v):
    return v if isinstance(v, dict) else {}


def _l(v):
    return v if isinstance(v, list) else []


def _by_type(period):
    out = defaultdict(float)
    for row in _l(period.get("by_cargo")):
        q = _num(_d(row).get("quantity_mt"))
        if q:
            g = str(row.get("cargo_group") or "OTHER").upper()
            out[CARGO_LABELS.get(g, "Others")] += q
    return {k: round(v, 2) for k, v in sorted(out.items(), key=lambda kv: -kv[1])}


def op_date(feed):
    """The port's operational day the feed describes (its clock, its day start)."""
    try:
        at = datetime.fromisoformat(feed["generated_at"])
        h, m = (int(x) for x in str(_d(feed.get("port")).get("op_day_start") or "00:00").split(":"))
        return (at - timedelta(hours=h, minutes=m)).date()
    except (KeyError, TypeError, ValueError):
        return date.today()


def _pace(total, target, today_total, day_no, days_total):
    """Progress fields panel.js's progressBlock/paceRow read. Today counts as a day
    still to work, so achieved-so-far excludes it (same rule as the DB ports)."""
    done_before = (total or 0) - (today_total or 0)
    days_left = days_total - day_no + 1
    return {
        "total": total or 0, "target": target, "days_left": days_left,
        "share": (day_no - 1) / days_total,
        "avg_per_day": round(done_before / (day_no - 1), 2) if day_no > 1 else None,
        "needed_per_day": round(max(target - done_before, 0) / days_left, 2) if target else None,
    }


def fy_label(d):
    """Financial year (April to March) holding date d, e.g. "2026-27"."""
    y = d.year if d.month >= 4 else d.year - 1
    return f"{y}-{str(y + 1)[2:]}"


def month_target(targets, d):
    return _num(_d(_d(_d(targets).get(fy_label(d))).get("months")).get(str(d.month)))


def year_target(targets, d):
    """The year figure if entered, else the 12 months added up once all are in."""
    fy = _d(_d(targets).get(fy_label(d)))
    if _num(fy.get("year")) is not None:
        return _num(fy.get("year"))
    months = [_num(_d(fy.get("months")).get(str(m))) for m in range(1, 13)]
    return sum(months) if None not in months else None


def throughput(feed, today, targets=None):
    t = _d(feed.get("throughput"))
    td, yd, mo, pm, fy = (_d(t.get(k)) for k in ("today", "yesterday", "month", "previous_month", "financial_year"))
    if not (td or mo or fy):
        return None
    today_total = _num(td.get("total_mt"))
    dim = calendar.monthrange(today.year, today.month)[1]
    fy_start = date(today.year if today.month >= 4 else today.year - 1, 4, 1)
    fy_days = (date(fy_start.year + 1, 4, 1) - fy_start).days
    month = _pace(_num(mo.get("total_mt")), month_target(targets, today), today_total, today.day, dim)
    year = _pace(_num(fy.get("total_mt")), year_target(targets, today), today_total, (today - fy_start).days + 1, fy_days)
    prev_month_end = today.replace(day=1) - timedelta(days=1)
    return {
        "today": {"total": today_total or 0, "import": _num(td.get("import_mt")), "export": _num(td.get("export_mt")),
                  "sailed": td.get("vessels_sailed"), "by_type": _by_type(td)},
        "yesterday": {"total": _num(yd.get("total_mt"))},
        "month": {**month, "label": mo.get("label") or today.strftime("%B %Y"), "by_type": _by_type(mo)},
        "fy": {**year, "label": fy.get("label") or f"FY {fy_start.year}-{str(fy_start.year + 1)[2:]}", "by_type": _by_type(fy)},
        "prev_month": {"label": pm.get("label") or "", "total": _num(pm.get("total_mt")) or 0, "target": month_target(targets, prev_month_end),
                       "basis": "final" if pm.get("finalised") else "provisional"} if pm else None,
    }


def _vessel(v, box, length_m):
    total, done = _num(v.get("quantity_total_mt")), _num(v.get("quantity_done_mt"))
    loa = _num(v.get("loa_m"))
    return {
        "name": v.get("name") or v.get("vessel_id") or "Vessel",
        "type": v.get("iportman_vessel_type") or v.get("vessel_type") or "",
        "status": str(v.get("status") or "").upper(),
        "status_text": v.get("status_text") or "",
        "operation": v.get("operation") or "",
        "position": v.get("bank_position") or "A/S",
        "tier": TIER.get(v.get("bank_position"), 0),
        "cargo": v.get("cargo") or "",
        "agent": v.get("agent") or "",
        "total": total, "done": done,
        "balance": round(total - done, 2) if total is not None and done is not None else None,
        "done_pct": round(done / total * 100) if total and done is not None else None,
        "rate": _num(v.get("rate_mt_per_hr")),
        "etc": v.get("expected_completion_at"),
        "loa": loa,
        # Drawn to scale on the berth photo when the layout knows the berth's real length.
        "len_px": round(loa * box["h"] / length_m, 1) if box and loa and length_m else None,
    }


def at_port(feed, layout):
    boxes = {str(b.get("berth_id")): b for b in _l(_d(layout).get("berths"))}
    out = []
    for b in _l(feed.get("berths")):
        b = _d(b)
        lb = boxes.get(str(b.get("berth_id")))
        box = {k: _num(lb.get(k)) for k in ("cx", "cy", "w", "h", "angle")} if lb else None
        if box and None in box.values():
            box = None
        length_m = _num(lb.get("length_m")) if lb else None
        out.append({"berth": b.get("berth_name") or b.get("berth_id") or "?", "status": b.get("status") or "",
                    "vessels": [_vessel(_d(v), box, length_m) for v in _l(b.get("vessels"))], "box": box})
    if not out:
        return None
    return {
        "berths": out,
        "occupied_berths": sum(1 for b in out if b["vessels"]),
        "balance": round(sum(v["balance"] or 0 for b in out for v in b["vessels"]), 2),
    }


def waiting(feed, limit=8):
    rows = [_d(v) for v in _l(feed.get("waiting"))]
    if not isinstance(feed.get("waiting"), list):
        return None
    # At anchorage first, longest waiting first; then expected by ETA.
    rows.sort(key=lambda v: (v.get("state") != "AT_ANCHORAGE", str(v.get("anchored_at") or v.get("eta") or "~")))
    return {
        "count": len(rows),
        "anchored": sum(1 for v in rows if v.get("state") == "AT_ANCHORAGE"),
        "qty": round(sum(_num(v.get("quantity_mt")) or 0 for v in rows), 2),
        "vessels": [{"name": v.get("name") or v.get("vessel_id") or "Vessel",
                     "state": "At Anchorage" if v.get("state") == "AT_ANCHORAGE" else "Expected",
                     "qty": _num(v.get("quantity_mt")), "cargo": v.get("cargo") or "",
                     "anchored": v.get("anchored_at"), "eta": v.get("eta"), "agent": v.get("agent") or ""}
                    for v in rows[:limit]],
    }


def delays(feed):
    if not isinstance(feed.get("delays"), list):
        return None
    mins, n = defaultdict(int), defaultdict(int)
    for d in _l(feed.get("delays")):
        d = _d(d)
        m = _num(d.get("minutes"))
        if m:
            label = d.get("reason") or "Unlabelled"
            mins[label] += int(m)
            n[label] += 1
    items = sorted(({"label": k, "minutes": v, "count": n[k]} for k, v in mins.items()), key=lambda i: -i["minutes"])
    return {"total_minutes": sum(i["minutes"] for i in items), "top": items[:5], "count": len(items)}


def feed_summary(loc, got, layout=None, targets=None):
    """got: the stored {"received_at", "feed"}; layout: the berth layout or None;
    targets: {"2026-27": {"year": MT, "months": {"4": MT, ...}}} or None."""
    feed = _d(got and got.get("feed"))
    today = op_date(feed)
    start = _d(feed.get("port")).get("op_day_start")
    return {
        "profile": "feed",
        "op_date": today.isoformat(),
        "op_day_start": start if isinstance(start, str) else None,
        "as_of": feed.get("generated_at") or got["received_at"],
        "last_synced": got["received_at"],
        "throughput": throughput(feed, today, targets),
        "at_port": at_port(feed, layout),
        "waiting": waiting(feed),
        "delays": delays(feed),
        "errors": [],
    }


def feed_pulse(feed):
    """Map label: today's tonnes, vessels working, vessels waiting."""
    feed = _d(feed)
    today = _num(_d(_d(feed.get("throughput")).get("today")).get("total_mt"))
    working = sum(1 for b in _l(feed.get("berths")) for v in _l(_d(b).get("vessels"))
                  if str(_d(v).get("status") or "").upper() == "WORKING")
    return {"ok": True, "today": today or 0, "working": working, "inbound": len(_l(feed.get("waiting")))}


if __name__ == "__main__":
    feed = {
        "generated_at": "2026-12-03T05:30:00+05:30", "port": {"op_day_start": "06:00"},   # before 06:00: still 2 Dec
        "throughput": {
            "today": {"total_mt": 100, "by_cargo": [{"cargo_group": "COAL", "quantity_mt": 60}, {"cargo_group": "IRON_ORE", "quantity_mt": 40}]},
            "month": {"total_mt": 1100, "target_mt": 3100},
            "previous_month": {"label": "November 2026", "total_mt": 5, "target_mt": 4, "finalised": False},
            "financial_year": {"total_mt": 9000, "target_mt": 36500},
        },
        "berths": [{"berth_id": "B1", "berth_name": "Berth 1", "vessels": [
            {"name": "MV A", "status": "WORKING", "loa_m": 200, "quantity_total_mt": 1000, "quantity_done_mt": 250},
            {"name": "MV B", "status": "IDLE", "bank_position": "D/B"}]},
            {"berth_id": "B2", "berth_name": "Berth 2", "vessels": []}],
        "waiting": [{"name": "W1", "state": "EXPECTED", "eta": "2026-12-05T00:00:00+05:30"},
                    {"name": "W2", "state": "AT_ANCHORAGE", "anchored_at": "2026-12-01T00:00:00+05:30", "quantity_mt": 500}],
        "delays": [{"reason": "Rain", "minutes": 30}, {"reason": "Crane", "minutes": 50}, {"reason": "Rain", "minutes": 25}],
    }
    layout = {"berths": [{"berth_id": "B1", "cx": 1, "cy": 2, "w": 10, "h": 300, "angle": 0, "length_m": 600}]}
    got = {"received_at": "2026-12-03T05:31:00+05:30", "feed": feed}
    # The feed's own target_mt is ignored: no form targets, no target.
    bare = feed_summary({}, got, layout)["throughput"]
    assert bare["month"]["target"] is None and bare["month"]["needed_per_day"] is None and bare["prev_month"]["target"] is None
    months = {str(m): 3100 for m in range(1, 13)}
    assert year_target({"2026-27": {"months": {"4": 1}}}, date(2026, 12, 2)) is None        # partial months: no year
    assert year_target({"2026-27": {"months": months}}, date(2026, 12, 2)) == 37200        # all 12 add up
    s = feed_summary({}, got, layout, {"2026-27": {"year": 36500, "months": {**months, "11": 4}}})
    assert s["op_date"] == "2026-12-02", s["op_date"]
    assert s["throughput"]["fy"]["target"] == 36500 and s["throughput"]["prev_month"]["target"] == 4
    m = s["throughput"]["month"]
    # 2 Dec: 1 day done before today (1100 - 100 = 1000), 30 days left incl. today.
    assert (m["days_left"], m["avg_per_day"], m["needed_per_day"]) == (30, 1000, 70), m
    assert list(s["throughput"]["today"]["by_type"]) == ["Coal", "Iron ore"]
    assert s["throughput"]["prev_month"]["basis"] == "provisional"
    a = s["at_port"]
    assert a["occupied_berths"] == 1 and a["balance"] == 750
    v = a["berths"][0]["vessels"]
    assert v[0]["len_px"] == 100 and v[0]["done_pct"] == 25 and v[1]["tier"] == 1
    assert a["berths"][1]["box"] is None
    assert [w["name"] for w in s["waiting"]["vessels"]] == ["W2", "W1"] and s["waiting"]["anchored"] == 1
    assert s["delays"]["top"][0] == {"label": "Rain", "minutes": 55, "count": 2}
    assert feed_pulse(feed) == {"ok": True, "today": 100, "working": 1, "inbound": 2}
    # Junk in, nothing out, no exceptions.
    j = feed_summary({}, {"received_at": "x", "feed": {"berths": "nope", "throughput": [1]}})
    assert j["throughput"] is None and j["at_port"] is None and j["waiting"] is None
    assert feed_pulse([1, 2]) == {"ok": True, "today": 0, "working": 0, "inbound": 0}
    print("ok")

"""Read-only period calculations. All recordsets belong to the requesting manager."""
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta

from odoo.exceptions import ValidationError
from odoo.fields import Domain


def period(filters, now, zone):
    today = now.replace(tzinfo=UTC).astimezone(zone).date()
    month = today.replace(day=1)
    tomorrow = today + timedelta(days=1)
    ranges = {
        "today": (today, tomorrow),
        "week": (today - timedelta(days=6), tomorrow),
        "month": (today - timedelta(days=29), tomorrow),
        "current": (month, (month + timedelta(days=32)).replace(day=1)),
        "previous": ((month - timedelta(days=1)).replace(day=1), month),
    }
    key = filters.get("period", "month")
    try:
        if key == "custom":
            first, last = (datetime.strptime(filters[k], "%Y-%m-%d").date() for k in ("start", "end"))
            if first > last:
                raise ValueError
            bounds = first, last + timedelta(days=1)
        else:
            bounds = ranges[key]
        return tuple(datetime.combine(d, datetime.min.time(), zone).astimezone(UTC).replace(tzinfo=None)
                     for d in bounds)
    except (TypeError, KeyError, ValueError, OverflowError):
        raise ValidationError("Choose a valid reporting period and inclusive end date.") from None


def ratio(value, total):
    return 100 * value / total if total else None


def occupancy(intervals):
    hours, overlap, cursor = 0, False, None
    for start, end in sorted(intervals):
        if cursor and start < cursor:
            overlap = True
            start = cursor
        if end > start:
            hours += (end - start).total_seconds() / 3600
            cursor = end
    return hours, overlap


def exposure(unit, events, start, end):
    if not unit.enrolled_at or unit.readiness == "retired":
        return None
    if unit.enrolled_at >= end or start >= end:
        return 0
    if events and events[0].kind == "enrolled" and events[0].reason == "fleet-history-v1":
        opened = unit.enrolled_at
        changes = events[1:]
        last = opened
    else:
        baseline = next((e for e in events if e.kind == "fleet_baseline"), None)
        if not baseline or start < baseline.at or baseline.current not in ("active", "archived"):
            return None
        last = baseline.at
        opened = last if baseline.current == "active" else None
        changes = [e for e in events if e.id > baseline.id]
    intervals = []
    for event in changes:
        if event.at < last:
            return None
        last = event.at
        if event.kind == "fleet_archive" and opened:
            intervals.append((opened, event.at))
            opened = None
        elif event.kind == "fleet_resume" and not opened:
            opened = event.at
        else:
            return None
    if bool(opened) != unit.active:
        return None
    if opened:
        intervals.append((opened, end))
    return sum(max(0, (min(b, end) - max(a, start)).total_seconds()) for a, b in intervals) / 3600


def fleet_totals(rows):
    actual = sum(r["actual"] for r in rows)
    eligible = None if any(r["eligible"] is None for r in rows) else sum(r["eligible"] for r in rows)
    return dict(actual=actual, eligible=eligible, utilization=ratio(actual, eligible),
                completed=sum(r["completed"] for r in rows),
                overlaps=sum(r["overlaps"] for r in rows),
                coverage="Incomplete" if eligible is None else "Verified" if eligible else "No elapsed time")


def turnaround_totals(rows):
    valid = [r for r in rows if r["target"] is not None]
    n = len(valid)
    on_time = sum(r["variance"] <= 0 for r in valid)

    def average(key):
        return sum(r[key] for r in valid) / n if n else None

    return dict(count=len(rows), valid=n, target=average("target"), actual=average("actual"),
                variance=average("variance"), within=on_time, beyond=n-on_time, rate=ratio(on_time, n))


class Performance:
    def __init__(self, scope):
        self.scope = scope
        self.start, self.end = period(scope.filters, scope.now, scope.zone)
        self.stop = min(self.end, scope.now)

    def local(self, value):
        return value.replace(tzinfo=UTC).astimezone(self.scope.zone)

    def cohort(self, name):
        return [(name, ">=", self.start), (name, "<", self.end), (name, "<=", self.scope.now)]

    def utilization(self, group=""):
        intervals, counts, history = defaultdict(list), Counter(), defaultdict(list)
        for line in self.scope.lines([("picked_at", "<", self.stop), "|", ("returned_at", "=", False),
                                      ("returned_at", ">=", self.start)], order="id",
                                     columns=["picked_at", "returned_at", "equipment_id"]):
            key = line.equipment_id.id
            intervals[key].append((max(line.picked_at, self.start), min(line.returned_at or self.stop, self.stop)))
            if line.returned_at and line.returned_at < self.end and line.returned_at <= self.scope.now:
                counts[key] += 1
        kinds = ["enrolled", "fleet_archive", "fleet_resume", "fleet_baseline"]
        for event in self.scope.search("event", [("kind", "in", kinds)], "id"):
            history[event.equipment_id.id].append(event)
        rows, groups = [], defaultdict(list)
        for unit in self.scope.units:
            actual, overlap = occupancy(intervals[unit.id])
            eligible = exposure(unit, history[unit.id], self.start, self.stop)
            if eligible is not None and actual > eligible + 1e-8:
                eligible = None
            row = dict(reference=unit.reference, serial=unit.lot_id.name, product=unit.product_id.display_name,
                       category=unit.category_id.display_name or "Uncategorized", warehouse=unit.warehouse_id.name,
                       company=unit.company_id.name, actual=actual, eligible=eligible,
                       utilization=ratio(actual, eligible), completed=counts[unit.id], overlaps=int(overlap),
                       coverage="Incomplete" if eligible is None else "Verified" if eligible else "No elapsed time")
            rows.append(row)
            if group:
                groups[unit[group + "_id"].id].append(row)
        total = fleet_totals(rows)
        if group:
            rows = [dict(dimension=items[0][group], **fleet_totals(items)) for items in groups.values()]
        return total, sorted(rows, key=lambda r: -r["actual"])

    def turnaround(self):
        rows, buckets = [], defaultdict(list)
        days = (self.local(self.end).date() - self.local(self.start).date()).days
        tasks = self.scope.search("turnaround", [("source", "=", "return"), ("state", "=", "done"),
                                                 *self.cohort("approved_at")], "approved_at, id")
        for task in tasks:
            actual = (task.approved_at - task.returned_at).total_seconds() / 60
            target = (task.policy or {}).get("minutes")
            if type(target) is not int or target < 0:
                target = None
            row = dict(task=task.name, reference=task.equipment_id.reference, ready=self.local(task.approved_at).isoformat(),
                       target=target, actual=actual, variance=actual-target if target is not None else None)
            rows.append(row)
            day = self.local(task.approved_at).date()
            bucket = day if days <= 31 else day - timedelta(days=day.weekday()) if days <= 120 else day.replace(day=1)
            buckets[bucket].append(row)
        summary = turnaround_totals(rows)
        summary["chart"] = [dict(bucket=str(day), **turnaround_totals(items)) for day, items in buckets.items()
                            if any(r["target"] is not None for r in items)]
        return summary, rows

    def return_totals(self):
        # Phase 03 stores positive delay from the immutable pickup commitment.
        lines = self.scope.env["gt.rental.booking.line"]
        domain = self.scope.line_domain([("picked_at", "!=", False), *self.cohort("returned_at")])
        count = lines.search_count(domain)
        late, minutes = lines._read_group(domain & Domain("late_minutes", ">", 0),
                                          aggregates=["__count", "late_minutes:sum"])[0]
        return self._return_metrics(count, late, minutes or 0)

    @staticmethod
    def _return_metrics(count, late, minutes):
        return dict(count=count, late=late, on_time=count-late, rate=ratio(late, count),
                    hours=minutes/60, average=minutes/late if late else None)

    def returns(self):
        rows = []
        for line in self.scope.lines([("picked_at", "!=", False), *self.cohort("returned_at")], "returned_at, id"):
            minutes = max(0, (line.returned_at - line.return_at).total_seconds()/60)
            rows.append(dict(booking=line.booking_id.name, reference=line.equipment_id.reference,
                             due=self.local(line.return_at).isoformat(), returned=self.local(line.returned_at).isoformat(),
                             late=minutes))
        late = sum(r["late"] > 0 for r in rows)
        minutes = sum(r["late"] for r in rows)
        return self._return_metrics(len(rows), late, minutes), rows

    def conflicts(self):
        domain = [("kind", "in", ["detected", "reopened", "resolved"]), ("conflict_id", "!=", False)]
        events = self.scope.search("event", domain + self.cohort("at"), "id")
        visible = self.scope.env["gt.rental.conflict"].search([("id", "in", events.conflict_id.ids)])
        ids = set(visible.ids)
        # Pair by immutable event order, including starts before this period.
        starts, rows, outcomes = {}, [], Counter()
        for event in self.scope.search("event", domain + [("conflict_id", "in", visible.ids),
                                                        ("at", "<", self.end), ("at", "<=", self.scope.now)], "id"):
            key = event.conflict_id.id
            if key not in ids:
                continue
            minutes = None
            if event.kind == "resolved":
                start = starts.pop(key, None)
                if start and start <= event.at:
                    minutes = (event.at-start).total_seconds()/60
            else:
                starts[key] = event.at
            if event.at < self.start:
                continue
            outcome = ""
            if event.kind == "resolved":
                outcome = (event.reason or "Unknown").split(" — ", 1)[0]
                outcomes[outcome] += 1
            rows.append(dict(conflict=event.conflict_id.name, reference=event.equipment_id.reference,
                             event=event.kind, at=self.local(event.at).isoformat(), outcome=outcome, minutes=minutes))
        times = [r["minutes"] for r in rows if r["minutes"] is not None]
        resolved = sum(outcomes.values())
        return dict(detected=len(rows)-resolved, resolved=resolved, timed=len(times),
                    average=sum(times)/len(times) if times else None, outcomes=dict(outcomes)), rows

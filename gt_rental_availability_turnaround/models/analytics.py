"""Manager-only, read-only rental analytics. No caller-provided model or domain."""
import csv
from collections import Counter
from datetime import UTC, timedelta
from io import StringIO
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain
from odoo.tools import format_datetime

from .performance import Performance, period
from .planning import authorize
from .risk import LEVELS, booking_scope

REPORTS = ("utilization", "turnaround", "returns", "conflicts")
DIMENSIONS = ("company", "warehouse", "category", "product")
LABELS = {
    "total": "Total equipment", "ready": "Physically ready now", "rent": "Currently on rent",
    "prep": "Under turnaround", "hold": "Equipment on hold", "overdue": "Overdue equipment",
    "affected": "Affected bookings", "critical": "Critical conflicts", "unresolved": "Unresolved conflicts",
    "late": "Overdue returns", "delayed": "Delayed preparation", "due": "Pickups due",
    "pickups": "Upcoming pickups", "out": "Outstanding returns", "verify": "Awaiting verification",
    "attention": "Failed or unassigned preparation",
}
HEADERS = {
    "eligible": "Eligible hours", "actual": "Rental hours", "utilization": "Gross use (%)",
    "completed": "Completed returns", "overlaps": "Units with overlap", "target": "Target (min)",
    "variance": "Variance (min)", "late": "Late (min)", "minutes": "Resolution (min)",
    "reference": "Equipment", "due": "Committed return", "ready": "Approved",
}


def safe_cell(value):
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
                                   or value.startswith(("\t", "\n", "\r"))):
        return "'" + value
    return "N/A" if value is None else value


class Scope:
    def __init__(self, env, filters):
        authorize(env, manager=True)
        self.env, self.now = env, fields.Datetime.now()
        self.zone = ZoneInfo(env.user.tz or "UTC")
        keys = {*DIMENSIONS, "equipment", "period", "start", "end"}
        if type(filters) is not dict or filters.keys() - keys:
            raise ValidationError(_("Invalid rental filters."))
        self.filters = dict(filters)
        self.filters.setdefault("company", env.company.id)
        self.filters.setdefault("period", "month")
        if self.filters["period"] != "custom":
            self.filters.pop("start", None)
            self.filters.pop("end", None)
        self.options = {}
        self.bounds = period(self.filters, self.now, self.zone)
        companies = self.select("company", env.companies)
        domain = [("company_id", "in", companies.ids)]
        warehouses = self.select("warehouse", env["stock.warehouse"].with_context(active_test=False).search(domain))
        units = env["gt.rental.equipment"].with_context(active_test=False).search(
            domain + [("warehouse_id", "in", warehouses.ids), ("enrolled", "=", True)], order="reference")
        categories = self.select("category", units.category_id)
        if filters.get("category"):
            units = units.filtered(lambda u: u.category_id in categories)
        products = self.select("product", units.product_id)
        self.units = self.select("equipment", units.filtered(lambda u: u.product_id in products)).with_env(env)

    def select(self, key, records):
        records.check_access("read")
        selected = self.filters.get(key, 0)
        if type(selected) is not int or (selected and selected not in records.ids):
            raise AccessError(_("Selection outside the active rental scope."))
        self.options[key] = [(r.id, r.reference if key == "equipment" else r.display_name) for r in records]
        return records.browse(selected) if selected else records

    def search(self, model, domain, order=None):
        if model == "turnaround" and not self.env.su:
            domain = Domain(domain) & (Domain("source", "=", "opening") | (
                booking_scope(self.env) & Domain("line_id", "any",
                                                  self.env["gt.rental.booking.line"]._access_domain("read"))))
        return self.env["gt.rental." + model].search(
            Domain("equipment_id", "in", self.units.ids) & Domain(domain), order=order)

    def line_domain(self, domain):
        return (Domain("equipment_id", "in", self.units.ids) & booking_scope(self.env)
                & Domain(domain) & Domain("booking_id.state", "!=", "cancelled"))

    def lines(self, domain, order=None, columns=None):
        return self.env["gt.rental.booking.line"].search_fetch(self.line_domain(domain), columns, order=order)

    def stamp(self, value):
        return format_datetime(self.env, value, tz=self.zone.key, dt_format="short") if value else "Unknown"

    def live(self):
        units = self.units.filtered(lambda u: u.active and u.readiness != "retired")
        stock = self.env["gt.rental.planning"]._positions(units, operational=True)
        issued = self.lines([("picked_at", "!=", False), ("returned_at", "=", False)], "return_at, id")
        late = issued.filtered(lambda l: l.return_at < self.now)
        tasks = self.search("turnaround", [("state", "!=", "done")], "estimate, id")
        conflicts = self.search("conflict", [("state", "!=", "resolved")], "severity, pickup_at, detected, id")
        critical = conflicts.filtered(lambda c: c.severity == "1")
        affected = conflicts.booking_id.filtered(lambda b: b.state == "confirmed")
        pending = self.lines([("booking_id.state", "=", "confirmed"), ("picked_at", "=", False),
                              ("pickup_at", "<=", self.now + timedelta(hours=24))], "pickup_at, id").booking_id
        self.risks, self.next_pickup = {}, {}
        for c in conflicts:
            self.risks.setdefault(c.booking_id.id, c)
            self.next_pickup[c.equipment_id.id] = min(c.pickup_at, self.next_pickup.get(c.equipment_id.id, c.pickup_at))
        busy = Counter(l.equipment_id.id for l in issued)
        issued_ids = set(issued.ids)
        jobs = {t.equipment_id.id: t for t in tasks}
        distribution = dict.fromkeys(["Ready", "On rent", "Turnaround", "On hold", "Unverified / exception"], 0)
        self.ready = set()
        held = set()
        for u in units:
            job = jobs.get(u.id)
            hold = u.readiness == "hold" or u.hold_reason or (job and job.state == "hold")
            if hold:
                held.add(u.id)
            state = "Unverified / exception"
            if stock[u.id] and not u.discrepancy:
                if busy[u.id]:
                    if (busy[u.id] == 1 and u.readiness == "rent" and u.allocation_id.id in issued_ids
                            and u.allocation_id.equipment_id == u
                            and not (job or u.task_id or hold)):
                        state = "On rent"
                elif job and u.task_id == job and u.allocation_id == job.line_id:
                    if hold and job.state == "hold" and u.readiness == "hold":
                        state = "On hold"
                    elif not hold and u.readiness == "turnaround" and job.outcome != "failed" and job.returned_at:
                        state = "Turnaround"
                elif not (job or u.allocation_id or u.task_id or hold) and u.readiness == "ready" and u.last_ready_at:
                    self.ready.add(u.id)
                    state = "Ready"
            distribution[state] += 1
        self.distribution = distribution
        self.monitor = dict(last=max((u.checked_at for u in units if u.checked_at), default=False),
                            pending=sum(bool(u.risk_dirty) for u in units),
                            stale=sum(not u.checked_at or u.checked_at < self.now - timedelta(minutes=15) for u in units))
        self.monitor["last"] = self.stamp(self.monitor["last"])
        return dict(total=units, ready=units.browse(sorted(self.ready)), rent=issued.equipment_id,
                    prep=tasks.equipment_id, hold=units.browse(sorted(held)), overdue=late.equipment_id,
                    affected=affected, critical=critical, unresolved=conflicts, late=late,
                    delayed=tasks.filtered(lambda t: t.estimate < self.now), out=issued,
                    due=pending.filtered(lambda b: b.pickup_at <= self.now),
                    pickups=pending.filtered(lambda b: b.pickup_at > self.now),
                    verify=tasks.filtered(lambda t: t.state == "verify"),
                    attention=tasks.filtered(lambda t: t.state == "hold" or not t.technician_id))

    def row(self, r):
        stamp = self.stamp
        if r._name == "gt.rental.booking":
            risk = self.risks.get(r.id)
            units = r.line_ids.equipment_id
            selected = units & self.units
            status = (dict(LEVELS)[risk.severity] + " · " + risk.primary_reason.replace("_", " ").lower()
                      if risk else "No recorded risk in scope")
            return [r.name, self.customers.get(r.partner_id.id), stamp(r.pickup_at) + " → " + stamp(r.return_at),
                    r.warehouse_id.name, f"{len(units)} required · {len(self.ready.intersection(selected.ids))}/{len(selected)} ready in scope",
                    status, r.user_id.name]
        u = r.equipment_id
        label = f"{u.reference} · {u.lot_id.name}"
        if r._name == "gt.rental.booking.line":
            today = period({"period": "today"}, self.now, self.zone)
            when = "Today" if today[0] <= r.return_at < today[1] else "Later"
            if r.return_at < self.now:
                when = f"{(self.now-r.return_at).total_seconds()/60:.1f} min overdue"
            eta = stamp(r.expected) if r.expected and r.expected > self.now else "Unknown"
            return [label, r.booking_id.name, self.customers.get(r.booking_id.partner_id.id), "On rent since " + stamp(r.picked_at),
                    when + " · " + stamp(r.return_at), "Revised ETA: " + eta]
        if r._name == "gt.rental.conflict":
            return [label, r.booking_id.name, dict(LEVELS)[r.severity], stamp(r.pickup_at),
                    "Ready: " + stamp(r.projected), r.impact, r.primary_reason.replace("_", " ").lower(),
                    r.owner_id.name or "Unassigned", "Acknowledged" if r.state == "ack" else "Open"]
        checks = r._current().filtered("mandatory")
        eta = r.revised or r.estimate
        state = dict(r._fields["state"]._description_selection(self.env))[r.state]
        return [label, state, "Returned " + stamp(r.returned_at) if r.returned_at else "Opening",
                f"{r.minutes} min target", ("Expired " if eta <= self.now else "Estimate ") + stamp(eta),
                f"{len(checks.filtered(lambda c: c.result == 'pass'))}/{len(checks)} mandatory",
                r.technician_id.name or "Unassigned", "Inspection " + r.outcome, (r.hold_reason or "")[:160],
                "Next affected pickup: " + stamp(self.next_pickup[u.id]) if u.id in self.next_pickup else ""]


class Analytics(models.AbstractModel):
    _name = "gt.rental.analytics"
    _description = "Rental operations and performance"

    def _exportable(self):
        return self.env.is_admin() or self.env.user.has_group("base.group_allow_export")

    def _report(self, scope, report, group):
        if report not in REPORTS or group not in ("", *DIMENSIONS) or (group and report != "utilization"):
            raise ValidationError(_("Invalid rental report."))
        metrics = Performance(scope)
        summary, rows = metrics.utilization(group) if report == "utilization" else getattr(metrics, report)()
        columns = [("Elapsed (min)" if k == "actual" and report == "turnaround"
                    else HEADERS.get(k, k.title())) for k in (rows[0] if rows else {})]
        return summary, columns, rows

    @api.model
    def dashboard(self, filters, report="", page=0, group=""):
        scope = Scope(self.env, filters)
        if type(page) is not int or not 0 <= page <= 1000000 or type(report) is not str:
            raise ValidationError(_("Invalid report request."))
        data = dict(filters=scope.filters, options=scope.options, snapshot=scope.stamp(scope.now),
                    today=scope.now.replace(tzinfo=UTC).astimezone(scope.zone).date().isoformat(),
                    zone=scope.zone.key, exportable=self._exportable())
        if report:
            summary, columns, rows = self._report(scope, report, group)
            return dict(data, summary=summary, columns=columns, count=len(rows),
                        rows=[list(r.values()) for r in rows[page*40:page*40+40]])
        sets = scope.live()
        bookings = (sets["due"][:4] | sets["pickups"][:4] |
                    sets["late"][:4].booking_id | sets["out"][:4].booking_id)
        partners = self.env["res.partner"].with_context(active_test=False).search(
            [("id", "in", bookings.partner_id.ids)])
        scope.customers = {p.id: p.name for p in partners}
        metrics = Performance(scope)
        return dict(data, distribution=scope.distribution, monitor=scope.monitor,
                    cards=[dict(key=k, label=LABELS[k], count=len(sets[k])) for k in list(LABELS)[:8]],
                    unresolved=len(sets["unresolved"]),
                    panels=[dict(key=k, label=LABELS[k], count=len(sets[k]),
                                 rows=[dict(id=r.id, values=scope.row(r)) for r in sets[k][:4]])
                            for k in ("late", "delayed", "critical", "due", "pickups", "out", "verify", "attention")],
                    performance=dict(utilization=metrics.utilization()[0], turnaround=metrics.turnaround()[0],
                                     returns=metrics.return_totals(), conflicts=metrics.conflicts()[0]))

    @api.model
    def drill(self, filters, key, row=0):
        scope = Scope(self.env, filters)
        if type(key) is not str or key not in LABELS or type(row) is not int:
            raise AccessError(_("Invalid rental action."))
        records = scope.live()[key]
        if row:
            if row not in records.ids:
                raise AccessError(_("Refresh the dashboard to check the current records."))
            record = records.browse(row)
            if key in ("out", "late"):
                record = record.booking_id
            record.check_access("read")
            return dict(type="ir.actions.act_window", name=LABELS[key], res_model=record._name,
                        views=[(False, "form")], res_id=record.id)
        records.check_access("read")
        return dict(type="ir.actions.act_window", name=LABELS[key], res_model=records._name,
                    views=[(False, "list"), (False, "form")], domain=[("id", "in", records.ids)],
                    context={"create": False})

    @api.model
    def export_csv(self, filters, report, group=""):
        scope = Scope(self.env, filters)
        if not self._exportable():
            raise AccessError(_("Export permission required."))
        summary, columns, rows = self._report(scope, report, group)
        output = StringIO()
        writer = csv.writer(output, quoting=csv.QUOTE_ALL)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([safe_cell(value) for value in row.values()])
        return output.getvalue()

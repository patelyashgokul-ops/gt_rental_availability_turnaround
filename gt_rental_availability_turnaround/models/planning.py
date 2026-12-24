from collections import defaultdict
from datetime import timedelta

from odoo import _, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL
from .equipment import Equipment

MODULE = "gt_rental_availability_turnaround."


def authorize(env, manager=False):
    if env.su or env.user.has_group(MODULE + "group_manager"):
        return
    if manager or env.user.has_group(MODULE + "group_technician") or not env.user.has_group(MODULE + "group_user"):
        raise AccessError(env._("Insufficient rental permissions."))


def serialize(records):
    """Force a write conflict even for an older repeatable-read snapshot."""
    if not records:
        return
    records.check_access("read")
    records.flush_recordset()
    table = SQL.identifier(records._table)
    records.env.cr.execute(SQL(
        "SELECT id FROM %s WHERE id IN %s ORDER BY id FOR UPDATE", table, tuple(records.ids)))
    records.env.cr.execute(SQL(
        "UPDATE %s SET reservation_revision = COALESCE(reservation_revision, 0) + 1 WHERE id IN %s",
        table, tuple(records.ids)))
    records.invalidate_recordset()


class Opening(models.Model):
    _inherit = "gt.rental.equipment"

    reservation_revision = fields.Integer(default=0, readonly=True, copy=False)
    enrolled_by = fields.Many2one("res.users", readonly=True, copy=False)
    enrolled_at = fields.Datetime(readonly=True, copy=False)

    def action_enroll(self):
        authorize(self.env, manager=True)
        self.check_access("write")
        serialize(self)
        units = self.filtered(lambda e: not e.enrolled)
        units._validate_identity()
        valid = self.env["gt.rental.planning"]._positions(units)
        if any(not e.active or e.readiness != "unverified" or e.hold_reason or not valid[e.id] for e in units):
            raise ValidationError(_("Verify one free company serial in its configured ready location."))
        if units:
            super(Equipment, units).write(dict(enrolled=True, enrolled_by=self.env.uid,
                                             enrolled_at=fields.Datetime.now()))
            for unit in units:
                unit._event("enrolled", False, "unverified", reason="fleet-history-v1")
                unit.message_post(body=_("Opening stock verified for %s. Inspection still required.", unit.reference))
        return True


class Planning(models.AbstractModel):
    _name = "gt.rental.planning"
    _description = "Rental planning"

    def _end(self, start, stop, minutes=0):
        if not start or not stop or stop <= start or minutes < 0:
            raise ValidationError(_("Return must follow pickup and preparation cannot be negative."))
        try:
            return stop + timedelta(minutes=minutes)
        except OverflowError:
            raise ValidationError(_("Preparation end exceeds the supported date range.")) from None

    def _positions(self, units, expected=None, operational=False):
        units.check_access("read")
        # Inspect all locations including archived ones. Return only a boolean per authorized unit.
        assets = units.sudo().with_context(active_test=False)
        configs = self.env["gt.rental.warehouse"].sudo().search([("warehouse_id", "in", assets.warehouse_id.ids)])
        ready = {}
        for config in configs:
            try:
                config._validate_locations()
            except ValidationError:
                continue
            if config.warehouse_id.active and config.company_id == config.warehouse_id.company_id:
                ready[config.warehouse_id.id] = config
        positions = defaultdict(list)
        for q in assets.env["stock.quant"].search([
                ("lot_id", "in", assets.lot_id.ids), "|", ("quantity", "!=", 0), ("reserved_quantity", "!=", 0)]):
            if q.location_id.usage in ("internal", "transit", "customer") or q.reserved_quantity or q.quantity > 0:
                positions[q.lot_id.id].append(q)
        result = {}
        for e in assets:
            rows = positions[e.lot_id.id]
            config = ready.get(e.warehouse_id.id)
            location = expected or (config and config.ready_id)
            if config and operational:
                if e.readiness == "rent":
                    location = config.custody_id
                elif e.allocation_id:
                    location = config.preparation_id
            result[e.id] = (bool(config) and len(rows) == 1 and rows[0].location_id == location
                            and not rows[0].package_id
                            and rows[0].quantity == 1 and not rows[0].reserved_quantity
                            and not rows[0].owner_id and rows[0].product_id == e.product_id
                            and e.company_id == e.lot_id.company_id == e.warehouse_id.company_id
                            and e.product_id.active and e.product_id.is_storable
                            and e.product_id.tracking == "serial" and e.lot_id.product_id == e.product_id
                            and (not e.product_id.company_id or e.product_id.company_id == e.company_id))
        return result

    def _policy(self, unit):
        rule, minutes = unit._resolve_policy()
        template = rule.template_id
        return dict(minutes=minutes, source="override" if unit.override_enabled else
                    "product" if rule.product_id else "company", rule=rule.id, description=rule.name,
                    instructions=rule.instructions, template=template.id, checklist=template.name,
                    items=[dict(sequence=i.sequence, label=i.name, mandatory=i.mandatory,
                                instructions=i.instructions, result_type=i.result_type)
                           for i in template.item_ids.sorted(lambda i: (i.sequence, i.id))],
                    valid=bool(rule and rule.active and (not template or template.active)))

    def _conflicts(self, units, start, end, now):
        # Hidden bookings still consume capacity. Never return customer or order data.
        rows = self.env["gt.rental.booking.line"].sudo().search([
            ("equipment_id", "in", units.ids), ("booking_id.state", "=", "confirmed"),
            "|", ("return_at", "<=", now), "&", ("blocked_start", "<", end), ("blocked_end", ">", start)
        ], order="blocked_start, id")
        grouped = defaultdict(list)
        for row in rows:
            grouped[row.equipment_id.id].append(row)
        return grouped

    def _operational(self, unit, now, physical):
        line, task = unit.allocation_id, unit.task_id
        estimate = task.revised or task.estimate or line.blocked_end
        if line and unit.readiness == "rent" and line.expected and line.expected > line.return_at:
            estimate = line.expected + timedelta(minutes=line.minutes)
        unknown = False
        if unit.discrepancy or not physical:
            unknown = "stock"
        elif unit.hold_reason or unit.readiness == "hold":
            unknown = "hold"
        elif unit.readiness == "rent" and (not line or line.return_at <= now):
            unknown = "overdue"
        elif task and (estimate <= now or task.attempt > 1):
            unknown = "inspection"
        elif unit.readiness == "turnaround" and not task:
            unknown = "missing_task"
        if unknown == "inspection" or (unknown == "overdue" and (not line.expected or line.expected <= now)):
            estimate = False
        return dict(equipment=unit.id, custody=unit.readiness, scheduled=line.return_at,
                    actual_return=line.returned_at or unit.last_return_at, estimate=estimate,
                    actual_ready=unit.last_ready_at, hold=unit.hold_reason, unknown=unknown,
                    allocation=line.id, task=task.id)

    def _evaluate(self, units, start, stop, exclude=()):
        self._end(start, stop)
        units.check_access("read")
        now = fields.Datetime.now()
        positions = self._positions(units, operational=True)
        policies = {e.id: self._policy(e) for e in units.sudo()}
        ends = {key: self._end(start, stop, p["minutes"]) for key, p in policies.items()}
        conflicts = self._conflicts(units, start, max(ends.values(), default=stop), now)
        results = {}
        for e in units:
            policy, end = policies[e.id], ends[e.id]
            info = self._operational(e, now, positions[e.id])
            rows = [r for r in conflicts[e.id] if r.id not in exclude]
            conflict = next((r for r in rows if r.blocked_start < end and start < r.blocked_end), None)
            if not e.active or e.readiness == "retired":
                code, reason = "EQUIPMENT_INACTIVE", _("Archived or retired.")
            elif e.hold_reason or e.readiness == "hold":
                code, reason = "EQUIPMENT_ON_HOLD", _("Equipment on hold.")
            elif not e.enrolled:
                code, reason = "EQUIPMENT_NOT_ENROLLED", _("Opening enrollment required.")
            elif not policy["valid"]:
                code, reason = "INVALID_CONFIGURATION", _("Configure an active policy and checklist.")
            elif (info["unknown"]
                  or any(r.return_at <= now for r in rows)):
                code, reason = "PHYSICAL_STATUS_UNKNOWN", _("Verify custody, stock and outstanding returns.")
            elif info["estimate"] and start < info["estimate"]:
                code, reason = "TURNAROUND_CONFLICT", _("Current custody or preparation overlaps the request.")
            elif conflict:
                if conflict.return_at <= start or stop <= conflict.blocked_start:
                    code, reason = "TURNAROUND_CONFLICT", _("Preparation overlaps another reservation.")
                else:
                    code, reason = "RESERVATION_CONFLICT", _("Rental overlaps another reservation.")
            elif e.readiness != "ready":
                code, reason = "CONDITIONAL", _("Readiness approval required before dispatch.")
            else:
                code, reason = "AVAILABLE", _("Available for planning.")
            visible = (conflict and conflict.booking_id.with_env(self.env).has_access("read")
                       and conflict.with_env(self.env).has_access("read"))
            results[e.id] = dict(operational=info, reference=e.reference, start=start, stop=stop, end=end, policy=policy,
                                 code=code, reason=reason, booking=conflict.booking_id.id if visible else False,
                                 conflict_start=conflict.blocked_start if visible else False,
                                 conflict_end=conflict.blocked_end if visible else False)
        return results

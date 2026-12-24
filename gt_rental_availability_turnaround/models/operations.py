from datetime import timedelta
from uuid import uuid4

from odoo import _, api, fields, models, Command
from odoo.exceptions import AccessError, ValidationError

from .booking import Allocation, Booking
from .equipment import Equipment
from .physical import inventory, transfer, verify
from .planning import MODULE, authorize, serialize

CONDITION = [("good", "Good"), ("damaged", "Damaged")]
EXTRA = {"allocation_id", "task_id", "last_ready_at", "last_pickup_at", "last_return_at",
         "held_at", "discrepancy", "risk_dirty", "monitor_flags", "checked_at"}


def clean(records):
    return records.with_context({"allowed_company_ids": records.env.companies.ids})


def explain(env, reason):
    if not isinstance(reason, str) or len(reason.strip()) < 5 or not any(c.isalpha() for c in reason):
        raise ValidationError(env._("Describe the reason in at least five characters."))


def window(model, name, domain):
    return dict(type="ir.actions.act_window", name=name, res_model=model, view_mode="list,form", domain=domain)


class Unit(models.Model):
    _inherit = "gt.rental.equipment"

    allocation_id = fields.Many2one("gt.rental.booking.line", copy=False, readonly=True)
    task_id = fields.Many2one("gt.rental.turnaround", copy=False, readonly=True)
    estimated_at = fields.Datetime(related="task_id.estimate")
    customer_id = fields.Many2one(compute="_custody", comodel_name="res.partner")
    last_ready_at = fields.Datetime(copy=False, readonly=True)
    last_pickup_at = fields.Datetime(copy=False, readonly=True)
    last_return_at = fields.Datetime(copy=False, readonly=True)
    held_at = fields.Datetime(copy=False, readonly=True)
    discrepancy = fields.Boolean(copy=False, readonly=True)
    consistent = fields.Boolean(compute="_consistent")
    event_ids = fields.One2many("gt.rental.event", "equipment_id", readonly=True)

    @api.depends("readiness", "allocation_id")
    def _custody(self):
        for unit in self:
            unit.customer_id = unit.readiness == "rent" and unit.allocation_id.booking_id.partner_id

    def _consistent(self):
        positions = self.env["gt.rental.planning"]._positions(self, operational=True)
        for unit in self:
            unit.consistent = positions[unit.id] and not unit.discrepancy

    @api.model_create_multi
    def create(self, vals_list):
        if any(EXTRA.intersection(v) for v in vals_list):
            raise AccessError(_("Operational history is protected."))
        return super(Unit, self.with_context({k: v for k, v in self.env.context.items()
                     if k.removeprefix("default_") not in EXTRA})).create(vals_list).with_env(self.env)

    def write(self, vals):
        if EXTRA.intersection(vals):
            raise AccessError(_("Use operational actions."))
        if "active" in vals:
            serialize(self)
            if not vals["active"] and any(e.allocation_id or e.task_id or e.discrepancy for e in self):
                raise ValidationError(_("Resolve active operations before archiving."))
            # Hidden commitments must protect the serial without revealing their customer.
            if not vals["active"] and self.env["gt.rental.booking.line"].sudo().search_count([
                    ("equipment_id", "in", self.ids), ("booking_id.state", "=", "confirmed")], limit=1):
                raise ValidationError(_("Resolve confirmed reservations before archiving equipment."))
            previous = {e.id: e.active for e in self if e.enrolled}
            result = super().write(vals)
            for unit in self:
                if unit.id in previous and previous[unit.id] != unit.active:
                    unit._event("fleet_resume" if unit.active else "fleet_archive",
                                unit.readiness, unit.readiness)
            return result
        return super().write(vals)

    def _set(self, **values):
        super(Equipment, clean(self).sudo()).write(values)

    def _event(self, kind, before, after, line=None, task=None, movement=None, reason=False, conflict=None):
        line = line or (task and task.line_id)
        clean(self.env["gt.rental.event"]).sudo().create(dict(
            company_id=self.company_id.id, equipment_id=self.id, booking_id=line.booking_id.id if line else False,
            line_id=line.id if line else False, task_id=task.id if task else False, kind=kind, actor_id=self.env.uid,
            at=fields.Datetime.now(), previous=before, current=after, reason=reason,
            movement_id=movement and movement.id, conflict_id=conflict and conflict.id))
        if kind in ("discrepancy", "reconciled") or (kind == "created" and not line):
            self._reassess()

    def _config(self):
        config = self.env["gt.rental.warehouse"].sudo().search([("warehouse_id", "=", self.warehouse_id.id)])
        if not config or config.company_id != self.company_id or not self.warehouse_id.active:
            raise ValidationError(_("Check rental warehouse configuration."))
        config._validate_locations()
        return config

    def _require_stock(self, location):
        if not self.env["gt.rental.planning"]._positions(self, expected=location)[self.id]:
            raise ValidationError(_("Check exact serial, ownership, package, location and reservations for %s.",
                                    self.reference))

    def action_opening(self):
        self.ensure_one()
        authorize(self.env, True)
        with self.env.cr.savepoint():
            serialize(self)
            if (not self.active or not self.enrolled or self.readiness != "unverified" or self.task_id
                    or self.allocation_id or self.hold_reason or self.discrepancy):
                raise ValidationError(_("Opening verification requires an enrolled, unverified unit."))
            self._require_stock(self._config().ready_id)
            task = self.env["gt.rental.turnaround"]._generate(self)
            return dict(window(task._name, _("Opening inspection"), []), view_mode="form", res_id=task.id)

    def action_reconcile(self):
        self.ensure_one()
        authorize(self.env, True)
        inventory(self.env)
        with self.env.cr.savepoint():
            serialize(self)
            if not self.enrolled:
                raise ValidationError(_("Enroll equipment first."))
            if not self.env["gt.rental.planning"]._positions(self, operational=True)[self.id]:
                if self.discrepancy:
                    self._reassess()
                    return True
                self._set(discrepancy=True)
                self._event("discrepancy", self.readiness, "quarantine", self.allocation_id, self.task_id)
            elif self.discrepancy:
                self._set(discrepancy=False)
                self._event("reconciled", "quarantine", self.readiness, self.allocation_id, self.task_id)
        return True

    def action_restore_location(self):
        """Only restore a misplaced, idle unit. Require a new inspection afterward."""
        self.ensure_one()
        authorize(self.env, True)
        inventory(self.env)
        with self.env.cr.savepoint():
            serialize(self)
            if (not self.discrepancy or not self.active or not self.enrolled or self.allocation_id
                    or self.task_id or self.hold_reason or self.readiness not in ("ready", "unverified")):
                raise ValidationError(_("Only quarantined idle equipment can be restored."))
            config = self._config()
            source = self.env["stock.quant"].search([
                ("lot_id", "=", self.lot_id.id), ("quantity", "=", 1),
                ("location_id.usage", "=", "internal")]).location_id
            if (len(source) != 1 or not source.active or source.company_id != self.company_id
                    or source.warehouse_id != self.warehouse_id
                    or source in (config.ready_id | config.custody_id | config.preparation_id)):
                raise ValidationError(_("Verify a single misplaced unit outside rental locations in this warehouse."))
            ml = transfer(self, source, config.ready_id, self.reference)
            self._set(discrepancy=False, readiness="unverified")
            self._event("reconciled", "quarantine", "unverified", movement=ml,
                        reason=_("Restored to opening stock. Inspection required."))
        return True


class Execution(models.Model):
    _inherit = "gt.rental.booking.line"

    execution = fields.Selection([("draft", "Draft"), ("confirmed", "Reserved"), ("rent", "On Rent"),
                                  ("returned", "Returned"), ("completed", "Completed"),
                                  ("cancelled", "Cancelled")], compute="_execution")
    picked_at = fields.Datetime(readonly=True, copy=False)
    picked_by = fields.Many2one("res.users", readonly=True, copy=False)
    returned_at = fields.Datetime(readonly=True, copy=False)
    returned_by = fields.Many2one("res.users", readonly=True, copy=False)
    pickup_ml_id = fields.Many2one("stock.move.line", readonly=True, copy=False, ondelete="restrict")
    return_ml_id = fields.Many2one("stock.move.line", readonly=True, copy=False, ondelete="restrict")
    pickup_move_id = fields.Many2one(string="Pickup move", related="pickup_ml_id.move_id")
    return_move_id = fields.Many2one(string="Return move", related="return_ml_id.move_id")
    pickup_picking_id = fields.Many2one(string="Pickup picking", related="pickup_ml_id.picking_id")
    return_picking_id = fields.Many2one(string="Return picking", related="return_ml_id.picking_id")
    condition = fields.Selection(CONDITION, readonly=True, copy=False)
    return_notes = fields.Text(readonly=True, copy=False)
    late_minutes = fields.Float(compute="_duration", store=True)
    rental_minutes = fields.Float(compute="_duration", store=True)
    task_id = fields.Many2one("gt.rental.turnaround", readonly=True, copy=False)
    actual_estimate = fields.Datetime(related="task_id.estimate")
    ready_at = fields.Datetime(related="task_id.approved_at", store=True)

    _pickup = models.Constraint("UNIQUE(pickup_ml_id)", "Duplicate pickup.")
    _return = models.Constraint("UNIQUE(return_ml_id)", "Duplicate return.")

    @api.depends("picked_at", "returned_at", "ready_at", "state")
    def _execution(self):
        for line in self:
            line.execution = ("completed" if line.ready_at else "returned" if line.returned_at
                              else "rent" if line.picked_at else line.state)

    @api.depends("picked_at", "returned_at", "return_at")
    def _duration(self):
        for line in self:
            line.late_minutes = max(0, (line.returned_at - line.return_at).total_seconds()/60) if line.returned_at else 0
            line.rental_minutes = (line.returned_at - line.picked_at).total_seconds()/60 if line.returned_at else 0


class Dispatch(models.Model):
    _inherit = "gt.rental.booking"

    event_ids = fields.One2many("gt.rental.event", "booking_id", readonly=True)

    def _lock(self):
        self.ensure_one()
        authorize(self.env)
        inventory(self.env)
        self.check_access("write")
        serialize(self)
        serialize(self.line_ids.equipment_id)
        self.line_ids.invalidate_recordset()
        self.line_ids._validate_units()

    def _refresh(self):
        lines = self.line_ids
        state = ("completed" if all(lines.mapped("ready_at")) else "returned" if all(lines.mapped("returned_at"))
                 else "partial" if any(lines.mapped("returned_at")) else "rent")
        super(Booking, self).write(dict(state=state))

    def action_pickup(self):
        with self.env.cr.savepoint():
            self._lock()
            now = fields.Datetime.now()
            if self.state != "confirmed" or not self.line_ids or not self.pickup_at <= now < self.return_at:
                raise ValidationError(_("Pickup requires a confirmed booking within its rental period."))
            # Recheck committed intervals, including reservations hidden from the operator.
            # Keep the original duration even if the live policy has since changed.
            if any(not line.blocked_end for line in self.line_ids):
                raise ValidationError(_("Verify the committed preparation period before pickup."))
            conflicts = self.env["gt.rental.planning"]._conflicts(
                self.line_ids.equipment_id, self.pickup_at, max(self.line_ids.mapped("blocked_end")), now)
            for line in self.line_ids.sorted(lambda l: l.equipment_id.id):
                if (line.blocked_start != self.pickup_at or not line.snapshot
                        or line.blocked_end != self.return_at + timedelta(minutes=line.minutes)
                        or any(other.id != line.id and (other.return_at <= now or other.blocked_start < line.blocked_end)
                               for other in conflicts[line.equipment_id.id])):
                    raise ValidationError(_("Resolve conflicting reservations before pickup."))
                e = line.equipment_id
                if (not e.active or not e.enrolled or e.readiness != "ready" or not e.last_ready_at
                        or e.hold_reason or e.task_id or e.allocation_id or e.discrepancy or line.picked_at):
                    raise ValidationError(_("%s is not cleared for pickup.", e.reference))
                c = e._config()
                ml = transfer(e, c.ready_id, c.custody_id, self.name)
                super(Allocation, line).write(dict(picked_at=now, picked_by=self.env.uid, pickup_ml_id=ml.id))
                e._set(readiness="rent", allocation_id=line.id, last_pickup_at=now)
                e._event("pickup", "ready", "rent", line, movement=ml)
            self._refresh()
            self.line_ids.equipment_id._reassess()
        return True

    def action_return(self, ids, condition, notes=False):
        with self.env.cr.savepoint():
            self._lock()
            if (self.state not in ("rent", "partial") or not isinstance(ids, list) or not ids
                    or not all(type(i) is int for i in ids) or len(set(ids)) != len(ids)
                    or not set(ids) <= set(self.line_ids.ids) or not isinstance(condition, str)
                    or condition not in dict(CONDITION)):
                raise ValidationError(_("Select outstanding serials from this booking and a valid condition."))
            now = fields.Datetime.now()
            for line in self.line_ids.browse(ids).sorted(lambda l: l.equipment_id.id):
                e = line.equipment_id
                if (line.execution != "rent" or e.allocation_id != line or e.readiness != "rent"
                        or e.task_id or e.discrepancy or now < line.picked_at):
                    raise ValidationError(_("Serial is not in verified custody for this booking."))
                c = e._config()
                verify(line.pickup_ml_id, e, c.ready_id, c.custody_id)
                ml = transfer(e, c.custody_id, c.preparation_id, self.name)
                super(Allocation, line).write(dict(returned_at=now, returned_by=self.env.uid,
                                                   return_ml_id=ml.id, condition=condition, return_notes=notes))
                e._set(readiness="turnaround", last_return_at=now)
                e._event("return", "rent", "turnaround", line, movement=ml, reason=condition)
                if line.late_minutes:
                    e._event("late", "rent", "turnaround", line, movement=ml, reason=str(line.late_minutes))
                task = self.env["gt.rental.turnaround"]._generate(e, line)
                super(Allocation, line).write({"task_id": task.id})
                if condition == "damaged":
                    task._hold(notes or _("Returned damaged"))
            self._refresh()
            self.line_ids.equipment_id._reassess()
        return True

    def action_transfers(self):
        self.check_access("read")
        inventory(self.env)
        return window("stock.picking", _("Transfers"), [("id", "in", self.event_ids.movement_id.picking_id.ids)])

    def action_tasks(self):
        self.check_access("read")
        return window("gt.rental.turnaround", _("Preparation"), [("booking_id", "in", self.ids)])


class Task(models.Model):
    _name = "gt.rental.turnaround"
    _description = "Equipment preparation"
    _order = "estimate, id"

    name = fields.Char(required=True)
    equipment_id = fields.Many2one("gt.rental.equipment", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="equipment_id.company_id", store=True, index=True)
    warehouse_id = fields.Many2one(related="equipment_id.warehouse_id")
    product_id = fields.Many2one(related="equipment_id.product_id")
    serial = fields.Char(related="equipment_id.lot_id.name", compute_sudo=True)
    source = fields.Selection([("opening", "Opening verification"), ("return", "Rental return")], required=True)
    line_id = fields.Many2one("gt.rental.booking.line", ondelete="restrict")
    booking_id = fields.Many2one(related="line_id.booking_id", store=True)
    returned_at = fields.Datetime(related="line_id.returned_at")
    return_picking_id = fields.Many2one(string="Return picking", related="line_id.return_picking_id")
    technician_id = fields.Many2one("res.users", ondelete="restrict")
    policy = fields.Json(required=True)
    requirements = fields.Json()
    minutes = fields.Integer()
    instructions = fields.Text()
    base_at = fields.Datetime(required=True)
    estimate = fields.Datetime(required=True)
    started_at = fields.Datetime()
    submitted_at = fields.Datetime()
    submitted_by = fields.Many2one("res.users", ondelete="restrict")
    approved_at = fields.Datetime()
    approved_by = fields.Many2one("res.users", ondelete="restrict")
    release_ml_id = fields.Many2one("stock.move.line", ondelete="restrict")
    state = fields.Selection([("pending", "Pending"), ("work", "In Progress"), ("hold", "On Hold"),
                              ("verify", "Ready for Verification"), ("done", "Completed")], default="pending")
    outcome = fields.Selection([("failed", "Failed"), ("passed", "Passed"), ("pending", "Pending")], default="pending")
    hold_reason = fields.Text()
    notes = fields.Text()
    attempt = fields.Integer(default=1)
    check_ids = fields.One2many("gt.rental.checklist.line", "task_id")
    event_ids = fields.One2many("gt.rental.event", "task_id")
    progress = fields.Char(compute="_progress")
    elapsed_minutes = fields.Float(compute="_progress")

    _reference = models.Constraint("UNIQUE(name)", "Duplicate task reference.")
    _allocation = models.Constraint("UNIQUE(line_id)", "Return already has a task.")
    _open = models.UniqueIndex("(equipment_id) WHERE state != 'done'")
    _release = models.Constraint("UNIQUE(release_ml_id)", "Duplicate release.")

    @api.depends("attempt", "check_ids.result", "approved_at", "returned_at")
    def _progress(self):
        for t in self:
            lines = t._current()
            t.progress = f"{len(lines.filtered(lambda l: l.result in ('pass','na')))}/{len(lines)}"
            t.elapsed_minutes = ((t.approved_at - t.returned_at).total_seconds()/60
                                 if t.approved_at and t.returned_at else 0)

    def _current(self):
        return self.check_ids.filtered(lambda l: l.attempt == self.attempt)

    def _generate(self, unit, line=None):
        live = self.env["gt.rental.planning"]._policy(unit.sudo())
        if not line and not live["valid"]:
            raise ValidationError(_("Configure a valid policy first."))
        policy = line.snapshot["policy"] if line else live
        items = list(policy["items"])
        items.extend(i for i in live["items"] if i["mandatory"] and i not in policy["items"])
        base = line.returned_at if line else fields.Datetime.now()
        t = clean(self).sudo().create(dict(name="TA-" + uuid4().hex[:12].upper(), equipment_id=unit.id,
            source="return" if line else "opening", line_id=line.id if line else False, policy=policy,
            requirements=items, minutes=policy["minutes"], instructions=policy["instructions"],
            base_at=base, estimate=base + timedelta(minutes=policy["minutes"]),
            notes=line and line.return_notes)).with_env(self.env)
        unit._set(task_id=t.id)
        t._populate()
        unit._event("created", False, "pending", task=t)
        return t

    def _populate(self):
        clean(self.env["gt.rental.checklist.line"]).sudo().create([
            dict(i, attempt=self.attempt, task_id=self.id) for i in self.requirements or []])

    def _lock(self, states, manager=False):
        self.ensure_one()
        self.check_access("read")
        if manager or not self.env.user.has_group(MODULE + "group_technician"):
            authorize(self.env, True)
        serialize(self.booking_id)
        serialize(self.equipment_id)
        self.invalidate_recordset()
        self.check_ids.invalidate_recordset()
        e = self.equipment_id
        if self.state not in states or e.task_id != self or e.allocation_id != self.line_id:
            raise ValidationError(_("This task is no longer eligible for that operation."))
        if not manager and self.technician_id and self.technician_id != self.env.user:
            authorize(self.env, True)

    def _transition(self, state, kind, reason=False, movement=None, **values):
        self.equipment_id._event(kind, self.state, state, task=self, reason=reason, movement=movement)
        clean(self).sudo().write(dict(values, state=state))

    def action_assign(self, uid):
        self._lock(("pending", "work", "hold"), True)
        user = self.env["res.users"].browse(uid)
        if (not user.exists() or not user.active or self.company_id not in user.company_ids
                or not any(user.sudo().has_group(MODULE + g) for g in ("group_manager", "group_technician"))):
            raise ValidationError(_("Choose a technician in the task company."))
        self._transition(self.state, "assigned", user.name, technician_id=user.id)
        return True

    def action_start(self):
        self._lock(("pending",))
        self._transition("work", "started", started_at=fields.Datetime.now(),
                         technician_id=self.technician_id.id or self.env.uid)
        return True

    def _hold(self, reason):
        e = self.equipment_id
        self._transition("hold", "held", reason, hold_reason=reason, outcome="failed")
        e._set(readiness="hold", hold_reason=reason, held_at=fields.Datetime.now())
        e._reassess()

    def action_fail(self, reason):
        self._lock(("pending", "work", "verify"))
        explain(self.env, reason)
        self.equipment_id._event("failed", self.state, "hold", task=self, reason=reason)
        self._hold(reason)
        return True

    def action_correct(self, reason):
        with self.env.cr.savepoint():
            self._lock(("hold",), True)
            explain(self.env, reason)
            self._transition("work", "corrective", reason, attempt=self.attempt+1, outcome="pending",
                             started_at=fields.Datetime.now(), submitted_by=False, submitted_at=False, hold_reason=False)
            self.equipment_id._set(readiness="turnaround" if self.line_id else "unverified",
                                   held_at=False, hold_reason=False)
            self._populate()
            self.equipment_id._reassess()
        return True

    def _passed(self):
        checks = self._current()
        if (len(checks) != len(self.requirements or []) or self.hold_reason or self.equipment_id.hold_reason
                or any(l.result != "pass" and (l.mandatory or l.result != "na") for l in checks)):
            raise ValidationError(_("Pass required checks and resolve every remaining item."))

    def action_submit(self):
        self._lock(("work",))
        self._passed()
        if self.attempt > 1:
            self.equipment_id._event("reinspected", "work", "verify", task=self)
        self._transition("verify", "submitted", submitted_at=fields.Datetime.now(),
                         submitted_by=self.env.uid, outcome="passed")
        return True

    def action_approve(self, reason=False):
        with self.env.cr.savepoint():
            self._lock(("verify",), True)
            inventory(self.env)
            self._passed()
            e = self.equipment_id
            if (not e.active or not e.enrolled or e.discrepancy or self.outcome != "passed"
                    or e.readiness != ("turnaround" if self.line_id else "unverified")):
                raise ValidationError(_("Verify custody and inspection evidence."))
            early = fields.Datetime.now() < self.estimate
            if early:
                explain(self.env, reason)
            c = e._config()
            ml = None
            if self.line_id:
                if self.line_id.execution != "returned" or self.line_id.task_id != self:
                    raise ValidationError(_("Verify the returned allocation."))
                verify(self.line_id.return_ml_id, e, c.custody_id, c.preparation_id)
                ml = transfer(e, c.preparation_id, c.ready_id, self.name)
            else:
                e._require_stock(c.ready_id)
            now = fields.Datetime.now()
            if early:
                e._event("early", "verify", "done", task=self, reason=reason, movement=ml)
            self._transition("done", "approved" if ml else "opening", reason, ml, approved_at=now,
                             approved_by=self.env.uid, release_ml_id=ml and ml.id)
            e._set(readiness="ready", allocation_id=False, task_id=False, last_ready_at=now)
            if self.booking_id:
                self.booking_id._refresh()
            e._reassess()
        return True


class CheckLine(models.Model):
    _name = "gt.rental.checklist.line"
    _description = "Inspection evidence"
    _rec_name = "label"
    _order = "attempt desc, sequence, id"

    task_id = fields.Many2one("gt.rental.turnaround", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="task_id.company_id", store=True)
    attempt = fields.Integer()
    sequence = fields.Integer()
    label = fields.Char()
    instructions = fields.Text()
    mandatory = fields.Boolean()
    result_type = fields.Char()
    result = fields.Selection([("new", "Not started"), ("pass", "Passed"), ("fail", "Failed"),
                               ("na", "Not applicable")], default="new")
    technician_id = fields.Many2one("res.users", ondelete="restrict")
    at = fields.Datetime()
    notes = fields.Text()
    evidence = fields.Binary(attachment=False)

    def action_result(self, result, notes=False, evidence=False):
        self.ensure_one()
        self.check_access("read")
        t = self.task_id
        t._lock(("work",))
        if (self.attempt != t.attempt or self.result != "new" or result not in ("pass", "fail", "na")
                or result == "na" and self.mandatory):
            raise ValidationError(_("Record a valid result on a new item in this attempt."))
        if result == "fail" or self.result_type == "notes":
            explain(self.env, notes)
        clean(self).sudo().write(dict(result=result, notes=notes, evidence=evidence,
                                      at=fields.Datetime.now(), technician_id=self.env.uid))
        if result == "fail":
            t.action_fail(notes)
        return True


class Event(models.Model):
    _name = "gt.rental.event"
    _description = "Rental operational event"
    _rec_name = "kind"
    _order = "id desc"

    company_id = fields.Many2one("res.company", required=True, index=True)
    equipment_id = fields.Many2one("gt.rental.equipment", required=True, index=True, ondelete="restrict")
    booking_id = fields.Many2one("gt.rental.booking", index=True, ondelete="restrict")
    line_id = fields.Many2one("gt.rental.booking.line", ondelete="restrict")
    task_id = fields.Many2one("gt.rental.turnaround", index=True, ondelete="restrict")
    kind = fields.Char(required=True, index=True)
    actor_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    at = fields.Datetime(required=True)
    previous = fields.Char()
    current = fields.Char()
    reason = fields.Text()
    movement_id = fields.Many2one("stock.move.line", ondelete="restrict")


class Operation(models.TransientModel):
    _name = "gt.rental.operation"
    _description = "Rental operation"

    mode = fields.Selection([(v, v.title()) for v in ("return", "approve", "fail", "correct", "assign", "result")],
                            required=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda s: s.env.company)
    booking_id = fields.Many2one("gt.rental.booking")
    customer_id = fields.Many2one(related="booking_id.partner_id", compute_sudo=False)
    return_at = fields.Datetime(related="booking_id.return_at", compute_sudo=False)
    line_ids = fields.Many2many("gt.rental.booking.line")
    condition = fields.Selection(CONDITION)
    task_id = fields.Many2one("gt.rental.turnaround")
    check_id = fields.Many2one("gt.rental.checklist.line")
    technician_id = fields.Many2one("res.users")
    result = fields.Selection([("pass", "Passed"), ("fail", "Failed"), ("na", "Not applicable")])
    notes = fields.Text()
    evidence = fields.Binary(attachment=False)

    @api.constrains("company_id", "booking_id", "line_ids", "task_id", "check_id")
    def _check_operation_scope(self):
        for wizard in self:
            for records in (wizard.booking_id, wizard.line_ids, wizard.task_id, wizard.check_id):
                if records:
                    records.check_access("read")
                    if records.company_id != wizard.company_id:
                        raise ValidationError(_("Select records from the operation company."))
            if wizard.line_ids and wizard.line_ids.booking_id != wizard.booking_id:
                raise ValidationError(_("Select return lines from the current booking."))

    @api.model
    def default_get(self, names):
        values = super().default_get(names)
        if values.get("mode") == "return" and values.get("booking_id") and "line_ids" in names:
            booking = self.env["gt.rental.booking"].browse(values["booking_id"])
            booking.check_access("read")
            issued = booking.line_ids.filtered(lambda line: line.execution == "rent")
            values["line_ids"] = [Command.set(issued.ids)]
        return values

    def action_apply(self):
        self.ensure_one()
        self.check_access("read")
        record = self.booking_id if self.mode == "return" else self.check_id if self.mode == "result" else self.task_id
        record.check_access("read")
        if not record or record.company_id != self.company_id:
            raise ValidationError(_("Select a matching record and company."))
        if self.mode == "return":
            record.action_return(self.line_ids.ids, self.condition, self.notes)
        elif self.mode == "result":
            record.action_result(self.result, self.notes, self.evidence)
        elif self.mode == "assign":
            record.action_assign(self.technician_id.id)
        elif self.mode == "approve":
            record.action_approve(self.notes)
        elif self.mode == "fail":
            record.action_fail(self.notes)
        elif self.mode == "correct":
            record.action_correct(self.notes)
        return {"type": "ir.actions.act_window_close"}



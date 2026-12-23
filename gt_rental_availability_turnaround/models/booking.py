from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .planning import MODULE, authorize, serialize


class Booking(models.Model):
    _name = "gt.rental.booking"
    _inherit = ["mail.thread"]
    _description = "Rental booking"
    _order = "pickup_at desc, id desc"
    _check_company_auto = True

    name = fields.Char(required=True, readonly=True, copy=False, index=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda s: s.env.company, index=True)
    warehouse_id = fields.Many2one("stock.warehouse", required=True, check_company=True, index=True)
    partner_id = fields.Many2one("res.partner", required=True, check_company=True, tracking=True)
    user_id = fields.Many2one("res.users", required=True, default=lambda s: s.env.user, check_company=True)
    pickup_at = fields.Datetime("Requested pickup", required=True, tracking=True, index=True)
    return_at = fields.Datetime("Scheduled return", required=True, tracking=True, index=True)
    state = fields.Selection([("draft", "Draft"), ("confirmed", "Confirmed"),
                              ("rent", "On Rent"), ("partial", "Partially Returned"),
                              ("returned", "Returned"), ("completed", "Completed"), ("cancelled", "Cancelled")],
                             default="draft", required=True, readonly=True, copy=False, index=True, tracking=True)
    line_ids = fields.One2many("gt.rental.booking.line", "booking_id", copy=True)
    sale_id = fields.Many2one("sale.order", "Sales order", ondelete="restrict", check_company=True, index=True,
                              groups="sales_team.group_sale_salesman")
    customer_reference = fields.Char()
    notes = fields.Text(tracking=True)
    acknowledged = fields.Boolean("I accept conditional planning. Dispatch requires readiness approval.",
                                  copy=False, tracking=True)
    confirmed_by = fields.Many2one("res.users", readonly=True, copy=False)
    confirmed_at = fields.Datetime(readonly=True, copy=False)
    cancelled_by = fields.Many2one("res.users", readonly=True, copy=False)
    cancelled_at = fields.Datetime(readonly=True, copy=False)
    cancellation_reason = fields.Text(readonly=True, copy=False)
    reservation_revision = fields.Integer(readonly=True, copy=False, default=0)
    equipment_count = fields.Integer(compute="_summary")
    availability = fields.Char(compute="_summary")

    _unique = models.Constraint("UNIQUE(company_id, name)", "Duplicate booking reference.")
    _dates = models.Constraint("CHECK(return_at > pickup_at)", "Return must follow pickup.")
    _managed = {"state", "name", "confirmed_at", "confirmed_by", "cancelled_at", "cancelled_by",
                "cancellation_reason", "reservation_revision", "availability", "equipment_count"}

    @api.depends("line_ids.status")
    def _summary(self):
        for rec in self:
            rec.equipment_count = len(rec.line_ids)
            rec.availability = ", ".join(sorted(set(filter(None, rec.line_ids.mapped("status")))))

    @api.model_create_multi
    def create(self, vals_list):
        authorize(self.env)
        seq = self.env.ref(MODULE + "sequence_booking")
        values = []
        for vals in vals_list:
            if self._managed.intersection(vals):
                raise AccessError(_("Booking history is system managed."))
            company = vals.get("company_id", self.default_get(["company_id"]).get("company_id"))
            if company not in self.env.companies.ids:
                raise AccessError(_("Choose an enabled company."))
            values.append(dict(vals, company_id=company, name=f"RB-{company}-{seq.next_by_id()}",
                               state="draft", confirmed_at=False, confirmed_by=False, cancelled_by=False,
                               cancelled_at=False, cancellation_reason=False, reservation_revision=0,
                               acknowledged=vals.get("acknowledged", False)))
        records = super().create(values)
        for rec in records:
            rec.message_post(body=_("Booking %s created.", rec.name))
        return records

    def _draft(self):
        authorize(self.env)
        self.check_access("write")
        serialize(self)
        if any(b.state != "draft" for b in self):
            raise ValidationError(_("Only drafts can be changed."))

    def write(self, vals):
        if self._managed.intersection(vals) or "company_id" in vals:
            raise AccessError(_("Booking identity and history are protected."))
        if set(vals) - {"notes"}:
            self._draft()
        else:
            authorize(self.env)
        result = super(Booking, self.with_context(tracking_disable=False, mail_notrack=False)).write(vals)
        if "line_ids" in vals:
            self.line_ids.invalidate_recordset(["status", "reason", "estimated_ready", "minutes"])
        return result

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise ValidationError(_("Cancel bookings to preserve history."))

    @api.constrains("warehouse_id", "partner_id", "company_id", "sale_id", "pickup_at", "return_at", "line_ids")
    def _validate_booking(self):
        for b in self:
            self.env["gt.rental.planning"]._end(b.pickup_at, b.return_at)
            if not b.partner_id or not b.warehouse_id.active or b.warehouse_id.company_id != b.company_id:
                raise ValidationError(_("Select a customer and an active company warehouse."))
            b.partner_id.check_access("read")
            b.line_ids._validate_units()
            order = b.sudo().sale_id.with_env(self.env)
            if order:
                order.check_access("read")
                if (order.company_id != b.company_id or order.warehouse_id != b.warehouse_id
                        or order.partner_id.commercial_partner_id != b.partner_id.commercial_partner_id):
                    raise ValidationError(_("Sales order must match company, warehouse and commercial partner."))

    def action_confirm(self):
        authorize(self.env)
        self.check_access("write")
        with self.env.cr.savepoint():
            serialize(self)
            pending = self.filtered(lambda b: b.state != "confirmed").sorted("id")
            serialize(pending.line_ids.equipment_id)
            for b in pending:
                b._validate_booking()
                now = fields.Datetime.now()
                if b.state != "draft" or not b.line_ids or b.return_at <= now:
                    raise ValidationError(_("Confirm only unexpired drafts with equipment."))
                results = self.env["gt.rental.planning"]._evaluate(b.line_ids.equipment_id, b.pickup_at, b.return_at)
                for line in b.line_ids:
                    r = results[line.equipment_id.id]
                    if r["code"] not in ("AVAILABLE", "CONDITIONAL"):
                        raise ValidationError(_("%(unit)s: %(reason)s", unit=r["reference"], reason=r["reason"]))
                    if r["code"] == "CONDITIONAL" and not b.acknowledged:
                        raise ValidationError(_("Acknowledge conditional planning before confirmation."))
                for line in b.line_ids:
                    line._commit_plan(results[line.equipment_id.id], now)
                super(Booking, b).write(dict(state="confirmed", confirmed_by=self.env.uid, confirmed_at=now))
                b.line_ids.equipment_id._reassess()
                b.message_post(body=_("Confirmed %s. Conditional planning acknowledged: %s",
                                       ", ".join(b.line_ids.equipment_id.mapped("reference")), b.acknowledged))
        return True

    def action_cancel(self, reason):
        self.ensure_one()
        authorize(self.env)
        self.check_access("write")
        serialize(self)
        if self.state == "cancelled":
            return True
        if not isinstance(reason, str) or len(reason.strip()) < 5 or not any(c.isalpha() for c in reason):
            raise ValidationError(_("Describe why the booking is cancelled (at least five characters)."))
        if self.state == "confirmed":
            authorize(self.env, manager=True)
            units = self.line_ids.equipment_id
            serialize(units)
            now = fields.Datetime.now()
            overdue = self.env["gt.rental.booking.line"].sudo().search_count([
                ("equipment_id", "in", units.ids), ("booking_id.state", "=", "confirmed"),
                ("return_at", "<=", now)], limit=1)
            if (overdue or self.pickup_at <= now or not all(self.env["gt.rental.planning"]._positions(units).values())
                    or any(e.readiness not in ("ready", "unverified") for e in units)):
                raise ValidationError(_("Verify custody. Only future uncollected reservations can be cancelled."))
        elif self.state != "draft":
            raise ValidationError(_("Operational bookings cannot be cancelled here."))
        before = self._snapshot() if self.state == "confirmed" else None
        super().write(dict(state="cancelled", cancelled_by=self.env.uid, cancelled_at=fields.Datetime.now(),
                           cancellation_reason=reason.strip()))
        if before:
            self._record_change(before, "Booking cancelled", reason, self.line_ids)
            units._reassess()
        self.message_post(body=_("Cancelled: %s", reason.strip()))
        return True

    def action_check(self):
        self.ensure_one()
        self.check_access("read")
        return dict(type="ir.actions.act_window", res_model="gt.rental.check", view_mode="form", target="new",
                    name=_("Check availability"), context=dict(default_booking_id=self.id,
                    default_company_id=self.company_id.id, default_warehouse_id=self.warehouse_id.id,
                    default_pickup_at=self.pickup_at, default_return_at=self.return_at))


class SaleOrder(models.Model):
    _inherit = "sale.order"

    @api.constrains("company_id", "warehouse_id", "partner_id")
    def _check_linked_reservations(self):
        # Order editors need no rental access. Never name hidden bookings.
        linked = self.env["gt.rental.booking"].sudo().search([
            ("sale_id", "in", self.ids), ("confirmed_at", "!=", False)])
        for b in linked:
            order = b.sale_id
            if (order.company_id != b.company_id or order.warehouse_id != b.warehouse_id
                    or order.partner_id.commercial_partner_id != b.partner_id.commercial_partner_id):
                raise ValidationError(_("Keep the commercial partner, warehouse and company of linked reservations."))


class Allocation(models.Model):
    _name = "gt.rental.booking.line"
    _description = "Serialized allocation"
    _order = "sequence, id"
    _rec_name = "booking_id"

    booking_id = fields.Many2one("gt.rental.booking", required=True, index=True, ondelete="restrict")
    company_id = fields.Many2one(related="booking_id.company_id", store=True, index=True)
    warehouse_id = fields.Many2one(related="booking_id.warehouse_id", store=True, index=True)
    pickup_at = fields.Datetime(related="booking_id.pickup_at", store=True, index=True)
    return_at = fields.Datetime(related="booking_id.return_at", store=True, index=True)
    state = fields.Selection(related="booking_id.state")
    equipment_id = fields.Many2one("gt.rental.equipment", required=True, index=True, ondelete="restrict")
    product_id = fields.Many2one(related="equipment_id.product_id")
    serial = fields.Char(related="equipment_id.lot_id.name", compute_sudo=True)
    sequence = fields.Integer(default=10)
    snapshot = fields.Json(readonly=True, copy=False)
    blocked_start = fields.Datetime(readonly=True, copy=False, index=True)
    blocked_end = fields.Datetime(readonly=True, copy=False, index=True)
    minutes = fields.Integer(compute="_preview")
    estimated_ready = fields.Datetime(compute="_preview")
    status = fields.Char(compute="_preview")
    reason = fields.Char(compute="_preview")

    _unit = models.Constraint("UNIQUE(booking_id, equipment_id)", "Select each unit once.")
    _period = models.Index("(equipment_id, blocked_end, blocked_start)")

    @api.depends("booking_id.pickup_at", "booking_id.return_at", "equipment_id", "snapshot",
                 "equipment_id.effective_minutes", "booking_id.state")
    def _preview(self):
        for booking, lines in self.grouped("booking_id").items():
            results = {}
            if booking.state == "draft" and booking.pickup_at and booking.return_at and booking.return_at > booking.pickup_at:
                results = self.env["gt.rental.planning"]._evaluate(lines.equipment_id, booking.pickup_at, booking.return_at)
            for line in lines:
                r = line.snapshot or results.get(line.equipment_id.id, {})
                line.minutes = r.get("policy", {}).get("minutes", 0)
                line.estimated_ready = line.blocked_end or r.get("end")
                line.status = r.get("code")
                line.reason = r.get("reason")

    def _commit_plan(self, result, now):
        snapshot = dict(policy=result["policy"], code=result["code"], reason=result["reason"],
                        timestamp=fields.Datetime.to_string(now))
        super().write(dict(snapshot=snapshot, blocked_start=result["start"], blocked_end=result["end"]))

    @api.constrains("booking_id", "equipment_id")
    def _validate_units(self):
        self.equipment_id.check_access("read")
        for line in self:
            if (line.equipment_id.company_id != line.booking_id.company_id
                    or line.equipment_id.warehouse_id != line.booking_id.warehouse_id):
                raise ValidationError(_("Equipment must match booking company and warehouse."))

    @api.model_create_multi
    def create(self, vals_list):
        authorize(self.env)
        for vals in vals_list:
            if set(vals) - {"booking_id", "equipment_id", "sequence"} or not vals.get("booking_id"):
                raise AccessError(_("Provide a draft and equipment only."))
        self.env["gt.rental.booking"].browse(sorted({v["booking_id"] for v in vals_list}))._draft()
        clean = self.with_context({k: v for k, v in self.env.context.items() if not k.startswith("default_")})
        records = super(Allocation, clean).create(vals_list).with_env(self.env)
        for line in records:
            line.booking_id.message_post(body=_("Added %s", line.equipment_id.reference))
        return records

    def write(self, vals):
        if set(vals) - {"equipment_id", "sequence"}:
            raise AccessError(_("Allocation history and parent are protected."))
        self.booking_id._draft()
        before = {line.id: line.equipment_id.reference for line in self}
        result = super().write(vals)
        for line in self:
            if before[line.id] != line.equipment_id.reference:
                line.booking_id.message_post(body=_("Changed %s to %s", before[line.id], line.equipment_id.reference))
        return result

    def unlink(self):
        self.booking_id._draft()
        for line in self:
            line.booking_id.message_post(body=_("Removed %s", line.equipment_id.reference))
        return super().unlink()

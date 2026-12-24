from odoo import _, api, fields, models, Command
from odoo.exceptions import ValidationError
from odoo.fields import Domain

from .planning import authorize


class Cancel(models.TransientModel):
    _name = "gt.rental.cancel"
    _description = "Cancel rental booking"

    booking_id = fields.Many2one("gt.rental.booking", required=True)
    company_id = fields.Many2one(related="booking_id.company_id")
    reason = fields.Text(required=True)

    def action_apply(self):
        self.ensure_one()
        self.check_access("read")
        self.booking_id.action_cancel(self.reason)
        return {"type": "ir.actions.act_window_close"}


class Check(models.TransientModel):
    _name = "gt.rental.check"
    _description = "Check rental availability"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, default=lambda s: s.env.company)
    booking_id = fields.Many2one("gt.rental.booking", check_company=True)
    warehouse_id = fields.Many2one("stock.warehouse", required=True, check_company=True)
    pickup_at = fields.Datetime(required=True)
    return_at = fields.Datetime(required=True)
    product_id = fields.Many2one("product.product", check_company=True)
    equipment_id = fields.Many2one("gt.rental.equipment", check_company=True)
    required_units = fields.Integer(default=1, required=True)
    result_ids = fields.One2many("gt.rental.result", "check_id")
    summary = fields.Char(readonly=True)

    def _search_units(self):
        self.ensure_one()
        self.check_access("write")
        if not self.return_at or self.return_at <= fields.Datetime.now():
            raise ValidationError(_("Choose a return time in the future."))
        if self.required_units < 1 or self.warehouse_id.company_id != self.company_id:
            raise ValidationError(_("Select a matching warehouse and request at least one unit."))
        domain = [("company_id", "=", self.company_id.id), ("warehouse_id", "=", self.warehouse_id.id)]
        if self.equipment_id:
            self.equipment_id.check_access("read")
            if self.product_id and self.equipment_id.product_id != self.product_id:
                raise ValidationError(_("Choose the same variant as the requested unit."))
        product = self.product_id or self.equipment_id.product_id
        if product:
            domain.append(("product_id", "=", product.id))
        units = self.env["gt.rental.equipment"].search(domain)
        return units, self.env["gt.rental.planning"]._evaluate(units, self.pickup_at, self.return_at)

    def action_search(self):
        from .risk import booking_scope

        units, results = self._search_units()
        commitments = booking_scope(self.env) & Domain([
            ("equipment_id", "in", units.ids), ("booking_id.state", "=", "confirmed"),
            ("pickup_at", ">=", fields.Datetime.now())])
        upcoming = {unit.id: pickup for unit, pickup in self.env["gt.rental.booking.line"]._read_group(
            commitments, groupby=["equipment_id"], aggregates=["pickup_at:min"])}
        commands = [Command.clear()]
        count = 0
        for e in units.sorted(lambda e: (e != self.equipment_id, e.id)):
            r = results[e.id]
            count += r["code"] in ("AVAILABLE", "CONDITIONAL")
            commands.append(Command.create(dict(equipment_id=e.id, minutes=r["policy"]["minutes"],
                blocked_end=r["end"], status=r["code"], reason=r["reason"], next_pickup=upcoming.get(e.id),
                ready_now=bool(e.enrolled and e.readiness == "ready" and e.last_ready_at
                               and not (e.task_id or e.allocation_id or e.hold_reason or r["operational"]["unknown"])),
                conflict_start=r["conflict_start"], conflict_end=r["conflict_end"])))
        self.write(dict(result_ids=commands, summary=_("%s eligible (including conditional), %s requested.",
                                                      count, self.required_units) if units else _("No matching units.")))
        return dict(type="ir.actions.act_window", name=_("Check availability"), res_model=self._name,
                    res_id=self.id, view_mode="form", target="new")

    def action_add(self):
        authorize(self.env)
        units, results = self._search_units()
        b = self.booking_id
        b._draft()
        selected = self.result_ids.filtered("selected").equipment_id
        if (not b or b.company_id != self.company_id or b.warehouse_id != self.warehouse_id
                or b.pickup_at != self.pickup_at or b.return_at != self.return_at):
            raise ValidationError(_("Select a draft matching the warehouse and period."))
        if (not selected or selected - units or selected & b.line_ids.equipment_id
                or any(results[e.id]["code"] not in ("AVAILABLE", "CONDITIONAL") for e in selected)):
            raise ValidationError(_("Select eligible units not already on the draft."))
        b.write({"line_ids": [Command.create({"equipment_id": e.id}) for e in selected]})
        return {"type": "ir.actions.act_window_close"}


class Result(models.TransientModel):
    _name = "gt.rental.result"
    _description = "Planning preview"

    check_id = fields.Many2one("gt.rental.check", required=True, ondelete="cascade")
    company_id = fields.Many2one(related="check_id.company_id")
    selected = fields.Boolean()
    equipment_id = fields.Many2one("gt.rental.equipment", required=True)
    reference = fields.Char(related="equipment_id.reference", compute_sudo=False)
    product_id = fields.Many2one(related="equipment_id.product_id", compute_sudo=False)
    serial = fields.Char(related="equipment_id.lot_id.name")
    readiness = fields.Selection(related="equipment_id.readiness", compute_sudo=False)
    ready_now = fields.Boolean("Physically ready now")
    next_pickup = fields.Datetime("Next committed pickup")
    minutes = fields.Integer()
    blocked_end = fields.Datetime()
    status = fields.Char()
    reason = fields.Char()
    conflict_start = fields.Datetime()
    conflict_end = fields.Datetime()

    @api.constrains("check_id", "equipment_id")
    def _check_scope(self):
        self.check_id.check_access("write")
        self.equipment_id.check_access("read")
        for row in self:
            if row.equipment_id.company_id != row.check_id.company_id:
                raise ValidationError(_("Equipment belongs to another company."))

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Equipment(models.Model):
    _name = "gt.rental.equipment"
    _description = "Rental equipment"
    _inherit = ["gt.rental.configuration", "mail.thread"]
    _rec_names_search = ["name", "reference"]

    name = fields.Char(required=True, tracking=True)
    reference = fields.Char(required=True, readonly=True, copy=False, index=True)
    active = fields.Boolean(default=True, tracking=True)
    company_id = fields.Many2one(tracking=True)
    warehouse_id = fields.Many2one("stock.warehouse", required=True, check_company=True,
                                   tracking=True, index=True, ondelete="restrict")
    product_id = fields.Many2one("product.product", required=True, check_company=True,
                                 tracking=True, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", "Serial number", required=True, check_company=True,
                             tracking=True, ondelete="restrict", copy=False)
    category_id = fields.Many2one(related="product_id.categ_id", compute_sudo=False)
    responsible_id = fields.Many2one("res.users", check_company=True, tracking=True)
    readiness = fields.Selection([
        ("unverified", "Unverified"), ("ready", "Ready"), ("rent", "On Rent"),
        ("turnaround", "Turnaround"), ("hold", "On Hold"), ("retired", "Retired"),
    ], default="unverified", readonly=True, required=True, tracking=True, copy=False)
    enrolled = fields.Boolean(readonly=True, tracking=True, copy=False)
    override_enabled = fields.Boolean("Override duration", tracking=True)
    override_minutes = fields.Integer("Override (minutes)", tracking=True, required=True, default=0)
    rule_id = fields.Many2one("gt.rental.turnaround.rule", compute="_compute_policy")
    effective_minutes = fields.Integer("Effective minutes", compute="_compute_policy")
    notes = fields.Text("Internal notes")
    hold_reason = fields.Text(readonly=True, copy=False, tracking=True)

    _serial = models.Constraint("UNIQUE(lot_id)", "Serial already registered. Check archived equipment.")
    _reference = models.Constraint("UNIQUE(company_id, reference)", "Duplicate equipment reference.")
    _duration = models.Constraint("CHECK(override_minutes >= 0)", "Duration cannot be negative.")
    _controlled = {"enrolled_by", "enrolled_at", "reservation_revision", "reference", "readiness", "enrolled", "hold_reason", "effective_minutes", "rule_id"}

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        sequence = self.env.ref("gt_rental_availability_turnaround.sequence_equipment")
        defaults = self.default_get(["company_id"])
        prepared = []
        for vals in vals_list:
            if self._controlled.intersection(vals):
                raise AccessError(_("Operational fields and references are system managed."))
            company = vals.get("company_id", defaults.get("company_id"))
            if company not in self.env.companies.ids:
                raise AccessError(_("Select an enabled company."))
            prepared.append(dict(vals, company_id=company, readiness="unverified", enrolled=False,
                                 enrolled_by=False, enrolled_at=False, reservation_revision=0, hold_reason=False, reference=f"EQ-{company}-{sequence.next_by_id()}"))
        return super().create(prepared)

    def write(self, vals):
        self.check_access("write")
        if self._controlled.intersection(vals):
            raise AccessError(_("Operational fields and references are system managed."))
        if "warehouse_id" in vals:
            from .planning import serialize
            serialize(self)
            if any(e.warehouse_id.id != vals["warehouse_id"] and (e.enrolled or self.env["gt.rental.booking.line"].sudo().search_count([("equipment_id", "=", e.id)])) for e in self):
                raise ValidationError(_("Enrolled or allocated equipment cannot change warehouse."))
        for key in {"product_id", "lot_id"}.intersection(vals):
            if any(rec[key].id != vals[key] for rec in self):
                raise ValidationError(_("Archive this equipment to preserve its serial identity."))
        return super().write(vals)

    @api.constrains("lot_id", "product_id", "warehouse_id", "company_id")
    def _validate_identity(self):
        for rec in self:
            product = rec.product_id
            lot = rec.lot_id
            lot.check_access("read")
            if not product.is_storable or product.tracking != "serial":
                raise ValidationError(_("Select a serial-tracked inventory product."))
            if lot.product_id != product:
                raise ValidationError(_("Select a serial for the selected variant."))
            if (lot.company_id != rec.company_id or rec.warehouse_id.company_id != rec.company_id
                    or product.company_id and product.company_id != rec.company_id):
                raise ValidationError(_("Serial and warehouse must belong to the equipment company."))

    def _resolve_policy(self):
        """Return live settings. Future operations must snapshot them."""
        self.ensure_one()
        self.check_access("read")
        return self.rule_id, self.effective_minutes

    @api.depends("company_id", "product_id", "override_enabled", "override_minutes")
    def _compute_policy(self):
        Rule = self.env["gt.rental.turnaround.rule"]
        rules = Rule.search([
            ("company_id", "in", self.company_id.ids), ("active", "=", True),
            ("product_id", "in", self.product_id.ids + [False]),
        ])
        by_scope = {(r.company_id.id, r.product_id.id): r for r in rules}
        for rec in self:
            company = rec.company_id.id
            rule = by_scope.get((company, rec.product_id.id)) or by_scope.get((company, False), Rule)
            rec.rule_id = rule
            rec.effective_minutes = rec.override_minutes if rec.override_enabled else (rule.minutes or 0)


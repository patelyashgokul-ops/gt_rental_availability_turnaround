from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class RentalConfiguration(models.AbstractModel):
    _name = "gt.rental.configuration"
    _description = "Company rental configuration"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True,
                                 default=lambda self: self.env.company, ondelete="restrict")

    def _lock_configuration(self, companies, *, routing_only=False):
        from .planning import serialize
        if self._name == "gt.rental.equipment":
            return
        units = self.env["gt.rental.equipment"].sudo().with_context(active_test=False).search(
            [("company_id", "in", list(companies))])
        serialize(units)
        if self._name == "gt.rental.warehouse" and self and not routing_only and any(
                e.enrolled and e.warehouse_id in self.warehouse_id for e in units):
            raise ValidationError(_("Keep the configured locations of enrolled equipment."))

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        if self._name != "gt.rental.equipment":
            default = self.default_get(["company_id"]).get("company_id")
            self._lock_configuration({v.get("company_id", default) for v in vals_list})
        return super().create(vals_list)

    def unlink(self):
        self.check_access("unlink")
        self._lock_configuration(self.company_id.ids)
        return super().unlink()

    def write(self, vals):
        self.check_access("write")
        self._lock_configuration(self.company_id.ids, routing_only=set(vals) == {"risk_manager_id"})
        if "company_id" in vals and any(r.company_id.id != vals["company_id"] for r in self):
            raise ValidationError(_("Company cannot change after registration."))
        return super().write(vals)


class Checklist(models.Model):
    _name = "gt.rental.checklist.template"
    _inherit = "gt.rental.configuration"
    _description = "Rental checklist template"

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    item_ids = fields.One2many("gt.rental.checklist.item", "template_id", copy=True)


class ChecklistItem(models.Model):
    _name = "gt.rental.checklist.item"
    _inherit = "gt.rental.configuration"
    _description = "Rental checklist item"
    _order = "sequence, id"

    template_id = fields.Many2one("gt.rental.checklist.template", required=True,
                                  index=True, check_company=True, ondelete="cascade")
    name = fields.Char("Label", required=True)
    sequence = fields.Integer(default=10)
    mandatory = fields.Boolean(default=True)
    instructions = fields.Text()
    result_type = fields.Selection([("pass", "Pass / Fail"), ("done", "Completion"),
                                    ("notes", "Notes")], required=True, default="done")


class Rule(models.Model):
    _name = "gt.rental.turnaround.rule"
    _inherit = ["gt.rental.configuration", "mail.thread"]
    _description = "Rental turnaround rule"

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True, tracking=True)
    product_id = fields.Many2one("product.product", check_company=True, tracking=True,
                                 ondelete="restrict", help="Leave empty for the company default.")
    minutes = fields.Integer("Duration (minutes)", required=True, tracking=True)
    template_id = fields.Many2one("gt.rental.checklist.template", check_company=True,
                                  ondelete="restrict", tracking=True)
    instructions = fields.Text(tracking=True)

    _duration = models.Constraint("CHECK(minutes >= 0)", "Duration cannot be negative.")
    _product = models.UniqueIndex("(company_id, product_id) WHERE active AND product_id IS NOT NULL")
    _default = models.UniqueIndex("(company_id) WHERE active AND product_id IS NULL")

    def _invalidate_policy(self):
        self.env["gt.rental.equipment"].invalidate_model(["rule_id", "effective_minutes"])

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        self._invalidate_policy()
        return records

    def write(self, vals):
        result = super().write(vals)
        self._invalidate_policy()
        return result

    def unlink(self):
        result = super().unlink()
        self._invalidate_policy()
        return result

    @api.constrains("active", "company_id", "product_id", "template_id")
    def _validate_rule(self):
        for rule in self.filtered("active"):
            if rule.template_id and not rule.template_id.active:
                raise ValidationError(_("Choose an active checklist."))
            if self.search_count([("active", "=", True), ("company_id", "=", rule.company_id.id),
                                  ("product_id", "=", rule.product_id.id), ("id", "!=", rule.id)]):
                raise ValidationError(_("An active rule already exists for this company and scope."))


class RentalWarehouse(models.Model):
    _name = "gt.rental.warehouse"
    _inherit = "gt.rental.configuration"
    _description = "Rental warehouse settings"
    _rec_name = "warehouse_id"

    warehouse_id = fields.Many2one("stock.warehouse", required=True, check_company=True,
                                   ondelete="restrict")
    ready_id = fields.Many2one("stock.location", "Ready", required=True,
                               check_company=True, ondelete="restrict")
    custody_id = fields.Many2one("stock.location", "Rental custody", required=True,
                                 check_company=True, ondelete="restrict")
    preparation_id = fields.Many2one("stock.location", "Preparation", required=True,
                                     check_company=True, ondelete="restrict")

    _warehouse = models.Constraint("UNIQUE(warehouse_id)", "Warehouse already configured.")

    @api.constrains("warehouse_id", "company_id", "ready_id", "custody_id", "preparation_id")
    def _validate_locations(self):
        for rec in self:
            locations = rec.ready_id | rec.custody_id | rec.preparation_id
            if len(locations) != 3:
                raise ValidationError(_("Select three distinct locations."))
            for loc in locations:
                if (not loc.active or loc.usage != "internal" or loc.company_id != rec.company_id
                        or loc.warehouse_id != rec.warehouse_id):
                    raise ValidationError(_("Select active internal locations in this warehouse and company."))


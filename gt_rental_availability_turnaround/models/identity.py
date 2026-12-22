from odoo import _, api, models
from odoo.exceptions import ValidationError


class StockLot(models.Model):
    _inherit = "stock.lot"

    def write(self, vals):
        keys = {"name", "company_id", "product_id"} & vals.keys()
        if keys:
            self.check_access("write")
            changed = self.filtered(lambda lot: any(
                (lot[key] if key == "name" else lot[key].id) != vals[key] for key in keys))
            # Inventory editors can lack rental access. Only test existence, including archives.
            if changed and self.env["gt.rental.equipment"].sudo().with_context(active_test=False).search_count(
                [("lot_id", "in", changed.ids)], limit=1
            ):
                raise ValidationError(_("Cannot change the identity of a registered rental serial."))
        return super().write(vals)


class ProductTemplate(models.Model):
    _inherit = "product.template"

    @api.constrains("tracking", "is_storable", "company_id")
    def _check_rental_identity(self):
        # A product administrator need not have rental access across all companies.
        equipment = self.env["gt.rental.equipment"].sudo().with_context(active_test=False)
        for template in self:
            domain = [("product_id.product_tmpl_id", "=", template.id)]
            if template.is_storable and template.tracking == "serial":
                if not template.company_id:
                    continue
                domain.append(("company_id", "!=", template.company_id.id))
            if equipment.search_count(domain, limit=1):
                raise ValidationError(_("Keep serial tracking and compatible ownership for registered equipment."))

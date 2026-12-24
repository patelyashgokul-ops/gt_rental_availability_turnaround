"""One standard internal transfer per serialized leg. Never trust RPC context."""
from contextvars import ContextVar

from odoo import _, api, models
from odoo.exceptions import AccessError, ValidationError

from .planning import serialize

_leg = ContextVar("rental_leg", default=None)


def inventory(env):
    if not env.su and not env.user.has_group("stock.group_stock_user"):
        raise AccessError(env._("Inventory User access is required."))


def managed(lots):
    if not lots:
        return lots.env["gt.rental.equipment"]
    return lots.env["gt.rental.equipment"].sudo().with_context(active_test=False).search(
        [("lot_id", "in", lots.ids), ("enrolled", "=", True)])


def verify(line, unit, src, dst, done=True):
    move = line.move_id
    picking = move.picking_id
    if (len(line) != 1 or move.move_line_ids != line or picking.move_ids != move
            or picking.move_line_ids != line or line.lot_id != unit.lot_id
            or line.owner_id or line.package_id or line.result_package_id
            or line.quantity != 1 or move.quantity != 1 or move.product_uom_qty != 1
            or line.picking_id != picking or picking.picking_type_id != unit.warehouse_id.int_type_id
            or any(r.product_id != unit.product_id or r.uom_id != unit.product_id.uom_id for r in (line, move))
            or any(r.company_id != unit.company_id or r.location_id != src or r.location_dest_id != dst
                   or done and r.state != "done" for r in (line, move, picking))):
        raise ValidationError(unit.env._("Incomplete or inconsistent serial transfer for %s.", unit.reference))


def transfer(unit, src, dst, origin):
    inventory(unit.env)
    unit._require_stock(src)
    op = unit.warehouse_id.int_type_id
    if (not op or not op.active or op.code != "internal" or op.warehouse_id != unit.warehouse_id
            or op.company_id != unit.company_id or not op.use_existing_lots):
        raise ValidationError(unit.env._("Configure a warehouse internal operation supporting existing serials."))
    clean = unit.with_context({"allowed_company_ids": unit.company_id.ids})
    route = dict(location_id=src.id, location_dest_id=dst.id, company_id=unit.company_id.id,
                 picking_type_id=op.id, origin=origin)
    picking = clean.env["stock.picking"].create(dict(route))
    move = clean.env["stock.move"].create(dict(route, picking_id=picking.id, product_id=unit.product_id.id,
                                               product_uom_qty=1, uom_id=unit.product_id.uom_id.id))
    token = _leg.set((move.id, unit.id, src.id, dst.id))
    try:
        move._action_confirm(merge=False)
        if move.move_line_ids or move._update_reserved_quantity(1, src, lot_id=unit.lot_id, strict=True) != 1:
            raise ValidationError(unit.env._("Cannot reserve the allocated serial."))
        line = move.move_line_ids
        verify(line, unit, src, dst, False)
        if picking.button_validate() is not True:
            raise ValidationError(unit.env._("Unexpected validation action. Check backorders and operation settings."))
        verify(line, unit, src, dst)
        unit._require_stock(dst)
        return line.with_env(unit.env)
    finally:
        _leg.reset(token)


class Move(models.Model):
    _inherit = "stock.move"

    def _filtered_for_assign(self):
        auto = super()._filtered_for_assign()
        return auto - self.browse(_leg.get()[0]) if _leg.get() else auto

    def write(self, vals):
        if set(vals) & {"state", "quantity", "product_id", "uom_id", "product_uom_qty", "picking_id",
                        "location_id", "location_dest_id", "company_id", "date", "move_line_ids", "picked"}:
            if managed(self.sudo().filtered(lambda m: m.state == "done" and
                       (not _leg.get() or m.id != _leg.get()[0])).move_line_ids.lot_id):
                raise ValidationError(_("Completed rental moves are protected."))
        return super().write(vals)


class Picking(models.Model):
    _inherit = "stock.picking"

    def write(self, vals):
        if set(vals) & {"move_ids", "move_line_ids", "location_id", "location_dest_id", "picking_type_id",
                        "date_done", "state", "company_id", "origin"}:
            if managed(self.sudo().filtered(lambda p: p.state == "done" and
                       (not _leg.get() or p.move_ids.ids != [_leg.get()[0]])).move_line_ids.lot_id):
                raise ValidationError(_("Completed rental transfers are protected."))
        return super().write(vals)


class MoveLine(models.Model):
    _inherit = "stock.move.line"

    def _action_done(self):
        units = managed(self.lot_id)
        serialize(units)
        for unit in units:
            lines = self.filtered(lambda l: l.lot_id == unit.lot_id)
            if len(lines) != 1 or _leg.get() != (lines.move_id.id, unit.id, lines.location_id.id,
                                                 lines.location_dest_id.id):
                raise ValidationError(_("Use Rental Operations for enrolled serials."))
            verify(lines, unit, lines.location_id, lines.location_dest_id, False)
        return super()._action_done()

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if managed(records.sudo().filtered(lambda l: l.state == "done").lot_id):
            raise ValidationError(_("Cannot append completed movements for enrolled serials."))
        return records

    def write(self, vals):
        if set(vals) & {"quantity", "lot_id", "lot_name", "product_id", "uom_id", "move_id", "picking_id",
                        "location_id", "location_dest_id", "company_id", "owner_id", "package_id",
                        "result_package_id", "date", "state", "picked"}:
            done = self.sudo().filtered(lambda l: l.state == "done" and
                                        (not _leg.get() or l.move_id.id != _leg.get()[0]))
            if done and managed(done.lot_id | self.env["stock.lot"].browse(vals.get("lot_id") or [])):
                raise ValidationError(_("Completed rental serial evidence is immutable."))
        return super().write(vals)


class Quant(models.Model):
    _inherit = "stock.quant"

    def write(self, vals):
        # Inventory's private quantity updater operates in superuser mode.
        # User-entered counted quantities still go through adjustment moves.
        if not self.env.su and set(vals) & {"quantity", "reserved_quantity", "product_id", "lot_id",
                                           "location_id", "owner_id", "package_id"}:
            lots = self.sudo().lot_id | self.env["stock.lot"].browse(vals.get("lot_id") or [])
            if managed(lots):
                raise AccessError(_("Use a validated transfer for enrolled serials."))
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            ctx = self.env.context
            lots = self.env["stock.lot"].browse([lot for v in vals_list
                if (lot := v.get("lot_id", ctx.get("default_lot_id"))) and
                (v.get("quantity", ctx.get("default_quantity")) or
                 v.get("reserved_quantity", ctx.get("default_reserved_quantity")))])
            if managed(lots):
                raise AccessError(_("Cannot introduce physical quantities for enrolled serials."))
        return super().create(vals_list)



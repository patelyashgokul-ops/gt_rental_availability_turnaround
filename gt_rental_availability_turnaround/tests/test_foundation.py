from psycopg2.errors import CheckViolation, UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import MODULE, RentalCase


@tagged("post_install", "-at_install")
class TestFoundation(RentalCase):
    def test_03_registration(self):
        unit = self.Equipment.create(self.values)
        self.assertTrue(unit.reference.startswith(f"EQ-{self.a.id}-"))
        self.assertEqual(unit.category_id, self.projector.categ_id)

    @mute_logger("odoo.sql_db")
    def test_04_05_duplicate(self):
        unit = self.Equipment.create(self.values)
        for active in (True, False):
            unit.active = active
            with self.assertRaises(UniqueViolation):
                self.Equipment.create(self.values)

    def test_06_09_relationships(self):
        for vals in (self.invalid, dict(self.values, warehouse_id=self.wb.id),
                     dict(self.values, lot_id=self.foreign.id)):
            with self.assertRaises(UserError):
                self.Equipment.create(vals)
        self.serial.company_id = False
        with self.assertRaises(ValidationError):
            self.Equipment.create(self.values)

    def test_07_tracking(self):
        product = self.env["product.product"].create(dict(name="Batch", is_storable=True, tracking="lot"))
        lot = self.env["stock.lot"].create(dict(name="Batch", company_id=self.a.id, product_id=product.id))
        with self.assertRaises(ValidationError):
            self.Equipment.create(dict(self.values, product_id=product.id, lot_id=lot.id))

    def test_10_13_policy(self):
        unit = self.Equipment.create(self.values)
        self.assertEqual(unit.effective_minutes, 120)
        unit.write(self.override)
        self.assertEqual(unit.effective_minutes, 35)
        unit.override_minutes = 0
        self.assertEqual(unit._resolve_policy(), (self.rule, 0))
        unit.override_enabled = False
        self.assertEqual(unit.effective_minutes, 120)
        self.rule.active = False
        self.assertEqual(unit.effective_minutes, 60)
        self.assertEqual(unit.rule_id, self.default)

    @mute_logger("odoo.sql_db")
    def test_14_15_durations(self):
        with self.assertRaises(CheckViolation):
            self.Equipment.create(dict(self.values, override_minutes=-1))
        with self.assertRaises(CheckViolation):
            self.Rule.create(dict(name="Invalid", minutes=-1, product_id=self.camera.id))
        for rule in (self.default, self.rule):
            with self.assertRaises((UniqueViolation, ValidationError)):
                rule.copy()
        self.rule.minutes = 0
        self.assertEqual(self.Equipment.create(self.values).effective_minutes, 0)

    def test_16_18_checklist(self):
        items = self.template.item_ids.search([("template_id", "=", self.template.id)])
        self.assertEqual(items.mapped("name"), ["Clean", "Inspect lens"])
        self.assertEqual(items.mapped("mandatory"), [False, True])
        foreign = self.Template.create(dict(name="Other", company_id=self.b.id))
        with self.assertRaises(UserError):
            self.rule.template_id = foreign
        with self.assertRaises(UserError):
            items[0].template_id = foreign

    def test_19_20_locations(self):
        self.settings._validate_locations()
        for location in (self.ready, self.wa.view_location_id, self.wb.lot_stock_id):
            with self.assertRaises(UserError):
                self.settings.custody_id = location

    def test_21_22_initial(self):
        def counts():
            return [self.env[m].search_count([]) for m in ("stock.quant", "stock.move", "stock.move.line")]
        before = counts()
        unit = self.Equipment.create(self.values)
        self.assertEqual(unit.readiness, "unverified")
        self.assertFalse(unit.enrolled)
        self.assertEqual(counts(), before)

    def test_23_24_read_only(self):
        unit = self.Equipment.create(self.values)
        for role in (self.user, self.technician):
            for rec in (unit, self.rule, self.template, self.template.item_ids, self.settings):
                restricted = self.as_role(rec, role)
                self.assertTrue(restricted.read())
                for operation in ("create", "write", "unlink"):
                    with self.assertRaises(AccessError):
                        restricted.check_access(operation)
            with self.assertRaises(AccessError):
                self.as_role(unit, role).write({"name": "Changed"})

    def test_25_manager(self):
        unit = self.as_role(self.Equipment, self.manager).create(self.values)
        unit.write(self.override)
        self.assertEqual(unit.effective_minutes, 35)
        self.as_role(self.rule, self.manager).minutes = 55
        self.as_role(self.template, self.manager).name = "Changed"
        self.as_role(self.settings, self.manager).write(dict(ready_id=self.prep.id, preparation_id=self.ready.id))
        with self.assertRaises(AccessError):
            unit.unlink()
        with self.assertRaises(AccessError):
            self.as_role(self.wa, self.manager).check_access("write")

    def test_26_outsider(self):
        for model in (self.Equipment, self.Rule, self.Template, self.template.item_ids, self.Settings):
            with self.assertRaises(AccessError):
                self.as_role(model, self.outsider).search([])

    def test_27_isolation(self):
        foreign = self.Equipment.create(dict(self.values, company_id=self.b.id,
                                             warehouse_id=self.wb.id, lot_id=self.foreign.id))
        restricted = self.as_role(foreign, self.manager)
        self.assertFalse(restricted.search([("id", "=", foreign.id)]))
        with self.assertRaises(AccessError):
            restricted.read(["name"])
        with self.assertRaises(AccessError):
            restricted.with_context(allowed_company_ids=self.b.ids).search([])
        with self.assertRaises(AccessError):
            restricted.write({"active": False})

    def test_28_30_protection(self):
        model = self.as_role(self.Equipment, self.manager).with_context(import_file=True, bypass=True)
        unit = model.with_context(default_readiness="ready", default_enrolled=True).create(self.values)
        self.assertEqual(unit.readiness, "unverified")
        self.assertFalse(unit.enrolled)
        for key, value in dict(readiness="ready", enrolled=True, hold_reason="x", reference="X").items():
            with self.assertRaises(AccessError):
                unit.write({key: value})
            with self.assertRaises(AccessError):
                model.create(dict(self.values, **{key: value}))
        for key, val in dict(product_id=self.camera.id, lot_id=self.other.id, company_id=self.b.id).items():
            with self.assertRaises(UserError):
                unit.write({key: val})

    def test_31_views(self):
        for key in ("equipment", "template", "rule", "warehouse"):
            menu = self.env.ref(f"{MODULE}.menu_{key}")
            action = self.env.ref(f"{MODULE}.action_{key}")
            self.assertEqual(menu.action, action)
            for kind in ("form", "list", "search"):
                view = self.as_role(self.env[action.res_model], self.manager).get_view(view_type=kind)
                self.assertTrue(view["arch"])

    def test_32_tracking(self):
        model = self.Equipment.with_context(tracking_disable=False, mail_notrack=False)
        unit = model.create(self.values)
        self.cr.flush()
        unit.write(self.override)
        self.env.flush_all()
        self.cr.flush()
        bodies = " ".join(unit.message_ids.filtered(lambda m: m.message_type == "tracking").mapped("body"))
        self.assertIn("Override (minutes)", bodies)
        self.assertIn("35", bodies)

    def test_09_reverse_identity(self):
        unit = self.Equipment.create(self.values)
        unit.active = False
        with self.assertRaises(ValidationError):
            self.serial.name = "Renamed"
        with self.assertRaises(UserError):
            self.projector.product_tmpl_id.tracking = "lot"
        self.other.name = "Unmanaged"

    def test_35_sale_and_inventory(self):
        if "sale.order" not in self.env or "picking_ids" not in self.env["sale.order"]._fields:
            self.skipTest("Install sale_stock for the optional integration smoke test")
        product = self.env["product.product"].create(dict(name="Ordinary goods", is_storable=True))
        order = self.env["sale.order"].create(dict(
            partner_id=self.b.partner_id.id, warehouse_id=self.wa.id,
            order_line=[Command.create(dict(product_id=product.id, product_uom_qty=1, price_unit=10))]))
        order.action_confirm()
        picking = order.picking_ids
        picking.ensure_one()
        picking.move_ids.quantity = 1
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(self.Equipment.search([("product_id", "=", product.id)]))


    def test_10_batch_policy(self):
        other = self.Equipment.create(dict(self.values, company_id=self.b.id,
                                           lot_id=self.foreign.id, warehouse_id=self.wb.id))
        local = self.Equipment.create(self.values)
        self.assertEqual((local | other).mapped("effective_minutes"), [120, 0])
        self.assertFalse(other.rule_id)
        rule = self.Rule.create(dict(company_id=self.b.id, name="B default", minutes=33))
        self.assertEqual(other.effective_minutes, 33)
        rule.unlink()
        self.assertEqual(other.effective_minutes, 0)

    def test_25_serial_scope(self):
        lots = self.as_role(self.serial, self.manager)
        lots.check_access("read")
        with self.assertRaises(AccessError):
            lots.check_access("write")
        with self.assertRaises(AccessError):
            self.as_role(self.foreign, self.manager).check_access("read")

    def test_27_related_isolation(self):
        foreign = self.Template.create(dict(company_id=self.b.id, name="Private"))
        item = self.env["gt.rental.checklist.item"].create(dict(
            company_id=self.b.id, template_id=foreign.id, name="Private item"))
        rule = self.Rule.create(dict(company_id=self.b.id, name="Private", minutes=5))
        for rec in (foreign, item, rule):
            restricted = self.as_role(rec, self.manager)
            self.assertFalse(restricted.search([("id", "=", rec.id)]))
            with self.assertRaises(AccessError):
                restricted.read(["name"])

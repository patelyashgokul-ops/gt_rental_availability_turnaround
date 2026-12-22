from odoo import Command
from odoo.tests.common import TransactionCase, new_test_user

MODULE = "gt_rental_availability_turnaround"


class RentalCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a, cls.b = cls.env["res.company"].create([{"name": "Rental A"}, {"name": "Rental B"}])
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.a.id, cls.b.id]))
        cls.Equipment = cls.env["gt.rental.equipment"]
        cls.Rule = cls.env["gt.rental.turnaround.rule"]
        cls.Template = cls.env["gt.rental.checklist.template"]
        cls.Settings = cls.env["gt.rental.warehouse"]
        cls.wa, cls.wb = [cls.env["stock.warehouse"].search([("company_id", "=", c.id)], limit=1)
                          for c in (cls.a, cls.b)]
        cls.ready, cls.custody, cls.prep = cls.env["stock.location"].create([
            dict(name=name, location_id=cls.wa.view_location_id.id, company_id=cls.a.id)
            for name in ("Ready", "Custody", "Preparation")])
        cls.settings = cls.Settings.create(dict(warehouse_id=cls.wa.id, ready_id=cls.ready.id,
                                                custody_id=cls.custody.id, preparation_id=cls.prep.id))
        cls.projector, cls.camera = cls.env["product.product"].create([
            dict(name=name, is_storable=True, tracking="serial") for name in ("Projector", "Camera")])
        cls.serial, cls.other, cls.foreign = cls.env["stock.lot"].create([
            dict(name=name, product_id=p.id, company_id=c.id)
            for name, p, c in [("P1", cls.projector, cls.a), ("C1", cls.camera, cls.a),
                               ("P2", cls.projector, cls.b)]])
        cls.values = dict(name="Projector A", company_id=cls.a.id, warehouse_id=cls.wa.id,
                          product_id=cls.projector.id, lot_id=cls.serial.id)
        cls.invalid = dict(cls.values, lot_id=cls.other.id)
        cls.override = dict(override_enabled=True, override_minutes=35)
        cls.template = cls.Template.create(dict(name="Projector Preparation", item_ids=[
            Command.create(dict(sequence=20, name="Inspect lens", result_type="pass")),
            Command.create(dict(sequence=10, name="Clean", mandatory=False))]))
        cls.default = cls.Rule.create(dict(name="Default", minutes=60))
        cls.rule = cls.Rule.create(dict(name="Projector", product_id=cls.projector.id,
                                        minutes=120, template_id=cls.template.id))
        for role in ("user", "technician", "manager", "outsider"):
            group = "base.group_user" if role == "outsider" else f"{MODULE}.group_{role}"
            user = new_test_user(cls.env, login="gt155_" + role, groups=group,
                                 company_id=cls.a.id, company_ids=[Command.set(cls.a.ids)])
            setattr(cls, role, user)

    def as_role(self, records, role):
        return records.with_user(role).with_context(allowed_company_ids=self.a.ids)

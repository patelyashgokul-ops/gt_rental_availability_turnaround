from datetime import datetime, timedelta
from unittest.mock import patch

from psycopg2 import IntegrityError

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import mute_logger

from .common import MODULE, RentalCase

ERRORS = (ValidationError, AccessError, IntegrityError)


class TestBooking(RentalCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.B = cls.env["gt.rental.booking"]
        cls.plan = cls.env["gt.rental.planning"]
        cls.start = fields.Datetime.now() + timedelta(days=3)
        cls.data = dict(company_id=cls.a.id, warehouse_id=cls.wa.id, partner_id=cls.a.partner_id.id,
                        pickup_at=cls.start, return_at=cls.start + timedelta(hours=3), acknowledged=True)
        cls.unit = cls.Equipment.create(cls.values)
        lot = cls.serial.copy({"name": "Alternative"})
        cls.alt = cls.Equipment.create(dict(cls.values, name="Alternative", lot_id=lot.id))
        for e in cls.unit | cls.alt:
            cls.env["stock.quant"]._update_available_quantity(e.product_id, cls.ready, 1, lot_id=e.lot_id)
        (cls.unit | cls.alt).action_enroll()

    def book(self, *units, **vals):
        data = dict(self.data, line_ids=[Command.create(dict(equipment_id=e.id)) for e in units])
        return self.B.create({**data, **vals})

    def reject(self, fn, *args, **kwargs):
        with self.assertRaises(ERRORS), mute_logger("odoo.sql_db"), self.cr.savepoint():
            fn(*args, **kwargs)
            self.env.flush_all()

    def test_01_11_drafts(self):
        a = self.book()
        b = self.book(self.unit, self.alt)
        self.assertEqual(a.state, "draft")
        self.assertNotEqual(a.name, b.name)
        self.assertEqual(b.equipment_count, 2)
        self.reject(self.book, partner_id=False)
        self.reject(a.action_confirm)
        for hours in (0, -1):
            self.reject(self.book, return_at=self.start + timedelta(hours=hours))
        self.reject(self.book(self.unit, pickup_at=self.start - timedelta(days=6),
                              return_at=self.start - timedelta(days=5)).action_confirm)
        self.reject(self.book, self.unit, self.unit)
        self.reject(self.book, self.unit, warehouse_id=self.wb.id)
        foreign = self.Equipment.create(dict(self.values, company_id=self.b.id, warehouse_id=self.wb.id,
                                             lot_id=self.foreign.id))
        self.reject(self.book, foreign)

    def test_12_26_intervals(self):
        b = self.book(self.unit)
        self.assertEqual(b.line_ids.minutes, 120)
        self.unit.write(dict(override_enabled=True, override_minutes=0))
        self.assertEqual(b.line_ids.minutes, 0)
        self.unit.override_enabled = False
        self.assertEqual(b.line_ids.status, "CONDITIONAL")
        b.action_confirm()
        for left, right, code in [(1, 6, "RESERVATION_CONFLICT"), (4, 7, "TURNAROUND_CONFLICT"),
                                  (-3, -1, "TURNAROUND_CONFLICT"), (5, 8, "CONDITIONAL"),
                                  (0, 3, "RESERVATION_CONFLICT"), (1, 2, "RESERVATION_CONFLICT"),
                                  (-48, 72, "RESERVATION_CONFLICT"), (-4, -2, "CONDITIONAL")]:
            r = self.plan._evaluate(self.unit, self.start + timedelta(hours=left),
                                    self.start + timedelta(hours=right))[self.unit.id]
            self.assertEqual(r["code"], code)
        utc = datetime(2030, 3, 10, 6, 30)
        end = self.plan._end(utc - timedelta(days=1), utc, 120)
        local = lambda d: fields.Datetime.context_timestamp(self.unit.with_context(tz="America/New_York"), d)
        self.assertEqual((local(utc).hour, local(end).hour), (1, 4))
        self.assertEqual(self.plan._end(utc, datetime(2032, 2, 28, 23), 60).day, 29)
        self.reject(self.plan._end, utc, datetime.max, 1)

    def test_27_32_eligibility(self):
        b = self.book(self.unit, acknowledged=False)
        self.reject(b.action_confirm)
        self.assertEqual(self.unit.readiness, "unverified")
        self.assertTrue(self.unit.enrolled_at)
        self.assertEqual(b.state, "draft")
        self.unit.active = False
        self.reject(b.action_confirm)
        self.unit.active = True
        for state in ("hold", "retired", "rent"):
            with self.cr.savepoint():
                self.cr.execute("UPDATE gt_rental_equipment SET readiness=%s WHERE id=%s", (state, self.unit.id))
                self.unit.invalidate_recordset()
                self.reject(self.book(self.unit).action_confirm)
        camera = self.Equipment.create(dict(self.values, product_id=self.camera.id, lot_id=self.other.id))
        self.reject(camera.action_enroll)
        self.reject(self.book(camera).action_confirm)

    def test_33_43_snapshots(self):
        b = self.book(self.unit)
        moves = self.env["stock.move"].search_count([])
        b.action_confirm()
        line = b.line_ids
        self.assertEqual(line.snapshot["policy"]["items"][0]["label"], "Clean")
        self.assertEqual(line.blocked_end, self.start + timedelta(hours=5))
        self.rule.minutes = 180
        stamp = b.confirmed_at
        b.action_confirm()
        self.assertEqual((line.minutes, b.confirmed_by, b.confirmed_at), (120, self.env.user, stamp))
        c = self.book(self.alt, self.unit)
        self.assertEqual(c.line_ids[0].minutes, 180)
        self.reject(c.action_confirm)
        self.assertFalse(any(c.line_ids.mapped("snapshot")))
        x, y = self.book(self.alt), self.book(self.alt)
        self.reject((x | y).action_confirm)
        self.assertEqual((x.state, y.state), ("draft", "draft"))
        self.assertEqual(self.env["stock.move"].search_count([]), moves)
        self.assertEqual(self.unit.readiness, "unverified")

    def test_47_49_rollback(self):
        b = self.book(self.unit)
        self.assertEqual(b.line_ids.status, "CONDITIONAL")
        c = self.book(self.unit)
        with self.assertRaises(RuntimeError), self.cr.savepoint():
            c.action_confirm()
            raise RuntimeError()
        self.assertFalse(c.line_ids.snapshot)
        c.action_confirm()
        self.reject(b.action_confirm)

    def test_50_57_cancel(self):
        self.as_role(self.book(), self.user).action_cancel("Wrong date")
        b = self.book(self.unit)
        b.action_confirm()
        self.reject(b.action_cancel, " ")
        self.reject(self.as_role(b, self.user).action_cancel, "Changed plans")
        with patch.object(fields.Datetime, "now", return_value=b.return_at + timedelta(hours=1)):
            self.reject(b.action_cancel, "Passed pickup")
            self.assertEqual(self.plan._evaluate(self.unit, b.return_at + timedelta(days=1),
                             b.return_at + timedelta(days=2))[self.unit.id]["code"], "PHYSICAL_STATUS_UNKNOWN")
        self.as_role(b, self.manager).action_cancel("Changed plans")
        b.action_cancel("Other reason")
        self.assertEqual(b.cancellation_reason, "Changed plans")
        self.assertTrue(b.line_ids.snapshot)
        self.book(self.unit).action_confirm()

    def test_58_70_security(self):
        self.reject(self.as_role(self.B, self.technician).create, self.data)
        self.reject(self.as_role(self.B, self.outsider).create, self.data)
        b = self.as_role(self.B, self.user).create(dict(self.data, line_ids=[Command.create(dict(equipment_id=self.unit.id))]))
        self.reject(self.as_role(b, self.technician).action_confirm)
        self.assertEqual(self.as_role(b, self.technician).state, "draft")
        self.reject(b.with_context(force=True).write, {"state": "confirmed"})
        b.action_confirm()
        for vals in [dict(pickup_at=self.start), dict(line_ids=[Command.clear()]), dict(confirmed_by=False)]:
            self.reject(b.write, vals)
        self.reject(b.line_ids.write, dict(equipment_id=self.alt.id))
        self.reject(b.line_ids.write, dict(snapshot={}))
        self.reject(b.line_ids.unlink)
        self.reject(b.line_ids.create, dict(booking_id=b.id, equipment_id=self.alt.id))
        foreign = self.book(company_id=self.b.id, warehouse_id=self.wb.id, partner_id=self.b.partner_id.id)
        self.assertFalse(self.as_role(foreign, self.user).has_access("read"))
        draft = self.B.with_context(default_state="confirmed", default_confirmed_by=self.user.id).create(self.data)
        self.assertFalse(draft.confirmed_by)
        self.assertEqual(draft.state, "draft")

    def test_71_72_hidden(self):
        b = self.book(self.unit)
        b.action_confirm()
        self.env["ir.access"].create(dict(name="Hide test booking", model_id=self.env["ir.model"]._get_id(self.B._name),
            operation="r", domain=str([("id", "!=", b.id)])))
        self.assertFalse(self.as_role(b, self.user).has_access("read"))
        r = self.as_role(self.plan, self.user)._evaluate(self.as_role(self.unit, self.user),
                                                        b.pickup_at, b.return_at)[self.unit.id]
        self.assertEqual(r["code"], "RESERVATION_CONFLICT")
        self.assertFalse(r["booking"])
        self.assertNotIn(b.partner_id.name, r["reason"])

    def test_73_74_sales(self):
        order = self.env["sale.order"].create(dict(partner_id=self.a.partner_id.id, warehouse_id=self.wa.id))
        self.book(self.unit, sale_id=order.id).action_confirm()
        self.reject(self.book, sale_id=order.id, company_id=self.b.id, warehouse_id=self.wb.id,
                    partner_id=self.b.partner_id.id)
        self.assertEqual(order.state, "draft")
        other = self.env["res.partner"].create({"name": "Unrelated customer"})
        self.reject(order.write, {"partner_id": other.id})
        self.reject(self.book, partner_id=other.id, sale_id=order.id)

    def test_enrollment_scope_and_custody(self):
        camera = self.Equipment.create(dict(self.values, product_id=self.camera.id, lot_id=self.other.id))
        quant = self.env["stock.quant"]
        quant._update_available_quantity(self.camera, self.ready, 1, lot_id=self.other)
        self.reject(self.as_role(camera, self.user).action_enroll)
        self.as_role(camera, self.manager).action_enroll()
        self.assertEqual(camera.enrolled_by, self.manager)
        b = self.book(camera)
        b.action_confirm()
        quant._update_available_quantity(self.camera, self.ready, -1, lot_id=self.other)
        quant._update_available_quantity(self.camera, self.custody, 1, lot_id=self.other)
        self.reject(b.action_cancel, "Awaiting customer")
        self.assertEqual(b.state, "confirmed")

    def test_workspace_scope(self):
        other = self.Equipment.create(dict(self.values, product_id=self.camera.id, lot_id=self.other.id))
        foreign = self.Equipment.create(dict(self.values, company_id=self.b.id, warehouse_id=self.wb.id,
                                             lot_id=self.foreign.id))
        wh = self.env["stock.warehouse"].create(dict(name="Annex", code="ANN", company_id=self.a.id))
        annex = self.Equipment.create(dict(self.values, warehouse_id=wh.id,
                                          lot_id=self.serial.copy({"name": "Annex serial"}).id))
        self.reject(self.book, annex)
        b = self.book(self.unit)
        b.action_confirm()
        draft = self.book()
        workspace = self.as_role(self.env["gt.rental.check"], self.user)
        check = workspace.with_context(**draft.action_check()["context"]).create({"equipment_id": self.unit.id})
        check.action_search()
        self.assertFalse(check.result_ids.equipment_id & (annex | foreign | other))
        check.result_ids.filtered(lambda r: r.equipment_id == self.unit).selected = True
        self.reject(check.action_add)
        self.assertFalse(draft.line_ids)
        self.reject(self.as_role(check, self.technician).action_add)

    def test_protected_commands(self):
        b = self.book(self.unit)
        b.action_confirm()
        draft = self.book()
        self.reject(draft.write, {"line_ids": [Command.link(b.line_ids.id)]})
        self.reject(b.line_ids.write, {"booking_id": draft.id})
        self.reject(b.with_context(import_file=True).write, {"state": "draft"})
        self.reject(self.as_role(b, self.manager).line_ids.unlink)
        self.reject(self.as_role(self.book(self.unit), self.manager).action_confirm)
        self.assertEqual(b.line_ids.equipment_id, self.unit)

    def test_76_82_ui(self):
        b = self.book(self.unit)
        b.action_confirm()
        draft = b.copy()
        self.assertEqual(draft.state, "draft")
        self.assertFalse(draft.line_ids.snapshot)
        self.assertNotEqual(b.name, draft.name)
        check = self.env["gt.rental.check"].with_context(**draft.action_check()["context"]).create(
            {"equipment_id": self.unit.id})
        check.action_search()
        possible = check.result_ids.filtered(lambda r: r.status == "CONDITIONAL")
        self.assertEqual(possible.equipment_id, self.alt)
        possible.selected = True
        check.action_add()
        self.assertEqual(len(draft.line_ids), 2)
        self.assertEqual(b.line_ids.pickup_at, b.pickup_at)
        self.reject(b.line_ids.write, {"return_at": self.start})
        for key in ("pickup", "blocked", "upcoming", "booking", "check"):
            self.assertTrue(self.env.ref(MODULE + ".action_" + key))


    def test_archive_confirmed_unit(self):
        booking = self.book(self.unit)
        booking.action_confirm()
        self.reject(self.as_role(self.unit | self.alt, self.manager).write, {"active": False})
        self.assertTrue(self.unit.active and self.alt.active)
        self.assertEqual(booking.state, "confirmed")
        booking.action_cancel("Customer withdrew")
        self.unit.active = False
        self.assertFalse(self.unit.active)

    def test_expired_availability_and_year_boundary(self):
        start = fields.Datetime.now() - timedelta(days=2)
        check = self.env["gt.rental.check"].create(dict(company_id=self.a.id, warehouse_id=self.wa.id,
            pickup_at=start, return_at=start + timedelta(hours=1)))
        self.reject(check.action_search)
        self.assertEqual(self.plan._end(datetime(2030, 12, 30), datetime(2030, 12, 31, 23), 120),
                         datetime(2031, 1, 1, 1))

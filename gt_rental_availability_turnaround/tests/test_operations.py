from datetime import timedelta
from unittest.mock import patch

from odoo.tools.binary import BinaryBytes
from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError

from .common import RentalCase, MODULE


class OperationalCase(RentalCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for user in (cls.user, cls.manager):
            user.write({"group_ids": [Command.link(cls.env.ref("stock.group_stock_user").id)]})
        cls.wa.int_type_id.active = True
        cls.plan = cls.env["gt.rental.planning"]
        cls.now = fields.Datetime.now()
        cls.unit = cls.Equipment.create(cls.values)
        cls.alt = cls.Equipment.create(dict(cls.values, name="Second", lot_id=cls.serial.copy({"name":"P3"}).id))
        for u in cls.unit | cls.alt:
            cls.env["stock.quant"]._update_available_quantity(u.product_id, cls.ready, 1, lot_id=u.lot_id)
            u.action_enroll()

    def book(self, units=None, offset=-1, duration=2, confirm=True):
        start = self.now + timedelta(hours=offset)
        b = self.env["gt.rental.booking"].create(dict(company_id=self.a.id, warehouse_id=self.wa.id,
            partner_id=self.a.partner_id.id, pickup_at=start, return_at=start+timedelta(hours=duration),
            acknowledged=True, line_ids=[Command.create(dict(equipment_id=u.id)) for u in units or self.unit]))
        if confirm:
            b.action_confirm()
        return self.as_role(b, self.user)

    def reject(self, fn, *args):
        with self.assertRaises((AccessError, ValidationError)), self.cr.savepoint():
            fn(*args)

    def start(self, u):
        self.as_role(u, self.manager).action_opening()
        task = self.as_role(u.task_id, self.technician)
        task.action_start()
        return task

    def submit(self, task):
        for row in task._current():
            row.action_result("pass" if row.mandatory else "na")
        task.action_submit()
        return self.as_role(task, self.manager)

    def ready_units(self, units=None):
        for u in units or self.unit:
            self.submit(self.start(u)).action_approve("Inspected immediately")

    def position(self, u, loc):
        quants = self.env["stock.quant"].search([("lot_id", "=", u.lot_id.id), ("quantity", "!=", 0)])
        self.assertEqual((quants.location_id, quants.quantity, quants.reserved_quantity, quants.company_id),
                         (loc, 1, 0, self.a))


class TestOperations(OperationalCase):
    def test_01_06_opening_48_61_hold(self):
        u = self.unit
        count = self.env["stock.move"].search_count([])
        t = self.start(u)
        self.assertFalse(t.returned_at or t.line_id)
        self.reject(t.action_submit)
        item = t.check_ids.filtered("mandatory")
        self.reject(item.action_result, "na")
        item.action_result("fail", "Broken lens", BinaryBytes(b"abc"))
        self.assertEqual(u.readiness, "hold")
        self.reject(self.book)
        manager = self.as_role(t, self.manager)
        self.reject(manager.action_approve, "Override")
        self.reject(t.action_correct, "New lens")
        manager.action_correct("Installed new lens")
        self.reject(item.action_result, "pass")
        self.submit(t)
        self.reject(t.action_approve, "Complete")
        self.reject(manager.action_approve)
        manager.action_approve("Passed on second attempt")
        self.reject(manager.action_approve, "Repeated")
        self.assertEqual((u.readiness, item.result, bytes(item.evidence)), ("ready", "fail", b"abc"))
        self.assertEqual(self.env["stock.move"].search_count([]), count)
        self.assertTrue({"failed","held","corrective","reinspected","early","opening"} <= set(t.event_ids.mapped("kind")))

    def test_07_10_21_46_63_77_83_84_cycle(self):
        units = self.unit | self.alt
        self.ready_units(units)
        b = self.book(units)
        first, second = b.line_ids
        snapshot = first.snapshot
        self.template.item_ids.filtered("mandatory").name = "Check cable"
        accounts = self.env["account.move"].search_count([])
        b.action_pickup()
        self.reject(b.action_pickup)
        self.reject(b.action_cancel, "No longer needed")
        self.assertEqual((b.state, first.picked_by, self.unit.customer_id), ("rent", self.user, b.partner_id))
        self.position(self.unit, self.custody)
        b.action_return(first.ids, "good")
        self.reject(b.action_return, first.ids, "good")
        self.assertEqual((b.state, second.execution, first.returned_by), ("partial","rent", self.user))
        self.assertEqual(first.late_minutes, 0)
        self.assertEqual(first.actual_estimate, first.returned_at + timedelta(minutes=120))
        self.position(self.unit, self.prep)
        self.assertEqual(first.task_id.policy, snapshot["policy"])
        self.assertIn("Inspect lens", first.task_id.check_ids.mapped("label"))
        self.assertIn("Check cable", first.task_id.check_ids.mapped("label"))
        self.reject(self.book)
        for line in (first, second):
            if line == second:
                b.action_return(second.ids, "damaged", "Loose fitting")
                self.assertEqual((b.state, self.alt.readiness), ("returned","hold"))
                self.as_role(line.task_id, self.manager).action_correct("Fitting replaced")
            t = self.as_role(line.task_id, self.technician)
            if t.state == "pending":
                t.action_start()
            self.submit(t).action_approve("Passed all tests")
            self.position(line.equipment_id, self.ready)
            self.assertEqual(line.execution, "completed")
            self.assertTrue(t.started_at <= t.submitted_at <= t.approved_at)
            for ml, start, stop in [(line.pickup_ml_id,self.ready,self.custody),
                                    (line.return_ml_id,self.custody,self.prep),
                                    (t.release_ml_id,self.prep,self.ready)]:
                self.assertEqual((ml.lot_id, ml.location_id, ml.location_dest_id, ml.quantity),
                                 (line.equipment_id.lot_id, start, stop, 1))
                self.assertEqual([ml.state,ml.move_id.state,ml.picking_id.state], ["done"]*3)
            if line == first:
                self.assertEqual(b.state,"partial")
                self.book(offset=0)
                self.reject(self.book, self.unit, 0)
        self.assertEqual(b.state, "completed")
        self.assertEqual(first.snapshot, snapshot)
        self.assertEqual(len(b.line_ids.task_id), 2)
        self.assertEqual(len(b.action_transfers()["domain"][0][2]), 6)
        self.assertEqual(self.env["account.move"].search_count([]), accounts)
        self.assertEqual(b.action_tasks()["res_model"], "gt.rental.turnaround")

    def test_11_23_85_94_atomic(self):
        b = self.book(self.unit | self.alt, confirm=False)
        self.reject(b.action_pickup)
        self.reject(b.action_return, b.line_ids.ids, "good")
        b.action_confirm()
        self.reject(b.action_pickup)
        self.ready_units(self.unit | self.alt)
        future = self.book(offset=6)
        self.reject(future.action_pickup)
        self.as_role(future, self.manager).action_cancel("Release space")
        self.reject(future.action_pickup)
        with patch.object(fields.Datetime, "now", return_value=b.return_at):
            self.reject(b.action_pickup)
        with patch.object(type(self.env["stock.picking"]), "button_validate", return_value={"type":"wizard"}):
            with self.assertRaises(ValidationError):
                b.action_pickup()
        q = self.env["stock.quant"]
        q._update_available_quantity(self.projector, self.ready, -1, lot_id=self.alt.lot_id)
        with self.assertRaises(ValidationError):
            b.action_pickup()
        self.position(self.unit, self.ready)
        self.assertFalse(b.line_ids.pickup_ml_id)
        self.assertEqual(b.state, "confirmed")

    def test_36_42_70_75_late(self):
        self.ready_units()
        b = self.book()
        other = self.book(offset=3)
        b.action_pickup()
        self.reject(b.action_return, other.line_ids.ids, "good")
        with patch.object(fields.Datetime, "now", return_value=other.pickup_at):
            self.reject(self.book, self.unit, 10)
            b.with_context(tz="America/New_York").action_return(b.line_ids.ids,"good")
            self.assertEqual(b.line_ids.late_minutes,120)
            self.assertEqual(other.state,"confirmed")
            self.reject(other.action_pickup)
            self.assertEqual(b.line_ids.actual_estimate, other.return_at)
        with patch.object(fields.Datetime, "now", return_value=other.return_at):
            self.assertEqual(self.plan._evaluate(self.unit, other.return_at, other.return_at+timedelta(hours=1))
                             [self.unit.id]["operational"]["unknown"], "inspection")

    def test_95_106_rights(self):
        b = self.book()
        t = self.start(self.unit)
        self.reject(self.as_role(t,self.user).action_submit)
        self.reject(self.as_role(t,self.outsider).action_start)
        self.reject(self.as_role(b,self.technician).action_pickup)
        self.reject(b.with_context(bypass=True).write, {"state":"completed"})
        self.reject(b.line_ids.write, {"picked_at":self.now})
        self.reject(self.as_role(t,self.manager).write, {"state":"done"})
        self.reject(t.check_ids.write, {"result":"pass"})
        self.reject(t.event_ids.unlink)
        self.reject(t.event_ids.write, {"reason":"edit"})
        self.reject(self.as_role(t.check_ids,self.outsider).read, ["evidence"])
        self.reject(t.with_context(allowed_company_ids=self.b.ids).with_user(self.user).read, ["state"])


    def test_18_20_62_78_82_stock_protection(self):
        task = self.submit(self.start(self.unit))
        m = self.env["stock.move"].create(dict(product_id=self.projector.id, product_uom_qty=1,
            uom_id=self.projector.uom_id.id, location_id=self.ready.id, location_dest_id=self.custody.id,
            company_id=self.a.id, origin="Fake rental"))
        m._action_confirm()
        m._do_unreserve()
        self.assertEqual(m._update_reserved_quantity(1,self.ready,lot_id=self.serial),1)
        self.reject(task.action_approve, "Ready early")
        self.unit.action_reconcile()
        self.assertTrue(self.unit.discrepancy)
        m.picked = True
        self.reject(m.with_context(rental=True, bypass=True)._action_done)
        m.picked = False
        m._do_unreserve()
        self.unit.action_reconcile()
        self.assertFalse(self.unit.discrepancy)
        task.action_approve("Checked after correction")
        b = self.book()
        b.action_pickup()
        self.reject(b.line_ids.pickup_ml_id.write, {"quantity":0})
        self.reject(b.line_ids.pickup_move_id.write, {"product_uom_qty":0})
        self.reject(b.line_ids.pickup_picking_id.write, {"origin":"Fake"})

    def test_37_39_40_47_67_boundaries(self):
        self.unit.write({"override_enabled":True,"override_minutes":0})
        self.ready_units()
        b = self.book()
        b.action_pickup()
        for delta in (0, 1500.5, 2880):
            with self.subTest(delta=delta), self.cr.savepoint() as sp:
                with patch.object(fields.Datetime, "now", return_value=b.return_at+timedelta(minutes=delta)):
                    b.with_context(tz="America/New_York").action_return(b.line_ids.ids,"good")
                    self.assertEqual(b.line_ids.late_minutes,delta)
                    task = b.line_ids.task_id
                    self.assertEqual(task.estimate, b.line_ids.returned_at)
                    tech = self.as_role(task,self.technician)
                    tech.action_start()
                    self.reject(tech.action_submit)
                    self.assertEqual(self.unit.readiness, "turnaround")
                sp.rollback()

    def test_107_113_views(self):
        for role, allowed in [(self.manager,True),(self.technician,False),(self.user,False)]:
            task = self.as_role(self.env["gt.rental.turnaround"],role)
            arch = task.get_view(view_type="form")["arch"]
            self.assertEqual("Approve Readiness" in arch, allowed)
            self.assertEqual("action_start" in arch, role != self.user)
        for key in ("mine","holds","verify","out","dispatch"):
            self.assertTrue(self.env.ref(MODULE+".action_"+key).domain)

    def test_02_18_19_80_81_quarantine(self):
        unit = self.unit
        q = self.env["stock.quant"]
        q._update_available_quantity(self.projector, self.ready, -1, lot_id=self.serial)
        self.reject(unit.action_opening)
        q._update_available_quantity(self.projector, self.wa.lot_stock_id, 1, lot_id=self.serial)
        self.reject(unit.action_opening)
        self.reject(self.as_role(unit,self.user).action_reconcile)
        manager = self.as_role(unit,self.manager)
        manager.action_reconcile()
        self.reject(self.book)
        manager.action_restore_location()
        self.position(unit,self.ready)
        self.assertEqual(unit.readiness, "unverified")
        self.assertFalse(unit.discrepancy)
        self.assertTrue(unit.event_ids.filtered(lambda e: e.kind == "reconciled").movement_id)
        self.reject(manager.action_restore_location)

    def test_assignment_and_wizard(self):
        self.unit.action_opening()
        task = self.as_role(self.unit.task_id, self.manager)
        self.reject(task.action_assign,self.user.id)
        task.action_assign(self.technician.id)
        tech = self.as_role(task,self.technician)
        tech.action_start()
        wizard = self.env["gt.rental.operation"]
        for line in tech.check_ids:
            self.as_role(wizard,self.technician).create(dict(
                mode="result",check_id=line.id,company_id=self.a.id,result="pass")).action_apply()
        tech.action_submit()
        task.action_approve("Passed all tests")
        b = self.book()
        b.action_pickup()
        defaults = self.as_role(wizard,self.user).with_context(default_mode="return",
            default_booking_id=b.id).default_get(["mode","booking_id","line_ids"])
        self.assertEqual(defaults["line_ids"], [Command.set(b.line_ids.ids)])
        self.as_role(wizard,self.user).create(dict(mode="return",company_id=self.a.id,
            booking_id=b.id,line_ids=[Command.set(b.line_ids.ids)],condition="good")).action_apply()
        self.assertEqual(b.state,"returned")

    def test_held_pickup_and_adjustment(self):
        b = self.book()
        t = self.start(self.unit)
        t.action_fail("Lamp damage")
        self.reject(b.action_pickup)
        self.assertEqual(b.state, "confirmed")
        q = self.env["stock.quant"].search([("lot_id","=",self.serial.id),("location_id","=",self.ready.id)])
        self.reject(self.as_role(q,self.manager).write, {"quantity":0})
        self.reject(self.as_role(q,self.manager).with_context(default_quantity=1).create,
                    dict(lot_id=self.serial.id,product_id=self.projector.id,location_id=self.ready.id))
        q.with_context(inventory_mode=True).inventory_quantity = 0
        self.reject(q._apply_inventory)
        self.position(self.unit,self.ready)

    def test_03_15_20_26_27_59_99_104(self):
        self.reject(self.Equipment.create, self.invalid)
        self.ready_units()
        booking = self.book()
        self.reject(booking.action_return, booking.line_ids.ids, "good")
        self.reject(self.as_role(booking,self.outsider).action_pickup)
        quant = self.env["stock.quant"]
        quant._update_available_quantity(self.projector,self.ready,-1,lot_id=self.serial)
        quant._update_available_quantity(self.projector,self.wa.lot_stock_id,1,lot_id=self.serial)
        self.reject(booking.action_pickup)
        quant._update_available_quantity(self.projector,self.wa.lot_stock_id,-1,lot_id=self.serial)
        quant._update_available_quantity(self.projector,self.ready,1,lot_id=self.serial)
        move = self.env["stock.move"].create(dict(product_id=self.projector.id,product_uom_qty=1,
            uom_id=self.projector.uom_id.id,location_id=self.ready.id,location_dest_id=self.prep.id,
            company_id=self.a.id))
        move._action_confirm()
        move._do_unreserve()
        self.assertEqual(move._update_reserved_quantity(1,self.ready,lot_id=self.serial),1)
        self.reject(booking.action_pickup)
        move._do_unreserve()
        booking.action_pickup()
        self.reject(booking.action_return, self.book(self.alt).line_ids.ids, "good")
        booking.action_return(booking.line_ids.ids,"good")
        task = booking.line_ids.task_id
        self.reject(task.with_context(import_file=True).write, {"approved_at":self.now})
        self.reject(task.event_ids.with_context(import_file=True).write, {"at":self.now})
        self.reject(self.as_role(self.unit,self.manager).with_context(default_readiness="ready").write,
                    {"last_ready_at":self.now})
        self.reject(self.as_role(task,self.manager).action_approve,"Premature release")
        self.assertFalse(task.approved_at)
        self.manager.write({"company_ids":[Command.link(self.b.id)]})
        for records in (task,task.event_ids,task.check_ids,booking):
            other = records.with_user(self.manager).with_context(allowed_company_ids=self.b.ids)
            self.assertFalse(other.search([("id","in",records.ids)]))

    def test_return_failure_rolls_back_real_transfer_and_audit(self):
        self.ready_units()
        booking = self.book()
        booking.action_pickup()
        before = self.env["stock.picking"].search_count([])
        events = booking.event_ids.ids
        with patch.object(type(self.env["gt.rental.turnaround"]), "_generate",
                          side_effect=ValidationError("Injected checklist generation failure")):
            with self.assertRaisesRegex(ValidationError, "Injected"):
                booking.action_return(booking.line_ids.ids,"good")
        self.assertEqual(self.env["stock.picking"].search_count([]),before)
        self.assertEqual(booking.event_ids.ids,events)
        self.position(self.unit,self.custody)
        self.assertEqual(booking.state,"rent")
        self.assertFalse(booking.line_ids.returned_at or booking.line_ids.task_id)
        booking.action_return(booking.line_ids.ids,"good")
        self.assertEqual(booking.state,"returned")

    def test_overdue_daylight_transition_and_repeated_serial(self):
        self.ready_units()
        seen = set()
        for month,day in [(3,10),(11,3)]:
            # UTC across the 2030 New York spring gap and autumn fold.
            stamp = self.now.replace(year=2030,month=month,day=day,hour=5,minute=30,second=0)
            self.now = stamp
            with patch.object(fields.Datetime, "now", return_value=stamp):
                b = self.book()
                b.action_pickup()
            with patch.object(fields.Datetime, "now", return_value=stamp+timedelta(hours=3)):
                b.with_context(tz="America/New_York").action_return(b.line_ids.ids,"good")
                self.assertEqual((b.line_ids.rental_minutes,b.line_ids.late_minutes),(180,120))
                t = self.as_role(b.line_ids.task_id,self.technician)
                self.assertNotIn(t.id,seen)
                seen.add(t.id)
                t.action_start()
                self.submit(t).action_approve("Inspection complete")
                self.assertEqual(b.state,"completed")




    def test_three_unit_partial_completion(self):
        third = self.Equipment.create(dict(self.values, name="P-003", lot_id=self.serial.copy({"name":"P-003"}).id))
        self.env["stock.quant"]._update_available_quantity(third.product_id, self.ready, 1, lot_id=third.lot_id)
        third.action_enroll()
        units = self.unit | self.alt | third
        self.ready_units(units)
        booking = self.book(units)
        booking.action_pickup()
        first = booking.line_ids[:1]
        remaining = booking.line_ids[1:]
        booking.action_return(first.ids, "good")
        task = first.sudo().task_id
        task.action_start()
        self.submit(task).action_approve("Inspection passed")
        self.assertEqual(booking.state, "partial")
        self.position(first.sudo().equipment_id, self.ready)
        for unit in remaining.sudo().equipment_id:
            self.position(unit, self.custody)
            self.assertEqual(unit.readiness, "rent")
        booking.action_return(remaining.ids, "good")
        for task in remaining.sudo().task_id:
            task.action_start()
            self.submit(task).action_approve("Inspection passed")
        self.assertEqual(booking.state, "completed")
        self.assertEqual(len(booking.sudo().line_ids.task_id), 3)
        for unit in units:
            self.position(unit, self.ready)

    def test_return_wizard_scope_and_input(self):
        self.ready_units()
        issued = self.book()
        issued.action_pickup()
        other = self.book(self.alt, offset=6)
        wizard = self.as_role(self.env["gt.rental.operation"], self.user)
        self.reject(wizard.create, dict(mode="return", company_id=self.a.id, booking_id=issued.id,
                                        line_ids=[Command.set(other.line_ids.ids)]))
        self.reject(issued.action_return, issued.line_ids.ids, [])
        self.assertEqual(issued.state, "rent")
        self.position(self.unit, self.custody)

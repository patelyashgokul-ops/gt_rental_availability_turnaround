import csv
import io
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError

from ..models.analytics import safe_cell
from ..models.performance import occupancy, period
from .test_operations import OperationalCase


class TestAnalytics(OperationalCase):
    def setUp(self):
        super().setUp()
        self.manager.tz = "UTC"
        self.service = self.as_role(self.env["gt.rental.analytics"], self.manager)
        self.units = self.unit | self.alt

    def at(self, hours):
        return patch.object(fields.Datetime, "now", return_value=self.now + timedelta(hours=hours))

    def cards(self, filters=None):
        data = self.service.dashboard(filters or {})
        result = {c["key"]: c["count"] for c in data["cards"]}
        self.assertEqual(sum(data["distribution"].values()), result["total"])
        for key, count in result.items():
            action = self.service.drill(filters or {}, key)
            self.assertEqual(self.service.env[action["res_model"]].search_count(action["domain"]), count)
        return result

    def test_exact_fixture(self):
        self.now = datetime(2025, 2, 10, 1)
        filters = dict(period="custom", start="2025-02-10", end="2025-02-10", product=self.camera.id)
        with self.at(-5):
            units = self.Equipment.create([dict(self.values, product_id=self.camera.id, name=name,
                lot_id=self.other.copy({"name": "CAM-" + name}).id, override_enabled=True,
                override_minutes=minutes) for name, minutes in zip("ABCD", (120, 120, 60, 60))])
            for u in units:
                self.env["stock.quant"]._update_available_quantity(self.camera, self.ready, 1, lot_id=u.lot_id)
            units.action_enroll()
            self.ready_units(units)
        for u, duration, due, prep in zip(units, (6, 12, 0, 9), (6, 11.5, 1, 7.5), (1.5, 2.5, 1, 0)):
            with self.at(0):
                b = self.book(u, 0, due)
                b.action_pickup()
            with self.at(duration):
                b.action_return(b.line_ids.ids, "good")
                task = u.task_id
                task.action_start()
                self.submit(task)
            if prep:
                with self.at(duration+prep):
                    task.action_approve("Verified inspection")
        units.write(dict(override_minutes=300))
        with self.at(26):
            self.book(units[:2], 28)
            units[:2]._set(discrepancy=True)
            units[:2]._reassess()
            result = self.service.dashboard(filters)
            cards = self.cards(filters)
            self.assertEqual((cards["affected"], cards["critical"], result["unresolved"]), (1, 2, 2))
            self.assertEqual(result["distribution"]["Unverified / exception"], 2)
            reports = result["performance"]
            for name in reports:
                detail = self.service.dashboard(filters, name)
                self.assertEqual(reports[name], detail["summary"])
                self.assertEqual(detail["count"], dict(utilization=4, turnaround=3, returns=4, conflicts=0)[name])
            util = reports["utilization"]
            self.assertEqual((util["eligible"], util["actual"], util["utilization"]), (96, 27, 28.125))
            for group in ("company", "warehouse", "product", "category"):
                grouped = self.service.dashboard(filters, "utilization", 0, group)
                self.assertEqual(grouped["summary"], util)
                self.assertEqual(grouped["rows"][0][3], 28.125)
            t = reports["turnaround"]
            self.assertEqual((t["target"], t["actual"], t["variance"], t["within"], t["beyond"]), (100,100,0,2,1))
            self.assertAlmostEqual(t["rate"], 66.6667, places=4)
            self.assertEqual(t["chart"][0]["valid"], 3)
            self.assertEqual(sorted(r[-1] for r in self.service.dashboard(filters,"turnaround")["rows"]), [-30,0,30])
            r = reports["returns"]
            self.assertEqual((r["count"], r["late"], r["rate"], r["hours"], r["average"]), (4,2,50,2,60))
            self.assertEqual(self.service.dashboard(dict(filters, period="today"))["performance"]["returns"]["count"], 0)
            self.manager.write({"group_ids": [Command.link(self.env.ref("base.group_allow_export").id)]})
            for name in reports:
                detail = self.service.dashboard(filters, name)
                rows = list(csv.reader(io.StringIO(self.service.export_csv(filters, name))))
                self.assertEqual(rows[0], detail["columns"])
                self.assertEqual(rows[1:], [[str(x) for x in row] for row in detail["rows"]])

    def test_partial_overdue_recurrence(self):
        self.ready_units(self.units)
        b = self.book(self.units)
        future = self.book(offset=4)
        self.assertEqual(self.cards()["ready"], 2)
        b.action_pickup()
        self.assertEqual(self.cards()["rent"], 2)
        b.action_return(b.line_ids[1].ids, "good")
        with self.at(1):
            self.assertEqual(self.cards()["overdue"], 0)
        with self.at(1.5):
            self.units._reassess()
            self.units._reassess()
            conflict = self.as_role(future.conflict_ids, self.manager)
            conflict.action_ack()
            cards = self.cards()
            self.assertEqual((cards["rent"], cards["overdue"], cards["prep"], cards["critical"]), (1,1,1,1))
            data = self.service.dashboard({})
            self.assertEqual(data["performance"]["returns"]["count"], 1)
            for panel in data["panels"]:
                self.assertEqual(len(self.service.drill({}, panel["key"])["domain"][0][2]), panel["count"])
                self.assertLessEqual(len(panel["rows"]), 4)
            self.assertIn("Unknown", str(data["panels"][0]))
            self.assertEqual(data["performance"]["conflicts"]["detected"], 1)
            self.assertFalse(conflict.known)
            wizard = self.as_role(self.env["gt.rental.decision"], self.manager)
            wizard.create(dict(booking_id=b.id, mode="expected", reason="Revised estimate", source="Customer",
                line_id=b.line_ids[0].id, estimate=self.now+timedelta(hours=2),
                original_pickup=b.pickup_at, original_return=b.return_at)).action_apply()
        with self.at(2):
            self.units._reassess()
            self.assertEqual(conflict.episode, 2)
        with self.at(2.5):
            b.action_return(b.line_ids[0].ids, "good")
            task = self.unit.task_id
            task.action_start()
            self.submit(task).action_approve("Manager verified readiness")
            self.as_role(future, self.manager).action_cancel("Customer cancelled")
            perf = self.service.dashboard({}, "conflicts")["summary"]
            self.assertEqual((perf["detected"], perf["resolved"], perf["average"]), (2,2,15))
            self.assertIn("Forecast improved", perf["outcomes"])
            self.assertEqual(self.service.dashboard({}, "returns")["summary"]["average"], 90)
            self.assertFalse(self.service.dashboard({})["unresolved"])

    def test_coverage_and_overlap(self):
        self.now = self.unit.enrolled_at
        with self.at(1):
            self.alt.active = False
        with self.at(2):
            self.assertEqual(self.cards()["total"], 1)
            self.alt.active = True
            self.ready_units(self.unit)
            b = self.book(duration=6)
            b.action_pickup()
        with self.at(3):
            result = self.service.dashboard({}, "utilization")["summary"]
            self.assertAlmostEqual(result["eligible"], 5, delta=.01)
            self.assertAlmostEqual(result["utilization"], 20, delta=.1)
            self.assertEqual(result["actual"], 1)
            self.unit._set(enrolled_at=False)
            limited = self.service.dashboard({}, "utilization")["summary"]
            self.assertIsNone(limited["utilization"])
            self.assertEqual(limited["actual"], 1)
        a, b, c, d = [self.now+timedelta(hours=i) for i in range(4)]
        self.assertEqual(occupancy([(b,d),(a,c),(b,c)]), (3, True))

    def test_calendar(self):
        for start, length in [("2026-03-08",23), ("2026-11-01",25)]:
            a, b = period(dict(period="custom",start=start,end=start), self.now, ZoneInfo("America/New_York"))
            self.assertEqual((b-a).total_seconds(), length*3600)
        for key in ["previous","current","month","week","today"]:
            a,b = period(dict(period=key), datetime(2024,3,12), ZoneInfo("UTC"))
            self.assertEqual((b-a).days, dict(previous=29,current=31,month=30,week=7,today=1)[key])

    def test_scope_security_and_export(self):
        for actor in (self.user,self.technician,self.outsider):
            service = self.as_role(self.service, actor)
            for method,args in [(service.dashboard,({},)),(service.drill,({},"total")),
                                (service.export_csv,({},"returns"))]:
                with self.assertRaises(AccessError):
                    method(*args)
        for bad in [None, [], {"domain":[]}, {"company":True}, {"company":self.b.id},
                    {"warehouse":self.wb.id}, {"equipment":-1}, {"product":self.camera.id},
                    {"period":"custom","start":"2026-05-02","end":"2026-05-01"}, {"period":[] }]:
            self.reject(self.service.dashboard, bad)
        self.reject(self.service.drill, {}, "res.users")
        self.reject(self.service.drill, {}, "total", -1)
        self.reject(self.service.dashboard, {}, "__init__")
        self.reject(self.service.export_csv, {}, "returns")
        for value in ("=A1","+sum(1)"," -cmd","@call","\tcalc","\ncmd"):
            self.assertTrue(safe_cell(value).startswith("'"))
        self.manager.company_ids = [Command.link(self.b.id)]
        self.reject(self.service.dashboard, {"company":self.b.id})
        both = self.service.with_context(allowed_company_ids=[self.a.id,self.b.id])
        self.assertEqual(both.dashboard({"company":self.b.id})["cards"][0]["count"], 0)
        self.assertEqual(both.dashboard({"company":0})["cards"][0]["count"], 2)
        self.assertEqual(self.cards({"warehouse":self.wa.id,"equipment":self.alt.id})["total"],1)

    def test_hidden_booking(self):
        self.ready_units()
        b = self.book(offset=1)
        self.unit._set(discrepancy=True)
        self.unit._reassess()
        self.assertTrue(b.conflict_ids)
        reference = b.name
        self.env["ir.access"].create(dict(name="Hide booking", model_id=self.env["ir.model"]._get_id(b._name),
            operation="r", domain=str([("id","!=",b.id)])))
        result = self.service.dashboard({})
        self.assertNotIn(reference, str(result))
        self.assertEqual(result["unresolved"], 0)
        self.assertEqual(result["performance"]["conflicts"]["detected"], 0)

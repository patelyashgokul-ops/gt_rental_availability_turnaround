from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError

from .test_operations import OperationalCase


class TestRisk(OperationalCase):
    def setUp(self):
        super().setUp()
        self.units = self.unit | self.alt
        self.ready_units(self.units)
        self.C = self.env['gt.rental.conflict']
        self.W = self.env['gt.rental.decision']

    def at(self, hours):
        return patch.object(fields.Datetime, 'now', return_value=self.now + timedelta(hours=hours))

    def decision(self, booking, mode, actor=None, **kwargs):
        b = booking.sudo()
        return self.as_role(self.W, actor or self.manager).create(dict(
            booking_id=b.id, mode=mode, reason='Customer requested change',
            original_pickup=b.pickup_at, original_return=b.return_at, version=len(b.revision_ids), **kwargs))

    def issue(self, units=None):
        a = self.book(units)
        b = self.book(offset=4, duration=3)
        a.action_pickup()
        return a, b

    def test_demo(self):
        third = self.Equipment.create(dict(self.values, name='P-003', lot_id=self.serial.copy({'name':'P-003'}).id))
        self.env['stock.quant']._update_available_quantity(third.product_id, self.ready, 1, lot_id=third.lot_id)
        third.action_enroll()
        self.ready_units(third)
        self.book(third, offset=4)
        a, b = self.issue()
        with self.at(3):
            a.action_return(a.line_ids.ids, 'good')
            self.position(self.unit, self.prep)
            c = b.conflict_ids
            self.assertEqual((c.primary_reason, c.delay, c.state), ('LATE_RETURN', 60, 'open'))
            self.assertEqual(c.sudo().notice_id.user_id, self.manager)
            self.assertEqual(b.affected, 1)
            w = self.decision(b, 'replace', line_id=b.line_ids.id, replacement_id=self.alt.id)
            self.assertEqual(w.alternatives, self.alt)
            count = self.env['stock.move'].search_count([])
            w.action_apply()
            self.assertEqual(count, self.env['stock.move'].search_count([]))
            self.assertEqual(b.line_ids.equipment_id, self.alt)
            self.assertEqual(b.sudo().revision_ids.before['allocations'][0]['equipment'], self.unit.id)
            self.assertEqual(c.state, 'resolved')
            self.assertFalse(c.sudo().notice_id)
            task = self.unit.task_id
            task.action_start()
            self.submit(task).action_approve('Passed all checks')
            self.position(self.unit, self.ready)
            self.assertEqual(self.plan._evaluate(self.unit,b.pickup_at,b.return_at)[self.unit.id]['code'],'AVAILABLE')
        with self.at(4):
            b.action_pickup()
            self.position(self.alt, self.custody)
            self.reject(w.action_apply)

    def test_overdue(self):
        a,b = self.issue(self.units)
        far = self.book(offset=2400)
        first, second = a.line_ids
        a.action_return(second.ids,'good')
        with self.at(1):
            self.unit._reassess()
            self.assertFalse(b.conflict_ids)
            self.assertEqual(first.overdue_minutes,0)
        with self.at(1.5):
            first.invalidate_recordset()
            self.assertEqual(first.overdue_minutes,30)
            self.assertEqual(second.overdue_minutes,0)
            self.plan._monitor()
            c = b.conflict_ids
            self.assertEqual(c.primary_reason,'UNKNOWN_RETURN_ETA')
            self.assertFalse(c.known or c.projected)
            self.assertEqual(far.affected,1)
            notice = c.sudo().notice_id
            self.unit._reassess()
            self.assertEqual(c.sudo().notice_id,notice)
            self.reject(c.action_ack)
            self.as_role(c,self.manager).action_ack()
            self.assertEqual(c.state,'ack')
            vals = dict(line_id=first.id, source='Customer', estimate=self.now+timedelta(hours=2))
            self.reject(self.decision(a,'expected',self.user,**vals).action_apply)
            self.decision(a,'expected',**vals).action_apply()
            self.assertEqual(first.return_at,self.now+timedelta(hours=1))
            self.assertEqual(c.resolution,'Forecast improved')
            self.reject(self.book,self.unit,3000)
        with self.at(2):
            self.unit._reassess()
            self.assertEqual((c.state,c.episode),('open',2))
            self.assertEqual(len(c.history_ids.filtered(lambda e:e.kind=='resolved')),1)
            self.assertTrue(c.sudo().notice_id)
            self.assertEqual(self.C.search_count([('line_id','=',b.line_ids.id)]),1)

    def test_move(self):
        b = self.book(self.units,4)
        other = self.book(self.alt,9)
        before = b._snapshot()
        vals = dict(start=self.now+timedelta(hours=6),stop=self.now+timedelta(hours=8))
        for actor in (self.user,self.technician,self.manager):
            self.reject(self.decision(b,'move',actor,agreed=True,**vals).action_apply)
        self.assertEqual(before,b._snapshot())
        self.assertFalse(b.sudo().revision_ids)
        self.as_role(other,self.manager).action_cancel('Customer cancellation')
        self.reject(self.decision(b,'move',**vals).action_apply)
        self.decision(b,'move',agreed=True,**vals).action_apply()
        self.assertEqual(b.pickup_at,vals['start'])
        self.assertEqual(set(b.line_ids.mapped('blocked_start')),{vals['start']})
        rev = self.as_role(b,self.manager).revision_ids
        self.assertEqual(rev.before,before)
        self.reject(rev.write,dict(reason='rewrite'))
        self.reject(rev.unlink)

    def test_repeat_and_stale(self):
        b = self.book(offset=5)
        vals = dict(line_id=b.line_ids.id, replacement_id=self.alt.id)
        w = self.decision(b,'replace',**vals)
        self.assertEqual(w.alternatives,self.alt)
        other = self.book(self.alt,5)
        self.reject(w.action_apply)
        self.assertEqual(b.line_ids.equipment_id,self.unit)
        self.as_role(other,self.manager).action_cancel('Released by customer')
        w.action_apply()
        self.decision(b,'replace',line_id=b.line_ids.id,replacement_id=self.unit.id).action_apply()
        self.assertEqual(len(b.sudo().revision_ids),2)
        self.reject(w.action_apply)

    def test_preparation(self):
        a,b = self.issue()
        a.action_return(a.line_ids.ids,'good')
        t = self.unit.task_id
        vals = dict(task_id=t.id, estimate=self.now+timedelta(hours=6))
        self.decision(a,'propose',self.technician,**vals).action_apply()
        self.assertFalse(b.conflict_ids)
        self.reject(self.decision(a,'publish',self.technician,**vals).action_apply)
        self.decision(a,'publish',**vals).action_apply()
        c = b.conflict_ids
        self.assertEqual(c.delay,120)
        t.action_fail('Broken lens')
        self.assertIn('EQUIPMENT_HOLD',c.reasons)
        self.assertIn('INSPECTION_FAILURE',c.reasons)
        self.assertFalse(c.known)
        t.action_correct('Lens repaired')
        self.assertEqual(c.state,'open')
        self.submit(t).action_approve('All checks passed')
        self.assertEqual(c.resolution,'Availability recovered')

    def test_missed(self):
        b = self.book()
        self.reject(self.decision(b,'noshow').action_apply)
        with self.at(2):
            self.unit._reassess()
            c = self.as_role(b,self.manager).conflict_ids
            self.assertEqual(c.primary_reason,'MISSED_PICKUP')
            self.reject(c.write,dict(state='resolved'))
            self.reject(c.unlink)
            self.reject(self.decision(b,'noshow',self.user).action_apply)
            self.decision(b,'noshow').action_apply()
            self.assertEqual(b.state,'cancelled')
            self.assertEqual(c.resolution,'Booking expired without pickup')
            self.assertFalse(b.line_ids.picked_at)

    def test_stock_recovery_and_security(self):
        b = self.book(offset=48)
        q = self.env['stock.quant']
        q._update_available_quantity(self.projector,self.ready,-1,lot_id=self.unit.lot_id)
        self.unit.action_reconcile()
        c = b.conflict_ids
        self.assertEqual(c.primary_reason,'PHYSICAL_STOCK_DISCREPANCY')
        self.assertEqual(c.severity,'2')
        self.assertFalse(c.known)
        self.reject(self.as_role(c,self.technician).with_context(bypass=True).action_ack)
        self.reject(self.as_role(c,self.outsider).read,['name'])
        self.reject(self.as_role(self.C,self.manager).create,dict(line_id=b.line_ids.id))
        self.reject(self.as_role(b,self.manager).write,dict(pickup_at=self.now))
        self.assertEqual(b.action_conflicts()['domain'],[('booking_id','=',b.id)])
        self.manager.write({'company_ids':[(4,self.b.id)]})
        hidden = c.with_user(self.manager).with_context(allowed_company_ids=self.b.ids)
        self.assertFalse(hidden.search([('id','=',c.id)]))
        self.reject(hidden.action_ack)
        self.reject(self.W.with_env(hidden.env).create,dict(mode='move',booking_id=b.id,reason='Hidden scope'))
        with self.at(45):
            previous = c.sudo().notice_id.id
            self.unit._reassess()
            self.assertEqual(c.severity,'1')
            self.assertNotEqual(c.sudo().notice_id.id,previous)
        q._update_available_quantity(self.projector,self.ready,1,lot_id=self.unit.lot_id)
        self.unit.action_reconcile()
        self.assertEqual(c.resolution,'Verified reconciliation')

    def test_pending_retry(self):
        from odoo.tools import mute_logger
        a,b = self.issue()
        with self.at(3), mute_logger('odoo.addons.gt_rental_availability_turnaround.models.risk'):
            with patch.object(type(self.plan),'_assess',side_effect=ValidationError('Temporary assessment error')):
                a.action_return(a.line_ids.ids,'good')
            self.assertTrue(self.unit.risk_dirty)
            self.position(self.unit,self.prep)
            with patch.object(type(self.C),'_notify',side_effect=ValidationError('Temporary mail error')):
                self.plan._monitor()
            self.assertFalse(self.unit.risk_dirty)
            c = b.conflict_ids
            self.assertTrue(c.pending_notice)
            self.unit._reassess()
            self.assertFalse(c.pending_notice)
            self.assertTrue(c.sudo().notice_id)
            c.sudo().notice_id.action_feedback(feedback='Reviewed')
            self.unit._reassess()
            self.assertFalse(c.sudo().notice_id)
            self.assertEqual(c.state,'open')

    def test_expired_preparation_and_integrity(self):
        a,b = self.issue()
        a.action_return(a.line_ids.ids,'good')
        with self.at(2):
            self.plan._monitor()
            self.assertEqual(b.conflict_ids.primary_reason,'UNKNOWN_READINESS')
            self.assertFalse(b.conflict_ids.known)
            self.reject(self.book,self.unit,900)
        self.units._set(risk_dirty=True)
        self.assertEqual(self.plan._monitor(limit=1),1)
        self.assertEqual(len(self.units.filtered('risk_dirty')),1)
        self.plan._monitor()
        self.assertFalse(self.units.filtered('risk_dirty'))

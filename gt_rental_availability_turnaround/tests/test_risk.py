from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError

from .test_operations import OperationalCase


class TestRisk(OperationalCase):
    def monitor_all(self):
        # Existing companies may occupy the first batch on an upgraded database.
        for _ in range(self.Equipment.with_context(active_test=False).search_count([])//100+2):
            if self.plan._monitor() < 100:
                return
        self.fail('Monitoring failed to drain the pending batches')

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
            self.assertIn(self.unit.reference, b.sudo().revision_ids.previous_equipment)
            self.assertIn(self.alt.reference, b.sudo().revision_ids.revised_equipment)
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
            self.monitor_all()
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
        self.unit.action_reconcile()
        self.assertEqual(len(self.unit.event_ids.filtered(lambda event: event.kind == 'discrepancy')), 1)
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
                self.monitor_all()
            self.assertFalse(self.unit.risk_dirty)
            c = b.conflict_ids
            self.assertTrue(c.pending_notice)
            self.unit._reassess()
            self.assertFalse(c.pending_notice)
            self.assertTrue(c.sudo().notice_id)
            notice = c.sudo().notice_id
            notice.action_feedback(feedback='Reviewed')
            self.unit._reassess()
            self.assertEqual(c.sudo().notice_id,notice)
            self.assertTrue(notice.date_done)
            self.assertFalse(c.sudo().activity_ids)
            self.assertEqual(c.state,'open')

    def test_expired_preparation_and_integrity(self):
        a,b = self.issue()
        a.action_return(a.line_ids.ids,'good')
        with patch.object(fields.Datetime, 'now', return_value=self.unit.task_id.estimate):
            self.monitor_all()
            self.assertEqual(b.conflict_ids.primary_reason,'UNKNOWN_READINESS')
            self.assertFalse(b.conflict_ids.known)
            self.reject(self.book,self.unit,900)
        self.units._set(risk_dirty=True)
        self.assertEqual(self.plan._monitor(limit=1),1)
        self.assertEqual(len(self.units.filtered('risk_dirty')),1)
        self.monitor_all()
        self.assertFalse(self.units.filtered('risk_dirty'))

    def test_manager_routing(self):
        self.settings.risk_manager_id = self.user
        self.manager.active = False
        b = self.book(offset=10)
        self.unit._set(discrepancy=True)
        self.unit._reassess()
        c = b.sudo().conflict_ids
        self.assertTrue(c.pending_notice)
        self.assertFalse(c.owner_id or c.notice_id)
        self.manager.active = True
        self.unit._reassess()
        self.assertEqual(c.notice_id.user_id, self.manager)
        args = dict(line_id=b.line_ids.id, conflict_id=c.id)
        self.reject(self.decision(b,'assign',owner_id=self.user.id,**args).action_apply)
        self.decision(b,'assign',owner_id=self.manager.id,**args).action_apply()
        self.assertEqual(c.owner_id,self.manager)
        self.assertEqual(len(c.activity_ids),1)

    def test_duplicate_and_hold_exclusions(self):
        b = self.book(self.units,4)
        first,second = b.line_ids
        self.reject(self.decision(b,'replace',line_id=first.id,
                                  replacement_id=second.equipment_id.id).action_apply)
        self.assertFalse(b.sudo().revision_ids)
        self.as_role(b,self.manager).action_cancel('Customer changed plans')
        candidate = self.book(self.alt)
        candidate.action_pickup()
        candidate.action_return(candidate.line_ids.ids,'damaged','Fractured case')
        future = self.book(offset=6)
        self.assertFalse(future.line_ids._alternatives())
        self.assertFalse(b.conflict_ids)
        self.reject(self.decision(future,'replace',line_id=future.line_ids.id,
                                  replacement_id=self.alt.id).action_apply)

    def test_expiry_and_invalid_dates(self):
        b = self.book(offset=10)
        for start,stop in [(-1,2),(2,2),(3,2),(10,12)]:
            w = self.decision(b,'move',start=self.now+timedelta(hours=start),
                              stop=self.now+timedelta(hours=stop),agreed=True)
            self.reject(w.action_apply)
        self.assertFalse(b.sudo().revision_ids)
        self.assertEqual(b.pickup_at,self.now+timedelta(hours=10))
        self.reject(self.decision(b,'expected',source='Customer',line_id=b.line_ids.id,
                                  estimate=b.return_at).action_apply)

    def test_cancel_and_recovery(self):
        b = self.book(offset=10)
        self.unit._set(discrepancy=True)
        self.unit._reassess()
        c = b.sudo().conflict_ids
        unrelated = self.env['mail.activity'].create(dict(
            res_model_id=self.env['ir.model']._get_id(c._name), res_id=c.id,
            activity_type_id=self.env.ref('mail.mail_activity_data_todo').id,
            user_id=self.manager.id, summary='Independent review'))
        self.assertEqual(len(c.activity_ids),2)
        self.as_role(b,self.manager).action_cancel('Customer declined booking')
        self.assertEqual(c.resolution,'Booking cancelled')
        self.assertEqual(c.activity_ids,unrelated)
        self.assertEqual(b.sudo().revision_ids.before['state'],'confirmed')
        self.assertEqual(b.affected,0)

    def test_orm_overlap_evidence(self):
        a = self.book(offset=5)
        b = self.book(offset=10)
        # Simulate pre-existing damaged reservation evidence in this rolled-back fixture.
        self.env.flush_all()
        self.env.cr.execute("UPDATE gt_rental_booking_line SET blocked_end=%s WHERE id=%s",
                            (b.return_at,a.line_ids.id))
        a.line_ids.invalidate_recordset()
        self.unit._reassess()
        self.assertEqual((a|b).mapped('affected'),[1,1])
        self.assertEqual(set((a|b).conflict_ids.mapped('primary_reason')),
                         {'RESERVATION_INTEGRITY_CONFLICT'})

        with self.at(5):
            self.reject(a.action_pickup)
            self.position(self.unit, self.ready)

    def test_revision_guards_and_policy(self):
        b = self.book(offset=5)
        start = self.now+timedelta(hours=6)
        params = dict(start=start, stop=start+timedelta(hours=2), agreed=True)
        w = self.decision(b,'move',**params)
        w.reason = '   '
        self.reject(w.action_apply)
        original = b.line_ids.snapshot
        self.unit.write(self.override)
        self.decision(b,'move',**params).action_apply()
        self.assertEqual(b.line_ids.snapshot['policy']['minutes'],35)
        self.assertEqual(b.line_ids.blocked_end,b.return_at+timedelta(minutes=35))
        self.assertEqual(b.sudo().revision_ids.before['allocations'][0]['snapshot'],original)
        self.assertEqual((b.line_ids.pickup_at,b.line_ids.return_at),(start,params['stop']))
        candidate = self.decision(b,'move',start=start+timedelta(hours=4),
                                  stop=start+timedelta(hours=7),agreed=True)
        with self.at(6):
            b.action_pickup()
            self.reject(candidate.action_apply)
            self.reject(self.as_role(b,self.manager).action_cancel,'Already in custody')
            self.assertEqual(b.state,'rent')

    def test_unknown_custody_no_show(self):
        b = self.book()
        self.unit._set(discrepancy=True)
        with self.at(3):
            self.unit._reassess()
            self.reject(self.decision(b,'noshow').action_apply)
            self.assertEqual(b.state,'confirmed')
            self.assertFalse(b.sudo().revision_ids)
            self.assertIn('PHYSICAL_STOCK_DISCREPANCY',b.conflict_ids.reasons)

    def test_overdue_activity_escalation(self):
        a = self.book()
        b = self.book(offset=10)
        a.action_pickup()
        with self.at(2):
            self.monitor_all()
            c = b.sudo().conflict_ids
            self.assertEqual(c.severity,'2')
            self.as_role(c,self.manager).action_ack()
            history = c.history_ids.ids
            original = c.notice_id
            self.unit._reassess()
            self.assertEqual(c.history_ids.ids,history)
            self.assertEqual(c.notice_id,original)
        with self.at(6):
            self.monitor_all()
            self.assertEqual(c.severity,'1')
            self.assertEqual(c.state,'ack')
            self.assertTrue(original.date_done)
            self.assertNotEqual(c.notice_id,original)
            self.assertEqual(len(c.activity_ids),1)
            self.assertTrue(c.history_ids.filtered(lambda e:e.kind=='escalated'))

    def test_hidden_booking_and_import(self):
        b = self.book(offset=12)
        self.unit._set(discrepancy=True)
        self.unit._reassess()
        c = b.conflict_ids
        self.assertEqual(c.partner_id,b.partner_id)
        model = self.as_role(self.C,self.manager)
        try:
            result = model.load(['.id','state'],[[str(c.id),'resolved']])
        except AccessError:
            pass
        else:
            self.assertFalse(result['ids'])
            self.assertTrue(result['messages'])
        self.assertEqual(c.state,'open')
        self.assertTrue(self.as_role(self.W,self.user).with_context(
            default_booking_id=b.id,default_line_id=b.line_ids.id,
            default_mode='replace').default_get(['booking_id','line_id','mode'])['booking_id'])
        self.env['ir.access'].create(dict(
            name='Restrict individual booking', model_id=self.env['ir.model']._get_id(b._name),
            operation='r',domain=str([('id','!=',b.id)])))
        self.assertFalse(model.search([('id','=',c.id)]))
        self.assertFalse(c.sudo()._eligible(self.manager))
        self.reject(model.browse(c.id).read,['partner_id'])

    def test_multi_unit_exposure_and_workspace(self):
        b = self.book(self.units,10)
        manager = self.as_role(b,self.manager)
        self.unit._set(discrepancy=True)
        self.unit._reassess()
        self.assertEqual(b.affected,1)
        self.assertEqual(b.conflict_ids.equipment_id,self.unit)
        self.assertEqual(b.severity,'2')
        self.alt._set(discrepancy=True)
        self.alt._reassess()
        self.assertEqual(b.affected,2)
        self.assertEqual(len(b.conflict_ids.booking_id),1)
        self.assertEqual(manager.conflict_ids,manager.env['gt.rental.conflict'].search(
            manager.action_conflicts()['domain']+[('pickup_at','>=','now'),('pickup_at','<','now +24H')]))
        self.assertEqual(manager.env['gt.rental.booking.line'].search_count([
            ('booking_id','=',b.id),('risk_ids.state','in',['open','ack'])]),2)
        self.unit.action_reconcile()
        self.assertEqual(b.affected,1)
        self.alt.action_reconcile()
        self.assertFalse(b.affected)

    def test_alternative_scope_and_new_policy(self):
        b = self.book(offset=8)
        line = b.line_ids
        foreign = self.Equipment.create(dict(self.values, company_id=self.b.id,
                                             warehouse_id=self.wb.id, lot_id=self.foreign.id))
        self.assertNotIn(foreign,line._alternatives())
        self.alt._set(discrepancy=True)
        self.assertFalse(line._alternatives())
        self.alt.action_reconcile()
        self.alt.write(self.override)
        w = self.decision(b,'replace',line_id=line.id,replacement_id=self.alt.id)
        w.action_apply()
        self.assertEqual(line.snapshot['policy']['minutes'],35)
        self.assertEqual(line.blocked_end,b.return_at+timedelta(minutes=35))
        self.assertEqual(b.sudo().revision_ids.before['allocations'][0]['snapshot']['policy']['minutes'],120)
        self.reject(self.book,self.alt,8)
        self.unit._set(discrepancy=True)
        self.unit._reassess()
        self.assertFalse(b.conflict_ids)
        self.assertEqual(len(b.line_ids),1)

    def test_decision_requires_operational_target(self):
        booking = self.book(offset=8)
        for mode in ("expected", "publish", "assign"):
            self.reject(self.decision(booking, mode).action_apply)

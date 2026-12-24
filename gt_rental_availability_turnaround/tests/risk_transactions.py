"""Isolated Odoo shell harness. Run after seeding the Phase 02 reservation fixtures."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4
import re

from odoo import api, Command, fields
from odoo.exceptions import ValidationError
from odoo.http.retrying import retrying


def run(env):
    assert re.fullmatch(r'gt155_p0[46]\d+', env.cr.dbname)
    admin = env.ref('base.user_admin')
    admin.write(dict(group_ids=[Command.link(env.ref('stock.group_stock_user').id)]))
    config = env['gt.rental.warehouse'].search([])
    wh = config.warehouse_id
    wh.int_type_id.active = True
    equipment = env['gt.rental.equipment']
    product = equipment.search([],limit=1).product_id
    units = equipment.browse()
    for i in range(6):
        lot = env['stock.lot'].create(dict(name=uuid4().hex[:12],company_id=env.company.id,product_id=product.id))
        u = equipment.create(dict(name=lot.name,warehouse_id=wh.id,lot_id=lot.id,product_id=product.id))
        env['stock.quant']._update_available_quantity(product,config.ready_id,1,lot_id=lot)
        u.action_enroll()
        u.action_opening()
        u.task_id.action_start()
        u.task_id.action_submit()
        u.task_id.action_approve('Inspected at opening')
        units |= u

    now = fields.Datetime.now()
    B = env['gt.rental.booking']
    W = env['gt.rental.decision']
    C = env['gt.rental.conflict']

    def book(i,hour,confirm=True):
        b = B.create(dict(warehouse_id=wh.id,partner_id=env.company.partner_id.id,
            pickup_at=now+timedelta(hours=hour),return_at=now+timedelta(hours=hour+2),
            line_ids=[Command.create(dict(equipment_id=units[i].id))]))
        if confirm:
            b.action_confirm()
        return b

    def decision(b, index=None, actor=admin):
        return W.with_user(actor).create(dict(mode='replace' if index is not None else 'move',
            booking_id=b.id,line_id=b.line_ids.id,reason='Manager agreed change',agreed=True,
            replacement_id=units[index].id if index is not None else False,
            start=now+timedelta(hours=20),stop=now+timedelta(hours=22),
            original_pickup=b.pickup_at,original_return=b.return_at))

    def race(label, requests, expected):
        env.cr.commit()
        barrier = Barrier(2)

        def worker(request):
            record, method, args = request
            with env.registry.cursor() as cr:
                local = api.Environment(cr,record.env.uid if method == 'action_apply' else admin.id,{})
                attempts = []

                def attempt():
                    obj = local[record._name].browse(record.ids)
                    if method == '_monitor':
                        obj = obj.sudo()
                    cr.execute('SELECT txid_current_snapshot()')
                    attempts.append(str(cr.fetchone()[0]))
                    if len(attempts)==1:
                        barrier.wait(timeout=45)
                    getattr(obj,method)(*args)
                    return 'committed'

                try:
                    status = retrying(attempt,local,close_on_commit=False)
                except ValidationError as exc:
                    cr.rollback()
                    status = str(exc)
                return method, attempts, status

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(worker,requests))
        env.cr.commit()
        env.invalidate_all()
        with env.registry.cursor() as cr:
            local = api.Environment(cr,admin.id,{})
            active = local['gt.rental.booking.line'].search([('equipment_id','in',units.ids),
                ('booking_id.state','=','confirmed')],order='equipment_id,blocked_start')
            conflicts = local[C._name].search([('equipment_id','in',units.ids)])
            revisions = local['gt.rental.booking.revision'].search([('booking_id.line_ids.equipment_id','in',units.ids)])
            print(label, results, 'active',len(active),[(l.equipment_id.id,str(l.blocked_start),str(l.blocked_end))
                for l in active], 'superseded rows 0, revisions',len(revisions),'conflicts',len(conflicts),
                'activities',len(conflicts.activity_ids),'readiness',units.with_env(local).mapped('readiness'),flush=True)
            for group in active.grouped('equipment_id').values():
                assert all(a.blocked_end<=b.blocked_start for a,b in zip(group,group[1:]))
            assert sum(r[-1]=='committed' for r in results) in expected
            return len(conflicts),len(conflicts.activity_ids)

    a,b = book(0,8),book(1,8)
    peer = env['res.users'].search([('login', '=', 'phase2_operator')])
    peer.ensure_one()
    assert peer != admin
    print('Replacement managers', admin.id, peer.id, flush=True)
    race('same replacement', [(decision(a, 2), 'action_apply', ()),
                              (decision(b, 2, peer), 'action_apply', ())], {1})
    assert len((a|b).revision_ids)==1
    replace, challenger = book(0, 30), book(2, 30, False)
    race('replacement vs confirmation', [(decision(replace, 2), 'action_apply', ()),
                                         (challenger, 'action_confirm', ())], {1})
    assert (replace.line_ids.equipment_id == units[2]) != (challenger.state == 'confirmed')
    policy = env['gt.rental.turnaround.rule'].search([('product_id', '=', False)])
    policy.ensure_one()
    pending = book(1, 40, False)
    race('configuration vs confirmation', [(policy, 'write', ({'minutes': 75},)),
                                           (pending, 'action_confirm', ())], {2})
    with env.registry.cursor() as cr:
        local = api.Environment(cr, admin.id, {})
        line = pending.with_env(local).line_ids
        assert line.booking_id.state == 'confirmed' and policy.with_env(local).minutes == 75
        assert line.minutes in (60, 75) and line.blocked_end == line.return_at + timedelta(minutes=line.minutes)
        print('Committed policy snapshot', line.minutes, 'current', policy.with_env(local).minutes, flush=True)
    policy.minutes = 60
    c,d = book(0,15),book(0,20,False)
    race('reschedule vs confirmation',[(decision(c),'action_apply',()),(d,'action_confirm',())],{1})
    p = book(3,-1)
    race('pickup vs replacement',[(decision(p,4),'action_apply',()),(p,'action_pickup',())],{1,2})
    assert p.line_ids.equipment_id.allocation_id == p.line_ids
    u = units[5]
    source = book(5,-1)
    future = book(5,5)
    source.action_pickup()
    u._set(risk_dirty=True)
    monitor = (env['gt.rental.planning'],'_monitor',(100,))
    race('monitor vs return',[monitor,(source,'action_return',(source.line_ids.ids,'good'))],{2})
    task = u.task_id
    task.action_start()
    task.action_submit()
    task.write(dict(revised=now+timedelta(hours=7)))
    u._set(risk_dirty=True)
    assert race('two monitors',[monitor,monitor],{2}) == (1,1)
    u._set(risk_dirty=True)
    assert race('monitor vs approval',[monitor,(task,'action_approve',('Verified earlier',))],{2}) == (1,0)
    assert future.conflict_ids.state=='resolved' and u.readiness=='ready'
    print('RACES PASSED',flush=True)
    # Leave a separate unresolved issue for the UI exercise.
    ui = book(5,12)
    u._set(discrepancy=True)
    u._reassess()
    env.cr.commit()
    print('Browser fixture',ui.name,ui.conflict_ids.name,flush=True)



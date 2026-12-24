"""Run after tests.transactions.run on an isolated Phase 03 database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
import re
from uuid import uuid4

from odoo import api, Command, fields
from odoo.exceptions import ValidationError
from odoo.http.retrying import retrying


def run(env):
    assert re.fullmatch(r"gt155_p0[36]\d+", env.cr.dbname)
    admin = env.ref("base.user_admin")
    admin.write({"group_ids": [Command.link(env.ref("stock.group_stock_user").id)]})
    uid = admin.id
    config = env["gt.rental.warehouse"].search([])
    config.ensure_one()
    config.warehouse_id.int_type_id.active = True
    product = env["gt.rental.equipment"].search([],limit=1).product_id
    now = fields.Datetime.now()
    B = env["gt.rental.booking"]
    E = env["gt.rental.equipment"]
    T = env["gt.rental.turnaround"]
    units = E.browse()
    for i in range(4):
        lot = env["stock.lot"].create(dict(name=uuid4().hex[:12], company_id=env.company.id, product_id=product.id))
        e = E.create(dict(name=lot.name, warehouse_id=config.warehouse_id.id, product_id=product.id, lot_id=lot.id))
        env["stock.quant"]._update_available_quantity(product, config.ready_id, 1, lot_id=lot)
        e.action_enroll()
        if i == 2:
            units |= e
            continue
        e.action_opening()
        e.task_id.action_start()
        if i != 3:
            e.task_id.action_submit()
            if i < 2:
                e.task_id.action_approve("Inspection completed")
        units |= e

    def booking(selected, confirm=True):
        rec = B.create(dict(warehouse_id=config.warehouse_id.id, partner_id=env.company.partner_id.id,
            pickup_at=now-timedelta(minutes=5), return_at=now+timedelta(hours=2), acknowledged=True,
            line_ids=[Command.create({"equipment_id":u.id}) for u in selected]))
        if confirm:
            rec.action_confirm()
        return rec

    def race(label, b, calls, counts):
        env.cr.commit()
        barrier = Barrier(2)

        def worker(call):
            model, key, method, args = call
            with env.registry.cursor() as cr:
                local = api.Environment(cr, uid, {})
                attempts = []

                def attempt():
                    record = local[model].browse(key)
                    attempts.append(record.state)
                    if len(attempts) == 1:
                        barrier.wait(timeout=45)
                    getattr(record, method)(*args)
                    return "commit"

                try:
                    outcome = retrying(attempt, local, close_on_commit=False)
                except ValidationError as error:
                    cr.rollback()
                    outcome = str(error)
                return method, attempts, outcome

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(worker, calls))
        env.cr.commit()
        env.invalidate_all()
        with env.registry.cursor() as cr:
            local = api.Environment(cr, uid, {})
            record = local[B._name].browse(b.id)
            lines = record.line_ids
            lots = lines.equipment_id.lot_id
            movements = local["stock.move.line"].search([("lot_id","in",lots.ids),("state","=","done")])
            facts = (record.state,len(movements),len(lines.filtered("returned_at")),len(lines.task_id),
                     len(lines.task_id.filtered("approved_at")))
            locations = []
            for u in lines.equipment_id:
                q = local["stock.quant"].search([("lot_id","=",u.lot_id.id),("quantity","!=",0)])
                locations.append((u.readiness,q.location_id.name))
                assert q.quantity == 1 and not q.reserved_quantity and u.consistent
            print(label, results, facts, len(movements.picking_id), locations, flush=True)
            assert facts in counts and len(movements.picking_id) == len(movements)
            assert sum(r[2]=="commit" for r in results) == (2 if label == 88 or label in (91,92) and
                facts[0] in ("rent","confirmed") else 1)

    b = booking(units[:2][::-1])
    pickup = (B._name,b.id,"action_pickup",())
    race(86,b,[pickup]*2,[("rent",2,0,0,0)])
    calls = [(B._name,b.id,"action_return",(l.ids,"good")) for l in b.line_ids]
    race(88,b,calls,[("returned",4,2,2,0)])
    first, second = b.line_ids.task_id
    first.action_start()
    race("submission",b,[(T._name,first.id,"action_submit",())]*2,[("returned",4,2,2,0)])
    assert first.state == "verify"
    assert len(first.event_ids.filtered(lambda r: r.kind == "submitted")) == 1
    second.action_start()
    second.action_submit()
    approval = (T._name,b.line_ids[0].task_id.id,"action_approve",("All tests passed",))
    race(90,b,[approval]*2,[("returned",5,2,2,1)])
    b.line_ids[1].task_id.action_approve("All tests passed")
    assert b.state == "completed"
    single = booking(units[2])
    units[2].action_opening()
    units[2].task_id.action_start()
    units[2].task_id.action_submit()
    race(91,single,[(T._name,units[2].task_id.id,"action_approve",("Opening checks passed",)),
                    (B._name,single.id,"action_pickup",())],[("confirmed",0,0,0,0),("rent",1,0,0,0)])
    if single.state == "confirmed":
        single.action_pickup()
    race("87/89",single,[(B._name,single.id,"action_return",(single.line_ids.ids,"good"))]*2,
         [("returned",2,1,1,0)])
    draft = booking(units[3], False)
    draft.pickup_at = now+timedelta(minutes=75)
    race(92,draft,[(B._name,draft.id,"action_confirm",()),
                   (T._name,units[3].task_id.id,"action_fail",("Failed inspection",))],
         [("draft",0,0,0,0),("confirmed",0,0,0,0)])
    assert units[3].readiness == "hold"
    next_booking = booking(units[:2])
    print("Confirmed again after release",next_booking.name,flush=True)
    env.cr.commit()
    print("OPERATIONAL RACES PASSED", flush=True)



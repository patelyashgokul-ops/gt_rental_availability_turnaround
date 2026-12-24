"""Run from Odoo shell only on a fresh, disposable gt155_p02, gt155_p03 or gt155_p06 database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import perf_counter
import re

from odoo import api, fields, Command
from odoo.http.retrying import retrying
from odoo.exceptions import ValidationError
from odoo.tests.common import new_test_user

MODULE = "gt_rental_availability_turnaround."


def run(env, resume=False):
    assert re.fullmatch(r"gt155_p0[236]\d+", env.cr.dbname)
    if resume:
        assert env["gt.rental.equipment"].search_count([]) == 2
        return races(env)
    assert not env["gt.rental.booking"].search_count([])
    company = env.company
    warehouse = env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
    ready, custody, prep = env["stock.location"].create([
        dict(name=name, location_id=warehouse.view_location_id.id) for name in ("Ready", "Out", "Prep")])
    env["gt.rental.warehouse"].create(dict(warehouse_id=warehouse.id, ready_id=ready.id,
                                           custody_id=custody.id, preparation_id=prep.id))
    env["gt.rental.turnaround.rule"].create(dict(name="Standard", minutes=60))
    product = env["product.product"].create(dict(name="Projector", is_storable=True, tracking="serial"))
    actor = new_test_user(env, login="phase2_operator", groups=MODULE + "group_manager")
    env.ref("base.user_admin").write({"group_ids": [Command.link(env.ref(MODULE + "group_manager").id)]})
    races(env)


def races(env, benchmark_only=False, repeat=False):
    assert re.fullmatch(r"gt155_p0[236]\d+", env.cr.dbname)
    company = env.company
    warehouse = env["gt.rental.warehouse"].search([]).warehouse_id
    ready = env["gt.rental.warehouse"].search([]).ready_id
    product = env["product.product"].search([("name", "=", "Projector")], limit=1)
    uid = env["res.users"].search([("login","=","phase2_operator")]).id
    registry = env.registry
    B = env["gt.rental.booking"]
    E = env["gt.rental.equipment"]
    base = fields.Datetime.now() + timedelta(days=1 + B.search_count([("name", "like", "RB-%")]))

    def equipment(n, offset=0):
        lots = env["stock.lot"].create([dict(name=f"P-{i}", product_id=product.id,
                    company_id=company.id) for i in range(offset, offset+n)])
        units = E.create([dict(name=l.name, product_id=product.id, warehouse_id=warehouse.id,
                              lot_id=l.id) for l in lots])
        for lot in lots:
            env["stock.quant"]._update_available_quantity(product, ready, 1, lot_id=lot)
        units.action_enroll()
        return units

    units = E.search([], order="id", limit=2) or equipment(2)
    ids = units.ids

    def data(hour, items):
        start = base + timedelta(hours=hour)
        return dict(partner_id=company.partner_id.id, warehouse_id=warehouse.id, pickup_at=start,
                    return_at=start + timedelta(hours=2), acknowledged=True,
                    line_ids=[Command.create(dict(equipment_id=i)) for i in items])

    env.cr.execute("SHOW transaction_isolation")
    print("isolation", env.cr.fetchone(), flush=True)
    env.cr.commit()
    cases = [(44, 0, 1, 1), (45, 10, 3, 1), (46, 20, 0, 2), (48, 30, 0, 1), (4, 40, 0, 1)]
    for case, offset, shift, count in ([] if benchmark_only else cases):
        env.cr.commit()  # discard the coordinator snapshot after worker commits
        env.invalidate_all()
        a, b = B.create([data(offset, ids[:count]), data(offset + shift, ids[:count][::-1])])
        if case == 4:
            assert a.line_ids.status == b.line_ids.status == "CONDITIONAL"
        if case == 48:
            a.with_user(uid).action_confirm()
        pair = [a.id, b.id]
        env.cr.commit()
        barrier = Barrier(2)

        def worker(key):
            with registry.cursor() as cr:
                local = api.Environment(cr, uid, {})
                attempts = []

                def attempt():
                    booking = local[B._name].browse(key)
                    attempts.append(booking.line_ids.mapped("status"))
                    if case == 4 and len(attempts) == 1:
                        assert attempts[-1] == ["CONDITIONAL"]
                    if len(attempts) == 1:
                        barrier.wait(timeout=60)
                    if case == 48 and key == pair[0]:
                        booking.action_cancel("Customer withdrew")
                    else:
                        booking.action_confirm()
                    return "commit"

                try:
                    outcome = retrying(attempt, local, close_on_commit=False)
                except ValidationError as error:
                    cr.rollback()
                    outcome = str(error)
                return key, attempts, outcome

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(worker, pair))
        with registry.cursor() as cr:
            local = api.Environment(cr, uid, {})
            records = local[B._name].browse(pair)
            states = records.mapped("state")
            lines = records.filtered(lambda r: r.state == "confirmed").line_ids
            periods = [(l.equipment_id.id, str(l.blocked_start), str(l.blocked_end)) for l in lines]
            duplicates = sum(i == j and x < v and u < y for n, (i,x,y) in enumerate(periods)
                             for j,u,v in periods[n+1:])
            print(case, outcomes, states, periods, "duplicates", duplicates, flush=True)
            assert not duplicates
            if case == 48:
                assert states in (["cancelled", "draft"], ["cancelled", "confirmed"])
            else:
                assert states.count("confirmed") == (2 if case == 45 else 1)
                assert any(len(row[1]) > 1 for row in outcomes)
                assert len(lines) == count * states.count("confirmed")
    if not benchmark_only:
        print("RACES PASSED", flush=True)
    env.cr.commit()
    env.invalidate_all()
    if env.cr.dbname.startswith(("gt155_p03", "gt155_p06")):
        return
    if repeat:
        return measure(env, base)
    assert len(ids) == 2
    ids.extend(equipment(498, 2).ids)
    benchmark(env, ids, data, base)


def benchmark(env, ids, data, base):
    assert re.fullmatch(r"gt155_p0[236]\d+", env.cr.dbname)
    # Synthetic completed history for read load only. Never create overdue live reservations.
    start = perf_counter()
    env.flush_all()
    env.cr.execute("""
        WITH history AS (
          INSERT INTO gt_rental_booking
            (name, company_id, warehouse_id, partner_id, user_id, pickup_at, return_at, state,
             cancellation_reason, cancelled_by, cancelled_at, reservation_revision)
          SELECT 'BENCH-'||i, %s, %s, %s, %s, now()-(i+4)*interval '1 day',
                 now()-(i+4)*interval '1 day'+interval '2 hours', 'cancelled',
                 'Synthetic history', %s, now(), 0 FROM generate_series(1,5000) i
          RETURNING id, company_id, warehouse_id, pickup_at, return_at
        )
        INSERT INTO gt_rental_booking_line
          (booking_id, company_id, warehouse_id, equipment_id, pickup_at, return_at, blocked_start, blocked_end)
        SELECT id, company_id, warehouse_id, (%s::int[])[1+mod(id*2+j,500)], pickup_at, return_at,
               pickup_at, return_at+interval '1 hour' FROM history CROSS JOIN generate_series(0,1) j
        """, (env.company.id, data(0, [])["warehouse_id"], env.company.partner_id.id, env.uid, env.uid, ids))
    env.cr.commit()
    print("fixture seconds", perf_counter()-start, flush=True)
    measure(env, base)


def measure(env, base):
    units = env["gt.rental.equipment"]
    lines = env["gt.rental.booking.line"]
    print("counts", units.search_count([]), env["gt.rental.booking"].search_count([]), lines.search_count([]))
    env.cr.execute("ANALYZE gt_rental_booking_line")
    env.cr.execute("EXPLAIN ANALYZE SELECT id FROM gt_rental_booking_line WHERE equipment_id=%s AND "
                   "blocked_end>%s AND blocked_start<%s", (units.search([],limit=1).id, base, base+timedelta(days=1)))
    print(env.cr.fetchall())
    for size in (1, 50, 500):
        env.invalidate_all()
        t = perf_counter()
        selected = units.search([], limit=size)
        results = env["gt.rental.planning"]._evaluate(selected, base, base+timedelta(hours=1))
        print("preview", len(results), perf_counter()-t, flush=True)
        assert len(results) == size

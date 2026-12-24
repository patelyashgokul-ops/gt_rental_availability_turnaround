"""Start auditable fleet coverage for existing registrations at upgrade time."""
from odoo import SUPERUSER_ID, api, fields


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    units = env["gt.rental.equipment"].search([("enrolled", "=", True)])
    events = env["gt.rental.event"]
    tracked = events.search(["|", ("kind", "=", "fleet_baseline"), "&",
                             ("kind", "=", "enrolled"), ("reason", "=", "fleet-history-v1")])
    now = fields.Datetime.now()
    events.create([dict(company_id=u.company_id.id, equipment_id=u.id, kind="fleet_baseline",
                        current="active" if u.active else "archived", at=now, actor_id=env.uid)
                   for u in units - tracked.equipment_id])

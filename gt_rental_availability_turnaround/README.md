# Rental Availability & Turnaround

Golok Technology | Odoo 20 Community | 20.0.6.0.0 | OPL-1 | USD 129

Track one physical serial per allocation. Plan reservations around preparation time, then verify the actual return, inspection and stock position before issuing that serial again.

## Setup

1. Put the addon directory under a configured addons path, restart Odoo, update Apps and install Rental Availability & Turnaround. Install with Community mail, product, stock and sale_stock. Linking a Sales Order is optional.
2. Assign the Rental Operations privilege to internal users. Rental User and Rental Technician can read equipment and preparation configuration. Technicians may perform assigned or unassigned inspections. Rental Manager can also maintain configuration and archive equipment. Registered units cannot be deleted through rental permissions. The manager has limited read access to company-owned serials for selection. Standard permissions govern all other stock and sales access. No stock or sales management role is implied.
3. In Inventory, create a serial-tracked goods variant and a company-owned serial. A shared product is allowed. Shared serials are ambiguous and rejected. Under Rental Operations → Configuration → Rental Warehouses, assign three distinct active internal locations under the warehouse, for ready stock, internal custody and preparation. The separate gt.rental.warehouse record keeps stock.warehouse administration independent. Recheck assignments after reorganizing stock locations.
4. Under Checklist Templates, add ordered gt.rental.checklist.item rows to a gt.rental.checklist.template. Choose mandatory checks, pass/fail, completion or notes and supply instructions. Templates contain no results.
5. Under Turnaround Rules, create one active gt.rental.turnaround.rule with a blank product per company as the default. Add variant rules and checklist requirements as needed. An enabled equipment override replaces only the duration, including an explicit zero. Otherwise the active company and variant rule wins, then the company default. Without either rule, the display falls back to zero minutes with no rule. Configure an explicit policy before future operations. Durations are elapsed minutes. Archived rules are excluded.
6. Under Equipment, register the variant, serial and warehouse. Each gt.rental.equipment reference includes the company ID and a shared standard sequence number. Gaps are normal. Company, product and serial identity are fixed. Resolve confirmed bookings, custody, preparation and discrepancies before archiving a unit to withdraw it from service. Archived serials remain registered. No quantities or movements are generated. Registration starts unverified and unenrolled. Managers verify opening stock before planning. Opening inspection and approval are required before pickup.


## Run a rental

1. Follow [Booking operations](BOOKINGS.md) to check dates, optionally link a Sales Order for service charges, and confirm the reservation. Drafts do not reserve equipment.
2. Follow [Physical operations](OPERATIONS.md) to pick up all units together, receive individual returns, prepare equipment, record inspection results and approve readiness. Give operators Inventory User access for transfers. A technician inspects equipment. A manager with Inventory access approves release.
3. Review [Conflicts and recovery](CONFLICTS.md) for overdue equipment, manager activities, replacement, rescheduling and missed pickups. Confirm physical readiness even when the planned preparation period has elapsed.
4. Use [Dashboard and reports](REPORTING.md) for live counts, eligible hours, preparation, late returns, conflict episodes and exports.

For example, a projector due at noon comes back at 14:00. Two hours of work put its estimated readiness at 16:00. A 15:00 pickup is at risk by one hour. Review another projector or agree on a new time with the customer. The original reservation stays in place until an authorized change.

## Scope and administration

Use one rental engine per serial. Custody is internal inventory. Pickup is atomic and return may be partial. The addon provides no quantity pools, partial pickup, pricing engine, deposits, automatic late fees or customer portal. Stock remains authoritative. A database administrator or custom code can change records outside these checks.

Back up the database and filestore together. Test updates on a restored copy and verify serials, reservations, movements and reports before reopening operations. Uninstall can permanently remove rental history and protections while standard Inventory documents remain. Resolve custody first and retain a verified backup.

See [Troubleshooting](SUPPORT.md) for common issues. Support and demo requests go to patelyash.gokul@gmail.com.

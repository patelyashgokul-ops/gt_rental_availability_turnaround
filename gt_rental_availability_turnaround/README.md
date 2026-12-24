# Rental Availability & Turnaround

Golok Technology • Odoo 20 Community • 20.0.5.0.1 • OPL-1

Managers can review [conflicts and recovery](CONFLICTS.md) and [dashboard and reporting definitions](REPORTING.md).

Phase 01 registers individually serialized physical equipment and defines preparation requirements. Phase 02 adds planned reservations. Read [Booking operations](BOOKINGS.md) and [Physical operations](OPERATIONS.md) before enrollment. Do not manage a serial in another rental engine at the same time.

## Setup

1. Put the addon directory under a configured addons path, restart Odoo, update Apps and install Rental Availability & Turnaround. Install with Community mail, product, stock and sale_stock. Linking a Sales Order is optional.
2. Assign the Rental Operations privilege to internal users. Rental User and Rental Technician can read equipment and preparation configuration. Technicians may perform assigned or unassigned inspections. Rental Manager can also maintain configuration and archive equipment. Registered units cannot be deleted through rental permissions. The manager has limited read access to company-owned serials for selection. Standard permissions govern all other stock and sales access. No stock or sales management role is implied.
3. In Inventory, create a serial-tracked goods variant and a company-owned serial. A shared product is allowed. Shared serials are ambiguous and rejected. Under Rental Operations → Configuration → Rental Warehouses, assign three distinct active internal locations under the warehouse, for ready stock, internal custody and preparation. The separate gt.rental.warehouse record keeps stock.warehouse administration independent. Recheck assignments after reorganizing stock locations.
4. Under Checklist Templates, add ordered gt.rental.checklist.item rows to a gt.rental.checklist.template. Choose mandatory checks, pass/fail, completion or notes and supply instructions. Templates contain no results.
5. Under Turnaround Rules, create one active gt.rental.turnaround.rule with a blank product per company as the default. Add variant rules and checklist requirements as needed. An enabled equipment override replaces only the duration, including an explicit zero. Otherwise the active company and variant rule wins, then the company default. Without either rule, the display falls back to zero minutes with no rule. Configure an explicit policy before future operations. Durations are elapsed minutes. Archived rules are excluded.
6. Under Equipment, register the variant, serial and warehouse. Each gt.rental.equipment reference includes the company ID and a shared standard sequence number. Gaps are normal. Company, product and serial identity are fixed. Archive to withdraw a unit. Archived serials remain registered. No quantities or movements are generated. Registration starts unverified and unenrolled. Managers verify opening stock before planning. Opening inspection and approval are required before pickup.

Odoo 20 combines ACLs and record restrictions in security/ir.access.csv. Each rental model has a global enabled-company restriction. Phase 01 elevated checks look for registered assets when a standard lot or product is edited, including archived assets inaccessible to the editor. They return no rental data. Equipment and rule chatter track configuration changes. Chatter is not an immutable operational audit trail.

## Integration contracts

- Phase 02 adds gt.rental.booking and gt.rental.booking.line for multiple individual units, exact UTC datetimes with timezone-aware display and half-open intervals [start, end). Snapshot duration, instructions and checklist requirements. Lock equipment rows in deterministic ID order, revalidate overlaps and cancellations transactionally and release reservations safely. Future reservations coexist with current physical state.
- Phase 03 adds gt.rental.turnaround and gt.rental.checklist.line. Recheck enrolled stock before dispatch. Ready → On Rent requires validated internal movement to company custody. On Rent → Turnaround requires validated return to preparation. Record actual timestamps per unit, including partial and late returns. Link moves and turnaround creation idempotently. Never duplicate a movement during cancellation or conflict handling. Turnaround → Ready requires verified stock in the ready location and successful mandatory checks against snapshots. Failed checks must survive template edits. Hold requires a reason and controlled revalidation. Retired units are excluded. Review stock move completion APIs before enforcing managed serial authorization and reconcile completed serial movements against rental document references. Keep stock as the sole physical ledger. Sales references and service lines must never trigger a second delivery of the asset.
- Phase 04 adds gt.rental.conflict for overdue detection, dynamic estimates, affected bookings, replacement eligibility, transactional rescheduling and manager resolution history. An unknown return estimate offers no guarantee. A 14:00 return plus 120 minutes impacts a 15:00 pickup. Preserve the return and flag the booking without moving it. Predicted availability never authorizes dispatch.
- Operational gt.rental.event records are append-only with company, equipment, optional booking, event type, actor, timestamp, previous and new values, reason and related document. No event editor is provided.
- Phase 05 adds the manager dashboard and four read-only reports. Final release verification and publication remain pending.

## Historical Phase 01 testing

Run from the addon root in PowerShell with the discovered project layout. Choose a fresh isolated database name matching gt155_p01 followed by digits. The runner uses the project virtual environment and Odoo configuration. Never point it at business data.

```powershell
.test/run.ps1 gt155_p0199 -i sale_stock --without-demo=True --no-http
.test/run.ps1 gt155_p0199 -i gt_rental_availability_turnaround --test-tags=/gt_rental_availability_turnaround
.test/run.ps1 gt155_p0199 -u gt_rental_availability_turnaround --test-tags=/gt_rental_availability_turnaround
```

Use BOOKINGS.md for the Phase 02 test procedure. Reuse tests/common.py for later phases. Local verification scripts, logs, database-specific snapshots and screenshots remain under .test and must be excluded from distribution. Contact patelyash.gokul@gmail.com for support.



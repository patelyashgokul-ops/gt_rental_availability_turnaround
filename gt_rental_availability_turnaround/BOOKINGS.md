# Phase 02 booking operations

## Operating procedure

1. Configure Phase 01 locations and an explicit company or product policy. Register each serial. A manager uses **Verify opening stock** on the equipment form. The check requires one free company-owned unit at the exact ready location with no contrary custody. It records the actor and time without moving stock. Equipment stays Unverified. Enrollment or allocation fixes the warehouse.
2. Under Bookings, create a draft with an enabled company, customer, warehouse and UTC-backed pickup and scheduled return. Odoo displays local dates. Assign individual equipment or use **Check availability**. A specific unit brings up the same variant in that warehouse. Search reports eligible and requested counts. Select eligible rows and add them to a matching draft. Search again after changing criteria. Results are temporary and never hold capacity.
3. Review conditional planning before acknowledging it. Rental Users and Managers may confirm. Technicians inherit Phase 01 reading privileges, with server checks denying booking mutations even through imports. Acknowledgment applies only to an enrolled, physically verified opening unit. Known holds, missing stock, expired unreturned reservations and conflicts block confirmation. Customers should be told that pickup requires separate readiness approval.
4. A Sales user with access to the order can link a compatible commercial partner, warehouse and company. Use standard service products for charges. The link generates no pricing, delivery, invoicing or order transitions. Confirmed links are protected on both documents. No Sales Order smart button is installed.
5. The rental calendar spans requested pickup through scheduled return. Including Preparation spans the stored blocked interval. Calendar events are allocation lines. Removing the confirmed filter shows historical data, with only committed intervals available in the second calendar. Upcoming uses the current instant. Draft previews use live rules on reload. Historical statuses show the original planning decision.
6. Cancel with a reason. Users may cancel accessible drafts. Only Managers may cancel confirmed future uncollected reservations with verified custody. Cancellation preserves lines and snapshots. Duplicate into a new draft to plan again. Review and acknowledge it anew.

## Transaction contract

Odoo 20 Community sets repeatable read in odoo/sql_db.py. A fresh ORM search alone cannot renew the PostgreSQL snapshot. Booking edits and direct line mutations serialize through their parent. Confirmation takes all booking rows in ascending ID order followed by all affected equipment rows in ascending ID order. Cancellation uses the same order. The private serialize helper flushes records, locks and updates revision columns then invalidates cached fields. Concurrent writes to a shared revision using an old snapshot raise a serialization error. Let odoo/http/retrying.py restart the whole request with a fresh transaction (up to five attempts). Background callers need the same transaction boundary. No extension, business commit or private retry loop is used.

Within a savepoint, confirmation rechecks access, identities, commercial links, stock, policy and capacity. Each earlier booking in a batch is visible to later ORM searches. A failure rolls the entire batch back. The service bounds candidates with the largest requested end and tests each unit using existing start < requested end and requested start < existing end. Intervals are half-open. End is scheduled return plus elapsed minutes in UTC. An overdue confirmed line without return evidence blocks later plans even outside that interval. Conflict discovery includes hidden rows. Only authorized references and times may leave the service. Stock checks read the transaction snapshot. External stock movements and configuration changes are independent of reservation serialization. Revalidate before any physical action.

Snapshots include source, rule ID, name, instructions, minutes, checklist ID and name, ordered labels, instructions, mandatory flags, result types and timestamp. Zero overrides preserve the applicable checklist. Editing templates cannot rewrite history.

## Phase 03 and 04 contract

Extend the planning service and serialize helper for every capacity-changing operation including replacement and rescheduling. Lock the complete old and new unit set once. Preserve original snapshots, intervals and dates. Add separate actual pickup, return and readiness timestamps per line. Execute validated standard transfers to custody, preparation and ready locations with unique operation keys per line and leg. Repeated requests must reuse the completed operation. Require verified ready stock, actual inspection approval and no hold before dispatch.

On Rent keeps custody blocked. Partially Returned tracks each unit independently. Returned keeps preparation blocked until actual release. Completed releases operational capacity while retaining history. Convert snapshot definitions to execution rows once per return, supplement with current safety requirements and retain failed inspection evidence on hold. Never reject a physical return due to a later booking. Record it, extend effective blocking separately, and surface affected bookings for Phase 04 resolution. A scheduled date never proves custody. Post-pickup cancellation and no-show resolution require evidence of noncollection and a dedicated manager process. Neither is exposed now.

## Verification

Use a new isolated gt155_p02 database ending in digits. From the addon root run .test/p2validate.py with the project interpreter. Run .test/p2.ps1 with the database name, -i sale_stock --without-demo=True --no-http, then -i gt_rental_availability_turnaround --test-tags=/gt_rental_availability_turnaround. Run the following in Odoo shell using the same isolated database and .test/runtime data directory.

```python
from odoo.addons.gt_rental_availability_turnaround.tests.transactions import run
run(env)
```

The runner creates and commits disposable fixtures, uses separate worker cursors and Odoo retries, verifies with an independent cursor, then generates synthetic cancelled history with SQL only for performance measurement. Never run it on business data. Upgrade with -u and the same test tag. Local evidence and environment-specific smoke scripts are under .test. Exclude them from distribution. No publication or dispatch workflow is authorized by these checks.

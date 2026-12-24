# Rental risk and controlled changes

## Daily operation

Set a rental manager on each warehouse configuration. Open **Conflicts → Open Conflicts** to review exposed allocations. Acknowledgment records ownership of the review process without releasing capacity. Assign transfers the activity to an eligible manager. An unassigned row or pending notification needs attention. The responsible manager must have the rental manager role, company membership and read access to that conflict. Selection checks the current owner, warehouse preference, then eligible group members.

On a booking's Operations tab, record an expected return for an outstanding serial. Include the source, reason and any customer reference. The original return remains binding. In preparation, the technician can propose a new estimate. A manager publishes the time to be used for planning. Publishing an estimate cannot pass inspection or authorize dispatch. The original task estimate remains available.

Use **Check alternatives** to review same-variant equipment in the booking warehouse. For immediate dispatch a unit needs actual clearance. A future conditional unit needs another operational readiness check before pickup. No unit is selected automatically. Replacement changes one allocation. **Reschedule** changes the entire reservation and requires a manager's assertion of customer agreement. The application does not independently verify consent. Check **Revisions** for before and after commitments. Existing appointment calendars use current lines, with drag editing disabled.

Use cancellation for future uncollected bookings subject to the original stock and custody checks. Once a missed booking expires, **Close no-show** requires verified ready stock and no pending serial movement or booking transfer. Investigate contradictory evidence before proceeding. There is no automatic cancellation.

## Risk interpretation

UTC datetimes use elapsed minutes. The blocked interval is half open. Equality with reliable projected readiness is safe for scheduling. The monitor never shortens the existing commitment on an early customer estimate. An expired forecast becomes unknown. A delayed preparation or hold cannot authorize a pickup. The delay field is meaningful only with the known flag. Odoo numeric fields read as zero when empty, so use the impact text for display.

The first applicable reason wins in this order.

1. Missed pickup
2. Reservation integrity conflict
3. Physical stock discrepancy
4. Unresolved inspection failure
5. Equipment hold
6. Unknown return ETA, then overdue custody
7. Unknown readiness, late return, then preparation delay

A later expected return before the original due date is reached can also threaten preparation. The forecast uses the committed turnaround. Corrective inspection remains uncertain through manager approval. A pickup within four hours or a forecast consuming the whole rental is critical. Other pickups within 24 hours, uncertain availability and custody risks are high. The remaining forecast conflicts are medium.

## Monitoring and evidence

The scheduled action runs every 15 minutes. Batches serialize equipment in ID order, preferring dirty work and then older checks. A batch assesses every uncollected confirmed allocation on its units regardless of date. A savepoint isolates non-database assessment failures. The outer operation leaves the dirty flag set for retry. Database failures propagate to Odoo. Activity failures leave the notification pending. Closing an activity alone does not resolve a conflict. Recurrence, escalation, worsening after acknowledgment or authorized reassignment can generate a new activity.

The live allocation keeps its ID across changes. Revision JSON preserves the equipment, serial, dates, policy and preparation end for each version. The conflict has one unique allocation key across episodes. Historical event rows retain their own equipment and actor. Only the current episode is summarized on the conflict. The current forecast and historical snapshots are separate.

## Reporting sources

* Count distinct equipment by readiness, task and discrepancy. For outstanding rentals require picked_at and no returned_at on the allocation. Compare return_at strictly before server time for overdue counts.
* Use confirmed booking lines for uncollected commitments and their blocked intervals. Use the stock evidence and actual task approval for fulfillment and turnaround metrics.
* Count distinct booking_id among open and acknowledged conflicts for affected bookings. Count individual active conflict rows for exposed units. Severity 1 means critical. Use detection, reopening and resolution events for episode timing.
* Use revision rows only for historical analysis. Keep normal record rules on aggregate queries. Scope all reporting to the user's enabled companies.

The manager dashboard summarizes these risks. The monitor does not contact customers.

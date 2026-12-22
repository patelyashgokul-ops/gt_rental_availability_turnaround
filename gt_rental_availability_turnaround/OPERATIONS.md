# Rental Operations · Physical equipment

This guide supersedes the future-work section of BOOKINGS.md for pickup, return and inspection. Keep Sales pricing separate. Rental custody is an internal location representing company property held by the customer. These transfers neither sell the asset nor change ownership. They do not create billing, revenue or late penalties. Custom stock routes, valuation overrides and external automation require separate qualification.

## Setup and roles

Enable storage locations and serial tracking in Inventory. Check that the warehouse has an active internal transfer type allowing existing serials. Configure three distinct internal company locations under that warehouse, outside automated routes. Use unpackaged company-owned serials, one unit per serial, without competing reservations. The addon does not create locations, reconfigure operations or grant Inventory groups. Configure policy and checklist before enrollment. Enrolled warehouse assignments are fixed.

Give pickup and return operators both Rental User and Inventory User. A technician can claim unassigned work or process assigned work. Managers can assign, authorize reinspection and approve. Approval and stock reconciliation require Inventory User as well. Technicians cannot manage bookings. Evidence files are stored on read-only checklist rows, which share company-scoped rental read permissions. Upload only material suitable for those readers.

1. Verify opening stock, then open Opening Inspection. Manager approval after submission records readiness without a transfer or return. Enrollment alone permits conditional planning.
2. Confirm a booking. Pickup Equipment issues every serial in one transaction during the scheduled half-open interval. Each unit receives a separate internal picking to custody.
3. Return Equipment accepts outstanding lines with the same condition and notes. Submit separate batches for different conditions. Damaged units enter hold immediately. The return moves the specific unit into preparation. The scheduled period remains unchanged.
4. Under Turnaround, start preparation and record a result for every row. Only optional items allow Not Applicable. Record a reason for failures. A manager records corrective work through Authorize Reinspection. Recheck every item in the new attempt. Earlier attempts remain visible.
5. Submit for verification. Approve only after checking physical evidence. Early approval requires a reason. The final internal transfer returns the unit to Ready. Check the booking Operations tab for event and custody history. Elapsed time includes waiting. It does not measure technician labor.

## Discrepancies and transaction boundaries

Use Recheck Stock to record a discrepancy and quarantine a mismatched unit. Investigate the serial in Inventory. Resolve an unrelated open reservation through its owning operation and recheck. A successful recheck clears only the discrepancy flag. It grants no inspection approval. For an idle serial found elsewhere in the same warehouse outside all three rental locations, a manager may use Restore Misplaced Unit. This creates a validated transfer back to opening stock and requires fresh inspection. Missing quantities and ownership conflicts that need adjustment are unsupported corrections. Keep these units isolated pending a reviewed correction procedure. There is no general-purpose stock bypass.

Stock validation uses internal picking, unmerged move, exact strict reservation and button_validate. Unexpected actions abort. A Python execution-local authorization matches the exact move, serial's equipment and route during move-line completion. Completed movement facts are guarded. Ordinary unrelated transfers use the standard path. This does not protect against privileged SQL, private API modifications or all custom stock overrides. Standard reservations can still make the unit unavailable. Planning and dispatch independently inspect physical evidence.

The existing reservation serializer locks booking IDs first and equipment IDs second in sorted order. Disjoint partial returns still share the parent lock. Configuration edits serialize affected company equipment. Repeatable-read conflicts require retry of the whole request. Business methods do not commit. Private elevated writes are limited to workflow-managed equipment fields, immutable task/checklist records and event creation after authorization. Global stock checks and policy reads use elevated lookup to include inaccessible conflicting records. Transfers run as the operator.

## Phase 04 handoff

Use gt.rental.planning._evaluate and its operational dictionary. The fields equipment, custody, scheduled, actual_return, estimate, actual_ready, hold, unknown, allocation and task describe the current unit. Last readiness is historical. Check custody and unknown before using it. Rental lines in confirmed bookings consume their committed interval. Issued units and unfinished return work use live custody and task estimates. Expired estimates without approval are uncertain. A prepared unit releases independently. No persistent impact monitoring, substitution or rescheduling is included. Future mutations must serialize the union of old and new bookings and units, invalidate, reevaluate and preserve historical facts in the same transaction.

# Rental Operations Center

Open **Rental Operations → Dashboard** as a Rental Manager. Rental Users and Technicians retain their existing workspaces. Dashboard access grants no Inventory permissions. Use **Refresh** after operational changes. Cards open current records, rows open existing booking, task or conflict forms, and **View all** expands each four-row preview. Opening a record never dispatches, approves or resolves anything.

The default scope is the current company. **All active companies** combines only enabled companies. Choose warehouse, category, product and equipment in that order. Changing a parent clears narrower selections. A pickup matching a product or equipment filter shows the full booking requirement and readiness of the selected units. Customer names are limited to readable contacts.

## Live operations

- Total counts active enrolled serials excluding retirement. Physical readiness requires a verified release, one free serial at the configured ready location, and no conflicting custody, preparation, hold or discrepancy. Future reservations do not remove physical readiness. Use **Availability** to check dates and the preparation interval before promising a unit. Its search creates no allocation.
- On rent counts distinct serials picked up and still outstanding. Overdue is the subset strictly past committed return. A partially returned booking contributes only outstanding units. Revised estimates never move the commitment. Upcoming pickups cover the next 24 hours. Due pickups are separate. Outstanding returns include later dates and indicate whether a revised ETA is known.
- Under turnaround includes open verification tasks and held work. Holds are also counted independently. Delayed means past the original target, even if a later estimate was approved. An expired forecast never releases a unit.
- The distribution assigns one category per unit. Inconsistent stock or contradictory workflow evidence goes to exceptions. Consistent issued units count as on rent, held work as on hold, normal returned work as turnaround and cleared idle units as ready. Opening checks remain unverified until approval. Distribution totals reconcile to the fleet. KPI subsets overlap.
- Affected counts distinct confirmed bookings with unresolved conflicts. Critical counts canonical unresolved critical records including acknowledgments. Monitoring shows the most recent equipment assessment, pending flags and units with no check or a check older than 15 minutes. The latest check is not proof of a complete cron cycle. Refresh reads current facts without running the monitor. A drill-down recomputes live membership and can differ after a concurrent change.

## Performance

The period affects reports only. Today is the user's local calendar day. Last 7 and 30 days include today and six or 29 preceding days. Month options use calendar months. Custom dates include both endpoints. Local midnights are independently converted to UTC, start inclusive and next midnight exclusive. Occupancy and exposure stop at the server snapshot, including on 23- and 25-hour days.

| Report | Calculation |
|---|---|
| Equipment utilization | Gross elapsed use is 100 × summed issued hours ÷ summed eligible hours. Merge overlapping actual pickup-to-return intervals per serial after clipping to the window. An ongoing rental stops at the earlier of snapshot and window end. Investigate any overlap flag. Completed counts use actual return dates. Grouping recalculates the ratio from hours. |
| Turnaround | Normal returns approved during the period. Measure return to final approval, including waits and inspections. Variance is elapsed minus original committed minutes. Equality is on time. Valid targets supply both chart series and the on-time denominator. Buckets begin on local days, Mondays for periods over 31 days or month starts over 120 days. Empty buckets are omitted. |
| Late returns | Completed allocations returned during the period. Positive minutes beyond the commitment at pickup count as delay. Divide late count by all completed returns and total delay by late count for the average delay. Live overdue time is separate. |
| Conflict resolution | Count detection and reopening events separately from resolutions. Duration starts at the corresponding episode start, including starts before the period. Unpaired resolutions have no measured duration. Reassessment alone adds no episode. A forecast improvement or cancellation does not prove dispatch. |

The denominator starts at enrollment and excludes archived intervals. Reopening resumes exposure. Holds and preparation remain eligible. Enrolled warehouse, company and serial identity cannot be changed. Category uses the current product classification. Historical transfers between warehouses are unsupported. The upgrade records a baseline for legacy units, without backdating it. Periods including unverifiable activity, missing enrollment or retirement without a timestamp show incomplete coverage and N/A utilization while retaining rental hours. A zero denominator also gives N/A.

**Reporting** opens the same four read-only reports with 40-row pages. Managers with standard Odoo export rights can export the full filtered detail as UTF-8 CSV. Timestamps include local offsets. Text with a formula prefix is escaped. No private notes or customer details are included. A fresh export may include changes since refresh. The server batches authorized queries and computes interval unions in memory. Very large date ranges cost more than narrow ones.

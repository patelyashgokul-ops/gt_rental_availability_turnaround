# Troubleshooting and support

| Symptom | Safe next step |
|---|---|
| A serial is missing | Check the active company, warehouse, variant and archive filter. Look for an existing registration before creating another. Match the company-owned lot to the serial-tracked goods variant. |
| Opening stock is unverified | Receive exactly one free, unpackaged unit at the configured ready location through Inventory. Verify opening stock, start opening inspection, complete the checks and request approval. |
| Dates are unavailable | Include the full preparation interval in both directions. Review committed pickups and actual custody. Search again after changing dates. An expired booking without proof of return needs investigation. |
| Still on rent or missing an estimate | Confirm the outstanding serials with the customer. Record a reliable expected return with its source, or leave it unknown. Receive each actual return once. |
| Preparation estimate expired | Check the task and propose a realistic time. A manager can publish a revision. Finish inspection and stock release before pickup. |
| Cannot submit or release | Check every mandatory result and explicitly handle optional items. Record required notes. A failed inspection or damaged return needs corrective work, manager authorization and a fresh attempt. The failed attempt stays visible. |
| Stock discrepancy or unexpected reservation | Stop dispatch. Check quantity, location, owner, package and outstanding transfers. Resolve unrelated reservations at their source. Follow the [reconciliation procedure](OPERATIONS.md). Escalate unexplained losses. |
| Pickup denied | Check the booking period, confirmation, every unit and the operator's Rental User or Manager and Inventory permissions. Collect all units together. |
| Approval denied | Verify manager and Inventory permissions, company selection, submission and custody. Document why early release is justified. |
| No alternative or dates rejected | Check same variant and warehouse, holds, active preparation and overlapping rentals. Reopen stale proposals. A manager must verify customer agreement and every active line before rescheduling. |
| Missing activity | Check the warehouse risk manager, company membership, role and conflict visibility. Review pending notices and the scheduled job with an administrator. Do not close unrelated activities. |
| Dashboard or export denied | Select authorized companies, reset stale filters and verify Rental Manager access. CSV also requires Odoo export permission. |
| Utilization unavailable | Choose a period with reliable enrollment and archive history and positive elapsed eligible hours. Missing earlier evidence cannot be reconstructed from current status. |

Email patelyash.gokul@gmail.com with the addon version, timezone, action, anonymized equipment reference and exact validation message. Remove personal information from screenshots. Never send credentials, database copies or unredacted logs.

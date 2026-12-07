---
name: capacity-planning
description: Use when the user wants to size instances for a load, plan headroom and growth, or check that a capacity or availability target is feasible.
---
# Capacity planning

1. Collect the inputs from the user; never invent them: peak requests per second, mean service time per request
   (latency in ms), how many requests one instance serves concurrently, the target utilization (default 0.7),
   spare instances for redundancy (N+1 means 1), the growth rate per period and the planning horizon.
2. Call `plan_capacity`. By Little's law the requests in flight are qps x latency; instances =
   ceil(in flight / (concurrency per instance x target utilization)), plus the headroom. Show the projection per
   period and the peak instance count with headroom.
3. If the plan relies on redundancy for availability, call `calculate_availability` (`k_of_n` with k = instances
   needed and n = instances with headroom) to show what the headroom buys.
4. If an SLO exists or is being set, call `calculate_error_budget` to relate capacity risk to the error budget.
5. With the user's agreement, record the result as a DFX requirement with `add_dfx_requirement` (dimension
   `scalability` or `performance`, the target as a measurable statement, and the NFR it derives from). Call
   `list_dfx_items` to confirm.

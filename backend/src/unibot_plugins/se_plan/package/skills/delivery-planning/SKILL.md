---
name: delivery-planning
description: "Use when the user wants a delivery plan: break the design into tasks, estimate them with PERT, find the critical path, plan sprints for the team capacity, set milestones, track progress and draw a Gantt chart."
---
# Delivery planning

Every call names the project explicitly with `project_id`. The design comes from the Architecture Designer
(`unibot.se.arch`), the API Contract Designer (`unibot.se.api`) and the DFX Designer (`unibot.se.dfx`).

1. Call `generate_wbs`. It creates one build task per component (external systems excluded), one task per API
   operation (depending on its component's task) and one task per DFX item, traced to their sources. Re-running
   adds only tasks for new upstream items. Add work the design cannot show (setup, migration, documentation) with
   `add_task`.
2. Estimate every task with the user: `add_task` with `task_id` and three-point hours (optimistic <= most likely
   <= pessimistic). Ask for ranges, not single numbers; a wide range is honest uncertainty. Set `depends_on`
   where one task needs another first; cycles are refused.
3. Call `compute_critical_path`. Explain the critical path, the project duration and which tasks have slack (total
   float) and could slip without delaying delivery.
4. Call `estimate_pert` with the project and, when the user has a deadline, `target_hours`. Report the probability
   of meeting it and the P80/P90 estimates; never present the mean as a commitment.
5. Call `plan_sprints` with the team's capacity per sprint. Explain the unscheduled tasks and their reasons (split
   tasks larger than a sprint, break cycles).
6. Define the delivery milestones with `define_milestone` (the tasks each requires, a target date, required for
   the release or not). Track progress with `add_task` status updates (todo, in_progress, blocked, done) and mark a
   milestone `achieved` only when all its tasks are done.
7. Call `evaluate_milestones`. The Release Manager (`unibot.se.rel`) reads this gate as `plan.milestones`: it fails
   while required milestones have open tasks or are missed, or a critical risk has no plan (risk-management
   skill), and passes when every required milestone is achieved.
8. Call `render_gantt` and give the user the document path. `list_plan` shows everything, including suspect links
   to upstream items that changed. Delete a task with `delete_task` only after the user confirms.

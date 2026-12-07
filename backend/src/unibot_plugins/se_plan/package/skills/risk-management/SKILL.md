---
name: risk-management
description: "Use when the user wants to manage delivery risks: import failure modes and open threats as risks, score probability and impact, plan mitigations, read the risk heatmap and clear critical risks from the milestone gate."
---
# Risk management

Every call names the project explicitly with `project_id`.

1. Call `import_upstream_risks`. It imports unmitigated failure modes of the DFX Designer (`unibot.se.dfx`) and open
   High/Critical threats of the Security Analyst (`unibot.se.sec`) as risks, each traced to its origin. Re-running
   never duplicates a risk and reports imported risks whose origin is now resolved upstream.
2. Add risks the documents cannot show (staffing, vendor, schedule, scope) with `add_risk`: title, probability and
   impact on 1-5 (score = probability x impact), category and an owner the user names.
3. Call `risk_heatmap`. Walk the user through the 5x5 matrix from the top right: critical risks (score >= 15)
   first, then high (>= 10).
4. For each critical or high risk agree a mitigation plan and an owner with the user and record it with `add_risk`
   and its `risk_id`. Move the status as work progresses: mitigating, mitigated, accepted (only when the user
   explicitly accepts the risk) or closed. When an imported risk is resolved upstream, confirm with the user and
   set it to mitigated or closed.
5. Call `evaluate_milestones`: an open critical risk without a mitigation plan fails the milestone gate that the
   Release Manager (`unibot.se.rel`) reads. `list_plan` shows the risks with suspect links to changed upstream items.

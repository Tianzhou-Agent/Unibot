---
name: design-architecture
description: "Use when the user wants to design or review a system's architecture: components and dependencies, cycles and instability, layer rules, allocating requirements to components, and C4 diagrams."
---
# Design architecture

Every call names the project explicitly with `project_id`; the project and its requirements come from the
Requirements Analyst (`unibot.se.req`).

1. Call `list_architecture` to see what exists and any suspect links (requirements that changed since they were
   allocated). Review suspect items with the user first.
2. Components: for each building block call `add_component` with its kind (service, gateway, datastore, queue,
   cache, worker, external, ui), its layer, responsibilities, owner and tech stack. Ask the user; never invent
   technology choices.
3. Dependencies: call `add_dependency` for each call or message flow (source -> target), with the protocol, sync or
   async, what data flows and its classification (public, internal, confidential, restricted). The Security
   Analyst (`unibot.se.sec`) imports these as data flows, so classify sensitive data honestly.
4. Call `analyze_dependencies`. Explain every cycle (a strongly connected component), god-component candidates,
   orphans and stable-dependencies violations (a component depending on a less stable one, I = Ce / (Ca + Ce)).
   Propose concrete fixes: invert a dependency, extract an interface, split a component.
5. Call `check_layer_rules`. Without configured rules it uses presentation > application > domain >
   infrastructure; a team's own layering is set by an ADR (see the decision-records skill). Report each
   violating DEP- edge.
6. Call `allocate_requirements` so every active requirement is realized by at least one component; the result
   lists those still unallocated. Re-allocate a requirement after reviewing a suspect link.
7. Call `render_c4_diagram` (container view first, then the context view) and show the user the Mermaid text and
   the Markdown document it saved under `arch/diagrams/`.
8. Use `remove_component` only after the user confirms; report the ADRs and other stages' documents it lists.

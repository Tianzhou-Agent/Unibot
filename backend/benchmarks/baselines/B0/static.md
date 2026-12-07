# Static catalog benchmark: B0

- git: `00f49a3` (backend/src modified: True)
- tokens: `o200k_base`; canonical JSON: `json.dumps(value, sort_keys=True, separators=(",", ":"))`

## Cross-tier scaling (entry turn)

| tier | registered | routable | entry functions | entry tools tok | entry request tok | entry repo calls | entry SQL stmts | open_scope repo calls |
|---|---|---|---|---|---|---|---|---|
| `as-shipped` | 3 | 2 | 11 | 1566 | 2140 | 48 | 56 | 23 |
| `R0` | 9 | 7 | 16 | 2263 | 2837 | 66 | 74 | 41 |
| `R1` | 19 | 17 | 26 | 4779 | 5353 | 96 | 104 | 71 |
| `S30` | 30 | 23 | 32 | 6111 | 6685 | 120 | 128 | 95 |
| `S100` | 100 | 74 | 83 | 17548 | 18122 | 291 | 299 | 266 |
| `S300` | 300 | 214 | 223 | 48877 | 49451 | 771 | 779 | 746 |

Linear fits `y = a + b * N` (ordinary least squares over the tiers above):

| metric | N | a | b | R^2 | fit |
|---|---|---|---|---|---|
| `entry.tool_count` | routable_ainas | 9.00 | 1.000 | 1.0000 | 9.0 + 1.00 * routable |
| `entry.tools_tokens` | routable_ainas | 940.49 | 224.039 | 0.9999 | 940.5 + 224.04 * routable |
| `entry.request_tokens` | routable_ainas | 1514.49 | 224.039 | 0.9999 | 1514.5 + 224.04 * routable |
| `entry.repository_calls` | registered_ainas | 46.00 | 2.421 | 0.9998 | 46.0 + 2.42 * registered |
| `entry.sql_statements` | registered_ainas | 54.00 | 2.421 | 0.9998 | 54.0 + 2.42 * registered |
| `open_scope.repository_calls` | registered_ainas | 21.00 | 2.421 | 0.9998 | 21.0 + 2.42 * registered |

## Tier `as-shipped`

The three built-in AINAs (memory, documents, scheduler); no packages.

- bundled AINAs (`bundled_ainas`): `none`

### Inventory

| AINA | category | runtime | status | installation | MCP tools | model-visible | app-only | canvas tools | skills |
|---|---|---|---|---|---|---|---|---|---|
| `unibot-documents` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-memory` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-scheduler` | built-in | builtin | registered | implicit | - | - | - | - | - |

- registered AINAs: 3 (built-in 3); package MCP tools: 0 (0 model-visible, 0 app-only); canvas tools: 0; skills: 0
- routable AINAs (2): `unibot-documents`, `unibot-memory`
- run-registered functions (every capability registered as a tool): 35
- entry wire: 11 functions

### Wire (per model request)

| turn | call | functions | by kind | tools tok | tools B | system tok | messages tok | request tok | request B |
|---|---|---|---|---|---|---|---|---|---|
| entry | 0 | 11 | aina 2, builtin 9 | 1566 | 6984 | 534 | 562 | 2140 | 9724 |
| entry_warm | 0 | 11 | aina 2, builtin 9 | 1566 | 6984 | 534 | 562 | 2140 | 9724 |
| scoped:unibot-documents | 0 | 28 | aina 1, builtin 27 | 3622 | 16327 | 1252 | 1310 | 4944 | 22777 |
| scoped:unibot-memory | 0 | 9 | aina 1, builtin 8 | 1135 | 5116 | 338 | 377 | 1524 | 6954 |
| activate | 0 | 11 | aina 2, builtin 9 | 1566 | 6984 | 534 | 562 | 2140 | 9724 |
| activate | 1 | 28 | aina 1, builtin 27 | 3622 | 16327 | 1252 | 1559 | 5193 | 23871 |
| resume | 0 | 11 | aina 2, builtin 9 | 1566 | 6984 | 534 | 562 | 2140 | 9724 |
| resume | 1 | 28 | aina 1, builtin 27 | 3622 | 16327 | 1252 | 1559 | 5193 | 23871 |
| resume | 2 | 28 | aina 1, builtin 27 | 3622 | 16327 | 1252 | 1656 | 5290 | 24332 |

### Storage and latency (per turn)

| turn | repo calls | top methods | SQL stmts | SQL by verb | scope repo calls | scope ms | turn ms | SQL turn ms |
|---|---|---|---|---|---|---|---|---|
| entry | 48 | get_aina 9, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 56 | INSERT 3, SELECT 49, UPDATE 4 | open_scope 23 | 3.5 | 30 | 81 |
| entry_warm | 48 | get_aina 9, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 56 | INSERT 3, SELECT 49, UPDATE 4 | open_scope 23 | 3.7 | 33 | 78 |
| scoped:unibot-documents | 48 | get_aina 9, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 59 | INSERT 3, SELECT 51, UPDATE 5 | open_scope 23 | 3.8 | 43 | 94 |
| scoped:unibot-memory | 48 | get_aina 9, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 59 | INSERT 3, SELECT 51, UPDATE 5 | open_scope 23 | 4.1 | 28 | 81 |
| activate | 72 | add_trace_event 12, get_aina 12, list_ainas 8, list_installations 6, finish_trace_span 4, list_tools 4 | 77 | INSERT 4, SELECT 67, UPDATE 6 | open_scope 23 | 3.3 | 64 | 134 |
| resume | 126 | add_trace_event 21, get_aina 21, list_ainas 13, list_installations 10, list_tools 7, finish_trace_span 6 | 139 | INSERT 7, SELECT 120, UPDATE 12 | open_scope 23 / resume_scope 22 | 3.4 / 3.8 | 116 | 239 |

### Invariants

- every advertised function name matches `^[A-Za-z0-9_-]{1,64}$` and is unique per request: pass
- `unibot.image-recognition` (app-only tools) absent from the entry surface: pass (advertised anywhere: none)
- `unibot-scheduler` never a routable entry: pass (advertised anywhere: False)
- uninstalled AINAs never routable or advertised: pass (advertised anywhere: none)
- AINAs with an inactive installation or record (suspended, disabled, revoked) never routable or advertised: pass (advertised anywhere: none)
- every installed synthetic AINA routable; the bundled SE AINAs routable exactly when bundled: pass
- Host API calls of in-process servers reach the benchmarked app (default; default base `http://benchmark.invalid/aina-host/v1`), and the default transport is restored after each run: pass
- entry wire equals the scope the provider opened: pass
- two consecutive runs (in memory, and on SQLite) identical except timings: pass
- resume after approval: `resume_scope` reopened scope `unibot-documents`, advertising 28 functions (the activated scope advertised 28; same surface: True); 35 run-registered

## Tier `R0`

as-shipped plus the six AINA 2.0 example packages, registered and installed for the actor.

- bundled AINAs (`bundled_ainas`): `none`

### Inventory

| AINA | category | runtime | status | installation | MCP tools | model-visible | app-only | canvas tools | skills |
|---|---|---|---|---|---|---|---|---|---|
| `com.example.expenses` | example | package | registered | active | 5 | 4 | 1 | 1 | 2 |
| `com.example.whiteboard` | example | package | registered | active | 2 | 1 | 1 | 6 | 1 |
| `local.excalidraw` | example | package | registered | active | 25 | 25 | 0 | 0 | 1 |
| `local.pptist` | example | package | registered | active | 4 | 2 | 2 | 13 | 1 |
| `unibot-documents` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-memory` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-scheduler` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot.code-runner` | example | package | registered | active | 3 | 3 | 0 | 0 | 0 |
| `unibot.image-recognition` | example | package | registered | active | 2 | 0 | 2 | 0 | 0 |

- registered AINAs: 9 (built-in 3, example 6); package MCP tools: 41 (35 model-visible, 6 app-only); canvas tools: 20; skills: 5
- routable AINAs (7): `com.example.expenses`, `com.example.whiteboard`, `local.excalidraw`, `local.pptist`, `unibot-documents`, `unibot-memory`, `unibot.code-runner`
- run-registered functions (every capability registered as a tool): 100
- entry wire: 16 functions

### Wire (per model request)

| turn | call | functions | by kind | tools tok | tools B | system tok | messages tok | request tok | request B |
|---|---|---|---|---|---|---|---|---|---|
| entry | 0 | 16 | aina 7, builtin 9 | 2263 | 10217 | 534 | 562 | 2837 | 12957 |
| entry_warm | 0 | 16 | aina 7, builtin 9 | 2263 | 10217 | 534 | 562 | 2837 | 12957 |
| scoped:com.example.expenses | 0 | 16 | aina 6, builtin 4, canvas 1, mcp 4, skill 1 | 2036 | 9137 | 304 | 338 | 2386 | 10835 |
| scoped:local.excalidraw | 0 | 36 | aina 6, builtin 4, mcp 25, skill 1 | 5353 | 22736 | 297 | 330 | 5695 | 24353 |
| activate | 0 | 16 | aina 7, builtin 9 | 2263 | 10217 | 534 | 562 | 2837 | 12957 |
| activate | 1 | 16 | aina 6, builtin 4, canvas 1, mcp 4, skill 1 | 2036 | 9137 | 304 | 555 | 2603 | 11708 |
| resume | 0 | 16 | aina 7, builtin 9 | 2263 | 10217 | 534 | 562 | 2837 | 12957 |
| resume | 1 | 16 | aina 6, builtin 4, canvas 1, mcp 4, skill 1 | 2036 | 9137 | 304 | 555 | 2603 | 11708 |
| resume | 2 | 16 | aina 6, builtin 4, canvas 1, mcp 4, skill 1 | 2036 | 9137 | 304 | 709 | 2757 | 12417 |

### Storage and latency (per turn)

| turn | repo calls | top methods | SQL stmts | SQL by verb | scope repo calls | scope ms | turn ms | SQL turn ms |
|---|---|---|---|---|---|---|---|---|
| entry | 66 | get_aina 27, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 74 | INSERT 3, SELECT 67, UPDATE 4 | open_scope 41 | 19.2 | 57 | 127 |
| entry_warm | 66 | get_aina 27, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 74 | INSERT 3, SELECT 67, UPDATE 4 | open_scope 41 | 21.2 | 57 | 115 |
| scoped:com.example.expenses | 66 | get_aina 27, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 77 | INSERT 3, SELECT 69, UPDATE 5 | open_scope 41 | 20.9 | 53 | 119 |
| scoped:local.excalidraw | 66 | get_aina 27, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 77 | INSERT 3, SELECT 69, UPDATE 5 | open_scope 41 | 20.4 | 67 | 133 |
| activate | 96 | get_aina 36, add_trace_event 12, list_ainas 8, list_installations 6, finish_trace_span 4, list_tools 4 | 101 | INSERT 4, SELECT 91, UPDATE 6 | open_scope 41 | 19.8 | 84 | 173 |
| resume | 170 | get_aina 64, add_trace_event 21, list_ainas 13, list_installations 10, list_tools 7, finish_trace_span 6 | 182 | INSERT 7, SELECT 163, UPDATE 12 | open_scope 41 / resume_scope 40 | 19.9 / 20.2 | 319 | 517 |

### Invariants

- every advertised function name matches `^[A-Za-z0-9_-]{1,64}$` and is unique per request: pass
- `unibot.image-recognition` (app-only tools) absent from the entry surface: pass (advertised anywhere: none)
- `unibot-scheduler` never a routable entry: pass (advertised anywhere: False)
- uninstalled AINAs never routable or advertised: pass (advertised anywhere: none)
- AINAs with an inactive installation or record (suspended, disabled, revoked) never routable or advertised: pass (advertised anywhere: none)
- every installed synthetic AINA routable; the bundled SE AINAs routable exactly when bundled: pass
- Host API calls of in-process servers reach the benchmarked app (default, expenses-aina, whiteboard-aina; default base `http://benchmark.invalid/aina-host/v1`), and the default transport is restored after each run: pass
- entry wire equals the scope the provider opened: pass
- two consecutive runs (in memory, and on SQLite) identical except timings: pass
- resume after approval: `resume_scope` reopened scope `com.example.expenses`, advertising 16 functions (the activated scope advertised 16; same surface: True); 100 run-registered

## Tier `R1`

R0 plus the ten bundled first-party Software Engineering AINAs (unibot.se.*).

- bundled AINAs (`bundled_ainas`): `all`

### Inventory

| AINA | category | runtime | status | installation | MCP tools | model-visible | app-only | canvas tools | skills |
|---|---|---|---|---|---|---|---|---|---|
| `com.example.expenses` | example | package | registered | active | 5 | 4 | 1 | 1 | 2 |
| `com.example.whiteboard` | example | package | registered | active | 2 | 1 | 1 | 6 | 1 |
| `local.excalidraw` | example | package | registered | active | 25 | 25 | 0 | 0 | 1 |
| `local.pptist` | example | package | registered | active | 4 | 2 | 2 | 13 | 1 |
| `unibot-documents` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-memory` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-scheduler` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot.code-runner` | example | package | registered | active | 3 | 3 | 0 | 0 | 0 |
| `unibot.image-recognition` | example | package | registered | active | 2 | 0 | 2 | 0 | 0 |
| `unibot.se.api` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.arch` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.code` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.dfx` | bundled | package | registered | implicit | 14 | 14 | 0 | 0 | 3 |
| `unibot.se.dlv` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 3 |
| `unibot.se.plan` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.rel` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.req` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 3 |
| `unibot.se.sec` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.test` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |

- registered AINAs: 19 (built-in 3, bundled 10, example 6); package MCP tools: 169 (163 model-visible, 6 app-only); canvas tools: 20; skills: 28
- routable AINAs (17): `com.example.expenses`, `com.example.whiteboard`, `local.excalidraw`, `local.pptist`, `unibot-documents`, `unibot-memory`, `unibot.code-runner`, `unibot.se.api`, `unibot.se.arch`, `unibot.se.code`, `unibot.se.dfx`, `unibot.se.dlv`, `unibot.se.plan`, `unibot.se.rel`, `unibot.se.req`, `unibot.se.sec`, `unibot.se.test`
- run-registered functions (every capability registered as a tool): 248
- entry wire: 26 functions

### Wire (per model request)

| turn | call | functions | by kind | tools tok | tools B | system tok | messages tok | request tok | request B |
|---|---|---|---|---|---|---|---|---|---|
| entry | 0 | 26 | aina 17, builtin 9 | 4779 | 22028 | 534 | 562 | 5353 | 24768 |
| entry_warm | 0 | 26 | aina 17, builtin 9 | 4779 | 22028 | 534 | 562 | 5353 | 24768 |
| scoped:unibot.se.dfx | 0 | 35 | aina 16, builtin 4, mcp 14, skill 1 | 7673 | 32176 | 392 | 427 | 8112 | 34232 |
| scoped:local.excalidraw | 0 | 46 | aina 16, builtin 4, mcp 25, skill 1 | 7869 | 34547 | 297 | 330 | 8211 | 36164 |
| activate | 0 | 26 | aina 17, builtin 9 | 4779 | 22028 | 534 | 562 | 5353 | 24768 |
| activate | 1 | 34 | aina 16, builtin 4, mcp 13, skill 1 | 7667 | 32420 | 382 | 794 | 8473 | 35827 |
| resume | 0 | 26 | aina 17, builtin 9 | 4779 | 22028 | 534 | 562 | 5353 | 24768 |
| resume | 1 | 34 | aina 16, builtin 4, mcp 13, skill 1 | 7667 | 32420 | 382 | 794 | 8473 | 35827 |
| resume | 2 | 34 | aina 16, builtin 4, mcp 13, skill 1 | 7667 | 32420 | 382 | 1054 | 8733 | 36847 |

### Storage and latency (per turn)

| turn | repo calls | top methods | SQL stmts | SQL by verb | scope repo calls | scope ms | turn ms | SQL turn ms |
|---|---|---|---|---|---|---|---|---|
| entry | 96 | get_aina 57, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 104 | INSERT 3, SELECT 97, UPDATE 4 | open_scope 71 | 76.0 | 132 | 203 |
| entry_warm | 96 | get_aina 57, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 104 | INSERT 3, SELECT 97, UPDATE 4 | open_scope 71 | 87.7 | 167 | 481 |
| scoped:unibot.se.dfx | 96 | get_aina 57, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 107 | INSERT 3, SELECT 99, UPDATE 5 | open_scope 71 | 88.2 | 157 | 220 |
| scoped:local.excalidraw | 96 | get_aina 57, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 107 | INSERT 3, SELECT 99, UPDATE 5 | open_scope 71 | 80.2 | 151 | 217 |
| activate | 136 | get_aina 76, add_trace_event 12, list_ainas 8, list_installations 6, finish_trace_span 4, list_tools 4 | 141 | INSERT 4, SELECT 131, UPDATE 6 | open_scope 71 | 290.3 | 427 | 307 |
| resume | 242 | get_aina 138, add_trace_event 21, list_ainas 13, list_installations 10, list_tools 7, finish_trace_span 6 | 254 | INSERT 7, SELECT 235, UPDATE 12 | open_scope 71 / resume_scope 70 | 77.2 / 76.2 | 396 | 819 |

### Invariants

- every advertised function name matches `^[A-Za-z0-9_-]{1,64}$` and is unique per request: pass
- `unibot.image-recognition` (app-only tools) absent from the entry surface: pass (advertised anywhere: none)
- `unibot-scheduler` never a routable entry: pass (advertised anywhere: False)
- uninstalled AINAs never routable or advertised: pass (advertised anywhere: none)
- AINAs with an inactive installation or record (suspended, disabled, revoked) never routable or advertised: pass (advertised anywhere: none)
- every installed synthetic AINA routable; the bundled SE AINAs routable exactly when bundled: pass
- Host API calls of in-process servers reach the benchmarked app (default, expenses-aina, whiteboard-aina; default base `http://unibot/aina-host/v1`), and the default transport is restored after each run: pass
- entry wire equals the scope the provider opened: pass
- two consecutive runs (in memory, and on SQLite) identical except timings: pass
- resume after approval: `resume_scope` reopened scope `unibot.se.req`, advertising 34 functions (the activated scope advertised 34; same surface: True); 248 run-registered

## Tier `S30`

R1 plus seeded synthetic AINA 2.0 packages up to 30 registered AINAs, in every lifecycle state (installed, uninstalled, suspended, disabled, revoked, app-only).

- bundled AINAs (`bundled_ainas`): `all`
- synthetic packages: 11 (seed 20261204): installed 6, uninstalled 1, suspended 1, disabled 1, revoked 1, app_only 1

### Inventory

| AINA | category | runtime | status | installation | MCP tools | model-visible | app-only | canvas tools | skills |
|---|---|---|---|---|---|---|---|---|---|
| `com.example.expenses` | example | package | registered | active | 5 | 4 | 1 | 1 | 2 |
| `com.example.whiteboard` | example | package | registered | active | 2 | 1 | 1 | 6 | 1 |
| `local.excalidraw` | example | package | registered | active | 25 | 25 | 0 | 0 | 1 |
| `local.pptist` | example | package | registered | active | 4 | 2 | 2 | 13 | 1 |
| `unibot-documents` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-memory` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-scheduler` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot.code-runner` | example | package | registered | active | 3 | 3 | 0 | 0 | 0 |
| `unibot.image-recognition` | example | package | registered | active | 2 | 0 | 2 | 0 | 0 |
| `unibot.se.api` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.arch` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.code` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.dfx` | bundled | package | registered | implicit | 14 | 14 | 0 | 0 | 3 |
| `unibot.se.dlv` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 3 |
| `unibot.se.plan` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.rel` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.req` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 3 |
| `unibot.se.sec` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.test` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |

Synthetic packages by lifecycle state (full per-AINA inventory in `static.json`):

| lifecycle state | AINAs | MCP tools | model-visible | app-only | skills |
|---|---|---|---|---|---|
| synthetic-app_only | 1 | 14 | 0 | 14 | 0 |
| synthetic-disabled | 1 | 10 | 10 | 0 | 2 |
| synthetic-installed | 6 | 67 | 67 | 0 | 16 |
| synthetic-revoked | 1 | 10 | 10 | 0 | 2 |
| synthetic-suspended | 1 | 14 | 14 | 0 | 2 |
| synthetic-uninstalled | 1 | 14 | 14 | 0 | 2 |

Synthetic packages by domain (full per-AINA inventory in `static.json`):

| domain | AINAs | MCP tools | model-visible | app-only | skills |
|---|---|---|---|---|---|
| api-contracts | 1 | 10 | 10 | 0 | 2 |
| architecture | 1 | 10 | 10 | 0 | 3 |
| data-pipelines | 1 | 11 | 11 | 0 | 3 |
| delivery-tracking | 1 | 12 | 12 | 0 | 2 |
| incident-response | 1 | 14 | 14 | 0 | 2 |
| observability | 1 | 13 | 13 | 0 | 3 |
| release-management | 1 | 14 | 0 | 14 | 0 |
| reliability | 1 | 11 | 11 | 0 | 3 |
| requirements | 1 | 10 | 10 | 0 | 2 |
| security | 1 | 10 | 10 | 0 | 2 |
| test-management | 1 | 14 | 14 | 0 | 2 |

- registered AINAs: 30 (built-in 3, bundled 10, example 6, synthetic-app_only 1, synthetic-disabled 1, synthetic-installed 6, synthetic-revoked 1, synthetic-suspended 1, synthetic-uninstalled 1); package MCP tools: 298 (278 model-visible, 20 app-only); canvas tools: 20; skills: 52
- routable AINAs (23): `com.acmesoft.architecture`, `com.acmesoft.data-pipelines`, `com.acmesoft.delivery-tracking`, `com.acmesoft.observability`, `com.acmesoft.reliability`, `com.acmesoft.requirements`, `com.example.expenses`, `com.example.whiteboard`, `local.excalidraw`, `local.pptist`, `unibot-documents`, `unibot-memory`, `unibot.code-runner`, `unibot.se.api`, `unibot.se.arch`, `unibot.se.code`, `unibot.se.dfx`, `unibot.se.dlv`, `unibot.se.plan`, `unibot.se.rel`, `unibot.se.req`, `unibot.se.sec`, `unibot.se.test`
- run-registered functions (every capability registered as a tool): 328
- entry wire: 32 functions

### Wire (per model request)

| turn | call | functions | by kind | tools tok | tools B | system tok | messages tok | request tok | request B |
|---|---|---|---|---|---|---|---|---|---|
| entry | 0 | 32 | aina 23, builtin 9 | 6111 | 28615 | 534 | 562 | 6685 | 31355 |
| entry_warm | 0 | 32 | aina 23, builtin 9 | 6111 | 28615 | 534 | 562 | 6685 | 31355 |
| scoped:unibot.se.dfx | 0 | 41 | aina 22, builtin 4, mcp 14, skill 1 | 9005 | 38763 | 392 | 427 | 9444 | 40819 |
| scoped:local.excalidraw | 0 | 52 | aina 22, builtin 4, mcp 25, skill 1 | 9201 | 41134 | 297 | 330 | 9543 | 42751 |
| activate | 0 | 32 | aina 23, builtin 9 | 6111 | 28615 | 534 | 562 | 6685 | 31355 |
| activate | 1 | 40 | aina 22, builtin 4, mcp 13, skill 1 | 8999 | 39007 | 382 | 846 | 9857 | 42607 |
| resume | 0 | 32 | aina 23, builtin 9 | 6111 | 28615 | 534 | 562 | 6685 | 31355 |
| resume | 1 | 40 | aina 22, builtin 4, mcp 13, skill 1 | 8999 | 39007 | 382 | 846 | 9857 | 42607 |
| resume | 2 | 40 | aina 22, builtin 4, mcp 13, skill 1 | 8999 | 39007 | 382 | 1106 | 10117 | 43627 |

### Storage and latency (per turn)

| turn | repo calls | top methods | SQL stmts | SQL by verb | scope repo calls | scope ms | turn ms | SQL turn ms |
|---|---|---|---|---|---|---|---|---|
| entry | 120 | get_aina 81, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 128 | INSERT 3, SELECT 121, UPDATE 4 | open_scope 95 | 120.0 | 617 | 443 |
| entry_warm | 120 | get_aina 81, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 128 | INSERT 3, SELECT 121, UPDATE 4 | open_scope 95 | 113.4 | 345 | 787 |
| scoped:unibot.se.dfx | 120 | get_aina 81, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 131 | INSERT 3, SELECT 123, UPDATE 5 | open_scope 95 | 117.9 | 364 | 477 |
| scoped:local.excalidraw | 120 | get_aina 81, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 131 | INSERT 3, SELECT 123, UPDATE 5 | open_scope 95 | 338.0 | 582 | 479 |
| activate | 168 | get_aina 108, add_trace_event 12, list_ainas 8, list_installations 6, finish_trace_span 4, list_tools 4 | 173 | INSERT 4, SELECT 163, UPDATE 6 | open_scope 95 | 112.9 | 446 | 899 |
| resume | 298 | get_aina 194, add_trace_event 21, list_ainas 13, list_installations 10, list_tools 7, finish_trace_span 6 | 310 | INSERT 7, SELECT 291, UPDATE 12 | open_scope 95 / resume_scope 94 | 347.0 / 118.4 | 1071 | 1427 |

### Invariants

- every advertised function name matches `^[A-Za-z0-9_-]{1,64}$` and is unique per request: pass
- `unibot.image-recognition` (app-only tools) absent from the entry surface: pass (advertised anywhere: none)
- `unibot-scheduler` never a routable entry: pass (advertised anywhere: False)
- uninstalled AINAs never routable or advertised: pass (advertised anywhere: none)
- AINAs with an inactive installation or record (suspended, disabled, revoked) never routable or advertised: pass (advertised anywhere: none)
- every installed synthetic AINA routable; the bundled SE AINAs routable exactly when bundled: pass
- Host API calls of in-process servers reach the benchmarked app (default, expenses-aina, whiteboard-aina; default base `http://unibot/aina-host/v1`), and the default transport is restored after each run: pass
- entry wire equals the scope the provider opened: pass
- two consecutive runs (in memory, and on SQLite) identical except timings: pass
- resume after approval: `resume_scope` reopened scope `unibot.se.req`, advertising 40 functions (the activated scope advertised 40; same surface: True); 328 run-registered

## Tier `S100`

R1 plus seeded synthetic AINA 2.0 packages up to 100 registered AINAs, in every lifecycle state (installed, uninstalled, suspended, disabled, revoked, app-only).

- bundled AINAs (`bundled_ainas`): `all`
- synthetic packages: 81 (seed 20261204): installed 57, uninstalled 8, suspended 4, disabled 4, revoked 4, app_only 4

### Inventory

| AINA | category | runtime | status | installation | MCP tools | model-visible | app-only | canvas tools | skills |
|---|---|---|---|---|---|---|---|---|---|
| `com.example.expenses` | example | package | registered | active | 5 | 4 | 1 | 1 | 2 |
| `com.example.whiteboard` | example | package | registered | active | 2 | 1 | 1 | 6 | 1 |
| `local.excalidraw` | example | package | registered | active | 25 | 25 | 0 | 0 | 1 |
| `local.pptist` | example | package | registered | active | 4 | 2 | 2 | 13 | 1 |
| `unibot-documents` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-memory` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-scheduler` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot.code-runner` | example | package | registered | active | 3 | 3 | 0 | 0 | 0 |
| `unibot.image-recognition` | example | package | registered | active | 2 | 0 | 2 | 0 | 0 |
| `unibot.se.api` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.arch` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.code` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.dfx` | bundled | package | registered | implicit | 14 | 14 | 0 | 0 | 3 |
| `unibot.se.dlv` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 3 |
| `unibot.se.plan` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.rel` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.req` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 3 |
| `unibot.se.sec` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.test` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |

Synthetic packages by lifecycle state (full per-AINA inventory in `static.json`):

| lifecycle state | AINAs | MCP tools | model-visible | app-only | skills |
|---|---|---|---|---|---|
| synthetic-app_only | 4 | 53 | 0 | 53 | 0 |
| synthetic-disabled | 4 | 46 | 46 | 0 | 8 |
| synthetic-installed | 57 | 701 | 701 | 0 | 139 |
| synthetic-revoked | 4 | 49 | 49 | 0 | 11 |
| synthetic-suspended | 4 | 47 | 47 | 0 | 9 |
| synthetic-uninstalled | 8 | 100 | 100 | 0 | 20 |

Synthetic packages by domain (full per-AINA inventory in `static.json`):

| domain | AINAs | MCP tools | model-visible | app-only | skills |
|---|---|---|---|---|---|
| api-contracts | 7 | 84 | 70 | 14 | 15 |
| architecture | 7 | 84 | 84 | 0 | 16 |
| cloud-cost | 6 | 72 | 58 | 14 | 14 |
| data-pipelines | 6 | 76 | 76 | 0 | 15 |
| delivery-tracking | 7 | 86 | 86 | 0 | 16 |
| incident-response | 6 | 72 | 72 | 0 | 14 |
| observability | 7 | 85 | 85 | 0 | 19 |
| release-management | 7 | 90 | 90 | 0 | 16 |
| reliability | 7 | 76 | 76 | 0 | 18 |
| requirements | 7 | 86 | 86 | 0 | 17 |
| security | 7 | 90 | 79 | 11 | 13 |
| test-management | 7 | 95 | 81 | 14 | 14 |

- registered AINAs: 100 (built-in 3, bundled 10, example 6, synthetic-app_only 4, synthetic-disabled 4, synthetic-installed 57, synthetic-revoked 4, synthetic-suspended 4, synthetic-uninstalled 8); package MCP tools: 1165 (1106 model-visible, 59 app-only); canvas tools: 20; skills: 215
- routable AINAs (74): `com.example.expenses`, `com.example.whiteboard`, `local.excalidraw`, `local.pptist`, `unibot-documents`, `unibot-memory`, `unibot.code-runner`, `unibot.se.api`, `unibot.se.arch`, `unibot.se.code`, `unibot.se.dfx`, `unibot.se.dlv`, `unibot.se.plan`, `unibot.se.rel`, `unibot.se.req`, `unibot.se.sec`, `unibot.se.test`, and 57 synthetic
- run-registered functions (every capability registered as a tool): 1067
- entry wire: 83 functions

### Wire (per model request)

| turn | call | functions | by kind | tools tok | tools B | system tok | messages tok | request tok | request B |
|---|---|---|---|---|---|---|---|---|---|
| entry | 0 | 83 | aina 74, builtin 9 | 17548 | 85510 | 534 | 562 | 18122 | 88250 |
| entry_warm | 0 | 83 | aina 74, builtin 9 | 17548 | 85510 | 534 | 562 | 18122 | 88250 |
| scoped:unibot.se.dfx | 0 | 92 | aina 73, builtin 4, mcp 14, skill 1 | 20442 | 95658 | 392 | 427 | 20881 | 97714 |
| scoped:local.excalidraw | 0 | 103 | aina 73, builtin 4, mcp 25, skill 1 | 20638 | 98029 | 297 | 330 | 20980 | 99646 |
| activate | 0 | 83 | aina 74, builtin 9 | 17548 | 85510 | 534 | 562 | 18122 | 88250 |
| activate | 1 | 91 | aina 73, builtin 4, mcp 13, skill 1 | 20436 | 95902 | 382 | 1275 | 21723 | 101246 |
| resume | 0 | 83 | aina 74, builtin 9 | 17548 | 85510 | 534 | 562 | 18122 | 88250 |
| resume | 1 | 91 | aina 73, builtin 4, mcp 13, skill 1 | 20436 | 95902 | 382 | 1275 | 21723 | 101246 |
| resume | 2 | 91 | aina 73, builtin 4, mcp 13, skill 1 | 20436 | 95902 | 382 | 1535 | 21983 | 102266 |

### Storage and latency (per turn)

| turn | repo calls | top methods | SQL stmts | SQL by verb | scope repo calls | scope ms | turn ms | SQL turn ms |
|---|---|---|---|---|---|---|---|---|
| entry | 291 | get_aina 252, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 299 | INSERT 3, SELECT 292, UPDATE 4 | open_scope 266 | 881.0 | 1866 | 1236 |
| entry_warm | 291 | get_aina 252, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 299 | INSERT 3, SELECT 292, UPDATE 4 | open_scope 266 | 388.9 | 1398 | 1868 |
| scoped:unibot.se.dfx | 291 | get_aina 252, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 302 | INSERT 3, SELECT 294, UPDATE 5 | open_scope 266 | 765.9 | 1435 | 1928 |
| scoped:local.excalidraw | 291 | get_aina 252, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 302 | INSERT 3, SELECT 294, UPDATE 5 | open_scope 266 | 818.9 | 1518 | 1929 |
| activate | 396 | get_aina 336, add_trace_event 12, list_ainas 8, list_installations 6, finish_trace_span 4, list_tools 4 | 401 | INSERT 4, SELECT 391, UPDATE 6 | open_scope 266 | 410.3 | 1748 | 2326 |
| resume | 697 | get_aina 593, add_trace_event 21, list_ainas 13, list_installations 10, list_tools 7, finish_trace_span 6 | 709 | INSERT 7, SELECT 690, UPDATE 12 | open_scope 266 / resume_scope 265 | 804.4 / 860.2 | 3291 | 4340 |

### Invariants

- every advertised function name matches `^[A-Za-z0-9_-]{1,64}$` and is unique per request: pass
- `unibot.image-recognition` (app-only tools) absent from the entry surface: pass (advertised anywhere: none)
- `unibot-scheduler` never a routable entry: pass (advertised anywhere: False)
- uninstalled AINAs never routable or advertised: pass (advertised anywhere: none)
- AINAs with an inactive installation or record (suspended, disabled, revoked) never routable or advertised: pass (advertised anywhere: none)
- every installed synthetic AINA routable; the bundled SE AINAs routable exactly when bundled: pass
- Host API calls of in-process servers reach the benchmarked app (default, expenses-aina, whiteboard-aina; default base `http://unibot/aina-host/v1`), and the default transport is restored after each run: pass
- entry wire equals the scope the provider opened: pass
- two consecutive runs (in memory, and on SQLite) identical except timings: pass
- resume after approval: `resume_scope` reopened scope `unibot.se.req`, advertising 91 functions (the activated scope advertised 91; same surface: True); 1067 run-registered

## Tier `S300`

R1 plus seeded synthetic AINA 2.0 packages up to 300 registered AINAs, in every lifecycle state (installed, uninstalled, suspended, disabled, revoked, app-only).

- bundled AINAs (`bundled_ainas`): `all`
- synthetic packages: 281 (seed 20261204): installed 197, uninstalled 28, suspended 14, disabled 14, revoked 14, app_only 14

### Inventory

| AINA | category | runtime | status | installation | MCP tools | model-visible | app-only | canvas tools | skills |
|---|---|---|---|---|---|---|---|---|---|
| `com.example.expenses` | example | package | registered | active | 5 | 4 | 1 | 1 | 2 |
| `com.example.whiteboard` | example | package | registered | active | 2 | 1 | 1 | 6 | 1 |
| `local.excalidraw` | example | package | registered | active | 25 | 25 | 0 | 0 | 1 |
| `local.pptist` | example | package | registered | active | 4 | 2 | 2 | 13 | 1 |
| `unibot-documents` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-memory` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot-scheduler` | built-in | builtin | registered | implicit | - | - | - | - | - |
| `unibot.code-runner` | example | package | registered | active | 3 | 3 | 0 | 0 | 0 |
| `unibot.image-recognition` | example | package | registered | active | 2 | 0 | 2 | 0 | 0 |
| `unibot.se.api` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.arch` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.code` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.dfx` | bundled | package | registered | implicit | 14 | 14 | 0 | 0 | 3 |
| `unibot.se.dlv` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 3 |
| `unibot.se.plan` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.rel` | bundled | package | registered | implicit | 12 | 12 | 0 | 0 | 2 |
| `unibot.se.req` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 3 |
| `unibot.se.sec` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |
| `unibot.se.test` | bundled | package | registered | implicit | 13 | 13 | 0 | 0 | 2 |

Synthetic packages by lifecycle state (full per-AINA inventory in `static.json`):

| lifecycle state | AINAs | MCP tools | model-visible | app-only | skills |
|---|---|---|---|---|---|
| synthetic-app_only | 14 | 166 | 0 | 166 | 0 |
| synthetic-disabled | 14 | 168 | 168 | 0 | 33 |
| synthetic-installed | 197 | 2378 | 2378 | 0 | 493 |
| synthetic-revoked | 14 | 170 | 170 | 0 | 36 |
| synthetic-suspended | 14 | 173 | 173 | 0 | 33 |
| synthetic-uninstalled | 28 | 331 | 331 | 0 | 70 |

Synthetic packages by domain (full per-AINA inventory in `static.json`):

| domain | AINAs | MCP tools | model-visible | app-only | skills |
|---|---|---|---|---|---|
| api-contracts | 24 | 280 | 269 | 11 | 60 |
| architecture | 24 | 284 | 244 | 40 | 48 |
| cloud-cost | 23 | 265 | 252 | 13 | 60 |
| data-pipelines | 23 | 292 | 269 | 23 | 51 |
| delivery-tracking | 23 | 278 | 268 | 10 | 52 |
| incident-response | 23 | 268 | 258 | 10 | 54 |
| observability | 23 | 276 | 239 | 37 | 53 |
| release-management | 23 | 285 | 285 | 0 | 59 |
| reliability | 24 | 280 | 270 | 10 | 58 |
| requirements | 24 | 298 | 298 | 0 | 55 |
| security | 24 | 291 | 279 | 12 | 57 |
| test-management | 23 | 289 | 289 | 0 | 58 |

- registered AINAs: 300 (built-in 3, bundled 10, example 6, synthetic-app_only 14, synthetic-disabled 14, synthetic-installed 197, synthetic-revoked 14, synthetic-suspended 14, synthetic-uninstalled 28); package MCP tools: 3555 (3383 model-visible, 172 app-only); canvas tools: 20; skills: 693
- routable AINAs (214): `com.example.expenses`, `com.example.whiteboard`, `local.excalidraw`, `local.pptist`, `unibot-documents`, `unibot-memory`, `unibot.code-runner`, `unibot.se.api`, `unibot.se.arch`, `unibot.se.code`, `unibot.se.dfx`, `unibot.se.dlv`, `unibot.se.plan`, `unibot.se.rel`, `unibot.se.req`, `unibot.se.sec`, `unibot.se.test`, and 197 synthetic
- run-registered functions (every capability registered as a tool): 3034
- entry wire: 223 functions

### Wire (per model request)

| turn | call | functions | by kind | tools tok | tools B | system tok | messages tok | request tok | request B |
|---|---|---|---|---|---|---|---|---|---|
| entry | 0 | 223 | aina 214, builtin 9 | 48877 | 240824 | 534 | 562 | 49451 | 243564 |
| entry_warm | 0 | 223 | aina 214, builtin 9 | 48877 | 240824 | 534 | 562 | 49451 | 243564 |
| scoped:unibot.se.dfx | 0 | 232 | aina 213, builtin 4, mcp 14, skill 1 | 51771 | 250972 | 392 | 427 | 52210 | 253028 |
| scoped:local.excalidraw | 0 | 243 | aina 213, builtin 4, mcp 25, skill 1 | 51967 | 253343 | 297 | 330 | 52309 | 254960 |
| activate | 0 | 223 | aina 214, builtin 9 | 48877 | 240824 | 534 | 562 | 49451 | 243564 |
| activate | 1 | 231 | aina 213, builtin 4, mcp 13, skill 1 | 51765 | 251216 | 382 | 2478 | 54255 | 261283 |
| resume | 0 | 223 | aina 214, builtin 9 | 48877 | 240824 | 534 | 562 | 49451 | 243564 |
| resume | 1 | 231 | aina 213, builtin 4, mcp 13, skill 1 | 51765 | 251216 | 382 | 2478 | 54255 | 261283 |
| resume | 2 | 231 | aina 213, builtin 4, mcp 13, skill 1 | 51765 | 251216 | 382 | 2738 | 54515 | 262303 |

### Storage and latency (per turn)

| turn | repo calls | top methods | SQL stmts | SQL by verb | scope repo calls | scope ms | turn ms | SQL turn ms |
|---|---|---|---|---|---|---|---|---|
| entry | 771 | get_aina 732, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 779 | INSERT 3, SELECT 772, UPDATE 4 | open_scope 746 | 1818.7 | 3611 | 5054 |
| entry_warm | 771 | get_aina 732, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 779 | INSERT 3, SELECT 772, UPDATE 4 | open_scope 746 | 2705.1 | 4474 | 4909 |
| scoped:unibot.se.dfx | 771 | get_aina 732, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 782 | INSERT 3, SELECT 774, UPDATE 5 | open_scope 746 | 1997.2 | 4580 | 5031 |
| scoped:local.excalidraw | 771 | get_aina 732, add_trace_event 6, list_ainas 5, list_installations 4, list_tools 3, append_messages 2 | 782 | INSERT 3, SELECT 774, UPDATE 5 | open_scope 746 | 1998.2 | 3745 | 5034 |
| activate | 1036 | get_aina 976, add_trace_event 12, list_ainas 8, list_installations 6, finish_trace_span 4, list_tools 4 | 1041 | INSERT 4, SELECT 1031, UPDATE 6 | open_scope 746 | 2043.5 | 5336 | 7723 |
| resume | 1817 | get_aina 1713, add_trace_event 21, list_ainas 13, list_installations 10, list_tools 7, finish_trace_span 6 | 1829 | INSERT 7, SELECT 1810, UPDATE 12 | open_scope 746 / resume_scope 745 | 2113.5 / 2178.2 | 9492 | 11175 |

### Invariants

- every advertised function name matches `^[A-Za-z0-9_-]{1,64}$` and is unique per request: pass
- `unibot.image-recognition` (app-only tools) absent from the entry surface: pass (advertised anywhere: none)
- `unibot-scheduler` never a routable entry: pass (advertised anywhere: False)
- uninstalled AINAs never routable or advertised: pass (advertised anywhere: none)
- AINAs with an inactive installation or record (suspended, disabled, revoked) never routable or advertised: pass (advertised anywhere: none)
- every installed synthetic AINA routable; the bundled SE AINAs routable exactly when bundled: pass
- Host API calls of in-process servers reach the benchmarked app (default, expenses-aina, whiteboard-aina; default base `http://unibot/aina-host/v1`), and the default transport is restored after each run: pass
- entry wire equals the scope the provider opened: pass
- two consecutive runs (in memory, and on SQLite) identical except timings: pass
- resume after approval: `resume_scope` reopened scope `unibot.se.req`, advertising 231 functions (the activated scope advertised 231; same surface: True); 3034 run-registered

## Method and caveats

- Every tier runs in its own app, `InMemoryRepository` and document store; tiers never share state.
- Wire numbers are measured on the model requests exactly as sent: the production chat model class (`create_native_chat_model`) talks to an `httpx.MockTransport` that records each request body and answers from a script. Bytes and tokens are of the canonical JSON (`tools` array, `messages`, whole body); the system prompt is measured as text. `request_bytes` is the raw HTTP body size.
- Registered = what the repository holds; routable = AINA entries the entry scope offers; run-registered = every capability the run registers as a tool (`CapabilityScope.registered`); wire = what the request advertises.
- Repository calls are the host's outermost calls of public repository coroutines during the turn (background pollers excluded), including the Host API calls in-process MCP servers make.
- SQL runs repeat every turn on `PersistentRepository` over a disposable SQLite file with the application schema. Redis is an in-process stand-in (`counting.LocalRedisStore`); agent checkpoints and the session task store stay in memory because `create_app` wires their SQL versions only from MySQL storage settings. SQLite timings are indicative, not MySQL latencies.
- Each tier runs twice in memory and twice on SQLite; all four must agree on everything but timings. The second run of each pair is reported, so timings leave out process start-up: `entry` is the first turn of a fresh app (cold), `entry_warm` the turn after it. Timings are wall-clock on the machine that ran the report.
- `examples/excalidraw-aina` is served by a replay of the upstream server's tool table (`catalog/fixtures/excalidraw_tools.json`, yctimlin/mcp_excalidraw@8084a1c, 26 tools; the package exposes 25).
- Packages are installed with every permission scope they declare (required and optional).
- `bundled_ainas` is set explicitly per tier (the setting defaults to `all`): `as-shipped` and `R0` register no bundled AINA, so they measure the catalog as it was before the bundled first-party SE AINAs; `R1` and the synthetic tiers register all ten. Bundled AINAs are implicitly installed for every user.
- Synthetic tiers add seeded packages (`catalog/synthetic.py`, seed in the tier's `synthetic.seed`) to `R1` until the tier has that many registered AINAs. Each is a real `.aina.zip` registered through `POST /ainas/packages` and installed through `POST /ainas/{id}/install`; its MCP server is an in-process static server listing the generated tools. Lifecycle states: `installed`; `uninstalled` (registered only); `suspended` (installed, then upgraded to a version requiring a new scope: the host sets `consent_required`); `disabled` (installation status `disabled`, written to the repository); `revoked` (AINA record status `disabled`, written to the repository); `app_only` (installed, every tool `visibility: ["app"]`).
- While a tier runs, the host's `OBS buffer submit failed` error log (see below) is filtered out: rendering its traceback for every in-process MCP span cost ~50 ms per span and would dominate registration time.
- Scaling fits are ordinary least squares `y = a + b * N` over the tiers in the report: the advertised surface against `N = routable AINAs`, storage work against `N = registered AINAs` (uninstalled, suspended and revoked AINAs are registered but never routable).
- Importing `tianzhou_agent_platform.main` builds its module-level app, which installs a global OpenTelemetry tracer provider whose buffer is never started; spans of in-process MCP tool calls then log `OBS buffer submit failed`. This is offline and outside every count.

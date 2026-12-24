# Implementation Plan: `/investigate` Web Investigation Workspace

## Overview

Build `/investigate` as a fixed, responsive investigation workspace on branch
`feat/web-interface`. Connect the existing React/Vite page to the current
investigation API, support PDF/image/APK uploads, stream live status, render
persisted results and failures, and add collapsible workspace panels (chat,
system logs, agent graph shell, read-only prompt manager).

## Architecture Decisions

- **Ruling: prompt mutation is read-only this task.** The deployment has no
  internal access boundary (`src/vouch/api/server.py` has no auth middleware),
  so `PUT /v1/dev/agents/prompts/{role}` is not shipped. `GET` list + read/edit
  UI with a disabled Save ships instead. Cost if wrong: save-confirmation and
  version-conflict acceptance criteria stay unproven until auth lands.
- **Ruling: frontend tests use vitest + @testing-library/react + jsdom** as
  devDependencies. The spec's "no new frontend dependency" is read as runtime
  dependencies; component tests are otherwise impossible (no runner exists).
- **Ruling: persisted result renders as `result.synthesis.*`.**
  `complete_investigation()` stores `InvestigationOutput.model_dump()`, whose
  shape is `{synthesis: {...}, submission_id, investigation_id, channel, status}`.
  `synthesis` is read first with a defensive fallback to top-level keys.
- **Ruling: terminal statuses are `completed | dead | failed`** (CheckConstraint
  on `investigations.status` in `src/vouch/db/models.py`).
- **Ruling: indeterminate upload state.** `fetch` has no upload progress events;
  a "sending…" state satisfies the loading requirement without XHR plumbing.
- **Ruling: no enums in TS.** `tsconfig.app.json` sets `erasableSyntaxOnly`;
  use union types and const objects.
- **Ruling: `import type` for type-only imports.** `verbatimModuleSyntax` is on.

## Task List

### Phase 0 — Branch + test harness
- [ ] T0.1 Create `feat/web-interface`
- [ ] T0.2 Add vitest, @testing-library/react, @testing-library/jest-dom, jsdom;
      `test` script; vitest config; `src/test/setup.ts`

### Phase 1 — API layer + explicit state
- [ ] T1.1 `src/api/http.ts` — API_BASE, `request<T>()`, `ApiError` preserving `detail`
- [ ] T1.2 `src/api/investigate.ts` — multipart submit, client UUID, allowlist, ≤5 files, ≤25 MB
- [ ] T1.3 `src/api/investigation.ts` — status typing, terminal set, polling helper
- [ ] T1.4 `src/api/events.ts` — EventSource wrapper, terminal close, reconnect → polling fallback
- [ ] T1.5 `src/state/investigationReducer.ts` — lifecycle union + stream flag + messages/logs/graph
- [ ] T1.6 Tests for T1.1–T1.5

### Phase 2 — Workspace shell, chat, status/results
- [ ] T2.1 `InvestigationWorkspace.tsx` — fixed shell, 3-column desktop, toolbar collapse, mobile single-panel
- [ ] T2.2 `ChatPanel.tsx` — multiline composer, Enter/Shift+Enter, disabled while submitting
- [ ] T2.3 `AttachmentPicker.tsx` — hidden input, allowlist, chips, remove, ≥44px targets
- [ ] T2.4 `InvestigationStatus.tsx`, `ResultCard.tsx`, `FailureState.tsx`
- [ ] T2.5 `src/workspace.css` — tokens, square corners, black borders, internal scroll, reduced motion
- [ ] T2.6 Tests for shell/chat/upload/status/result/failure

### Phase 3 — Logs + agent graph
- [ ] T3.1 `SystemLogsPanel.tsx`
- [ ] T3.2 `src/graph/agentGraph.ts` — static topology + typed `mapAgentGraphEvent`
- [ ] T3.3 `AgentGraphPanel.tsx` — GSAP status transitions behind reduced-motion guard
- [ ] T3.4 Tests incl. no-sensitive-data assertion

### Phase 4 — Prompt manager (read-only)
- [ ] T4.1 Backend `GET /v1/dev/agents/prompts` + tests
- [ ] T4.2 `src/api/prompts.ts` + `PromptManagerPanel.tsx` (read-only, edit toggle, discard, disabled Save)
- [ ] T4.3 Tests both sides

### Phase 5 — Dev proxy + full verification
- [ ] T5.1 Vite dev proxy `/v1` → `VITE_API_PROXY_TARGET`
- [ ] T5.2 `npm run test && npm run build && npm run lint`; `uv run pytest` focused set
- [ ] T5.3 Manual verification checklist

## Verification

Frontend: `cd frontend && npm run test && npm run build && npm run lint`
Backend: `uv run pytest tests/unit/test_prompt_endpoints.py tests/unit/test_web_upload.py tests/unit/test_sse_endpoint.py tests/unit/test_server_endpoints.py`

## Review Focus

Input classes and failure modes the tests do not exercise:

- Real SSE frame handling against `EventSource` semantics (browser-set
  `Last-Event-ID`, no custom headers, `onerror` with no status code).
- Layout behavior at real viewport widths (fixed shell, no page scroll).
- Whether any raw envelope field (`details`, tool args, prompt text) can reach
  the DOM through the graph or logs panels.

## Assumptions

- Recommended layout choice is locked: fixed shell with bounded internal panels.
- Recommended graph choice is locked: static graph plus typed SSE mapping hooks.
- Prompt management is an internal operator feature; auth/RBAC deferred to a
  later task per explicit user instruction.
- No new runtime frontend dependency.
- No unrelated landing-page behavior, public API contracts, retries,
  authorization semantics, or investigation execution logic changes.

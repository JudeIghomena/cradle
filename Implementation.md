# Implementation

Cradle is built in four phases inside a 24 hour budget. Each phase ends in something that runs, passes CI, is reviewed by the crew, and passes a Grand Masters test on staging before it is released to `main`. See [Crew.md](Crew.md) for the gates and [Architecture.md](Architecture.md) for the system design.

## Release flow (every phase)

1. Feature branch from `staging`, one pull request per phase (two if a phase is large).
2. CI must pass: lint, type check, unit tests, retrieval eval, secret scan, dependency audit, banned character scan.
3. Reviewer A (correctness and leanness) and Reviewer B (security, secrets, design match) review in parallel. Every finding is fixed or answered in the PR.
4. Merge into `staging`. Railway and Cloudflare deploy staging automatically.
5. Grand Masters test on staging, scoped to the phase. Findings are fixed through the same PR flow.
6. Release PR `staging` into `main` after Jude approves. Production deploys automatically.

## Phase overview

| Phase | Hours | Theme | Exit condition |
|---|---|---|---|
| 1 | 0 to 5 | Foundation and access | Design system approved. A user and an admin can each sign in on staging and see an empty app shell. CI green. |
| 2 | 5 to 11 | RAG engine (API) | A signed in user can upload a label and get a streamed, cited answer from the API. Refusal and safety paths work. Retrieval eval gates CI. |
| 3 | 11 to 17 | User side build | The full user app matches the approved design: chat, live work panel, source drawer, library, uploads, history. |
| 4 | 17 to 24 | Admin side build and ship | Lean admin console works. Hardening done. Production live. Docs, screenshots and video done. |

If the clock runs short, cut in this order: eval results page, conversation history (keep the current session only), OpenAI embedding comparison, invite only mode (keep open sign in with the daily cap).

---

## Phase 1: Foundation and access (hours 0 to 5)

Goal: everything later phases stand on, including authentication, so that no route is ever built without it.

| Item | Files | Approach | Acceptance |
|---|---|---|---|
| 1.1 Design system | `design/` (local), `web/src/styles/` | Pick the reference direction and design system from the research board. Encode tokens (color, type, spacing, radius) once, as CSS variables, used by both the user and admin apps. | Jude approves the board and the login, chat and admin mockups. |
| 1.2 Repo and tooling | root, `api/pyproject.toml`, `web/package.json` | Monorepo: `api/` (Python 3.13, FastAPI, SQLAlchemy 2, Alembic, uv) and `web/` (React, Vite, TypeScript, plus a small Cloudflare Worker). | `uv run pytest` and `npm test` run locally. |
| 1.3 Local stack | `docker-compose.yml`, `api/Dockerfile` | Postgres 17 with pgvector, and the API container. One command brings it up. | `docker compose up` serves `/healthz`. |
| 1.4 Database schema | `api/alembic/` | Tables: users, documents, chunks, conversations, messages, audit_log. HNSW index on embeddings, GIN index on the full text column. | Migration applies cleanly from empty in CI. |
| 1.5 Auth API | `api/cradle/auth/` | Google sign in only, OpenID Connect with PKCE, `state` and `nonce` (httpx exchange, PyJWT verification). ID token verified (signature, issuer, audience, expiry, nonce, `email_verified`). Users keyed by Google subject id. Session is a JWT HS256 with the algorithm pinned, in an httpOnly Secure SameSite=Strict cookie. The short lived sign in cookie holding `state`, `nonce` and the PKCE verifier is SameSite=Lax, because it must survive the redirect back from Google. Unsafe methods also check `Origin`. Separate account kinds: admin accounts are dedicated Google accounts in `ADMIN_EMAILS` and work only on the admin host; everyone else is a user and works only on the app host. `SIGNUP_MODE` open or invite, daily question cap. | Tests with a fake Google issuer: valid sign in, bad state, bad nonce, wrong audience, unverified email, disabled user, invite only refusal, admin email refused on the app host, non allowlisted email refused on the admin host, token tampering, `alg: none` rejected, user session blocked from admin routes. |
| 1.6 Worker shell | `web/worker/` | One Worker on two hosts. `cradlenest.app` serves the user build and blocks `/api/admin/*`; `netops.cradlenest.app` serves the admin build and forwards only `/api/auth/*`, `/api/me` and `/api/admin/*`. Both builds deploy as one assets directory (`dist/user`, `dist/admin`); the Worker runs first and prefixes the path by host, so neither host can fetch the other's files. Proxies to Railway on the same origin (so no CORS), adds a request id and the shared secret, applies a per minute rate limit, sets security headers. | Vitest covers host routing (admin API blocked on the app host), proxy, headers and rate limit. |
| 1.7 Login pages and app shells | `web/src/user/`, `web/src/admin/` | Two builds. `cradlenest.app/login` and `netops.cradlenest.app/login`, each with Continue with Google and its own look and copy. Empty user shell and admin shell behind route guards. | A non allowlisted account is refused on the admin host; an admin account is refused on the app host. |

1.7 notes (done, PR 1). Both sign in pages are ported and match the approved mockups element for element: boxes, computed styles, text, attributes, animations and pseudo elements were compared at 1440, 1024 and 375 px, light and dark, plain and with both sign in result states. Approved CSS is copied verbatim; each page's own style block is scoped with `:where(.page-x)` on `<body>`, which adds no specificity. Fonts (Hanken Grotesk, Source Serif 4) and the Unsplash photos are self hosted because the CSP allows only self. `theme.js` is an external file so the saved theme applies before first paint without an inline script. The app reads `?signin=` once and removes it with `history.replaceState`. A test fails if two stylesheets in one bundle define the same keyframe name, since page local names share one namespace once bundled. Both tsconfig projects set `noEmit`: `tsc -b` had been writing `.js` beside sources, and Vite resolves `.js` before `.tsx`, so stale output could shadow source. Signed in shells for both apps, the account card (approved for both apps) and the Page not found and server error pages are ported the same way and checked element by element, including the open card and phone sheet. Phase 1 omits the page bodies, the Recent and Documents lists and nav counts until their data exists (Phases 2 to 4). `npm run check:build` (in CI) fails if a built stylesheet loads an image missing from that app's build, or if the netops sign in page links netops shell styles.
| 1.8 CI/CD | `.github/workflows/` | `ci.yml` on every PR into `staging` and `main`. `deploy-worker.yml` deploys the Worker on push. Railway deploys the API from `staging` and `main` and waits for CI. Branch protection on both branches. | A failing test blocks merge. |

Grand Masters gate: Aegis (secrets, CI permissions, Docker image, branch settings) and Janus (auth: OAuth flow tampering, state and nonce replay, token forgery, role bypass, session handling).

---

## Phase 2: RAG engine (hours 5 to 11)

Goal: the full question answering pipeline in the API, tested, before any chat UI exists.

| Item | Files | Approach | Acceptance |
|---|---|---|---|
| 2.1 Upload and storage | `api/cradle/documents/` | Multipart upload through the Worker. Checks: PDF, TXT or MD by content sniffing, not file name; 20 MB and 300 page limits. Original stored in R2 under a random key. Documents are private to their owner, or shared when uploaded by an admin. | Tests: wrong type, too large, another user's document is invisible (IDOR probe). |
| 2.2 Parsing and chunking | `api/cradle/ingest/` | pypdf for PDFs. Chunking follows the label structure: numbered section headings (for example 2.1, 5.1) start new chunks, long sections split at paragraph boundaries near 800 tokens with a small overlap. Each chunk keeps document, section number, heading and page range. Runs as a background task; document status moves uploaded, processing, ready or failed. | Unit tests on a real label fixture: sections detected, page numbers correct. |
| 2.3 Embeddings | `api/cradle/embeddings/` | `Embedder` interface. Voyage adapter (document mode for chunks, query mode for questions) in production. OpenAI adapter used only by the comparison eval. Batched calls with retry. | Adapter tests against a fake client. |
| 2.4 Hybrid retrieval | `api/cradle/retrieval/` | Two queries in Postgres: pgvector cosine top 20, and full text top 20 using `websearch_to_tsquery`. Fused with Reciprocal Rank Fusion (k = 60), top 6 passages kept. Visibility filter (own documents plus shared) applied inside the SQL. | Tests on fixture data; exact drug names and section numbers are found by the keyword leg. |
| 2.5 Safety check | `api/cradle/guardrails/` | OpenAI moderation runs at the same time as retrieval. Self harm intent returns the safety response with crisis lines. Other flagged content gets a short decline. If moderation is unavailable the request continues and the event is logged (accepted risk, see Security.md). | Tests with a fake moderation client for each path. |
| 2.6 Answering | `api/cradle/answer/` | Claude with a fixed system prompt (rules, citation format, writing rules). Passages go in the user turn inside tags marked as untrusted reference text. If retrieval finds nothing relevant, Cradle refuses without calling the model. Citations are checked after generation: any citation to a passage that was not supplied is removed. Output passes through the sanitizer (no em dashes, no markdown symbols). | Tests: answer cites only supplied passages; out of scope question returns the refusal state. |
| 2.7 Streaming endpoint | `api/cradle/chat/` | `POST /api/chat` returns server sent events: `stage` (checking, searching, reading), `passages`, `token`, `done` (citations and metrics: latency, tokens, cost). Rate limit 30 per minute per user. Each answer is stored with its metrics. | Integration test reads the full event stream. |
| 2.8 Retrieval eval in CI | `eval/` | About 25 questions over the demo labels, each with the expected document and section. Query and chunk embeddings are precomputed and committed, so CI needs no API key. Metrics: hit rate at 5 and mean reciprocal rank, with a minimum that fails the build. | CI fails if retrieval quality drops below the threshold. |

Grand Masters gate: Argus (map the API) and Janus (upload abuse, path tricks, SQL injection, IDOR on documents and conversations, R2 key guessing).

---

## Phase 3: User side build (hours 11 to 17)

Goal: the product a user sees, matching the approved design.

| Item | Files | Approach | Acceptance |
|---|---|---|---|
| 3.1 App layout | `web/src/user/` | Familiar assistant layout: left sidebar (new chat, history, library), centered thread, composer at the bottom, right work panel. | Matches the approved mockup at desktop, tablet and phone widths. |
| 3.2 Chat and streaming | `web/src/user/chat/` | Reads the event stream; answers render as text (never raw HTML). Citations render as section chips. | Streaming, stop, and retry work. |
| 3.3 Live work panel | `web/src/user/work/` | Shows each stage as it happens: safety check, search (keyword and vector hits), passages chosen, then answer metrics. Clicking a citation switches the panel to the source passage with the cited sentences highlighted. | Every answer can be traced to its passages in one click. |
| 3.4 Library and upload | `web/src/user/library/` | Own documents plus the shared library. Drag and drop upload with progress and processing status. Delete own documents. | Upload to ready flow works end to end on staging. |
| 3.5 States | across `web/src/user/` | Empty state, refusal, safety response, errors with a clear next step, signed out. | Each state appears in a screenshot. |
| 3.6 Account | `web/src/user/account/` | Profile from Google (name, email), questions left today, sign out. | Sign out clears the session. |
| 3.7 Conversations API | `api/cradle/chat/conversations.py` | Owner scoped: list (30 day window, filter all, with sources, not in documents, text search on title and question), get one with its messages, citations and stored passages, delete one, delete all. Daily retention job deletes conversations older than 30 days. | Another user's conversation is 404 on every route; nothing older than 30 days is listed or kept. |
| 3.8 Search API | `api/cradle/search/routes.py` | One query over the person's searchable documents (the same hybrid retrieval, visibility in SQL) and their conversations; returns passages with document, section and page, and matching conversations. Rate limited. No model call. | Results never include a document or conversation the person cannot see. |
| 3.9 Usage and library fields | `api/cradle/auth/routes.py`, `api/cradle/documents/routes.py` | Questions left today on `/api/me`; library rows gain page and section counts and times cited, for the cards in the mockup. | Numbers match the database. |
| 3.10 Conversational answers | `api/cradle/chat/`, `api/cradle/answer/`, `web/src/user/chat/` | Approved by Jude 2026-12-12. Sonnet 5.5 sorts each message (greeting or small talk, help with Cradle, whole document request, question about the documents) in the call that already rewrites follow ups, and writes short request specific progress phrases. Greetings and help get a short friendly reply using the first name only (no search, no sources); short acknowledgements do not count against the daily cap. Whole document requests read the main sections and Opus writes a cited summary (counts as one question). Ambiguous questions get a clarifying question with one chip per document; answers end with two follow up chips from nearby sections. Progress lines appear only for steps that really run: the model writes the wording, the server writes the facts (counts, sections, pages); phrases sanitized, capped near 80 characters, text only, plain fallback wording if the call fails. No model thinking is shown. The panda mascot changes expression with each live step (for example searching, reading, thinking, writing, pleased, caring, unsure), extending the existing moods in the same style. Mockup design/mockups/conversational.html approved by Jude 2026-12-12, including the caring panda on the safety card. Safety check first; medical facts only from the documents; uncovered questions still refused. Mockups of the progress card, reply card and chips go to Jude before code. | Greeting, help, summary, clarify and refusal eval cases pass; every progress line maps to a real step in tests; first name is the only personal data sent to the model. |

PR order for Phase 3 (each PR: tests, Reviewer A and B, CI, merge, both runs checked):
1. PR 6: 3.1, 3.2, 3.3, 3.5 for chat. Layout from the mockups, new question page, streamed answer with stop and retry, citations opening the source in the work panel, refusal, decline, safety and error states, questions left (3.9 usage).
2. PR 7: 3.7, 3.8 and the history and search pages.
3. PR 7b: 3.10 conversational answers, after its mockups are approved.
4. PR 8: 3.4, 3.6 and 3.9 library fields. Library with upload, progress and delete; account menu; remaining states.
Then the Phase 3 Grand Masters gate on staging.

Grand Masters gate: Argus, Janus, Aegis (security headers and CSP, XSS through answers and file names, rate limit and daily cap bypass, CORS).

---

## Phase 4: Admin side build and ship (hours 17 to 24)

Goal: a lean admin console, then production.

| Item | Files | Approach | Acceptance |
|---|---|---|---|
| 4.1 Admin overview | `web/src/admin/`, `api/cradle/admin/` | Today at a glance: questions, refusal rate, safety flags, average latency, cost. | Numbers match the messages table. |
| 4.2 Users | same | List user accounts, disable or enable (disabling also bumps the session epoch so open sessions end at once), set daily question limit, manage invites in invite only mode. Read only list of admin accounts (managed in Railway). Every action written to the audit log. | Tests: only admins can call these routes; actions are audited. |
| 4.3 Shared library | same | Upload, delete and reprocess shared documents; see status and chunk counts. | Shared documents appear for every user. |
| 4.4 Activity | same | Table of recent questions with outcome (answered, refused, flagged), latency, tokens and cost, filterable. | Filters work; no answer text needed to triage. |
| 4.5 Eval results | same, `eval/` | Shows the latest manual answer eval run (faithfulness, citation accuracy, refusal accuracy, judged by OpenAI). | Latest run visible. First to cut if behind. |
| 4.6 Hardening | across | Prompt injection defence for both chat input and instructions hidden inside uploaded documents; size limits everywhere; structured JSON logs with request ids. | Janus prompt injection cases pass. |
| 4.7 Production | Railway, Cloudflare | Production environment, secrets set by Jude, release PR into `main`. | Production smoke test passes. |
| 4.8 Docs and media | `README.md`, all docs | Final docs, screenshots, short video. Jude writes the README reasoning sections. | Submission checklist complete. |

Grand Masters gate: Janus (prompt injection through chat and documents, admin route abuse) and Aegis (full re-verify of earlier findings).

---

## Implementation history

| Date | Phase | What happened |
|---|---|---|
| 2026-12-12 | Phase 3 | PR 7 (3.7, 3.8): conversations API (list with filters, text search and cursor paging; detail with passages rebuilt through the visibility rule and replies paired to their questions by request id; delete one; delete all with an explicit confirm), search API (the hybrid retrieval plus conversations, 30 a minute, no answer model), daily 30 day retention inside the API under an advisory lock, and a deleted_questions tally (migration 0003) so deleting history never resets the daily cap. History and Search pages and Cmd K ported from the mockups, sidebar Recent, reopening a chat at /c/<id>. Jude approved seven UI choices and the cap tally. Two flaky tests fixed (debounce on simulated timers; the account focus test waits for the shell to settle). 422 API tests, 124 web tests. |
| 2026-12-12 | Phase 3 | PR 6a (live check fix): an answer that cites no passage is shown and stored as a refusal, with the model's own sentence as the card's body, so no uncited claim is shown as an answer; the documents chip and count wait for the document list. 366 API tests, 105 web tests. |
| 2026-12-12 | Phase 3 | PR 6 review fixes and Jude's approval of seven choices where the mockups had no design: failed, stopped and limit states use the design system's answer state cards (button reads Try again); the stop control is the design system's spinner in the send button; the panel shows only the steps that happened for refusal, decline and safety; the All N documents chip is a label; starter subtitles show the document title; highlights are whole sentences (no clause highlight or dimmed neighbouring sections); title and points stream as one paragraph until done. Fixes: decline suggestions skip overdose, abuse, dependence, misuse, poisoning and toxicity sections; a suggestion asks within its own document; meaning matches count only rows above the relevance floor; passages without a section number are named by label; line endings normalised across chunks; suggestion and starter buttons disabled while an answer streams. 365 API tests, 103 web tests. |
| 2026-12-12 | Phase 3 | PR 6 (3.1, 3.2, 3.3, 3.5 for chat), with Jude's nine approved choices: answer prompt answer-v3 (title, lead, up to five points) rendered as the mockup's answer card and Key findings; citation chips show section numbers; search counts, full passage text and section chips in the passages event; refusal and decline suggestions from the search that already ran (label boilerplate skipped); questions left on /api/me (personal limit wins). New question page with starters for visible labels, chat page with streaming, stop and retry, work panel with steps, highlighted passage and page viewer, refusal, decline, safety and error cards. Compared side by side with new.html and chat.html. 364 API tests, 99 web tests. |
| 2026-12-12 | Phase 2 | Phase 2 signed off by Jude after the gate PR (PR 5) merged and staging was checked live: the one line document now costs 6,686 input tokens per question (was 79,169), trailing slash is a plain 404, no Railway headers, a stopped answer frees its slot at once. Earlier live checks: upload to ready, cited answers streamed through the Worker, follow up with history, refusal without Opus, moderation decline. Review fixes in PR 5: passages also capped at 4,800 bytes after escaping, long boxed warnings kept searchable, early cancels free their slot. 325 API tests, 77 web tests. Phase 3 started. |
| 2026-12-12 | Phase 2 | Grand Masters Phase 2 fixes on `fix/phase-2-grand-masters` (Aegis): long single lines cut into passages near 3,200 characters and passages capped at 4,000 characters in the answer prompt; no slash redirects and API host `Location` rewritten at the Worker; a stopped answer closes the model stream and frees its slot at once; signed out (401) and chunked or unsized (411) uploads refused at the Worker; extension must match the bytes for `.pdf`, `.txt`, `.md`; `X-Railway-*` and `X-Hikari-*` headers removed. 319 API tests, 77 web tests. |
| 2026-12-12 | Phase 2 | 2.1 to 2.8 built on branch `phase-2-rag`. Upload to R2 with sniffed types; label aware chunking (every leaf section of all five labels found); Voyage embeddings with retries in a background ingestion job; hybrid retrieval (pgvector plus full text, RRF, top 6) with visibility in every SQL statement; OpenAI moderation with safety and decline cards (decline card and Lucide shield-ban icon approved by Jude); answering with Opus 5.5 and follow up rewriting with Sonnet 5.5 (Jude's choice), streaming sanitizer, citation checks, refusal that names the topic (Jude's choice, matching the mockup); `POST /api/chat` server sent events with limits and stored metrics; retrieval eval in CI. First Voyage eval: hit rate at 5 is 1.000 (26 questions), MRR 0.80 to 0.82; relevance floor tuned from 0.35 to 0.50. Every protection checked by removing it and watching a test fail. 276 API tests. Review fixes (PR 4): database connections held only for short steps, two answers at once per user, daily cap counted under a row lock, conversation id in the first event, last two turns sent to the answer model, declined or empty answers stored as errors, partial token usage billed, upload rate, document and passage limits, uploads off the event loop, oversized bodies refused at the Worker, NUL bytes dropped, bound values hidden from logs. Round 2: flagged turns left out of follow up history, uploads must declare a size that fits (Worker and API, before parsing), stopped answers' output tokens estimated, card outcomes kept on disconnect. 300 API tests, 71 web tests. Still to verify on staging: real provider calls, pgvector version, a label uploaded end to end, and that the Worker streams events without buffering. |
| 2026-12-12 | Phase 1 | Phase 1 signed off by Jude after the gate PR (PR 2) merged and staging was checked live (HTTPS redirect, app at "/" for any client, lookalike admin paths refused). Phase 2 started. Release to main waits for the Railway production environment, production secrets, a Janus rerun on staging and Jude's approval. |
| 2026-12-12 | Phase 1 | Staging live: Railway project `cradle` (Postgres 17 with pgvector, API from the `staging` branch) and the Worker on staging.cradlenest.app and netops-staging.cradlenest.app; Google sign in tested on both hosts by Jude. Phase 1 Grand Masters gate: Aegis PASS after GitHub environment and branch settings were tightened; auth half closed by a test coverage review (Janus stopped by the safety system, rerun before release). Gate PR adds 23 API tests that each fail when their protection is removed, a plain HTTP to HTTPS redirect and empty segment refusal in the Worker, and `/` served for any Accept header. |
| 2026-12-12 | Phase 1 | 1.7 signed in shells ported for both apps (rail, app bar, phone tab bar, collapsible rail remembered per device), with the approved account card (popover on desktop, sheet on phones) and sign out that ends every session. Page not found inside the shell, server error without it; netops styles load only after sign in. `/api/me` reports when the session ends. Checked element by element against the approved mockups at 1440, 1024 and 375 px in both themes, including the open account card. 80 API tests, 57 web tests. |
| 2026-12-12 | Phase 1 | Crew review findings fixed (encoded admin path, sign in throttle, sign out, first sign in race, headers). Sessions 2 hours for everyone; session epoch so sign out revokes tokens. CI written: `ci.yml` (API, web, secrets and banned characters) and `deploy-worker.yml` (skips until Cloudflare secrets exist); Worker staging and production environments; oxlint replaces eslint. Error page mockups made for approval. 79 API tests, 40 web tests. |
| 2026-12-12 | Phase 1 | 1.2 to 1.6 built and tested (repo tooling, local stack, schema, Google sign in, Worker). Sign in result states and favicons approved. 1.7 sign in pages ported exactly; self hosted fonts and photos; 36 web tests and 49 API tests pass. |
| 2026-12-12 | Planning | Option 1 chosen, stack and crew agreed, scope cut list agreed. Auth, user and admin builds added at Jude's request. Docs written before code. Switched to Google only sign in (no passwords), open sign in with a daily cap, invite only as a setting. |

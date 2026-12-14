# Crew

How Cradle was built: one engineer (Jude) directing an AI builder and two AI reviewers, with CI and security tests as hard gates. This file records the roles, the rules, and what actually happened, so the process can be repeated and judged.

## 1. Roles

| Member | Who | Owns | Never does |
|---|---|---|---|
| Lead | Jude | Problem framing, product and design decisions, scope cuts, approvals for every merge to `main`, the README reasoning sections, all secrets and accounts | Paste secrets into the AI chat |
| Builder | Claude Code (main session) | Writing code, tests and docs; running CI locally; fixing review and CI findings; keeping these docs current | Merge to `main` without Jude's approval; invent scope outside Implementation.md |
| Reviewer A, correctness and leanness | Claude subagent, fresh context per review | Logic bugs, broken contracts between web and API, dead or bloated code, needless edge case handling, unclear names, missing tests, banned characters in user visible text | Write code; review security |
| Reviewer B, security and design | Claude subagent, fresh context per review | Auth and access control, IDOR, injection, secrets in code or logs, unsafe output rendering, headers, and whether the UI matches the approved design | Write code; review style |
| Grand Masters | Security specialist agents (Argus, Janus, Aegis) | Phase end attack and defence tests against staging | Run against production or anything outside Cradle |

Reviewers start with fresh context and receive the diff and the relevant docs, not the builder's reasoning, so they are not anchored on the builder's conclusions.

## 2. Workflow per phase

```mermaid
flowchart LR
  P[Plan item in Implementation.md] --> B[Builder writes code and tests]
  B --> L[Local checks pass]
  L --> PR[Pull request into staging]
  PR --> CI{CI}
  CI -- fail --> F1[Builder fixes] --> CI
  CI -- pass --> R[Reviewer A and B in parallel]
  R -- findings --> F2[Builder fixes or answers each one] --> CI
  R -- pass --> M[Merge to staging, auto deploy]
  M --> G{Grand Masters test on staging}
  G -- findings --> F3[Fix through a new PR] --> M
  G -- pass --> J{Jude approves release}
  J --> MAIN[Release PR staging into main, production deploy]
```

Rules
- No code before its item exists in Implementation.md. A better approach found mid build is written back into the doc first.
- One pull request per phase (two if large). Small enough to review in minutes.
- A single failing CI check or unresolved review finding blocks the merge.
- Either reviewer may challenge the other's finding or the builder's fix. Jude decides and the decision is logged below.
- When CI fails, the builder reads the log, fixes the cause (not the test), and records anything non obvious in the CI log section.

## 3. CI gates

Every pull request into `staging` or `main` runs:

| Check | Tool | Fails when |
|---|---|---|
| Python lint and format | ruff | Any lint error |
| Python types | mypy (strict on `cradle/` and `evals/`) | Any type error |
| API tests | pytest with a pgvector Postgres service | Any failure |
| Web lint and types | oxlint (eslint's TypeScript plugin does not support TypeScript 7 yet), tsc | Any error or warning |
| Web and Worker tests | vitest | Any failure |
| Build | vite build, wrangler dry run for staging and production, API Docker image build, `alembic check` (models match migrations) | Build fails or schema drift |
| Retrieval eval | `eval/retrieval/` questions and committed Voyage vectors, run by pytest (`api/evals/`) | Hit rate at 5 below 0.92, MRR below 0.75, any real question refused or unrelated question kept at the configured floor, or missing or stale vectors |
| Secret scan | gitleaks | Any finding |
| Dependency audit | pip-audit, npm audit | High or critical finding |
| Banned characters | `scripts/check_banned_chars.py` | Em dash, en dash as punctuation, or markdown bold in user visible strings and prompts |

## 4. Grand Masters gates

| Phase | Crew | Scope | Result |
|---|---|---|---|
| 1 Foundation and access | Aegis, Janus | Secrets, CI permissions, Docker image, branch settings; OAuth flow tampering, token forgery, role bypass | Aegis PASS on 2026-12-12 with two Medium findings, both fixed in GitHub settings (environments limited to their branch without admin bypass; branch protection enforced for admins). Janus was stopped by the model's safety system before reporting; with Jude's approval the auth half was closed by a test coverage review instead, which found 12 gaps, all closed by tests in the gate PR (each protection was removed in turn to confirm a test fails; the throttle and redirect tests pin configuration). Janus is to be rerun against staging before the release to main. |
| 2 RAG engine | Argus, Janus | API map, upload abuse, SQL injection, IDOR, R2 access | Defensive test on staging found six issues: one High (one huge line became one passage, about 79,000 input tokens per question), one Medium (slash redirect named the Railway origin), three Low (stopped answers kept their slot and spend, signed out chunked uploads reached the form parser, extension and type could disagree), one Info (platform headers). Aegis fixed all six on `fix/phase-2-grand-masters`, each with a test that fails when its fix is removed (Security.md, how I tested it). Pending review and a re-check on staging. |
| 3 User side | Argus, Janus, Aegis | Headers and CSP, XSS, rate limit and daily cap bypass, CORS | Pending |
| 4 Admin side and ship | Janus, Aegis | Prompt injection through chat and documents, admin route abuse, full re-verify | Pending |

Tests run against staging only. API keys used for live prompt injection tests are short lived, created and revoked by Jude, and never pass through the AI session.

## 5. Reviewer briefs

Reviewer A receives:
- The diff, Implementation.md item(s) being shipped, Architecture.md.
- Asks: Does it do what the item says? Any logic bug, race, or broken contract with the other side? Anything that can be deleted without losing behaviour? Any edge case handled that the item did not ask for and nobody will hit? Are tests meaningful (would they fail if the code broke)? Any banned characters in user visible text?
- Returns: findings ranked by severity, each with file, line and a concrete failure scenario. PASS or FAIL.

Reviewer B receives:
- The diff, Security.md, the approved design files (for UI changes).
- Asks: Is every new route authenticated and, where needed, admin only? Is every query owner scoped? Any injection, unsafe rendering, secrets in code or logs, weak cookie or header settings? Does the UI match the approved design exactly? There must be no deviations from it: any visible difference from the mockup (layout, spacing, colour, type, icons, copy, states, motion) that Jude has not approved fails the review. UI pull requests must attach side by side mockup and build screenshots at 1440, 1024 and 375 px, light and dark.
- Returns: findings ranked by severity with a concrete exploit or mismatch. PASS or FAIL.

## 6. Working with AI: do's and don'ts

The rules the build followed, kept here as the working list. The README's section on how I used AI tools explains them in my own words.

Do
- Decide the design and scope first, in writing, then let the builder implement against it.
- Keep the builder's instructions in files (CLAUDE.md, these docs), not in chat memory, so every session starts from the same rules.
- Review with fresh context agents that see the diff, not the builder's reasoning.
- Make quality machine checked where possible (CI, evals, scans) so standards do not depend on anyone remembering them.
- Read the code that matters most yourself: auth, data access, prompts.

Don't
- Paste secrets into an AI chat, or let an agent create or hold keys.
- Accept large generated changes without tests that would fail if they were wrong.
- Let the model write the reasoning a reviewer wants to hear from a person.
- Let an agent widen scope because it can; cut list first.

## 7. Decision and challenge log

| Time | Decision or challenge | Raised by | Outcome |
|---|---|---|---|
| 2026-12-12 | Option 1 (chat with docs) in a life sciences setting, FDA labels as demo corpus | Jude | Adopted |
| 2026-12-12 | Stack: Cloudflare Worker and R2, Railway API and Postgres with pgvector | Jude | Adopted |
| 2026-12-12 | Embeddings via Voyage; OpenAI used for moderation and as eval judge; same model for documents and queries | Jude, Builder | Adopted |
| 2026-12-12 | Add user and admin sign in and a lean admin console; split build into user side and admin side | Jude | Adopted |
| 2026-12-12 | Google only sign in (no passwords, no GitHub); own OpenID Connect code instead of a managed auth service; open sign in with daily cap, invite only as a setting | Jude | Adopted |
| 2026-12-12 | Admin console on its own host (`netops.cradlenest.app`), user app on `cradlenest.app`; admin API blocked on the app host | Jude | Adopted |
| 2026-12-12 | Admins use dedicated Google accounts from an `ADMIN_EMAILS` allowlist, separate from user accounts; no shared admin login; no promoting admins inside the app | Jude | Adopted (replaces same account for both) |
| 2026-12-12 | Domain `cradlenest.app` (user app) and `netops.cradlenest.app` (admin console); staging on `staging.` and `netops-staging.` | Jude | Adopted |
| 2026-12-12 | Design system and references to be chosen from research before Phase 1 code | Jude | Done: M4 direction and all 14 mockups approved |
| 2026-12-12 | Sessions shortened to 2 hours for users as well as admins; session epoch added so sign out revokes tokens on the server | Jude, Builder | Adopted |
| 2026-12-12 | Segmented control thumb re-measures after web fonts load, unlike the mockup, which could overhang 6 px on a cold load | Builder | Adopted by Jude |

## 8. CI and review log

| PR | Phase | CI result | Reviewer A | Reviewer B | Grand Masters | Notes |
|---|---|---|---|---|---|---|
| Pre PR (no repo yet) | 1, items 1.2 to 1.7 sign in pages | Local: ruff, mypy, pytest 74, tsc, vitest 40, npm audit and pip-audit clean | FAIL then fixed: sign in throttle counted twice and answered JSON on a browser navigation; untested policy branches; sign out needed a valid session; first sign in race gave a 500; Host and cf headers forwarded; small bloat and doc drift | PASS with condition, then fixed: percent encoded `/api/%61dmin` passed the Worker block (API decodes paths), so the Worker now refuses encoded paths and every admin route has a router level admin check; non ASCII state gave a 500; throttle reset on a key flood; three risks documented in Security.md | Not yet (runs on staging) | Both sign in pages matched the mockups in source review and an automated element by element comparison |
| 1 | 1, item 1.7 shells, account card, error pages | Green after one fix (gitleaks needed pull request read permission) | PASS, two rounds: lazy chunk error boundary, untested sign out wiring, a build check that could pass vacuously | FAIL then PASS: netops rail photo missing from the admin build, now enforced by `check:build`; chevron in the collapsed rail sent to Jude, who chose to hide it | Phase gate, see section 4 | Sign out failure notice chosen by Jude, mockup awaiting approval |
| 4 | 2, RAG engine (2.1 to 2.8) | Green on first push | FAIL then fixed: stream held a database connection through the model call; a new chat's id was lost when a stream failed; history never reached the answer model; a declined or empty answer was stored as answered; tokens of failed or stopped answers were not billed; duplicated visibility rule; mismatched section labels; ungrammatical one document refusal | FAIL then fixed: one account could exhaust the database pool with parallel chats (no concurrency limit, request session held through the stream) and race past the daily cap; uploads blocked the event loop; no upload rate, document or passage limits; NUL bytes gave a 500 and failed queries logged bound values; Security.md overstated some limits | Phase gate after merge | Round 2: Reviewer A PASS with three small findings (stopped answers billed about 1 output token, a disconnect while a card was sent overwrote its outcome, duplicated constants); Reviewer B FAIL on a flagged question reaching the models through the next turn's history, and uploads without a declared size parsed before sign in. All five fixed, each with a removal check. Round 3: Reviewer B confirmed the upload fix but found unchecked questions (aborted before the verdict, failed, never answered) still entering history; the filter became an allowlist of cleared turns, with a removal check. Round 4: two questions racing in one conversation could pair a flagged question with the other's reply; history now pairs question and reply by request id, with a race test. Every fix has a test that fails without it (11 removal checks in round 1, 5 in round 2). Declined: rerunning retrieval once per question in the eval (CI cost only), removing small fields used only by tests |
| 9 | 4, overview, users, admin management, photos (`phase-4-admin-overview-users`) | Local: ruff, mypy, pytest 629, tsc, vitest 206 (3 runs), oxlint, build, banned characters, gitleaks clean | FAIL, 1 important and 7 low fixed | FAIL, 1 high, 2 medium and 4 low fixed | Phase 4 | Backend 32 removal checks |
| 11 | 4, hardening and library tools (`phase-4-hardening`) | Local: ruff, mypy, pytest, vitest, tsc, banned characters (849 API, 249 web) | PASS, 3 medium and 5 low fixed | FAIL, 1 high, 3 medium and 2 low fixed (live streaming accepted) | Janus prompt injection, 7 findings (6 fixed, 1 accepted) | Backend removal checks for every new guard; flaky tests looped 50 times |
| 11b | 4, answer title and citation residue (`fix/answer-title-fallback`) | Local: ruff, mypy, pytest, banned characters (859 API) | FAIL, 2 fixed (title stems, parenthetical) | FAIL, 1 medium and 2 low fixed (recursion, title line) | Janus 28 of 28 pass after the fix | Each fix with a failing test |
| 12 | 4.6b External check (`phase-4-external-check`) | Local: ruff, mypy, pytest, vitest, tsc, oxlint, build, banned characters, gitleaks (915 API, 269 web) | PASS, 4 low notes, 3 fixed | PASS, 4 low fixed (cap across replicas, lost paid calls, name case, docs) | Mockup approved by Jude | Each fix with a failing test |
| 10 | 4, shared library, questions, activity log (`phase-4-library-questions-activity`) | Local: ruff, mypy, pytest 740, tsc, vitest 231, oxlint, build, banned characters, gitleaks clean | PASS, 1 medium and 4 low fixed | PASS, 1 medium and 2 low fixed | Phase 4 | Backend 40 removal checks |
| 8b | 3, Grand Masters fixes (`phase-3-hardening`) | Local: ruff, mypy, pytest 536 (3 runs, 1 intermittent failure in run 1), banned characters, gitleaks clean | Pending | Pending | Phase 3 gate | Argus 8 gaps fixed, Janus 17 access tests adopted (5/5 PASS) |
| 8 | 3, library, upload, catalogue (`phase-3-library`) | Local: ruff, mypy, pytest 507, tsc, vitest 166, oxlint, build, banned characters, gitleaks clean | FAIL, 3 medium and 4 low fixed | PASS, 4 low fixed | Phase 3 gate next | Backend 17 removal checks; visibility rule changed in one place |
| 7b | 3, conversational answers (`phase-3-conversational`) | Local: ruff, mypy, pytest 479, tsc, vitest 147, oxlint, build, banned characters, gitleaks clean | PASS, 7 items fixed (replies now fixed wording) | PASS, 2 medium and 3 low fixed | Phase 3 gate after PR 8 | Backend 28 removal checks; live planner request to be confirmed on staging |
| 7 | 3, conversations, search, History and Search pages (`phase-3-history-search`) | Local: ruff, mypy, pytest 423, tsc, vitest 128, oxlint, build, banned characters, gitleaks clean | FAIL, 3 web races fixed with tests | PASS, 3 low items fixed | Phase 3 gate after PR 8 | Backend 21 removal checks plus 1; deleting history keeps the daily cap |
| 6a | 3, live check fix: uncited answers become refusals (`phase-3-refusal-card`) | Local: ruff, mypy, pytest 368, tsc, vitest 105, oxlint, build, banned characters clean | PASS (cut-off answers fixed) | PASS (body capped, accepted risk recorded) | Phase 3 gate after PR 8 | Found in the PR 6 live check on staging |
| 6 | 3, chat: New question, streamed answers, work panel (`phase-3-user-ui`) | Local: ruff, mypy, pytest 365, tsc, vitest 103, oxlint, build, banned characters clean | PASS (8 low findings, 6 fixed) | PASS (decline suggestions and suggestion scope fixed) | Phase 3 gate after PR 8 | Backend 18 removal checks plus 1; visual check against new.html and chat.html at 1440 px |
| 5 | 2, Grand Masters gate fixes (`fix/phase-2-grand-masters`) | Green | PASS: a long boxed warning line lost text past 300 characters, a response cancelled before its first frame kept its slot until the TTL, the stopped outcome was set after closing the model stream; all fixed | PASS: escaping after the 4,000 character cut let a passage of "&" grow five times; fixed with a 4,800 byte cap after escaping, token level budget recorded as an accepted risk | Fixes the six Phase 2 findings (section 4, Security.md, how I tested it) | 11 removal checks, one per fix layer, plus 4 for the review fixes, each failed a test and was restored. Three Worker size tests updated because an unsized upload is now 411 and signed out uploads are 401; the long table line test now checks every character is kept across passages; merged e635bba; live rechecks on staging passed; Phase 2 signed off by Jude |
| 2 | 1, Grand Masters gate fixes | Green | PASS: replay test steered the Google stub, a weak duplicate test, "/" shell for any method; all fixed | PASS: redirect ran before the unknown host 404, 301 dropped POST bodies, "/" shell for any method, lookalike admin spellings; all fixed | Closes the Phase 1 gate (section 4) | Merged 4a733c3; live checks on staging passed; Phase 1 signed off by Jude |

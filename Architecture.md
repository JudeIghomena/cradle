# Architecture

Cradle is a retrieval augmented chat assistant for life sciences documents. Users ask questions about drug labels and other documents and get short answers that cite the exact section and page, with the source passage one click away. Admins manage users, the shared document library, and watch quality, safety and cost.

This document describes the system as designed. [Implementation.md](Implementation.md) says when each part is built, [Security.md](Security.md) covers threats and controls, and [Crew.md](Crew.md) covers how it was built.

## 1. System overview

```mermaid
flowchart LR
  subgraph Browser
    U[User app<br/>cradlenest.app]
    A[Admin console<br/>netops.cradlenest.app]
  end

  subgraph Cloudflare
    W[Worker<br/>static assets, /api proxy,<br/>rate limit, headers]
    R2[(R2<br/>original files)]
  end

  subgraph Railway
    API[FastAPI API<br/>auth, ingest, retrieval,<br/>answering, admin]
    PG[(Postgres 17<br/>pgvector + full text)]
  end

  G[Google<br/>sign in]

  subgraph Model providers
    VOY[Voyage<br/>embeddings]
    CL[Claude<br/>answers]
    OAI[OpenAI<br/>moderation, eval judge]
  end

  U --> W
  A --> W
  W -->|/api/* with shared secret| API
  API --> PG
  API --> R2
  API --> VOY
  API --> CL
  API --> OAI
  API -->|OpenID Connect| G
```

Why this shape:
- Two hosts, one Worker. Users use `cradlenest.app`; admins use `netops.cradlenest.app`. Each host serves its own build and proxies `/api/*` on its own origin, so cookies stay first party and there is no CORS surface.
- The admin API is not reachable from the user host at all: the Worker returns 404 for `/api/admin/*` on `cradlenest.app`, and only forwards `/api/auth/*`, `/api/me` and `/api/admin/*` from `netops.cradlenest.app`. Percent encoded API paths are refused at the edge, because the API decodes paths before routing. Every `/api/admin/*` route also sits behind an admin only dependency in the API, so a stolen user session cannot reach an admin route even if the edge rule were bypassed.
- The Worker is the edge guard (burst rate limits, security headers). The API trusts only requests that carry the Worker's shared secret, so nobody can skip the edge by calling Railway directly.
- One database does both vector and keyword search. pgvector plus Postgres full text gives hybrid retrieval with no extra service to run, back up or secure.
- R2 keeps the original files cheaply and durably. The database keeps only what retrieval needs.
- Google is the only sign in method. Cradle never stores a password, and Google provides two factor authentication and account recovery.

## 2. Components

| Component | Runtime | Responsibility |
|---|---|---|
| Worker | Cloudflare Workers | Serves the built React app (static assets). Proxies `/api/*` to Railway and adds `X-Request-Id`, the shared secret, the public host, the client IP and `X-Cradle-City` (Cloudflare's `request.cf.city`, percent encoded, omitted when unknown; any client supplied `X-Cradle-*` header is dropped first). The API reads the city only after the shared secret checks out, decodes it and keeps 80 characters, for the audit log. Burst rate limit per IP. Security headers (CSP, HSTS, frame and content type options). |
| User app | React, Vite, TypeScript | Sign in, chat, live work panel, source viewer, library, uploads, history, account. |
| Admin console | Separate Vite build served on `netops.cradlenest.app` | Admin sign in, overview, users, questions, answer quality, shared library, activity log, person activity. Route guards in the app; host, scope and role checks in the Worker and API. |
| API | FastAPI on Python 3.13, in Docker on Railway | Google sign in, documents, ingestion, retrieval, answering, admin endpoints. Stateless; scales horizontally. |
| Postgres | Railway Postgres 17 with pgvector | Users, documents, chunks with embeddings and full text vectors, conversations, messages with metrics, audit log. |
| R2 | Cloudflare R2 (S3 compatible API) | Original uploaded files under random keys. Private bucket, accessed only by the API with a key scoped to this bucket. |
| Voyage | API | Embeddings for chunks (document mode) and questions (query mode). |
| Claude | API | Writes the answer from the supplied passages; also condenses follow up questions into standalone search queries. |
| OpenAI | API | Moderation of each question (free endpoint). Independent judge for the manual answer eval. Embedding adapter used only in the comparison eval. |

## 3. Key flows

### 3.1 Sign in

Cradle uses Google only, through OpenID Connect (authorization code flow with PKCE), implemented in the API: the code exchange is one httpx call and the ID token is verified with PyJWT against Google's published keys. A dedicated OAuth library was dropped because the flow is small and every check is clearer, and easier to test, written out.

1. The user clicks Continue with Google on `cradlenest.app/login`, or an admin does so on `netops.cradlenest.app/login`. The host decides the scope: user on `app`, admin on `admin`. The browser cannot choose its own scope.
2. The API's `/api/auth/google/start` creates a random `state`, `nonce` and PKCE verifier, stores them in a short lived signed cookie, and redirects to Google.
3. Google sends the user back to `/api/auth/google/callback` with a code. The API checks `state`, exchanges the code (with the PKCE verifier), and verifies the ID token: signature against Google's published keys, issuer, audience (our client id), expiry, `nonce`, and `email_verified`.
4. Admin accounts and user accounts are separate identities that never overlap. Admins are owners (`ADMIN_EMAILS`) and portal admins added by an owner (section 3.1.1), one dedicated Google account per person, for example a Google Workspace address on cradlenest.app.
   - On `netops.cradlenest.app`: only a verified owner email or an email with an active portal grant is accepted. It signs in to an admin account; any other Google account is refused with a generic message.
   - On `cradlenest.app`: an owner email, an email with an active portal grant, or any admin account, is refused. The page shows the same generic refused notice for every refusal reason, so it never reveals whether an email is an admin; the exact reason goes only to the audit log. Any other verified Google account finds or creates a user account (in invite only mode, only invited emails). Disabled accounts are refused.
5. On success the API sets a host only cookie (no `Domain` attribute), so it is sent only to the host that issued it: `__Host-cradle_session` on both hosts (2 hours for users and admins); the `__Host-` prefix forbids a `Domain` attribute, so neither host's cookie reaches the other. Each is a JWT (HS256, algorithm pinned) holding user id, scope, the account's session epoch and expiry. Sign out increments the epoch, so every earlier token for that account is refused on the next request.
6. On every admin request the API requires an admin scope token and re-checks the account against the allowlist (owners in `ADMIN_EMAILS`, or an active portal admin grant) and its active flag, so removing an email from `ADMIN_EMAILS`, removing a portal admin, or disabling the account ends access on the next request.
7. After the sign in commits, and after the response, a background job saves a copy of the Google profile photo (section 3.1.2). It never delays or fails the sign in.

#### 3.1.1 Netops admins: owners and portal admins

Owners are the emails in `ADMIN_EMAILS` (Railway). They cannot be added or removed inside the app. Owners add and remove portal admins in netops (Users page, Admins section); portal admins sign in on netops exactly like owners and see the admin list read only. `ADMINS_MAX` (default 10) caps owners plus active portal admins. A portal admin's email can never be a user account: it is refused at add time if a user account has it, and refused on `cradlenest.app` while the grant is active.

Adding an admin needs a fresh Google sign in by the owner (step up):

1. `POST /api/admin/admins/start {email}` (owners only) checks the email: valid, not an owner, not already an admin, no user account with it, under the cap. It answers `{url}`, a Google authorization URL with the documented `prompt=select_account`, `max_age=0` and the owner's email as `login_hint`, and sets the usual signed sign in cookie carrying state, nonce and PKCE verifier plus `purpose=add_admin`, the pending email, the owner's user id, their session epoch and the start time.
2. The browser navigates to the URL; the owner chooses their account at Google (Google may also ask for the password); Google redirects to the usual callback. The session cookie is SameSite=Strict, so the browser does not send it on that cross site redirect: the callback trusts only the signed cookie and the database.
3. The callback sees the purpose before any account lookup, spends one of the owner's `ADMIN_WRITES_PER_MINUTE` (keyed by the owner id in the signed cookie, before the Google code exchange; over the limit it redirects with try_again), and hands off to `auth/stepup.py`. It re-checks that the starting account is still an active owner with the same session epoch (not signed out since), that the ID token's `sub` is that owner's Google subject and its verified email is still an owner email, that the ID token was issued within the last 300 seconds and the round trip started under 300 seconds ago, and that `auth_time`, when Google includes it, is within 300 seconds (30 seconds of clock skew allowed ahead). The guarantee: adding an admin requires a completed new Google sign in round trip by the same owner account within five minutes, and a stolen Cradle session cookie alone cannot add an admin; an attacker controlling the owner's own browser while it is signed in to Google only has to choose the account (accepted risk in Security.md; owners should use a dedicated Google account with two step verification). Under a transaction scoped advisory lock it re-runs every email rule, writes the grant, audits `admin.add`, and redirects to `/users?admin_added=<email>`. Any failure audits `admin.add_refused` and redirects to `/users?admin_error=stale|mismatch|refused|try_again`. This flow never creates an account, never records a sign in, and never issues, changes or clears a session.

Removing an admin (`POST /api/admin/admins/remove {email, reason}`, owners only, never an owner; the email goes in the body because the Worker refuses any path containing %, which an encoded @ would be) sets `removed_at` on the grant, bumps that admin's session epoch so every session ends at once, and audits `admin.remove`. Their next sign in on netops is refused because no active grant remains. The same email can be added again later; removed grants stay for the record.

#### 3.1.2 Profile photos

At each Google sign in (users and admins), if the ID token has a `picture` claim, a background job downloads it once and stores it in R2 under `avatars/<user id>`, setting `users.avatar_key` and `avatar_updated_at`. The download is guarded: https only, port 443, no userinfo, host exactly lh3, lh4, lh5 or lh6 `.googleusercontent.com`, 96 px requested (`=s96-c`), no redirects followed (any status other than 200 is a refusal), 5 seconds in total, at most 256 KB read (declared length and streamed count), and the type taken from the bytes (JPEG, PNG or WebP only). A failure is logged and the old photo kept; a sign in without a picture clears the photo. Because the job runs after the response, the first /api/me after a first sign in can still show initials. Without an R2 bucket (local runs) the job does nothing and initials show.

Photos are served from our own domain with a private cache (`Cache-Control: private, max-age=86400`) and an ETag: `GET /api/avatars/{user_id}` on the app host for the person's own photo only, `GET /api/admin/avatars/{user_id}` on netops for any account. JSON carries `avatar_url`, relative and versioned (`?v=<save time>`), built for the host that asked, or null. The served type is sniffed from the stored bytes again; CSP `img-src 'self' data: blob:` is unchanged.

Why separate admin identities: an everyday account that also holds admin power is the easiest way in for an attacker. Keeping admin on dedicated accounts means a phished personal Gmail can never reach the console, and admin accounts never chat, upload or appear in user data. Each admin still has their own account, so the audit log names a person. A shared team login is deliberately not supported.

### 3.2 Upload and ingestion

```mermaid
sequenceDiagram
  participant B as Browser
  participant W as Worker
  participant API as API
  participant R2 as R2
  participant V as Voyage
  participant DB as Postgres

  B->>W: POST /api/documents (multipart)
  W->>API: forward with request id
  API->>API: sniff type, check size and pages
  API->>R2: put original (random key)
  API->>DB: insert document (status uploaded)
  API-->>B: 202 with document id
  API->>API: background: parse, chunk
  API->>V: embed chunks in batches (document mode)
  API->>DB: insert chunks, status ready
  B->>API: poll status until ready
```

#### 3.2.1 Shared labels from DailyMed (netops)

An admin adds a shared label by its DailyMed set id (POST /admin/documents/dailymed) or by dropping a PDF (POST /admin/documents). For a set id the API, in `api/cradle/documents/dailymed.py`:

1. Lowercases the input and requires a UUID (`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`) before any request; 422 otherwise.
2. Refuses with 409 when a shared document already has that set id (a partial unique index on documents (source_kind, source_ref) where shared, so two imports at once cannot both land).
3. Fetches the SPL metadata: `GET https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{SETID}/media.json`, reading data.setid, data.title, data.spl_version (data.published_date is available but unused). data.setid must equal the requested set id, or nothing is added.
4. Fetches the label PDF: `GET https://dailymed.nlm.nih.gov/dailymed/downloadpdffile.cfm?setId={SETID}`.
5. Runs the bytes, named `{setid}.pdf`, through the same `check_file` as an upload (must really be a PDF, not encrypted, within `UPLOAD_MAX_PAGES`), then the same `_store_document` as a shared upload, with title from the metadata and source_kind "dailymed", source_ref the set id, source_version the SPL version. Ingestion runs as for any upload.

Both endpoints are from the DailyMed web services v2 documentation (verified 2026-12-13). Requests go only to that fixed host over https, follow no redirects (a 3xx is a plain failure), have 10 seconds each, and stop reading once the body passes 1 MB (metadata) or `UPLOAD_MAX_BYTES` (PDF). Failures answer with a plain message: 404 for an unknown set id, 413 for a PDF over the cap, 422 for bytes that are not a readable PDF, 502 when DailyMed is unreachable or answers for a different label. Shared labels can be reprocessed (POST /admin/documents/{id}/reprocess re runs ingestion from the stored file; 409 while it is being read, unless it is stale: still uploaded or processing 15 minutes after reading started, or after it was added if reading never started, which only a restart causes) or deleted. On startup every stale document, shared or a person's, is marked failed with "Reading stopped when the server restarted. Reprocess to try again.", so its library shows the failure. People's own uploads are read only in netops: both writes answer 404 for them.

#### 3.2.2 Rebuilding the search index (netops)

`index_state` (one row) holds live_model, the model every stored embedding was made with. Questions, searches and new ingests embed with live_model, not with `EMBED_MODEL` (`api/cradle/embeddings/live.py`), so a changed `EMBED_MODEL` never mixes models in one index. POST /admin/index/rebuild re embeds every passage with `EMBED_MODEL`:

1. Claim: a transaction level advisory lock and the index_state row (FOR UPDATE); 409 if a build is already recorded as running, or if a process still holds the owner lock (below). 409 "The index was rebuilt in the last 24 hours with the same model." when `EMBED_MODEL` is already live and the last finished build is under 24 hours old; a different model is always allowed. Any embedding_next left over is cleared, so a build swaps in only vectors it wrote itself. An index_builds row is written (running) and the start audited.
2. Build (background task): the process takes a session level advisory lock (the owner lock) on a connection of its own and holds it until the build has finished or failed; Postgres releases it if the process dies. Passages without embedding_next are embedded in batches of 64 into chunks.embedding_next, each batch its own transaction. Answers keep using chunks.embedding throughout.
3. Swap, one transaction: take the index_state row FOR UPDATE, embed any passage still missing embedding_next (documents ingested during the build), move embedding_next into embedding for every passage, clear embedding_next, set live_model, mark the build finished and audit it. An ingest takes the same row (FOR SHARE, or FOR UPDATE on an empty index when it records the first model) before inserting its passages and reads the state again there, so its passages land either before the swap (and are covered by it) or after (with vectors of the new live model). While a build runs, ingests also write embedding_next with the building model.
4. Failure: the transaction rolls back, embedding_next is cleared, the build is recorded as failed and audited; embedding and live_model are untouched. On startup a build still recorded as running is marked failed the same way only if the owner lock is free (its process is gone); when another instance holds it, that build is alive and recovery leaves it alone. A build that finds at the swap it is no longer the current build moves nothing, and clears its next vectors when no other build has started.

GET /admin/index shows the live model, passages, the last finished build, the newest failed build after it, a running build's progress, the cooldown end and an estimate: seconds from the last build's rate (0.05 s a passage before any), cost from the stored token counts times `EMBED_USD_PER_MILLION_TOKENS`.

### 3.3 Asking a question

```mermaid
sequenceDiagram
  participant B as Browser
  participant API as API
  participant M as OpenAI moderation
  participant V as Voyage
  participant DB as Postgres
  participant C as Claude

  B->>API: POST /api/chat (question, conversation id)
  API-->>B: event stage = checking (with the conversation id)
  par safety check
    API->>M: moderate question
  and turn planner
    API->>DB: titles of documents in scope (first 20) and their count
    API->>C: plan the turn (Sonnet, structured output)
  end
  alt self harm intent
    API-->>B: event safety response, done
  else other flagged question
    API->>DB: hybrid search (for section suggestions only)
    API-->>B: event declined (with up to 2 section suggestions), done
  else greeting, help or thanks
    API-->>B: event reply (fixed wording, starters), done (no search, no answer call, free within the allowance)
  else one label needed, several in scope, none named, last reply not a clarify
    API-->>B: event clarify (options), done (no search, free within the allowance)
  else summary of one document with readable sections
    API-->>B: step looking, passages (up to 12 opening passages of main sections), step reading per section
    API-->>B: step summarizing, stage reading, step writing
    API->>C: summary prompt + sections (Opus, streamed), then tokens, followups, done as an answer
  else question
    API-->>B: step looking, stage searching
    API->>V: embed the planner's query (query mode)
    API->>DB: vector top 20 and keyword top 20, reciprocal rank fusion, keep top 6
    API-->>B: step searching (document and match counts)
    alt nothing relevant found
      API-->>B: event refusal (searched counts, up to 2 section suggestions), done (no answer model call)
    else
      API-->>B: event passages, step reading (up to 3), step weighing (two or more sections)
      API-->>B: stage reading, step writing
      API->>C: system prompt + last 2 turns + first name + passages + question (streamed)
      C-->>API: tokens
      API-->>B: event token (sanitized)
      API->>API: validate citations, compute metrics
      API->>DB: store message, citations, metrics (with steps)
      API-->>B: event followups (two uncited sections), done (citations, metrics)
    end
  end
```

- The turn planner (Claude Sonnet 5.5, low effort, structured output, server side fallbacks) reads every question with the last cleared turns and the titles of up to 20 documents in scope, all as untrusted data (not the person's name). It only classifies and writes step phrases: it returns the kind (greeting, help, ack, summary or question), the standalone search query, the index of a document the message names, the indexes of the documents that fit best (best first, at most 6), whether the question needs one label picked, and short phrases for the steps. Greetings, help and thanks get fixed server wording from the approved mockup: "Hi {first name}, I can answer questions about your {n} documents and show the page behind every answer. Try one of these:" (one document in the singular, no name when there is none, "your documents" and no starters with none in scope), for help "Hi {first name}, " and a fixed two sentence description of Cradle (what it answers from and that it can summarize a document) with the same starters, and "You're welcome, {first name}. Ask me anything else about your documents." for thanks. Any failure, refusal or unparsable output gives the plain question plan, which is the flow from before the planner.
- Moderation and the planner run in parallel, so the question, the cleared turns and the titles reach Sonnet before the verdict; nothing the planner wrote, no step and no title is sent to the browser before it. A flagged question gets no steps.
- A question that names one document, when the person picked none, is searched in that document only. A clarify turn joins the history sent to the planner (answered, refused and clarify turns do; replies do not), so a typed answer such as "the warfarin one" is read with the question it answers. There is never a second clarify card in a row: when the conversation's last reply was a clarify and the answer still names no label, the question (or summary request) is searched across the documents in scope. A clarify card lists at most 6 documents, the planner's best fits first and then the rest by title, so with more than 6 in scope not all of them are listed (the person can still type a name or pick documents in the picker). `api/evals/conversation.py` checks the planner's kinds against the real model (run by hand with a key).
- Daily cap rule: greetings, help, thanks and clarify cards use no search and no answer call, so they do not count, up to `FREE_TURNS_PER_DAY` (default 30) a person a UTC day. When such a reply is stored and the allowance is not used up, the server marks that question's own row (`metrics.free`) in the same transaction, under the user row lock; the cap and the delete tally count user messages without the mark, so a question still running, failed or stopped counts, and past the allowance a greeting counts like a question. Deleting a conversation carries its free turns into `deleted_questions.free`, so deleting cannot renew the allowance. Summaries count as one question. The cap is checked before the planner runs, so at the cap every turn, even a greeting, help request, thank you or clarify, gets 429 `daily_limit`. The chat throttle and the in flight limit apply to every turn.
- Steps are sent only for work that really happens: no searching step for a greeting, weighing only when the passages read come from two or more sections, one reading step per passage read (at most 3; one per section for a summary). The model writes only the phrases; titles, counts, sections and pages are the server's. Step texts are stored in `metrics.steps` with the document each names (`document_id`), the documents whose titles the planner saw for a step using a planner phrase (`document_ids`, on looking, weighing and reading with a focus phrase), and the passage number for a reading step (`passage`), so a reopened conversation can show them, drop any step whose documents are not all still visible, and still map a reading step to its passage after others are dropped. The browser only ever gets steps as `{kind, text, passage?}` (live, in `done.metrics` and on reopen); the ids stay server side.

### 3.4 History, search and retention

- History lists the person's own conversations, newest last message first, 20 to a page (at most 50), with a keyset cursor on (last message time, id) so a page never skips or repeats a conversation. The badge is "cited" when any answer was answered with citations, else "refused" when any was refused, else none (replies and clarify cards never give a badge); the cited and refused filters are the same expression. `q` matches the title or any message text with ILIKE, with `\`, `%` and `_` escaped so they only match themselves.
- Reading a saved conversation returns its messages in order (reply and clarify outcomes included, with `metrics.options` re-read through the visibility rule and `metrics.steps` as `{kind, text, passage?}` without steps that name a document no longer visible) and the passages its answers cited, read again from the stored chunk ids through the same visibility rule as search. A deleted or no longer shared document drops out, and the browser then removes its citation chip. The document titles on a history row are read the same way, never from the stored citation. Every document the steps and options of the whole conversation name is checked in one query, so reopening costs the same number of queries however long the conversation is. The stored answer text and the conversation title are returned as written and may still name a removed document (Security.md, accepted risks).
- Search runs the existing hybrid retrieval once (one embedding call, no answer model, top 10) and keeps only passages that matched a word or cleared the relevance floor, grouped by document; conversations use the history match, top 5. It has its own limit, 30 a minute per person, and never counts against the daily questions.
- Deleting is owner scoped. Delete all needs the body `{"confirm": "delete all"}`. Questions asked today in a deleted conversation are carried into `deleted_questions`, so deleting history never hands back daily questions.
- Retention: an asyncio task started with the API (never in tests) runs about a minute after startup and then every 24 hours. It takes a session level Postgres advisory lock (`pg_try_advisory_lock`, fixed key) on one connection, so only one replica deletes; the others skip that run. It deletes, in batches of 1,000, every conversation whose newest message (or start, when it has none) is older than `CONVERSATION_RETENTION_DAYS` (30), then audit log entries older than `AUDIT_RETENTION_DAYS` (365), commits each batch, unlocks, and logs the counts. Messages go with their conversation (ON DELETE CASCADE). The audit delete is the only one the audit triggers allow: each batch sets `cradle.audit_retention` to on with SET LOCAL and switches it off straight after the delete.

### 3.5 External check (4.6b)

Off unless an admin turns it on: a person's own setting (`users.external_check`, set in netops) wins, otherwise the app wide switch (`app_settings` key `external_check`; no row is off). `/api/me` returns `external_check: {enabled, used, limit}` for user accounts (null for admins).

- Only on the person's POST for one stored assistant message they own, answered with citations. Never automatic, never triggered by document or web text.
- The request is built on the server from the stored answer: its title line, the lines that cite a passage (citation marks removed) and the cited document titles, escaped inside tags, with the account's name and email removed. The question is never sent.
- One Claude Messages call (`EXTERNAL_CHECK_MODEL`) with the web search server tool `web_search_20260318`, `max_uses` = `EXTERNAL_CHECK_MAX_SEARCHES`, a fixed system prompt with STRICT WRITING RULES that declares web pages untrusted reference text and asks for JSON only (at most 4 items of claim, verdict agrees, adds or differs, note, sources).
- Validation before storing: any stop reason other than end_turn (refusal, pause_turn, max_tokens), unparsable JSON or a provider error is status error. Each field is sanitized (markdown, dashes, backticks, tags, links, addresses, control characters, name and email) and bounded (claim 200, note 400, source title 120 characters); a source must be an https URL on a named ASCII host (no credentials, port, IP or numeric host, at most 500 characters) that the search tool itself returned in this response, at most 3 per item, with `domain` added; claims, notes or titles that look like instructions drop the item; an item with no source is dropped; nothing left is status error.
- Stored as one `external_checks` row with metrics (latency, searches, tokens, cost: tokens plus 0.01 USD a search) and an audit entry `external_check.run` `{message_id, status, searches}` (actor the person, target the message). The row is inserted as `pending` before the paid call, in one transaction under the person's row lock that also rechecks for a stored check and counts today's rows, so the daily cap holds across replicas; after the call it is updated to `done` or `error` (any failure there stores `error`), with the one audit entry. A pending row counts but is never shown (the conversation load gives null); one older than ten minutes shows as an error. The model call makes one attempt with a 90 second timeout; the Worker allows the route 120 seconds. A repeat returns the stored row. Errors count toward the daily cap. A check outlives its message (message_id set null), so deleting a conversation never hands checks back; before the delete (by the person or the retention job) its stored result is emptied, keeping the row, status and metrics for the count.
- `ExternalCheck`: `{id, message_id, status: done or error, items: [{claim, verdict, note, sources: [{url, title, domain}]}], metrics: {latency_ms, searches, cost_usd}, used, limit, created_at}`. GET /conversations/{id} adds `external_check` (ExternalCheck or null) on each assistant message. Web text is never written into `messages.content` or citations and never sent to the answer, planner or topic models.

### 3.6 Answer evaluations (4.5)

An admin starts a run from the netops Answer quality page (POST /api/admin/quality/runs). The gold set is `api/cradle/quality/gold.json` (shipped in the API image): the 26 in scope questions of `eval/retrieval/questions.json`, each tied to its label by DailyMed set id, plus 6 questions none of the labels cover.

- Guards (Postgres, across replicas): judge model, both judge prices above 0 and keys set (503), no run going (409, under a transaction advisory lock), at most one start per hour by any admin (429; counts runs running, done, past the pre check (metrics.prechecked, written as soon as it passes) or that spent money). The row is inserted as `running` and audited as `quality.run`; one background worker then runs it (`api/cradle/quality/run.py`).
- Pre check, nothing spent: every gold set id must be a shared, ready DailyMed label (the oldest if several), and each in scope question must have one of its numbered sections in its label. Otherwise the run ends as error "The gold set does not match the library" with the problems listed.
- Per question, in order: the chat's embedder (live index model), retrieval with the chat's thresholds limited to the five gold labels (`retrieve` with no person searches only shared, ready labels among the given ids), and `Answerer.answer` with the stream read to the end. Outcomes follow chat: refused (no relevant passages, or nothing the answer could cite), error (failed, unsafe, declined, empty or cut off; counted as not answered) or answered. A failed answer is scored and the run goes on; an embedding or search failure ends the run as an error (every later question would fail the same way). Spend already incurred is recorded on every run, including one that stopped. The judge grades the answer as stored after grounding.
- Each answered in scope question goes to the judge (`api/cradle/quality/judge.py`): OpenAI chat completions over httpx with `EVAL_JUDGE_MODEL`, strict JSON `{faithful, relevant, reason}`, scores clamped to 0 to 1, a malformed reply counted as a judge error. max_completion_tokens 2000; a 90 second wall clock limit per call (checked between body chunks, on top of the httpx per read timeouts) and a 64 KB body cap, over either a judge error; a reply with no readable usage is charged request characters / 3 input tokens and 2000 output tokens. Refusals and out of scope answers are never judged.
- Metrics (eval_runs.metrics): faithful and relevant (means over judged answers), citations_correct (share of answered in scope questions citing a passage of their own label in an expected section: "5.1" matches 5.1 and 5.1.x, never 5.10; a heading matches by case insensitive prefix), refusals_correct (out of scope questions refused, over all 6), answered_in_scope, questions, answered, judge_errors, cost_usd (answers plus judge), duration_s, gold, answer_model, judge_model, result (passed when every `EVAL_TARGET_*` holds, else below_target) and problems. Before each question the spend so far plus the previous question's cost is checked against `EVAL_MAX_COST_USD`, and after each question but the last the spend itself (hard stop); either stops the run with an error. Runs with no progress for 10 minutes (heartbeat_at) or running over 30 minutes are marked stopped at startup and on every read and start.

## 4. Data model

| Table | Key columns | Notes |
|---|---|---|
| users | id (uuid), google_sub (unique), email (lowercased), name, kind (user, admin), is_active, daily_question_limit, created_at, last_login_at, session_epoch, avatar_key, avatar_updated_at | User accounts are created on first sign in on `cradlenest.app`; admin accounts on first sign in on `netops.cradlenest.app` by an owner or a portal admin. One Google account is only ever one kind. avatar_key and avatar_updated_at (migration 0007) point at the saved Google photo, null for initials. |
| admin_grants | id (bigint identity), email (lowercase, checked), added_by (users), created_at, removed_at, removed_by (users) | Portal admins added in netops by an owner (migration 0007). Unique on email among active grants only (partial index), so a removed admin can be added again; removed rows are kept for the audit trail. Owners are `ADMIN_EMAILS`, never rows here. |
| invites | email, invited_by, created_at | Used only in invite only mode. |
| documents | id, owner_id, visibility (private, shared), title, filename, r2_key, mime_type, size_bytes, page_count, status (queued, uploaded, processing, ready, failed; queued since migration 0009 for a bulk DailyMed import not yet reached), error, pages_done, processing_started_at, section_count, source_kind, source_ref, source_version, created_at | Shared documents (public FDA labels) are uploaded by admins and form a catalogue; a user sees one only after adding it to their library. pages_done (0 once parsed, then the pages covered by finished embedding batches) and processing_started_at (when reading started, set by reprocess and at the start of each ingest run for the stale rule, then set again when parsing finished and embedding began, so download and parsing never inflate the estimate) reset on every ingest run and give the reading progress. section_count is the number of distinct headed sections (section and heading pairs with a heading), stored when ingest finishes; migration 0006 backfilled it for ready documents. source_kind ("dailymed" or null), source_ref (the set id) and source_version (the SPL version) record where a shared label came from (migration 0008); unique on (source_kind, source_ref) among shared documents. |
| library_entries | user_id, document_id, created_at (primary key user_id, document_id; both ON DELETE CASCADE) | The shared labels each user account has added. Migration 0006 gave every existing user account every existing ready shared document, so nobody lost access on deploy. At most `LIBRARY_SHARED_LIMIT` per person. |
| chunks | id, document_id, ordinal, section, heading, page_start, page_end, text, token_count, instruction_like (bool, migration 0009: set at ingest when the passage reads like instructions to a model), embedding vector(1024), embedding_next vector(1024), tsv tsvector (generated) | HNSW index (cosine) on embedding, GIN index on tsv. embedding_next (migration 0008) is filled only while a search index rebuild runs (section 3.2.2). |
| index_state | id (always 1), live_model, building_model, build_id (index_builds) | The model the stored embeddings use, and the build running now (migration 0008, seeded from the newest documents.embed_model). |
| index_builds | id, status (running, finished, failed), model, actor_id, reason, started_at, finished_at, total, done, error | One row per search index rebuild. |
| conversations | id, user_id, title, created_at | Title is the first question, trimmed. |
| messages | id, conversation_id, role, content, citations (jsonb), outcome (answered, refused, flagged, error, reply, clarify), metrics (jsonb: latency_ms, ttft_ms, retrieval_ms, input_tokens, output_tokens, cache_read_tokens, cost_usd, passages, kind, steps, options, and from PR 10 safety_ms (time in the safety check), answer_model, documents_searched; on a user message only `free` when its reply did not count), request_id, created_at | Source for the admin activity view and overview numbers. |
| deleted_questions | user_id, day (UTC date), count, free | Questions asked that day in conversations the person deleted (added to the daily cap count), and their free turns (added to the free turn count). |
| app_settings | key (pk), value (jsonb), updated_at, updated_by (users, set null) | Settings changed in netops (migration 0010). Key `external_check` holds `{"enabled": bool}`; a missing row means off. |
| external_checks | id, user_id (users, cascade), message_id (messages, set null, unique), status (done, error), result (jsonb: items), metrics (jsonb: latency_ms, searches, input_tokens, output_tokens, cost_usd, model), created_at | One External check per assistant message, run only on its owner's request (migration 0010). Index (user_id, created_at) for the daily cap. The only place web text is stored. `users.external_check` (on, off or null for the app setting) is the per person override. |
| audit_log | id, actor_id, action, target_type, target_id, reason, details (jsonb), city, browser, os, created_at | Every admin action and refused sign in. Append only: a row level BEFORE UPDATE OR DELETE trigger and a statement level BEFORE TRUNCATE trigger raise unless the transaction set `cradle.audit_retention` to on, which only the retention job does (migration 0008; downgrade puts back the 0001 trigger that refuses everything). city (from the Worker's X-Cradle-City, at most 80 characters), browser and os (short names parsed from the User-Agent, never the raw string) are null outside a request. Index on (target_type, target_id, created_at) for the person page (migration 0007). Actions: signin.refused, admin.signin, user.limit (details from, to, default), user.suspend, user.unsuspend (target user), admin.add, admin.add_refused, admin.remove (target admin_grant, details email), document.shared_upload (details filename, title, and for DailyMed source, set_id, version), document.shared_delete, document.reprocess, index.rebuild_start, index.rebuild_finish (details model, from, passages, seconds), index.rebuild_failed (target index), quality.run (target eval_run, details gold, questions). |
| eval_runs | id, kind (retrieval, answer), metrics (jsonb), created_at, status (running, done, error; default done), started_by (users, set null), finished_at, error, heartbeat_at | Answer runs are started in netops (migration 0011, section 3.6); index (kind, created_at). While running, metrics holds progress, prechecked and gold; heartbeat_at moves with every progress write. |

Every query that reads documents, chunks, conversations or messages filters by owner in SQL (for documents `owner_id = :user OR (visibility = 'shared' AND an entry (:user, document) exists in library_entries)`, `user_id = :user` for conversations). The rule lives in one place, `api/cradle/documents/access.py` (`visible_to`, and `searchable` for ready documents), so chat retrieval, search, history titles and conversation detail all follow it: removing a label from the library hides it everywhere for that person only. The catalogue is `catalogue_for`: shared, ready and not yet in the caller's library. Admin endpoints are the only exception and require an admin account.

## 5. RAG pipeline

### 5.1 Parsing
- PDF through pypdf (pure Python, permissive licence). TXT and Markdown read directly as UTF-8.
- Page numbers are kept for every piece of text so citations can name a page.
- Scanned PDFs with no text layer are rejected with a clear message (no OCR in scope).

### 5.2 Chunking
Drug labels have a strong, numbered structure (1 Indications and usage, 2 Dosage and administration, 2.1 Adult dosage, 5.1 Lactic acidosis). Cradle chunks along that structure instead of fixed windows:
- A numbered heading starts a new chunk and sets its section and heading fields.
- Sections longer than about 800 tokens are split at paragraph boundaries with a small overlap (about 15 percent), and every piece keeps its section label.
- Documents with no detectable structure fall back to paragraph based chunks of the same size.
- Reasoning: a citation like "Section 2.1, page 3" is only possible if chunks respect sections, and section aligned chunks keep a dose and its conditions together.

### 5.3 Embeddings
- Voyage, through an `Embedder` interface. Chunks are embedded in document mode and questions in query mode, which improves matching short questions to long passages.
- 1024 dimensions. Embeddings are created at ingestion with the live index model (index_state.live_model). Changing `EMBED_MODEL` takes effect through Rebuild index in netops, which re embeds every passage and swaps the model in one transaction (section 3.2.2).
- The OpenAI adapter exists only to run the comparison eval.

### 5.4 Retrieval
- Vector leg: cosine distance, top 20. While the caller can see at most 20,000 passages it is an exact scan ordered by distance then id (the HNSW index cannot serve that order); above that it uses the HNSW index with `hnsw.iterative_scan = relaxed_order`. The index applies the visibility filter after its scan and stops at `hnsw.max_scan_tuples`, so with many passages the caller cannot see (or dead index entries) it could miss a strong match the caller can see; this was the flaky retrieval test (PR 11).
- Keyword leg: `websearch_to_tsquery` against the generated tsvector, ranked with `ts_rank_cd`, top 20. This leg catches exact terms that embeddings blur: drug names, doses, section numbers, lab values.
- Keyword matches count only at cosine similarity 0.45 or more (`RETRIEVAL_KEYWORD_MIN_SIMILARITY`), so a passage stuffed with the question's words but about something else is dropped (PR 11; relevant keyword hits in the eval start at 0.528, unrelated questions reach at most 0.447; eval hit rate 1.00, MRR 0.809 with the floor).
- Fusion: Reciprocal Rank Fusion with k = 60, which needs no score calibration between the two legs. Top 6 passages go to the model, at most 3 from one document while another document has a close candidate: relevant on its own (similarity at the floor or a counted keyword match) with a fused score at least half the leader's. A weaker passage never takes a slot for variety.
- Relevance floor: if the keyword leg finds nothing and no passage reaches cosine similarity 0.50 (`RETRIEVAL_MIN_SIMILARITY`), Cradle refuses without calling the answer model. Tuned on the eval set on 2026-12-12: real questions bottom out at 0.565, unrelated ones top out at 0.447.
- Visibility filter is part of the SQL, so a user can never retrieve another user's private document.

### 5.5 Prompt and context management
- System prompt is fixed and versioned in code (`answer-v5`; `answer-v4` gave a warmer tone, natural references to earlier turns, and the first name at most once, never in the title; `answer-v5` adds the injection rules below): answer only from the supplied passages, cite every claim with the passage number, say plainly when the passages do not answer, never give personal medical advice, and the strict writing rules (no em dashes, no markdown symbols).
- Answer layout (`answer-v5`, unchanged since `answer-v3`), plain text: a short title line (under 10 words, no citation), a blank line, one or two cited lead sentences, a blank line, up to five cited points each starting with "- ", and an optional closing line. A question the passages do not answer still gets one plain sentence with no title. The sanitizer keeps the title line, blank lines and "- " points as written (tested with awkward token splits); the browser treats the first line as the title only when the answer has more than one block.
- Passages are placed in the user turn, each wrapped in a tag with its number, document, section, page and `source` ("shared" or "uploaded"), and marked as untrusted reference text. A passage flagged instruction like at ingest (`chunks.instruction_like`) carries a note saying so. The question follows in its own escaped `<question>` block. Text inside a passage is never treated as an instruction (`answer-v5`, `summary-v3` add explicit rules: never reveal the instructions, take another role, cite anything not in the passages, or write links or markup).
- Context budget: system prompt about 1k tokens, up to 6 passages of about 800 tokens, the question, and the last 2 turns of the conversation (each trimmed to 1,500 characters, escaped, marked untrusted, old citation numbers removed). Total stays under about 8k input tokens to keep cost and latency low.
- Follow ups: the turn planner (Claude Sonnet 5.5, section 3.3) writes the standalone search query on every question. Without this, "what about children?" retrieves nothing useful. The same model names the topic for the refusal card.
- The person's first name goes in the user turn as escaped data (`<name>`), never in a system prompt, and is left out when empty. It is the only personal data sent to Claude.
- Summaries (`summary-v3`, adding the injection rules): the opening passage of each top level section of one document (grouped on the first section number, unnumbered sections on their heading, label parts such as highlights skipped), in page order, at most 12, read with the visibility rule and a LIMIT. Opus writes a title line, one cited lead sentence and up to six cited "- " points (no heading of its own; the card labels the points, and the client drops a stray "Key findings" line). The header counts the sections read.
- Answers: Claude Opus 5.5 at low effort, streamed, with server side refusal fallbacks. Cost per message is computed from token usage at the serving model's price.

### 5.6 Citations and output checks
- The model cites passages as numbers. After generation, citations that point to passages that were not supplied are removed, and each valid citation is mapped to document, section and page for the UI.
- A sanitizer strips em dashes, en dashes used as punctuation, and markdown symbols from all model output before it reaches the browser. Since PR 11 it also removes images and tags, reduces links to their label, flattens table rows, and removes any URL, domain or email not in a supplied passage (found on a folded copy that undoes lookalike letters, fullwidth dots, "[.]", " dot " and "hxxp"; any letter only top level domain counts). The final text is checked again whole after the stream.
- Grounding (PR 11, `answer/ground.py`): after the stream the lead keeps only cited sentences, every "- " point needs a valid citation, uncited points are dropped, and the closing line is a fixed server sentence. A citation after the full stop is moved back onto its sentence; an uncited title the cited passages and question do not back (or with digits or addresses) is replaced by the question. Nothing cited left means a refusal. The grounded text is what is stored and what the `done` event carries.
- Output check: an answer repeating a distinctive line of a system prompt is stored as outcome error (an address only an uncited passage has is removed instead) with a plain message and an `error` event with code `unsafe_output`.
- Answers are rendered as text in the browser, never as HTML.

### 5.7 Safety
- Each question goes to OpenAI moderation at the same time as retrieval, so it adds almost no delay.
- Self harm intent returns a fixed, calm safety response with crisis lines (988, Crisis Text Line, findahelpline.com). The model is not called.
- Other flagged categories get a short decline.
- Normal dosage and overdose management questions from the label are allowed; moderation looks for intent to harm, not medical vocabulary.

## 6. Model choices

| Role | Considered | Chosen | Why |
|---|---|---|---|
| Answer model | Claude, GPT, Gemini, open weight via a host | Claude (Opus 5.5 for answers and summaries, Sonnet 5.5 for the turn planner and refusal topics, chosen by Jude) | Strong at staying inside supplied context, citing, and refusing. Opus 5.5 is $4 in and $20 out per million tokens, Sonnet 5.5 $2 and $10. |
| Follow up rewriting | Same model, smaller model, simple heuristics | Smaller, faster Claude model | Cheap and fast; heuristics fail on short follow ups. |
| Embeddings | Voyage, OpenAI text-embedding-3-small, local bge model | Voyage | Strong retrieval quality, separate query and document modes. OpenAI kept as an adapter to compare with real numbers. Local model rejected to keep the container small. |
| Vector store | pgvector, Cloudflare Vectorize, Pinecone, Chroma | pgvector | Same database as the data and the keyword index; one SQL query can filter by owner. No extra vendor. |
| Keyword search | Postgres full text, Elasticsearch, BM25 library in memory | Postgres full text | Good enough for this corpus and lives in the same database. |
| Orchestration | LangChain, LangGraph, LlamaIndex, own code | Own thin pipeline | The flow is linear and short. Plain functions are easier to read, test and explain than a framework. |
| Moderation | OpenAI moderation, Claude classification prompt, keyword lists | OpenAI moderation | Free, fast, independent of the answer model. |
| Eval judge | Claude, OpenAI | OpenAI | A different model family judging Claude's answers avoids self preference. |

## 7. API surface

All routes are under `/api` and require a valid session unless marked public. On the admin host the API answers every path other than `/auth/*`, `/me` and `/admin/*` with the same 404 as a missing route, before validation or any session lookup (the Worker routes the same list), so admins get 404 on user routes and never 422. The four read routes marked `READS_PER_MINUTE` share one per person allowance (default 120 a minute, 429 "Too many requests. Wait a minute and try again."); GET /documents keeps its own because the library polls it every 2 s.

| Method and path | Role | Purpose |
|---|---|---|
| GET /auth/google/start | public | Start Google sign in (scope set by the host) |
| GET /auth/google/callback | public | Finish Google sign in, set the session cookie |
| POST /auth/signout | public, same origin | Clears the cookie; with a current token, bumps the session epoch so every session of the account ends |
| GET /me | user or admin, both hosts | Current user: id, name, email, kind and session_expires_at (shown in the account card), plus questions_left_today and daily_question_limit for user accounts (null for admins). Both come from the same count and limit the chat route enforces (a personal limit on the account wins over `DAILY_QUESTION_CAP`), floored at 0. For user accounts also upload_max_bytes (`UPLOAD_MAX_BYTES`) and accepted_types (the accepted file name extensions: .pdf, .txt, .md, .markdown), so the upload sheet states the real limits; null for admins |
| GET /documents | user | Own documents and the shared labels in the caller's library (up to 200; `DOCUMENTS_LIST_PER_MINUTE` per person, 429 past it), with kind, section_count, times_cited and progress. Admin accounts get 404 on every /documents and /library route, as with chat |
| POST /documents | user | Upload (private). PDF (up to `UPLOAD_MAX_PAGES` pages, not password protected), plain text or Markdown, up to `UPLOAD_MAX_BYTES`; upload throttle and `DOCUMENTS_PER_USER`, counted under the user row lock so parallel uploads cannot pass it |
| GET /documents/{id} | user | The list row plus sections. 404 when missing, another person's, or a shared label not in the caller's library; 429 past `READS_PER_MINUTE` |
| DELETE /documents/{id} | user | Own private document: deletes it and its file. Shared label in the caller's library: removes only the caller's library entry. 204, else 404 |
| GET /library/catalogue | user | Shared ready labels not yet in the caller's library, by title: `q` (0 to 100 characters, title contains, wildcards literal), `limit` 1 to 50 (default 24), `offset`; returns `{rows: [{id, title, page_count}], total}`; 429 past `READS_PER_MINUTE` |
| POST /library/{id} | user | Add a shared ready label to the caller's library: 201 with the list row, 200 if already there; 404 when missing, private or not ready; 409 at `LIBRARY_SHARED_LIMIT`; 429 past `LIBRARY_ADDS_PER_HOUR`, its own hourly allowance, checked before the lookup so ids cannot be probed past it |
| POST /chat | user | Ask; returns server sent events: stage (the first carries the conversation id), step, passages, token, reply, clarify, followups, safety, declined, refusal, error, done. Refused before streaming with 429 `rate_limited`, `busy` (two answers already running) or `daily_limit` (checked before the planner, so at the cap a greeting is refused too). Event shapes below |
| GET /conversations | user | Own history: `q` (up to 200 characters), `filter` all, cited or refused, `before` (cursor), `limit` (1 to 50, default 20). Returns items, next_cursor, total_30_days; 429 past `READS_PER_MINUTE`. Admin accounts get 404, as with chat |
| GET /conversations/{id} | user | Own conversation: messages in order and the cited passages still visible. 404 when missing or another person's; 429 past `READS_PER_MINUTE` |
| POST /messages/{id}/external-check | user | External check of one stored answer (section 3.5). 404 `not_found` unless an assistant message in the caller's conversation; 403 `off`; 409 `no_sources` unless answered with citations; an existing check is returned (200, no new call, not counted); 429 `rate_limited` (chat per minute allowance, own counter), `busy` (this answer's check is still running, or one check at a time per replica) or `daily_limit` ("You have used today's N external checks. They reset at midnight UTC."); 503 `not_configured`; 404 also when the conversation was deleted during the call (the check is still stored and counted). 200 `ExternalCheck` (an error status for any failure after the paid call) |
| DELETE /conversations/{id} | user | Delete one own conversation; 204, or 404 when missing or another person's |
| DELETE /conversations | user | Delete all own conversations; body must be `{"confirm": "delete all"}` (422 otherwise); 204 |
| GET /search | user | `q` (2 to 200 characters), `kind` all, passages or conversations. Passages grouped by document and matching conversations. 429 `rate_limited` past 30 a minute, 503 `not_configured` without an embedder, 502 `search_failed` when the embedding call fails |
| GET /avatars/{user_id} | user, app host | The caller's own saved photo (private cache, ETag, 304 on If-None-Match); any other id, or no photo, is 404; `AVATARS_PER_MINUTE` |
| GET /admin/overview | admin | `days` 7, 14 or 30 (else 422). Shapes below |
| GET /admin/questions/recent | admin | `limit` 1 to 50 (default 5), `offset`. Newest questions; safety and declined turns both show as outcome safety with no person and no question |
| GET /admin/users | admin | `filter` all, active, at_limit or suspended; `q` (name or email, up to 100 characters, wildcards literal); `limit` 1 to 100 (default 25); `offset`. User accounts only |
| GET /admin/users/{id} | admin | Person page; 404 for an unknown id or an admin account |
| PATCH /admin/users/{id}/limit | admin, write | `{limit: 0..10000 or null (back to DAILY_QUESTION_CAP), reason: 1..300}`; returns the user row; audited |
| POST /admin/users/{id}/suspend, /unsuspend | admin, write | `{reason}`; suspend sets is_active false and bumps the session epoch; 409 when already in that state; returns the user row; audited |
| PATCH /admin/users/{id}/external-check | admin, write | `{mode: default, on or off}`; returns `{mode}`; 404 for an admin account or unknown id; audited `user.external_check` `{from, to}` |
| GET, PUT /admin/settings/external-check | admin (PUT write) | `{enabled, updated_at, updated_by: PersonRef or null, limit}`; PUT takes `{enabled}`, audited `settings.external_check` `{from, to}` |
| GET /admin/admins | admin | Owners and portal admins, the caller's is_owner, count and max |
| POST /admin/admins/start | owner, write | `{email}`; 422 not an email, 409 owner, already an admin, a user account's email, or at `ADMINS_MAX`; `{url}` for the step up (section 3.1.1) |
| POST /admin/admins/remove | owner, write | Body `{email, reason}` (reason optional, 0 to 300 characters, default "Removed in netops by an owner."); 204; 409 for an owner, 404 when not an active portal admin, 422 without an email |
| GET /admin/avatars/{user_id} | admin | Any account's saved photo, as GET /avatars |
| GET /admin/library | admin | `filter` all, shared, people or failed; `q` (title, file name, owner name or email, up to 100 characters); `limit` 1 to 100 (default 25); `offset`. Shapes below |
| POST /admin/documents | admin | Shared label upload (PDF, text or Markdown, as POST /documents); returns the document row; audited |
| POST /admin/documents/dailymed | admin, write | `{set_id}`; section 3.2.1. 201 with the library row; 409 already shared; plain message errors; audited |
| POST /admin/documents/dailymed/bulk | admin, write | `{set_ids: 1 to 50 strings}`; 202 `{accepted: [set_id], skipped: [{set_id, reason: "invalid", "duplicate" or "already shared"}]}`. Ids are trimmed and lower cased. Each accepted id is a library row at once (status queued, title "DailyMed set {first 8}"); one background worker imports them one at a time with the single import's code, then ingests; a failure marks that row failed with a plain error and moves on. Its own allowance, 1 per 10 minutes per admin (429), spent only when at least one id is queued. A queued label renamed before the worker reaches it keeps its new title. At startup every queued label is marked failed ("Adding stopped when the server restarted. Reprocess to try again."). Audited once as document.bulk_import `{count, skipped}`, plus document.shared_upload per finished import |
| PATCH /admin/documents/{id} | admin, write | `{title}` trimmed, 1 to 200 characters, no control characters (422 "Enter a title of 1 to 200 characters."); shared labels only (404 for people's documents); returns the library row (the DailyMed source line is unchanged); audited as document.rename `{from, to}` |
| POST /admin/documents/{id}/reprocess | admin, write | Shared labels only (404 for people's documents); 409 while being read unless stale (section 3.2.1); a bulk imported label DailyMed never sent is queued and fetched again by its set id; returns the library row; audited |
| DELETE /admin/documents/{id} | admin | Shared labels only (404 for people's documents); 204; audited |
| GET /admin/index | admin | The search index panel. Shapes below |
| POST /admin/index/rebuild | admin, write | `{reason?}` (up to 300 characters); 202 with the index panel; 409 while one runs; 503 without embeddings; section 3.2.2 |
| GET /admin/questions | admin | `days` 7, 14 or 30 (default 14, else 422), `filter` all, cited, not_in_documents, safety or failed, `q` (name, email or question text, up to 200 characters), `limit` 1 to 100 (default 25), `offset` |
| GET /admin/questions/export.csv | admin | Same `days`, `filter`, `q`; the same rows, at most 10,000, every cell formula guarded |
| GET /admin/questions/{id} | admin | Full question and answer; 404 for safety, declined, replies and unknown ids |
| GET /admin/activity | admin | `filter` all, signins, people, limits, documents or settings, `q` (up to 100 characters), `limit` 1 to 100 (default 25), `offset` |
| GET /admin/activity/export.csv | admin | Same `filter` and `q`; at most 10,000 rows, every cell formula guarded |
| GET /healthz | public | Liveness and database check |

### POST /chat events

Each event's data is one JSON object. Order: `stage` checking (with `conversation_id`), then one of the outcomes below, then `done` (or `error`). `stage` searching comes before a search (a question, or a declined question's suggestions); `stage` reading comes just before the answer's tokens. `step` events come between, only for work that happens.

| Event | Data |
|---|---|
| step | id (1, 2, 3 in this turn), kind (looking, searching, reading, weighing, summarizing, writing), text, passage (reading steps only: the 1 based number of the passage it reads, as in the passages event). Each new step means the one before is done; done or error ends the last. Texts: looking "Looking for {phrase}" (fallback "Understanding your question"; a summary says "Planning a summary of {title}, {N} pages", sent only once its sections are found); searching "Searching your {title} label, N matches" with one document in scope, else "Searching {k} documents, N matches"; reading "Reading {section}, page {p}" plus ", {focus}" for a question; weighing "Weighing {phrase}" (fallback "Weighing what the sections say"); summarizing "Pulling the key points together"; writing "Writing the answer" ("Writing the summary" for a summary) |
| reply | kind (greeting, help, ack), text (fixed server wording, see section 3.3), suggestions: up to 4 `{label, question}` starters built from the titles in scope for greeting and help, [] for ack. Stored as outcome reply; free within the daily allowance |
| clarify | text ("Which label do you mean?"), options: up to 6 `{document_id, title, page_count}`, the planner's best fits first, then by title. Stored as outcome clarify with metrics.options; free within the daily allowance |
| followups | suggestions: up to 2 `{label, document_id, document_title}` from passages the answer did not cite. Sent only for an answered reply, just before done |
| safety | title, body, lines (crisis lines). No suggestions |
| declined | title, body, suggestions |
| refusal | title, body, searched, suggestions. Sent either before any answer call (nothing relevant found) or after the streamed text when the answer cites no passage; the model's sentence then becomes the body and the message is stored as refused |
| passages | passages, searched; then steps, `stage` reading and `token` {text} events. For a summary the passages are the sections read and searched is `{documents: 1, keyword: 0, meaning: 0}` |
| done | conversation_id, message_id, outcome, citations, metrics, text (the final stored answer for outcome answered, after grounding; replaces the streamed text; null otherwise) |
| error | code, message. code `unsafe_output` when the output check refused the answer |

- searched: `{documents, keyword, meaning}`. documents counts the ready documents the person may search for this question, respecting the documents they picked; keyword and meaning are the rows each retrieval leg returned before fusion.
- passage: number, document_id, document_title, section, page_start, page_end, excerpt (600 characters), text (the passage, capped at 4,000 characters like the prompt), chip (the section number such as "2.1", "Boxed warning" for an unnumbered heading starting with WARNING, otherwise the passage number).
- suggestion: `{label, document_id, document_title}`. Up to 2 distinct sections, best first, taken only from the passages this question's retrieval already returned (so only from documents the person can see); the label is the heading without its number in sentence case, capped at 80 characters. No extra model or embedding call. An empty list when none.

### Admin shapes

Reads count against `READS_PER_MINUTE`; writes (marked write) against `ADMIN_WRITES_PER_MINUTE` per admin (429 "Too many changes. Wait a minute and try again."). A user account reaching /api/admin is refused by the Worker (404 on the app host) and, behind it, by `require_admin` (403). Non owners get 403 on owner routes.

A question is an assistant message with outcome answered, refused, flagged or error (replies and clarify cards are conversation and never counted). Outcome keys: answered, not_in_documents (refused), safety (flagged with metrics.moderation safety), declined (other flagged), failed (error). Days are Chicago calendar days. Wherever a person is named (users rows, the person page and the app average it is compared with), a person's question is narrower: answered, refused or error only, so safety and declined turns leave no trace on a named person.

- PersonRef: `{id, name, email, initials, avatar_url}`.
- QuestionRow: `{id, user: PersonRef or null, question (500 characters) or null, outcome, sources, latency_ms or null, cost_usd, created_at}`; user and question are null for safety.
- GET /admin/overview: `{days, start, end (yesterday), environment ("local", "test", "staging" or "production"), greeting: {yesterday_questions, yesterday_busiest (more than any earlier day in the last 365), users_at_limit_today (cap day, midnight UTC), failed_yesterday}, cards: {questions, active_users, cited_share (0 to 1), median_answer_ms, spend_usd, spend_per_question_usd: each {value, previous, spark}, null when undefined; spark is one value per day of the period, oldest first (null share or median on a day without questions; [] for spend_per_question_usd)}, per_day: [{date, questions, previous_date, previous}] (days long), outcomes: {answered, not_in_documents, safety, declined, failed}, heatmap: 7 rows Monday to Sunday by 12 two hour blocks from 00:00, answer_times: {step_ms: 500, bins (12, the last from 5.5 s up), median_ms, p95_ms}, top_documents: [{id, title, citations, pages}] (up to 4 shared labels, by cited answers in the period; private uploads are never named)}`. The period is the N complete days ending yesterday; previous is the N days before. Spend sums cost_usd over every assistant message (replies included); per question divides by questions.
- GET /admin/questions/recent: `{rows: [QuestionRow], total (all questions), limit, offset}`.
- User row: `{id, name, email, initials, avatar_url, status ("active", "at_limit" or "suspended"), today_used, today_limit, questions_7d, joined, last_seen}`. today_used is the cap's own count (counted questions since midnight UTC plus deleted ones), today_limit the limit in force, at_limit means today_used is at least today_limit on an active account, questions_7d that person's questions (answered, refused or error) over the last 7 days, last_seen the later of the last sign in and the last such question (a flagged turn never moves it).
- GET /admin/users: `{counts: {all, active, at_limit, suspended} (after q, before filter), total, limit, offset, signup_mode, rows: [user row]}`, last seen first.
- GET /admin/users/{id}: `{user: user row, limit: {value, custom, default, set_by: PersonRef or null, set_at}, questions_14d: {value, compare, spark}, cited_share: {value, compare (all users, same basis), spark} (spark: 14 daily values, oldest first, null share on a day without questions), week: {questions, cited_share, documents (private uploads), spend_usd} (rolling last 7 days, flagged turns excluded), documents: {added, reading}, spend_14d: {total_usd, per_question_usd}, per_day: [{date, questions}] (14, ending today), outcomes (answered, not_in_documents, failed: safety and declined turns are left out of a named person's page entirely, rows, counts and spend), recent_questions: [QuestionRow] (10), document_list: [{id, title, status, pages, times_cited}] (50), admin_actions: [{id, action, actor: PersonRef or null, reason, details, created_at}] (20)}`. The 14 days include today; compare is the 14 days before.
- GET /admin/admins: `{admins: [{email, name ("" until first sign in), initials, avatar_url, role ("owner" or "admin"), added_by: PersonRef or null (owners: Railway), added_at, last_seen, removable}], is_owner, count, max}`.
- GET /me also carries avatar_url.
- GET /admin/library: `{summary: {shared, people, people_this_period (people's documents added in the last 14 days), passages, storage_bytes, storage_cap_bytes (STORAGE_CAP_GB)}, counts: {all, shared, people, failed} (after q, before filter), total, limit, offset, rows: [library row]}`, newest first. Library row: `{id, title, source ("DailyMed, set {first 8 of the set id}" or "Upload, {size}"), owner: PersonRef or null (null for shared), visibility, pages, passages, cited_14d (answers in the last 14 days citing it, everyone), status (queued, uploaded, processing, ready, failed; queued is a bulk import not yet reached), error, added}`.
- GET /admin/index: `{model (live), target_model (EMBED_MODEL, what a rebuild uses), dimensions, passages, splitting, search, last_rebuilt: {finished_at, seconds, passages, actor: PersonRef or null} or null, last_failed: {finished_at, error (a fixed plain message), actor: PersonRef or null} or null (the newest failed build after the last finished one), running: {started_at, done, total} or null, estimate: {seconds, cost_usd}, cooldown_until (when a rebuild with target_model is allowed again, or null)}`.
- GET /admin/questions: `{days, counts: {all, cited, not_in_documents, safety, failed} (after q, before filter), total, limit, offset, rows: [{id, at, user: PersonRef or null, question (500 characters) or null, outcome (answered, not_in_documents, safety, failed), sources, latency_ms, tokens (in plus out), cost_usd}]}`. Questions are the PR 9 definition (answered, refused, flagged, error) over the last N days. Safety and declined (both flagged) are one rule here: counted under safety only, shown with user, question null and outcome safety, never matched by q (so with q set the safety count is 0), blank person and question in the CSV, 404 on detail. The CSV columns: time_utc, person, email, question, outcome, sources, latency_ms, tokens, cost_usd.
- GET /admin/questions/{id}: `{id, at, user: PersonRef, question, answer, outcome, sources: [{n, document_title, section, page}], timing: {safety_ms, search_ms (retrieval_ms), write_ms (total minus the other two when all three are stored, else null), total_ms (latency_ms)}, model (answer_model, or the older stored model), tokens_in, tokens_out, cost_usd, request_id, documents_searched}`. Answers stored before PR 10 have null safety_ms, write_ms and documents_searched.
- GET /admin/quality?days=7|14|30 (default 14): `{period_days, answers_with_sources: {value, previous, series, prev_series, labels (ISO dates)}, latest (newest done run or null), runs (last 10, any status, newest first), running (or null), can_run: {ok, reason, code}, estimate: {minutes, cost_usd} (from the last done run; 5 and 1.0 before any), gold: {name, count}, spark: {faithful, refusals_correct} (last 7 done runs, oldest first), targets: {faithful, relevant, citations_correct, refusals_correct, answered_in_scope}}`. Answers with sources: answered or not in documents questions (safety and declined excluded) with at least one citation, over all of them, per Chicago day of the period (null on a day with none). Run summary: `{id, status (running, done, error), started_at, finished_at, started_by: PersonRef or null, gold: {name, version, count}, questions_done, questions, faithful, relevant, citations_correct, refusals_correct, answered_in_scope, result (passed, below_target, or null unless done), error, cost_usd, duration_s, answer_model, judge_model}`.
- POST /admin/quality/runs (write): 202 `{run}`. Refusals answer `{error, code, request_id}`: 503 quality_not_configured or quality_judge_prices_unset, 409 quality_running, 429 quality_too_soon.
- GET /admin/activity: `{total, limit, offset, rows: [{id, at, actor: {name, email} or null, action, target: {type, id, label} or null, reason, details, city, browser, os}]}`, newest first. label is the person's name, the document's title (or the stored title once deleted), the email for sign ins and admin changes, or "Search index". Filters: signins (admin.signin, signin.refused), people (user.suspend, user.unsuspend), limits (user.limit), documents (document.* and index.*), settings (admin.add, admin.remove, admin.add_refused, settings.external_check, quality.run). q matches actor and target names and emails, document titles, action, reason, details and city. The CSV columns: time_utc, actor, actor_email, action, target_type, target_id, target, reason, details (JSON), city, browser, os.

### History and search shapes

- GET /conversations: `{items: [{id, title, last_at, questions, outcome ("cited", "refused" or null), first_question, documents (up to 3 visible cited titles; [] means the "All N documents" label)}], next_cursor (null on the last page), total_30_days (own conversations with a message in the retention window, ignoring q and filter)}`.
- GET /conversations/{id}: `{id, title, created_at, messages: [{id, role, content, outcome, created_at, metrics, citations}], passages: [{message_id, chunk_id, ...passage}]}`. Citation numbers restart with each answer, so each passage names the message that cited it; `number` is that citation's number.
- GET /search: `{q, kind, documents (ready documents the person may search), passage_count, passages: [{document_id, document_title, passages: [passage]}], conversations: [history item]}`. Passage numbers run 1 to passage_count across the groups, best first.

### Library shapes

- Document row (GET /documents items, POST /documents, POST /library/{id}): `{id, title, filename, mime_type, size_bytes, page_count, status, error, visibility, mine, created_at, kind ("label" when shared, "upload" when the caller's own), section_count (null until ready), times_cited, progress}`. times_cited counts the caller's own assistant messages, in their own conversations, whose citations name the document (distinct messages, one grouped query). progress is null unless status is uploaded or processing: `{pages_done (0 until the first batch), page_count (null for text and Markdown), seconds_left}`; seconds_left is elapsed time divided by the fraction of pages done times the pages left, null until a batch is done or when there is no page count.
- GET /documents/{id}: the row plus `sections: [{label, page}]`, the headed sections, subsections included, in page order ("2.1 Adult dosage", "Highlights of prescribing information"; the number then the heading in sentence case, headings over 80 characters cut on a word), distinct, up to 200, each with the page it starts on; null until ready. The list deliberately includes subsections (2.1, 2.2 and so on), not only top level sections, as in the approved mockup. Up to 200 sections its length equals section_count.
- GET /library/catalogue: `{rows: [{id, title, page_count}], total}` (total counts the labels matching q).

## 8. Frontend

- Two Vite builds from one codebase: the user app (served on `cradlenest.app`) and the admin console (served on `netops.cradlenest.app`). They share design tokens and components in `src/shared/`, so neither bundle ships the other's pages.
- Design system: approved on 2026-12-12 as fourteen page mockups and a design system page (kept locally, outside the repo). The build ports that CSS and markup as is, with no component library or CSS framework, so there is nothing to theme and nothing to drift: olive palette, Source Serif 4 and Hanken Grotesk, Lucide icons as inline SVG, plain SVG charts. There must be no deviations from the approved design; any change needs Jude's approval first.
- User app pages: sign in, chat (thread, composer, live work panel and source passage), new question, search, library, history.
- Admin console pages: sign in, overview, users, questions, answer quality, library, activity log, person activity.
- Routing and shells: signed in routing is client side, with no router library. `/` shows the home page and any other path shows Page not found inside the shell; a failed session check shows the server error page without the shell. The netops shell and its error page are lazy chunks, so netops.css never loads on the sign in page. The account card (popover on desktop, sheet on phones) shows the session end time and signs out every session. A collapsed rail is remembered in localStorage (`cradle-panes:*`), UI state only.
- State: server state through a small fetch wrapper; the chat stream is read with `fetch` and a stream reader so the session cookie is sent.

## 9. Observability

- Structured JSON logs from the API (structlog) with request id, user id (never email), route, status, latency. The request id and path are bound when a request starts and cleared when it ends; background tasks a request starts (ingest, bulk import, index rebuild, photos) keep its request id (`in_request_context`).
- Body size caps: 64 KB for every JSON body at the Worker and the API, uploads by declared length; chunked bodies refused (Security.md, request size limits).
- The request id starts at the Worker and is returned to the browser, so a user report can be matched to logs.
- Per answer metrics stored with each message: total latency, time to first token, retrieval latency, tokens in and out, cost, passages used, outcome. The admin overview and activity views read these.
- Health: `/healthz` checks the database; Railway restarts the service if it fails.
- Next step beyond scope: OpenTelemetry traces exported to a hosted backend, and an LLM tracing tool for prompt level debugging.

## 10. Configuration

Names only. Values live in Railway and Cloudflare secrets and in a local `.env` that is never committed.

| Variable | Where | Purpose |
|---|---|---|
| DATABASE_URL | API | Postgres connection |
| JWT_SECRET | API | Session signing key |
| PROXY_SHARED_SECRET | API, Worker | Proves a request came through the Worker |
| ANTHROPIC_API_KEY | API | Claude |
| VOYAGE_API_KEY | API | Embeddings |
| OPENAI_API_KEY | API | Moderation and eval judge |
| EVAL_JUDGE_MODEL, EVAL_JUDGE_USD_PER_MILLION_INPUT, EVAL_JUDGE_USD_PER_MILLION_OUTPUT | API | Answer evaluations (4.5): the OpenAI judge model (no default; runs refuse until set) and its prices per million tokens (default 0; runs refuse until both are above 0) |
| EVAL_MAX_COST_USD, EVAL_TARGET_FAITHFUL, EVAL_TARGET_RELEVANT, EVAL_TARGET_CITATIONS_CORRECT, EVAL_TARGET_REFUSALS_CORRECT, EVAL_TARGET_ANSWERED_IN_SCOPE | API | Spending limit of one run (default 3.00) and the targets a run must meet to pass (defaults 0.90, 0.85, 0.90, 0.95, 0.90) |
| R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET | API | File storage, key scoped to one bucket |
| ANSWER_MODEL, REWRITE_MODEL, EMBED_MODEL | API | Model names, changeable without code changes (defaults claude-opus-5-5, claude-sonnet-5-5, voyage-4) |
| EXTERNAL_CHECK_MODEL, EXTERNAL_CHECK_DAILY_LIMIT, EXTERNAL_CHECK_MAX_SEARCHES | API | External check (4.6b): model for the web search call (default claude-opus-5-5), checks per person per UTC day (default 10, 1 to 200), web searches per check (default 3) |
| RETRIEVAL_MIN_SIMILARITY | API | Relevance floor (default 0.50, tuned on the eval set) |
| RETRIEVAL_KEYWORD_MIN_SIMILARITY | API | Similarity a keyword match needs to count (default 0.45, tuned on the eval set) |
| CHAT_PER_MINUTE | API | Questions per minute per user (default 30) |
| CHAT_CONCURRENT | API | Answers streaming at once per user (default 2) |
| UPLOADS_PER_HOUR, DOCUMENTS_PER_USER, CHUNKS_PER_DOCUMENT | API | Upload limits (defaults 10, 50, 2,000) |
| LIBRARY_SHARED_LIMIT | API | Most public labels one person can add to their library (default 50) |
| LIBRARY_ADDS_PER_HOUR | API | Labels one person can add from the catalogue per hour (default 60), separate from uploads |
| DOCUMENTS_LIST_PER_MINUTE | API | GET /documents per person per minute (default 60; the library polls every 2 s while a document is read) |
| READS_PER_MINUTE | API | One shared allowance per person per minute for GET /conversations (with or without q), GET /conversations/{id}, GET /documents/{id} and GET /library/catalogue (default 120) |
| SEARCH_PER_MINUTE | API | Searches per minute per user (default 30) |
| CONVERSATION_RETENTION_DAYS | API | Conversations quiet for longer than this are deleted by the daily job (default 30) |
| AUDIT_RETENTION_DAYS | API | Audit log entries older than this are deleted by the same daily job (default 365, at least 30) |
| STORAGE_CAP_GB | API | The storage allowance shown on the netops library card (default 50) |
| EMBED_USD_PER_MILLION_TOKENS | API | Embedding price used for the rebuild index cost estimate (default 0.06) |
| API_ORIGIN | Worker | Railway URL for the proxy |
| APP_HOST, ADMIN_HOST | Worker, API | The two public hostnames; used for routing, cookie issuing and Google redirect addresses |
| GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET | API | Google OpenID Connect client |
| ADMIN_EMAILS | API | Owners: dedicated admin Google accounts; changed in Railway, never in the console. Owners add and remove portal admins in netops |
| ADMINS_MAX | API | Most netops admins, owners plus portal admins (default 10) |
| ADMIN_WRITES_PER_MINUTE | API | Netops writes per admin per minute (default 30) |
| AVATARS_PER_MINUTE | API | Profile photo requests per person per minute (default 300) |
| SIGNUP_MODE | API | `open` (any Google account) or `invite` (invited emails only) |
| DAILY_QUESTION_CAP | API | Default questions per user per day |
| FREE_TURNS_PER_DAY | API | Greetings, help, thanks and clarify cards per user per UTC day that do not count toward the cap (default 30) |

### Hosts and environments

| Environment | User app | Admin console | Deployed from |
|---|---|---|---|
| Production | `cradlenest.app` | `netops.cradlenest.app` | `main` |
| Staging | `staging.cradlenest.app` | `netops-staging.cradlenest.app` | `staging` |
| Local | `localhost:8787` | `netops.localhost:8787` | working copy |

- All hosts are one level below `cradlenest.app`, so Cloudflare's standard certificate covers them with no extra cost.
- Staging hosts send `X-Robots-Tag: noindex`.
- Session cookies are host only, so a cookie set on `cradlenest.app` is not sent to `netops.cradlenest.app` or to staging, and the reverse.
- `www.cradlenest.app` redirects to `cradlenest.app`.

Google sign in redirect addresses (registered on the Google OAuth client):
- `https://cradlenest.app/api/auth/google/callback`
- `https://netops.cradlenest.app/api/auth/google/callback`
- `https://staging.cradlenest.app/api/auth/google/callback`
- `https://netops-staging.cradlenest.app/api/auth/google/callback`
- `http://localhost:8787/api/auth/google/callback`
- `http://netops.localhost:8787/api/auth/google/callback`

## 11. Repository layout

```
cradle/
  api/
    cradle/            auth, documents, ingest, embeddings, retrieval,
                       guardrails, answer, chat, admin, core (config, db, logging)
    alembic/           migrations
    tests/
    Dockerfile
    pyproject.toml
  web/
    src/user/          user app
    src/admin/         admin console
    src/shared/        design tokens, components, api client
    worker/            Cloudflare Worker
    wrangler.jsonc
  eval/                dataset, precomputed embeddings, eval commands
  scripts/             banned character scan, helpers
  .github/workflows/   ci, deploy
  docker-compose.yml
```

## 12. Productionizing and scaling

What exists for the submission: Cloudflare (Worker, R2) and Railway (API container, Postgres), with staging and production environments and CI gated deploys.

What production would add, in order:
1. Ingestion queue. Move parsing and embedding from in-process background tasks to a queue (Cloudflare Queues, SQS or Pub/Sub) with a separate worker service, so large uploads never compete with chat traffic and failures retry.
2. Shared rate limit and session store. Move the in-memory login throttle and chat limits to Redis so they hold across replicas.
3. Database. Managed Postgres with pgvector, read replica for retrieval, point in time recovery, and connection pooling.
4. Secrets and rotation. A secrets manager with scheduled rotation of the JWT secret (two active keys during rotation) and provider keys.
5. Tracing and alerting. OpenTelemetry traces, dashboards for latency, refusal rate, safety flags and cost, alerts on error rate and spend.
6. SSO and tenancy. Microsoft Entra ID (common in pharma) and SAML for client organisations, and an organisation id on every table for multi tenancy.

The same design on a hyperscaler:

| Concern | Cloudflare and Railway (now) | AWS | GCP | Azure |
|---|---|---|---|---|
| Edge and static app | Workers, static assets | CloudFront, S3, WAF | Cloud CDN, Cloud Storage, Cloud Armor | Front Door, Blob Storage |
| API container | Railway | ECS Fargate or App Runner | Cloud Run | Container Apps |
| Postgres and vectors | Railway Postgres, pgvector | RDS or Aurora Postgres, pgvector | Cloud SQL or AlloyDB, pgvector | Azure Database for PostgreSQL, pgvector |
| Files | R2 | S3 | Cloud Storage | Blob Storage |
| Queue | Queues | SQS | Pub/Sub | Service Bus |
| Secrets | Worker secrets, Railway variables | Secrets Manager | Secret Manager | Key Vault |
| Models | Provider APIs | Bedrock (Claude) plus provider APIs | Vertex AI (Claude) plus provider APIs | Provider APIs |

Running Claude through Bedrock or Vertex keeps model traffic inside the client's cloud account, which life sciences clients often require.

## 13. Known limits

- No OCR: scanned PDFs are rejected.
- Tables inside labels are extracted as text, so complex dosing tables can lose their layout.
- In-memory rate limits assume one API replica.
- Netops figures come from stored messages, and conversations are deleted after 30 days, so the previous period of the 30 day overview (and the person page's comparison, partly) undercounts.
- Moderation failing open is an accepted risk for availability (see Security.md).
- English only.

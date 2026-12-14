# Cradle

Cradle lets you ask plain questions about FDA drug labels and other life sciences documents, and get a short answer that cites the exact section and page it came from, with the source passage one click away. When the documents do not cover a question, it says so instead of guessing.

It is live at [cradlenest.app](https://cradlenest.app), with a separate admin console for the people who run it.

![A cited answer about the Eliquis dose, with the panel that shows how Cradle answered](docs/screenshots/03-how-cradle-answered.jpg)

## Why this problem

I picked Option 1 of the brief, Chat With Your Docs, and pointed it at drug labels on purpose. Think of a medical information specialist, a pharmacist or a regulatory reviewer: they spend their day digging through 70 page labels to answer questions like "when should this dose be reduced?", and a fluent but wrong answer costs them more than no answer at all. Labels are also public, consistently structured and genuinely hard to read, which made them a fair test of a RAG system rather than an easy one.

That picture shaped every decision I made. I would rather Cradle refuse than improvise, and I would rather the user check a claim in two seconds than take it on trust. So the product is built around showing its work: where every sentence came from, what it searched, and what each answer cost.

## Quick setup

Cradle is hosted, so you do not need to install anything to try it. That was a deliberate choice: a reviewer, like a client, should be able to judge the product in two minutes, not after an afternoon of wiring up API keys.

1. Open [cradlenest.app](https://cradlenest.app) and sign in with your Google account. Cradle never sees or stores a password.
2. Open Library and add a few labels from the shared FDA catalogue, for example Eliquis or Zoloft. They are ready to ask about straight away. You can also upload your own PDF, text or Markdown file.
3. Ask a question in plain language, such as "What is the recommended dose of Eliquis for atrial fibrillation?" Click any citation to see the passage on its page, and open the side panel to see how Cradle worked it out.

There is also an admin console on its own host, where the team running Cradle manages users and the shared library and watches quality, safety and spend. Only admins I have added can sign in to it, so if you would like to look around, tell me which Google account to add.

### How the hosted version is deployed

I treated the hosted version the way I would treat a client's system, even for a take-home. Everything deploys from this repository, and nothing reaches users without passing through staging first. Every pull request runs the full test and security checks in GitHub Actions. Merging into the staging branch deploys the Cloudflare Worker to the staging hosts, and Railway rebuilds the API container from the same branch. Production follows exactly the same path from the main branch, and I only promote a change once I have checked it on staging myself. The secrets live in Cloudflare and Railway, never in the repository, so the code can be shared without anything to rotate.

### Running it yourself

If you want your own copy, it runs on one machine with Docker and Node 22.19 or later. I did not build a fake offline mode, because a RAG system that only works on stub models proves very little, so you also need five outside services: a Google OAuth client for sign in, API keys for Voyage (embeddings), Anthropic (answers) and OpenAI (moderation and the evaluation judge), and a Cloudflare R2 bucket with an S3 API token for the original files. Without the model keys the API still starts, but uploads are marked as failed and questions cannot be answered. Without the bucket, uploads and label imports are refused with a clear message.

When you create the Google OAuth client, add these two redirect addresses, one for the user app and one for the admin console. Google only makes an exception for plain http on localhost, so it may refuse the admin console address; if it does, the user app still works locally and the admin console is easiest to try on the hosted version. Chrome resolves any name ending in .localhost on its own, but some other browsers do not.

```text
http://localhost:8787/api/auth/google/callback
http://netops.localhost:8787/api/auth/google/callback
```

First copy the example settings and fill them in. POSTGRES_PASSWORD, JWT_SECRET and PROXY_SHARED_SECRET can be any long random strings, ADMIN_EMAILS is the Google address you want to manage the admin console with, and the model keys and bucket settings are commented out until you uncomment them and add your own.

```bash
cp .env.example .env
```

```bash
openssl rand -hex 32
```

Then start Postgres and the API. The API runs its database migrations before it starts listening on port 8000.

```bash
docker compose up --build
```

The web app runs inside the same Cloudflare Worker code that serves production, through Wrangler. I wanted local to behave like live, including the security headers and the host rules, so that "it worked on my machine" actually means something. It needs the same proxy secret you put in .env.

```bash
cd web && cp .dev.vars.example .dev.vars && npm ci && npm run build && npm run worker:dev
```

The user app is now at http://localhost:8787 and the admin console at http://netops.localhost:8787. To get documents in, either upload a PDF, text or Markdown file in the user app, or open Library in the admin console and import labels from DailyMed by their set id. Each user then adds the shared labels they want from the catalogue in their own library.

The tests are the opposite: they need nothing outside the machine, because the model and Google calls are replaced with local fakes, so they are fast, free and repeatable. The one thing I refused to fake is the database. Retrieval and data isolation live in SQL, and a mocked database would test my assumptions rather than my queries, so the API tests run against a real Postgres with pgvector. Create an empty test database in the Compose database first.

```bash
docker compose exec db createdb -U cradle cradle_test
```

```bash
cd api && uv sync && TEST_DATABASE_URL=postgresql://cradle:YOUR_POSTGRES_PASSWORD@localhost:5432/cradle_test uv run pytest -q
```

```bash
cd web && npm test && npm run typecheck && npm run lint
```

## Architecture overview

I kept the shape of the system deliberately small, because every extra service is something to secure, monitor, pay for and explain to a client's IT team. Cradle has three parts. A Cloudflare Worker sits at the edge and serves the two web apps. A FastAPI service in a Docker container does everything else. One Postgres database holds the data, the vectors and the keyword index together.

```mermaid
flowchart LR
  U[User app<br/>cradlenest.app] --> W
  A[Admin console<br/>netops host] --> W
  W[Cloudflare Worker<br/>static apps, /api proxy,<br/>rate limits, security headers] -->|/api with a shared secret| API
  API[FastAPI in Docker<br/>sign in, ingest, retrieval,<br/>answers, admin] --> PG[(Postgres 17<br/>pgvector and full text)]
  API --> R2[(Cloudflare R2<br/>original files)]
  API --> VOY[Voyage<br/>embeddings]
  API --> CL[Claude<br/>answers]
  API --> OAI[OpenAI<br/>moderation, eval judge]
  API --> G[Google sign in]
```

The user app and the admin console are separate builds on separate hosts. In health data the worst failure is not a slow page, it is one person seeing another person's documents or reaching an admin screen, so I made those paths structurally hard rather than relying on one check. The Worker serves each app and forwards its API calls on the same origin, so sign in cookies stay first party and there is no cross origin surface to get wrong. The admin API does not exist on the user host at all: the Worker answers 404 there, and the API checks the admin role again on every admin route. The API also only accepts requests that carry the Worker's shared secret, so nobody can skip the edge by calling the container directly.

When a document comes in, the API keeps the original file in R2, reads the text page by page, and cuts it into passages along the label's own numbered sections rather than into fixed size windows. Drug labels are already organised the way a clinician thinks, and cutting along that structure keeps a dose together with its conditions and lets every passage know it is, say, "2.1 Recommended Dose, page 6". That is what makes a real citation possible. Each passage gets an embedding and a full text index entry in the same Postgres row.

When a question comes in, a safety check and a second, faster model that plans the turn run side by side, so safety adds almost no waiting time. The check catches self harm or harmful intent, and the planner turns a follow up like "what about children?" into a standalone search. Then the search runs two ways at once, by meaning through pgvector and by exact words through Postgres full text, and merges the two rankings. I wanted both because embeddings are good at paraphrase but blur exactly the things a label question hinges on: drug names, doses and section numbers.

If nothing relevant comes back, Cradle refuses without ever calling the answer model. That one rule does two jobs: it stops the model from improvising an answer it has no source for, and it means an off topic question costs close to nothing. Otherwise Claude writes the answer from at most six passages, streaming it to the browser along with each step of the work, so the user sees progress instead of a spinner. After the stream, every citation is checked against the passages that were actually supplied, and any claim without a valid citation is removed before the answer is stored. I do not ask the model to be honest about its sources; I check.

This is the path one question takes, simplified. The full version, with greetings, clarifying questions and document summaries, is in Architecture.md.

```mermaid
sequenceDiagram
  participant B as Browser
  participant API as API
  participant M as OpenAI moderation
  participant P as Claude Sonnet (planner)
  participant V as Voyage
  participant DB as Postgres
  participant C as Claude Opus (answer)

  B->>API: question
  par at the same time
    API->>M: is this safe?
  and
    API->>P: plan the turn, write a standalone search
  end
  alt self harm intent
    API-->>B: safety reply with crisis lines (no answer model)
  else safe question
    API->>V: embed the search
    API->>DB: vector top 20 and keyword top 20, merge, keep 6
    alt nothing relevant
      API-->>B: "Not in your documents" (no answer model)
    else passages found
      API-->>B: steps: searching, reading each passage
      API->>C: rules, passages, last 2 turns, question
      C-->>API: answer, streamed
      API-->>B: answer, streamed as it is written
      API->>API: check every citation, drop uncited claims
      API->>DB: store answer, citations, time, tokens, cost
      API-->>B: done, with citations and metrics
    end
  end
```

The full design, with every flow, the data model, the API and the configuration, is in [Architecture.md](Architecture.md).

## What it would take to productionize and scale

Cradle already runs the way I would want a first production version to run. There is a staging and a production environment, every change goes through CI and staging before it reaches users, secrets live in the platforms rather than the code, and the API is a stateless container that can run as several copies behind the Worker. What it is not yet is a system built for many teams and heavy traffic. Here is what I would add, in the order I would add it, and why.

1. A queue for ingestion. Today a new document is parsed and embedded in a background task inside the API. That is fine for a few uploads, but a 300 page upload should never slow down someone asking a question. I would move ingestion to a queue (Cloudflare Queues, SQS or Pub/Sub) with its own worker service, so uploads scale separately from chat and failed jobs retry on their own.
2. A shared store for rate limits. The throttles and daily caps live in the API's memory, which is only correct with one copy running. Moving them to Redis is the step that makes horizontal scaling safe.
3. A managed database setup. Managed Postgres with pgvector, point in time recovery, connection pooling, and a read replica for retrieval once search traffic outgrows one machine. pgvector comfortably handles millions of passages with an HNSW index, so I would not change the vector store to scale; I would scale the database.
4. Secrets rotation. A secrets manager with scheduled rotation, including two signing keys during a JWT rotation so nobody gets signed out mid shift.
5. Tracing and alerting. OpenTelemetry traces and alerts on error rate, refusal rate, safety flags and spend. Today I can see all of this in the admin console after the fact; in production someone should be paged before a client notices.
6. Enterprise sign in and tenancy. Microsoft Entra ID or SAML, which most pharma companies use, and an organisation id on every table so several client teams can share one deployment without ever seeing each other's documents.

None of this needs a redesign, which was the point of keeping the architecture plain: every part maps directly onto a hyperscaler.

| Concern | Today (Cloudflare and Railway) | AWS | GCP | Azure |
|---|---|---|---|---|
| Edge and web apps | Workers, static assets | CloudFront, S3, WAF | Cloud CDN, Cloud Storage, Cloud Armor | Front Door, Blob Storage |
| API container | Railway | ECS Fargate or App Runner | Cloud Run | Container Apps |
| Postgres and vectors | Postgres 17 with pgvector | RDS or Aurora Postgres with pgvector | Cloud SQL or AlloyDB with pgvector | Azure Database for PostgreSQL with pgvector |
| Original files | R2 | S3 | Cloud Storage | Blob Storage |
| Ingestion queue | Queues | SQS | Pub/Sub | Service Bus |
| Secrets | Worker secrets, Railway variables | Secrets Manager | Secret Manager | Key Vault |
| Models | Provider APIs | Bedrock for Claude | Vertex AI for Claude | Provider APIs |

The model row matters more to a life sciences client than it looks. Running Claude through Bedrock or Vertex keeps every question and every passage inside the client's own cloud account, and for many of them that is the difference between a pilot and a procurement blocker.

## RAG and LLM approach

The overview above walks through what happens to a document and a question. This section is about the choices underneath: what I considered, what I picked, and the numbers that convinced me. My rule was simple: pick the option I can explain, measure and defend to a client's reviewer, not the most impressive one.

| Role | Options I considered | What I chose |
|---|---|---|
| Answer model | Claude, GPT, Gemini, an open weight model | Claude Opus 5.5 for answers, Claude Sonnet 5.5 to plan each turn |
| Embeddings | Voyage, OpenAI text-embedding-3-small, a local bge model | Voyage, 1024 dimensions |
| Vector store | pgvector, Cloudflare Vectorize, Pinecone, Chroma | pgvector in the main Postgres |
| Keyword search | Postgres full text, Elasticsearch, an in memory BM25 library | Postgres full text |
| Orchestration | LangChain, LangGraph, LlamaIndex, my own code | A thin pipeline of plain functions |
| Moderation | OpenAI moderation, a Claude classifier prompt, keyword lists | OpenAI moderation |
| Evaluation judge | Claude, OpenAI | An OpenAI model |

Chunking. Passages follow the label's numbered sections, for the reasons in the overview: a dose stays with its conditions, and every passage can be cited by section and page. Fixed size windows were the obvious alternative, and they love to cut right between a dose and the sentence that limits it. I only split a section when it runs past about 800 tokens, at a paragraph break with a small overlap, and documents without numbered sections fall back to paragraph chunks of the same size.

Embeddings. I chose Voyage because it retrieves well on technical text and has separate modes for documents and questions, which helps match a ten word question to a long passage. I kept an OpenAI adapter so I could compare the two on real numbers rather than reputation, and I ruled out a local model to keep the container small. Switching models is a rebuild in the admin console, not a migration.

Vector store and retrieval. Keeping vectors in the same Postgres as everything else is what makes the two way search cheap: the top 20 by meaning and the top 20 by exact words come from one SQL query, merged with reciprocal rank fusion, which rewards a passage that ranks well in both lists without having to compare their very different scores. Being one database also means the rule "you can only search your own documents" sits inside that same query, not in a filter on a second system that could drift.

The relevance floor. This is the number behind the refuse-before-the-model rule: if no passage reaches a cosine similarity of 0.50, and no keyword match counts, Cradle refuses. I did not guess it. On the evaluation set, real questions never scored below 0.565 and unrelated questions never scored above 0.447, so 0.50 sits in the gap. Retrieval on that set has a hit rate of 1.00 in the top five.

The models. Claude Opus writes the answers because the job is mostly discipline: stay inside the passages, cite every claim, and say "not in your documents" when that is the truth, and that is where it was strongest. An answer costs a few cents; the whole 32 question evaluation, judge included, came to 88 cents. A faster Claude Sonnet runs first to plan the turn: it rewrites a follow up like "what about children?" into a full search, recognises a greeting that needs no search at all, and asks which label you mean when it cannot tell.

Orchestration. I wrote the pipeline as plain functions instead of using LangChain or LangGraph. The flow is short and linear, and plain code is easier to read, test and step through in a debugger. A framework would have added a layer between me and the behaviour I most needed to control.

Prompt and context management. The system prompt is fixed and versioned in code, so every change to it is reviewed like any other change. Passages go in the user turn, each wrapped with its number, document, section and page, and clearly marked as untrusted reference text, because a document can contain text that looks like an instruction. The context is kept small on purpose: about six passages, the last two turns of the conversation, and the question, under about 8,000 input tokens. That keeps answers fast and cheap, and gives the model less room to wander.

Guardrails. There are three layers, and none of them relies on the model behaving. Before the answer: OpenAI moderation, with a fixed, calm self harm reply that never reaches the answer model. During: the prompt rules and the untrusted passage wrapping above. After: the citation check from the overview, which also strips links and addresses that are not in the passages, and turns the answer into a refusal if nothing cited is left.

Quality. I measure quality two ways. A retrieval check with fixed questions and stored vectors runs in CI on every pull request, so a change that hurts search fails the build. And a 32 question gold set runs end to end through the real pipeline from the admin console, with an OpenAI model as an independent judge so Claude is never marking its own homework. The production run on December 13 passed every target: faithful to its sources 0.99, relevant 0.99, citations correct 100 percent, refusals correct 100 percent, in scope questions answered 100 percent, for 88 cents.

Observability. Every request carries an id from the Worker into structured JSON logs, so a user's report can be matched to the exact log lines. Every answer is stored with its latency, time to first token, tokens, cost, passages used and how it ended, and the admin console turns that into the numbers a team would be asked about: usage, refusal rate, safety responses, failures and spend.

## Key technical decisions and the trade-offs behind them

Standards, in the next section, are about how I kept the code safe and maintainable. Decisions are different: each one below gave something up on purpose. Many of them already came up above, so here they are side by side, in plain terms: what I chose, what it cost, and what it gains for the people using Cradle and the business paying for it.

| I chose | What I gave up | What it gains, and for whom |
|---|---|---|
| Refusing when the search finds nothing relevant, before the model is called | The occasional borderline answer a model might have got right anyway | Users never get an answer with no source behind it, so they can trust what Cradle does say. The business pays almost nothing for off topic questions, because no model is called. |
| Showing the work: citations, the side panel, the highlighted passage | A lot of extra design and engineering time compared with a plain chat bubble | Users can check any claim in seconds instead of searching a 70 page label. For a client, that is what turns a demo into something a regulated team is allowed to rely on, and it sets Cradle apart from a generic chatbot. |
| The stronger, more expensive model for answers | A lower cost per answer | Users get answers that stay inside the sources and cite every claim, which is the whole product. The cost stays at a few cents per answer because the context is small, planning uses a cheaper model, and greetings, refusals and safety replies use no model at all. |
| One Postgres for data, vectors and keywords | The scaling features of a dedicated vector database such as Pinecone | The team runs, secures, backs up and pays for one system instead of two. Users are protected by design, because the "only your own documents" rule is part of the search query itself and cannot drift out of sync. |
| My own small pipeline instead of LangChain or LangGraph | Ready made integrations | Any engineer can read, test and debug every step, and there is no framework upgrade that can quietly change behaviour. Faster fixes and fewer surprises mean lower maintenance cost. |
| Letting questions through when moderation is down | A guarantee that every question is screened | Users keep a working product when one outside service fails, so an outage at a vendor is not an outage for the client. The answer prompt still refuses personal medical advice in the meantime. |
| Refusing scanned PDFs instead of adding OCR | A whole class of documents | Every document Cradle accepts is read accurately, so citations point to the right text. Users get a clear message instead of answers built on misread pages. |
| Google as the only way to sign in | People without a Google account | Users get two factor sign in and account recovery they already know. The business stores no passwords, so there are none to leak, reset or protect. |
| Separate hosts for the user app and the admin console | Two builds and more deployment work | Users' data is safer: the admin API does not exist on the user host, so one mistaken permission check cannot expose admin screens. Admins get a console they can lock down separately. |
| Deleting conversations after 30 days | Long term history and some admin trend data | Users' questions about medicines do not sit on a server forever. The client carries less privacy risk and has less to report if anything goes wrong. |
| A judge model from a different company | A second AI vendor and a second bill | The team gets honest quality numbers, because no model grades its own answers. Those numbers can be shown to a client with confidence. |
| Cloudflare and Railway for the build, not AWS | The services an enterprise deployment would eventually use | Real staging and production shipped inside the time limit, so there is a working product to judge. Because every part is a standard container, Postgres or object store, moving to a client's cloud is a mapping exercise, not a rewrite. |

## Engineering standards I followed, and some I skipped

I held myself to the standards I would expect on a client project, and where I skipped one I want that to be a decision, not an accident.

What I followed. The API has 977 tests and the web app 289. The API tests run against a real Postgres with pgvector, never a mock, because the riskiest parts of a RAG system, search and data isolation, live in SQL. Every fix that came out of a review shipped with a test that fails when the fix is removed, so the tests prove something rather than just pass. Every pull request runs the same gates in CI: lint and formatting, strict type checks on the Python, the tests, the Docker build, a check that the database models match the migrations, the retrieval quality check, a secret scan, dependency audits, and a scan for characters my writing rules ban in user facing text. A single failure blocks the merge.

Releases always go to staging first, and nothing reaches production without my approval. Security was designed in, not added at the end: a written threat model, the OWASP API Top 10 checked item by item, every query scoped to its owner, strict security headers and a content security policy, rate limits on sign in and chat, and no secrets in the repository. Security specialist agents attacked staging at the end of each phase, and every finding was fixed with a test. The API is a stateless container, logs are structured JSON with request ids, and the design, security model and build history are written down in Architecture.md, Security.md and Implementation.md so someone else could pick this up.

What I skipped, and why. There is no distributed tracing yet; with one API container, request ids in structured logs answer every question tracing would, and I listed OpenTelemetry for when there are several services. There are no end to end browser tests; the web app has component and flow tests, and I checked every screen by hand against the approved designs, but a Playwright suite is the first thing I would add before a team works on it in parallel. There is no load testing, because I had no realistic traffic profile to test against and guessing one would have produced false confidence. There is no automated DAST scan in CI; the agent led attack tests covered that ground for this build. Base images are not pinned by digest and there is no Dependabot, and the database uses one role for both migrations and the app. All of these are on the hardening list in Security.md, in priority order.

## How I used AI tools

I used AI the way I would run a small team: I made the decisions, and the agents did the building, reviewing and attacking, inside rules I wrote down. Claude Code was the builder. Two separate Claude reviewers checked every pull request, one for correctness and leanness and one for security and design, and they started with fresh context, seeing the diff and the docs but not the builder's reasoning, so they were not anchored on its conclusions. A set of security agents attacked staging at the end of each phase. I owned the problem framing, the product and design decisions, every approval to merge and release, and every secret and account.

How I kept the code the way I want it. Nothing was built before it was written into the plan in Implementation.md, and the design was decided first: I approved every screen as a mockup before any code, and the security reviewer was told to fail any visual difference I had not approved. My rules live in files the agents read at the start of every session, not in chat memory, so the hundredth session works from the same standards as the first. And the most important standards are checked by machines rather than by anyone remembering them: CI, the retrieval check, the evaluations, the secret and dependency scans.

How I made it repeatable and maintainable. Every pull request, review finding, fix and decision is logged in Crew.md, so the process can be audited and repeated. Every review finding is fixed with a test that fails without the fix, which stops the same bug from coming back when an agent rewrites that code later. And because the docs are kept current with the code, a new session, or a new engineer, can start from the docs rather than from me.

My do's and don'ts.

Do decide the design and scope yourself, in writing, before an agent writes code. Do keep the rules in files, not in a chat. Do review with fresh eyes that see the change but not the reasoning behind it. Do make quality something a machine checks. And do read the code that matters most yourself: sign in, data access and the prompts.

Don't paste secrets into an AI chat, or let an agent create or hold keys; mine were entered by me, directly into the platforms. Don't accept a large generated change without tests that would fail if it were wrong. Don't let an agent widen the scope just because it can. And don't let the model write the reasoning a reviewer wants to hear from a person. I drafted parts of this README with Claude from my notes and the project docs, then edited it until it says what I actually think.

## What I would do differently with more time

I would fix what I already know is weak before adding anything new. That means better table handling and OCR in parsing, since dosing tables are where labels carry some of their most important detail. It means the first steps from the production list above: the ingestion queue, Redis for rate limits, and tracing with alerts. It means a fail closed path for self harm keywords so safety never depends on one outside service, and a Playwright suite over the main flows. And it means the small things I found along the way, like long titles overflowing the top bar on a phone.

Then I would grow the evaluation set. Thirty two questions is enough to catch regressions, but not enough to tune against with confidence. I would build a few hundred real questions with pharmacists or medical information specialists, and only then try improvements like a reranking step or different chunk sizes, so each change is judged on numbers rather than on how an answer feels.

Finally I would put it in front of real users. Everything here was designed around one picture of a medical information specialist checking a label, and the fastest way to learn what actually matters is to watch a few of them use it for a week.

## Edge cases I know about

I would rather a team hear about the gaps from me than find them in a demo, so here are the ones I know about.

Some limits are trade-offs I made on purpose, such as refusing scanned PDFs and letting questions through when moderation is down; those are in the decisions table above with my reasons. The rest are plain gaps. Tables inside labels come out as running text, so a complex dosing table can lose its layout even though the numbers are still there; for some labels that matters, and it is the first thing I would improve in parsing. Cradle works in English only.

The throttles live in the API's memory, which is correct for one container but would need a shared store such as Redis before running several. Conversations are deleted after 30 days to keep as little personal data as possible, and the admin figures come from stored conversations, so the "previous period" comparison on the 30 day view undercounts.

And one I found while taking these screenshots: on a phone, a very long question title in the top bar can wrap past the bar instead of being cut short.

The main accepted risks, with the reasoning behind each, are in [Security.md](Security.md).

## Screenshots

The start screen. Cradle tells you up front how many documents it will answer from and how many questions you have left today. I wanted the limits to be visible, not discovered by hitting them.

![The new question screen](docs/screenshots/01-new-question.jpg)

An answer about the Eliquis dose. Each claim carries the section it came from, and the sources sit underneath with their page numbers. Further down, every answer also shows its time, tokens and cost, because in a real deployment someone pays for these calls, and cost per answer is a number a client will ask about.

![A cited answer with its sources](docs/screenshots/02-cited-answer.jpg)

The side panel shows how Cradle got there: the safety check, what it looked for, which label it searched, each passage it read, and what it all cost. Trust comes from seeing the work, not from a confident tone.

![The How Cradle answered panel](docs/screenshots/03-how-cradle-answered.jpg)

Opening a source shows the passage on its page, with the sentences the answer relied on highlighted, so checking a claim takes seconds rather than a search through 72 pages.

![The cited passage on its page](docs/screenshots/04-cited-passage.jpg)

When the documents do not answer the question, Cradle says so plainly. The Zoloft label has no prices, so there is no answer to give. This is the behaviour I care about most: a refusal is a correct answer.

![A refusal for a question the label does not cover](docs/screenshots/05-refusal.jpg)

A question that signals a risk of self harm gets a calm reply with crisis lines, and the answer model is never called. Drug labels contain overdose information, so this path had to exist from day one, not as an afterthought.

![The safety reply](docs/screenshots/06-safety.jpg)

The library shows each document, its size and sections, whether it is ready to answer from, and how often it has been cited, which tells a team which labels people actually rely on.

![The library](docs/screenshots/07-library.jpg)

On a phone the same app gets a bottom tab bar, because the pharmacist at the counter is more likely to have a phone in hand than a laptop.

![The phone layout](docs/screenshots/08-phone.jpg)

The admin console gives the team running Cradle the numbers they would be asked about in a review: usage, how questions ended, answer speed and model spend. This one is the staging environment, in dark mode.

![The admin overview](docs/screenshots/09-netops-overview.jpg)

Answer quality runs a 32 question gold set through the real pipeline and has a model from a different family judge the answers, so Claude is never marking its own homework. A run must meet every target to pass. This is the staging run; production passed the same set too, for about 88 cents.

![Answer quality with a passing evaluation run](docs/screenshots/10-netops-quality.jpg)

<!-- Video link goes here if one is recorded. -->

## Documentation

| Document | What it covers |
|---|---|
| [Architecture.md](Architecture.md) | System design, every flow, the RAG pipeline, model choices, data model, API, configuration, the production path |
| [Security.md](Security.md) | What I protect and how, how I tested it, accepted risks, incident response and what I would harden next |
| [Implementation.md](Implementation.md) | The phased build plan and its history |
| [Crew.md](Crew.md) | How AI tools were used: roles, gates and the review log |

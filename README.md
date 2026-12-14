# Cradle

Cradle lets you ask plain questions about FDA drug labels and other life sciences documents, and get a short answer that cites the exact section and page it came from, with the source passage one click away. When the documents do not cover a question, it says so instead of guessing.

I picked Option 1 of the brief, Chat With Your Docs, and pointed it at drug labels on purpose. Think of a medical information specialist, a pharmacist or a regulatory reviewer: they spend their day digging through 70 page labels to answer questions like "when should this dose be reduced?", and a fluent but wrong answer costs them more than no answer at all. That shaped every decision I made. I would rather Cradle refuse than improvise, and I would rather the user check a claim in two seconds than take it on trust. So the product is built around showing its work: where every sentence came from, what it searched, and what each answer cost.

It is live at [cradlenest.app](https://cradlenest.app), with a separate admin console for the people who run it.

![A cited answer about the Eliquis dose, with the panel that shows how Cradle answered](docs/screenshots/03-how-cradle-answered.jpg)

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

<!-- Author writes this section, in their own words.
Brief asks: What would be required to productionize your solution, make it scalable and deploy it on a hyper-scaler such as AWS / GCP / Azure / Cloudflare?
Facts to draw on: Architecture.md section 12 (what exists now, the six production steps in order, the Cloudflare and Railway to AWS, GCP and Azure mapping table, Claude through Bedrock or Vertex), section 9 (observability today and next), Security.md section 10 (future hardening). -->

## RAG and LLM approach

<!-- Author writes this section, in their own words.
Brief asks: Choices considered and final choice for LLM / embedding model / vector database / orchestration framework, prompt and context management, guardrails, quality, observability.
Brief also looks for your thinking on: chunking, embedding model and LLM selection, retrieval approach, prompt engineering, context management, guardrails, quality controls, observability.
Facts to draw on: Architecture.md section 6 (the considered and chosen table for each role), section 5 (parsing, section aligned chunking, Voyage query and document modes, hybrid retrieval with reciprocal rank fusion, the 0.50 relevance floor tuned on the eval set, the context budget, citation checks and grounding, safety), section 3.6 and Security.md section 13 (the 32 question gold set and the independent judge), section 9 (logs and per answer metrics).
Results to quote: staging and production evaluations both passed on December 13 (production: faithful 0.99, relevant 0.99, citations correct 100%, refusals correct 100%, answered in scope 100%, $0.88, 2 min 32 s). -->

## Key technical decisions and why

<!-- Author writes this section, in their own words.
Brief asks: Key technical decisions you made and why.
Brief also looks for: creativity in UI and UX design and product innovation (a good place for the design thinking: showing the work, the side panel, refusals as answers, the phone layout).
Candidates from the build: one Postgres for vectors and keywords instead of a vector service; own thin pipeline instead of LangChain or LangGraph; refusing before the model call when retrieval finds nothing relevant; Google as the only sign in; two hosts with the admin API absent from the user host; a different model family as the evaluation judge; Cloudflare plus Railway for the build with a mapped path to a hyperscaler. -->

## Engineering standards I followed, and some I skipped

<!-- Author writes this section, in their own words.
Brief asks: Engineering standards you've followed (and maybe some that you skipped).
Brief also looks for: clean, readable, well structured code; ideally a simple containerised, well tested and observable solution.
Facts to draw on: about 660 API tests against a real Postgres and about 290 web tests; CI on every pull request (ruff, mypy, pytest, pip-audit, Docker build, oxlint, TypeScript, vitest, npm audit, banned character scan); branch to staging to production releases with approval; a test that fails without its fix for every review finding; Security.md (threat model, OWASP API Top 10 status, accepted risks); known limits below. -->

## How I used AI tools

<!-- Author writes this section, in their own words.
Brief asks: How you used AI tools in your development process.
Brief also asks: how you ensure the code is according to your preference; how you make it repeatable and maintainable; your do's and don'ts with AI coding assistants.
Facts to draw on: Crew.md (roles, gates, review log for every pull request). -->

## What I would do differently with more time

<!-- Author writes this section, in their own words.
Brief asks: What you'd do differently with more time. Not enough time to implement everything? Document what you'd add next.
Facts to draw on: Architecture.md section 12 (production steps), Security.md section 10 (future hardening), the known limits below. -->

## Edge cases I know about

I would rather a team hear about the gaps from me than find them in a demo, so here are the ones I know about.

Scanned PDFs with no text layer are refused, because there is no OCR yet. Most FDA labels have a text layer, so I chose a clear refusal over a half working OCR step. Tables inside labels come out as running text, so a complex dosing table can lose its layout even though the numbers are still there; for some labels that matters, and it is the first thing I would improve in parsing. Cradle works in English only.

Some limits are trade-offs I made knowingly. If the moderation service is down, questions still go through rather than failing. I chose availability there, because the answer prompt refuses personal medical advice on its own and the self harm path is the part I would least want to lose silently, so it is the first alert I would add. The throttles live in the API's memory, which is correct for one container but would need a shared store such as Redis before running several. Conversations are deleted after 30 days to keep as little personal data as possible, and the admin figures come from stored conversations, so the "previous period" comparison on the 30 day view undercounts.

And one I found while taking these screenshots: on a phone, a very long question title in the top bar can wrap past the bar instead of being cut short.

The full list of accepted risks, with the reasoning behind each, is in [Security.md](Security.md).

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
| [Security.md](Security.md) | Threat model, controls, OWASP API Top 10 status, accepted risks, incident response |
| [Implementation.md](Implementation.md) | The phased build plan and its history |
| [Crew.md](Crew.md) | How AI tools were used: roles, gates and the review log |

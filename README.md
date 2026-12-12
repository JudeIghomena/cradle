# Cradle

Ask questions about drug labels and other life sciences documents, and get short answers that cite the exact section and page, with the source passage one click away.

<!-- Screenshots and video link go here in Phase 4. -->

## What it does

- Upload PDFs, text or Markdown, or use the shared library of public FDA drug labels.
- Ask in plain language. Answers stream in with section citations (for example 2.1, 5.1).
- A side panel shows Cradle working: the safety check, the search, the passages it chose, then the time, tokens and cost of the answer.
- Click a citation to see the passage inside its section, with the cited sentences highlighted.
- When the documents do not cover a question, Cradle says so instead of guessing.
- Admins manage users and the shared library, and watch quality, safety and cost.

## Quick start

Status: filled in at the end of Phase 1.

```bash
cp .env.example .env
```

```bash
docker compose up --build
```

```bash
docker compose exec api python -m cradle.cli create-admin
```

## Documentation

| Document | Contents |
|---|---|
| [Architecture.md](Architecture.md) | System design, RAG pipeline, model choices, data model, API, production path |
| [Security.md](Security.md) | Threat model, controls, OWASP status, accepted risks, incident response |
| [Implementation.md](Implementation.md) | Four phase build plan and history |
| [Crew.md](Crew.md) | How AI tools were used: roles, gates, review log |

## Reasoning (written by Jude)

The sections below are written by Jude in his own words, from the decision notes collected during the build. They are intentionally empty until then.

### Why this problem
<!-- Jude -->

### RAG and LLM approach
<!-- Jude: chunking, embeddings, retrieval, prompts, context, guardrails, quality, observability. Decision notes: Architecture.md sections 5 and 6. -->

### Key technical decisions
<!-- Jude -->

### Engineering standards followed and skipped
<!-- Jude -->

### How I used AI tools
<!-- Jude. Evidence: Crew.md -->

### Productionizing and scaling
<!-- Jude. Detail: Architecture.md section 12 -->

### What I would do with more time
<!-- Jude -->

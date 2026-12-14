# Security

Cradle holds user accounts, uploaded documents and questions that can touch on health, so I treated security as part of the design rather than a pass at the end. This is the short version: what I protect, how, what I knowingly left open, and what I would do next. I keep a detailed working record with every control, route and test behind these paragraphs, and I am happy to walk a reviewer through it.

## What I am protecting, and from whom

The things worth protecting are people's accounts (admin accounts above all), the documents they upload, the questions they ask, which can reveal what someone is worried about, and the provider keys, which cost real money if they leak.

I planned for four kinds of attacker: anonymous people probing the public site, signed in users trying to reach someone else's data or the admin console, authors of documents written to steer the model, and automated abuse aimed at running up the bill.

## Sign in and sessions

There are no passwords. Everyone signs in with Google, so password guessing and credential stuffing simply do not apply, and Google's own two step verification and suspicious login checks come for free. The sign in flow checks everything the standard asks for, and users are keyed by their Google account id, not their email, so a changed email cannot take over someone else's account.

Sessions last two hours, live in a cookie that scripts cannot read, and are tied to a per account counter, so signing out ends every session of that account on the server, not just in one browser. Sign in attempts are throttled per address.

The admin console lives on its own address with its own sessions, so a user session never reaches it. Owners are set in the server configuration, outside the app on purpose. Adding a new admin requires the owner to complete a fresh Google sign in within the last five minutes, so a stolen session cookie on its own cannot create an admin, and every admin action is written to an audit log that the app cannot quietly edit.

## Keeping each person's data their own

Every query that reads a document, a conversation or a message filters by its owner inside the database query itself, never by filtering results afterwards. Asking for someone else's item looks exactly like asking for one that does not exist. Every resource has a test that tries to read another person's data and expects to fail, and a separate test walks every route in the API and fails the build if one is ever added without sign in.

## The edge

All traffic goes through a Cloudflare Worker. It serves the two apps, adds strict security headers and a content security policy that allows only our own scripts, removes headers that would name the hosting platform, and forwards API calls with a shared secret. The API refuses any request without that secret, so calling the hosting platform directly gets nowhere. Nothing the model or a user writes is ever rendered as HTML.

## Uploads

Files are judged by their bytes, not their names, and there are limits on size, pages, uploads per hour and documents per person. Files are stored under random names in a private bucket, parsed with a pure Python library, and never executed or served back raw. Signed out and malformed uploads are turned away at the edge before the API reads them.

## The AI parts

Document text is treated as untrusted. Passages are clearly marked as reference material in the prompt, the question is escaped, and the system prompt is fixed. Every answer is checked after it is written: only sentences backed by a real citation are kept, and an answer with nothing cited becomes a refusal. A sanitizer removes links, images, markup and addresses that do not appear in the source, before anything is stored or reused in a later turn.

Every question goes through moderation. A question that shows self harm intent gets a fixed, caring response with crisis lines, and the answer model is never called. The optional External check, which looks at the web, is off unless an admin turns it on, shows its results in a separate panel labelled as web content, and never feeds the cited answer.

## Cost and abuse

Because sign in is open for this review, cost is the most realistic risk, so it has several layers. Each person has a per minute limit, at most two answers running at once, and a daily question cap that cannot be dodged by sending requests in parallel or by deleting history. Context sent to the model is capped, a stopped answer stops the model immediately, and when nothing relevant is found the expensive model is never called. Admins can suspend an account instantly, sign in can be switched to invite only with one setting, and provider spending limits sit behind all of it.

## Secrets and the build

No secrets live in the code or the history: they are held only by Railway, Cloudflare and GitHub, and a secret scanner runs on every pull request. Keys never passed through the AI tools I used. CI runs the tests, type checks, dependency audits and the retrieval quality check on every change, and nothing reaches production without passing staging first and my approval.

## How I tested it

At the end of each build phase I ran attack tests against staging using specialist AI agents I direct, each with one job: mapping the attack surface, breaking sign in and access rules, attempting prompt injection through questions and documents, and checking configuration. Every finding was fixed with a test that fails if the fix is removed, then tested again. The most serious one was a cost problem, a document built to defeat my chunking so one question would send a very large prompt; I fixed it at ingestion and added caps at several points after it. Prompt injection testing found seven issues, six fixed and one accepted below.

## Risks I accepted

No system this size closes everything, and I would rather name the gaps than hide them.

- Moderation fails open. If the moderation service is down, questions still go through, because the answer model is held to the documents anyway. I would add a fail closed path for self harm terms next.
- Rate limits live in the API's memory. That is correct for the single container this runs on, and needs a shared store such as Redis before scaling out.
- Sign in is open so reviewers can try it without setup. The daily cap, rate limits and spending limits bound the cost, and I will switch to invite only after the review.
- Prompt injection cannot be fully prevented with today's models. I rely on layers: marked passages, citation checks, the sanitizer and an output check, rather than on any single defence.
- Answer checks run when the answer finishes, so for the few seconds an answer streams, text that is later removed can be briefly visible. The saved answer, the copy button and the history only ever use the checked text.
- Admins can read people's questions, which a demo needs for quality review. For a client I would make that a per organisation setting and log every view.
- Uploads are not scanned for malware. They are parsed and never executed or served raw, and scanning would come before accepting other file types.
- The app uses one database role for migrations and for running. The audit log is protected against the app's mistakes, not against someone holding that role.
- Moderation reads the question, not the documents. Document text is instead handled by the injection defences above.

## If something goes wrong

For a leaked key, I revoke it with the provider, set a new one, redeploy and check usage for the exposure window. For a leaked session signing key, I set a new one, which signs everyone out, and review the audit log. For a suspected database breach, I rotate every secret, snapshot for investigation, find the entry point, and notify affected people. For a cost spike, I suspend the accounts involved, switch sign in to invite only, and lower limits.

## What I would harden next

In priority order:

1. Admin accounts on Google Workspace with enforced two step verification.
2. Redis backed rate limits, so limits hold across several API containers.
3. A fail closed moderation path for self harm.
4. Signing key rotation with two active keys.
5. Malware scanning on upload.
6. Tracing with alerts on sign in failures and spend.
7. Single sign on through the client's identity provider.
8. An automated web vulnerability scan against staging in CI.
9. Separate database roles for migrations, the running app and retention.
10. Automated dependency updates and base images pinned by digest.

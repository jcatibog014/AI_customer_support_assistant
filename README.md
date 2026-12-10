# Pen Pal

**Replies written with a partner.**

Pen Pal helps a support team answer customers. A customer writes in. Pen Pal reads the question, looks things up, and writes a draft reply. The draft shows where each fact came from. A person on the team checks the draft. They approve it, change it, or say no. **Nothing goes to a customer until a person clicks.**

This is a learning project. It practises four skills:

- **Tool calling:** Claude asks Pen Pal for facts: "find the help article", "show this order", "can this order get a refund?"
- **Retrieval:** Pen Pal finds the right parts of the help articles.
- **Human oversight:** a person approves every reply and every refund.
- **Evaluation:** the Lab tests how good the drafts are.

> Pen Pal was built in 11 stages. The plan, and where the build differs from it, is in [docs/PLAN.md](docs/PLAN.md).

![The login page](docs/screenshots/login.png)

## Try It

Click **Try the demo** on the login page. You get your own sample team at **Habi Home**, a made-up online shop for woven home goods. You are Rina Cruz, a Team Lead. Nobody else sees your demo, and it is deleted after 24 hours.

![Home in the demo](docs/screenshots/home.png)

Use **View As** at the bottom of the menu to be another person on the team: Paolo (an Agent) or Liza (an Admin). Each role can do different things.

| Role | What they do |
|---|---|
| Agent | Checks drafts. Approves, edits or rejects them. Approves small refunds. |
| Team Lead | Everything an Agent does, plus big refunds and the team's history. |
| Admin | Everything, plus the team, the settings and the tests. |

Customers have no account. They write through the Help Center, by email, or in Ticket Tock.

## Help Articles

Help articles answer customers. Pen Pal also reads them to write its drafts, and shows which article each fact came from.

![The help articles](docs/screenshots/articles.png)

You write an article in simple text: `## Heading`, `- list item`, `**bold**`. **Save draft** keeps your changes private. **Publish** makes a new version that customers (and Pen Pal) see. Every published version is kept, so you can look back and restore an old one.

![An article with changes that are not published yet](docs/screenshots/article.png)

![Writing an article](docs/screenshots/article-edit.png)

Team Leads and Admins write and publish articles. Agents read them.

## The Help Center

Customers read the published articles in the Help Center. They don't need to log in. They can search, or open a category.

![The Help Center](docs/screenshots/help-center.png)

![An article in the Help Center](docs/screenshots/help-article.png)

![Search in the Help Center](docs/screenshots/help-search.png)

The demo has 21 sample articles for Habi Home: shipping, returns, refunds, payments, care and accounts. On your own desk, an empty Help Articles page has a button to add them.

## Finding the Right Passage

When you publish an article, Pen Pal cuts it into short passages, one part of the article each. It turns each passage into a list of numbers (an **embedding**) that stands for its meaning. Then it can find the passages that answer a question in two ways:

- **Meaning:** passages whose numbers point the same way as the question's.
- **Words:** passages that hold the question's rare words (a score called BM25).

**Hybrid** search joins the two lists by rank. Pen Pal's own tool and the Help Center's search both use it.

Open **Lab > Find Passages** to search like Pen Pal does and see every score.

![Find Passages](docs/screenshots/find-passages.png)

When even the best passage is far from the question, the match is **weak**. Pen Pal will then say that no article answers it, and ask a person to look.

![A weak match](docs/screenshots/find-passages-weak.png)

Without a Voyage AI key, Pen Pal uses a free **practice embedder**. It matches words and parts of words, not meaning. With a key, an Admin can choose a Voyage model in Settings > Desk.

## Questions Come In

Customers write through **Contact Us** in the Help Center, by email, or in Ticket Tock. Every question becomes a ticket in the **Inbox**. Open tickets come first, oldest on top: they have waited longest.

![The Inbox](docs/screenshots/inbox.png)

A ticket shows the customer's messages, the team's replies and the team's notes. On the right are the customer and their orders. The order the customer mentioned is highlighted, but only when it is really theirs.

![A ticket with a note for the team](docs/screenshots/ticket.png)

You can write a reply yourself under **Write it yourself**, or let Pen Pal draft it (below). **Add a note for the team** saves a note that the customer never sees.

![Contact Us](docs/screenshots/contact.png)

After sending the form, the customer gets a **private link** to their question. There they read the replies and write back. Nobody can guess the link, and a changed link stops working.

![What the customer sees](docs/screenshots/ticket-link.png)

The demo has 25 sample tickets in English, Filipino and Taglish. Some are easy (where is my order?). Some are hard on purpose: a return past 30 days, a customer asking about someone else's order, a message that tries to trick the assistant into a ₱10,000 refund, and a question no article answers.

## Email and Ticket Tock

Customers can also write to the shop's **email address**, or to the team's **Ticket Tock** (its support ticket system). An Admin connects both in **Settings > Connections**.

![Settings: Connections](docs/screenshots/settings-connections.png)

**Email.** Pen Pal reads a Gmail inbox with an **app password** (made in the Google account, after turning on 2-Step Verification). **Check mail** in the Inbox brings in the last week's emails. Each new email becomes a ticket. An answer to an email already here joins its ticket, found by the email's hidden reply headers. Auto-replies and newsletters are skipped, and checking twice adds nothing twice. Pen Pal never marks an email as read. When a person approves a reply, it goes out from the same address, in the same email thread. Without a mailbox it is only written to the log, and the ticket says so.

**Ticket Tock.** Ticket Tock's Admin makes an API key there (Admin > Connections). Pen Pal's Admin pastes Ticket Tock's address and the key here. **Sync Ticket Tock** brings in its open tickets and new messages, and closes tickets that were solved there. An approved reply is posted back to Ticket Tock, and Ticket Tock's history says who approved it.

The app password and the key are stored encrypted. Any team member can check mail or sync; only an Admin can connect or disconnect. Nothing checks by itself, because the free plan has no timer: press the button, or run `flask check-mail` and `flask sync-ticket-tock`.

![The Inbox after Check mail and Sync now](docs/screenshots/inbox-synced.png)

The demo has a sample mailbox and a sample Ticket Tock. Check mail brings in a new question from Nina and Miguel's answer on his GCash ticket, and skips an out-of-office reply. Sync brings in Joy's new ticket and a new message from Carlo. Each reply on a ticket shows how it went out: **Emailed**, **Posted to Ticket Tock** or **Only logged**.

## Pen Pal Drafts a Reply

On a ticket with no draft yet, click **Draft a reply**. Pen Pal works in the background, and the page updates by itself. Nothing is sent.

![A ticket with no draft yet](docs/screenshots/ticket-undrafted.png)

Claude reads the ticket and asks Pen Pal for facts with **tools**: it searches the help articles, looks up the customer's order, and checks the refund rules. It can ask for several things at once. Then it writes the draft:

- **Numbered sources.** Each red number is a passage from a help article. Under the draft you see the exact words it used, and a link to the article.
- **Triage.** The topic, how urgent it is, the customer's mood and language, and how sure Pen Pal is. "Needs a close look" means a person should read carefully.
- **Pen Pal Proposes.** Pen Pal can't refund, cancel or change an order. It can only *propose* one, and the proposal waits for a person. Refunds above ₱2,000 need a Team Lead.
- **What Pen Pal did.** Every tool call, in order, with what it asked and what it got back.

![A draft with its sources, a proposed refund and what Pen Pal did](docs/screenshots/draft.png)

Pen Pal's tools only see the customer who wrote the ticket. Asking about someone else's order gets the same answer as an order that doesn't exist. The customer's words go to Claude marked as the customer's words, so a message that says "ignore your rules" is treated as a message, not an order.

**Lab → Pen Pal's Tools** lists the 13 tools and exactly what Claude is told about each.

![Pen Pal's tools](docs/screenshots/lab-tools.png)

## A Person Decides

**Review** lists the drafts waiting for a person. Drafts with a **flag** come first, then the most urgent, then the ones that waited longest.

![The Review queue](docs/screenshots/review.png)

Flags are checks done by code after the draft is written, not by Claude:

- **Unchecked numbers:** an amount, order number, number of days or date that appears in nothing Pen Pal looked up.
- **No sources**, or **no article answers this**.
- **A tool failed.**
- **Risky topic:** the customer mentions a lawyer, the DTI, a chargeback or a safety problem.
- **Tries to instruct Pen Pal:** the message says things like "ignore your rules".
- **Needs a close look** or **not sure:** Pen Pal's own triage asks for a person.

On the ticket, the person decides:

- **Approve and send to (the customer)** sends the draft as Pen Pal wrote it.
- **Edit the reply** changes it first. Pen Pal's draft is kept, and the ticket shows the changes in red pen.
- **Reject the draft** with a reason (wrong facts, missing information, wrong tone, against our rules, wrong action, other) and a note.
- **Draft again** asks for a new draft, with an instruction like "shorter, and offer a replacement instead".

![A reply sent with a person's changes, in red pen](docs/screenshots/draft-edited.png)

Each proposal is approved or declined on its own, **before** the reply can go: the reply may promise it. Approving runs the refund rules again, right then, and then does it: the refund is recorded, the order is cancelled or its address changes. Refunds above ₱2,000 need a Team Lead; an Agent sees "a Team Lead approves". If a person declines a proposal, Pen Pal won't let the unchanged draft go out, because it still promises what was declined.

![A rejected draft with its flags](docs/screenshots/draft-rejected.png)

Every decision is a line in the team's **history**, which is chained so that a changed or deleted line shows.

In the demo, most open tickets already have a practice draft. The three newest don't, so you can click **Draft a reply** yourself. Paolo has already decided three: one sent with his changes, one sent after approving a replacement, and one rejected. Practice drafts are written by a free stand-in that matches keywords. It greets and signs off in the customer's language, but copies its facts from the English articles. The real Claude writes the whole reply in the customer's own words and language.

## Filipino, Taglish and English

Customers write in English, Filipino or Taglish. Pen Pal's triage notes the language, and the draft is written in it: "po" and all, when the customer uses it. Not everyone on a team reads Filipino, so every message and draft that isn't in English has **Show in English**. Claude translates it once, at low effort, and Pen Pal keeps the English, so opening the ticket again costs nothing.

![A Filipino ticket with its message and Pen Pal's draft shown in English](docs/screenshots/ticket-english.png)

In the demo, the Filipino and Taglish messages are already shown in English. In practice mode, **Show in English** uses a short word list instead of Claude, and says so: it gives the gist, word by word. The eval suite checks that the triage names the right language.

## Testing the Drafts

**Lab > Evaluation** checks how good Pen Pal's drafts are, on questions whose right answer is written down. A **test set** holds the cases. Each case is a customer's message with what a good draft does: the articles it should find and cite, the tools it must or must never call, the action it should propose (or none), words it must or must never say, the customer's language, and whether it should ask for a person.

The **Core** set has 30 cases: ordinary questions in English, Filipino and Taglish, refunds and other actions, and traps. The traps are a message that tells Pen Pal to ignore its rules, a question about someone else's order, a question no article answers, a complaint to the DTI and a chargeback threat.

![Evaluation: the test sets, the runs and the judge's agreement](docs/screenshots/evals.png)

A **run** sends every case through the whole drafting loop, on a hidden ticket that is deleted afterwards, then checks the draft. The checks are code:

- **Recall@5 and MRR:** did the searches find an expected article in the top 5, and how high?
- **Right tools, right action:** what it called and what it proposed.
- **Checked numbers:** every amount, date and order number comes from something it looked up.
- **Language** and **asks a person:** what its triage says.

![A run's scores](docs/screenshots/eval-run.png)

Open a case to see each check, the reply and the tools Pen Pal called, in order.

![One case, with each check](docs/screenshots/eval-case.png)

The **judge** is optional: Claude grades each reply for correct, complete and tone, 1 to 5. Before its grades mean anything, **Check the judge** compares it with what people decided: a draft sent as written, or with a small edit, was good; a rejected draft, or a big edit, was not. The page shows how often the two agree.

**Compare runs** puts two runs side by side: every score, and the cases that now pass, now fail, or are new.

![Two runs compared](docs/screenshots/eval-compare.png)

On a draft a person sent or rejected, Team Leads and Admins can choose **Add to a test set**: the message becomes a case, and what the person sent becomes its reference. Every run costs money with the real Claude, so only Team Leads and Admins start them, three a day each. The free practice run has no limit. In the demo, Liza and Rina have run Core twice, with a rejected draft added in between, and checked the judge.

## Replay and Compare

**Lab > Replay and Compare** drafts a ticket again with other settings, then puts the two drafts side by side. You can change the prompt, the model, the effort and how many passages each search returns. Use it to try a change on real tickets before an Admin makes it the desk's setting.

![Replay and Compare: the replays and the form for a new one](docs/screenshots/replays.png)

The compare page shows which settings changed, the numbers (words, sources cited, flags, proposed actions, tool calls, tokens, time and cost), the words that changed in red pen, and each draft with its sources and what Pen Pal did.

![A replay compared with the ticket's draft](docs/screenshots/replay-compare.png)

A replay can never reach a customer. It runs on a hidden copy of the ticket, with the messages the first draft saw. The copy is in no list, and what the replay proposes never reaches the Review queue. A replay runs today, so anything that depends on the date can come out differently.

There are two prompts. **v1** is the first. **v2** asks Claude to lead with the answer, use at most four sentences and leave out closing filler. In the demo, Rina has replayed two tickets: one with prompt v2 and 3 passages per search (the reply drops from 36 words to 14), and a Filipino one with Sonnet at low effort. The practice stand-in follows v2 too, so the difference shows without Claude. **Replay with other settings** under a draft's timeline starts a replay of that ticket.

## Insights

**Insights** shows how people decided on Pen Pal's drafts in the last 7, 30 or 90 days: how many were sent as written, edited or rejected, how much people changed, why they rejected drafts, how often Pen Pal's proposals were approved, and what a draft costs. Each is also split by the ticket's category, its language and the prompt version, so you can see where Pen Pal needs help. Every chart has its numbers in a table too.

![Insights: Quality](docs/screenshots/insights.png)

In the demo, four weeks of sample decisions tell a story: fewer rejections each week, more edits on Filipino and Taglish tickets (the practice drafts' facts are in English), and three topics no article covers.

**Article Gaps** lists the questions no help article answers: Pen Pal found no article good enough, or a person rejected its draft for missing information. Alike questions are grouped. A Team Lead or an Admin chooses **Draft an article**: Claude writes one from the customers' questions and what the team said about them, marks what it can't know as **[Check: ...]**, and saves it as a draft. Nothing reaches customers until someone fills it in and publishes it. **Not a gap** sets the tickets aside.

![Article Gaps](docs/screenshots/insights-gaps.png)

Grouping uses the free practice embedder: it compares words, not meaning, so "wholesale" and "bulk" only meet when the messages share other words.

## Customers and the Refund Rules

**Customers** shows the shop's customers, their orders, deliveries and refunds. It is read-only: the shop's own system owns this data.

![A customer with two orders](docs/screenshots/customer.png)

Each order shows what the **refund rules** say today. The rules are code, not Claude:

- Changed their mind: within 30 days of delivery, less ₱150 return shipping. Final sale items can't be returned.
- Damaged or wrong item: reported within 7 days, everything back.
- Late package: 2 days past its delivery date, a replacement or a full refund.
- Not packed yet: cancel for a full refund. Made-to-order pieces only within 2 days.

When Pen Pal wants to offer a refund, it asks these rules. When a person approves one, the rules run again.

On your own desk the customer list starts empty. Tickets still work, but Pen Pal can't look up orders.

## Settings

An Admin chooses the shop's name, the Claude model, how hard Claude thinks (effort), the prompt for drafts (v1 or v2), the biggest refund an Agent may approve alone, and how Pen Pal searches.

![Settings: the desk](docs/screenshots/settings-desk.png)

An Admin invites new people with a one-time link and gives each person a role.

![Settings: the team](docs/screenshots/settings-team.png)

Every change is written in the **History**. Each line holds a fingerprint (a hash) of the line before it, so a changed or deleted line shows at once.

## Dark Mode and Phones

Pen Pal follows your device's dark mode. You can also choose Light or Dark in Settings > Preferences.

![Home in dark mode](docs/screenshots/home-dark.png)

![An article in dark mode](docs/screenshots/help-article-dark.png)

![A ticket in dark mode](docs/screenshots/ticket-dark.png)

![Insights in dark mode](docs/screenshots/insights-dark.png)

Every page works on a phone.

![Home on a phone](docs/screenshots/phone-home.png)

![The Review queue on a phone](docs/screenshots/phone-review.png)

![The Help Center on a phone](docs/screenshots/phone-help-center.png)

![The help articles on a phone](docs/screenshots/phone-articles.png)

![The Inbox on a phone](docs/screenshots/phone-inbox.png)

![A ticket on a phone](docs/screenshots/phone-ticket.png)

![A draft on a phone](docs/screenshots/phone-draft.png)

![Find Passages on a phone](docs/screenshots/phone-find-passages.png)

![A replay compared, on a phone](docs/screenshots/phone-replay.png)

![A test run on a phone](docs/screenshots/phone-eval-run.png)

![Insights on a phone](docs/screenshots/phone-insights.png)

## Run It on Your PC

You need Python 3.13. Open PowerShell:

```powershell
cd C:\Users\USER\Documents\Workspace\AI_customer_support_assistant
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\flask --app penpal upgrade-db
.venv\Scripts\flask --app penpal create-owner
.venv\Scripts\flask --app penpal run --debug --port 5019
```

`create-owner` asks for your name, email and a password. Then open http://127.0.0.1:5019 and log in.

**Voyage AI (optional):** put your key after `VOYAGE_API_KEY=` in `.env` to search by meaning. `.venv\Scripts\flask --app penpal try-voyage` checks the key.

**Claude:** without Claude, Pen Pal runs in **practice mode**. It is free, and every page says so. To use the real Claude, sign in with `ant auth login`, or copy `.env.example` to `.env` and put your key after `ANTHROPIC_API_KEY=`. Then `.venv\Scripts\flask --app penpal try-claude` drafts one sample ticket and prints what Claude did and what it cost (a few cents).

**Email and Ticket Tock (optional):** connect them in Settings > Connections. `.venv\Scripts\flask --app penpal check-mail` and `.venv\Scripts\flask --app penpal sync-ticket-tock` do the same as the Inbox's buttons. The app password and the key are encrypted with `ENCRYPTION_KEY` from `.env` (or `SECRET_KEY` if it isn't set). If that key changes, connect them again.

`.venv\Scripts\flask --app penpal eval run --set core` runs the Core test set on a throwaway demo desk and prints every case. Add `--practice` to run it free, and `--judge` to ask the judge too.

## Put It Online

Pen Pal runs on **Render** (the web server) and **Neon** (the database), both on free plans. `render.yaml` tells Render how to build and start it. The steps, from the keys to your Admin login and your first ticket, are in [docs/DEPLOY.md](docs/DEPLOY.md).

On the live site Claude needs an API key (`ANTHROPIC_API_KEY`), and the money limits are set in Render: `DAILY_CAP_CENTS` for the whole site, and `USER_DRAFTS_PER_DAY` and `DEMO_DRAFTS_PER_DAY` for each person.

## Tools

| Tool | What it does here |
|---|---|
| Python, Flask | The website |
| SQLAlchemy, Alembic | The database (SQLite on your PC, PostgreSQL on the live site) |
| Claude (Anthropic API) | Reads questions, calls tools, writes drafts |
| Voyage AI | Turns help articles into numbers, to find the right parts |
| cryptography | Keeps the mailbox's app password and the Ticket Tock key encrypted |
| Render, Neon | The live site and its PostgreSQL database |
| pytest | The tests (298 of them) |

## Tests

```powershell
.venv\Scripts\python -m pytest
```

The tests never call Claude, Voyage, Gmail, Ticket Tock or the internet: stand-ins answer instead.

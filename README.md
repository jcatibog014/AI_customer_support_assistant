# Pen Pal

**Replies written with a partner.**

Pen Pal helps a support team answer customers. A customer writes in. Pen Pal reads the question, looks things up, and writes a draft reply. The draft shows where each fact came from. A person on the team checks the draft. They approve it, change it, or say no. **Nothing goes to a customer until a person clicks.**

This is a learning project. It practises four skills:

- **Tool calling:** Claude asks Pen Pal for facts: "find the help article", "show this order", "can this order get a refund?"
- **Retrieval:** Pen Pal finds the right parts of the help articles.
- **Human oversight:** a person approves every reply and every refund.
- **Evaluation:** the Lab tests how good the drafts are.

> Pen Pal is being built in 11 stages. This README shows what is built so far. The plan is in [docs/PLAN.md](docs/PLAN.md).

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

## Settings

An Admin chooses the shop's name, the Claude model, how hard Claude thinks (effort), the biggest refund an Agent may approve alone, and how Pen Pal searches.

![Settings: the desk](docs/screenshots/settings-desk.png)

An Admin invites new people with a one-time link and gives each person a role.

![Settings: the team](docs/screenshots/settings-team.png)

Every change is written in the **History**. Each line holds a fingerprint (a hash) of the line before it, so a changed or deleted line shows at once.

## Dark Mode and Phones

Pen Pal follows your device's dark mode. You can also choose Light or Dark in Settings > Preferences.

![Home in dark mode](docs/screenshots/home-dark.png)

![An article in dark mode](docs/screenshots/help-article-dark.png)

Every page works on a phone.

![Home on a phone](docs/screenshots/phone-home.png)

![The Help Center on a phone](docs/screenshots/phone-help-center.png)

![The help articles on a phone](docs/screenshots/phone-articles.png)

![Find Passages on a phone](docs/screenshots/phone-find-passages.png)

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

**Claude:** without Claude, Pen Pal runs in **practice mode**. It is free, and every page says so. To use the real Claude, sign in with `ant auth login`, or copy `.env.example` to `.env` and put your key after `ANTHROPIC_API_KEY=`.

## Tools

| Tool | What it does here |
|---|---|
| Python, Flask | The website |
| SQLAlchemy, Alembic | The database (SQLite on your PC, PostgreSQL on the live site) |
| Claude (Anthropic API) | Reads questions, calls tools, writes drafts |
| Voyage AI | Turns help articles into numbers, to find the right parts |
| pytest | The tests (126 of them) |

## Tests

```powershell
.venv\Scripts\python -m pytest
```

The tests never call Claude, Voyage or the internet: stand-ins answer instead.

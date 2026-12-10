# Put Pen Pal on the Internet

Pen Pal runs on **Render** (the web server) and **Neon** (the PostgreSQL database). Both have free plans. Claude needs an **Anthropic API key**, and search can use a **Voyage AI key**. Both are paid by use, and both are optional: without them, Pen Pal runs in free practice mode, clearly labelled. You need about 30 minutes.

Never paste a password, an API key or a connection string into a chat, an issue or a commit. Keep them only in Render and on your PC.

## Part 1: The Keys

**Claude** (writes the drafts, judges them, translates, drafts articles):

1. Go to https://platform.claude.com and log in.
2. Open **Billing** and add a little credit (for example $5). One draft with Claude Opus 5.5 costs about 5 to 10 cents. A Core eval run of 30 cases costs about $2 to $3, so only Team Leads and Admins start real runs, three a day each.
3. Open **API keys** and click **Create key**. Name it `pen-pal`. Copy the key (it starts with `sk-ant-`). You see it only once.

**Voyage AI** (embeddings: finds the right passage by meaning, not only by words):

1. Go to https://dashboard.voyageai.com and sign up.
2. Open **API keys** and click **Create new secret key**. Copy it.
3. Every account gets 200 million free tokens for `voyage-4`. The 21 help articles are far less than that.

Try them on your PC first. On your PC you can skip the Claude key and sign in instead with `ant auth login`, or put the key in `.env` (copy `.env.example`; git never uploads `.env`). Put the Voyage key in `.env` after `VOYAGE_API_KEY=`. Each command below makes ONE real call (Voyage: almost nothing; Claude: a few cents on a throwaway demo desk) and prints every step. Press Enter after each line:

```
cd C:\Users\USER\Documents\Workspace\AI_customer_support_assistant
```

```
.venv\Scripts\flask --app penpal try-voyage
```

```
.venv\Scripts\flask --app penpal try-claude
```

You should see each tool Pen Pal called, the draft with its citations, the triage, the tokens and the cost.

## Part 2: The Database (Neon)

1. Go to https://neon.tech and log in.
2. Click **New Project**. Name: `pen-pal`. Region: **AWS Asia Pacific (Singapore)** (close to Render's Singapore servers).
3. Open **Connection Details**. Choose **Pooled connection**. Copy the connection string. It starts with `postgresql://`.

## Part 3: The Web Server (Render)

1. Go to https://render.com and log in with GitHub.
2. Click **New** and then **Blueprint**.
3. Choose the repo **jcatibog014/AI_customer_support_assistant**. Render reads `render.yaml`.
4. Render asks for the values marked "sync: false":
   - `DATABASE_URL`: paste Neon's connection string from Part 2.
   - `ANTHROPIC_API_KEY`: paste your Claude key from Part 1 (or leave it empty for practice drafts). The live site can't use `ant auth login`: it needs the key.
   - `VOYAGE_API_KEY`: paste your Voyage key from Part 1 (or leave it empty for the practice embedder).
5. Click **Apply**. Render builds the app and makes the tables by itself (`upgrade-db`). It makes `SECRET_KEY` and `ENCRYPTION_KEY` for you: never change them once the site is live (a new `SECRET_KEY` breaks every customer's ticket link; a new `ENCRYPTION_KEY` means connecting the mailbox and Ticket Tock again).
6. When it says **Live**, open the site's address (like `https://pen-pal-xxxx.onrender.com`).

The limits are in the service's **Environment**:

| Setting | What it is | Starts at |
|---|---|---|
| `DAILY_CAP_CENTS` | The most the whole site may spend on Claude and Voyage in one day (100 = $1) | 100 |
| `USER_DRAFTS_PER_DAY` | Real drafts each team member may ask for in a day | 30 |
| `DEMO_DRAFTS_PER_DAY` | Real drafts each demo visitor may ask for in a day | 5 |

## Part 4: Your Admin Login

The first login makes the desk. Make it from your PC, on Neon's database. Press Enter after each line:

```
cd C:\Users\USER\Documents\Workspace\AI_customer_support_assistant
```

```
$env:DATABASE_URL = "paste Neon's connection string here"
```

```
.venv\Scripts\flask --app penpal create-owner
```

It asks for your name, your email and a password (twice), then shows your recovery code: write it down. Then close this PowerShell window, so the connection string isn't kept.

Everyone else joins with an invite link: in **Settings > Team**, choose Agent or Team Lead, click **Make invite link**, and send them the link.

## Part 5: Your Shop

A new desk starts empty. In **Help Articles**, choose **Add the sample articles** to start from the Habi Home shelf, then change them to your shop's rules, or write your own and **Publish** each one. Pen Pal answers only from published articles.

**Customers** stays empty on your own desk: it is read-only, and Pen Pal can't look up orders for anyone. Tickets and drafts still work.

Questions come in three ways:

- **Contact Us** is on the public Help Center (`/help`). It works at once.
- **Email:** in **Settings > Connections**, connect a mailbox with an app password (Gmail: Google Account > Security > 2-Step Verification > App passwords). Then **Check mail** in the Inbox brings new emails in, and approved replies go out by email. If a reply shows **Not delivered**, its note says why.
- **Ticket Tock:** in Ticket Tock, an Admin makes an API key on its **Connections** page. In Pen Pal, **Settings > Connections**, paste Ticket Tock's address and the key. Then **Sync Ticket Tock** in the Inbox brings its open tickets in, and approved replies are posted back.

The free plan has no scheduled jobs, so mail and Ticket Tock come in when someone presses the button.

## Part 6: Try It

1. Open the address and log in.
2. Open **Contact Us** in a private window and send a question, as a customer would.
3. In the **Inbox**, open the ticket and choose **Draft a reply**. Watch **What Pen Pal did**, then approve, edit or reject the draft.
4. Open the customer's link (**See what the customer sees**) to see the reply.
5. Open **Lab > Evaluation**, open **Core**, tick **Practice mode (free)** and click **Run 30 cases**. Run it once with Claude too if you like (about $2 to $3).
6. Log out (in Settings) and click **Try the demo** to see what visitors see.

The free plan sleeps after 15 minutes without visitors. The first visit after that takes about a minute.

Remember: Render's free plan has 750 hours a month for all your Render apps together.

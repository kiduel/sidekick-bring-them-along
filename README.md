# Sidekick: bring them along

Personal Agents Hackathon, Dec 13 2026.

You sign up for an event. Sidekick notices the confirmation email, works out which of your people
would actually want to come and why, drafts each invite in your voice, and sends nothing until you
approve the exact words. When a friend says yes it emails a calendar invite and suggests one small
plan around the event.

## What one run looks like

1. **Notice.** A confirmation email lands in Gmail (or you paste an event link to the bot).
2. **Read the event.** The agent opens the event page in a Notte browser session and extracts
   name, time, place.
3. **Rank.** It reads your contacts file and proposes up to four people, each with a specific, true
   reason ("builds a browser agent and has wanted a demo crowd", not "likes tech"). People who
   can't come or shouldn't be asked are dropped by a second strict check.
4. **Pick.** You tap who to invite. Nobody else is contacted.
5. **Draft and approve.** One draft per person. You can edit by telling it what to change. Nothing
   leaves until you approve that exact text.
6. **Send.** Three modes, chosen by what you have signed in:
   - *Tap-to-send (default).* The button opens your own chat with the friend, text filled in. You
     press send. The agent has no access to your Telegram account at all.
   - *Send as you.* If you ran `./start.sh login`, the agent sends the approved text from your
     account and reads replies only from people you invited.
   - *Text from your Android phone.* With `SEND_MODE=android`, the approved text goes out as a
     normal SMS from your own number, through the httpSMS app on your phone. Tested against a
     stand-in for the gateway only, not yet with a real phone.
7. **Reply.** A yes sends a calendar invite by email and offers one hangout suggestion (again,
   yours to approve). A question is handed back to you. A no ends it.

## The live flow (several friends at once)

The bot runs `host/flow_multi.py`; `host/flow.py` is the earlier one-friend version the eval was built on.

- **Two triggers.** A signup confirmation email, or a plan the owner adds to their own Google Calendar
  ("Hiking, Saturday 9am"). For a calendar plan, friends who say yes are added as guests to that same event.
- **Picks with a memory.** Each suggestion says why the friend would want this and why the owner would enjoy
  bringing them, from the contacts file and `app/owner.md`. Up to three people it skipped on purpose are listed
  with the fact that ruled them out.
- **Pick several, approve once.** Tap any number of names or say it by text or voice. All drafts come in one
  message; reply "go ahead" or give general feedback. Every invite carries the event link (added by code, not
  left to the model).
- **Learning on the spot.** Feedback that shows a lasting preference is saved to `app/lessons.md` at once and
  the bot says what it noted.
- **After the go-ahead the agent coordinates.** It answers a friend's question only when the event page settles
  it, sends whoever says yes what they need, and creates a Google Calendar event with them as a guest, so
  Google sends the invitation. A new idea from a friend (coffee before) or anything personal goes back to the
  owner; on a yes the agent asks the others if they want to join.
- **What the approval covers.** The owner approves the exact invite text plus that stated scope. The drafts
  message says so before the owner approves.

Not yet proven live: voice messages, the Google invitation reaching a guest's inbox, and the multi-friend
coordination with more than one real person (it passed scripted runs with pretend people). The eval numbers
below were measured before the ranking prompt was rewritten and have not been re-run.

## How the agent is contained

The agent's thinking runs inside a **smol machine**. Everything that can touch your accounts runs
outside it, in a small fixed program (`host/`) that only does what a button tap tells it to.

| | Inside the machine (`app/brain.py`) | Outside (`host/`) |
|---|---|---|
| Sees | the event, the contacts file, your instructions | button taps, your messages |
| Can reach | `api.openai.com`, `api.notte.cc`, `app.traceroot.ai` (plus PyPI for install) | Telegram, Gmail, the SMS gateway |
| Holds keys | none: it sees `SMOL_PLACEHO…`; smol binds the real key to one host | Telegram bot token, Gmail token |
| Can send a message | no | only the text you approved, only to the person you picked |

- **Allow-list.** Every start prints a machine check: the model key inside the machine is a
  placeholder, and Telegram and Gmail fail to resolve from inside it.
- **Credential binding.** The OpenAI key works only toward `api.openai.com` and the Notte key only
  toward `api.notte.cc`. A prompt-injected event page cannot read or leak them.
- **One-way contract.** The brain returns JSON (picks, a draft, a reading of a reply). It has no
  tool that sends. The host sends, and only on your tap.
- **Narrow doors.** Gmail access is read and send only. In send-as-you mode the account is used for
  two things: send the approved text, read replies from invited people. In the default mode the
  agent has no access to the account.
- **No money.** The agent never registers, buys or pays for anything.

## Stack

- **smol machines**: the sandbox above (`host/brain_client.py`).
- **Notte**: reads the event page from inside the machine (`read_event_page` in `app/brain.py`).
- **traceroot**: every step is a trace (`sidekick.understand_signup`, `.pick`, `.draft`,
  `.read_reply`, `.hangout`, `.feedback`), tagged with one run id so a run can be replayed. Your
  choices (who you picked, what you edited, what you skipped) are traced too.

## Learning loop and eval

`host/learn.py` reads the traces back from traceroot, looks at what you actually did (picks, edits,
skips), and writes short rules to `app/lessons.md`, which the brain reads on the next run.

`eval.py` scores fixed scenarios twice, lessons off and lessons on. The brain never sees the
scenarios or the style card it is judged against.

| Run (inside the smol machine) | Pick checks | Style checks | Judge (1 to 5) | Score / 100 |
|---|---|---|---|---|
| Lessons off | 92% | 42% | 1.9 | 64.2 |
| Lessons on | 92% | 72% | 2.7 | 76.8 |

Read this honestly:

- The gain is in draft style (shorter, less filler). Pick quality did not move.
- Most of the lessons were learned from a scripted stand-in owner (`host/simulate_owner.py`), not
  from real use: 4 of the 6 events behind them were simulated. Those runs are marked `sim-`.
- Each condition was run once and the judge is a small model, so the gap shows direction, not a
  precise number.

## Run it

Keys go in `../.env` (see `../.env.example`); nothing secret is in this repo.

```bash
./start.sh            # live bot
./start.sh gmail      # one-time Gmail sign-in (read + send)
./start.sh login      # optional: sign your Telegram account in, for send-as-you mode
./start.sh dryrun     # scripted owner and friend, nothing is sent anywhere
./start.sh eval       # before/after score
./start.sh learn      # rewrite app/lessons.md from traces
```

## Layout

```
app/brain.py           the agent; runs inside the smol machine
app/contacts.json      50 made-up people (generated by app/make_contacts.py)
app/lessons.md         learned rules, written by host/learn.py
host/brain_client.py   starts the machine, allow-list, credential binding
host/flow.py           the conversation: picks, drafts, approvals, replies
host/run_bot.py        live runner: Telegram bot, Gmail polling
host/gmail_client.py   Gmail read + calendar invite
host/learn.py          traces -> lessons
eval.py, eval/         scenarios, owner style card, scoring
```

## Known limits

- Contacts are made up. In the demo one teammate plays whichever friend is picked.
- The guest list of an event is not checked (most event sites hide it).
- Email confirmations are matched for Luma, Eventbrite and Partiful.
- Smaller, faster model by default (`gpt-5.4-mini`); it sometimes picks a weaker fit than a
  stronger model would. `PICK_MODEL` overrides it for ranking.

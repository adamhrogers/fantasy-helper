# ADR 0072: The chat is in the app, for the owner, behind a switch

**Status:** Accepted · 2026-12-31 · builds on ADR 0071 (Carter), ADR 0059 (the app opens fast) and ADR 0013 (takes); step 3 of the chat (M4b). Switched off

## Decision

- **A Carter button sits beside More** at the bottom of every league. It opens a sheet over the page, like My takes, about that league. The answer comes first, then the case for, the case against, whether it agrees, and the facts behind each sentence one tap away. Above it is the call Carter made before it read the message.
- **`FH_CHAT` is the switch, and it is off.** With it off, or for anyone who isn't the owner, the app shows no button and the API says there is no such route. If it's on but the Claude or LangSmith key is missing, the chat stays off and the API logs why. The rest of the app must never go down with the chat.
- **Two routes.** `PUT /v1/chat/{turn_id}` sends a message and answers when Carter is done, which can take minutes. `GET /v1/chat` gives the latest talk about a league and what the chat has cost today and this month.
- **The app doesn't count on the connection.** A phone can drop it when the screen locks, and a browser may give up on a long request. So the app makes the message's id, and while an answer is on its way it asks every 4 seconds how far it got. That is also how the first call shows up before the reply. The same message sent again after a lost connection keeps its id, so it is answered, and paid for, once.
- **The route holds no database connection while Claude thinks.** The API has three. Sign-in uses one briefly, and each step takes one only to read or save.
- **The API can't import the chat's lookups** (`api` and `mcp_server` are side by side), so `cli/serve.py` hands it a function. That function loads LangGraph and the model client on the first message, so opening the app is as fast as before.
- **A take is saved only by the user.** When Carter hears one, a button opens the usual take form with the player and the words filled in. It never replaces a take that is half written.
- **The agent is Carter wherever the app used to say Claude:** its picks, its own add, and the page with its summary. The empty chat says that Carter runs on Claude, and who gets the message. The records keep the name `claude` (a move's source, for example), because old reports are read by it.

## Why

- Adam asked to talk to it from the phone, argue, and keep what comes out of it as takes.
- Every answer costs money, so the month's total is always in sight.

## Rejected

- **Streaming the answer.** It is checked whole before anyone sees it (ADR 0071). Showing the first call early gives something to read meanwhile.
- **A job or queue for each message.** It would finish even with the phone off, but adds a service, an account and a slow start to every question. To look at again if answers get cut off in the cloud.
- **Saving a take straight from the chat.** A take can't be edited or deleted, so the user sees it first, and picks how long it lasts.

## Before it can be turned on in the cloud

None of this is done, and each part needs Adam's yes, because the API faces the internet and doesn't hold a paid key today:

1. **Its own Claude key**, in its own workspace with a monthly limit, and a LangSmith key, both readable by the API's account.
2. **A longer request limit.** The deploy gives the API 30 seconds, and an answer may take 240. Memory is fine: loading everything took about 200 MB of its 512.
3. **A test of what happens when the phone goes away.** Cloud Run may slow the server down once nobody is waiting. If an answer is cut off, the app says so after six minutes and offers to send the message again, but what it cost is spent.

## Consequences

- The app was tried on made-up data with a pretend Claude. No real question has gone through it.
- On the laptop, `fh brain chat` is still the simplest way to try Carter.

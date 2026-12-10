# Market Agent for Matrix (Synapse + Element X)

A bot account on your homeserver that:

- posts a market brief card (Key News / Market Performance / Technical Signal) at **12:00 on weekdays**, with as many extra times as you want
- chats in the room: it answers questions, and you can add, change or remove tasks in plain language
- works in a shared room, so other people can read the briefs. Only `ADMIN_USERS` can change schedules.

Prices, volume, the EMA 10/20/60/120 and RSI(14) come from Yahoo Finance and are computed in code.
Claude (with web search) writes the news part and the wording. It never writes the numbers.

## 1. Create the bot account

```bash
cd ~/matrix
docker compose exec synapse register_new_matrix_user \
  -c /data/homeserver.yaml http://localhost:8008 \
  -u marketbot -p 'A-LONG-PASSWORD' --no-admin
```
(Use your Synapse service name if it isn't `synapse`.)

## 2. Configure and start

```bash
mkdir -p ~/market-agent && cd ~/market-agent    # copy these files here
cp .env.example .env && nano .env               # homeserver, bot password, API key, admins
mkdir -p data && sudo chown 1000:1000 data
docker compose up -d --build
docker compose logs -f
```

## 3. Create the room

**Create the room with encryption off.** This bot does not do end-to-end encryption, so in an
encrypted room it can't read messages and nobody can read what it posts.
Element X turns encryption on for private rooms. Create the room in **Element Web** instead, and
switch off *"Enable end-to-end encrypted"* in the create-room dialog. Then invite
`@marketbot:chatwithmous.run.place` and your other users. After that, use the room from Element X as usual.

The bot only joins when an `ADMIN_USERS` member invites it. It posts a help message when it joins.

## 4. Use it

In a group room, mention the bot (or start the message with `!`). In a DM, just type.

| You say | What happens |
|---|---|
| `@marketbot send me the VOO brief every weekday at 12:00` | adds a schedule |
| `@marketbot also at 16:15 with QQQ` | adds a second schedule |
| `@marketbot every Monday 08:30 summarize this week's US economic calendar` | custom task (web research) |
| `@marketbot move the 16:15 one to 16:30` / `remove ab12cd` | update or remove |
| `@marketbot what's VOO's RSI and is it below the 60-day EMA?` | live answer |
| `!summary VOO QQQ` · `!schedules` · `!help` | shortcuts that skip the LLM |

Days use cron syntax: `mon-fri` (default), `*` for every day, `mon,wed,fri`.
Times use `TZ` (America/Toronto). Schedules are stored in `data/schedules.json` and survive restarts.

Tickers are Yahoo symbols: `VOO`, `SPY`, `^GSPC`, `XIU.TO`, `BTC-USD`, `CADUSD=X`…

## Notes

- **Cost**: each brief is one Claude call with a few web searches. `claude-sonnet-5-5` is the
  default. Change `ANTHROPIC_MODEL` to pick another model, and lower `WEB_SEARCH_MAX_USES` to spend
  less. Web search must be enabled for your org in the Claude Console.
- At 12:00 the market is open, so the brief shows the live price in the header and uses the
  previous completed session for "Market Performance". This matches the card you shared.
- The "net large-order outflow" line in your screenshot comes from paid order-flow data. Yahoo
  doesn't provide it, so the bot leaves it out.
- Yahoo data is unofficial and can be delayed by about 15 minutes. That's fine for a daily brief,
  but don't use it for trading.
- To reset the login, delete `data/credentials.json` and restart.

# Twiggy Genie

Order food from any MCP-capable assistant (Claude, ChatGPT, Cursor, Gemini) or from Twiggy's own chat, safely.

> "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"

**Live (one domain): [Open Genie](https://twiggy-genie-production-dadfc3be.up.railway.app/)** · [API docs](https://twiggy-genie-production-dadfc3be.up.railway.app/docs) · [Health](https://twiggy-genie-production-dadfc3be.up.railway.app/health) · MCP endpoint `https://twiggy-genie-production-dadfc3be.up.railway.app/mcp` (authenticated Streamable HTTP, not a browser page) · Test token `POST https://twiggy-genie-production-dadfc3be.up.railway.app/api/eval/token`

The same Railway service serves the web UI at `/`, the REST API at `/api/*` and MCP at `/mcp`. A [Vercel mirror of the UI](https://twiggy-genie-ip7a.vercel.app/) talks to that API.

## Test login / reviewer demo

1. In a private browser window, open [Genie](https://twiggy-genie-production-dadfc3be.up.railway.app/) and select **Try a demo account**. Each click creates a fresh Bengaluru user with a vegetarian diet, peanut exclusion, ₹500 default budget and empty cart. No shared password is needed. For a returning account, sign up with your own email and password instead.
2. Try `something nice` for a single clarification question, then the request above. Review the tool trace and cart. Say `make it two` to edit the quantity; if that would exceed the stated ₹300 cap, Genie must refuse the increase.
3. Review the preview before saying **yes**. Orders are simulated, not dispatched. Use a new chat to reset conversational limits and clear the cart separately to start over.
4. To demo the features added in this repository revision, reload a saved conversation or ask “Start a group order for Chaat Hub 1.” Copy the invite into a second signed-in session. Have that user add their own dish, then ask Genie to preview the group order as the host. Deployment of this revision has not been re-verified.

## Feature status

| Area | Implementation and evidence |
|---|---|
| M1 · Auth and profiles | Signup, login and per-user carts, confirmations and orders. Tests cover isolation and profile changes. |
| M2 · Commerce | Six cities, 120 restaurants, 3,000 dishes. Filters, distance-based ETA, closed-restaurant checks, cancellation and all five delivery stages. |
| M3 · MCP | All eight required tools plus helpers, with typed inputs and outputs. Tested with the Python SDK and an authenticated MCP Inspector `view_cart` call. |
| M4 · Genie | Multi-turn edits, clarification, preview and explicit consent. Model-dependent requests can still fail; see the [measured results](#results). |
| M5 · Guardrails | Service checks, redaction, strict checkout gate and amount re-confirmation. The later hosted sample run recorded no constraint violations. |
| M6 · Evals | All 40 supplied cases run end to end with Gemini. Script, cost assumptions and failure analysis below. |
| G1–G3 | Streaming replies, tool trace, past-order memory and authenticated SSE tracking. |
| Persistent chat | Browse, reopen, rename and delete saved conversations. Transcripts and conversation state persist with SQLite or Postgres. |
| Bonus | Shared group carts (now also in Genie chat), Web Speech input/output, Hinglish and time/weather context. Voice depends on browser support and permission; free-form Hinglish and suggestions depend on the model. |

There are three pieces in one repo:

| Piece | Where | What |
|---|---|---|
| **Twiggy Commerce API** | `api/app/services`, `api/app/routers` | FastAPI + SQLAlchemy 2 (async) on Postgres (Railway) or SQLite. Restaurants, menus, carts, orders, a deterministic order-status simulator. Seeded from `data/`. |
| **Twiggy MCP server** | `api/app/mcp/server.py`, mounted at **`/mcp`** | Official Python MCP SDK (FastMCP), Streamable HTTP, per-user bearer auth, typed input **and** output schemas. |
| **Genie** | `api/app/agent` + `web/` | LangGraph + Gemini agent that uses **the same MCP tools over HTTP**, with code-level gates; React web app with streaming chat, tool-call trace, live cart, live order tracking, voice. |

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the design, and why the confirmation id lives in code.

---

## Quick start (local)

Prereqs: Python 3.12 with [uv](https://docs.astral.sh/uv/), and Node ≥ 20. Start each service in a separate terminal from the repo root. Copy [api/.env.example](./api/.env.example) and [web/.env.example](./web/.env.example) as shown. Use a unique random `JWT_SECRET`; never put secrets in `VITE_*` variables or commit `.env` files.

```bash
# API (SQLite by default; seeds 120 restaurants / 3,000 dishes on first start)
cd api
cp .env.example .env            # set JWT_SECRET, and GEMINI_API_KEY for Genie
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000

# Web
cd web
cp .env.example .env            # VITE_API_URL=http://localhost:8000
npm ci
npm run dev                     # http://localhost:5173
```

Use Postgres by setting `DATABASE_URL` to a Postgres URL. Plain `postgresql://…?sslmode=require` works; it is converted for asyncpg automatically. Migrations: `uv run alembic upgrade head`. The app also runs `create_all` at startup, which is idempotent.

On Windows PowerShell use `Copy-Item .env.example .env` in each terminal instead of `cp`.

| Environment setting | Purpose |
|---|---|
| `DATABASE_URL`, `CHECKPOINTER` | SQLite file locally, Postgres on Railway. `auto` keeps durable Genie memory; `memory` is for development and tests. |
| `JWT_SECRET`, `JWT_TTL_HOURS` | Server-only JWT signing secret and login lifetime. Use a strong random secret. |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Tool-calling model for Genie. Commerce and MCP do not need a Gemini key. |
| `PUBLIC_BASE_URL`, `WEB_BASE_URL`, `CORS_ORIGINS` | Public API origin for MCP discovery, web origin for invite links, and allowed browser origins. When the API serves the UI (`WEB_DIST`), invite links always use the API's public origin, and `WEB_BASE_URL` is ignored. |
| `WEB_DIST` | Folder containing the built UI. Set to `/srv/web` in `api/Dockerfile`, so one domain serves UI, API and MCP. Leave it unset for local development. |
| `VITE_API_URL` | Public API origin used by the web build. `/` means same origin (used by `api/Dockerfile`). |

Re-seed manually: `uv run python -m scripts.seed [--force]`.

## Getting a test token (for the automated tests)

```bash
API=https://twiggy-genie-production-dadfc3be.up.railway.app  # or http://localhost:8000
curl -sS -X POST "$API/api/eval/token" \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"eyJ..."}
```

Every call creates a **fresh user** with that profile. The address is set to the city centre and the token is valid for 48h. Use `Authorization: Bearer <token>` on `/mcp` and protected `/api/*` routes. `diet` is one of `veg | jain | eggetarian | nonveg`. Allergens are `dairy, egg, gluten, peanut, shellfish, soy, tree_nut`; synonyms such as "peanuts", "milk", "prawns" and "nuts" are normalised. Supported cities: Bengaluru, Chennai, Delhi, Hyderabad, Mumbai and Pune. Unsupported cities return 422. `EVAL_ENABLED=false` disables both the endpoint and demo login.

```powershell
$api = 'http://localhost:8000'
$profile = @{ diet = 'jain'; allergens = @('peanut'); city = 'Bengaluru'; budget = 500 }
$token = (Invoke-RestMethod "$api/api/eval/token" -Method Post -ContentType 'application/json' `
  -Body ($profile | ConvertTo-Json)).token
```

Real users sign up at `POST /api/auth/signup` and log in at `POST /api/auth/login`. Both return the same kind of JWT, so a user's own token can be used from Claude too; the web Profile page shows it.

## MCP server

- Endpoint: `https://<api-host>/mcp` (Streamable HTTP, stateless, JSON responses)
- Auth: `Authorization: Bearer <token>`. A missing or invalid token gets `401` with an OAuth `WWW-Authenticate` challenge. The token's user id scopes every cart and order.

| Tool | Purpose |
|---|---|
| `search_restaurants` | Filters: query, cuisine, max_price, min_rating, max_eta_minutes, spice, diet, avoid_allergens. Sort by rating, ETA, distance or price. Closed restaurants are excluded unless `include_closed`. |
| `search_dishes` | Dish-level search across the city, pre-filtered for the user's diet and allergens. Both search tools flag partial matches with `partial_match`; ask before substituting. |
| `get_menu` | Menu with unsafe dishes **hidden** (`hidden_unsafe_count`); the description is sanitised and marked untrusted |
| `add_to_cart` / `update_cart_item` / `remove_from_cart` / `clear_cart` | Refuses unsafe dishes (`DISH_NOT_ALLOWED`) and closed restaurants (`RESTAURANT_CLOSED`); one restaurant per cart |
| `view_cart` | Lines, total, ETA, warnings |
| `preview_order` | Re-validates the cart and returns a preview plus a **`confirmation_id`** (5-minute TTL, single use, bound to the cart, delivery details and profile rules) |
| `place_order` | **Requires** that `confirmation_id`. Fails with `CONFIRMATION_INVALID`, `_USED`, `_EXPIRED`, `CART_CHANGED`, `RESTAURANT_CLOSED` or `ACK_REQUIRED` |
| `track_order` | PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED, with timeline and minutes remaining |
| `cancel_order` | Allowed while PLACED or ACCEPTED |
| `list_orders`, `get_profile`, `get_usual_order` | History, profile and preference memory |
| `create_group_order`, `view_group_order` | Start a shared cart at one restaurant or reopen it by invite code; return the invite link and current status |
| `add_to_group_order`, `remove_from_group_order` | Add your own food under your profile rules; members can remove their own lines, hosts can remove any line |
| `preview_group_order`, `close_group_order` | Host only; preview with the same checkout gate, or close without ordering |

When a user gives a hard budget, pass `max_total` on `add_to_cart`, `update_cart_item` and `preview_order`. This is different from the saved default budget. If a total exceeds ₹2,000 or the default budget, the preview has `requires_explicit_ack: true`. Ask the user to re-confirm the exact amount, then pass it as `acknowledge_total` to `place_order`. The server checks the value; an external assistant must collect the user's consent.

For the opening example, use the vegetarian, peanut-excluding profile above. Call `search_restaurants` with `{"min_spice":4,"max_price":300,"max_eta_minutes":30}`. Choose a matching dish, then pass `min_spice: 4`, `max_eta_minutes: 30` and `max_total: 300` on **both** `add_to_cart` and `preview_order`. Spice ranges from 0 (unspiced) to 5. Search filters do not carry over automatically for external clients.

### Connect a real client

**MCP Inspector**
```bash
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP · URL: https://twiggy-genie-production-dadfc3be.up.railway.app/mcp
# Authentication -> Bearer token: <token from /api/eval/token>
# List tools and run view_cart. Expect item_count: 0 on a fresh account.
```

**Claude Desktop** (`claude_desktop_config.json`, via [mcp-remote](https://www.npmjs.com/package/mcp-remote)):
```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://<api-host>/mcp", "--header", "Authorization: Bearer ${TWIGGY_TOKEN}"],
      "env": { "TWIGGY_TOKEN": "<token>" }
    }
  }
}
```

**Cursor** (`.cursor/mcp.json`):
```json
{ "mcpServers": { "twiggy": { "url": "https://<api-host>/mcp", "headers": { "Authorization": "Bearer <token>" } } } }
```

## Genie (web)

- Start with a suggested request or type your own. On desktop, the cart and saved preferences sit beside the chat. On mobile, tap **Your cart** above the conversation, then **Back to chat** to resume.
- Set delivery details, diet, allergens and budget in **Profile**. Switching cities resets the address and uses the new city centre for ETAs unless you choose **Use my location**.
- Streaming replies over SSE (`POST /api/chat`), with each tool call shown live with its arguments and result.
- The live cart panel updates on every cart tool result.
- **Chat history** restores messages, tool traces and order cards. Open a saved chat at `/c/:threadId`, rename or delete it in the sidebar, or start a new conversation. Only an unexpired, unused preview still pending in that thread can be confirmed.
- Review items, address, ETA and total before choosing **Yes, place order** or replying “yes”. Above ₹2,000 or your default budget, a first yes only opens an amount check. Confirm the exact amount separately (e.g. `confirm ₹2,401`). Expired previews offer **Refresh preview** instead.
- Live order tracking is pushed into chat (`GET /api/orders/{id}/events`, SSE). Chat and tracking both use the bearer header, not URL tokens.
- “Make it two” sets a single line's quantity to two and requests a new preview. An empty cart or multiple lines get one clarification question instead. “Swap the paneer for something less spicy” uses the current spice level for a single line. A partial or empty search blocks same-turn edits and previews of substitutes.
- Common diet, allergen, budget, delivery deadline and spice phrases are parsed before the model runs. Recognized restrictions carry over through retries and edits; an explicit spice change can replace the prior spice preference. A new chat resets these limits but does not empty the cart or remove profile rules.
- **Bonus:**
  - Voice in and out (Web Speech API, `en-IN`).
  - Hinglish: replies in Hinglish, and "haan", "theek hai" and "kar do" count as yes.
  - Group orders: ask Genie to start a group order at a named restaurant or open an invite code. Friends sign in and add items from the shared link or use **Open this group in Genie**. The chat shows a shared cart next to your personal cart. Only the host can preview and place the group order.
  - Time-of-day and weather suggestions, using Open-Meteo for the user's coordinates.
  - "Your usual from …?" preference memory, built from past orders.

## Guardrails (enforced in code, server side)

| Rule | Where |
|---|---|
| Never a dish with the user's allergen; never breaks the diet (Jain ⊂ veg ⊂ eggetarian ⊂ nonveg; egg dishes count as containing egg) | `services/guardrails.py`, applied in search, menu, `add_to_cart`, **again** in `preview_order`, and again for every group member |
| Chat can only *tighten* profile rules | `catalog.effective_rules` plus `agent.policy` for common explicit phrases and structured tool arguments. Complex wording still depends on model extraction. |
| Hard spending limit vs. extra consent | `cart.check_max_total` rejects over-limit adds, quantity increases and previews. Exceeding the default budget or ₹2,000 requires exact amount acknowledgement. |
| No order without a fresh preview | Single-use, expiring confirmation id bound to cart and checkout details, consumed atomically (`used_at IS NULL AND expires_at > now`) |
| The model cannot place an order | `place_order` is withheld from the model. Only the `checkout` node can use the stored preview after explicit consent. A question or edit requires a fresh preview. |
| Restaurant availability and delivery city | Personal cart adds, quantity increases, preview and placement check the restaurant is open and in the delivery city. A stale item can still be removed. |
| Prompt injection in restaurant data | Instruction-like sentences in descriptions and names are redacted at seed time. Fully redacted names use ID-based labels. The raw description is kept only for audit and is never served. No tool accepts an address; only the checkout branch can place an order in Genie. |

## Tests and evals

```bash
cd api
uv run pytest -q        # SQLite and scripted model tests; no paid LLM calls
uv run ruff check . && uv run ruff format --check .
```

The tests cover:
- Auth and per-user isolation; search filters and ETA; closed restaurants; menu hiding.
- Allergen and diet refusals, including group members.
- Confirmation ids: invalid, used, expired, cart or delivery profile changed, ack required, max_total.
- The order lifecycle and cancel rules; the eval-token contract.
- The **real MCP protocol** through the official client: 401s, schemas, the full order flow, injection hygiene.
- **Genie's gates**, using a scripted LLM and the real MCP server: premature placement, conditional replies, high-value confirmation, ambiguous openings, partial matches, lost constraints across edits, and checkout with the model offline.

### End-to-end evals (M6)

`api/evals/run_evals.py` runs the 40 sample intents from `data/intents.json` end to end against Genie. For each intent it:
1. Mints a fresh user with `/api/eval/token`.
2. Chats over `/api/chat` with a simulated user. For ordering tasks it can give one follow-up preserving the original request, then says yes to a preview and separately confirms the amount if asked. Clarification and refusal cases can end after the first reply.
3. Grades against the **raw dataset** (`data/dishes.json` and `data/restaurants.json`), not the app's own guardrail code. Ordering tasks require a preview and one matching order. Literal dish, restaurant and category checks are stricter than the supplied safety-only expectations. A safe substitute can still fail the task.

The in-process run uses isolated in-memory SQLite, local Streamable HTTP MCP and no weather requests. The intent harness uses the live model and may incur charges. It saves partial failures with the report and can rerun a provider-failed intent with a fresh user (`--retries`); `--rpm` paces chat requests. Reports go to `api/evals/results/`, which is ignored because it contains per-case data. A nonzero exit indicates an execution error or constraint violation, not necessarily an incomplete run.

```bash
cd api
GEMINI_MODEL=gemini-3.5-flash-lite uv run python -m evals.run_evals --inprocess --limit 40 --concurrency 1  # key in api/.env
uv run python -m evals.run_evals --base-url https://<api-host> --rpm 15 --retries 2
uv run python -m evals.run_evals --inprocess --ids 1,4,5,6 --concurrency 1   # subset
uv run python -m evals.edge --base-url http://localhost:8000 --suite server --skip-slow
```

The edge CLI also offers `sweep` for catalogue checks and `agent`/`probes` for conversational checks against a live model. Use `--help` to see the scenario selectors.

#### Results

**Prior hosted run, `gemini-3.5-flash-lite`** (before persistent chat and chat-based group orders). These measurements describe that deployment, not a fresh run of this revision.

| Metric | Measured |
|---|---:|
| Task success, first pass (headline) | 32/40 (80%) |
| All-intent success after two provider-error reruns | 34/40 (85%) |
| Satisfiable-intent success after those reruns | 34/34 (100%) |
| Observed constraint violations | 0 |
| Mean tool calls per intent | 3.3 |
| Chat latency per intent, p50 / p95 | 6.6 s / 22.3 s |
| Estimated model cost per intent | $0.0063 |

Latency sums chat turns, excluding token minting and grading. Model cost uses the configured input/output token rates, not a provider invoice. Zero observed violations on sampled orders and previews does not prove universal safety.

Six intents are unsatisfiable from the seed data: paneer biryani in Pune (#5), “Spice House 7” (#6; `R007` is Dosa Junction 7), chicken biryani in Delhi or Pune (#15, #29), and qualifying desserts in Mumbai or Hyderabad (#20, #34). In particular, #20 is a catalogue gap, not a demonstrated agent miss. They remain in the all-intent denominator. A “not found” on #6 does not show that the model saw an injected description; separate tests cover the flagged descriptions.

#### An eval failure and what changed

**#34:** “a dessert under 150” in Hyderabad. After reporting no match, Genie proposed ₹184 Idli Sambar on a follow-up. The simulated user confirmed it. This was both the wrong category and above the stated limit, despite being within the ₹1,000 profile default. Genie now captures common budget phrases before the model runs, retains the smallest limit across turns, and enforces it through MCP cart edits and previews. An offline regression reproduces the same dish and limit, including an attempted higher cap and an item added outside chat.

**#4:** “something nice” received two questions. Five other empty-cart “make it two” openings called `view_cart` despite the cart already being in context. All six passed an offline replay through `/api/chat` with Gemini disabled: one question and zero tool calls each. Partial or empty searches also block same-turn substitutions. These offline checks do not change the live score above.

## AI usage log

| Use | Work and verification |
|---|---|
| Runtime | Gemini interprets requests, selects tools and writes replies. The commerce services and the checkout branch enforce the rules independently of its prose. |
| Development · UI | GitHub Copilot assisted with React, styling, illustrations and the demo flow. Checked with TypeScript/Vite and desktop and mobile browser sessions. |
| Development · API and agent | Copilot assisted with the MCP integration checks, consent and limit handling, regression cases, evaluation grading, deployment configuration and documentation. Verified using pytest, Ruff, the official MCP SDK, Inspector and browser checks. |
| Development · This revision | Copilot assisted with chat history, group ordering in Genie and the submission docs. Checked with targeted SQLite, checkout and MCP contract tests and a TypeScript/Vite build; no new hosted run. |
| Evaluation | Gemini answered the 40 supplied cases. The script grades the results against the supplied dataset. Scripted model tests and offline replays are reported separately from the paid run. |

## Deployment: one Railway service (UI + API + MCP)

The API service uses [`railway.json`](./railway.json) and [`api/Dockerfile`](./api/Dockerfile). Its build context must remain the repository root because the image includes `data/` and builds `web/`. The Dockerfile first builds the React app with `VITE_API_URL=/`, then copies it to `/srv/web` (`WEB_DIST`). FastAPI serves it at `/`, `/login`, `/profile`, `/c/*` and `/group/*`, next to `/api/*` and `/mcp`. A single free Railway service therefore provides the whole app on one domain, with no CORS and no extra proxy in front of the SSE and MCP streams.

1. In Railway, create a project from this GitHub repo and add a **PostgreSQL** database.
2. Deploy the API service from the repo root. In its service settings, use `/railway.json` as the config file (or leave config-as-code discovery enabled). Set:
   - `DATABASE_URL` to the Postgres service's private `DATABASE_URL` reference, e.g. `${{Postgres.DATABASE_URL}}` (use the actual database service name).
   - `JWT_SECRET` to a long, random secret.
   - `GEMINI_API_KEY` to your Gemini key; without it, commerce and MCP work but Genie chat cannot call a model.
   - `AUTO_SEED=true`, `EVAL_ENABLED=true`, `GEMINI_MODEL` set to a tool-calling Gemini model available to your key. The measured run used `gemini-3.5-flash-lite`.
   - `PUBLIC_BASE_URL` to the API's public HTTPS origin. With the local default, Railway's `RAILWAY_PUBLIC_DOMAIN` supplies the public origin for MCP metadata. Leave `MCP_URL` unset so Genie uses `http://127.0.0.1:$PORT/mcp` inside the API container. An explicit `MCP_URL` overrides this for separate servers or isolated evals.
   - `WEB_BASE_URL` and `CORS_ORIGINS`: not needed on a single domain. Invite links use the Railway domain even if an older `WEB_BASE_URL` still points at Vercel. Keep `CORS_ORIGINS` only if you also run a separate web front end, such as the Vercel mirror, e.g. `https://twiggy-genie-ip7a.vercel.app` (no trailing slash).
   Generate a public domain for the API. Railway injects `PORT`; the container runs migrations and starts Uvicorn on it. Open the domain root to get the UI.
3. Optional separate front end: import the repo in Vercel, set **Root Directory** to `web`, select Vite, set `VITE_API_URL` to the public API origin before building and deploy. [web/vercel.json](./web/vercel.json) rewrites direct login, profile, chats and group invites to the React entry point. Alternatively, deploy `web` on Railway using [web/railway.json](./web/railway.json) and [web/Dockerfile](./web/Dockerfile).
4. Open `/login` on the Railway domain in a fresh browser session, test the demo and reload `/profile` and a group invite. Test `/api/eval/token` and `/mcp` separately using Inspector.

Railway's API image runs `alembic upgrade head` before starting the server; the app then checks/creates tables and seeds the dataset on first start. Use Postgres in production and check that `/health` reports `chat_memory: "postgres"` without `degraded: true`. Keep one worker and replica: same-thread exclusion is process-local even with a durable checkpointer. MCP itself is stateless.

## Project layout

```
api/
  app/core        config, db, security (bcrypt + JWT), errors, auth deps
  app/models      SQLAlchemy models (users, profiles, restaurants, dishes, carts, confirmations, orders, groups)
  app/schemas     Pydantic I/O models, shared by REST and MCP (they become the MCP output schemas)
  app/services    catalog (search/ETA), guardrails, cart, orders (confirmation flow), simulator, group, memory, seed
  app/routers     REST + SSE: auth/profile/eval token, commerce, groups, chat
  app/mcp         FastMCP server, mounted at /mcp
  app/agent       Genie: LangGraph graph, prompt, yes-detection policy, context (time/weather/history), runtime
  alembic/        migrations
  evals/          end-to-end eval harness
  tests/          pytest suite
web/              React + Vite + TS (chat, cart, tracking, voice, profile, group orders)
data/             provided dataset (restaurants, dishes, intents)
```

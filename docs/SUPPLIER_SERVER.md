# Supplier server (bynai.xyz)

The supplier server keeps the AI keys, the prices and each booth's AI load in one place on the web host. Booths ask the AI through it, so a price or key change is made once on the server instead of at every machine.

Phase 1 is the server (live at booth.bynai.xyz). Phase 2 is the booth side: a Supplier server tab in the booth's supplier screen. A booth keeps using its own keys and load until that tab is switched on.

## What it holds

- AI keys for Gemini, OpenAI, Claude and DeepSeek, encrypted with the server's own app key. Booths never receive them.
- The exchange rate, the Smart roast text prices, and which service and model make AI pictures and roasts.
- Each booth: name, booth code (stored only as a hash, shown once), AI load balance, price multiplier, pause-when-empty, on/off.
- A record of every paid AI call: booth, part, model, tokens and cost. Photos and answers are passed through and never stored.

## Pages (supplier only, password sign-in)

- **Booths**: every booth with load left and state; add a booth (its code is shown once).
- **Booth page**: add load, correct the balance, multiplier, pause, new booth code, load history, last paid uses, remove booth.
- **AI cost**: real cost today and this month, by booth and part, last 60 paid calls.
- **Keys and prices**: save or remove keys, exchange rate, models, Smart roast prices, the picture price list.

Protection: 30-minute idle sign-out, form tokens on every form, lockout after wrong passwords (5 tries per address gives a 60 second wait, 20 in all gives 15 minutes), strict browser security headers, HTTPS only.

## Booth API

- `GET /api/v1/health`: plain check.
- `GET /api/v1/config` with the booth code as `Authorization: Bearer <code>`: wallet, model choices, which services have a key.
- `POST /api/v1/ai` with the booth code, body JSON:
  `{"provider": "gemini|openai|anthropic|deepseek", "method": "POST", "path": "/v1beta/models/...:generateContent", "part": "aifun|look|test|roast", "content_type": "application/json", "body_b64": "...", "anthropic_version": "..."}`

The server checks the path against a short allowed list, adds the key, forwards the call, reads the token numbers from the answer, charges the booth (real cost x exchange rate x booth multiplier), and returns the answer unchanged with headers `X-RNF-Wallet` (JSON) and `X-RNF-Charged` (pesos). Its own errors are JSON `{"error": {"code", "message"}}` with `X-RNF-Server-Error: 1`:

| Code | Status | Meaning |
|---|---|---|
| bad_code | 401 | Booth code not known |
| load_used_up | 402 | Load used up, or not enough for one more AI picture |
| booth_off | 403 | AI turned off for this booth |
| not_allowed | 403 | Path or service not allowed |
| model_not_priced | 403 | Picture model not on the price list |
| too_large | 413 | Photo over 9 MB |
| no_key | 503 | No key saved for that service |
| no_answer | 504 | The AI service did not answer in time |

Limits: 30 calls per minute per booth. Picture prices are from the Google and OpenAI pricing pages read Dec 14, 2026 (`src/Pricing.php`); a picture model not on that list is refused so nothing goes uncharged.

## Setup on Hostinger (one time)

1. Make a subdomain, for example `booth.bynai.xyz`, in hPanel.
2. Over SSH, put the repository in `~/apps/rnf` (`git clone` the first time, `git pull` after).
3. Point the subdomain's folder at `~/apps/rnf/server/public` (a symlink, the same way as office).
4. Run `export PATH=/opt/alt/php83/usr/bin:$PATH`, then `php ~/apps/rnf/server/bin/setup.php setup`. It asks for a supplier password (10 characters or more), writes `server/config.local.php` (mode 600) and makes the `server/data` folder (mode 700). Neither is ever committed.
5. `php ~/apps/rnf/server/bin/setup.php check` should print all OK.
6. Open the subdomain, sign in, save the keys, add the booths.

To change the password later: `php server/bin/setup.php password`.

## Known limits

- Shared hosting may stop a request that runs longer than its own time limit. AI pictures usually answer within a minute; the server waits up to 110 seconds. If pictures time out on the host, the timeout or the host plan has to change.
- AI needs the server online. With the link on and the server or the internet down, the booth stops offering AI (the tile hides, Smart roast prints the normal jokes) until the server answers again.
- Photos pass through the server on the way to the AI service; they are not saved there.

## Booth side (Phase 2)

Supplier screen (Ctrl+Shift+Alt+S, supplier PIN) > Supplier server tab: address (default https://booth.bynai.xyz), booth code from the server's Booths page, and "Use the supplier server for all AI on this booth". Check connection asks the server without switching anything.

With the link on (`app/supplier.py`):

- AI Photo Fun, online strip looks, Smart roast and the AI tests go through `POST /api/v1/ai`. The booth sends no key; the server adds it.
- The booth asks `GET /api/v1/config` about once a minute: the load (shown on the client's AI expense tab), which services have a key, and the supplier's service and model choices, which are copied into the booth settings.
- The load on the server decides when the AI pauses. The booth's own AI load is not charged while the link is on.
- Art maker pictures still use the key on that PC and are never sent through the server.
- The booth code is saved in `data/supplier_link.json` (mode 600, with the key backup copy) and never shown again, only its last 4 characters.

Tests: `app/test_supplier.py`. Local end-to-end check: run `server/tests/sim_router.php` (its fake answers like Gemini and Claude), point the tab at `http://127.0.0.1:8801` (plain http is allowed only for 127.0.0.1 or localhost).

## Tests

`php server/tests/run.php` runs 127 checks with a fake AI service (pricing, booths, API, refusals, rate limit, sign-in, lockout, keys, setup). `server/tests/sim_router.php` is for a local simulation only.

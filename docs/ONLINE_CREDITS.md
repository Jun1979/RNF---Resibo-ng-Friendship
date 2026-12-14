# Online pictures paid with credits (credit server)

Booths that pick **Online** in Admin > Event > Online or offline can pay in two ways:

1. **The client's own API key** (Admin > Online AI > AI Photo Fun). The client pays Google or OpenAI directly. Nothing below is needed.
2. **Credits bought from the booth seller.** The booth sends each photo to the seller's credit server. The server makes the picture with the seller's own AI key (the booth never sees that key), takes one credit per photo, and gives the credit back when the picture fails.

This page is for option 2. The reference server is `relay/rnf_credit_relay.py` (Python standard library plus Pillow, the same as the booth).

## What the seller needs

- **An always-on computer with a public HTTPS address.** Shared web hosting cannot keep a Python program running, so use a small VPS (for example a Hostinger KVM VPS) or the seller's own PC with a tunnel (for example Cloudflare Tunnel). The server listens on 127.0.0.1 only; put HTTPS in front of it (Caddy or nginx on a VPS, or the tunnel).
- **The seller's own AI key with billing turned on** (Google Gemini by default). Gemini picture models have no free use: without billing every picture fails with 429.
- **A way to collect payment** (GCash, QR Ph, bank transfer). The server does not take payments. After a client pays, the seller adds credits with one command.

## Price to plan with (list prices on Dec 11, 2026, about P64 per US dollar)

| Model | Size | Cost per photo |
|---|---|---|
| Gemini 3.1 Flash Image (booth default) | 0.5K | about P2.88 |
| Gemini 3.1 Flash Image | 1K | about P4.29 |
| Gemini 2.5 Flash Image | 1K | about P2.50 |

A strip of 4 photos uses 4 credits. Price a credit above the cost per photo (for example P5 or more) to cover failed tries, the server and payment fees. Check the current price on the AI service's pricing page before you set yours.

## Commands

Run these in the project folder on the server.

```
python relay/rnf_credit_relay.py add-booth "Booth 1" --credits 100
```

Prints the booth code **once**. Give it to the client; they type it in the booth's hidden Credit setup screen (Ctrl+Shift+Alt+S, or hold System for 3 seconds). The server keeps only a hash of the code.

```
python relay/rnf_credit_relay.py add-credits "Booth 1" 50
python relay/rnf_credit_relay.py list
python relay/rnf_credit_relay.py new-code "Booth 1"
```

`new-code` makes a new code when a client lost theirs; the old code stops working.

```
GEMINI_API_KEY=your-key RNF_SIZE=1K python relay/rnf_credit_relay.py serve --port 8787
```

Other settings: `RNF_MODEL` (default: the booth's default Gemini model), `RNF_SIZE` (`512` or `1K`), `RNF_PROVIDER=openai` with `OPENAI_API_KEY`, `RNF_PROVIDER=mock` for a free test picture with no internet, `RNF_CREDITS_FILE` for where the credits file lives (default `relay/credits.json`, ignored by git).

## What the server does

- `GET /v1/balance` with `Authorization: Bearer <booth code>`: `{"credits": N, "booth": "Booth 1"}`. Free.
- `POST /v1/picture` with the same header and JSON `{"prompt", "image_b64", "kind", "aspect"}`: takes one credit, makes the picture, answers `{"image_b64", "credits"}`. When the picture fails the credit is given back.
- Answers 401 for an unknown booth code, 402 when no credit is left, 429 when one booth asks for more than 20 pictures a minute or the server is busy.
- Requests over 6 MB are refused. The look description is checked against the same blocked words as the booth.
- No photo or picture is written to disk or to the log. The log has the booth name, the time taken and the credits left.

## Not done yet

- No payment page: credits are added by hand after the seller gets paid.
- The reference server keeps credits in one JSON file. It is fine for a few booths; for many booths, move it into a database (for example inside BynAI Office).
- Not yet run on a real VPS or with a real paid key.

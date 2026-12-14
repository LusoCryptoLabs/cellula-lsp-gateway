# cellula-lsp-gateway

The tenant-facing HTTP front of a hosted [Fiber](https://github.com/nervosnetwork/fiber) LSP.
Browsers whose signer runs in the page talk to this gateway, and the gateway talks to the LSP
node, which keeps its RPC on loopback.

It does these things:

- registration: the operator token stays in the gateway, anyone can register with a signature,
  within limits per client and in total
- tenant calls: JSON-RPC passed on with the tenant's own token, only for the methods a page needs
- one signer: a tenant's signer runs on one device at a time (a lease per tenant)
- backup: the page's signer state, encrypted in the browser with a key from its passkey
- presence: tenants are brought back while their page is open and put to sleep after it
- pay links: invoices a payer can take while the payee's page is closed
- Web Push for payments held for a tenant, and a recovery watch for wallets

The routes and their bodies are described in the docstring at the top of `gateway.py`.

## Requirements

- Python 3 (run on 3.12). Standard library only, except `webpush.py`, which needs
  `cryptography`. Without it the gateway starts with notifications off.
- A Fiber node built from the `lsp-support` branch of `nervosnetwork/fiber` (pull request 1623,
  work in progress). `config.example.yml` is a reference configuration for it.

## Status

Testnet only today: it has only been run against testnets. The gateway does not pin a network. It
follows the one its Fiber node and `CKB_RPC` are set to, but some defaults are testnet ones
(`CKB_RPC`, `FIBER_CURRENCY`, the passkey origins), so check each in `gateway.env.example`.

## Run

Copy `gateway.env.example` to `/etc/lsp-gateway/gateway.env` and set what differs from the code
defaults, then start the gateway with that environment:

    set -a; . /etc/lsp-gateway/gateway.env; set +a
    python3 gateway.py

It listens on `127.0.0.1` (`GATEWAY_PORT`, 8250 by default). It needs the operator token for the
LSP's RPC in `LSP_OPERATOR_TOKEN_FILE`, and `LSP_PUBKEY` set to the LSP node's public key.

## Files

- `gateway.py`: the gateway. It imports `recovery_watch.py` and `tenant_events.py`, and
  `webpush.py` when it can.
- `recovery-watch.py`: the recovery watch as a service of its own, for a network with no LSP.
- `gateway.env.example`: every environment variable the code reads, what it does, and its code
  default. All lines are commented out.
- `config.example.yml`: reference configuration of the Fiber node.
- `lsp-gateway.service.example` and `gateway-sandbox.conf`: an example systemd unit and a
  hardening drop-in for it.
- `nginx.example.conf`: the reverse proxy in front of it.
- `test_*.py` and `run_tests.py`: the tests.

## Fees and amounts

The fees and the room are off by default (0); the outside payment cap is 200 CKB. Each can be set
in CKB or in US dollars:

- `OPENING_FEE_CKB` or `OPENING_FEE_USD`: the opening fee, owed once per wallet. A dollar fee is
  turned into CKB at the kept price, rounded up, within `OPENING_FEE_FLOOR_CKB` and
  `OPENING_FEE_CEILING_CKB`, and fixed in CKB when it is owed.
- `OPENING_FEE_IN_FUNDING=1`: a CKB opening that owes the fee pays it in the funding transaction,
  as an output to the node's own lock right after the funding cell (fnn `funding_fee_output`, our
  fork). `/lsp/capacity` says that lock as `opening_fee_lock`. An opening that owes the fee and does
  not pay it so, or pays another amount or to another lock, is refused with error -32014, nothing
  built. The fee asked is the fee now or one said to that wallet at `/lsp/capacity` in the last hour.
  It counts as paid once the funding is on chain with that output. Token openings pay as before.
- `ROOM_CKB` or `ROOM_USD`: the room the node puts in each opening for the tenant. With neither
  set, the node's own auto-accept amount. When the node's `auto_accept_channel_ckb_funding_amount`
  is 0 (it funds only the tenants this gateway names), set one of them: an opening the node would
  fund nothing for is then refused with error -32013 (`room_unknown`), nothing spent.
- `OUTSIDE_MOST_CKB` or `OUTSIDE_MOST_USD`: the most an outside payment may be.
- `SPEND_USD`: the most a top-up may spend, in dollars only.

The price is read only when a `*_USD` setting is on, from two sources that must agree
(`PRICE_URL_COINGECKO`, `PRICE_URL_BINANCE`, within 3%), and kept between restarts. While no price is kept,
the CKB setting holds.

## The opening fee renewed

Off by default. `OPENING_FEE_RENEW_DAYS` is how long a
paid opening fee covers a wallet; 0 is never, the fee owed once per wallet for ever, and then no
answer of the gateway changes. Settings: `OPENING_FEE_RENEW_USD` and `OPENING_FEE_RENEW_CKB` (the
amount; each is the opening fee's when unset; dollars at the kept price, within the opening fee's
floor and ceiling), `OPENING_FEE_RENEW_NOTICE_DAYS` (14), `OPENING_FEE_RENEW_GATE` (`aware` or `all`),
`OPENING_FEE_RENEW_CHECK_SECONDS` (600). The days take a fraction, so a drill runs in minutes. Kept
in `renewals.json` beside `fees.json`, by wallet. The rules, each with its reason:

- Who owes. A wallet whose last paid fee, or the end of what its renewals paid for, is older than
  the period, and that has a channel open here. The clock is the wallet's, read from `fees.json`
  (the lock of the funding's first input), so it is one renewal per wallet per period however many
  channels or devices it has. A tenant with no wallet on record (opened before the fee) owes none.
- Told ahead and at the date. `OPENING_FEE_RENEW_NOTICE_DAYS` before the date every device of the
  wallet gets a push (`kind: renewal`, the date in `renews`, the amount in `ckb`) and hello says
  `renewal_at`, `renewal_fee` and `renewal_due: 0`. At the date: a push (`kind: renewal_due`),
  `renewal_due` in hello, and error -32012 on a call that waits. The date is never sooner than the
  notice after the wallet was told, so turning the setting on with old fees gives everyone the
  notice first.
- What waits. The same two calls that wait for the opening fee: `new_invoice` and `send_payment`,
  but for the renewal's own payment. Both, because a wallet that only pays and one that only
  receives must each have a reason to renew. Nothing else: signing, so what was already on its way
  in or out completes and invoices made before still take payments; reading; closing and taking out.
  The gateway closes no channel for a renewal. A channel left unused closes by the idle rule, its CKB
  back to the wallet. So funds are never held.
- A page from before renewals. With `OPENING_FEE_RENEW_GATE=aware` only a page that said
  `renewals: true` in its hello waits; an older page cannot pay what it does not know, so it is not
  held. `all` holds every page, for once no older page is in use. `/lsp/fee` and hello's `fee_due`
  never carry a renewal of an open channel, so an older page pays nothing it was not told.
- Paying. `POST /lsp/renewal` hands out the invoice, of the LSP's node, from the day the wallet is
  told. One invoice a wallet (one more in each token it has a channel of): two devices get the same
  one, and once one is paid the others are cancelled.
- The CKB owed is fixed when the renewal falls due, or when its invoice is first asked for, and
  kept after, as an opening fee is: a later price changes nothing.
- No channel open, nothing owed. Such a wallet is neither told nor charged. Its next opening after
  the date owes the renewal as its fee, on top of what is put in, through the opening fee's own
  path: `/lsp/capacity?wallet=` says `opening_fee` and `opening_fee_kind: renewal`, hello says
  `fee_kind: renewal`. A renewal already owed becomes that fee, at the same CKB, and is owed once.
- Unpaid for long: one renewal, not one a period. While it is unpaid the wallet's new payments
  wait, so the time was not served; arrears would grow until leaving is the only way out.
- The clock after a payment. Paid ahead, the next period runs from the date, so paying early loses
  nothing. Paid late, from the payment, for the same reason as above.
- Rent. Rent pays for room, the renewal for the connection; neither payment counts as the other or
  moves its clock. So that no day is charged twice, the time a wallet's payments waited for its
  renewal is added back to its rents that ran then.

`test_gateway_renewal.py` has each rule with its control.

## nginx

The gateway only listens on loopback, so put a reverse proxy in front of it. `nginx.example.conf`
shows the parts that matter:

- set `X-Real-IP` to `$remote_addr`: the per-client limits (registration, taking pay-link
  invoices, backup reads) use that address, so the proxy must overwrite any value the client
  sent. A caller on loopback with no such header is not limited per client
- allow the `x-next-wait-ms` request header (and `x-device`, `authorization`) in the CORS
  preflight
- turn proxy buffering off for `/lsp/`, because `/lsp/wait` is a long poll that answers when the
  tenant's state changes, and allow it a read timeout above its 25 seconds

## Tests

    pip install cryptography
    python3 run_tests.py

`run_tests.py` runs each `test_*.py` as its own process, `python3 test_<name>.py`, and exits
non-zero if one fails. Each test starts the gateway with stand-ins for the LSP and the chain and
a temporary state directory, so nothing leaves the machine. There are 48, and CI runs them on
`ubuntu-latest`. On Windows `test_gateway_http11.py` fails with a connection reset
(WinError 10053), so run the suite on Linux.

## Reporting a security problem

Write to hello@lusocryptolabs.com. Please do not open a public issue for it.

## Licence

MIT, see `LICENSE`.

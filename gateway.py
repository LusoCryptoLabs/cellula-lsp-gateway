#!/usr/bin/env python3
"""The tenant-facing HTTP front of a hosted Fiber LSP, for tenants whose signer runs in a browser.

The LSP's RPC stays on loopback; this listens on 127.0.0.1:8250 (GATEWAY_PORT), behind a reverse
proxy at /lsp/, and does these things:

- the LSP's API: an earlier build's or the current lsp-support branch's (lsp_api); both are spoken,
  see one_channel and opening_for_lsp.
- registration: lsp_get_tenant_registry_nonce and lsp_register_tenant need the operator token,
  which stays here. Anyone can register (the root signer's signature is the proof), up to
  MAX_TENANTS, counting the tenants with a channel and those registered in the last
  REGISTERED_RECENT seconds, and REGISTER_PER_CLIENT times in REGISTER_WINDOW from one address.
  A tenant this gateway registered before registering again (a token renewed: tokens expire on
  the LSP3 line) is refused by neither cap.
- LSP_LINE=3 (the LSP3 line, a later build of lsp-support, served alone): a signer of the LSP2
  line is stopped at its first call (lsp_get_tenant_registry_nonce gets a plain error, with no
  word of how the new LSP registers), replace_channel_signer_nonces is not open to tenants (a
  brought channel signs nothing again: its page asks /lsp/close-stuck with "brought").
- tenant calls: a JSON-RPC call with a tenant token is passed on with that token, only for the
  methods a tenant's page needs. The LSP itself scopes the token to its tenant.
- one signer: a tenant's signer may run on one device at a time, or two copies of its state
  could sign conflicting commitments. Each page sends its device id (x-device); the first device
  to say hello or call holds the tenant's lease, renewed by its calls, and another device is
  refused (409) until it says bye or LEASE_SECONDS pass without a call.
- backup: a page may keep its signer state here, encrypted with a key from its passkey that
  never leaves the browser, so another device can take over. Versions only go up, and only
  the lease holder may write. Whoever keeps the backup could still serve an old version to
  a new device; so for real use it must not be kept by the LSP that is the other side of the
  channel. Here it is, which suits testing only.
- presence: a tenant whose page says hello is brought back (lsp_ensure_tenant) and kept while
  its page keeps calling or sending /lsp/here; when that stops for IDLE_SECONDS, or the page
  says bye (it does when it is closed or hidden), the tenant is evicted, so a payment for it is held by the LSP instead of being sent to a channel
  whose signer is gone. A tenant brought back without its signer has its channel force-closed
  after 30 s, so the page says hello only once its signer is running. Tenants
  with no channel are let wake up to NO_CHANNEL_AWAKE at once (503 busy, the page asks again), so
  free registrations cannot hold every awake slot at the LSP.

    POST /lsp/rpc    JSON-RPC body; Authorization: Bearer <tenant token> except for registration
    POST /lsp/wait   Authorization: Bearer <tenant token>, body {"since"}: {"seq", "live", "asks"} as
                     soon as the tenant's count of changes at the LSP is not `since`, or after
                     WAIT_SECONDS (tenant_events.py; `live` false when the LSP's changes are not
                     heard); `asks`: the amounts payers wait an invoice of now ([{"id", "amount"}])
    POST /lsp/hello  Authorization: Bearer <tenant token>, x-device, body {"backup_version", "page"?};
                     409 if another device signs, or if this copy is older than the backup
    POST /lsp/here   the same; only keeps a present tenant present, every 2 s from the page
    POST /lsp/bye    body {"token": ..., "device": ..., "page"?} (navigator.sendBeacon cannot set
                     headers); a bye from another page than the one greeted last is let go
    POST /lsp/backup/put  Bearer token, x-device, body {"version", "iv", "ciphertext", "owner"?, "access_hash"?}
    POST /lsp/sign   Bearer token, x-device, x-next-wait-ms?, body {"backup": <as /backup/put>, "rpc":
                     <a submit_channel_signature call>}: the backup kept, then the signature sent as
                     /rpc sends it; {"backup_version", "answer": <the /rpc answer>}, or the backup's
                     refusal with nothing sent on
    POST /lsp/backup/get  body {"tenant_id", "access"}: the latest {"version", "iv", "ciphertext"}, only with
                          the passkey's access code (its sha256 is the access_hash kept), and
                          {"in_use", "settling"}: another device signs it now, a payment is in it
    POST /lsp/close-stuck Bearer token, x-device: the LSP closes this tenant's channel by force,
                          only while a signature waits in it (its signer cannot give it); on the
                          LSP3 line also with body {"brought": true}, a channel brought from its
                          backup, which signs nothing again
    POST /lsp/backup/find body {"owner", "access"}: the tenant whose channel that wallet funds, same rule
    POST /lsp/pay-me body {"payment_hashes": [...]} (or {"payment_hash": ...}); the lab's hub pays
                     those 1 CKB invoices of this tenant, up to PAY_AT_ONCE, once the tenant is
                     away (evicted, then PAY_AFTER_AWAY seconds), so a person can ask, close the
                     page, and come back to them held and then paid. One request at a time per
                     tenant, PAY_PER_DAY payments in all, given up after PAY_WAIT_MAX.

A pay link lets anyone pay a tenant whose page is closed. The page leaves invoices here for a
few set amounts; each invoice's secret stays in the page, so only the page can take the money,
and its signer still checks that exactly that amount arrived. A payer takes one invoice and pays
it; the LSP holds the payment until the page comes back. A few invoices have no amount of their
own: one is handed out for an amount no set invoice is left for, a fraction included, from
OPEN_LEAST to OPEN_MOST, and its signer takes the payment only within those bounds.

    POST /lsp/link/put   Bearer token, x-device, body {"invoices": [...]}: this tenant's open
                         invoices for LINK_AMOUNTS (replaces the ones kept), each a string or
                         {"invoice", "sig"} (the payee's signature, handed to payers); answers {"link"}
    GET  /lsp/capacity   how many more channels the LSP's wallet can open its side of, and how many
                         openings are with the LSP now and waiting their turn; ?wallet=<lock> adds
                         what an opening from it owes, and how many of its channels are open here
                         against the most a wallet may have (WALLET_CAP): at it, can_open false
                         and `code` wallet_cap, as a further opening of it is refused; and
                         `spend_max`, the most a top-up spends (SPEND_USD at the CKB price)
    GET  /lsp/push/key   the VAPID key a page subscribes with (Web Push, webpush.py)
    POST /lsp/push/subscribe|unsubscribe|watch  Bearer token: a browser's push subscription, or a
                         payment to tell it about if the LSP holds it while its page is closed
    POST /lsp/recovery/watch  body {"account", "subscription"} or {"account", "off": true,
                         "endpoint"}, no token: tell this browser when a recovery of that wallet
                         (its id, the settings cell's type hash) is pending, once per recovery
    GET  /lsp/link/<id>  the amounts that can be paid now, whether the payee is here, how many
                         seconds ago it last was (`seen`), and whether it is told of a payment
                         that waits for it (`notified`); a link in a token (FIBER_TOKENS) offers
                         them under `token`, in its smallest unit, and none in CKB
    POST /lsp/link/<id>/take     body {"amount"}, and {"token"} for a link in a token: one
                                 invoice for that amount, kept for that
                                 payer TAKE_SECONDS: a set one, or one with no amount (`open`);
                                 an address (nginx's X-Real-IP) holds TAKES_HELD unpaid at once
    GET  /lsp/link/<id>/status?hash=<payment hash>: the payment's delivery, as the LSP records it
    POST /lsp/link/live  Bearer token, x-device, body {"ask", "invoice", "sig"}: the payee's page
                         answers an ask for an amount its link keeps no invoice for (see LIVE_WAIT),
                         with an invoice of exactly that amount, signed as the link's are
    POST /lsp/link/<id>/hub-pay  body {"payment_hash"}: the lab's hub pays a taken invoice of up
                                 to HUB_LINK_MAX, so a link can be tried without a second channel
"""
import hashlib, hmac, json, math, os, re, secrets, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import recovery_watch as rw
import tenant_events

LSP = os.environ.get('LSP_RPC', 'http://127.0.0.1:8237')
HUB = os.environ.get('HUB_RPC', 'http://127.0.0.1:8227')
# The LSP node's public key (node_info). Required for the hub and outside routes; the default is a
# placeholder that is no key.
LSP_PUBKEY = os.environ.get('LSP_PUBKEY', '02' + '00' * 32)
PORT = int(os.environ.get('GATEWAY_PORT', '8250'))
PAY_AFTER_AWAY, PAY_WAIT_MAX, PAY_AMOUNT, PAY_AT_ONCE = 5, 600, 10**8, 5
# How many 1 CKB payments the lab's hub makes in a day, for everyone together.
PAY_PER_DAY = int(os.environ.get('PAY_PER_DAY', '20'))
OPERATOR = open(os.environ.get('LSP_OPERATOR_TOKEN_FILE', '/etc/lsp-gateway/operator.token')).read().strip()
# A token with internal("store_changes") only, for the LSP's changes as they happen (/lsp/wait);
# without one, /lsp/wait says not live and pages ask on their own clock.
EVENTS_TOKEN_FILE = os.environ.get('LSP_EVENTS_TOKEN_FILE', '')
WAIT_SECONDS = 25
activity = None  # a tenant_events.Activity, once started
# The longest a signature's answer waits for the channel's next request (next_request); 0, none read.
# The LSP makes one 20 to 40 ms after a signature. At 250 ms, a busy LSP held every signature of 50
# payments across two LSPs that long and they paid 25% fewer (dev chain).
NEXT_WAIT_MAX_MS = int(os.environ.get('NEXT_WAIT_MAX_MS', '50'))
STATE = os.environ.get('GATEWAY_STATE', '/var/lib/lsp-gateway/tenants.json')
BACKUPS = os.environ.get('GATEWAY_BACKUPS', '/var/lib/lsp-gateway/backups')
LINKS = os.environ.get('GATEWAY_LINKS', os.path.join(os.path.dirname(STATE), 'links.json'))
# The amounts a pay link keeps a prepared invoice for: one per whole CKB amount.
# Whole CKB below a cell's 61 CKB minimum: what cannot be paid to a name on chain is paid here.
LINK_AMOUNTS = {ckb * 10**8 for ckb in range(1, 62)}
LINK_MAX = 136  # invoices kept per link: two of each amount, a few open ones, and room
# An invoice with no amount of its own is paid any amount from OPEN_LEAST to OPEN_MOST, the
# bounds the page gives its signer (0.01 to 60 CKB): what the set amounts cannot be.
OPEN_LEAST = 10**6
OPEN_MOST = 60 * 10**8
# Seconds an invoice must still be valid to be handed to a payer. A day: the LSP holds a payment
# for a payee who is away until 24 h pass or its invoice ends, whichever is first, and an hour
# left held some for an hour (measured on testnet).
LINK_MIN_LEFT = 86400
# An invoice handed to a payer stays theirs this long. Not shorter: 120 s was tried once
# and handed an invoice whose first payment was still held at the payee to a second payer.
TAKE_SECONDS = 900
# Anyone may take a link's invoices, so a client (the address nginx puts in X-Real-IP) holds at
# most TAKES_HELD of a link unpaid and asks for TAKES_PER_CLIENT a minute; TAKES_PER_MINUTE is
# the link's own ceiling, for everyone together. With the link's limit alone, one stranger took
# every invoice and kept the payers out.
TAKES_PER_MINUTE = 20
TAKES_PER_CLIENT = 10
TAKES_HELD = 2
# An invoice made on the spot: a payer asks a link for an amount
# it keeps no invoice for, its payee's page is here, and the page is asked for one of exactly that
# amount, signed as the link's are; the payer waits for it LIVE_WAIT seconds. Up to LIVE_MOST, the
# session's own bound on a balance, and what the payee can take in. CKB only, as a link's open ones.
LIVE_WAIT = 8
LIVE_MOST = 100_000 * 10**8
LIVE_PENDING = 4  # asks waiting at once for one payee
LIVE_LEFT_MIN = 600  # an answer must have this long left to be paid
# Reads of a link (its info and a payment's status) per client and minute: each asks the LSP.
LINK_READS_PER_MINUTE = 60


def held_said(mine, now):
    """A refusal for invoices held unpaid from one address, in words a page says in its own language
    (this gateway's English reached the payer, who may have taken none, behind an address others
    share): `code` held, and `retry_after`, the seconds until the
    first of them is free again."""
    first = min(mine.values(), default=now)
    return {'code': 'held', 'retry_after': max(1, math.ceil(TAKE_SECONDS - (now - first)))}
# A link's info says what its payee can take in, from the LSP's list of every channel: the list
# is asked for once in this many seconds, however many read links.
CHANNELS_FRESH = 5
HUB_LINK_MAX = 5 * 10**8
SIG = re.compile(r'0x[0-9a-f]{130}')  # a payee's recoverable secp256k1 signature of an invoice
CKB_RPC = os.environ.get('CKB_RPC', 'https://testnet.ckbapp.dev/')  # the node the LSP uses (ckb.rpc_url in its config)
CAPACITY_WARN = 10  # log when fewer new channels than this fit in the LSP's wallet
# Fiber holds the cells an opening's side was built from until the opening is signed, or dropped
# five minutes after it was built. Seen on testnet: one unsigned opening held the LSP's one large
# cell, and every other opening failed while the balance said nine more would fit.
OPENING_HOLD_SECONDS = 330
# Every channel opened from the app is a tenant. The cap counts tenants with a channel, which cost
# their opener CKB, and registrations of the last hour; a registration costs nothing, so a cap
# counting registrations alone could be filled by anyone and every new person refused.
MAX_TENANTS = int(os.environ.get('MAX_TENANTS', '200'))
REGISTERED_RECENT = 3600
# Thirty, not three: people at one event share one address, and three in ten minutes
# left the rest waiting a quarter of an hour.
REGISTER_PER_CLIENT = 30
REGISTER_WINDOW = 600
# The lab hub's paying routes, /lsp/pay-me and /lsp/link/<id>/hub-pay, pay test CKB to whoever asks:
# only on a gateway that says so, never by default.
LAB_HUB = os.environ.get('LAB_HUB') == '1'
IDLE_SECONDS = 6
EVICT_RETRY_SECONDS = 20
LEASE_SECONDS = 20
# '3' on the gateway of the LSP3 line (see the docstring); anything else keeps the LSP2 behaviour.
LSP_LINE = os.environ.get('LSP_LINE', '2')
REGISTRATION = {'lsp_get_tenant_registry_nonce', 'lsp_register_tenant'}
TENANT_METHODS = {
    'open_tenant_channel', 'submit_signed_funding_tx', 'get_channel_signing_status',
    'submit_channel_signature', 'get_watchtower_signing_status', 'submit_watchtower_signature',
    'settle_invoice', 'create_preimage', 'new_invoice', 'get_invoice', 'list_channels',
    'shutdown_channel', 'parse_invoice', 'send_payment', 'get_payment', 'list_payments',
    # A page whose signer took a payment in cancelled cancels the invoice, so it goes back now.
    'cancel_invoice',
    # A channel brought from its backup asks the LSP to replace its signer's per-channel state.
    'replace_channel_signer_nonces',
}

# Not on the LSP3 line: it has no such method, and a brought channel signs nothing again there.
LSP2_ONLY_METHODS = {'replace_channel_signer_nonces'}


def tenant_methods():
    return TENANT_METHODS - LSP2_ONLY_METHODS if LSP_LINE == '3' else TENANT_METHODS


def tenant_of_root(root):
    """The tenant id the LSP derives from a root signer key (fiber-types TenantId::from_root_signer_pubkey:
    ckb blake2b-256 of the domain, then the 33-byte key), or None for what is not one."""
    try:
        key = bytes.fromhex(str(root).removeprefix('0x'))
    except ValueError:
        return None
    if len(key) != 33:
        return None
    h = hashlib.blake2b(digest_size=32, person=b'ckb-default-hash')
    h.update(b'fiber-hosted-lsp-tenant-id/v1')
    h.update(key)
    return h.hexdigest()


lock = threading.Lock()
tenants = json.load(open(STATE)) if os.path.exists(STATE) else {}  # token -> tenant id
present = {}  # tenant id -> last call (monotonic seconds), while its page is here
asks = {}  # ask id -> an amount a payer waits an invoice of from a payee here (live_ask)
# A page's calls for BYE_QUIET seconds after its bye are refused until it says hello again: a call
# still on its way woke the tenant at the LSP after the bye, and a payment then went to a signer
# that was gone.
BYE_QUIET = 10
left = {}  # tenant id -> when its page said bye (monotonic seconds)
# The page each tenant was greeted from last, as the page names itself in hello and bye: on a reload
# the beacon of the page that went came after the hello of the page that came, and undid it.
# A bye from another page than this one is let go.
greeted = {}  # tenant id -> page id
leases = {}  # tenant id -> (device id, monotonic expiry): the one device whose signer runs
paying = set()  # tenants with a hub payment scheduled
evict_failing = set()  # tenants the LSP refused to evict, tried again until it does
paid_today = []  # times of hub payments, for PAY_PER_DAY
registered_at = {}  # tenant id -> when this process registered it, for the cap
registering = {}  # client -> times it registered, for REGISTER_PER_CLIENT
BACKUP_READS_PER_CLIENT = 20
backup_reads = {}  # client -> times it asked /backup/find or /backup/get in the last minute
WALLET_LOCK = re.compile(r'0x[0-9a-f]{64}:(type|data|data1|data2):0x(?:[0-9a-f]{2}){0,128}')
links = json.load(open(LINKS)) if os.path.exists(LINKS) else {}  # link id -> tenant, channel, invoices
# When each tenant's page was last here (unix seconds), kept across restarts: a payer's app asks a
# link how long ago its payee was around, and pays it in seconds only if that was recently, since
# a payment the LSP holds for a payee who does not come back within a day fails.
SEEN = os.path.join(os.path.dirname(LINKS) or '.', 'seen.json')
last_here = json.load(open(SEEN)) if os.path.exists(SEEN) else {}
seen_saved = [0.0]
takes = {}  # link id -> times invoices were taken in the last minute
asked = {}  # client -> times it asked for an invoice in the last minute
link_reads = {}  # client -> times it read a link in the last minute
# (link id, client) -> {payment hash: when taken}, the invoices a client holds unpaid. In memory
# only, so a payer's address is never written to disk.
held = {}
channels_seen = {'at': None, 'list': None}  # the LSP's channels, as last asked (channel_list)
channels_lock = threading.Lock()
# Web Push (webpush.py): a tenant's page subscribes, and when a payment for it is held while the
# page is closed, the gateway tells that browser. subs: tenant id -> subscriptions; watch:
# payment hash -> who it is for, how much, since when, and whether they were told.
PUSH = os.environ.get('GATEWAY_PUSH', os.path.join(os.path.dirname(STATE), 'push.json'))
VAPID = os.environ.get('GATEWAY_VAPID', os.path.join(os.path.dirname(STATE), 'vapid.pem'))
PUSH_SUBJECT = os.environ.get('GATEWAY_PUSH_SUBJECT', 'https://testnet.cellula.id')
# Only the browsers' push services: the gateway posts to a subscription's endpoint, and an
# endpoint anywhere else would let a tenant token make it call any address.
# Chrome's endpoints moved from fcm.googleapis.com to hosts like jmt17.google.com (a subscription
# made by headless Chromium): Google's own domain, so still a push service.
PUSH_HOSTS = rw.PUSH_HOSTS
PUSH_SUBS_MAX = 3
PUSH_WATCH_MAX = 100
# Payments watched for all tenants together. Each take of a subscribed payee's link adds one, and
# anyone may take, so the list needs a bound of its own; the oldest leave first.
PUSH_WATCH_ALL = 1000
push = json.load(open(PUSH)) if os.path.exists(PUSH) else {'subs': {}, 'watch': {}}
vapid = None  # the gateway's VAPID key, loaded at start
# The price of room to receive. An opening fee, once a tenant,
# paid inside its new channel as an invoice of the LSP's node: until it is paid the tenant may pay
# that invoice, sign, read and close, but not ask for or send any other payment. And a cap on the
# free room: the LSP's side of every tenant channel together stays under FREE_ROOM_SHARE of its
# liquidity. Both are off by default (0 and 1).
OPENING_FEE = int(round(float(os.environ.get('OPENING_FEE_CKB', '0')) * 10**8))
FREE_ROOM_SHARE = float(os.environ.get('FREE_ROOM_SHARE', '1'))
FEES = os.environ.get('GATEWAY_FEES', os.path.join(os.path.dirname(STATE), 'fees.json'))
FEE_CURRENCY = os.environ.get('FIBER_CURRENCY', 'Fibt')
FEE_INVOICE_SECONDS = 86400
FEE_CHECK_SECONDS = 2
# What waits for the fee: asking to be paid, and paying anything but the fee.
FEE_GATED = {'new_invoice', 'send_payment'}
# The opening fee in the funding (OPENING_FEE_IN_FUNDING=1): an opening of a CKB channel whose wallet
# owes the fee pays it in the funding transaction itself, an output of that many shannons to the LSP's
# own lock right after the funding cell and any cells given back (fnn's funding_fee_output), so a
# channel opens with its fee or not at all. /lsp/capacity says that lock (`opening_fee_lock`). An
# opening that owes the fee and does not pay it so, or pays another amount (neither the fee now nor
# one said to that wallet in the last FEE_QUOTE_SECONDS) or to another lock, is refused before the LSP
# builds anything; one that owes nothing may not pay it. The funding the LSP built is checked again
# before it goes back, and the fee counts as paid once that funding is on chain with the output.
# Token channels pay their fee in the token, as before. Off by default.
FEE_IN_FUNDING = os.environ.get('OPENING_FEE_IN_FUNDING', '').lower() in ('1', 'true', 'on', 'yes')
FEE_QUOTE_SECONDS = 3600
fee_quotes = {}  # wallet -> {fee: when it was said at /lsp/capacity (monotonic)}
fee_lock_seen = {'lock': None}
# The LSP's own reserve in each channel, part of its auto-accept amount but no room to receive:
# 100 CKB with the full payment hash layout (58-byte commitment args), 99 with the legacy one.
# The larger covers both: on a legacy channel the room is said one CKB short.
LSP_RESERVE = 100 * 10**8
fees = json.load(open(FEES)) if os.path.exists(FEES) else {}  # tenant id -> its opening fee
fee_checked = {}  # tenant id -> when its fee invoice was last asked about (monotonic)
# Once per wallet: a wallet that paid the opening fee once never owes it again, for a channel opened
# on any device, while its earlier one is open or after it closed. Before, only a reopening opened
# free, one per closed channel, so a second balance opened while the first was open, as on a second
# device, paid again. Known from fees.json alone: the LSP is not asked.
# And at most WALLET_CAP channels of one wallet open here at once (a phone and a computer). With the
# fee paid once, one wallet could otherwise hold every free opening at the LSP's auto-accept amount
# each, given back at close. A further opening is refused before the LSP builds it, so nothing of
# the payer's is spent or owed. The wallet is the lock an opening asks to be funded from; its
# openings the LSP built are kept in wallets.json, under an HMAC as the owners index is, and those
# from before it are known from the fee's record. Off at 0.
WALLET_CAP = int(os.environ.get('WALLET_CAP', '2'))
WALLETS = os.environ.get('GATEWAY_WALLETS', os.path.join(os.path.dirname(STATE), 'wallets.json'))
wallet_opened = json.load(open(WALLETS)) if os.path.exists(WALLETS) else {}  # tenant -> {'key', 'channel', 'funded', 'at'}
# An opening counts from its turn at the LSP until the LSP answers it, and once it is built. One the
# LSP answered without building it (refused, still building after its 30 s, or no answer) does not:
# its unsigned funding reaches the page only in an answer, so the page asks again for it, and that
# ask is counted like any other. Nor does one waiting its turn, which the LSP has not been asked for.
# Such an opening used to be counted for a minute more, its own page's /capacity included: a
# top-up the LSP could not build said "2 Fiber balances open" with 1 open.
wallet_asking = {}  # tenant -> (wallet key, monotonic seconds): an opening with the LSP now, not answered yet
# An opening built this recently counts as open when the LSP's list, asked up to CHANNELS_FRESH
# seconds before, does not show it yet.
WALLET_BUILT_FRESH = CHANNELS_FRESH + 5


# Rented room. A node pays RENT_PER_MONTH of the room it wants for each
# RENT_MONTH, as an invoice of the LSP's node (POST /lsp/rent). Once it is paid, the LSP funds that
# room for the node's next channel (set_peer_accept_funding), until the rent ends;
# then the default again, and after RENT_GRACE the channels it funded during the rent are closed,
# cooperatively. A node with no channel yet opens one with the free room and pays through it.
# Off when RENT_PER_MONTH is 0, the default.
RENT_PER_MONTH = float(os.environ.get('RENT_PER_MONTH', '0'))
RENT_ROOM_MIN = int(float(os.environ.get('RENT_ROOM_MIN_CKB', '1000')) * 10**8)
RENT_ROOM_MAX = int(float(os.environ.get('RENT_ROOM_MAX_CKB', '50000')) * 10**8)
RENT_MONTHS_MAX = 12
RENT_MONTH = int(os.environ.get('RENT_MONTH_SECONDS', str(30 * 86400)))
RENT_GRACE = int(float(os.environ.get('RENT_GRACE_DAYS', '7')) * 86400)
RENT_INVOICE_SECONDS = 3600
RENT_ASKS_PER_CLIENT = 10
RENTS = os.environ.get('GATEWAY_RENTS', os.path.join(os.path.dirname(STATE), 'rents.json'))
rents = json.load(open(RENTS)) if os.path.exists(RENTS) else {}  # payment hash -> a rental
rent_asks = {}  # client -> times it asked for a rental in the last minute
PUBKEY = re.compile(r'0[23][0-9a-f]{64}')
# Paid from outside: no released fnn reads a tenant's invoice (its trampoline
# hint is an attribute they do not know, "invoice is invalid"), so an outside node could not pay a
# wallet of this gateway. /lsp/outside gives the tenant a plain invoice for the same payment hash,
# made by EDGE (EDGE_RPC, a plain public Fiber node with a channel from the hub). An outside
# payer's payment waits
# there; the hub then pays the tenant through this LSP as trampoline, as /lsp/pay-me does, learns
# the secret and settles EDGE's invoice with it. The payment that holds and the one that pays the
# tenant are on two nodes: fnn 0.9.1 marks a node's invoice paid once any payment of its hash is
# fulfilled, its own payment out too, and then refuses the payment it holds (HoldTlcTimeout, seen on
# the hub; develop fixes it, no release has it). The hub pays first and is paid back from
# EDGE's settlement, so it pays only while the payer's payment at EDGE outlives its own by
# OUTSIDE_MARGIN_MS: a payment still under way at the tenant can only end inside that time. Off
# while EDGE_RPC is empty.
EDGE = os.environ.get('EDGE_RPC', '')
OUTSIDE = os.environ.get('GATEWAY_OUTSIDE', os.path.join(os.path.dirname(STATE), 'outside.json'))
OUTSIDE_LEAST = 10**6
OUTSIDE_MOST = int(float(os.environ.get('OUTSIDE_MOST_CKB', '200')) * 10**8)
# An outside invoice is offered for 48 h at most, never past the tenant's: a wallet's Receive codes
# last 48 h, so a P2P desk can pay its buyer up to 36 h after the order.
OUTSIDE_SECONDS = 2 * 86400
OUTSIDE_LEFT_LEAST = 600  # the tenant's invoice must have this much left
OUTSIDE_FINAL_MS = 72 * 3600 * 1000  # the least a payer's payment has left when it reaches EDGE
# The hub's payment to the tenant: its own hop's 4 h and the LSP's trampoline share with the 24 h
# at the tenant, 38.7 h; it expired 42.7 h out (a 40 h limit was refused).
OUTSIDE_OUT_LIMIT_MS = 48 * 3600 * 1000
OUTSIDE_MARGIN_MS = 4 * 3600 * 1000
OUTSIDE_FEE_LEAST = 10**6  # the hub's fee cap for a small payment (0.005 CKB seen), the operator's
# fnn asks at least 0.1% for one trampoline hop (graph.rs estimate_trampoline_fee, DEFAULT_FEE_RATE)
# and gives that hop the whole cap. A fixed 0.01 CKB refused every payment above about 10 CKB: a
# 100 CKB payment was held at EDGE.
OUTSIDE_FEE_PPM = 2000
# Open outside invoices a tenant may hold at once, and all tenants together. One unpaid holds its
# place up to 48 h now, not an hour. Each open one is one get_invoice at EDGE a turn, about 0.7 ms
# each (measured): 500 make a turn of about 0.4 s.
OUTSIDE_PER_TENANT = 10
OUTSIDE_OPEN_MAX = 500
OUTSIDE_CHECK = 2
OUTSIDE_SEND_TRIES = 3  # the hub's refusals to take a payment before the payer gets it back
OUTSIDE_KEEP = 86400  # an ended one is kept this long, then dropped
outside = json.load(open(OUTSIDE)) if os.path.exists(OUTSIDE) else {}  # payment hash -> its state
outside_lock = threading.Lock()
# The spend cap in dollars: a top-up may spend about SPEND_USD of CKB, at the
# price two exchanges agree on (within SPEND_AGREE; the higher, so the smaller cap), read every
# SPEND_PRICE_SECONDS and kept in SPEND_PRICES so a restart starts from it. /lsp/capacity says it as
# `spend_max` (shannons, down to a hundred CKB, from SPEND_FLOOR_CKB to SPEND_CEILING_CKB); one
# exchange alone, prices that disagree, or a price older than SPEND_STALE change nothing, and a page
# with no answer keeps its own. Only pages read it: the LSP refuses no funding
# for its size. Off when SPEND_USD is 0.
SPEND_USD = float(os.environ.get('SPEND_USD', '0'))
SPEND_PRICE_SECONDS = int(os.environ.get('SPEND_PRICE_SECONDS', '3600'))
SPEND_AGREE = 0.03
SPEND_STALE = 7 * 86400
SPEND_FLOOR_CKB, SPEND_CEILING_CKB = 1000, 100000
SPEND_PRICES = os.environ.get('GATEWAY_SPEND_PRICE', os.path.join(os.path.dirname(STATE), 'spend-price.json'))
spend_price = json.load(open(SPEND_PRICES)) if os.path.exists(SPEND_PRICES) else None  # {'usd', 'at', 'from'}
PRICE_SOURCES = {
    'coingecko': (os.environ.get('PRICE_URL_COINGECKO', 'https://api.coingecko.com/api/v3/simple/price?ids=nervos-network&vs_currencies=usd'),
                  lambda j: j['nervos-network']['usd']),
    'binance': (os.environ.get('PRICE_URL_BINANCE', 'https://api.binance.com/api/v3/ticker/price?symbol=CKBUSDT'), lambda j: j['price']),
}
# The opening fee and the outside cap in dollars: the CKB price moves, so what a
# person pays and the most an outside payment brings follow the dollar, not a fixed count of CKB.
# With OPENING_FEE_USD set the fee is that many dollars of CKB at the kept price (spend_price), up to a
# whole CKB, within OPENING_FEE_FLOOR_CKB and OPENING_FEE_CEILING_CKB, so a wrong price cannot ask
# an absurd fee; with no fresh price kept it is OPENING_FEE_CKB. OUTSIDE_MOST_USD does the same for
# OUTSIDE_MOST, down to a whole CKB. A fee is fixed in fees.json when it is owed, so a later price
# never changes what a tenant owes.
OPENING_FEE_USD = float(os.environ.get('OPENING_FEE_USD', '0'))
OPENING_FEE_FLOOR_CKB = float(os.environ.get('OPENING_FEE_FLOOR_CKB', '1'))
OPENING_FEE_CEILING_CKB = float(os.environ.get('OPENING_FEE_CEILING_CKB', '100000'))
OUTSIDE_MOST_USD = float(os.environ.get('OUTSIDE_MOST_USD', '0'))
OUTSIDE_MOST_FLOOR_CKB = float(os.environ.get('OUTSIDE_MOST_FLOOR_CKB', '1'))
OUTSIDE_MOST_CEILING_CKB = float(os.environ.get('OUTSIDE_MOST_CEILING_CKB', '1000000'))
# The opening fee renewed (2026-11-26: a small renewal, as names have). Off at 0, which is the fee
# owed once per wallet for ever, as before. With OPENING_FEE_RENEW_DAYS set, a wallet's paid fee
# covers that many days (a fraction is taken, so a drill runs in minutes); after them a wallet with
# a channel open here owes the renewal, once per wallet, and a wallet with none owes it as the fee
# of its next opening. The rules, each with its reason, are in the README ("The opening fee
# renewed"). The amount is OPENING_FEE_RENEW_USD at the kept price, within the opening fee's floor
# and ceiling, or OPENING_FEE_RENEW_CKB with no fresh price; each is the opening fee's when unset.
# The person is told OPENING_FEE_RENEW_NOTICE_DAYS ahead (a push, and `renewal_at` in hello) and at
# the date. OPENING_FEE_RENEW_GATE says whose new payments wait for a renewal due: `aware`, only a
# page that said `renewals` in its hello, so a page from before this is never held by something it
# cannot pay; `all`, every page, for once no such page is left.
RENEW = int(float(os.environ.get('OPENING_FEE_RENEW_DAYS') or 0) * 86400)
RENEW_NOTICE = min(int(float(os.environ.get('OPENING_FEE_RENEW_NOTICE_DAYS') or 14) * 86400), RENEW)
RENEW_USD = float(os.environ.get('OPENING_FEE_RENEW_USD') or OPENING_FEE_USD)
RENEW_FEE = int(round(float(os.environ.get('OPENING_FEE_RENEW_CKB') or os.environ.get('OPENING_FEE_CKB') or 0) * 10**8))
RENEW_GATE = os.environ.get('OPENING_FEE_RENEW_GATE') or 'aware'
RENEW_CHECK_SECONDS = int(os.environ.get('OPENING_FEE_RENEW_CHECK_SECONDS') or 600)
RENEWALS = os.environ.get('GATEWAY_RENEWALS', os.path.join(os.path.dirname(STATE), 'renewals.json'))
# wallet -> {'until': the end of what its renewals paid for, 'told', 'due_at', 'owed': {'fee', 'since',
# 'invoices': {'' or a token: {'invoice', 'hash', 'until'}}, 'tokens': {}}, 'paid': [{'at', 'fee'}]}
renewals = json.load(open(RENEWALS)) if os.path.exists(RENEWALS) else {}
renew_checked = {}  # wallet -> when its renewal invoices were last asked about (monotonic)
renew_aware = set()  # tenants whose page said `renewals` in a hello since this gateway started


def usd_in_shannons(usd, floor_ckb, ceiling_ckb, up, price, now):
    """`usd` dollars of CKB at `price` (spend_price's shape), in shannons: a whole CKB, up or down,
    within the floor and the ceiling; None when there is no fresh price."""
    if usd <= 0 or not price or now - price['at'] > SPEND_STALE or price['usd'] <= 0:
        return None
    # Rounded to a millionth first: 1.1 / 0.011 is 100.00000000000001 in floats, not 101 CKB.
    ckb = round(usd / price['usd'], 6)
    ckb = math.ceil(ckb) if up else math.floor(ckb)
    return int(max(floor_ckb, min(ceiling_ckb, ckb)) * 10**8)


def fee_on():
    """Whether an opening fee is asked at all."""
    return OPENING_FEE > 0 or OPENING_FEE_USD > 0


def opening_fee_now(now=None):
    """The opening fee in shannons now: OPENING_FEE_USD at the kept price when set and priced, else
    OPENING_FEE. Reads the price without the lock (one reference)."""
    at = int(time.time()) if now is None else now
    usd = usd_in_shannons(OPENING_FEE_USD, OPENING_FEE_FLOOR_CKB, OPENING_FEE_CEILING_CKB, True, spend_price, at)
    return OPENING_FEE if usd is None else usd


def outside_most_now(now=None):
    """The most an outside invoice may ask, in shannons: OUTSIDE_MOST_USD at the kept price when set
    and priced, else OUTSIDE_MOST."""
    at = int(time.time()) if now is None else now
    usd = usd_in_shannons(OUTSIDE_MOST_USD, OUTSIDE_MOST_FLOOR_CKB, OUTSIDE_MOST_CEILING_CKB, False, spend_price, at)
    return OUTSIDE_MOST if usd is None else usd


# The LSP's room to receive in each new tenant channel, in dollars (2026-11-24). Just before a CKB
# opening the LSP's node is told what to put into that tenant's channel (set_peer_accept_funding,
# keyed by the tenant's invoice_pubkey): ROOM_USD of CKB at the kept price, down to a whole CKB,
# within ROOM_FLOOR_CKB and ROOM_CEILING_CKB, plus LSP_RESERVE. A page that sends `x-room: pay` (a
# wallet that only pays) gets LSP_RESERVE alone when ROOM_PAY_ONLY is 1: never 0, which the node takes
# as "do not accept", and the opening hangs. A node that rents keeps its rent. With no fresh price the
# node's default (auto_accept_channel_ckb_funding_amount) holds, or ROOM_CKB when set. Off unless
# ROOM_USD or ROOM_CKB is set or ROOM_PAY_ONLY is 1. Token channels keep their own room (FIBER_TOKENS).
# 2026-11-26: a node whose default is 0 funds only the channels this gateway names, never one an
# outside node opens to it (the mainnet LSP). Then ROOM_CKB is the room while no price is kept, and
# an opening the node would fund nothing for is refused here, before anything is built or signed.
ROOM_USD = float(os.environ.get('ROOM_USD', '0'))
ROOM_FLOOR_CKB = float(os.environ.get('ROOM_FLOOR_CKB', '10'))
ROOM_CEILING_CKB = float(os.environ.get('ROOM_CEILING_CKB', '100000'))
ROOM_PAY_ONLY = os.environ.get('ROOM_PAY_ONLY', '0') == '1'
ROOM_CKB = int(float(os.environ.get('ROOM_CKB', '0')) * 10**8)


def room_on():
    """Whether the gateway sets each opening's room itself."""
    return ROOM_USD > 0 or ROOM_PAY_ONLY or ROOM_CKB > 0


def room_now(now=None):
    """ROOM_USD of CKB in shannons now, else ROOM_CKB, the reserve not counted; None when neither."""
    at = int(time.time()) if now is None else now
    usd = usd_in_shannons(ROOM_USD, ROOM_FLOOR_CKB, ROOM_CEILING_CKB, False, spend_price, at)
    return usd if usd is not None else ROOM_CKB or None


def opening_side(pay_only, default):
    """What the LSP puts into the next CKB opening: its reserve alone for a wallet that only pays,
    ROOM_USD of CKB (or ROOM_CKB) plus the reserve, else `default` (the node's own amount)."""
    if pay_only and ROOM_PAY_ONLY:
        return LSP_RESERVE
    room = room_now()
    return room + LSP_RESERVE if room else default


def pays_only(headers):
    """Whether a page asks for an opening with no room to receive (`x-room: pay`)."""
    return ROOM_PAY_ONLY and (headers.get('x-room') or '').strip().lower() == 'pay'


# Channels of a token (Fiber in tokens), by name: its type script, what one of
# it is worth in dollars, its decimals, and the room the LSP puts into each channel of it, as fnn's
# `auto_accept_channel_udt_funding_amount` says for that name. An opening of a token not named here
# is refused before the LSP builds anything; none named, no token openings at all. The opening fee
# of a token channel is the same dollars as OPENING_FEE, in the token, at the kept CKB price; once
# per wallet, whichever it was paid in. /lsp/capacity says each token's fee, room and cap.
#   FIBER_TOKENS='{"RUSD": {"code_hash": "0x...", "hash_type": "type", "args": "0x...", "usd": 1,
#                 "decimals": 8, "room": 1000000000}}'
TOKENS = json.loads(os.environ.get('FIBER_TOKENS', '{}'))
# Idle channels give their room back: a tenant channel with no
# payment in or out for IDLE_DAYS is closed, cooperatively, and the person's CKB go back to their
# wallet. IDLE_NOTICE_DAYS before, the person is told (a push, and `idle_close_at` in hello); a
# payment in that time keeps the channel. A close the tenant's signer does not sign is forced
# IDLE_FORCE_DAYS after it was asked, or after the date when it could not be asked: the person's
# share then waits in the channel's cell for their wallet to take. Channels with payments under way,
# with rented room, or of a node in IDLE_KEEP_PUBKEYS (a merchant) are left alone. Off when
# IDLE_DAYS is 0.
IDLE = int(float(os.environ.get('IDLE_DAYS', '0')) * 86400)
IDLE_NOTICE = min(int(float(os.environ.get('IDLE_NOTICE_DAYS', '7')) * 86400), IDLE)
IDLE_FORCE = int(float(os.environ.get('IDLE_FORCE_DAYS', '7')) * 86400)
IDLE_CHECK_SECONDS = int(os.environ.get('IDLE_CHECK_SECONDS', '600'))
# Forced closes asked in one round; the rest wait for the next. Each forced close comes back about
# 4 h later as a watchtower settlement that pays its fee from an LSP cell, and the LSP picks those
# cells and an opening's funding cells without a shared lock (an opening once lost its cell to a
# settlement), so a burst of settlements risks the openings around it. 5 is what
# OPENINGS_AT_ONCE keeps for openings (from a load test); 40 due at once take 8 rounds.
IDLE_FORCE_PER_ROUND = int(os.environ.get('IDLE_FORCE_PER_ROUND', '5'))
IDLE_KEEP = {p.strip().lower().removeprefix('0x') for p in os.environ.get('IDLE_KEEP_PUBKEYS', '').split(',') if p.strip()}
# The close's fee rate, shannons per KB: the one the page approves for it.
IDLE_CLOSE_FEE_RATE = '0x3e8'
# A page that says it approves the rate it is told (hello's `close_fee_rates`) gets its idle
# close at what the pool asks instead (pool_fee_rate): fixed for that close IDLE_RATE_EARLY before
# its date, or when its page is first back after, told in hello and here as `idle_close_fee_rate`,
# and asked of the LSP at that rate. At 1,000 alone a close can wait for hours in a full pool.
# Other pages keep 1,000.
IDLE_RATE_EARLY = int(os.environ.get('IDLE_RATE_EARLY_SECONDS', '600'))
POOL_FEE_RATE_LEAST, POOL_FEE_RATE_MOST = 1000, 100_000
idle_rates = set()  # tenants whose page said close_fee_rates since this gateway started
IDLES = os.environ.get('GATEWAY_IDLE', os.path.join(os.path.dirname(STATE), 'idle.json'))
idle = json.load(open(IDLES)) if os.path.exists(IDLES) else {}  # channel id -> its quiet and its close
idle_said = {}  # channel id -> what the log last said of its close, said once and not every round
idle_force_tried = {}  # channel id -> when its forced close was last asked, so a refused one goes last


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def save():
    os.makedirs(os.path.dirname(STATE), mode=0o700, exist_ok=True)
    tmp = STATE + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(tenants, f)
    os.replace(tmp, STATE)


def lsp(body, token):
    req = urllib.request.Request(LSP, json.dumps(body).encode(), {'content-type': 'application/json', 'authorization': 'Bearer ' + token})
    try:
        return json.load(urllib.request.urlopen(req, timeout=60))
    except urllib.error.HTTPError as e:
        return {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': e.code, 'message': e.read().decode(errors='replace')[:300] or e.reason}}


def operator(method, params):
    r = lsp({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [params]}, OPERATOR)
    if 'error' in r:
        raise RuntimeError(f'{method}: {r["error"]}')
    return r['result']


# One copy of the LSP's tenant list for every caller here (measured with 10,000 channels):
# each lsp_list_tenants was then 4.7 MB and about 90 ms of the LSP's service actor, and this gateway
# asked for it from a dozen places, some every 2 s for each tenant waiting. At most TENANTS_TTL
# seconds old; one ask at a time, the others wait for its answer.
TENANTS_TTL = float(os.environ.get('TENANTS_TTL_SECONDS', '15'))
tenant_list_seen = {'at': None, 'list': None, 'by_id': None}
tenant_list_lock = threading.Lock()


def tenant_list(fresh=False):
    """The LSP's tenants as lsp_list_tenants gives them, each as the earlier LSP API named it (one
    `private_channel_id`, see one_channel) with all its channels in `channel_ids`; raises as
    operator() when it cannot say."""
    with tenant_list_lock:
        now = time.monotonic()
        if fresh or tenant_list_seen['at'] is None or now - tenant_list_seen['at'] >= TENANTS_TTL:
            listed = operator('lsp_list_tenants', {})['tenants']
            if listed:
                lsp_api_seen.update(at=time.monotonic(), api='new' if 'channels' in listed[0] else 'old')
            listed = one_channel(listed)
            tenant_list_seen.update(at=time.monotonic(), list=listed, by_id={x['tenant_id']: x for x in listed})
        return tenant_list_seen['list']


# The LSP's API: 'old' is the LSP before it took upstream's multi-channel tenants (the lsp-support
# branch), 'new' after it. Here both are spoken, so the LSP can be switched under this
# gateway and a wallet built before the switch keeps working. What changed for the gateway: tenants
# list `channels` instead of one `private_channel_id`, lsp_get_invoice became get_invoice with a
# tenant_id, open_tenant_channel became open_channel_with_external_funding (same params, same
# answer), and registration signs a client request id instead of asking lsp_get_tenant_registry_nonce.
LSP_API_TTL = float(os.environ.get('LSP_API_TTL_SECONDS', '60'))
lsp_api_seen = {'at': None, 'api': None}


def lsp_api():
    """'new' or 'old': from the tenant list's shape when it was read in the last LSP_API_TTL seconds,
    else from whether lsp_get_invoice still exists (the new LSP answers a method it has no rule for
    with -32999, whatever the token)."""
    now = time.monotonic()
    if lsp_api_seen['at'] is not None and now - lsp_api_seen['at'] < LSP_API_TTL:
        return lsp_api_seen['api']
    try:
        r = lsp({'jsonrpc': '2.0', 'id': 1, 'method': 'lsp_get_invoice',
                 'params': [{'tenant_id': '00' * 32, 'payment_hash': '0x' + '00' * 32}]}, OPERATOR)
        api = 'new' if (r.get('error') or {}).get('code') == -32999 else 'old'
    except Exception as e:
        log('lsp api unknown', str(e)[:120])
        api = lsp_api_seen['api'] or 'old'
    lsp_api_seen.update(at=now, api=api)
    return api


def one_channel(listed):
    """Each tenant as the earlier LSP API listed it: `private_channel_id` and `channel_online` name one
    channel, and `channel_ids` all of them. The new LSP lists every channel bound to a tenant, closed
    ones too, in channel id order; the one named is the online one, else one the LSP has not closed,
    else the last listed. The LSP's channels are read only when a tenant has several and none online.
    The old LSP's list is given back as it came."""
    if not any('channels' in x for x in listed):
        return listed
    states = None
    out = []
    for x in listed:
        if 'channels' not in x:
            out.append(x)
            continue
        channels = x.get('channels') or []
        pick = next((c for c in channels if c.get('online')), None)
        if pick is None and len(channels) > 1:
            if states is None:
                try:
                    states = {c['channel_id']: c['state'] for c in operator('list_channels', {'include_closed': True})['channels']}
                except Exception as e:
                    log('tenant channels: states unknown', str(e)[:120])
                    states = {}
            pick = next((c for c in reversed(channels) if c['channel_id'] in states
                         and states[c['channel_id']].get('state_name') != 'Closed'), None)
        if pick is None and channels:
            pick = channels[-1]
        out.append({**x, 'private_channel_id': pick['channel_id'] if pick else None,
                    'channel_online': bool(pick and pick.get('online')),
                    'channel_ids': [c['channel_id'] for c in channels]})
    return out


def channel_ids(x):
    """Every channel of a tenant entry from tenant_list."""
    return x.get('channel_ids') or ([x['private_channel_id']] if x.get('private_channel_id') else [])


def opening_for_lsp(body):
    """A page's open_tenant_channel as the LSP takes it: the new LSP opens a tenant's channel with
    open_channel_with_external_funding, same params, and answers with the same JSON."""
    if lsp_api() == 'new':
        return {**body, 'method': 'open_channel_with_external_funding'}
    return body


def open_on_lsp(body, token):
    """The opening, sent once more when the LSP refused its method name (-32999, before running it)
    because the LSP was switched since this gateway last looked."""
    sent = opening_for_lsp(body)
    answer = lsp(sent, token)
    if (answer.get('error') or {}).get('code') == -32999:
        lsp_api_seen['at'] = None
        again = opening_for_lsp(body)
        if again['method'] != sent['method']:
            log('lsp api changed under an opening, sent again as', again['method'])
            answer = lsp(again, token)
    return answer


def tenant_info(t, need):
    """One tenant's entry, or None; asked again once when the copy lacks it or its `need` field
    (a tenant registered or given a channel since)."""
    tenant_list()
    info = tenant_list_seen['by_id'].get(t)
    if not (info or {}).get(need):
        tenant_list(fresh=True)
        info = tenant_list_seen['by_id'].get(t)
    return info


def channel_of(t):
    info = tenant_info(t, 'private_channel_id')
    return (info or {}).get('private_channel_id')


def lsp_channel(cid):
    """The LSP's side of an open channel, or None once it is closed or unknown."""
    for c in operator('list_channels', {'include_closed': False})['channels']:
        if c['channel_id'] == cid:
            return c
    return None


# A channel brought from its backup can only be closed: the copy it was brought from may be behind
# the channel's state, so no payment in it finishes again, on that device or on one that catches up
# from its copy (a phone's payment stuck after the wallet was brought to a PC). Closed as soon as
# the LSP accepts the signer's replacement of its per-channel state (replace_channel_signer_nonces):
# together with its signer while nothing is in it, by force while a payment is, or when the close
# together has not ended in CLOSE_BROUGHT_FORCE seconds. A page whose channel is stuck on a
# signature it cannot give asks for the same close by force (/lsp/close-stuck), at most once in
# STUCK_CLOSE_EVERY seconds.
CLOSE_BROUGHT_FORCE = int(os.environ.get('CLOSE_BROUGHT_FORCE', '600'))
STUCK_CLOSE_EVERY = 600
closing_brought = {}  # tenant id -> channel id, while its close together runs
stuck_closed = {}  # tenant id -> monotonic seconds of its last close by force asked by its page


def close_brought(t):
    try:
        cid = channel_of(t)
        c = cid and lsp_channel(cid)
        if not c:
            return
        # A payment still in it ends only in a close by force. One that failed and was removed on
        # both sides stays listed until a later round: closed by force for it, a phone's CKB waited
        # for the delay instead of coming back at once.
        force = any('RemoveAckConfirmed' not in (x.get('status') or {}).values() for x in c.get('pending_tlcs') or [])
        operator('shutdown_channel', {'channel_id': cid, 'force': force})
        log('brought channel closed', 'by force, a payment is in it' if force else 'together', t[:12], cid[:12])
        if not force:
            with lock:
                closing_brought[t] = cid
            timer = threading.Timer(CLOSE_BROUGHT_FORCE, close_brought_late, args=(t,))
            timer.daemon = True
            timer.start()
    except Exception as e:
        log('brought channel not closed', t[:12], str(e)[:160])


def close_brought_late(t):
    with lock:
        cid = closing_brought.pop(t, None)
    try:
        if cid and lsp_channel(cid):
            operator('shutdown_channel', {'channel_id': cid, 'force': True})
            log('brought channel closed by force, the close together did not end', t[:12], cid[:12])
    except Exception as e:
        log('brought channel not closed by force', t[:12], str(e)[:160])


def brought_terms(t):
    """For a device about to bring `t` here: whether another device signs it now (its lease), and
    whether a payment is in it, which then can only end in a close by force. None when unknown."""
    with lock:
        holder = leases.get(t)
    settling = None
    try:
        cid = channel_of(t)
        c = cid and lsp_channel(cid)
        settling = bool(c and c.get('pending_tlcs'))
    except Exception as e:
        log('brought terms unknown', t[:12], str(e)[:120])
    return {'in_use': bool(holder and holder[1] > time.monotonic()), 'settling': settling}


def close_stuck(t, token, brought=False):
    """(status, body) for a page that asks its channel closed by force: only while a signature
    waits in it, which its signer would have given if it could; or, on the LSP3 line, for a channel
    brought from its backup (`brought`), whose signer signs nothing again (the SDK's
    RestoredFromBackup), so only a close by force ends it."""
    cid = channel_of(t)
    if not cid:
        return 404, {'error': 'no channel here'}
    # Closed by force already (a brought channel, close_brought): its tenant still sees the request
    # until the close is on chain, about a minute. Said closing.
    try:
        c = lsp_channel(cid)
    except Exception:
        c = {}
    if c is None or (c and c['state']['state_name'] != 'ChannelReady'):
        return 200, {'closing': True}
    if not (brought and LSP_LINE == '3'):
        status = lsp({'jsonrpc': '2.0', 'id': 1, 'method': 'get_channel_signing_status', 'params': [{'channel_id': cid}]}, token)
        if ((status.get('result') or {}).get('status') or {}).get('type') != 'SignatureRequired':
            return 409, {'error': 'nothing waits for a signature in this channel: take it out the usual way'}
    now = time.monotonic()
    with lock:
        if now - stuck_closed.get(t, -STUCK_CLOSE_EVERY) < STUCK_CLOSE_EVERY:
            return 200, {'closing': True}
        stuck_closed[t] = now
    try:
        operator('shutdown_channel', {'channel_id': cid, 'force': True})
    except Exception as e:
        with lock:
            stuck_closed.pop(t, None)
        return 502, {'error': f'the LSP did not close it: {str(e)[:160]}'}
    log('stuck channel closed by force at its page\'s ask', t[:12], cid[:12])
    return 200, {'closing': True}


def self_payment_refusal(t, body):
    """A tenant paying an invoice of its own pay link: Fiber cannot pay itself ("allow_self_payment is
    not enabled"), and the take held a place of the link for its address, so after two the payer was
    told it had taken too many (a phone paying its own name). Refused here with a code,
    and the invoice given back to the link."""
    params = (body.get('params') or [None])[0]
    invoice = params.get('invoice') if isinstance(params, dict) else None
    if not invoice:
        return None
    link = t[:12]
    with lock:
        entry = links.get(link)
        inv = entry and entry.get('tenant') == t and next((i for i in entry['invoices'] if i.get('invoice') == invoice), None)
        if not inv:
            return None
        inv.pop('taken', None)
        for k in [k for k in held if k[0] == link]:
            held[k].pop(inv['hash'], None)
            if not held[k]:
                del held[k]
        links_save()
    log('self payment refused', link)
    return {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32010, 'message': 'self: this invoice is your own Fiber balance; pay it on chain instead'}}


def links_save():
    tmp = LINKS + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(links, f)
    os.replace(tmp, LINKS)


def push_save():
    tmp = PUSH + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(push, f)
    os.replace(tmp, PUSH)


push_endpoint_ok = rw.push_endpoint_ok


def push_watch(t, payment_hash, amount, mine=False, token=None):
    """Tell tenant `t` if this payment ends up held for it, when it subscribed. False: the payment
    is watched for another tenant, which keeps it (any tenant could name another's hash and take
    the entry). `mine`: the gateway knows the invoice is t's, one of its pay link's, so t takes
    the entry from whoever asked to watch that hash first. `token`: what it is paid in, None for CKB."""
    with lock:
        if not push['subs'].get(t):
            return True
        watch = push['watch']
        w = watch.get(payment_hash)
        if w and w['tenant'] != t and not mine:
            return False
        if not w or w['tenant'] != t:
            watch.pop(payment_hash, None)
            ours = [h for h, x in watch.items() if x['tenant'] == t]
            if len(ours) >= PUSH_WATCH_MAX:
                watch.pop(ours[0], None)
            while len(watch) >= PUSH_WATCH_ALL:
                watch.pop(next(iter(watch)))
        watch[payment_hash] = {'tenant': t, 'amount': int(amount), 'since': int(time.time()), 'told': False,
                               **({'token': token} if token else {})}
        push_save()
        return True


def tell(t, message):
    import webpush
    with lock:
        subs = list(push['subs'].get(t, []))
    for sub in subs:
        code = webpush.send(sub, message, vapid, PUSH_SUBJECT)
        log('push', t[:12], code)
        if code in (404, 410):
            with lock:
                push['subs'][t] = [s for s in push['subs'].get(t, []) if s['endpoint'] != sub['endpoint']]
                push_save()


def held_notice(h, amount, token=None):
    """The notice of a payment the LSP holds for a tenant whose page is closed (notify_held). `kind`
    and `ckb` let a page's worker say it in the wallet's language; title and body are the English.
    A payment in a token says `amount` and `unit` instead of `ckb`, which a worker would say in CKB."""
    if token and token in TOKENS:
        n = f'{amount / 10**int(TOKENS[token]["decimals"]):g}'
        return {'kind': 'held', 'title': 'A payment waits for you', 'body': f'{n} {token} is held for you. Open cellula.id to take it.',
                'amount': n, 'unit': token, 'url': '/app/fiber', 'tag': h[:18]}
    ckb = f'{amount / 10**8:g}'
    return {'kind': 'held', 'title': 'A payment waits for you', 'body': f'{ckb} CKB is held for you. Open cellula.id to take it.',
            'ckb': ckb, 'url': '/app/fiber', 'tag': h[:18]}


def idle_notice(close_at, token=None):
    """The notice of an unused Fiber balance the LSP closes at `close_at` (idle_once), the same way:
    `kind` and the date it closes, `closes`. "Fiber balance" is the wallet's word (it once said "quick
    balance"). A balance in a token says what it holds goes back."""
    when = time.strftime('%Y-%m-%d', time.gmtime(close_at))
    what = 'what it holds goes' if token else 'its CKB go'
    return {'kind': 'idle', 'title': 'Your Fiber balance has not been used',
            'body': f'It closes on {when} and {what} back to your wallet. A payment before then keeps it.', 'closes': when,
            **({'unit': token} if token else {})}


def notify_held():
    # A payment the LSP holds for a tenant whose page is closed: tell its browser once. The LSP's
    # delivery records say so without waking the tenant.
    while True:
        time.sleep(15)
        with lock:
            items = list(push['watch'].items())
        for h, w in items:
            try:
                status = delivery_status(h)
                done = status in ('succeeded', 'failed') or time.time() - w['since'] > 2 * 86400
                if not done and status == 'deferred' and not w['told'] and w['tenant'] not in present:
                    tell(w['tenant'], held_notice(h, w['amount'], w.get('token')))
                    w['told'] = True
                with lock:
                    if done:
                        push['watch'].pop(h, None)
                    elif h in push['watch']:
                        push['watch'][h]['told'] = w['told']
                    push_save()
            except Exception as e:
                log('push check failed', h[:12], str(e)[:120])


# A recovery under way, told outside the app: recovery_watch.py, shared
# with recovery-watch.py, the watcher alone for a network with no LSP.
ACCOUNT_LOCK = os.environ.get('ACCOUNT_LOCK_CODE_HASH', '')  # the account lock's code hash; the recovery watch needs it
RECOVERY_WATCH_ALL = rw.WATCH_ALL
RECOVERY_EVERY = rw.EVERY
RECOVERY_PER_CLIENT = rw.PER_CLIENT
RECOVERY_MESSAGE = rw.MESSAGE
push.setdefault('recovery', {})  # account id -> {'subs': [...], 'root': the pending root, or None, 'block'}
recovery_asked = {}
script_hash, pending_root, recovery_pending = rw.script_hash, rw.pending_root, rw.recovery_pending


def settings_cells(account):
    return rw.settings_cells(CKB_RPC, ACCOUNT_LOCK, account)


def send_push(sub, message):
    import webpush
    return webpush.send(sub, message, vapid, PUSH_SUBJECT)


# Through lambdas, so a test that swaps send_push or push_save here is heard.
recovery = rw.Watch(push['recovery'], lock, lambda: push_save(), lambda sub, message: send_push(sub, message), lambda *a: log(*a), lambda: RECOVERY_WATCH_ALL)


def recovery_look(account, cells):
    """Tell the account's browsers of a recovery pending they were not told of (recovery_watch.Watch)."""
    return recovery.look(account, cells)


def watch_recovery():
    recovery.run(settings_cells, RECOVERY_EVERY)


# The relying parties and pages a wallet's passkey answers from, for the proof that a browser is
# its holder's: older wallets use the shared domain. The testnet wallet runs on two hosts,
# wallet.testnet.cellula.id and app.testnet.cellula.id; a wallet made on the first answers on the
# second under its own relying party (WebAuthn related origins). Each list is read with its blanks
# dropped.
def names(value):
    return [v.strip() for v in value.split(',') if v.strip()]


RECOVERY_RP_IDS = names(os.environ.get('WATCH_RP_IDS', 'wallet.testnet.cellula.id,app.testnet.cellula.id,testnet.cellula.id'))
RECOVERY_ORIGINS = names(os.environ.get('WATCH_ORIGINS', 'https://wallet.testnet.cellula.id,https://app.testnet.cellula.id,https://testnet.cellula.id'))


def recovery_watch_put(account, sub, owner=False):
    return recovery.put(account, sub, owner)


def recovery_watch_off(account, endpoint):
    recovery.off(account, endpoint)


def channel_list():
    """The LSP's channels, asked for at most once in CHANNELS_FRESH seconds: anyone may read a
    link, and each read asked for every channel. A failed ask is kept as long, so readers waiting
    on a slow LSP do not each ask again. None: the LSP did not say."""
    with channels_lock:
        at = channels_seen['at']
        if at is None or time.monotonic() - at >= CHANNELS_FRESH:
            try:
                channels_seen['list'] = operator('list_channels', {})['channels']
            except Exception as e:
                log('channels not listed', str(e)[:120])
                channels_seen['list'] = None
            channels_seen['at'] = time.monotonic()
        return channels_seen['list']


def coarse_room(room, token=None, live=False):
    """`room` as a link tells it: at most the most a link pays (a set amount or an open one) in what
    it takes, or LIVE_MOST while its payee is here and asked on the spot, rounded down to two
    significant digits."""
    room = min(room, LIVE_MOST if live and token is None else max(max(link_amounts(token)), link_open(token)[1]))
    if room <= 0:
        return 0
    step = 10 ** max(len(str(room)) - 2, 0)
    return room // step * step


def live_ask(entry, amount):
    """An invoice of exactly `amount` from the payee's page, asked while the page is here: None if it
    is not, already has LIVE_PENDING asks waiting, or does not answer in LIVE_WAIT seconds."""
    t = entry['tenant']
    now = time.monotonic()
    with lock:
        for k in [k for k, a in asks.items() if now - a['at'] > LIVE_WAIT * 4]:
            del asks[k]
        if t not in present or sum(1 for a in asks.values() if a['tenant'] == t and a['invoice'] is None) >= LIVE_PENDING:
            return None
        aid = secrets.token_hex(8)
        ask = {'tenant': t, 'amount': amount, 'at': now, 'invoice': None, 'done': threading.Event()}
        asks[aid] = ask
    # The page waits at /lsp/wait: woken, it reads the ask there. A gateway that does not hear the
    # LSP's changes answers /lsp/wait at once, and the page asks every few seconds.
    if activity:
        activity.bump(t)
    ask['done'].wait(LIVE_WAIT)
    with lock:
        asks.pop(aid, None)
    return ask['invoice']


def asks_for(t):
    """The asks a payee's page has to answer now."""
    now = time.monotonic()
    with lock:
        return [{'id': k, 'amount': str(a['amount'])} for k, a in asks.items()
                if a['tenant'] == t and a['invoice'] is None and now - a['at'] < LIVE_WAIT]


def receivable(entry):
    """What the payee's channel can still take in: the LSP's balance on its side. None: unknown."""
    channels = channel_list()
    if channels is None:
        return None
    try:
        for c in channels:
            if c['channel_id'] == entry['channel']:
                return int(c['local_balance'], 16) if c['state']['state_name'] == 'ChannelReady' else 0
        return 0
    except Exception as e:
        log('receivable check failed', entry['tenant'][:12], str(e)[:120])
        return None


allowed = rw.allowed


def invoice_status(t, payment_hash):
    """The tenant's invoice as the LSP keeps it. None: not its. This wakes the tenant (the LSP
    reads it from the tenant's runtime), and a tenant awake without its signer gets payments sent
    to it instead of held: only call it while the tenant's page is here."""
    try:
        method = 'get_invoice' if lsp_api() == 'new' else 'lsp_get_invoice'
        return operator(method, {'tenant_id': t, 'payment_hash': payment_hash})['status']
    except Exception:
        return None


def delivery_status(payment_hash):
    """How the LSP is delivering a payment to its tenant, read from the LSP's own records without
    waking the tenant. None: no payment has reached the LSP for it."""
    try:
        return operator('lsp_get_payment_delivery', {'payment_hash': payment_hash}).get('status')
    except Exception:
        return None


def usable(inv, now):
    return inv['expires'] - now >= LINK_MIN_LEFT and not (inv.get('taken') and now - inv['taken'] < TAKE_SECONDS)


def hub_pay(t, payment_hash, payee, amount=PAY_AMOUNT):
    body = {'jsonrpc': '2.0', 'id': 1, 'method': 'send_payment', 'params': [{
        'target_pubkey': payee, 'amount': hex(amount), 'payment_hash': payment_hash,
        'final_tlc_expiry_delta': hex(86400000), 'tlc_expiry_limit': hex(7 * 86400000),
        'max_fee_amount': hex(10**6), 'trampoline_hops': [LSP_PUBKEY]}]}
    try:
        req = urllib.request.Request(HUB, json.dumps(body).encode(), {'content-type': 'application/json'})
        r = json.load(urllib.request.urlopen(req, timeout=60))
        log('hub pays', t[:12], payment_hash[:12], r.get('result', {}).get('status') or r.get('error'))
    except Exception as e:
        log('hub pay failed', t[:12], e)


def pay_when_away(t, payments):
    # Wait for the page to be gone and the tenant asleep, so the payments are ones the LSP holds.
    try:
        until = time.time() + PAY_WAIT_MAX
        while time.time() < until:
            time.sleep(2)
            with lock:
                here = t in present
            if here:
                continue
            try:
                tenant_list()
                asleep = tenant_list_seen['by_id'].get(t, {}).get('runtime_status') == 'cold'
            except Exception as e:
                log('pay-me check failed', t[:12], e)
                continue
            if asleep:
                time.sleep(PAY_AFTER_AWAY)
                with lock:
                    here = t in present
                if not here:
                    for payment_hash, payee in payments:
                        hub_pay(t, payment_hash, payee)
                    return
        log('pay-me gave up', t[:12], len(payments), 'payment(s)')
    finally:
        with lock:
            paying.discard(t)


def node_call(url, method, params):
    """A JSON-RPC call to one of our plain nodes (the hub, EDGE): its result, or RuntimeError."""
    body = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [params]}
    req = urllib.request.Request(url, json.dumps(body).encode(), {'content-type': 'application/json'})
    r = json.load(urllib.request.urlopen(req, timeout=60))
    if 'error' in r:
        raise RuntimeError(f'{method}: {r["error"].get("message", r["error"])}')
    return r['result']


def outside_save():
    tmp = OUTSIDE + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(outside, f)
    os.replace(tmp, OUTSIDE)


def outside_fee(amount):
    """The hub's fee cap for paying `amount` to a tenant through the LSP."""
    return max(OUTSIDE_FEE_LEAST, -(-amount * OUTSIDE_FEE_PPM // 10**6))


def outside_room(amount):
    """Why the hub cannot take `amount` in from outside and pay it to a tenant now, or None."""
    to_lsp = node_call(HUB, 'list_channels', {'pubkey': LSP_PUBKEY})['channels']
    out = sum(int(c['local_balance'], 16) for c in to_lsp if c['state']['state_name'] == 'ChannelReady')
    if out < amount + outside_fee(amount):
        return 'the LSP has no room to pass that in now'
    at_edge = node_call(EDGE, 'list_channels', {})['channels']
    inbound = sum(int(c['remote_balance'], 16) for c in at_edge if c['state']['state_name'] == 'ChannelReady')
    if inbound < amount:
        return 'no room to receive that from outside now'
    return None


def outside_invoice(t, token, payment_hash):
    """The plain invoice an outside node pays for the tenant's invoice `payment_hash`."""
    with outside_lock:
        had = outside.get(payment_hash)
        if had and had['tenant'] == t and had['state'] in ('open', 'paying', 'settled'):
            return 200, {'invoice': had['edge_invoice'], 'expires': had['expires'], 'state': had['state']}
        if had:
            return 409, {'error': 'that invoice was offered outside once already: make a new one'}
    inv = lsp({'jsonrpc': '2.0', 'id': 1, 'method': 'get_invoice', 'params': [{'payment_hash': payment_hash}]}, token)
    if 'error' in inv or inv['result'].get('status') != 'Open':
        return 400, {'error': 'not an open invoice of this tenant'}
    data = inv['result']['invoice']
    attrs = {k: v for a in data['data']['attrs'] for k, v in a.items()}
    amount = int(data.get('amount') or '0x0', 16)
    if 'udt_script' in attrs:
        return 400, {'error': 'only CKB invoices can be paid from outside for now'}
    most = outside_most_now()
    if not OUTSIDE_LEAST <= amount <= most or not PUBKEY.fullmatch(attrs.get('payee_public_key', '')):
        return 400, {'error': f'an amount from {OUTSIDE_LEAST / 10**8:g} to {most / 10**8:g} CKB'}
    now = time.time()
    made_at = int(data['data']['timestamp'], 16) / 1000
    left = made_at + int(attrs.get('expiry_time', hex(3600)), 16) - now
    if left < OUTSIDE_LEFT_LEAST:
        return 400, {'error': 'that invoice is about to expire: make a new one'}
    with outside_lock:
        mine = sum(1 for r in outside.values() if r['tenant'] == t and r['state'] in ('open', 'paying'))
        live = sum(1 for r in outside.values() if r['state'] in ('open', 'paying'))
    if mine >= OUTSIDE_PER_TENANT or live >= OUTSIDE_OPEN_MAX:
        return 429, {'error': 'too many invoices waiting to be paid from outside'}
    try:
        why = outside_room(amount)
    except Exception as e:
        log('outside room check failed', e)
        return 503, {'error': 'cannot check the room now'}
    if why:
        return 503, {'error': why}
    expires = int(now + min(left, OUTSIDE_SECONDS))
    params = {'amount': hex(amount), 'currency': FEE_CURRENCY, 'description': 'Cellula wallet', 'payment_hash': payment_hash,
              'expiry': hex(expires - int(now)), 'final_expiry_delta': hex(OUTSIDE_FINAL_MS)}
    if attrs.get('hash_algorithm') == 'sha256':
        params['hash_algorithm'] = 'sha256'
    try:
        made = node_call(EDGE, 'new_invoice', params)
    except Exception as e:
        log('outside invoice not made', t[:12], payment_hash[:12], e)
        return 502, {'error': 'the invoice could not be made'}
    record = {'tenant': t, 'amount': amount, 'payee': attrs['payee_public_key'], 'final_ms': int(attrs.get('final_htlc_minimum_expiry_delta', hex(86400000)), 16),
              'edge_invoice': made['invoice_address'], 'code': inv['result'].get('invoice_address'), 'expires': expires, 'state': 'open', 'at': now}
    with outside_lock:
        outside[payment_hash] = record
        outside_save()
    log('outside invoice', t[:12], payment_hash[:12], amount)
    return 200, {'invoice': record['edge_invoice'], 'expires': expires, 'state': 'open'}


def outside_code(payment_hash, invoice, who=''):
    """The tenant's own invoice behind one of EDGE's, for a payer on this LSP. Paid from a wallet
    here, EDGE's invoice goes out through this LSP as trampoline, and the LSP hands the payment to
    the tenant by its hash with the part meant for EDGE, which the tenant cannot read
    (InvalidOnionPayload). The wallet pays the tenant's own invoice
    instead: the same payment, by the way any two wallets here pay each other. A copy that differs
    only in letter case or spaces is the same invoice. Each answer is logged with why: a wallet on
    an older build still paid EDGE's invoice as it was, and nothing said whether it had asked."""
    same = lambda a, b: ''.join(a.split()).lower() == ''.join(b.split()).lower()
    with outside_lock:
        r = outside.get(payment_hash)
        why = ('no outside invoice of that hash' if not r else f"it is {r['state']}" if r['state'] != 'open'
               else 'made before codes were kept' if not r.get('code')
               else f'another invoice: {len(invoice)} characters for {len(r["edge_invoice"])}' if not same(r['edge_invoice'], invoice)
               else None)
        log('outside code', who[:12], payment_hash[:12], 'none: ' + why if why else
            'given' if r['edge_invoice'] == invoice else 'given, the copy differs in case or spaces')
        if why:
            return 404, {'error': 'not found'}
        return 200, {'invoice': r['code']}


def outside_held_left_ms(payment_hash):
    """How long the payer's payment for `payment_hash` has left at EDGE (ms), the least of its parts."""
    lefts = [int(x['expiry'], 16) - time.time() * 1000 for c in node_call(EDGE, 'list_channels', {})['channels']
             for x in c.get('pending_tlcs', []) if x['payment_hash'] == payment_hash and 'Inbound' in x['status']]
    return min(lefts) if lefts else None


def outside_set(r, **kw):
    """A change to an outside payment, written with it, under the lock every writer takes (a save
    beside an insert could raise mid-dump and leave "open" on disk while the hub pays)."""
    with outside_lock:
        r.update(kw)
        outside_save()


def outside_end(h, r, state, why, cancel=True):
    if cancel:
        try:
            node_call(EDGE, 'cancel_invoice', {'payment_hash': h})
        except Exception as e:
            log('outside cancel failed', h[:12], e)
    outside_set(r, state=state, ended=time.time(), why=why)
    log('outside', state, r['tenant'][:12], h[:12], why)


def outside_pay(h, r):
    """The hub pays the tenant's invoice through this LSP as trampoline, as /lsp/pay-me does. A
    call that fails is counted, never taken as the payment's end: the hub may have taken it (an
    answer lost, a timeout), and only its own get_payment says."""
    try:
        node_call(HUB, 'send_payment', {
            'target_pubkey': r['payee'], 'amount': hex(r['amount']), 'payment_hash': h,
            'final_tlc_expiry_delta': hex(r['final_ms']), 'tlc_expiry_limit': hex(OUTSIDE_OUT_LIMIT_MS),
            'max_fee_amount': hex(outside_fee(r['amount'])), 'trampoline_hops': [LSP_PUBKEY]})
        outside_set(r, taken=True)
        log('outside paying', r['tenant'][:12], h[:12])
    except Exception as e:
        outside_set(r, send_errors=r.get('send_errors', 0) + 1)
        log('outside send not taken', h[:12], r['send_errors'], e)


def outside_out(h):
    """Whether a TLC of the hub's own payment of `h` is still out, not yet removed by its peer: fnn
    fails a payment's session when a retry finds no route while an earlier attempt's TLC is out,
    and that one can still be fulfilled (seen on testnet). Removed ones linger listed
    (RemoveAckConfirmed). The outside payer's TLC that the hub forwards to EDGE has the same hash
    and stays out until EDGE settles or cancels: counting it held a failed payment for good.
    fnn names its incoming channel; the hub's own have none."""
    return any(x['payment_hash'] == h and x.get('forwarding_channel_id') is None
               and x['status'].get('Outbound') in ('LocalAnnounced', 'Committed')
               for c in node_call(HUB, 'list_channels', {})['channels'] for x in c.get('pending_tlcs', []))


def outside_step(h, r):
    """One look at an outside payment: what EDGE holds, what the hub paid, and what to do next."""
    if r['state'] == 'open':
        status = node_call(EDGE, 'get_invoice', {'payment_hash': h})['status']
        if status in ('Expired', 'Cancelled'):
            return outside_end(h, r, 'failed', status.lower(), cancel=False)
        if status == 'Open':
            if time.time() > r['expires'] + 60:
                outside_end(h, r, 'failed', 'not paid')
            return
        if status != 'Received':
            return
        left = outside_held_left_ms(h)
        if left is None or left < OUTSIDE_OUT_LIMIT_MS + OUTSIDE_MARGIN_MS:
            return outside_end(h, r, 'failed', f'the payment came with {round((left or 0) / 3600000, 1)} h left')
        # Written before the hub is asked, so a restart never asks it twice: from "paying" on, the
        # hub's own get_payment decides.
        outside_set(r, state='paying', paying=time.time())
        return outside_pay(h, r)
    if r['state'] == 'paying':
        try:
            p = node_call(HUB, 'get_payment', {'payment_hash': h})
        except RuntimeError as e:
            if 'not found' not in str(e).lower():
                raise
            # No payment of it at the hub: never asked (a restart), or the hub refused to take it.
            if r.get('send_errors', 0) >= OUTSIDE_SEND_TRIES:
                return outside_end(h, r, 'failed', f'the hub did not take the payment in {r["send_errors"]} tries')
            log('outside asking the hub', h[:12], r.get('send_errors', 0))
            return outside_pay(h, r)
        if p.get('payment_preimage'):
            try:
                node_call(EDGE, 'settle_invoice', {'payment_hash': h, 'payment_preimage': p['payment_preimage']})
            except RuntimeError as e:
                # Settled by an earlier turn whose answer was lost (fnn 0.9.1 says "Invoice is
                # already paid", seen on the hub); anything else is asked again.
                if 'already paid' not in str(e).lower():
                    log('OUTSIDE NOT SETTLED: the hub paid, EDGE still holds', h[:12], e)
                    raise
            outside_set(r, state='settled', ended=time.time(), fee=p.get('fee'))
            log('outside settled', r['tenant'][:12], h[:12], r['amount'])
        elif p['status'] == 'Failed':
            if outside_out(h):
                return
            # Refused before it was taken (a route the hub could not build): fnn keeps that as a
            # Failed payment, not as none, so it is asked again like a refusal above.
            if not r.get('taken') and r.get('send_errors', 0) < OUTSIDE_SEND_TRIES:
                log('outside asking the hub', h[:12], r.get('send_errors', 0))
                return outside_pay(h, r)
            outside_end(h, r, 'failed', f'the tenant was not paid: {p.get("failed_error")}')


def watch_outside():
    while True:
        time.sleep(OUTSIDE_CHECK)
        with outside_lock:
            items = list(outside.items())
        for h, r in items:
            if r['state'] in ('settled', 'failed'):
                if time.time() - r.get('ended', r['at']) > OUTSIDE_KEEP:
                    with outside_lock:
                        outside.pop(h, None)
                        outside_save()
                continue
            try:
                outside_step(h, r)
            except Exception as e:
                log('outside check failed', h[:12], e)


def said_bye(t):
    """Whether the page of `t` said bye in the last BYE_QUIET seconds and has not said hello since."""
    with lock:
        return t not in present and time.monotonic() - left.get(t, -BYE_QUIET) < BYE_QUIET


def evict_if_left(t, started):
    """Put `t` to sleep again if its page said bye since `started`: a call that was with the LSP
    then may have woken the tenant after the bye's eviction, and a payment would go to a signer
    that is gone. True if its page left."""
    with lock:
        left_since = left.get(t, -BYE_QUIET) >= started
    if left_since:
        try:
            operator('lsp_evict_tenant', {'tenant_id': t})
            log('evicted again after a call that outlived its bye', t[:12])
        except Exception as e:
            log('evict after bye failed, trying again', t[:12], str(e)[:120])
            evict_failing.add(t)
            evict_later(t)
    return left_since


def lease(t, device, release=False):
    """Hold, renew or release the tenant's signer lease for this device. False: another has it."""
    now = time.monotonic()
    with lock:
        holder = leases.get(t)
        if holder and holder[0] != device and holder[1] > now:
            return False
        if release:
            leases.pop(t, None)
        else:
            leases[t] = (device, now + LEASE_SECONDS)
        return True


def backup_path(t):
    if not (len(t) == 64 and all(c in '0123456789abcdef' for c in t)):
        raise ValueError('bad tenant id')
    return os.path.join(BACKUPS, t + '.json')


def is_hash(x):
    return isinstance(x, str) and len(x) == 66 and x.startswith('0x') and all(c in '0123456789abcdef' for c in x[2:])


def owner_secret():
    # The wallet index is kept under an HMAC with this secret: a copy of owners.json
    # alone does not say which wallet has a channel here.
    p = os.path.join(BACKUPS, 'owner.secret')
    if not os.path.exists(p):
        os.makedirs(BACKUPS, mode=0o700, exist_ok=True)
        with os.fdopen(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
            f.write(os.urandom(32))
    with open(p, 'rb') as f:
        return f.read()


def owner_key(owner):
    return hmac.new(owner_secret(), owner.encode(), hashlib.sha256).hexdigest()


def access_ok(saved, access):
    """Whether `access` (hex, 32 bytes) is the code whose hash the backup was kept with. The page
    derives it from the passkey's PRF output beside the backup key, so only someone who used the
    passkey has it. A backup kept before access codes has none and is not handed out."""
    want = saved.get('access_hash') if saved else None
    if not want or not (isinstance(access, str) and len(access) == 64 and all(c in '0123456789abcdef' for c in access)):
        return False
    return hmac.compare_digest(hashlib.sha256(bytes.fromhex(access)).hexdigest(), want)


def owners_load():
    p = os.path.join(BACKUPS, 'owners.json')
    owners = json.load(open(p)) if os.path.exists(p) else {}
    # Entries written before the HMAC carry the wallet's hash itself: move them under the HMAC.
    if any(is_hash(k) for k in owners):
        owners = {(owner_key(k) if is_hash(k) else k): t for k, t in owners.items()}
        owners_save(owners)
    return owners


def owners_save(owners):
    tmp = os.path.join(BACKUPS, 'owners.json.tmp')
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(owners, f)
    os.replace(tmp, os.path.join(BACKUPS, 'owners.json'))


def backup_load(t):
    p = backup_path(t)
    return json.load(open(p)) if os.path.exists(p) else None


# A wallet's channels in the index, newest first. It once kept one, the last to back up: on a phone
# a channel taken out there kept backing up and hid the one open on a PC.
OWNER_KEEP = 8
# Keys in the index at most. Each backup filed under an owner it had not used added one, and the
# whole file is written each time.
OWNERS_MAX = 5000


def owners_trim(owners, keep):
    """Past OWNERS_MAX, drop the keys whose channels backed up longest ago, down to nine tenths of
    it, so the next ones in do not trim again; `keep` stays. When each backup was written is read
    from the file's time, not by loading every backup, as this runs under the lock."""
    if len(owners) <= OWNERS_MAX:
        return
    updated = {}
    for name in os.listdir(BACKUPS):
        t = name[:-5]
        if name.endswith('.json') and len(t) == 64:
            try:
                updated[t] = os.path.getmtime(os.path.join(BACKUPS, name))
            except OSError:
                pass
    last = lambda k: max([updated.get(x, 0) for x in owner_tenants(owners, k)] or [0])
    for k in sorted((k for k in owners if k != keep), key=last)[:len(owners) - OWNERS_MAX * 9 // 10]:
        del owners[k]


def index_key(owner, access_hash):
    """Where a wallet's channels are filed: its owner with the hash of the passkey's access code.
    The owner alone is public (it comes from the wallet's lock hash), and under it any tenant could
    file backups until the wallet's own fell out of the index; the code's
    hash is kept by the gateway only, so nobody else can file under this one."""
    return owner_key(owner + ':' + access_hash)


def owner_tenants(owners, k):
    v = owners.get(k)
    return [v] if isinstance(v, str) else list(v or [])


def tenants_counted(live, now):
    """The tenants the cap counts: this gateway's with a channel, and those it registered lately.
    Without word from the LSP, every tenant it knows."""
    mine = set(tenants.values())
    if live is None:
        return len(mine)
    recent = {t for t, at in registered_at.items() if now - at < REGISTERED_RECENT}
    return len((live & mine) | recent)


def live_tenants():
    """Tenants whose channel is open, or closed with their share still to settle; None when the
    LSP cannot say."""
    try:
        states = {c['channel_id']: c['state'] for c in operator('list_channels', {'include_closed': True})['channels']}
        live = set()
        for x in tenant_list():
            for cid in channel_ids(x):
                st = states.get(cid)
                if st and (st.get('state_name') != 'Closed' or 'WAITING_ONCHAIN_SETTLEMENT' in (st.get('state_flags') or '')):
                    live.add(x['tenant_id'])
        return live
    except Exception as e:
        log('live tenants unknown', str(e)[:120])
        return None


def wallet_tenants(owner, access):
    """The channels a wallet kept with this access code, newest first: those the index names, and,
    once one of them answers to the code, the others kept with the same code (an older index
    named only the last)."""
    if not (isinstance(access, str) and len(access) == 64 and all(c in '0123456789abcdef' for c in access)):
        return []
    owners = owners_load()
    filed = index_key(owner, hashlib.sha256(bytes.fromhex(access)).hexdigest())
    # Under the owner and its code first; under the owner alone as an older gateway filed it, until
    # each device backs up again.
    listed = list(dict.fromkeys(owner_tenants(owners, filed) + owner_tenants(owners, owner_key(owner))))
    mine = [t for t in listed if access_ok(backup_load(t), access)]
    if not mine:
        return []
    want = backup_load(mine[0])['access_hash']
    more = []
    for name in os.listdir(BACKUPS):
        t = name[:-5]
        if name.endswith('.json') and len(t) == 64 and t not in mine:
            saved = backup_load(t)
            if saved and saved.get('access_hash') == want:
                more.append((saved.get('updated', 0), t))
    return mine + [t for _, t in sorted(more, reverse=True)]


def mark_here(t):
    # Called with the lock held. Written to disk at most once a minute.
    now = time.time()
    last_here[t] = now
    if now - seen_saved[0] > 60:
        seen_saved[0] = now
        tmp = SEEN + '.tmp'
        try:
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
                json.dump(last_here, f)
            os.replace(tmp, SEEN)
        except OSError as e:
            log('seen not saved', str(e)[:80])


def touch(t):
    # Any call made with a tenant's token wakes the tenant at the LSP, hello or not, so any
    # call counts as presence, and the idle rule puts the tenant back to sleep after.
    with lock:
        present[t] = time.monotonic()
        mark_here(t)


def seen(t):
    with lock:
        if t in present:
            present[t] = time.monotonic()
            mark_here(t)


def evict_later(t):
    # The LSP refuses to evict a busy tenant (an opening or a delivery in progress). A tenant left
    # awake without its signer can be force-closed when a payment reaches it, so try again in
    # EVICT_RETRY_SECONDS unless the page comes back first.
    with lock:
        present[t] = time.monotonic() - IDLE_SECONDS + EVICT_RETRY_SECONDS


def evict_idle():
    while True:
        time.sleep(2)
        now = time.monotonic()
        with lock:
            gone = [t for t, seen in present.items() if now - seen > IDLE_SECONDS]
            for t in gone:
                present.pop(t, None)
        for t in gone:
            try:
                operator('lsp_evict_tenant', {'tenant_id': t})
                evict_failing.discard(t)
                log('evicted (idle)', t[:12])
            except Exception as e:
                if t not in evict_failing:
                    log('evict failed, trying again', t[:12], str(e)[:160])
                evict_failing.add(t)
                evict_later(t)


def evict_stray():
    # A tenant can be woken without its page (any call that reads its runtime does it), and an
    # awake tenant gets payments sent to it instead of held. Put this gateway's awake tenants that
    # have no page here back to sleep; the idle rule then retries those the LSP refuses.
    while True:
        time.sleep(30)
        try:
            awake = {x['tenant_id'] for x in tenant_list() if x['runtime_status'] != 'cold'}
        except Exception as e:
            log('stray check failed', str(e)[:120])
            continue
        with lock:
            stray = (awake & set(tenants.values())) - set(present)
            for t in stray:
                present[t] = time.monotonic() - IDLE_SECONDS - 1
        for t in stray:
            log('awake without its page', t[:12])


# Openings the LSP builds at once (from a load test): 25 at once queued its channel
# actors 15 to 96 s each and every one timed out; 8 at once took three minutes one run and seven the
# next; 5 at a time opened 23 of 25. The rest wait their turn, first come first served, told how
# many are ahead; a waiter that stops asking for a minute loses its place.
# The LSP answers an opening after 30 s even while it is still building it, and the same request
# again gets that opening. Such a tenant keeps its turn for its retry: in a load test with 50 at
# once, each build took about 60 s, every retry went to the back of the line and came after the
# LSP had dropped the opening, and the freed turns let more builds in at once.
# From the env: with 500 openings at once on a test LSP, payments on channels
# already open waited behind them (pairs p50 90 s, 45 of 101 past 180 s, against 14 s once the
# openings were done), and fewer at once may keep them quick; the queue says the minutes left.
OPENINGS_AT_ONCE = int(os.environ.get('OPENINGS_AT_ONCE', '5'))
WAITER_GONE = 60
opening_now = set()  # tenants whose open_tenant_channel is with the LSP now
still_building = {}  # tenant -> when the LSP answered it was still building (monotonic seconds)
waiting = {}  # tenant -> [first asked, last asked] (monotonic seconds)


def building_on(answer):
    """Whether the LSP gave up waiting on an opening it is still building."""
    message = ((answer or {}).get('error') or {}).get('message', '')
    return 'tenant opening interrupted' in message and 'timeout' in message


def openings_now():
    """Openings with the LSP now, a kept turn counted until it lapses."""
    now = time.monotonic()
    with lock:
        for w in [w for w, since in still_building.items() if now - since > WAITER_GONE]:
            del still_building[w]
        return len(opening_now) + len(still_building)


def turn_of(t):
    """None when `t` may open now (its slot taken), else how many are ahead of it."""
    now = time.monotonic()
    with lock:
        for w in [w for w, (_, last) in waiting.items() if now - last > WAITER_GONE]:
            del waiting[w]
        for w in [w for w, since in still_building.items() if now - since > WAITER_GONE]:
            del still_building[w]
        if still_building.pop(t, None) is not None:
            waiting.pop(t, None)
            opening_now.add(t)
            return None
        first = waiting.get(t, [now, now])[0]
        waiting[t] = [first, now]
        line = sorted(waiting, key=lambda w: waiting[w][0])
        free = OPENINGS_AT_ONCE - len(opening_now) - len(still_building)
        if t in opening_now or line.index(t) < free:
            waiting.pop(t, None)
            opening_now.add(t)
            return None
        return line.index(t) - max(free, 0) + 1


capacity = {'fits': None, 'checked': 0}
# Openings the LSP has built its side of, by tenant, until signed or dropped.
building = {}
# Openings of a token submitted, by tenant: (token, wall seconds when). Their funding spent the LSP's
# cell of it, and its change is not counted until a capacity read made a while after (token_in_flight).
token_submitted = {}
TOKEN_SEEN_AFTER = int(os.environ.get('TOKEN_SEEN_AFTER', '30'))

# A tenant with no channel holds an awake slot at the LSP like any other (its max_active_tenants),
# and a page that keeps calling keeps its tenant awake. Registrations are free, so
# without a bound a few of them could hold every slot and tenants with a channel could not wake to
# sign. Those without a channel are let wake up to NO_CHANNEL_AWAKE at
# once; one already awake, one with a channel and one whose opening is with the LSP always may.
NO_CHANNEL_AWAKE = int(os.environ.get('NO_CHANNEL_AWAKE', '32'))
LIVE_FOR = 15
live_seen = {'at': -LIVE_FOR, 'live': None}


def live_lately():
    """live_tenants(), asked at most every LIVE_FOR seconds."""
    now = time.monotonic()
    if now - live_seen['at'] >= LIVE_FOR:
        live_seen['live'] = live_tenants()
        live_seen['at'] = now
    return live_seen['live']


def may_wake(t):
    with lock:
        if t in present or t in opening_now or t in still_building or t in building:
            return True
    live = live_lately()
    if live is None or t in live:
        return True
    with lock:
        return sum(1 for x in present if x not in live) < NO_CHANNEL_AWAKE


# A tenant whose channel the LSP has never known keeps a small copy here, and only for its first
# UNFUNDED_KEEP seconds, after which the copy goes: registrations are free, and each could keep a
# megabyte for ever. A fresh signer's state sealed was 66,580 characters on testnet (2026-12-14),
# over the 64 KiB kept before, so a wallet whose backup goes before its first opening could not
# open at all. Openings under way and tenants with a channel, open or closed, are not limited.
UNFUNDED_BACKUP_MAX = 256 * 1024
UNFUNDED_KEEP = 2 * 3600
funded_seen = {'at': -60.0, 'funded': None}


def funded_tenants():
    """Tenants whose channel the LSP knows, open or closed; None when it cannot say. Asked at most
    once a minute."""
    now = time.monotonic()
    if now - funded_seen['at'] >= 60:
        try:
            known = {c['channel_id'] for c in operator('list_channels', {'include_closed': True})['channels']}
            funded_seen['funded'] = {x['tenant_id'] for x in tenant_list()
                                     if any(cid in known for cid in channel_ids(x))}
        except Exception as e:
            log('funded tenants unknown', str(e)[:120])
            funded_seen['funded'] = None
        funded_seen['at'] = now
    return funded_seen['funded']


def opening_under_way(t):
    with lock:
        return t in building or t in opening_now or t in still_building


def keep_terms(t, size, saved):
    """Whether `t` may keep a copy of `size` characters here (`saved`, its copy kept now), and
    whether it has had an opening or a channel, which its copy then says for good ('opened'). A
    copy kept before this rule says nothing and is treated as one that has: the LSP forgets the
    channel of an aborted funding, and such a copy may be the only one left (F5)."""
    had = (saved or {}).get('opened', saved is not None) or opening_under_way(t)
    funded = funded_tenants()
    if funded is not None and t in funded:
        had = True
    if had or funded is None:
        return True, had
    created = (saved or {}).get('created', time.time())
    return size <= UNFUNDED_BACKUP_MAX and time.time() - created < UNFUNDED_KEEP, False


def prune_unfunded_once():
    """Remove the copies that say their tenant never had an opening, past UNFUNDED_KEEP, unless the
    LSP knows a channel of it now."""
    funded = funded_tenants()
    if funded is None or not os.path.isdir(BACKUPS):
        return []
    gone = []
    with lock:
        for name in os.listdir(BACKUPS):
            t = name[:-5]
            if not (name.endswith('.json') and len(t) == 64) or t in funded:
                continue
            if t in building or t in opening_now or t in still_building:
                continue
            try:
                saved = backup_load(t) or {}
                if saved.get('opened', True) or time.time() - saved.get('created', time.time()) < UNFUNDED_KEEP:
                    continue
                os.remove(backup_path(t))
                gone.append(t)
            except (OSError, ValueError):
                pass
        if gone:
            owners = owners_load()
            for k in list(owners):
                rest = [x for x in owner_tenants(owners, k) if x not in gone]
                if rest:
                    owners[k] = rest
                else:
                    del owners[k]
            owners_save(owners)
    if gone:
        log('copies of tenants that never had a channel removed:', len(gone))
    return gone


def prune_unfunded():
    while True:
        time.sleep(600)
        try:
            prune_unfunded_once()
        except Exception as e:
            log('unfunded prune failed', str(e)[:120])


def fees_save():
    tmp = FEES + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(fees, f)
    os.replace(tmp, FEES)


def ckb_call(method, params):
    req = urllib.request.Request(CKB_RPC, json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode(),
                                 {'content-type': 'application/json', 'user-agent': 'cellula-lsp-gateway'})
    return json.load(urllib.request.urlopen(req, timeout=20)).get('result')


def funding_wallet(body):
    """The wallet a signed funding transaction spends from: the lock of its first input, as
    `code_hash:hash_type:args`. None when it cannot be read."""
    try:
        params = body.get('params')
        first = params[0] if isinstance(params, list) and params and isinstance(params[0], dict) else {}
        out = ((first.get('signed_funding_tx') or {}).get('inputs') or [{}])[0].get('previous_output') or {}
        prev = ckb_call('get_transaction', [out['tx_hash']])
        lock = prev['transaction']['outputs'][int(out['index'], 16)]['lock']
        return f"{lock['code_hash']}:{lock['hash_type']}:{lock['args']}"
    except Exception as e:
        log('funding wallet unknown', str(e)[:120])
        return None


def token_named(script):
    """The name in TOKENS of the token `script` (as JSON-RPC writes a script) is, or None."""
    if not isinstance(script, dict):
        return None
    for name, tk in TOKENS.items():
        if all(str(script.get(k, '')).lower() == str(tk.get(k, '')).lower() for k in ('code_hash', 'hash_type', 'args')):
            return name
    return None


def token_script(name):
    """`name`'s type script, as JSON-RPC writes it."""
    return {k: TOKENS[name][k] for k in ('code_hash', 'hash_type', 'args')}


def opening_token(body):
    """The token an opening asks its channel to hold: None for CKB, its name in TOKENS, or '' for a
    token not named there."""
    params = body.get('params')
    first = params[0] if isinstance(params, list) and params and isinstance(params[0], dict) else {}
    script = first.get('funding_udt_type_script')
    if not script:
        return None
    return token_named(script) or ''


def token_fee(name, usd=None, ckb=None):
    """OPENING_FEE's dollars in `name`, in its smallest unit, rounded up to a cent of it, at the kept
    CKB price; None while no fresh price is kept. Reads the price without the lock (one reference),
    so it may be called with the lock held. `usd` and `ckb`: another fee's (the renewal's)."""
    tk = TOKENS[name]
    usd, ckb = OPENING_FEE_USD if usd is None else usd, OPENING_FEE if ckb is None else ckb
    if usd > 0:
        # A fee set in dollars needs no CKB price for a token priced in dollars.
        units = math.ceil(round(usd / tk['usd'] * 10**tk['decimals'], 6))
        cent = 10**max(0, tk['decimals'] - 2)
        return -(-units // cent) * cent
    price = spend_price
    if not price or int(time.time()) - price['at'] > SPEND_STALE:
        return None
    units = math.ceil(ckb * price['usd'] / tk['usd'] * 10**tk['decimals'] / 10**8)
    cent = 10**max(0, tk['decimals'] - 2)
    return -(-units // cent) * cent


def token_spend_max(name):
    """SPEND_USD in `name`, in its smallest unit: the most a top-up of it spends; None while the cap
    is off. A dollar token needs no price."""
    if SPEND_USD <= 0:
        return None
    tk = TOKENS[name]
    return int(SPEND_USD / tk['usd'] * 10**tk['decimals'])


# A pay link in a token offers each whole unit of it up to its link_most (FIBER_TOKENS), this many
# when unsaid, as a link in CKB offers each whole CKB up to 61 (every name takes what its owner's
# Fiber balance holds).
TOKEN_LINK_MOST = 25


def link_most(name):
    return int(TOKENS[name].get('link_most', TOKEN_LINK_MOST))


def link_amounts(token):
    """The set amounts a pay link offers, in the smallest unit of what it takes: whole CKB from 1 to
    61 (LINK_AMOUNTS) for None, each whole unit of a token from 1 to its link_most."""
    if token is None:
        return LINK_AMOUNTS
    one = 10**int(TOKENS[token]['decimals'])
    return {k * one for k in range(1, link_most(token) + 1)}


def link_open(token):
    """The bounds (least, most) of a pay link's open invoices: 0.01 to 60 CKB, or a hundredth of a
    token (its smallest unit, with fewer than two decimals) to its link_most."""
    if token is None:
        return OPEN_LEAST, OPEN_MOST
    one = 10**int(TOKENS[token]['decimals'])
    return max(1, one // 100), link_most(token) * one


def script_unpacked(packed):
    """A molecule-packed Script (an invoice's udt_script attribute) as JSON-RPC writes one; None when
    it does not read as one."""
    try:
        b = bytes.fromhex(packed[2:] if packed.startswith('0x') else packed)
        offsets = [int.from_bytes(b[i:i + 4], 'little') for i in (0, 4, 8, 12)]
        if offsets != [len(b), 16, 48, 49]:
            return None
        hash_type = {0: 'data', 1: 'type', 2: 'data1', 4: 'data2'}.get(b[48])
        n = int.from_bytes(b[49:53], 'little')
        if hash_type is None or 53 + n != len(b):
            return None
        return {'code_hash': '0x' + b[16:48].hex(), 'hash_type': hash_type, 'args': '0x' + b[53:].hex()}
    except (ValueError, AttributeError, IndexError):
        return None


def invoice_token(attrs):
    """What an invoice (its parsed attributes) asks for: None for CKB, its token's name in TOKENS, or ''
    for a token not named there."""
    packed = attrs.get('udt_script')
    if not packed:
        return None
    return token_named(script_unpacked(packed)) or ''


def channel_token(channel):
    """What channel `channel` holds, from the LSP's list: None for CKB, its token's name, '' for one
    not named here, or False when the LSP cannot say."""
    channels = channel_list()
    if channels is None:
        return False
    for c in channels:
        if c['channel_id'] == channel:
            script = c.get('funding_udt_type_script')
            return None if not script else (token_named(script) or '')
    return False


def token_refusal(t, body):
    """The answer to an opening of a token this gateway does not open, or of one whose fee its wallet
    owes and no price can say now, or None when it may go on (CKB openings always)."""
    name = opening_token(body)
    if name is None:
        return None
    if name == '':
        log('opening refused, a token not opened here', t[:12])
        return {'jsonrpc': '2.0', 'id': body.get('id'),
                'error': {'code': -32010, 'message': 'token_unknown: this LSP opens no Fiber balance of that token'}}
    wallet = opening_wallet(body)
    if fee_on() and not (wallet and opens_free_after(wallet)) and token_fee(name) is None:
        log('opening refused, no price for the fee in', name, t[:12])
        return {'jsonrpc': '2.0', 'id': body.get('id'),
                'error': {'code': -32011, 'message': f'token_fee_unknown: the opening fee in {name} cannot be priced just now; try again later'}}
    return None


def fee_owed(t, wallet=None, token=None, token_fee_units=None, in_funding=None):
    """Record that `t` owes the opening fee, once an opening of it is funded while a fee is asked.
    A tenant that opened before the fee owes nothing, and none owes it twice. `wallet`, the one
    the opening was funded from, finds whether it paid the fee before (fee_waiver). A channel of
    `token` owes it in that token, `token_fee_units` as priced at its opening. `in_funding`, the fee
    paid in the funding (OPENING_FEE_IN_FUNDING): {'fee', 'tx', 'index', 'lock'}, paid once that funding
    is on chain (fee_in_funding_check), never by an invoice."""
    if not fee_on():
        return
    fee = opening_fee_now()
    kind = {}
    with lock:
        if t in fees:
            return
        if in_funding:
            fees[t] = {'fee': in_funding['fee'], 'since': int(time.time()), 'paid': None, 'wallet': wallet,
                       'in_funding': {k: in_funding[k] for k in ('tx', 'index', 'lock')},
                       **({'kind': 'renewal'} if wallet and renew_lapsed(wallet) else {})}
            fees_save()
            log('opening fee in its funding', t[:12], in_funding['fee'] / 10**8, 'CKB', in_funding['tx'][:12])
            return
        if wallet and renew_lapsed(wallet):
            # Its cover ran out (OPENING_FEE_RENEW_DAYS): this opening owes the renewal as its fee,
            # at the CKB already fixed for it when one is owed.
            fee, kind = renew_owed_fee(wallet), {'kind': 'renewal'}
            token_fee_units = renew_token_fee(token) if token else None
        fees[t] = {'fee': fee, 'since': int(time.time()), 'paid': None, 'wallet': wallet, **kind,
                   **({'token': token, 'token_fee': token_fee_units} if token else {})}
        fees_save()
    log('renewal owed at an opening' if kind else 'opening fee owed', t[:12], fee / 10**8, 'CKB',
        *([f'in {token}', token_fee_units] if token else []))


def fee_token_said(t):
    """What hello and /lsp/fee add for a fee owed in a token: its name and amount; nothing else."""
    with lock:
        e = fees.get(t) or {}
        # A fee that is its wallet's renewal says so (`fee_kind`), so a page can name it.
        kind = {'fee_kind': e['kind']} if e.get('kind') and not e.get('paid') else {}
        if e.get('paid') or not e.get('token'):
            return kind
        return {'fee_token': e['token'], 'fee_due_token': e.get('token_fee'), **kind}


def fee_waiver(t):
    """The tenant whose paid fee lets `t` open for free: one of the same wallet whose fee was paid or
    itself waived, its channel open or closed. None when there is none."""
    with lock:
        e = fees.get(t) or {}
        wallet = e.get('wallet')
        if not wallet or e.get('paid') or e.get('hash'):
            return None
    return opens_free_after(wallet, t)


def opens_free_after(wallet, t=None):
    """The tenant of `wallet`, other than `t`, whose paid fee lets every later opening of it in for
    free (fee_waiver's rule): the first one recorded. None when the wallet never paid it. A fee paid in
    a funding counts once that funding is on chain (fee_in_funding_check)."""
    with lock:
        pending = [u for u, f in fees.items() if u != t and f.get('wallet') == wallet and f.get('in_funding') and not f.get('paid')]
    for u in pending:
        fee_in_funding_check(u)
    with lock:
        if renew_lapsed(wallet):
            return None
        return next((u for u, f in fees.items() if u != t and f.get('wallet') == wallet and f.get('paid')), None)


def opening_fee_for(wallet):
    """What an opening funded from `wallet` (a lock as funding_wallet writes it) will owe, so a page
    asking before it tops up puts the fee on top only when it is due: nothing when the wallet paid it
    before (opens_free_after's rule), else the fee."""
    if not fee_on():
        return 0
    with lock:
        if renew_lapsed(wallet):
            return renew_owed_fee(wallet)
    return 0 if opens_free_after(wallet) else opening_fee_now()


def fee_waive(t):
    """Waive `t`'s fee when its wallet paid it before (fee_waiver), only before its invoice is made:
    one made may be paid. True when waived."""
    with lock:
        e = fees.get(t)
        if not e or e.get('paid') or e.get('hash') or e.get('in_funding'):
            return False
    u = fee_waiver(t)
    if not u:
        return False
    with lock:
        if e.get('paid') or e.get('hash'):
            return False
        e.update(paid=int(time.time()), waived_by=u)
        fees_save()
    log('opening fee waived, paid before by', u[:12], 'for', t[:12])
    return True


def fee_due(t):
    """What `t` still owes, in shannons: 0 once paid, or when it owes nothing. Its invoice is asked
    about at most every FEE_CHECK_SECONDS."""
    if fee_waive(t):
        return 0
    with lock:
        e = fees.get(t)
        pending = bool(e and e.get('in_funding') and not e.get('paid'))
    if pending:
        # Paid in its funding: nothing to pay by an invoice, whether that funding is on chain yet or not.
        fee_in_funding_check(t)
        return 0
    with lock:
        e = fees.get(t)
        if not e or e.get('paid'):
            return 0
        h, fee = e.get('hash'), e['fee']
        ask = bool(h) and time.monotonic() - fee_checked.get(t, -FEE_CHECK_SECONDS) >= FEE_CHECK_SECONDS
        if ask:
            fee_checked[t] = time.monotonic()
    if ask:
        try:
            if operator('get_invoice', {'payment_hash': h}).get('status') == 'Paid':
                with lock:
                    # What the wallet's earlier payments covered, read before this one counts.
                    before = renew_cover(e['wallet']) if renew_on() and e.get('wallet') else None
                    e['paid'] = int(time.time())
                    fees_save()
                log('opening fee paid', t[:12])
                if before is not None:
                    renew_settle(e['wallet'], e['paid'], e['fee'], before=before, by=t)
                return 0
        except Exception as ex:
            log('fee check failed', t[:12], str(ex)[:120])
    return fee


def fee_invoice(t):
    """The invoice `t` pays its fee with, made on the LSP's node when first asked for and again
    when it nears its end. None when nothing is owed."""
    if not fee_due(t):
        return None
    with lock:
        e = fees[t]
        if e.get('invoice') and e.get('until', 0) - time.time() > 600:
            return e['invoice']
        old = e.get('hash')
    if old:
        try:
            operator('cancel_invoice', {'payment_hash': old})
        except Exception:
            # Paid meanwhile, or the LSP did not answer: keep the old one rather than lose a payment.
            fee_checked.pop(t, None)
            return e.get('invoice') if fee_due(t) else None
    # A token channel pays its fee in the token, as priced at its opening (or now, if it was not).
    amount, token = e['fee'], {}
    if e.get('token'):
        if e['token'] not in TOKENS:
            log('opening fee in a token no longer named here', e['token'], t[:12])
            return None
        amount = e.get('token_fee') or token_fee(e['token'])
        if not amount:
            log('opening fee in', e['token'], 'cannot be priced yet', t[:12])
            return None
        token = {'udt_type_script': token_script(e['token'])}
    r = operator('new_invoice', {'amount': hex(amount), 'currency': FEE_CURRENCY, 'description': 'Opening fee',
                                 'expiry': hex(FEE_INVOICE_SECONDS), 'payment_preimage': '0x' + secrets.token_hex(32),
                                 'hash_algorithm': 'ckb_hash', **token})
    with lock:
        e.update(invoice=r['invoice_address'], hash=r['invoice']['data']['payment_hash'],
                 until=int(time.time()) + FEE_INVOICE_SECONDS)
        fees_save()
    log('opening fee invoice', t[:12], e['hash'][:12])
    return e['invoice']


def fee_refusal(t, method, body):
    """The answer to a call that waits for `t`'s opening fee, or None when it may go on."""
    if method not in FEE_GATED:
        return None
    due = fee_due(t)
    if not due:
        return None
    params = body.get('params')
    first = params[0] if isinstance(params, list) and params and isinstance(params[0], dict) else {}
    with lock:
        mine = (fees.get(t) or {}).get('invoice')
    if method == 'send_payment' and mine and first.get('invoice') == mine:
        return None
    said = fee_token_said(t)
    owed = (f"{said['fee_due_token'] / 10**TOKENS[said['fee_token']]['decimals']:g} {said['fee_token']}"
            if said.get('fee_due_token') and said['fee_token'] in TOKENS else f'{due / 10**8:g} CKB')
    return {'jsonrpc': '2.0', 'id': body.get('id'),
            'error': {'code': -32006, 'message': f'the opening fee is not paid yet: {owed}, paid first',
                      'data': {'fee_due': due, **said}}}


def fee_lock():
    """The LSP's own lock, its node's default_funding_lock_script as JSON-RPC writes a script, where the
    fee in a funding goes; None when the node does not say. Asked until it says."""
    if fee_lock_seen['lock'] is None:
        try:
            lock_ = operator('node_info', {}).get('default_funding_lock_script')
            if isinstance(lock_, dict) and all(isinstance(lock_.get(k), str) for k in ('code_hash', 'hash_type', 'args')):
                fee_lock_seen['lock'] = {k: lock_[k].lower() for k in ('code_hash', 'hash_type', 'args')}
        except Exception as e:
            log('the LSP lock is unknown', str(e)[:120])
    return fee_lock_seen['lock']


def same_script(a, b):
    """Whether two scripts as JSON-RPC writes them are the same one."""
    return (isinstance(a, dict) and isinstance(b, dict)
            and all(str(a.get(k, '')).lower() == str(b.get(k, '')).lower() for k in ('code_hash', 'hash_type', 'args')))


def fee_quoted(wallet, fee):
    """Keep that `fee` was said to `wallet` now, so an opening that pays it soon after is taken even if
    the price stepped meanwhile (FEE_QUOTE_SECONDS)."""
    if not (FEE_IN_FUNDING and wallet and fee > 0):
        return
    now = time.monotonic()
    with lock:
        said = fee_quotes.setdefault(wallet, {})
        said[fee] = now
        for f in [f for f, at in said.items() if now - at > FEE_QUOTE_SECONDS]:
            del said[f]
        if len(fee_quotes) > 10000:
            for w in [w for w, d in fee_quotes.items() if all(now - at > FEE_QUOTE_SECONDS for at in d.values())]:
                del fee_quotes[w]


def opening_fee_output(body):
    """The funding_fee_output an opening asks for: (lock, capacity in shannons), None when it asks
    none, or False when it is not one."""
    params = body.get('params')
    first = params[0] if isinstance(params, list) and params and isinstance(params[0], dict) else {}
    out = first.get('funding_fee_output')
    if out is None:
        return None
    try:
        lock_, capacity_ = out['lock'], int(out['capacity'], 16)
        if not isinstance(lock_, dict) or capacity_ <= 0:
            return False
        return lock_, capacity_
    except Exception:
        return False


def fee_index(body):
    """Where the fee output sits in the funding fnn builds: right after the funding cell and the cells
    the opening names to give back."""
    params = body.get('params')
    first = params[0] if isinstance(params, list) and params and isinstance(params[0], dict) else {}
    back = first.get('funding_lock_returned_cells') or []
    return 1 + (len(back) if isinstance(back, list) else 0)


def ckb_said(shannons):
    """Shannons as CKB, to the last shannon, with no trailing zeros."""
    return f'{shannons / 10**8:.8f}'.rstrip('0').rstrip('.')


def fee_in_funding_refusal(t, body):
    """The answer to an opening that does not pay its fee in its funding as it must
    (OPENING_FEE_IN_FUNDING), or None when it may go on. Token openings pay as before."""
    out = opening_fee_output(body)
    if not FEE_IN_FUNDING or not fee_on():
        if out is None:
            return None
        why = 'this LSP takes no opening fee in the funding'
    elif opening_token(body) is not None:
        if out is None:
            return None
        why = 'a token opening pays its fee in the token, not in the funding'
    else:
        wallet = opening_wallet(body)
        owed = opening_fee_for(wallet) if wallet else opening_fee_now()
        if owed <= 0:
            if out is None:
                return None
            why = 'this wallet owes no opening fee here'
        elif out is None or out is False:
            why = f'this opening pays its fee of {ckb_said(owed)} CKB in its funding (funding_fee_output); update the app'
        else:
            lock_, capacity_ = out
            now = time.monotonic()
            with lock:
                said = {f for f, at in (fee_quotes.get(wallet) or {}).items() if now - at <= FEE_QUOTE_SECONDS}
            lsp_lock = fee_lock()
            if lsp_lock is None:
                why = "the LSP's lock cannot be read just now, so nothing was built; try again later"
            elif not same_script(lock_, lsp_lock):
                why = "the opening fee goes to a lock that is not the LSP's"
            elif capacity_ != owed and capacity_ not in said:
                why = f'the opening fee is {ckb_said(owed)} CKB now, not {ckb_said(capacity_)}; ask the terms again'
            else:
                return None
    log('opening refused,', why, t[:12])
    return {'jsonrpc': '2.0', 'id': body.get('id'),
            'error': {'code': -32014, 'message': f'opening_fee_in_funding: {why}',
                      'data': {'opening_fee_lock': fee_lock()} if FEE_IN_FUNDING else {}}}


def fee_output_built(body, answer):
    """Whether the funding the LSP built for an opening that pays its fee in it holds that output where
    it was asked: the lock, the capacity, no type, no data. True when the opening asks none."""
    out = opening_fee_output(body)
    if not out:
        return out is None
    lock_, capacity_ = out
    try:
        tx = answer['result']['unsigned_funding_tx']
        at = fee_index(body)
        o, data = tx['outputs'][at], tx['outputs_data'][at]
        return (same_script(o['lock'], lock_) and int(o['capacity'], 16) == capacity_
                and not o.get('type') and data in ('0x', ''))
    except Exception:
        return False


def fee_in_funding_check(t):
    """Called with the lock not held. `t`'s fee paid in its funding (fee_owed, `in_funding`) counts as
    paid once that funding is on chain with the output as built; asked at most every FEE_CHECK_SECONDS.
    True once paid."""
    with lock:
        e = fees.get(t)
        if not e or e.get('paid') or not e.get('in_funding'):
            return bool(e and e.get('paid'))
        f = e['in_funding']
        if time.monotonic() - fee_checked.get(t, -FEE_CHECK_SECONDS) < FEE_CHECK_SECONDS:
            return False
        fee_checked[t] = time.monotonic()
    try:
        r = ckb_call('get_transaction', [f['tx']])
        if ((r or {}).get('tx_status') or {}).get('status') != 'committed':
            return False
        o = r['transaction']['outputs'][f['index']]
        if not (same_script(o['lock'], f['lock']) and int(o['capacity'], 16) == e['fee'] and not o.get('type')):
            log('opening fee output not as built', t[:12], f['tx'][:12])
            return False
    except Exception as ex:
        log('fee check failed', t[:12], str(ex)[:120])
        return False
    with lock:
        before = renew_cover(e['wallet']) if renew_on() and e.get('wallet') else None
        e['paid'] = int(time.time())
        fees_save()
    log('opening fee paid in its funding', t[:12], f['tx'][:12])
    if before is not None:
        renew_settle(e['wallet'], e['paid'], e['fee'], before=before, by=t)
    return True


def renewals_save():
    tmp = RENEWALS + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(renewals, f)
    os.replace(tmp, RENEWALS)


def renew_on():
    """Whether a paid opening fee runs out (OPENING_FEE_RENEW_DAYS) and a renewal is asked."""
    return RENEW > 0 and fee_on()


def renew_fee_now(now=None):
    """The renewal in shannons now: OPENING_FEE_RENEW_USD at the kept price when set and priced,
    within the opening fee's floor and ceiling, else OPENING_FEE_RENEW_CKB."""
    at = int(time.time()) if now is None else now
    usd = usd_in_shannons(RENEW_USD, OPENING_FEE_FLOOR_CKB, OPENING_FEE_CEILING_CKB, True, spend_price, at)
    return RENEW_FEE if usd is None else usd


def renew_token_fee(name):
    """The renewal in the token `name` (token_fee's rule); None while it cannot be priced."""
    return token_fee(name, RENEW_USD, RENEW_FEE)


def renew_cover(wallet):
    """Called with the lock held. Until when `wallet`'s payments cover it: OPENING_FEE_RENEW_DAYS
    after its last fee paid (one waived is no payment), or the end its renewals paid for, whichever
    is later. None for a wallet that never paid: its opening fee is what it owes."""
    paid = [f['paid'] for f in fees.values() if f.get('wallet') == wallet and f.get('paid') and not f.get('waived_by')]
    until = (renewals.get(wallet) or {}).get('until')
    ends = ([max(paid) + RENEW] if paid else []) + ([until] if until else [])
    return max(ends) if ends else None


def renew_lapsed(wallet, now=None):
    """Called with the lock held. Whether `wallet`'s cover ran out: past its date, which is the one
    it was told when it was told (never sooner than the notice after that), else its cover's end."""
    if not renew_on():
        return False
    cover = renew_cover(wallet)
    if cover is None:
        return False
    return (now or time.time()) >= ((renewals.get(wallet) or {}).get('due_at') or cover)


def renew_owed_fee(wallet):
    """Called with the lock held. What `wallet`'s renewal is: the CKB fixed when it was owed, else
    the renewal now."""
    owed = (renewals.get(wallet) or {}).get('owed')
    return owed['fee'] if owed else renew_fee_now()


def renew_wallet(t):
    """Called with the lock held. (wallet, its record) for a tenant whose own fee is settled, paid or
    waived, and whose wallet is known; else (None, None): a tenant from before the fee has no wallet
    on record and owes no renewal, and one whose own fee is unpaid owes that."""
    e = fees.get(t) or {}
    if not e.get('wallet') or not e.get('paid'):
        return None, None
    return e['wallet'], renewals.get(e['wallet'])


def renew_check(wallet):
    """Ask the LSP's node whether one of `wallet`'s renewal invoices is paid, at most every
    FEE_CHECK_SECONDS, and settle it when one is."""
    with lock:
        owed = (renewals.get(wallet) or {}).get('owed')
        if not owed or time.monotonic() - renew_checked.get(wallet, -FEE_CHECK_SECONDS) < FEE_CHECK_SECONDS:
            return
        renew_checked[wallet] = time.monotonic()
        hashes = [x['hash'] for x in (owed.get('invoices') or {}).values()]
    for h in hashes:
        try:
            if operator('get_invoice', {'payment_hash': h}).get('status') == 'Paid':
                return renew_settle(wallet, int(time.time()), owed['fee'], paid_hash=h)
        except Exception as ex:
            log('renewal check failed', h[:12], str(ex)[:120])


def renew_due(t):
    """What `t`'s wallet owes as its renewal now, in shannons: 0 before its date, once paid, and for
    a tenant with no wallet on record or with its own fee still unpaid."""
    if not renew_on():
        return 0
    with lock:
        wallet, rec = renew_wallet(t)
        if not (rec or {}).get('owed'):
            return 0
    renew_check(wallet)
    with lock:
        owed = (renewals.get(wallet) or {}).get('owed')
        return owed['fee'] if owed and time.time() >= owed['since'] else 0


def renew_settle(wallet, at, fee, before=None, by=None, paid_hash=None):
    """`wallet`'s renewal is paid at `at`: its cover runs OPENING_FEE_RENEW_DAYS more, from the end of
    what it had when paid ahead and from the payment when paid late (the time between was not
    served, so it is not charged). Whatever else asked for the same renewal is put away: its other
    invoices are cancelled, and a later opening's fee that was this renewal is waived unless paid.
    `before`: the cover from before this payment, when the caller already counted it (fee_due)."""
    with lock:
        rec = renewals.setdefault(wallet, {})
        owed = rec.pop('owed', None) or {}
        cover = renew_cover(wallet) if before is None else max(before, rec.get('until') or 0)
        rec['until'] = int(max(cover or 0, at) + RENEW)
        rec.pop('told', None)
        rec.pop('due_at', None)
        rec.setdefault('paid', []).append({'at': int(at), 'fee': fee})
        renewals_save()
        cancel = [x['hash'] for x in (owed.get('invoices') or {}).values() if x['hash'] != paid_hash]
        others = [(u, f) for u, f in fees.items() if u != by and f.get('wallet') == wallet and not f.get('paid')
                  and f.get('kind') == 'renewal' and f.get('hash')]
        gated = (owed['since'], at) if owed and at > owed['since'] else None
        mine = [u for u, f in fees.items() if f.get('wallet') == wallet] if gated and rents else []
        until = rec['until']
    log('renewal paid', wallet[-12:], 'covered until', time.strftime('%Y-%m-%d %H:%M', time.gmtime(until)))
    for h in cancel:
        try:
            operator('cancel_invoice', {'payment_hash': h})
        except Exception as ex:
            log('renewal invoice not cancelled', h[:12], str(ex)[:120])
    for u, f in others:
        try:
            operator('cancel_invoice', {'payment_hash': f['hash']})
        except Exception:
            continue  # paid meanwhile, or the LSP did not answer: it stays as it is (fee_due finds out)
        with lock:
            if not f.get('paid'):
                f.update(paid=int(at), waived_by=by or 'renewal')
                fees_save()
    if mine:
        renew_rent_back(mine, *gated)


def renew_rent_back(tenants_, since, at):
    """Rent and the renewal do not count the same days twice: the time a wallet's new payments waited
    for its renewal, from `since` to `at`, is added back to the rents of its nodes that ran then."""
    keys = set()
    for u in tenants_:
        try:
            keys.add(((tenant_info(u, 'invoice_pubkey') or {}).get('invoice_pubkey') or '').lower().removeprefix('0x'))
        except Exception as ex:
            log('renewal: tenant node unknown', u[:12], str(ex)[:120])
    back = 0
    with lock:
        for x in rents.values():
            if x['pubkey'] in keys and x['paid'] and not x.get('closed'):
                held = min(at, x['until']) - max(since, x['start'])
                if held > 0:
                    x['until'] += int(held)
                    back += int(held)
        if back:
            rents_save()
    if back:
        log('rent given back', back, 's held by a renewal')
        rent_apply()


def renew_invoice(t):
    """The invoice `t` pays its wallet's renewal with, made on the LSP's node: one a wallet in CKB and
    one in each token it has a channel of, so two devices are handed the same one and it is paid
    once. From the day the wallet is told, so it may be paid ahead; the CKB it asks is fixed when it
    is first asked for or falls due, whichever comes first. None when nothing is owed or told."""
    if not renew_on():
        return None
    renew_due(t)
    with lock:
        wallet, rec = renew_wallet(t)
        if not rec or not (rec.get('owed') or rec.get('told')):
            return None
        owed = rec.get('owed')
        if not owed:
            owed = rec['owed'] = {'fee': renew_fee_now(), 'since': rec['due_at'], 'invoices': {}}
            renewals_save()
        token = (fees.get(t) or {}).get('token') or ''
        made = owed.setdefault('invoices', {}).get(token)
        if made and made['until'] - time.time() > 600:
            return made['invoice']
    if made:
        try:
            operator('cancel_invoice', {'payment_hash': made['hash']})
        except Exception:
            # Paid meanwhile, or the LSP did not answer: keep the old one rather than lose a payment.
            renew_checked.pop(wallet, None)
            renew_due(t)
            with lock:
                return made['invoice'] if (renewals.get(wallet) or {}).get('owed') is owed else None
    amount, extra = owed['fee'], {}
    if token:
        if token not in TOKENS:
            log('renewal in a token no longer named here', token, t[:12])
            return None
        amount = (owed.get('tokens') or {}).get(token) or renew_token_fee(token)
        if not amount:
            log('renewal in', token, 'cannot be priced yet', t[:12])
            return None
        extra = {'udt_type_script': token_script(token)}
    r = operator('new_invoice', {'amount': hex(amount), 'currency': FEE_CURRENCY, 'description': 'Renewal',
                                 'expiry': hex(FEE_INVOICE_SECONDS), 'payment_preimage': '0x' + secrets.token_hex(32),
                                 'hash_algorithm': 'ckb_hash', **extra})
    h = r['invoice']['data']['payment_hash']
    with lock:
        still = (renewals.get(wallet) or {}).get('owed') is owed
        if still:
            owed['invoices'][token] = {'invoice': r['invoice_address'], 'hash': h, 'until': int(time.time()) + FEE_INVOICE_SECONDS}
            if token:
                owed.setdefault('tokens', {})[token] = amount
            renewals_save()
    if not still:
        # Paid on another device while this one was made: nothing is owed, so nothing stays payable.
        try:
            operator('cancel_invoice', {'payment_hash': h})
        except Exception as ex:
            log('renewal invoice not cancelled', h[:12], str(ex)[:120])
        return None
    log('renewal invoice', t[:12], h[:12])
    return r['invoice_address']


def renew_said(t):
    """What hello and /lsp/renewal say of `t`'s wallet's renewal, from the day it is told: when it
    is due (`renewal_at`), what it asks (`renewal_fee`, about, until fixed), and what is owed now
    (`renewal_due`, 0 before the date). A channel in a token: `renewal_token` and the amount in it.
    Nothing while the renewal is off or before the wallet is told."""
    if not renew_on():
        return {}
    due = renew_due(t)
    with lock:
        wallet, rec = renew_wallet(t)
        if not rec or not (rec.get('owed') or rec.get('told')):
            return {}
        owed = rec.get('owed') or {}
        said = {'renewal_at': rec.get('due_at') or owed.get('since'), 'renewal_fee': owed.get('fee') or renew_fee_now(),
                'renewal_due': due}
        token = (fees.get(t) or {}).get('token')
        if token and token in TOKENS:
            said.update(renewal_token=token, renewal_fee_token=(owed.get('tokens') or {}).get(token) or renew_token_fee(token))
        return said


def renew_refusal(t, method, body):
    """The answer to a call that waits for the renewal of `t`'s wallet, or None when it may go on:
    what waits for the opening fee waits for this (FEE_GATED), but for the renewal's own payment,
    and only from a page that knows renewals unless OPENING_FEE_RENEW_GATE is `all`."""
    if method not in FEE_GATED or not renew_on():
        return None
    due = renew_due(t)
    if not due or (RENEW_GATE != 'all' and t not in renew_aware):
        return None
    params = body.get('params')
    first = params[0] if isinstance(params, list) and params and isinstance(params[0], dict) else {}
    with lock:
        _, rec = renew_wallet(t)
        mine = {x['invoice'] for x in (((rec or {}).get('owed') or {}).get('invoices') or {}).values()}
    if method == 'send_payment' and first.get('invoice') in mine:
        return None
    said = renew_said(t)
    owed = (f"{said['renewal_fee_token'] / 10**TOKENS[said['renewal_token']]['decimals']:g} {said['renewal_token']}"
            if said.get('renewal_fee_token') else f'{due / 10**8:g} CKB')
    return {'jsonrpc': '2.0', 'id': body.get('id'),
            'error': {'code': -32012, 'message': f'the renewal is not paid yet: {owed}, paid first', 'data': said}}


def renew_notice(at, fee, due):
    """The notice of a renewal (renew_once), as idle_notice: `kind` and the figures let a page's
    worker say it in the wallet's language; title and body are the English."""
    when, ckb = time.strftime('%Y-%m-%d', time.gmtime(at)), f'{fee / 10**8:g}'
    if due:
        return {'kind': 'renewal_due', 'title': 'Your Fiber balance is due for renewal',
                'body': f'Pay {ckb} CKB in the wallet to go on sending and receiving. Taking it out stays open.',
                'ckb': ckb, 'url': '/app/fiber', 'tag': 'renewal'}
    return {'kind': 'renewal', 'title': 'Your Fiber balance renews soon',
            'body': f'From {when} it asks about {ckb} CKB for the next period. You can pay it now in the wallet.',
            'renews': when, 'ckb': ckb, 'url': '/app/fiber', 'tag': 'renewal'}


def renew_once(now=None):
    """One round: each wallet with a channel open here is told OPENING_FEE_RENEW_NOTICE_DAYS before
    its cover ends (never less than that before its date), and owes the renewal from that date, its
    CKB fixed then. A wallet with no channel open is neither told nor owes: its next opening does."""
    if not renew_on():
        return
    now = now or time.time()
    owners, channels = idle_owners(), channel_list()
    if owners is None or channels is None:
        return
    open_ = {owners[c['channel_id']] for c in channels if c['channel_id'] in owners and c['state']['state_name'] == 'ChannelReady'}
    tell_ = []
    with lock:
        by_wallet = {}
        for t, f in fees.items():
            if f.get('wallet') and f.get('paid') and t in open_:
                by_wallet.setdefault(f['wallet'], []).append(t)
        for wallet, ts in by_wallet.items():
            cover = renew_cover(wallet)
            if cover is None:
                continue
            rec = renewals.get(wallet) or {}
            owed = rec.get('owed')
            if owed and now >= owed['since'] and not owed.get('said'):
                # Fixed ahead by a page that asked for its invoice: said at its date all the same.
                owed['said'] = int(now)
                tell_.append((ts, renew_notice(owed['since'], owed['fee'], True)))
            elif owed:
                continue
            elif not rec.get('told') and now >= cover - RENEW_NOTICE:
                rec = renewals.setdefault(wallet, {})
                rec.update(told=int(now), due_at=int(max(cover, now + RENEW_NOTICE)))
                tell_.append((ts, renew_notice(rec['due_at'], renew_fee_now(), False)))
                log('renewal told', wallet[-12:], 'due', time.strftime('%Y-%m-%d %H:%M', time.gmtime(rec['due_at'])))
            elif rec.get('told') and now >= rec['due_at']:
                rec['owed'] = {'fee': renew_fee_now(), 'since': int(rec['due_at']), 'invoices': {}, 'said': int(now)}
                tell_.append((ts, renew_notice(rec['due_at'], rec['owed']['fee'], True)))
                log('renewal owed', wallet[-12:], rec['owed']['fee'] / 10**8, 'CKB')
            else:
                continue
            renewals_save()
    for ts, message in tell_:
        for t in ts:
            try:
                tell(t, message)
            except Exception as ex:
                log('renewal: push not sent', t[:12], str(ex)[:120])


def watch_renewals():
    while True:
        try:
            renew_once()
        except Exception as e:
            log('renewal round failed', str(e)[:120])
        time.sleep(RENEW_CHECK_SECONDS)


def wallets_save():
    tmp = WALLETS + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(wallet_opened, f)
    os.replace(tmp, WALLETS)


def opening_wallet(body):
    """The wallet an opening asks to be funded from, its funding lock, as funding_wallet writes it.
    None when the request names none (the LSP builds no opening without one)."""
    params = body.get('params')
    first = params[0] if isinstance(params, list) and params and isinstance(params[0], dict) else {}
    s = first.get('funding_lock_script')
    parts = [s.get(k) for k in ('code_hash', 'hash_type', 'args')] if isinstance(s, dict) else []
    if len(parts) != 3 or not all(isinstance(p, str) and p for p in parts):
        return None
    return ':'.join(parts).lower()


def wallet_key(wallet):
    """Where wallets.json files a wallet: an HMAC of its lock, so the file alone does not say which
    wallet has a channel here."""
    return owner_key('wallet:' + wallet)


tenant_map_seen = {'at': -60.0, 'map': None}


def tenant_channel_map():
    """Each tenant's channel, as the LSP lists them; None when it cannot say. Asked at most once a
    minute, and only for openings the fee's record names: a tenant has one channel."""
    now = time.monotonic()
    if now - tenant_map_seen['at'] >= 60:
        try:
            tenant_map_seen['map'] = {x['tenant_id']: x['private_channel_id'] for x in tenant_list()
                                      if x.get('private_channel_id')}
        except Exception as e:
            log('tenant channels unknown', str(e)[:120])
            tenant_map_seen['map'] = None
        tenant_map_seen['at'] = now
    return tenant_map_seen['map']


def wallet_count(wallet, key, t, listed, owned):
    """Called with the lock held. The wallet's channels here that are not closed, `t`'s own opening
    left out, each {'opened', 'funded'}, and how many more could not be told open or closed. Counted:
    an opening with the LSP now and not answered, one the LSP built and has not dropped, and a channel
    the LSP lists, being opened or open. `listed`: the LSP's channels not closed, by id; `owned`: each
    tenant's channel, for openings only the fee's record names. Either None when the LSP did not say."""
    now = time.time()
    found, unknown = [], 0

    def opened(c, at):
        return int(c['created_at'], 16) // 1000 if c and c.get('created_at') else at

    for u, e in wallet_opened.items():
        if u == t or e.get('key') != key:
            continue
        c = (listed or {}).get(e.get('channel'))
        if c or u in building or u in opening_now or u in still_building or now - e.get('at', 0) < WALLET_BUILT_FRESH:
            found.append({'opened': opened(c, e.get('at')), 'funded': e.get('funded')})
        elif listed is None:
            unknown += 1
    for u, (k, _) in wallet_asking.items():
        if u != t and k == key and u not in wallet_opened and u in opening_now:
            found.append({'opened': None, 'funded': None})
    for u, f in fees.items():
        if u == t or u in wallet_opened or f.get('wallet') != wallet:
            continue
        if listed is None or owned is None:
            unknown += 1
        elif owned.get(u) in listed:
            found.append({'opened': opened(listed[owned[u]], f.get('since')), 'funded': None})
    return found, unknown


def wallet_room(wallet, t=None, hold=False):
    """Whether `wallet` may open one more channel here, `t`'s own opening left out: (code, found,
    unknown), code None when it may, 'wallet_cap' when WALLET_CAP are open, 'wallet_cap_unknown' when
    the LSP did not say which are and they could reach it. With `hold`, `t`'s opening, let through
    at its turn, counts for the wallet at once, so two at once from one wallet do not both pass."""
    key = wallet_key(wallet)
    with lock:
        mine = any(u != t and e.get('key') == key for u, e in wallet_opened.items())
        older = any(u != t and u not in wallet_opened and f.get('wallet') == wallet for u, f in fees.items())
    listed = owned = None
    if mine or older:
        channels = channel_list()
        listed = None if channels is None else {c['channel_id']: c for c in channels}
    if older:
        owned = tenant_channel_map()
    with lock:
        found, unknown = wallet_count(wallet, key, t, listed, owned)
        code = 'wallet_cap' if len(found) >= WALLET_CAP else 'wallet_cap_unknown' if len(found) + unknown >= WALLET_CAP else None
        if hold and code is None:
            wallet_asking[t] = (key, time.monotonic())
    return code, found, unknown


def wallet_said(code, found):
    """What a page needs to say a wallet's cap in its own language: `code`, how many of its Fiber
    balances are `open` (None when the LSP did not say), the `most` it may have, and for each one
    counted when it was `opened` (unix seconds) and with how much it was `funded` (shannons), each
    None when not known. Both are on chain already; what is in a balance now is not given, as anyone
    may ask this for any wallet."""
    return {'code': code, 'open': len(found) if code == 'wallet_cap' else None, 'most': WALLET_CAP,
            'channels': sorted(found, key=lambda x: x['opened'] or 0)}


def wallet_refusal(t, body, hold=False):
    """The answer to an opening that would give its wallet more than WALLET_CAP channels open here,
    or None when it may go on. With `hold` (at its turn, the LSP asked next), counted for its wallet
    from now until the LSP answers it (wallet_answered)."""
    wallet = opening_wallet(body)
    if not wallet:
        return None
    if WALLET_CAP <= 0:
        # Off: kept all the same, so turning it on counts the openings made meanwhile.
        if hold:
            key = wallet_key(wallet)
            with lock:
                wallet_asking[t] = (key, time.monotonic())
        return None
    code, found, _ = wallet_room(wallet, t, hold=hold)
    if not code:
        return None
    n = len(found)
    if code == 'wallet_cap':
        rpc_code, message = -32008, (f'wallet_cap: this wallet has {n} Fiber balance{"" if n == 1 else "s"} open here, '
                                     'the most a wallet may have; take one out to open another')
    else:
        rpc_code, message = -32009, ('wallet_cap_unknown: how many Fiber balances this wallet has open here could not '
                                     'be read just now, so no other is opened; try again in a minute')
    log('opening refused,', code, t[:12], n, 'open')
    return {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': rpc_code, 'message': message, 'data': wallet_said(code, found)}}


def wallet_answered(t, body, answer):
    """Called with the lock held, as `t` leaves the openings with the LSP now (one lock, so it is never
    in neither). The LSP's answer to an opening of `t`: one it built is kept for its wallet; any other
    (refused, still building, no answer) no longer counts, as asking again for it is counted again."""
    asked = wallet_asking.pop(t, None)
    if not asked:
        return
    result = (answer or {}).get('result')
    if not isinstance(result, dict):
        return
    try:
        funded = int(body['params'][0]['funding_amount'], 16)
    except Exception:
        funded = None
    # A token channel's fee is priced as it opens, and paid in the token (fee_owed).
    name = opening_token(body) or None
    out = opening_fee_output(body)
    wallet_opened[t] = {'key': asked[0], 'channel': result.get('channel_id'), 'funded': funded, 'at': int(time.time()),
                        **({'token': name, 'token_fee': token_fee(name)} if name else {}),
                        **({'fee_out': {'fee': out[1], 'index': fee_index(body), 'lock': out[0]}} if out else {})}
    wallets_save()


def rents_save():
    tmp = RENTS + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(rents, f)
    os.replace(tmp, RENTS)


def rent_price(room, months):
    """What `room` shannons cost for `months`, in shannons, rounded up to a whole CKB."""
    ppm = round(RENT_PER_MONTH * 10**6)
    return -(-(room * ppm * months) // (10**6 * 10**8)) * 10**8


def rent_ask(pubkey, room, months):
    """A rental asked for: its invoice on the LSP's node, kept until it is paid or ends unpaid."""
    price = rent_price(room, months)
    r = operator('new_invoice', {'amount': hex(price), 'currency': FEE_CURRENCY,
                                 'description': f'Room to receive, {room // 10**8} CKB for {months} x {RENT_MONTH // 86400} days',
                                 'expiry': hex(RENT_INVOICE_SECONDS), 'payment_preimage': '0x' + secrets.token_hex(32),
                                 'hash_algorithm': 'ckb_hash'})
    h = r['invoice']['data']['payment_hash']
    # Who asked can move the rent to another node of theirs (a hosted shop's next channel is a new
    # tenant, with a new node): the claim goes to them only, its hash stays here.
    claim = secrets.token_hex(16)
    with lock:
        rents[h] = {'pubkey': pubkey, 'room': room, 'months': months, 'price': price, 'invoice': r['invoice_address'],
                    'asked': int(time.time()), 'paid': None, 'start': None, 'until': None, 'ended': None, 'closed': None,
                    'claim': hashlib.sha256(claim.encode()).hexdigest()}
        rents_save()
    log('rent asked', pubkey[:12], room // 10**8, 'CKB for', months, 'x', RENT_MONTH, 's, price', price / 10**8)
    return h, claim


def rent_move(h, claim, pubkey):
    """Move the rent `h` to the node `pubkey`, for whoever holds its claim: the LSP funds the old
    node the default again and the new one the room. False when the claim is not that rent's."""
    with lock:
        e = rents.get(h)
        if not e or not e.get('claim') or not hmac.compare_digest(e['claim'], hashlib.sha256(str(claim).encode()).hexdigest()):
            return False
        old = e['pubkey']
        e['pubkey'] = pubkey
        rents_save()
        still = rent_room_now(old, time.time())
    log('rent moved', h[:12], old[:12], '->', pubkey[:12])
    if old != pubkey:
        try:
            operator('set_peer_accept_funding', {'pubkey': old, 'amount': hex(still + LSP_RESERVE) if still else None})
        except Exception as ex:
            log('rent: old node not told', old[:12], str(ex)[:120])
    rent_apply()
    return True


def rent_room_now(pubkey, now):
    """The room `pubkey` rents now: the largest of its rents running. Called with the lock held."""
    return max([x['room'] for x in rents.values() if x['pubkey'] == pubkey and x['paid'] and x['start'] <= now < x['until']] or [0])


def room_for_opening(t, body, pay_only):
    """Tell the LSP's node what to fund `t`'s next channel, just before its opening (room_on): said
    each time, as the node keeps it in memory only and one tenant's two channels share its key. The
    amount set, or None when nothing was said; a failure is logged and the opening goes on with what
    the node holds. False when nothing was said and the node funds nothing by default: that opening
    would never be accepted, so it is refused before the LSP builds it."""
    if opening_token(body) is not None:
        return None
    if not room_on():
        return False if node_funds_nothing() else None
    pubkey = (tenant_info(t, 'invoice_pubkey') or {}).get('invoice_pubkey') or ''
    if not pubkey:
        log('room not set, no invoice key yet', t[:12])
        return False if node_funds_nothing() else None
    with lock:
        rented = rent_room_now(pubkey, time.time())
    if rented:
        return None
    amount = opening_side(pay_only, None)
    try:
        operator('set_peer_accept_funding', {'pubkey': pubkey, 'amount': hex(amount) if amount else None})
    except Exception as e:
        log('room not told to the LSP', t[:12], str(e)[:120])
        return False if node_funds_nothing() else None
    log('room for opening', t[:12], (amount - LSP_RESERVE) // 10**8 if amount else 'default', 'CKB', *(['pay only'] if pay_only else []))
    if not amount and node_funds_nothing():
        return False
    return amount


def node_funds_nothing():
    """Whether the LSP's node funds no channel it was told nothing about: its
    auto_accept_channel_ckb_funding_amount is 0. Not known (no answer, or no such field) counts as no."""
    try:
        side = operator('node_info', {}).get('auto_accept_channel_ckb_funding_amount')
        return side is not None and int(side, 16) == 0
    except Exception:
        return False


def rent_check(h):
    """The rental `h`, asking the LSP's node whether it is paid while that is not known and its
    invoice may still be paid. Paid, it runs from its end of any rent of the same node still
    running (a rent paid again adds to it), and the LSP is told at once."""
    with lock:
        e = rents.get(h)
        if not e or e['paid'] or time.time() - e['asked'] > RENT_INVOICE_SECONDS + 600:
            return e
    try:
        status = operator('get_invoice', {'payment_hash': h}).get('status')
    except Exception as ex:
        log('rent check failed', h[:12], str(ex)[:120])
        return e
    if status != 'Paid':
        return e
    with lock:
        if not e['paid']:
            now = int(time.time())
            running = [x['until'] for x in rents.values() if x is not e and x['pubkey'] == e['pubkey'] and x['paid'] and x['until'] > now]
            start = max([now] + running)
            e.update(paid=now, start=start, until=start + e['months'] * RENT_MONTH)
            rents_save()
            log('rent paid', e['pubkey'][:12], e['room'] // 10**8, 'CKB, from', start, 'until', e['until'])
    rent_apply()
    return e


def rent_apply():
    """Tell the LSP's node what to fund each node that rents or rented lately: the room it rents
    now plus the LSP's reserve, or the default again (None). The node keeps this in memory only,
    so it is said again every round (watch_rents) and after a restart."""
    now = time.time()
    with lock:
        keys = {x['pubkey'] for x in rents.values() if x['paid'] and now < x['until'] + RENT_GRACE + 86400}
        plan = {k: rent_room_now(k, now) for k in keys}
    for k, room in plan.items():
        try:
            operator('set_peer_accept_funding', {'pubkey': k, 'amount': hex(room + LSP_RESERVE) if room else None})
        except Exception as e:
            log('rent not told to the LSP', k[:12], str(e)[:120])


def rent_end_once():
    """Rents past their end with no other running for the node: marked ended (the LSP funds the
    default again, rent_apply), and after RENT_GRACE the node's channels that opened during the rent
    are closed, cooperatively. A close that does not go through is tried again next round."""
    now = time.time()
    with lock:
        due = [(h, x) for h, x in rents.items() if x['paid'] and x['until'] <= now and not x.get('closed')
               and rent_room_now(x['pubkey'], now) == 0]
    asked = set()  # two rents of one node cover the same channels: each is closed once
    for h, x in due:
        if not x.get('ended'):
            with lock:
                x['ended'] = int(now)
                rents_save()
            log('rent ended', x['pubkey'][:12], 'closing its channels after', RENT_GRACE, 's')
        if now - x['until'] < RENT_GRACE:
            continue
        channels = channel_list()
        if channels is None:
            continue
        # From the first of the node's rents not closed yet: a channel opened in a rent renewed since
        # is the renewal's to close.
        with lock:
            first = min(y['start'] for y in rents.values() if y['pubkey'] == x['pubkey'] and y['paid'] and not y.get('closed'))
        mine = [c for c in channels if c.get('pubkey') == x['pubkey'] and c['state']['state_name'] == 'ChannelReady'
                and first * 1000 <= int(c.get('created_at', '0x0'), 16) < x['until'] * 1000]
        left = 0
        for c in mine:
            if c['channel_id'] in asked:
                continue
            asked.add(c['channel_id'])
            try:
                operator('shutdown_channel', {'channel_id': c['channel_id'], 'force': False})
                log('rented channel closing', x['pubkey'][:12], c['channel_id'][:12])
            except Exception as e:
                left += 1
                log('rented channel not closed', c['channel_id'][:12], str(e)[:120])
        if not left:
            with lock:
                x['closed'] = int(now)
                rents_save()


def watch_rents():
    rent_apply()
    while True:
        time.sleep(60)
        try:
            with lock:
                waiting = [h for h, x in rents.items() if not x['paid'] and time.time() - x['asked'] < RENT_INVOICE_SECONDS + 600]
            for h in waiting:
                rent_check(h)
            rent_apply()
            rent_end_once()
        except Exception as e:
            log('rent round failed', str(e)[:120])


def idle_save():
    tmp = IDLES + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(idle, f)
    os.replace(tmp, IDLES)


def idle_owners():
    """Channel id -> tenant id, for every tenant with a channel; None when the LSP cannot say."""
    try:
        return {cid: x['tenant_id'] for x in tenant_list() for cid in channel_ids(x)}
    except Exception as e:
        log('idle: tenants unknown', str(e)[:120])
        return None


def idle_say(cid, what, *a):
    """Log what a channel's close is waiting on once, when it starts, and not every round after."""
    if idle_said.get(cid) != what:
        idle_said[cid] = what
        log(*a)


def idle_force_at(e):
    """When a told channel's close is forced: IDLE_FORCE after it was asked, or after its date when
    it never could be (a cold tenant, or a refused ask), so that clock starts either way."""
    return (e.get('asked') or e['close_at']) + IDLE_FORCE


def idle_once(now=None):
    """One round: note which tenant channels moved, tell the person IDLE_NOTICE before a quiet
    channel closes, close it cooperatively at its date while its tenant is awake, and force the
    close IDLE_FORCE later if the tenant's signer never signed it, at most IDLE_FORCE_PER_ROUND."""
    now = now or time.time()
    owners = idle_owners()
    channels = channel_list()
    if owners is None or channels is None:
        return
    # A hosted tenant's runtime is the LSP's peer for its channels: while it is cold that peer is
    # offline, and Fiber refuses a cooperative close ("Cannot cooperatively shutdown channel ...
    # while peer is offline"). From the list idle_owners just read.
    cold = {x['tenant_id'] for x in tenant_list_seen['list'] or () if x.get('runtime_status') == 'cold'}
    listed = set()
    due = []  # (when, channel id, tenant) of the closes to force this round
    for c in channels:
        cid, t = c['channel_id'], owners.get(c['channel_id'])
        state = c['state']['state_name']
        if t is None or state not in ('ChannelReady', 'ShuttingDown'):
            continue
        listed.add(cid)
        pending = c.get('pending_tlcs') or []
        mark = [c.get('local_balance'), c.get('remote_balance'), len(pending)]
        with lock:
            e = idle.get(cid)
            if state == 'ChannelReady' and (e is None or e['mark'] != mark):
                # A payment in or out, or a new channel: quiet from now, told and asked forgotten.
                idle[cid] = {'tenant': t, 'mark': mark, 'since': int(now)}
                idle_save()
                idle_said.pop(cid, None)
                idle_force_tried.pop(cid, None)
                continue
        if e is None:
            continue
        pubkey = (c.get('pubkey') or '').lower()
        if pending or pubkey in IDLE_KEEP or rent_room_now(pubkey, now) > 0:
            continue
        if state == 'ChannelReady' and not e.get('told') and now - e['since'] >= IDLE - IDLE_NOTICE:
            # The person has at least IDLE_NOTICE between being told and the close.
            with lock:
                e['close_at'] = int(max(e['since'] + IDLE, now + IDLE_NOTICE))
                e['told'] = int(now)
                idle_save()
            when = time.strftime('%Y-%m-%d', time.gmtime(e['close_at']))
            log('idle channel told', t[:12], cid[:12], 'closes', when)
            try:
                tell(t, idle_notice(e['close_at'], token_named(c.get('funding_udt_type_script')) if c.get('funding_udt_type_script') else None))
            except Exception as ex:
                log('idle: push not sent', t[:12], str(ex)[:120])
        elif e.get('told') and not e.get('forced') and now >= idle_force_at(e):
            due.append((idle_force_at(e), cid, t))
        elif state == 'ChannelReady' and e.get('told') and not e.get('asked') and now >= e['close_at']:
            if t in cold:
                # Asked when the tenant is awake again (its page back); forced at its time if not.
                idle_say(cid, 'cold', 'idle channel waits for its tenant', t[:12], cid[:12])
                continue
            try:
                # At the rate the page approved: Fiber has the side
                # that asks pay the whole fee, so the person pays none. The rate fixed for it and
                # told to its page, else 1,000.
                rate = e.get('fee_rate')
                operator('shutdown_channel', {'channel_id': cid, 'force': False, 'fee_rate': hex(rate) if rate else IDLE_CLOSE_FEE_RATE})
                with lock:
                    e['asked'] = int(now)
                    idle_save()
                log('idle channel closing', t[:12], cid[:12])
            except Exception as ex:
                idle_say(cid, 'refused', 'idle channel not closed', cid[:12], str(ex)[:120])
    # The longest due first; one whose forced close was refused goes after those not tried yet.
    due.sort(key=lambda d: (idle_force_tried.get(d[1], 0), d[0]))
    forced = 0
    for _, cid, t in due[:IDLE_FORCE_PER_ROUND]:
        idle_force_tried[cid] = now
        try:
            operator('shutdown_channel', {'channel_id': cid, 'force': True})
            with lock:
                idle[cid]['forced'] = int(now)
                idle_save()
            forced += 1
            log('idle channel closed by force', t[:12], cid[:12])
        except Exception as ex:
            idle_say(cid, 'not forced', 'idle channel not forced', cid[:12], str(ex)[:120])
    if forced and len(due) > IDLE_FORCE_PER_ROUND:
        log('idle:', len(due) - IDLE_FORCE_PER_ROUND, 'forced close(s) wait for the next round')
    with lock:
        gone = [cid for cid in idle if cid not in listed]
        for cid in gone:
            idle.pop(cid)
            idle_said.pop(cid, None)
            idle_force_tried.pop(cid, None)
        if gone:
            idle_save()


def pool_fee_rate():
    """What the CKB node asks for a transaction now, shannons per KB: the least its pool takes or the
    median of its recent blocks, whichever is more, from POOL_FEE_RATE_LEAST to POOL_FEE_RATE_MOST;
    what the node does not say counts as the least."""
    rate = POOL_FEE_RATE_LEAST
    for method, field in (('tx_pool_info', 'min_fee_rate'), ('get_fee_rate_statistics', 'median')):
        try:
            rate = max(rate, int((ckb_call(method, []) or {}).get(field) or '0x0', 16))
        except Exception as e:
            log('pool fee rate:', method, str(e)[:80])
    return min(rate, POOL_FEE_RATE_MOST)


def idle_close_fee_rate(t, now=None):
    """The rate this tenant's quiet channel closes at, once its page said it approves the rate it is
    told and its date is IDLE_RATE_EARLY away (or past): fixed then, at the pool's, and kept for that
    close. None otherwise: the close goes at IDLE_CLOSE_FEE_RATE."""
    now = now or time.time()
    with lock:
        if t not in idle_rates:
            return None
        e = next((x for x in idle.values() if x.get('tenant') == t and x.get('told') and not x.get('forced')
                  and now >= x['close_at'] - IDLE_RATE_EARLY), None)
        if e is None:
            return None
        if e.get('fee_rate'):
            return e['fee_rate']
    rate = pool_fee_rate()
    with lock:
        e.setdefault('fee_rate', rate)
        idle_save()
        return e['fee_rate']


def idle_rate_said(t):
    """`idle_close_fee_rate` for hello and here, once fixed for this tenant's idle close."""
    rate = idle_close_fee_rate(t)
    return {'idle_close_fee_rate': rate} if rate else {}


def idle_close_at(t):
    """When this tenant's quiet channel closes, once the person has been told, and while that close
    still waits for its signature: a page back after the date approves it then. None otherwise."""
    with lock:
        for e in idle.values():
            if e.get('tenant') == t and e.get('told') and not e.get('forced'):
                return e.get('close_at')
    return None


def watch_idle():
    while True:
        try:
            idle_once()
        except Exception as e:
            log('idle round failed', str(e)[:120])
        time.sleep(IDLE_CHECK_SECONDS)


tenant_channels_seen = {'at': -60.0, 'ids': None}


def tenant_channel_ids():
    """Every tenant's channel, as the LSP lists them; None when it cannot say. Asked at most once a
    minute."""
    now = time.monotonic()
    if now - tenant_channels_seen['at'] >= 60:
        try:
            tenant_channels_seen['ids'] = {cid for x in tenant_list() for cid in channel_ids(x)}
        except Exception as e:
            log('tenant channels unknown', str(e)[:120])
            tenant_channels_seen['ids'] = None
        tenant_channels_seen['at'] = now
    return tenant_channels_seen['ids']


def free_room_full(pay_only=False):
    """Whether one more opening would take the free room past FREE_ROOM_SHARE of the LSP's
    liquidity: its side of every open tenant channel and of the openings under way, against that
    plus its free cells. False when there is no cap, or when it is not known (an opening the cells
    cannot pay for fails on its own)."""
    if FREE_ROOM_SHARE >= 1:
        return False
    ids, channels = tenant_channel_ids(), channel_list()
    with lock:
        side, free = capacity.get('side'), capacity.get('free')
        under_way = len(building) + len(opening_now)
    if ids is None or channels is None or not opening_side(False, side or None) or free is None:
        return False
    now = time.time()
    with lock:
        renting = {x['pubkey'] for x in rents.values() if x['paid'] and x['start'] <= now < x['until']}
    # CKB channels only: a token channel's balance is in the token, and its room the LSP's token.
    used = sum(int(c['local_balance'], 16) for c in channels
               if c['channel_id'] in ids and c['state']['state_name'] == 'ChannelReady' and c.get('pubkey') not in renting
               and not c.get('funding_udt_type_script'))
    # Openings under way counted at the most one may take; this one at what it will take.
    used += opening_side(False, side or None) * under_way
    return used + (opening_side(pay_only, side or None) or 0) > FREE_ROOM_SHARE * (used + free)


def openings_fit(cells, side):
    """How many openings the LSP's free cells can pay its side of at once. Each takes its side, a
    change cell (61 CKB) and the fee from cells no other opening holds, so the cells are counted,
    not the balance."""
    need = side + 62 * 10**8
    n = acc = 0
    for c in sorted(cells, reverse=True):
        acc += c
        if acc >= need:
            n, acc = n + 1, 0
    return n


def held_now():
    """Openings built and neither signed nor dropped yet: each holds some of the LSP's cells."""
    cutoff = time.monotonic() - OPENING_HOLD_SECONDS
    with lock:
        for t in [t for t, at in building.items() if at < cutoff]:
            del building[t]
        return len(building)


def channels_left():
    with lock:
        fits = capacity['fits']
    return None if fits is None else max(0, fits - held_now())


def prices_now():
    """What each exchange says a CKB is worth in dollars now; one that does not answer is left out."""
    said = {}
    for name, (url, read) in PRICE_SOURCES.items():
        try:
            req = urllib.request.Request(url, headers={'user-agent': 'cellula-lsp-gateway'})
            v = float(read(json.load(urllib.request.urlopen(req, timeout=20))))
            if v > 0:
                said[name] = v
        except Exception as e:
            log('price not read from', name, str(e)[:80])
    return said


def spend_price_from(said, now):
    """The price to keep from what the exchanges said: every one, within SPEND_AGREE of each other,
    the higher of them; None otherwise."""
    if len(said) < len(PRICE_SOURCES):
        return None
    lo, hi = min(said.values()), max(said.values())
    if hi > lo * (1 + SPEND_AGREE):
        return None
    return {'usd': hi, 'at': now, 'from': said}


def spend_max(price, now):
    """The spend cap in shannons for a kept price, None when there is none to say."""
    if SPEND_USD <= 0 or not price or now - price['at'] > SPEND_STALE:
        return None
    ckb = int(SPEND_USD / price['usd']) // 100 * 100
    return max(SPEND_FLOOR_CKB, min(SPEND_CEILING_CKB, ckb)) * 10**8


def spend_said():
    """What /lsp/capacity says of the spend cap: nothing while it is off or no price is kept."""
    with lock:
        price = spend_price
    cap = spend_max(price, int(time.time()))
    return {} if cap is None else {'spend_max': cap, 'spend_usd': SPEND_USD, 'ckb_usd': price['usd'], 'spend_price_at': price['at']}


def watch_spend_price():
    global spend_price
    while True:
        said = prices_now()
        kept = spend_price_from(said, int(time.time()))
        if kept:
            with lock:
                spend_price = kept
            try:
                tmp = SPEND_PRICES + '.tmp'
                json.dump(kept, open(tmp, 'w'))
                os.replace(tmp, SPEND_PRICES)
            except Exception as e:
                log('spend price not saved', str(e)[:80])
            cap = spend_max(kept, kept['at'])
            log('price kept', kept['usd'], 'USD a CKB; spend cap', cap // 10**8 if cap else None, 'CKB; fee',
                opening_fee_now(kept['at']) / 10**8, 'CKB; outside most', outside_most_now(kept['at']) / 10**8, 'CKB', said)
        else:
            log('spend price kept as it was; the exchanges said', said)
        time.sleep(SPEND_PRICE_SECONDS)


def token_cells(lock_script, name):
    """What each cell of `name` in the LSP's wallet (`lock_script`) holds, in its smallest unit, from
    the CKB node: each cell of the token's type keeps its amount in its first 16 bytes."""
    amounts, after = [], None
    for _ in range(10):
        search = {'script': lock_script, 'script_type': 'lock', 'filter': {'script': token_script(name)}}
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'get_cells',
                           'params': [search, 'desc', '0x64'] + ([after] if after else [])}).encode()
        req = urllib.request.Request(CKB_RPC, body, {'content-type': 'application/json', 'user-agent': 'cellula-lsp-gateway'})
        page = json.load(urllib.request.urlopen(req, timeout=20))['result']
        for o in page['objects']:
            data = bytes.fromhex(o['output_data'][2:34])
            amounts.append(int.from_bytes(data, 'little'))
        if len(page['objects']) < 100:
            break
        after = page['last_cursor']
    return amounts


def token_openings_fit(amounts, room):
    """How many openings of a token the LSP's cells of it can fund at once, as openings_fit counts
    CKB: each takes its room from cells no other opening holds. One cell of 30 RUSD funds one at a
    time, its change not spendable until the first is in a block (of two RUSD
    openings asked at once the second was aborted while the count said 3)."""
    n = acc = 0
    for a in sorted(amounts, reverse=True):
        acc += a
        if acc >= room:
            n, acc = n + 1, 0
    return n


def token_in_flight(name):
    """Openings of `name` whose LSP side holds its cells of it: built and not signed yet, or submitted
    and not seen on chain by a capacity read since (watch_capacity, every 120 s)."""
    held_now()
    with lock:
        checked = capacity.get('checked') or 0
        for t in [t for t, at in token_submitted.items() if at[1] < checked - TOKEN_SEEN_AFTER]:
            del token_submitted[t]
        built = sum(1 for t in building if (wallet_opened.get(t) or {}).get('token') == name)
        sent = sum(1 for at in token_submitted.values() if at[0] == name)
    return built + sent


def token_channels_left(name, held, room):
    """How many more openings of `name` the LSP can fund now: by what it holds, by its cells, less
    those under way. None while not read."""
    if held is None or not room:
        return None
    with lock:
        fits = (capacity.get('token_fits') or {}).get(name)
    left = held // room if fits is None else min(held // room, fits)
    return max(0, left - token_in_flight(name))


def watch_capacity():
    # Every new tenant channel takes the LSP's auto-accept amount from its wallet, plus room for
    # a change cell (61 CKB) and the fee. A wallet
    # that ran low once refused every opening after the person had asked for it. Count how many more fit, log when
    # few do, and say so at /lsp/capacity, so the app can tell before anyone asks.
    while True:
        try:
            info = operator('node_info', {})
            side = int(info.get('auto_accept_channel_ckb_funding_amount') or '0x0', 16)
            script = info['default_funding_lock_script']
            cells, after = [], None
            for _ in range(10):
                search = {'script': script, 'script_type': 'lock',
                          'filter': {'script_len_range': ['0x0', '0x1'], 'output_data_len_range': ['0x0', '0x1']}}
                body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'get_cells',
                                   'params': [search, 'desc', '0x64'] + ([after] if after else [])}).encode()
                # Public nodes refuse urllib's default user agent (403).
                req = urllib.request.Request(CKB_RPC, body, {'content-type': 'application/json', 'user-agent': 'cellula-lsp-gateway'})
                page = json.load(urllib.request.urlopen(req, timeout=20))['result']
                cells += [int(o['output']['capacity'], 16) for o in page['objects']]
                if len(page['objects']) < 100:
                    break
                after = page['last_cursor']
            # A node that funds nothing by default (side 0) funds what this gateway tells it.
            per = opening_side(False, side or None)
            fits = openings_fit(cells, per) if per else None
            # And the tokens it holds, each opening of one taking that token's room from its cells
            # (FIBER_TOKENS).
            held, token_fits = {}, {}
            for name, tk in TOKENS.items():
                try:
                    amounts = token_cells(script, name)
                    held[name] = sum(amounts)
                    token_fits[name] = token_openings_fit(amounts, int(tk.get('room') or 0) or 1)
                except Exception as e:
                    log('token capacity check failed', name, str(e)[:120])
            with lock:
                capacity.update(fits=fits, checked=int(time.time()), side=side, free=sum(cells), tokens=held, token_fits=token_fits)
            left = channels_left()
            if left is not None and left < CAPACITY_WARN:
                log('LSP wallet low:', sum(cells) // 10**8, 'CKB free in', len(cells), 'cell(s),', left,
                    'opening(s) fit at once; top it up in cells of', (per or 0) // 10**8 + 100, 'CKB')
        except Exception as e:
            log('capacity check failed', str(e)[:120])
        time.sleep(120)


class Server(ThreadingHTTPServer):
    # The socket's listen backlog. Python's is 5: a ring of 100 tenants connected at one
    # instant, and connections past the fifth waiting were refused or reset before any thread took
    # them (11 "fetch failed" through a tunnel; nginx in front meets the same backlog).
    request_queue_size = 256


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 with keep-alive when GATEWAY_HTTP11 is set: each reply says its length and every POST
    # reads its body first, so one connection carries the next request. For a load test whose
    # tenants call the gateway directly: each HTTP/1.0 request was a connection of its own, and 200
    # tenants left over 10,000 in TIME_WAIT on the PC running them. Behind nginx,
    # which speaks HTTP/1.0 to it, nothing changes.
    protocol_version = 'HTTP/1.1' if os.environ.get('GATEWAY_HTTP11') else 'HTTP/1.0'
    # A reply goes out as its headers, then its body: with Nagle's algorithm the body waited for
    # the caller's delayed ACK, 40 ms on a kept-alive connection (a signature took two of those).
    disable_nagle_algorithm = True
    # What this request's answer goes out inside (sign): set per request, since a kept-alive
    # connection's handler serves the next one too.
    wrap = None

    def reply(self, status, body):
        if self.wrap:
            body, self.wrap = self.wrap(body), None
        data = json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header('content-type', 'application/json')
            self.send_header('content-length', str(len(data)))
            self.send_header('cache-control', 'no-store')
            if self.close_connection and self.protocol_version == 'HTTP/1.1':
                self.send_header('connection', 'close')
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # a closing page's beacon does not wait for the answer

    def body(self):
        n = int(self.headers.get('content-length') or 0)
        if n > 1 << 20:
            # Left unread, so the connection cannot carry another request.
            self.close_connection = True
            raise ValueError('request too large')
        return json.loads(self.rfile.read(n) or b'{}')

    def tenant(self, token):
        with lock:
            return tenants.get(token)

    def client(self):
        """Who asks, for the per-client limits: the address nginx puts in X-Real-IP. None for a
        caller on this machine (the gateway listens on loopback only), which only the per-link
        limits cover; so is a request through an nginx that does not set the header, which must
        then also not pass on one the client sent."""
        ip = self.headers.get('x-real-ip', '').strip()[:64]
        if ip:
            return rw.client_key(ip)
        peer = self.client_address[0]
        return None if peer.startswith('127.') or peer == '::1' else rw.client_key(peer)

    def do_POST(self):
        self.wrap = None
        try:
            path = self.path.split('?')[0]
            body = self.body()
            auth = self.headers.get('authorization', '')
            token = auth[7:] if auth.startswith('Bearer ') else None
            if path == '/lsp/rpc':
                return self.rpc(body, token)
            if path == '/lsp/sign':
                return self.sign(body, token)
            if path == '/lsp/wait':
                return self.wait(body, token)
            if path == '/lsp/recovery/watch':
                return self.recovery_watch(body)
            device = self.headers.get('x-device', '')
            # Asked with no token, and each read reaches the disk and, for find, the LSP: so many
            # a minute from one client.
            if path in ('/lsp/backup/find', '/lsp/backup/get'):
                client = self.client()
                with lock:
                    busy = client is not None and not allowed(backup_reads, client, BACKUP_READS_PER_CLIENT, time.monotonic())
                if busy:
                    return self.reply(429, {'error': 'too many asks for kept channels from here, try again in a minute'})
            if path == '/lsp/backup/find':
                # The wallet (its lock script hash) that funds a kept channel finds it again, but
                # only with the passkey's access code: without it the gateway says nothing, not
                # even whether that wallet has a channel here.
                mine = wallet_tenants(str(body.get('owner', '')), body.get('access'))
                if not mine:
                    return self.reply(404, {'error': 'no channel kept for that wallet and passkey'})
                # The one still in use: open, or closed with a share to settle; else the newest.
                live = live_lately()
                t = next((x for x in mine if live is not None and x in live), mine[0])
                return self.reply(200, {'tenant_id': t, 'version': backup_load(t)['version']})
            if path == '/lsp/backup/get':
                saved = backup_load(str(body.get('tenant_id', '')))
                if saved and access_ok(saved, body.get('access')):
                    # What a device bringing it here should know first (brought_terms).
                    return self.reply(200, {**{k: saved[k] for k in ('version', 'iv', 'ciphertext')},
                                            **brought_terms(str(body['tenant_id']))})
                if saved and not saved.get('access_hash'):
                    return self.reply(403, {'error': 'kept before access codes: keep it again with your passkey in the browser that has the channel'})
                return self.reply(403, {'error': 'no backup for that passkey'})
            if path == '/lsp/close-stuck':
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                if not device or not lease(t, device):
                    return self.reply(409, {'error': 'this signer is open on another device'})
                return self.reply(*close_stuck(t, token, brought=isinstance(body, dict) and body.get('brought') is True))
            if path == '/lsp/hello':
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                saved = backup_load(t)
                # A copy older than the backup must not sign: refuse before waking the tenant.
                if saved and int(body.get('backup_version') or 0) < saved['version']:
                    log('hello refused, old copy', t[:12])
                    return self.reply(409, {'error': 'this copy is older than the backup', 'stale': True,
                                            'backup_version': saved['version']})
                if not device or not lease(t, device):
                    log('hello refused, signer elsewhere', t[:12])
                    return self.reply(409, {'error': 'this signer is open on another device'})
                # The page asks again in a few seconds.
                if not may_wake(t):
                    log('hello deferred, no room without a channel', t[:12])
                    return self.reply(503, {'error': 'the LSP has no room for another channel being set up right now', 'busy': True})
                with lock:
                    present[t] = time.monotonic()
                    left.pop(t, None)
                    greeted[t] = str(body.get('page') or '')
                    mark_here(t)
                    if body.get('close_fee_rates') is True:
                        idle_rates.add(t)
                    if body.get('renewals') is True:
                        renew_aware.add(t)
                evict_failing.discard(t)
                status = operator('lsp_ensure_tenant', {'tenant_id': t})
                log('hello', t[:12], status.get('runtime_status'), device[:8])
                return self.reply(200, {'runtime_status': status.get('runtime_status'), 'tenant_id': t,
                                        'backup_version': saved and saved['version'], 'fee_due': fee_due(t), **fee_token_said(t),
                                        'idle_close_at': idle_close_at(t), **idle_rate_said(t), **renew_said(t)})
            if path == '/lsp/renewal':
                # The invoice a tenant pays its wallet's renewal with (OPENING_FEE_RENEW_DAYS).
                if not renew_on():
                    return self.reply(404, {'error': 'the opening fee is not renewed here'})
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                if not device or not lease(t, device):
                    return self.reply(409, {'error': 'this signer is open on another device'})
                invoice = renew_invoice(t)
                return self.reply(200, {'invoice': invoice, **(renew_said(t) or {'renewal_due': 0})})
            if path == '/lsp/fee':
                # The invoice a tenant pays its opening fee with.
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                if not device or not lease(t, device):
                    return self.reply(409, {'error': 'this signer is open on another device'})
                invoice = fee_invoice(t)
                return self.reply(200, {'due': fee_due(t), 'invoice': invoice, **fee_token_said(t)})
            if path == '/lsp/backup/put':
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                return self.reply(*self.backup_put(t, device, body))
            if path == '/lsp/here':
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                if device and not lease(t, device):
                    return self.reply(409, {'error': 'this signer is open on another device'})
                seen(t)
                with lock:
                    here = t in present
                # A page left open says only here, never hello: it learns its unused channel's date
                # from this too, so it can approve the close in time.
                return self.reply(200, {'present': here, 'idle_close_at': idle_close_at(t), **idle_rate_said(t)})
            if path == '/lsp/outside':
                # A plain invoice an outside node can pay, for one of this tenant's invoices (EDGE).
                if not EDGE:
                    return self.reply(404, {'error': 'not found'})
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                h = body.get('payment_hash')
                if not is_hash(h):
                    return self.reply(400, {'error': 'payment_hash: 0x and 64 hex digits'})
                return self.reply(*outside_invoice(t, token, h))
            if path == '/lsp/outside-code':
                # The tenant's own invoice behind one of EDGE's, for a payer on this LSP (outside_code).
                if not EDGE:
                    return self.reply(404, {'error': 'not found'})
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                h, invoice = body.get('payment_hash'), body.get('invoice')
                if not is_hash(h) or not isinstance(invoice, str):
                    log('outside code refused', t[:12], 'payment_hash and invoice')
                    return self.reply(400, {'error': 'payment_hash and invoice'})
                return self.reply(*outside_code(h, invoice, t))
            if path == '/lsp/pay-me':
                if not LAB_HUB:
                    return self.reply(404, {'error': 'not found'})
                t = self.tenant(token)
                if not t:
                    return self.reply(401, {'error': 'unknown tenant token'})
                # A payment for a tenant without an open channel would only be held until it fails.
                chans = lsp({'jsonrpc': '2.0', 'id': 1, 'method': 'list_channels', 'params': [{}]}, token)
                if 'error' in chans or not any(c['state']['state_name'] == 'ChannelReady' for c in chans['result']['channels']):
                    return self.reply(400, {'error': 'no open channel to be paid into'})
                hashes = body.get('payment_hashes') or [body.get('payment_hash', '')]
                if not isinstance(hashes, list) or not 1 <= len(hashes) <= PAY_AT_ONCE or len(set(map(str, hashes))) != len(hashes):
                    return self.reply(400, {'error': f'1 to {PAY_AT_ONCE} different invoices'})
                payments = []
                for h in map(str, hashes):
                    inv = lsp({'jsonrpc': '2.0', 'id': 1, 'method': 'get_invoice', 'params': [{'payment_hash': h}]}, token)
                    if 'error' in inv or inv['result'].get('status') != 'Open':
                        return self.reply(400, {'error': f'{h[:12]} is not an open invoice of this tenant'})
                    data = inv['result']['invoice']
                    attrs = {k: v for a in data['data']['attrs'] for k, v in a.items()}
                    if int(data.get('amount') or '0x0', 16) != PAY_AMOUNT or 'payee_public_key' not in attrs:
                        return self.reply(400, {'error': 'the lab hub pays 1 CKB invoices only'})
                    payments.append((h, attrs['payee_public_key']))
                now = time.time()
                with lock:
                    paid_today[:] = [x for x in paid_today if now - x < 86400]
                    if t in paying or len(paid_today) + len(payments) > PAY_PER_DAY:
                        return self.reply(429, {'error': 'one request at a time, and a few payments a day'})
                    paying.add(t)
                    paid_today.extend([now] * len(payments))
                threading.Thread(target=pay_when_away, args=(t, payments), daemon=True).start()
                log('pay-me', t[:12], ' '.join(h[:12] for h, _ in payments), 'once away')
                return self.reply(200, {'when': 'away', 'payments': len(payments)})
            if path == '/lsp/bye':
                t = self.tenant(body.get('token'))
                page = str(body.get('page') or '')
                with lock:
                    stale = bool(t and page and greeted.get(t) and greeted[t] != page)
                if stale:
                    log('bye from a page gone before, the one here kept', t[:12])
                    return self.reply(200, {'stale': True})
                if t and lease(t, str(body.get('device', '')), release=True):
                    with lock:
                        present.pop(t, None)
                        left[t] = time.monotonic()
                        for x in [x for x, at in left.items() if time.monotonic() - at > BYE_QUIET]:
                            del left[x]
                    try:
                        operator('lsp_evict_tenant', {'tenant_id': t})
                        log('bye', t[:12])
                    except Exception as e:
                        log('bye, the LSP is busy, evicting later', t[:12], str(e)[:160])
                        evict_failing.add(t)
                        evict_later(t)
                return self.reply(200, {})
            if path == '/lsp/rent':
                # Room to receive for a node, rented: anyone may pay for any node.
                if RENT_PER_MONTH <= 0:
                    return self.reply(404, {'error': 'room is not rented here'})
                client = self.client()
                with lock:
                    busy = client is not None and not allowed(rent_asks, client, RENT_ASKS_PER_CLIENT, time.monotonic())
                if busy:
                    return self.reply(429, {'error': 'too many asks for room from here, try again in a minute'})
                pubkey = str(body.get('pubkey', '')).lower().removeprefix('0x')
                # A tenant asks with its token and no key: the room is for its own node.
                t = self.tenant(token) if not pubkey and token else None
                if t:
                    try:
                        pubkey = (tenant_info(t, 'invoice_pubkey') or {}).get('invoice_pubkey') or ''
                    except Exception as e:
                        log('rent: tenant node unknown', t[:12], str(e)[:120])
                        return self.reply(503, {'error': 'the LSP did not say which node is yours: try again'})
                    pubkey = pubkey.lower().removeprefix('0x')
                try:
                    room = int(round(float(body.get('room_ckb', 0)) * 10**8))
                    months = int(body.get('months', 1))
                except (TypeError, ValueError):
                    return self.reply(400, {'error': 'room_ckb and months are numbers'})
                if not PUBKEY.fullmatch(pubkey):
                    return self.reply(400, {'error': 'pubkey: a node public key, 33 bytes in hex'})
                if not RENT_ROOM_MIN <= room <= RENT_ROOM_MAX:
                    return self.reply(400, {'error': f'room_ckb from {RENT_ROOM_MIN // 10**8} to {RENT_ROOM_MAX // 10**8}'})
                if not 1 <= months <= RENT_MONTHS_MAX:
                    return self.reply(400, {'error': f'months from 1 to {RENT_MONTHS_MAX}'})
                h, claim = rent_ask(pubkey, room, months)
                with lock:
                    e = dict(rents[h])
                return self.reply(200, {'payment_hash': h, 'invoice': e['invoice'], 'price': e['price'], 'room': room, 'months': months,
                                        'month_seconds': RENT_MONTH, 'claim': claim})
            parts = path.strip('/').split('/')
            if len(parts) == 4 and parts[:2] == ['lsp', 'rent'] and parts[3] == 'move':
                # A rent to another node of whoever asked for it: the claim POST /lsp/rent gave.
                client = self.client()
                with lock:
                    busy = client is not None and not allowed(rent_asks, client, RENT_ASKS_PER_CLIENT, time.monotonic())
                if busy:
                    return self.reply(429, {'error': 'too many asks for room from here, try again in a minute'})
                pubkey = str(body.get('pubkey', '')).lower().removeprefix('0x')
                t = self.tenant(token) if not pubkey and token else None
                if t:
                    try:
                        pubkey = (tenant_info(t, 'invoice_pubkey') or {}).get('invoice_pubkey') or ''
                    except Exception as e:
                        log('rent move: tenant node unknown', t[:12], str(e)[:120])
                        return self.reply(503, {'error': 'the LSP did not say which node is yours: try again'})
                    pubkey = pubkey.lower().removeprefix('0x')
                if not PUBKEY.fullmatch(pubkey):
                    return self.reply(400, {'error': 'pubkey: a node public key, 33 bytes in hex, or a tenant token'})
                if not rent_move(parts[2], body.get('claim', ''), pubkey):
                    return self.reply(403, {'error': 'that claim does not move this rent'})
                with lock:
                    e = dict(rents[parts[2]])
                return self.reply(200, {k: e[k] for k in ('pubkey', 'room', 'months', 'price', 'paid', 'start', 'until')})
            if path == '/lsp/link/put':
                return self.link_put(body, token, device)
            if path == '/lsp/link/live':
                return self.link_live(body, token, device)
            if path in ('/lsp/push/subscribe', '/lsp/push/unsubscribe', '/lsp/push/watch'):
                return self.push_post(path, body, token)
            parts = path.strip('/').split('/')
            if len(parts) == 4 and parts[:2] == ['lsp', 'link']:
                with lock:
                    entry = links.get(parts[2])
                if not entry:
                    return self.reply(404, {'error': 'no such pay link'})
                if parts[3] == 'take':
                    return self.link_take(parts[2], entry, body)
                if parts[3] == 'hub-pay' and LAB_HUB:
                    return self.link_hub_pay(entry, body)
            return self.reply(404, {'error': 'not found'})
        except Exception as e:
            log('error', self.path, e)
            return self.reply(500, {'error': str(e)[:300]})

    def do_GET(self):
        try:
            path, _, query = self.path.partition('?')
            parts = path.strip('/').split('/')
            if path == '/lsp/push/key':
                if vapid is None:
                    return self.reply(503, {'error': 'notifications are off on this gateway'})
                import webpush
                return self.reply(200, {'key': webpush.vapid_public(vapid)})
            if path == '/lsp/capacity':
                left = channels_left()
                now_ = openings_now()
                full = free_room_full()
                with lock:
                    line_ = len(waiting)
                    side = capacity.get('side')
                per_page = opening_side(pays_only(self.headers), side or None)
                # What an opening costs and gives: the fee, once per wallet (for the
                # wallet named, when one is), and the room to receive.
                fee = opening_fee_now() if fee_on() else 0
                wallet = (urllib.parse.parse_qs(query).get('wallet') or [''])[0]
                renewing = False
                if fee > 0 and WALLET_LOCK.fullmatch(wallet):
                    fee = opening_fee_for(wallet)
                    with lock:
                        renewing = renew_lapsed(wallet)
                    fee_quoted(wallet, fee)
                # And whether that wallet may open one more (WALLET_CAP), so a page says it before the
                # tap: `wallet_open` (None when the LSP did not say), and at the cap `code` with what
                # the refusal says (wallet_said).
                mine = {}
                if WALLET_CAP > 0 and WALLET_LOCK.fullmatch(wallet):
                    code, found, unknown = wallet_room(wallet)
                    mine = {'wallet_open': None if unknown else len(found), 'wallet_most': WALLET_CAP}
                    if code:
                        said = wallet_said(code, found)
                        mine.update(code=code, wallet_open=said['open'], wallet_channels=said['channels'])
                # Each token opened here (FIBER_TOKENS): its room, its fee for that wallet (none when
                # the wallet paid one before, in CKB or a token; None while it cannot be priced), its
                # cap, how much of it the LSP holds and so how many more openings it can fund.
                with lock:
                    held_ = dict(capacity.get('tokens') or {})
                tokens_ = {}
                for name, tk in TOKENS.items():
                    held = held_.get(name)
                    room = int(tk.get('room') or 0)
                    tfee = 0 if fee <= 0 else renew_token_fee(name) if renewing else token_fee(name)
                    left_t = token_channels_left(name, held, room)
                    tokens_[name] = {'room': room, 'opening_fee': tfee, 'spend_max': token_spend_max(name), 'held': held,
                                     'channels_left': left_t, 'decimals': tk['decimals'], 'script': token_script(name),
                                     'cell_dep': tk.get('cell_dep'), 'link_most': link_most(name),
                                     'can_open': MAX_TENANTS > 0 and (left is None or left > 0) and (left_t is None or left_t > 0)
                                     and tfee is not None and 'code' not in mine}
                return self.reply(200, {'channels_left': left, 'can_open': MAX_TENANTS > 0 and (left is None or left > 0) and not full and 'code' not in mine,
                                        'checked': capacity['checked'], 'opening': now_, 'waiting': line_,
                                        'opening_fee': fee,
                                        **({'opening_fee_lock': fee_lock()} if FEE_IN_FUNDING and fee_on() and fee_lock() else {}),
                                        'room': max(0, per_page - LSP_RESERVE) if per_page else None,
                                        # all the LSP puts in a CKB channel, its reserve too: a wallet
                                        # whose lock counts the whole channel as leaving it needs this
                                        'side': per_page or None,
                                        **({'room_usd': ROOM_USD} if ROOM_USD > 0 else {}),
                                        'outside_most': outside_most_now(),
                                        **({'opening_fee_usd': OPENING_FEE_USD} if OPENING_FEE_USD > 0 else {}),
                                        **({'renew_seconds': RENEW, 'renewal_fee': renew_fee_now(),
                                            **({'renewal_fee_usd': RENEW_USD} if RENEW_USD > 0 else {}),
                                            **({'opening_fee_kind': 'renewal'} if renewing else {})} if renew_on() else {}),
                                        'free_room_full': full, **mine, **spend_said(), **({'tokens': tokens_} if TOKENS else {}),
                                        **({'rent_per_month': RENT_PER_MONTH, 'rent_room_min': RENT_ROOM_MIN, 'rent_room_max': RENT_ROOM_MAX,
                                            'rent_month_seconds': RENT_MONTH} if RENT_PER_MONTH > 0 else {})})
            if len(parts) == 3 and parts[:2] == ['lsp', 'rent']:
                e = rent_check(parts[2])
                if not e:
                    return self.reply(404, {'error': 'no such rental'})
                return self.reply(200, {k: e[k] for k in ('pubkey', 'room', 'months', 'price', 'invoice', 'paid', 'start', 'until', 'ended', 'closed')})
            if len(parts) in (3, 4) and parts[:2] == ['lsp', 'link']:
                client = self.client()
                with lock:
                    busy = client is not None and not allowed(link_reads, client, LINK_READS_PER_MINUTE, time.time())
                    entry = links.get(parts[2])
                if busy:
                    return self.reply(429, {'error': 'too many reads of pay links, try again in a minute'})
                if not entry:
                    return self.reply(404, {'error': 'no such pay link'})
                if len(parts) == 3:
                    return self.link_info(entry)
                if parts[3] == 'status':
                    payment_hash = (urllib.parse.parse_qs(query).get('hash') or [''])[0]
                    return self.link_status(entry, payment_hash)
            return self.reply(404, {'error': 'not found'})
        except Exception as e:
            log('error', self.path, e)
            return self.reply(500, {'error': str(e)[:300]})

    def recovery_watch(self, body):
        # No tenant: a wallet with guardians need not have a quick balance. What it asks is public.
        if vapid is None:
            return self.reply(503, {'error': 'notifications are off on this gateway'})
        account = body.get('account')
        if not (isinstance(account, str) and re.fullmatch(r'0x[0-9a-f]{64}', account)):
            return self.reply(400, {'error': 'body {"account": the wallet id, "subscription"} or {"account", "off": true, "endpoint"}'})
        client = self.client()
        with lock:
            fine = client is None or allowed(recovery_asked, client, RECOVERY_PER_CLIENT, time.monotonic())
        if not fine:
            return self.reply(429, {'error': 'too many asks: try again in a minute'})
        code, answer = recovery.ask(body, settings_cells, RECOVERY_RP_IDS, RECOVERY_ORIGINS)
        if code == 200 and answer.get('watching'):
            log('recovery watched', account[:12], 'by its holder' if answer.get('owner') else '')
        return self.reply(code, answer)

    def push_post(self, path, body, token):
        t = self.tenant(token)
        if not t:
            return self.reply(401, {'error': 'unknown tenant token'})
        if vapid is None:
            return self.reply(503, {'error': 'notifications are off on this gateway'})
        if path == '/lsp/push/watch':
            payment_hash, amount, token = body.get('payment_hash'), body.get('amount'), body.get('token')
            if not (isinstance(payment_hash, str) and len(payment_hash) == 66 and str(amount).isdigit()) or (token is not None and token not in TOKENS):
                return self.reply(400, {'error': 'body {"payment_hash", "amount"}, and {"token"} named here for one in a token'})
            if not push_watch(t, payment_hash, int(amount), token=token):
                return self.reply(409, {'error': 'that payment is watched for another tenant'})
            return self.reply(200, {'watching': True})
        if path == '/lsp/push/unsubscribe':
            with lock:
                push['subs'][t] = [s for s in push['subs'].get(t, []) if s['endpoint'] != body.get('endpoint')]
                push_save()
            return self.reply(200, {'subscribed': len(push['subs'][t])})
        sub = body.get('subscription') or {}
        if not rw.subscription_ok(sub):
            return self.reply(400, {'error': "a browser push subscription from a known push service"})
        keys = sub['keys']
        entry = {'endpoint': sub['endpoint'], 'keys': {'p256dh': keys['p256dh'], 'auth': keys['auth']}}
        with lock:
            subs = [s for s in push['subs'].get(t, []) if s['endpoint'] != entry['endpoint']] + [entry]
            push['subs'][t] = subs[-PUSH_SUBS_MAX:]
            push_save()
        log('push subscribed', t[:12])
        return self.reply(200, {'subscribed': len(push['subs'][t])})

    def link_put(self, body, token, device):
        t = self.tenant(token)
        if not t:
            return self.reply(401, {'error': 'unknown tenant token'})
        # A put reads each invoice from the tenant (invoice_status), which wakes it, as a call at /rpc
        # does: refused after the bye, and the tenant put to sleep again if the bye came while it
        # read. A put on its way when the page left woke the tenant, and the next payment went to a
        # signer that was gone.
        started = time.monotonic()
        if said_bye(t):
            return self.reply(409, {'error': 'this page said bye: say hello again'})
        self.wrap = lambda answer: (evict_if_left(t, started), answer)[1]
        if not device or not lease(t, device):
            return self.reply(409, {'error': 'this signer is open on another device'})
        # A link's id is the start of its tenant's id, which another tenant's may share: the link
        # stays with the tenant that made it, or that one's payers would pay the other.
        link = t[:12]
        with lock:
            holder = links.get(link, {}).get('tenant', t)
        if holder != t:
            return self.reply(409, {'error': "this tenant's pay link id is another tenant's"})
        entries = body.get('invoices')
        if not isinstance(entries, list) or len(entries) > LINK_MAX:
            return self.reply(400, {'error': f'up to {LINK_MAX} invoices'})
        # An invoice comes with the payee's signature of its hash and amount (the wallet app),
        # or alone (the lab's pages). The gateway keeps the signature and hands it to the payer,
        # who checks it against the key the payee's name publishes; it cannot check it itself.
        signed = []
        for e in entries:
            address, sig = (e.get('invoice'), e.get('sig')) if isinstance(e, dict) else (e, None)
            if not isinstance(address, str) or (sig is not None and not (isinstance(sig, str) and SIG.fullmatch(sig))):
                return self.reply(400, {'error': 'each invoice is a string, or {"invoice", "sig"} with a 65-byte hex signature'})
            signed.append((address, sig))
        info = tenant_info(t, 'private_channel_id')
        channel = info and info.get('private_channel_id')
        if not channel:
            return self.reply(400, {'error': 'no channel to be paid into'})
        with lock:
            kept = {i['hash']: i for i in links.get(link, {}).get('invoices', [])}
            spent = dict(links.get(link, {}).get('spent', {}))
        now = time.time()
        pool = []
        # A link takes what its channel holds: CKB, or one token, every invoice
        # of a put in it. Unknown while no invoice says and the LSP cannot.
        held_by = channel_token(channel)
        token = held_by if held_by is not False else None
        for n, (address, sig) in enumerate(signed):
            parsed = operator('parse_invoice', {'invoice': address})['invoice']
            payment_hash = parsed['data']['payment_hash']
            amount = int(parsed.get('amount') or '0x0', 16)
            attrs = {k: v for a in parsed['data']['attrs'] for k, v in a.items()}
            expires = int(parsed['data']['timestamp'], 16) // 1000 + int(attrs.get('expiry_time', '0x0'), 16)
            its = invoice_token(attrs)
            if its == '':
                return self.reply(400, {'error': f'{payment_hash[:12]}: a token this LSP opens no Fiber balance of'})
            if held_by is not False and its != held_by:
                return self.reply(400, {'error': f'{payment_hash[:12]}: in {its or "CKB"}, and the channel holds {held_by or "CKB"}'})
            if n == 0:
                token = its
            elif its != token:
                return self.reply(400, {'error': f'{payment_hash[:12]}: a link takes one of CKB or a token, not both'})
            # 0: an invoice with no amount of its own (an open one).
            if amount and amount not in link_amounts(its):
                if its is None:
                    return self.reply(400, {'error': f'{payment_hash[:12]}: links take {sorted(a // 10**8 for a in LINK_AMOUNTS)} CKB, or no amount'})
                return self.reply(400, {'error': f'{payment_hash[:12]}: links in {its} take whole {its} from 1 to {link_most(its)}, or no amount'})
            status = invoice_status(t, payment_hash)
            if status is None:
                return self.reply(400, {'error': f'{payment_hash[:12]} is not an invoice of this tenant'})
            if status != 'Open' or expires - now < LINK_MIN_LEFT:
                continue
            pool.append({'invoice': address, 'hash': payment_hash, 'amount': amount, 'expires': expires, 'sig': sig,
                         'payee': attrs.get('payee_public_key'), 'taken': kept.get(payment_hash, {}).get('taken')})
        # Invoices handed to payers that leave the link stay known, so those payers can still
        # follow their payment.
        listed = {i['hash'] for i in pool}
        for h, inv in kept.items():
            if inv.get('taken') and h not in listed:
                spent[h] = inv['amount']
        spent = dict(list(spent.items())[-100:])
        with lock:
            # Checked again: the other tenant may have put while the invoices were read.
            mine = links.get(link, {}).get('tenant', t) == t
            if mine:
                links[link] = {'tenant': t, 'channel': channel, 'invoices': pool, 'spent': spent, **({'token': token} if token else {})}
                links_save()
        if not mine:
            return self.reply(409, {'error': "this tenant's pay link id is another tenant's"})
        log('link put', t[:12], len(pool), 'invoice(s)')
        return self.reply(200, {'link': link, 'invoices': len(pool)})

    def link_live(self, body, token, device):
        """The payee's page answers an ask (live_ask) with an invoice of exactly its amount."""
        t = self.tenant(token)
        if not t:
            return self.reply(401, {'error': 'unknown tenant token'})
        if not device or not lease(t, device):
            return self.reply(409, {'error': 'this signer is open on another device'})
        aid, address, sig = str(body.get('ask') or ''), body.get('invoice'), body.get('sig')
        if not isinstance(address, str) or not (sig is None or (isinstance(sig, str) and SIG.fullmatch(sig))):
            return self.reply(400, {'error': 'body {"ask", "invoice", "sig"}: sig a 65-byte hex signature'})
        with lock:
            ask = asks.get(aid)
        if not ask or ask['tenant'] != t:
            return self.reply(404, {'error': 'no such ask waiting'})
        try:
            parsed = operator('parse_invoice', {'invoice': address})['invoice']
        except Exception:
            return self.reply(400, {'error': 'not an invoice'})
        payment_hash = parsed['data']['payment_hash']
        amount = int(parsed.get('amount') or '0x0', 16)
        attrs = {k: v for a in parsed['data']['attrs'] for k, v in a.items()}
        expires = int(parsed['data']['timestamp'], 16) // 1000 + int(attrs.get('expiry_time', '0x0'), 16)
        if amount != ask['amount'] or invoice_token(attrs) is not None:
            return self.reply(400, {'error': f'{payment_hash[:12]}: not {ask["amount"]} shannons in CKB'})
        if expires - time.time() < LIVE_LEFT_MIN:
            return self.reply(400, {'error': f'{payment_hash[:12]}: ends too soon'})
        if invoice_status(t, payment_hash) != 'Open':
            return self.reply(400, {'error': f'{payment_hash[:12]} is not an open invoice of this tenant'})
        with lock:
            answered = ask['invoice'] is None
            if answered:
                ask['invoice'] = {'invoice': address, 'hash': payment_hash, 'amount': amount, 'expires': expires,
                                  'sig': sig, 'payee': attrs.get('payee_public_key'), 'live': True}
        ask['done'].set()
        return self.reply(200, {'ok': answered})

    def link_info(self, entry):
        now = time.time()
        with lock:
            invoices = list(entry['invoices'])
            here = entry['tenant'] in present
            last = last_here.get(entry['tenant'])
            # notified: the payee's browser asked to be told when a payment waits for it.
            notified = bool(push['subs'].get(entry['tenant'])) and vapid is not None
        room = receivable(entry)
        token = entry.get('token')
        amounts = [{'amount': str(a), 'available': sum(1 for i in invoices if i['amount'] == a and usable(i, now)),
                    'fits': room is None or a <= room} for a in sorted(link_amounts(token))]
        open_left = sum(1 for i in invoices if i['amount'] == 0 and usable(i, now))
        least, most = link_open(token)
        # seen: since the payee's page was last here (0 while it is), in whole hours, null when
        # unknown. receivable: what the payee can take, up to the most a link pays and rounded down
        # to two digits. A payer needs no more, and the exact figures told anyone the payee's
        # balance and when they open the app.
        # live: while the payee is here, an amount none is kept for is asked of its page (live_ask),
        # up to what it can take in; its receivable is told past the link's amounts then.
        live = here and not token
        offer = {'amounts': amounts, 'open': {'available': open_left, 'least': str(least), 'most': str(most)},
                 'receivable': None if room is None else str(coarse_room(room, token, live)),
                 'live': {'most': str(LIVE_MOST)} if live else None}
        seen = 0 if here else (None if last is None else -(-max(0, int(now - last)) // 3600) * 3600)
        if token:
            # A payer that reads no `token` (an older payer) sees a link that takes nothing now,
            # and pays it none of its CKB.
            return self.reply(200, {'amounts': [], 'here': here, 'open': {'available': 0, 'least': str(OPEN_LEAST), 'most': str(OPEN_MOST)},
                                    'seen': seen, 'notified': notified, 'receivable': '0',
                                    'token': {'name': token, 'script': token_script(token), 'decimals': int(TOKENS[token]['decimals']), **offer}})
        return self.reply(200, {**offer, 'here': here, 'seen': seen, 'notified': notified})

    def link_take(self, link, entry, body):
        try:
            amount = int(body.get('amount', 0))
        except (TypeError, ValueError):
            amount = 0
        if amount <= 0:
            return self.reply(400, {'error': 'body {"amount"}: how much, in shannons'})
        # In what the link takes: a payer that names no token asks in CKB, and a link in a token
        # hands it none (its amount would be read as shannons).
        token = entry.get('token')
        if body.get('token') != token:
            return self.reply(409, {'error': f'this pay link takes {token or "CKB"}', 'token': token})
        least, most = link_open(token)
        client = self.client()
        now = time.time()
        with lock:
            busy = client is not None and not allowed(asked, client, TAKES_PER_CLIENT, now)
            mine = {h: at for h, at in held.get((link, client), {}).items() if now - at < TAKE_SECONDS}
        if busy:
            return self.reply(429, {'error': 'too many invoices asked for, try again in a minute'})
        # An invoice whose payment reached the LSP is paid: its payer no longer holds it.
        if client is not None and len(mine) >= TAKES_HELD:
            mine = {h: at for h, at in mine.items() if delivery_status(h) in (None, 'failed')}
        why = None
        said = {}
        with lock:
            if client is not None:
                if mine:
                    held[(link, client)] = mine
                else:
                    held.pop((link, client), None)
                if len(held) > 10000:
                    for k in [k for k, v in held.items() if all(now - at >= TAKE_SECONDS for at in v.values())]:
                        del held[k]
            # A client's refusals come before the link's count, so they do not use it up.
            if client is not None and len(mine) >= TAKES_HELD:
                why = f'{len(mine)} invoices of this link taken from here are not paid yet: pay one, or try again later'
                said = held_said(mine, now)
            else:
                candidates = [i for i in entry['invoices'] if i['amount'] == amount and usable(i, now)]
                # No set invoice for it: one with no amount of its own, within its bounds.
                if not candidates and least <= amount <= most:
                    candidates = [i for i in entry['invoices'] if i['amount'] == 0 and usable(i, now)]
                # Only an ask the link can answer spends its budget: asks for an amount it has no
                # invoice for kept every payer out for nothing.
                if candidates and not allowed(takes, link, TAKES_PER_MINUTE, now):
                    why = 'too many invoices taken from this link, try again in a minute'
        if why:
            return self.reply(429, {'error': why, **said})
        room = receivable(entry)
        if room is not None and amount > room:
            return self.reply(400, {'error': 'the payee cannot take that much right now'})
        for inv in candidates:
            # The payee's page is usually away: ask the LSP's delivery records, not the tenant.
            delivered = delivery_status(inv['hash'])
            with lock:
                if delivered not in (None, 'failed'):
                    # A payment for it reached the LSP: it leaves the link.
                    entry['invoices'] = [i for i in entry['invoices'] if i['hash'] != inv['hash']]
                    entry.setdefault('spent', {})[inv['hash']] = inv['amount'] or amount
                    links_save()
                    continue
                if not usable(inv, time.time()):
                    continue
                # Another ask from the same client may have taken its last place meanwhile.
                full = client is not None and len(held.setdefault((link, client), {})) >= TAKES_HELD
                if not full:
                    inv['taken'] = int(time.time())
                    if client is not None:
                        held[(link, client)][inv['hash']] = inv['taken']
                    links_save()
            if full:
                with lock:
                    said = held_said(held.get((link, client), {}), time.time())
                return self.reply(429, {'error': 'invoices of this link taken from here are not paid yet: pay one, or try again later', **said})
            # No amount in the log (PRIVACY.md, layer 2): the hash's start is enough to follow it.
            log('link take', link, inv['hash'][:12])
            # The gateway knows this invoice is the payee's: its watch is the payee's.
            push_watch(entry['tenant'], inv['hash'], amount, mine=True, token=token)
            return self.reply(200, {'invoice': inv['invoice'], 'payment_hash': inv['hash'], 'amount': str(amount),
                                    'open': inv['amount'] == 0, 'expires': inv['expires'], 'sig': inv.get('sig')})
        # None kept for it: one made on the spot by the payee's page, while it is here (live_ask).
        with lock:
            here = entry['tenant'] in present
        # Only an ask the payee's page is here to answer spends the link's budget, as for kept ones.
        if token is None and 0 < amount <= LIVE_MOST and here:
            with lock:
                busy = not allowed(takes, link, TAKES_PER_MINUTE, time.time())
            if busy:
                return self.reply(429, {'error': 'too many invoices taken from this link, try again in a minute'})
            inv = live_ask(entry, amount)
            if inv:
                with lock:
                    inv['taken'] = int(time.time())
                    entry['invoices'] = entry['invoices'] + [inv]
                    if client is not None:
                        held.setdefault((link, client), {})[inv['hash']] = inv['taken']
                    links_save()
                log('link take live', link, inv['hash'][:12])
                push_watch(entry['tenant'], inv['hash'], amount, mine=True, token=token)
                return self.reply(200, {'invoice': inv['invoice'], 'payment_hash': inv['hash'], 'amount': str(amount),
                                        'open': False, 'live': True, 'expires': inv['expires'], 'sig': inv.get('sig')})
        return self.reply(409, {'error': 'none left for that amount; the payee makes more when they open their page'})

    def link_status(self, entry, payment_hash):
        with lock:
            known = any(i['hash'] == payment_hash for i in entry['invoices']) or payment_hash in entry.get('spent', {})
            here = entry['tenant'] in present
        if not is_hash(payment_hash) or not known:
            return self.reply(404, {'error': 'not an invoice of this link'})
        # Read from the LSP's delivery records, which never wakes the payee's tenant.
        return self.reply(200, {'delivery': delivery_status(payment_hash), 'here': here})

    def link_hub_pay(self, entry, body):
        if entry.get('token'):
            return self.reply(400, {'error': 'the lab hub pays CKB, and this link takes ' + entry['token']})
        payment_hash = str(body.get('payment_hash', ''))
        with lock:
            inv = next((i for i in entry['invoices'] if i['hash'] == payment_hash and i.get('taken')), None)
        if not inv or not inv.get('payee'):
            return self.reply(400, {'error': 'take an invoice from this link first'})
        if inv['amount'] > HUB_LINK_MAX:
            return self.reply(400, {'error': f'the lab hub pays up to {HUB_LINK_MAX // 10**8} CKB'})
        if delivery_status(payment_hash) not in (None, 'failed'):
            return self.reply(400, {'error': 'that invoice is being paid already'})
        now = time.time()
        with lock:
            paid_today[:] = [x for x in paid_today if now - x < 86400]
            if len(paid_today) >= PAY_PER_DAY:
                return self.reply(429, {'error': 'the lab hub has paid enough today'})
            paid_today.append(now)
        threading.Thread(target=hub_pay, args=(entry['tenant'], payment_hash, inv['payee'], inv['amount']), daemon=True).start()
        return self.reply(200, {'paying': True})

    def backup_put(self, t, device, body):
        """Keep tenant `t`'s sealed copy (`body`: version, iv, ciphertext, and the owner and access
        hash it is found by): (status, answer)."""
        if not device or not lease(t, device):
            return 409, {'error': 'this signer is open on another device'}
        version = int(body.get('version', 0))
        fine, opened = keep_terms(t, len(str(body.get('ciphertext', ''))), backup_load(t))
        if not fine:
            return 403, {'error': 'no channel here to keep a copy of'}
        with lock:
            saved = backup_load(t)
            # The same copy again: kept already, its answer lost on the way (the page sends it again).
            if saved and version == saved['version'] and str(body.get('iv')) == saved['iv'] and str(body.get('ciphertext')) == saved['ciphertext']:
                return 200, {'version': version}
            if saved and version <= saved['version']:
                return 409, {'error': 'backup version %d is not newer than %d' % (version, saved['version'])}
            os.makedirs(BACKUPS, mode=0o700, exist_ok=True)
            tmp = backup_path(t) + '.tmp'
            # The hash of the passkey's access code, which /backup/get and /backup/find
            # ask for; kept from the last backup when a page does not send it.
            access_hash = body.get('access_hash')
            if not (isinstance(access_hash, str) and len(access_hash) == 64 and all(c in '0123456789abcdef' for c in access_hash)):
                access_hash = saved.get('access_hash') if saved else None
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
                json.dump({'version': version, 'iv': str(body['iv']), 'ciphertext': str(body['ciphertext']),
                           'access_hash': access_hash, 'updated': int(time.time()),
                           'created': (saved or {}).get('created', (saved or {}).get('updated', int(time.time()))),
                           'opened': opened or bool((saved or {}).get('opened', saved is not None))}, f)
            os.replace(tmp, backup_path(t))
            owner = body.get('owner')
            if is_hash(owner) and access_hash:
                owners = owners_load()
                k = index_key(owner, access_hash)
                kept = owner_tenants(owners, k)
                # A tenant is filed under the key of its last backup only: its page sends
                # the one owner its channel was funded from, and its backup answers to its
                # last code alone, so no other key could find it. Filed under every owner
                # it named, one tenant grew the index without end.
                before = [x for x in owners if x != k and t in owner_tenants(owners, x)]
                if kept[:1] != [t] or before:
                    for x in before:
                        rest = [y for y in owner_tenants(owners, x) if y != t]
                        if rest:
                            owners[x] = rest
                        else:
                            del owners[x]
                    owners[k] = [t] + [x for x in kept if x != t][:OWNER_KEEP - 1]
                    owners_trim(owners, k)
                    owners_save(owners)
        return 200, {'version': version}

    def sign(self, body, token):
        """A signature and the backup of the state that made it, in one request: the backup is kept
        first and the signature goes to the LSP only then, as when the page sent them one after the
        other (/backup/put, then /rpc), a round trip less for each signature. The answer is the
        signature's, as /rpc gives it, beside the version kept; a backup refused sends nothing on."""
        t = self.tenant(token)
        if not t:
            return self.reply(401, {'error': 'unknown tenant token'})
        rpc, backup = body.get('rpc'), body.get('backup')
        if not isinstance(rpc, dict) or rpc.get('method') != 'submit_channel_signature' or not isinstance(backup, dict):
            return self.reply(400, {'error': 'a signature and its backup'})
        # Before the lease, as at /rpc.
        if said_bye(t):
            return self.reply(409, {'error': 'this page said bye: say hello again'})
        status, kept = self.backup_put(t, self.headers.get('x-device', ''), backup)
        if status != 200:
            return self.reply(status, kept)
        self.wrap = lambda answer: {'backup_version': kept['version'], 'answer': answer}
        return self.rpc(rpc, token)

    def wait(self, body, token):
        """A page waits here for its tenant's next change at the LSP, its loop's next round then
        at once (tenant_events.py)."""
        t = self.tenant(token)
        if not t:
            return self.reply(401, {'error': 'unknown tenant token'})
        if not activity:
            return self.reply(200, {'seq': 0, 'live': False, 'asks': asks_for(t)})
        since = body.get('since')
        seq, live = activity.wait(t, since if isinstance(since, int) else -1, WAIT_SECONDS)
        return self.reply(200, {'seq': seq, 'live': live, 'asks': asks_for(t)})

    def next_request(self, t, body, token):
        """After a signature, the channel's next signing request, read here as the LSP makes it,
        waiting at most the page's own round trip (x-next-wait-ms): the page's signer takes it from
        this answer instead of asking again over the network, a round trip less a signature (12 of
        a payment's). None for a page that does not say it reads it."""
        try:
            wait_ms = min(int(self.headers.get('x-next-wait-ms') or 0), NEXT_WAIT_MAX_MS)
        except ValueError:
            return None
        params = body.get('params') or [None]
        channel_id = params[0].get('channel_id') if isinstance(params[0], dict) else None
        if wait_ms <= 0 or not channel_id:
            return None
        ask = {'jsonrpc': '2.0', 'id': body.get('id'), 'method': 'get_channel_signing_status', 'params': [{'channel_id': channel_id}]}
        end = time.monotonic() + wait_ms / 1000
        seq = activity.seq_of(t) if activity else None
        while True:
            status = lsp(ask, token)
            asked = ((status.get('result') or {}).get('status') or {}).get('type')
            left = end - time.monotonic()
            # Not asked yet: read again once the tenant's next change comes, while there is time.
            if asked != 'NoSignatureRequired' or left <= 0 or not activity:
                return status
            seq, live = activity.wait(t, seq, left)
            if not live:
                return status

    def known_root(self, body):
        """Whether a registration is of a tenant this gateway registered before (a renewal)."""
        params = (body.get('params') or [None])[0]
        t = tenant_of_root(params.get('root_signer_pubkey')) if isinstance(params, dict) else None
        if not t:
            return False
        with lock:
            return t in set(tenants.values())

    def rpc(self, body, token):
        method = body.get('method')
        if method in REGISTRATION:
            # The new LSP has no registry nonce: a signer that asks for one is told so here, plainly, and
            # registers with its own request id (the LSP itself would only say Unauthorized).
            if method == 'lsp_get_tenant_registry_nonce' and LSP_LINE == '3':
                # A signer of the LSP2 line asks this first: it stops here, told nothing of how
                # this LSP registers, so it never signs for a channel of this line.
                return self.reply(200, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {
                    'code': -32601, 'message': 'this wallet is too old for this LSP: reload the page for the new one'}})
            if method == 'lsp_get_tenant_registry_nonce' and lsp_api() == 'new':
                return self.reply(200, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {
                    'code': -32601, 'message': 'lsp_get_tenant_registry_nonce is gone: register with a request id and signed_at',
                    'data': {'registry': 'v2', 'lsp_node_id': LSP_PUBKEY}}})
            if method == 'lsp_register_tenant' and self.known_root(body):
                # A token renewed (tokens expire on the LSP3 line): the tenant is counted already,
                # so neither cap refuses it; a full LSP must not lock out a tenant it holds.
                pass
            elif method == 'lsp_register_tenant':
                live = live_tenants()
                client = self.client()
                now = time.monotonic()
                with lock:
                    full = tenants_counted(live, now) >= MAX_TENANTS
                    fine = full or client is None or allowed(registering, client, REGISTER_PER_CLIENT, now, REGISTER_WINDOW)
                if full:
                    # MAX_TENANTS=0 is an LSP not yet open to wallets, not a full one.
                    why = 'this LSP is not open to new wallets yet' if MAX_TENANTS <= 0 else 'the trial LSP is full'
                    return self.reply(200, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -1, 'message': why}})
                if not fine:
                    return self.reply(200, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -1, 'message': 'too many new channels from here: try again in a few minutes'}})
            r = lsp(body, OPERATOR)
            if method == 'lsp_register_tenant' and 'result' in r:
                with lock:
                    tenants[r['result']['access_token']] = r['result']['tenant']['tenant_id']
                    registered_at[r['result']['tenant']['tenant_id']] = time.monotonic()
                    save()
                log('registered', r['result']['tenant']['tenant_id'][:12])
            return self.reply(200, r)
        t = self.tenant(token)
        if not t:
            return self.reply(401, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32001, 'message': 'unknown tenant token'}})
        if method not in tenant_methods():
            return self.reply(403, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32601, 'message': f'{method} is not open to tenants here'}})
        device = self.headers.get('x-device', '')
        # Before the lease: a call refused for its bye must not hold the signer for LEASE_SECONDS, or
        # the device the channel is brought to has its first backup refused.
        if said_bye(t):
            return self.reply(409, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32005, 'message': 'this page said bye: say hello again'}})
        if not device or not lease(t, device):
            return self.reply(409, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32002, 'message': 'this signer is open on another device'}})
        refused = fee_refusal(t, method, body) or renew_refusal(t, method, body)
        if refused:
            return self.reply(200, refused)
        # A token opening: only of a token named here, and with its fee priced (FIBER_TOKENS).
        refused = token_refusal(t, body) if method == 'open_tenant_channel' else None
        if refused:
            return self.reply(200, refused)
        # The free room is CKB room: a token channel's room is the LSP's token, counted at /lsp/capacity.
        if method == 'open_tenant_channel' and opening_token(body) is None and free_room_full(pays_only(self.headers)):
            return self.reply(200, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32007, 'message': 'the free room to receive is all in use here: try again later'}})
        # Before the LSP builds it, so a wallet past its cap signs and spends nothing (WALLET_CAP); said
        # before it waits its turn, and counted again at its turn (below).
        capped = wallet_refusal(t, body) if method == 'open_tenant_channel' else None
        if capped:
            return self.reply(200, capped)
        # Its fee in its funding, as asked (OPENING_FEE_IN_FUNDING), before the LSP builds anything.
        refused = fee_in_funding_refusal(t, body) if method == 'open_tenant_channel' else None
        if refused:
            return self.reply(200, refused)
        # An opening waits its turn below instead.
        if method != 'open_tenant_channel' and not may_wake(t):
            return self.reply(200, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32004, 'message': 'busy: no room for another channel being set up; ask again in a few seconds'}})
        touch(t)
        started = time.monotonic()
        if method == 'open_tenant_channel':
            ahead = turn_of(t)
            if ahead is not None:
                # The page waits and asks again ("busy: N ahead").
                return self.reply(200, {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32003, 'message': f'busy: {ahead} ahead; ask again in a few seconds'}})
            # Its turn: counted for its wallet until the LSP answers it, in one lock with the count, so
            # of two at once one is refused here; and one built since its first count refuses it now.
            capped = wallet_refusal(t, body, hold=True)
            if capped:
                with lock:
                    opening_now.discard(t)
                return self.reply(200, capped)
            answer = None
            try:
                if room_for_opening(t, body, pays_only(self.headers)) is False:
                    answer = {'jsonrpc': '2.0', 'id': body.get('id'), 'error': {'code': -32013, 'message': 'room_unknown: the LSP cannot fund this opening just now, nothing was spent; try again later'}}
                else:
                    answer = open_on_lsp(body, token)
                    if 'result' in answer and not fee_output_built(body, answer):
                        # The page's signer refuses it too; it is not handed back to be signed.
                        log('opening refused, the funding built lacks the fee output asked', t[:12])
                        answer = {'jsonrpc': '2.0', 'id': body.get('id'),
                                  'error': {'code': -32014, 'message': 'opening_fee_in_funding: the funding the LSP built does not pay the fee as asked; nothing was spent'}}
            finally:
                with lock:
                    opening_now.discard(t)
                    if building_on(answer):
                        still_building[t] = time.monotonic()
                    wallet_answered(t, body, answer)
        else:
            refused = self_payment_refusal(t, body) if method == 'send_payment' else None
            if refused:
                return self.reply(200, refused)
            answer = lsp(body, token)
            if method == 'replace_channel_signer_nonces' and 'result' in answer:
                threading.Thread(target=close_brought, args=(t,), daemon=True).start()
            if method == 'submit_channel_signature' and 'result' in answer:
                following = self.next_request(t, body, token)
                if following is not None:
                    # How long it was served here, the wait included: the page's own round trip is
                    # the rest, which is what it asks to be waited (a busy LSP is no network).
                    answer = {**answer, 'next_status': following, 'served_ms': round((time.monotonic() - started) * 1000)}
        # A long call (an opening takes seconds) counts until it ends, not only when it began; but a
        # page that said bye while its call was with the LSP is not brought back by it. The call may
        # have woken the tenant after the bye's eviction: put it to sleep again, or a payment goes to
        # a signer that is gone.
        if not evict_if_left(t, started):
            touch(t)
        # An opening built holds the LSP's cells until it is signed (or dropped): /lsp/capacity counts it.
        if method == 'open_tenant_channel' and 'result' in answer:
            with lock:
                building[t] = time.monotonic()
        elif method == 'submit_signed_funding_tx' and 'result' in answer:
            with lock:
                building.pop(t, None)
            with lock:
                opened = wallet_opened.get(t) or {}
                if opened.get('token'):
                    token_submitted[t] = (opened['token'], int(time.time()))
            out = opened.get('fee_out')
            in_funding = None
            if out and fee_on():
                tx_hash = (answer.get('result') or {}).get('funding_tx_hash')
                in_funding = {**out, 'tx': tx_hash} if isinstance(tx_hash, str) else None
                if in_funding is None:
                    log('funding hash not said, fee owed as before', t[:12])
            fee_owed(t, funding_wallet(body) if fee_on() else None, opened.get('token'), opened.get('token_fee'), in_funding)
        return self.reply(200, answer)

    def log_message(self, *a):
        pass


if __name__ == '__main__':
    # After a restart nobody counts as present, so a tenant the old process left awake would never
    # be put back to sleep: count this gateway's awake tenants present now, and the idle rule
    # evicts those whose page does not call within IDLE_SECONDS.
    try:
        awake = {x['tenant_id'] for x in tenant_list(fresh=True) if x['runtime_status'] != 'cold'}
        mine = awake & set(tenants.values())
        with lock:
            for t in mine:
                present[t] = time.monotonic()
        log(len(mine), 'awake tenant(s) counted present')
    except Exception as e:
        log('awake check failed', e)
    try:
        owners_load()  # moves any wallet hash still in the clear under the HMAC
    except Exception as e:
        log('owners index not read:', e)
    threading.Thread(target=evict_idle, daemon=True).start()
    threading.Thread(target=evict_stray, daemon=True).start()
    threading.Thread(target=prune_unfunded, daemon=True).start()
    threading.Thread(target=watch_capacity, daemon=True).start()
    threading.Thread(target=watch_rents, daemon=True).start()
    if EDGE:
        threading.Thread(target=watch_outside, daemon=True).start()
    if SPEND_USD > 0 or OPENING_FEE_USD > 0 or OUTSIDE_MOST_USD > 0 or ROOM_USD > 0 or (RENEW > 0 and RENEW_USD > 0):
        threading.Thread(target=watch_spend_price, daemon=True).start()
    if IDLE:
        threading.Thread(target=watch_idle, daemon=True).start()
    if renew_on():
        threading.Thread(target=watch_renewals, daemon=True).start()
    try:
        import webpush
        vapid = webpush.load_vapid(VAPID)
        threading.Thread(target=notify_held, daemon=True).start()
        if ACCOUNT_LOCK:
            threading.Thread(target=watch_recovery, daemon=True).start()
        else:
            log('recovery watch off: ACCOUNT_LOCK_CODE_HASH is not set')
    except Exception as e:
        log('notifications off:', str(e)[:120])
    if EVENTS_TOKEN_FILE:
        activity = tenant_events.Activity(LSP, open(EVENTS_TOKEN_FILE).read().strip(), log)
        activity.start()
    log(f'listening on 127.0.0.1:{PORT},', len(tenants), 'tenants known')
    Server(('127.0.0.1', PORT), Handler).serve_forever()

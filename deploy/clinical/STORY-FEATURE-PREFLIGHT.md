# Custom story release gate

Before stopping the running service, run `python3 -B deploy/clinical/story_receipt_preflight.py`
from the exact candidate/site checkout with the same checkout `.env` as the
scheduled Clinical task. This is an **opt-in release gate only when promising
“Своя сказка”**. It never stops the phone, changes its current configuration,
contacts the model, or blocks the ordinary boot path and local story catalogue.

Nonzero status means do not advertise or deploy with the custom-story claim.
`static_pass_runtime_unverified` is not feature acceptance: it proves only that
the configured two-role receipt passes the shipped static validator for the
configured local provider. Do not construct a receipt from a test fixture.
Use an operator-attested receipt for the exact generator and validator
deployment, including observed no-truncate/no-shift behavior; this tool
does not issue receipts.

After an independently authorized restart, first run
`python3 -B deploy/clinical/boot.py verify` for the stock stand readiness check.
Then run `python3 -B deploy/clinical/boot.py verify-story` from the canonical
Clinical checkout. The opt-in command checks the authenticated local
`GET /stand/diagnostics` over IPv4 loopback. It requires exactly one possible
IPv4 listener for that address and port (explicit loopback or wildcard), with
its socket inode held by the checked process in the same network namespace.
An IPv6 listener on that port is conservatively treated as ambiguous. It is
read-only, needs no handset interaction and never prints the diagnostics
document. If the
previous PID was recorded by stock `verify`, you can require a different PID
with `verify-story --previous-pid PID`. A different PID is not proof of which
receipt or source revision was loaded; a reused PID is rejected conservatively.

Exit 0 with `runtime_ready_revision_unverified` means the live response reported
`feature_readiness.own_story_6.ready == true` and `state == "ready"` while the
same checked process, namespace and socket were observed before and after
the request. These are point-in-time checks, not a guarantee against a change
that occurs entirely between checks. The status reflects in-memory verification
of both story contracts, provider/validator configuration and
private owned PCM. It is not loaded source attestation, proof of receipt
rotation, or proof of physical menu and voice behavior. Separately verify the
authorized deployment and new process; a Git revision read from disk after
startup is not evidence of the running code. Never paste a credential into
a URL or forward session or trace data.

The engine loads the configured two-role receipt when the engine is created.
Replacing it on disk (even after a static pass) does not refresh the live
engine's copy. At the earliest expiry of either loaded role the running story
gate fails closed. Schedule an operator reminder for renewal before that
earliest expiry, allowing for the next authorized maintenance window. After
renewal, restart only in such a window and re-check the running capability.
The full operator page shows the earliest in-memory deadline in component
details and a local warning in the last 72 hours or after expiry. The warning
yields to a call for help and disappears on stale data. It does not send
notifications, read files, call a model or automatically renew anything.
Allow 48 hours after requalification for remediation and scheduled restart.
Keep an independent operator reminder. A deadline alone never proves readiness. Do not issue or
install a substitute fixture receipt, relax expiration, or reload it implicitly.

On nonzero status do not claim “Своя сказка” is ready. The generic `verify`,
`/ready` and `/health/ready` do not certify custom stories: the phone and local
story catalogue can be usable while this capability is missing or unverified.
The status is omitted when full stand authentication is unavailable; the
restricted operator-view session cannot grant it. Complete the physical
menu and voice checks separately under authorized test conditions.

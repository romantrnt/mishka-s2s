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

After an independently authorized restart, confirm the exact new process is
normally ready. Query GET /stand/diagnostics using the existing authenticated
full stand session or its existing authenticated API tooling. A status-only
operator-view session does not grant this access. Never paste a credential into
a URL or forward session or trace data.

The separate post-start gate is feature_readiness.own_story_6.ready == true
with state == "ready". This reports recorded live verification of both
contracts, provider/validator configuration and private owned PCM, without
performing a model request or rereading the receipt. The field is omitted
when full stand authentication is unavailable. The generic /ready and
/health/ready probes do not certify custom stories: the phone and local story
catalogue can be usable while this capability is missing or unverified.
Do not call it accepted if either gate is missing. Complete the physical
menu and voice checks separately under authorized test conditions.

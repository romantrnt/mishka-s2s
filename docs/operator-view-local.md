# Local operator status account (optional)

This keeps the existing administrator login and API token unchanged. The separate
account may view current handset state, system readiness and help indicators.
There are no controls, raw transcripts, session history, settings, simulator,
reset or other API access for this account. Opening the full panel with the
existing administrator login remains available at /stand/login.

This feature is disabled unless explicitly provisioned. It is for a private
on-site **loopback** connection only. Both socket endpoints and the configured
browser origin must be local. Forwarding/proxy headers are rejected; there is
no automatic LAN, VPN, Caddy or WAN exposure. A relay that cannot provide
these properties will not work. Do not change the current backend bind, disable
TLS, or open ports just to make this role available.

From a private, non-recorded terminal under the service account, create an
owner-only directory outside the source tree. Then run:

```sh
python3 scripts/provision_operator_view.py operator-view /absolute/private/directory/operator-view.json
```

Choose a new password of at least 12 characters. Enter it only at the hidden
local prompt (not in arguments, a browser URL, a chat, or captured console).
The file contains only the independently salted scrypt verifier and login.
Set the protected launcher setting `MISHKA_OPERATOR_VIEW_VERIFIER_FILE` to
that absolute path. The service reads it once at startup, during a planned
restart; don't restart the device while somebody is using the handset.

In a separate on-site browser profile, open
`http://localhost:18025/stand/operator-login` on the actual garage Windows host
with known loopback forwarding, or use its existing configured HTTPS loopback
origin. Verify in the installation's own browser; an HTTP 200 login form is
not an authenticated or ready operator view. Five unsuccessful attempts in
a minute are bounded before expensive verification; session lifetime is 30
minutes, and logout/restart invalidates the viewer session. Rotate by repeating
the local command with explicit `--rotate` and a planned restart. To disable
the feature, remove only the optional launcher setting and perform a planned
restart; no changes to the canonical token are required.

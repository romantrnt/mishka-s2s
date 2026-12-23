# Private clinic display kit

The tracked tree is the canonical source release. The clinic's original CAD,
geometric registration, key artwork, vector-brand paths, rendered photographs
and the compiled bundle containing those inputs are private and are distributed
as a separate, checksum-pinned kit. Do not add them to Git, Git LFS, a public
artifact, or the GitHub release. The kit is not a second application and never
contains authentication configuration or session data.

## Install in the clinical deployment

Use the protected release receipt to select the matching source commit and
display kit. Copy the following files from the privately authorized kit into
`app/foundation/console/`, then verify the exact bytes before startup:

- `cad-outline.json`
- `cad-phone.js`
- `clinic-login-device.svg`
- `clinic.js`
- `device-studio-down.webp`
- `device-studio-up.webp`
- `mishka-brand.svg`
- `studio-registration.json`

With the separately held, trusted manifest, verify the installed kit from the
checkout root:

```sh
python -B deploy/clinical/verify_display_kit.py /path/to/private-display-manifest.json
```

This is a digest/allowlist check, not a signature verifier; obtain the manifest
and assets through the protected deployment channel, independently of the
checkout. Any mismatch stops the release. A plain public checkout without the
kit still serves the original authenticated console. It does not imitate the
approved clinic appearance or fabricate device state.

## Rebuild approved UI

The editable logic, language strings and dependency lock are under
`web/clinic/`. The private editable design package supplies four JSON inputs,
in addition to the required runtime kit above:

- `app/foundation/console/cad-outline.json`
- `app/foundation/console/studio-registration.json`
- `app/foundation/console/key-artwork.json`
- `web/clinic/src/brand-paths.json`

After restoring these trusted inputs, build in an isolated work area (not the
running stand):

```sh
cd web/clinic
npm ci
npm run build
```

The generated `app/foundation/console/clinic.js` embeds private inputs, so its
output remains ignored. Keep the matching editable-input manifest and
runtime-display manifest in the protected release record. Never copy a GPT
Sites preview or synthetic authentication, states, audio or controls into a
clinical installation.

Both console editions use the same live authenticated API. Validate the public
source fallback and the private assembled release separately, including role /
origin / revision enforcement, manual control, actual served assets, and the
ready owner's commit; see the operations runbook. Browser rendering and host
command receipts do not certify physical audio or visible brightness.

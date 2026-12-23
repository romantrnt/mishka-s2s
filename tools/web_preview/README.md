# MISHKA web review

The clinical runtime still uses its authenticated console. This build is a separate, owner-only static review: the real operator renderer and settings form, seven-key model, and shared UI with explicitly fictitious, tab-local fixtures. No microphone, live session, raw journal, tokens, physical device, real voices or recorded visitors are included. The presentation of sample steps and timings is not a hardware test.

From the repo root, use Python 3 and beautifulsoup4: `python3 tools/web_preview/build.py /path/to/empty/dist`. Serve that directory as the web root (absolute asset paths). Only explicitly allowlisted assets are copied. The review Content Security Policy prohibits network connections, media, frames, form submissions and plugins. Synthetic records are stored in sessionStorage for navigation within one tab. Change the scenario to start a new sample. Production pages never import this adapter.

# M Phone UI (sanitized copy)

Sanitized copy of the M phone web app, added Dec 21, 2026. The owner's name is replaced with "the owner", one rig username path is written as `~/m_hub/...`, and one institute label is shortened. No passwords, tokens, private tailnet hostnames, or tailnet addresses are included. The password is never stored in this tree; the server reads a salted hash from a file outside the app folder.

This copy is source for reading. It is not the live install, and the unit file under `server/` is a reference copy only.

## What's new · 2026-12-21

- **3D WebGL dancing M.** `app/m-avatar-3d.js` draws the M avatar with the vendored Three.js r148 build (`app/vendor/three.min.js`, MIT, `app/vendor/THREE-LICENSE.txt`). It follows the four voice states, falls back to the 2D teal mascot if WebGL is missing or the context is lost, respects reduced motion, and releases geometry, materials, textures, and the renderer when a call ends.
- **Blackboard & Agent Watch.** The control sheet can open a read-only blackboard view. The server fetches it only from a fixed loopback URL, does not follow redirects, caps the response, and returns only an allowlisted set of fields. If the board is offline, the page gets a clean offline JSON reply.
- **M Bots switcher.** A top-left control lists the M bots and opens a chosen bot page in a new tab.
- **Phone-camera Flip Scanner.** The Scanner tab has a `QR Scan | Flip Scanner` switch. QR Scan stays the default. Flip Scanner opens the rear camera (or a photo picker), takes Front / Back / Detail shots, asks the local vision model `qwen2.5vl:7b` through loopback Ollama, and shows an AR-style HUD: asking price, original/era, condition, resale, BUY / CHECK / PASS, and estimated net profit. It can speak the verdict through the existing speech endpoint. Sold comps are looked up on the public eBay sold search. If that lookup is blocked or empty, the result stays CHECK with "comps unavailable" and a manual "Open eBay Sold Comps" link. Prices are not invented.

## Layout

- `app/` browser UI
- `server/` standard-library Python server and helpers

Loopback addresses such as `127.0.0.1` are the local bind and local model endpoints, not public hosts.

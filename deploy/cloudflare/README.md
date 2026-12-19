# VFC Analyser on Cloudflare (pywrangler + GitHub)

> **Layout (18 Dec 2026):** everything Cloudflare-only lives in `deploy/cloudflare/` (wrangler.toml, the Worker's
> pyproject.toml / pylock.toml / uv.lock, schema.sql, build_assets.py, src/entry.py, src/cloud_mirror.py, src/d1_copy.py).
> The server and website (app.py, storage.py, db.py, datafiles.py, relay/, static/) are shared with Azure at the repo
> top; build_assets.py copies them into `deploy/cloudflare/src/` and `deploy/cloudflare/dist/`. Run pywrangler from
> `deploy/cloudflare/`, and set **Root directory = deploy/cloudflare** in Workers Builds. Paths like `src/entry.py`
> below are relative to that folder.

Updated 19 Dec 2026 (doctor accounts, D1, download limit); stage 2 of 4 Dec: the whole server on Cloudflare. Deploys happen when Ayush pushes to GitHub
(Workers Builds, deploy command `uv run pywrangler deploy`). Made-up participant data only.

## 1. How it works

```
Browser / Quest ─https/wss─> Worker "vfc-analyser" (src/entry.py, class Default)
                               │  /, /static/...  -> Cloudflare asset CDN (dist/, made by deploy/cloudflare/build_assets.py)
                               └─ /api/*, /ws    -> Durable Object VfcServer "lab" (one copy, its own storage)
                                                      runs app.py + relay/ + storage.py exactly as on the laptop
                                                      data folder /tmp/vfc-data (in memory) <-> object's SQLite storage
```

- **Why one Durable Object:** the headset hub keeps live sockets and test state in memory, and the server uses SQLite
  and files. A Durable Object is a single long-lived copy with storage, so the laptop code runs unchanged.
- **Data (src/cloud_mirror.py):** after every request, and every 2 s while a headset is connected, every new, changed or
  deleted file under the data folder (vfc.db, doctors/, uploads/, reports/, session.json…) is saved to the object's storage
  (tables `vfc_files`, `vfc_file_parts`). When Cloudflare loads the object again, `restore()` writes them back.
  Files ≥ 128 KB (trial CSVs, report PDFs) are then emptied in memory; `datafiles.read_bytes()` fetches them from
  storage. Risk: if Cloudflare unloads the object in the ≤ 2 s between a headset message and the next save, that
  change is lost (an upload itself is saved before its reply is sent).
- **Sign-in:** the `users` and `signins` tables in vfc.db (one sign-in per account; they survive a restart). The admin
  makes the doctors' accounts at `/admin`. The admin's user/password come from Worker secrets, applied at every start like credentials.json.
- **Times:** Cloudflare runs on UTC; `VFC_UTC_OFFSET_MIN = "330"` (wrangler.toml [vars]) keeps dates and test IDs in
  India time (`storage.local_now()`).
- **Code copies:** `deploy/cloudflare/build_assets.py` (run by wrangler before dev/deploy) copies app.py, accounts.py, admin.py, storage.py, datafiles.py,
  db.py and relay/ into src/. The copies are gitignored; edit the originals.

## 1b. D1 (database vfc-db, binding DB)

D1 holds a copy of the study tables (participants, tests, attempts, segments, events, trials), written after every
change by src/d1_copy.py. The server itself reads and writes its own SQLite file in the Durable Object (same code as
the laptop); D1 is for looking at the data and for later analysis. users, signins, audit and headsets are not copied.
Check that a new participant arrived:

```bash
uv run pywrangler d1 execute vfc-db --remote --command "SELECT id, name, created_at FROM participants"
```
or, signed in as the admin, open `/api/d1-status` (rows per table in D1 and on the server).

## 2. Worker settings (dashboard → vfc-analyser → Settings → Variables and Secrets, type **Secret**)

| Name | Value |
|---|---|
| `VFC_ADMIN_USER` | admin |
| `VFC_ADMIN_PASSWORD` | the password (a strong one: the site is public) |
| `UPLOAD_TOKEN` | the `uploadToken` from Login_Screen `Assets/Resources/RemoteConfig.json`, so the current APK can upload |
| `VFC_OLD_DATA_DOCTOR` (optional) | the doctor who gets the participants from before accounts; default doctor1 |

`SESSION_SECRET` is no longer used (can be deleted). Locally, `uv run pywrangler dev` reads `.dev.vars`.

## 3. The Quest

RemoteLink.cs already turns `https://…` into `wss://…/ws` (RemoteLink.cs:510). Put the Worker's address first in
`serverUrls` (Assets/Resources/RemoteConfig.json), e.g. `"https://vfc-analyser.<your-subdomain>.workers.dev"`, keep
the laptop addresses after it, then Tools → VR Vision → Quest: Build APK. No more Wi-Fi address changes.

## 4. Trying it before pushing

```bash
cd ~/Claude/eye_tracking_client_app/deploy/cloudflare
uv run pywrangler dev                    # needs uv >= 0.13.4 and Node; http://localhost:8787
cd ~/Claude/eye_tracking_client_app && .venv/bin/python -m simulator --fast --server http://localhost:8787   # in a second terminal
```

Checked in `pywrangler dev` (4 Dec ~19:30 IST): sign-in, participants, simulator pairing over /ws, a 12-trial session with
uploads, downloads, 3 restarts with nothing lost. Not checked: files >= 128 KB kept only in storage (CSVs are ~26 KB),
and CPU time for bcrypt on the real plan. After a restart, a session waiting in review is gone (data kept). **The Workers Free plan allows 10 ms CPU per request; bcrypt needs more, so the
Workers Paid plan ($5/month) is likely needed.**

## 5. Limits worth knowing
- One object holds everything: fine for one lab (a few headsets), 10 GB storage, 128 MB memory.
- A session ZIP takes at most 15 MB of reports here (`VFC_ZIP_REPORTS_MB`); larger ones are listed in NOT-INCLUDED.txt.
- The live data has no backup yet. After the 19 Dec version moves the files, an older version can't find them.
- Health data on a third-party cloud: made-up data only until ethics/data-protection approval.
- data/, .venv/ were pushed to GitHub before 4 Dec (commits 803bbf8..2ed150d). Rewriting history needs Lakshay.

## 6. Files
`src/entry.py` (Worker + VfcServer), `src/cloud_mirror.py` (data folder <-> storage), `datafiles.py` (reads big files),
`storage.py` (DATA_DIR/credentials from env, `local_now`), `accounts.py` (sign-ins in DB), `app.py` (report download as
bytes, /static mount only if present), `relay/uploads.py` (trial download as bytes), `relay/control.py` (test ID
time), `wrangler.toml` (Durable Object binding + migration v1, [vars]), `deploy/cloudflare/build_assets.py`, `tests/cloudflare/test_cloud.py`.

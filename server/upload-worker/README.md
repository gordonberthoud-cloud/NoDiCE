# NoDiCE upload service

Receives the binaries users agree to share (popup in the Logger's
"Add from A2L…" window) and keeps them in a private Cloudflare R2 bucket.
Free tier is plenty: R2 gives 10 GB free, a zip is about 1 MB.

The app holds no key. The service only accepts new zips (it can't list, read
or delete), each stored once under its SHA-256, with a per-IP hourly limit.

## Set it up (about 10 minutes, all in a web browser)

1. Make a free account at https://dash.cloudflare.com.
2. **R2** (left menu) → enable R2 → **Create bucket** named `nodice-uploads`.
3. **Workers & Pages** → **Create** → **Create Worker** → name it `nodice-upload` → **Deploy**.
4. **Edit code**, replace everything with `worker.js` from this folder → **Deploy**.
5. The worker's **Settings** → **Bindings** → **Add** → **R2 bucket**:
   variable name `BUCKET`, bucket `nodice-uploads` → **Deploy**.
6. Copy the worker's address (like `https://nodice-upload.<you>.workers.dev`) and
   send it over. It goes into `SHARE_URL` in `nodice/share.py` as
   `https://nodice-upload.<you>.workers.dev/upload`, and from that build on
   NoDiCE asks users whether to share.

## Getting the files

R2 → `nodice-uploads` → `uploads/`: each zip holds `binary.bin`,
`labels.csv` (the labels NoDiCE found in it) and `info.json` (NoDiCE version,
file name, date). Download them from the dashboard.

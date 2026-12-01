# rw-share-import

Small service that imports receipt photos and PDFs from a watched folder into
[Receipt Wrangler](https://github.com/Receipt-Wrangler/receipt-wrangler) via Quick Scan,
then removes each file once the receipt is confirmed.

```
watched folder ──(every hour)──► already in RW? ──yes──► delete file
                                      │
                                      no ──► Quick Scan ──(after ≥30 min)──► created? ──yes──► delete file
                                                                               │
                                                                               no ──► retry (max 3 attempts)
```

## How it works
- Picks up images and PDFs from the top level of the folder (subfolders are ignored); files younger than 2 minutes are skipped.
- Each file is uploaded as `<hash>_<original name>`. Receipt Wrangler keeps this name on the receipt image,
  which makes it possible to verify that this exact file was imported.
- Files uploaded manually earlier are recognised by original name and size.
- At most 5 files are uploaded per pass, 20 seconds apart, to stay within Gemini rate limits.
- If a receipt still does not appear after 3 attempts, the file is left in place and a warning is logged.
  See Receipt Wrangler → System Settings → System Tasks for the cause.

## Quick start
1. In Receipt Wrangler create an API key with **Read/Write** scope.
2. `cp env.template .env`, then set `RW_API_KEY` and `SHARE_PATH` (the host folder to watch).
3. `docker compose up -d --build`, then `docker compose logs -f`. While `DRY_RUN=true`
   the service only logs what it would do.
4. When the log output looks right, set `DRY_RUN=false` in `.env` and run `docker compose up -d`.

One-off run without waiting for the interval:

```
docker compose run --rm rw-share-import python importer.py --once
```

## Configuration
| Variable | Default | Description |
|---|---|---|
| `RW_API_KEY` | — | Receipt Wrangler API key (read/write scope) |
| `SHARE_PATH` | `./share` | Host folder mounted into the container as `/share` |
| `RW_GROUP_ID` | empty | Target group ID or name; empty = first regular group |
| `RW_PAID_BY_USER_ID` | empty | Payer user ID, username or display name; empty = group default |
| `RW_STATUS` | `OPEN` | Status assigned to new receipts |
| `INTERVAL_MINUTES` | `60` | Folder scan interval |
| `VERIFY_AFTER_MINUTES` | `30` | Delay before verifying an upload |
| `MIN_FILE_AGE_SECONDS` | `120` | Skip files that may still be copying |
| `MAX_UPLOADS_PER_RUN` / `UPLOAD_PAUSE_SECONDS` | `5` / `20` | Rate limiting |
| `MAX_ATTEMPTS` | `3` | Upload attempts before giving up |
| `DELETE_AFTER_IMPORT` | `true` | Delete files once imported |
| `DRY_RUN` | `true` in template | Log actions without uploading or deleting |

## Tests
```
pip install -r requirements.txt
python -m unittest -v test_importer
```

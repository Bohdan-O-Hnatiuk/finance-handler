# rw-firefly-sync

Small service that turns receipts scanned in [Receipt Wrangler](https://github.com/Receipt-Wrangler/receipt-wrangler)
into transactions in [Firefly III](https://www.firefly-iii.org/) — so a photo of a receipt ends up in the budget automatically.

```
phone photo ──► Receipt Wrangler ──(AI: store, amount, date, category)──► rw-firefly-sync ──► Firefly III
```

## Features
- Polls Receipt Wrangler every N minutes (read-only API key) and creates Firefly transactions
- Purchases → withdrawals, refunds (negative amounts) → deposits
- Category, tags and a link back to the receipt are carried over
- Receipts tagged "cash" can be booked against a separate cash account
- Edited receipts update the existing transaction instead of creating a new one
- Idempotent: every transaction gets `external_id = rw-<receipt id>`, so even if the local state file is lost no duplicates are created
- `DRY_RUN` mode to preview what would be synced
- Runs as a non-root container, config via environment variables, unit-tested with mocked APIs

## Quick start
1. In Receipt Wrangler create an API key with **Read** scope.
2. In Firefly III create a **Personal Access Token** and an asset account (e.g. "Card").
3. `cp env.template .env` and fill `RW_API_KEY`, `FIREFLY_TOKEN`, `FIREFLY_ASSET_ACCOUNT`.
4. `docker compose up -d --build` and check `docker compose logs -f`.
5. When the dry-run output looks right, set `DRY_RUN=false` and `docker compose up -d`.

## Configuration
| Variable | Default | Description |
|---|---|---|
| `RW_API_KEY` | — | Receipt Wrangler API key (read scope) |
| `FIREFLY_TOKEN` | — | Firefly III personal access token |
| `FIREFLY_ASSET_ACCOUNT` | — | Asset account purchases are paid from |
| `FIREFLY_CASH_ACCOUNT` | empty | Optional account for receipts tagged `CASH_TAG` |
| `RW_URL` / `FIREFLY_URL` | `host.docker.internal:8080/8081` | Where the services are reachable from the container |
| `SYNC_STATUSES` | `OPEN,RESOLVED` | Receipt statuses to sync |
| `SYNC_SINCE` | empty | Only sync receipts dated on/after `YYYY-MM-DD` |
| `SYNC_INTERVAL_MINUTES` | `15` | Polling interval |
| `DRY_RUN` | `true` in template | Log actions without writing to Firefly |

## Tests
```
pip install -r requirements.txt
python -m unittest -v test_sync
```

## Notes
- Firefly III supports one category per transaction: the first receipt category becomes the category, the rest become tags.
- State (`state/state.json`) maps receipt IDs to Firefly transaction IDs; it is safe to delete.

# Finance Handler

Self-hosted personal finance stack for Windows + Docker Desktop that turns photos of
receipts into budget transactions automatically.

```
phone ──(Syncthing)──► watched folder ──► rw-share-import ──► Receipt Wrangler ──► rw-firefly-sync ──► Firefly III
                                                              (AI: merchant,                         (budget)
                                                               amount, date,
                                                               category)
```

## Components

| Directory | Description |
|---|---|
| [`firefly-iii/`](firefly-iii) | [Firefly III](https://www.firefly-iii.org/) personal finance manager (MariaDB + cron), port `8081` |
| [`receipt-wrangler/`](receipt-wrangler) | [Receipt Wrangler](https://github.com/Receipt-Wrangler/receipt-wrangler) receipt scanner (SQLite + Redis), port `8080` |
| [`rw-share-import/`](rw-share-import) | Python service: uploads receipt files from a watched folder to Receipt Wrangler via Quick Scan |
| [`rw-firefly-sync/`](rw-firefly-sync) | Python service: creates and updates Firefly III transactions from Receipt Wrangler receipts |

Helper scripts (PowerShell):

| Script | Purpose |
|---|---|
| [`setup.ps1`](setup.ps1) | Generates `.env` files with random secrets and starts Firefly III and Receipt Wrangler |
| [`backup.ps1`](backup.ps1) | Creates a zip backup of both applications (databases, files, configuration) |
| [`register-backup-task.ps1`](register-backup-task.ps1) | Registers a daily hidden Windows scheduled task for `backup.ps1` |
| [`backup-hidden.vbs`](backup-hidden.vbs) | Legacy launcher that runs `backup.ps1` without a window |
| [`syncthing-autostart.ps1`](syncthing-autostart.ps1) | Starts Syncthing hidden at Windows logon (phone → PC file sync) |

## Requirements
- Windows 10/11 with [Docker Desktop](https://www.docker.com/products/docker-desktop/)
- PowerShell 5.1 or later
- Optional: [Syncthing](https://syncthing.net/) to sync receipt photos from a phone

## Getting started

1. **Start the core applications**

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup.ps1
   ```

   Then open Firefly III at <http://localhost:8081> and Receipt Wrangler at <http://localhost:8080>
   and create the user accounts.

2. **Configure the integration services.** Each service has its own README:
   - [`rw-share-import`](rw-share-import/README.md): folder → Receipt Wrangler
   - [`rw-firefly-sync`](rw-firefly-sync/README.md): Receipt Wrangler → Firefly III

   Both start in `DRY_RUN` mode; switch it off once the logs look correct.

3. **Schedule backups**

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\register-backup-task.ps1 -Time 21:00
   ```

   See [RESTORE.md](RESTORE.md) for the restore procedure.

## Configuration and secrets
All secrets live in `.env` files that are excluded from version control. Every
`.env` has a committed counterpart (`env.template` / `db.env.template`) documenting
the available settings. `setup.ps1` generates the secrets for Firefly III and Receipt Wrangler;
the integration services are configured by copying their `env.template` to `.env`.

> **Keep a copy of `receipt-wrangler/.env`.** Without the original `ENCRYPTION_KEY`
> existing Receipt Wrangler data cannot be decrypted. `backup.ps1` includes it in every archive.

## Running tests

```powershell
cd rw-firefly-sync; pip install -r requirements.txt; python -m unittest -v test_sync
cd ..\rw-share-import; python -m unittest -v test_importer
```

Tests run automatically on every push via GitHub Actions.

## License
[MIT](LICENSE)

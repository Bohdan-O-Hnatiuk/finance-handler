# Restoring from a backup

Backups are created by [`backup.ps1`](backup.ps1) as `backup-YYYY-MM-DD_HH-mm.zip`.
Extract the archive to a temporary folder, for example `C:\restore`.

Archive layout:

```
config/
  firefly-iii/        docker-compose.yml, .env, .db.env
  receipt-wrangler/   docker-compose.yml, .env
firefly-db.sql        MariaDB dump of the Firefly III database
firefly-upload.tgz    Firefly III attachments (if any)
receipt-wrangler/
  sqlite/             Receipt Wrangler database
  data/               Receipt files
```

## Receipt Wrangler
1. In the `receipt-wrangler` folder run `docker compose down`.
2. Replace the `sqlite` and `data` folders with the ones from the archive (`receipt-wrangler\sqlite`, `receipt-wrangler\data`).
3. If `.env` is missing, restore it from `config\receipt-wrangler\.env`.
   **Important:** `ENCRYPTION_KEY` must be the same key that was used when the data was created.
4. Run `docker compose up -d`.

## Firefly III
1. If `.env` / `.db.env` are missing, restore them from `config\firefly-iii\`.
2. In the `firefly-iii` folder run `docker compose up -d db` and wait about 20 seconds.
3. Import the database (PowerShell, from `C:\restore`):
   ```powershell
   docker cp .\firefly-db.sql firefly_iii_db:/tmp/firefly.sql
   docker exec firefly_iii_db sh -c 'mariadb -ufirefly -p$MYSQL_PASSWORD firefly < /tmp/firefly.sql'
   ```
4. Restore attachments (if present):
   ```powershell
   docker run --rm -v firefly-iii_firefly_iii_upload:/data -v C:\restore:/backup alpine sh -c "tar xzf /backup/firefly-upload.tgz -C /data"
   ```
5. Run `docker compose up -d`.

## Verifying backups (monthly)
Open the latest archive and confirm that it contains `firefly-db.sql`,
`receipt-wrangler\sqlite\wrangler.sqlite` and your receipt files under `receipt-wrangler\data`.

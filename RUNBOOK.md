# Operations Runbook

## Production shape

- **App server:** Waitress behind a reverse proxy (Nginx/Caddy) with HTTPS termination.
- **Database:** SQLite file at `LAZARO_DB` on persistent storage. MySQL is a
  documented target (`lazaro_resort_mysql.sql`); the Python adapter is not yet
  wired, so do not switch `DB_BACKEND` in production without testing it.
- **Secrets:** `SECRET_KEY`, `MAIL_*`, at iba pang credentials ay nasa `.env`, hindi sa source control.
- **Demo/sample identity:** naka-off sa production maliban na lang kung naka-on ang `IDENTITY_DEMO_MODE` o may admin session.

## First-time setup

1. I-install ang dependencies: `pip install -r requirements.txt`.
2. Kopyahin ang `.env.example` sa `.env` at punan ang values.
3. Siguraduhin na accessible ang MySQL at may permission ang app user na gumawa ng tables.
4. Patakbuhin ang app sa Waitress, hindi sa Flask dev server.

## Backup at restore

- Bago ang anumang schema upgrade, gumawa ng backup ng database.
- Itago ang backup sa labas ng app directory.
- I-verify ang restore procedure sa staging bago ang production migration.
- Ang SQLite legacy backup ay nasa `backups/`; para sa MySQL gamitin ang `mysqldump` o katumbas na tool ng hosting provider.

### Automatic na backup sa labas ng project folder

- Kapag nag-start ang app, gumagawa ito ng snapshot ng database sa labas ng project folder:
  `%LOCALAPPDATA%\LazaroResort\db-backups` sa Windows, `~/.lazaro-resort/db-backups` sa macOS/Linux.
  Hindi ito nabubura kapag ni-extract muli ang project zip.
- Bawat snapshot ay may petsa (`lazaro_resort_startup_*.db`); may `lazaro_resort_latest.db` din
  na laging pinakabago at madaling kopyahin pabalik. 40 ang itinatago (baguhin sa `LAZARO_BACKUP_KEEP`).
- Habang tumatakbo ang server, may snapshot kada 6 oras kung may nabago sa data.
  I-off sa `LAZARO_AUTO_BACKUP=0`, at palitan ang lokasyon sa `LAZARO_SAFE_BACKUP_DIR`.
- Bago mag-restore, patayin ang server: `python tools/restore_safe_backup.py` (listahan),
  tapos `python tools/restore_safe_backup.py latest` (o index/name). Awtomatikong naka-backup
  ang kasalukuyang database bago ito palitan.

## Verification incidents

- Kung maraming false reject: i-check ang lighting, camera permissions, OCR text quality, at `failure_reason` sa verification record.
- Huwag ipakita ang score sa guest. Ang generic failure message ay intentionado.
- Kung Maayos ang OCR pero hindi na-match: hilingin sa guest ang bagong verification sa mas malinaw na ilaw.
- Kung may pagdududa sa ID authenticity: humiling ng bagong verification o makipag-ugnayan nang direkta. Walang image-based review dahil hindi sine-save ang raw images.

## Retention at privacy

- Ang identity fields at descriptors ay a-anonymize pagkatapos maging Confirmed o Completed ang booking.
- Kung may delete/rectify request, i-verify muna ang identity ng requester bago ang pagbabago.
- I-log ang ACTION nang walang PII sa detail kung posible.
- Hindi dapat lumabas ang full ID number, address, o email sa application logs.

## Payments

- Manual ang confirmation ng payments. I-verify ang reference bago i-record.
- Ang refund ay dapat may reason at may audit entry.
- I-monitor ang payments na walang kaugnay na confirmed booking.
- I-archive o tanggalin ang receipt reference images ayon sa retention policy.

## Email

- Kapag hindi configured ang `MAIL_*`, nagla-log lang ang app at hindi nagpapadala.
- Sa production, i-verify ang SMTP/TLS settings bago ang go-live.
- Subaybayan ang failed sends at retries; huwag i-log ang buong email body na may PII.

## Monitoring

- I-monitor ang error rate, response time, failed logins, at verification failure rate.
- I-rate-limit ang public endpoints gaya ng availability, track, at authentication.
- I-rotate ang `SECRET_KEY` at mail credentials ayon sa policy.

## Incident response

1. I-isolate ang apektadong service o account.
2. I-preserve ang logs nang walang karagdagang PII.
3. I-identify kung may na-access na personal data.
4. I-notify ang proper contacts ayon sa data privacy requirements.
5. I-record ang root cause at corrective action.

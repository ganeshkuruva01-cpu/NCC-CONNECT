# NCC Connect

NCC Connect is a Flask website with public NCC information pages, cadet
registration and login, camp registration and attendance, cadet profiles,
parade attendance, certificate progress, and an admin dashboard for managing
cadets, announcements, camps, parades, and certificate progress. Cadets receive
in-app alerts for new announcements and can reply privately to admins; admins
see new replies in their dashboard inbox.

## Run locally

From the project directory in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000`.

The local SQLite database is created as `database.db` and is intentionally
excluded from Git. It contains account and registration data.

## Deploy on Render

1. Push this repository to GitHub.
2. Create a PostgreSQL database with a provider that offers a free tier if you
   need a no-cost option; check its quotas and retention policy. Copy its
   connection URL. Do not commit the URL to the repository.
3. In Render, choose **New → Blueprint**, select the repository, and apply
   `render.yaml`. Set `DATABASE_URL` to the copied connection URL when
   prompted. If the service already exists, add `DATABASE_URL` under its
   **Environment** settings and redeploy.
4. The app uses PostgreSQL whenever `DATABASE_URL` is set and SQLite for local
   development. Render startup fails if `DATABASE_URL` is missing, rather than
   silently using temporary SQLite. The external database is separate from the
   web service, so redeploying the app does not erase its records. New
   PostgreSQL databases start empty; existing records in a previous SQLite
   database are not copied automatically.
5. Render Free services do not provide Shell access. To create the first admin,
   reveal the generated `NCC_CONNECT_ADMIN_SETUP_TOKEN` in the service's
   Environment settings, open `/login`, and enter that key with the new admin
   username and a password of at least 12 characters. Keep the key private; it
   is only needed for initial setup.
6. Use the public Render URL; cadet registration is at `/cadet-register`.

## Camp attendance

The admin dashboard lets an admin verify college NCC membership against the
college's official records. Only verified cadets registered for a camp can
check in. Open the camp's QR check-in from the admin dashboard and close it when
attendance ends; refreshing the QR invalidates the previous one. Admins can
also mark a registered, verified cadet present manually. Cadets sign in, scan
the QR, and confirm check-in. This feature does not collect face or iris data.

Attendance records and verification status are stored in the configured
database. The local `database.db` is not uploaded; existing local account and
registration records must be migrated separately if they are needed online.

Admins verify college NCC membership, schedule parades, record parade roll
calls, and update certificate A/B/C progress. Cadets can update their phone,
course, and academic year, and view their own attendance and certificate
progress. Certificate statuses are administrative tracking only; verify
official eligibility and results with the appropriate NCC authority.

## Email updates and camp reminders

Visitors can subscribe from the homepage. They must confirm the email address;
confirmed subscribers receive announcement and new-camp emails, plus camp
reminders seven days and one day before the start date. Each email includes an
unsubscribe link.

Configure these environment variables to enable delivery. On Render, also set
`DATABASE_URL` to the PostgreSQL connection URL as described above.

- `NCC_CONNECT_SMTP_HOST` and optionally `NCC_CONNECT_SMTP_PORT` (defaults to
  `587`; STARTTLS is required).
- `NCC_CONNECT_EMAIL_FROM`.
- `NCC_CONNECT_SMTP_USERNAME` and `NCC_CONNECT_SMTP_PASSWORD` when the provider
  requires authentication; set both or neither.
- `NCC_CONNECT_PUBLIC_URL` with the deployed HTTPS origin, for example
  `https://your-service.onrender.com`; scheduled emails need this to create
  unsubscribe links.

Run `flask --app app send-camp-reminders` once daily using a scheduler. The
command records each successful delivery so rerunning it will not duplicate
the same reminder. Configure the mail variables and `DATABASE_URL` in the
scheduler environment too.

## Admin password

Signed-in administrators can change their own password from the admin
dashboard by entering the current password and confirming a new password of at
least 12 characters. If an admin has lost their password, run
`flask --app app reset-admin-password` from the deployment environment that
uses the active database; the command prompts for the admin username and a new
password. For a local install, run it from the project directory with the same
Python environment and `NCC_CONNECT_DATABASE` setting used by the app. It
cannot reset a different deployment's database. Render Free has no Shell
access; if its temporary database was reset, create the first admin again at
`/login` with the setup key. Do not delete the database to recover access.

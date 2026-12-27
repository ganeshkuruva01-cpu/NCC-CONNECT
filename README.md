# NCC Connect

NCC Connect is a Flask website with public NCC information pages, cadet
registration and login, camp registration, and an admin dashboard for managing
cadets, announcements, and camps.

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
2. In Render, choose **New → Blueprint**, select the repository, and apply
   `render.yaml`.
3. This Blueprint uses Render's free web-service plan. Free services sleep
   after 15 minutes without traffic and can take about a minute to wake up.
   The SQLite database is temporary: cadet accounts, registrations,
   announcements, camps, and attendance records can be lost when the service
   sleeps, restarts, or redeploys. Use paid hosting with persistent storage if
   this data must last.
4. Render Free services do not provide Shell access. To create the first admin,
   reveal the generated `NCC_CONNECT_ADMIN_SETUP_TOKEN` in the service's
   Environment settings, open `/login`, and enter that key with the new admin
   username and a password of at least 12 characters. Keep the key private; it
   remains available for setup again if the temporary database is reset.
5. Use the public Render URL; cadet registration is at `/cadet-register`.

## Camp attendance

The admin dashboard lets an admin verify college NCC membership against the
college's official records. Only verified cadets registered for a camp can
check in. Open the camp's QR check-in from the admin dashboard and close it when
attendance ends; refreshing the QR invalidates the previous one. Admins can
also mark a registered, verified cadet present manually. Cadets sign in, scan
the QR, and confirm check-in. This feature does not collect face or iris data.

On Render Free, attendance records and verification status are temporary and
may be lost along with the SQLite database.

The Render service uses SQLite in temporary storage. The local `database.db`
is not uploaded; existing local account and registration records must be
migrated separately if they are needed online.

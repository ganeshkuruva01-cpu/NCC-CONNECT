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
3. Check the service and persistent-disk cost shown by Render before creating
   the service.
4. In the deployed service Shell, run
   `python -m flask --app app create-admin` to create the first admin account.
5. Use the public Render URL; cadet registration is at `/cadet-register`.

The Render service uses SQLite on its persistent disk. The local `database.db`
is not uploaded; existing local account and registration records must be
migrated separately if they are needed online.

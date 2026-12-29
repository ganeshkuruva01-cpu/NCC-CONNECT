import click
import hashlib
import ipaddress
import io
import os
import secrets
import sqlite3
import re
import smtplib
import ssl

from dotenv import load_dotenv

load_dotenv()

from datetime import date as date_type, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import qrcode
from qrcode.image.svg import SvgPathImage

from flask import (
    Flask, abort, has_request_context, jsonify, redirect, render_template,
    render_template_string, request, session, url_for
)
from database import get_db_connection
from itsdangerous import BadSignature, URLSafeSerializer
from werkzeug.security import check_password_hash, generate_password_hash
from functools import wraps

app = Flask(__name__)

app.secret_key = os.environ.get("NCC_CONNECT_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("NCC_CONNECT_HTTPS") == "1"

SERVER_HOST = os.environ.get("NCC_CONNECT_HOST", "0.0.0.0")
SERVER_PORT = int(os.environ.get("NCC_CONNECT_PORT", "5000"))
TEMPLATE_FOLDER = Path(__file__).resolve().parent / "templates"


def send_email(recipient, subject, body):
    host = os.environ.get("NCC_CONNECT_SMTP_HOST", "").strip()
    sender = os.environ.get("NCC_CONNECT_EMAIL_FROM", "").strip()
    username = os.environ.get("NCC_CONNECT_SMTP_USERNAME", "").strip()
    password = os.environ.get("NCC_CONNECT_SMTP_PASSWORD", "")
    try:
        port = int(os.environ.get("NCC_CONNECT_SMTP_PORT", "587"))
    except ValueError as error:
        raise RuntimeError("NCC_CONNECT_SMTP_PORT must be a valid port number") from error

    if not host or not sender or not 1 <= port <= 65535:
        raise RuntimeError("Email delivery is not configured")
    if bool(username) != bool(password):
        raise RuntimeError(
            "Configure both NCC_CONNECT_SMTP_USERNAME and "
            "NCC_CONNECT_SMTP_PASSWORD, or neither"
        )

    message = EmailMessage()
    message["Subject"] = " ".join(subject.splitlines())
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)

    with smtplib.SMTP(host, port, timeout=15) as smtp:
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        if username:
            smtp.login(username, password)
        smtp.send_message(message)


def build_public_url(endpoint, **values):
    public_url = os.environ.get("NCC_CONNECT_PUBLIC_URL", "").rstrip("/")
    if public_url:
        path = app.url_map.bind("").build(endpoint, values)
        return f"{public_url}{path}"
    if has_request_context():
        return url_for(endpoint, _external=True, **values)
    raise RuntimeError(
        "Set NCC_CONNECT_PUBLIC_URL to build links for scheduled emails"
    )


def notify_confirmed_subscribers(subject, body):
    conn = get_db_connection()
    try:
        subscribers = conn.execute(
            """
            SELECT id, email
            FROM email_subscriptions
            WHERE is_confirmed=1
            """
        ).fetchall()
    finally:
        conn.close()

    failures = 0
    unsubscribe_serializer = URLSafeSerializer(
        app.secret_key,
        salt="ncc-email-unsubscribe"
    )
    for subscriber in subscribers:
        unsubscribe_token = unsubscribe_serializer.dumps(subscriber["email"])
        unsubscribe_url = build_public_url(
            "unsubscribe_email",
            token=unsubscribe_token
        )
        try:
            send_email(
                subscriber["email"],
                subject,
                f"{body}\n\nUnsubscribe from NCC Connect email: {unsubscribe_url}"
            )
        except (OSError, RuntimeError, smtplib.SMTPException):
            failures += 1
            app.logger.exception(
                "Could not send an NCC Connect email to a subscriber"
            )
    return failures


def allow_subscription_request():
    requester = request.remote_addr or "unknown"
    requester_hash = hashlib.sha256(
        f"{app.secret_key}:{requester}".encode("utf-8")
    ).hexdigest()
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    now = datetime.now(timezone.utc).isoformat()
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM email_subscription_attempts WHERE requested_at < ?",
            ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),)
        )
        count = conn.execute(
            """
            SELECT COUNT(*) FROM email_subscription_attempts
            WHERE requester_hash=? AND requested_at >= ?
            """,
            (requester_hash, cutoff)
        ).fetchone()[0]
        if count >= 5:
            conn.rollback()
            return False
        conn.execute(
            """
            INSERT INTO email_subscription_attempts (requester_hash, requested_at)
            VALUES (?, ?)
            """,
            (requester_hash, now)
        )
        conn.commit()
        return True
    finally:
        conn.close()


# ---------------- FRONTEND ----------------

@app.route("/", endpoint="index")
def home():
    return render_template("index.html")


@app.route("/schedules")
def schedules():
    return render_template("schedules.html")


@app.route("/camps")
def camps():
    return render_template("camps.html")


@app.route("/vacancies")
def vacancies():
    return render_template("vacancies.html")


@app.route("/activities")
def activities():
    return render_template("activities.html")


@app.route("/benefits")
def benefits():
    return render_template("benefits.html")


@app.route("/staff")
def staff():
    return render_template("staff.html")


@app.route("/login")
@app.route("/login.html")
def login():
    return render_template("admin.html")


@app.route("/cadet-login")
@app.route("/cadet-login.html")
def cadet_login_page():
    return render_template("cadet_login.html")


@app.route("/cadet-register")
@app.route("/cadet-register.html")
def cadet_register_page():
    return render_template("cadet_register.html")


@app.route("/cadet-dashboard")
@app.route("/cadet_dashboard.html")
def cadet_dashboard_page():
    if "cadet_id" not in session:
        return redirect(url_for("cadet_login_page"))
    return render_template("cadet_dashboard.html")


@app.route("/attendance/check-in")
def attendance_checkin_page():
    token = request.args.get("token", "")
    if "cadet_id" not in session:
        return redirect(url_for(
            "cadet_login_page",
            next=request.full_path.rstrip("?")
        ))
    return render_template("attendance_checkin.html", token=token)


@app.route("/admin_dashboard.html")
def admin_dashboard_page():
    if "admin_id" not in session:
        return redirect(url_for("login"))
    return render_template("admin_dashboard.html")


@app.route("/<path:filename>")
def frontend_files(filename):
    if not filename.endswith(".html"):
        abort(404)

    template_path = (TEMPLATE_FOLDER / filename).resolve()
    if TEMPLATE_FOLDER.resolve() not in template_path.parents or not template_path.is_file():
        abort(404)

    if filename == "admin_dashboard.html" and "admin_id" not in session:
        return redirect(url_for("login"))
    if filename == "cadet_dashboard.html" and "cadet_id" not in session:
        return redirect(url_for("cadet_login_page"))
    return render_template(filename)


# ---------------- ADMIN AUTH ----------------

def admin_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if "admin_id" not in session:
            return jsonify({"error": "Admin login required"}), 401
        return func(*args, **kwargs)
    return wrapper


def cadet_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if "cadet_id" not in session:
            return jsonify({"error": "Cadet login required"}), 401
        return func(*args, **kwargs)
    return wrapper


def valid_camp_date_range(start_date, end_date):
    if not isinstance(start_date, str) or not isinstance(end_date, str):
        return False
    try:
        start = date_type.fromisoformat(start_date)
        end = date_type.fromisoformat(end_date)
    except ValueError:
        return False
    return start.isoformat() == start_date and end.isoformat() == end_date and end >= start


@app.cli.command("create-admin")
def create_admin():
    username = click.prompt("Admin username").strip()
    password = click.prompt(
        "Admin password",
        hide_input=True,
        confirmation_prompt=True
    )

    if not username or len(password) < 12:
        raise click.ClickException(
            "Username is required and the password must have at least 12 characters."
        )

    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO admins (username, password_hash) VALUES (?, ?)",
            (username, generate_password_hash(password))
        )
        conn.commit()
    except sqlite3.IntegrityError as error:
        conn.rollback()
        raise click.ClickException("That admin username already exists.") from error
    finally:
        conn.close()

    click.echo("Admin account created.")


@app.cli.command("reset-admin-password")
def reset_admin_password():
    username = click.prompt("Admin username").strip()
    password = click.prompt(
        "New admin password",
        hide_input=True,
        confirmation_prompt=True
    )

    if not username or not 12 <= len(password) <= 256:
        raise click.ClickException(
            "Username is required and the password must have 12-256 characters."
        )

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "UPDATE admins SET password_hash=? WHERE username=?",
            (generate_password_hash(password), username)
        )
        if cursor.rowcount == 0:
            raise click.ClickException("That admin username does not exist.")
        conn.commit()
    finally:
        conn.close()

    click.echo("Admin password updated.")


@app.cli.command("send-camp-reminders")
def send_camp_reminders():
    today = date_type.today()
    reminder_dates = (
        (7, (today + timedelta(days=7)).isoformat()),
        (1, (today + timedelta(days=1)).isoformat()),
    )
    unsubscribe_serializer = URLSafeSerializer(
        app.secret_key,
        salt="ncc-email-unsubscribe"
    )
    sent_count = 0
    failures = 0
    conn = get_db_connection()
    try:
        subscribers = conn.execute(
            """
            SELECT id, email
            FROM email_subscriptions
            WHERE is_confirmed=1
            """
        ).fetchall()
        if not subscribers:
            click.echo("No confirmed email subscribers.")
            return

        for days_before, camp_date in reminder_dates:
            camps = conn.execute(
                """
                SELECT id, name, location, start_date, end_date, description
                FROM camps
                WHERE COALESCE(start_date, date)=?
                  AND COALESCE(end_date, date)>=?
                """,
                (camp_date, today.isoformat())
            ).fetchall()
            for camp in camps:
                for subscriber in subscribers:
                    delivered = conn.execute(
                        """
                        SELECT 1 FROM camp_reminder_deliveries
                        WHERE camp_id=? AND subscription_id=? AND days_before=?
                        """,
                        (camp["id"], subscriber["id"], days_before)
                    ).fetchone()
                    if delivered:
                        continue

                    try:
                        unsubscribe_token = unsubscribe_serializer.dumps(
                            subscriber["email"]
                        )
                        unsubscribe_url = build_public_url(
                            "unsubscribe_email",
                            token=unsubscribe_token
                        )
                        body = (
                            f"Reminder: {camp['name']} starts in {days_before} day(s).\n"
                            f"Location: {camp['location']}\n"
                            f"Dates: {camp['start_date']} to {camp['end_date']}\n\n"
                            f"{camp['description'] or ''}\n\n"
                            "Unsubscribe from NCC Connect email: "
                            f"{unsubscribe_url}"
                        )
                        send_email(
                            subscriber["email"],
                            f"NCC Connect camp reminder: {camp['name']}",
                            body
                        )
                    except (OSError, RuntimeError, smtplib.SMTPException):
                        failures += 1
                        app.logger.exception(
                            "Could not send a scheduled camp reminder"
                        )
                        continue

                    conn.execute(
                        """
                        INSERT INTO camp_reminder_deliveries
                            (camp_id, subscription_id, days_before)
                        VALUES (?, ?, ?)
                        """,
                        (camp["id"], subscriber["id"], days_before)
                    )
                    conn.commit()
                    sent_count += 1
    finally:
        conn.close()

    click.echo(f"Sent {sent_count} camp reminder(s).")
    if failures:
        raise click.ClickException(
            f"{failures} reminder email(s) failed; check the server logs."
        )


def is_local_request():
    remote_addr = request.remote_addr
    if not remote_addr:
        return False
    try:
        return ipaddress.ip_address(remote_addr).is_loopback
    except ValueError:
        return False


@app.route("/api/admin/setup-status")
def admin_setup_status():
    setup_token_configured = bool(
        os.environ.get("NCC_CONNECT_ADMIN_SETUP_TOKEN")
    )
    if not is_local_request() and not setup_token_configured:
        return jsonify({"setup_required": False})

    conn = get_db_connection()
    try:
        count = conn.execute("SELECT COUNT(*) FROM admins").fetchone()[0]
    finally:
        conn.close()
    return jsonify({"setup_required": count == 0})


@app.route("/api/admin/setup", methods=["POST"])
def setup_first_admin():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid setup data"}), 400

    if not is_local_request():
        configured_token = os.environ.get("NCC_CONNECT_ADMIN_SETUP_TOKEN", "")
        setup_token = data.get("setup_token", "")
        if (
            not configured_token
            or not isinstance(setup_token, str)
            or not secrets.compare_digest(configured_token, setup_token)
        ):
            return jsonify({"error": "Admin setup is not authorized"}), 403

    username = data.get("username", "")
    password = data.get("password", "")
    confirm_password = data.get("confirm_password", "")
    username = username.strip() if isinstance(username, str) else ""
    password = password if isinstance(password, str) else ""
    confirm_password = (
        confirm_password if isinstance(confirm_password, str) else ""
    )

    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,64}", username):
        return jsonify({
            "error": "Username must be 3-64 letters, numbers, dots, underscores or hyphens"
        }), 400
    if len(password) < 12:
        return jsonify({"error": "Password must be at least 12 characters"}), 400
    if password != confirm_password:
        return jsonify({"error": "Passwords do not match"}), 400

    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        admin_count = conn.execute(
            "SELECT COUNT(*) FROM admins"
        ).fetchone()[0]
        if admin_count:
            conn.rollback()
            return jsonify({"error": "An admin account has already been created"}), 409

        cursor = conn.execute(
            "INSERT INTO admins (username, password_hash) VALUES (?, ?) RETURNING id",
            (username, generate_password_hash(password))
        )
        admin_id = cursor.fetchone()["id"]
        conn.commit()
        session.clear()
        session["admin_id"] = admin_id
        session["admin_username"] = username
        return jsonify({"success": True, "message": "Admin account created"})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"error": "That admin username is already in use"}), 409
    finally:
        conn.close()


@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    data = request.get_json(silent=True) or {}

    username = data.get("username", "")
    password = data.get("password", "")
    username = username.strip() if isinstance(username, str) else ""
    password = password if isinstance(password, str) else ""

    if not username or not password:
        return jsonify({"error": "Enter username and password"}), 400

    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute(
        "SELECT * FROM admins WHERE username=?",
        (username,)
    )
    admin = cursor.fetchone()

    cursor.close()
    conn.close()

    if admin and check_password_hash(admin["password_hash"], password):
        session.clear()
        session["admin_id"] = admin["id"]
        session["admin_username"] = admin["username"]

        return jsonify({
            "success": True,
            "message": "Admin login successful",
            "username": admin["username"]
        })

    return jsonify({
        "success": False,
        "error": "Invalid username or password",
        "message": "Invalid username or password"
    }), 401


@app.route("/api/admin/password", methods=["PUT"])
@admin_required
def change_admin_password():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid password change request"}), 400

    current_password = data.get("current_password", "")
    new_password = data.get("new_password", "")
    confirm_password = data.get("confirm_password", "")
    if not all(
        isinstance(value, str)
        for value in (current_password, new_password, confirm_password)
    ):
        return jsonify({"error": "Enter valid password values"}), 400
    if len(new_password) < 12:
        return jsonify({"error": "New password must have at least 12 characters"}), 400
    if len(new_password) > 256:
        return jsonify({"error": "New password is too long"}), 400
    if new_password != confirm_password:
        return jsonify({"error": "New passwords do not match"}), 400
    if new_password == current_password:
        return jsonify({"error": "Choose a password different from the current one"}), 400

    conn = get_db_connection()
    try:
        admin = conn.execute(
            "SELECT password_hash FROM admins WHERE id=?",
            (session["admin_id"],)
        ).fetchone()
        if not admin or not check_password_hash(
            admin["password_hash"], current_password
        ):
            return jsonify({"error": "Current password is incorrect"}), 403

        conn.execute(
            "UPDATE admins SET password_hash=? WHERE id=?",
            (generate_password_hash(new_password), session["admin_id"])
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"message": "Admin password updated successfully"})


@app.route("/api/cadet/register", methods=["POST"])
def register_cadet():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid registration data"}), 400

    name = data.get("name", "")
    email = data.get("email", "")
    regimental_number = data.get("regimental_number", "")
    password = data.get("password", "")
    confirm_password = data.get("confirm_password", "")

    name = name.strip() if isinstance(name, str) else ""
    email = email.strip().lower() if isinstance(email, str) else ""
    regimental_number = (
        regimental_number.strip()
        if isinstance(regimental_number, str)
        else ""
    )
    password = password if isinstance(password, str) else ""
    confirm_password = (
        confirm_password if isinstance(confirm_password, str) else ""
    )

    if not name or len(name) > 100:
        return jsonify({"error": "Enter a name of 1 to 100 characters"}), 400
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
        return jsonify({"error": "Enter a valid email address"}), 400
    if len(regimental_number) > 40:
        return jsonify({"error": "Regimental number is too long"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    if password != confirm_password:
        return jsonify({"error": "Passwords do not match"}), 400

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            INSERT INTO cadets (name, email, password_hash, regimental_number)
            VALUES (?, ?, ?, ?)
            RETURNING id
            """,
            (
                name,
                email,
                generate_password_hash(password),
                regimental_number or None
            )
        )
        cadet_id = cursor.fetchone()["id"]
        conn.commit()
        session.clear()
        session["cadet_id"] = cadet_id
        session["cadet_name"] = name
        return jsonify({"success": True, "message": "Registration successful"})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"error": "An account with that email already exists"}), 409
    finally:
        conn.close()


@app.route("/api/cadet/login", methods=["POST"])
def cadet_login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid login data"}), 400

    email = data.get("email", "")
    password = data.get("password", "")
    email = email.strip().lower() if isinstance(email, str) else ""
    password = password if isinstance(password, str) else ""
    if not email or not password:
        return jsonify({"error": "Enter your email and password"}), 400

    conn = get_db_connection()
    try:
        cadet = conn.execute(
            "SELECT id, name, email, password_hash FROM cadets WHERE email=?",
            (email,)
        ).fetchone()
    finally:
        conn.close()

    if not cadet or not check_password_hash(cadet["password_hash"], password):
        return jsonify({"error": "Invalid email or password"}), 401

    session.clear()
    session["cadet_id"] = cadet["id"]
    session["cadet_name"] = cadet["name"]
    return jsonify({"success": True, "message": "Login successful"})


@app.route("/api/cadet/profile")
@cadet_required
def cadet_profile():
    conn = get_db_connection()
    try:
        cadet = conn.execute(
            """
            SELECT id, name, email, regimental_number, phone,
                   college_course, academic_year, college_verified
            FROM cadets WHERE id=?
            """,
            (session["cadet_id"],)
        ).fetchone()
    finally:
        conn.close()

    if not cadet:
        session.clear()
        return jsonify({"error": "Cadet account not found"}), 404
    return jsonify({"cadet": dict(cadet)})


@app.route("/api/cadet/profile", methods=["PUT"])
@cadet_required
def update_cadet_profile():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid profile data"}), 400

    phone = data.get("phone", "")
    college_course = data.get("college_course", "")
    academic_year = data.get("academic_year", "")
    if not all(
        isinstance(value, str)
        for value in (phone, college_course, academic_year)
    ):
        return jsonify({"error": "Profile fields must be text"}), 400

    phone = phone.strip()
    college_course = college_course.strip()
    academic_year = academic_year.strip()
    if len(phone) > 30 or len(college_course) > 100 or len(academic_year) > 30:
        return jsonify({"error": "One or more profile fields are too long"}), 400

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE cadets
            SET phone=?, college_course=?, academic_year=?
            WHERE id=?
            """,
            (phone, college_course, academic_year, session["cadet_id"])
        )
        if cursor.rowcount == 0:
            session.clear()
            return jsonify({"error": "Cadet account not found"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "message": "Profile updated"})


@app.route("/api/cadet/parades")
@cadet_required
def cadet_parades():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT parades.id, parades.name, parades.location,
                   parades.parade_date, parades.notes,
                   parade_attendance.status AS attendance_status
            FROM parades
            LEFT JOIN parade_attendance
              ON parade_attendance.parade_id = parades.id
             AND parade_attendance.cadet_id = ?
            ORDER BY parades.parade_date DESC, parades.id DESC
            """,
            (session["cadet_id"],)
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"parades": [dict(row) for row in rows]})


@app.route("/api/cadet/certificates")
@cadet_required
def cadet_certificates():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT levels.level,
                   COALESCE(cadet_certificates.status, 'Not started') AS status,
                   cadet_certificates.exam_date,
                   cadet_certificates.updated_at
            FROM (
                SELECT 'A' AS level
                UNION ALL SELECT 'B'
                UNION ALL SELECT 'C'
            ) AS levels
            LEFT JOIN cadet_certificates
              ON cadet_certificates.level = levels.level
             AND cadet_certificates.cadet_id = ?
            ORDER BY levels.level
            """,
            (session["cadet_id"],)
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"certificates": [dict(row) for row in rows]})


@app.route("/api/cadet/announcements")
@cadet_required
def cadet_announcements():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT announcements.id, announcements.title, announcements.content,
                   announcements.created_at,
                   CASE
                       WHEN notification.announcement_id IS NULL
                         OR notification.read_at IS NOT NULL THEN 1
                       ELSE 0
                   END AS is_read
            FROM announcements
            LEFT JOIN cadet_announcement_notifications AS notification
              ON notification.announcement_id = announcements.id
             AND notification.cadet_id = ?
            ORDER BY announcements.id DESC
            """,
            (session["cadet_id"],)
        ).fetchall()
        announcement_rows = [dict(row) for row in rows]
        replies = conn.execute(
            """
            SELECT id, announcement_id, content, created_at
            FROM announcement_replies
            WHERE cadet_id=?
            ORDER BY created_at, id
            """,
            (session["cadet_id"],)
        ).fetchall()
    finally:
        conn.close()

    replies_by_announcement = {
        row["id"]: [] for row in announcement_rows
    }
    for reply in replies:
        replies_by_announcement[reply["announcement_id"]].append({
            "id": reply["id"],
            "content": reply["content"],
            "created_at": reply["created_at"],
        })
    for announcement in announcement_rows:
        announcement["my_replies"] = replies_by_announcement[announcement["id"]]
    return jsonify({"announcements": announcement_rows})


@app.route(
    "/api/cadet/announcements/<int:announcement_id>/read",
    methods=["PUT"]
)
@cadet_required
def mark_cadet_announcement_read(announcement_id):
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE cadet_announcement_notifications
            SET read_at=COALESCE(read_at, CURRENT_TIMESTAMP)
            WHERE cadet_id=? AND announcement_id=?
            """,
            (session["cadet_id"], announcement_id)
        )
        if cursor.rowcount == 0:
            return jsonify({"error": "Announcement notification not found"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"message": "Announcement marked as read"})


@app.route(
    "/api/cadet/announcements/<int:announcement_id>/replies",
    methods=["POST"]
)
@cadet_required
def add_cadet_announcement_reply(announcement_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Enter a reply"}), 400

    content = data.get("content", "")
    content = content.strip() if isinstance(content, str) else ""
    if not content:
        return jsonify({"error": "Enter a reply"}), 400
    if len(content) > 2000:
        return jsonify({"error": "Reply must be 2000 characters or fewer"}), 400

    conn = get_db_connection()
    try:
        announcement = conn.execute(
            "SELECT 1 FROM announcements WHERE id=?",
            (announcement_id,)
        ).fetchone()
        if not announcement:
            return jsonify({"error": "Announcement not found"}), 404

        conn.execute(
            """
            INSERT INTO announcement_replies
                (announcement_id, cadet_id, content)
            VALUES (?, ?, ?)
            """,
            (announcement_id, session["cadet_id"], content)
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"message": "Reply sent to the NCC admin"})


@app.route("/api/public/announcements")
def public_announcements():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, title, content, created_at
            FROM announcements
            ORDER BY id DESC
            LIMIT 5
            """
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"announcements": [dict(row) for row in rows]})


@app.route("/api/public/email-subscriptions", methods=["POST"])
def subscribe_to_email_updates():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Enter a valid email address"}), 400

    email = data.get("email", "")
    email = email.strip().lower() if isinstance(email, str) else ""
    if len(email) > 254 or not re.fullmatch(
        r"[^@\s]+@[^@\s]+\.[^@\s]+", email
    ):
        return jsonify({"error": "Enter a valid email address"}), 400
    if not allow_subscription_request():
        return jsonify({
            "error": "Too many subscription requests. Try again in an hour."
        }), 429

    confirmation_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(confirmation_token.encode("utf-8")).hexdigest()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(hours=24)
    ).isoformat()
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id, is_confirmed FROM email_subscriptions WHERE email=?",
            (email,)
        ).fetchone()
        if existing and existing["is_confirmed"]:
            conn.commit()
            return jsonify({
                "message": "If confirmation is needed, an email will be sent shortly."
            })
        if existing:
            conn.execute(
                """
                UPDATE email_subscriptions
                SET confirm_token_hash=?, expires_at=?
                WHERE id=?
                """,
                (token_hash, expires_at, existing["id"])
            )
        else:
            conn.execute(
                """
                INSERT INTO email_subscriptions
                    (email, confirm_token_hash, expires_at)
                VALUES (?, ?, ?)
                """,
                (email, token_hash, expires_at)
            )
        conn.commit()
    finally:
        conn.close()

    confirmation_url = build_public_url(
        "confirm_email_subscription",
        token=confirmation_token
    )
    try:
        send_email(
            email,
            "Confirm NCC Connect email updates",
            "Confirm your subscription to NCC Connect announcements and camp "
            f"reminders within 24 hours:\n\n{confirmation_url}\n\n"
            "If you did not request this, you can ignore this email."
        )
    except (OSError, RuntimeError, smtplib.SMTPException):
        app.logger.exception("Could not send an email subscription confirmation")
        return jsonify({
            "error": "The confirmation email could not be sent. Try again later."
        }), 503

    return jsonify({
        "message": "Check your inbox and confirm your email within 24 hours."
    })


@app.route("/email/confirm/<token>")
def confirm_email_subscription(token):
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE email_subscriptions
            SET is_confirmed=1, confirm_token_hash=''
            WHERE confirm_token_hash=? AND is_confirmed=0 AND expires_at>?
            """,
            (token_hash, now)
        )
        conn.commit()
        if cursor.rowcount == 0:
            abort(404)
    finally:
        conn.close()
    return render_template_string(
        "<!doctype html><title>Subscription confirmed</title>"
        "<h1>Email updates confirmed</h1>"
        "<p>You will receive NCC Connect announcements and camp reminders.</p>"
    )


@app.route("/email/unsubscribe/<token>", methods=["GET", "POST"])
def unsubscribe_email(token):
    serializer = URLSafeSerializer(
        app.secret_key,
        salt="ncc-email-unsubscribe"
    )
    try:
        email = serializer.loads(token)
    except BadSignature:
        abort(404)

    if request.method == "POST":
        conn = get_db_connection()
        try:
            conn.execute(
                "DELETE FROM email_subscriptions WHERE email=?",
                (email,)
            )
            conn.commit()
        finally:
            conn.close()
        return render_template_string(
            "<!doctype html><title>Unsubscribed</title>"
            "<h1>Email updates stopped</h1>"
            "<p>This address has been removed from NCC Connect email updates.</p>"
        )

    return render_template_string(
        "<!doctype html><title>Unsubscribe</title>"
        "<h1>Stop NCC Connect email updates?</h1>"
        "<form method='post'><button type='submit'>Unsubscribe</button></form>"
    )


@app.route("/api/public/upcoming-camps")
def public_upcoming_camps():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, name, location, start_date, end_date, description
            FROM camps
            WHERE COALESCE(end_date, date) >= ?
            ORDER BY COALESCE(start_date, date), id
            LIMIT 3
            """,
            (date_type.today().isoformat(),)
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"camps": [dict(row) for row in rows]})


@app.route("/api/cadet/camps")
def cadet_camps():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, name, location, start_date, end_date, description
            FROM camps
            ORDER BY start_date, id
            """
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"camps": [dict(row) for row in rows]})


@app.route("/api/cadet/register-camp", methods=["POST"])
@cadet_required
def register_cadet_for_camp():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid camp registration data"}), 400

    try:
        camp_id = int(data.get("camp_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Choose a valid camp"}), 400

    conn = get_db_connection()
    try:
        camp = conn.execute(
            "SELECT id FROM camps WHERE id=?",
            (camp_id,)
        ).fetchone()
        if not camp:
            return jsonify({"error": "Camp not found"}), 404

        conn.execute(
            """
            INSERT INTO camp_registrations (cadet_id, camp_id)
            VALUES (?, ?)
            """,
            (session["cadet_id"], camp_id)
        )
        conn.commit()
        return jsonify({"success": True, "message": "Camp registration successful"})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"error": "You are already registered for this camp"}), 409
    finally:
        conn.close()


@app.route("/api/cadet/my-registrations")
@cadet_required
def cadet_registrations():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT camps.name, camps.location, camps.start_date,
                   camps.end_date, camp_registrations.status,
                   camp_attendance.checked_in_at
            FROM camp_registrations
            JOIN camps ON camps.id = camp_registrations.camp_id
            LEFT JOIN camp_attendance
              ON camp_attendance.camp_id = camp_registrations.camp_id
             AND camp_attendance.cadet_id = camp_registrations.cadet_id
            WHERE camp_registrations.cadet_id=?
            ORDER BY camps.start_date
            """,
            (session["cadet_id"],)
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"registrations": [dict(row) for row in rows]})


def attendance_token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def build_attendance_qr(token):
    checkin_url = url_for(
        "attendance_checkin_page",
        _external=True,
        _scheme="https" if app.config["SESSION_COOKIE_SECURE"] else request.scheme,
        token=token
    )
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=4
    )
    qr.add_data(checkin_url)
    qr.make(fit=True)
    image = qr.make_image(image_factory=SvgPathImage)
    output = io.BytesIO()
    image.save(output)
    return checkin_url, output.getvalue().decode("utf-8")


@app.route("/api/cadet/attendance/check-in", methods=["GET", "POST"])
@cadet_required
def cadet_attendance_checkin():
    if request.method == "GET":
        token = request.args.get("token", "")
    else:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Invalid check-in data"}), 400
        token = data.get("token", "")

    if not isinstance(token, str) or not token or len(token) > 128:
        return jsonify({"error": "Invalid or closed check-in QR"}), 400

    conn = get_db_connection()
    try:
        attendance_session = conn.execute(
            """
            SELECT attendance_sessions.id, attendance_sessions.camp_id,
                   camps.name
            FROM attendance_sessions
            JOIN camps ON camps.id = attendance_sessions.camp_id
            WHERE attendance_sessions.token_hash=?
              AND attendance_sessions.closed_at IS NULL
            """,
            (attendance_token_hash(token),)
        ).fetchone()
        if not attendance_session:
            return jsonify({"error": "This check-in QR is closed or invalid"}), 404

        registration = conn.execute(
            """
            SELECT cadets.college_verified
            FROM camp_registrations
            JOIN cadets ON cadets.id = camp_registrations.cadet_id
            WHERE camp_registrations.camp_id=?
              AND camp_registrations.cadet_id=?
            """,
            (attendance_session["camp_id"], session["cadet_id"])
        ).fetchone()
        if not registration:
            return jsonify({
                "error": "You must be registered for this camp to check in"
            }), 403
        if not registration["college_verified"]:
            return jsonify({
                "error": "College NCC membership must be verified by an admin"
            }), 403

        if request.method == "GET":
            already_checked_in = conn.execute(
                """
                SELECT id FROM camp_attendance
                WHERE camp_id=? AND cadet_id=?
                """,
                (attendance_session["camp_id"], session["cadet_id"])
            ).fetchone() is not None
            return jsonify({
                "camp_name": attendance_session["name"],
                "already_checked_in": already_checked_in
            })

        try:
            conn.execute(
                """
                INSERT INTO camp_attendance (camp_id, cadet_id, method)
                VALUES (?, ?, 'qr')
                """,
                (attendance_session["camp_id"], session["cadet_id"])
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            return jsonify({"error": "Attendance is already recorded"}), 409

        return jsonify({
            "success": True,
            "message": "Attendance recorded for " + attendance_session["name"]
        })
    finally:
        conn.close()


@app.route("/api/cadet/logout", methods=["POST"])
def cadet_logout():
    session.clear()
    return jsonify({"success": True, "message": "Logged out successfully"})


@app.route("/api/admin/logout", methods=["POST"])
def admin_logout():
    session.clear()
    return jsonify({"message": "Logged out successfully"})


# ---------------- ADMIN DASHBOARD STATS ----------------

@app.route("/api/admin/stats")
@admin_required
def admin_stats():
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) AS total FROM cadets")
    cadets = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM camps")
    camps = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM camp_registrations")
    registrations = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM announcements")
    announcements = cursor.fetchone()["total"]

    cursor.close()
    conn.close()

    return jsonify({
        "cadets": cadets,
        "camps": camps,
        "registrations": registrations,
        "announcements": announcements
    })


# ---------------- VIEW / SEARCH CADETS ----------------

@app.route("/api/admin/cadets", methods=["GET"])
@admin_required
def get_cadets():
    search = request.args.get("search", "").strip()

    conn = get_db_connection()
    cursor = conn.cursor()

    sql = """
        SELECT id, name, email, regimental_number, college_verified, created_at
        FROM cadets
        WHERE name LIKE ?
           OR email LIKE ?
           OR regimental_number LIKE ?
        ORDER BY id DESC
    """

    search_value = f"%{search}%"
    cursor.execute(sql, (search_value, search_value, search_value))

    cadets = cursor.fetchall()

    cursor.close()
    conn.close()

    return jsonify([dict(cadet) for cadet in cadets])


@app.route(
    "/api/admin/cadets/<int:cadet_id>/college-verification",
    methods=["POST"]
)
@admin_required
def set_cadet_college_verification(cadet_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get("verified")) is not bool:
        return jsonify({"error": "Choose a valid verification status"}), 400

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "UPDATE cadets SET college_verified=? WHERE id=?",
            (int(data["verified"]), cadet_id)
        )
        if cursor.rowcount == 0:
            return jsonify({"error": "Cadet not found"}), 404
        conn.commit()
    finally:
        conn.close()
    message = (
        "College NCC membership verified"
        if data["verified"]
        else "College NCC verification removed"
    )
    return jsonify({"success": True, "message": message})


@app.route("/api/admin/cadets/<int:cadet_id>/certificates", methods=["GET"])
@admin_required
def get_cadet_certificates(cadet_id):
    conn = get_db_connection()
    try:
        cadet = conn.execute(
            "SELECT id, college_verified FROM cadets WHERE id=?",
            (cadet_id,)
        ).fetchone()
        if not cadet:
            return jsonify({"error": "Cadet not found"}), 404
        if not cadet["college_verified"]:
            return jsonify({
                "error": "College NCC membership must be verified first"
            }), 403

        rows = conn.execute(
            """
            SELECT levels.level,
                   COALESCE(cadet_certificates.status, 'Not started') AS status,
                   cadet_certificates.exam_date
            FROM (
                SELECT 'A' AS level
                UNION ALL SELECT 'B'
                UNION ALL SELECT 'C'
            ) AS levels
            LEFT JOIN cadet_certificates
              ON cadet_certificates.level = levels.level
             AND cadet_certificates.cadet_id = ?
            ORDER BY levels.level
            """,
            (cadet_id,)
        ).fetchall()
    finally:
        conn.close()
    return jsonify({
        "college_verified": bool(cadet["college_verified"]),
        "certificates": [dict(row) for row in rows]
    })


@app.route("/api/admin/certificates")
@admin_required
def get_admin_certificates():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT cadets.id AS cadet_id, cadets.name, cadets.regimental_number,
                   levels.level,
                   COALESCE(cadet_certificates.status, 'Not started') AS status,
                   cadet_certificates.exam_date
            FROM cadets
            CROSS JOIN (
                SELECT 'A' AS level
                UNION ALL SELECT 'B'
                UNION ALL SELECT 'C'
            ) AS levels
            LEFT JOIN cadet_certificates
              ON cadet_certificates.cadet_id=cadets.id
             AND cadet_certificates.level=levels.level
            WHERE cadets.college_verified=1
            ORDER BY cadets.name COLLATE NOCASE, levels.level
            """
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"certificates": [dict(row) for row in rows]})


@app.route(
    "/api/admin/cadets/<int:cadet_id>/certificates/<level>",
    methods=["PUT"]
)
@admin_required
def update_cadet_certificate(cadet_id, level):
    if level not in {"A", "B", "C"}:
        return jsonify({"error": "Choose certificate A, B or C"}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid certificate data"}), 400

    status = data.get("status")
    exam_date = data.get("exam_date", "")
    valid_statuses = {
        "Not started", "In progress", "Exam scheduled", "Passed", "Not passed"
    }
    if not isinstance(status, str) or status not in valid_statuses:
        return jsonify({"error": "Choose a valid certificate status"}), 400
    if not isinstance(exam_date, str):
        return jsonify({"error": "Enter a valid exam date"}), 400
    exam_date = exam_date.strip()
    if exam_date:
        try:
            parsed_date = date_type.fromisoformat(exam_date)
        except ValueError:
            return jsonify({"error": "Enter a valid exam date"}), 400
        if parsed_date.isoformat() != exam_date:
            return jsonify({"error": "Enter a valid exam date"}), 400

    conn = get_db_connection()
    try:
        cadet = conn.execute(
            "SELECT id, college_verified FROM cadets WHERE id=?",
            (cadet_id,)
        ).fetchone()
        if not cadet:
            return jsonify({"error": "Cadet not found"}), 404
        if not cadet["college_verified"]:
            return jsonify({
                "error": "College NCC membership must be verified first"
            }), 403

        conn.execute(
            """
            INSERT INTO cadet_certificates (cadet_id, level, status, exam_date)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(cadet_id, level) DO UPDATE SET
                status=excluded.status,
                exam_date=excluded.exam_date,
                updated_at=CURRENT_TIMESTAMP
            """,
            (cadet_id, level, status, exam_date or None)
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "message": "Certificate progress updated"})


@app.route("/api/admin/parades", methods=["GET"])
@admin_required
def get_admin_parades():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, name, location, parade_date, notes
            FROM parades
            ORDER BY parades.parade_date DESC, parades.id DESC
            """
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"parades": [dict(row) for row in rows]})


@app.route("/api/admin/parades", methods=["POST"])
@admin_required
def create_parade():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid parade data"}), 400

    name = data.get("name", "")
    location = data.get("location", "")
    parade_date = data.get("parade_date", "")
    notes = data.get("notes", "")
    if not all(
        isinstance(value, str)
        for value in (name, location, parade_date, notes)
    ):
        return jsonify({"error": "Parade fields must be text"}), 400

    name = name.strip()
    location = location.strip()
    parade_date = parade_date.strip()
    notes = notes.strip()
    if not name or len(name) > 100 or not location or len(location) > 150:
        return jsonify({"error": "Enter a parade name and location"}), 400
    if len(notes) > 1000:
        return jsonify({"error": "Parade notes are too long"}), 400
    try:
        parsed_date = date_type.fromisoformat(parade_date)
    except ValueError:
        return jsonify({"error": "Enter a valid parade date"}), 400
    if parsed_date.isoformat() != parade_date:
        return jsonify({"error": "Enter a valid parade date"}), 400

    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO parades (name, location, parade_date, notes)
            VALUES (?, ?, ?, ?)
            """,
            (name, location, parade_date, notes)
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "message": "Parade created"})


@app.route("/api/admin/parades/<int:parade_id>/attendance", methods=["GET"])
@admin_required
def get_parade_attendance(parade_id):
    conn = get_db_connection()
    try:
        parade = conn.execute(
            "SELECT id FROM parades WHERE id=?",
            (parade_id,)
        ).fetchone()
        if not parade:
            return jsonify({"error": "Parade not found"}), 404
        rows = conn.execute(
            """
            SELECT cadets.id AS cadet_id, cadets.name,
                   cadets.regimental_number,
                   parade_attendance.status,
                   parade_attendance.updated_at
            FROM cadets
            LEFT JOIN parade_attendance
              ON parade_attendance.cadet_id=cadets.id
             AND parade_attendance.parade_id=?
            WHERE cadets.college_verified=1
            ORDER BY cadets.name COLLATE NOCASE
            """,
            (parade_id,)
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"cadets": [dict(row) for row in rows]})


@app.route(
    "/api/admin/parades/<int:parade_id>/attendance/<int:cadet_id>",
    methods=["PUT"]
)
@admin_required
def set_parade_attendance(parade_id, cadet_id):
    data = request.get_json(silent=True)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("status"), str)
        or data["status"] not in {"Present", "Absent"}
    ):
        return jsonify({"error": "Choose Present or Absent"}), 400

    conn = get_db_connection()
    try:
        eligible = conn.execute(
            """
            SELECT cadets.id FROM cadets
            WHERE cadets.id=? AND cadets.college_verified=1
              AND EXISTS (SELECT 1 FROM parades WHERE parades.id=?)
            """,
            (cadet_id, parade_id)
        ).fetchone()
        if not eligible:
            return jsonify({
                "error": "Verified college cadet or parade not found"
            }), 404
        conn.execute(
            """
            INSERT INTO parade_attendance (parade_id, cadet_id, status)
            VALUES (?, ?, ?)
            ON CONFLICT(parade_id, cadet_id) DO UPDATE SET
                status=excluded.status,
                updated_at=CURRENT_TIMESTAMP
            """,
            (parade_id, cadet_id, data["status"])
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "message": "Parade attendance saved"})


@app.route("/api/admin/parades/<int:parade_id>", methods=["DELETE"])
@admin_required
def delete_parade(parade_id):
    conn = get_db_connection()
    try:
        cursor = conn.execute("DELETE FROM parades WHERE id=?", (parade_id,))
        if cursor.rowcount == 0:
            return jsonify({"error": "Parade not found"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "message": "Parade deleted"})


# ---------------- ADD CADET ----------------

@app.route("/api/admin/cadets", methods=["POST"])
@admin_required
def add_cadet():
    data = request.get_json() or {}

    name = data.get("name", "").strip()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    regimental_number = data.get("regimental_number", "").strip()

    if not name or not email or not password:
        return jsonify({
            "error": "Name, email and password are required"
        }), 400

    password_hash = generate_password_hash(password)

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            INSERT INTO cadets
            (name, email, password_hash, regimental_number)
            VALUES (?, ?, ?, ?)
        """, (name, email, password_hash, regimental_number))

        conn.commit()

        return jsonify({"message": "Cadet added successfully"})

    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"error": "Email already exists or invalid data"}), 409

    finally:
        cursor.close()
        conn.close()


# ---------------- EDIT CADET ----------------

@app.route("/api/admin/cadets/<int:cadet_id>", methods=["PUT"])
@admin_required
def update_cadet(cadet_id):
    data = request.get_json() or {}

    name = data.get("name", "").strip()
    email = data.get("email", "").strip().lower()
    regimental_number = data.get("regimental_number", "").strip()
    password = data.get("password", "")

    if not name or not email:
        return jsonify({"error": "Name and email are required"}), 400

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        if password:
            password_hash = generate_password_hash(password)

            cursor.execute("""
                UPDATE cadets
                SET name=?, email=?, regimental_number=?,
                    password_hash=?
                WHERE id=?
            """, (name, email, regimental_number, password_hash, cadet_id))
        else:
            cursor.execute("""
                UPDATE cadets
                SET name=?, email=?, regimental_number=?
                WHERE id=?
            """, (name, email, regimental_number, cadet_id))

        if cursor.rowcount == 0:
            conn.rollback()
            return jsonify({"error": "Cadet not found"}), 404

        conn.commit()
        return jsonify({"message": "Cadet updated successfully"})

    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"error": "Email already exists or invalid data"}), 409

    finally:
        cursor.close()
        conn.close()


# ---------------- DELETE CADET ----------------

@app.route("/api/admin/cadets/<int:cadet_id>", methods=["DELETE"])
@admin_required
def delete_cadet(cadet_id):
    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        cursor.execute(
            "DELETE FROM camp_registrations WHERE cadet_id=?",
            (cadet_id,)
        )

        cursor.execute(
            "DELETE FROM cadets WHERE id=?",
            (cadet_id,)
        )

        if cursor.rowcount == 0:
            conn.rollback()
            return jsonify({"error": "Cadet not found"}), 404

        conn.commit()
        return jsonify({"message": "Cadet deleted successfully"})

    except sqlite3.Error:
        conn.rollback()
        app.logger.exception("Unable to delete cadet %s", cadet_id)
        return jsonify({"error": "Unable to delete cadet"}), 500

    finally:
        cursor.close()
        conn.close()


# ---------------- ANNOUNCEMENTS ----------------

@app.route("/api/admin/announcements", methods=["GET"])
@admin_required
def get_admin_announcements():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT id, title, content, created_at FROM announcements ORDER BY id DESC"
        ).fetchall()
    finally:
        conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/admin/announcements", methods=["POST"])
@admin_required
def add_announcement():
    data = request.get_json() or {}

    title = data.get("title", "").strip()
    content = data.get("content", "").strip()

    if not title or not content:
        return jsonify({"error": "Enter title and content"}), 400

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            INSERT INTO announcements (title, content)
            VALUES (?, ?)
            RETURNING id
            """,
            (title, content)
        )
        announcement_id = cursor.fetchone()["id"]
        conn.execute(
            """
            INSERT INTO cadet_announcement_notifications
                (cadet_id, announcement_id)
            SELECT id, ?
            FROM cadets
            """,
            (announcement_id,)
        )
        conn.commit()
    finally:
        conn.close()

    notification_failures = notify_confirmed_subscribers(
        f"NCC Connect announcement: {title}",
        content
    )
    response = {"message": "Announcement added successfully"}
    if notification_failures:
        response["notification_warning"] = (
            f"Email could not be delivered to {notification_failures} "
            "subscriber(s). Check the server mail configuration and logs."
        )
    return jsonify(response)


@app.route("/api/admin/announcements/<int:announcement_id>", methods=["PUT"])
@admin_required
def update_announcement(announcement_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid announcement data"}), 400

    title = data.get("title", "")
    content = data.get("content", "")
    title = title.strip() if isinstance(title, str) else ""
    content = content.strip() if isinstance(content, str) else ""
    if not title or not content:
        return jsonify({"error": "Enter title and content"}), 400

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "UPDATE announcements SET title=?, content=? WHERE id=?",
            (title, content, announcement_id)
        )
        if cursor.rowcount == 0:
            return jsonify({"error": "Announcement not found"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"message": "Announcement updated successfully"})


@app.route("/api/admin/announcements/<int:announcement_id>", methods=["DELETE"])
@admin_required
def delete_announcement(announcement_id):
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "DELETE FROM announcements WHERE id=?",
            (announcement_id,)
        )
        if cursor.rowcount == 0:
            return jsonify({"error": "Announcement not found"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"message": "Announcement deleted successfully"})


@app.route("/api/admin/announcement-replies", methods=["GET"])
@admin_required
def get_admin_announcement_replies():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT replies.id, replies.announcement_id, replies.cadet_id,
                   replies.content, replies.created_at, replies.admin_read_at,
                   announcements.title AS announcement_title,
                   cadets.name AS cadet_name, cadets.email AS cadet_email
            FROM announcement_replies AS replies
            JOIN announcements ON announcements.id = replies.announcement_id
            JOIN cadets ON cadets.id = replies.cadet_id
            ORDER BY replies.created_at DESC, replies.id DESC
            """
        ).fetchall()
    finally:
        conn.close()

    replies = [dict(row) for row in rows]
    unread_count = sum(reply["admin_read_at"] is None for reply in replies)
    return jsonify({"replies": replies, "unread_count": unread_count})


@app.route(
    "/api/admin/announcement-replies/<int:reply_id>/read",
    methods=["PUT"]
)
@admin_required
def mark_admin_announcement_reply_read(reply_id):
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE announcement_replies
            SET admin_read_at=COALESCE(admin_read_at, CURRENT_TIMESTAMP)
            WHERE id=?
            """,
            (reply_id,)
        )
        if cursor.rowcount == 0:
            return jsonify({"error": "Announcement reply not found"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"message": "Reply marked as read"})


# ---------------- CREATE CAMP ----------------

@app.route("/api/admin/camps", methods=["GET"])
@admin_required
def get_admin_camps():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, name, location, start_date, end_date, description
            FROM camps
            ORDER BY start_date, id
            """
        ).fetchall()
    finally:
        conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/admin/camps/<int:camp_id>/attendance", methods=["GET"])
@admin_required
def get_camp_attendance(camp_id):
    conn = get_db_connection()
    try:
        camp = conn.execute(
            "SELECT id FROM camps WHERE id=?",
            (camp_id,)
        ).fetchone()
        if not camp:
            return jsonify({"error": "Camp not found"}), 404

        session_open = conn.execute(
            """
            SELECT id FROM attendance_sessions
            WHERE camp_id=? AND closed_at IS NULL
            """,
            (camp_id,)
        ).fetchone() is not None
        rows = conn.execute(
            """
            SELECT cadets.id AS cadet_id, cadets.name,
                   cadets.regimental_number, cadets.college_verified,
                   camp_attendance.checked_in_at,
                   camp_attendance.method
            FROM camp_registrations
            JOIN cadets ON cadets.id = camp_registrations.cadet_id
            LEFT JOIN camp_attendance
              ON camp_attendance.camp_id = camp_registrations.camp_id
             AND camp_attendance.cadet_id = camp_registrations.cadet_id
            WHERE camp_registrations.camp_id=?
            ORDER BY cadets.name COLLATE NOCASE
            """,
            (camp_id,)
        ).fetchall()
        return jsonify({
            "session_open": session_open,
            "cadets": [dict(row) for row in rows]
        })
    finally:
        conn.close()


@app.route(
    "/api/admin/camps/<int:camp_id>/attendance-sessions",
    methods=["POST"]
)
@admin_required
def open_camp_attendance_session(camp_id):
    token = secrets.token_urlsafe(32)
    checkin_url, qr_svg = build_attendance_qr(token)
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        camp = conn.execute(
            "SELECT id FROM camps WHERE id=?",
            (camp_id,)
        ).fetchone()
        if not camp:
            conn.rollback()
            return jsonify({"error": "Camp not found"}), 404

        conn.execute(
            """
            UPDATE attendance_sessions
            SET closed_at=CURRENT_TIMESTAMP
            WHERE camp_id=? AND closed_at IS NULL
            """,
            (camp_id,)
        )
        conn.execute(
            """
            INSERT INTO attendance_sessions (camp_id, token_hash)
            VALUES (?, ?)
            """,
            (camp_id, attendance_token_hash(token))
        )
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception("Unable to open attendance for camp %s", camp_id)
        return jsonify({"error": "Unable to open camp check-in"}), 500
    finally:
        conn.close()
    return jsonify({"success": True, "checkin_url": checkin_url, "qr_svg": qr_svg})


@app.route(
    "/api/admin/camps/<int:camp_id>/attendance-sessions/close",
    methods=["POST"]
)
@admin_required
def close_camp_attendance_session(camp_id):
    conn = get_db_connection()
    try:
        camp = conn.execute(
            "SELECT id FROM camps WHERE id=?",
            (camp_id,)
        ).fetchone()
        if not camp:
            return jsonify({"error": "Camp not found"}), 404
        conn.execute(
            """
            UPDATE attendance_sessions
            SET closed_at=CURRENT_TIMESTAMP
            WHERE camp_id=? AND closed_at IS NULL
            """,
            (camp_id,)
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "message": "Camp check-in closed"})


@app.route(
    "/api/admin/camps/<int:camp_id>/attendance/<int:cadet_id>",
    methods=["POST"]
)
@admin_required
def mark_cadet_attendance(camp_id, cadet_id):
    conn = get_db_connection()
    try:
        registration = conn.execute(
            """
            SELECT cadets.college_verified
            FROM camp_registrations
            JOIN cadets ON cadets.id = camp_registrations.cadet_id
            WHERE camp_registrations.camp_id=?
              AND camp_registrations.cadet_id=?
            """,
            (camp_id, cadet_id)
        ).fetchone()
        if not registration:
            return jsonify({
                "error": "Cadet is not registered for this camp"
            }), 404
        if not registration["college_verified"]:
            return jsonify({
                "error": "College NCC membership must be verified by an admin"
            }), 403

        try:
            conn.execute(
                """
                INSERT INTO camp_attendance (camp_id, cadet_id, method)
                VALUES (?, ?, 'manual')
                """,
                (camp_id, cadet_id)
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            return jsonify({"error": "Attendance is already recorded"}), 409
    finally:
        conn.close()
    return jsonify({"success": True, "message": "Attendance marked manually"})


@app.route("/api/admin/camps", methods=["POST"])
@admin_required
def add_camp():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid camp data"}), 400

    name = data.get("name", "")
    location = data.get("location", "")
    start_date = data.get("start_date", "")
    end_date = data.get("end_date", "")
    description = data.get("description", "")
    name = name.strip() if isinstance(name, str) else ""
    location = location.strip() if isinstance(location, str) else ""
    description = description.strip() if isinstance(description, str) else ""

    if not name or not location:
        return jsonify({"error": "Name and location are required"}), 400
    if not valid_camp_date_range(start_date, end_date):
        return jsonify({
            "error": "Enter valid start and end dates; end date must be on or after start date"
        }), 400

    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO camps (name, location, date, start_date, end_date, description)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (name, location, start_date, start_date, end_date, description))

    conn.commit()
    cursor.close()
    conn.close()

    notification_failures = notify_confirmed_subscribers(
        f"New NCC Connect camp: {name}",
        (
            f"{name}\nLocation: {location}\n"
            f"Dates: {start_date} to {end_date}\n\n{description}"
        )
    )
    response = {"message": "Camp created successfully"}
    if notification_failures:
        response["notification_warning"] = (
            f"Email could not be delivered to {notification_failures} "
            "subscriber(s). Check the server mail configuration and logs."
        )
    return jsonify(response)


@app.route("/api/admin/camps/<int:camp_id>", methods=["PUT"])
@admin_required
def update_camp(camp_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid camp data"}), 400

    name = data.get("name", "")
    location = data.get("location", "")
    start_date = data.get("start_date", "")
    end_date = data.get("end_date", "")
    description = data.get("description", "")
    name = name.strip() if isinstance(name, str) else ""
    location = location.strip() if isinstance(location, str) else ""
    start_date = start_date.strip() if isinstance(start_date, str) else ""
    end_date = end_date.strip() if isinstance(end_date, str) else ""
    description = description.strip() if isinstance(description, str) else ""

    if not name or not location:
        return jsonify({"error": "Name and location are required"}), 400
    if not valid_camp_date_range(start_date, end_date):
        return jsonify({
            "error": "Enter valid start and end dates; end date must be on or after start date"
        }), 400

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE camps
            SET name=?, location=?, date=?, start_date=?, end_date=?, description=?
            WHERE id=?
            """,
            (name, location, start_date, start_date, end_date, description, camp_id)
        )
        if cursor.rowcount == 0:
            return jsonify({"error": "Camp not found"}), 404
        conn.commit()
    finally:
        conn.close()
    return jsonify({"message": "Camp updated successfully"})


@app.route("/api/admin/camps/<int:camp_id>", methods=["DELETE"])
@admin_required
def delete_camp(camp_id):
    conn = get_db_connection()
    try:
        conn.execute("BEGIN")
        exists = conn.execute(
            "SELECT id FROM camps WHERE id=?",
            (camp_id,)
        ).fetchone()
        if not exists:
            conn.rollback()
            return jsonify({"error": "Camp not found"}), 404

        conn.execute(
            "DELETE FROM camp_registrations WHERE camp_id=?",
            (camp_id,)
        )
        conn.execute("DELETE FROM camps WHERE id=?", (camp_id,))
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception("Unable to delete camp %s", camp_id)
        return jsonify({"error": "Unable to delete camp"}), 500
    finally:
        conn.close()
    return jsonify({"message": "Camp and its registrations deleted successfully"})


if __name__ == "__main__":
    app.run(debug=False, host=SERVER_HOST, port=SERVER_PORT)
import click
import hashlib
import ipaddress
import io
import os
import secrets
import sqlite3
import re
from datetime import date as date_type
from pathlib import Path

import qrcode
from qrcode.image.svg import SvgPathImage

from flask import (
    Flask, abort, jsonify, redirect, render_template, request, session, url_for
)
from database import get_db_connection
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
            "INSERT INTO admins (username, password_hash) VALUES (?, ?)",
            (username, generate_password_hash(password))
        )
        conn.commit()
        session.clear()
        session["admin_id"] = cursor.lastrowid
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
            """,
            (
                name,
                email,
                generate_password_hash(password),
                regimental_number or None
            )
        )
        conn.commit()
        session.clear()
        session["cadet_id"] = cursor.lastrowid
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
            "SELECT id, name, email, regimental_number FROM cadets WHERE id=?",
            (session["cadet_id"],)
        ).fetchone()
    finally:
        conn.close()

    if not cadet:
        session.clear()
        return jsonify({"error": "Cadet account not found"}), 404
    return jsonify({"cadet": dict(cadet)})


@app.route("/api/cadet/announcements")
def cadet_announcements():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT id, title, content, created_at FROM announcements ORDER BY id DESC"
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"announcements": [dict(row) for row in rows]})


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


# ---------------- ADD CADET ----------------

@app.route("/api/admin/cadets", methods=["POST"])
@admin_required
def add_cadet():
    data = request.get_json() or {}

    name = data.get("name", "").strip()
    email = data.get("email", "").strip()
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
    email = data.get("email", "").strip()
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
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO announcements (title, content)
        VALUES (?, ?)
    """, (title, content))

    conn.commit()
    cursor.close()
    conn.close()

    return jsonify({"message": "Announcement added successfully"})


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

    return jsonify({"message": "Camp created successfully"})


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
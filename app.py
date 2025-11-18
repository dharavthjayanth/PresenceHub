import os
import csv
from io import StringIO, BytesIO
from datetime import datetime, date, timedelta

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash,
    send_file,
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

from sqlalchemy import UniqueConstraint
from sqlalchemy.exc import IntegrityError

import google.generativeai as genai  # Gemini

# -------------------
# App + DB setup
# -------------------

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "dev_secret_change_me")

db_url = os.getenv("DATABASE_URL")

if db_url:
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
else:
    db_url = "sqlite:///local.db"

app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

# -------------------
# Gemini Setup
# -------------------

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
gemini_model = None

if GEMINI_API_KEY:
    try:
        genai.configure(api_key=GEMINI_API_KEY)
        gemini_model = genai.GenerativeModel("gemini-2.0-flash")
    except Exception as e:
        print("Gemini Init Error:", e)
else:
    print("Gemini key not found — AI disabled.")

# -------------------
# Models
# -------------------

class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.String(50), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="user")  # user/admin
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    attendances = db.relationship("Attendance", backref="user", lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Attendance(db.Model):
    __tablename__ = "attendance"
    __table_args__ = (
        # Enforce: one attendance per user per day at DB level
        UniqueConstraint("user_id", "att_date", name="uniq_user_per_day"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    room = db.Column(db.String(50), nullable=False)
    learning_text = db.Column(db.Text)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    ip_address = db.Column(db.String(50))

    # Pure date (no time) for attendance day
    att_date = db.Column(db.Date, nullable=False, default=date.today)

    # Location
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)


ROOMS = ["Room 1", "Room 2", "Room 3"]

# -------------------
# Helper Functions
# -------------------

def get_current_user():
    if "username" not in session:
        return None
    return User.query.filter_by(user_id=session["username"]).first()


def generate_attendance_csv(records):
    output = StringIO()
    writer = csv.writer(output)

    writer.writerow(
        ["UserID", "Name", "Room", "Learning", "Timestamp", "Date", "Latitude", "Longitude", "IP"]
    )

    for a in records:
        writer.writerow([
            a.user.user_id,
            a.user.name,
            a.room,
            (a.learning_text or "").replace("\n", " "),
            a.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            a.att_date.isoformat() if a.att_date else "",
            a.latitude if a.latitude is not None else "",
            a.longitude if a.longitude is not None else "",
            a.ip_address or "",
        ])

    csv_bytes = output.getvalue().encode("utf-8")
    filename = f"attendance_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    return filename, csv_bytes


def build_ai_context(records):
    lines = []
    for a in records:
        loc = ""
        if a.latitude is not None and a.longitude is not None:
            loc = f" [loc: {a.latitude}, {a.longitude}]"
        lines.append(
            f"- {a.att_date} {a.timestamp.time()} | {a.user.name} ({a.user.user_id}) | {a.room}{loc} | {a.learning_text}"
        )
    return "\n".join(lines)


def cleanup_old_attendance(days: int = 7):
    """Delete attendance older than `days` days based on att_date."""
    cutoff = date.today() - timedelta(days=days)
    deleted = Attendance.query.filter(Attendance.att_date < cutoff).delete()
    db.session.commit()
    if deleted:
        print(f"Cleanup: deleted {deleted} old attendance records older than {days} days.")

# -------------------
# CLI Commands
# -------------------

@app.cli.command("init-db")
def init_db():
    db.create_all()
    print("Database created.")


@app.cli.command("cleanup-attendance")
def cleanup_attendance_cmd():
    cleanup_old_attendance(days=7)
    print("Old attendance cleanup completed.")

# -------------------
# Routes
# -------------------

@app.route("/")
def home():
    return redirect("/login")

# ---------- LOGIN ----------
@app.route("/login", methods=["GET", "POST"])
def login():
    if "username" in session:
        user = get_current_user()
        if user and user.role == "admin":
            return redirect("/admin")
        elif user:
            return redirect("/user")

    if request.method == "POST":
        is_new = request.form.get("is_new")
        role = request.form.get("role")
        user_id = request.form.get("user_id")
        password = request.form.get("password")
        name = request.form.get("name")

        existing = User.query.filter_by(user_id=user_id).first()

        # NEW USER
        if is_new == "on":
            if existing:
                flash("User already exists.", "error")
                return render_template("login.html")

            if not name:
                flash("Please enter your name.", "error")
                return render_template("login.html")

            new_user = User(user_id=user_id, name=name, role="user")
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.commit()

            session["username"] = user_id
            session["role"] = "user"
            return redirect("/user")

        # EXISTING USER LOGIN
        if not existing:
            flash("Not found. Are you a new user?", "error")
            return render_template("login.html")

        if not existing.check_password(password):
            flash("Incorrect password.", "error")
            return render_template("login.html")

        if role == "admin" and existing.role != "admin":
            flash("You are not an admin.", "error")
            return render_template("login.html")

        session["username"] = user_id
        session["role"] = existing.role

        return redirect("/admin" if existing.role == "admin" else "/user")

    return render_template("login.html")

# ---------- USER DASHBOARD ----------
@app.route("/user", methods=["GET", "POST"])
def user_dashboard():
    user = get_current_user()
    if not user or user.role != "user":
        return redirect("/login")

    if request.method == "POST":
        room = request.form.get("room")
        learning = request.form.get("learning_text")

        lat = request.form.get("lat")
        lon = request.form.get("lon")

        today = date.today()

        # App-level check
        existing_today = Attendance.query.filter_by(
            user_id=user.id,
            att_date=today
        ).first()

        if existing_today:
            flash("You already marked attendance today.", "error")
            return render_template("user.html", user=user, rooms=ROOMS)

        latitude = float(lat) if lat not in (None, "", "null") else None
        longitude = float(lon) if lon not in (None, "", "null") else None

        att = Attendance(
            user_id=user.id,
            room=room,
            learning_text=learning,
            ip_address=request.remote_addr,
            latitude=latitude,
            longitude=longitude,
            att_date=today,
        )

        db.session.add(att)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("You already marked attendance today.", "error")
            return render_template("user.html", user=user, rooms=ROOMS)

        flash("Attendance marked!", "success")

    return render_template("user.html", user=user, rooms=ROOMS)

# ---------- ADMIN ----------
@app.route("/admin", methods=["GET", "POST"])
def admin_dashboard():
    admin = get_current_user()
    if not admin or admin.role != "admin":
        return redirect("/login")

    # Auto-clean old attendance (keep last 7 days)
    cleanup_old_attendance(days=7)

    # All records for table & AI
    records = Attendance.query.order_by(Attendance.timestamp.desc()).all()

    # TODAY's records using att_date (fix for timezone issue)
    today_records = Attendance.query.filter_by(att_date=date.today()).all()

    total_users = User.query.filter_by(role="user").count()
    total_present = len(today_records)

    room_counts = {r: 0 for r in ROOMS}
    for a in today_records:
        if a.room in room_counts:
            room_counts[a.room] += 1

    ai_answer = None
    if request.method == "POST":
        question = request.form.get("ai_question")

        if gemini_model and question:
            context = build_ai_context(records[:120])

            prompt = f"""
You are an assistant helping an admin analyze attendance and learning patterns.
Each record includes user, room, date, time, and sometimes location (latitude, longitude).

ATTENDANCE DATA:
{context}

ADMIN QUESTION:
{question}

Highlight any unusual patterns, repeated locations, or attendance anomalies if visible.
Be clear and concise.
"""

            response = gemini_model.generate_content(prompt)
            ai_answer = response.text

    return render_template(
        "admin.html",
        user=admin,
        attendance=records,
        total_users=total_users,
        total_present_today=total_present,
        room_counts=room_counts,
        rooms=ROOMS,
        ai_answer=ai_answer
    )

# ---------- CSV DOWNLOAD ----------
@app.route("/admin/download", methods=["POST"])
def admin_download():
    admin = get_current_user()
    if not admin or admin.role != "admin":
        return redirect("/login")

    f = request.form.get("from_date")
    t = request.form.get("to_date")

    start_d = datetime.strptime(f, "%Y-%m-%d").date()
    end_d = datetime.strptime(t, "%Y-%m-%d").date()

    records = Attendance.query.filter(
        Attendance.att_date >= start_d,
        Attendance.att_date <= end_d
    ).all()

    filename, data = generate_attendance_csv(records)

    return send_file(
        BytesIO(data),
        mimetype="text/csv",
        as_attachment=True,
        download_name=filename
    )

# ---------- LOGOUT ----------
@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


if __name__ == "__main__":
    # For LAN access
    app.run(host="0.0.0.0", port=5000, debug=True)

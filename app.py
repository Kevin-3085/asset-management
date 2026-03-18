from flask import Flask, render_template, request, redirect, session, url_for, send_file
import sqlite3
import os
import math
import random
import joblib
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib import colors
from reportlab.lib import styles
from reportlab.lib.units import inch
from apscheduler.schedulers.background import BackgroundScheduler

app = Flask(__name__)
app.secret_key = "secret123"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "asset_depreciation.db")
MODEL_PATH = os.path.join(BASE_DIR, "asset_life_model.pkl")

# ---------------- DATABASE INIT ----------------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Users Table (Added Role and Email)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            email TEXT UNIQUE,
            password TEXT,
            role TEXT DEFAULT 'Employee' 
        )
    """)

    # Categories Table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            predicted_life INTEGER
        )
    """)
    
    # Pre-populate default categories if empty
    cur.execute("SELECT COUNT(*) FROM categories")
    if cur.fetchone()[0] == 0:
        default_categories = [
            ("IT Assets (Laptops, Servers)", 5),
            ("Vehicles (Cars, Trucks)", 8),
            ("Furniture (Desks, Chairs)", 10),
            ("Machinery (Industrial)", 15)
        ]
        cur.executemany("INSERT INTO categories (name, predicted_life) VALUES (?, ?)", default_categories)

    # Assets Table (Extended)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            category_id INTEGER,
            asset_name TEXT,
            purchase_cost REAL,
            purchase_date DATE,
            salvage_value REAL,
            useful_life INTEGER,
            depreciation_method TEXT,
            depreciation_rate REAL,
            status TEXT DEFAULT 'Active',
            disposal_date DATE,
            sale_price REAL,
            qr_code_path TEXT,
            predicted_life INTEGER,
            next_maintenance_date DATE,
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (category_id) REFERENCES categories(id)
        )
    """)
    
    # Alter assets table to add next_maintenance_date if it implies older db
    try:
        cur.execute("ALTER TABLE assets ADD COLUMN next_maintenance_date DATE")
    except sqlite3.OperationalError:
        pass

    # Maintenance Logs Table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER,
            service_date DATE,
            cost REAL,
            description TEXT,
            FOREIGN KEY (asset_id) REFERENCES assets(id)
        )
    """)

    # Documents Table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER,
            file_type TEXT,
            file_path TEXT,
            FOREIGN KEY (asset_id) REFERENCES assets(id)
        )
    """)

    # Departments Table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS departments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE
        )
    """)
    cur.execute("SELECT COUNT(*) FROM departments")
    if cur.fetchone()[0] == 0:
        cur.executemany("INSERT INTO departments (name) VALUES (?)", [("IT",), ("HR",), ("Finance",), ("Operations",)])

    # Locations Table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            address TEXT
        )
    """)
    cur.execute("SELECT COUNT(*) FROM locations")
    if cur.fetchone()[0] == 0:
        cur.executemany("INSERT INTO locations (name, address) VALUES (?, ?)", [("HQ", "123 Main St"), ("Branch A", "456 Oak Rd"), ("Warehouse 1", "789 Pine Ave")])

    # Audit Logs
    cur.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            action TEXT,
            target_type TEXT,
            target_id INTEGER,
            changes TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)

    # Asset Assignments
    cur.execute("""
        CREATE TABLE IF NOT EXISTS asset_assignments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER,
            user_id INTEGER,
            checkout_date DATE,
            expected_return_date DATE,
            checkin_date DATE,
            status TEXT DEFAULT 'Checked Out',
            notes TEXT,
            FOREIGN KEY (asset_id) REFERENCES assets(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)

    # Alter users table to add email if it doesn't exist
    try:
        cur.execute("ALTER TABLE users ADD COLUMN email TEXT")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email)")
    except sqlite3.OperationalError:
        pass

    # Alter assets table to add enterprise columns if they don't exist
    try:
        cur.execute("ALTER TABLE assets ADD COLUMN department_id INTEGER REFERENCES departments(id)")
    except sqlite3.OperationalError:
        pass
    try:
        cur.execute("ALTER TABLE assets ADD COLUMN location_id INTEGER REFERENCES locations(id)")
    except sqlite3.OperationalError:
        pass
    try:
        cur.execute("ALTER TABLE assets ADD COLUMN tax_method TEXT DEFAULT 'None'")
    except sqlite3.OperationalError:
        pass

    conn.commit()
    conn.close()

init_db()

# Upload directories
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads')
QR_FOLDER = os.path.join(BASE_DIR, 'static', 'qrcodes')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(QR_FOLDER, exist_ok=True)


# ---------------- HELPERS ----------------
import datetime
import qrcode
import pandas as pd
import csv
import io
from flask_mail import Mail, Message

# ---------------- MAIL CONFIG ----------------
app.config['MAIL_SERVER']='smtp.gmail.com'
app.config['MAIL_PORT'] = 465
app.config['MAIL_USERNAME'] = 'your_email@gmail.com' # Configure real email
app.config['MAIL_PASSWORD'] = 'your_password'
app.config['MAIL_USE_TLS'] = False
app.config['MAIL_USE_SSL'] = True
mail = Mail(app)

# ---------------- HELPERS / DEPRECIATION LOGIC ----------------
def get_user(username):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE username=?", (username,))
    row = cur.fetchone()
    conn.close()
    return row

@app.context_processor
def inject_user_role():
    """ Globally injects the current user's role into all Jinja templates """
    role = 'Guest'
    username = session.get("user")
    if username:
        user = get_user(username)
        if user:
            role = user['role']
    return dict(user_role=role)

def log_audit(user_id, action, target_type, target_id, changes):
    """ Enterprise Audit Logging """
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO audit_logs (user_id, action, target_type, target_id, changes)
        VALUES (?, ?, ?, ?, ?)
    """, (user_id, action, target_type, target_id, changes))
    conn.commit()
    conn.close()

def calculate_depreciation(cost, salvage, life, method, rate=0, purchase_date=None, units_produced=None, total_units=None):
    """
    Enterprise Depreciation Engine
    Handles pro-rata (partial year) depreciation if purchase_date is provided.
    Returns: list of tuples (year_label, dep_expense, accum_dep, book_value)
    """
    if not purchase_date:
        purchase_date = datetime.date.today()
    elif isinstance(purchase_date, str):
        try:
            purchase_date = datetime.datetime.strptime(purchase_date, '%Y-%m-%d').date()
        except ValueError:
            purchase_date = datetime.date.today()

    # Calculate pro-rata fraction for Year 1
    days_in_first_year = (datetime.date(purchase_date.year, 12, 31) - purchase_date).days + 1
    yr1_fraction = days_in_first_year / 365.25
    
    report = []
    book_value = cost
    accum_dep = 0

    if method == "Units of Production":
        # Specific logic for UoP: (Cost - Salvage) / Total Units * Units Produced this period
        if not total_units or not units_produced:
            return [(1, 0, 0, cost)] # Needs inputs
        dep_per_unit = (cost - salvage) / total_units
        dep_expense = dep_per_unit * units_produced
        if book_value - dep_expense < salvage:
            dep_expense = book_value - salvage
        book_value -= dep_expense
        accum_dep += dep_expense
        return [("Current", round(dep_expense, 2), round(accum_dep, 2), round(book_value, 2))]

    depreciable_base = cost - salvage

    if method == "SLM":
        annual_dep = depreciable_base / life
        
        # Year 1
        yr1_dep = annual_dep * yr1_fraction
        book_value -= yr1_dep
        accum_dep += yr1_dep
        report.append((purchase_date.year, round(yr1_dep, 2), round(accum_dep, 2), round(book_value, 2)))
        
        # Middle Years
        for i in range(1, life):
            dep = annual_dep
            if book_value - dep < salvage:
                dep = book_value - salvage
            book_value -= dep
            accum_dep += dep
            report.append((purchase_date.year + i, round(dep, 2), round(accum_dep, 2), round(book_value, 2)))
            
        # Last Year (Remaining fraction)
        rem_dep = annual_dep * (1 - yr1_fraction)
        if rem_dep > 0 and book_value - rem_dep >= salvage:
            book_value -= rem_dep
            accum_dep += rem_dep
            report.append((purchase_date.year + life, round(rem_dep, 2), round(accum_dep, 2), round(book_value, 2)))

    elif method == "WDV" or method == "Declining Balance":
        if rate == 0:
            # Calculate implicit rate if none provided: 1 - (salvage/cost)^(1/life)
            rate = (1 - (salvage / cost)**(1/life)) * 100 if cost > 0 else 0
        
        yr1_dep = (book_value * (rate / 100)) * yr1_fraction
        book_value -= yr1_dep
        accum_dep += yr1_dep
        report.append((purchase_date.year, round(yr1_dep, 2), round(accum_dep, 2), round(book_value, 2)))
        
        for i in range(1, life):
            dep = book_value * (rate / 100)
            if book_value - dep < salvage:
                dep = book_value - salvage
            book_value -= dep
            accum_dep += dep
            report.append((purchase_date.year + i, round(dep, 2), round(accum_dep, 2), round(book_value, 2)))

    elif method == "DDB": # Double Declining Balance
        slm_rate = 1 / life
        ddb_rate = slm_rate * 2
        
        yr1_dep = (book_value * ddb_rate) * yr1_fraction
        book_value -= yr1_dep
        accum_dep += yr1_dep
        report.append((purchase_date.year, round(yr1_dep, 2), round(accum_dep, 2), round(book_value, 2)))
        
        for i in range(1, life):
            dep = book_value * ddb_rate
            if book_value - dep < salvage:
                dep = book_value - salvage
            book_value -= dep
            accum_dep += dep
            report.append((purchase_date.year + i, round(dep, 2), round(accum_dep, 2), round(book_value, 2)))

    elif method == "SYD": # Sum of Years Digits
        syd_denominator = (life * (life + 1)) / 2
        
        # SYD is tricky with partial years. For simplicity, we calculate full years 
        # but apply the fraction to the first and last.
        for i in range(1, life + 1):
            remaining_life = life - i + 1
            full_year_dep = depreciable_base * (remaining_life / syd_denominator)
            
            if i == 1:
                dep = full_year_dep * yr1_fraction
                book_value -= dep
                accum_dep += dep
                report.append((purchase_date.year, round(dep, 2), round(accum_dep, 2), round(book_value, 2)))
                # Carry over the remaining fraction of year 1's depreciation to year 2
                carry_over = full_year_dep * (1 - yr1_fraction)
            else:
                dep = full_year_dep * yr1_fraction + carry_over
                if book_value - dep < salvage:
                    dep = book_value - salvage
                book_value -= dep
                accum_dep += dep
                report.append((purchase_date.year + i - 1, round(dep, 2), round(accum_dep, 2), round(book_value, 2)))
                carry_over = full_year_dep * (1 - yr1_fraction)
                
        if carry_over > 0 and book_value - carry_over >= salvage:
            book_value -= carry_over
            accum_dep += carry_over
            report.append((purchase_date.year + life, round(carry_over, 2), round(accum_dep, 2), round(book_value, 2)))

    return report

# Load AI model globally
try:
    ai_model = joblib.load(MODEL_PATH)
except:
    ai_model = None

def ai_predict_life(asset_name, category_id):
    """
    Enterprise ML-Driven Estimation: Predicts useful life using trained RandomForestRegressor.
    Falls back to heuristics if the model isn't trained yet.
    """
    if ai_model and category_id:
        import pandas as pd
        df = pd.DataFrame([{"asset_name": asset_name, "category_id": int(category_id)}])
        pred = ai_model.predict(df)[0]
        return max(1, int(round(pred)))
        
    name_lower = asset_name.lower()
    
    # Keyword Heuristics Fallback
    if any(k in name_lower for k in ["laptop", "computer", "pc", "macbook", "phone", "tablet"]):
        return 4
    elif any(k in name_lower for k in ["server", "switch", "router", "network"]):
        return 5
    elif any(k in name_lower for k in ["car", "truck", "van", "vehicle"]):
        return 8
    elif any(k in name_lower for k in ["desk", "chair", "table", "cabinet", "furniture"]):
        return 10
    elif any(k in name_lower for k in ["machine", "engine", "generator", "hvac", "plant"]):
        return 15
    elif any(k in name_lower for k in ["building", "property", "warehouse"]):
        return 30
        
    # Fallback to category default
    if category_id:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT predicted_life FROM categories WHERE id=?", (category_id,))
        cat = cur.fetchone()
        conn.close()
        if cat and cat[0]:
            return cat[0]
            
    return 5 # Global default

def generate_qr_code(asset_id, asset_name):
    """
    Generates a QR Code for an asset that points back to its detail page.
    Saves the image locally and returns the relative path.
    """
    url = f"http://localhost:5000/asset/{asset_id}"
    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    
    img = qr.make_image(fill_color="black", back_color="white")
    
    safe_name = "".join([c for c in str(asset_name) if c.isalnum() or c in [' ', '-', '_']]).rstrip()
    filename = f"qr_asset_{asset_id}_{safe_name}.png"
    filepath = os.path.join(QR_FOLDER, filename)
    
    img.save(filepath)
    return f"qrcodes/{filename}"

from functools import wraps
from flask import flash, abort

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user" not in session:
            flash("Please log in to access this page.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        user = get_user(session["user"])
        if not user or user['role'] != 'Admin':
            flash("You do not have permission to perform this action.", "danger")
            abort(403)
        return f(*args, **kwargs)
    return decorated_function

# ---------------- ROUTES ----------------

@app.route("/")
def home():
    if "user" in session:
        return redirect(url_for("dashboard"))
    return render_template("index.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form["username"]
        email = request.form["email"]
        password = generate_password_hash(request.form["password"])
        role = request.form.get("role", "Employee")

        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        try:
            cur.execute("INSERT INTO users (username, email, password, role) VALUES (?, ?, ?, ?)",
                        (username, email, password, role))
            conn.commit()
            flash("Registration successful! Please login.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("Username already exists.", "danger")
        finally:
            conn.close()

    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]

        user = get_user(username)

        if user and check_password_hash(user['password'], password):
            session["user"] = username
            flash(f"Welcome back, {username}! ({user['role']})", "success")
            return redirect(url_for("dashboard"))
        else:
            flash("Invalid credentials.", "danger")

    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("home"))

@app.route("/forgot_password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email")
        
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE email=?", (email,))
        user_row = cur.fetchone()
        conn.close()

        if user_row:
            otp = str(random.randint(100000, 999999))
            session["otp"] = otp
            session["otp_email"] = email
            
            try:
                msg = Message(subject="Asset System - Password Reset OTP",
                              sender=app.config.get('MAIL_USERNAME', "noreply@assets.com"),
                              recipients=[email])
                msg.body = f"Your password reset OTP is: {otp}. It is valid for this session."
                # We attempt to send the email.
                mail.send(msg) 
                print(f"DEBUG OTP for {email}: {otp}")
                flash("An OTP has been sent to your email.", "info")
                return redirect(url_for("verify_otp"))
            except Exception as e:
                print("Mail error:", e)
                # Fallback: Print it anyway and let them proceed so development isn't blocked
                print(f"DEBUG OTP for {email}: {otp}")
                flash("Development mode: Email config missing. OTP printed in your terminal!", "warning")
                return redirect(url_for("verify_otp"))
        else:
            flash("No account with that email address exists.", "danger")
            
    return render_template("forgot_password.html")

@app.route("/verify_otp", methods=["GET", "POST"])
def verify_otp():
    if "otp" not in session or "otp_email" not in session:
        flash("Session expired or invalid. Please try again.", "warning")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        user_otp = request.form.get("otp")
        if user_otp == session.get("otp"):
            session["otp_verified"] = True
            flash("OTP verified successfully. You can now reset your password.", "success")
            return redirect(url_for("reset_password"))
        else:
            flash("Invalid OTP. Please try again.", "danger")

    return render_template("verify_otp.html")

@app.route("/reset_password", methods=["GET", "POST"])
def reset_password():
    if not session.get("otp_verified") or "otp_email" not in session:
        flash("Unauthorized access. Please verify your OTP first.", "danger")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        new_password = request.form.get("new_password")
        confirm_password = request.form.get("confirm_password")

        if new_password != confirm_password:
            flash("Passwords do not match.", "danger")
        else:
            hashed_pw = generate_password_hash(new_password)
            email = session.get("otp_email")

            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("UPDATE users SET password=? WHERE email=?", (hashed_pw, email))
            conn.commit()
            conn.close()

            # Clear session OTP data
            session.pop("otp", None)
            session.pop("otp_email", None)
            session.pop("otp_verified", None)

            flash("Password has been reset successfully. Please log in.", "success")
            return redirect(url_for("login"))

    return render_template("reset_password.html")

@app.route("/dashboard")
@login_required
def dashboard():
    user = get_user(session["user"])
    if not user:
        session.clear()
        return redirect(url_for("login"))
        
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # Determine scope based on Role
    if user['role'] in ['Admin', 'Manager']:
        base_query = "SELECT * FROM assets"
        params = ()
    else:
        base_query = "SELECT * FROM assets WHERE user_id=?"
        params = (user['id'],)

    cur.execute(base_query, params)
    all_assets = cur.fetchall()

    # Upcoming Maintenance Alerts (Admin/Manager only or global if needed, but let's scope appropriately)
    if user['role'] in ['Admin', 'Manager']:
        cur.execute("""
            SELECT id, asset_name, next_maintenance_date 
            FROM assets 
            WHERE next_maintenance_date IS NOT NULL 
              AND next_maintenance_date != '' 
              AND status != 'Disposed'
            ORDER BY next_maintenance_date ASC 
            LIMIT 5
        """)
        upcoming_maintenance = cur.fetchall()
    else:
        upcoming_maintenance = []

    # Calculate Enterprise Metrics
    total_assets = len(all_assets)
    active_assets = [a for a in all_assets if a['status'] == 'Active']
    
    total_initial_value = sum(a['purchase_cost'] for a in active_assets)
    
    net_book_value = 0
    accumulated_depreciation = 0
    category_data = {}
    depreciation_per_year_data = {} # Aggregating across all active assets
    
    for asset in active_assets:
        # We need the current schedule
        schedule = calculate_depreciation(
            cost=asset['purchase_cost'],
            salvage=asset['salvage_value'],
            life=asset['useful_life'],
            method=asset['depreciation_method'],
            rate=asset['depreciation_rate'],
            purchase_date=asset['purchase_date']
        )
        
        # Get latest current values
        if schedule:
             latest = schedule[-1]
             # If the schedule already passed current year, use the last year book value
             # For simplicity in dashboard, we sum up current book value based on passed years
             current_year = datetime.date.today().year
             current_book = asset['purchase_cost']
             current_accum_dep = 0
             
             for row in schedule:
                 try:
                     yr = int(row[0])
                     # Aggregate yearly depreciation for bar chart
                     if yr not in depreciation_per_year_data:
                         depreciation_per_year_data[yr] = 0
                     depreciation_per_year_data[yr] += row[1]
                     
                     if yr <= current_year:
                         current_accum_dep = row[2]
                         current_book = row[3]
                 except: pass
                 
             accumulated_depreciation += current_accum_dep
             net_book_value += current_book
             
        # Aggregate categories
        if asset['category_id']:
            cur.execute("SELECT name FROM categories WHERE id=?", (asset['category_id'],))
            cat = cur.fetchone()
            cname = cat['name'] if cat else "Uncategorized"
        else:
            cname = "Uncategorized"
            
        category_data[cname] = category_data.get(cname, 0) + asset['purchase_cost']

    cur.execute("SELECT SUM(cost) FROM maintenance_logs")
    m_log = cur.fetchone()
    total_maintenance = m_log[0] if m_log and m_log[0] else 0

    conn.close()
    
    # Sort depreciation forecast data by year
    sorted_years = sorted([y for y in depreciation_per_year_data.keys() if isinstance(y, int)])
    dep_labels = sorted_years
    dep_values = [depreciation_per_year_data[y] for y in sorted_years]

    return render_template("dashboard.html",
                           role=user['role'],
                           total_assets=total_assets,
                           total_initial_value=round(total_initial_value, 2),
                           net_book_value=round(net_book_value, 2),
                           accumulated_depreciation=round(accumulated_depreciation, 2),
                           total_maintenance=round(total_maintenance, 2),
                           cat_labels=list(category_data.keys()),
                           cat_values=list(category_data.values()),
                           dep_labels=dep_labels,
                           dep_values=dep_values,
                           upcoming_maintenance=upcoming_maintenance)

from flask import jsonify
@app.route("/api/predict_life")
@login_required
def api_predict_life():
    asset_name = request.args.get("name", "")
    category_id = request.args.get("cat_id", None)
    predicted = ai_predict_life(asset_name, category_id)
    return jsonify({"predicted_life": predicted})

@app.route("/categories", methods=["GET", "POST"])
@admin_required
def manage_categories():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    
    if request.method == "POST":
        name = request.form["name"]
        pred_life = request.form.get("predicted_life")
        try:
            cur.execute("INSERT INTO categories (name, predicted_life) VALUES (?, ?)", (name, pred_life))
            conn.commit()
            flash("Category added successfully.", "success")
        except sqlite3.IntegrityError:
            flash("Category already exists.", "danger")
        return redirect(url_for("manage_categories"))
        
    cur.execute("SELECT * FROM categories")
    categories = cur.fetchall()
    conn.close()
    return render_template("categories.html", categories=categories)

@app.route("/users")
@admin_required
def manage_users():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT id, username, email, role FROM users ORDER BY id ASC")
    all_users = cur.fetchall()
    conn.close()
    return render_template("manage_users.html", users=all_users)

@app.route("/delete_user/<int:user_id>", methods=["POST"])
@admin_required
def delete_user(user_id):
    # Security: Prevent deleting self or master admin (id=1 typically)
    target_user = get_user(session["user"])
    if target_user and target_user['id'] == user_id:
        flash("You cannot delete your own account.", "warning")
        return redirect(url_for("manage_users"))
        
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM users WHERE id=?", (user_id,))
        if cur.rowcount == 0:
            flash("User not found.", "warning")
        else:
            conn.commit()
            flash("User deleted successfully.", "success")
    except sqlite3.IntegrityError:
        flash("Cannot delete this user because they own associated assets. Reassign or delete their assets first.", "danger")
    finally:
        conn.close()
        
    return redirect(url_for("manage_users"))

from werkzeug.utils import secure_filename

@app.route("/add", methods=["GET", "POST"])
@login_required
def add_asset():
    user = get_user(session["user"])
    if not user:
        session.clear()
        return redirect(url_for("login"))
        
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    if request.method == "POST":
        asset_name = request.form["asset_name"]
        category_id = request.form.get("category_id")
        department_id = request.form.get("department_id")
        location_id = request.form.get("location_id")
        purchase_cost = float(request.form["purchase_cost"])
        purchase_date = request.form.get("purchase_date")
        useful_life = int(request.form.get("useful_life", 1))
        method = request.form["method"]
        tax_method = request.form.get("tax_method", "None")
        salvage = float(request.form.get("salvage_value") or 0)
        rate = float(request.form.get("rate") or 0)

        # Asset Insertion
        cur.execute("""
            INSERT INTO assets
            (user_id, category_id, department_id, location_id, asset_name, purchase_cost, purchase_date, salvage_value,
             useful_life, depreciation_method, tax_method, depreciation_rate, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active')
        """, (user['id'], category_id, department_id, location_id, asset_name, purchase_cost, purchase_date,
              salvage, useful_life, method, tax_method, rate))
        
        asset_id = cur.lastrowid
        
        # QR Code Gen
        qr_path = generate_qr_code(asset_id, asset_name)
        cur.execute("UPDATE assets SET qr_code_path=? WHERE id=?", (qr_path, asset_id))

        # Handle Document Uploads
        if 'document' in request.files:
            file = request.files['document']
            if file.filename != '':
                filename = secure_filename(file.filename)
                save_path = os.path.join(UPLOAD_FOLDER, filename)
                file.save(save_path)
                
                # Determine type naively
                file_type = "Image" if filename.lower().endswith(('.png', '.jpg', '.jpeg')) else "Document"
                cur.execute("INSERT INTO documents (asset_id, file_type, file_path) VALUES (?, ?, ?)",
                            (asset_id, file_type, f"uploads/{filename}"))

        conn.commit()
        conn.close()
        
        log_audit(user['id'], 'CREATE', 'Asset', asset_id, f'Created asset: {asset_name}')
        
        flash("Asset added successfully! QR Code generated.", "success")
        return redirect(url_for("view_assets"))

    cur.execute("SELECT * FROM categories")
    categories = cur.fetchall()
    cur.execute("SELECT * FROM departments")
    departments = cur.fetchall()
    cur.execute("SELECT * FROM locations")
    locations = cur.fetchall()
    conn.close()
    return render_template("add_asset.html", categories=categories, departments=departments, locations=locations)

@app.route("/view")
@login_required
def view_assets():
    user = get_user(session["user"])
    if not user:
        session.clear()
        return redirect(url_for("login"))
        
    page = request.args.get("page", 1, type=int)
    search_q = request.args.get("q", "")
    filter_status = request.args.get("status", "")
    filter_cat = request.args.get("cat", "")
    per_page = 10
    offset = (page - 1) * per_page

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # Build Query dynamically
    query_parts = []
    params = []
    
    if user['role'] not in ['Admin', 'Manager']:
        query_parts.append("a.user_id=?")
        params.append(user['id'])

    if search_q:
        query_parts.append("a.asset_name LIKE ?")
        params.append(f"%{search_q}%")
    if filter_status:
        query_parts.append("a.status = ?")
        params.append(filter_status)
    if filter_cat:
        query_parts.append("a.category_id = ?")
        params.append(filter_cat)

    where_clause = " AND ".join(query_parts)
    if where_clause:
        where_clause = "WHERE " + where_clause

    count_query = f"SELECT COUNT(*) FROM assets a {where_clause}"
    cur.execute(count_query, params)
    total_assets = cur.fetchone()[0]
    total_pages = math.ceil(total_assets / per_page)

    select_query = f"""
        SELECT a.*, c.name as category_name, d.name as department_name, l.name as location_name
        FROM assets a
        LEFT JOIN categories c ON a.category_id = c.id
        LEFT JOIN departments d ON a.department_id = d.id
        LEFT JOIN locations l ON a.location_id = l.id
        {where_clause}
        ORDER BY a.id DESC
        LIMIT ? OFFSET ?
    """
    params.extend([per_page, offset])
    cur.execute(select_query, params)
    assets = cur.fetchall()
    
    cur.execute("SELECT * FROM categories")
    categories = cur.fetchall()
    conn.close()

    filters = {'q': search_q, 'status': filter_status, 'cat': filter_cat}

    return render_template("view_assets.html",
                           assets=assets,
                           categories=categories,
                           page=page,
                           total_pages=total_pages,
                           filters=filters,
                           role=user['role'])

@app.route("/delete/<int:asset_id>")
@admin_required
def delete_asset(asset_id):
    user_id = get_user(session["user"])['id']
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    # Also delete associated maintenance and documents ideally, but cascading handles it if set.
    cur.execute("DELETE FROM maintenance_logs WHERE asset_id=?", (asset_id,))
    cur.execute("DELETE FROM documents WHERE asset_id=?", (asset_id,))
    cur.execute("DELETE FROM assets WHERE id=?", (asset_id,))
    conn.commit()
    conn.close()
    
    log_audit(user_id, 'DELETE', 'Asset', asset_id, 'Permanently deleted asset')
    
    flash("Asset deleted permanently.", "info")
    return redirect(url_for("view_assets"))

@app.route("/dispose/<int:asset_id>", methods=["POST"])
@admin_required
def dispose_asset(asset_id):
    user_id = get_user(session["user"])['id']
    sale_price = float(request.form.get("sale_price", 0))
    disposal_date = request.form.get("disposal_date", datetime.date.today().strftime('%Y-%m-%d'))
    
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        UPDATE assets 
        SET status='Disposed', sale_price=?, disposal_date=? 
        WHERE id=?
    """, (sale_price, disposal_date, asset_id))
    conn.commit()
    conn.close()
    
    log_audit(user_id, 'DISPOSE', 'Asset', asset_id, f'Disposed asset for {sale_price}')
    
    flash("Asset marked as disposed.", "success")
    return redirect(url_for("asset_detail", asset_id=asset_id))

@app.route("/maintenance/<int:asset_id>", methods=["POST"])
@admin_required
def log_maintenance(asset_id):
    cost = float(request.form.get("cost", 0))
    desc = request.form.get("description", "")
    service_date = request.form.get("service_date", datetime.date.today().strftime('%Y-%m-%d'))
    
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO maintenance_logs (asset_id, service_date, cost, description)
        VALUES (?, ?, ?, ?)
    """, (asset_id, service_date, cost, desc))
    
    # Optionally change status to Maintenance if requested
    if request.form.get("set_status_maintenance"):
        cur.execute("UPDATE assets SET status='Maintenance' WHERE id=?", (asset_id,))
        
    conn.commit()
    conn.close()
    
    flash("Maintenance logged successfully.", "success")
    return redirect(url_for("asset_detail", asset_id=asset_id))


@app.route("/checkout/<int:asset_id>", methods=["POST"])
@admin_required
def checkout_asset(asset_id):
    user_id = get_user(session["user"])['id']
    assignee_id = request.form.get("assignee_id")
    expected_return = request.form.get("expected_return_date")
    notes = request.form.get("notes", "")
    
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE assets SET status='Checked Out' WHERE id=?", (asset_id,))
    cur.execute("""
        INSERT INTO asset_assignments (asset_id, user_id, checkout_date, expected_return_date, status, notes)
        VALUES (?, ?, date('now'), ?, 'Checked Out', ?)
    """, (asset_id, assignee_id, expected_return, notes))
    conn.commit()
    conn.close()
    
    log_audit(user_id, 'CHECKOUT', 'Asset', asset_id, f'Checked out to user {assignee_id}')
    flash("Asset checked out successfully.", "success")
    return redirect(url_for("asset_detail", asset_id=asset_id))


@app.route("/checkin/<int:asset_id>", methods=["POST"])
@admin_required
def checkin_asset(asset_id):
    user_id = get_user(session["user"])['id']
    notes = request.form.get("checkin_notes", "")
    
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE asset_assignments SET status='Returned', checkin_date=date('now'), notes=IFNULL(notes, '') || ' | Checkin: ' || ? WHERE asset_id=? AND status='Checked Out'", (notes, asset_id))
    cur.execute("UPDATE assets SET status='Active' WHERE id=?", (asset_id,))
    conn.commit()
    conn.close()
    
    log_audit(user_id, 'CHECKIN', 'Asset', asset_id, 'Asset checked back in')
    flash("Asset checked in successfully.", "success")
    return redirect(url_for("asset_detail", asset_id=asset_id))

@app.route("/scan")
@login_required
def scan_qr():
    return render_template("qr_scanner.html")

@app.route("/asset/<int:asset_id>")
@login_required
def asset_detail(asset_id):
    user = get_user(session["user"])
    if not user:
        session.clear()
        return redirect(url_for("login"))
        
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    
    # Verify access
    if user['role'] in ['Admin', 'Manager']:
        cur.execute("""
            SELECT a.*, c.name as category_name
            FROM assets a
            LEFT JOIN categories c ON a.category_id = c.id
            WHERE a.id=?
        """, (asset_id,))
    else:
        cur.execute("""
            SELECT a.*, c.name as category_name
            FROM assets a
            LEFT JOIN categories c ON a.category_id = c.id
            WHERE a.id=? AND a.user_id=?
        """, (asset_id, user['id']))
        
    asset = cur.fetchone()
    if not asset:
        conn.close()
        flash("Asset not found or access denied.", "danger")
        return redirect(url_for("view_assets"))

    # Fetch related data
    cur.execute("SELECT * FROM maintenance_logs WHERE asset_id=? ORDER BY service_date DESC", (asset_id,))
    logs = cur.fetchall()
    
    cur.execute("SELECT * FROM documents WHERE asset_id=?", (asset_id,))
    documents = cur.fetchall()
    
    cur.execute("""
        SELECT aa.*, u.username as assignee_name 
        FROM asset_assignments aa 
        LEFT JOIN users u ON aa.user_id = u.id 
        WHERE aa.asset_id=? ORDER BY aa.checkout_date DESC
    """, (asset_id,))
    assignments = cur.fetchall()

    if user['role'] in ['Admin', 'Manager']:
        cur.execute("SELECT id, username FROM users")
        all_users = cur.fetchall()
    else:
        all_users = []
        
    conn.close()

    # Calculate Depreciation Schedule
    report_data = calculate_depreciation(
        cost=asset['purchase_cost'],
        salvage=asset['salvage_value'],
        life=asset['useful_life'],
        method=asset['depreciation_method'],
        rate=asset['depreciation_rate'],
        purchase_date=asset['purchase_date']
    )

    return render_template("asset_detail.html",
                           asset=asset,
                           logs=logs,
                           documents=documents,
                           assignments=assignments,
                           all_users=all_users,
                           report=report_data,
                           role=user['role'])

@app.route("/download_pdf/<int:asset_id>")
@login_required
def download_pdf(asset_id):
    user = get_user(session["user"])
    if not user:
        session.clear()
        return redirect(url_for("login"))
        
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    
    if user['role'] in ['Admin', 'Manager']:
        cur.execute("SELECT * FROM assets WHERE id=?", (asset_id,))
    else:
        cur.execute("SELECT * FROM assets WHERE id=? AND user_id=?", (asset_id, user['id']))
        
    asset = cur.fetchone()
    conn.close()

    if not asset:
        flash("Asset not found.", "danger")
        return redirect(url_for("view_assets"))

    report_data = calculate_depreciation(
        cost=asset['purchase_cost'],
        salvage=asset['salvage_value'],
        life=asset['useful_life'],
        method=asset['depreciation_method'],
        rate=asset['depreciation_rate'],
        purchase_date=asset['purchase_date']
    )

    file_path = os.path.join(BASE_DIR, f"asset_{asset_id}_report.pdf")
    doc = SimpleDocTemplate(file_path)
    elements = []

    styles_obj = styles.getSampleStyleSheet()
    elements.append(Paragraph(f"{asset['asset_name']} - Depreciation Report", styles_obj["Title"]))
    elements.append(Paragraph(f"Method: {asset['depreciation_method']}", styles_obj["Normal"]))
    elements.append(Spacer(1, 0.3 * inch))

    table_data = [["Year", "Depreciation Expense", "Accumulated Deprecation", "Book Value"]]
    for row in report_data:
        table_data.append([str(row[0]), f"₹ {row[1]:.2f}", f"₹ {row[2]:.2f}", f"₹ {row[3]:.2f}"])

@app.route("/export_csv")
@login_required
def export_csv():
    user = get_user(session["user"])
    if not user:
        session.clear()
        return redirect(url_for("login"))
        
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    
    if user['role'] in ['Admin', 'Manager']:
        cur.execute("SELECT a.*, c.name as category_name FROM assets a LEFT JOIN categories c ON a.category_id=c.id")
    else:
        cur.execute("SELECT a.*, c.name as category_name FROM assets a LEFT JOIN categories c ON a.category_id=c.id WHERE user_id=?", (user['id'],))
        
    assets = cur.fetchall()
    conn.close()

    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(['ID', 'Asset Name', 'Category', 'Status', 'Purchase Date', 'Purchase Cost', 'Useful Life (Yrs)', 'Depreciation Method'])
    
    for a in assets:
        cw.writerow([a['id'], a['asset_name'], a['category_name'], a['status'], a['purchase_date'], a['purchase_cost'], a['useful_life'], a['depreciation_method']])
        
    output = io.BytesIO()
    output.write(si.getvalue().encode('utf-8'))
    output.seek(0)
    
    return send_file(output, as_attachment=True, download_name="enterprise_assets.csv", mimetype="text/csv")


@app.route("/email_report/<int:asset_id>", methods=["POST"])
@login_required
def email_report(asset_id):
    # Relies on correct SMTP config
    recipient = request.form.get("email")
    if not recipient:
        flash("Please provide an email address.", "warning")
        return redirect(url_for("asset_detail", asset_id=asset_id))
        
    # Generate PDF in memory
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM assets WHERE id=?", (asset_id,))
    asset = cur.fetchone()
    conn.close()

    if not asset:
        flash("Asset not found.", "danger")
        return redirect(url_for("view_assets"))

    report_data = calculate_depreciation(
        cost=asset['purchase_cost'],
        salvage=asset['salvage_value'],
        life=asset['useful_life'],
        method=asset['depreciation_method'],
        rate=asset['depreciation_rate'],
        purchase_date=asset['purchase_date']
    )

    pdf_buffer = io.BytesIO()
    doc = SimpleDocTemplate(pdf_buffer)
    elements = []
    styles_obj = styles.getSampleStyleSheet()
    
    elements.append(Paragraph(f"{asset['asset_name']} - Depreciation Report", styles_obj["Title"]))
    elements.append(Spacer(1, 0.3 * inch))

    table_data = [["Year", "Dep Expense", "Accumulated", "Book Value"]]
    for row in report_data:
        table_data.append([str(row[0]), f"{row[1]:.2f}", f"{row[2]:.2f}", f"{row[3]:.2f}"])

    table = Table(table_data)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.grey),
        ('TEXTCOLOR', (0,0), (-1,0), colors.whitesmoke),
        ('GRID', (0,0), (-1,-1), 1, colors.black),
    ]))

    elements.append(table)
    doc.build(elements)
    
    pdf_buffer.seek(0)
    
    try:
        msg = Message(subject=f"Depreciation Report: {asset['asset_name']}",
                      sender=app.config.get('MAIL_USERNAME', "noreply@assets.com"),
                      recipients=[recipient])
        msg.body = f"Attached is the requested depreciation schedule for {asset['asset_name']}."
        msg.attach(f"{asset['asset_name']}_report.pdf", "application/pdf", pdf_buffer.read())
        mail.send(msg)
        flash(f"Report emailed successfully to {recipient}!", "success")
    except Exception as e:
        print(e)
        flash("Failed to send email. Check SMTP configuration.", "danger")
        
    return redirect(url_for("asset_detail", asset_id=asset_id))

@app.route("/audit_logs")
@admin_required
def view_audit_logs():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM audit_logs ORDER BY timestamp DESC LIMIT 500")
    logs = cur.fetchall()
    conn.close()
    return render_template("audit_logs.html", logs=logs)

@app.route("/import_csv", methods=["POST"])
@admin_required
def import_csv():
    user = get_user(session["user"])
    if 'csv_file' not in request.files:
        flash("No file uploaded.", "danger")
        return redirect(url_for("view_assets"))
        
    file = request.files['csv_file']
    if file.filename == '':
        flash("No file selected.", "danger")
        return redirect(url_for("view_assets"))
        
    if file and file.filename.endswith('.csv'):
        try:
            import pandas as pd
            df = pd.read_csv(file)
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            
            count = 0
            for _, row in df.iterrows():
                asset_name = row.get('Asset Name', 'Unknown Asset')
                cost = float(row.get('Purchase Cost', 0) if not pd.isna(row.get('Purchase Cost')) else 0)
                date = row.get('Purchase Date', datetime.date.today().strftime('%Y-%m-%d'))
                if pd.isna(date): date = datetime.date.today().strftime('%Y-%m-%d')
                life = int(row.get('Useful Life', 5) if not pd.isna(row.get('Useful Life')) else 5)
                method = row.get('Depreciation Method', 'SLM')
                if pd.isna(method): method = 'SLM'
                cat_id = int(row.get('Category ID', 1) if not pd.isna(row.get('Category ID')) else 1)
                
                cur.execute("""
                    INSERT INTO assets
                    (user_id, category_id, asset_name, purchase_cost, purchase_date, salvage_value,
                     useful_life, depreciation_method, depreciation_rate, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active')
                """, (user['id'], cat_id, asset_name, cost, date, 0, life, method, 0))
                
                count += 1
                
            conn.commit()
            conn.close()
            log_audit(user['id'], 'IMPORT', 'Asset', 0, f'Bulk imported {count} assets via CSV')
            flash(f"Successfully imported {count} assets.", "success")
        except Exception as e:
            flash(f"Error processing CSV: {str(e)}", "danger")
            
    return redirect(url_for("view_assets"))

@app.route("/calculator")
def live_calculator():
    # Pure Frontend JS App logic
    return render_template("calculator.html")

def check_asset_alerts():
    """ Background job to check for asset alerts. """
    print("Running scheduled asset alert check...")
    with app.app_context():
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT * FROM assets WHERE status='Active'")
        assets = cur.fetchall()
        for a in assets:
            pass # In a full system, calculate depreciation and email admins if book value is near 0
        conn.close()

scheduler = BackgroundScheduler()
scheduler.add_job(func=check_asset_alerts, trigger="interval", days=1)
scheduler.start()

if __name__ == "__main__":
    app.run(debug=True, use_reloader=False)
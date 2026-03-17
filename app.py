from flask import Flask, render_template, request, redirect, session, url_for, send_file
import sqlite3
import os
import math
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib import colors
from reportlab.lib import styles
from reportlab.lib.units import inch

app = Flask(__name__)
app.secret_key = "secret123"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "asset_depreciation.db")

# ---------------- DATABASE INIT ----------------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Users Table (Added Role)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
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
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (category_id) REFERENCES categories(id)
        )
    """)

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

def ai_predict_life(asset_name, category_id):
    """
    Smart Estimation: Predicts the useful life based on keywords and categories.
    In a real-world scenario, this might call a scikit-learn model API.
    """
    name_lower = asset_name.lower()
    
    # Keyword Heuristics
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
        password = generate_password_hash(request.form["password"])
        role = request.form.get("role", "Employee")

        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        try:
            cur.execute("INSERT INTO users (username, password, role) VALUES (?, ?, ?)",
                        (username, password, role))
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
                           dep_values=dep_values)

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
        purchase_cost = float(request.form["purchase_cost"])
        purchase_date = request.form.get("purchase_date")
        useful_life = int(request.form.get("useful_life", 1))
        method = request.form["method"]
        salvage = float(request.form.get("salvage_value") or 0)
        rate = float(request.form.get("rate") or 0)

        # Asset Insertion
        cur.execute("""
            INSERT INTO assets
            (user_id, category_id, asset_name, purchase_cost, purchase_date, salvage_value,
             useful_life, depreciation_method, depreciation_rate, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active')
        """, (user['id'], category_id, asset_name, purchase_cost, purchase_date,
              salvage, useful_life, method, rate))
        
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
        flash("Asset added successfully! QR Code generated.", "success")
        return redirect(url_for("view_assets"))

    cur.execute("SELECT * FROM categories")
    categories = cur.fetchall()
    conn.close()
    return render_template("add_asset.html", categories=categories)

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
        SELECT a.*, c.name as category_name
        FROM assets a
        LEFT JOIN categories c ON a.category_id = c.id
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
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    # Also delete associated maintenance and documents ideally, but cascading handles it if set.
    cur.execute("DELETE FROM maintenance_logs WHERE asset_id=?", (asset_id,))
    cur.execute("DELETE FROM documents WHERE asset_id=?", (asset_id,))
    cur.execute("DELETE FROM assets WHERE id=?", (asset_id,))
    conn.commit()
    conn.close()
    flash("Asset deleted permanently.", "info")
    return redirect(url_for("view_assets"))

@app.route("/dispose/<int:asset_id>", methods=["POST"])
@admin_required
def dispose_asset(asset_id):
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

@app.route("/calculator")
def live_calculator():
    # Pure Frontend JS App logic
    return render_template("calculator.html")

if __name__ == "__main__":
    app.run(debug=True)
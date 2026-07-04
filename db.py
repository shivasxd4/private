import sqlite3
import time
import os

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "xkiller.db")
ADMIN_ID = 8163117201

# Base starting balance for normal users (no VIP)
BASE_BALANCE = 20.0

# VIP package daily XC limits
VIP_PACKAGES = {
    'xvip':   {'name': 'X-VIP',   'daily_xc': 100.0,  'emoji': '💎'},
    'xmvip':  {'name': 'X-MVIP',  'daily_xc': 300.0,  'emoji': '👑'},
    'xmplus': {'name': 'X-M+VIP', 'daily_xc': 800.0,  'emoji': '🔱'},
}

def get_db_connection():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()

    # Create users table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        registration_time INTEGER,
        spent_xc REAL DEFAULT 0,
        total_tests INTEGER DEFAULT 0,
        is_admin INTEGER DEFAULT 0
    )
    """)

    # Safely add columns if they don't exist
    optional_columns = [
        ("language",         "TEXT DEFAULT 'tr'"),
        ("vip_package",      "TEXT DEFAULT NULL"),
        ("vip_daily_spent",  "REAL DEFAULT 0"),
        ("vip_last_reset",   "INTEGER DEFAULT 0"),
    ]
    for col_name, col_def in optional_columns:
        try:
            cursor.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")
        except sqlite3.OperationalError:
            pass  # Column already exists

    # Create tests table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS tests (
        test_id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        target TEXT,
        port INTEGER,
        duration INTEGER,
        mode TEXT,
        timestamp INTEGER,
        requests_sent INTEGER DEFAULT 0,
        status TEXT
    )
    """)

    conn.commit()
    conn.close()

def register_user(user_id, username):
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT user_id, is_admin, language FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()

    is_admin = 1 if user_id == ADMIN_ID else 0

    if not row:
        cursor.execute("""
        INSERT INTO users (user_id, username, registration_time, spent_xc, total_tests, is_admin, language,
                           vip_package, vip_daily_spent, vip_last_reset)
        VALUES (?, ?, ?, 0, 0, ?, NULL, NULL, 0, 0)
        """, (user_id, username, int(time.time()), is_admin))
        conn.commit()
    else:
        cursor.execute("""
        UPDATE users
        SET username = ?, is_admin = ?
        WHERE user_id = ?
        """, (username, is_admin if is_admin == 1 else row['is_admin'], user_id))
        conn.commit()

    conn.close()

def set_user_language(user_id, lang):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET language = ? WHERE user_id = ?", (lang, user_id))
    conn.commit()
    conn.close()

def get_user_language(user_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT language FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return row['language']
    return None

def get_user(user_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    user = cursor.fetchone()
    conn.close()
    return user

# ══════════════════════════════════════════════
# VIP PACKAGE MANAGEMENT
# ══════════════════════════════════════════════

def set_vip_package(user_id, package):
    """Set or remove a VIP package for a user. Pass None to remove."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
    UPDATE users
    SET vip_package = ?, vip_daily_spent = 0, vip_last_reset = ?
    WHERE user_id = ?
    """, (package, int(time.time()), user_id))
    conn.commit()
    conn.close()

def get_vip_info(user_id):
    """Returns (package_key, package_info_dict) or (None, None)."""
    user = get_user(user_id)
    if not user:
        return None, None
    pkg_key = user['vip_package']
    if not pkg_key or pkg_key not in VIP_PACKAGES:
        return None, None
    return pkg_key, VIP_PACKAGES[pkg_key]

def _reset_daily_if_needed(cursor, user):
    """Check if 24h passed since last reset; if so, reset daily_spent. Returns updated user row values."""
    now = int(time.time())
    last_reset = user['vip_last_reset'] or 0
    daily_spent = user['vip_daily_spent'] or 0.0

    if (now - last_reset) >= 86400:  # 24 hours
        cursor.execute("""
        UPDATE users SET vip_daily_spent = 0, vip_last_reset = ?
        WHERE user_id = ?
        """, (now, user['user_id']))
        daily_spent = 0.0

    return daily_spent

# ══════════════════════════════════════════════
# BALANCE LOGIC
# ══════════════════════════════════════════════

def get_balance_info(user_id):
    """
    Returns (balance, spent_xc, total_tests, reg_time, is_admin, vip_key, daily_remaining)

    - Normal user: 20 XC one-time pool (balance = 20 - spent_xc)
    - VIP user: daily XC that resets every 24h (balance = daily_limit - daily_spent)
      The 20 XC base still applies but VIP daily adds on top.
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    user = cursor.fetchone()

    if not user:
        conn.close()
        return 0.0, 0.0, 0, 0, 0, None, 0.0

    # Trigger daily reset if needed
    daily_spent = _reset_daily_if_needed(cursor, user)
    conn.commit()

    reg_time    = user['registration_time']
    spent_xc    = user['spent_xc']
    total_tests = user['total_tests']
    is_admin    = user['is_admin']
    pkg_key     = user['vip_package']

    conn.close()

    if pkg_key and pkg_key in VIP_PACKAGES:
        daily_limit    = VIP_PACKAGES[pkg_key]['daily_xc']
        daily_remaining = max(0.0, daily_limit - daily_spent)
        balance = daily_remaining
    else:
        # Normal user: 20 XC base
        balance = max(0.0, BASE_BALANCE - spent_xc)
        daily_remaining = balance

    return balance, spent_xc, total_tests, reg_time, is_admin, pkg_key, daily_remaining

def add_spent_xc(user_id, amount):
    """Deduct XC: VIP users consume from daily_spent; normal users from spent_xc."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    user = cursor.fetchone()

    if not user:
        conn.close()
        return

    pkg_key = user['vip_package']

    if pkg_key and pkg_key in VIP_PACKAGES:
        # VIP: deduct from daily allowance
        cursor.execute("""
        UPDATE users
        SET vip_daily_spent = vip_daily_spent + ?, total_tests = total_tests + 1
        WHERE user_id = ?
        """, (amount, user_id))
    else:
        # Normal: deduct from permanent balance
        cursor.execute("""
        UPDATE users
        SET spent_xc = spent_xc + ?, total_tests = total_tests + 1
        WHERE user_id = ?
        """, (amount, user_id))

    conn.commit()
    conn.close()

def refund_spent_xc(user_id, amount):
    """Refund XC on early stop."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    user = cursor.fetchone()

    if not user:
        conn.close()
        return

    pkg_key = user['vip_package']

    if pkg_key and pkg_key in VIP_PACKAGES:
        cursor.execute("""
        UPDATE users
        SET vip_daily_spent = MAX(0, vip_daily_spent - ?)
        WHERE user_id = ?
        """, (amount, user_id))
    else:
        cursor.execute("""
        UPDATE users
        SET spent_xc = MAX(0, spent_xc - ?)
        WHERE user_id = ?
        """, (amount, user_id))

    conn.commit()
    conn.close()

def add_xc_admin(user_id, amount):
    """Admin manually adds XC (decreases spent_xc for normal users)."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    user = cursor.fetchone()

    if not user:
        conn.close()
        return

    pkg_key = user['vip_package']

    if pkg_key and pkg_key in VIP_PACKAGES:
        # VIP: reduce their daily spent so they get more available
        cursor.execute("""
        UPDATE users
        SET vip_daily_spent = MAX(0, vip_daily_spent - ?)
        WHERE user_id = ?
        """, (amount, user_id))
    else:
        # Normal: reduce permanent spent
        cursor.execute("""
        UPDATE users
        SET spent_xc = MAX(0, spent_xc - ?)
        WHERE user_id = ?
        """, (amount, user_id))

    conn.commit()
    conn.close()

# ══════════════════════════════════════════════
# TEST LOGGING
# ══════════════════════════════════════════════

def log_test(user_id, target, port, duration, mode):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO tests (user_id, target, port, duration, mode, timestamp, requests_sent, status)
    VALUES (?, ?, ?, ?, ?, ?, 0, 'running')
    """, (user_id, target, port, duration, mode, int(time.time())))
    test_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return test_id

def update_test_status(test_id, requests_sent, status):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
    UPDATE tests
    SET requests_sent = ?, status = ?
    WHERE test_id = ?
    """, (requests_sent, status, test_id))
    conn.commit()
    conn.close()

# ══════════════════════════════════════════════
# ADMIN STATS
# ══════════════════════════════════════════════

def get_admin_stats():
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) FROM users")
    total_users = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM tests")
    total_tests = cursor.fetchone()[0]

    cursor.execute("SELECT SUM(spent_xc) FROM users")
    total_spent = cursor.fetchone()[0] or 0.0

    conn.close()
    return total_users, total_tests, total_spent

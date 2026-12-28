"""
Accounts, passwords, roles and permissions (PROTOTYPE).

Passwords are never stored: only a PBKDF2-HMAC-SHA256 hash with a random salt.
Brute force is slowed by a per-account lock-out kept in the database.
A real hospital deployment should use the hospital's SSO / LDAP behind HTTPS.
"""
import hashlib
import hmac
import secrets
import datetime as dt

import dose_core as dc

ITERATIONS = 600_000          # OWASP 2023 guidance for PBKDF2-HMAC-SHA256
MIN_PASSWORD = 10
MAX_ATTEMPTS = 5
LOCK_MINUTES = 5
IDLE_MINUTES = 15

STAFF_ROLES = ["Technologist", "Radiologist", "Medical physicist", "Administrator"]
ROLES = STAFF_ROLES + ["Patient"]

# What each role may do (checked on the server side for every page and action)
CAPS = {
    "set_dose_limits":   {"Radiologist", "Medical physicist", "Administrator"},
    "set_patient_cap":   {"Radiologist", "Medical physicist", "Administrator"},
    "edit_rules":        {"Medical physicist", "Administrator"},
    "view_audit":        {"Medical physicist", "Administrator"},
    "system_admin":      {"Administrator"},
    "finalize_report":   {"Radiologist", "Medical physicist", "Administrator"},
    "void_exam":         {"Radiologist", "Medical physicist", "Administrator"},
    "merge_patient":     {"Radiologist", "Medical physicist", "Administrator"},
    "manage_users":      {"Administrator"},
    "view_dashboard":    {"Technologist", "Radiologist", "Medical physicist", "Administrator"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL COLLATE NOCASE,
  full_name TEXT, role TEXT NOT NULL,
  pw_hash TEXT NOT NULL, salt TEXT NOT NULL, iterations INTEGER NOT NULL,
  active INTEGER DEFAULT 1, must_change INTEGER DEFAULT 0,
  failed_attempts INTEGER DEFAULT 0, locked_until TEXT,
  created TEXT, last_login TEXT, patient_id TEXT);
"""


def init(conn):
    conn.executescript(SCHEMA)
    if "patient_id" not in [r[1] for r in conn.execute("PRAGMA table_info(users)")]:
        conn.execute("ALTER TABLE users ADD COLUMN patient_id TEXT")
    conn.commit()


def can(role, cap):
    return role in CAPS.get(cap, set())


def require(conn, actor, cap):
    """The acting account itself must hold the permission (first-time setup has no accounts yet)."""
    if count_users(conn) == 0:
        return
    a = get_user(conn, actor)
    if not a or not a["active"] or not can(a["role"], cap):
        raise PermissionError("You do not have permission to do this")


# ---------------------------------------------------------------- hashing --
def _hash(password, salt_hex, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt_hex), iterations).hex()


_DUMMY_SALT = secrets.token_hex(16)
_DUMMY_HASH = None


def _dummy_check(password):
    """Spend the same time for unknown users so timing does not reveal usernames."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _hash("dummy-password", _DUMMY_SALT, ITERATIONS)
    hmac.compare_digest(_hash(password, _DUMMY_SALT, ITERATIONS), _DUMMY_HASH)


def password_problems(password, username=""):
    p = []
    if len(password) < MIN_PASSWORD:
        p.append(f"at least {MIN_PASSWORD} characters")
    if not any(c.isalpha() for c in password):
        p.append("at least one letter")
    if not any(c.isdigit() for c in password):
        p.append("at least one digit")
    if username and password.lower() == username.lower():
        p.append("must not be the same as the username")
    if password.lower() in {"password123", "1234567890", "qwerty12345", "admin12345"}:
        p.append("too common")
    return p


# ------------------------------------------------------------------ users --
def count_users(conn):
    return conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]


def get_user(conn, username):
    return conn.execute("SELECT * FROM users WHERE username=?", (username.strip(),)).fetchone()


def list_users(conn):
    return conn.execute("SELECT id,username,full_name,role,active,must_change,failed_attempts,"
                        "locked_until,created,last_login,patient_id FROM users ORDER BY username").fetchall()


def _valid_username(u):
    return 3 <= len(u) <= 32 and all(c.isalnum() or c in "._-" for c in u)


def create_user(conn, actor, username, full_name, role, password, must_change=True, patient_id=None):
    require(conn, actor, "manage_users")
    username = username.strip()
    if not _valid_username(username):
        raise ValueError("Username: 3-32 characters, letters, digits, . _ - only")
    if role not in ROLES:
        raise ValueError("Unknown role")
    if role == "Patient" and patient_id:
        full_name = patient_id.strip()
    if not full_name.strip():
        raise ValueError("Full name is required")
    probs = password_problems(password, username)
    if probs:
        raise ValueError("Password needs: " + "; ".join(probs))
    if get_user(conn, username):
        raise ValueError("That username already exists")
    patient_id = (patient_id or "").strip() or None
    if role == "Patient":
        p = dc.get_patient(conn, patient_id) if patient_id else None
        if not p:
            raise ValueError("A patient account needs an existing patient ID")
        patient_id = p["patient_id"]
    else:
        patient_id = None
    salt = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO users(username,full_name,role,pw_hash,salt,iterations,active,must_change,created,patient_id) "
        "VALUES (?,?,?,?,?,?,1,?,?,?)",
        (username, full_name.strip(), role, _hash(password, salt, ITERATIONS), salt, ITERATIONS,
         int(must_change), dc.now_str(), patient_id))
    conn.commit()
    dc.audit(conn, actor, "user_created", f"{username} role={role}")


def _active_admins(conn, excluding=None):
    q = "SELECT COUNT(*) c FROM users WHERE role='Administrator' AND active=1"
    args = []
    if excluding:
        q += " AND username!=?"
        args.append(excluding)
    return conn.execute(q, args).fetchone()["c"]


def update_user(conn, actor, username, role=None, active=None):
    require(conn, actor, "manage_users")
    u = get_user(conn, username)
    if not u:
        raise ValueError("Unknown user")
    new_role = role if role is not None else u["role"]
    new_active = int(active) if active is not None else u["active"]
    if new_role not in ROLES:
        raise ValueError("Unknown role")
    if (new_role == "Patient") != (u["role"] == "Patient"):
        raise ValueError("Patient and staff accounts cannot be converted; create a new account")
    was_admin = u["role"] == "Administrator" and u["active"]
    still_admin = new_role == "Administrator" and new_active
    if was_admin and not still_admin and _active_admins(conn, excluding=u["username"]) == 0:
        raise ValueError("Cannot remove the last active administrator")
    conn.execute("UPDATE users SET role=?, active=? WHERE username=?",
                 (new_role, new_active, u["username"]))
    conn.commit()
    dc.audit(conn, actor, "user_updated", f"{u['username']} role={new_role} active={new_active}")


def reset_password(conn, actor, username, new_password):
    """Administrator sets a temporary password; the user must change it at next sign-in."""
    require(conn, actor, "manage_users")
    u = get_user(conn, username)
    if not u:
        raise ValueError("Unknown user")
    probs = password_problems(new_password, u["username"])
    if probs:
        raise ValueError("Password needs: " + "; ".join(probs))
    salt = secrets.token_hex(16)
    conn.execute("UPDATE users SET pw_hash=?, salt=?, iterations=?, must_change=1, "
                 "failed_attempts=0, locked_until=NULL WHERE username=?",
                 (_hash(new_password, salt, ITERATIONS), salt, ITERATIONS, u["username"]))
    conn.commit()
    dc.audit(conn, actor, "password_reset", u["username"])


def change_password(conn, username, old_password, new_password):
    u = get_user(conn, username)
    if not u or not hmac.compare_digest(_hash(old_password, u["salt"], u["iterations"]), u["pw_hash"]):
        dc.audit(conn, username, "password_change_failed", "wrong current password")
        raise ValueError("Current password is incorrect")
    probs = password_problems(new_password, username)
    if probs:
        raise ValueError("New password needs: " + "; ".join(probs))
    if new_password == old_password:
        raise ValueError("New password must differ from the current one")
    salt = secrets.token_hex(16)
    conn.execute("UPDATE users SET pw_hash=?, salt=?, iterations=?, must_change=0 WHERE username=?",
                 (_hash(new_password, salt, ITERATIONS), salt, ITERATIONS, u["username"]))
    conn.commit()
    dc.audit(conn, username, "password_changed", "")


# ------------------------------------------------------------------ login --
def _parse(ts):
    try:
        return dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


LOGIN_FAILED = "Incorrect username or password, or the account is temporarily locked."


def unlock(conn, actor, username):
    require(conn, actor, "manage_users")
    conn.execute("UPDATE users SET failed_attempts=0, locked_until=NULL WHERE username=?", (username,))
    conn.commit()
    dc.audit(conn, actor, "account_unlocked", username)


def authenticate(conn, username, password):
    """Returns (user_row, None) on success or (None, message). Every failure reads the same."""
    name = "".join(c for c in (username or "") if c.isprintable()).strip()[:32]
    u = get_user(conn, username or "")
    if not u:
        _dummy_check(password or "")
        dc.audit(conn, name, "login_failed", "unknown user")
        return None, LOGIN_FAILED
    now = dt.datetime.now()
    lock = _parse(u["locked_until"])
    if lock and lock > now:
        _dummy_check(password or "")
        dc.audit(conn, u["username"], "login_blocked", "account locked")
        return None, LOGIN_FAILED
    ok = hmac.compare_digest(_hash(password or "", u["salt"], u["iterations"]), u["pw_hash"])
    if not ok or not u["active"]:
        conn.execute("UPDATE users SET failed_attempts=COALESCE(failed_attempts,0)+1 WHERE username=?",
                     (u["username"],))
        cur = conn.execute("UPDATE users SET failed_attempts=0, locked_until=? WHERE username=? AND failed_attempts>=?",
                           ((now + dt.timedelta(minutes=LOCK_MINUTES)).strftime("%Y-%m-%d %H:%M:%S"),
                            u["username"], MAX_ATTEMPTS))
        conn.commit()
        if cur.rowcount:
            dc.audit(conn, u["username"], "account_locked", f"{LOCK_MINUTES} min")
        dc.audit(conn, u["username"], "login_failed", "bad password" if u["active"] else "inactive account")
        return None, LOGIN_FAILED
    conn.execute("UPDATE users SET failed_attempts=0, locked_until=NULL, last_login=? WHERE username=?",
                 (now.strftime("%Y-%m-%d %H:%M:%S"), u["username"]))
    conn.commit()
    dc.audit(conn, u["username"], "login_ok", "")
    return get_user(conn, u["username"]), None


def session_valid(conn, auth_state, now=None):
    """Re-check the session against the database on every run. Returns (user_row|None, reason)."""
    if not auth_state:
        return None, None
    now = now or dt.datetime.now()
    last = auth_state.get("last_seen")
    if last is None or (now - last) > dt.timedelta(minutes=IDLE_MINUTES):
        dc.audit(conn, auth_state.get("username", "?"), "session_timeout", "")
        return None, "Signed out after inactivity."
    u = get_user(conn, auth_state["username"])
    if not u or not u["active"]:
        return None, "This account is no longer active."
    if auth_state.get("salt") != u["salt"]:       # the salt changes with every password change
        return None, "Your password was changed. Sign in again."
    auth_state["last_seen"] = now
    return u, None

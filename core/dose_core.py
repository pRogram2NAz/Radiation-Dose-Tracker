"""
Core logic for the Patient Radiation Dose Tracker (ROUGH PROTOTYPE).

!! Not a medical device. All reference levels and conversion factors below are
!! PLACEHOLDERS and must be replaced / verified by a medical physicist before
!! any real use.
"""
import sqlite3
import datetime as dt
from pathlib import Path

import ndrl
import physics

DB_PATH = Path(__file__).resolve().parent.parent / "dose_tracker.db"   # project root
TS_FMT = "%Y-%m-%d %H:%M"

MODALITIES = ["Radiography", "CT", "Fluoroscopy", "Interventional"]
REGIONS = ["Head", "Neck", "Chest", "Abdomen", "Pelvis", "Abdomen-Pelvis",
           "Spine", "Extremity", "Other"]
PELVIC_REGIONS = {"Abdomen", "Pelvis", "Abdomen-Pelvis", "Spine"}   # spine: lumbar exams reach the uterus

# Typical ADULT effective dose per exam (mSv). SOURCE: Mettler et al., Radiology 2008;248:254-263.
# Used only for planning and patient explanation, never stored as a patient's dose.
TYPICAL_MSV = {
    ("Radiography", "Head"): 0.1, ("Radiography", "Neck"): 0.2, ("Radiography", "Chest"): 0.02,
    ("Radiography", "Abdomen"): 0.7, ("Radiography", "Pelvis"): 0.6, ("Radiography", "Spine"): 1.5,
    ("Radiography", "Extremity"): 0.001,
    ("CT", "Head"): 2.0, ("CT", "Neck"): 3.0, ("CT", "Chest"): 7.0, ("CT", "Abdomen"): 8.0,
    ("CT", "Pelvis"): 6.0, ("CT", "Abdomen-Pelvis"): 8.0, ("CT", "Spine"): 6.0,
    ("Fluoroscopy", "Abdomen"): 8.0, ("Interventional", "Chest"): 15.0,
}
# Follow-up trigger levels for skin injury (NCRP Report 168; IAEA 2022). 3 Gy = early notification.
SKIN_NOTIFY_MGY, SKIN_SRDL_MGY = 3000.0, 5000.0
DAP_NOTIFY_GYCM2, DAP_SRDL_GYCM2 = 300.0, 500.0

METRIC_LABELS = {
    "ctdivol_mgy": "CTDIvol (mGy)",
    "dlp_mgycm": "DLP (mGy·cm)",
    "dap_gycm2": "DAP (Gy·cm²)",
    "air_kerma_mgy": "Air kerma (mGy)",
}

# --- PLACEHOLDER conversion factors (rough, adult) --------------------------
# CT: effective dose (mSv) = DLP (mGy·cm) x k
CT_K = {"Head": 0.0021, "Neck": 0.0059, "Chest": 0.014, "Abdomen": 0.015,
        "Pelvis": 0.015, "Abdomen-Pelvis": 0.015, "Spine": 0.015,
        "Extremity": 0.001, "Other": 0.015}
# Projection / fluoroscopy: effective dose (mSv) = DAP (Gy·cm²) x c
DAP_C = {"Head": 0.05, "Neck": 0.1, "Chest": 0.18, "Abdomen": 0.25,
         "Pelvis": 0.25, "Abdomen-Pelvis": 0.25, "Spine": 0.2,
         "Extremity": 0.02, "Other": 0.2}

# Reference levels: UK NDRLs (see ndrl.py), used for comparison. body_region holds the UK exam type.
DEFAULT_REF = ndrl.DEFAULT_REF
# the earlier made-up placeholders, removed from existing databases
_OLD_PLACEHOLDERS = [
    ("CT", "Head", "ctdivol_mgy", 60), ("CT", "Head", "dlp_mgycm", 1000), ("CT", "Chest", "ctdivol_mgy", 15),
    ("CT", "Chest", "dlp_mgycm", 450), ("CT", "Abdomen", "ctdivol_mgy", 20), ("CT", "Abdomen", "dlp_mgycm", 800),
    ("CT", "Abdomen-Pelvis", "ctdivol_mgy", 20), ("CT", "Abdomen-Pelvis", "dlp_mgycm", 900),
    ("Radiography", "Chest", "dap_gycm2", 0.25), ("Radiography", "Abdomen", "dap_gycm2", 3.0),
    ("Radiography", "Pelvis", "dap_gycm2", 3.0), ("Radiography", "Spine", "dap_gycm2", 3.0),
    ("Fluoroscopy", "Any", "air_kerma_mgy", 1000), ("Interventional", "Any", "air_kerma_mgy", 2000),
]
DEFAULT_SETTINGS = {
    "repeat_window_days": 30,        # same modality+region within N days => review
    "cumulative_window_days": 365,   # window for cumulative dose
    "cumulative_review_msv": 50,     # review trigger (NOT a legal limit for patients)
    "child_age_years": 16,
    "high_priority_multiplier": 1.5,  # per-exam value >= this x reference level => REVIEW
    # Department maximums (institutional action levels, set by radiologists / physicist / admin).
    # PLACEHOLDER numbers - the department must decide them.
    "dept_max_exam_msv": 30,          # one exam above this => HIGH PRIORITY
    "dept_max_cumulative_msv": 100,   # cumulative over the window above this => HIGH PRIORITY
}
DEFAULT_SETTINGS.update(physics.default_settings())  # data-check ranges and uncertainty assumptions
SETTING_HELP = {
    "repeat_window_days": "Same modality + body region within this many days is flagged as a possible repeat",
    "cumulative_window_days": "Look-back window (days) for cumulative effective dose",
    "cumulative_review_msv": "Cumulative estimated effective dose (mSv) that triggers a review flag",
    "child_age_years": "Patients younger than this get a paediatric-protocol reminder",
    "high_priority_multiplier": "An exam value at or above this multiple of the UK reference level is flagged for REVIEW",
    "dept_max_exam_msv": "Department maximum for ONE exam (estimated effective dose, mSv). Above it: HIGH PRIORITY",
    "dept_max_cumulative_msv": "Department maximum cumulative estimated effective dose (mSv) over the look-back window. "
                               "Above it: HIGH PRIORITY",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS patients(
  patient_id TEXT PRIMARY KEY, name TEXT, dob TEXT, sex TEXT,
  weight_kg REAL, pregnant INTEGER DEFAULT 0, created TEXT,
  dose_cap_msv REAL, dose_cap_note TEXT, dose_cap_by TEXT, dose_cap_date TEXT);
CREATE TABLE IF NOT EXISTS exams(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id TEXT NOT NULL REFERENCES patients(patient_id),
  exam_datetime TEXT NOT NULL, modality TEXT NOT NULL, body_region TEXT,
  protocol TEXT, machine TEXT, operator TEXT, indication TEXT,
  ctdivol_mgy REAL, dlp_mgycm REAL, dap_gycm2 REAL, air_kerma_mgy REAL,
  fluoro_time_min REAL, kvp REAL, mas REAL, diameter_cm REAL,
  eff_dose_msv REAL, source TEXT DEFAULT 'manual', created TEXT,
  eff_best_msv REAL, source_uid TEXT, exam_type TEXT);
CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, exam_id INTEGER, patient_id TEXT,
  level TEXT, message TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS ref_levels(
  modality TEXT, body_region TEXT, metric TEXT, value REAL,
  PRIMARY KEY(modality, body_region, metric));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value REAL);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, user TEXT,
  action TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_exams_patient ON exams(patient_id, exam_datetime);
"""


# ---------------------------------------------------------------- database --
def connect(path=None):
    conn = sqlite3.connect(str(path or DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)
    # upgrade databases created before the patient-size column existed
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(exams)")]
    if "diameter_cm" not in cols:
        conn.execute("ALTER TABLE exams ADD COLUMN diameter_cm REAL")
    for c, typ in (("eff_best_msv", "REAL"), ("source_uid", "TEXT"), ("exam_type", "TEXT"),
                   ("voided", "INTEGER DEFAULT 0"), ("void_reason", "TEXT"), ("voided_by", "TEXT"),
                   ("voided_at", "TEXT"), ("entry_reason", "TEXT"), ("late_entry", "INTEGER DEFAULT 0"),
                   ("needs_verify", "INTEGER DEFAULT 0"), ("verified_by", "TEXT"), ("verified_at", "TEXT")):
        if c not in cols:
            conn.execute(f"ALTER TABLE exams ADD COLUMN {c} {typ}")
    pcols = [r["name"] for r in conn.execute("PRAGMA table_info(patients)")]
    for c, typ in (("dose_cap_msv", "REAL"), ("dose_cap_note", "TEXT"),
                   ("dose_cap_by", "TEXT"), ("dose_cap_date", "TEXT"),
                   ("unidentified", "INTEGER DEFAULT 0"), ("merged_into", "TEXT")):
        if c not in pcols:
            conn.execute(f"ALTER TABLE patients ADD COLUMN {c} {typ}")
    conn.executemany("DELETE FROM ref_levels WHERE modality=? AND body_region=? AND metric=? AND value=?",
                     _OLD_PLACEHOLDERS)
    conn.executemany(
        "INSERT OR IGNORE INTO ref_levels VALUES (?,?,?,?)", DEFAULT_REF)
    conn.executemany(
        "INSERT OR IGNORE INTO settings VALUES (?,?)", DEFAULT_SETTINGS.items())
    for r in conn.execute("SELECT DISTINCT patient_id FROM exams WHERE eff_best_msv IS NULL "
                          "AND eff_dose_msv IS NOT NULL").fetchall():
        recompute_patient_doses(conn, r["patient_id"])
    conn.commit()
    scrub_names(conn)


def best_dose(modality, region, ctdivol, eff_std, diameter_cm, dob, weight_kg, when):
    """Effective dose adjusted for this patient's age / body size (mSv), or None."""
    if eff_std is None:
        return None
    r = physics.exam_physics(modality, region, ctdivol, eff_std, diameter_cm,
                             age_years(dob, when), weight_kg)
    return round(r["e_adj"], 3)


def recompute_patient_doses(conn, patient_id):
    p = get_patient(conn, patient_id)
    if not p:
        return
    for e in conn.execute("SELECT * FROM exams WHERE patient_id=?", (patient_id,)).fetchall():
        when = dt.datetime.strptime(e["exam_datetime"], TS_FMT)
        conn.execute("UPDATE exams SET eff_best_msv=? WHERE id=?",
                     (best_dose(e["modality"], e["body_region"], e["ctdivol_mgy"], e["eff_dose_msv"],
                                e["diameter_cm"], p["dob"], p["weight_kg"], when), e["id"]))


def update_patient(conn, patient_id, name, dob, sex, weight_kg, pregnant, user):
    conn.execute("UPDATE patients SET name=?, dob=?, sex=?, weight_kg=?, pregnant=? WHERE patient_id=?",
                 ("", dob, sex, weight_kg, int(bool(pregnant)), patient_id))
    recompute_patient_doses(conn, patient_id)
    conn.commit()
    audit(conn, user, "edit_patient", f"{patient_id} pregnant={int(bool(pregnant))} weight={weight_kg}")


def undosed_count(conn, patient_id):
    """Exams with no dose estimate: they are MISSING from the cumulative total."""
    return conn.execute("SELECT COUNT(*) c FROM exams WHERE patient_id=? AND eff_dose_msv IS NULL AND COALESCE(voided,0)=0",
                        (patient_id,)).fetchone()["c"]


def now_str():
    return dt.datetime.now().strftime(TS_FMT)


def audit(conn, user, action, detail=""):
    conn.execute("INSERT INTO audit_log(ts,user,action,detail) VALUES (?,?,?,?)",
                 (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), user, action, detail))
    conn.commit()


def get_settings(conn):
    s = dict(DEFAULT_SETTINGS)
    for r in conn.execute("SELECT key,value FROM settings"):
        s[r["key"]] = r["value"]
    return s


def get_ref(conn, modality, region, metric):
    for reg in (region, "Any"):
        r = conn.execute(
            "SELECT value FROM ref_levels WHERE modality=? AND body_region=? AND metric=?",
            (modality, reg, metric)).fetchone()
        if r:
            return r["value"]
    return None


def add_patient(conn, patient_id, name="", dob="", sex="", weight_kg=None,
                pregnant=False, user="system"):
    patient_id = patient_id.strip()
    if not patient_id:
        raise ValueError("Patient ID is required")
    conn.execute(
        "INSERT INTO patients(patient_id,name,dob,sex,weight_kg,pregnant,created) "
        "VALUES (?,?,?,?,?,?,?)",
        (patient_id, "", dob, sex, weight_kg, int(bool(pregnant)), now_str()))
    conn.commit()
    audit(conn, user, "add_patient", patient_id)


def scrub_names(conn):
    """Patient names are never kept: clear any stored by an older version, including report copies."""
    changed = conn.execute("UPDATE patients SET name='' WHERE COALESCE(name,'')<>''").rowcount
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='reports'").fetchone():
        changed += conn.execute("UPDATE reports SET snapshot=json_remove(snapshot,'$.patient.name') "
                                "WHERE json_extract(snapshot,'$.patient.name') IS NOT NULL").rowcount
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone():
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)")]
        if "patient_id" in cols:
            changed += conn.execute("UPDATE users SET full_name=patient_id WHERE role='Patient' "
                                    "AND full_name<>patient_id").rowcount
    conn.commit()
    return changed


def add_unidentified_patient(conn, user, sex=""):
    """Temporary record for someone whose ID is not known yet (emergency, no papers). Merge it later."""
    day = dt.datetime.now().strftime("%Y%m%d")
    n = conn.execute("SELECT COUNT(*) c FROM patients WHERE patient_id LIKE ?", (f"UNK-{day}-%",)).fetchone()["c"] + 1
    pid = f"UNK-{day}-{n:03d}"
    add_patient(conn, pid, "", "", sex or "", None, False, user=user)
    conn.execute("UPDATE patients SET unidentified=1 WHERE patient_id=?", (pid,))
    conn.commit()
    return pid


def merge_patient(conn, from_id, to_id, user, role, reason):
    """Move every exam of an unidentified record onto the real patient. The temporary record is kept, marked merged."""
    _require(role, "merge_patient")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValueError("Give a reason of at least 5 characters.")
    a, b = get_patient(conn, from_id), get_patient(conn, to_id)
    if not a or not a["unidentified"] or a["merged_into"]:
        raise ValueError("Only an unmerged unidentified record can be merged.")
    if not b or b["merged_into"] or b["patient_id"] == a["patient_id"]:
        raise ValueError("Choose a different, existing patient to merge into.")
    if b["unidentified"]:
        raise ValueError("Merge into a real patient ID, not another temporary record.")
    with conn:
        conn.execute("UPDATE exams SET patient_id=? WHERE patient_id=?", (b["patient_id"], a["patient_id"]))
        conn.execute("UPDATE alerts SET patient_id=? WHERE patient_id=?", (b["patient_id"], a["patient_id"]))
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='reports'").fetchone():
            conn.execute("UPDATE reports SET patient_id=? WHERE patient_id=?", (b["patient_id"], a["patient_id"]))
        conn.execute("UPDATE patients SET merged_into=? WHERE patient_id=?", (b["patient_id"], a["patient_id"]))
    recompute_patient_doses(conn, b["patient_id"])      # dose is size/age adjusted: use the real patient's data
    conn.commit()
    audit(conn, user, "merge_patient", f"{a['patient_id']} -> {b['patient_id']}: {reason[:200]}")


def get_patient(conn, patient_id):
    return conn.execute("SELECT * FROM patients WHERE patient_id=?",
                        (patient_id.strip(),)).fetchone()


def search_patients(conn, text):
    like = f"%{text.strip()}%"
    return conn.execute(
        "SELECT * FROM patients WHERE merged_into IS NULL AND patient_id LIKE ? "
        "ORDER BY patient_id LIMIT 50",
        (like,)).fetchall()


def set_patient_cap(conn, patient_id, cap_msv, note, user, role):
    """Per-patient cumulative dose cap set by a radiologist. A reason is mandatory."""
    _require(role, "set_patient_cap")
    cap = _num(cap_msv)
    if cap is None:
        raise ValueError("Cap must be a positive number of mSv")
    if not (note or "").strip():
        raise ValueError("A reason is required for a patient-specific cap")
    if not get_patient(conn, patient_id):
        raise ValueError("Unknown patient")
    conn.execute("UPDATE patients SET dose_cap_msv=?, dose_cap_note=?, dose_cap_by=?, dose_cap_date=? "
                 "WHERE patient_id=?", (cap, note.strip(), user, now_str(), patient_id))
    conn.commit()
    audit(conn, user, "set_patient_cap", f"{patient_id} cap={cap:g} mSv reason={note.strip()}")


def clear_patient_cap(conn, patient_id, user, role):
    _require(role, "set_patient_cap")
    conn.execute("UPDATE patients SET dose_cap_msv=NULL, dose_cap_note=NULL, dose_cap_by=NULL, "
                 "dose_cap_date=NULL WHERE patient_id=?", (patient_id,))
    conn.commit()
    audit(conn, user, "clear_patient_cap", patient_id)


def _require(role, cap):
    import auth                      # here, because auth imports this module
    if not auth.can(role, cap):
        raise PermissionError("Your role cannot do this")


def csv_safe(frame):
    """Stop spreadsheet programs running typed text as a formula."""
    out = frame.copy()
    for c in out.columns:
        out[c] = out[c].map(lambda v: "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v)
    return out


def age_years(dob, when=None):
    if not dob:
        return None
    try:
        d = dt.datetime.strptime(dob[:10], "%Y-%m-%d")
    except ValueError:
        return None
    when = when or dt.datetime.now()
    return (when - d).days / 365.25


# ------------------------------------------------------------- dose maths --
def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def estimate_effective_dose(modality, region, dlp=None, dap=None):
    """Rough population-based estimate in mSv. NOT a personal risk figure."""
    region = region if region in CT_K else "Other"
    if modality == "CT" and _num(dlp):
        return round(float(dlp) * CT_K[region], 3)
    if _num(dap):
        return round(float(dap) * DAP_C[region], 3)
    return None


def cumulative_msv(conn, patient_id, until, days, exclude_exam_id=None):
    since = (until - dt.timedelta(days=days)).strftime(TS_FMT)
    q = ("SELECT COALESCE(SUM(COALESCE(eff_best_msv, eff_dose_msv)),0) AS s FROM exams "
         "WHERE patient_id=? AND exam_datetime>=? AND exam_datetime<=? AND COALESCE(voided,0)=0")
    args = [patient_id, since, until.strftime(TS_FMT)]
    if exclude_exam_id:
        q += " AND id!=?"
        args.append(exclude_exam_id)
    return conn.execute(q, args).fetchone()["s"]


# ------------------------------------------------------------ alert rules --
def evaluate(conn, patient_id, modality, region, when, values=None,
             exclude_exam_id=None, planned=False, exam_type=None):
    """Return a list of (level, message). level in {'info','warning','high'}."""
    values = values or {}
    s = get_settings(conn)
    p = get_patient(conn, patient_id)
    out = []

    # 1. per-exam values vs reference levels (only for completed exams)
    if not planned:
        key = ndrl.ref_key(exam_type, age_years(p["dob"], when), p["weight_kg"], s["child_age_years"]) if p else None
        for metric, label in METRIC_LABELS.items():
            v = _num(values.get(metric))
            ref = get_ref(conn, modality, key, metric) if v and key else None
            if v and ref and v >= s["high_priority_multiplier"] * ref:
                out.append(("warning", f"{label} = {v:g} is above the UK reference level {ref:g} ({key}). "
                                 "This is not a patient dose limit; check the protocol if the department "
                                 "median stays above it."))
        # physics consistency checks (typing / unit errors)
        out.extend(physics.sanity_checks(
            modality, region, values.get("ctdivol_mgy"), values.get("dlp_mgycm"),
            values.get("dap_gycm2"), values.get("air_kerma_mgy")))
        # skin-injury follow-up (tissue reactions), separate from cancer risk
        if modality in ("Fluoroscopy", "Interventional"):
            kerma, dap = _num(values.get("air_kerma_mgy")) or 0, _num(values.get("dap_gycm2")) or 0
            if kerma >= SKIN_SRDL_MGY or dap >= DAP_SRDL_GYCM2:
                out.append(("high", f"SKIN FOLLOW-UP NEEDED: air kerma {kerma:g} mGy / DAP {dap:g} Gy.cm2 "
                                    "reaches the substantial radiation dose level (5 Gy or 500 Gy.cm2). Tell the "
                                    "patient, record it, and check the skin at 2 to 4 weeks."))
            elif kerma >= SKIN_NOTIFY_MGY or dap >= DAP_NOTIFY_GYCM2:
                out.append(("warning", f"Skin dose notification: air kerma {kerma:g} mGy / DAP {dap:g} Gy.cm2. "
                                       "Consider advising the patient to report any skin redness."))

    # 2. possible repeat examination
    win = int(s["repeat_window_days"])
    since = (when - dt.timedelta(days=win)).strftime(TS_FMT)
    q = ("SELECT exam_datetime FROM exams WHERE patient_id=? AND modality=? "
         "AND body_region=? AND exam_datetime>=? AND exam_datetime<=? AND COALESCE(voided,0)=0")
    args = [patient_id, modality, region, since, when.strftime(TS_FMT)]
    if exclude_exam_id:
        q += " AND id!=?"
        args.append(exclude_exam_id)
    prev = conn.execute(q + " ORDER BY exam_datetime DESC LIMIT 1", args).fetchone()
    if prev:
        out.append(("warning",
                    f"Possible repeat: same {modality} / {region} on {prev['exam_datetime']} "
                    f"(within {win} days). Review justification; consider a non-ionizing alternative."))

    # 3. cumulative dose, department maximums and patient-specific cap
    cwin = int(s["cumulative_window_days"])
    # (when called after insert, the new exam is already included in the total)
    cum = cumulative_msv(conn, patient_id, when, cwin)
    dmax_c = s["dept_max_cumulative_msv"]
    cap = p["dose_cap_msv"] if p and p["dose_cap_msv"] else None

    eff_this = None
    if not planned and p:
        std = estimate_effective_dose(modality, region, values.get("dlp_mgycm"), values.get("dap_gycm2"))
        eff_this = best_dose(modality, region, values.get("ctdivol_mgy"), std, values.get("diameter_cm"),
                             p["dob"], p["weight_kg"], when)
    if eff_this and eff_this > s["dept_max_exam_msv"]:
        out.append(("high", f"This exam's estimated effective dose ({eff_this:.1f} mSv) exceeds the "
                            f"department maximum per exam ({s['dept_max_exam_msv']:g} mSv)."))
    if cum > dmax_c:
        out.append(("high", f"Cumulative estimated dose over {cwin} days is {cum:.1f} mSv, above the "
                            f"department maximum ({dmax_c:g} mSv). Radiologist approval needed."))
    elif cum > s["cumulative_review_msv"]:
        out.append(("warning",
                    f"Cumulative estimated dose over {cwin} days is {cum:.1f} mSv "
                    f"(review trigger {s['cumulative_review_msv']:g} mSv)."))
    elif planned:
        out.append(("info", f"Cumulative estimated dose over the last {cwin} days: {cum:.1f} mSv."))
    if cap:
        who = f"{p['dose_cap_by']}, {p['dose_cap_date']}" if p["dose_cap_by"] else "radiologist"
        why = f" Reason: {p['dose_cap_note']}" if p["dose_cap_note"] else ""
        if cum > cap:
            out.append(("high", f"Patient-specific cap of {cap:g} mSv exceeded: cumulative {cum:.1f} mSv "
                                f"over {cwin} days (cap set by {who}).{why}"))
        elif planned:
            out.append(("info", f"Patient-specific cap {cap:g} mSv (set by {who}): "
                                f"{max(cap - cum, 0):.1f} mSv remaining.{why}"))
    if planned:
        room = dmax_c - cum
        out.append(("info", f"Department cumulative maximum {dmax_c:g} mSv: "
                            f"{max(room, 0):.1f} mSv remaining over {cwin} days."))
        typ = TYPICAL_MSV.get((modality, region))
        if typ is not None:
            after = cum + typ
            over = after > min(dmax_c, cap or dmax_c)
            out.append(("warning" if over else "info",
                        f"A typical adult {modality} / {region} adds about {typ:g} mSv: projected total "
                        f"{after:.1f} mSv" + (", which would exceed the limit." if over else ".")))
        n_missing = undosed_count(conn, patient_id)
        if n_missing:
            out.append(("warning", f"{n_missing} earlier exam(s) have no dose estimate, so the real total "
                                   "is higher than shown."))

    # 4. pregnancy
    if p and p["pregnant"] and region in PELVIC_REGIONS:
        out.append(("high", "Patient is recorded as PREGNANT and this exam involves the "
                            "abdomen/pelvis. Confirm justification and consider alternatives."))
    elif planned and p and p["sex"] == "F" and region in PELVIC_REGIONS:
        a = age_years(p["dob"], when)
        if a is not None and 12 <= a <= 55:
            out.append(("warning", "Ask and record whether the patient could be pregnant before this exam."))

    # 5. paediatric
    if p:
        a = age_years(p["dob"], when)
        if a is not None and a < s["child_age_years"]:
            out.append(("info", f"Paediatric patient (~{a:.0f} y): use a paediatric protocol."))

    return out


def add_exam(conn, patient_id, exam, user="system"):
    """Insert an exam, compute effective dose, run alerts. Returns (id, eff, alerts)."""
    when = exam.get("exam_datetime") or dt.datetime.now()
    if isinstance(when, str):
        when = dt.datetime.strptime(when, TS_FMT)
    patient_id = patient_id.strip()
    p = get_patient(conn, patient_id)
    if not p:
        raise ValueError("Unknown patient")
    uid = exam.get("source_uid") or None
    if uid and conn.execute("SELECT 1 FROM exams WHERE source_uid=?", (uid,)).fetchone():
        raise ValueError("This DICOM file has already been imported. Saving it again would double-count the dose.")
    modality, region = exam["modality"], exam.get("body_region") or "Other"
    exam_type = exam.get("exam_type") or None
    if exam_type and ndrl.TYPE_MODALITY.get(exam_type) != modality:
        raise ValueError(f"Exam type '{exam_type}' does not belong to {modality}.")
    vals = {k: _num(exam.get(k)) for k in
            ("ctdivol_mgy", "dlp_mgycm", "dap_gycm2", "air_kerma_mgy",
             "fluoro_time_min", "kvp", "mas", "diameter_cm")}
    eff = estimate_effective_dose(modality, region, vals["dlp_mgycm"], vals["dap_gycm2"])
    with conn:        # exam and its alerts are saved together, or not at all
        cur = conn.execute(
            """INSERT INTO exams(patient_id, exam_datetime, modality, body_region, protocol,
               machine, operator, indication, ctdivol_mgy, dlp_mgycm, dap_gycm2, air_kerma_mgy,
               fluoro_time_min, kvp, mas, diameter_cm, eff_dose_msv, source, created)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (patient_id, when.strftime(TS_FMT), modality, region, exam.get("protocol", ""),
             exam.get("machine", ""), exam.get("operator", user), exam.get("indication", ""),
             vals["ctdivol_mgy"], vals["dlp_mgycm"], vals["dap_gycm2"], vals["air_kerma_mgy"],
             vals["fluoro_time_min"], vals["kvp"], vals["mas"], vals["diameter_cm"], eff,
             exam.get("source", "manual"), now_str()))
        exam_id = cur.lastrowid
        src_ = exam.get("source", "manual")
        reason_ = (exam.get("entry_reason") or "").strip() or None
        late_ = 1 if when < dt.datetime.now() - dt.timedelta(hours=24) else 0
        verify_ = 1 if (src_ in ("image", "camera") or (src_ == "manual" and reason_)) else 0
        conn.execute("UPDATE exams SET eff_best_msv=?, source_uid=?, exam_type=?, entry_reason=?, late_entry=?, "
                     "needs_verify=? WHERE id=?",
                     (best_dose(modality, region, vals["ctdivol_mgy"], eff, vals["diameter_cm"],
                                p["dob"], p["weight_kg"], when), uid, exam_type, reason_, late_, verify_, exam_id))
        alerts = evaluate(conn, patient_id, modality, region, when, vals,
                          exclude_exam_id=exam_id, exam_type=exam_type)
        for lvl, msg in alerts:
            conn.execute("INSERT INTO alerts(exam_id,patient_id,level,message,created) VALUES (?,?,?,?,?)",
                         (exam_id, patient_id, lvl, msg, now_str()))
    audit(conn, user, "add_exam", f"{patient_id} exam#{exam_id} {modality}/{region}")
    return exam_id, eff, alerts


def void_exam(conn, exam_id, user, role, reason):
    """Cancel a wrong exam. It stays in the table (marked), leaves every total, and the reason is audited."""
    import auth
    if not auth.can(role, "void_exam"):
        raise PermissionError("Only a radiologist, medical physicist or administrator can cancel an exam.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValueError("Give a reason of at least 5 characters.")
    e = conn.execute("SELECT patient_id, voided FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not e:
        raise ValueError("Unknown exam.")
    if e["voided"]:
        raise ValueError("This exam is already cancelled.")
    with conn:
        conn.execute("UPDATE exams SET voided=1, void_reason=?, voided_by=?, voided_at=? WHERE id=?",
                     (reason, user, now_str(), exam_id))
        conn.execute("DELETE FROM alerts WHERE exam_id=?", (exam_id,))
    audit(conn, user, "void_exam", f"{e['patient_id']} exam#{exam_id}: {reason[:200]}")


def verify_exam(conn, exam_id, user):
    """A second person confirms a hand-typed or OCR entry. The person who entered it cannot verify it."""
    e = conn.execute("SELECT operator, needs_verify, verified_by, voided FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not e or e["voided"]:
        raise ValueError("Unknown or cancelled exam.")
    if not e["needs_verify"] or e["verified_by"]:
        raise ValueError("Nothing to verify for this exam.")
    if (e["operator"] or "").lower() == user.lower():
        raise PermissionError("A second person must verify this entry, not the person who entered it.")
    with conn:
        conn.execute("UPDATE exams SET verified_by=?, verified_at=? WHERE id=?", (user, now_str(), exam_id))
    audit(conn, user, "verify_exam", f"exam#{exam_id}")


# ------------------------------------------------------------ DICOM reader --
_UNIT_TO = {  # UCUM unit code -> multiplier to Gy.cm2 / mGy.cm / mGy / minutes
    "Gy.m2": 10000.0,   # -> Gy·cm²
    "mGy.m2": 10.0,
    "uGy.m2": 0.01,
    "Gy.cm2": 1.0,
    "dGy.cm2": 0.1,
    "cGy.cm2": 0.01,
    "mGy.cm2": 0.001,
    "s": 1.0 / 60.0,
    "mGy.cm": 1.0,
    "mGy": 1.0,
    "Gy": 1000.0,       # air kerma Gy -> mGy
}
_RDSR_NAMES = {
    "CT Dose Length Product Total": "dlp_mgycm",
    "Mean CTDIvol": "ctdivol_mgy",
    "Dose Area Product Total": "dap_gycm2",
    "Accumulated Projection Xray Dose Area Product": "dap_gycm2",  # variant naming
    "Total Air Kerma": "air_kerma_mgy",
    "Dose (RP) Total": "air_kerma_mgy",
    "Total Fluoro Time": "fluoro_time_min",
}
# totals reported once per X-ray plane, so a biplane system's values are added together
_SUMMED = {"dap_gycm2", "air_kerma_mgy", "fluoro_time_min"}
_BODY_PART = {"HEAD": "Head", "SKULL": "Head", "BRAIN": "Head", "NECK": "Neck", "CHEST": "Chest",
              "ABDOMEN": "Abdomen", "PELVIS": "Pelvis", "ABDOMENPELVIS": "Abdomen-Pelvis",
              "LSPINE": "Spine", "CSPINE": "Spine", "TSPINE": "Spine", "SPINE": "Spine",
              "HAND": "Extremity", "FOOT": "Extremity", "KNEE": "Extremity", "EXTREMITY": "Extremity"}
_MODALITY_MAP = {"CT": "CT", "CR": "Radiography", "DX": "Radiography",
                 "MG": "Radiography", "RF": "Fluoroscopy", "XA": "Interventional"}


def _walk_sr(items, found):
    for it in items or []:
        try:
            name = it.ConceptNameCodeSequence[0].CodeMeaning
        except Exception:
            name = None
        if name in _RDSR_NAMES and hasattr(it, "MeasuredValueSequence"):
            mv = it.MeasuredValueSequence[0]
            try:
                unit = mv.MeasurementUnitsCodeSequence[0].CodeValue
            except Exception:
                unit = ""
            key = _RDSR_NAMES[name]
            if unit in _UNIT_TO:   # never guess an unknown unit: leave the field for manual entry
                val = float(mv.NumericValue) * _UNIT_TO[unit]
                if key in _SUMMED:
                    found[key] = found.get(key, 0.0) + val
                else:   # keep the largest value seen (e.g. several CTDIvol per series)
                    found[key] = max(found.get(key, 0.0), val)
        _walk_sr(getattr(it, "ContentSequence", None), found)


def parse_dicom_dose(file_or_path):
    """Best-effort extraction of dose info from a DICOM image or Dose SR (RDSR).
    UNTESTED on real scanner files - validate with TUTH sample exports."""
    import pydicom
    ds = pydicom.dcmread(file_or_path, force=True)
    g = lambda k, d="": (str(ds.get(k, d)) if ds.get(k, None) is not None else d)

    res = {"patient_id": g("PatientID"), "sex": g("PatientSex"),
           "dob": "", "machine": (g("Manufacturer") + " " + g("ManufacturerModelName")).strip(),
           "modality": _MODALITY_MAP.get(g("Modality"), ""), "dicom_modality": g("Modality"),
           "exam_datetime": None, "found": {},
           "region": _BODY_PART.get(g("BodyPartExamined").upper().replace(" ", ""), ""),
           "weight_kg": _num(ds.get("PatientWeight", None)),
           "source_uid": g("SOPInstanceUID")}
    b = g("PatientBirthDate")
    if len(b) == 8:
        res["dob"] = f"{b[:4]}-{b[4:6]}-{b[6:]}"
    d, t = g("StudyDate"), g("StudyTime")
    if len(d) == 8:
        try:
            res["exam_datetime"] = dt.datetime.strptime(d + (t[:4] or "0000"), "%Y%m%d%H%M")
        except ValueError:
            pass

    f = res["found"]
    # header fields (projection images)
    if ds.get("ImageAndFluoroscopyAreaDoseProduct", None) is not None:
        # DICOM PS3.3: (0018,115E) is in dGy*cm*cm
        f["dap_gycm2"] = float(ds.ImageAndFluoroscopyAreaDoseProduct) * 0.1
    if ds.get("KVP", None) is not None:
        f["kvp"] = float(ds.KVP)
    if ds.get("Exposure", None) is not None:
        f["mas"] = float(ds.Exposure)                        # (0018,1152) is already in mAs
    elif ds.get("ExposureInuAs", None) is not None:
        f["mas"] = float(ds.ExposureInuAs) / 1000.0
    if ds.get("CTDIvol", None) is not None:
        f["ctdivol_mgy"] = float(ds.CTDIvol)
    # structured report content
    _walk_sr(getattr(ds, "ContentSequence", None), f)
    if not res["modality"] and (f.get("dlp_mgycm") or f.get("ctdivol_mgy")):
        res["modality"] = "CT"     # a CT dose report has Modality 'SR'
    return res

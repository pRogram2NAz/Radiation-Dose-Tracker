"""Fill the database with FAKE demo patients and exams. Safe to re-run (resets DB)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for _d in ("core", "accounts", "patients", "dose_limits", "reporting", "settings", "dashboard"):
    sys.path.insert(0, str(ROOT / _d))   # feature folders, so modules keep their simple names

import random
import datetime as dt
import dose_core as dc
import ndrl
import reports


def _saved_users():
    """Sign-in accounts in the old database, so a demo reset does not delete them."""
    import sqlite3
    if not dc.DB_PATH.exists():
        return []
    try:
        c = sqlite3.connect(str(dc.DB_PATH))
        c.row_factory = sqlite3.Row
        rows = [dict(r) for r in c.execute("SELECT * FROM users")]
        c.close()
        return rows
    except sqlite3.Error:
        return []


def main(reset=True, keep_users=True):
    saved = _saved_users() if (reset and keep_users) else []
    if reset:
        for suffix in ("", "-wal", "-shm"):
            Path(str(dc.DB_PATH) + suffix).unlink(missing_ok=True)
    conn = dc.connect()
    dc.init_db(conn)
    reports.init(conn)
    if saved:
        import auth
        auth.init(conn)
        for u in saved:
            u.pop("id", None)
            conn.execute(f"INSERT INTO users({','.join(u)}) VALUES ({','.join('?' * len(u))})", list(u.values()))
        conn.commit()
        print(f"Kept {len(saved)} existing sign-in account(s).")
    random.seed(42)
    today = dt.datetime.now().replace(second=0, microsecond=0)

    def ago(days, hour=10):
        return (today - dt.timedelta(days=days)).replace(hour=hour, minute=0)

    # ---- fake patients -----------------------------------------------------
    people = [
        ("P0001", "Demo Patient 1", "1968-03-14", "M", 72, False),
        ("P0002", "Demo Patient 2", "1985-07-02", "F", 60, False),
        ("P0003", "Demo Patient 3", "1993-11-21", "F", 58, True),    # pregnant
        ("P0004", "Demo Patient 4", "2016-05-09", "M", 22, False),   # child
        ("P0005", "Demo Patient 5", "1955-01-30", "M", 80, False),   # interventional
        ("P0006", "Demo Patient 6", "1979-09-12", "F", 65, False),   # repeat CT
        ("P0007", "Demo Patient 7", "1990-02-25", "M", 70, False),   # high cumulative
        ("P0008", "Demo Patient 8", "1972-12-05", "F", 68, False),
        ("P0009", "Demo Patient 9", "2021-03-02", "F", 18, False),   # 5-year-old: size effect
        ("P0010", "Demo Patient 10", "1982-08-17", "M", 75, False),  # typing-error demo
    ]
    for pid, name, dob, sex, w, preg in people:
        dc.add_patient(conn, pid, "", dob, sex, w, preg, user="seed")

    def ct_type(pid, region):
        if pid in ("P0004", "P0009") and region == "Chest":
            return ndrl.CHILD_CHEST
        return {"Head": ndrl.ADULT_STROKE, "Chest": "CT chest: lung cancer",
                "Abdomen-Pelvis": "CT abdomen-pelvis: abscess"}.get(region)

    def ct(pid, days, region, ctdi, dlp, proto="Routine", machine="CT-1", diameter=None):
        dc.add_exam(conn, pid, dict(exam_datetime=ago(days), modality="CT", body_region=region,
                                    protocol=proto, machine=machine, exam_type=ct_type(pid, region), ctdivol_mgy=ctdi,
                                    dlp_mgycm=dlp, indication="demo", operator="seed",
                                    diameter_cm=diameter, source="seed"), user="seed")

    def xr(pid, days, region, dap, machine="DR-1"):
        dc.add_exam(conn, pid, dict(exam_datetime=ago(days), modality="Radiography",
                                    body_region=region, machine=machine, dap_gycm2=dap, exam_type="X-ray " + region.lower(),
                                    kvp=random.choice([70, 80, 90, 110]), mas=random.choice([4, 6, 10]),
                                    indication="demo", operator="seed", source="seed"), user="seed")

    def intv(pid, days, region, dap, kerma, fl, modality="Interventional"):
        dc.add_exam(conn, pid, dict(exam_datetime=ago(days), modality=modality,
                                    body_region=region, machine="Cath-1", dap_gycm2=dap,
                                    air_kerma_mgy=kerma, fluoro_time_min=fl, indication="demo",
                                    exam_type="Thoracic endovascular aortic repair (TEVAR)" if dap > 180 else None,
                                    operator="seed", source="seed"), user="seed")

    # routine, no alerts
    xr("P0001", 200, "Chest", 0.12)
    ct("P0001", 120, "Chest", 8, 270)
    xr("P0002", 90, "Chest", 0.15)
    ct("P0002", 40, "Abdomen", 12, 520)
    xr("P0008", 60, "Chest", 0.10)
    ct("P0008", 10, "Head", 45, 780)

    # pregnant patient with abdominal CT -> HIGH alert
    ct("P0003", 5, "Abdomen-Pelvis", 14, 640)

    # child
    xr("P0004", 3, "Chest", 0.05)
    ct("P0004", 14, "Chest", 1.8, 36, diameter=19.0)

    # same displayed dose, very different patient: 5-year-old vs adult chest CT
    ct("P0009", 20, "Chest", 9, 320)

    # typing error: DLP entered with an extra digit -> implied scan length 356 cm
    ct("P0010", 8, "Chest", 9, 3200)

    # interventional with very high air kerma -> HIGH alert
    intv("P0005", 20, "Chest", 210, 5400, 55)    # above the 5 Gy skin follow-up level
    intv("P0005", 2, "Abdomen", 40, 1200, 30, modality="Fluoroscopy")

    # repeat head CT within 30 days + above-reference DLP -> warnings
    ct("P0006", 25, "Head", 58, 950)
    ct("P0006", 6, "Head", 75, 1300)

    # high cumulative dose over 12 months: near the department maximum (100 mSv), over the patient cap
    for d, region, dlp in [(300, "Chest", 330), (270, "Abdomen-Pelvis", 760), (235, "Abdomen-Pelvis", 750),
                           (200, "Abdomen-Pelvis", 770), (165, "Abdomen-Pelvis", 740), (130, "Abdomen-Pelvis", 760),
                           (100, "Chest", 320), (45, "Abdomen-Pelvis", 750)]:
        ct("P0007", d, region, 10, dlp)

    # ---- bulk fake workload so the department dashboard has something to analyse ----
    # CT-2 is made to run high for chest CT, so the machine comparison has an outlier to find.
    for i in range(11, 51):
        pid = f"P{i:04d}"
        year = random.choice(range(1945, 2006))
        dc.add_patient(conn, pid, "", f"{year}-{random.randint(1, 12):02d}-15",
                       random.choice(["M", "F"]), round(random.uniform(45, 90), 0) if year < 2010 else 30.0,
                       False, user="seed")
    g = random.gauss
    bulk_pids = [f"P{i:04d}" for i in range(11, 51)]
    used = {}                       # no accidental repeats within 30 days
    for _ in range(275):
        pid = random.choice(bulk_pids)
        days = random.randint(1, 360)
        kind = random.choices(["ct_head", "ct_chest", "ct_ap", "xr_chest", "xr_abd", "fluoro", "intv"],
                              weights=[14, 18, 12, 30, 8, 8, 6])[0]
        seen = used.setdefault((pid, kind), [])
        if any(abs(days - x) <= 31 for x in seen) or (kind.startswith("ct") and
                sum(len(v) for (p_, k), v in used.items() if p_ == pid and k.startswith("ct")) >= 3):
            continue
        seen.append(days)
        base = dict(exam_datetime=ago(days, random.choice([8, 9, 10, 11, 13, 14, 15])),
                    indication="demo", operator="seed", source="seed")
        if kind == "ct_head":
            m = random.choice(["CT-1", "CT-2"])
            ex = dict(base, modality="CT", body_region="Head", machine=m,
                      ctdivol_mgy=max(g(40, 4), 10), dlp_mgycm=max(g(680, 70), 100))
        elif kind == "ct_chest":
            m = random.choice(["CT-1", "CT-2"])
            hi = m == "CT-2"
            ex = dict(base, modality="CT", body_region="Chest", machine=m,
                      ctdivol_mgy=max(g(12 if hi else 7, 0.8), 2), dlp_mgycm=max(g(420 if hi else 240, 30), 60))
        elif kind == "ct_ap":
            ex = dict(base, modality="CT", body_region="Abdomen-Pelvis", machine=random.choice(["CT-1", "CT-2"]),
                      ctdivol_mgy=max(g(8, 1), 3), dlp_mgycm=max(g(420, 50), 100))
        elif kind == "xr_chest":
            m = random.choice(["DR-1", "DR-2"])
            ex = dict(base, modality="Radiography", body_region="Chest", machine=m,
                      dap_gycm2=max(g(0.11 if m == "DR-2" else 0.09, 0.012), 0.02), kvp=110, mas=4)
        elif kind == "xr_abd":
            ex = dict(base, modality="Radiography", body_region="Abdomen", machine="DR-1",
                      dap_gycm2=max(g(1.5, 0.25), 0.3), kvp=80, mas=20)
        elif kind == "fluoro":
            ex = dict(base, modality="Fluoroscopy", body_region="Abdomen", machine="FL-1",
                      air_kerma_mgy=max(g(300, 120), 30), dap_gycm2=max(g(8, 3), 1), fluoro_time_min=max(g(4, 2), 0.5))
        else:
            ex = dict(base, modality="Interventional", body_region="Chest", machine="Cath-1",
                      air_kerma_mgy=max(g(900, 350), 100), dap_gycm2=max(g(40, 15), 5), fluoro_time_min=max(g(15, 6), 2))
        ex["exam_type"] = {"ct_head": ndrl.ADULT_STROKE, "ct_chest": "CT chest: lung cancer",
                           "ct_ap": "CT abdomen-pelvis: abscess", "xr_chest": "X-ray chest",
                           "xr_abd": "X-ray abdomen"}.get(kind)
        dc.add_exam(conn, pid, ex, user="seed")

    # demo reports and a patient-specific cap (author names are labels only; no accounts are seeded)
    dc.set_patient_cap(conn, "P0007", 60, "Repeated CT follow-up; keep cumulative dose under review",
                       "demo.radiologist", "Radiologist")
    r1 = reports.create_report(conn, "demo.technologist", "P0007", "12-month cumulative dose review",
                               "Cumulative dose summary", "", "",
                               "Follow-up imaging, repeated abdomen-pelvis CT",
                               "Cumulative estimated dose is above the review trigger. Five CT exams in 12 months.",
                               "Consider MRI or ultrasound for the next follow-up.")
    reports.finalize(conn, "demo.radiologist", "Radiologist", r1)
    reports.create_report(conn, "demo.technologist", "P0003", "Pre-exam justification, pregnant patient",
                          "Pre-exam justification review", "", "",
                          "Abdominal CT in a patient recorded as pregnant",
                          "Draft: justification to be confirmed with the referring doctor.", "")

    # an unidentified trauma patient with a hand-typed exam: shows Corrections (verify, merge into a real ID)
    unk = dc.add_unidentified_patient(conn, "seed", "M")
    dc.add_exam(conn, unk, dict(exam_datetime=ago(1), modality="CT", body_region="Head", machine="CT-1",
                                ctdivol_mgy=42, dlp_mgycm=700, indication="demo trauma", operator="demo.technologist",
                                source="manual", entry_reason="Trauma arrival, dose report not received from the machine"),
                user="seed")

    n = conn.execute("SELECT COUNT(*) c FROM exams").fetchone()["c"]
    a = conn.execute("SELECT COUNT(*) c FROM alerts").fetchone()["c"]
    np_ = conn.execute("SELECT COUNT(*) c FROM patients").fetchone()["c"]
    print(f"Seeded {np_} patients, {n} exams, {a} alerts -> {dc.DB_PATH}")


if __name__ == "__main__":
    main(keep_users="--wipe-users" not in sys.argv)

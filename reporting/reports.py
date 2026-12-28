"""
Radiology dose reports: create, search, finalize, addendum, PDF (PROTOTYPE).

A report stores a SNAPSHOT of the patient's dose data at the time it was written,
so a finalized report never changes when new exams are added later.
Finalized reports are locked; corrections go in as dated addenda.
"""
import io
import json
import datetime as dt
from xml.sax.saxutils import escape

import datetime

import dose_core as dc
import physics as ph
import auth

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id TEXT NOT NULL, title TEXT, report_type TEXT,
  period_from TEXT, period_to TEXT, status TEXT NOT NULL DEFAULT 'draft',
  created TEXT, created_by TEXT, finalized TEXT, finalized_by TEXT,
  indication TEXT, comments TEXT, recommendation TEXT, snapshot TEXT);
CREATE TABLE IF NOT EXISTS report_addenda(
  id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL,
  created TEXT, user TEXT, text TEXT);
CREATE INDEX IF NOT EXISTS idx_reports_patient ON reports(patient_id);
"""

REPORT_TYPES = ["Cumulative dose summary", "Pre-exam justification review", "Dose incident review"]
STATUSES = ["draft", "final"]


def init(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def number(rid):
    return f"R{int(rid):06d}"


# --------------------------------------------------------------- snapshot --
def build_snapshot(conn, pid, d_from=None, d_to=None):
    p = dc.get_patient(conn, pid)
    if not p:
        raise ValueError("Unknown patient")
    q = "SELECT * FROM exams WHERE patient_id=? AND COALESCE(voided,0)=0"
    args = [pid]
    if d_from:
        q += " AND exam_datetime>=?"
        args.append(f"{d_from} 00:00")
    if d_to:
        q += " AND exam_datetime<=?"
        args.append(f"{d_to} 23:59")
    exams = conn.execute(q + " ORDER BY exam_datetime", args).fetchall()

    rows, exposures = [], []
    for e in exams:
        when = dt.datetime.strptime(e["exam_datetime"], dc.TS_FMT)
        age = dc.age_years(p["dob"], when)
        r = ph.exam_physics(e["modality"], e["body_region"], e["ctdivol_mgy"], e["eff_dose_msv"],
                            e["diameter_cm"], age, p["weight_kg"])
        if e["eff_dose_msv"]:
            exposures.append({"e_msv": r["e_adj"], "age": age, "sex": p["sex"]})
        rows.append({
            "exam_id": e["id"], "when": e["exam_datetime"], "modality": e["modality"],
            "region": e["body_region"], "ctdivol": e["ctdivol_mgy"], "dlp": e["dlp_mgycm"],
            "dap": e["dap_gycm2"], "air_kerma": e["air_kerma_mgy"],
            "eff_std": e["eff_dose_msv"],
            "eff_adj": round(r["e_adj"], 2) if r["e_adj"] else None,
            "indication": e["indication"] or ""})
    risk = ph.lifetime_risk(exposures) if exposures else None
    ids = [e["id"] for e in exams]
    alerts = []
    if ids:
        marks = ",".join("?" * len(ids))
        alerts = [{"level": a["level"], "message": a["message"]} for a in conn.execute(
            f"SELECT level,message FROM alerts WHERE exam_id IN ({marks}) ORDER BY id", ids)]
    return {
        "taken": dc.now_str(),
        "patient": {"id": p["patient_id"], "dob": p["dob"], "sex": p["sex"],
                    "weight_kg": p["weight_kg"], "pregnant": bool(p["pregnant"]),
                    "dose_cap_msv": p["dose_cap_msv"], "dose_cap_note": p["dose_cap_note"],
                    "dose_cap_by": p["dose_cap_by"]},
        "exams": rows,
        "total_std": round(sum((e["eff_dose_msv"] or 0) for e in exams), 2),
        "total_adj": round(sum(x["e_msv"] for x in exposures), 2),
        "risk": ({k: risk[k] for k in ("median", "p5", "p95")} if risk else None),
        "alerts": alerts,
        "limits": {k: dc.get_settings(conn)[k] for k in
                   ("dept_max_exam_msv", "dept_max_cumulative_msv", "cumulative_window_days")},
    }


# ------------------------------------------------------------------ CRUD --
def create_report(conn, user, pid, title, report_type, d_from, d_to,
                  indication="", comments="", recommendation=""):
    if not (title or "").strip():
        raise ValueError("A report title is required")
    if report_type not in REPORT_TYPES:
        raise ValueError("Unknown report type")
    if d_from and d_to and str(d_from) > str(d_to):
        raise ValueError("The start date is after the end date")
    snap = build_snapshot(conn, pid, d_from, d_to)
    cur = conn.execute(
        "INSERT INTO reports(patient_id,title,report_type,period_from,period_to,status,created,"
        "created_by,indication,comments,recommendation,snapshot) VALUES (?,?,?,?,?,'draft',?,?,?,?,?,?)",
        (pid, title.strip(), report_type, d_from or "", d_to or "", dc.now_str(), user,
         indication, comments, recommendation, json.dumps(snap)))
    conn.commit()
    rid = cur.lastrowid
    dc.audit(conn, user, "report_created", f"{number(rid)} patient={pid}")
    return rid


def get_report(conn, rid):
    return conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()


def can_edit_draft(rep, user, role):
    return rep["status"] == "draft" and (rep["created_by"] == user or auth.can(role, "finalize_report"))


def update_draft(conn, user, role, rid, title, indication, comments, recommendation, refresh=False):
    rep = get_report(conn, rid)
    if not rep:
        raise ValueError("Unknown report")
    if not can_edit_draft(rep, user, role):
        raise PermissionError("You cannot edit this report")
    if not (title or "").strip():
        raise ValueError("A report title is required")
    snap = rep["snapshot"]
    if refresh:
        snap = json.dumps(build_snapshot(conn, rep["patient_id"], rep["period_from"], rep["period_to"]))
    conn.execute("UPDATE reports SET title=?, indication=?, comments=?, recommendation=?, snapshot=? "
                 "WHERE id=? AND status='draft'",
                 (title.strip(), indication, comments, recommendation, snap, rid))
    conn.commit()
    dc.audit(conn, user, "report_edited", number(rid))


def finalize(conn, user, role, rid):
    if not auth.can(role, "finalize_report"):
        raise PermissionError("Only a radiologist or medical physicist can finalize a report")
    rep = get_report(conn, rid)
    if not rep or rep["status"] != "draft":
        raise ValueError("Only a draft can be finalized")
    if not (rep["comments"] or "").strip() and not (rep["recommendation"] or "").strip():
        raise ValueError("Add comments or a recommendation before finalizing")
    snap = json.dumps(build_snapshot(conn, rep["patient_id"], rep["period_from"], rep["period_to"]))
    conn.execute("UPDATE reports SET status='final', finalized=?, finalized_by=?, snapshot=? "
                 "WHERE id=? AND status='draft'", (dc.now_str(), user, snap, rid))
    conn.commit()
    dc.audit(conn, user, "report_finalized", number(rid))


def add_addendum(conn, user, role, rid, text):
    rep = get_report(conn, rid)
    if not rep or rep["status"] != "final":
        raise ValueError("Addenda can only be added to a final report")
    if not auth.can(role, "finalize_report"):
        raise PermissionError("Only a radiologist or medical physicist can add an addendum")
    if not (text or "").strip():
        raise ValueError("Addendum text is empty")
    conn.execute("INSERT INTO report_addenda(report_id,created,user,text) VALUES (?,?,?,?)",
                 (rid, dc.now_str(), user, text.strip()))
    conn.commit()
    dc.audit(conn, user, "report_addendum", number(rid))


def addenda(conn, rid):
    return conn.execute("SELECT * FROM report_addenda WHERE report_id=? ORDER BY id", (rid,)).fetchall()


def dt_taken(stamp):
    return datetime.datetime.strptime(stamp, dc.TS_FMT)


def search(conn, text="", status="", d_from="", d_to="", author=""):
    q = ("SELECT r.id, r.patient_id, r.title, r.report_type, r.status, "
         "r.created, r.created_by, r.finalized_by FROM reports r LEFT JOIN patients p "
         "ON p.patient_id=r.patient_id WHERE 1=1")
    args = []
    t = (text or "").strip()
    if t:
        esc = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{esc}%"
        digits = t.upper().lstrip("R").lstrip("0")
        by_id = digits.isdigit() and len(digits) <= 9
        cols = ("r.patient_id", "r.title", "r.comments", "r.indication", "r.recommendation")
        q += (" AND (" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in cols)
              + (" OR r.id=?" if by_id else "") + ")")
        args += [like] * len(cols) + ([int(digits)] if by_id else [])
    if status in STATUSES:
        q += " AND r.status=?"
        args.append(status)
    if d_from:
        q += " AND r.created>=?"
        args.append(f"{d_from} 00:00")
    if d_to:
        q += " AND r.created<=?"
        args.append(f"{d_to} 23:59")
    if (author or "").strip():
        q += " AND r.created_by LIKE ?"
        args.append(f"%{author.strip()}%")
    return conn.execute(q + " ORDER BY r.id DESC LIMIT 200", args).fetchall()


# -------------------------------------------------------------------- PDF --
def _t(x):
    """Text safe for the built-in PDF fonts (Latin-1 only) and for reportlab markup."""
    x = "" if x is None else str(x)
    return escape(x.encode("latin-1", "replace").decode("latin-1")).replace("\n", "<br/>")


def make_pdf(conn, rid):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

    rep = get_report(conn, rid)
    snap = json.loads(rep["snapshot"])
    pt = snap["patient"]
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=9.5, leading=13)
    small = ParagraphStyle("s", parent=body, fontSize=8, leading=10, textColor=colors.HexColor("#444444"))
    h = ParagraphStyle("h", parent=ss["Heading2"], fontSize=12, spaceBefore=8, spaceAfter=3)
    title = ParagraphStyle("t", parent=ss["Title"], fontSize=17, alignment=0, spaceAfter=2)
    cell = ParagraphStyle("c", parent=body, fontSize=8, leading=9.5)

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(15 * mm, 9 * mm, f"{number(rid)}  -  {rep['status'].upper()}  -  "
                          "PROTOTYPE, demo data. Estimates only, not a medical device.")
        canvas.drawRightString(195 * mm, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=14 * mm, bottomMargin=16 * mm,
                            title=f"{number(rid)} {rep['title']}", author=rep["created_by"] or "")
    st = []
    st.append(Paragraph(_t(rep["title"]), title))
    st.append(Paragraph(_t(f"{number(rid)}  |  {rep['report_type']}  |  Status: {rep['status'].upper()}"), small))
    st.append(Spacer(1, 4))

    years = dc.age_years(pt["dob"], dt_taken(snap["taken"]))
    info = [["Patient ID", pt["id"], "Sex", pt["sex"] or "-"],
            ["Age", f"{years:.0f}" if years is not None else "-", "", ""],
            ["Weight", f"{pt['weight_kg']:g} kg" if pt["weight_kg"] else "-",
             "Pregnant", "Yes" if pt["pregnant"] else "No"],
            ["Period", f"{rep['period_from'] or 'start'} to {rep['period_to'] or 'present'}",
             "Data taken", snap["taken"]]]
    t = Table([[Paragraph(f"<b>{_t(c)}</b>" if i % 2 == 0 else _t(c), cell) for i, c in enumerate(r)]
               for r in info], colWidths=[28 * mm, 55 * mm, 28 * mm, 69 * mm])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#999999")),
                           ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
                           ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    st.append(t)

    if pt.get("dose_cap_msv"):
        st.append(Paragraph(_t(f"Patient-specific dose cap: {pt['dose_cap_msv']:g} mSv, set by "
                               f"{pt['dose_cap_by']}. Reason: {pt['dose_cap_note']}"), body))

    st.append(Paragraph("Clinical indication", h))
    st.append(Paragraph(_t(rep["indication"] or "-"), body))

    st.append(Paragraph("Dose summary", h))
    lim = snap["limits"]
    summ = (f"Total estimated effective dose in period: {snap['total_std']:.1f} mSv (standard adult), "
            f"{snap['total_adj']:.1f} mSv (size-adjusted). Department maximums: "
            f"{lim['dept_max_exam_msv']:g} mSv per exam, {lim['dept_max_cumulative_msv']:g} mSv cumulative "
            f"over {int(lim['cumulative_window_days'])} days.")
    st.append(Paragraph(_t(summ), body))
    if snap["risk"]:
        r = snap["risk"]
        st.append(Paragraph(_t(
            f"Added lifetime solid-cancer risk, population model (BEIR VII): median {r['median'] * 100:.3f} %, "
            f"90% range {r['p5'] * 100:.3f} % to {r['p95'] * 100:.3f} %. This is not a prediction for this "
            "individual."), body))

    if snap["exams"]:
        head = ["Date", "Exam", "CTDIvol", "DLP", "DAP", "Air kerma", "Eff. dose std", "Eff. dose adj."]
        data = [[Paragraph(f"<b>{_t(c)}</b>", cell) for c in head]]
        f = lambda v: "-" if v in (None, "") else f"{v:g}"
        for e in snap["exams"]:
            data.append([Paragraph(_t(c), cell) for c in (
                e["when"], f"{e['modality']} / {e['region']}", f(e["ctdivol"]), f(e["dlp"]), f(e["dap"]),
                f(e["air_kerma"]), f(e["eff_std"]), f(e["eff_adj"]))])
        t = Table(data, repeatRows=1, colWidths=[27 * mm, 38 * mm, 18 * mm, 18 * mm, 15 * mm, 18 * mm, 24 * mm, 22 * mm])
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#999999")),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dde5f0")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        st.append(Spacer(1, 3))
        st.append(t)
        st.append(Paragraph("CTDIvol mGy, DLP mGy.cm, DAP Gy.cm2, air kerma mGy, effective dose mSv.", small))
    else:
        st.append(Paragraph("No exams in the selected period.", body))

    if snap["alerts"]:
        st.append(Paragraph("Alerts raised in the period", h))
        for a in snap["alerts"]:
            tag = {"high": "HIGH PRIORITY", "warning": "REVIEW", "info": "INFO"}.get(a["level"], a["level"])
            st.append(Paragraph(_t(f"{tag}: {a['message']}"), body))

    st.append(Paragraph("Comments", h))
    st.append(Paragraph(_t(rep["comments"] or "-"), body))
    st.append(Paragraph("Recommendation", h))
    st.append(Paragraph(_t(rep["recommendation"] or "-"), body))

    ad = addenda(conn, rid)
    if ad:
        st.append(Paragraph("Addenda", h))
        for a in ad:
            st.append(Paragraph(_t(f"{a['created']} - {a['user']}: {a['text']}"), body))

    st.append(Spacer(1, 12))
    st.append(Paragraph(_t(f"Prepared by: {rep['created_by']} on {rep['created']}"), body))
    if rep["status"] == "final":
        st.append(Paragraph(_t(f"Finalized by: {rep['finalized_by']} on {rep['finalized']}"), body))
    else:
        st.append(Paragraph("<b>DRAFT - not signed off.</b>", body))
    doc.build(st, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()

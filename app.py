"""
Patient Radiation Dose Tracker - ROUGH PROTOTYPE (Streamlit).
Run:  streamlit run app.py
Demo data only. Not a medical device; thresholds are placeholders.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for _d in ("core", "accounts", "patients", "dose_limits", "reporting", "settings", "dashboard", "patient_info", "intake"):
    sys.path.insert(0, str(ROOT / _d))   # feature folders, so modules keep their simple names

import datetime as dt
import pandas as pd
import streamlit as st
import dose_core as dc
import auth
import auth_view
import corrections_view
import dashboard_view
import dose_card
import intake_view
import limits_view
import ndrl
import patient_view
import physics
import reports
import reports_view
import settings_view

st.set_page_config(page_title="Patient Dose Tracker (prototype)", page_icon="☢️", layout="wide")


@st.cache_resource
def get_conn():
    conn = dc.connect()
    dc.init_db(conn)
    reports.init(conn)
    return conn


conn = get_conn()
physics.apply_overrides(dc.get_settings(conn))


# ------------------------------------------------------------------ helpers --
def show_alerts(alerts, empty_msg="No alerts."):
    if not alerts:
        st.success(empty_msg)
        return
    for lvl, msg in alerts:
        if lvl == "high":
            st.error(f"**HIGH PRIORITY** - {msg}")
        elif lvl == "warning":
            st.warning(f"**REVIEW** - {msg}")
        else:
            st.info(f"**INFO** - {msg}")


def df(sql, args=()):
    return pd.read_sql_query(sql, conn, params=args)


def patient_label(row):
    a = dc.age_years(row["dob"])
    return f"{row['patient_id']} - {f'{a:.0f} y' if a is not None else 'age ?'} {row['sex'] or ''}"


def new_exam_form(pid):
    with st.form(f"exam_form_{pid}_{st.session_state.get('_exam_n', 0)}"):
        c1, c2 = st.columns(2)
        d = c1.date_input("Date", dt.date.today())
        t = c2.time_input("Time", dt.datetime.now().time().replace(second=0, microsecond=0))
        c1, c2, c3 = st.columns(3)
        modality = c1.selectbox("Modality", dc.MODALITIES)
        region = c2.selectbox("Body region", dc.REGIONS)
        protocol = c3.text_input("Protocol")
        c1, c2, c3 = st.columns(3)
        machine = c1.text_input("Machine / room")
        operator = c2.text_input("Operator", user, disabled=True)
        indication = c3.text_input("Clinical indication")
        entry_reason = st.text_input("Why is this typed by hand? (required)",
                                     placeholder="e.g. no dose report from the machine, PACS down")
        exam_type = st.selectbox("Exam type (for the UK reference level)", ndrl.EXAM_TYPES, index=None,
                                placeholder="Not listed: no comparison")
        st.caption("Enter the values shown by the machine. Leave 0 if not applicable.")
        c1, c2, c3, c4 = st.columns(4)
        ctdi = c1.number_input("CTDIvol (mGy)", 0.0, step=0.1)
        dlp = c2.number_input("DLP (mGy·cm)", 0.0, step=1.0)
        dap = c3.number_input("DAP (Gy·cm²)", 0.0, step=0.01, format="%.3f")
        kerma = c4.number_input("Air kerma (mGy)", 0.0, step=1.0)
        c1, c2, c3, c4 = st.columns(4)
        fl = c1.number_input("Fluoro time (min)", 0.0, step=0.1)
        kvp = c2.number_input("kVp", 0.0, step=1.0)
        mas = c3.number_input("mAs", 0.0, step=0.5)
        diam = c4.number_input("Body diameter (cm), optional", 0.0, step=0.5,
                               help="Effective diameter from the scout image (square root of lateral x AP). "
                                    "If left at 0 it is estimated from the patient's age and weight.")
        submitted = st.form_submit_button("Save exam")
    if submitted:
        exam = dict(exam_datetime=dt.datetime.combine(d, t), modality=modality, body_region=region,
                    protocol=protocol, machine=machine, operator=user, indication=indication,
                    ctdivol_mgy=ctdi, dlp_mgycm=dlp, dap_gycm2=dap, air_kerma_mgy=kerma,
                    fluoro_time_min=fl, kvp=kvp, mas=mas, diameter_cm=diam, source="manual", exam_type=exam_type, entry_reason=entry_reason)
        if len(entry_reason.strip()) < 3:
            st.error("Say why this exam is typed by hand (a few words).")
            st.stop()
        try:
            eid, eff, alerts = dc.add_exam(conn, pid, exam, user=user)
        except ValueError as e:
            st.error(str(e))
            st.stop()
        st.session_state["_exam_saved"] = (pid, f"Saved exam #{eid}. Standard-adult effective dose: "
                                           f"{eff if eff is not None else 'n/a (no DLP/DAP given)'} mSv", alerts)
        st.session_state["_exam_n"] = st.session_state.get("_exam_n", 0) + 1
        st.rerun()


# ------------------------------------------------------------------ sidebar --
st.markdown("""
<style>
[data-testid="stSidebar"] { border-right: 1px solid rgba(128,128,128,.25); }
[data-testid="stSidebar"] [role="radiogroup"] { gap: .3rem; }
[data-testid="stSidebar"] [role="radiogroup"] > div { width: 100%; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] {
    padding: .6rem .9rem; border-radius: .6rem; width: 100%; cursor: pointer;
    border-left: 4px solid transparent; transition: background .15s;
}
[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover { background: rgba(128,128,128,.15); }
/* hide the little radio circle */
[data-testid="stSidebar"] label[data-testid="stRadioOption"] > div > div:first-child { display: none; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] {
    background: rgba(59,130,246,.16); border-left: 3px solid #3b82f6;
}
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] p { font-weight: 600; }
.brand { font-size: 1.4rem; font-weight: 700; line-height: 1.2; margin: .2rem 0 1rem 0; }
.brand small { display: block; font-size: .78rem; font-weight: 400; opacity: .65; margin-top: .2rem; }
.proto-note { font-size: .72rem; opacity: .7; padding: .6rem .7rem; margin-top: .8rem;
              border: 1px dashed rgba(128,128,128,.5); border-radius: .5rem; }
</style>
""", unsafe_allow_html=True)

# ----------------------------------------------------------------- sign-in --
me = auth_view.gate(conn)          # draws the sign-in screen and stops if not signed in
user, role = me["username"], me["role"]

ALL_PAGES = ["Patient lookup", "My radiation dose", "Data intake", "Alerts", "Corrections", "Reports",
             "Department dashboard", "Settings", "Account"]


def allowed(pg):
    if role not in auth.STAFF_ROLES:         # patients: their own dose and their own account only
        return pg in ("My radiation dose", "Account")
    return True      # Corrections: everyone may verify; cancelling is checked again by role in dose_core.void_exam


NAV = [pg for pg in ALL_PAGES if allowed(pg)]
if role in auth.STAFF_ROLES:        # small headings above the first page of each group
    heads = {"Patient lookup": "Patients", "Alerts": "Review", "Department dashboard": "Department"}
    st.markdown("<style>" + "".join(
        f'[data-testid="stSidebar"] [role="radiogroup"] > div:nth-child({NAV.index(pg) + 1})::before '
        f'{{content:"{h}"; display:block; font-size:.72rem; text-transform:uppercase; opacity:.55; margin:.6rem 0 .2rem;}}'
        for pg, h in heads.items() if pg in NAV) + "</style>", unsafe_allow_html=True)
st.sidebar.markdown('<div class="brand">☢️ Dose Tracker<small>Patient radiation dose management</small></div>',
                    unsafe_allow_html=True)
page = st.sidebar.radio("Menu", NAV, label_visibility="collapsed")
st.sidebar.divider()
st.sidebar.markdown(f"**{me['full_name']}**  \n{role}  ·  `{user}`")
if st.sidebar.button("Sign out", key="signout"):
    auth_view.logout(conn, user)
st.sidebar.markdown('<div class="proto-note">PROTOTYPE - demo data only. Reference levels are UK values; dose '
                    'conversion factors are placeholders; a medical physicist must set them before '
                    'real use.</div>', unsafe_allow_html=True)
if not allowed(page):                # server-side guard, not only a hidden menu entry
    st.error("You do not have access to this page.")
    st.stop()


# ------------------------------------------------------------------ pages ----
if page == "Patient lookup":
    st.header("Patient lookup")
    q = st.text_input("Search by patient ID or name", placeholder="e.g. P0007")
    if not q.strip():
        st.info("Type a patient ID (for example P0007) to load the record.")
        st.stop()
    matches = dc.search_patients(conn, q)
    if not matches:
        st.warning(f"No patient found for '{q}'.")
        st.stop()
    exact = [m for m in matches if m["patient_id"].lower() == q.strip().lower()]
    if exact:
        chosen = exact[0]
    elif len(matches) == 1:
        chosen = matches[0]
    else:
        st.caption(f"{len(matches)} patients match. Pick one, or type the full ID above.")
        pick = st.selectbox("Matching patients", [m["patient_id"] for m in matches],
                            format_func=lambda x: next(patient_label(m) for m in matches if m["patient_id"] == x))
        chosen = next(m for m in matches if m["patient_id"] == pick)
    pid = chosen["patient_id"]
    p = dc.get_patient(conn, pid)
    if st.session_state.get("_viewed_patient") != (user, pid):   # one audit entry per opening, not per click
        dc.audit(conn, user, "view_patient", pid)
        st.session_state["_viewed_patient"] = (user, pid)

    st.subheader(p["patient_id"])
    st.caption(f"Sex: {p['sex'] or '?'}   |   "
               f"Weight: {str(p['weight_kg']) + ' kg' if p['weight_kg'] else '?'}")

    s = dc.get_settings(conn)
    cwin = int(s["cumulative_window_days"])
    now = dt.datetime.now()
    cum = dc.cumulative_msv(conn, pid, now, cwin)
    age = dc.age_years(p["dob"])
    n_exams = conn.execute("SELECT COUNT(*) c FROM exams WHERE patient_id=? AND COALESCE(voided,0)=0", (pid,)).fetchone()["c"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Age", f"{age:.0f} y" if age is not None else "?")
    c2.metric("Exams on record", n_exams)
    c3.metric(f"Est. cumulative dose ({cwin} d)", f"{cum:.1f} mSv")
    c4.metric("Pregnant", "YES" if p["pregnant"] else "No")
    if p["pregnant"]:
        st.error("Patient is recorded as pregnant.")
    n_missing = dc.undosed_count(conn, pid)
    if n_missing:
        st.warning(f"{n_missing} exam(s) have no dose estimate (no DLP or DAP), so the real total is higher.")

    with st.expander("Edit patient details (pregnancy, weight, date of birth)"):
        with st.form(f"edit_{pid}"):
            e2, e3, e4 = st.columns(3)
            try:
                cur_dob = dt.date.fromisoformat(p["dob"])
            except (TypeError, ValueError):
                cur_dob = None
            ed = e2.date_input("Date of birth", cur_dob, min_value=dt.date(1900, 1, 1), max_value=dt.date.today())
            sexes = ["", "F", "M", "Other"]
            es = e3.selectbox("Sex", sexes, index=sexes.index(p["sex"]) if p["sex"] in sexes else 0)
            ew = e4.number_input("Weight (kg)", 0.0, 300.0, float(p["weight_kg"] or 0.0))
            ep = st.checkbox("Pregnant", bool(p["pregnant"]))
            if st.form_submit_button("Save changes"):
                dc.update_patient(conn, pid, "", ed.isoformat() if ed else "", es, ew or None, ep, user)
                st.rerun()

    st.subheader("Before the next exam: check")
    cc1, cc2, cc3 = st.columns([1, 1, 1])
    pm = cc1.selectbox("Planned modality", dc.MODALITIES, key="pm")
    pr = cc2.selectbox("Planned body region", dc.REGIONS, key="pr")
    if cc3.button("Run pre-exam check"):
        show_alerts(dc.evaluate(conn, pid, pm, pr, now, planned=True), "Nothing to flag.")

    saved = st.session_state.pop("_exam_saved", None)
    if saved and saved[0] == pid:
        st.success(saved[1])
        show_alerts(saved[2], "No alerts for this exam.")
    with st.expander("Record a new exam"):
        new_exam_form(pid)

    st.subheader("History")
    hist = df("""SELECT exam_datetime, modality, body_region, protocol, machine,
                 ctdivol_mgy, dlp_mgycm, dap_gycm2, air_kerma_mgy, eff_dose_msv AS standard_adult_msv,
                 COALESCE(eff_best_msv, eff_dose_msv) AS eff_dose_msv, source,
                 CASE WHEN needs_verify=1 AND verified_by IS NULL THEN 'needs verification' ELSE '' END AS check_status
                 FROM exams WHERE patient_id=? AND COALESCE(voided,0)=0 ORDER BY exam_datetime DESC""", (pid,))
    if hist.empty:
        st.info("No exams recorded.")
    else:
        st.dataframe(hist, width="stretch", hide_index=True)
        chart = hist.copy()
        chart["exam_datetime"] = pd.to_datetime(chart["exam_datetime"])
        chart = chart.sort_values("exam_datetime").set_index("exam_datetime")[["eff_dose_msv"]]
        st.caption("Estimated effective dose per exam (mSv), adjusted for age / body size. "
                   "Population-based estimate, not a personal risk figure.")
        st.bar_chart(chart)

    st.subheader("Alerts for this patient")
    al = df("SELECT created, level, message FROM alerts WHERE patient_id=? ORDER BY id DESC", (pid,))
    if al.empty:
        st.caption("None.")
    else:
        st.dataframe(al, width="stretch", hide_index=True)

    limits_view.patient_cap_panel(conn, p, user, role)
    patient_view.render(conn, p, pid)


elif page == "Data intake":
    intake_view.render(conn, user, show_alerts)


elif page == "Alerts":
    st.header("Alerts")
    lv = st.multiselect("Levels", ["high", "warning", "info"], default=["high", "warning"])
    if lv:
        ph = ",".join("?" * len(lv))
        al = df(f"""SELECT a.created, a.level, a.patient_id, e.exam_datetime, e.modality,
                    e.body_region, a.message FROM alerts a LEFT JOIN exams e ON e.id=a.exam_id
                    WHERE a.level IN ({ph}) ORDER BY a.id DESC LIMIT 500""", lv)
        st.dataframe(al, width="stretch", hide_index=True)
        st.caption(f"{len(al)} alert(s). In a real deployment these would notify the radiologist/physicist "
                   "by email or messaging.")


elif page == "Corrections":
    corrections_view.render(conn, user, role)


elif page == "My radiation dose":
    if role in auth.STAFF_ROLES:
        dose_card.render(conn, user)
    else:
        dose_card.render(conn, user, own_pid=me["patient_id"] or "")


elif page == "Department dashboard":
    dashboard_view.render(conn)


elif page == "Settings":
    settings_view.render(conn, user, role)

elif page == "Reports":
    reports_view.render(conn, user, role)

elif page == "Account":
    auth_view.account_page(conn, me)

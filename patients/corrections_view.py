"""Corrections page: a second person verifies typed or photo-read entries; a wrong exam can be cancelled."""
import pandas as pd
import streamlit as st

import auth
import dose_core as dc


def _label(r):
    return (f"#{r['id']}  {r['patient_id']}  {r['exam_datetime']}  {r['modality']} / {r['body_region']}")


def _verify(conn, user):
    st.caption("Entries typed by hand or read from a photo need a second person to check them against the machine. "
               "You cannot verify an entry you made yourself.")
    rows = conn.execute(
        "SELECT id, patient_id, exam_datetime, modality, body_region, ctdivol_mgy, dlp_mgycm, dap_gycm2, "
        "air_kerma_mgy, source, operator, entry_reason, late_entry FROM exams "
        "WHERE needs_verify=1 AND verified_by IS NULL AND COALESCE(voided,0)=0 ORDER BY id DESC LIMIT 200").fetchall()
    if not rows:
        st.success("Nothing waiting for verification.")
        return
    st.dataframe(pd.DataFrame([{
        "Exam": r["id"], "Patient": r["patient_id"], "Date": r["exam_datetime"],
        "Exam type": f"{r['modality']} / {r['body_region']}", "CTDIvol": r["ctdivol_mgy"], "DLP": r["dlp_mgycm"],
        "DAP": r["dap_gycm2"], "Air kerma": r["air_kerma_mgy"], "Entered by": r["operator"], "Source": r["source"],
        "Reason": r["entry_reason"] or "", "Late entry": "yes" if r["late_entry"] else ""} for r in rows]),
        width="stretch", hide_index=True)
    by_id = {r["id"]: r for r in rows}
    pick = st.selectbox("Entry to verify", list(by_id), format_func=lambda i: _label(by_id[i]), key="ver_pick")
    own = (by_id[pick]["operator"] or "").lower() == user.lower()
    if own:
        st.info("You entered this one. Another person must verify it.")
    if st.button("The values match the machine: verify", disabled=own, key="ver_btn"):
        try:
            dc.verify_exam(conn, pick, user)
            st.success("Verified.")
            st.rerun()
        except (ValueError, PermissionError) as e:
            st.error(str(e))


def _void(conn, user, role):
    st.caption("Use this when an exam was recorded for the wrong patient or with wrong values. The exam is marked "
               "cancelled with your reason and leaves every total, chart and report. Nothing is deleted from the audit log.")
    if not auth.can(role, "void_exam"):
        st.info("Only a radiologist, medical physicist or administrator can cancel an exam.")
        return
    pid = st.text_input("Patient ID", key="void_pid").strip()
    if not pid:
        return
    rows = conn.execute("SELECT id, patient_id, exam_datetime, modality, body_region, source FROM exams "
                        "WHERE patient_id=? AND COALESCE(voided,0)=0 ORDER BY exam_datetime DESC", (pid,)).fetchall()
    if not rows:
        st.warning("No active exams for this patient ID.")
        return
    by_id = {r["id"]: r for r in rows}
    pick = st.selectbox("Exam to cancel", list(by_id), format_func=lambda i: _label(by_id[i]), key="void_pick")
    reason = st.text_input("Reason (required)", key="void_reason")
    sure = st.checkbox("I understand this exam will no longer count for this patient", key="void_sure")
    if st.button("Cancel this exam", disabled=not sure, key="void_btn"):
        try:
            dc.void_exam(conn, pick, user, role, reason)
            st.success(f"Exam #{pick} cancelled.")
            st.rerun()
        except (ValueError, PermissionError) as e:
            st.error(str(e))


def _unidentified(conn, user, role):
    st.caption("For a patient whose ID is not known yet. Create a temporary ID, record the exams under it, and merge it "
               "into the real patient once the ID is known.")
    c1, c2 = st.columns([1, 3])
    sex = c1.selectbox("Sex", ["", "F", "M", "Other"], key="unk_sex")
    if c2.button("Create a temporary ID", key="unk_new"):
        st.success(f"Temporary ID created: {dc.add_unidentified_patient(conn, user, sex)}. Use it in Patient lookup.")
    rows = conn.execute("SELECT p.patient_id, p.created, (SELECT COUNT(*) FROM exams e WHERE e.patient_id=p.patient_id "
                        "AND COALESCE(e.voided,0)=0) AS n FROM patients p WHERE p.unidentified=1 AND p.merged_into IS NULL "
                        "ORDER BY p.patient_id DESC").fetchall()
    if not rows:
        st.info("No unidentified records waiting.")
        return
    st.dataframe(pd.DataFrame([{"Temporary ID": r["patient_id"], "Created": r["created"], "Exams": r["n"]} for r in rows]),
                 width="stretch", hide_index=True)
    if not auth.can(role, "merge_patient"):
        st.info("Only a radiologist, medical physicist or administrator can merge records.")
        return
    src = st.selectbox("Temporary record", [r["patient_id"] for r in rows], key="mrg_from")
    dst = st.text_input("Real patient ID to merge into", key="mrg_to").strip()
    why = st.text_input("Reason (required)", key="mrg_why", placeholder="e.g. identified from hospital registration")
    target = dc.get_patient(conn, dst) if dst else None
    if dst and not target:
        st.warning("No patient has that ID.")
    sure = st.checkbox("I checked the identity. All exams of the temporary record move to this patient.", key="mrg_sure")
    if st.button("Merge", disabled=not (target and sure), key="mrg_btn"):
        try:
            dc.merge_patient(conn, src, dst, user, role, why)
            st.success(f"{src} merged into {dst}.")
            st.rerun()
        except (ValueError, PermissionError) as e:
            st.error(str(e))


def render(conn, user, role):
    st.header("Corrections")
    t1, t2, t3 = st.tabs(["Verify entries", "Cancel a wrong exam", "Unidentified patients"])
    with t1:
        _verify(conn, user)
    with t2:
        _void(conn, user, role)
    with t3:
        _unidentified(conn, user, role)

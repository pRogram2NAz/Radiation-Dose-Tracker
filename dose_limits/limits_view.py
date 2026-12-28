"""Dose maximums: department-wide (Settings tab) and per-patient caps (patient page)."""
import streamlit as st
import dose_core as dc
import auth
import settings_view as sv

NOTE = ("These are institutional action levels set by the department, not legal limits. "
        "Patients have no legal dose limit; a justified exam is never refused only because of a number. "
        "Going above a maximum raises a HIGH PRIORITY alert and needs radiologist approval.")


def dept_tab(conn, user, role):
    s = dc.get_settings(conn)
    editable = auth.can(role, "set_dose_limits")
    st.markdown("**Department dose maximums** (estimated effective dose)")
    st.caption(NOTE)
    c1, c2 = st.columns(2)
    mx_exam = c1.number_input("Maximum for one exam (mSv)", 0.1, 1000.0, float(s["dept_max_exam_msv"]), 1.0,
                              key="lim_exam", disabled=not editable, help=dc.SETTING_HELP["dept_max_exam_msv"])
    mx_cum = c2.number_input(f"Maximum cumulative over {int(s['cumulative_window_days'])} days (mSv)",
                             0.1, 5000.0, float(s["dept_max_cumulative_msv"]), 5.0, key="lim_cum",
                             disabled=not editable, help=dc.SETTING_HELP["dept_max_cumulative_msv"])
    st.caption(f"Review trigger (warning before the maximum): {s['cumulative_review_msv']:g} mSv. "
               "It can be changed on the Alert rules tab.")
    if not editable:
        st.info("Only a radiologist, medical physicist or administrator can change the maximums.")
        return
    reason = st.text_input("Reason for change (required, written to the audit log)", key="lim_reason")
    if st.button("Save department maximums", type="primary", key="lim_save"):
        if mx_cum <= s["cumulative_review_msv"]:
            st.error(f"The cumulative maximum must be above the review trigger "
                     f"({s['cumulative_review_msv']:g} mSv).")
        elif mx_exam > mx_cum:
            st.error("The per-exam maximum cannot be larger than the cumulative maximum.")
        elif not reason.strip():
            st.error("Please give a reason for the change.")
        else:
            n = sv.save_settings(conn, user, {"dept_max_exam_msv": mx_exam, "dept_max_cumulative_msv": mx_cum}, role)
            if n:
                dc.audit(conn, user, "dose_limits_reason", reason.strip()[:300])
            sv.flash("success" if n else "info", "Department maximums saved." if n else "No changes to save.")
            st.rerun()


def patient_cap_panel(conn, p, user, role):
    pid = p["patient_id"]
    with st.expander("Patient-specific dose cap (radiologist)", expanded=bool(p["dose_cap_msv"])):
        if p["dose_cap_msv"]:
            st.warning(f"Cap: **{p['dose_cap_msv']:g} mSv** cumulative. Set by {p['dose_cap_by']} on "
                       f"{p['dose_cap_date']}. Reason: {p['dose_cap_note']}")
        else:
            st.caption("No patient-specific cap. The department maximums apply.")
        if not auth.can(role, "set_patient_cap"):
            st.caption("Only a radiologist, medical physicist or administrator can set or remove a cap.")
            return
        st.caption(NOTE)
        c1, c2 = st.columns([1, 2])
        cap = c1.number_input("Cap (mSv)", 0.1, 5000.0, float(p["dose_cap_msv"] or 20.0), 1.0, key=f"cap_v_{pid}")
        note = c2.text_input("Reason (required)", value=p["dose_cap_note"] or "", key=f"cap_n_{pid}")
        b1, b2, _ = st.columns([1, 1, 2])
        if b1.button("Save cap", key=f"cap_s_{pid}", type="primary"):
            try:
                dc.set_patient_cap(conn, pid, cap, note, user, role)
                st.rerun()
            except ValueError as e:
                st.error(str(e))
        if p["dose_cap_msv"] and b2.button("Remove cap", key=f"cap_r_{pid}"):
            dc.clear_patient_cap(conn, pid, user, role)
            st.rerun()

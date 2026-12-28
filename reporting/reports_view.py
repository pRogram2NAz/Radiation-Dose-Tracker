"""Reports page: search saved reports, create new ones, finalize, addendum, PDF."""
import datetime as dt
import json
import streamlit as st
import dose_core as dc
import auth
import reports as rp


def _show(conn, rid, user, role):
    rep = rp.get_report(conn, rid)
    if not rep:
        st.error("Report not found.")
        return
    snap = json.loads(rep["snapshot"])
    pt = snap["patient"]
    if st.session_state.get("_rep_viewed") != rid:
        dc.audit(conn, user, "report_viewed", rp.number(rid))
        st.session_state["_rep_viewed"] = rid
    st.divider()
    badge = "FINAL" if rep["status"] == "final" else "DRAFT"
    st.subheader(f"{rp.number(rid)}  ·  {rep['title']}  [{badge}]")
    st.caption(f"{rep['report_type']}  |  Patient {pt['id']}  |  "
               f"Prepared by {rep['created_by']} on {rep['created']}"
               + (f"  |  Finalized by {rep['finalized_by']} on {rep['finalized']}" if rep["status"] == "final" else ""))
    m1, m2, m3 = st.columns(3)
    m1.metric("Total dose, standard", f"{snap['total_std']:.1f} mSv")
    m2.metric("Total dose, size-adjusted", f"{snap['total_adj']:.1f} mSv")
    if snap["risk"]:
        m3.metric("Lifetime risk (median)", f"{snap['risk']['median'] * 100:.3f} %")
    if snap["exams"]:
        st.dataframe([{"Date": e["when"], "Exam": f"{e['modality']} / {e['region']}", "CTDIvol": e["ctdivol"],
                       "DLP": e["dlp"], "DAP": e["dap"], "Air kerma": e["air_kerma"],
                       "Eff. dose std (mSv)": e["eff_std"], "Eff. dose adj (mSv)": e["eff_adj"]}
                      for e in snap["exams"]], width="stretch", hide_index=True)
    for a in snap["alerts"]:
        tag, fn = {"high": ("HIGH PRIORITY", st.error), "warning": ("REVIEW", st.warning)}.get(
            a["level"], ("INFO", st.info))
        fn(f"**{tag}** - {a['message']}")
    st.markdown(f"**Indication:** {rep['indication'] or '-'}")
    st.markdown(f"**Comments:** {rep['comments'] or '-'}")
    st.markdown(f"**Recommendation:** {rep['recommendation'] or '-'}")
    for a in rp.addenda(conn, rid):
        st.info(f"**Addendum** {a['created']} - {a['user']}: {a['text']}")

    try:
        pdf = rp.make_pdf(conn, rid)
        st.download_button("Download PDF", pdf, file_name=f"{rp.number(rid)}.pdf", mime="application/pdf",
                           key=f"pdf_{rid}", on_click=dc.audit, args=(conn, user, "report_pdf", rp.number(rid)))
    except ImportError:
        st.warning("PDF export needs reportlab: pip install reportlab")

    if rep["status"] == "draft":
        if rp.can_edit_draft(rep, user, role):
            with st.expander("Edit draft", expanded=False):
                t = st.text_input("Title", rep["title"], key=f"e_t_{rid}")
                i = st.text_input("Clinical indication", rep["indication"] or "", key=f"e_i_{rid}")
                c = st.text_area("Comments", rep["comments"] or "", key=f"e_c_{rid}")
                r = st.text_area("Recommendation", rep["recommendation"] or "", key=f"e_r_{rid}")
                fresh = st.checkbox("Refresh dose data from the current records", key=f"e_f_{rid}")
                if st.button("Save draft", key=f"e_s_{rid}"):
                    try:
                        rp.update_draft(conn, user, role, rid, t, i, c, r, refresh=fresh)
                        st.rerun()
                    except (ValueError, PermissionError) as e:
                        st.error(str(e))
        if auth.can(role, "finalize_report"):
            if st.button("Finalize and lock", type="primary", key=f"fin_{rid}"):
                try:
                    rp.finalize(conn, user, role, rid)
                    st.rerun()
                except (ValueError, PermissionError) as e:
                    st.error(str(e))
        else:
            st.caption("A radiologist or medical physicist must review and finalize this report.")
    elif auth.can(role, "finalize_report"):
        with st.expander("Add addendum"):
            txt = st.text_area("Addendum (the original report stays unchanged)", key=f"ad_t_{rid}")
            if st.button("Add addendum", key=f"ad_b_{rid}"):
                try:
                    rp.add_addendum(conn, user, role, rid, txt)
                    st.rerun()
                except (ValueError, PermissionError) as e:
                    st.error(str(e))


def render(conn, user, role):
    st.header("Reports")
    st.caption("Search saved dose reports or create a new one. A finalized report is locked; "
               "corrections are added as addenda.")
    t1, t2 = st.tabs(["Search reports", "New report"])
    with t1:
        c1, c2 = st.columns([3, 1])
        text = c1.text_input("Search (patient ID, name, report number, title or text)", key="rs_text",
                             placeholder="e.g. P0007 or R000001")
        status = c2.selectbox("Status", ["", "draft", "final"], key="rs_status",
                              format_func=lambda x: x.capitalize() if x else "Any")
        d1, d2 = st.columns(2)
        use_dates = d1.checkbox("Filter by date created", key="rs_usedate")
        df_, dt_ = "", ""
        if use_dates:
            a = d1.date_input("From", dt.date.today() - dt.timedelta(days=365), key="rs_from")
            b = d2.date_input("To", dt.date.today(), key="rs_to")
            df_, dt_ = a.isoformat(), b.isoformat()
        if df_ and dt_ and df_ > dt_:
            st.error("The From date is after the To date.")
            st.stop()
        rows = rp.search(conn, text, status, df_, dt_)
        if not rows:
            st.info("No reports match.")
        else:
            st.caption(f"{len(rows)} report(s). Click a row to open it.")
            table = [{"Report": rp.number(r["id"]), "Patient": r["patient_id"],
                      "Title": r["title"], "Type": r["report_type"], "Status": r["status"],
                      "Created": r["created"], "Author": r["created_by"]} for r in rows]
            ev = st.dataframe(table, width="stretch", hide_index=True, on_select="rerun",
                              selection_mode="single-row", key="rs_table")
            sel = ev.selection.rows if ev and ev.selection else []
            if sel:
                _show(conn, rows[sel[0]]["id"], user, role)
    with t2:
        pts = conn.execute("SELECT patient_id FROM patients WHERE merged_into IS NULL ORDER BY patient_id").fetchall()
        if not pts:
            st.info("No patients yet.")
            return
        with st.form("rep_new"):
            pid = st.selectbox("Patient", [p["patient_id"] for p in pts])
            c1, c2 = st.columns(2)
            rtype = c1.selectbox("Report type", rp.REPORT_TYPES)
            title = c2.text_input("Title")
            all_time = st.checkbox("Cover all exams on record", True)
            d1, d2 = st.columns(2)
            a = d1.date_input("Period from", dt.date.today() - dt.timedelta(days=365))
            b = d2.date_input("Period to", dt.date.today())
            ind = st.text_input("Clinical indication")
            com = st.text_area("Comments")
            rec = st.text_area("Recommendation")
            can_fin = auth.can(role, "finalize_report")
            b1, b2 = st.columns(2)
            save = b1.form_submit_button("Save as draft")
            fin = b2.form_submit_button("Save and finalize", type="primary", disabled=not can_fin)
        if not can_fin:
            st.caption("Technologists can save drafts. A radiologist or medical physicist finalizes them.")
        if save or fin:
            try:
                rid = rp.create_report(conn, user, pid, title, rtype,
                                       "" if all_time else a.isoformat(), "" if all_time else b.isoformat(),
                                       ind, com, rec)
                if fin:
                    rp.finalize(conn, user, role, rid)
                st.success(f"Report {rp.number(rid)} saved as {'final' if fin else 'draft'}. "
                           "Find it under Search reports.")
            except (ValueError, PermissionError) as e:
                st.error(str(e))

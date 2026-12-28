"""Department dashboard: audit against reference levels, machines, trends, attention list, quality."""
import datetime as dt
import io
import pandas as pd
import streamlit as st

import dose_core as dc
import dashboard_stats as ds


def _style_status(df, col="Status"):
    def colour(v):
        v = str(v)
        if v.startswith(("ABOVE", "HIGH", "OVER")):
            return "background-color: rgba(239,68,68,.30)"
        if v.startswith("Near"):
            return "background-color: rgba(245,158,11,.28)"
        if v.startswith(("Within", "In line")):
            return "background-color: rgba(34,197,94,.18)"
        return ""
    return df.style.map(colour, subset=[col]).format(precision=2, na_rep="-")


def _table(df, status=True):
    if df.empty:
        st.caption("Nothing to show for the current filters.")
        return
    st.dataframe(_style_status(df) if status and "Status" in df else df, width="stretch", hide_index=True)


# ------------------------------------------------------------------- export --
def summary_pdf(conn, desc, ex, drl, mach, trend, q, attn):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    def t(x):
        return escape(str(x).encode("latin-1", "replace").decode("latin-1"))

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=9, leading=12)
    h = ParagraphStyle("h", parent=ss["Heading2"], fontSize=12, spaceBefore=8, spaceAfter=3)
    cell = ParagraphStyle("c", parent=body, fontSize=7.5, leading=9)

    def grid(df, cols, widths):
        data = [[Paragraph(f"<b>{t(c)}</b>", cell) for c in cols]]
        for _, r in df.iterrows():
            data.append([Paragraph(t("-" if pd.isna(r[c]) else r[c]), cell) for c in cols])
        tb = Table(data, repeatRows=1, colWidths=[w * mm for w in widths])
        tb.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#999999")),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dde5f0")),
                                ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return tb

    def foot(c, d):
        c.saveState()
        c.setFont("Helvetica", 7.5)
        c.drawString(15 * mm, 9 * mm, "Department dose summary - PROTOTYPE, demo data. Estimates only, not a medical device.")
        c.drawRightString(195 * mm, 9 * mm, f"Page {d.page}")
        c.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=14 * mm, bottomMargin=16 * mm, title="Department dose summary")
    st_ = [Paragraph("Department dose summary", ss["Title"]),
           Paragraph(t(f"Generated {dc.now_str()}. Filters: {desc}"), body)]
    st_.append(Paragraph("Overview", h))
    if ex.empty:
        st_.append(Paragraph("No exams for these filters.", body))
    else:
        st_.append(Paragraph(t(f"{len(ex)} exams, {ex['patient_id'].nunique()} patients, total estimated "
                               f"effective dose {ex['eff_dose_msv'].sum():.0f} mSv."), body))
        if q.get("n"):
            st_.append(Paragraph(t(f"Possible repeats: {q['repeats']} ({q['repeat_rate'] * 100:.1f} %). "
                                   f"Data-check flags: {q['datachecks']}. Exams with a HIGH PRIORITY alert: "
                                   f"{q['high']} ({q['high_rate'] * 100:.1f} %)."), body))
    st_.append(Paragraph("Reference level audit (median versus reference level, ICRP 135)", h))
    d = drl[drl["Exams"] > 0]
    if d.empty:
        st_.append(Paragraph("No data.", body))
    else:
        st_.append(grid(d, ["Modality", "Exam type", "Metric", "Reference level", "Exams", "Median", "P75", "Status"],
                        [20, 46, 22, 18, 12, 16, 16, 30]))
    if not mach.empty:
        st_.append(Paragraph("Machine comparison", h))
        st_.append(grid(mach, ["Modality", "Region", "Machine", "Exams", "Median", "Other machines", "Ratio", "Status"],
                        [24, 26, 20, 14, 18, 22, 14, 42]))
    if not trend.empty:
        st_.append(Paragraph("Monthly trend", h))
        tr = trend.reset_index()
        st_.append(grid(tr, ["month", "exams", "median_eff_msv", "total_msv", "high_alerts", "review_alerts"],
                        [24, 20, 32, 28, 28, 28]))
    if not attn.empty:
        st_.append(Paragraph("Patients near or over a dose maximum", h))
        st_.append(grid(attn, list(attn.columns), [24, 30, 28, 36, 22, 16, 18][:len(attn.columns)]))
    st_.append(Spacer(1, 8))
    st_.append(Paragraph("The median is compared with the reference level and needs at least "
                         f"{ds.MIN_EXAMS_DRL} exams. A machine is flagged above {ds.MACHINE_FLAG_RATIO}x the "
                         "median of the other machines (assumed threshold). Reference levels are UK NDRLs (GOV.UK, "
                         "11 December 2025), used for comparison. They are not Nepali levels or dose limits.", body))
    doc.build(st_, onFirstPage=foot, onLaterPages=foot)
    return buf.getvalue()


# --------------------------------------------------------------------- page --
def render(conn):
    st.header("Department dashboard")
    allx = ds.load_exams(conn)
    if allx.empty:
        st.info("No exams recorded yet.")
        return
    s = dc.get_settings(conn)

    # ---- filters
    with st.container(border=True):
        c1, c2 = st.columns([2, 1])
        custom = c2.checkbox("Custom dates", key="db_custom")
        d_from = d_to = None
        days = c1.slider("Look-back (days)", 30, 730, 365, key="db_days", disabled=custom)
        if custom:
            a, b = c1.columns(2)
            d_from = a.date_input("From", dt.date.today() - dt.timedelta(days=365), key="db_from")
            d_to = b.date_input("To", dt.date.today(), key="db_to")
        f1, f2, f3 = st.columns(3)
        mods = f1.multiselect("Modality", sorted(allx["modality"].unique()), key="db_mod")
        regs = f2.multiselect("Body region", sorted(allx["body_region"].dropna().unique()), key="db_reg")
        machs = f3.multiselect("Machine", sorted(allx["machine"].unique()), key="db_mach")
        std_only = st.checkbox(
            "Standard-sized adults only (age 16+, 50 to 90 kg)", key="db_std",
            help="Reference-level audits use standard-sized adults. Needs a weight on the patient record.")
    ex = ds.apply_filters(allx, days, mods, regs, machs, d_from, d_to)
    if std_only:
        ex = ds.standard_size(ex)
    al = ds.alerts_for(conn, ex["id"] if not ex.empty else [])
    period = f"{d_from} to {d_to}" if custom else f"last {days} days"
    desc = (f"{period}; modality: {', '.join(mods) or 'all'}; region: {', '.join(regs) or 'all'}; "
            f"machine: {', '.join(machs) or 'all'}")

    if ex.empty:
        st.warning("No exams match these filters.")
        return

    drl = ds.drl_table(conn, ex)
    mach = ds.machine_table(ex)
    trend = ds.monthly_trend(ex, al)
    q = ds.quality_summary(ex)
    attn = ds.attention_patients(conn)

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Exams", len(ex))
    m2.metric("Patients", ex["patient_id"].nunique())
    m3.metric("Total est. dose", f"{ex['eff_dose_msv'].sum():.0f} mSv")
    n_above = int((drl["Status"] == "ABOVE reference level").sum())
    m4.metric("Above reference level", n_above, help="Protocols whose median dose is above the reference level")
    m5.metric("Near / over maximum", len(attn), help="Patients at 80 % or more of the department maximum or their own cap")

    # ---- export
    e1, e2, _ = st.columns([1, 1, 3])
    csv_cols = ["patient_id", "exam_datetime", "modality", "body_region", "machine", "protocol", "ctdivol_mgy",
                "dlp_mgycm", "dap_gycm2", "air_kerma_mgy", "eff_dose_msv"]
    e1.download_button("Download exams (CSV)", dc.csv_safe(ex[csv_cols]).to_csv(index=False).encode("utf-8"),
                       "department_exams.csv", "text/csv", key="db_csv",
                       on_click=dc.audit, args=(conn, st.session_state["auth"]["username"], "dashboard_export", "csv"))
    try:
        pdf = summary_pdf(conn, desc, ex, drl, mach, trend, q, attn)
        e2.download_button("Download summary (PDF)", pdf, "department_summary.pdf", "application/pdf", key="db_pdf",
                           on_click=dc.audit, args=(conn, st.session_state["auth"]["username"], "dashboard_export", "pdf"))
    except ImportError:
        e2.caption("PDF needs reportlab.")

    t_over, t_drl, t_nep, t_mach, t_trend, t_att, t_q = st.tabs(
        ["Overview", "Reference levels", "Build Nepal levels", "Machines", "Trends", "Needs attention",
         "Quality and special groups"])

    with t_over:
        cm = ds.collective_by_modality(ex)
        c1, c2 = st.columns(2)
        with c1:
            st.subheader("Exams by modality")
            st.bar_chart(cm.set_index("modality")["exams"])
        with c2:
            st.subheader("Share of total dose by modality")
            st.bar_chart(cm.set_index("modality")["share of dose %"])
        st.caption("A small number of high-dose exams (CT, interventional) usually make up most of the "
                   "collective dose, so optimisation effort is best spent there.")
        _table(cm, status=False)

    with t_drl:
        st.markdown("Each row compares the department's **median** dose with the reference level, as ICRP "
                    "Publication 135 recommends. If the median is above the level, review the protocol with the physicist. "
                    f"Rows with fewer than {ds.MIN_EXAMS_DRL} exams are shown but not judged.")
        _table(drl[drl["Exams"] > 0])
        st.caption(f"{int(ex['ref_key'].isna().sum())} of {len(ex)} exams are not compared: no exam type "
                   "recorded, or no UK level for that age or weight.")
        d = drl.dropna(subset=["Median / reference"])
        d = d[d["Exams"] >= ds.MIN_EXAMS_DRL]
        if not d.empty:
            lab = d["Exam type"] + " / " + d["Metric"].str.split(" ").str[0]
            st.subheader("Median as a multiple of the reference level (above 1.0 = over)")
            st.bar_chart(pd.Series(d["Median / reference"].values, index=lab.values))
        st.caption("UK national reference levels (GOV.UK, 11 December 2025), used for comparison. Not Nepali levels.")
        st.subheader("Nepal context: published TUTH adult CT values")
        _table(ds.tuth_table(ex), status=False)
        st.caption("Shah P., Radiography Open 2020;6(1), doi:10.7577/radopen.3565. Means from one scanner, "
                   "150 adults, 2018. A comparison point only, not a reference level. The demo exams here are fake.")

    with t_nep:
        st.markdown("Nepal has no national reference level yet. This table proposes one from the data collected "
                    "here: the **75th percentile of the machines' median doses** for each exam type (standard "
                    f"method). It needs at least {ds.MIN_MACHINES_NATIONAL} machines with {ds.MIN_EXAMS_DRL}+ exams "
                    "each. With fewer it is only a **provisional single-site value**. Tick *Standard-sized adults "
                    "only* above for a valid result.")
        nep = ds.nepal_drl_builder(conn, ex)
        if nep.empty:
            st.info("No exams with a recorded exam type and dose values in view.")
        else:
            _table(nep, status=False)
            st.download_button("Download proposed levels (CSV)", dc.csv_safe(nep).to_csv(index=False).encode("utf-8"),
                               "proposed_nepal_levels.csv", "text/csv", key="db_nep_csv",
                               on_click=dc.audit, args=(conn, st.session_state["auth"]["username"],
                                                        "dashboard_export", "nepal_levels"))
        st.caption("A proposal for the medical physicist to review, not an adopted level. Survey data from many "
                   "hospitals is needed before this can be called a national level.")

    with t_mach:
        st.markdown("Median dose per machine for the same protocol. A machine is flagged when its median is more "
                    f"than **{ds.MACHINE_FLAG_RATIO}x** the median of the other machines (assumed threshold). A flagged "
                    "machine may need a calibration check or a protocol review.")
        _table(mach)
        if mach.empty:
            st.caption("Needs the same protocol on at least two machines.")

    with t_trend:
        if len(trend) < 2:
            st.caption("Needs at least two months of data in the selected period.")
        c1, c2 = st.columns(2)
        with c1:
            st.subheader("Exams per month")
            st.bar_chart(trend["exams"])
        with c2:
            st.subheader("Median estimated dose per exam (mSv)")
            st.line_chart(trend["median_eff_msv"])
        st.subheader("Alerts per month")
        st.bar_chart(trend[["high_alerts", "review_alerts"]])
        st.dataframe(trend.reset_index(), width="stretch", hide_index=True)

    with t_att:
        st.markdown(f"Patients at **{int(ds.NEAR_FRACTION * 100)} % or more** of the department maximum "
                    f"({s['dept_max_cumulative_msv']:g} mSv over {int(s['cumulative_window_days'])} days) or of "
                    "their own cap, whichever is lower. This list always uses today's records and ignores the filters above.")
        _table(attn)
        if attn.empty:
            st.success("No patient is near or over a dose maximum.")
        st.subheader("Draft reports waiting for review")
        dr = ds.pending_drafts(conn)
        if dr.empty:
            st.caption("No draft reports.")
        else:
            st.dataframe(dr, width="stretch", hide_index=True)

    with t_q:
        c1, c2, c3 = st.columns(3)
        c1.metric("Possible repeat exams", q["repeats"], f"{q['repeat_rate'] * 100:.1f} % of exams", delta_color="off")
        c2.metric("Data-check flags (typing / unit errors)", q["datachecks"], f"{q['datacheck_rate'] * 100:.1f} %",
                  delta_color="off")
        c3.metric("Exams with a HIGH PRIORITY alert", q["high"], f"{q['high_rate'] * 100:.1f} %", delta_color="off")
        rp = ds.repeat_by_protocol(ex)
        st.subheader("Repeat exams by protocol")
        _table(rp, status=False)
        sg = ds.special_groups(ex, s["child_age_years"])
        st.subheader("Children and pregnancy")
        k1, k2, k3, k4 = st.columns(4)
        k1.metric(f"Exams, patients under {int(s['child_age_years'])}", sg["child_exams"])
        k2.metric("Of which CT", sg["child_ct"])
        k3.metric("Children's total est. dose", f"{sg['child_msv']:.1f} mSv")
        k4.metric("Abdomen/pelvis exams, pregnant patients", sg["preg_exams"])
        st.caption("Children are more sensitive to radiation, so paediatric CT numbers deserve regular review.")

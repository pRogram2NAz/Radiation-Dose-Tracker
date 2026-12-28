"""Streamlit view: patient-specific dose and lifetime risk (research prototype)."""
import datetime as dt
import pandas as pd
import streamlit as st
import dose_core as dc
import physics as ph


def render(conn, p, pid):
    st.subheader("Patient-specific dose and lifetime risk")
    st.caption("Research prototype. Adjusts the dose the machine displays for this patient's body size, "
               "and estimates age- and sex-specific cancer risk with an uncertainty range.")
    exam_rows = conn.execute("SELECT * FROM exams WHERE patient_id=? AND COALESCE(voided,0)=0 ORDER BY exam_datetime", (pid,)).fetchall()
    ptable, exposures = [], []
    for e in exam_rows:
        when_e = dt.datetime.strptime(e["exam_datetime"], dc.TS_FMT)
        age_e = dc.age_years(p["dob"], when_e)
        r = ph.exam_physics(e["modality"], e["body_region"], e["ctdivol_mgy"], e["eff_dose_msv"],
                            e["diameter_cm"], age_e, p["weight_kg"])
        if e["eff_dose_msv"]:
            exposures.append({"e_msv": r["e_adj"], "age": age_e, "sex": p["sex"]})
        ptable.append({
            "Date": e["exam_datetime"], "Exam": f"{e['modality']} / {e['body_region']}",
            "CTDIvol (mGy)": e["ctdivol_mgy"],
            "Body diameter (cm)": round(r["diameter"], 1) if r["diameter"] else None,
            "Diameter source": r["diam_source"],
            "SSDE (mGy)": round(r["ssde"], 1) if r["ssde"] else None,
            "Size factor": round(r["size_factor"], 2),
            "Effective dose, standard adult (mSv)": e["eff_dose_msv"],
            "Effective dose, size-adjusted (mSv)": round(r["e_adj"], 2) if r["e_adj"] else None,
            "Note": r["note"]})

    if not ptable:
        st.caption("No exams to analyse.")
    else:
        std_total = sum((e["eff_dose_msv"] or 0) for e in exam_rows)
        adj_total = sum(x["e_msv"] for x in exposures)
        risk = ph.lifetime_risk(exposures)
        m1, m2, m3 = st.columns(3)
        m1.metric("Total dose, standard adult", f"{std_total:.1f} mSv")
        m2.metric("Total dose, size-adjusted", f"{adj_total:.1f} mSv",
                  delta=f"{adj_total - std_total:+.1f} mSv vs standard", delta_color="off")
        if risk:
            m3.metric("Added lifetime solid-cancer risk (median)", f"{risk['median'] * 100:.3f} %")
            st.caption(f"90% uncertainty range: {risk['p5'] * 100:.3f} % to {risk['p95'] * 100:.3f} %  "
                       f"(about 1 in {1 / risk['median']:,.0f}; range 1 in {1 / risk['p95']:,.0f} "
                       f"to 1 in {1 / risk['p5']:,.0f}). Population-model estimate, not a prediction for "
                       f"this individual. Solid cancers only.")
        else:
            m3.metric("Added lifetime solid-cancer risk", "n/a")
            st.caption("Needs a date of birth and at least one exam with a dose estimate.")
        st.dataframe(pd.DataFrame(ptable), width="stretch", hide_index=True)

    with st.expander("Method, assumptions and references"):
        st.markdown(
            "**Size-specific dose (SSDE).** SSDE = f(D) x CTDIvol, with f(D) = a * exp(-b * D) and D the "
            "patient's body diameter. The displayed CTDIvol is measured in a standard plastic phantom, so a "
            "small patient absorbs more than the displayed value. Effective dose is stored for a standard "
            "adult; for body CT it is rescaled by f(D) / f(29.8 cm). That rescaling is an approximation "
            "chosen for this prototype, not a published conversion.\n\n"
            "**Lifetime risk.** BEIR VII solid-cancer incidence per 100,000 exposed to 0.1 Gy at ages 10, 30 "
            "and 50 (male and female), interpolated log-linearly in age. Below age 10 the age-10 value is "
            "used (this underestimates) and above 50 the age-50 value (this overestimates). Leukaemia is not "
            "included. Effective dose is treated as equal to organ-averaged dose in Gy.\n\n"
            "**Uncertainty.** Monte Carlo (8,000 draws). The model uncertainty comes from the BEIR 95% "
            "intervals. The dose uncertainties are ASSUMED: meter calibration 10% (shared by all exams), "
            "dose conversion 20% and size correction 10% (independent per exam).\n\n"
            "**ASSUMED, to be confirmed by a medical physicist:** the weight-to-diameter mapping used when "
            "no diameter is entered, the plausible scan-length and field-area ranges used for data checks, "
            "and the uncertainty values above.")
        st.markdown("**Sources**")
        for s_ in ph.SOURCES:
            st.markdown(f"- {s_}")

"""
"How much radiation did I receive?" - a plain-language view for patients, in English and Nepali.

Comparison values:
  natural background 2.4 mSv per year (UNSCEAR world average);
  chest X-ray, one frontal view, 0.02 mSv (Mettler et al. 2008);
  cancer risk for the planning calculator: ICRP 103 nominal 5.5 % per Sv, a population average.
The Nepali wording must be checked by a fluent medical speaker before real patients see it.
"""
import datetime as dt
import io
from html import escape

import streamlit as st

import dose_core as dc
import ndrl
import physics as ph

BACKGROUND_MSV_YEAR = 2.4
CHEST_XRAY_MSV = 0.02
ICRP_RISK_PER_MSV = 0.055 / 1000.0

TEXT = {
    "English": {
        "title": "How much radiation did I receive?",
        "total": "Estimated total dose",
        "chest": "Same as about this many chest X-rays",
        "nature": "Same as natural background radiation over",
        "risk": "Estimated extra chance of getting cancer in your lifetime",
        "none": "very close to zero",
        "of": "about {n} in 10,000 people",
        "lt": "less than 1 in 10,000 people",
        "base": "For comparison, about 4 in every 10 people get cancer at some time in life from all causes.",
        "keep": "A scan your doctor really needs usually helps far more than this small risk harms. "
                "Do not refuse or delay a needed scan because of this number.",
        "ask": "Questions to ask your doctor",
        "q": ["Is this scan needed now?", "Can an earlier scan be used instead?",
              "Can ultrasound or MRI answer the question?", "Tell the staff if you could be pregnant."],
        "note": "This is an estimate based on population averages, not a measurement of your body.",
        "days": "days", "months": "months", "years": "years",
        "missing": "{n} exam(s) had no dose information and are not included.",
    },
    "नेपाली": {
        "title": "मैले कति विकिरण (रेडिएसन) पाएँ?",
        "total": "अनुमानित कुल मात्रा",
        "chest": "यति वटा छातीको एक्स-रे बराबर",
        "nature": "वातावरणबाट प्राकृतिक रूपमा यति समयमा पाइने विकिरण बराबर",
        "risk": "जीवनभरमा क्यान्सर हुने थप अनुमानित सम्भावना",
        "none": "लगभग शून्य",
        "of": "१०,००० जनामा करिब {n} जना",
        "lt": "१०,००० जनामा १ जनाभन्दा कम",
        "base": "तुलनाका लागि: सबै कारणले गर्दा हरेक १० जनामा करिब ४ जनालाई जीवनमा कुनै बेला क्यान्सर हुन्छ।",
        "keep": "डाक्टरलाई साँच्चै आवश्यक लागेको जाँचको फाइदा यो सानो जोखिमभन्दा धेरै हुन्छ। "
                "यो अंक देखेर आवश्यक जाँच नरोक्नुहोस् वा ढिला नगर्नुहोस्।",
        "ask": "डाक्टरलाई सोध्न सकिने प्रश्नहरू",
        "q": ["के यो जाँच अहिले नै आवश्यक छ?", "पहिले गरिएको जाँचको रिपोर्टले काम चल्छ?",
              "अल्ट्रासाउन्ड वा एम.आर.आई.ले हुन्छ?", "गर्भवती हुन सक्ने भए कर्मचारीलाई अवश्य भन्नुहोस्।"],
        "note": "यो औसत तथ्याङ्कमा आधारित अनुमान हो, तपाईंको शरीरमा नापिएको मात्रा होइन।",
        "days": "दिन", "months": "महिना", "years": "वर्ष",
        "missing": "{n} वटा जाँचको मात्रा उपलब्ध नभएकाले यसमा जोडिएको छैन।",
    },
}


def background_time(msv, lang):
    t = TEXT[lang]
    days = msv / BACKGROUND_MSV_YEAR * 365.25
    if days < 60:
        return f"{max(days, 1):.0f} {t['days']}"
    if days < 730:
        return f"{days / 30.44:.0f} {t['months']}"
    return f"{days / 365.25:.1f} {t['years']}"


def risk_text(risk_fraction, lang):
    t = TEXT[lang]
    if risk_fraction <= 0:
        return t["none"]
    n = risk_fraction * 10000
    return t["lt"] if n < 1 else t["of"].format(n=f"{n:.0f}")


def facts(msv, risk_fraction, lang):
    t = TEXT[lang]
    chest = msv / CHEST_XRAY_MSV
    return [(t["total"], f"{msv:.2f} mSv" if msv < 1 else f"{msv:.1f} mSv"),
            (t["chest"], f"{chest:,.0f}"),
            (t["nature"], background_time(msv, lang)),
            (t["risk"], risk_text(risk_fraction, lang))]


def handout_html(lang, who, lines, msv, risk_fraction, missing=0):
    """A one-page printable handout (open in a browser, then Print / Save as PDF)."""
    t = TEXT[lang]
    rows = "".join(f"<tr><td>{escape(k)}</td><td><b>{escape(v)}</b></td></tr>"
                   for k, v in facts(msv, risk_fraction, lang))
    exams = "".join(f"<li>{escape(x)}</li>" for x in lines)
    qs = "".join(f"<li>{escape(x)}</li>" for x in t["q"])
    miss = f"<p><b>{escape(t['missing'].format(n=missing))}</b></p>" if missing else ""
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{escape(t['title'])}</title>"
            "<style>body{font-family:'Noto Sans Devanagari','Nirmala UI',Arial,sans-serif;max-width:42rem;"
            "margin:2rem auto;padding:0 1rem;line-height:1.55}table{width:100%;border-collapse:collapse}"
            "td{border:1px solid #999;padding:.5rem;vertical-align:top}.k{background:#eef6ee;padding:.7rem}"
            "small{color:#555}</style></head><body>"
            f"<h2>{escape(t['title'])}</h2><p>{escape(who)} &middot; {dt.date.today().isoformat()}</p>"
            f"<table>{rows}</table>{miss}<ul>{exams}</ul><p>{escape(t['base'])}</p>"
            f"<p class='k'>{escape(t['keep'])}</p><h3>{escape(t['ask'])}</h3><ul>{qs}</ul>"
            f"<p><small>{escape(t['note'])} PROTOTYPE - not a medical document.</small></p></body></html>")


# the one machine reading compared with a reference level, per modality
REF_METRIC = {"CT": ("dlp_mgycm", "DLP"), "Radiography": ("dap_gycm2", "DAP"),
              "Fluoroscopy": ("dap_gycm2", "DAP"), "Interventional": ("dap_gycm2", "DAP")}


def reference_rows(conn, p, exams):
    """One row per exam: patient's dose, typical adult dose, machine reading and reference level."""
    child_age = dc.get_settings(conn)["child_age_years"]
    rows = []
    for e in exams:
        when = dt.datetime.strptime(e["exam_datetime"], dc.TS_FMT)
        age = dc.age_years(p["dob"], when)
        child = age is not None and age < child_age
        msv = e["eff_best_msv"] if e["eff_best_msv"] is not None else e["eff_dose_msv"]
        typ = None if child else dc.TYPICAL_MSV.get((e["modality"], e["body_region"]))
        metric, label = REF_METRIC[e["modality"]]
        value = e[metric]
        key = ndrl.ref_key(e["exam_type"], age, p["weight_kg"], child_age)
        ref = dc.get_ref(conn, e["modality"], key, metric) if key else None
        if not e["exam_type"]:
            status = "No exam type"
        elif not value or not ref:
            status = "Not compared"
        else:
            status = "ABOVE" if value > ref else "Within"
        rows.append({"Date": e["exam_datetime"][:10], "Exam": f"{e['modality']} / {e['body_region']}",
                     "Your dose (mSv)": f"{msv:.2f}" if msv else "-",
                     "Typical adult (mSv)": f"{typ:g}" if typ is not None else "-",
                     "Machine reading": f"{label} {value:g}" if value else "-",
                     "UK level": f"{ref:g}" if ref else "-",
                     "Compared": status})
    return rows


REF_NOTE = (f"UK national diagnostic reference levels (GOV.UK, {ndrl.PUBLISHED}), used for comparison. They are not "
            "Nepali levels and not a safe limit for one person. A value above a level does not mean you were harmed: "
            "larger patients or difficult cases often need more.")


def patient_pdf(p, rows, msv, risk_fraction, missing=0):
    """Printable English report. (Nepali uses the HTML handout: this PDF library cannot shape Devanagari.)"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

    def safe(x):
        return escape(str(x).encode("latin-1", "replace").decode("latin-1"))

    t = TEXT["English"]
    years = dc.age_years(p["dob"])
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=11, leading=14)
    cell = ParagraphStyle("c", parent=body, fontSize=8.5, leading=10.5)

    def grid(data, widths):
        tb = Table([[Paragraph(safe(c), cell) for c in r] for r in data], colWidths=[w * mm for w in widths],
                   repeatRows=1)
        tb.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dde5f0"))]))
        return tb

    story = [Paragraph("Your radiation dose report", ss["Title"]),
             Paragraph(safe(f"Patient {p['patient_id']}  |  Age: {f'{years:.0f}' if years is not None else '-'}  |  Sex: {p['sex'] or '-'}  |  "
                            f"Printed {dt.date.today().isoformat()}"), body), Spacer(1, 8),
             grid([["In short (all exams on record)", ""]] + [list(f) for f in facts(msv, risk_fraction, "English")],
                  [110, 70])]
    if missing:
        story.append(Paragraph(safe(t["missing"].format(n=missing)), body))
    story += [Spacer(1, 6), Paragraph(safe(t["base"]), body), Spacer(1, 8),
              Paragraph("Your exams and the reference levels", ss["Heading2"])]
    if rows:
        story.append(grid([list(rows[0])] + [list(r.values()) for r in rows], [20, 34, 19, 22, 33, 20, 32]))
    else:
        story.append(Paragraph("No exams on record.", body))
    story += [Spacer(1, 4), Paragraph(safe("Units: CT uses DLP (mGy.cm), X-ray, fluoroscopy and "
                                           "interventional use DAP (Gy.cm2). " + REF_NOTE), cell),
              Spacer(1, 8), Paragraph(safe(t["keep"]), body), Paragraph(safe(t["ask"]), ss["Heading3"])]
    story += [Paragraph("- " + safe(q), body) for q in t["q"]]
    story += [Spacer(1, 6), Paragraph(safe(t["note"] + " PROTOTYPE - not a medical document."), cell)]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=12 * mm,
                      bottomMargin=12 * mm, title="Radiation dose report").build(story)
    return buf.getvalue()


def _show(lang, who, lines, msv, risk_fraction, missing=0):
    t = TEXT[lang]
    f = facts(msv, risk_fraction, lang)
    for row in (f[:2], f[2:]):
        for col, (label, value) in zip(st.columns(2), row):
            with col.container(border=True):
                st.caption(label)
                st.markdown(f"### {value}")
    if missing:
        st.warning(t["missing"].format(n=missing))
    st.write(t["base"])
    st.success(t["keep"])
    st.markdown(f"**{t['ask']}**\n" + "\n".join(f"- {q}" for q in t["q"]))
    st.caption(t["note"])
    st.download_button("Printable handout / प्रिन्ट गर्ने पर्चा", handout_html(lang, who, lines, msv, risk_fraction, missing),
                       "my_radiation_dose.html", "text/html", key=f"handout_{who}_{lang}")


def render(conn, user, own_pid=None):
    """own_pid is set for a patient account: that record only, with no patient list."""
    lang = st.radio("Language / भाषा", list(TEXT), horizontal=True, key="card_lang")
    st.header(TEXT[lang]["title"])
    tab_me, tab_plan = st.tabs(["From the hospital record", "Calculator: before a scan"])

    with tab_me:
        if own_pid is None:
            pts = conn.execute("SELECT patient_id FROM patients WHERE merged_into IS NULL ORDER BY patient_id").fetchall()
        else:
            pts = conn.execute("SELECT patient_id FROM patients WHERE patient_id=?", (own_pid,)).fetchall()
            if not pts:
                st.warning("No patient record is linked to this account. Ask the department.")
        ids = [p["patient_id"] for p in pts]
        if own_pid is None:
            pid = st.selectbox("Patient", ids, index=None,
                               key="card_pid")
        else:
            pid = own_pid if own_pid in ids else None
        if pid:
            p = dc.get_patient(conn, pid)
            if st.session_state.get("_card_viewed") != (user, pid):
                dc.audit(conn, user, "view_dose_card", pid)
                st.session_state["_card_viewed"] = (user, pid)
            exams = conn.execute("SELECT * FROM exams WHERE patient_id=? AND COALESCE(voided,0)=0 ORDER BY exam_datetime", (pid,)).fetchall()
            total, exposures, lines = 0.0, [], []
            for e in exams:
                msv = e["eff_best_msv"] if e["eff_best_msv"] is not None else e["eff_dose_msv"]
                lines.append(f"{e['exam_datetime'][:10]}  {e['modality']} / {e['body_region']}"
                             + (f"  ~{msv:.2f} mSv" if msv else ""))
                if msv:
                    total += msv
                    when = dt.datetime.strptime(e["exam_datetime"], dc.TS_FMT)
                    exposures.append({"e_msv": msv, "age": dc.age_years(p["dob"], when), "sex": p["sex"]})
            r = ph.lifetime_risk(exposures)
            risk = r["median"] if r else total * ICRP_RISK_PER_MSV
            missing = dc.undosed_count(conn, pid)
            _show(lang, pid, lines, total, risk, missing)
            st.subheader("Your exams and the reference levels")
            rows = reference_rows(conn, p, exams)
            if rows:
                st.dataframe(rows, width="stretch", hide_index=True)
                st.caption(REF_NOTE)
            st.download_button("Download PDF report (English)", patient_pdf(p, rows, total, risk, missing),
                               f"radiation_report_{pid}.pdf", "application/pdf", type="primary",
                               key=f"pdf_card_{pid}", on_click=dc.audit, args=(conn, user, "patient_pdf", pid))

    with tab_plan:
        st.caption("Typical adult values (Mettler 2008). Real doses vary by several times between machines, "
                   "protocols and body sizes. Children are more sensitive to radiation than this shows.")
        options = list(dc.TYPICAL_MSV)
        picked = st.multiselect("Which exams?", options,
                                format_func=lambda k: f"{k[0]} - {k[1]} (~{dc.TYPICAL_MSV[k]:g} mSv)", key="card_plan")
        total, lines = 0.0, []
        for k in picked:
            n = st.number_input(f"How many: {k[0]} - {k[1]}", 1, 50, 1, key=f"card_n_{k[0]}_{k[1]}")
            total += n * dc.TYPICAL_MSV[k]
            lines.append(f"{n} x {k[0]} / {k[1]}")
        if picked:
            _show(lang, "Planned exams", lines, total, total * ICRP_RISK_PER_MSV)

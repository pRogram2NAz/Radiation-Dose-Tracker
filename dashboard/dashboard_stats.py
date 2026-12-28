"""
Numbers behind the department dashboard (pure pandas, no Streamlit, so they can be tested).

Conventions used here, to be confirmed by the department's medical physicist:
  - following ICRP Publication 135, the department's MEDIAN dose for a protocol is compared with the
    diagnostic reference level (the reference level itself comes from the P75 of many facilities'
    medians), and it needs a minimum number of exams to mean anything;
  - a machine is flagged when its median is more than MACHINE_FLAG_RATIO times the median of
    the other machines for the same protocol (ASSUMED threshold).
"""
import datetime as dt
import numpy as np
import pandas as pd

import dose_core as dc
import ndrl

MIN_EXAMS_DRL = 10          # fewer exams than this: show the numbers but do not judge
MIN_EXAMS_MACHINE = 5
MACHINE_FLAG_RATIO = 1.25   # ASSUMED
NEAR_FRACTION = 0.8         # "near" a maximum means at least this fraction of it

PRIMARY_METRIC = {"CT": "dlp_mgycm", "Radiography": "dap_gycm2",
                  "Fluoroscopy": "air_kerma_mgy", "Interventional": "air_kerma_mgy"}
METRIC_SHORT = {"ctdivol_mgy": "CTDIvol (mGy)", "dlp_mgycm": "DLP (mGy.cm)",
                "dap_gycm2": "DAP (Gy.cm2)", "air_kerma_mgy": "Air kerma (mGy)"}


# ------------------------------------------------------------------ loading --
def load_exams(conn):
    """All exams with patient details and the alert-based flags added."""
    ex = pd.read_sql_query(
        "SELECT e.*, p.dob, p.sex, p.pregnant, p.weight_kg FROM exams e LEFT JOIN patients p "
        "ON p.patient_id=e.patient_id WHERE COALESCE(e.voided,0)=0", conn)
    if ex.empty:
        return ex
    ex["eff_dose_msv"] = ex["eff_best_msv"].fillna(ex["eff_dose_msv"]).astype(float)
    ex["when"] = pd.to_datetime(ex["exam_datetime"])
    ex["month"] = ex["when"].dt.strftime("%Y-%m")
    dob = pd.to_datetime(ex["dob"], errors="coerce")
    ex["age"] = (ex["when"] - dob).dt.days / 365.25
    child_age = dc.get_settings(conn)["child_age_years"]
    ex["ref_key"] = [ndrl.ref_key(t, a, w, child_age) for t, a, w in zip(ex["exam_type"], ex["age"], ex["weight_kg"])]
    ex["machine"] = ex["machine"].fillna("").replace("", "(not recorded)")
    al = pd.read_sql_query("SELECT exam_id, level, message FROM alerts", conn)
    flags = {}
    if not al.empty:
        flags["repeat"] = set(al.loc[al["message"].str.startswith("Possible repeat"), "exam_id"])
        flags["datacheck"] = set(al.loc[al["message"].str.startswith("DATA CHECK"), "exam_id"])
        flags["high"] = set(al.loc[al["level"] == "high", "exam_id"])
    ex["is_repeat"] = ex["id"].isin(flags.get("repeat", set()))
    ex["is_datacheck"] = ex["id"].isin(flags.get("datacheck", set()))
    ex["has_high"] = ex["id"].isin(flags.get("high", set()))
    return ex


def apply_filters(ex, days, modalities, regions, machines, date_from=None, date_to=None):
    if ex.empty:
        return ex
    if date_from is not None and date_to is not None:
        m = (ex["when"] >= pd.Timestamp(date_from)) & (ex["when"] < pd.Timestamp(date_to) + pd.Timedelta(days=1))
    else:
        m = ex["when"] >= (pd.Timestamp.now() - pd.Timedelta(days=days))
    if modalities:
        m &= ex["modality"].isin(modalities)
    if regions:
        m &= ex["body_region"].isin(regions)
    if machines:
        m &= ex["machine"].isin(machines)
    return ex[m]


def alerts_for(conn, exam_ids):
    if len(exam_ids) == 0:
        return pd.DataFrame(columns=["exam_id", "level", "message"])
    al = pd.read_sql_query("SELECT exam_id, level, message FROM alerts", conn)
    return al[al["exam_id"].isin(set(exam_ids))]


# ------------------------------------------------- 1. reference level audit --
def drl_table(conn, ex):
    """Per reference level: n, median, P75 and comparison with the level."""
    rows = []
    for r in conn.execute("SELECT modality, body_region, metric, value FROM ref_levels "
                          "ORDER BY modality, body_region, metric"):
        sub = ex[(ex["modality"] == r["modality"]) & (ex["ref_key"] == r["body_region"])] if not ex.empty else ex
        vals = sub[r["metric"]].dropna() if not sub.empty else pd.Series(dtype=float)
        vals = vals[vals > 0]
        n = len(vals)
        row = {"Modality": r["modality"], "Exam type": r["body_region"],
               "Metric": METRIC_SHORT.get(r["metric"], r["metric"]), "Reference level": r["value"], "Exams": n,
               "Median": None, "P75": None, "Median / reference": None, "Status": "No exams"}
        if n:
            p75 = float(np.percentile(vals, 75))
            med = float(vals.median())
            row.update({"Median": round(med, 2), "P75": round(p75, 2),
                        "Median / reference": round(med / r["value"], 2)})
            if n < MIN_EXAMS_DRL:
                row["Status"] = f"Too few exams (<{MIN_EXAMS_DRL})"
            elif med > r["value"]:
                row["Status"] = "ABOVE reference level"
            else:
                row["Status"] = "Within"
        rows.append(row)
    return pd.DataFrame(rows)


STD_MIN_AGE, STD_MIN_KG, STD_MAX_KG = 16, 50.0, 90.0     # ASSUMED standard-sized adult (70 +/- 20 kg)
MIN_MACHINES_NATIONAL = 3                                # ASSUMED minimum machines for a national-style proposal


def standard_size(ex):
    """Standard-sized adults only (age 16+, 50-90 kg), as reference-level audits require. Needs a recorded weight."""
    if ex.empty:
        return ex
    ok = (ex["age"] >= STD_MIN_AGE) & ex["weight_kg"].between(STD_MIN_KG, STD_MAX_KG)
    return ex[ok]


def nepal_drl_builder(conn, ex):
    """Proposed LOCAL reference levels per exam type and metric (a proposal for a physicist, never adopted by itself).

    Method (ICRP 135): the median dose of each machine, then the 75th percentile of those medians.
    With fewer than MIN_MACHINES_NATIONAL machines it is only a provisional single-site value (P75 of exams)."""
    rows = []
    if ex.empty or "ref_key" not in ex:
        return pd.DataFrame(rows)
    for r in conn.execute("SELECT modality, body_region, metric, value FROM ref_levels "
                          "ORDER BY modality, body_region, metric"):
        metric = r["metric"]
        g = ex[(ex["modality"] == r["modality"]) & (ex["ref_key"] == r["body_region"])]
        g = g[g[metric].notna() & (g[metric] > 0)]
        if g.empty:
            continue
        mach = g["machine"].fillna("").astype(str).replace("", "(not recorded)")
        per = g.assign(_m=mach)[mach != "(not recorded)"].groupby("_m")[metric].agg(["median", "count"])
        per = per[per["count"] >= MIN_EXAMS_DRL]
        row = {"Modality": r["modality"], "Exam type": r["body_region"],
               "Metric": METRIC_SHORT.get(metric, metric), "Exams": len(g),
               "Machines with enough exams": len(per), "Proposed level": None, "Basis": "",
               "Current level": r["value"], "Proposed / current": None}
        if len(per) >= MIN_MACHINES_NATIONAL:
            row["Proposed level"] = round(float(np.percentile(per["median"], 75)), 2)
            row["Basis"] = "P75 of machine medians"
        elif len(g) >= MIN_EXAMS_DRL:
            row["Proposed level"] = round(float(np.percentile(g[metric], 75)), 2)
            row["Basis"] = f"PROVISIONAL: P75 of exams (fewer than {MIN_MACHINES_NATIONAL} machines)"
        else:
            row["Basis"] = f"Not enough data (<{MIN_EXAMS_DRL} exams)"
        if row["Proposed level"] and r["value"]:
            row["Proposed / current"] = round(row["Proposed level"] / r["value"], 2)
        rows.append(row)
    return pd.DataFrame(rows)


# SOURCE: Shah P., Radiography Open 2020;6(1), doi:10.7577/radopen.3565. MEAN values, 150 adults,
# one 128-slice scanner at TU Teaching Hospital, Sep-Dec 2018. Local context, NOT a reference level.
TUTH_2018 = {"Head": (53.95, 923.52), "Chest": (5.28, 229.32), "Abdomen": (11.15, 517.02)}


def tuth_table(ex):
    rows = []
    for region, (ctdi, dlp) in TUTH_2018.items():
        sub = ex[(ex["modality"] == "CT") & (ex["body_region"] == region) & (ex["age"] >= 18)] if not ex.empty else ex
        med = sub["dlp_mgycm"].median() if len(sub) else None
        rows.append({"CT region": region, "Adult exams here": len(sub),
                     "Our median DLP": round(float(med), 0) if med == med and med is not None else None,
                     "TUTH 2018 mean DLP": dlp, "TUTH 2018 mean CTDIvol": ctdi,
                     "Ours / TUTH": round(float(med) / dlp, 2) if med == med and med is not None else None})
    return pd.DataFrame(rows)


# ------------------------------------------------------- 2. machine compare --
def machine_table(ex):
    rows = []
    if ex.empty:
        return pd.DataFrame(rows)
    for (mod, reg), grp in ex.groupby(["modality", "body_region"]):
        metric = PRIMARY_METRIC.get(mod)
        if metric is None or grp["machine"].nunique() < 2:
            continue
        g = grp[grp[metric].notna() & (grp[metric] > 0)]
        if g.empty or g["machine"].nunique() < 2:
            continue
        for mach, gm in g.groupby("machine"):
            med = float(gm[metric].median())
            overall = float(g.loc[g["machine"] != mach, metric].median())   # the OTHER machines
            ratio = med / overall if overall else None
            if len(gm) < MIN_EXAMS_MACHINE:
                status = f"Too few exams (<{MIN_EXAMS_MACHINE})"
            elif ratio and ratio > MACHINE_FLAG_RATIO:
                status = "HIGH versus other machines"
            elif ratio and ratio < 1 / MACHINE_FLAG_RATIO:
                status = "Low versus other machines"
            else:
                status = "In line"
            rows.append({"Modality": mod, "Region": reg, "Machine": mach, "Metric": METRIC_SHORT[metric],
                         "Exams": len(gm), "Median": round(med, 2), "Other machines": round(overall, 2),
                         "Ratio": round(ratio, 2) if ratio else None, "Status": status})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ 3. trend --
def monthly_trend(ex, al):
    if ex.empty:
        return pd.DataFrame()
    t = ex.groupby("month").agg(exams=("id", "count"), median_eff_msv=("eff_dose_msv", "median"),
                                total_msv=("eff_dose_msv", "sum")).round(2)
    if not al.empty:
        m = al.merge(ex[["id", "month"]], left_on="exam_id", right_on="id")
        hi = m[m["level"] == "high"].groupby("month").size()
        wa = m[m["level"] == "warning"].groupby("month").size()
        t["high_alerts"] = hi.reindex(t.index).fillna(0).astype(int)
        t["review_alerts"] = wa.reindex(t.index).fillna(0).astype(int)
    else:
        t["high_alerts"] = 0
        t["review_alerts"] = 0
    return t


# ---------------------------------------------------- 4. attention required --
def attention_patients(conn, now=None):
    """Patients at or near the department maximum or their own cap (uses current settings)."""
    now = now or dt.datetime.now()
    s = dc.get_settings(conn)
    cwin = int(s["cumulative_window_days"])
    dmax = s["dept_max_cumulative_msv"]
    rows = []
    for p in conn.execute("SELECT * FROM patients ORDER BY patient_id"):
        cum = dc.cumulative_msv(conn, p["patient_id"], now, cwin)
        if cum <= 0:
            continue
        cap = p["dose_cap_msv"]
        limit, kind = (cap, "Patient cap") if cap and cap < dmax else (dmax, "Department maximum")
        frac = cum / limit
        if frac >= NEAR_FRACTION:
            rows.append({"Patient": p["patient_id"], f"Dose, {cwin} d (mSv)": round(cum, 1),
                         "Limit applied": kind, "Limit (mSv)": limit, "Used": f"{frac * 100:.0f} %",
                         "Status": "OVER" if frac > 1 else "Near", "_frac": frac})
    rows.sort(key=lambda r: -r["_frac"])
    for r in rows:
        r.pop("_frac")
    return pd.DataFrame(rows)


def pending_drafts(conn):
    return pd.read_sql_query(
        "SELECT 'R' || printf('%06d', r.id) AS Report, r.patient_id AS Patient, r.title AS Title, "
        "r.created AS Created, r.created_by AS Author FROM reports r WHERE r.status='draft' ORDER BY r.id", conn)


# --------------------------------------------------------------- quality etc. --
def quality_summary(ex):
    n = len(ex)
    if not n:
        return {"n": 0}
    return {"n": n, "repeats": int(ex["is_repeat"].sum()), "repeat_rate": ex["is_repeat"].mean(),
            "datachecks": int(ex["is_datacheck"].sum()), "datacheck_rate": ex["is_datacheck"].mean(),
            "high": int(ex["has_high"].sum()), "high_rate": ex["has_high"].mean()}


def repeat_by_protocol(ex):
    if ex.empty:
        return pd.DataFrame()
    g = ex.groupby(["modality", "body_region"]).agg(exams=("id", "count"), repeats=("is_repeat", "sum"))
    g["repeat rate"] = (g["repeats"] / g["exams"] * 100).round(1)
    return g[g["repeats"] > 0].sort_values("repeat rate", ascending=False).reset_index()


def special_groups(ex, child_age):
    if ex.empty:
        return {}
    child = ex[ex["age"] < child_age]
    preg = ex[(ex["pregnant"] == 1) & (ex["body_region"].isin(dc.PELVIC_REGIONS))]
    return {"child_exams": len(child), "child_patients": child["patient_id"].nunique(),
            "child_msv": float(child["eff_dose_msv"].sum()), "child_ct": int((child["modality"] == "CT").sum()),
            "preg_exams": len(preg), "preg_patients": preg["patient_id"].nunique()}


def collective_by_modality(ex):
    if ex.empty:
        return pd.DataFrame()
    g = ex.groupby("modality").agg(exams=("id", "count"), total_msv=("eff_dose_msv", "sum"))
    g["share of exams %"] = (g["exams"] / g["exams"].sum() * 100).round(1)
    g["share of dose %"] = (g["total_msv"] / g["total_msv"].sum() * 100).round(1) if g["total_msv"].sum() else 0
    g["total_msv"] = g["total_msv"].round(1)
    return g.reset_index()

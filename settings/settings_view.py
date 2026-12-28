"""Streamlit view: Settings (medical physicist / administrator)."""
import datetime as dt
import importlib.metadata as md
import os
import platform
import sqlite3
import tempfile

import pandas as pd
import streamlit as st

import dose_core as dc
import ndrl
import physics

LABEL = dc.METRIC_LABELS                     # metric key -> display label
KEY_OF = {v: k for k, v in LABEL.items()}    # display label -> metric key

# key, label, kind, min, max, step, unit
RULES = [
    ("repeat_window_days", "Repeat-exam window", "int", 1, 3650, 1, "days"),
    ("cumulative_window_days", "Cumulative dose window", "int", 30, 3650, 30, "days"),
    ("cumulative_review_msv", "Cumulative review trigger", "float", 1.0, 1000.0, 5.0, "mSv"),
    ("high_priority_multiplier", "Alert multiple", "float", 1.0, 10.0, 0.1, "x reference level"),
    ("child_age_years", "Paediatric age limit", "int", 1, 18, 1, "years"),
]


# ------------------------------------------------------------------ small helpers --
def flash(kind, msg):
    st.session_state["_flash"] = (kind, msg)


def show_flash():
    f = st.session_state.pop("_flash", None)
    if f:
        getattr(st, f[0])(f[1])


def ver(name):
    return st.session_state.setdefault(f"_ver_{name}", 0)


def bump(name):
    st.session_state[f"_ver_{name}"] = ver(name) + 1


def save_settings(conn, user, new, role):
    """Write changed values to the settings table and record them in the audit log."""
    import auth
    limits_only = set(new) <= {"dept_max_exam_msv", "dept_max_cumulative_msv"}
    if not auth.can(role, "set_dose_limits" if limits_only else "edit_rules"):
        raise PermissionError("Your role cannot change these settings")
    old = dc.get_settings(conn)
    changed = {k: (old.get(k), float(v)) for k, v in new.items()
               if old.get(k) is None or abs(float(old[k]) - float(v)) > 1e-12}
    if not changed:
        return 0
    conn.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", [(k, float(v)) for k, v in new.items()])
    conn.commit()
    detail = "; ".join(f"{k}: {a:g} -> {b:g}" if a is not None else f"{k}: {b:g}"
                       for k, (a, b) in changed.items())
    dc.audit(conn, user, "edit_settings", detail[:500])
    physics.apply_overrides(dc.get_settings(conn))
    return len(changed)


# ------------------------------------------------------------- tab 1: reference levels --
def ref_frame(conn):
    d = pd.read_sql_query("SELECT modality, body_region, metric, value FROM ref_levels "
                          "ORDER BY modality, body_region, metric", conn)
    d["metric"] = d["metric"].map(LABEL).fillna(d["metric"])
    return d


def validate_ref(d):
    """Return (errors, clean_dataframe) for a reference-level table using display labels."""
    errs = []
    d = d.dropna(how="all").copy()
    d["value"] = pd.to_numeric(d["value"], errors="coerce")
    need = ["modality", "body_region", "metric", "value"]
    if d[need].isna().any().any():
        errs.append("Every row needs a modality, body region, metric and a numeric value.")
    d = d.dropna(subset=need)
    if (d["value"] <= 0).any():
        errs.append("Values must be greater than zero.")
    unknown = d[~d["metric"].isin(KEY_OF)]
    if not unknown.empty:
        errs.append("Unknown metric: " + ", ".join(sorted(set(map(str, unknown["metric"])))))
    dup = d[d.duplicated(["modality", "body_region", "metric"], keep=False)]
    if not dup.empty:
        names = sorted({f"{r.modality} / {r.body_region} / {r.metric}" for r in dup.itertuples()})
        errs.append("Duplicate rows: " + "; ".join(names))
    return errs, d


def replace_ref(conn, user, rows, role):
    """rows: list of (modality, body_region, metric_key, value). Replaces the whole table."""
    import auth
    if not auth.can(role, "edit_rules"):
        raise PermissionError("Your role cannot change reference levels")
    old = {(r["modality"], r["body_region"], r["metric"]): r["value"]
           for r in conn.execute("SELECT * FROM ref_levels")}
    new = {(m, b, k): float(v) for m, b, k, v in rows}
    added = len(new.keys() - old.keys())
    removed = len(old.keys() - new.keys())
    changed = sum(1 for k in new.keys() & old.keys() if abs(new[k] - old[k]) > 1e-12)
    conn.execute("DELETE FROM ref_levels")
    conn.executemany("INSERT INTO ref_levels VALUES (?,?,?,?)", [(m, b, k, v) for (m, b, k), v in new.items()])
    conn.commit()
    dc.audit(conn, user, "edit_ref_levels",
             f"{added} added, {removed} removed, {changed} changed; {len(new)} rows in total")
    return added, removed, changed


def rows_from_labelled(d):
    return [(r.modality, r.body_region, KEY_OF[r.metric], float(r.value)) for r in d.itertuples()]


def tab_reference(conn, user, role):
    st.markdown(
        "UK national diagnostic reference levels, listed by exam type. A single exam is flagged for "
        "**REVIEW** only at the multiple set under Alert rules. The dashboard compares the department median.")
    st.warning(f"Source: GOV.UK, {ndrl.PUBLISHED}. These are not Nepali levels. A medical physicist should decide "
               "the local levels before real use.")
    v = ver("ref")
    base = ref_frame(conn)
    edited = st.data_editor(
        base, num_rows="dynamic", hide_index=True, width="stretch", key=f"ref_editor_{v}",
        column_config={
            "modality": st.column_config.SelectboxColumn("Modality", options=dc.MODALITIES, required=True),
            "body_region": st.column_config.SelectboxColumn("UK exam type", options=ndrl.REF_KEYS,
                                                            required=True),
            "metric": st.column_config.SelectboxColumn("Metric", options=list(LABEL.values()), required=True),
            "value": st.column_config.NumberColumn("Reference level", min_value=0.0, format="%g",
                                                   required=True)})
    c1, c2, _ = st.columns([1, 1, 2])
    if c1.button("Save reference levels", type="primary", key=f"ref_save_{v}"):
        errs, clean = validate_ref(edited)
        if errs:
            for e in errs:
                st.error(e)
        else:
            a, r, c = replace_ref(conn, user, rows_from_labelled(clean), role)
            bump("ref")
            flash("success", f"Reference levels saved: {a} added, {r} removed, {c} changed.")
            st.rerun()
    c2.download_button("Download as CSV", dc.csv_safe(base).to_csv(index=False).encode("utf-8"),
                       "reference_levels.csv", "text/csv", key=f"ref_dl_{v}")

    with st.expander("Import from a CSV file"):
        st.caption("Columns: modality, body_region, metric, value. The metric can be the label shown above "
                   "or its short code (ctdivol_mgy, dlp_mgycm, dap_gycm2, air_kerma_mgy). "
                   "Importing replaces the whole table.")
        up = st.file_uploader("CSV file", type=["csv"], key=f"ref_up_{v}")
        if up is not None:
            try:
                d = pd.read_csv(up)
                d.columns = [c.strip().lower() for c in d.columns]
                miss = {"modality", "body_region", "metric", "value"} - set(d.columns)
                if miss:
                    st.error("Missing columns: " + ", ".join(sorted(miss)))
                else:
                    d["metric"] = d["metric"].astype(str).str.strip().map(lambda m: LABEL.get(m, m))
                    errs, clean = validate_ref(d[["modality", "body_region", "metric", "value"]])
                    bad_mod = sorted(set(clean["modality"]) - set(dc.MODALITIES))
                    bad_reg = sorted(set(clean["body_region"]) - set(ndrl.REF_KEYS))
                    if bad_mod:
                        errs.append("Unknown modality: " + ", ".join(bad_mod))
                    if bad_reg:
                        errs.append("Unknown exam type: " + ", ".join(bad_reg))
                    if errs:
                        for e in errs:
                            st.error(e)
                    else:
                        st.success(f"{len(clean)} valid rows found.")
                        if st.button("Replace the table with this file", key=f"ref_imp_{v}"):
                            a, r, c = replace_ref(conn, user, rows_from_labelled(clean), role)
                            bump("ref")
                            flash("success", f"Imported: {a} added, {r} removed, {c} changed.")
                            st.rerun()
            except Exception as ex:
                st.error(f"Could not read this file: {ex}")

    with st.expander("Restore the built-in UK levels"):
        ok = st.checkbox("I understand this replaces every current reference level", key=f"ref_conf_{v}")
        if st.button("Restore UK levels", disabled=not ok, key=f"ref_rest_{v}"):
            a, r, c = replace_ref(conn, user, list(dc.DEFAULT_REF), role)
            bump("ref")
            flash("success", "Built-in UK levels restored.")
            st.rerun()


# ------------------------------------------------------------------ tab 2: alert rules --
def _restore_rules(conn, user, role):
    d = {k: dc.DEFAULT_SETTINGS[k] for k, *_ in RULES}
    save_settings(conn, user, d, role)
    for k, _lbl, kind, *_ in RULES:
        st.session_state[f"set_{k}"] = int(d[k]) if kind == "int" else float(d[k])
    flash("success", "Alert rules restored to their defaults.")


def tab_rules(conn, user, role):
    s = dc.get_settings(conn)
    st.markdown("When an alert is raised and how urgent it is.")
    new = {}
    cols = st.columns(2)
    for i, (key, label, kind, lo, hi, step, unit) in enumerate(RULES):
        with cols[i % 2]:
            help_ = dc.SETTING_HELP[key]
            if kind == "int":
                new[key] = st.number_input(f"{label} ({unit})", int(lo), int(hi), int(round(s[key])), int(step),
                                           key=f"set_{key}", help=help_)
            else:
                new[key] = st.number_input(f"{label} ({unit})", float(lo), float(hi), float(s[key]),
                                           float(step), key=f"set_{key}", help=help_)
    st.markdown("**What these settings mean right now**")
    st.markdown(
        f"- The same modality and body region within **{new['repeat_window_days']} days** is flagged as a possible repeat.\n"
        f"- Estimated cumulative dose over **{new['cumulative_window_days']} days** above "
        f"**{new['cumulative_review_msv']:g} mSv** is flagged for review. This is a review trigger, "
        f"not a dose limit; patients have none.\n"
        f"- A single exam at or above **{new['high_priority_multiplier']:g} x** its UK reference level is "
        f"flagged for REVIEW.\n"
        f"- Patients younger than **{new['child_age_years']} years** get a paediatric-protocol reminder.")
    c1, c2, _ = st.columns([1, 1, 2])
    if c1.button("Save alert rules", type="primary", key="rules_save"):
        n = save_settings(conn, user, new, role)
        flash("success" if n else "info", f"Saved {n} change(s)." if n else "No changes to save.")
        st.rerun()
    c2.button("Restore defaults", key="rules_restore", on_click=_restore_rules, args=(conn, user, role))


# ----------------------------------------------------- tab 3: data checks and uncertainty --
def _restore_checks(conn, user, role):
    d = physics.default_settings()
    save_settings(conn, user, d, role)
    bump("len")
    st.session_state["set_area_min"] = d["field_area_min"]
    st.session_state["set_area_max"] = d["field_area_max"]
    for k in ("meter", "conversion", "size"):
        st.session_state[f"set_unc_{k}_pct"] = d[f"unc_{k}"] * 100.0
    flash("success", "Data checks and uncertainty assumptions restored to their defaults.")


def tab_checks(conn, user, role):
    s = dc.get_settings(conn)
    st.markdown(
        "**Scan-length check (CT).** DLP = CTDIvol x scanned length, so DLP / CTDIvol must be a plausible "
        "length for the body region. Outside the range below, the exam is flagged as a possible typing or "
        "unit error.")
    v = ver("len")
    regions = list(physics.CT_LENGTH_CM)
    frame = pd.DataFrame({"Body region": regions,
                          "Min length (cm)": [s[f"len_{r}_min"] for r in regions],
                          "Max length (cm)": [s[f"len_{r}_max"] for r in regions]})
    edited = st.data_editor(
        frame, hide_index=True, width="stretch", disabled=["Body region"], key=f"len_editor_{v}",
        column_config={"Min length (cm)": st.column_config.NumberColumn(min_value=1.0, format="%g"),
                       "Max length (cm)": st.column_config.NumberColumn(min_value=1.0, format="%g")})
    st.markdown("**Field-area check (fluoroscopy and interventional).** DAP = air kerma x field area, so "
                "DAP / air kerma is the field area at the reference point.")
    a1, a2 = st.columns(2)
    amin = a1.number_input("Minimum field area (cm2)", 0.1, 5000.0, float(s["field_area_min"]), 1.0,
                           key="set_area_min")
    amax = a2.number_input("Maximum field area (cm2)", 0.1, 5000.0, float(s["field_area_max"]), 10.0,
                           key="set_area_max")
    st.markdown("**Uncertainty assumptions for the risk range** (one standard deviation, as a percentage)")
    u1, u2, u3 = st.columns(3)
    um = u1.number_input("Dose meter / display (%)", 0.0, 100.0, s["unc_meter"] * 100, 1.0,
                         key="set_unc_meter_pct", help="Shared by all exams of a patient")
    uc = u2.number_input("Dose conversion (%)", 0.0, 100.0, s["unc_conversion"] * 100, 1.0,
                         key="set_unc_conversion_pct", help="DLP or DAP to effective dose; independent per exam")
    us = u3.number_input("Patient-size correction (%)", 0.0, 100.0, s["unc_size"] * 100, 1.0,
                         key="set_unc_size_pct", help="Independent per exam")
    st.caption("These ranges and percentages are assumptions. A medical physicist should confirm them.")

    c1, c2, _ = st.columns([1, 1, 2])
    if c1.button("Save data checks", type="primary", key="chk_save"):
        errs = []
        new = {}
        for _, row in edited.iterrows():
            lo, hi = row["Min length (cm)"], row["Max length (cm)"]
            if pd.isna(lo) or pd.isna(hi) or lo >= hi:
                errs.append(f"{row['Body region']}: the minimum must be smaller than the maximum.")
            else:
                new[f"len_{row['Body region']}_min"], new[f"len_{row['Body region']}_max"] = float(lo), float(hi)
        if amin >= amax:
            errs.append("Field area: the minimum must be smaller than the maximum.")
        if errs:
            for e in errs:
                st.error(e)
        else:
            new.update({"field_area_min": amin, "field_area_max": amax, "unc_meter": um / 100.0,
                        "unc_conversion": uc / 100.0, "unc_size": us / 100.0})
            n = save_settings(conn, user, new, role)
            bump("len")
            flash("success" if n else "info", f"Saved {n} change(s)." if n else "No changes to save.")
            st.rerun()
    c2.button("Restore defaults", key="chk_restore", on_click=_restore_checks, args=(conn, user, role))


# ---------------------------------------------------------------------- tab 4: audit log --
def tab_audit(conn):
    users = [r[0] for r in conn.execute("SELECT DISTINCT user FROM audit_log ORDER BY user")]
    actions = [r[0] for r in conn.execute("SELECT DISTINCT action FROM audit_log ORDER BY action")]
    c1, c2, c3 = st.columns(3)
    pick_u = c1.multiselect("User", users)
    pick_a = c2.multiselect("Action", actions)
    n = c3.select_slider("Rows to show", [50, 100, 250, 500, 1000], value=100)
    q, args = "SELECT ts, user, action, detail FROM audit_log WHERE 1=1", []
    if pick_u:
        q += f" AND user IN ({','.join('?' * len(pick_u))})"
        args += pick_u
    if pick_a:
        q += f" AND action IN ({','.join('?' * len(pick_a))})"
        args += pick_a
    d = pd.read_sql_query(q + " ORDER BY id DESC LIMIT ?", conn, params=args + [n])
    total = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    st.caption(f"Showing {len(d)} of {total} entries, newest first.")
    st.dataframe(d, width="stretch", hide_index=True)
    st.download_button("Download shown rows as CSV", dc.csv_safe(d).to_csv(index=False).encode("utf-8"),
                       "audit_log.csv", "text/csv")


# ------------------------------------------------------------------------ tab 5: system --
def _ver(pkg):
    try:
        return md.version(pkg)
    except Exception:
        return "not installed"


def make_backup(conn):
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "backup.db")
        copy = sqlite3.connect(path)
        try:
            conn.backup(copy)
            copy.execute("PRAGMA secure_delete=ON")
            copy.execute("DROP TABLE IF EXISTS users")
            if copy.execute("SELECT 1 FROM sqlite_master WHERE name='intake_state'").fetchone():
                copy.execute("DELETE FROM intake_state WHERE key LIKE 'cfg_%'")
            copy.commit()
            copy.execute("PRAGMA journal_mode=DELETE")
            copy.execute("VACUUM")
        finally:
            copy.close()
        with open(path, "rb") as fh:
            return fh.read()


def tab_system(conn):
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("patients", "exams", "alerts", "audit_log")}
    m = st.columns(4)
    for col, (name, label) in zip(m, [("patients", "Patients"), ("exams", "Exams"),
                                      ("alerts", "Alerts"), ("audit_log", "Audit entries")]):
        col.metric(label, counts[name])
    size_kb = os.path.getsize(dc.DB_PATH) / 1024 if os.path.exists(dc.DB_PATH) else 0
    st.caption(f"Database file: {dc.DB_PATH}  ({size_kb:,.0f} KB)")
    st.caption("The backup holds patient data but no sign-in accounts and no Orthanc login. After restoring it, "
               "the app asks you to create an administrator again.")
    if st.button("Prepare a database backup"):
        st.session_state["_backup"] = make_backup(conn)
        dc.audit(conn, st.session_state["auth"]["username"], "database_backup", "prepared")
    if st.session_state.get("_backup"):
        st.download_button("Download the backup", st.session_state["_backup"],
                           f"dose_tracker_backup_{dt.date.today().isoformat()}.db", "application/octet-stream")
    st.markdown("**Software**")
    st.dataframe(pd.DataFrame([
        {"Component": "Python", "Version": platform.python_version()},
        {"Component": "Streamlit", "Version": _ver("streamlit")},
        {"Component": "pandas", "Version": _ver("pandas")},
        {"Component": "numpy", "Version": _ver("numpy")},
        {"Component": "pydicom", "Version": _ver("pydicom")}]), hide_index=True, width="stretch")
    st.markdown("**Scientific sources used by the patient-specific dose and risk layer**")
    for s_ in physics.SOURCES:
        st.markdown(f"- {s_}")
    st.caption("Prototype. Not a medical device. All placeholder values must be confirmed by a medical "
               "physicist before any clinical use.")


# ---------------------------------------------------------------------------------- page --
def render(conn, user, role):
    import auth
    import limits_view
    st.header("Settings")
    st.caption("Changes are recorded in the audit log under your signed-in account.")
    show_flash()
    tabs = [("Dose limits", lambda: limits_view.dept_tab(conn, user, role))]
    if auth.can(role, "edit_rules"):
        tabs += [("Reference levels", lambda: tab_reference(conn, user, role)),
                 ("Alert rules", lambda: tab_rules(conn, user, role)),
                 ("Data checks and uncertainty", lambda: tab_checks(conn, user, role))]
    if auth.can(role, "system_admin"):
        import intake_view
        tabs.append(("Orthanc server", lambda: intake_view.settings_tab(conn, user)))
    if auth.can(role, "view_audit"):
        tabs.append(("Audit log", lambda: tab_audit(conn)))
    if auth.can(role, "system_admin"):
        tabs.append(("System", lambda: tab_system(conn)))
    if not auth.can(role, "edit_rules"):
        st.info("Reference levels, alert rules and data checks are maintained by the medical physicist "
                "or administrator.")
    for (name, fn), tab in zip(tabs, st.tabs([n for n, _ in tabs])):
        with tab:
            fn()

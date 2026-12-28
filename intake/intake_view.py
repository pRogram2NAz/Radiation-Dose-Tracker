"""Data intake page: the three collection levels plus the human confirmation step."""
import datetime as dt
import json

import streamlit as st

import dose_core as dc
import intake
import ndrl

VIA = {"orthanc": "Orthanc (DICOM network)", "dicom": "DICOM file", "image": "Dose-page image (OCR)",
       "camera": "Camera photo (OCR)"}


def _queue_image(conn, data, via):
    try:
        with st.spinner("Reading the text on the image..."):
            added = intake.from_image(conn, data, via)
    except ImportError:
        st.error("The OCR package is not installed. Run: pip install -r requirements-ocr.txt (Python 3.12).")
    except Exception as e:
        st.error(f"Could not read this image: {e}")
    else:
        if added:
            st.session_state["intake_msg"] = "Image read. Check it under 'To confirm'."
            st.rerun()
        st.warning("This image is already queued or saved.")


def _review(conn, user, show_alerts):
    items = intake.pending(conn)
    if not items:
        st.info("Nothing is waiting. New dose data appears here before it is saved.")
        return
    by_id = {i["id"]: i for i in items}
    iid = st.selectbox("Waiting items", list(by_id), key="in_item",
                       format_func=lambda i: f"#{i}  {VIA[by_id[i]['via']]}  received {by_id[i]['received']}")
    item = by_id[iid]
    d = json.loads(item["payload"])
    if item["image"]:
        st.image(item["image"], caption="Compare every value with this image", width=600)
    for n in d.get("notes", []):
        st.warning(n)

    photo = item["via"] in ("image", "camera")
    unk = st.checkbox("The patient cannot be identified now: save under a temporary ID (merge later in Corrections)",
                      key=f"in_unk_{iid}")
    pid = "" if unk else st.text_input("Patient ID", d.get("patient_id") or "", key=f"in_pid_{iid}").strip()
    p = dc.get_patient(conn, pid) if pid else None
    new_ok = False
    if photo and d.get("patient_id") and pid and pid.lower() != str(d["patient_id"]).strip().lower():
        st.error(f"The picture shows patient ID {d['patient_id']}, but the ID below is {pid}. "
                 "Saving is blocked. If the picture was misread, reject this item and enter the exam by hand.")
    if p and p["merged_into"]:
        st.error(f"{pid} was merged into {p['merged_into']}. Use that ID.")
        p = None
    elif p:
        a = dc.age_years(p["dob"])
        st.success(f"Matches: {p['patient_id']} | age {f'{a:.0f}' if a is not None else '?'} | {p['sex'] or '?'}")
    elif pid:
        st.warning("No patient has this ID. Check it carefully.")
        new_ok = st.checkbox("This is a new patient: create the record", key=f"in_new_{iid}")

    with st.form(f"in_form_{iid}"):
        stamp = d.get("exam_datetime")
        when = dt.datetime.strptime(stamp, dc.TS_FMT) if stamp else dt.datetime.now()
        c1, c2, c3, c4 = st.columns(4)
        date = c1.date_input("Exam date", when.date())
        time = c2.time_input("Time", when.time().replace(second=0, microsecond=0))
        modality = c3.selectbox("Modality", dc.MODALITIES, index=dc.MODALITIES.index(d["modality"])
                                if d.get("modality") in dc.MODALITIES else None)
        region = c4.selectbox("Body region", dc.REGIONS, index=dc.REGIONS.index(d["region"])
                              if d.get("region") in dc.REGIONS else None)
        machine = st.text_input("Machine / room", d.get("machine") or "")
        exam_type = st.selectbox("Exam type (for the UK reference level)", ndrl.EXAM_TYPES, index=None,
                                placeholder="Not listed: no comparison", key=f"in_type_{iid}")
        labels = ("CTDIvol (mGy)", "DLP (mGy.cm)", "DAP (Gy.cm2)", "Air kerma (mGy)", "Fluoro time (min)")
        vals = {}
        for col, key, label in zip(st.columns(5), intake.DOSE_KEYS, labels):
            vals[key] = col.number_input(label, 0.0, value=float(d.get(key) or 0.0), format="%.3f")
        retype = ""
        if photo and not unk:
            retype = st.text_input("Type the patient ID again (photo-read entries need this)", key=f"in_re_{iid}").strip()
        checked = st.checkbox("I checked the patient and the values")
        save = st.form_submit_button("Confirm and save", type="primary")
        reject = st.form_submit_button("Reject")

    if reject:
        intake.close_item(conn, iid, "rejected")
        dc.audit(conn, user, "intake_reject", f"item {iid}")
        st.rerun()
    if not save:
        return
    if not (checked and (pid or unk) and modality and region and any(vals.values()) and (unk or p or new_ok)):
        st.error("Need: patient, modality, body region, at least one dose value, and the check box ticked.")
        return
    if photo and not unk:
        if retype.lower() != pid.lower():
            st.error("The two patient IDs do not match. Type the ID again exactly.")
            return
        if d.get("patient_id") and pid.lower() != str(d["patient_id"]).strip().lower():
            st.error(f"The picture shows patient ID {d['patient_id']}, not {pid}. Nothing was saved.")
            return
    if exam_type and ndrl.TYPE_MODALITY[exam_type] != modality:
        st.error("The exam type does not belong to this modality.")
        return
    if unk:
        pid = dc.add_unidentified_patient(conn, user, d.get("sex") or "")
    elif not p:
        dc.add_patient(conn, pid, "", d.get("dob") or "", d.get("sex") or "", d.get("weight_kg"), user=user)
    exam = dict(exam_datetime=dt.datetime.combine(date, time), modality=modality, body_region=region,
                machine=machine, exam_type=exam_type, operator=user, source=item["via"], source_uid=item["uid"], **vals)
    try:
        eid, eff, alerts = dc.add_exam(conn, pid, exam, user=user)
    except ValueError as e:
        st.error(str(e))
        return
    intake.close_item(conn, iid, "saved")
    st.session_state["intake_msg"] = f"Saved exam #{eid} for {pid}."
    st.session_state["intake_alerts"] = alerts
    st.rerun()


def render(conn, user, show_alerts):
    intake.init(conn)
    st.header("Data intake")
    st.caption("Collect from the machine, then a person confirms. Manual entry (last resort) is 'Record a new exam' on Patient lookup.")
    if msg := st.session_state.pop("intake_msg", None):
        st.success(msg)
    if alerts := st.session_state.pop("intake_alerts", None):
        show_alerts(alerts)
    t0, t1, t2, t3 = st.tabs([f"To confirm ({len(intake.pending(conn))})", "1. DICOM", "2. Dose-page image",
                              "3. Camera"])
    with t0:
        _review(conn, user, show_alerts)
    with t1:
        st.subheader("From the Orthanc server")
        st.caption("The server address is set by the administrator in Settings. Confirm who you are to fetch.")
        with st.form("orthanc", clear_on_submit=True):
            c1, c2 = st.columns(2)
            who = c1.text_input("Your ID")
            pw = c2.text_input("Your password", type="password")
            go = st.form_submit_button("Fetch new dose data")
        if go:
            try:
                n = intake.fetch_as(conn, user, who, pw)
            except (PermissionError, ValueError) as e:
                st.error(str(e))
            except Exception as e:
                st.error(f"Could not reach Orthanc: {e}")
            else:
                st.session_state["intake_msg"] = (f"Orthanc: {n['queued']} queued, {n['combined']} added to a waiting exam, "
                                                  f"{n['duplicate']} already known, "
                                                  f"{n['no dose']} without dose totals, {n['unreadable']} unreadable.")
                st.rerun()
        st.subheader("Or upload a DICOM file")
        up = st.file_uploader("DICOM file", type=["dcm", "dicom"])
        if up is not None and st.button("Read file"):
            try:
                up.seek(0)
                result = intake.from_dicom(conn, up)
            except Exception as e:
                st.error(f"Could not read this file as DICOM: {e}")
            else:
                if result in ("queued", "combined"):
                    st.session_state["intake_msg"] = ("Added to a waiting exam of the same study." if result == "combined"
                                                      else "File read. Check it under 'To confirm'.")
                    st.rerun()
                st.warning("Already queued or saved." if result == "duplicate" else "No dose totals in this file.")
    with t2:
        img = st.file_uploader("Screenshot or scan of the dose summary page", type=["png", "jpg", "jpeg", "bmp"])
        if img is not None and st.button("Read the image"):
            _queue_image(conn, img.getvalue(), "image")
    with t3:
        st.caption("Works on the computer running the app. Hold the camera square to the screen and avoid glare.")
        if st.toggle("Turn the camera on"):
            shot = st.camera_input("Photograph the dose summary page")
            if shot is not None and st.button("Read the photo"):
                _queue_image(conn, shot.getvalue(), "camera")


def settings_tab(conn, user):
    """Shown on the Settings page to the administrator only."""
    c = intake.get_config(conn)
    st.caption("Set once. Staff then fetch with only their own ID and password.")
    import os
    if os.environ.get("ORTHANC_PASSWORD"):
        st.info("The Orthanc password is supplied by the ORTHANC_PASSWORD environment variable and is not stored in the database.")
    else:
        st.caption("Safer option: set the ORTHANC_PASSWORD environment variable before starting the app, "
                   "and the password is not saved in the database.")
    with st.form("orthanc_cfg"):
        url = st.text_input("Orthanc address", c["url"], placeholder="http://localhost:8042")
        ou = st.text_input("Orthanc username (if the server has one)", c["user"])
        pw = st.text_input("Orthanc password", type="password",
                           placeholder="saved - leave blank to keep it" if c["password"] else "")
        if st.form_submit_button("Save connection"):
            try:
                intake.save_config(conn, user, url, ou, pw)
            except ValueError as e:
                st.error(str(e))
            else:
                st.success("Connection saved.")

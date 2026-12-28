"""Checks for data intake.  Run:  python test_intake.py   (uses an in-memory database)"""
import io
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for _d in ("core", "intake", "accounts"):
    sys.path.insert(0, str(ROOT / _d))

import dose_core as dc
import intake


def fresh():
    conn = dc.connect(":memory:")
    dc.init_db(conn)
    intake.init(conn)
    return conn


def dose_page():
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (1400, 600), "white")
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype("arial.ttf", 34)
    for x, y, text in ((60, 40, "Patient ID: P0007"), (60, 140, "Series"), (400, 140, "CTDIvol"),
                       (700, 140, "DLP"), (60, 210, "2"), (400, 210, "11.15"), (700, 210, "517.0"),
                       (60, 320, "Total DLP: 517.0 mGy-cm")):
        d.text((x, y), text, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def dicom_bytes():
    import pydicom
    from pydicom.dataset import Dataset, FileMetaDataset
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = pydicom.uid.ExplicitVRLittleEndian
    ds.file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.1.1"
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID = "1.2.3.9"
    ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID
    ds.PatientID, ds.Modality, ds.BodyPartExamined = "P0007", "DX", "CHEST"
    ds.ImageAndFluoroscopyAreaDoseProduct = "1.5"
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def study_file(uid, modality, sop_class, **extra):
    from pydicom.dataset import Dataset, FileMetaDataset
    import pydicom
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = pydicom.uid.ExplicitVRLittleEndian
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID = sop_class
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID = uid
    ds.PatientID, ds.Modality, ds.StudyInstanceUID = "P0007", modality, "1.2.3.100"
    for k, v in extra.items():
        setattr(ds, k, v)
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    buf.seek(0)
    return buf


class Intake(unittest.TestCase):
    def test_xray_images_of_one_study_become_one_exam(self):
        conn = fresh()

        def image(uid, when, dap):
            return study_file(uid, "DX", "1.2.840.10008.5.1.4.1.1.1.1", BodyPartExamined="CHEST",
                              AcquisitionTime=when, ImageAndFluoroscopyAreaDoseProduct=dap)
        self.assertEqual(intake.from_dicom(conn, image("1.1", "101500", "1.0")), "queued")
        self.assertEqual(intake.from_dicom(conn, image("1.2", "101600", "2.0")), "combined")
        self.assertEqual(intake.from_dicom(conn, image("1.3", "101600", "2.0")), "combined")   # same exposure
        self.assertEqual(intake.from_dicom(conn, image("1.2", "101600", "2.0")), "duplicate")
        self.assertEqual(len(intake.pending(conn)), 1)
        self.assertAlmostEqual(json.loads(intake.pending(conn)[0]["payload"])["dap_gycm2"], 0.3)

    def test_stored_dose_page_is_read_by_ocr(self):
        from PIL import Image
        conn = fresh()
        img = Image.open(io.BytesIO(dose_page())).convert("L")
        page = study_file("2.1", "CT", "1.2.840.10008.5.1.4.1.1.7", Rows=img.height, Columns=img.width,
                          SamplesPerPixel=1, PhotometricInterpretation="MONOCHROME2", BitsAllocated=8,
                          BitsStored=8, HighBit=7, PixelRepresentation=0, PixelData=img.tobytes())
        self.assertEqual(intake.from_dicom(conn, page), "queued")
        item = intake.pending(conn)[0]
        self.assertEqual(json.loads(item["payload"])["dlp_mgycm"], 517.0)
        self.assertTrue(item["image"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0], 0)

    def test_ocr_reads_a_dose_page_and_waits_for_confirmation(self):
        conn = fresh()
        self.assertTrue(intake.from_image(conn, dose_page()))
        d = json.loads(intake.pending(conn)[0]["payload"])
        self.assertEqual((d["patient_id"], d["dlp_mgycm"], d["ctdivol_mgy"]), ("P0007", 517.0, 11.15))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0], 0)

    def test_unknown_dap_unit_is_not_guessed(self):
        out, notes = intake.parse_dose_boxes([("DAP: 12.5 xyz", 10, 10, 20)])
        self.assertNotIn("dap_gycm2", out)
        self.assertTrue(notes)
        out, _ = intake.parse_dose_boxes([("DAP 150 uGy.m2", 10, 10, 20)])
        self.assertAlmostEqual(out["dap_gycm2"], 1.5)

    def test_orthanc_pull(self):
        raw = dicom_bytes()

        class Fake(BaseHTTPRequestHandler):     # stands in for Orthanc's REST API
            def do_GET(self):
                if "/changes" in self.path:
                    new = "since=0&" in self.path
                    body = json.dumps({"Changes": [{"ChangeType": "NewInstance", "ID": "a"}] if new else [],
                                       "Done": True, "Last": 1}).encode()
                else:
                    body = raw
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            conn, url = fresh(), f"http://127.0.0.1:{server.server_port}"
            self.assertEqual(intake.pull_orthanc(conn, url)["queued"], 1)
            self.assertEqual(intake.pull_orthanc(conn, url)["queued"], 0)
        finally:
            server.shutdown()

    def test_fetch_needs_own_password_and_saved_address(self):
        import auth
        conn = fresh()
        auth.init(conn)
        auth.create_user(conn, "t", "doctor1", "Dr Test", "Radiologist", "Verify-pass-123")
        for who, pw in (("someone", "Verify-pass-123"), ("doctor1", "wrong")):
            with self.assertRaises(PermissionError):
                intake.fetch_as(conn, "doctor1", who, pw)
        with self.assertRaises(ValueError):                      # no address saved yet
            intake.fetch_as(conn, "doctor1", "doctor1", "Verify-pass-123")
        intake.save_config(conn, "t", "http://a:8042", "o", "secret")
        intake.save_config(conn, "t", "http://a:8042", "o", "")
        self.assertEqual(intake.get_config(conn)["password"], "secret")
        intake.save_config(conn, "t", "http://b:8042", "o", "")   # new address: old password is dropped
        self.assertEqual(intake.get_config(conn)["password"], "")

    def test_names_are_not_stored(self):
        conn = fresh()
        dc.add_patient(conn, "P9", "Some Name", "1980-01-01", "F")
        self.assertEqual(dc.get_patient(conn, "P9")["name"], "")
        conn.execute("UPDATE patients SET name='Old Name'")
        dc.init_db(conn)
        self.assertEqual(dc.get_patient(conn, "P9")["name"], "")

    def test_photo_id_mismatch_blocks_saving(self):
        from streamlit.testing.v1 import AppTest
        script = f'''
import sys
sys.path[:0] = [r"{ROOT / "core"}", r"{ROOT / "intake"}", r"{ROOT / "accounts"}"]
import streamlit as st, dose_core as dc, intake, intake_view
@st.cache_resource
def db():
    c = dc.connect(":memory:"); dc.init_db(c); intake.init(c)
    dc.add_patient(c, "P2", "", "1980-01-01", "M")
    intake.add_item(c, "image", {{"patient_id": "P1", "modality": "CT", "region": "Abdomen", "dlp_mgycm": 500}}, "m1")
    return c
intake_view.render(db(), "t", lambda a: None)
'''
        at = AppTest.from_string(script, default_timeout=60).run()
        box = lambda start: next(x for x in at.text_input if x.label.startswith(start))
        box("Patient ID").set_value("P2").run()
        box("Type the patient ID again").set_value("P2")
        next(c for c in at.checkbox if c.label.startswith("I checked the patient and")).check()
        next(b for b in at.button if b.label == "Confirm and save").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(any("Nothing was saved" in e.value for e in at.error))
        self.assertFalse(any("Saved exam" in s.value for s in at.success))

    def test_page_saves_only_after_the_check_box(self):
        from streamlit.testing.v1 import AppTest
        script = f'''
import sys
sys.path[:0] = [r"{ROOT / "core"}", r"{ROOT / "intake"}"]
import streamlit as st, dose_core as dc, intake, intake_view
@st.cache_resource
def db():
    c = dc.connect(":memory:"); dc.init_db(c); intake.init(c)
    dc.add_patient(c, "P1", "Test", "1980-01-01", "M")
    intake.add_item(c, "image", {{"patient_id": "P1", "modality": "CT", "region": "Abdomen", "dlp_mgycm": 500}}, "u1")
    return c
intake_view.render(db(), "t", lambda a: None)
'''
        at = AppTest.from_string(script, default_timeout=60).run()
        next(b for b in at.button if b.label == "Confirm and save").click().run()
        self.assertTrue(at.error)
        next(t for t in at.text_input if "again" in t.label).set_value("P1")      # photo-read entries: retype the ID
        next(c for c in at.checkbox if c.label.startswith("I checked")).check()
        next(b for b in at.button if b.label == "Confirm and save").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(any("Saved exam" in s.value for s in at.success))


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Checks for the dose maths, the DICOM reader and the pages.  Run:  python test_app.py
Uses temporary databases only; your dose_tracker.db is not touched."""
import datetime as dt
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for _d in ("core", "accounts", "patients", "dose_limits", "reporting", "settings", "dashboard", "patient_info"):
    sys.path.insert(0, str(ROOT / _d))

import dose_core as dc
import dose_card


def fresh():
    conn = dc.connect(":memory:")
    dc.init_db(conn)
    return conn


class DoseMaths(unittest.TestCase):
    def test_matches_published_tuth_effective_doses(self):
        # Shah 2020: DLP 923.52 / 229.32 / 517.02 -> 1.93 / 3.20 / 7.75 mSv
        for region, dlp, msv in (("Head", 923.52, 1.93), ("Chest", 229.32, 3.20), ("Abdomen", 517.02, 7.75)):
            self.assertAlmostEqual(dc.estimate_effective_dose("CT", region, dlp=dlp), msv, delta=0.02)

    def test_child_head_ct_uses_age_factor(self):
        conn = fresh()
        now = dt.datetime.now()
        dob = (now - dt.timedelta(days=int(5 * 365.25))).date().isoformat()
        dc.add_patient(conn, "C1", dob=dob)
        dc.add_exam(conn, "C1", dict(exam_datetime=now, modality="CT", body_region="Head", dlp_mgycm=500))
        self.assertAlmostEqual(dc.cumulative_msv(conn, "C1", now, 365), 500 * 0.0040, delta=0.05)

    def test_skin_follow_up(self):
        conn = fresh()
        dc.add_patient(conn, "A1", dob="1970-01-01")
        _, _, alerts = dc.add_exam(conn, "A1", dict(modality="Interventional", body_region="Chest",
                                                    air_kerma_mgy=5200, dap_gycm2=200))
        self.assertTrue(any("SKIN FOLLOW-UP" in m for _, m in alerts))

    def test_same_file_cannot_be_counted_twice(self):
        conn = fresh()
        dc.add_patient(conn, "A1")
        exam = dict(modality="CT", body_region="Chest", dlp_mgycm=300, source_uid="1.2.3")
        dc.add_exam(conn, "A1", exam)
        with self.assertRaises(ValueError):
            dc.add_exam(conn, "A1", exam)

    def test_dicom_dap_unit_is_dgy_cm2(self):
        import pydicom
        from pydicom.dataset import Dataset, FileMetaDataset
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.TransferSyntaxUID = pydicom.uid.ExplicitVRLittleEndian
        ds.file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.1.1"
        ds.file_meta.MediaStorageSOPInstanceUID = "1.2.3.4"
        ds.PatientID, ds.Modality, ds.BodyPartExamined = "A1", "DX", "CHEST"
        ds.ImageAndFluoroscopyAreaDoseProduct = "1.5"
        ds.Exposure = 4
        buf = io.BytesIO()
        ds.save_as(buf, enforce_file_format=True)
        buf.seek(0)
        info = dc.parse_dicom_dose(buf)
        self.assertAlmostEqual(info["found"]["dap_gycm2"], 0.15)
        self.assertEqual((info["region"], info["found"]["mas"]), ("Chest", 4.0))

    def test_uk_reference_levels(self):
        import ndrl
        self.assertEqual(ndrl.ref_key(ndrl.CHILD_HEAD, 7, 22), ndrl.CHILD_HEAD + " 5-<10 y")
        self.assertEqual(ndrl.ref_key(ndrl.CHILD_CHEST, 5, 18), ndrl.CHILD_CHEST + " 15-<30 kg")
        self.assertIsNone(ndrl.ref_key("CT chest: lung cancer", 7, 22))   # adult level, child patient
        self.assertIsNone(ndrl.ref_key(None, 40, 70))
        conn = fresh()
        self.assertEqual(dc.get_ref(conn, "CT", "CT chest: lung cancer", "dlp_mgycm"), 290)
        dc.add_patient(conn, "A1", dob="1970-01-01")
        _, _, alerts = dc.add_exam(conn, "A1", dict(modality="CT", body_region="Chest", dlp_mgycm=300,
                                                    exam_type="CT chest: lung cancer"))
        self.assertEqual([lvl for lvl, m in alerts if "UK reference level" in m], [])
        _, _, alerts = dc.add_exam(conn, "A1", dict(modality="CT", body_region="Chest", dlp_mgycm=500,
                                                    exam_type="CT chest: lung cancer"))
        self.assertEqual([lvl for lvl, m in alerts if "UK reference level" in m], ["warning"])

    def test_patient_account_is_tied_to_one_record(self):
        import auth
        conn = fresh()
        auth.init(conn)
        dc.add_patient(conn, "A1")
        auth.create_user(conn, "setup", "admin1", "Admin", "Administrator", "Verify-pass-123")
        with self.assertRaises(ValueError):
            auth.create_user(conn, "admin1", "pat1", "Pat", "Patient", "Verify-pass-123", patient_id="NOPE")
        auth.create_user(conn, "admin1", "pat1", "Pat", "Patient", "Verify-pass-123", patient_id="A1")
        self.assertEqual(auth.get_user(conn, "pat1")["patient_id"], "A1")
        self.assertFalse(any(auth.can("Patient", cap) for cap in auth.CAPS))
        with self.assertRaises(ValueError):
            auth.update_user(conn, "admin1", "pat1", role="Radiologist")

    def test_security_rules(self):
        import datetime as dt
        import auth
        import reports
        conn = fresh()
        auth.init(conn)
        reports.init(conn)
        auth.create_user(conn, "setup", "boss", "Boss", "Administrator", "Verify-pass-123")
        auth.create_user(conn, "boss", "tech", "Tech", "Technologist", "Verify-pass-123")
        with self.assertRaises(PermissionError):
            auth.reset_password(conn, "tech", "boss", "Another-pass-123")
        messages = {auth.authenticate(conn, "tech", "wrong")[1] for _ in range(7)}
        messages.add(auth.authenticate(conn, "nobody", "wrong")[1])
        self.assertEqual(messages, {auth.LOGIN_FAILED})
        state = {"username": "boss", "last_seen": dt.datetime.now(), "salt": auth.get_user(conn, "boss")["salt"]}
        self.assertIsNotNone(auth.session_valid(conn, state)[0])
        auth.reset_password(conn, "boss", "boss", "Another-pass-123")
        self.assertIsNone(auth.session_valid(conn, state)[0])
        self.assertEqual(reports.search(conn, "%"), [])
        self.assertEqual(reports.search(conn, "9" * 30), [])
        self.assertEqual(dc.csv_safe(__import__("pandas").DataFrame({"a": ["=1+1"]}))["a"][0], "'=1+1")

    def test_patient_handout(self):
        html = dose_card.handout_html("नेपाली", "P1", ["x"], 7.0, 0.0004)
        self.assertIn("विकिरण", html)
        self.assertEqual(dose_card.background_time(2.4, "English"), "12 months")


if __name__ == "__main__":
    unittest.main(verbosity=2)

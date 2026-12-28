# ☢️ Patient Radiation Dose Tracker

**How much radiation has this patient received?** A prototype that helps a hospital radiology department record, check and explain the answer.

![Python](https://img.shields.io/badge/Python-3.12-blue) ![Streamlit](https://img.shields.io/badge/Interface-Streamlit-red) ![SQLite](https://img.shields.io/badge/Database-SQLite-lightgrey) ![Status](https://img.shields.io/badge/Status-Prototype-orange)

Built for the IOE-IOM hackathon, Problem Statement 06 (Radiology, Maharajgunj Medical Campus, IOM, TUTH).

> [!WARNING]
> **Demo data only. Not a medical device.** Every patient, exam and dose in this repository is invented.
> Dose conversion factors and department maximums are placeholders that a medical physicist must confirm.
> Do not enter real patient data.

## ✨ Features

| Feature | What it does |
|---|---|
| 🔎 **Patient lookup** | Exam history, estimated total dose, pre-exam check, new exam entry |
| 🧾 **My radiation dose** | Plain-language summary in English and Nepali, printable report and PDF |
| 📥 **Data intake** | Collects dose data from DICOM, images or camera, then a person confirms it |
| 🚨 **Alerts** | Reference level, repeat exam, total dose, pregnancy, child and skin-dose follow-up |
| 🛠️ **Corrections** | Second-person verification, cancelling wrong exams, merging unidentified patients |
| 📊 **Dashboard** | Department doses against reference levels, machines and trends |
| 📄 **Reports** | Staff dose reports that can be finalised, locked and exported as PDF |
| ⚙️ **Settings** | Reference levels, alert rules, Orthanc connection, audit log and backup |

## 📡 How dose data gets in

1. **DICOM dose report** from modern machines, through an Orthanc server or a file upload
2. **Dose-summary image** from older machines, read by offline OCR
3. **Camera photo** of the dose screen, read by OCR
4. **Manual entry**, which needs a reason and verification by a second person

Data read automatically waits in a queue until a person confirms the patient and the values.

## 🏗️ Tech stack

- **Language:** Python
- **Interface:** Streamlit
- **Database:** SQLite
- **DICOM:** pydicom, with Orthanc as the optional DICOM server
- **Data and reports:** pandas, NumPy, ReportLab
- **OCR (optional):** RapidOCR, runs offline

## 👥 User roles

| Role | What they can do |
|---|---|
| 🩻 **Technologist** | Record exams, confirm incoming data, run pre-exam checks, verify others' entries, view the dashboard |
| 🩺 **Radiologist** | All of the above, plus set reference levels and patient dose caps, finalise reports, cancel exams, merge records |
| ⚛️ **Medical physicist** | Same as Radiologist, plus edit alert rules and view the audit log |
| 🔐 **Administrator** | Same as Medical physicist, plus manage users, the Orthanc connection and system settings |
| 🙋 **Patient** | See only their own dose record |

## 🚀 Quick start

```bash
pip install -r requirements.txt
python seed_demo.py     # creates demo data: 50 fake patients, about 250 exams (resets the database)
streamlit run app.py    # opens at http://localhost:8501
```

**Windows:** double-click `run_app.bat`. Use `reset_demo.bat` to rebuild the demo data.

**Optional OCR** (Python 3.12 or older):

```bash
pip install -r requirements-ocr.txt
```

**Tests:**

```bash
python test_app.py      # dose calculations, DICOM reader, alerts
python test_intake.py   # intake queue and OCR
```

## 📁 Project structure

```text
app.py            Pages, sidebar and access checks
core/             Database, dose calculations, alerts, reference levels
intake/           Orthanc, DICOM, OCR and the confirmation queue
patient_info/     Patient dose page and printable report
patients/         Corrections and patient records
dashboard/        Department dashboard
reporting/        Staff reports
accounts/         Sign-in and roles
settings/         Settings page
dose_limits/      Dose limits
```

## ⚠️ Known limits

- The DICOM reader is tested on synthetic files only. OCR, Orthanc and camera capture are not tested on real equipment.
- Effective dose is a population estimate, not a personal risk figure.
- Reference levels are UK values used for comparison until Nepal has its own. They are not dose limits.
- Child adjustment is limited, and the Nepali wording needs review by a medical speaker.
- No HTTPS or database encryption. Set the `ORTHANC_PASSWORD` environment variable to keep that password out of the database.
- SQLite suits one department. A hospital-wide system would move to PostgreSQL.
- Refreshing the browser signs you out.

See `ASSUMPTIONS_AND_LIMITS.md` for more detail and `DEMO_SCRIPT.md` for the demo steps.

## 📚 Data sources and credits

UK National Diagnostic Reference Levels, GOV.UK (UKHSA), page dated 11 December 2025. Contains public sector information licensed under the Open Government Licence v3.0.

Other methods: ICRP 135, AAPM 204/220, AAPM 96, BEIR VII, and NCRP 168 and IAEA skin-dose follow-up levels.

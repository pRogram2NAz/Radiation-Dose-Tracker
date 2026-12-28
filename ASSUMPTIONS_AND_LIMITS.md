# Assumptions and limits

- Prototype with invented data. Not a medical device.
- Reference levels are UK national levels (11 December 2025), not Nepali. They guide optimisation; they are not
  patient dose limits. Compared only when an exam type is recorded and fits the patient's age or weight.
- A single exam is flagged at 1.5 x the level (changeable). The dashboard compares medians (at least 10 exams).
- Department maximums (30 mSv per exam, 100 mSv cumulative) and dose conversion factors are placeholders.
- Effective dose and lifetime risk are population estimates, not a personal prediction.
- Child adjustment is limited; child CT chest bands use current weight.
- OCR is not validated on real dose screens; DICOM import is tested on synthetic files only; Orthanc and camera
  capture are not tested against real equipment.
- No HTTPS or database encryption. The Orthanc password is stored unencrypted.
- SQLite suits a small department; a hospital deployment would need a server database and hospital sign-in.
- No link to hospital registration yet. A browser refresh signs the user out.

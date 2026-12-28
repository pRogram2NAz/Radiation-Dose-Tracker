"""UK National Diagnostic Reference Levels (NDRLs), used here for comparison only.

SOURCE: UKHSA, "National Diagnostic Reference Levels (NDRLs) from 11 December 2025", GOV.UK
https://www.gov.uk/government/publications/diagnostic-radiology-national-diagnostic-reference-levels-ndrls/ndrl
Contains public sector information licensed under the Open Government Licence v3.0.
These are not Nepali levels and not patient dose limits.
Not included: per-projection radiography, paediatric fluoroscopy, dental, mammography, PET/SPECT and radiotherapy.
"""
PUBLISHED = "11 December 2025"
CHILD_HEAD = "CT head: trauma (child)"
CHILD_CHEST = "CT chest: query cancer (child)"
ADULT_STROKE = "CT head: acute stroke"

# name: (modality, CTDIvol mGy, DLP mGy.cm)
_CT = {
    ADULT_STROKE: (47, 790), "CT sinuses: sinus disease": (12, 160), "CT cervical spine: fracture": (16, 400),
    "CT neck-chest-abdomen-pelvis: cancer": (None, 850), "CT chest: lung cancer": (8.5, 290),
    "CT chest and abdomen: lung cancer": (None, 470), "CT chest high resolution: interstitial lung disease": (8, 300),
    "CT chest-abdomen-pelvis: cancer": (None, 660), "CT pulmonary angiography: pulmonary embolism": (9.1, 310),
    "CT abdomen-pelvis: abscess": (10, 530), "CT virtual colonoscopy: polyps or tumour": (None, 690),
    "CT kidneys-ureters-bladder: stones or colic": (6.3, 290), "CT urogram: tumour, stones or colic": (None, 890),
    "CT coronary angiography: prospective, no padding": (None, 170),
    "CT coronary angiography: prospective, padded": (None, 280),
    "CT coronary angiography: retrospective, gated": (None, 380),
}
# upper bound of age (years): (CTDIvol, DLP)
_HEAD_BANDS = [(1, "0-<1 y", 19, 290), (5, "1-<5 y", 24, 420), (10, "5-<10 y", 36, 570), (15, "10-<15 y", 46, 690)]
# upper bound of weight (kg): (CTDIvol, DLP)
_CHEST_BANDS = [(5, "0-<5 kg", 0.44, 8), (15, "5-<15 kg", 0.86, 18), (30, "15-<30 kg", 2.0, 40),
                (50, "30-<50 kg", 2.6, 62), (80, "50-<80 kg", 3.8, 110)]
# DAP (Gy.cm2) per complete adult examination
_DAP = {
    "Radiography": {"X-ray abdomen": 2.0, "X-ray cervical spine": 0.24, "X-ray chest": 0.12,
                    "X-ray facial bones": 0.82, "X-ray foot": 0.049, "X-ray hip (single)": 2.2,
                    "X-ray knee (single)": 0.13, "X-ray lumbar spine": 3.9, "X-ray pelvis": 1.9,
                    "X-ray shoulder": 0.20, "X-ray thoracic spine": 2.0},
    "Fluoroscopy": {"Barium swallow": 5.0, "Water soluble swallow": 5.3, "Barium swallow (video)": 1.2,
                    "Water soluble enema": 8.2, "Hysterosalpingography": 0.55},
    "Interventional": {"ERCP": 6.4, "Tunnelled central venous catheter insertion": 0.65, "Nephrostomy": 1.5,
                       "Nephrostomy tube replacement": 0.52, "Pacemaker insertion (permanent)": 1.7,
                       "PICC line insertion": 0.31, "Radiologically inserted gastrostomy": 1.3,
                       "Ureteric stent": 3.0, "Endovascular aneurysm repair (EVAR)": 160,
                       "Thoracic endovascular aortic repair (TEVAR)": 180, "BEVAR or FEVAR": 270},
}

TYPE_MODALITY = {n: "CT" for n in list(_CT) + [CHILD_HEAD, CHILD_CHEST]}
TYPE_MODALITY.update({n: m for m, d in _DAP.items() for n in d})
EXAM_TYPES = list(TYPE_MODALITY)

DEFAULT_REF = []
for _n, (_c, _d) in _CT.items():
    DEFAULT_REF += ([("CT", _n, "ctdivol_mgy", _c)] if _c else []) + [("CT", _n, "dlp_mgycm", _d)]
for _base, _bands in ((CHILD_HEAD, _HEAD_BANDS), (CHILD_CHEST, _CHEST_BANDS)):
    for _u, _lab, _c, _d in _bands:
        DEFAULT_REF += [("CT", f"{_base} {_lab}", "ctdivol_mgy", _c), ("CT", f"{_base} {_lab}", "dlp_mgycm", _d)]
DEFAULT_REF += [(m, n, "dap_gycm2", v) for m, d in _DAP.items() for n, v in d.items()]
REF_KEYS = list(dict.fromkeys(r[1] for r in DEFAULT_REF))


def ref_key(exam_type, age, weight_kg, child_age=16):
    """Name of the reference row that applies, or None (no comparison). Never guesses the exam type."""
    if not isinstance(exam_type, str) or not exam_type or age is None or age != age:
        return None
    if exam_type == CHILD_HEAD:
        return next((f"{exam_type} {lab}" for u, lab, *_ in _HEAD_BANDS if age < u), None)
    if exam_type == CHILD_CHEST:
        if age >= 18 or not weight_kg or weight_kg != weight_kg:
            return None
        return next((f"{exam_type} {lab}" for u, lab, *_ in _CHEST_BANDS if weight_kg < u), None)
    # adult levels; the UK applies the adult head (stroke) value from age 15
    return exam_type if age >= (15 if exam_type == ADULT_STROKE else child_age) else None

"""
Physics-informed layer for the Patient Radiation Dose Tracker  (RESEARCH PROTOTYPE).

Turns "the number the machine displays" into patient-specific estimates:
  1. Size-specific dose estimate (SSDE) and a body-size adjustment of effective dose
  2. Age- and sex-specific lifetime cancer risk with a Monte Carlo uncertainty range
  3. Physics consistency checks that catch typing errors and unit mistakes

Not a medical device. Every item marked ASSUMED below is a placeholder that a medical
physicist must confirm. Items marked SOURCE were taken from the cited publication.
"""
import math
import numpy as np

SOURCES = [
    "AAPM Report 204 (2011), Size-Specific Dose Estimates (SSDE) in Pediatric and Adult Body CT "
    "Examinations: conversion factor f = a*exp(-b*D) times CTDIvol.",
    "AAPM Report 220 (2014), Use of Water Equivalent Diameter for Calculating Patient Size and "
    "Size-Specific Dose Estimates: coefficients and Table 1 reference phantom sizes.",
    "BEIR VII Phase 2 (NRC 2006), Table 12-6: lifetime attributable risk (LAR) of solid-cancer "
    "incidence per 100,000 exposed to 0.1 Gy, with 95% subjective confidence intervals.",
    "AAPM Report 96 (2008): DLP to effective dose k coefficients, including age-specific values for "
    "head and neck CT.",
]

# SOURCE: AAPM Report 96, k in mSv per mGy.cm at ages 0, 1, 5, 10 years and adult (16 cm phantom).
# Interpolating linearly in age between those points is ASSUMED.
AGE_K = {"Head": [(0, 0.011), (1, 0.0067), (5, 0.0040), (10, 0.0032), (18, 0.0021)],
         "Neck": [(0, 0.017), (1, 0.012), (5, 0.011), (10, 0.0079), (18, 0.0059)]}

# ----------------------------------------------------------------------------------------
# 1. Size-specific dose
# ----------------------------------------------------------------------------------------
# SOURCE: AAPM 204/220 exponential fits, f = a*exp(-b*D), D in cm.
# Checked against the AAPM 204 table end points: 32 cm phantom f(8)=2.76, f(45)=0.71;
# 16 cm phantom f(6)=1.49, f(55)=0.22.
SSDE_FIT = {
    "body": {"a": 3.704369, "b": 0.03671937, "valid": (8.0, 45.0), "phantom": "32 cm"},
    "head": {"a": 1.874799, "b": 0.03871313, "valid": (6.0, 55.0), "phantom": "16 cm"},
}
# SOURCE: AAPM 220 Table 1, medium adult abdomen phantom, water-equivalent diameter (cm).
REF_BODY_DIAMETER = 29.8
# SOURCE: AAPM 220 Table 1 reference phantoms: (age in years, Dw in cm).
_AGE_DW = [(0, 10.2), (1, 13.3), (5, 16.7), (10, 19.1), (15, 22.3)]
# ASSUMED mapping of adult body weight (kg) to the small / medium / large adult phantoms
# (Dw 27.2 / 29.8 / 36.6 cm). Measured diameter from the scout image should always be preferred.
_ADULT_W_DW = [(50, 27.2), (70, 29.8), (100, 36.6)]


def _interp(x, pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return float(np.interp(x, xs, ys))


def estimate_diameter(age_years, weight_kg):
    """Fallback body diameter (cm) when it was not measured. Returns (diameter, description)."""
    adult = _interp(weight_kg if weight_kg else 70.0, _ADULT_W_DW)
    if age_years is None:
        return adult, "estimated: adult, from weight"
    if age_years <= 15:
        return _interp(age_years, _AGE_DW), "estimated: AAPM 220 reference phantom for age"
    if age_years < 18:
        return _interp(age_years, [(15, 22.3), (18, adult)]), "estimated: between age-15 and adult phantom"
    return adult, "estimated: adult, from weight" if weight_kg else "estimated: reference adult"


def ssde_factor(diameter_cm, kind="body"):
    fit = SSDE_FIT[kind]
    lo, hi = fit["valid"]
    return fit["a"] * math.exp(-fit["b"] * diameter_cm), (lo <= diameter_cm <= hi)


def ssde(ctdivol_mgy, diameter_cm, kind="body"):
    """Size-specific dose estimate in mGy = f(D) x CTDIvol (AAPM 204)."""
    f, ok = ssde_factor(diameter_cm, kind)
    return f * ctdivol_mgy, f, ok


def exam_physics(modality, region, ctdivol_mgy, e_std_msv, diameter_cm, age_years, weight_kg):
    """Patient-specific numbers for one exam.

    Effective dose is stored for a standard adult (DLP x k). For body CT it is rescaled by
    f(D)/f(D_ref): a smaller patient absorbs more dose for the same displayed CTDIvol.
    This rescaling is an approximation (ASSUMED), not a published conversion.
    """
    out = {"diameter": None, "diam_source": "", "f": None, "ssde": None, "size_factor": 1.0,
           "e_std": e_std_msv, "e_adj": e_std_msv, "note": ""}
    if modality != "CT":
        out["note"] = "no size adjustment (not CT)"
        return out
    if diameter_cm:
        d, src = float(diameter_cm), "measured"
    else:
        d, src = estimate_diameter(age_years, weight_kg)
    out["diameter"], out["diam_source"] = d, src
    if region in AGE_K:
        # Head / neck: use the age-specific conversion factor, not body size. A body-phantom SSDE
        # does not apply here (head SSDE needs AAPM Report 293, not yet implemented).
        out["diameter"], out["diam_source"] = None, "not used for head/neck"
        if e_std_msv and age_years is not None:
            pts = AGE_K[region]
            out["size_factor"] = _interp(age_years, pts) / pts[-1][1]
            out["e_adj"] = e_std_msv * out["size_factor"]
        out["note"] = "age-specific k factor (AAPM 96)"
        return out
    if ctdivol_mgy:
        s, f, ok = ssde(ctdivol_mgy, d, "body")
        out["ssde"], out["f"] = s, f
        if not ok:
            out["note"] = "diameter outside the validated range of the fit"
    if e_std_msv:
        f_d, _ = ssde_factor(d, "body")
        f_ref, _ = ssde_factor(REF_BODY_DIAMETER, "body")
        out["size_factor"] = f_d / f_ref
        out["e_adj"] = e_std_msv * out["size_factor"]
    return out


# ----------------------------------------------------------------------------------------
# 2. Lifetime attributable risk (LAR) with uncertainty
# ----------------------------------------------------------------------------------------
# SOURCE: BEIR VII Table 12-6, solid cancer incidence per 100,000 persons exposed to 0.1 Gy:
# {age at exposure: (central, 95% lower, 95% upper)}. Leukaemia is NOT included.
BEIR_SOLID_INCIDENCE = {
    "M": {10: (1330, 660, 2660), 30: (600, 290, 1260), 50: (510, 240, 1100)},
    "F": {10: (2530, 1290, 4930), 30: (1000, 500, 2020), 50: (680, 350, 1320)},
}


def _lar_one_sex(age, sex):
    nodes = BEIR_SOLID_INCIDENCE[sex]
    ages = sorted(nodes)
    a = min(max(age, ages[0]), ages[-1])  # below 10: use age-10 value (underestimates);
    #                                       above 50: use age-50 value (overestimates)
    logc = [math.log(nodes[x][0]) for x in ages]
    sig = [math.log(nodes[x][2] / nodes[x][1]) / 3.92 for x in ages]  # lognormal sigma from 95% CI
    central = math.exp(float(np.interp(a, ages, logc)))
    sigma = float(np.interp(a, ages, sig))
    return central, sigma


def lar_per_sv(age, sex):
    """Lifetime attributable solid-cancer risk per Sv (as a fraction) and lognormal sigma.
    Table values are per 100,000 per 0.1 Gy, i.e. x10 per Gy; 1 Gy ~ 1 Sv for X-rays."""
    if sex in ("M", "F"):
        c, s = _lar_one_sex(age, sex)
    else:
        (cm, sm), (cf, sf) = _lar_one_sex(age, "M"), _lar_one_sex(age, "F")
        c, s = (cm + cf) / 2.0, (sm + sf) / 2.0
    return c * 10.0 / 100000.0, s


# ASSUMED uncertainty (lognormal sigma) of the dose estimate itself. Editable.
UNCERTAINTY = {"meter": 0.10,       # dose-display / meter calibration (shared by all exams)
               "conversion": 0.20,  # DLP/DAP to effective dose (independent per exam)
               "size": 0.10}        # patient-size correction (independent per exam)


def lifetime_risk(exposures, n=8000, seed=1, unc=None):
    """exposures: list of dicts with e_msv (effective dose), age (years at exam), sex.
    Returns dict: central, median, p5, p95 (all as fractions), n_exams."""
    unc = {**UNCERTAINTY, **(unc or {})}
    ex = [e for e in exposures if e.get("e_msv") and e.get("age") is not None]
    if not ex:
        return None
    coef = np.array([lar_per_sv(e["age"], e.get("sex"))[0] for e in ex])
    sig = np.array([lar_per_sv(e["age"], e.get("sex"))[1] for e in ex])
    dose = np.array([e["e_msv"] for e in ex]) / 1000.0  # Sv
    central = float(np.sum(dose * coef))
    rng = np.random.default_rng(seed)
    z_meter = rng.standard_normal((n, 1))
    z_model = rng.standard_normal((n, 1))
    z_conv = rng.standard_normal((n, len(ex)))
    z_size = rng.standard_normal((n, len(ex)))
    d = dose * np.exp(unc["meter"] * z_meter + unc["conversion"] * z_conv + unc["size"] * z_size)
    r = (d * coef * np.exp(sig * z_model)).sum(axis=1)
    return {"central": central, "median": float(np.median(r)), "p5": float(np.percentile(r, 5)),
            "p95": float(np.percentile(r, 95)), "n_exams": len(ex)}


# ----------------------------------------------------------------------------------------
# 3. Physics consistency checks on entered data
# ----------------------------------------------------------------------------------------
# DLP = CTDIvol x scanned length, so DLP/CTDIvol must be a plausible length for the region.
# ASSUMED plausible ranges in cm (editable by the physicist).
CT_LENGTH_CM = {"Head": (8, 30), "Neck": (10, 40), "Chest": (20, 55), "Abdomen": (15, 55),
                "Pelvis": (10, 45), "Abdomen-Pelvis": (25, 80), "Spine": (15, 90),
                "Extremity": (5, 100), "Other": (5, 100)}
# DAP = air kerma x field area, so DAP/K is the field area at the reference point (cm^2).
# ASSUMED plausible range.
FIELD_AREA_CM2 = (3.0, 1000.0)


def sanity_checks(modality, region, ctdivol_mgy, dlp_mgycm, dap_gycm2, air_kerma_mgy):
    msgs = []
    if modality == "CT" and ctdivol_mgy and dlp_mgycm:
        length = dlp_mgycm / ctdivol_mgy
        lo, hi = CT_LENGTH_CM.get(region, (5, 100))
        if not lo <= length <= hi:
            msgs.append(("warning",
                         f"DATA CHECK - DLP / CTDIvol implies a scan length of {length:.0f} cm, outside "
                         f"the expected {lo:g}-{hi:g} cm for {region}. Check for a typing or unit error."))
    if modality in ("Fluoroscopy", "Interventional") and dap_gycm2 and air_kerma_mgy:
        area = dap_gycm2 * 1000.0 / air_kerma_mgy
        lo, hi = FIELD_AREA_CM2
        if not lo <= area <= hi:
            msgs.append(("warning",
                         f"DATA CHECK - DAP / air kerma implies a field area of {area:.0f} cm2, outside "
                         f"the expected {lo:g}-{hi:g} cm2. Check units and the entered values."))
    return msgs


# ----------------------------------------------------------------------------------------
# Runtime settings (edited on the Settings page and stored in the database)
# ----------------------------------------------------------------------------------------
def _snapshot():
    d = {"unc_meter": UNCERTAINTY["meter"], "unc_conversion": UNCERTAINTY["conversion"],
         "unc_size": UNCERTAINTY["size"],
         "field_area_min": float(FIELD_AREA_CM2[0]), "field_area_max": float(FIELD_AREA_CM2[1])}
    for region, (lo, hi) in CT_LENGTH_CM.items():
        d[f"len_{region}_min"], d[f"len_{region}_max"] = float(lo), float(hi)
    return d


_BUILTIN = _snapshot()  # the built-in placeholder values, captured before any override


def default_settings():
    return dict(_BUILTIN)


def apply_overrides(s):
    """Apply values from the settings table to the module-level parameters."""
    global FIELD_AREA_CM2
    for k in ("meter", "conversion", "size"):
        if s.get(f"unc_{k}") is not None:
            UNCERTAINTY[k] = float(s[f"unc_{k}"])
    FIELD_AREA_CM2 = (float(s.get("field_area_min", FIELD_AREA_CM2[0])),
                      float(s.get("field_area_max", FIELD_AREA_CM2[1])))
    for r in list(CT_LENGTH_CM):
        CT_LENGTH_CM[r] = (float(s.get(f"len_{r}_min", CT_LENGTH_CM[r][0])),
                           float(s.get(f"len_{r}_max", CT_LENGTH_CM[r][1])))

import os
import re

from patient_policy import get_demo_risk_profile


AGE_BANDS = [
    {"minimum": 76, "points": 24, "factor": "Age above 75"},
    {"minimum": 61, "points": 18, "factor": "Age above 60"},
    {"minimum": 46, "points": 8, "factor": "Age above 45"},
]

CLINICAL_SIGNALS = [
    {
        "label": "Acute cardiac disease",
        "points": 25,
        "patterns": (
            r"\bstemi\b",
            r"st elevation",
            r"acute coronary",
            r"myocardial infarction",
            r"\bprior mi\b",
            r"heart failure",
            r"coronary artery disease",
        ),
    },
    {
        "label": "Recent invasive cardiac procedure",
        "points": 10,
        "patterns": (r"\bpci\b", r"\bstent\b", r"stent placement", r"cardiac catheterization", r"angiography"),
    },
    {
        "label": "Diabetes or poor glycemic control",
        "points": 16,
        "patterns": (
            r"diabetes",
            r"insulin",
            r"metformin",
            r"glipizide",
            r"hba1c",
            r"hypergly",
            r"ketoacidosis",
        ),
    },
    {
        "label": "Respiratory disease",
        "points": 18,
        "patterns": (
            r"\bcopd\b",
            r"asthma",
            r"pneumonia",
            r"wheez",
            r"dyspnea",
            r"breathlessness",
            r"salbutamol",
            r"theophylline",
            r"tiotropium",
            r"nebul",
        ),
    },
    {
        "label": "Kidney or stroke history",
        "points": 12,
        "patterns": (
            r"kidney disease",
            r"renal disease",
            r"\bckd\b",
            r"creatinine",
            r"stroke",
            r"cva",
        ),
    },
    {
        "label": "Hypertension or vascular risk",
        "points": 6,
        "patterns": (
            r"hypertension",
            r"high bp",
            r"blood pressure",
            r"amlodipine",
            r"lisinopril",
            r"metoprolol",
        ),
    },
    {
        "label": "Admission or adherence concern",
        "points": 12,
        "patterns": (
            r"prior admission",
            r"previous admission",
            r"previous hospital admission",
            r"readmitted",
            r"recurrent hospitalization",
            r"non[- ]?compliant",
            r"missed medication",
            r"poor adherence",
        ),
    },
    {
        "label": "Urgent warning signs",
        "points": 12,
        "patterns": (
            r"elevated troponin",
            r"acute kidney injury",
            r"\baki\b",
            r"severe",
            r"emergency",
            r"cyanosis",
            r"oxygen support",
        ),
    },
]

EXPLICIT_RISK_SIGNALS = [
    {
        "level": "HIGH",
        "score": 84,
        "factor": "Document marks patient as high risk",
        "patterns": (
            r"risk stratification\s*[:\-]?\s*high",
            r"risk assessment\s*[:\-]?\s*high",
            r"high risk of readmission",
            r"high discharge risk",
            r"high risk patient",
            r"high risk of readmission within",
        ),
    },
    {
        "level": "MEDIUM",
        "score": 58,
        "factor": "Document marks patient as medium risk",
        "patterns": (
            r"risk stratification\s*[:\-]?\s*medium",
            r"risk assessment\s*[:\-]?\s*medium",
            r"medium risk",
            r"moderate readmission risk",
            r"readmission risk is moderate",
        ),
    },
    {
        "level": "LOW",
        "score": 24,
        "factor": "Document marks patient as low risk",
        "patterns": (
            r"risk stratification\s*[:\-]?\s*low",
            r"risk assessment\s*[:\-]?\s*low",
            r"low risk",
            r"readmission risk is low",
        ),
    },
]

RISK_THRESHOLDS = [
    ("HIGH", 75),
    ("MEDIUM", 45),
    ("LOW", 0),
]


def calculate_risk(extracted_text: str, patient_data: dict) -> tuple[str, int, list[str]]:
    analysis = clinical_ai_risk_assessment(extracted_text, patient_data)
    return analysis["risk_level"], analysis["risk_score"], analysis["risk_factors"]


def calculate_risk_from_inputs(patient_data: dict) -> tuple[str, int, list[str]]:
    text = " ".join(
        str(patient_data.get(field, ""))
        for field in ("name", "disease", "history", "medical_history")
    )
    analysis = clinical_ai_risk_assessment(text, patient_data)
    return analysis["risk_level"], analysis["risk_score"], analysis["risk_factors"]


def clinical_ai_risk_assessment(extracted_text: str, patient_data: dict) -> dict:
    text = normalize_text(extracted_text)
    patient_name = patient_data.get("name", "")
    demo_profile = get_demo_risk_profile(name=patient_name, text=text) if use_demo_risk_profile() else None

    raw_score, risk_factors = score_document_signals(text, patient_data)
    explicit_signal = detect_explicit_risk(text)
    critical_state = has_critical_clinical_state(text, patient_data)
    calibrated_score = calibrate_with_explicit_risk(raw_score, explicit_signal, critical_state)

    if explicit_signal:
        risk_factors.append(explicit_signal["factor"])

    result = {
        "risk_level": level_from_score(calibrated_score),
        "risk_score": calibrated_score,
        "risk_factors": dedupe_factors(risk_factors) or ["AI found no major readmission signals"],
    }

    return apply_demo_profile(demo_profile, result)


def score_document_signals(text: str, patient_data: dict) -> tuple[int, list[str]]:
    score = 0
    factors = []

    age_score, age_factor = score_age(patient_data.get("age", 0))
    score += age_score
    if age_factor:
        factors.append(age_factor)

    for signal in CLINICAL_SIGNALS:
        if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in signal["patterns"]):
            score += signal["points"]
            factors.append(signal["label"])

    parameter_score, parameter_factors = score_clinical_parameters(patient_data)
    score += parameter_score
    factors.extend(parameter_factors)

    return min(score, 100), factors


def score_clinical_parameters(patient_data: dict) -> tuple[int, list[str]]:
    score = 0
    factors = []
    vitals = patient_data.get("vitals") or {}
    labs = patient_data.get("labs") or {}
    medications = patient_data.get("medications") or []
    comorbidities = patient_data.get("comorbidities") or []
    procedures = patient_data.get("procedures") or []
    red_flags = patient_data.get("red_flags") or []
    adherence_concerns = patient_data.get("adherence_concerns") or []
    prior_admissions_count = int_or_zero(patient_data.get("prior_admissions_count", 0))

    score += add_vital_score(vitals, factors)
    score += add_lab_score(labs, factors)

    if prior_admissions_count >= 2:
        score += 14
        factors.append("Multiple prior admissions")
    elif prior_admissions_count == 1:
        score += 8
        factors.append("Prior admission history")

    comorbidity_count = len(comorbidities)
    if comorbidity_count >= 4:
        score += 14
        factors.append("Multiple comorbidities")
    elif comorbidity_count >= 2:
        score += 8
        factors.append("Several comorbidities")
    elif comorbidity_count == 1:
        score += 2
        factors.append("Comorbidity noted")

    medication_count = len(medications)
    if medication_count >= 8:
        score += 6
        factors.append("High medication burden")
    elif medication_count >= 5:
        score += 3
        factors.append("Medication burden")

    if adherence_concerns:
        score += 12
        factors.append("Medication or lifestyle adherence concern")

    if any(re.search(r"stent|pci|catheterization|oxygen|insulin infusion|iv antibiotics", procedure, re.IGNORECASE) for procedure in procedures):
        score += 6
        factors.append("Complex inpatient treatment or procedure")

    if red_flags:
        score += min(len(red_flags) * 3, 15)
        factors.append("Clinical red flags found")

    follow_up_days = int_or_zero(patient_data.get("follow_up_days", 0))
    if 0 < follow_up_days <= 7:
        score += 4
        factors.append("Early follow-up required")

    length_of_stay = int_or_zero(patient_data.get("length_of_stay_days", 0))
    if length_of_stay >= 7:
        score += 6
        factors.append("Long hospital stay")
    elif length_of_stay >= 4:
        score += 3
        factors.append("Multi-day hospital stay")

    return score, factors


def add_vital_score(vitals: dict, factors: list[str]) -> int:
    score = 0
    spo2 = number_or_none(vitals.get("spo2"))
    respiratory_rate = number_or_none(vitals.get("respiratory_rate"))
    systolic_bp = number_or_none(vitals.get("systolic_bp"))
    diastolic_bp = number_or_none(vitals.get("diastolic_bp"))
    heart_rate = number_or_none(vitals.get("heart_rate"))
    temperature = number_or_none(vitals.get("temperature_c"))
    fev1 = number_or_none(vitals.get("fev1_percent"))
    bmi = number_or_none(vitals.get("bmi"))

    if spo2 is not None:
        if spo2 <= 90:
            score += 18
            factors.append("Oxygen saturation 90% or below")
        elif spo2 <= 93:
            score += 8
            factors.append("Borderline oxygen saturation")

    if respiratory_rate is not None:
        if respiratory_rate >= 28:
            score += 10
            factors.append("Marked tachypnea")
        elif respiratory_rate >= 24:
            score += 6
            factors.append("Raised respiratory rate")

    if systolic_bp is not None and diastolic_bp is not None:
        if systolic_bp >= 180 or diastolic_bp >= 110:
            score += 10
            factors.append("Severely elevated blood pressure")
        elif systolic_bp >= 160 or diastolic_bp >= 100:
            score += 6
            factors.append("Elevated blood pressure")

    if heart_rate is not None:
        if heart_rate >= 120:
            score += 8
            factors.append("Marked tachycardia")
        elif heart_rate >= 100:
            score += 4
            factors.append("Tachycardia")

    if temperature is not None and temperature >= 38.5:
        score += 6
        factors.append("Fever")

    if fev1 is not None:
        if fev1 <= 40:
            score += 14
            factors.append("Severe airflow limitation")
        elif fev1 <= 60:
            score += 8
            factors.append("Reduced lung function")

    if bmi is not None and bmi >= 30:
        score += 4
        factors.append("Obesity")

    return score


def add_lab_score(labs: dict, factors: list[str]) -> int:
    score = 0
    glucose = number_or_none(labs.get("glucose_mg_dl"))
    hba1c = number_or_none(labs.get("hba1c_percent"))
    creatinine = number_or_none(labs.get("creatinine_mg_dl"))
    wbc = number_or_none(labs.get("wbc_per_mm3"))
    hemoglobin = number_or_none(labs.get("hemoglobin_g_dl"))
    ph = number_or_none(labs.get("ph"))
    bicarbonate = number_or_none(labs.get("bicarbonate_meq_l"))
    troponin = number_or_none(labs.get("troponin"))

    if glucose is not None:
        if glucose >= 300:
            score += 8
            factors.append("Severe hyperglycemia")
        elif glucose >= 200:
            score += 4
            factors.append("Hyperglycemia")

    if hba1c is not None:
        if hba1c >= 9:
            score += 8
            factors.append("Poor long-term glycemic control")
        elif hba1c >= 8:
            score += 4
            factors.append("Elevated HbA1c")

    if creatinine is not None:
        if creatinine >= 1.8:
            score += 8
            factors.append("Raised creatinine")
        elif creatinine >= 1.4:
            score += 4
            factors.append("Borderline renal dysfunction")

    if wbc is not None and wbc >= 12000:
        score += 5
        factors.append("Leukocytosis")

    if hemoglobin is not None:
        if hemoglobin <= 10:
            score += 4
            factors.append("Significant anemia")
        elif hemoglobin <= 12:
            score += 2
            factors.append("Anemia")

    if ph is not None and ph <= 7.30:
        score += 8
        factors.append("Acidosis")

    if bicarbonate is not None and bicarbonate <= 18:
        score += 4
        factors.append("Low bicarbonate")

    if troponin is not None and troponin > 0.04:
        score += 10
        factors.append("Raised troponin")

    if labs.get("ketones_present"):
        score += 4
        factors.append("Ketones present")

    return score


def score_age(age) -> tuple[int, str]:
    age_value = int_or_zero(age)
    band = next((item for item in AGE_BANDS if age_value >= item["minimum"]), None)
    return (band["points"], band["factor"]) if band else (0, "")


def detect_explicit_risk(text: str) -> dict | None:
    return next(
        (
            {"level": signal["level"], "score": signal["score"], "factor": signal["factor"]}
            for signal in EXPLICIT_RISK_SIGNALS
            if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in signal["patterns"])
        ),
        None,
    )


def calibrate_with_explicit_risk(raw_score: int, explicit_signal: dict | None, critical_state: bool) -> int:
    if not explicit_signal:
        return min(raw_score, 100)

    level = explicit_signal["level"]
    if level == "HIGH":
        return min(max(raw_score, explicit_signal["score"]), 100)

    if level == "MEDIUM":
        score = max(raw_score, explicit_signal["score"])
        return min(score, 78 if critical_state else 68)

    if level == "LOW":
        score = max(raw_score, explicit_signal["score"])
        return min(score, 48 if critical_state else 34)

    return min(raw_score, 100)


def has_critical_clinical_state(text: str, patient_data: dict) -> bool:
    vitals = patient_data.get("vitals") or {}
    labs = patient_data.get("labs") or {}
    spo2 = number_or_none(vitals.get("spo2"))
    fev1 = number_or_none(vitals.get("fev1_percent"))
    troponin = number_or_none(labs.get("troponin"))

    critical_text_patterns = (
        r"\bstemi\b",
        r"st elevation",
        r"acute coronary syndrome",
        r"myocardial infarction",
        r"acute kidney injury",
        r"severe baseline copd",
        r"oxygen concentrator",
        r"sepsis",
        r"ventilator",
        r"icu",
    )
    if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in critical_text_patterns):
        return True

    if spo2 is not None and spo2 <= 90:
        return True

    if fev1 is not None and fev1 <= 40:
        return True

    if troponin is not None and troponin > 0.04:
        return True

    return False


def level_from_score(score: int) -> str:
    return next(level for level, minimum in RISK_THRESHOLDS if score >= minimum)


def apply_demo_profile(profile: dict | None, inferred_result: dict) -> dict:
    if not profile:
        return inferred_result

    factors = dedupe_factors(profile["risk_factors"] + inferred_result["risk_factors"])
    return {
        "risk_level": profile["risk_level"],
        "risk_score": profile["risk_score"],
        "risk_factors": factors,
    }


def dedupe_factors(factors: list[str]) -> list[str]:
    seen = set()
    unique = []
    for factor in factors:
        normalized = factor.strip().lower()
        if normalized and normalized not in seen:
            unique.append(factor)
            seen.add(normalized)
    return unique


def normalize_text(text: str) -> str:
    return " ".join((text or "").replace("\u00a0", " ").split()).lower()


def int_or_zero(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def number_or_none(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def use_demo_risk_profile() -> bool:
    return os.getenv("RECAP_USE_DEMO_RISK_PROFILE", "").lower() in {"1", "true", "yes"}

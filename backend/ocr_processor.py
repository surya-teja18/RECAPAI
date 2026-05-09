import io
import json
import os
import re
import shutil
from datetime import datetime

import fitz
import pytesseract
from PIL import Image, ImageFilter, ImageOps, ImageSequence, ImageStat, UnidentifiedImageError
from pytesseract import TesseractNotFoundError


DISEASE_KEYWORDS = [
    "acute coronary syndrome",
    "diabetes",
    "hypertension",
    "hyperlipidemia",
    "heart disease",
    "cardiac",
    "heart failure",
    "coronary artery disease",
    "copd",
    "asthma",
    "kidney disease",
    "renal disease",
    "stroke",
    "cancer",
    "pneumonia",
    "hyperglycemia",
    "ketoacidosis",
    "anemia",
    "allergic rhinitis",
    "fever",
    "infection",
]

MEDICINE_DISEASE_HINTS = {
    "metformin": "Diabetes",
    "insulin": "Diabetes",
    "glipizide": "Diabetes",
    "aspirin": "Cardiac",
    "clopidogrel": "Cardiac",
    "atorvastatin": "Hyperlipidemia",
    "metoprolol": "Hypertension",
    "lisinopril": "Hypertension",
    "amlodipine": "Hypertension",
    "salbutamol": "Asthma",
    "salmeterol": "Asthma",
    "fluticasone": "Asthma",
    "tiotropium": "COPD",
    "ipratropium": "COPD",
    "theophylline": "COPD",
    "amoxicillin": "Infection",
    "cefotaxime": "Infection",
    "prednisolone": "Inflammatory condition",
}

TEXT_FILE_EXTENSIONS = (".txt", ".csv", ".md", ".log")
IMAGE_FILE_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
)

OCR_CLINICAL_KEYWORDS = (
    "patient",
    "diagnosis",
    "discharge",
    "medication",
    "history",
    "blood pressure",
    "oxygen",
    "follow",
    "risk",
)


def configure_tesseract() -> None:
    if shutil.which("tesseract"):
        return

    common_windows_paths = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]

    for executable_path in common_windows_paths:
        if os.path.exists(executable_path):
            pytesseract.pytesseract.tesseract_cmd = executable_path
            return


def is_tesseract_available() -> bool:
    configure_tesseract()
    configured_path = getattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract")
    return bool(shutil.which(configured_path) or os.path.exists(configured_path))


def run_ocr(image: Image.Image) -> str:
    configure_tesseract()

    if not is_tesseract_available():
        raise RuntimeError(
            "This file needs OCR, but Tesseract is not installed or not available in PATH. "
            "Upload a TXT, JSON, or selectable-text PDF, or install Tesseract for scanned images."
        )

    try:
        prepared_images = preprocess_image_variants(image)
        attempts = [
            "--oem 3 --psm 6",
            "--oem 3 --psm 4",
            "--oem 3 --psm 11",
        ]
        outputs = []
        for prepared_image in prepared_images:
            for config in attempts:
                outputs.append(pytesseract.image_to_string(prepared_image, config=config).strip())
        return clean_ocr_text(max(outputs, key=score_ocr_text, default=""))
    except TesseractNotFoundError as error:
        raise RuntimeError(
            "Tesseract OCR is not installed or not available in PATH. "
            "Install Tesseract and restart the backend."
        ) from error


def preprocess_image(image: Image.Image) -> Image.Image:
    return preprocess_image_variants(image)[0]


def preprocess_image_variants(image: Image.Image) -> list[Image.Image]:
    prepared = ImageOps.exif_transpose(image).convert("L")
    prepared = invert_if_dark_background(prepared)
    prepared = ImageOps.autocontrast(prepared)
    prepared = upscale_for_ocr(prepared)
    denoised = prepared.filter(ImageFilter.MedianFilter(size=3))
    sharpened = denoised.filter(ImageFilter.UnsharpMask(radius=1.2, percent=165, threshold=3))
    thresholded = sharpened.point(lambda pixel: 255 if pixel > 168 else 0)
    soft_thresholded = sharpened.point(lambda pixel: 255 if pixel > 135 else 0)

    return [sharpened, thresholded, soft_thresholded]


def invert_if_dark_background(image: Image.Image) -> Image.Image:
    mean_brightness = ImageStat.Stat(image).mean[0]
    return ImageOps.invert(image) if mean_brightness < 95 else image


def upscale_for_ocr(image: Image.Image) -> Image.Image:
    width, height = image.size
    if max(width, height) < 1800:
        scale = max(2, round(1800 / max(width, height)))
        return image.resize((width * scale, height * scale), Image.Resampling.LANCZOS)
    return image


def score_ocr_text(text: str) -> int:
    cleaned = clean_ocr_text(text)
    if not cleaned:
        return 0

    alpha_count = len(re.findall(r"[A-Za-z]", cleaned))
    digit_count = len(re.findall(r"\d", cleaned))
    keyword_score = sum(1 for keyword in OCR_CLINICAL_KEYWORDS if keyword in cleaned.lower()) * 80
    line_score = min(cleaned.count("\n"), 25) * 8
    return alpha_count + digit_count + keyword_score + line_score


def extract_document_text(filename: str, file_bytes: bytes) -> str:
    lower_name = filename.lower()

    if lower_name.endswith(".pdf") or file_bytes.startswith(b"%PDF"):
        return extract_text_from_pdf(file_bytes)

    if lower_name.endswith(".json"):
        return extract_text_from_json_file(file_bytes)

    if lower_name.endswith(TEXT_FILE_EXTENSIONS):
        return extract_text_from_plain_file(file_bytes)

    if lower_name.endswith(IMAGE_FILE_EXTENSIONS):
        return extract_text_from_image(file_bytes)

    return extract_text_from_unknown_file(file_bytes)


def extract_text_from_unknown_file(file_bytes: bytes) -> str:
    try:
        return extract_text_from_image(file_bytes)
    except RuntimeError:
        pass

    raw_text = decode_text_file(file_bytes)
    stripped_text = raw_text.strip()
    if stripped_text.startswith(("{", "[")):
        try:
            return json_payload_to_text(json.loads(stripped_text))
        except json.JSONDecodeError:
            return stripped_text

    if stripped_text:
        return clean_ocr_text(stripped_text)

    raise RuntimeError(
        "Unsupported or unreadable document. Upload a PDF, image, TXT, JSON, or a text-based clinical file."
    )


def extract_text_from_plain_file(file_bytes: bytes) -> str:
    return decode_text_file(file_bytes)


def extract_text_from_json_file(file_bytes: bytes) -> str:
    raw_text = decode_text_file(file_bytes)

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise RuntimeError("Uploaded JSON file is not valid JSON.") from error

    return json_payload_to_text(payload)


def decode_text_file(file_bytes: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            decoded_text = file_bytes.decode(encoding)
            if is_probably_text(decoded_text):
                return decoded_text
        except UnicodeDecodeError:
            continue

    raise RuntimeError("Uploaded text file could not be decoded.")


def is_probably_text(value: str) -> bool:
    if not value:
        return False

    sample = value[:4000]
    if "\x00" in sample:
        return False

    printable_count = sum(1 for character in sample if character.isprintable() or character in "\r\n\t")
    return printable_count / max(len(sample), 1) > 0.85


def json_payload_to_text(payload) -> str:
    if isinstance(payload, str):
        return payload

    if isinstance(payload, list):
        return "\n".join(json_payload_to_text(item) for item in payload)

    if isinstance(payload, dict):
        lines = []
        preferred_fields = [
            "name",
            "patient_name",
            "age",
            "disease",
            "diagnosis",
            "history",
            "medical_history",
            "prior_admission",
            "discharge_summary",
            "summary",
            "text",
            "content",
        ]

        for field in preferred_fields:
            if field in payload:
                lines.append(format_json_field(field, payload[field]))

        for key, value in payload.items():
            if key not in preferred_fields:
                lines.append(format_json_field(key, value))

        return "\n".join(line for line in lines if line)

    if payload is None:
        return ""

    return str(payload)


def format_json_field(key: str, value) -> str:
    label = key.replace("_", " ").title()
    text_value = json_payload_to_text(value)

    if not text_value:
        return ""

    return f"{label}: {text_value}"


def extract_text_from_image(file_bytes: bytes) -> str:
    try:
        image = Image.open(io.BytesIO(file_bytes))
    except (UnidentifiedImageError, OSError) as error:
        raise RuntimeError("Uploaded file is not a readable image.") from error

    text_parts = []
    for frame in ImageSequence.Iterator(image):
        frame_text = run_ocr(frame.copy())
        if frame_text:
            text_parts.append(frame_text)

    return clean_ocr_text("\n".join(text_parts))


def extract_text_from_pdf(file_bytes: bytes) -> str:
    pdf_document = fitz.open(stream=file_bytes, filetype="pdf")
    text_parts = []
    scanned_pages = 0

    try:
        for page in pdf_document:
            native_text = clean_ocr_text(page.get_text("text"))
            if is_usable_pdf_text(native_text):
                text_parts.append(native_text)
                continue

            scanned_pages += 1
            if not is_tesseract_available():
                continue

            pixmap = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), alpha=False)
            image_bytes = pixmap.tobytes("png")
            image = Image.open(io.BytesIO(image_bytes))
            text_parts.append(run_ocr(image))
    finally:
        pdf_document.close()

    extracted_text = clean_ocr_text("\n".join(part for part in text_parts if part))
    if extracted_text:
        return extracted_text

    if scanned_pages and not is_tesseract_available():
        raise RuntimeError(
            "This PDF looks scanned and needs OCR, but Tesseract is not installed or not available in PATH. "
            "Upload a TXT/JSON version, a selectable-text PDF, or install Tesseract for scanned PDFs."
        )

    raise RuntimeError("No readable text was found in the uploaded PDF.")


def is_usable_pdf_text(text: str) -> bool:
    words = re.findall(r"[A-Za-z]{2,}", text or "")
    if len(words) >= 12:
        return True

    lower_text = (text or "").lower()
    return any(keyword in lower_text for keyword in OCR_CLINICAL_KEYWORDS)


def extract_native_pdf_text(pdf_document) -> str:
    text_parts = []

    for page in pdf_document:
        text_parts.append(page.get_text("text"))

    return clean_ocr_text("\n".join(text_parts))


def clean_ocr_text(text: str) -> str:
    replacements = {
        "\ufeff": "",
        "\u00a0": " ",
        "Â": "",
        "Î¼": "mcg",
        "|": " ",
    }
    cleaned = text or ""
    for source, target in replacements.items():
        cleaned = cleaned.replace(source, target)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def parse_patient_data(text: str) -> dict:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    lower_text = text.lower()
    vitals = extract_vitals(text)
    labs = extract_labs(text)
    comorbidities = extract_comorbidities(text)
    red_flags = extract_red_flags(text, vitals, labs)

    return {
        "name": extract_name(lines, text),
        "age": extract_age(lines, lower_text),
        "gender": extract_gender(text),
        "disease": extract_disease(lower_text),
        "history": extract_history(text),
        "phone": extract_phone(text),
        "medications": extract_medications(lines),
        "admission_date": extract_admission_date(text),
        "discharge_date": extract_discharge_date(text),
        "length_of_stay_days": extract_length_of_stay(text),
        "vitals": vitals,
        "labs": labs,
        "comorbidities": comorbidities,
        "procedures": extract_procedures(text),
        "prior_admissions_count": extract_prior_admissions_count(text),
        "adherence_concerns": extract_adherence_concerns(text),
        "red_flags": red_flags,
        "follow_up_days": extract_follow_up_days(text),
    }


def extract_name(lines: list[str], text: str) -> str:
    label_value = get_next_label_value(lines, ("patient name", "full name"))
    if label_value:
        cleaned_value = clean_person_name(label_value)
        if cleaned_value:
            return cleaned_value

    for line in lines:
        if re.search(r"\b(doctor|physician|consultant|provider|specialization|visit)\b", line, flags=re.IGNORECASE):
            continue

        match = re.search(
            r"(?:patient\s+name|full\s+name|pt\.?\s*name|name)[:\-]?\s*(.+)",
            line,
            flags=re.IGNORECASE,
        )
        if not match:
            continue

        value = match.group(1)
        value = re.split(
            r"\b(age|sex|gender|diagnosis|disease|admission|mobile|phone|contact|male|female)\b",
            value,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        value = clean_person_name(value)

        if value.lower() in {"info", "information", "details", "profile"}:
            continue

        if value:
            return value

    fallback_match = re.search(
        r"(?:patient\s+name|pt\.?\s*name|name)[:\-]?\s*([A-Za-z ]{2,50})",
        text,
        flags=re.IGNORECASE,
    )
    if fallback_match:
        cleaned_value = clean_person_name(fallback_match.group(1))
        if cleaned_value and cleaned_value.lower() not in {"info", "information", "details", "profile"}:
            return cleaned_value

    return "Not Found"


def get_next_label_value(lines: list[str], labels: tuple[str, ...]) -> str:
    normalized_labels = {normalize_label(label) for label in labels}

    for index, line in enumerate(lines):
        normalized_line = normalize_label(line)
        if normalized_line not in normalized_labels:
            continue

        inline_value = re.split(r"[:.\-]", line, maxsplit=1)
        if len(inline_value) == 2 and inline_value[1].strip():
            return inline_value[1].strip()

        for next_line in lines[index + 1 : index + 4]:
            if normalize_label(next_line) in normalized_labels or is_metadata_label(next_line):
                continue
            return next_line.strip()

    return ""


def normalize_label(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", (value or "").lower()).split())


def is_metadata_label(value: str) -> bool:
    normalized = normalize_label(value)
    known_labels = {
        "patient info",
        "visit info",
        "doctor s name",
        "doctor name",
        "visit date",
        "specialization",
        "patient id",
        "phone",
        "email",
        "blood group",
        "assessment",
        "diagnosis",
        "prescription",
    }
    return normalized in known_labels or normalized.endswith(" date")


def clean_person_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z .'-]", " ", value or "")
    value = " ".join(value.split()).strip(" .'-")
    if not value:
        return ""

    if re.search(r"\b(info|information|details|profile|doctor|visit|patient id|phone|email)\b", value, flags=re.IGNORECASE):
        return ""

    return value.title()


def extract_age(lines: list[str], text: str) -> int:
    line_patterns = [
        r"age[:.\-]?\s*(\d{1,3})",
        r"\b(\d{1,3})\s*/\s*[mf]\b",
        r"\b(\d{1,3})\s*(?:years?|yrs?)\b",
        r"\b(\d{1,3})\s*(?:year|yr|y)[-/ ]?(?:old)?\b",
        r"\bage\s*[/:\-]?\s*(\d{1,3})\s*[/\-]?\s*[mf]?\b",
        r"\b([mf])\s*/\s*(\d{1,3})\b",
    ]

    for line in lines:
        for pattern in line_patterns:
            match = re.search(pattern, line, flags=re.IGNORECASE)
            if match:
                return extract_age_value(match)

    patterns = [
        r"age[:.\-]?\s*(\d{1,3})",
        r"(\d{1,3})\s*years?",
        r"\b(\d{1,3})\s*/\s*[mf]\b",
        r"\b(\d{1,3})\s*(?:year|yr|y)[-/ ]?(?:old)?\b",
        r"\bage\s*[/:\-]?\s*(\d{1,3})\s*[/\-]?\s*[mf]?\b",
        r"\b([mf])\s*/\s*(\d{1,3})\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return extract_age_value(match)

    birth_date = extract_birth_date(text)
    if birth_date:
        return calculate_age_from_birth_date(birth_date)

    return 0


def extract_birth_date(text: str) -> str:
    return extract_labeled_date(
        text,
        (
            "date of birth",
            "birth date",
            "dob",
        ),
    )


def calculate_age_from_birth_date(value: str) -> int:
    birth_date = parse_date_value(value)
    if not birth_date:
        return 0

    today = datetime.today()
    age = today.year - birth_date.year
    if (today.month, today.day) < (birth_date.month, birth_date.day):
        age -= 1
    return max(age, 0)


def extract_age_value(match: re.Match) -> int:
    for group in match.groups():
        if group and group.isdigit():
            return int(group)

    return 0


def extract_gender(text: str) -> str:
    patterns = [
        r"(?:gender|sex)[:.\-/ ]+(male|female|m|f)\b",
        r"\b(?:age|years?)[:\-/ ]+\d{1,3}\s*[/,\- ]\s*(male|female|m|f)\b",
        r"\b(male|female)\s+patient\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue

        value = match.group(1).strip().lower()
        if value == "m":
            return "Male"
        if value == "f":
            return "Female"
        return value.title()

    return ""


def extract_disease(text: str) -> str:
    found_diseases = []

    for keyword in DISEASE_KEYWORDS:
        if keyword in text:
            formatted_name = keyword.title()
            if formatted_name not in found_diseases:
                found_diseases.append(formatted_name)

    for disease in extract_diagnosis_sections(text):
        if disease not in found_diseases:
            found_diseases.append(disease)

    for medicine, disease in MEDICINE_DISEASE_HINTS.items():
        if medicine in text and disease not in found_diseases:
            found_diseases.append(disease)

    if found_diseases:
        return ", ".join(found_diseases)

    return "Not Found"


def extract_diagnosis_sections(text: str) -> list[str]:
    section_patterns = [
        r"(?:primary diagnosis|secondary diagnoses|diagnosis|diagnoses|dx|provisional diagnosis|clinical impression)[:\-]?\s*(.+?)(?:\n\s*\n|prescription|medications|rx|lifestyle|advice|follow|history|doctor signature|$)",
        r"(?:complaints?|c/o)[:\-]?\s*(.+?)(?:\n\s*\n|assessment|diagnosis|diagnoses|dx|rx|medications|prescription|advice|$)",
    ]
    diseases = []

    for pattern in section_patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE | re.DOTALL):
            candidate = " ".join(match.group(1).split())
            for part in re.split(r"[,;/]|\s+-\s+", candidate):
                cleaned = clean_condition_name(part)
                if cleaned and cleaned not in diseases:
                    diseases.append(cleaned)

    return diseases[:6]


def clean_condition_name(value: str) -> str:
    value = re.sub(r"^\d+[\).]?\s*", "", value or "")
    value = value.strip()
    value = re.sub(r"^(diagnosis|diagnoses|assessment|patient reports?|reports?|complaints?)[:\- ]+", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^(known case of|k/c/o)\s+", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\b(tab|cap|syrup|inj|tablet|capsule|dose|bd|od|tds|sos)\b.*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[^A-Za-z0-9 +().-]", " ", value)
    value = " ".join(value.split()).strip(" -")

    disease_words = ("asthma", "copd", "pneumonia", "diabetes", "hypertension", "cardiac", "kidney", "stroke")
    if re.search(r"\bfor\s+\d+\s+(days|weeks|months|years)\b", value, flags=re.IGNORECASE) and not any(
        word in value.lower() for word in disease_words
    ):
        return ""

    if len(value) < 3 or len(value) > 70:
        return ""

    if re.search(r"\b(risk|readmission|follow[- ]?up|monitoring|required|doctor|patient)\b", value, flags=re.IGNORECASE):
        return ""

    return value.title()


def extract_history(text: str) -> str:
    history_patterns = [
        r"(medical history[:\-]?\s*.+?)(?:medications[:\-]|discharge advice[:\-]|doctor[:\-]|date[:\-]|$)",
        r"(history[:\-]?\s*.+?)(?:medications[:\-]|discharge advice[:\-]|doctor[:\-]|date[:\-]|$)",
        r"((?:known case of|k/c/o|past history)[:\-]?\s*.+?)(?:medications[:\-]|rx[:\-]|advice[:\-]|doctor[:\-]|date[:\-]|$)",
        r"(assessment\s*[:\-]?\s*.+?)(?:diagnosis|prescription|medications|rx|doctor signature|$)",
        r"(clinical notes?\s*[:\-]?\s*.+?)(?:diagnosis|prescription|medications|rx|doctor signature|$)",
        r"(clinical summary\s*[:\-]?\s*.+?)(?:diagnosis|prescription|medications|rx|doctor signature|$)",
    ]

    for pattern in history_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL)
        if match:
            history_text = " ".join(match.group(1).split())
            return history_text[:220]

    if "previous hospital admission" in text.lower():
        return "Previous hospital admission noted."

    return "Not Found"


def extract_vitals(text: str) -> dict:
    vitals = {}
    bp_match = re.search(
        r"\b(?:bp|blood pressure)\s*[:\-]?\s*(\d{2,3})\s*/\s*(\d{2,3})",
        text,
        flags=re.IGNORECASE,
    )
    if bp_match:
        vitals["systolic_bp"] = int(bp_match.group(1))
        vitals["diastolic_bp"] = int(bp_match.group(2))

    heart_rate = first_numeric_match(
        text,
        [
            r"\b(?:hr|heart rate|pulse)\s*[:\-]?\s*(\d{2,3})\s*(?:bpm)?",
            r"\b(\d{2,3})\s*bpm\b",
        ],
    )
    if heart_rate:
        vitals["heart_rate"] = int(heart_rate)

    respiratory_rate = first_numeric_match(
        text,
        [
            r"\b(?:respiratory rate|resp\.?\s*rate|rr)\s*[:\-]?\s*(\d{1,2})\s*(?:/min|per min)?",
        ],
    )
    if respiratory_rate:
        vitals["respiratory_rate"] = int(respiratory_rate)

    spo2 = first_numeric_match(
        text,
        [
            r"\b(?:oxygen saturation|spo2|sp02|o2 saturation|o2 sat)\s*[:\-]?\s*(\d{2,3})\s*%",
            r"\b(\d{2,3})\s*%\s*(?:on room air|ra)\b",
        ],
    )
    if spo2:
        vitals["spo2"] = int(spo2)

    temperature = first_numeric_match(
        text,
        [
            r"\b(?:temperature|temp)\s*[:\-]?\s*(\d{2,3}(?:\.\d+)?)",
            r"\bfever\s*\(?\s*(\d{2,3}(?:\.\d+)?)",
        ],
    )
    if temperature:
        vitals["temperature_c"] = normalize_temperature(float(temperature))

    bmi = first_numeric_match(text, [r"\bbmi\s*[:\-]?\s*(\d{1,2}(?:\.\d+)?)"])
    if bmi:
        vitals["bmi"] = float(bmi)

    peak_flow = first_numeric_match(text, [r"\bpeak flow\s*[:\-]?\s*(\d{1,3})\s*%"])
    if peak_flow:
        vitals["peak_flow_percent"] = int(peak_flow)

    fev1 = first_numeric_match(text, [r"\bfev1\s*[:\-]?\s*(\d{1,3})\s*%"])
    if fev1:
        vitals["fev1_percent"] = int(fev1)

    return vitals


def extract_labs(text: str) -> dict:
    labs = {}
    numeric_patterns = {
        "glucose_mg_dl": [
            r"\b(?:blood glucose|glucose|random blood sugar|rbs)\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\s*mg/dl",
            r"\bblood glucose\s*[:\-]?\s*([\d,]+(?:\.\d+)?)",
        ],
        "hba1c_percent": [r"\bhba1c\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\s*%?"],
        "creatinine_mg_dl": [r"\bcreatinine(?:\s+\w+){0,3}\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\s*mg/dl"],
        "wbc_per_mm3": [r"\bwbc\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\s*/?\s*(?:mm|cumm|ul)?"],
        "hemoglobin_g_dl": [
            r"\b(?:hemoglobin|hb)\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\s*g/dl",
            r"\bhb\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\b",
        ],
        "ph": [r"\bpH\s*[:\-]?\s*([\d,]+(?:\.\d+)?)"],
        "bicarbonate_meq_l": [r"\bbicarbonate\s*[:\-]?\s*([\d,]+(?:\.\d+)?)\s*(?:meq/l)?"],
        "troponin": [r"\btroponin(?:\s+[it])?\s*(?:levels?)?(?:\s+on\s+\w+)?\s*[:\-]?\s*([\d,]+(?:\.\d+)?)"],
    }

    for key, patterns in numeric_patterns.items():
        value = first_numeric_match(text, patterns)
        if value:
            labs[key] = parse_number(value)

    if re.search(r"\bketones?\s*[:\-]?\s*present\b", text, flags=re.IGNORECASE):
        labs["ketones_present"] = True

    return labs


def first_numeric_match(text: str, patterns: list[str]) -> str:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1).replace(",", "")
    return ""


def parse_number(value: str):
    parsed = float(str(value).replace(",", ""))
    return int(parsed) if parsed.is_integer() else parsed


def normalize_temperature(value: float) -> float:
    if value > 80:
        return round((value - 32) * 5 / 9, 1)
    return value


def extract_comorbidities(text: str) -> list[str]:
    comorbidities = []
    section_text = extract_named_section(
        text,
        ("comorbidities", "secondary diagnoses", "past medical history", "medical history", "risk factors"),
    )

    for source in (section_text, text):
        lower_source = source.lower()
        for keyword in DISEASE_KEYWORDS:
            if keyword in lower_source:
                comorbidities.append(keyword.title())

        for condition in extract_diagnosis_sections(source.lower()):
            comorbidities.append(condition)

    return dedupe_values(comorbidities)[:12]


def extract_procedures(text: str) -> list[str]:
    procedures = []
    section_text = extract_named_section(text, ("procedures performed", "procedures", "treatment provided"))
    for line in section_text.splitlines():
        cleaned = clean_condition_name(line)
        if cleaned:
            procedures.append(cleaned)

    procedure_keywords = {
        "pci": "Percutaneous Coronary Intervention",
        "stent": "Stent Placement",
        "catheterization": "Cardiac Catheterization",
        "angiography": "Angiography",
        "oxygen therapy": "Oxygen Therapy",
        "nebulized": "Nebulized Bronchodilator Therapy",
        "insulin infusion": "Insulin Infusion",
        "iv antibiotics": "IV Antibiotics",
    }
    lower_text = text.lower()
    for keyword, label in procedure_keywords.items():
        if keyword in lower_text:
            procedures.append(label)

    return dedupe_values(procedures)[:10]


def extract_prior_admissions_count(text: str) -> int:
    section_text = extract_named_section(
        text,
        ("prior hospital admissions", "previous admissions", "hospitalization history"),
    )
    target_text = section_text

    if re.search(r"\bnone\b|\bno prior\b|\bno previous\b", target_text, flags=re.IGNORECASE):
        return 0

    if target_text:
        admission_matches = re.findall(
            r"\b(?:admitted|admission|hospitali[sz]ation|readmitted|emergency department visit)\b",
            target_text,
            flags=re.IGNORECASE,
        )
        return min(len(admission_matches), 6)

    admission_matches = re.findall(
        r"\b(?:prior|previous|recurrent|multiple|last)\s+(?:\w+\s+){0,4}(?:admission|admissions|hospitali[sz]ation|hospitali[sz]ations|emergency department visit|ed visit)s?\b|"
        r"\breadmitted\b",
        text,
        flags=re.IGNORECASE,
    )
    return min(len(admission_matches), 6)


def extract_adherence_concerns(text: str) -> list[str]:
    concerns = []
    patterns = [
        (r"non[- ]?compliant", "Medication non-compliance noted"),
        (r"poor adherence", "Poor adherence noted"),
        (r"missed medication|missed doses", "Missed medicines noted"),
        (r"do not skip doses", "Strict medication adherence required"),
        (r"medication adherence critical", "Medication adherence critical"),
        (r"poor dietary control", "Poor dietary control noted"),
    ]

    for pattern, label in patterns:
        if re.search(pattern, text, flags=re.IGNORECASE):
            concerns.append(label)

    return dedupe_values(concerns)


def extract_red_flags(text: str, vitals: dict = None, labs: dict = None) -> list[str]:
    vitals = vitals or {}
    labs = labs or {}
    red_flags = []
    patterns = [
        (r"\bstemi\b|st elevation|myocardial infarction|\bmi\b", "Acute cardiac event"),
        (r"acute coronary syndrome|elevated troponin", "Acute coronary syndrome marker"),
        (r"acute kidney injury|\baki\b", "Acute kidney injury"),
        (r"ketoacidosis|\bdka\b", "Ketoacidosis"),
        (r"cyanosis", "Cyanosis"),
        (r"severe obstruction|fev1\s*[:\-]?\s*[0-3]?\d\s*%", "Severe airway obstruction"),
        (r"recurrent hospitalization|multiple emergency department visits", "Recurrent hospital use"),
        (r"oxygen support|oxygen therapy|oxygen concentrator", "Oxygen support needed"),
        (r"return immediately if|emergency", "Urgent return precautions"),
    ]

    for pattern, label in patterns:
        if re.search(pattern, text, flags=re.IGNORECASE):
            red_flags.append(label)

    spo2 = vitals.get("spo2")
    if isinstance(spo2, (int, float)) and spo2 <= 92:
        red_flags.append(f"Low oxygen saturation ({spo2}%)")

    respiratory_rate = vitals.get("respiratory_rate")
    if isinstance(respiratory_rate, (int, float)) and respiratory_rate >= 24:
        red_flags.append(f"Raised respiratory rate ({respiratory_rate}/min)")

    systolic_bp = vitals.get("systolic_bp")
    diastolic_bp = vitals.get("diastolic_bp")
    if (
        isinstance(systolic_bp, (int, float))
        and isinstance(diastolic_bp, (int, float))
        and (systolic_bp >= 160 or diastolic_bp >= 100)
    ):
        red_flags.append(f"Elevated blood pressure ({systolic_bp}/{diastolic_bp})")

    glucose = labs.get("glucose_mg_dl")
    if isinstance(glucose, (int, float)) and glucose >= 250:
        red_flags.append(f"High blood glucose ({glucose} mg/dL)")

    creatinine = labs.get("creatinine_mg_dl")
    if isinstance(creatinine, (int, float)) and creatinine >= 1.5:
        red_flags.append(f"Raised creatinine ({creatinine} mg/dL)")

    troponin = labs.get("troponin")
    if isinstance(troponin, (int, float)) and troponin > 0.04:
        red_flags.append(f"Raised troponin ({troponin})")

    return dedupe_values(red_flags)[:12]


def extract_named_section(text: str, headings: tuple[str, ...]) -> str:
    heading_pattern = "|".join(re.escape(heading) for heading in headings)
    stop_pattern = (
        r"patient information|primary diagnosis|secondary diagnoses|procedures performed|clinical summary|"
        r"laboratory findings|medications|allergy|follow-up|lifestyle|discharge summary|risk stratification|"
        r"physician signature|date:"
    )
    pattern = rf"(?:{heading_pattern})\s*[:\-]?\s*(.+?)(?:\n\s*(?:{stop_pattern})\b|={4,}|$)"
    match = re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""


def extract_phone(text: str) -> str:
    patterns = [
        r"(?:contact|phone|mobile|patient\s+contact)[:\-]?\s*(\+?\d[\d\s\-()]{8,20}\d)",
        r"\b(\+91[\s\-]?\d{5}[\s\-]?\d{5})\b",
        r"\b(\+?\d{10,15})\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return normalize_phone(match.group(1))

    return ""


def normalize_phone(phone: str) -> str:
    cleaned = re.sub(r"[^\d+]", "", phone)

    if cleaned.startswith("+"):
        return cleaned

    if len(cleaned) == 10:
        return f"+91{cleaned}"

    if cleaned.startswith("91") and len(cleaned) == 12:
        return f"+{cleaned}"

    return cleaned


def extract_medications(lines: list[str]) -> list[str]:
    medications = []
    in_medications_section = False

    for line in lines:
        lower_line = line.lower()
        if is_medication_section_heading(line):
            in_medications_section = True
            inline_value = re.split(r"[:\-]", line, maxsplit=1)
            if len(inline_value) == 2 and inline_value[1].strip():
                medications.extend(split_medication_line(inline_value[1]))
            continue

        if in_medications_section and (
            re.match(r"^[A-Z][A-Z\s]{2,}:?$", line)
            or lower_line.startswith(("advice", "follow", "return", "lifestyle", "allergy", "diagnosis"))
        ):
            break

        likely_prescription_line = bool(
            re.search(r"\b(tab|cap|syrup|inj|tablet|capsule|drops|inhaler|nebul|mg|mcg|units)\b", line, flags=re.IGNORECASE)
        )
        if not in_medications_section and not likely_prescription_line:
            continue

        medications.extend(split_medication_line(line))

    return dedupe_values(medications)[:10]


def is_medication_section_heading(line: str) -> bool:
    normalized = " ".join((line or "").strip().lower().split())
    return bool(
        re.match(
            r"^(medications|medicines|rx|prescription|drugs)(?:\s+(?:at\s+discharge|prescribed|on\s+discharge))?\s*:?\s*$",
            normalized,
        )
    )


def split_medication_line(line: str) -> list[str]:
    if line.strip().lower().startswith(("advice", "follow", "return", "lifestyle", "allergy", "diagnosis")):
        return []

    items = re.split(r",|;|\s+\+\s+", line)
    medications = []
    for item in items:
        cleaned = re.sub(r"^\d+[\).]\s*", "", item).strip()
        cleaned = re.sub(r"^[\u2022\u25cf\u25e6*\-]+\s*", "", cleaned)
        cleaned = re.sub(
            r"^(?:medications?|medicines|rx|prescription|drugs)(?:\s+(?:at\s+discharge|prescribed|on\s+discharge))?[:.\- ]+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.split(r"\s[-\u2013\u2014]\s", cleaned, maxsplit=1)[0].strip()
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        if cleaned and len(cleaned) <= 90:
            medications.append(cleaned)
    return medications


def dedupe_values(values: list[str]) -> list[str]:
    seen = set()
    unique = []
    for value in values:
        key = value.lower()
        if key not in seen:
            unique.append(value)
            seen.add(key)
    return unique


def extract_admission_date(text: str) -> str:
    return extract_labeled_date(
        text,
        (
            "date of admission",
            "admission date",
            "admitted on",
            "date admitted",
        ),
    )


def extract_discharge_date(text: str) -> str:
    return extract_labeled_date(
        text,
        (
            "date of discharge",
            "discharge date",
            "discharged on",
            "date discharged",
        ),
    )


def extract_labeled_date(text: str, labels: tuple[str, ...]) -> str:
    label_pattern = "|".join(re.escape(label) for label in labels)
    match = re.search(
        rf"(?:{label_pattern})[:\-]?\s*({date_value_pattern()})",
        text,
        flags=re.IGNORECASE,
    )

    if match:
        return match.group(1).strip()

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    label_value = get_next_label_value(lines, labels)
    if label_value:
        date_match = re.search(date_value_pattern(), label_value, flags=re.IGNORECASE)
        if date_match:
            return date_match.group(0).strip()

    return ""


def date_value_pattern() -> str:
    return (
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}|"
        r"[0-9]{1,2}[-/][A-Za-z]{3,9}[-/][0-9]{2,4}|"
        r"[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{2,4}"
    )


def extract_length_of_stay(text: str) -> int:
    match = re.search(r"(?:total stay|length of stay|los)[:\-]?\s*(\d{1,3})\s*days?", text, flags=re.IGNORECASE)
    if match:
        return int(match.group(1))

    admission_date = parse_date_value(extract_admission_date(text))
    discharge_date = parse_date_value(extract_discharge_date(text))
    if admission_date and discharge_date:
        return max((discharge_date - admission_date).days, 0)

    return 0


def parse_date_value(value: str):
    if not value:
        return None

    for date_format in (
        "%Y-%m-%d",
        "%d-%b-%Y",
        "%d-%B-%Y",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%d.%m.%Y",
        "%m.%d.%Y",
        "%d/%m/%y",
        "%d-%m-%y",
        "%d.%m.%y",
    ):
        try:
            return datetime.strptime(value, date_format)
        except ValueError:
            continue

    return None


def extract_follow_up_days(text: str) -> int:
    matches = []
    for value, unit in re.findall(
        r"follow[- ]?up(?:\s+\w+){0,3}\s+in\s+(\d{1,2})\s*(day|days|week|weeks|month|months)",
        text,
        flags=re.IGNORECASE,
    ):
        multiplier = 1
        if unit.lower().startswith("week"):
            multiplier = 7
        elif unit.lower().startswith("month"):
            multiplier = 30
        matches.append(int(value) * multiplier)

    return min(matches) if matches else 0

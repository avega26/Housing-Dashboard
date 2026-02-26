#!/usr/bin/env python3
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "housing_complaints.db"
STATIC_DIR = BASE_DIR / "static"

ALLOWED_CATEGORIES = {
    "heat",
    "mold",
    "structural",
    "pests",
    "unresponsive_landlord",
    "poor_living_conditions",
    "other",
}

CATEGORY_WEIGHTS = {
    "heat": 2.2,
    "mold": 1.9,
    "structural": 2.6,
    "pests": 1.5,
    "unresponsive_landlord": 1.2,
    "poor_living_conditions": 1.7,
    "other": 1.0,
}

ISSUE_LABELS = {
    "heat": "Heat",
    "structural": "Structural",
    "pests": "Pests",
    "utilities": "Utilities/Water",
    "vacancy": "Vacancy/Blight",
    "landlord": "Landlord Responsiveness",
    "other": "Other",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().replace(microsecond=0).isoformat()


def parse_date(date_text: Optional[str]) -> Optional[datetime]:
    if not date_text:
        return None
    value = date_text.strip()
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    if re.search(r"[+-]\d{2}$", normalized):
        normalized = normalized + ":00"
    elif re.search(r"[+-]\d{4}$", normalized):
        normalized = normalized[:-2] + ":" + normalized[-2:]
    candidates = [normalized]
    if " " in normalized and "T" not in normalized:
        candidates.append(normalized.replace(" ", "T", 1))
    if "T" in normalized:
        if "+" not in normalized and not normalized.endswith("Z"):
            candidates.append(normalized + "+00:00")
        if " " in normalized and "+" not in normalized and not normalized.endswith("Z"):
            candidates.append(normalized.replace(" ", "T", 1) + "+00:00")
    else:
        candidates.append(normalized + "T00:00:00+00:00")

    for candidate in candidates:
        try:
            dt = datetime.fromisoformat(candidate)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS properties (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                city TEXT NOT NULL,
                county TEXT NOT NULL,
                zip_code TEXT NOT NULL,
                total_units INTEGER NOT NULL CHECK(total_units > 0),
                year_built INTEGER,
                ownership_info TEXT,
                lead_risk INTEGER NOT NULL DEFAULT 0 CHECK(lead_risk IN (0, 1)),
                asthma_complications INTEGER NOT NULL DEFAULT 0 CHECK(asthma_complications >= 0),
                utility_shutoffs INTEGER NOT NULL DEFAULT 0 CHECK(utility_shutoffs >= 0),
                repeat_violations INTEGER NOT NULL DEFAULT 0 CHECK(repeat_violations >= 0),
                last_inspection_date TEXT,
                active_case_opened_at TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(address, city, zip_code)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS property_complaints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                property_id INTEGER NOT NULL,
                filed_at TEXT NOT NULL,
                category TEXT NOT NULL,
                severity INTEGER NOT NULL CHECK(severity BETWEEN 1 AND 5),
                description TEXT NOT NULL,
                case_status TEXT NOT NULL CHECK(case_status IN ('OPEN', 'CLOSED')),
                resolved_at TEXT,
                FOREIGN KEY(property_id) REFERENCES properties(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS findings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                property_id INTEGER NOT NULL,
                finding_date TEXT NOT NULL,
                finding_type TEXT NOT NULL,
                severity INTEGER NOT NULL CHECK(severity BETWEEN 1 AND 5),
                summary TEXT NOT NULL,
                FOREIGN KEY(property_id) REFERENCES properties(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS permits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                property_id INTEGER NOT NULL,
                permit_number TEXT NOT NULL,
                permit_type TEXT NOT NULL,
                issued_date TEXT,
                status TEXT NOT NULL,
                notes TEXT,
                FOREIGN KEY(property_id) REFERENCES properties(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS external_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                external_id TEXT NOT NULL,
                complaint_id INTEGER,
                finding_id INTEGER,
                imported_at TEXT NOT NULL,
                UNIQUE(source, external_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS philly_zip_context (
                zip_code TEXT PRIMARY KEY,
                complaints_24m INTEGER NOT NULL DEFAULT 0,
                properties_count INTEGER NOT NULL DEFAULT 0,
                units_count INTEGER NOT NULL DEFAULT 0,
                complaints_per_100_units REAL NOT NULL DEFAULT 0,
                median_market_value REAL,
                avg_units_per_property REAL,
                demand_index REAL NOT NULL DEFAULT 0,
                supply_index REAL NOT NULL DEFAULT 0,
                context_index REAL NOT NULL DEFAULT 0,
                computed_at TEXT NOT NULL
            )
            """
        )
        ensure_property_columns(conn)


def ensure_property_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(properties)").fetchall()}
    expected = {
        "year_built": "INTEGER",
        "ownership_info": "TEXT",
        "land_use": "TEXT",
        "market_value": "REAL",
        "assessed_value": "REAL",
        "rental_license_status": "TEXT",
        "rental_license_number": "TEXT",
        "rental_license_expiration": "TEXT",
        "assigned_team": "TEXT",
        "assigned_worker": "TEXT",
        "worker_last_contact_at": "TEXT",
        "worker_notes": "TEXT",
        "lead_risk": "INTEGER NOT NULL DEFAULT 0",
        "asthma_complications": "INTEGER NOT NULL DEFAULT 0",
        "utility_shutoffs": "INTEGER NOT NULL DEFAULT 0",
    }
    for column, column_sql in expected.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE properties ADD COLUMN {column} {column_sql}")


def coerce_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def within_window(date_text: str, start: datetime, end: datetime) -> bool:
    dt = parse_date(date_text)
    if dt is None:
        return False
    return start <= dt <= end


def days_since(date_text: Optional[str], now: datetime) -> Optional[int]:
    dt = parse_date(date_text)
    if dt is None:
        return None
    return max(0, (now - dt).days)


def format_days(days: Optional[int]) -> str:
    if days is None:
        return "N/A"
    return str(days)


def priority_label(score: float) -> str:
    if score >= 78:
        return "Criterial"
    if score >= 60:
        return "High"
    if score >= 48:
        return "Medium"
    return "Low"


def issue_key_for_complaint(category: str, description: str) -> str:
    text = (str(category) + " " + str(description)).lower()
    if any(k in text for k in ["structur", "collapse", "roof", "ceiling", "wall", "floor", "foundation", "window"]):
        return "structural"
    if any(k in text for k in ["no heat", "heat", "boiler", "radiator", "cold"]):
        return "heat"
    if any(k in text for k in ["pest", "rodent", "roach", "mice", "rat", "bed bug"]):
        return "pests"
    if any(k in text for k in ["landlord", "owner", "management", "unresponsive", "no response", "ignored"]):
        return "landlord"
    if any(k in text for k in ["utility", "electric", "power", "water", "plumb", "gas", "sewer", "shutoff", "drain"]):
        return "utilities"
    if any(k in text for k in ["vacant", "abandon", "blight", "boarded", "illegal occupancy", "squat", "dump"]):
        return "vacancy"
    return "other"


def complaint_quote(text: str) -> str:
    cleaned = " ".join(str(text).replace("|", ". ").split())
    if len(cleaned) > 170:
        cleaned = cleaned[:167].rstrip() + "..."
    return cleaned


def hqs_domain_points(complaints: List[sqlite3.Row]) -> Tuple[float, List[str]]:
    domains = {
        "hqs_structure_materials": False,
        "hqs_security_access": False,
        "hqs_illumination_electricity": False,
        "hqs_sanitary_water": False,
        "hqs_food_refuse": False,
        "hqs_thermal_environment": False,
        "hqs_air_quality": False,
        "hqs_life_safety": False,
        "hqs_lead": False,
    }
    for row in complaints:
        text = (str(row["description"]) + " " + str(row["category"])).lower()
        if any(k in text for k in ["structur", "ceiling", "wall", "floor", "roof", "window", "leak", "collapse"]):
            domains["hqs_structure_materials"] = True
        if any(k in text for k in ["lock", "door", "security", "entry", "access", "egress"]):
            domains["hqs_security_access"] = True
        if any(k in text for k in ["electric", "wiring", "outlet", "light", "breaker"]):
            domains["hqs_illumination_electricity"] = True
        if any(k in text for k in ["bathroom", "toilet", "sewer", "drain", "sink", "water", "sanitary"]):
            domains["hqs_sanitary_water"] = True
        if any(k in text for k in ["kitchen", "refrigerator", "stove", "refuse", "trash", "food"]):
            domains["hqs_food_refuse"] = True
        if any(k in text for k in ["heat", "boiler", "thermal", "cold", "no heat"]):
            domains["hqs_thermal_environment"] = True
        if any(k in text for k in ["mold", "air", "vent", "odor", "fume"]):
            domains["hqs_air_quality"] = True
        if any(k in text for k in ["smoke detector", "fire", "alarm", "exit", "life threatening"]):
            domains["hqs_life_safety"] = True
        if "lead" in text:
            domains["hqs_lead"] = True

    points = (
        (2.0 if domains["hqs_structure_materials"] else 0.0)
        + (1.0 if domains["hqs_security_access"] else 0.0)
        + (1.5 if domains["hqs_illumination_electricity"] else 0.0)
        + (1.5 if domains["hqs_sanitary_water"] else 0.0)
        + (0.5 if domains["hqs_food_refuse"] else 0.0)
        + (1.0 if domains["hqs_thermal_environment"] else 0.0)
        + (0.5 if domains["hqs_air_quality"] else 0.0)
        + (1.0 if domains["hqs_life_safety"] else 0.0)
        + (1.0 if domains["hqs_lead"] else 0.0)
    )
    active = [name for name, active in domains.items() if active]
    return min(8.0, points), active


def risk_breakdown(property_row: sqlite3.Row, complaints: List[sqlite3.Row], now: datetime) -> Dict[str, Union[int, float, str, Dict[str, int]]]:
    units = max(1, coerce_int(property_row["total_units"], 1))
    complaint_count = len(complaints)
    complaints_per_unit = complaint_count / units

    category_counts: Dict[str, int] = {}
    issue_counts: Dict[str, int] = {}
    quote_candidates: List[Tuple[int, float, str]] = []
    weighted_severity = 0.0
    open_dates: List[datetime] = []

    for row in complaints:
        category = str(row["category"])
        description = str(row["description"])
        category_counts[category] = category_counts.get(category, 0) + 1
        weighted_severity += coerce_int(row["severity"], 0) * CATEGORY_WEIGHTS.get(category, 1.0)
        issue_key = issue_key_for_complaint(category, description)
        issue_counts[issue_key] = issue_counts.get(issue_key, 0) + 1
        filed_dt = parse_date(row["filed_at"])
        filed_ts = filed_dt.timestamp() if filed_dt is not None else 0.0
        quote_candidates.append((coerce_int(row["severity"], 0), filed_ts, complaint_quote(description)))
        if row["case_status"] == "OPEN":
            if filed_dt is not None:
                open_dates.append(filed_dt)

    if complaints_per_unit >= 2.0:
        complaints_per_unit_points = 24
    elif complaints_per_unit >= 1.0:
        complaints_per_unit_points = 19
    elif complaints_per_unit >= 0.5:
        complaints_per_unit_points = 13
    elif complaints_per_unit >= 0.25:
        complaints_per_unit_points = 7
    else:
        complaints_per_unit_points = 0

    repeat_violations = max(0, coerce_int(property_row["repeat_violations"], 0))
    repeat_violations_per_unit = repeat_violations / units
    if repeat_violations_per_unit >= 1.0:
        repeat_violation_points = 14
    elif repeat_violations_per_unit >= 0.5:
        repeat_violation_points = 9
    elif repeat_violations_per_unit >= 0.25:
        repeat_violation_points = 5
    elif repeat_violations_per_unit > 0:
        repeat_violation_points = 2
    else:
        repeat_violation_points = 0
    lead_risk = 1 if coerce_int(property_row["lead_risk"], 0) > 0 else 0
    lead_risk_points = 11 if lead_risk else 0
    asthma_complications = max(0, coerce_int(property_row["asthma_complications"], 0))
    asthma_points = min(4.0, round((asthma_complications / units) * 4.0, 1))
    utility_shutoffs = max(0, coerce_int(property_row["utility_shutoffs"], 0))
    utility_shutoff_points = min(3.0, round((utility_shutoffs / units) * 3.0, 1))
    health_risk_points = min(14.0, round(lead_risk_points + asthma_points + utility_shutoff_points, 1))
    rental_license_status = str(property_row["rental_license_status"] or "Unknown")
    if rental_license_status == "Registered-Current":
        rental_license_points = 0.0
    elif rental_license_status == "Registered-Expired":
        rental_license_points = 4.0
    elif rental_license_status == "Registered-NotCurrent":
        rental_license_points = 5.0
    else:
        rental_license_points = 6.0

    last_inspection_days = days_since(property_row["last_inspection_date"], now)
    if last_inspection_days is None:
        last_inspection_points = 14
    elif last_inspection_days >= 365:
        last_inspection_points = 14
    elif last_inspection_days >= 180:
        last_inspection_points = 9
    elif last_inspection_days >= 90:
        last_inspection_points = 4
    else:
        last_inspection_points = 0

    open_case_days = None
    open_case_points = 0
    if open_dates:
        oldest_open = min(open_dates)
        open_case_days = max(0, (now - oldest_open).days)
        if open_case_days >= 180:
            open_case_points = 8
        elif open_case_days >= 90:
            open_case_points = 5
        elif open_case_days >= 30:
            open_case_points = 3
        open_case_burden = len(open_dates) / units
        if open_case_burden >= 0.5:
            open_case_points += 2
        elif open_case_burden >= 0.25:
            open_case_points += 1
        open_case_points = min(10, open_case_points)

    severity_points = min(10.0, round(weighted_severity / units, 1))
    hqs_points, hqs_domains = hqs_domain_points(complaints)

    raw_score = round(
        complaints_per_unit_points
        + repeat_violation_points
        + health_risk_points
        + rental_license_points
        + last_inspection_points
        + open_case_points
        + severity_points,
        1,
    )
    raw_score = round(
        raw_score + hqs_points,
        1,
    )
    max_raw_score = 100.0
    score = round(min(max_raw_score, raw_score), 1)

    top_issues = sorted(issue_counts.items(), key=lambda item: item[1], reverse=True)
    top_issue_labels = [ISSUE_LABELS.get(item[0], "Other") for item in top_issues[:3]]
    primary_issue_key = top_issues[0][0] if top_issues else "other"
    primary_issue_label = ISSUE_LABELS.get(primary_issue_key, "Other")
    quote_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    complaint_quotes: List[str] = []
    seen_quotes = set()
    for _, _, quote in quote_candidates:
        if not quote or quote in seen_quotes:
            continue
        complaint_quotes.append(quote)
        seen_quotes.add(quote)
        if len(complaint_quotes) >= 2:
            break

    return {
        "complaints_24m": complaint_count,
        "complaints_per_unit": round(complaints_per_unit, 2),
        "repeat_violations": repeat_violations,
        "lead_risk": lead_risk,
        "asthma_complications": asthma_complications,
        "utility_shutoffs": utility_shutoffs,
        "rental_license_status": rental_license_status,
        "last_inspection_days": last_inspection_days,
        "open_case_days": open_case_days,
        "severity_points": severity_points,
        "hqs_points": hqs_points,
        "hqs_domains": hqs_domains,
        "raw_score": raw_score,
        "score": score,
        "priority": priority_label(score),
        "primary_issue_key": primary_issue_key,
        "primary_issue_label": primary_issue_label,
        "complaint_quotes": complaint_quotes,
        "score_components": {
            "complaints_per_unit_points": complaints_per_unit_points,
            "repeat_violation_points": repeat_violation_points,
            "health_risk_points": health_risk_points,
            "rental_license_points": rental_license_points,
            "lead_risk_points": lead_risk_points,
            "asthma_points": asthma_points,
            "utility_shutoff_points": utility_shutoff_points,
            "last_inspection_points": last_inspection_points,
            "open_case_points": open_case_points,
            "severity_points": severity_points,
            "hqs_points": hqs_points,
            "max_raw_score": max_raw_score,
        },
        "category_counts": category_counts,
        "issue_counts": issue_counts,
        "top_issues": top_issue_labels,
    }


def finding_suggestion(finding_text: str) -> str:
    text = finding_text.lower()
    if any(term in text for term in ["collapse", "structural", "unsafe"]):
        return "The finding suggests immediate structural safety follow-up is needed."
    if any(term in text for term in ["mold", "lead", "air"]):
        return "The finding suggests a likely ongoing health risk, especially for children and seniors."
    if any(term in text for term in ["heat", "utility", "water", "shutoff"]):
        return "The finding suggests essential services may be unstable and should be verified quickly."
    if "no inspection findings logged" in text:
        return "The lack of recent findings suggests this property should be checked to confirm current conditions."
    return "The finding suggests continued monitoring and a follow-up inspection are appropriate."


def clean_finding_text(finding_text: str) -> str:
    cleaned = " ".join(finding_text.replace("|", ". ").split())
    if len(cleaned) > 360:
        cleaned = cleaned[:357].rstrip() + "..."
    return cleaned


def property_summary(item: Dict[str, Union[int, float, str, List[str], Dict[str, int]]], finding_text: str) -> str:
    last_inspection_days = item.get("last_inspection_days")
    open_case_days = item.get("open_case_days")
    issues = item.get("top_issues") or ["general housing concerns"]
    issue_text = ", ".join(issues)
    finding_clean = clean_finding_text(finding_text)
    open_case_text = (
        "there is no currently tracked open case"
        if open_case_days is None
        else "the oldest open case is about " + str(open_case_days) + " days old"
    )
    context_index = item.get("context_index", 0)
    demand_index = item.get("demand_index", 0)
    supply_index = item.get("supply_index", 0)
    zip_code = item.get("zip_code", "N/A")
    complaints_per_100_units = item.get("complaints_per_100_units", 0)
    rental_status = item.get("rental_license_status", "Unknown")
    assigned_worker = item.get("assigned_worker", "")
    complaint_quotes = item.get("complaint_quotes") or []
    quote_text = ""
    if isinstance(complaint_quotes, list) and complaint_quotes:
        highlighted = [f"\"{q}\"" for q in complaint_quotes[:2] if str(q).strip()]
        if highlighted:
            quote_text = " Complaint highlights: " + " | ".join(highlighted) + "."

    return (
        "Over the last 24 months, this property has shown a recurring pattern of "
        + issue_text
        + " complaints. Inspectors recorded "
        + str(item["complaints_24m"])
        + " complaints across "
        + str(item["total_units"])
        + " units ("
        + str(item["complaints_per_unit"])
        + " complaints per unit), and there are "
        + str(item["repeat_violations"])
        + " repeat violations. The last inspection was "
        + format_days(last_inspection_days)
        + " days ago, and "
        + open_case_text
        + ". The current risk score is "
        + str(item["score"])
        + " out of 100, and the priority label is "
        + str(item["priority"])
        + ". The latest documented finding indicates: "
        + finding_clean
        + ". In ZIP "
        + str(zip_code)
        + ", housing demand pressure is "
        + str(demand_index)
        + " and supply stress is "
        + str(supply_index)
        + " (context index "
        + str(context_index)
        + "), with about "
        + str(complaints_per_100_units)
        + " complaints per 100 units. "
        + "Rental license status is "
        + str(rental_status)
        + ". "
        + quote_text
        + ("Assigned city worker: " + str(assigned_worker) + ". " if assigned_worker else "")
        + finding_suggestion(finding_text)
    )


class ComplaintHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            return self.serve_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        if parsed.path.startswith("/static/"):
            rel = parsed.path.replace("/static/", "", 1)
            return self.serve_static(rel)
        if parsed.path == "/api/properties":
            return self.list_properties()
        if parsed.path.startswith("/api/properties/") and parsed.path.endswith("/details"):
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 4:
                return self.property_details(parts[2])
        if parsed.path == "/api/dashboard":
            return self.dashboard(parsed.query)
        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/properties":
            return self.create_property()
        if parsed.path == "/api/complaints":
            return self.send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "Complaint intake is disabled in this inspector dashboard."},
            )
        if parsed.path == "/api/findings":
            return self.create_finding()
        if parsed.path == "/api/permits":
            return self.create_permit()
        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_PATCH(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/properties/") and parsed.path.endswith("/units"):
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 4:
                return self.update_property_units(parts[2])
        if parsed.path.startswith("/api/properties/") and parsed.path.endswith("/assignment"):
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 4:
                return self.update_property_assignment(parts[2])
        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def serve_file(self, path: Path, content_type: str):
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        payload = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def serve_static(self, rel_path: str):
        target = (STATIC_DIR / rel_path).resolve()
        if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
            self.send_error(HTTPStatus.FORBIDDEN, "Invalid path")
            return
        content_type = "application/octet-stream"
        if target.suffix == ".css":
            content_type = "text/css; charset=utf-8"
        elif target.suffix == ".js":
            content_type = "application/javascript; charset=utf-8"
        elif target.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        return self.serve_file(target, content_type)

    def read_json_body(self) -> Dict[str, object]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            raise ValueError("Invalid JSON body")

    def send_json(self, status: int, payload: Union[Dict[str, object], List[object]]):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def create_property(self):
        try:
            body = self.read_json_body()
        except ValueError as err:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

        required = ["address", "city", "zip_code", "total_units"]
        missing = [field for field in required if not str(body.get(field, "")).strip()]
        if missing:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing required fields: " + ", ".join(missing)})

        total_units = coerce_int(body.get("total_units"), 0)
        if total_units <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "total_units must be > 0"})

        repeat_violations = max(0, coerce_int(body.get("repeat_violations"), 0))
        year_built = coerce_int(body.get("year_built"), 0) or None
        ownership_info = str(body.get("ownership_info", "")).strip()
        lead_risk = 1 if coerce_int(body.get("lead_risk"), 0) > 0 else 0
        asthma_complications = max(0, coerce_int(body.get("asthma_complications"), 0))
        utility_shutoffs = max(0, coerce_int(body.get("utility_shutoffs"), 0))
        last_inspection_date = str(body.get("last_inspection_date", "")).strip() or None

        with get_db() as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO properties (
                        address, city, county, zip_code, total_units, year_built, ownership_info,
                        lead_risk, asthma_complications, utility_shutoffs,
                        repeat_violations, last_inspection_date, active_case_opened_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(body["address"]).strip(),
                        str(body["city"]).strip(),
                        "Philadelphia",
                        str(body["zip_code"]).strip(),
                        total_units,
                        year_built,
                        ownership_info,
                        lead_risk,
                        asthma_complications,
                        utility_shutoffs,
                        repeat_violations,
                        last_inspection_date,
                        None,
                        utc_now_iso(),
                    ),
                )
            except sqlite3.IntegrityError:
                return self.send_json(HTTPStatus.CONFLICT, {"error": "Property already exists"})

            property_id = cur.lastrowid
            row = conn.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()

        return self.send_json(HTTPStatus.CREATED, dict(row))

    def create_complaint(self):
        try:
            body = self.read_json_body()
        except ValueError as err:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

        required = ["property_id", "category", "severity", "description"]
        missing = [field for field in required if not str(body.get(field, "")).strip()]
        if missing:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing required fields: " + ", ".join(missing)})

        property_id = coerce_int(body.get("property_id"), 0)
        if property_id <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid property_id"})

        category = str(body.get("category", "")).strip()
        if category not in ALLOWED_CATEGORIES:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid category"})

        severity = coerce_int(body.get("severity"), 0)
        if severity < 1 or severity > 5:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Severity must be 1-5"})

        case_status = str(body.get("case_status", "OPEN")).strip().upper()
        if case_status not in {"OPEN", "CLOSED"}:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "case_status must be OPEN or CLOSED"})

        filed_at = str(body.get("filed_at", "")).strip() or utc_now_iso()
        resolved_at = str(body.get("resolved_at", "")).strip() or None

        with get_db() as conn:
            existing = conn.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
            if existing is None:
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Property not found"})

            cur = conn.execute(
                """
                INSERT INTO property_complaints (
                    property_id, filed_at, category, severity, description, case_status, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    property_id,
                    filed_at,
                    category,
                    severity,
                    str(body["description"]).strip(),
                    case_status,
                    resolved_at,
                ),
            )

            if case_status == "OPEN":
                open_candidate = filed_at
                active_open = existing["active_case_opened_at"]
                if active_open:
                    current_open_dt = parse_date(active_open)
                    candidate_dt = parse_date(open_candidate)
                    if current_open_dt and candidate_dt and candidate_dt < current_open_dt:
                        open_candidate = filed_at
                    else:
                        open_candidate = active_open
                conn.execute(
                    "UPDATE properties SET active_case_opened_at = ? WHERE id = ?",
                    (open_candidate, property_id),
                )

            complaint_id = cur.lastrowid
            row = conn.execute("SELECT * FROM property_complaints WHERE id = ?", (complaint_id,)).fetchone()

        return self.send_json(HTTPStatus.CREATED, dict(row))

    def create_finding(self):
        try:
            body = self.read_json_body()
        except ValueError as err:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

        required = ["property_id", "finding_type", "severity", "summary"]
        missing = [field for field in required if not str(body.get(field, "")).strip()]
        if missing:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing required fields: " + ", ".join(missing)})

        property_id = coerce_int(body.get("property_id"), 0)
        if property_id <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid property_id"})

        severity = coerce_int(body.get("severity"), 0)
        if severity < 1 or severity > 5:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Severity must be 1-5"})

        finding_date = str(body.get("finding_date", "")).strip() or utc_now_iso()

        with get_db() as conn:
            existing = conn.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
            if existing is None:
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Property not found"})

            cur = conn.execute(
                """
                INSERT INTO findings (property_id, finding_date, finding_type, severity, summary)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    property_id,
                    finding_date,
                    str(body["finding_type"]).strip(),
                    severity,
                    str(body["summary"]).strip(),
                ),
            )
            conn.execute(
                "UPDATE properties SET last_inspection_date = ? WHERE id = ?",
                (finding_date[:10], property_id),
            )
            finding_id = cur.lastrowid
            row = conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone()

        return self.send_json(HTTPStatus.CREATED, dict(row))

    def create_permit(self):
        try:
            body = self.read_json_body()
        except ValueError as err:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

        required = ["property_id", "permit_number", "permit_type", "status"]
        missing = [field for field in required if not str(body.get(field, "")).strip()]
        if missing:
            return self.send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Missing required fields: " + ", ".join(missing)},
            )

        property_id = coerce_int(body.get("property_id"), 0)
        if property_id <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid property_id"})

        with get_db() as conn:
            existing = conn.execute("SELECT id FROM properties WHERE id = ?", (property_id,)).fetchone()
            if existing is None:
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Property not found"})

            cur = conn.execute(
                """
                INSERT INTO permits (
                    property_id, permit_number, permit_type, issued_date, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    property_id,
                    str(body["permit_number"]).strip(),
                    str(body["permit_type"]).strip(),
                    str(body.get("issued_date", "")).strip() or None,
                    str(body["status"]).strip(),
                    str(body.get("notes", "")).strip(),
                ),
            )
            permit_id = cur.lastrowid
            row = conn.execute("SELECT * FROM permits WHERE id = ?", (permit_id,)).fetchone()

        return self.send_json(HTTPStatus.CREATED, dict(row))

    def list_properties(self):
        with get_db() as conn:
            rows = conn.execute("SELECT * FROM properties ORDER BY city, address").fetchall()
        return self.send_json(HTTPStatus.OK, [dict(row) for row in rows])

    def property_details(self, property_id: str):
        pid = coerce_int(property_id, 0)
        if pid <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid property id"})

        with get_db() as conn:
            prop = conn.execute("SELECT * FROM properties WHERE id = ?", (pid,)).fetchone()
            if prop is None:
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Property not found"})
            permits = conn.execute(
                "SELECT * FROM permits WHERE property_id = ? ORDER BY issued_date DESC, id DESC",
                (pid,),
            ).fetchall()
            inspections = conn.execute(
                "SELECT * FROM findings WHERE property_id = ? ORDER BY finding_date DESC, id DESC",
                (pid,),
            ).fetchall()

        payload = {
            "property": dict(prop),
            "permit_history": [dict(row) for row in permits],
            "prior_inspections": [dict(row) for row in inspections],
        }
        return self.send_json(HTTPStatus.OK, payload)

    def update_property_units(self, property_id: str):
        pid = coerce_int(property_id, 0)
        if pid <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid property id"})

        try:
            body = self.read_json_body()
        except ValueError as err:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

        total_units = coerce_int(body.get("total_units"), 0)
        if total_units <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "total_units must be greater than 0"})

        with get_db() as conn:
            conn.execute("UPDATE properties SET total_units = ? WHERE id = ?", (total_units, pid))
            row = conn.execute("SELECT * FROM properties WHERE id = ?", (pid,)).fetchone()
            if row is None:
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Property not found"})
        return self.send_json(HTTPStatus.OK, dict(row))

    def update_property_assignment(self, property_id: str):
        pid = coerce_int(property_id, 0)
        if pid <= 0:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid property id"})

        try:
            body = self.read_json_body()
        except ValueError as err:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

        assigned_team = str(body.get("assigned_team", "")).strip()
        assigned_worker = str(body.get("assigned_worker", "")).strip()
        worker_notes = str(body.get("worker_notes", "")).strip()
        worker_last_contact_at = str(body.get("worker_last_contact_at", "")).strip() or utc_now_iso()

        with get_db() as conn:
            conn.execute(
                """
                UPDATE properties
                SET assigned_team = ?, assigned_worker = ?, worker_notes = ?, worker_last_contact_at = ?
                WHERE id = ?
                """,
                (assigned_team, assigned_worker, worker_notes, worker_last_contact_at, pid),
            )
            row = conn.execute("SELECT * FROM properties WHERE id = ?", (pid,)).fetchone()
            if row is None:
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Property not found"})
        return self.send_json(HTTPStatus.OK, dict(row))

    def dashboard(self, query: str):
        params = parse_qs(query)
        months = coerce_int(params.get("months", ["24"])[0], 24)
        if months <= 0:
            months = 24
        if months > 36:
            months = 36

        now = utc_now()
        start = now - timedelta(days=months * 30)

        with get_db() as conn:
            properties = conn.execute("SELECT * FROM properties ORDER BY city, address").fetchall()
            complaints = conn.execute("SELECT * FROM property_complaints ORDER BY filed_at DESC").fetchall()
            findings = conn.execute("SELECT * FROM findings ORDER BY finding_date DESC").fetchall()
            zip_context_rows = conn.execute("SELECT * FROM philly_zip_context").fetchall()

        complaints_by_property: Dict[int, List[sqlite3.Row]] = {}
        for row in complaints:
            if within_window(row["filed_at"], start, now):
                pid = coerce_int(row["property_id"], 0)
                complaints_by_property.setdefault(pid, []).append(row)

        findings_by_property: Dict[int, List[sqlite3.Row]] = {}
        for row in findings:
            if within_window(row["finding_date"], start, now):
                pid = coerce_int(row["property_id"], 0)
                findings_by_property.setdefault(pid, []).append(row)

        ranked: List[Dict[str, Union[int, float, str, List[str], Dict[str, int]]]] = []
        zip_context: Dict[str, sqlite3.Row] = {str(row["zip_code"]): row for row in zip_context_rows}

        for prop in properties:
            if (
                str(prop["address"] or "").strip().lower() == "unknown address"
                and str(prop["city"] or "").strip().lower() == "philadelphia"
                and str(prop["zip_code"] or "").strip() in {"00000", ""}
            ):
                continue
            pid = coerce_int(prop["id"], 0)
            property_complaints = complaints_by_property.get(pid, [])
            breakdown = risk_breakdown(prop, property_complaints, now)
            property_findings = findings_by_property.get(pid, [])

            if property_findings:
                latest_finding = property_findings[0]
                finding_text = str(latest_finding["summary"])
            else:
                finding_text = "No inspection findings logged in the period"

            item: Dict[str, Union[int, float, str, List[str], Dict[str, int]]] = {
                "property_id": pid,
                "address": prop["address"],
                "city": prop["city"],
                "zip_code": prop["zip_code"],
                "total_units": coerce_int(prop["total_units"], 0),
                "last_inspection_date": prop["last_inspection_date"] or "Never",
                "active_case_opened_at": prop["active_case_opened_at"] or "None",
                "rental_license_status": prop["rental_license_status"] or "Unknown",
                "rental_license_number": prop["rental_license_number"] or "",
                "rental_license_expiration": prop["rental_license_expiration"] or "",
                "assigned_team": prop["assigned_team"] or "",
                "assigned_worker": prop["assigned_worker"] or "",
                "worker_last_contact_at": prop["worker_last_contact_at"] or "",
                "worker_notes": prop["worker_notes"] or "",
            }
            ctx = zip_context.get(str(prop["zip_code"]))
            if ctx is not None:
                item["demand_index"] = round(float(ctx["demand_index"]), 1)
                item["supply_index"] = round(float(ctx["supply_index"]), 1)
                item["context_index"] = round(float(ctx["context_index"]), 1)
                item["complaints_per_100_units"] = round(float(ctx["complaints_per_100_units"]), 1)
            else:
                item["demand_index"] = 0.0
                item["supply_index"] = 0.0
                item["context_index"] = 0.0
                item["complaints_per_100_units"] = 0.0
            item.update(breakdown)
            item["summary"] = property_summary(item, finding_text)

            ranked.append(item)

        ranked.sort(key=lambda entry: float(entry["score"]), reverse=True)

        payload = {
            "period": {
                "months": months,
                "start_utc": start.replace(microsecond=0).isoformat(),
                "end_utc": now.replace(microsecond=0).isoformat(),
            },
            "priorities": ranked,
        }
        return self.send_json(HTTPStatus.OK, payload)


def run() -> None:
    init_db()
    server = ThreadingHTTPServer(("127.0.0.1", 8000), ComplaintHandler)
    print("Inspector dashboard running at http://127.0.0.1:8000")
    server.serve_forever()


if __name__ == "__main__":
    run()

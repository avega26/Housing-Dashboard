#!/usr/bin/env python3
import argparse
import csv
import io
import sqlite3
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from statistics import median

BASE = Path(__file__).resolve().parent.parent
DB_PATH = BASE / "data" / "housing_complaints.db"
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import app

LOCAL_311_REGISTRY = {
    "philly": {
        "source_name": "philly_311",
        "mode": "carto",
        "sql_candidates": [
            (
                "SELECT * FROM public_cases_fc "
                "WHERE requested_datetime >= '{since}' "
                "AND (lower(subject) like '%housing%' OR lower(subject) like '%property%' "
                "OR lower(request_type) like '%housing%' OR lower(request_type) like '%property%')"
            ),
            (
                "SELECT * FROM public_cases_fc "
                "WHERE requested_datetime >= '{since}' "
                "AND (lower(subject) like '%housing%' OR lower(subject) like '%property%')"
            ),
            (
                "SELECT * FROM public_cases_fc "
                "WHERE requested_datetime >= '{since}'"
            ),
            "SELECT * FROM public_cases_fc",
        ],
        "date_fields": ["requested_datetime", "created_date", "created_at", "date_created"],
        "defaults": {"city": "Philadelphia", "county": "Philadelphia"},
    },
}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return now_utc().replace(microsecond=0).isoformat()


def cutoff_date(months: int) -> str:
    dt = now_utc() - timedelta(days=months * 30)
    return dt.date().isoformat()


def parse_isoish(value: str) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    candidates = [text]
    if "T" not in text and " " not in text:
        candidates.append(text + "T00:00:00+00:00")
    for candidate in candidates:
        try:
            dt = datetime.fromisoformat(candidate)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


def get_first(row: Dict[str, str], keys: List[str], default: str = "") -> str:
    for key in keys:
        val = row.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return default


def to_float(value: str) -> Optional[float]:
    text = (value or "").strip().replace("$", "").replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def to_int(value: str) -> Optional[int]:
    f = to_float(value)
    if f is None:
        return None
    return int(f)


def detect_category(text: str) -> str:
    t = text.lower()
    if "lead" in t:
        return "mold"
    if "mold" in t or "moisture" in t:
        return "mold"
    if "heat" in t or "no heat" in t or "boiler" in t:
        return "heat"
    if "structur" in t or "collapse" in t or "ceiling" in t or "roof" in t:
        return "structural"
    if "pest" in t or "rodent" in t or "roach" in t:
        return "pests"
    if "landlord" in t or "owner" in t or "management" in t:
        return "unresponsive_landlord"
    if "trash" in t or "sanitation" in t or "living condition" in t:
        return "poor_living_conditions"
    return "other"


def detect_severity(category: str, text: str) -> int:
    t = text.lower()
    if any(word in t for word in ["imminent", "unsafe", "danger", "collapse", "critical"]):
        return 5
    if category == "structural":
        return 5
    if category in {"heat", "mold"}:
        return 4
    if category in {"pests", "poor_living_conditions"}:
        return 3
    if category == "unresponsive_landlord":
        return 2
    return 2


def case_status(value: str) -> str:
    t = value.lower()
    if any(word in t for word in ["closed", "complete", "resolved", "done"]):
        return "CLOSED"
    return "OPEN"


def fetch_carto_rows(sql: str) -> Iterable[Dict[str, str]]:
    base_url = "https://phl.carto.com/api/v2/sql"
    page = 0
    page_size = 5000

    while True:
        paged_sql = f"{sql} LIMIT {page_size} OFFSET {page * page_size}"
        query = urllib.parse.urlencode({"q": paged_sql, "format": "csv"})
        url = f"{base_url}?{query}"
        with urllib.request.urlopen(url, timeout=90) as resp:
            data = resp.read().decode("utf-8", errors="replace")
        reader = csv.DictReader(io.StringIO(data))
        rows = list(reader)
        if not rows:
            return
        for row in rows:
            yield row
        if len(rows) < page_size:
            return
        page += 1


def fetch_carto_rows_resilient(sql_candidates: List[str]) -> Iterable[Dict[str, str]]:
    last_error: Optional[Exception] = None
    for sql in sql_candidates:
        try:
            for row in fetch_carto_rows(sql):
                yield row
            return
        except HTTPError as err:
            last_error = err
            continue
    if last_error is not None:
        raise last_error
    return


def fetch_csv_rows_from_url(url: str) -> Iterable[Dict[str, str]]:
    with urllib.request.urlopen(url, timeout=90) as resp:
        data = resp.read().decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(data))
    for row in reader:
        yield row


def fetch_csv_rows_from_file(path: Path) -> Iterable[Dict[str, str]]:
    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            yield row


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_property(
    conn: sqlite3.Connection,
    address: str,
    city: str,
    county: str,
    zip_code: str,
) -> int:
    address = address or "Unknown address"
    city = city or "Unknown city"
    county = county or "Unknown county"
    zip_code = zip_code or "00000"
    existing = conn.execute(
        "SELECT id FROM properties WHERE address = ? AND city = ? AND zip_code = ?",
        (address, city, zip_code),
    ).fetchone()
    if existing:
        return int(existing["id"])
    cur = conn.execute(
        """
        INSERT INTO properties (
            address, city, county, zip_code, total_units, repeat_violations,
            created_at, lead_risk, asthma_complications, utility_shutoffs
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (address, city, county, zip_code, 1, 0, iso_now(), 0, 0, 0),
    )
    return int(cur.lastrowid)


def already_imported(conn: sqlite3.Connection, source: str, external_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM external_records WHERE source = ? AND external_id = ?",
        (source, external_id),
    ).fetchone()
    return row is not None


def mark_imported(
    conn: sqlite3.Connection,
    source: str,
    external_id: str,
    complaint_id: Optional[int] = None,
    finding_id: Optional[int] = None,
) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO external_records (
            source, external_id, complaint_id, finding_id, imported_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (source, external_id, complaint_id, finding_id, iso_now()),
    )


def import_philly_li_complaints(conn: sqlite3.Connection, months: int) -> Tuple[int, int]:
    since = cutoff_date(months)
    sql = f"SELECT * FROM complaints WHERE complaintdate >= '{since}'"
    complaints_added = 0

    for row in fetch_carto_rows(sql):
        external_id = get_first(row, ["complaintnumber", "objectid", "cartodb_id"])
        if not external_id or already_imported(conn, "philly_li_complaints", external_id):
            continue

        address = get_first(row, ["address"])
        if not address:
            continue
        city = "Philadelphia"
        county = "Philadelphia"
        zip_code = get_first(row, ["zip"], "00000")
        text = " | ".join(
            [
                get_first(row, ["complaintcodename"]),
                get_first(row, ["complaintcode"]),
                get_first(row, ["description"]),
            ]
        )
        filed_at = get_first(row, ["complaintdate"], iso_now())
        status = case_status(get_first(row, ["status"], "OPEN"))
        category = detect_category(text)
        severity = detect_severity(category, text)

        property_id = ensure_property(conn, address, city, county, zip_code)
        cur = conn.execute(
            """
            INSERT INTO property_complaints (
                property_id, filed_at, category, severity, description, case_status, resolved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (property_id, filed_at, category, severity, text[:800], status, None),
        )
        complaint_id = int(cur.lastrowid)
        mark_imported(conn, "philly_li_complaints", external_id, complaint_id=complaint_id)
        complaints_added += 1

    return complaints_added, 0


def import_philly_li_inspections(conn: sqlite3.Connection, months: int) -> Tuple[int, int]:
    since = cutoff_date(months)
    since_dt = now_utc() - timedelta(days=months * 30)
    sql_candidates = [
        f"SELECT * FROM case_investigations WHERE case_created_date >= '{since}'",
        f"SELECT * FROM case_investigations WHERE mostrecentinvestigationdate >= '{since}'",
        f"SELECT * FROM case_investigations WHERE investigation_date >= '{since}'",
        f"SELECT * FROM li_case_investigations WHERE case_created_date >= '{since}'",
        f"SELECT * FROM li_case_investigations WHERE mostrecentinvestigationdate >= '{since}'",
        f"SELECT * FROM li_case_investigations WHERE investigation_date >= '{since}'",
        f"SELECT * FROM inspections WHERE inspection_date >= '{since}'",
        "SELECT * FROM case_investigations",
        "SELECT * FROM li_case_investigations",
        "SELECT * FROM inspections",
    ]
    findings_added = 0

    for row in fetch_carto_rows_resilient(sql_candidates):
        finding_date = get_first(
            row,
            [
                "case_created_date",
                "mostrecentinvestigationdate",
                "investigation_date",
                "inspection_date",
                "date",
                "created_at",
            ],
            "",
        )
        external_id = get_first(
            row,
            [
                "case_number",
                "inspection_id",
                "investigation_id",
                "objectid",
                "cartodb_id",
            ],
        )
        if not external_id:
            external_id = "|".join(
                [
                    get_first(row, ["address", "addresskey", "property_address", "street_address"]),
                    finding_date,
                    get_first(row, ["casetype", "inspection_type", "investigationstatus", "case_type"]),
                    get_first(row, ["zip", "zip_code", "postal_code"], "00000"),
                ]
            )
        if not external_id or already_imported(conn, "philly_li_inspections", external_id):
            continue

        parsed_finding_dt = parse_isoish(finding_date)
        if parsed_finding_dt is not None and parsed_finding_dt < since_dt:
            continue

        address = get_first(
            row,
            ["address", "addresskey", "property_address", "street_address", "location"],
        )
        if not address:
            continue
        city = "Philadelphia"
        county = "Philadelphia"
        zip_code = get_first(row, ["zip", "zip_code", "postal_code"], "00000")
        if not finding_date:
            continue
        finding_type = get_first(
            row,
            ["casetype", "inspection_type", "investigationstatus", "case_type"],
            "inspection",
        )
        summary = " | ".join(
            [
                get_first(row, ["investigationstatus"]),
                get_first(row, ["casetype", "inspection_type", "case_type"]),
                get_first(row, ["violations", "violation_description", "description", "findings"]),
            ]
        )
        severity = detect_severity(detect_category(summary), summary)

        property_id = ensure_property(conn, address, city, county, zip_code)
        cur = conn.execute(
            """
            INSERT INTO findings (
                property_id, finding_date, finding_type, severity, summary
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (property_id, finding_date, finding_type, severity, summary[:800]),
        )
        finding_id = int(cur.lastrowid)
        conn.execute(
            "UPDATE properties SET last_inspection_date = ? WHERE id = ?",
            (finding_date[:10], property_id),
        )
        mark_imported(conn, "philly_li_inspections", external_id, finding_id=finding_id)
        findings_added += 1

    return 0, findings_added


def import_philly_li_violations(conn: sqlite3.Connection, months: int) -> Tuple[int, int]:
    since = cutoff_date(months)
    sql = (
        "SELECT * FROM violations "
        f"WHERE issue_date >= '{since}' "
        "AND lower(case_status) not like '%closed%'"
    )
    violations_per_property: Dict[int, int] = {}

    for row in fetch_carto_rows(sql):
        external_id = get_first(row, ["case_number", "objectid", "cartodb_id"])
        if not external_id or already_imported(conn, "philly_li_violations", external_id):
            continue

        address = get_first(row, ["address"])
        if not address:
            continue
        city = "Philadelphia"
        county = "Philadelphia"
        zip_code = get_first(row, ["zip"], "00000")
        property_id = ensure_property(conn, address, city, county, zip_code)
        violations_per_property[property_id] = violations_per_property.get(property_id, 0) + 1
        mark_imported(conn, "philly_li_violations", external_id)

    for property_id, count in violations_per_property.items():
        conn.execute(
            "UPDATE properties SET repeat_violations = COALESCE(repeat_violations, 0) + ? WHERE id = ?",
            (count, property_id),
        )

    return 0, 0


def import_philly_opa_assessment(conn: sqlite3.Connection) -> Tuple[int, int]:
    zip_rows = conn.execute("SELECT DISTINCT zip_code FROM properties WHERE county = 'Philadelphia'").fetchall()
    zips = sorted({str(row["zip_code"]).strip() for row in zip_rows if str(row["zip_code"]).strip()})
    if not zips:
        return 0, 0

    quoted_zips = ",".join([f"'{z}'" for z in zips if z and z != "00000"])
    if not quoted_zips:
        return 0, 0

    sql_candidates = [
        "SELECT * FROM opa_properties_public WHERE zip_code IN (" + quoted_zips + ")",
        "SELECT * FROM opa_properties_public WHERE zip IN (" + quoted_zips + ")",
        "SELECT * FROM opa_property_assessments WHERE zip_code IN (" + quoted_zips + ")",
        "SELECT * FROM opa_property_assessments WHERE zip IN (" + quoted_zips + ")",
    ]

    updated = 0
    for row in fetch_carto_rows_resilient(sql_candidates):
        external_id = get_first(
            row,
            ["opa_account_num", "account_num", "parcel_number", "registry_number", "objectid", "cartodb_id"],
        )
        if not external_id:
            continue
        if already_imported(conn, "philly_opa_assessment", external_id):
            continue

        address = get_first(row, ["street_address", "address", "location"])
        zip_code = get_first(row, ["zip_code", "zip", "zipcode"], "00000")
        if not address:
            continue
        existing = conn.execute(
            "SELECT id, total_units, year_built, ownership_info FROM properties WHERE address = ? AND zip_code = ?",
            (address, zip_code),
        ).fetchone()
        if existing is None:
            continue
        property_id = int(existing["id"])

        owner = get_first(row, ["owners", "owner_1", "owner_name", "owner"])
        year_built = to_int(get_first(row, ["year_built", "yearbuilt"]))
        units = to_int(get_first(row, ["number_of_units", "unit_count", "units"]))
        market_value = to_float(get_first(row, ["market_value", "market_val", "total_market_value"]))
        assessed_value = to_float(get_first(row, ["assessed_value", "taxable_value", "total_assessment"]))
        land_use = get_first(row, ["market_value_description", "land_use", "category_code_description"])

        conn.execute(
            """
            UPDATE properties
            SET
                ownership_info = CASE WHEN COALESCE(NULLIF(ownership_info, ''), '') = '' AND ? != '' THEN ? ELSE ownership_info END,
                year_built = CASE WHEN year_built IS NULL AND ? IS NOT NULL THEN ? ELSE year_built END,
                total_units = CASE WHEN ? IS NOT NULL AND ? > total_units THEN ? ELSE total_units END,
                market_value = CASE WHEN ? IS NOT NULL THEN ? ELSE market_value END,
                assessed_value = CASE WHEN ? IS NOT NULL THEN ? ELSE assessed_value END,
                land_use = CASE WHEN ? != '' THEN ? ELSE land_use END
            WHERE id = ?
            """,
            (
                owner,
                owner,
                year_built,
                year_built,
                units,
                units or 0,
                units or 0,
                market_value,
                market_value,
                assessed_value,
                assessed_value,
                land_use,
                land_use,
                property_id,
            ),
        )
        mark_imported(conn, "philly_opa_assessment", external_id)
        updated += 1

    return updated, 0


def normalize_rental_status(text: str, expiration: str) -> str:
    t = (text or "").strip().lower()
    if any(k in t for k in ["active", "issued", "current"]):
        status = "Registered-Current"
    elif any(k in t for k in ["expired", "lapsed"]):
        status = "Registered-Expired"
    elif any(k in t for k in ["inactive", "revoked", "denied", "suspended"]):
        status = "Registered-NotCurrent"
    else:
        status = "Unknown"
    exp = parse_isoish(expiration or "")
    if exp is not None and exp < now_utc() and status == "Registered-Current":
        status = "Registered-Expired"
    return status


def import_philly_rental_licenses(conn: sqlite3.Connection) -> Tuple[int, int]:
    zip_rows = conn.execute("SELECT DISTINCT zip_code FROM properties WHERE city = 'Philadelphia'").fetchall()
    zips = sorted({str(row["zip_code"]).strip() for row in zip_rows if str(row["zip_code"]).strip()})
    if not zips:
        return 0, 0
    quoted_zips = ",".join([f"'{z}'" for z in zips if z and z != "00000"])
    if not quoted_zips:
        return 0, 0

    sql_candidates = [
        "SELECT * FROM licenses WHERE lower(licensetype) like '%rental%' AND zip IN (" + quoted_zips + ")",
        "SELECT * FROM licenses WHERE lower(license_type) like '%rental%' AND zip_code IN (" + quoted_zips + ")",
        "SELECT * FROM business_licenses WHERE lower(license_type) like '%rental%' AND zip_code IN (" + quoted_zips + ")",
    ]

    updated = 0
    for row in fetch_carto_rows_resilient(sql_candidates):
        external_id = get_first(
            row,
            ["license_number", "licensenumber", "licenseid", "objectid", "cartodb_id"],
        )
        if not external_id:
            continue
        if already_imported(conn, "philly_rental_licenses", external_id):
            continue

        address = get_first(row, ["address", "business_address", "street_address"])
        zip_code = get_first(row, ["zip", "zip_code", "zipcode"], "00000")
        if not address:
            continue
        prop = conn.execute(
            "SELECT id FROM properties WHERE address = ? AND zip_code = ?",
            (address, zip_code),
        ).fetchone()
        if prop is None:
            continue
        property_id = int(prop["id"])

        license_number = get_first(row, ["license_number", "licensenumber", "licenseid"])
        raw_status = get_first(row, ["status", "license_status"])
        expiration = get_first(row, ["licenseexpirationdate", "expiration_date", "expiry_date"])
        status = normalize_rental_status(raw_status, expiration)

        conn.execute(
            """
            UPDATE properties
            SET rental_license_status = ?, rental_license_number = ?, rental_license_expiration = ?
            WHERE id = ?
            """,
            (status, license_number, expiration, property_id),
        )
        mark_imported(conn, "philly_rental_licenses", external_id)
        updated += 1

    return updated, 0


def compute_philly_zip_context(conn: sqlite3.Connection, months: int) -> None:
    cutoff = cutoff_date(months)
    zip_property_rows = conn.execute(
        """
        SELECT zip_code, COUNT(*) AS properties_count, SUM(total_units) AS units_count,
               AVG(total_units) AS avg_units_per_property, AVG(market_value) AS avg_market_value
        FROM properties
        WHERE county = 'Philadelphia'
        GROUP BY zip_code
        """
    ).fetchall()
    zip_complaint_rows = conn.execute(
        """
        SELECT p.zip_code AS zip_code, COUNT(c.id) AS complaints_24m
        FROM property_complaints c
        JOIN properties p ON p.id = c.property_id
        WHERE p.county = 'Philadelphia' AND substr(c.filed_at, 1, 10) >= ?
        GROUP BY p.zip_code
        """,
        (cutoff,),
    ).fetchall()
    zip_market_rows = conn.execute(
        """
        SELECT zip_code, market_value
        FROM properties
        WHERE county = 'Philadelphia' AND market_value IS NOT NULL
        """
    ).fetchall()

    complaints_by_zip = {str(r["zip_code"]): int(r["complaints_24m"]) for r in zip_complaint_rows}
    market_values_by_zip: Dict[str, List[float]] = {}
    for row in zip_market_rows:
        z = str(row["zip_code"])
        market_values_by_zip.setdefault(z, []).append(float(row["market_value"]))

    per100_values = []
    median_values = []
    computed_rows = []
    for row in zip_property_rows:
        z = str(row["zip_code"])
        units = max(1, int(row["units_count"] or 0))
        complaints = complaints_by_zip.get(z, 0)
        complaints_per_100_units = round((complaints / units) * 100.0, 2)
        mv_list = market_values_by_zip.get(z, [])
        zip_median_market_value = round(median(mv_list), 2) if mv_list else None

        per100_values.append(complaints_per_100_units)
        if zip_median_market_value is not None:
            median_values.append(zip_median_market_value)

        computed_rows.append(
            {
                "zip_code": z,
                "properties_count": int(row["properties_count"] or 0),
                "units_count": units,
                "avg_units_per_property": round(float(row["avg_units_per_property"] or 0), 2),
                "complaints_24m": complaints,
                "complaints_per_100_units": complaints_per_100_units,
                "median_market_value": zip_median_market_value,
            }
        )

    min_per100 = min(per100_values) if per100_values else 0.0
    max_per100 = max(per100_values) if per100_values else 1.0
    min_mv = min(median_values) if median_values else 0.0
    max_mv = max(median_values) if median_values else 1.0

    def normalize(value: float, vmin: float, vmax: float) -> float:
        if vmax <= vmin:
            return 0.0
        return ((value - vmin) / (vmax - vmin)) * 100.0

    for row in computed_rows:
        demand_index = normalize(row["complaints_per_100_units"], min_per100, max_per100)
        if row["median_market_value"] is None:
            supply_index = 50.0
        else:
            value_position = normalize(row["median_market_value"], min_mv, max_mv)
            supply_index = 100.0 - value_position
        context_index = round((0.65 * demand_index) + (0.35 * supply_index), 1)

        conn.execute(
            """
            INSERT INTO philly_zip_context (
                zip_code, complaints_24m, properties_count, units_count,
                complaints_per_100_units, median_market_value, avg_units_per_property,
                demand_index, supply_index, context_index, computed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(zip_code) DO UPDATE SET
                complaints_24m = excluded.complaints_24m,
                properties_count = excluded.properties_count,
                units_count = excluded.units_count,
                complaints_per_100_units = excluded.complaints_per_100_units,
                median_market_value = excluded.median_market_value,
                avg_units_per_property = excluded.avg_units_per_property,
                demand_index = excluded.demand_index,
                supply_index = excluded.supply_index,
                context_index = excluded.context_index,
                computed_at = excluded.computed_at
            """,
            (
                row["zip_code"],
                row["complaints_24m"],
                row["properties_count"],
                row["units_count"],
                row["complaints_per_100_units"],
                row["median_market_value"],
                row["avg_units_per_property"],
                round(demand_index, 1),
                round(supply_index, 1),
                context_index,
                iso_now(),
            ),
        )


def import_local_311_city(conn: sqlite3.Connection, city_key: str, months: int) -> Tuple[int, int]:
    if city_key not in LOCAL_311_REGISTRY:
        raise ValueError(f"Unknown local 311 city adapter: {city_key}")

    config = LOCAL_311_REGISTRY[city_key]
    since_dt = now_utc() - timedelta(days=months * 30)
    complaints_added = 0
    source_name = config["source_name"]

    if config["mode"] == "carto":
        sql_candidates = config.get("sql_candidates")
        if not sql_candidates:
            sql_candidates = [config["sql"]]
        sql_candidates = [sql.format(since=cutoff_date(months)) for sql in sql_candidates]
        rows = fetch_carto_rows_resilient(sql_candidates)
    elif config["mode"] == "csv_url":
        rows = fetch_csv_rows_from_url(config["url"])
    else:
        raise ValueError(f"Unsupported mode for {city_key}: {config['mode']}")

    for row in rows:
        external_id = get_first(
            row,
            [
                "service_request_id",
                "request_id",
                "id",
                "case_id",
                "objectid",
                "cartodb_id",
            ],
        )
        if not external_id or already_imported(conn, source_name, external_id):
            continue

        filed_at = get_first(
            row,
            config.get("date_fields", ["requested_datetime", "created_date", "created_at", "date_created"]),
            iso_now(),
        )
        filed_dt = parse_isoish(filed_at)
        if filed_dt and filed_dt < since_dt:
            continue

        address = get_first(
            row,
            [
                "address",
                "street_address",
                "service_address",
                "requested_address",
                "address_1",
                "street_name",
                "location",
            ],
        )
        if not address:
            continue
        city = get_first(row, ["city", "municipality"], config["defaults"]["city"])
        county = get_first(row, ["county"], config["defaults"]["county"])
        zip_code = get_first(row, ["zip_code", "zipcode", "postal_code", "zip"], "00000")

        text = " | ".join(
            [
                get_first(row, ["subject", "category", "issue_category"]),
                get_first(row, ["request_type", "request", "issue_type"]),
                get_first(row, ["service_name"]),
                get_first(row, ["description", "status_notes", "issue_description"]),
            ]
        )

        status = case_status(get_first(row, ["status", "resolution_status", "final_status"], "OPEN"))
        category = detect_category(text)
        severity = detect_severity(category, text)

        property_id = ensure_property(conn, address, city, county, zip_code)
        cur = conn.execute(
            """
            INSERT INTO property_complaints (
                property_id, filed_at, category, severity, description, case_status, resolved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (property_id, filed_at, category, severity, text[:800], status, None),
        )
        complaint_id = int(cur.lastrowid)
        mark_imported(conn, source_name, external_id, complaint_id=complaint_id)
        complaints_added += 1

    return complaints_added, 0


def score_to_finding_severity(score: float) -> int:
    if score < 40:
        return 5
    if score < 60:
        return 4
    if score < 75:
        return 3
    if score < 90:
        return 2
    return 1


def import_hud_reac_csv(conn: sqlite3.Connection, months: int, rows: Iterable[Dict[str, str]], source_label: str) -> Tuple[int, int]:
    since_dt = now_utc() - timedelta(days=months * 30)
    findings_added = 0

    for row in rows:
        state = get_first(row, ["state", "st", "state_code"]).upper()
        if state and state != "PA":
            continue

        inspection_date = get_first(
            row,
            ["inspection_date", "release_date", "last_inspection_date", "date"],
            "",
        )
        if not inspection_date:
            continue
        inspection_dt = parse_isoish(inspection_date)
        if inspection_dt and inspection_dt < since_dt:
            continue

        external_id = get_first(
            row,
            ["inspection_id", "property_id", "project_number", "fha_number", "id"],
        )
        if not external_id:
            external_id = (
                get_first(row, ["property_name"], "unknown")
                + "|"
                + inspection_date[:10]
                + "|"
                + get_first(row, ["zip", "zip_code", "postal_code"], "00000")
            )

        source_name = "hud_reac"
        if already_imported(conn, source_name, external_id):
            continue

        address = get_first(
            row,
            ["address", "street_address", "property_address", "address1"],
            get_first(row, ["property_name"], "HUD-assisted property"),
        )
        city = get_first(row, ["city", "property_city"], "Unknown city")
        county = get_first(row, ["county", "county_name"], "Unknown county")
        zip_code = get_first(row, ["zip", "zip_code", "postal_code"], "00000")

        score_text = get_first(row, ["score", "inspection_score", "reac_score", "physical_inspection_score"], "0")
        try:
            score = float(score_text)
        except ValueError:
            score = 0.0

        property_id = ensure_property(conn, address, city, county, zip_code)

        owner_name = get_first(row, ["owner_name", "owner", "ownership"], "")
        if owner_name:
            conn.execute(
                "UPDATE properties SET ownership_info = COALESCE(NULLIF(ownership_info, ''), ?) WHERE id = ?",
                (owner_name, property_id),
            )

        units_text = get_first(row, ["units", "total_units", "unit_count"], "")
        try:
            units = int(float(units_text))
        except ValueError:
            units = 0
        if units > 0:
            conn.execute(
                "UPDATE properties SET total_units = CASE WHEN total_units <= 1 THEN ? ELSE total_units END WHERE id = ?",
                (units, property_id),
            )

        finding_type = "hud_reac_inspection"
        summary = (
            f"HUD REAC import ({source_label}): score {score}. "
            + get_first(row, ["status", "inspection_result", "comments"], "No additional notes")
        )
        severity = score_to_finding_severity(score)

        cur = conn.execute(
            """
            INSERT INTO findings (
                property_id, finding_date, finding_type, severity, summary
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (property_id, inspection_date, finding_type, severity, summary[:800]),
        )
        finding_id = int(cur.lastrowid)
        conn.execute(
            "UPDATE properties SET last_inspection_date = ? WHERE id = ?",
            (inspection_date[:10], property_id),
        )

        if score < 60:
            conn.execute(
                "UPDATE properties SET repeat_violations = COALESCE(repeat_violations, 0) + 1 WHERE id = ?",
                (property_id,),
            )

        mark_imported(conn, source_name, external_id, finding_id=finding_id)
        findings_added += 1

    return 0, findings_added


def import_hud_reac(
    conn: sqlite3.Connection,
    months: int,
    csv_file: Optional[str],
    csv_url: Optional[str],
) -> Tuple[int, int]:
    if csv_file:
        rows = fetch_csv_rows_from_file(Path(csv_file))
        return import_hud_reac_csv(conn, months, rows, f"file:{csv_file}")
    if csv_url:
        rows = fetch_csv_rows_from_url(csv_url)
        return import_hud_reac_csv(conn, months, rows, f"url:{csv_url}")

    raise ValueError(
        "hud_reac requires --hud-reac-csv-file or --hud-reac-csv-url. "
        "HUD publishes REAC inspection data in downloadable files; export to CSV if needed."
    )


def run(
    selected_sources: List[str],
    months: int,
    hud_reac_csv_file: Optional[str],
    hud_reac_csv_url: Optional[str],
) -> None:
    app.init_db()
    with get_conn() as conn:
        total_complaints = 0
        total_findings = 0
        failed_sources: List[Tuple[str, str]] = []
        for source in selected_sources:
            try:
                if source == "philly_311":
                    c, f = import_local_311_city(conn, "philly", months)
                elif source == "philly_li_complaints":
                    c, f = import_philly_li_complaints(conn, months)
                elif source == "philly_li_inspections":
                    c, f = import_philly_li_inspections(conn, months)
                elif source == "philly_li_violations":
                    c, f = import_philly_li_violations(conn, months)
                elif source == "philly_opa_assessment":
                    c, f = import_philly_opa_assessment(conn)
                elif source == "philly_rental_licenses":
                    c, f = import_philly_rental_licenses(conn)
                elif source == "hud_reac":
                    c, f = import_hud_reac(conn, months, hud_reac_csv_file, hud_reac_csv_url)
                else:
                    raise ValueError(f"Unsupported source: {source}")
            except Exception as err:
                conn.rollback()
                failed_sources.append((source, str(err)))
                print(f"{source}: FAILED ({err})")
                continue

            total_complaints += c
            total_findings += f
            print(f"{source}: complaints+{c}, findings+{f}")
            conn.commit()

        try:
            compute_philly_zip_context(conn, months)
            print("philly_zip_context: recomputed demand/supply/context metrics.")
            conn.commit()
        except Exception as err:
            conn.rollback()
            failed_sources.append(("philly_zip_context", str(err)))
            print(f"philly_zip_context: FAILED ({err})")

    if failed_sources:
        print("Completed with failures:")
        for src, msg in failed_sources:
            print(f"  - {src}: {msg}")
    print(f"Done. Imported complaints={total_complaints}, findings={total_findings}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import Philadelphia public open-data records into the dashboard DB.")
    parser.add_argument(
        "--months",
        type=int,
        default=24,
        help="Rolling window in months (default: 24).",
    )
    parser.add_argument(
        "--source",
        action="append",
        choices=[
            "philly_311",
            "philly_li_complaints",
            "philly_li_inspections",
            "philly_li_violations",
            "philly_opa_assessment",
            "philly_rental_licenses",
            "hud_reac",
        ],
        help="One or more sources. If omitted, Philadelphia core sources are imported.",
    )
    parser.add_argument(
        "--hud-reac-csv-file",
        help="Local CSV file exported from HUD REAC inspection data.",
    )
    parser.add_argument(
        "--hud-reac-csv-url",
        help="Direct CSV URL for HUD REAC inspection data.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    sources = args.source or [
        "philly_311",
        "philly_li_complaints",
        "philly_li_inspections",
        "philly_li_violations",
        "philly_opa_assessment",
        "philly_rental_licenses",
    ]
    run(
        sources,
        max(1, min(36, args.months)),
        args.hud_reac_csv_file,
        args.hud_reac_csv_url,
    )

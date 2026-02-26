# Philadelphia Housing Early-Warning Dashboard

This project is a predictive, inspector-focused website for Philadelphia housing enforcement teams.
It ranks properties by early-warning risk using a rolling **24-month** complaint and findings window.
Public complaint intake is disabled in this dashboard.

## Priority criteria used

The dashboard score combines:

- Complaints per unit
- Repeat violations per unit
- Days since last inspection
- Whether a case is still open and how long it has been open
- Complaint severity and issue category:
  - heat
  - mold
  - structural
  - pests
  - unresponsive landlord
  - poor living conditions
- Lead-risk flag
- Asthma-related complications
- Utility shutoff events (24 months)

Scoring is unit-adjusted so larger properties are evaluated relative to unit count.
The model is designed to support proactive intervention before major building safety events.

Each property receives a label:

- `Low`
- `Medium`
- `High`
- `Criterial`

## Accessible summary

For each property, the dashboard generates a plain-language summary with:

- number of complaints in the period
- complaints per unit
- repeat violations
- open-case age
- last inspection age
- top issue types
- latest findings summary

## Dashboard workflow

- Inspectors view a ranked priority list.
- Inspectors can filter by one or more counties.
- Public property/permit entry forms are not shown in the dashboard UI.
- Each row includes an `Add Finding` action button that opens a property-tied modal form.
- Each row includes an `Edit Units` action so inspectors can correct unit counts used in risk scoring.
- Each row includes `View Details`, opening a property profile popup with ownership info, year built, permit history, and prior inspections.
- Each row includes `View Summary`, opening a plain-language paragraph summary of risk signals and what findings suggest.
- `View Summary` includes a `Rewrite Summary` action for an alternate narrative wording.
- The dashboard score is normalized to `0-100`, with an in-app score info dialog explaining the formula.

## Data model

- `properties`: unit count, repeat violations, last inspection date
- `properties`: year built, ownership info, lead-risk, asthma complications, utility shutoffs
- `properties`: rental license status/number/expiration and assigned city worker/team tracking
- `property_complaints`: category, severity, case status, filed date
- `findings`: inspection findings and severity
- `permits`: permit history records
- `external_records`: dedupe keys for imported public records
- `philly_zip_context`: demand/supply/context indicators by ZIP code

SQLite database file: `data/housing_complaints.db`

## Run

```bash
cd "/Users/sora/Documents/State PA project"
python3 app.py
```

Open `http://127.0.0.1:8000`

## Key API routes

- `GET /api/dashboard?months=24`
- `GET /api/properties`
- `GET /api/properties/{id}/details`
- `POST /api/properties`
- `POST /api/findings`
- `POST /api/permits`

## Open-data import

Use the importer to load 24-month public records into the dashboard database:

```bash
python3 scripts/import_open_data.py --months 24
```

Supported adapters:

- `philly_311`
- `philly_li_complaints`
- `philly_li_inspections`
- `philly_li_violations`
- `philly_opa_assessment`
- `philly_rental_licenses`
- `hud_reac` (requires CSV file or URL)

Examples:

```bash
python3 scripts/import_open_data.py --months 24 --source philly_311 --source philly_li_complaints --source philly_opa_assessment
python3 scripts/import_open_data.py --months 24 --source hud_reac --hud-reac-csv-file /absolute/path/reac_pa.csv
```

Reference links and source notes: [OPEN_DATA_SOURCES.md](/Users/sora/Documents/State%20PA%20project/OPEN_DATA_SOURCES.md)

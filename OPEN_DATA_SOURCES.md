# Philadelphia Data Sources For This Dashboard

This dashboard is now focused on **Philadelphia only** and combines multiple OpenDataPhilly/CARTO feeds to estimate:

- property-level risk
- neighborhood demand pressure
- supply/context stress at ZIP level

## Active integrated sources

1. Philadelphia 311 service requests (`public_cases_fc`)
   - [Dataset](https://www.opendataphilly.org/datasets/311-service-and-information-requests/)
   - Imported into `property_complaints`
   - Source key: `philly_311`

2. Philadelphia L&I complaints (`complaints`)
   - [Dataset](https://www.opendataphilly.org/datasets/licences-and-inspections-complaints/)
   - Imported into `property_complaints`
   - Source key: `philly_li_complaints`

3. Philadelphia L&I case investigations (`case_investigations`)
   - [Dataset](https://www.opendataphilly.org/datasets/licences-and-inspections-cases-with-investigations/)
   - Imported into `findings`
   - Source key: `philly_li_inspections`

4. Philadelphia L&I violations (`violations`)
   - [Dataset](https://www.opendataphilly.org/datasets/licenses-and-inspections-violations/)
   - Imported into `properties.repeat_violations`
   - Source key: `philly_li_violations`

5. Philadelphia OPA property assessment data (table variants)
   - OpenDataPhilly / CARTO property assessment tables (adapter tries common table names and column variants)
   - Enriches properties with ownership, year built, market/assessed value, land use, and unit counts
   - Source key: `philly_opa_assessment`

6. Philadelphia rental license records (L&I license tables)
   - OpenDataPhilly / CARTO business license tables with rental license type filtering
   - Enriches `rental_license_status`, `rental_license_number`, and expiration tracking
   - Source key: `philly_rental_licenses`

## Context model generated from combined data

After import, the script computes `philly_zip_context`:

- `demand_index` (0-100): complaint pressure by ZIP (`complaints_per_100_units`)
- `supply_index` (0-100): market-value stress proxy
- `context_index` (0-100): weighted blend of demand + supply

These values are attached to dashboard rows and included in property summaries.

## Optional supplemental source

- HUD REAC inspection CSV
  - [HUD REAC data pages](https://www.huduser.gov/portal/datasets/reac/reac_score.html)
  - Imported as findings (`hud_reac_inspection`)
  - Source key: `hud_reac`

## Import commands

Full Philadelphia pipeline:

```bash
cd "/Users/sora/Documents/State PA project"
python3 scripts/import_open_data.py --months 24
```

Run only selected Philadelphia feeds:

```bash
python3 scripts/import_open_data.py --months 24 --source philly_311 --source philly_li_complaints --source philly_opa_assessment
```

Add HUD REAC CSV:

```bash
python3 scripts/import_open_data.py --months 24 --source hud_reac --hud-reac-csv-file /absolute/path/reac_pa.csv
```

"""
Load CDC NHANES data into BigQuery.

Downloads SAS transport files (.xpt) from the CDC website, converts them
to DataFrames via pyreadstat, and loads them into a BigQuery dataset.

Usage:
  # Load all components for a single survey cycle
  python load_nhanes.py --project=my-project --cycle=2017-2018

  # Load specific components
  python load_nhanes.py --project=my-project --cycle=2017-2018 --components=demographics,laboratory

  # Load all available cycles (1999-2000 through 2021-2023)
  python load_nhanes.py --project=my-project --all-cycles

  # Dry run — list what would be loaded
  python load_nhanes.py --project=my-project --cycle=2017-2018 --dry-run
"""
import argparse
import io
import sys
import tempfile
from pathlib import Path

import pandas as pd
import pyreadstat
import requests
from google.cloud import bigquery


# ─── NHANES catalog ─────────────────────────────────────────────────────────
# Each cycle has components grouped by category.
# Download URL: https://wwwn.cdc.gov/Nchs/Data/Nhanes/Public/{year}/DataFiles/{file}.XPT
# Full table list: https://wwwn.cdc.gov/nchs/nhanes/search/datapage.aspx

NHANES_CATALOG = {
    "2021-2023": {
        "demographics": [
            ("DEMO_L", "Demographic Variables & Sample Weights"),
        ],
        "examination": [
            ("BMX_L", "Body Measures"),
            ("BPXO_L", "Blood Pressure - Oscillometric"),
        ],
        "laboratory": [
            ("CBC_L", "Complete Blood Count"),
            ("ALB_CR_L", "Albumin & Creatinine - Urine"),
            ("HDL_L", "Cholesterol - HDL"),
            ("TRIGLY_L", "Cholesterol - LDL & Triglycerides"),
            ("TCHOL_L", "Cholesterol - Total"),
            ("AGP_L", "Alpha-1-Acid Glycoprotein"),
        ],
        "questionnaire": [
            ("DIQ_L", "Diabetes"),
            ("BPQ_L", "Blood Pressure & Cholesterol"),
            ("MCQ_L", "Medical Conditions"),
            ("SMQ_L", "Smoking - Cigarette Use"),
            ("ALQ_L", "Alcohol Use"),
            ("DPQ_L", "Mental Health - Depression Screener"),
            ("HIQ_L", "Health Insurance"),
            ("PAQ_L", "Physical Activity"),
        ],
        "dietary": [
            ("DR1TOT_L", "Dietary Interview - Total Nutrient Intakes, Day 1"),
            ("DR2TOT_L", "Dietary Interview - Total Nutrient Intakes, Day 2"),
        ],
    },
    "2017-2018": {
        "demographics": [
            ("DEMO_J", "Demographic Variables & Sample Weights"),
        ],
        "dietary": [
            ("DR1TOT_J", "Dietary Interview - Total Nutrient Intakes, Day 1"),
            ("DR2TOT_J", "Dietary Interview - Total Nutrient Intakes, Day 2"),
            ("DR1IFF_J", "Dietary Interview - Individual Foods, Day 1"),
        ],
        "examination": [
            ("BMX_J", "Body Measures"),
            ("BPX_J", "Blood Pressure"),
        ],
        "laboratory": [
            ("CBC_J", "Complete Blood Count"),
            ("BIOPRO_J", "Standard Biochemistry Profile"),
            ("GHB_J", "Glycohemoglobin (HbA1c)"),
            ("TRIGLY_J", "Cholesterol - LDL, Triglycerides & Apoliprotein B"),
            ("HDL_J", "Cholesterol - HDL"),
            ("GLU_J", "Plasma Fasting Glucose"),
            ("INS_J", "Insulin"),
            ("FERTIN_J", "Ferritin"),
            ("FOLATE_J", "Folate - RBC & Serum"),
            ("VID_J", "Vitamin D"),
        ],
        "questionnaire": [
            ("DIQ_J", "Diabetes"),
            ("BPQ_J", "Blood Pressure & Cholesterol"),
            ("MCQ_J", "Medical Conditions"),
            ("SMQ_J", "Smoking - Cigarette Use"),
            ("ALQ_J", "Alcohol Use"),
            ("PAQ_J", "Physical Activity"),
            ("SLQ_J", "Sleep Disorders"),
            ("DPQ_J", "Mental Health - Depression Screener"),
            ("HIQ_J", "Health Insurance"),
            ("HUQ_J", "Hospital Utilization & Access to Care"),
        ],
    },
    "2015-2016": {
        "demographics": [("DEMO_I", "Demographic Variables & Sample Weights")],
        "examination": [("BMX_I", "Body Measures"), ("BPX_I", "Blood Pressure")],
        "laboratory": [
            ("CBC_I", "Complete Blood Count"),
            ("BIOPRO_I", "Standard Biochemistry Profile"),
            ("GHB_I", "Glycohemoglobin"),
            ("TRIGLY_I", "Cholesterol - LDL & Triglycerides"),
            ("HDL_I", "Cholesterol - HDL"),
        ],
        "questionnaire": [
            ("DIQ_I", "Diabetes"),
            ("BPQ_I", "Blood Pressure & Cholesterol"),
            ("MCQ_I", "Medical Conditions"),
            ("SMQ_I", "Smoking"),
            ("DPQ_I", "Depression Screener"),
        ],
    },
    "2013-2014": {
        "demographics": [("DEMO_H", "Demographic Variables & Sample Weights")],
        "examination": [("BMX_H", "Body Measures"), ("BPX_H", "Blood Pressure")],
        "laboratory": [
            ("CBC_H", "Complete Blood Count"),
            ("BIOPRO_H", "Standard Biochemistry Profile"),
            ("GHB_H", "Glycohemoglobin"),
        ],
        "questionnaire": [
            ("DIQ_H", "Diabetes"),
            ("MCQ_H", "Medical Conditions"),
            ("SMQ_H", "Smoking"),
            ("DPQ_H", "Depression Screener"),
        ],
    },
}

# Extend with earlier cycles using the same pattern
for cycle, suffix in [
    ("2011-2012", "G"), ("2009-2010", "F"), ("2007-2008", "E"),
    ("2005-2006", "D"), ("2003-2004", "C"), ("2001-2002", "B"),
    ("1999-2000", ""),
]:
    demo_file = f"DEMO_{suffix}" if suffix else "DEMO"
    NHANES_CATALOG[cycle] = {
        "demographics": [(demo_file, "Demographic Variables & Sample Weights")],
    }


# The public-facing URLs (wwwn.cdc.gov/Nchs/Nhanes/...) serve HTML.
# The actual XPT downloads live under /Nchs/Data/Nhanes/Public/{start_year}/DataFiles/
CDC_BASE_URL = "https://wwwn.cdc.gov/Nchs/Data/Nhanes/Public"

# Map cycle → start year for the download URL
CYCLE_YEAR = {
    "2021-2023": "2021", "2017-2020": "2017", "2017-2018": "2017",
    "2015-2016": "2015", "2013-2014": "2013", "2011-2012": "2011",
    "2009-2010": "2009", "2007-2008": "2007", "2005-2006": "2005",
    "2003-2004": "2003", "2001-2002": "2001", "1999-2000": "1999",
}
BQ_DATASET = "nhanes"


def download_xpt(cycle: str, filename: str) -> pd.DataFrame:
    """Download an XPT file from CDC and return as DataFrame."""
    start_year = CYCLE_YEAR.get(cycle, cycle.split("-")[0])
    url = f"{CDC_BASE_URL}/{start_year}/DataFiles/{filename}.XPT"
    print(f"    Downloading {filename}.XPT ...", end=" ", flush=True)

    response = requests.get(url, timeout=120)
    # Some files use lowercase .xpt
    if response.status_code != 200 or b"<!DOCTYPE" in response.content[:50]:
        url_lower = f"{CDC_BASE_URL}/{start_year}/DataFiles/{filename}.xpt"
        response = requests.get(url_lower, timeout=120)
    if response.status_code != 200 or b"<!DOCTYPE" in response.content[:50]:
        print(f"FAILED (got HTML or {response.status_code})")
        raise RuntimeError(f"Could not download {filename} for cycle {cycle}")

    size_mb = len(response.content) / (1024 * 1024)
    print(f"{size_mb:.1f} MB", end=" ", flush=True)

    with tempfile.NamedTemporaryFile(suffix=".xpt") as tmp:
        tmp.write(response.content)
        tmp.flush()
        try:
            df, meta = pyreadstat.read_xport(tmp.name, encoding="latin-1")
        except Exception:
            # Fallback: pandas SAS reader handles more encoding variants
            tmp.seek(0)
            df = pd.read_sas(tmp.name, format="xport", encoding="latin-1")

    print(f"→ {len(df)} rows, {len(df.columns)} cols")
    return df


def load_to_bigquery(
    client: bigquery.Client,
    df: pd.DataFrame,
    project: str,
    table_id: str,
    description: str,
) -> bigquery.LoadJob:
    """Load a DataFrame into BigQuery, replacing existing data."""
    full_table_id = f"{project}.{BQ_DATASET}.{table_id}"

    job_config = bigquery.LoadJobConfig(
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        autodetect=True,
    )

    # BigQuery doesn't like NaN in integer-like columns; convert to nullable Int64
    for col in df.columns:
        if df[col].dtype == "float64" and df[col].dropna().apply(float.is_integer).all():
            df[col] = df[col].astype("Int64")

    print(f"    Loading → {full_table_id} ...", end=" ", flush=True)
    job = client.load_table_from_dataframe(df, full_table_id, job_config=job_config)
    job.result()

    table = client.get_table(full_table_id)
    table.description = description
    client.update_table(table, ["description"])

    print(f"✓ ({table.num_rows} rows)")
    return job


def ensure_dataset(client: bigquery.Client, project: str, location: str = "US"):
    """Create the NHANES dataset if it doesn't exist."""
    dataset_id = f"{project}.{BQ_DATASET}"
    dataset = bigquery.Dataset(dataset_id)
    dataset.location = location
    dataset.description = (
        "CDC National Health and Nutrition Examination Survey (NHANES). "
        "Loaded from https://wwwn.cdc.gov/nchs/nhanes/default.aspx. "
        "All tables linkable by SEQN (respondent sequence number)."
    )
    try:
        client.create_dataset(dataset, exists_ok=True)
        print(f"  Dataset ready: {dataset_id}")
    except Exception as e:
        print(f"  Dataset error: {e}")
        raise


def load_cycle(
    client: bigquery.Client,
    project: str,
    cycle: str,
    components: list[str] | None = None,
    dry_run: bool = False,
):
    """Load all tables for a given NHANES cycle."""
    if cycle not in NHANES_CATALOG:
        print(f"  Unknown cycle: {cycle}. Available: {sorted(NHANES_CATALOG.keys())}")
        return

    catalog = NHANES_CATALOG[cycle]
    cycle_tag = cycle.replace("-", "_")

    for component, tables in catalog.items():
        if components and component not in components:
            continue

        print(f"\n  [{cycle}] {component.upper()} ({len(tables)} tables)")

        for filename, description in tables:
            table_id = f"{filename.lower()}_{cycle_tag}"
            full_desc = f"{description} — NHANES {cycle}"

            if dry_run:
                print(f"    [DRY RUN] Would load {filename}.XPT → {project}.{BQ_DATASET}.{table_id}")
                continue

            try:
                df = download_xpt(cycle, filename)
                load_to_bigquery(client, df, project, table_id, full_desc)
            except Exception as e:
                print(f"    ERROR: {filename}: {e}")


def main():
    parser = argparse.ArgumentParser(
        description="Load CDC NHANES data into BigQuery",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--project", required=True, help="GCP project ID")
    parser.add_argument("--cycle", help="NHANES cycle (e.g., 2017-2018)")
    parser.add_argument("--all-cycles", action="store_true", help="Load all available cycles")
    parser.add_argument("--components", help="Comma-separated: demographics,laboratory,examination,questionnaire,dietary")
    parser.add_argument("--dry-run", action="store_true", help="List what would be loaded without loading")
    parser.add_argument("--location", default="US", help="BigQuery dataset location (default: US)")

    args = parser.parse_args()

    if not args.cycle and not args.all_cycles:
        parser.error("Specify --cycle=2017-2018 or --all-cycles")

    components = args.components.split(",") if args.components else None

    print(f"\n{'='*60}")
    print(f"  NHANES → BigQuery Loader")
    print(f"  Project: {args.project}")
    print(f"  Dataset: {args.project}.{BQ_DATASET}")
    print(f"  Cycles:  {'all' if args.all_cycles else args.cycle}")
    print(f"  Components: {components or 'all'}")
    print(f"{'='*60}\n")

    client = bigquery.Client(project=args.project)

    if not args.dry_run:
        ensure_dataset(client, args.project, args.location)

    cycles = sorted(NHANES_CATALOG.keys()) if args.all_cycles else [args.cycle]

    for cycle in cycles:
        print(f"\n{'─'*40}")
        print(f"  Cycle: {cycle}")
        print(f"{'─'*40}")
        load_cycle(client, args.project, cycle, components, args.dry_run)

    print(f"\n{'='*60}")
    print(f"  Done! Query your data:")
    print(f"  https://console.cloud.google.com/bigquery?project={args.project}&d={BQ_DATASET}")
    print(f"")
    print(f"  Example: JOIN demographics + lab results by SEQN")
    print(f"  SELECT d.SEQN, d.RIAGENDR, d.RIDAGEYR, l.LBXGLU")
    print(f"  FROM `{args.project}.{BQ_DATASET}.demo_j_2017_2018` d")
    print(f"  JOIN `{args.project}.{BQ_DATASET}.glu_j_2017_2018` l USING(SEQN)")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()

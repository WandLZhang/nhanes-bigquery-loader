# NHANES → BigQuery Loader

Load [CDC NHANES](https://wwwn.cdc.gov/nchs/nhanes/default.aspx) data into BigQuery. Downloads SAS transport files (`.xpt`) from the CDC, converts to DataFrames, and loads into a BigQuery dataset where all tables are linkable by `SEQN` (respondent sequence number).

## Why

NHANES is not currently available as a [BigQuery public dataset](https://console.cloud.google.com/marketplace/browse?filter=solution-type:dataset). This tool fills that gap — load the survey into your own BigQuery dataset and query it alongside public datasets like [America Health Rankings](https://console.cloud.google.com/bigquery?p=bigquery-public-data&d=america_health_rankings&page=dataset), CMS Medicare, and Census ACS.

## Setup

```bash
git clone https://github.com/WandLZhang/nhanes-bigquery-loader.git
cd nhanes-bigquery-loader
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
gcloud auth application-default login
```

## Usage

```bash
# Dry run — see what would be loaded
python load_nhanes.py --project=my-project --cycle=2021-2023 --dry-run

# Load the newest cycle (2021-2023) — demographics + labs
python load_nhanes.py --project=my-project --cycle=2021-2023 --components=demographics,laboratory

# Load everything for a cycle
python load_nhanes.py --project=my-project --cycle=2017-2018

# Load all available cycles (1999-2000 through 2021-2023)
python load_nhanes.py --project=my-project --all-cycles
```

## Available Cycles

| Cycle | Suffix | Status | Notes |
|-------|--------|--------|-------|
| **2021-2023** | `_L` | Newest | Post-pandemic, 11,933 respondents |
| **2017-2018** | `_J` | Most complete catalog | 26 tables across 5 components |
| 2015-2016 | `_I` | Available | |
| 2013-2014 | `_H` | Available | |
| 2011-2012 | `_G` | Demographics only | Extend catalog in code for more |
| 2009-2010 | `_F` | Demographics only | |
| 2007-2008 | `_E` | Demographics only | |
| 2005-2006 | `_D` | Demographics only | |
| 2003-2004 | `_C` | Demographics only | |
| 2001-2002 | `_B` | Demographics only | |
| 1999-2000 | (none) | Demographics only | |

> **Note:** 2019-2020 data collection was disrupted by COVID. CDC released a combined **2017-2020 pre-pandemic** dataset (prefix `P_`) instead. This is not yet in the catalog but can be added.

## What Gets Loaded

### 2021-2023 cycle

| Component | Tables | Key Variables |
|-----------|--------|---------------|
| **Demographics** | 1 | Age, gender, race/ethnicity, income, education, sample weights |
| **Examination** | 2 | Body measures (BMI, waist circumference), blood pressure |
| **Laboratory** | 6 | CBC, HDL/LDL/total cholesterol, triglycerides, albumin/creatinine, AGP |
| **Questionnaire** | 8 | Diabetes, blood pressure, medical conditions, smoking, alcohol, depression (PHQ-9), insurance, physical activity |
| **Dietary** | 2 | Total nutrient intakes (day 1 & 2) |

### 2017-2018 cycle

| Component | Tables | Key Variables |
|-----------|--------|---------------|
| **Demographics** | 1 | Full demographic profile with sample weights |
| **Examination** | 2 | Body measures, blood pressure |
| **Laboratory** | 10 | CBC, biochemistry panel, HbA1c, cholesterol, glucose, insulin, ferritin, folate, vitamin D |
| **Questionnaire** | 10 | Diabetes, smoking, alcohol, physical activity, depression, sleep, insurance, hospital utilization |
| **Dietary** | 3 | Total nutrient intakes (day 1 & 2), individual foods |

All tables share `SEQN` as the primary key — one SQL JOIN connects any combination of demographics, labs, questionnaires, and dietary data.

## Verified Example Queries

These queries were tested against data loaded by this tool.

### Hemoglobin by age group and gender (2021-2023)

```sql
SELECT
  CASE
    WHEN d.RIDAGEYR < 18 THEN 'Under 18'
    WHEN d.RIDAGEYR < 40 THEN '18-39'
    WHEN d.RIDAGEYR < 60 THEN '40-59'
    ELSE '60+'
  END AS age_group,
  CASE d.RIAGENDR WHEN 1 THEN 'Male' WHEN 2 THEN 'Female' END AS gender,
  ROUND(AVG(c.LBXHGB), 2) AS avg_hemoglobin_gdl,
  COUNT(*) AS n
FROM `my-project.nhanes.demo_l_2021_2023` d
JOIN `my-project.nhanes.cbc_l_2021_2023` c USING(SEQN)
WHERE d.RIAGENDR IN (1, 2) AND c.LBXHGB IS NOT NULL
GROUP BY 1, 2
ORDER BY 1, 2
```

Result:
| age_group | gender | avg_hemoglobin_gdl | n |
|-----------|--------|-------------------|------|
| 18-39 | Female | 13.01 | 937 |
| 18-39 | Male | 15.04 | 749 |
| 40-59 | Female | 13.23 | 934 |
| 40-59 | Male | 14.91 | 738 |
| 60+ | Female | 13.31 | 1430 |
| 60+ | Male | 14.40 | 1216 |
| Under 18 | Female | 12.71 | 800 |
| Under 18 | Male | 13.55 | 789 |

### Diabetes prevalence by age group (2017-2018, HbA1c ≥ 6.5%)

```sql
SELECT
  CASE
    WHEN d.RIDAGEYR < 40 THEN '20-39'
    WHEN d.RIDAGEYR < 60 THEN '40-59'
    ELSE '60+'
  END AS age_group,
  ROUND(100.0 * COUNTIF(l.LBXGH >= 6.5) / COUNT(*), 1) AS diabetes_pct,
  COUNT(*) AS n
FROM `my-project.nhanes.demo_j_2017_2018` d
JOIN `my-project.nhanes.ghb_j_2017_2018` l USING(SEQN)
WHERE d.RIDAGEYR >= 20
GROUP BY 1 ORDER BY 1
```

### JOIN with BigQuery public data

```sql
-- State-level diabetes rankings from America Health Rankings
-- Compare with NHANES national prevalence above
SELECT ahr.state_name, ahr.value AS diabetes_pct
FROM `bigquery-public-data.america_health_rankings.ahr` ahr
WHERE ahr.measure_name = 'Diabetes'
  AND ahr.edition = '2021'
  AND ahr.subpopulation = 'All'
  AND ahr.value IS NOT NULL
ORDER BY ahr.value DESC LIMIT 10
```

## Extending the Catalog

The built-in catalog covers the most commonly used tables. To add more tables from any cycle, edit `NHANES_CATALOG` in `load_nhanes.py`. The full list of available data files is at the [NHANES Data Page](https://wwwn.cdc.gov/nchs/nhanes/search/datapage.aspx).

```python
NHANES_CATALOG["2021-2023"]["laboratory"].append(
    ("THYROD_L", "Thyroid Panel"),
)
```

## Data Source

All data from [CDC NCHS NHANES](https://wwwn.cdc.gov/nchs/nhanes/default.aspx). Public domain, no licensing restrictions.

To request NHANES be added as a BigQuery public dataset, email `bq-public-data@google.com`.

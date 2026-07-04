# 🏥 Claim Resubmission Pipeline

## 📌 Overview
The **Claim Resubmission Pipeline** is a Python-based data engineering project designed to help healthcare teams **streamline insurance claim resubmissions**.  
It ingests raw claim data from multiple **Electronic Medical Records (EMR)** systems, **normalizes the schema**, applies **business rules** to determine resubmission eligibility, and produces a clean, standardized output for **downstream automation**.

---

## 🚀 Features
- 📂 Ingests data from multiple EMR systems (CSV, JSON, etc.)
- 🔄 Normalizes heterogeneous schemas into a unified format
- ✅ Determines **resubmission eligibility** using clear business rules
- 📊 Logs metrics such as processed, eligible, and excluded claims
- 💾 Outputs eligible claims to `resubmission_candidates.json`
- 🛡️ Handles missing or malformed data gracefully

---

## 📂 Project Structure
claim-resubmission-pipeline/
│── sample_data/
│ ├── emr_alpha.csv # Example CSV source
│ ├── emr_beta.json # Example JSON source
│── claim_pipeline.py # Main pipeline script
│── resubmission_candidates.json # Generated output
│── README.md


---

## ⚙️ Installation
Clone the repository and set up your environment:

```bash
git clone https://github.com/iradukundairenee/claim-resubmission-pipeline
cd claim-resubmission-pipeline

# (optional but recommended)
python3 -m venv venv
source venv/bin/activate

pip install -r requirements.txt


▶️ Usage

Run the pipeline with the included sample data:

python3 claim_pipeline.py --use-sample --verbose


✅ Example output:


ELIGIBLE A123 -> Missing modifier
ELIGIBLE A124 -> Incorrect NPI
EXCLUDED A125 : missing-patient-id
EXCLUDED A126 : status-not-denied
ELIGIBLE A127 -> Prior auth required
...
{
  "total_claims_processed": 9,
  "by_source": {"alpha": 5, "beta": 4},
  "flagged_for_resubmission": 4,
  "excluded": 5,
  "output_file": "resubmission_candidates.json",
  "today": "2025-07-30"
}


📊 Eligibility Rules

A claim is eligible for resubmission if all of the following are true:

Status = denied

Patient ID is not null

Claim was submitted > 7 days ago (today = 2025-07-30)

Denial reason is retryable:

✅ Retryable: "Missing modifier", "Incorrect NPI", "Prior auth required"

❌ Non-Retryable: "Authorization expired", "Incorrect provider type"

🤔 Ambiguous (classified via heuristic/LLM mapping): "incorrect procedure", "form incomplete", "not billable", null

📑 Outputs

resubmission_candidates.json → eligible claims ready for resubmission

Console summary → quick metrics & exclusions

🔮 Future Enhancements

🌐 REST API endpoint (FastAPI) for uploading new claim datasets

🗂 Orchestration with Dagster or Prefect

🧠 LLM-powered classifier for ambiguous denial reasons

📝 Export rejected claims to rejection_log.json

📊 Generate Excel/PDF reports for stakeholders

👨‍💻 Author

Iradukunda Irenee
“Patient care, not paperwork!”
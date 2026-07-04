from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ISO_FMT = "%Y-%m-%dT%H:%M:%S%z"

# -----------------------------
# Configuration / Knowledge Base
# -----------------------------
RETRYABLE_DENIAL = {
    "Missing modifier",
    "Incorrect NPI",
    "Prior auth required",
}

NON_RETRYABLE_DENIAL = {
    "Authorization expired",
    "Incorrect provider type",
}

# Ambiguous examples may be inferred via LLM/heuristic. Here we mock it.
AMBIGUOUS_EXAMPLES = {"incorrect procedure", "form incomplete", "not billable", None}

# Suggested remediation text per reason (simple mapping)
RECOMMENDED_CHANGES = {
    "Missing modifier": "Add the correct CPT/HCPCS modifier and resubmit.",
    "Incorrect NPI": "Verify provider NPI against payer records and resubmit.",
    "Prior auth required": "Obtain prior authorization and attach reference.",
    "Authorization expired": "Obtain a new/valid authorization before resubmitting.",
    "Incorrect provider type": "Reassign to appropriate provider type and correct NPI.",
    "incorrect procedure": "Validate CPT/HCPCS code selection; correct and resubmit.",
    "form incomplete": "Complete required fields, attach documents, then resubmit.",
    "not billable": "Confirm payer policy; adjust code/units or write-off if necessary.",
}

# -----------------------------
# Data Model
# -----------------------------
@dataclass
class Claim:
    claim_id: str
    patient_id: Optional[str]
    procedure_code: Optional[str]
    denial_reason: Optional[str]
    status: str
    submitted_at: str  # ISO date string
    source_system: str  # "alpha" | "beta" | etc.

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# -----------------------------
# Utilities
# -----------------------------

def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.strftime(ISO_FMT)


def parse_date_maybe(s: Optional[str]) -> Optional[datetime]:
    if s is None:
        return None
    s = s.strip()
    if not s:
        return None
    # Try a few formats commonly seen in CSV/JSON samples
    fmts = [
        "%Y-%m-%d",               # 2025-07-01
        "%Y-%m-%dT%H:%M:%S",     # 2025-07-03T00:00:00
        "%Y-%m-%dT%H:%M:%S%z",   # 2025-07-03T00:00:00+0000
        "%Y-%m-%d %H:%M:%S",     # 2025-07-03 00:00:00
    ]
    for fmt in fmts:
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def normalize_status(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s_clean = s.strip().lower()
    if s_clean in {"approved", "denied"}:
        return s_clean
    return s_clean


def normalize_reason(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s_clean = s.strip()
    mapping = {
        "missing modifier": "Missing modifier",
        "incorrect npi": "Incorrect NPI",
        "prior auth required": "Prior auth required",
        "authorization expired": "Authorization expired",
        "incorrect provider type": "Incorrect provider type",
        "incorrect procedure": "incorrect procedure",
        "form incomplete": "form incomplete",
        "not billable": "not billable",
        "none": None,
        "null": None,
    }
    key = s_clean.lower()
    return mapping.get(key, s_clean)


# -----------------------------
# Ingestion / Normalization
# -----------------------------

def ingest_alpha_csv(path: Path) -> Iterable[Claim]:
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            claim_id = (row.get("claim_id") or "").strip()
            patient_id = (row.get("patient_id") or None)
            procedure_code = (row.get("procedure_code") or None)
            denial_reason = normalize_reason(row.get("denial_reason"))
            submitted_at_dt = parse_date_maybe(row.get("submitted_at"))
            submitted_at = to_iso(submitted_at_dt) if submitted_at_dt else None
            status = normalize_status(row.get("status")) or "unknown"
            yield Claim(
                claim_id=claim_id,
                patient_id=patient_id,
                procedure_code=procedure_code,
                denial_reason=denial_reason,
                status=status,
                submitted_at=submitted_at or to_iso(datetime.min.replace(tzinfo=timezone.utc)),
                source_system="alpha",
            )


def ingest_beta_json(path: Path) -> Iterable[Claim]:
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("beta JSON root must be a list")
    for obj in data:
        claim_id = str(obj.get("id") or "").strip()
        patient_id = obj.get("member") or None
        procedure_code = obj.get("code") or None
        denial_reason = normalize_reason(obj.get("error_msg"))
        submitted_at_dt = parse_date_maybe(obj.get("date"))
        submitted_at = to_iso(submitted_at_dt) if submitted_at_dt else None
        status = normalize_status(obj.get("status")) or "unknown"
        yield Claim(
            claim_id=claim_id,
            patient_id=patient_id,
            procedure_code=procedure_code,
            denial_reason=denial_reason,
            status=status,
            submitted_at=submitted_at or to_iso(datetime.min.replace(tzinfo=timezone.utc)),
            source_system="beta",
        )


# -----------------------------
# Heuristic / Mock LLM Classifier
# -----------------------------

def is_retryable_by_classifier(reason: Optional[str]) -> Tuple[bool, str]:
    if reason in RETRYABLE_DENIAL:
        return True, "known-retryable"
    if reason in NON_RETRYABLE_DENIAL:
        return False, "known-non-retryable"
    if reason is None:
        return False, "ambiguous:none"
    r = reason.lower().strip()
    if "not billable" in r:
        return False, "ambiguous:not-billable"
    if "incorrect" in r and "provider" not in r:
        return True, "heuristic:incorrect-but-fixable"
    if "form" in r or "incomplete" in r:
        return True, "heuristic:incomplete-form"
    return False, "ambiguous:default-non-retryable"


# -----------------------------
# Eligibility Logic
# -----------------------------

def days_between(submitted_at_iso: str, today: datetime) -> Optional[int]:
    try:
        dt = datetime.strptime(submitted_at_iso, ISO_FMT)
    except Exception:
        return None
    delta = today - dt
    return delta.days


def eligible_for_resubmission(claim: Claim, today: datetime) -> Tuple[bool, Optional[str], str]:
    if claim.status != "denied":
        return False, None, "status-not-denied"
    if not (claim.patient_id and str(claim.patient_id).strip()):
        return False, None, "missing-patient-id"
    d = days_between(claim.submitted_at, today)
    if d is None:
        return False, None, "invalid-date"
    if d <= 7:
        return False, None, "too-recent"
    retryable, note = is_retryable_by_classifier(claim.denial_reason)
    if not retryable:
        return False, None, f"non-retryable:{note}"
    reason = claim.denial_reason or "Reason unspecified (classifier heuristic)"
    return True, reason, None


def recommendation_for(reason: Optional[str]) -> str:
    if reason in RECOMMENDED_CHANGES:
        return RECOMMENDED_CHANGES[reason]
    return "Review denial details, correct data (codes/auth/modifiers), and resubmit."


# -----------------------------
# Pipeline Execution
# -----------------------------

def run_pipeline(
    alpha_path: Optional[Path],
    beta_path: Optional[Path],
    use_sample: bool,
    out_path: Path,
    reject_log_path: Optional[Path],
    today: datetime,
    verbose: bool,
) -> None:
    total = 0
    by_source = {}
    eligible = 0
    excluded = 0
    candidates: List[Dict[str, Any]] = []
    rejections: List[Dict[str, Any]] = []

    def emit(claims: Iterable[Claim]):
        nonlocal total, eligible, excluded
        for c in claims:
            total += 1
            by_source[c.source_system] = by_source.get(c.source_system, 0) + 1
            is_ok, resub_reason, excl = eligible_for_resubmission(c, today)
            if is_ok:
                eligible += 1
                rec = {
                    "claim_id": c.claim_id,
                    "resubmission_reason": resub_reason,
                    "source_system": c.source_system,
                    "recommended_changes": recommendation_for(resub_reason),
                }
                candidates.append(rec)
                if verbose:
                    print(f"ELIGIBLE {c.claim_id} -> {resub_reason}")
            else:
                excluded += 1
                rej = c.to_dict()
                rej["exclusion_reason"] = excl
                rejections.append(rej)
                if verbose:
                    print(f"EXCLUDED {c.claim_id} : {excl}")

    if use_sample:
        for c in sample_alpha():
            emit([c])
        for c in sample_beta():
            emit([c])
    else:
        if alpha_path:
            emit(ingest_alpha_csv(alpha_path))
        if beta_path:
            emit(ingest_beta_json(beta_path))

    out_path.write_text(json.dumps(candidates, indent=2), encoding="utf-8")
    if reject_log_path:
        reject_log_path.write_text(json.dumps(rejections, indent=2), encoding="utf-8")

    summary = {
        "total_claims_processed": total,
        "by_source": by_source,
        "flagged_for_resubmission": eligible,
        "excluded": excluded,
        "output_file": str(out_path),
        "rejection_log_file": str(reject_log_path) if reject_log_path else None,
        "today": today.strftime("%Y-%m-%d"),
    }
    print(json.dumps(summary, indent=2))


# -----------------------------
# Sample Data (from prompt examples)
# -----------------------------

def sample_alpha() -> Iterable[Claim]:
    rows = [
        {"claim_id": "A123", "patient_id": "P001", "procedure_code": "99213", "denial_reason": "Missing modifier", "submitted_at": "2025-07-01", "status": "denied"},
        {"claim_id": "A124", "patient_id": "P002", "procedure_code": "99214", "denial_reason": "Incorrect NPI", "submitted_at": "2025-07-10", "status": "denied"},
        {"claim_id": "A125", "patient_id": None, "procedure_code": "99215", "denial_reason": "Authorization expired", "submitted_at": "2025-07-05", "status": "denied"},
        {"claim_id": "A126", "patient_id": "P003", "procedure_code": "99381", "denial_reason": "None", "submitted_at": "2025-07-15", "status": "approved"},
        {"claim_id": "A127", "patient_id": "P004", "procedure_code": "99401", "denial_reason": "Prior auth required", "submitted_at": "2025-07-20", "status": "denied"},
    ]
    for r in rows:
        yield Claim(
            claim_id=r["claim_id"],
            patient_id=r.get("patient_id"),
            procedure_code=r.get("procedure_code"),
            denial_reason=normalize_reason(r.get("denial_reason")),
            status=normalize_status(r.get("status")) or "unknown",
            submitted_at=to_iso(parse_date_maybe(r.get("submitted_at")) or datetime.min.replace(tzinfo=timezone.utc)),
            source_system="alpha",
        )


def sample_beta() -> Iterable[Claim]:
    rows = [
        {"id": "B987", "member": "P010", "code": "99213", "error_msg": "Incorrect provider type", "date": "2025-07-03T00:00:00", "status": "denied"},
        {"id": "B988", "member": "P011", "code": "99214", "error_msg": "Missing modifier", "date": "2025-07-09T00:00:00", "status": "denied"},
        {"id": "B989", "member": "P012", "code": "99215", "error_msg": None, "date": "2025-07-10T00:00:00", "status": "approved"},
        {"id": "B990", "member": None, "code": "99401", "error_msg": "incorrect procedure", "date": "2025-07-01T00:00:00", "status": "denied"},
    ]
    for r in rows:
        yield Claim(
            claim_id=r["id"],
            patient_id=r.get("member"),
            procedure_code=r.get("code"),
            denial_reason=normalize_reason(r.get("error_msg")),
            status=normalize_status(r.get("status")) or "unknown",
            submitted_at=to_iso(parse_date_maybe(r.get("date")) or datetime.min.replace(tzinfo=timezone.utc)),
            source_system="beta",
        )


# -----------------------------
# CLI
# -----------------------------

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Humaein Claim Resubmission Pipeline")
    p.add_argument("--alpha", type=Path, help="Path to emr_alpha.csv", default=None)
    p.add_argument("--beta", type=Path, help="Path to emr_beta.json", default=None)
    p.add_argument("--use-sample", action="store_true", help="Use embedded sample rows instead of files")
    p.add_argument("--out", type=Path, default=Path("resubmission_candidates.json"), help="Output JSON file for candidates")
    p.add_argument("--reject-log", type=Path, default=None, help="Optional JSON file to log rejected claims")
    p.add_argument("--today", type=str, default="2025-07-30", help="Override 'today' date (YYYY-MM-DD)")
    p.add_argument("--verbose", action="store_true", help="Print verbose logs")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    today_dt = datetime.strptime(args.today, "%Y-%m-%d").replace(tzinfo=timezone.utc)

    run_pipeline(
        alpha_path=args.alpha,
        beta_path=args.beta,
        use_sample=args.use_sample,
        out_path=args.out,
        reject_log_path=args.reject_log,
        today=today_dt,
        verbose=args.verbose,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


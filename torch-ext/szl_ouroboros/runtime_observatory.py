# SPDX-License-Identifier: Apache-2.0
"""Offline, read-only SZL runtime evidence observatory; synthetic fixtures only."""
from __future__ import annotations
import hashlib
import json
import math

SCHEMA = "szl.runtime-observatory/v1"
LABELS = frozenset(("Measured", "Reported", "Unavailable", "Synthetic"))
FIELDS = frozenset(("id","subject","metric","unit","expected_unit","before","after",
                    "declared_label","fresh","composition","reference_composition",
                    "same_subject","same_window","resource_claim","allocation_label"))

def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")

def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()

def composition(record):
    """Fingerprint only a fictional manifest. No host inspection or trust claim."""
    return digest(record)

def verdict(row):
    if type(row) is not dict or set(row) != FIELDS:
        return "UNKNOWN", "Malformed observation"
    if type(row["declared_label"]) is not str or row["declared_label"] not in LABELS or row["fresh"] is not True:
        return "UNKNOWN", "Evidence label or freshness unavailable"
    if row["declared_label"] != "Measured":
        return "UNKNOWN", "Declared evidence is not measured"
    if any(type(row[key]) is not str or len(row[key]) != 64 or any(c not in "0123456789abcdef" for c in row[key]) for key in ("composition","reference_composition")):
        return "UNKNOWN", "Invalid composition digest"
    if row["composition"] != row["reference_composition"]:
        return "COMPOSITION_DRIFT", "Same executable can load a different composition"
    if row["unit"] != row["expected_unit"]:
        return "UNKNOWN", "Incompatible units"
    if row["same_subject"] is not True or row["same_window"] is not True:
        return "INCOMPARABLE", "Subject or observation window differs"
    if row["resource_claim"] == "allocated" and row["allocation_label"] != "Measured":
        return "UNKNOWN_ALLOCATION", "Physical free capacity does not prove allocation"
    try:
        numeric_valid = all(type(row[k]) in (int,float) and math.isfinite(row[k]) for k in ("before","after"))
    except (OverflowError, TypeError, ValueError):
        numeric_valid = False
    if not numeric_valid:
        return "UNKNOWN", "Missing or invalid numeric observation"
    if row["before"] == row["after"]:
        return "NO_CHANGE", "Equal values; no independent health claim"
    return "OBSERVED_DIFFERENCE", "Values differ in the synthetic fixture; no causal claim"

BASE_IMAGE = "fixture-image-v1"
REF = composition({"image":BASE_IMAGE,"schema":"v1","components":["observer","reviewer"],"mode":"read-only"})
DRIFT = composition({"image":BASE_IMAGE,"schema":"v2","components":["observer","reviewer"],"mode":"read-only"})
BASE = {"id":"base","subject":"Example node A","metric":"Available memory","unit":"MiB",
        "expected_unit":"MiB","before":8000,"after":4000,"declared_label":"Measured",
        "fresh":True,"composition":REF,"reference_composition":REF,"same_subject":True,
        "same_window":True,"resource_claim":"free","allocation_label":"Unavailable"}
CASES = [
  {"id":"obs-01","subject":"Example node A","metric":"Available memory"},
  {"id":"obs-02","subject":"Example node B","metric":"Composition version","composition":DRIFT},
  {"id":"obs-03","subject":"Example node C","metric":"Temperature","unit":"°C","expected_unit":"°C","before":60,"after":64,"fresh":False},
  {"id":"obs-04","subject":"Example node D","metric":"Available memory","resource_claim":"allocated"},
  {"id":"obs-05","subject":"Example node E","metric":"Queue depth","unit":"jobs","expected_unit":"jobs","before":3,"after":3},
  {"id":"obs-06","subject":"Example node F","metric":"Request latency","unit":"ms","expected_unit":"s","before":50,"after":75},
  {"id":"obs-07","subject":"Example node G","metric":"Worker progress","declared_label":"Reported","unit":"steps","expected_unit":"steps","before":10,"after":20},
  {"id":"obs-08","subject":"Example node H","metric":"Throughput","unit":"items/s","expected_unit":"items/s","before":12,"after":15,"same_window":False},
]
def payload():
    obs=[]
    for c in CASES:
        row={**BASE,**c}
        result,reason=verdict(row)
        obs.append({"id":row["id"],"subject":row["subject"],"metric":row["metric"],
                    "unit":row["unit"],"before":row["before"],"after":row["after"],
                    "evidence_label":"Synthetic","fixture_declared_label":row["declared_label"],
                    "composition_status":"MATCH" if row["composition"]==row["reference_composition"] else "DRIFT",
                    "verdict":result,"reason":reason})
    counts={key:sum(r["verdict"]==key for r in obs) for key in sorted({r["verdict"] for r in obs})}
    out={"schema":SCHEMA,"mode":"SYNTHETIC","production_authority":False,
         "observations":obs,"counts":counts}
    return {**out,"receipt_sha256":digest(out)}


"""Compare every true/false/unknown combination against the existing Python function."""
import http.client
import itertools
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services.hcm_golden_rules import evaluate_single_golden_rule

keys = ("confirmed_hcm", "hcm_family_history", "scd_family_history", "unexplained_syncope",
        "exertional_dyspnea_or_chest_pain", "left_sternal_ejection_murmur",
        "ecg_giant_inverted_t_or_q_upright_t")
counts = Counter()
client = http.client.HTTPConnection("127.0.0.1", 5186, timeout=10)
for values in itertools.product((True, False, None), repeat=len(keys)):
    facts = {k:v for k,v in zip(keys,values) if v is not None}
    expected = evaluate_single_golden_rule("HCM-G01", facts)["status"]
    client.request("POST", "/compare", json.dumps(facts), {"Content-Type":"application/json"})
    response = client.getresponse()
    actual = json.loads(response.read())["status"]
    if actual != expected:
        raise ValueError((facts, expected, actual))
    counts[actual] += 1
print(sum(counts.values()), counts)

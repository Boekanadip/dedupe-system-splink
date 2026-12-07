import requests, json, uuid

base = "http://127.0.0.1:8000"
payload = {
    "record_id_l": "rec_003703",
    "record_id_r": "rec_030459",
    "label": "MATCH",
    "reviewer_name": "dashboard-test",
    "reason": "Uji fitur gold label dari dashboard",
    "split": "eval",
    "source": "review_ui",
    "prediction_at_decision": 0.498724870346463,
}
r = requests.post(f"{base}/api/gold-labels", json=payload)
print("POST", r.status_code, r.text[:400])
r = requests.get(f"{base}/api/gold-labels?split=eval")
print("GET eval", r.status_code)
data = r.json()
print("total eval", data.get("total"))
for row in data.get("labels", [])[:5]:
    print(row.get("record_id_l"), row.get("record_id_r"), row.get("label"), row.get("split"), row.get("reviewer"), row.get("reason"))

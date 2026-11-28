"""Kaggle accelerator quota in real seconds (the client's JSON printout drops whole days: "21600s" was 1 day + 6 h).

    .venv/bin/python tools/quota.py
"""
from kaggle.api.kaggle_api_extended import KaggleApi

api = KaggleApi(); api.authenticate()
q = api.quota_view()
for name, x, rate in (("gpu", q.gpu_quota, "L4x4 counts double: wall minutes left = left / 120"), ("tpu", q.tpu_quota, "")):
    used, allowed = x.time_used.total_seconds(), x.total_time_allowed.total_seconds()
    print(f"{name}: used {used / 3600:.2f} h of {allowed / 3600:.1f} h, left {allowed - used:.0f} s ({(allowed - used) / 3600:.2f} h)  {rate}")
print("refresh:", q.quota_refresh_time, "UTC")

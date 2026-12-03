"""Time predictions over one keep-alive HTTPS connection (standard library only).

Run it ON the server to see the service's own latency without the network in between
(k6 from a laptop far away mostly measures the distance):

    python3 server_latency.py 16-179-62-229.sslip.io 25

Keep the count under the per-IP rate limit (30/min) unless the limit is raised for the test.
"""

import http.client
import json
import ssl
import statistics
import sys
import time

host = sys.argv[1]
count = int(sys.argv[2]) if len(sys.argv) > 2 else 25
body = json.dumps(
    {"sql": "SELECT count(*) FROM call_records WHERE subscriber_id = 1", "scale": "l"}
)
conn = http.client.HTTPSConnection(host, 443, context=ssl.create_default_context(), timeout=10)
ms = []
for _ in range(count):
    start = time.perf_counter()
    conn.request("POST", "/api/predict", body, {"content-type": "application/json"})
    response = conn.getresponse()
    response.read()
    ms.append((time.perf_counter() - start) * 1000)
    if response.status != 200:
        sys.exit(f"HTTP {response.status}")
ms = ms[1:]  # the first request includes the TLS handshake
print(
    json.dumps(
        {
            "host": host,
            "requests": len(ms),
            "median_ms": round(statistics.median(ms), 1),
            "max_ms": round(max(ms), 1),
            "min_ms": round(min(ms), 1),
        }
    )
)

"""Self-check for the port feed endpoint and the /data admin page.

Run: python tools/test_feed.py   (no database needed; DB locations show as unreachable)
"""
import base64
import os
import sys
import tempfile

os.environ.update(DATABASE_URL="postgresql://x@127.0.0.1:1/x", ADMIN_ID="admin", ADMIN_PASS="pw",
                  FEED_SECRET="s3cret", FEED_DIR=tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config  # noqa: E402
from app import _feed_key, _sample_feed, app  # noqa: E402

c = app.test_client()
auth = {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()}

ok = _sample_feed(config.location("SWPL"))
url, key = "/api/feed/SWPL", {"X-Feed-Key": _feed_key("SWPL")}
assert c.post(url, json=ok).status_code == 401                                  # no key
assert c.post(url, json=ok, headers={"X-Feed-Key": _feed_key("MCT")}).status_code == 401   # another port's key
assert c.post("/api/feed/DPPL", json=ok, headers=key).status_code == 404        # DB port takes no feed
assert c.post(url, data="nope", headers=key).status_code == 400
# Anything that parses as JSON is kept as sent, whatever its shape or Content-Type.
odd = [{"anything": 1}]
assert c.post(url, data='[{"anything": 1}]', headers=key).status_code == 200
assert c.get("/data/SWPL/latest.json", headers=auth).json["feed"] == odd
assert c.get("/data", headers=auth).status_code == 200      # page copes with a non-object feed
ok["extra_section"] = {"cranes": 3}
assert c.post(url, json=ok, headers=key).status_code == 200

assert c.get("/data").status_code == 401
assert c.get("/data", headers={"Authorization": "Basic " + base64.b64encode(b"admin:no").decode()}).status_code == 401
page = c.get("/data", headers=auth)
assert page.status_code == 200 and b"Live" in page.data and b"Unreachable" in page.data
assert c.get("/data/SWPL/latest.json", headers=auth).json["feed"] == ok
assert c.get("/data/MCT/latest.json", headers=auth).status_code == 404
assert c.get("/data/MCTL/sample.json", headers=auth).json["port"]["type"] == "container"
print("ok")

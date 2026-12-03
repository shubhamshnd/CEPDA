"""Self-check for the port feed endpoint and the /data admin page.

Run: python tools/test_feed.py   (no database needed; DB locations show as unreachable)
"""
import base64
import json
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

# Berth layout editor: photo upload, layout save, page seeded from the feed's berths.
import io  # noqa: E402
png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
up = lambda h: c.post("/data/SWPL/berths/image", headers={**auth, **h}, content_type="multipart/form-data",
                      data={"image": (io.BytesIO(png), "b.png", "image/png")})
assert up({}).status_code == 403                                    # cross-site form post refused
assert up({"X-Requested-With": "fetch"}).status_code == 200
assert c.get("/data/SWPL/berths/image", headers=auth).data == png
assert c.post("/data/SWPL/berths/image", headers={**auth, "X-Requested-With": "fetch"}, content_type="multipart/form-data",
              data={"image": (io.BytesIO(b"x"), "a.txt", "text/plain")}).status_code == 400
lay = {"image_width": 800, "image_height": 600,
       "berths": [{"berth_id": "B4A", "berth_name": "Berth 4A", "cx": 100, "cy": 50, "w": 40, "h": 200, "angle": -12.5, "length_m": 250}]}
assert c.post("/data/SWPL/berths/layout", json=lay, headers=auth).json == {"ok": True, "berths": 1}
assert c.post("/data/SWPL/berths/layout", json={"berths": [{"berth_id": "x"}]}, headers=auth).status_code == 400
assert c.post("/data/DPPL/berths/layout", json=lay, headers=auth).status_code == 404     # DB ports use their own views
page = c.get("/data/SWPL/berths", headers=auth).get_data(as_text=True)
assert '"B4A"' in page and '"length_m": 250.0' in page and "/data/SWPL/berths/image?v=" in page
assert c.get("/data/SWPL/berths").status_code == 401
print("berths ok")

# Targets form: blank = not set, commas ok, junk refused, cross-site post refused, used by the panel.
from summary_feed import fy_label  # noqa: E402
from datetime import date  # noqa: E402
fy = fy_label(date.today())
form = {"fy": fy, "m4": "7,00,000", "m5": "", "year": ""}
assert c.post("/data/SWPL/targets", data=form, headers={**auth, "Sec-Fetch-Site": "cross-site"}).status_code == 403
r = c.post("/data/SWPL/targets", data=form, headers=auth)
assert r.status_code == 302, r.status_code
saved = json.load(open(os.path.join(os.environ["FEED_DIR"], "SWPL_targets.json")))
assert saved[fy] == {"year": None, "months": {"4": 700000.0}}, saved
assert b"Not a number" in c.post("/data/SWPL/targets", data={**form, "m6": "lots"}, headers=auth).data
assert b'value="700000"' in c.get(f"/data/SWPL/targets?fy={fy}", headers=auth).data
assert c.get("/data/SWPL/targets?fy=1999-00", headers=auth).status_code == 404
assert c.get("/data/SWPL/targets").status_code == 401
print("targets ok")

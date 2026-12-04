import copy
import functools
import hashlib
import hmac
import json
import logging
import os
import struct
import tempfile
from datetime import datetime
from urllib.parse import urlencode

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for

import config
from summary import fleet, port_pulse, port_summary
from summary_feed import feed_pulse, feed_summary, fy_label
from summary_jnpa import jnpa_pulse, jnpa_summary


def _readers(loc):
    """A location's summary and map-pulse readers: by the view set its schema
    holds, or its pushed JSON feed if it has no schema."""
    if not loc.get("schema"):
        return _feed_summary, _feed_pulse
    return {"jnpa": (jnpa_summary, jnpa_pulse)}.get(loc.get("dashboard"), (port_summary, port_pulse))


def _connected(loc):
    return bool(loc.get("schema")) or os.path.exists(_feed_path(loc["code"]))

logging.basicConfig(level=logging.INFO)
app = Flask(__name__)
app.json.sort_keys = False   # keep cargo mix ordered largest first
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024   # berth photos; feeds are KB to a few MB


def _png_size(path):
    # ponytail: PNG only (berth images are PNG); anything else gets no berth plot.
    with open(path, "rb") as f:
        head = f.read(24)
    return list(struct.unpack(">II", head[16:24])) if head[1:4] == b"PNG" else None


def _static(img):
    """Static URL and path for a configured image, or (None, None) if the file is missing."""
    path = img and os.path.join(app.static_folder, img)
    return (url_for("static", filename=img), path) if path and os.path.exists(path) else (None, None)


def _banner(loc):
    """The port's own photo, else a Google satellite view, else None."""
    url, _ = _static(loc.get("image"))
    if url or not config.GOOGLE_MAPS_KEY:
        return url
    return "https://maps.googleapis.com/maps/api/staticmap?" + urlencode({
        "center": f'{loc["lat"]},{loc["lng"]}', "zoom": 15, "size": "640x320", "scale": 2,
        "maptype": "satellite", "key": config.GOOGLE_MAPS_KEY,
    })


def _info(loc):
    berth_url, berth_path = _static(loc.get("berth_image"))
    berth_size = _png_size(berth_path) if berth_path else None
    if not loc.get("schema") and _berth_image(loc["code"]):     # photo and boxes from the /data berth editor
        layout = _layout(loc["code"])
        if layout:
            berth_url = url_for("feed_berth_image", code=loc["code"], v=int(os.path.getmtime(_berth_image(loc["code"]))))
            berth_size = [layout["image_width"], layout["image_height"]]
    return {
        "code": loc["code"],
        "name": loc["name"],
        "region": loc.get("region", ""),
        "status": loc.get("status", "Operational"),
        "kind": loc.get("kind", "terminal"),
        "overseas": bool(loc.get("overseas")),
        "connected": _connected(loc),
        "facts": config.FACTS.get(loc["code"]),
        "image": _banner(loc),
        "berth_image": berth_url,
        "berth_image_size": berth_size,
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/manifest.webmanifest")
def manifest():
    """Lets phones install the dashboard to the home screen as a full-screen app."""
    icon = lambda n: {"src": url_for("static", filename=f"img/icon-{n}.png"), "sizes": f"{n}x{n}",
                      "type": "image/png", "purpose": "any maskable"}
    resp = jsonify({
        "name": "JSW Infrastructure Port network", "short_name": "JSW Ports",
        "start_url": url_for("index"), "scope": url_for("index"), "display": "standalone",
        "background_color": "#08122A", "theme_color": "#08122A",
        "icons": [icon(192), icon(512)],
    })
    resp.mimetype = "application/manifest+json"
    return resp


@app.route("/api/network")
def network():
    """Everything the map needs: head office, ports with a light pulse."""
    ports = []
    for loc in config.LOCATIONS:
        ports.append({
            **_info(loc),
            "lat": loc["lat"],
            "lng": loc["lng"],
            "pulse": _readers(loc)[1](loc) if _connected(loc) else None,
        })
    return jsonify({
        "head_office": {**config.HEAD_OFFICE, "image": _static(config.HEAD_OFFICE["image"])[0]},
        "company": config.COMPANY, "ports": ports,
        "fleet": [m for loc in config.LOCATIONS if loc.get("mbc_fleet") and loc.get("schema") for m in fleet(loc)],
        "fleet_route": config.MBC_ROUTE,
    })


@app.route("/api/ports/<code>/summary")
def summary(code):
    loc = config.location(code)
    if not loc:
        abort(404)
    data = _readers(loc)[0](loc) if _connected(loc) else {}
    return jsonify({**data, **_info(loc)})



# ---------------------------------------------------------------------------
# Port feeds: locations without a database schema POST JSON. docs/port_feed is the
# format we ask for, not a gate: any JSON is stored as sent, extra fields and all.
# ---------------------------------------------------------------------------

def _doc(name):
    with open(os.path.join(app.root_path, "docs", "port_feed", name), encoding="utf-8") as f:
        return json.load(f)


FEED_EXAMPLES = {"bulk": _doc("example_bulk_port.json"), "container": _doc("example_container_port.json")}
FEED_STALE_MIN = 15   # the format asks for a fresh document every 5 minutes


def _feed_locs():
    return [l for l in config.LOCATIONS if not l.get("schema")]


def _feed_key(code):
    # ponytail: per-port key derived from one secret, no key table; a leaked key is
    # fixed by rotating FEED_SECRET (every port gets a new key). Store keys if ports need rotating one at a time.
    return hmac.new(config.FEED_SECRET.encode(), code.encode(), hashlib.sha256).hexdigest()[:32]


def _feed_path(code):
    return os.path.join(config.FEED_DIR, f"{code}.json")   # code comes from config, never the URL


def _latest_feed(code):
    try:
        with open(_feed_path(code), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _sample_feed(loc):
    doc = copy.deepcopy(FEED_EXAMPLES[loc.get("feed", "bulk")])
    doc["port"].update(code=loc["code"], name=loc["name"])
    if loc.get("overseas"):
        doc["port"]["timezone"] = "Asia/Dubai"
    return doc


@app.post("/api/feed/<code>")
def feed(code):
    loc = config.location(code)
    if not loc or loc.get("schema"):
        abort(404)
    if not config.FEED_SECRET:
        return jsonify(ok=False, error="feeds are not enabled on this server"), 503
    if not hmac.compare_digest(request.headers.get("X-Feed-Key", "").encode(), _feed_key(loc["code"]).encode()):
        return jsonify(ok=False, error="missing or wrong X-Feed-Key"), 401
    try:   # any Content-Type; the only rule is that the body parses as JSON
        doc = json.loads(request.get_data())
    except ValueError as e:
        return jsonify(ok=False, error=f"body is not valid JSON: {e}"), 400
    received = datetime.now().astimezone().isoformat(timespec="seconds")
    os.makedirs(config.FEED_DIR, exist_ok=True)
    # Write then rename, so a reader never sees half a file.
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=config.FEED_DIR, suffix=".tmp", delete=False) as f:
        json.dump({"received_at": received, "feed": doc}, f)
    os.replace(f.name, _feed_path(loc["code"]))
    # ponytail: latest document only, no history; add a table when trends are needed.
    return jsonify(ok=True, received_at=received)


# ---------------------------------------------------------------------------
# /data: admin view of every location's data source (HTTP Basic, creds in .env).
# ---------------------------------------------------------------------------

def admin(view):
    @functools.wraps(view)
    def guarded(*args, **kwargs):
        if not (config.ADMIN_ID and config.ADMIN_PASS):
            return "Admin is disabled: set ADMIN_ID and ADMIN_PASS in .env", 503
        a = request.authorization
        ok = bool(a and a.type == "basic") and (
            hmac.compare_digest((a.username or "").encode(), config.ADMIN_ID.encode())
            & hmac.compare_digest((a.password or "").encode(), config.ADMIN_PASS.encode()))
        # ponytail: no lockout on repeated failures; put rate limiting in the reverse proxy.
        if not ok:
            return "Login required", 401, {"WWW-Authenticate": 'Basic realm="CEPDA data", charset="UTF-8"'}
        resp = app.make_response(view(*args, **kwargs))
        resp.headers["Cache-Control"] = "no-store"   # the page shows feed keys
        return resp
    return guarded


def _db_status(loc):
    summary_fn, pulse_fn = _readers(loc)
    try:
        s = summary_fn(loc)
    except Exception as e:   # database down: say so, keep the page up
        return {"ok": False, "error": str(e).strip().splitlines()[0], "errors": [], "pulse": None}
    errors = [f'{e["section"]}: {e["error"]}' for e in s.get("errors", [])]
    if s.get("views_missing"):
        errors.append("views not mirrored into the database")
    return {"ok": not errors, "error": None, "errors": errors,
            "last_synced": s.get("last_synced"), "pulse": pulse_fn(loc)}


def _feed_status(loc):
    got = _latest_feed(loc["code"])
    age = None
    if got:
        age = (datetime.now().astimezone() - datetime.fromisoformat(got["received_at"])).total_seconds() / 60
    return {
        "endpoint": url_for("feed", code=loc["code"], _external=True),
        "key": _feed_key(loc["code"]) if config.FEED_SECRET else None,
        "received_at": got and got["received_at"],
        "generated_at": got and isinstance(got["feed"], dict) and got["feed"].get("generated_at"),
        "age_min": age,
        "state": "none" if not got else "live" if age <= FEED_STALE_MIN else "stale",
        "sample": json.dumps(_sample_feed(loc), indent=2, ensure_ascii=False),
    }


@app.route("/data")
@admin
def data():
    return render_template(
        "data.html",
        db=[{**loc, **_db_status(loc)} for loc in config.LOCATIONS if loc.get("schema")],
        feeds=[{**loc, **_feed_status(loc)} for loc in _feed_locs()],
        feeds_enabled=bool(config.FEED_SECRET), stale_min=FEED_STALE_MIN,
    )


def _feed_loc(code):
    loc = config.location(code)
    if not loc or loc.get("schema"):
        abort(404)
    return loc


@app.route("/data/<code>/<which>.json")
@admin
def data_json(code, which):
    """latest: what the port last sent. sample: the document it should send."""
    loc = _feed_loc(code)
    if which not in ("latest", "sample"):
        abort(404)
    doc = _sample_feed(loc) if which == "sample" else _latest_feed(loc["code"])
    if doc is None:
        abort(404)
    resp = jsonify(doc)
    if which == "sample":
        resp.headers["Content-Disposition"] = f'attachment; filename="{loc["code"]}_feed_sample.json"'
    return resp



# ---------------------------------------------------------------------------
# Berth layout for feed ports: a photo plus one box per berth, in the same
# jsw-berth-layout/1 format as tools/berth_layout_editor.py, so the dashboard
# can plot vessels from the feed on it later. Boxes: cx, cy centre, w across the
# berth, h along it, angle clockwise, +x edge = jetty face; photo pixels.
# Optional length_m (real berth length) lets vessels be drawn to scale by LOA.
# ---------------------------------------------------------------------------

BERTH_IMG_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}


def _berth_image(code):
    paths = (os.path.join(config.FEED_DIR, f"{code}_berth{ext}") for ext in BERTH_IMG_TYPES.values())
    return next((p for p in paths if os.path.exists(p)), None)


def _layout_path(code):
    return os.path.join(config.FEED_DIR, f"{code}_layout.json")


def _layout(code):
    try:
        with open(_layout_path(code), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _feed_summary(loc):
    return feed_summary(loc, _latest_feed(loc["code"]), _layout(loc["code"]), _targets(loc["code"]))


def _feed_pulse(loc):
    got = _latest_feed(loc["code"])
    age = (datetime.now().astimezone() - datetime.fromisoformat(got["received_at"])).total_seconds() / 60
    # A feed that has gone quiet is not "live" on the map; the panel still shows its last numbers.
    return feed_pulse(got["feed"]) if age <= FEED_STALE_MIN else {"ok": False, "error": "feed stale"}


@app.route("/api/ports/<code>/berth-image")
def feed_berth_image(code):
    """The berth photo for the dashboard's vessel plot (public, like the other port photos)."""
    img = _berth_image(_feed_loc(code)["code"])
    return send_file(img, max_age=3600) if img else abort(404)


def _write_atomic(path, data):
    os.makedirs(config.FEED_DIR, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=config.FEED_DIR, suffix=".tmp", delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def clean_layout(doc):
    """The layout as stored; raises ValueError on anything malformed."""
    try:
        berths = []
        for i, b in enumerate(doc["berths"]):
            row = {"berth_id": str(b["berth_id"]), "berth_name": str(b.get("berth_name") or b["berth_id"]),
                   "sequence": i + 1, **{k: round(float(b[k]), 2) for k in ("cx", "cy", "w", "h", "angle")}}
            if b.get("length_m") not in (None, ""):
                row["length_m"] = float(b["length_m"])
            berths.append(row)
        return {
            "format": "jsw-berth-layout/1",
            "image_width": int(doc["image_width"]), "image_height": int(doc["image_height"]),
            "convention": "cx,cy = box centre; w = across the berth; h = along it; angle = degrees clockwise; "
                          "the box's +x edge is the jetty side (berth face). Photo pixels, origin top-left. "
                          "length_m = real berth length, for drawing vessels to scale.",
            "berths": berths,
        }
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"bad layout: {e!r}") from e


@app.route("/data/<code>/berths")
@admin
def berth_editor(code):
    loc = _feed_loc(code)
    got = _latest_feed(loc["code"])
    feed_doc = got["feed"] if got and isinstance(got["feed"], dict) else {}
    berths = feed_doc.get("berths") if isinstance(feed_doc.get("berths"), list) else []
    layout = _layout(loc["code"])
    img = _berth_image(loc["code"])
    return render_template(
        "berth_editor.html", loc=loc, layout=layout, feed_berths=berths,
        received_at=got and got["received_at"],
        image_url=img and url_for("berth_image", code=loc["code"], v=int(os.path.getmtime(img))),
    )


@app.route("/data/<code>/berths/image", methods=["GET", "POST"])
@admin
def berth_image(code):
    loc = _feed_loc(code)
    if request.method == "GET":
        img = _berth_image(loc["code"])
        return send_file(img) if img else abort(404)
    # Browsers resend Basic auth cross-site; a custom header forces a CORS preflight,
    # so another site cannot post a form here. (The layout save needs JSON, same effect.)
    if request.headers.get("X-Requested-With") != "fetch":
        abort(403)
    up = request.files.get("image")
    ext = up and BERTH_IMG_TYPES.get(up.mimetype)
    if not ext:
        return jsonify(ok=False, error="send a PNG, JPEG or WebP file in the 'image' field"), 400
    old = _berth_image(loc["code"])
    _write_atomic(os.path.join(config.FEED_DIR, f"{loc['code']}_berth{ext}"), up.read())
    if old and not old.endswith(ext):
        os.remove(old)
    return jsonify(ok=True)


@app.post("/data/<code>/berths/layout")
@admin
def berth_layout(code):
    loc = _feed_loc(code)
    try:
        layout = clean_layout(request.get_json(silent=True) or {})
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    _write_atomic(_layout_path(loc["code"]), json.dumps(layout, indent=2).encode())
    return jsonify(ok=True, berths=len(layout["berths"]))



# ---------------------------------------------------------------------------
# Throughput targets for feed ports, entered on /data (feeds do not carry
# trustworthy ones). Stored as {"2026-27": {"year": MT, "months": {"4": MT, ...}}}.
# ---------------------------------------------------------------------------

FY_MONTHS = [4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2, 3]


def _targets_path(code):
    return os.path.join(config.FEED_DIR, f"{code}_targets.json")


def _targets(code):
    try:
        with open(_targets_path(code), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def parse_target(text):
    """Form box -> MT or None (blank). Commas allowed (Indian grouping); raises ValueError."""
    text = (text or "").replace(",", "").strip()
    if not text:
        return None
    v = float(text)
    if not 0 <= v < 1e12:
        raise ValueError(text)
    return v


@app.route("/data/<code>/targets", methods=["GET", "POST"])
@admin
def feed_targets(code):
    loc = _feed_loc(code)
    this_fy = fy_label(datetime.now().date())
    start = int(this_fy[:4])
    choices = [f"{y}-{str(y + 1)[2:]}" for y in (start - 1, start, start + 1)]
    fy = request.values.get("fy", this_fy)
    if fy not in choices:
        abort(404)
    targets = _targets(loc["code"])
    error = None
    if request.method == "POST":
        # Browsers resend Basic auth cross-site: refuse a form posted from another site.
        if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            abort(403)
        try:
            entry = {"year": parse_target(request.form.get("year")),
                     "months": {str(m): v for m in FY_MONTHS if (v := parse_target(request.form.get(f"m{m}"))) is not None}}
        except ValueError as e:
            error = f"Not a number: {e}"
        else:
            targets[fy] = entry
            _write_atomic(_targets_path(loc["code"]), json.dumps(targets, indent=2).encode())
            return redirect(url_for("feed_targets", code=loc["code"], fy=fy, saved=1))
    entry = targets.get(fy, {})
    months = [(m, datetime(int(fy[:4]) + (m < 4), m, 1).strftime("%B %Y"), entry.get("months", {}).get(str(m)))
              for m in FY_MONTHS]
    return render_template("targets.html", loc=loc, fy=fy, choices=choices, months=months,
                           year=entry.get("year"), error=error, saved=request.args.get("saved"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)

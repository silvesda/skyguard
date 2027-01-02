"""SkyGuard: local server (Python standard library only).

Serves index.html and fetches flight data from free ADS-B services, because
they do not allow direct requests from the browser (CORS).

Start:  py server.py --open
Online: python server.py --online   (needs the environment variable SKYGUARD_PASSWORD)
"""
import base64
import functools
import gzip
import hashlib
import hmac
import json
import math
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ONLINE = "--online" in sys.argv
PORT = int(os.environ.get("PORT", 8377)) if ONLINE else 8377
INDEX = Path(__file__).resolve().parent / "index.html"
# Home screen icon, also served without a login because the phone fetches it without the cookie
APP_FILES = {"/apple-touch-icon.png": "image/png", "/icon-512.png": "image/png",
             "/manifest.webmanifest": "application/manifest+json"}

# Radius search, 250 nautical miles at most. If the first source fails, the second is used.
POINT_SOURCES = [
    # adsb.fi allows 1 request per second; adsb.lol already throttles at one every 5 seconds
    ("adsb.fi", "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{dist}"),
    ("adsb.lol", "https://api.adsb.lol/v2/point/{lat}/{lon}/{dist}"),
]
WORLD_URL = "https://opensky-network.org/api/states/all"

MIN_GAP = 1.05      # seconds between two requests to the same service
POINT_CACHE = 3     # seconds
WORLD_CACHE = 90    # OpenSky allows only about 100 anonymous world queries per day
COOLDOWN = 30       # pause for a service after an error

lock = threading.Lock()
world_lock = threading.Lock()
last_call = {}
down_until = {}
cache = {}


def fetch_json(url, timeout=12):
    req = urllib.request.Request(url, headers={
        "User-Agent": "SkyGuard/1.0",
        "Accept-Encoding": "gzip",
    })
    with urllib.request.urlopen(req, timeout=timeout) as res:
        body = res.read()
        if res.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


def num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def from_readsb(a):
    if num(a.get("lat")) is None or num(a.get("lon")) is None:
        return None
    ground = a.get("alt_baro") == "ground"
    alt = num(a.get("alt_baro"))
    if alt is None and not ground:
        alt = num(a.get("alt_geom"))
    vr = num(a.get("baro_rate"))
    return {
        "hex": a.get("hex"), "cs": (a.get("flight") or "").strip(),
        "reg": a.get("r") or "", "type": a.get("t") or "",
        "lat": a["lat"], "lon": a["lon"], "alt": alt, "ground": ground,
        "gs": num(a.get("gs")), "trk": num(a.get("track", a.get("true_heading"))),
        "vr": vr if vr is not None else num(a.get("geom_rate")),
        "sq": a.get("squawk") or "", "cat": a.get("category") or "",
        "seen": num(a.get("seen_pos")) or 0,
        "rate": num(a.get("track_rate")),       # rate of turn in degrees per second
        "mlat": a.get("type") == "mlat",        # computed from signal timing, much less precise
    }


def from_opensky(s, now):
    if s[5] is None or s[6] is None:
        return None
    alt = s[7] if s[7] is not None else s[13]
    return {
        "hex": s[0], "cs": (s[1] or "").strip(), "reg": "", "type": "",
        "lon": s[5], "lat": s[6],
        "alt": None if alt is None else round(alt / 0.3048), "ground": bool(s[8]),
        "gs": None if s[9] is None else s[9] * 1.943844, "trk": s[10],
        "vr": None if s[11] is None else s[11] / 0.3048 * 60,
        "sq": s[14] or "", "cat": "", "seen": max(0, now - (s[3] or now)),
    }


clock_offset = 0.0


def source_time(now):
    """Converts the time stamp of a source to the local clock.

    Arrival times vary by more than a second, which would be several hundred meters
    on the map. The time stamps of the sources agree to within 0.1 s.
    """
    global clock_offset
    arrived = time.time()
    if not num(now):
        return arrived
    if now > 1e11:
        now /= 1000
    if abs(arrived - now) > 600:    # computer clock is wrong or the time stamp is unusable
        return arrived
    clock_offset = min(clock_offset, arrived - now)
    return now + clock_offset


def with_age(entry):
    return {**entry["data"], "age": round(time.time() - entry["measured"], 2)}


def get_point(lat, lon, dist):
    key = (round(lat, 3), round(lon, 3), dist)
    with lock:
        hit = cache.get(key)
        if hit and time.time() - hit["t"] < POINT_CACHE:
            return with_age(hit)
        errors = []
        for name, template in POINT_SOURCES:
            if time.time() < down_until.get(name, 0):
                errors.append(f"{name}: paused after an error")
                continue
            wait = MIN_GAP - (time.time() - last_call.get(name, 0))
            if wait > 0:
                time.sleep(wait)
            try:
                raw = fetch_json(template.format(lat=key[0], lon=key[1], dist=dist))
                planes = [p for p in map(from_readsb, raw.get("ac") or []) if p]
            except Exception as exc:
                errors.append(f"{name}: {exc}")
                print(time.strftime("%H:%M:%S"), f"{name} paused for {COOLDOWN} s: {exc}", flush=True)
                down_until[name] = time.time() + COOLDOWN
                continue
            finally:
                last_call[name] = time.time()
            for old in [k for k, v in cache.items() if time.time() - v["t"] > 30]:
                del cache[old]
            cache[key] = {"t": time.time(), "measured": source_time(raw.get("now")), "data": {"src": name, "ac": planes}}
            return with_age(cache[key])
    raise RuntimeError("; ".join(errors))


world = {}


def get_world():
    with world_lock:
        if world and time.time() - world["t"] < WORLD_CACHE:
            return with_age(world)
        raw = fetch_json(WORLD_URL, timeout=30)
        now = raw.get("time") or time.time()
        planes = [p for p in (from_opensky(s, now) for s in raw.get("states") or []) if p]
        world.update(t=time.time(), measured=source_time(now), data={"src": "OpenSky", "ac": planes})
        return with_age(world)


# ---------- Official drone zones of Switzerland and Liechtenstein ----------
# 14 MB at the source, so the server drops what the map does not need and thins out the outlines.
ZONES_URL = ("https://data.geo.admin.ch/ch.bazl.einschraenkungen-drohnen/einschraenkungen-drohnen/"
             "einschraenkungen-drohnen_4326.geojson")
ZONES_CHECK = 7200      # seconds until the source is asked for a newer version
ZONES_RETRY = 300       # seconds after an error, as long as an older version is available
ZONES_TOLERANCE = 3     # meters an outline may move
zones_lock = threading.Lock()
drone_zones = {}


def thin(ring, tolerance=ZONES_TOLERANCE):
    """Drops points of an outline that are within the tolerance of the line between their neighbors."""
    kx = 111320 * math.cos(math.radians(ring[0][1]))
    xy = [(p[0] * kx, p[1] * 111200) for p in ring]
    keep, a, base, low, high, far = [0], 0, None, -math.pi, math.pi, 0
    i = 1
    while i < len(xy):
        dx, dy = xy[i][0] - xy[a][0], xy[i][1] - xy[a][1]
        dist = math.hypot(dx, dy)
        if dist > tolerance:
            angle = math.atan2(dy, dx)
            if base is None:
                base = angle
            turn = (angle - base + math.pi) % (2 * math.pi) - math.pi
            fits = low <= turn <= high and dist >= far
        else:
            fits = base is None
        if not fits and i - 1 > a:
            a = i - 1
            keep.append(a)
            base, low, high, far = None, -math.pi, math.pi, 0
            continue
        if dist > tolerance:
            spread = math.asin(tolerance / dist)
            low, high, far = max(low, turn - spread), min(high, turn + spread), dist
        i += 1
    if keep[-1] != len(xy) - 1:
        keep.append(len(xy) - 1)
    return [ring[k] for k in keep] if len(keep) >= 4 else ring


def from_uas(feature):
    p, shape = feature["properties"], feature["geometry"]
    if not shape or shape["type"] not in ("Polygon", "MultiPolygon"):
        return None
    polys = [shape["coordinates"]] if shape["type"] == "Polygon" else shape["coordinates"]
    rule = p.get("restrictionConditions") or ""
    site = p.get("siteURL") or ""
    return {
        "name": p.get("name") or "", "why": p.get("reason") or "", "rule": rule,
        "heavy": "more than 250 g" in rule,         # everything else applies to every drone
        "lo": p.get("lowerLimit"), "loRef": p.get("lowerVerticalReference"),
        "hi": p.get("upperLimit"), "hiRef": p.get("upperVerticalReference"),
        "from": p.get("startDateTime") or "", "to": p.get("endDateTime") or "",
        "office": p.get("authorityName") or "", "site": site if site.startswith(("https://", "http://")) else "",
        "polys": [[[[round(c[1], 5), round(c[0], 5)] for c in thin(ring)] for ring in poly] for poly in polys],
    }


def get_drone_zones():
    """Returns the zones as compressed JSON. An older version is kept if the source does not answer."""
    with zones_lock:
        if drone_zones and time.time() < drone_zones["next"]:
            return drone_zones["body"]
        headers = {"User-Agent": "SkyGuard/1.0", "Accept-Encoding": "gzip"}
        if drone_zones.get("etag"):
            headers["If-None-Match"] = drone_zones["etag"]
        try:
            with urllib.request.urlopen(urllib.request.Request(ZONES_URL, headers=headers), timeout=60) as res:
                raw, etag, changed = res.read(), res.headers.get("ETag"), res.headers.get("Last-Modified") or ""
                if res.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            found = [z for z in map(from_uas, json.loads(raw)["features"]) if z]
            if not found:
                raise RuntimeError("no zones in the official data")
            body = json.dumps({"changed": changed, "zones": found}, separators=(",", ":"), ensure_ascii=False)
            drone_zones.update(body=gzip.compress(body.encode("utf-8"), 6), etag=etag, next=time.time() + ZONES_CHECK)
        except Exception as exc:
            if not drone_zones:
                raise
            unchanged = isinstance(exc, urllib.error.HTTPError) and exc.code == 304
            drone_zones["next"] = time.time() + (ZONES_CHECK if unchanged else ZONES_RETRY)
            if not unchanged:
                print("Drone zones, keeping the older version:", exc, flush=True)
        return drone_zones["body"]


# Windows speaks the text into a WAV file. The text arrives on stdin, never as part of the command.
SAY_SCRIPT = r"""
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Speech
$text = (New-Object IO.StreamReader([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)).ReadToEnd()
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq 'en' } | Select-Object -First 1
if (-not $v) { exit 3 }
$s.SelectVoice($v.VoiceInfo.Name); $s.Rate = 3
$m = New-Object IO.MemoryStream
$s.SetOutputToWaveStream($m); $s.Speak($text); $s.SetOutputToNull()
[Console]::Out.Write([Convert]::ToBase64String($m.ToArray()))
"""
SAY_MAX = 1000      # characters
say_lock = threading.Lock()


@functools.lru_cache(maxsize=32)
def say(text):
    command = base64.b64encode(SAY_SCRIPT.encode("utf-16-le")).decode()
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        input=text.encode("utf-8"), capture_output=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode == 3:
        raise RuntimeError("no English Windows voice installed")
    if done.returncode or not done.stdout:
        raise RuntimeError(done.stderr.decode("utf-8", "replace")[:300] or "speech failed")
    return base64.b64decode(done.stdout)


# ---------- Login, only used online ----------
SESSION_DAYS = 90
MAX_FAILURES, FAILURE_WINDOW = 10, 300      # wrong passwords allowed per 5 minutes, for all visitors together
session_keys = []       # one per password, so changing a password only logs out the devices that used it
failures = []
login_lock = threading.Lock()

LOGIN_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>SkyGuard</title>
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<meta name="apple-mobile-web-app-title" content="SkyGuard">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<link rel="manifest" href="manifest.webmanifest">
<style>
body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #0b0e11; color: #d5dde2; font: 16px/1.5 "Cascadia Mono", Consolas, Menlo, monospace; }
form { box-sizing: border-box; width: min(340px, 92vw); padding: 20px; background: #12171c; border: 1px solid #1793d1; }
h1 { margin: 0 0 14px; font-size: 18px; color: #1793d1; }
input, button { box-sizing: border-box; width: 100%; margin-top: 6px; padding: 9px; font: inherit; border: 1px solid #5b6b76; background: #06080a; color: inherit; }
button { margin-top: 14px; background: #1793d1; border-color: #1793d1; color: #04121a; font-weight: 700; cursor: pointer; }
:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
p { margin: 12px 0 0; color: #f0635a; }
</style></head><body><form method="post" action="/login"><h1>SkyGuard</h1>
<label for="pw">Password</label>
<input type="text" name="username" value="skyguard" autocomplete="username" hidden>
<input type="password" id="pw" name="password" autocomplete="current-password" required autofocus>
<button>Log in</button><!--message--></form></body></html>"""


def derive_key(password):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), b"skyguard-session", 200_000)


def sign(key, expires):
    return hmac.new(key, str(expires).encode(), hashlib.sha256).hexdigest()


def new_session(key):
    expires = int(time.time()) + SESSION_DAYS * 86400
    return (f"session={expires}.{sign(key, expires)}; Max-Age={SESSION_DAYS * 86400}; "
            "Path=/; HttpOnly; Secure; SameSite=Strict")


def session_key(cookie_header):
    """Returns the key that signed the session cookie, or None without a valid session."""
    for part in (cookie_header or "").split(";"):
        name, _, value = part.strip().partition("=")
        expires, _, mac = value.partition(".")
        if name == "session" and expires.isascii() and expires.isdigit() and len(expires) < 12:
            for key in session_keys:
                if int(expires) > time.time() and hmac.compare_digest(mac.encode(), sign(key, int(expires)).encode()):
                    return key
    return None


def try_login(password):
    """Returns the status and the key: 200 for a right password, 401 for a wrong one, 429 after too many."""
    with login_lock:        # one at a time, so parallel guesses cannot slip past the limit
        now = time.time()
        failures[:] = [t for t in failures if now - t < FAILURE_WINDOW]
        if len(failures) >= MAX_FAILURES:
            return 429, None
        entered = derive_key(password)
        for key in session_keys:
            if hmac.compare_digest(entered, key):
                return 200, key
        failures.append(now)
        return 401, None


class Handler(BaseHTTPRequestHandler):
    timeout = 30 if ONLINE else None        # drop connections that send nothing

    def reply(self, status, body, ctype, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if ONLINE:
            for item in (("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
                         ("X-Robots-Tag", "noindex"), ("Referrer-Policy", "strict-origin-when-cross-origin")):
                self.send_header(*item)
        for item in headers:
            self.send_header(*item)
        self.end_headers()
        self.wfile.write(body)

    def reply_json(self, status, data):
        self.reply(status, json.dumps(data, separators=(",", ":")).encode(), "application/json")

    def reply_login(self, status, message=""):
        page = LOGIN_PAGE.replace("<!--message-->", f'<p role="alert">{message}</p>' if message else "")
        self.reply(status, page.encode(), "text/html; charset=utf-8")

    def read_body(self, limit):
        length = self.headers.get("Content-Length") or ""
        if not (length.isascii() and length.isdigit() and len(length) < 10 and 0 < int(length) <= limit):
            self.close_connection = True
            return None
        return self.rfile.read(int(length)).decode("utf-8", "replace")

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/healthz":
            return self.reply(200, b"ok", "text/plain")
        if url.path in APP_FILES:
            return self.reply(200, INDEX.with_name(url.path[1:]).read_bytes(), APP_FILES[url.path])
        key = session_key(self.headers.get("Cookie")) if ONLINE else None
        if ONLINE and not key:
            if url.path == "/":
                return self.reply_login(200)
            return self.reply_json(401, {"error": "Not logged in"})
        if url.path == "/":
            page = INDEX.read_bytes()
            if not ONLINE:
                return self.reply(200, page, "text/html; charset=utf-8")
            page = page.replace(b'data-mode="local"', b'data-mode="online"', 1)
            return self.reply(200, page, "text/html; charset=utf-8", [("Set-Cookie", new_session(key))])
        if url.path == "/api/point":
            try:
                q = parse_qs(url.query)
                lat, lon = float(q["lat"][0]), float(q["lon"][0])
                dist = int(q["dist"][0])
                if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 1 <= dist <= 250):
                    raise ValueError
            except (KeyError, ValueError):
                return self.reply_json(400, {"error": "Invalid coordinates"})
            return self.answer(lambda: get_point(lat, lon, dist))
        if url.path == "/api/world":
            return self.answer(get_world)
        if url.path == "/api/dronezones":
            try:
                body = get_drone_zones()
            except Exception as exc:
                print("Data error:", exc, flush=True)
                return self.reply_json(502, {"error": str(exc)})
            return self.reply(200, body, "application/json", [("Content-Encoding", "gzip")])
        self.reply_json(404, {"error": "Not found"})

    def do_POST(self):
        if ONLINE:          # the voice comes from the browser, so logging in is all there is to post
            return self.login() if self.path == "/login" else self.reply_json(404, {"error": "Not found"})
        # Other websites cannot send this header, so only our own page can make the computer talk
        allowed = self.path == "/api/say" and self.headers.get("X-SkyGuard")
        text = self.read_body(SAY_MAX) if allowed else None
        if text is None:
            self.close_connection = True
            return self.reply_json(400, {"error": "Invalid request"})
        try:
            with say_lock:
                wav = say(text)
        except Exception as exc:
            print("Voice error:", exc, flush=True)
            return self.reply_json(501, {"error": str(exc)})
        self.reply(200, wav, "audio/wav")

    def login(self):
        form = parse_qs(self.read_body(2000) or "")
        status, key = try_login(form.get("password", [""])[0])
        if status == 200:
            return self.reply(303, b"", "text/plain", [("Location", "/"), ("Set-Cookie", new_session(key))])
        print("Login failed:", status, flush=True)
        self.reply_login(status, "Wrong password." if status == 401 else "Too many attempts. Try again in 5 minutes.")

    def answer(self, load):
        try:
            data = load()
        except Exception as exc:
            print("Data error:", exc, flush=True)
            return self.reply_json(502, {"error": str(exc)})
        self.reply_json(200, data)

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass  # the browser cancelled the request

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # otherwise two servers could share the port on Windows
    daemon_threads = True


def run_online():
    password = os.environ.get("SKYGUARD_PASSWORD", "")
    second = os.environ.get("SKYGUARD_PASSWORD2", "")
    if len(password) < 12:
        sys.exit("Set SKYGUARD_PASSWORD to a password with at least 12 characters.")
    session_keys.append(derive_key(password))
    if len(second) >= 12:
        session_keys.append(derive_key(second))
    elif second:
        print("SKYGUARD_PASSWORD2 is ignored, it needs at least 12 characters.", flush=True)
    print(f"SkyGuard is running online on port {PORT}, passwords active: {len(session_keys)}", flush=True)
    Server(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    if ONLINE:
        run_online()
    address = f"http://localhost:{PORT}/"
    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"Port {PORT} is in use, the app is probably running already: {address}")
        if "--open" in sys.argv:
            webbrowser.open(address)
        sys.exit(0)
    print(f"SkyGuard is running: {address}  (to stop: close this window or press Ctrl+C)", flush=True)
    if "--open" in sys.argv:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass

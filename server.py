"""SkyGuard: local server (Python standard library only).

Serves index.html and fetches flight data from free ADS-B services, because
they do not allow direct requests from the browser (CORS).

Start:  py server.py --open
"""
import base64
import functools
import gzip
import json
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PORT = 8377
INDEX = Path(__file__).resolve().parent / "index.html"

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


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def reply_json(self, status, data):
        self.reply(status, json.dumps(data, separators=(",", ":")).encode(), "application/json")

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            return self.reply(200, INDEX.read_bytes(), "text/html; charset=utf-8")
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
        self.reply_json(404, {"error": "Not found"})

    def do_POST(self):
        # Other websites cannot send this header, so only our own page can make the computer talk
        length = int(self.headers.get("Content-Length") or 0)
        if self.path != "/api/say" or not self.headers.get("X-SkyGuard") or not 0 < length <= SAY_MAX:
            self.close_connection = True
            return self.reply_json(400, {"error": "Invalid request"})
        text = self.rfile.read(length).decode("utf-8", "replace")
        try:
            with say_lock:
                wav = say(text)
        except Exception as exc:
            print("Voice error:", exc, flush=True)
            return self.reply_json(501, {"error": str(exc)})
        self.reply(200, wav, "audio/wav")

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


if __name__ == "__main__":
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

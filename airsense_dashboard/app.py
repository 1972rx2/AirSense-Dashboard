import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit, parse_qs
from urllib.request import Request, build_opener, HTTPRedirectHandler
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from edf import EDF, nightly_summary

LOG = logging.getLogger("airsense")
ROOT = Path(os.getenv("AIRSENSE_DATA", "/data"))
CARD = ROOT / "card"
MANUAL = Path(os.getenv("AIRSENSE_IMPORT", "/share/airsense_import"))
OPTIONS = ROOT / "options.json"
CONFIG = json.loads(OPTIONS.read_text()) if OPTIONS.exists() else {}
ZONE = ZoneInfo(CONFIG.get("timezone", "UTC"))
LIMIT = 32 * 1024 * 1024
DETAIL = re.compile(r"(\d{8})_\d{6}_(BRP|PLD|EVE)\.edf", re.I)
DATE_DIR = re.compile(r"\d{8}")
SERIES = {
    "flow": ("Flow", ("flow",)),
    "pressure": ("Pressure", ("mask pres", "maskpres", "therapy pres", "pressure", "press")),
    "mask_pressure": ("Mask pressure waveform", ("mask pres", "maskpres", "pressure")),
    "leak": ("Leak", ("leak",)),
    "flow_limit": ("Flow limitation", ("flow lim", "flowlim")),
}
METRICS = {
    "ahi": ("AHI", "events/h"),
    "minutes": ("Usage", "min"),
    "leak95": ("95th percentile leak", "L/min"),
    "pressure95": ("95th percentile pressure", "cmH2O"),
}
LOCK = threading.Lock()
STATUS = {"state": "ready", "message": "Ready to import."}
INDEX = Path(__file__).with_name("index.html").read_bytes()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, method="GET"):
    request = Request(url, method=method, headers={"Depth": "1"} if method == "PROPFIND" else {})
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Reader response exceeds transfer limit.")
    return data


def listing(url):
    root = ElementTree.fromstring(fetch(url, "PROPFIND"))
    prefix = unquote(urlsplit(url).path).rstrip("/") + "/"
    for item in root.findall("{DAV:}response"):
        href = item.findtext("{DAV:}href", "")
        path = unquote(urlsplit(href).path).rstrip("/")
        if not path.startswith(prefix):
            continue
        name = path[len(prefix):]
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            continue
        yield name, item.find(".//{DAV:}collection") is not None


def save_edf(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".tmp")
    try:
        staging.write_bytes(data)
        EDF(staging)
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def local_files():
    if not MANUAL.is_dir():
        return
    for path in MANUAL.iterdir():
        if path.name.lower() == "str.edf" and path.is_file():
            yield path, CARD / "STR.edf"
    for path in (MANUAL / "DATALOG").rglob("*"):
        match = DETAIL.fullmatch(path.name)
        if match and path.is_file():
            yield path, CARD / "DATALOG" / match[1] / path.name.upper().replace(".EDF", ".edf")


def reader_files(base, earliest, latest):
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment or parts.username:
        raise ValueError("Set webdav_url to the HTTP(S) address of your SD card root.")
    base = base.rstrip("/") + "/"
    roots = list(listing(base))
    for name, directory in roots:
        if not directory and name.lower() == "str.edf":
            yield base + quote(name), CARD / "STR.edf"
    datalog = next((name for name, directory in roots if directory and name.upper() == "DATALOG"), None)
    if datalog is None:
        raise ValueError("Reader did not expose a DATALOG directory.")
    parent = base + quote(datalog) + "/"
    for name, directory in listing(parent):
        if directory and DATE_DIR.fullmatch(name) and earliest <= name <= latest:
            folder = parent + quote(name) + "/"
            children = ((folder, child) for child, is_dir in listing(folder) if not is_dir)
        elif not directory:
            children = [(parent, name)]
        else:
            continue
        for folder, child in children:
            match = DETAIL.fullmatch(child)
            if match and earliest <= match[1] <= latest:
                yield folder + quote(child), CARD / "DATALOG" / match[1] / child.upper().replace(".EDF", ".edf")


def summary():
    path = CARD / "STR.edf"
    return dict(nightly_summary(EDF(path))) if path.is_file() else {}


def mqtt_publish(rows):
    host = CONFIG.get("mqtt_host")
    day = max(rows, default=None)
    if not host or day is None:
        return
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if CONFIG.get("mqtt_username"):
        client.username_pw_set(CONFIG["mqtt_username"], CONFIG.get("mqtt_password"))
    client.connect(host, CONFIG.get("mqtt_port", 1883), keepalive=30)
    client.loop_start()
    try:
        state = "airsense_dashboard/nightly"
        for key, (name, unit) in {**METRICS, "night": ("Therapy night", None)}.items():
            config = {"name": name, "unique_id": f"airsense_dashboard_{key}",
                      "state_topic": state, "value_template": "{{ value_json." + key + " }}",
                      "device": {"identifiers": ["airsense_dashboard"], "name": "AirSense Dashboard"}}
            if unit:
                config["unit_of_measurement"] = unit
            packet = client.publish(f"homeassistant/sensor/airsense_dashboard_{key}/config",
                                    json.dumps(config), qos=1, retain=True)
            packet.wait_for_publish(8)
            if not packet.is_published():
                raise TimeoutError("MQTT discovery publish timed out")
        payload = {key: rows[day].get(key) for key in METRICS}
        packet = client.publish(state, json.dumps({"night": day, **payload}), qos=1, retain=True)
        packet.wait_for_publish(8)
        if not packet.is_published():
            raise TimeoutError("MQTT state publish timed out")
    finally:
        client.disconnect()
        client.loop_stop()


def sync():
    global STATUS
    try:
        STATUS = {"state": "running", "message": "Reading therapy files."}
        today = datetime.now(ZONE).date()
        errors = imported = 0

        def transfer(entries, get):
            nonlocal errors, imported
            try:
                for source, destination in entries:
                    # Re-read recent sessions because the machine may append to them.
                    if destination.exists() and destination.parent.name.isdigit():
                        cutoff = (today - timedelta(days=2)).strftime("%Y%m%d")
                        if destination.parent.name < cutoff and isinstance(source, str):
                            continue
                    try:
                        save_edf(destination, get(source))
                        imported += 1
                    except (OSError, ValueError):
                        errors += 1
            except (OSError, ValueError, ElementTree.ParseError) as exc:
                LOG.warning("Could not list source (%s)", type(exc).__name__)
                errors += 1

        transfer(local_files(), lambda path: path.read_bytes() if path.stat().st_size <= LIMIT
                 else b"")
        if base := CONFIG.get("webdav_url"):
            earliest = (today - timedelta(days=CONFIG.get("history_days", 14))).strftime("%Y%m%d")
            transfer(reader_files(base, earliest, today.strftime("%Y%m%d")), fetch)
        message = f"Read {imported} file(s)."
        if errors:
            message += f" {errors} read error(s). Check reader address, card access and file completeness."
        if not imported and not errors:
            message += " Configure WebDAV or copy SD files into share/airsense_import."
        try:
            mqtt_publish(summary())
        except Exception as exc:
            LOG.warning("MQTT publish failed (%s)", type(exc).__name__)
            errors += 1
            message += " MQTT publish failed. Check broker settings."
        STATUS = {"state": "warning" if errors else "done", "message": message}
    finally:
        LOCK.release()


def start_sync():
    if not LOCK.acquire(blocking=False):
        return False
    threading.Thread(target=sync, daemon=True).start()
    return True


def schedule():
    last = None
    while True:
        now = datetime.now(ZONE)
        day = now.date()
        if day != last and now.strftime("%H:%M") >= CONFIG.get("sync_time", "10:00"):
            if start_sync():
                last = day
        time.sleep(20)


def detail_dates():
    for path in (CARD / "DATALOG").glob("*/*"):
        if not (match := DETAIL.fullmatch(path.name)):
            continue
        try:
            start = datetime.strptime(path.name[:15], "%Y%m%d_%H%M%S")
        except ValueError:
            continue
        yield (start + timedelta(hours=12)).date().isoformat(), path


def charts(day):
    end = datetime.fromisoformat(day) + timedelta(hours=12)
    start = end - timedelta(days=1)
    result = {key: {"name": label, "segments": []} for key, (label, _) in SERIES.items()}
    events = set()
    folders = [(start + timedelta(days=i)).strftime("%Y%m%d") for i in (0, 1)]
    for folder in folders:
        for path in (CARD / "DATALOG" / folder).glob("*.edf"):
            if not (match := DETAIL.fullmatch(path.name)):
                continue
            kind = match[2].upper()
            try:
                edf = EDF(path)
                offset = (edf.start - start).total_seconds()
                if kind == "EVE":
                    events.update((round((when - start).total_seconds(), 2), label)
                                  for when, _, label in edf.annotations() if start <= when < end)
                    continue
                for key, (_, aliases) in SERIES.items():
                    for i, label in enumerate(edf.labels):
                        if (label.lower() not in aliases
                                or (key == "pressure" and kind != "PLD")
                                or (key == "mask_pressure" and kind != "BRP")):
                            continue
                        values = edf.values(i)
                        step = edf.seconds / edf.samples[i]
                        stride = max(1, math.ceil(len(values) / 1600))
                        factor = 60 if key == "leak" and edf.units[i].lower().replace(" ", "") == "l/s" else 1
                        points = []
                        for a in range(0, len(values), stride):
                            b = min(len(values), a + stride)
                            window = range(a, b)
                            for j in sorted({min(window, key=values.__getitem__), max(window, key=values.__getitem__)}):
                                stamp = offset + step * j
                                if 0 <= stamp < 86400 and math.isfinite(values[j]):
                                    points.append([round(stamp, 2), round(values[j] * factor, 2)])
                        if points:
                            result[key]["unit"] = "L/min" if factor == 60 else edf.units[i]
                            result[key]["segments"].append(points)
                        break
            except (ValueError, OSError):
                LOG.warning("Skipped unreadable chart file")
    return {"series": result, "events": sorted(events)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def allowed(self):
        if os.getenv("AIRSENSE_INGRESS") and self.client_address[0] != "172.30.32.2":
            self.send_error(403)
            return False
        return True

    def reply(self, payload, *, page=False, code=200):
        body = payload if page else json.dumps(payload, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8" if page else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed():
            return
        url = urlsplit(self.path)
        if url.path == "/":
            self.reply(INDEX, page=True)
        elif url.path == "/api/nights":
            rows = summary()
            for day, _ in detail_dates():
                rows.setdefault(day, {})
            self.reply({"nights": sorted(rows.items(), reverse=True), "status": STATUS})
        elif url.path == "/api/charts":
            day = parse_qs(url.query).get("date", [""])[0]
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                    raise ValueError
                datetime.fromisoformat(day)
            except ValueError:
                self.reply({"message": "Invalid therapy date."}, code=400)
                return
            self.reply(charts(day))
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.allowed():
            return
        if self.path != "/api/sync":
            self.send_error(404)
        elif self.headers.get("X-AirSense-Action") != "sync":
            self.send_error(403)
        else:
            self.reply({"started": start_sync()}, code=202)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    ROOT.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=schedule, daemon=True).start()
    bind = "0.0.0.0" if os.getenv("AIRSENSE_INGRESS") else "127.0.0.1"
    ThreadingHTTPServer((bind, 8099), Handler).serve_forever()

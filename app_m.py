import csv
import io
import json
import ipaddress
import posixpath
import re
import signal
import socket
import sys
import threading
import time
import zipfile
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from collections import deque
from datetime import datetime
from pathlib import Path

import requests
import urllib3
from flask import Flask, Response, request, jsonify, render_template, redirect
from werkzeug.serving import make_server

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# ============================================================
# CONFIGURATION
# ============================================================

# ------------------------------------------------------------
# FX9600
# ------------------------------------------------------------

READER_IP = " "
READER_USERNAME = " "
READER_PASSWORD = " "
READER_PORT = 443

READER_BASE_URL = f"https://{READER_IP}"

# FX9600 normally uses a self-signed HTTPS certificate.
VERIFY_SSL = False


# ------------------------------------------------------------
# PYTHON HTTP SERVER
# ------------------------------------------------------------

PYTHON_HOST = "0.0.0.0"
PYTHON_PORT = 5000


def middleware_addresses():
    """Ask the OS which local IPv4 address it would use to reach the reader."""
    try:
        reader = ipaddress.IPv4Address(READER_IP.strip())
        if reader.is_unspecified:
            raise ValueError("Missing reader address")
        # UDP connect selects a route without sending data to the reader.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((str(reader), READER_PORT))
            local_ip = route.getsockname()[0]
    except (OSError, ValueError, OverflowError):
        local_ip = ""

    return {
        "middleware_ip": local_ip,
        "rfid_endpoint": f"http://{local_ip}:{PYTHON_PORT}/api/rfid" if local_ip else "",
    }



# ------------------------------------------------------------
# ITEM MASTER
# ------------------------------------------------------------

ITEMS_FILE = Path(__file__).resolve().parent / "items.json"
HISTORY_FILE = Path(__file__).resolve().parent / "history.json"
SETTINGS_FILE = Path(__file__).resolve().parent / "app_settings.json"

# Optional spreadsheet to import automatically at startup.
# Leave as None to import files through the Flask UI instead.
ITEMS_EXCEL_PATH = None

# Notify the ERP endpoint when the item master is empty.
NO_ITEMS_NOTIFY_URL = (
    "https://apparel-demo.storenxt.in/api/method/"
    "rfid_retail.middleware.notify"
)
NO_ITEMS_NOTIFY_MESSAGE = "there are no items"
EMPTY_ITEMS_NOTIFY_INTERVAL = 15
EMPTY_ITEMS_NOTIFY_MESSAGE = NO_ITEMS_NOTIFY_MESSAGE
READER_HEALTH_CHECK_INTERVAL = 5
#ITEMS_EXCEL_PATH = r"C:\path\to\items.xlsx"

# ------------------------------------------------------------
# RFID TAG PRESENCE
# ------------------------------------------------------------

# If the reader does not report a tag for this amount
# of time, we consider that tag out of range.
TAG_TIMEOUT = 4.0

# GPO1 pulse duration after a triggering tag is first detected.
RELAY_ON_DURATION = 4.0


# In identification mode, the current item must be absent for this
# amount of time before the same EPC can be accepted as a new scan.
# This prevents repeated reader reports while the item is still in the gate.
IDENTIFICATION_REARM_TIMEOUT = TAG_TIMEOUT

PRESENCE_CHECK_INTERVAL = 0.2


# ------------------------------------------------------------
# GPO
# ------------------------------------------------------------

# GPO1 controls the alarm / relay.
RELAY_GPO = 1

# GPO4 indicates the idle / no-alarm state.
NO_TAG_GPO = 4


# ============================================================
# FLASK APPLICATION
# ============================================================

app = Flask(__name__)


@app.after_request
def log_item_api_response(response):
    logged_apis = {
        ("POST", "/api/master/items"),
        ("DELETE", "/api/master/items"),
        ("POST", "/api/pos/transaction"),
    }
    api_key = (request.method, request.path)

    if api_key in logged_apis:
        try:
            response_body = response.get_json(silent=True)
            formatted_body = json.dumps(response_body, ensure_ascii=False)
        except (TypeError, ValueError):
            formatted_body = response.get_data(as_text=True)

        print(
            f"[API RESPONSE] {request.method} {request.path} "
            f"| HTTP {response.status_code} | {formatted_body}"
        )

    return response


# ============================================================
# GLOBAL VARIABLES
# ============================================================

reader_token = None
reader_inventory_running = False
reader_connection_reachable = False
reader_connection_lost = False
READER_CONNECT_ERROR = "can't connect check the reader credentials"
MISSING_READER_CREDENTIALS = "Check for credentials"
reader_connect_error = None
reader_start_error = None

token_lock = threading.Lock()
reader_mode_lock = threading.Lock()
items_lock = threading.Lock()
tag_lock = threading.Lock()
relay_lock = threading.Lock()
identification_lock = threading.Lock()


# EPC -> last time the tag was received
last_seen = {}

# EPC -> whether the tag is currently considered active
tag_active = {}

# EPC -> item index for fast RFID lookups.
items_by_epc = {}
item_index_ready = False
items_file_mtime_ns = None
rfid_events = deque(maxlen=300)
rfid_events_lock = threading.Lock()
history_lock = threading.Lock()

# Current output state: False = OFF, True = ON, None = unknown.
relay_state = False
no_tag_state = False
relay_trigger_deadline = None
relay_suppressed_until_clear = False
# Triggering EPCs already logged during their current continuous presence.
alarm_seen_tags = set()

# Flask server thread
server_thread = None
monitor_thread = None
monitor_stop_event = threading.Event()
empty_items_monitor_thread = None
empty_items_monitor_stop = threading.Event()
empty_items_notice = None
reader_connection_monitor_thread = None
reader_connection_monitor_stop = threading.Event()


# ------------------------------------------------------------
# IDENTIFICATION MODE
# ------------------------------------------------------------

# False = normal gate mode
# True  = staff identification mode
identification_mode = False

# EPC currently being identified.
# Only one item is handled at a time.
identification_epc = None

# Result for the current identification item.
identification_alarm = False

# True after an item has been processed and we are waiting for it
# to leave the read zone before accepting another scan.
identification_waiting_for_removal = False


# ============================================================
# ITEM MASTER FUNCTIONS
# ============================================================

def load_items():
    """
    Load items from items.json.

    Supported formats:

    1.
    [
        {...},
        {...}
    ]

    2.
    {
        "items": [
            {...},
            {...}
        ]
    }
    """

    try:
        with open(
            ITEMS_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            content = file.read()

        if not content.strip():
            return []

        data = json.loads(content)

        if isinstance(data, list):
            return data

        if isinstance(data, dict):
            return data.get("items", [])

        return []

    except FileNotFoundError:

        print("\n[ITEMS] items.json not found.")
        print("[ITEMS] Creating empty item list.")

        return []

    except json.JSONDecodeError as e:

        print("\n[ITEMS] Invalid JSON in items.json.")
        print(f"[ITEMS] Error: {e}")

        return []

    except Exception as e:

        print("\n[ITEMS] Error loading items:")
        print(e)

        return []


def save_items(items):
    """
    Save items to items.json.
    """

    try:
        temporary_path = ITEMS_FILE.with_suffix(".tmp")
        with open(temporary_path, "w", encoding="utf-8") as file:

            json.dump(
                {
                    "items": items
                },
                file,
                indent=4
            )

        temporary_path.replace(ITEMS_FILE)

        return True

    except Exception as e:

        print("\n[ITEMS] Error saving items:")
        print(e)

        return False


def notify_no_items(message):
    """Tell the ERP middleware that the local item master is empty."""

    try:
        response = requests.post(
            NO_ITEMS_NOTIFY_URL,
            json={"message": message},
            timeout=5,
        )
        response_body = response.text.strip() or "<empty response body>"
        if len(response_body) > 4000:
            response_body = response_body[:4000] + "... <truncated>"
        print(
            f"[ITEMS] Notification API response | HTTP {response.status_code} "
            f"| {response_body}"
        )
        response.raise_for_status()

        try:
            body = response.json()
        except ValueError:
            body = {}

        if isinstance(body, dict) and (body.get("exc") or body.get("exc_type")):
            print("[ITEMS] Empty-list notification was rejected by the API.")
            return False

        print("[ITEMS] Empty-list notification sent.")
        return True
    except requests.exceptions.RequestException as error:
        print(f"[ITEMS] Could not send empty-list notification: {error}")
        return False

def empty_items_notification_monitor():
    """Notify at the configured interval for as long as the item list is empty."""

    global empty_items_notice
    empty_since = None
    last_attempt = None

    while not empty_items_monitor_stop.wait(0.5):
        with items_lock:
            items_empty = not load_items()
        if items_empty:
            now = time.monotonic()
            if empty_since is None:
                empty_since = now
            due_since = empty_since if last_attempt is None else last_attempt
            if now >= due_since + EMPTY_ITEMS_NOTIFY_INTERVAL:
                message = EMPTY_ITEMS_NOTIFY_MESSAGE
                empty_items_notice = {"id": str(time.time_ns()), "message": message}
                notify_no_items(message)
                last_attempt = now
        else:
            empty_items_notice = None
            empty_since = None
            last_attempt = None


def reader_connection_monitor():
    """Heartbeat the connected reader and track its reachability for the UI."""
    global reader_connection_reachable, reader_connection_lost
    disconnected_since = None

    while not reader_connection_monitor_stop.wait(READER_HEALTH_CHECK_INTERVAL):
        token = reader_token
        if not token:
            reader_connection_reachable = False
            reader_connection_lost = False
            disconnected_since = None
            continue

        try:
            response = request_reader_mode("GET", token)
            response.raise_for_status()
            reader_connection_reachable = True
            reader_connection_lost = False
            if disconnected_since is not None:
                print("[READER] Connection restored.")
            disconnected_since = None
        except (requests.exceptions.RequestException, ValueError, AttributeError) as error:
            if reader_token is None:
                reader_connection_reachable = False
                reader_connection_lost = False
                disconnected_since = None
                continue

            reader_connection_reachable = False
            reader_connection_lost = True

            now = time.monotonic()
            if disconnected_since is None:
                disconnected_since = now
                print(f"[READER] Heartbeat failed; reader appears disconnected: {error}")


def normalize_epc(epc):
    """
    Normalize EPC for comparison.
    """

    if epc is None:
        return None

    return str(epc).strip().upper()


def rebuild_item_index(items):
    """Rebuild the EPC lookup dictionary. Call under items_lock on updates."""

    global items_by_epc
    global item_index_ready
    global items_file_mtime_ns

    items_by_epc = {}

    for item in items:
        if not isinstance(item, dict):
            continue

        epc = normalize_epc(item.get("epc"))
        if epc:
            items_by_epc[epc] = item

    try:
        items_file_mtime_ns = ITEMS_FILE.stat().st_mtime_ns
    except OSError:
        items_file_mtime_ns = None

    item_index_ready = True


def get_item_by_epc(epc):
    """
    Find an item using EPC.
    """

    epc = normalize_epc(epc)

    if not epc:
        return None

    with items_lock:
        try:
            current_file_mtime_ns = ITEMS_FILE.stat().st_mtime_ns
        except OSError:
            current_file_mtime_ns = None

        if not item_index_ready or current_file_mtime_ns != items_file_mtime_ns:
            rebuild_item_index(load_items())

        return items_by_epc.get(epc)


def read_spreadsheet_rows(filename, content):
    """Read CSV or the first worksheet from an XLSX file without extra packages."""

    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if extension == "csv":
        text = content.decode("utf-8-sig")
        return list(csv.reader(io.StringIO(text)))

    if extension != "xlsx":
        raise ValueError("Upload an .xlsx or .csv file.")

    namespaces = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "office_rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "package_rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    }

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as workbook_file:
            workbook_xml = ET.fromstring(workbook_file.read("xl/workbook.xml"))
            first_sheet = workbook_xml.find("main:sheets/main:sheet", namespaces)

            if first_sheet is None:
                raise ValueError("The Excel workbook has no worksheets.")

            relationship_id = first_sheet.attrib.get(
                f"{{{namespaces['office_rel']}}}id"
            )
            relationships_xml = ET.fromstring(
                workbook_file.read("xl/_rels/workbook.xml.rels")
            )
            target = None
            for relationship in relationships_xml.findall("package_rel:Relationship", namespaces):
                if relationship.attrib.get("Id") == relationship_id:
                    target = relationship.attrib.get("Target")
                    break

            if not target:
                raise ValueError("Could not locate the first worksheet.")

            sheet_path = (
                target.lstrip("/")
                if target.startswith("/")
                else posixpath.normpath(posixpath.join("xl", target))
            )
            worksheet_xml = ET.fromstring(workbook_file.read(sheet_path))

            shared_strings = []
            if "xl/sharedStrings.xml" in workbook_file.namelist():
                strings_xml = ET.fromstring(workbook_file.read("xl/sharedStrings.xml"))
                for string_item in strings_xml.findall("main:si", namespaces):
                    shared_strings.append("".join(
                        text_node.text or ""
                        for text_node in string_item.findall(".//main:t", namespaces)
                    ))

            parsed_rows = []
            for row_element in worksheet_xml.findall(".//main:sheetData/main:row", namespaces):
                values_by_column = {}
                max_column = -1

                for cell in row_element.findall("main:c", namespaces):
                    cell_ref = cell.attrib.get("r", "")
                    column_match = re.match(r"[A-Z]+", cell_ref.upper())
                    if not column_match:
                        continue

                    column_index = 0
                    for letter in column_match.group(0):
                        column_index = column_index * 26 + ord(letter) - ord("A") + 1
                    column_index -= 1
                    max_column = max(max_column, column_index)

                    cell_type = cell.attrib.get("t")
                    if cell_type == "inlineStr":
                        value = "".join(
                            text_node.text or ""
                            for text_node in cell.findall(".//main:t", namespaces)
                        )
                    else:
                        value_node = cell.find("main:v", namespaces)
                        value = value_node.text if value_node is not None else ""
                        if cell_type == "s" and value:
                            value = shared_strings[int(value)]
                        elif cell_type == "b":
                            value = value == "1"

                    values_by_column[column_index] = value

                parsed_rows.append([
                    values_by_column.get(index, "")
                    for index in range(max_column + 1)
                ])

            return parsed_rows

    except zipfile.BadZipFile as error:
        raise ValueError("The uploaded file is not a valid .xlsx workbook.") from error


def parse_spreadsheet_bool(value, field_name):
    if isinstance(value, bool):
        return value

    text = str(value or "").strip().lower()
    if text in {"", "0", "false", "no", "n"}:
        return False
    if text in {"1", "true", "yes", "y"}:
        return True

    raise ValueError(f"{field_name} must be true/false, yes/no, or 1/0.")


def load_saved_settings():
    """Load settings and report whether saved reader credentials are ready to use."""

    global READER_IP, READER_USERNAME, READER_PASSWORD
    global READER_PORT, READER_BASE_URL
    global TAG_TIMEOUT, IDENTIFICATION_REARM_TIMEOUT, RELAY_ON_DURATION
    global EMPTY_ITEMS_NOTIFY_INTERVAL, EMPTY_ITEMS_NOTIFY_MESSAGE
    global reader_connect_error

    reader_connect_error = MISSING_READER_CREDENTIALS
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as file:
            settings = json.load(file)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(settings, dict):
        return False
    has_credentials = all(
        isinstance(settings.get(key), str) and settings[key].strip()
        for key in ("reader_ip", "reader_username", "reader_password")
    )
    if has_credentials:
        reader_connect_error = None

    # Notification settings are independent of the reader connection settings.
    # Load them first so a missing or invalid reader IP cannot prevent UI-saved
    # notification preferences from taking effect after a restart.
    try:
        notify_interval = int(
            settings.get("empty_items_notify_interval", EMPTY_ITEMS_NOTIFY_INTERVAL)
        )
        if 1 <= notify_interval <= 86400:
            EMPTY_ITEMS_NOTIFY_INTERVAL = notify_interval
        notify_message = str(
            settings.get("empty_items_notify_message", EMPTY_ITEMS_NOTIFY_MESSAGE)
        ).strip()
        if notify_message and len(notify_message) <= 1000:
            EMPTY_ITEMS_NOTIFY_MESSAGE = notify_message
    except (TypeError, ValueError):
        print("[SETTINGS] Saved empty-item notification settings are invalid; using defaults.")

    try:
        reader_ip = str(settings.get("reader_ip", READER_IP)).strip()
        ipaddress.ip_address(reader_ip)
        READER_IP = reader_ip
        username = settings.get("reader_username")
        password = settings.get("reader_password")
        READER_USERNAME = username.strip() if isinstance(username, str) else ""
        READER_PASSWORD = password if isinstance(password, str) else ""
        READER_PORT = int(settings.get("reader_port", READER_PORT))
        READER_BASE_URL = f"https://{READER_IP}:{READER_PORT}"
    except (TypeError, ValueError):
        if has_credentials:
            reader_connect_error = READER_CONNECT_ERROR
        return False

    try:
        timeout = float(settings.get("tag_timeout", TAG_TIMEOUT))
        if 0.5 <= timeout <= 60:
            TAG_TIMEOUT = timeout
            IDENTIFICATION_REARM_TIMEOUT = timeout

        relay_duration = float(settings.get("relay_on_duration", RELAY_ON_DURATION))
        if 0.1 <= relay_duration <= 60:
            RELAY_ON_DURATION = relay_duration

    except (TypeError, ValueError):
        print("[SETTINGS] Saved settings are invalid; using defaults.")

    return has_credentials


def current_settings(include_password=False):
    settings = {
        "reader_ip": READER_IP,
        "reader_username": READER_USERNAME,
        "reader_port": READER_PORT,
        "middleware_port": PYTHON_PORT,
        **middleware_addresses(),
        "tag_timeout": TAG_TIMEOUT,
        "relay_on_duration": RELAY_ON_DURATION,
        "empty_items_notify_interval": EMPTY_ITEMS_NOTIFY_INTERVAL,
        "empty_items_notify_message": EMPTY_ITEMS_NOTIFY_MESSAGE,
        "alarm_mode": "Reusable items or non-whitelisted items trigger GPO1",
    }
    if include_password:
        settings["reader_password"] = READER_PASSWORD
    return settings


def save_application_settings(settings):
    """Validate, apply, and persist the UI's reader/network configuration."""

    global READER_IP, READER_USERNAME, READER_PASSWORD
    global READER_PORT, READER_BASE_URL
    global TAG_TIMEOUT, IDENTIFICATION_REARM_TIMEOUT, RELAY_ON_DURATION

    reader_ip = str(settings.get("reader_ip", READER_IP)).strip()
    if not reader_ip:
        raise ValueError(MISSING_READER_CREDENTIALS)
    ipaddress.ip_address(reader_ip)

    reader_port = int(settings.get("reader_port", READER_PORT))
    timeout = float(settings.get("tag_timeout", TAG_TIMEOUT))
    relay_duration = float(settings.get("relay_on_duration", RELAY_ON_DURATION))
    if not 1 <= reader_port <= 65535:
        raise ValueError("Reader port must be between 1 and 65535.")
    if not 0.5 <= timeout <= 60:
        raise ValueError("Tag timeout must be between 0.5 and 60 seconds.")
    if not 0.1 <= relay_duration <= 60:
        raise ValueError("GPO1 ON duration must be between 0.1 and 60 seconds.")

    reader_username = str(settings.get("reader_username", READER_USERNAME)).strip()
    reader_password = str(settings.get("reader_password") or READER_PASSWORD)
    if not reader_username or not reader_password.strip():
        raise ValueError(MISSING_READER_CREDENTIALS)

    persisted = {
        "reader_ip": reader_ip,
        "reader_username": reader_username,
        "reader_password": reader_password,
        "reader_port": reader_port,
        "tag_timeout": timeout,
        "relay_on_duration": relay_duration,
        "empty_items_notify_interval": EMPTY_ITEMS_NOTIFY_INTERVAL,
        "empty_items_notify_message": EMPTY_ITEMS_NOTIFY_MESSAGE,
    }
    temporary_path = SETTINGS_FILE.with_suffix(".tmp")
    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(persisted, file, indent=2)
    temporary_path.replace(SETTINGS_FILE)

    READER_IP = reader_ip
    READER_USERNAME = reader_username
    READER_PASSWORD = reader_password
    READER_PORT = reader_port
    READER_BASE_URL = f"https://{READER_IP}:{READER_PORT}"
    TAG_TIMEOUT = timeout
    IDENTIFICATION_REARM_TIMEOUT = timeout
    RELAY_ON_DURATION = relay_duration


def save_empty_items_notification_settings(settings):
    """Validate and persist the empty-item notification interval and message."""

    global EMPTY_ITEMS_NOTIFY_INTERVAL, EMPTY_ITEMS_NOTIFY_MESSAGE
    try:
        interval = int(settings.get("interval"))
    except (TypeError, ValueError) as error:
        raise ValueError("Notification interval must be a whole number of seconds.") from error
    message = str(settings.get("message", "")).strip()
    if not 1 <= interval <= 86400:
        raise ValueError("Notification interval must be between 1 and 86400 seconds.")
    if not message:
        raise ValueError("Notification message cannot be empty.")
    if len(message) > 1000:
        raise ValueError("Notification message must be 1000 characters or fewer.")

    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as file:
            persisted = json.load(file)
    except (OSError, json.JSONDecodeError):
        persisted = {}
    if not isinstance(persisted, dict):
        persisted = {}
    persisted["empty_items_notify_interval"] = interval
    persisted["empty_items_notify_message"] = message
    temporary_path = SETTINGS_FILE.with_suffix(".tmp")
    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(persisted, file, indent=2)
    temporary_path.replace(SETTINGS_FILE)

    EMPTY_ITEMS_NOTIFY_INTERVAL = interval
    EMPTY_ITEMS_NOTIFY_MESSAGE = message


def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def record_rfid_event(epc, item, alarm, mode):
    event = {
        "time": datetime.now().astimezone().strftime("%H:%M:%S"),
        "timestamp": time.time(),
        "epc": epc,
        "item_name": item.get("item_name", "Unknown") if item else "Unknown EPC",
        "found": item is not None,
        "alarm": bool(alarm),
        "decision": "UNKNOWN" if item is None else ("ALARM" if alarm else "ALLOWED"),
        "reusable": bool(item.get("reusable", False)) if item else False,
        "whitelisted": bool(item.get("whitelisted", False)) if item else False,
        "tag_status": item.get("tag_status", "") if item else "",
        "reason": (
            "Unknown EPC" if item is None
            else "Configured alarm condition matched" if alarm
            else "No selected alarm condition matched"
        ),
        "mode": mode,
    }

    try:
        with history_lock:
            with rfid_events_lock:
                rfid_events.appendleft(event)
            history = load_history()
            history.insert(0, event)
            temporary_path = HISTORY_FILE.with_suffix(".tmp")
            with open(temporary_path, "w", encoding="utf-8") as file:
                json.dump(history[:5000], file, indent=2)
            temporary_path.replace(HISTORY_FILE)
    except OSError as error:
        print(f"[HISTORY] Could not save RFID event: {error}")


# ============================================================
# RFID ALARM LOGIC
# ============================================================

def should_trigger_alarm(item):
    """
    Apply the enabled alarm rules using OR logic.
    """

    if item is None:
        return False

    whitelisted = item.get("whitelisted", False)

    # This rule is fixed in code rather than configurable in the UI.
    # Reusable items trigger regardless of whitelist status.
    return item.get("reusable") is True or whitelisted is False

# ============================================================
# GPO CONTROL
# ============================================================

def get_reader_headers(token):
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }


def set_gpo(port, state):
    """Set an FX9600 GPO, re-authenticating once if its JWT expired."""
    token = get_valid_token()
    if not token:
        print(f"[GPO] Cannot control GPO {port}: no reader token.")
        return False

    url = f"{READER_BASE_URL}/cloud/gpo"
    payload = {"port": port, "state": state}

    try:
        response = authenticated_reader_request(
            "PUT", url, token=token, json=payload,
            verify=VERIFY_SSL, timeout=10,
        )
        if response.ok:
            return True

        print(f"[GPO] Failed to set GPO {port}.")
        print(f"[GPO] HTTP Status: {response.status_code}")
        print(f"[GPO] Response: {response.text}")
        return False
    except requests.exceptions.RequestException as error:
        print(f"[GPO] Error controlling GPO {port}: {error}")
        return False


def relay_on():
    """
    Turn GPO1 ON for the configured duration, at most once per tag-presence cycle.
    """

    global relay_state
    global no_tag_state
    global relay_trigger_deadline

    with relay_lock:

        if relay_suppressed_until_clear or relay_state is True:
            return

        # Interlock: GPO4 must be confirmed OFF before GPO1 can turn ON.
        if no_tag_state is not False:
            if not set_gpo(NO_TAG_GPO, False):
                no_tag_state = None
                print("[GPO] Alarm blocked: could not turn GPO4 OFF.")
                return

            no_tag_state = False

        if set_gpo(RELAY_GPO, True):

            relay_state = True
            relay_trigger_deadline = time.monotonic() + RELAY_ON_DURATION
            print(f"[RELAY] ON for {RELAY_ON_DURATION:g} second(s)")
        else:
            # GPO1 failed to turn on, so restore the idle indicator.
            if set_gpo(NO_TAG_GPO, True):
                no_tag_state = True
            else:
                no_tag_state = None


def relay_off():
    """
    Turn alarm relay OFF.

    Avoid sending duplicate OFF commands.
    """

    global relay_state
    global no_tag_state

    with relay_lock:

        alarm_off = True

        if relay_state is not False:
            alarm_off = set_gpo(RELAY_GPO, False)

            if alarm_off:
                relay_state = False
                print("[RELAY] OFF")

        if alarm_off and relay_state is False and no_tag_state is not True:
            if set_gpo(NO_TAG_GPO, True):
                no_tag_state = True
                print("[GPO] Idle indicator ON")
            else:
                no_tag_state = None


def initialize_gpos():
    """Set a known safe output state before starting RFID inventory."""

    global relay_state
    global no_tag_state
    global relay_trigger_deadline
    global relay_suppressed_until_clear

    with relay_lock:
        relay_trigger_deadline = None
        relay_suppressed_until_clear = False
        relay_off_succeeded = set_gpo(RELAY_GPO, False)
        relay_state = False if relay_off_succeeded else None

        if relay_off_succeeded:
            gpo4_on_succeeded = set_gpo(NO_TAG_GPO, True)
            no_tag_state = True if gpo4_on_succeeded else None
        else:
            no_tag_state = None

    if relay_state is not False or not no_tag_state:
        print("[GPO] Could not initialize both outputs.")
        return False

    print("[GPO] Ready: GPO1 OFF, GPO4 ON")
    return True


# ============================================================
# READER LOGIN
# ============================================================

def reader_credentials_available():
    return all(value.strip() for value in (READER_IP, READER_USERNAME, READER_PASSWORD))


def login_to_reader():
    """
    Login to FX9600 Local REST API.

    Zebra returns bearer token in the 'message' field.
    """

    if not reader_credentials_available():
        return None

    url = (
        f"{READER_BASE_URL}/cloud/localRestLogin"
    )

    try:

        response = requests.get(
            url,
            auth=(
                READER_USERNAME,
                READER_PASSWORD
            ),
            verify=VERIFY_SSL,
            timeout=10
        )

        response.raise_for_status()

        data = response.json()

        token = data.get("message") if isinstance(data, dict) else None
        return token if isinstance(token, str) and token.strip() else None

    except requests.exceptions.RequestException:
        return None


# ============================================================
# TOKEN MANAGEMENT
# ============================================================

def get_valid_token():
    """
    Return current JWT token.

    If no token exists, login.
    """

    global reader_token

    with token_lock:

        if reader_token:
            return reader_token

        reader_token = login_to_reader()

        return reader_token


def refresh_reader_token():
    """
    Login again and replace expired token.
    """

    global reader_token

    with token_lock:

        new_token = login_to_reader()

        if new_token:

            reader_token = new_token

            return True

        print(
            "ERROR: Could not refresh JWT token."
        )

        return False


def response_has_expired_token(response):
    """Recognize JWT expiry reported as HTTP 401 or Zebra HTTP 500 JSON."""
    if response.status_code == 401:
        return True

    try:
        body = response.json()
    except (ValueError, requests.exceptions.JSONDecodeError):
        return False

    message = str(body.get("message", "")).lower() if isinstance(body, dict) else ""
    return "token expired" in message or "jwt expired" in message


def authenticated_reader_request(method, url, token=None, **kwargs):
    """Send one reader request; on expired JWT, log in and retry exactly once."""
    token = token or get_valid_token()
    if not token:
        raise requests.exceptions.RequestException("No reader token available")

    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Authorization"] = f"Bearer {token}"
    response = requests.request(method, url, headers=headers, **kwargs)

    if response_has_expired_token(response):
        print("[READER] JWT expired; logging in again and retrying request.")
        if not refresh_reader_token():
            return response
        headers["Authorization"] = f"Bearer {reader_token}"
        response = requests.request(method, url, headers=headers, **kwargs)

    return response


# ============================================================
# START RFID INVENTORY
# ============================================================

def start_reader(token=None):
    """
    Start RFID inventory on FX9600.
    """

    global reader_token
    global reader_inventory_running

    url = f"{READER_BASE_URL}/cloud/start"

    if token is None:
        token = get_valid_token()

    if not token:

        print(
            "ERROR: No valid reader token available."
        )

        return False

    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}"
    }

    try:

        response = authenticated_reader_request(
            "PUT", url, token=token, headers=headers,
            verify=VERIFY_SSL, timeout=10,
        )

        if response.status_code == 422:

            try:

                error_data = response.json()

                message = error_data.get(
                    "message",
                    ""
                )

                if (
                    "Start currently ongoing"
                    in message
                ):
                    reader_inventory_running = True
                    return True

            except Exception:
                pass

        response.raise_for_status()

        print("[READER] Inventory started.")
        reader_inventory_running = True

        return True

    except requests.exceptions.RequestException as e:

        print(
            "\nERROR: Could not start "
            "RFID inventory."
        )

        print(e)

        return False


# ============================================================
# STOP RFID INVENTORY
# ============================================================

def stop_reader(token=None):
    """
    Stop RFID inventory on FX9600.
    """

    global reader_token
    global reader_inventory_running

    url = f"{READER_BASE_URL}/cloud/stop"

    if token is None:
        token = get_valid_token()

    if not token:

        print(
            "ERROR: No valid reader token available."
        )

        return False

    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}"
    }

    try:

        response = authenticated_reader_request(
            "PUT", url, token=token, headers=headers,
            verify=VERIFY_SSL, timeout=10,
        )

        if response.ok:
            reader_inventory_running = False
            return True

        print(
            "Warning: Reader did not return "
            "a successful stop response."
        )

        return False

    except requests.exceptions.RequestException as e:

        print(
            "ERROR while stopping RFID reader:"
        )

        print(e)

        return False


# ============================================================
# EXTRACT EPCs
# ============================================================

def extract_epcs(payload):
    """
    Extract all EPCs from FX9600 payload.

    Expected payload:

    [
        {
            "data": {
                "eventNum": 3,
                "format": "epc",
                "idHex": "e28011704000021c5bedd573"
            },
            "timestamp": "...",
            "type": "SIMPLE"
        }
    ]
    """

    epcs = []

    if not isinstance(payload, list):

        print(
            "[RFID] Unexpected payload format."
        )

        return epcs

    for event in payload:

        if not isinstance(event, dict):
            continue

        data = event.get("data", {})

        if not isinstance(data, dict):
            continue

        epc = data.get("idHex")

        if epc:

            epc = normalize_epc(epc)

            epcs.append(epc)

    return epcs


# ============================================================
# IDENTIFICATION MODE
# ============================================================

def clear_tag_presence():

    with tag_lock:

        last_seen.clear()
        tag_active.clear()
        alarm_seen_tags.clear()


def start_identification_mode():
    """
    Start one-by-one item identification mode.

    Workflow:
        1. No item is currently selected.
        2. First EPC received is processed.
        3. Repeated reports of that EPC are ignored.
        4. The EPC must disappear for IDENTIFICATION_REARM_TIMEOUT.
        5. Once it disappears, the next EPC is accepted.

    This prevents one tag from being processed repeatedly while it is
    continuously reported by the reader, while still allowing the same
    physical tag to be scanned again after it has actually left and
    re-entered the read zone.
    """

    global identification_mode
    global identification_epc
    global identification_alarm
    global identification_waiting_for_removal

    with identification_lock:

        identification_mode = True
        identification_epc = None
        identification_alarm = False
        identification_waiting_for_removal = False

    # Clear tags detected during the gate phase.
    # Staff will now scan one item at a time.
    clear_tag_presence()

    relay_off()

    print("[MODE] Identification mode started.")


def stop_identification_mode():
    """
    Stop identification mode and clear its state.
    """

    global identification_mode
    global identification_epc
    global identification_alarm
    global identification_waiting_for_removal

    with identification_lock:

        identification_mode = False
        identification_epc = None
        identification_alarm = False
        identification_waiting_for_removal = False

    clear_tag_presence()

    relay_off()

    print("[MODE] Normal mode restored.")


def identification_status():
    """
    Return current identification state.
    """

    with identification_lock:

        return {
            "mode": (
                "identification"
                if identification_mode
                else "normal"
            ),
            "current_epc": identification_epc,
            "alarm": identification_alarm,
            "waiting_for_removal": identification_waiting_for_removal
        }


# ============================================================
# RFID TAG PROCESSING - IDENTIFICATION MODE
# ============================================================

def process_identification_epc(epc):
    """
    Process one EPC in identification mode.

    IMPORTANT:
    The reader may report the same EPC many times while the tag is
    physically still in the read zone. We therefore do NOT treat every
    report as a new scan.

    A new scan is accepted only after the currently selected EPC has not
    been reported for IDENTIFICATION_REARM_TIMEOUT seconds.
    """

    global identification_epc
    global identification_alarm
    global identification_waiting_for_removal

    epc = normalize_epc(epc)

    if not epc:
        return

    current_time = time.time()

    # --------------------------------------------------------
    # Check current identification state BEFORE changing the
    # presence state. This is important for repeated scans.
    # --------------------------------------------------------

    with identification_lock:
        current_epc = identification_epc
        waiting_for_removal = identification_waiting_for_removal

    # --------------------------------------------------------
    # No item currently selected -> accept this EPC.
    # --------------------------------------------------------

    if current_epc is None:

        with tag_lock:
            last_seen[epc] = current_time
            tag_active[epc] = True

        item = get_item_by_epc(epc)

        with identification_lock:
            identification_epc = epc
            identification_waiting_for_removal = True

        if item is None:

            with identification_lock:
                identification_alarm = False

            print(f"[RFID] {epc} | unknown | alarm OFF")

            # Even for an unknown EPC, keep waiting for it to leave.
            # This prevents the same unknown tag from being processed
            # repeatedly while it remains in the read zone.
            return

        item_name = item.get("item_name", "Unknown")

        trigger_alarm = should_trigger_alarm(item)

        with identification_lock:
            identification_alarm = trigger_alarm

        if trigger_alarm:
            print(f"[RFID] {epc} | {item_name} | alarm ON")
            relay_on()

        else:
            print(f"[RFID] {epc} | {item_name} | alarm OFF")
            relay_off()

        return

    # --------------------------------------------------------
    # An item is already selected.
    # --------------------------------------------------------

    if epc == current_epc:

        # Same EPC is being reported again. This means the reader still
        # sees the same item. Refresh its presence timestamp but do NOT
        # run the item decision again.
        with tag_lock:
            last_seen[epc] = current_time
            tag_active[epc] = True

        return

    # --------------------------------------------------------
    # A different EPC arrived while the current item is still
    # selected. Do not process it yet. This is intentional because
    # staff should pass one item at a time.
    # --------------------------------------------------------

    with tag_lock:
        last_seen[epc] = current_time
        tag_active[epc] = True

    # Ignore additional EPCs until the current item leaves, without
    # logging every repeated report from the reader.


def process_normal_epc(epc):
    """Process an EPC while operating in normal gate mode."""

    epc = normalize_epc(epc)

    if not epc:
        return

    current_time = time.time()

    with tag_lock:
        previously_active = tag_active.get(epc, False)
        last_seen[epc] = current_time
        tag_active[epc] = True

    item = get_item_by_epc(epc)

    if item is None:
        if not previously_active:
            print(f"[RFID] {epc} | unknown | alarm OFF")
        return

    if should_trigger_alarm(item):
        with tag_lock:
            is_new_alarm_tag = epc not in alarm_seen_tags
            alarm_seen_tags.add(epc)

        if is_new_alarm_tag:
            print(
                f"[RFID] {epc} | "
                f"{item.get('item_name', 'Unknown')} | alarm ON"
            )
        relay_on()
    else:
        if not previously_active:
            print(
                f"[RFID] {epc} | "
                f"{item.get('item_name', 'Unknown')} | alarm OFF"
            )


def process_epc(epc):

    with identification_lock:
        current_mode = identification_mode

    if current_mode:
        process_identification_epc(epc)
    else:
        process_normal_epc(epc)


# ============================================================
# TAG PRESENCE MONITOR
# ============================================================

def get_current_triggering_tags():
    """
    Return EPCs that are:

    1. Currently active
    2. Present within TAG_TIMEOUT
    3. Belong to an item that requires alarm
    """

    current_time = time.time()

    triggering_tags = []

    with tag_lock:

        active_epcs = list(
            tag_active.keys()
        )

        for epc in active_epcs:

            last_time = last_seen.get(
                epc,
                0
            )

            elapsed = (
                current_time - last_time
            )

            if elapsed > TAG_TIMEOUT:

                tag_active[epc] = False
                alarm_seen_tags.discard(epc)

                continue

            item = get_item_by_epc(epc)

            if item is None:
                continue

            if should_trigger_alarm(item):

                triggering_tags.append(epc)

    return triggering_tags


def identification_presence_monitor():
    """
    Identification-mode presence monitor.

    Pulse GPO1 for its configured duration. A new pulse is allowed only
    after the current EPC has been absent for the rearm timeout.
    """

    global identification_epc
    global identification_alarm
    global identification_waiting_for_removal
    global relay_trigger_deadline
    global relay_suppressed_until_clear

    with identification_lock:
        current_epc = identification_epc
        current_alarm = identification_alarm

    if current_epc is None:
        return

    # Re-evaluate the current item so edits to reusable/whitelisted apply
    # immediately, even while this EPC remains in the read zone.
    current_item = get_item_by_epc(current_epc)
    current_alarm = should_trigger_alarm(current_item)
    with identification_lock:
        if identification_epc == current_epc:
            identification_alarm = current_alarm

    current_time = time.time()

    with tag_lock:
        last_time = last_seen.get(current_epc, 0)
        elapsed = current_time - last_time

        if elapsed <= IDENTIFICATION_REARM_TIMEOUT:
            if current_alarm:
                relay_on()
            else:
                relay_off()
            return

        # Current item has not been reported for long enough.
        tag_active[current_epc] = False

    # The tag has left the read zone; allow the next tag to trigger.
    with relay_lock:
        relay_trigger_deadline = None
        relay_suppressed_until_clear = False

    with identification_lock:
        if identification_epc == current_epc:
            identification_epc = None
            identification_alarm = False
            identification_waiting_for_removal = False

    # Alarm is allowed to turn OFF only after the tag has left.
    relay_off()

    print("[IDENTIFICATION] Item removed; ready for next scan.")

def presence_monitor():
    """
    Background thread.

    Normal mode:
        Pulses GPO1 for the configured duration per tag-presence cycle.

    Identification mode:
        Handles one item at a time with the same relay pulse duration.
    """

    global relay_trigger_deadline
    global relay_suppressed_until_clear

    print(
        "[MONITOR] Tag presence monitor started."
    )

    while not monitor_stop_event.is_set():

        try:

            with identification_lock:

                current_mode = identification_mode

            if current_mode:

                identification_presence_monitor()

            else:

                triggering_tags = (
                    get_current_triggering_tags()
                )

                if triggering_tags:
                    relay_on()

                else:
                    with relay_lock:
                        relay_trigger_deadline = None
                        relay_suppressed_until_clear = False
                    relay_off()

            with relay_lock:
                relay_expired = (
                    relay_state is True
                    and relay_trigger_deadline is not None
                    and time.monotonic() >= relay_trigger_deadline
                )
                if relay_expired:
                    relay_trigger_deadline = None
                    relay_suppressed_until_clear = True

            if relay_expired:
                relay_off()

            time.sleep(
                PRESENCE_CHECK_INTERVAL
            )

        except Exception as e:

            print(
                "[MONITOR] Error:"
            )

            print(e)

            time.sleep(1)


def start_presence_monitor():
    """Start the relay presence monitor once the reader session is ready."""

    global monitor_thread
    if monitor_thread and monitor_thread.is_alive():
        return
    monitor_stop_event.clear()
    monitor_thread = threading.Thread(target=presence_monitor, daemon=True)
    monitor_thread.start()


def stop_presence_monitor():
    """Stop and join the monitor before changing the final GPO state."""

    monitor_stop_event.set()
    if (
        monitor_thread
        and monitor_thread.is_alive()
        and threading.current_thread() is not monitor_thread
    ):
        monitor_thread.join()


# ============================================================
# RFID API
# ============================================================

@app.route(
    "/api/rfid",
    methods=["POST"]
)
def receive_rfid():

    try:

        payload = request.get_json()

        epcs = extract_epcs(payload)

        if not epcs:

            print("[RFID] Event received without an EPC.")

            return jsonify({
                "status": "success",
                "message": "No EPC found"
            }), 200

        for epc in epcs:

            with tag_lock:
                last_time = last_seen.get(epc, 0)
                is_new_detection = (
                    not tag_active.get(epc, False)
                    or time.time() - last_time > TAG_TIMEOUT
                )

            process_epc(epc)

            if is_new_detection:
                item = get_item_by_epc(epc)
                alarm = should_trigger_alarm(item)
                with identification_lock:
                    mode = "identification" if identification_mode else "normal"
                record_rfid_event(epc, item, alarm, mode)

        return jsonify({
            "status": "success",
            "epcs": epcs
        }), 200

    except Exception as e:

        print(
            "Error processing RFID data:"
        )

        print(e)

        return jsonify({
            "status": "error",
            "message": str(e)
        }), 400


@app.route("/api/rfid/events", methods=["GET"])
def get_rfid_events():
    try:
        limit = max(1, min(int(request.args.get("limit", 100)), 300))
    except ValueError:
        limit = 100

    with rfid_events_lock:
        events = list(rfid_events)[:limit]

    return jsonify({"status": "success", "events": events}), 200


# ============================================================
# HEALTH API
# ============================================================

@app.route(
    "/api/health",
    methods=["GET"]
)
def health():

    return jsonify({
        "status": "ok",
        "reader_ip": READER_IP,
        **middleware_addresses(),
        "relay_gpo": RELAY_GPO,
        "relay_state": relay_state,
        "no_tag_gpo": NO_TAG_GPO,
        "no_tag_state": no_tag_state,
        "identification": identification_status()
    }), 200


@app.route("/api/internet/status", methods=["GET"])
def internet_status_api():
    """Check whether the middleware can reach the configured ERP host."""
    host = urlparse(NO_ITEMS_NOTIFY_URL).hostname
    reachable = False
    if host:
        try:
            with socket.create_connection((host, 443), timeout=2):
                reachable = True
        except OSError:
            pass
    return jsonify({"status": "success", "internet_available": reachable, "check_host": host}), 200


# ============================================================
# FLASK WEB UI PAGES
# ============================================================

@app.route("/")
def home_page():
    return redirect("/rfid")


@app.route("/reader")
def reader_page():
    return render_template("reader.html", active_page="reader", settings=current_settings())


@app.route("/items")
def items_page():
    return render_template("items.html", active_page="items")


@app.route("/rfid")
def rfid_page():
    return render_template("rfid.html", active_page="rfid")


@app.route("/history")
def history_page():
    return render_template("history.html", active_page="history")



# ============================================================
# UI SUPPORT APIs
# ============================================================

@app.route("/api/reader/status", methods=["GET"])
def reader_status_api():
    return jsonify({
        "status": "success",
        "connected": bool(reader_token) and reader_connection_reachable is not False,
        "connection_lost": reader_connection_lost,
        "connect_error": reader_connect_error,
        "empty_items_notice": empty_items_notice,
        "start_error": reader_start_error,
        "reading": reader_inventory_running,
        "reader_ip": READER_IP,
        **middleware_addresses(),
    }), 200


@app.route("/api/reader/ping", methods=["POST"])
def reader_ping_api():
    data = request.get_json(silent=True) or {}
    host = str(data.get("reader_ip") or READER_IP).strip()
    try:
        ipaddress.ip_address(host)
        port = int(data.get("reader_port", READER_PORT))
        with socket.create_connection((host, port), timeout=3):
            pass
        return jsonify({"status": "success", "reachable": True, "message": f"Reader reachable at {host}:{port}."}), 200
    except (ValueError, OSError) as error:
        return jsonify({"status": "error", "reachable": False, "message": f"Unable to reach reader at {host}: {error}"}), 400


def connect_reader():
    global reader_token, reader_start_error, reader_inventory_running
    global reader_connection_reachable, reader_connection_lost, reader_connect_error
    token = login_to_reader()
    if not token:
        reader_connect_error = READER_CONNECT_ERROR if reader_credentials_available() else MISSING_READER_CREDENTIALS
        return False
    reader_connect_error = None
    reader_token = token
    reader_connection_reachable = True
    reader_connection_lost = False
    reader_start_error = None
    if initialize_gpos():
        start_presence_monitor()
        if not start_reader(reader_token):
            reader_inventory_running = False
            reader_start_error = "Reader connected, but scanning could not start. Click Start reading to retry."
    else:
        reader_start_error = "Reader connected, but the relay outputs could not be initialized. Retry Connect."
    return True


@app.route("/api/reader/connect", methods=["POST"])
def reader_connect_api():
    if not connect_reader():
        return jsonify({"status": "error", "message": reader_connect_error}), 502
    return jsonify({"status": "success", "connected": True, "reading": reader_inventory_running,
                    "reader_ip": READER_IP, "message": reader_start_error or "Reader connected and scanning."}), 200


@app.route("/api/reader/disconnect", methods=["POST"])
def reader_disconnect_api():
    global reader_token
    global reader_connect_error, reader_start_error
    global reader_connection_reachable, reader_connection_lost
    global relay_state
    global no_tag_state

    if reader_token and reader_inventory_running and not stop_reader(reader_token):
        return jsonify({"status": "error", "message": "Could not stop inventory on the reader."}), 502

    stop_presence_monitor()
    clear_tag_presence()

    gpo1_off = True
    gpo4_off = True
    if reader_token:
        with relay_lock:
            gpo1_off = set_gpo(RELAY_GPO, False)
            gpo4_off = set_gpo(NO_TAG_GPO, False)
            relay_state = False if gpo1_off else None
            no_tag_state = False if gpo4_off else None

    reader_token = None
    reader_connect_error = None
    reader_start_error = None
    reader_connection_reachable = False
    reader_connection_lost = False
    if gpo4_off:
        print("[GPO] GPO4 OFF")
    if not gpo1_off or not gpo4_off:
        return jsonify({
            "status": "error",
            "connected": False,
            "message": "Reader disconnected, but could not turn off both relay outputs.",
        }), 502

    return jsonify({
        "status": "success",
        "connected": False,
        "message": "Reader disconnected; GPO1 and GPO4 are OFF.",
    }), 200

def request_reader_mode(method, token, mode=None):
    """Read or update the FX9600 operating mode through its Local REST API."""
    url = f"{READER_BASE_URL}/cloud/mode"
    return authenticated_reader_request(
        method,
        url,
        token=token,
        headers=get_reader_headers(token),
        json=mode if method == "PUT" else {"verbose": False},
        verify=VERIFY_SSL,
        timeout=10,
    )


@app.route("/api/reader/report-filter", methods=["GET"])
def get_reader_report_filter_api():
    token = get_valid_token()
    if not token:
        return jsonify({"status": "error", "message": "Could not log in to the FX9600."}), 502
    try:
        response = request_reader_mode("GET", token)
        response.raise_for_status()
        mode = response.json()
        if isinstance(mode.get("operatingMode"), dict):
            mode = mode["operatingMode"]
        report_filter = mode.get("reportFilter") or {}
        return jsonify({
            "status": "success",
            "mode": mode.get("type", "UNKNOWN"),
            "duration": report_filter.get("duration"),
            "filter_type": report_filter.get("type", "RADIO_WIDE"),
        }), 200
    except (requests.exceptions.RequestException, ValueError, AttributeError) as error:
        detail = getattr(getattr(error, "response", None), "text", "")
        return jsonify({
            "status": "error",
            "message": f"Could not read the reader report filter. {detail[:250]}".strip(),
        }), 502


@app.route("/api/reader/report-filter", methods=["POST"])
def update_reader_report_filter_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or isinstance(data.get("duration"), bool):
        return jsonify({"status": "error", "message": "Provide duration as a whole number of seconds."}), 400
    try:
        duration = float(data.get("duration"))
        if not duration.is_integer() or not 0 <= duration <= 86400:
            raise ValueError
        duration = int(duration)
    except (TypeError, ValueError, OverflowError):
        return jsonify({"status": "error", "message": "Duration must be a whole number from 0 to 86400 seconds."}), 400

    return update_reader_mode_settings(duration=duration)


def read_reader_mode(token):
    response = request_reader_mode("GET", token)
    response.raise_for_status()
    mode = response.json()
    if isinstance(mode, dict):
        mode = mode.get("operatingMode", mode)
    if not isinstance(mode, dict) or not mode.get("type"):
        raise ValueError("Invalid operating mode returned by reader.")
    return mode


@app.route("/api/reader/antennas", methods=["GET", "POST"])
def reader_antennas_api():
    if not reader_token:
        return jsonify(status="error", message="Connect the reader first."), 409
    if request.method == "GET":
        try:
            mode = read_reader_mode(reader_token)
            return jsonify(antennas=mode.get("antennas", []), transmitPower=mode.get("transmitPower", []))
        except (requests.RequestException, ValueError) as error:
            return jsonify(status="error", message=f"Could not read antenna settings: {error}"), 502

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status="error", message="Antenna settings are required."), 400
    ports = data.get("antennas")
    powers = data.get("transmitPower")
    if (not isinstance(ports, list) or not ports
            or any(type(port) is not int or not 1 <= port <= 4 for port in ports)
            or len(set(ports)) != len(ports)):
        return jsonify(status="error", message="Select distinct antenna ports from 1 to 4."), 400
    if (not isinstance(powers, list) or len(powers) != len(ports)
            or any(type(power) not in (int, float) or not 0 <= power <= 33 for power in powers)):
        return jsonify(status="error", message="Enter one power from 0 to 33 dBm per port."), 400
    return update_reader_mode_settings(antennas=ports, powers=powers)


def update_reader_mode_settings(duration=None, antennas=None, powers=None):
    with reader_mode_lock:
        token = get_valid_token() if duration is not None else reader_token
        if not token:
            return jsonify(status="error", message="Could not log in to the FX9600."), 502
        try:
            mode = read_reader_mode(token)
            if duration is not None:
                if str(mode["type"]).upper() == "INVENTORY":
                    return jsonify(status="error", message="The reader is in INVENTORY mode, which uses Reporting Interval instead of Report Filter Duration."), 409
                report_filter = mode.get("reportFilter") or {}
                report_filter.setdefault("type", "RADIO_WIDE")
                report_filter["duration"] = duration
                mode["reportFilter"] = report_filter
                result = dict(duration=duration, message=f"Reader report filter set to {duration} second(s).")
            else:
                mode.update(antennas=antennas, transmitPower=powers)
                result = dict(antennas=antennas, transmitPower=powers, message="Antenna settings applied.")
            was_running = reader_inventory_running
            if was_running and not stop_reader(token):
                return jsonify(status="error", message="Could not pause inventory to apply settings."), 502
            try:
                response = request_reader_mode("PUT", token, mode)
                response.raise_for_status()
            finally:
                resumed = not was_running or start_reader(reader_token or token)
            if not resumed:
                return jsonify(status="error", message="Settings applied. Start inventory again from the UI."), 502
            return jsonify(status="success", **result)
        except (requests.RequestException, ValueError, AttributeError) as error:
            response = getattr(error, "response", None)
            detail = response.text[:250] if response is not None else str(error)
            return jsonify(status="error", message=f"Could not apply reader settings: {detail}"), 502


@app.route("/api/rfid/start", methods=["POST"])
def rfid_start_api():
    global reader_start_error
    if not reader_token:
        if not reader_credentials_available():
            return jsonify(status="error", message=MISSING_READER_CREDENTIALS), 409
        return jsonify({"status": "error", "message": "Connect to the reader first."}), 409
    if not start_reader(reader_token):
        return jsonify({"status": "error", "message": "Could not start RFID inventory."}), 502
    reader_start_error = None
    return jsonify({"status": "success", "reading": True, "message": "RFID reading started."}), 200


@app.route("/api/rfid/stop", methods=["POST"])
def rfid_stop_api():
    if not reader_token:
        return jsonify({"status": "error", "message": "Reader is not connected."}), 409
    if not stop_reader(reader_token):
        return jsonify({"status": "error", "message": "Could not stop RFID inventory."}), 502
    return jsonify({"status": "success", "reading": False, "message": "RFID reading stopped."}), 200

@app.route("/api/settings", methods=["GET"])
def get_settings_api():
    return jsonify({"status": "success", "settings": current_settings()}), 200


@app.route("/api/settings", methods=["POST"])
def update_settings_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Settings JSON is required."}), 400
    if reader_token:
        return jsonify({"status": "error", "message": "Disconnect from the reader before changing connection settings."}), 409
    try:
        save_application_settings(data)
    except (OSError, TypeError, ValueError) as error:
        return jsonify({"status": "error", "message": str(error)}), 400
    connected = connect_reader()
    return jsonify({
        "status": "success", "settings": current_settings(), "connected": connected,
        "message": (reader_start_error or "Settings saved. Reader connected and scanning.") if connected else reader_connect_error,
    }), 200


@app.route("/api/settings/empty-items-notification", methods=["POST"])
def update_empty_items_notification_settings_api():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Notification settings JSON is required."}), 400
    try:
        save_empty_items_notification_settings(data)
    except (OSError, TypeError, ValueError) as error:
        return jsonify({"status": "error", "message": str(error)}), 400
    return jsonify({
        "status": "success",
        "interval": EMPTY_ITEMS_NOTIFY_INTERVAL,
        "notification_message": EMPTY_ITEMS_NOTIFY_MESSAGE,
        "message": "Empty-item notification settings saved.",
    }), 200


@app.route("/api/dashboard/summary", methods=["GET"])
def dashboard_summary_api():
    items = load_items()
    history = load_history()
    recent_events = history[:10]
    return jsonify({
        "status": "success",
        "reader_connected": bool(reader_token),
        "reading": reader_inventory_running,
        "active_items": len(items),
        "tags_detected": len(history),
        "allowed": sum(1 for event in history if event.get("decision") == "ALLOWED"),
        "alarms": sum(1 for event in history if event.get("decision") == "ALARM"),
        "unknown": sum(1 for event in history if event.get("decision") == "UNKNOWN"),
        "recent_events": recent_events,
    }), 200


@app.route("/api/history", methods=["GET"])
def get_history_api():
    try:
        limit = max(1, min(int(request.args.get("limit", 500)), 5000))
    except ValueError:
        limit = 500
    return jsonify({"status": "success", "events": load_history()[:limit]}), 200


@app.route("/api/history", methods=["DELETE"])
def clear_history_api():
    """Clear saved history and the in-memory RFID event buffer."""

    try:
        with history_lock:
            temporary_path = HISTORY_FILE.with_suffix(".tmp")
            with open(temporary_path, "w", encoding="utf-8") as file:
                json.dump([], file, indent=2)
            temporary_path.replace(HISTORY_FILE)
            with rfid_events_lock:
                rfid_events.clear()
    except OSError as error:
        return jsonify({"status": "error", "message": f"Could not clear event history: {error}"}), 500

    return jsonify({"status": "success", "message": "Event console and saved history cleared."}), 200


@app.route("/api/history/export", methods=["GET"])
def export_history_api():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["timestamp", "epc", "item_name", "reusable", "whitelisted", "decision", "reason", "mode"])
    for event in load_history():
        writer.writerow([
            event.get("timestamp", ""), event.get("epc", ""), event.get("item_name", ""),
            event.get("reusable", False), event.get("whitelisted", False),
            event.get("decision", ""), event.get("reason", ""), event.get("mode", ""),
        ])
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=rfid-history.csv"},
    )


# ============================================================
# IDENTIFICATION MODE APIs
# ============================================================

@app.route(
    "/api/identification/start",
    methods=["POST"]
)
def identification_start():

    start_identification_mode()

    return jsonify({
        "status": "success",
        "mode": "identification",
        "message": (
            "Identification mode started. "
            "Pass one item at a time."
        )
    }), 200


@app.route(
    "/api/identification/stop",
    methods=["POST"]
)
def identification_stop():

    stop_identification_mode()

    return jsonify({
        "status": "success",
        "mode": "normal"
    }), 200


@app.route(
    "/api/identification/status",
    methods=["GET"]
)
def identification_status_api():

    return jsonify({
        "status": "success",
        **identification_status()
    }), 200


# ============================================================
# MASTER ITEM APIs
# ============================================================

@app.route(
    "/api/master/items",
    methods=["GET"]
)
def get_items():

    items = load_items()

    return jsonify({
        "status": "success",
        "count": len(items),
        "items": items
    }), 200


@app.route(
    "/api/master/items/import",
    methods=["POST"]
)
def import_items_spreadsheet():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"status": "error", "message": "Choose an Excel or CSV file."}), 400

    try:
        spreadsheet_rows = read_spreadsheet_rows(
            upload.filename,
            upload.read(),
        )
    except (ValueError, UnicodeDecodeError, KeyError, zipfile.BadZipFile) as error:
        return jsonify({"status": "error", "message": str(error)}), 400
    except Exception as error:
        return jsonify({"status": "error", "message": f"Could not read spreadsheet: {error}"}), 400

    if not spreadsheet_rows:
        return jsonify({"status": "error", "message": "The spreadsheet is empty."}), 400

    def normalize_header(value):
        return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")

    header_aliases = {
        "serial_number": "epc",
        "serial_no": "epc",
        "barcode": "barcode_number",
        "rfid_reusable": "reusable",
    }
    headers = {}
    for index, value in enumerate(spreadsheet_rows[0]):
        header = normalize_header(value)
        headers[header_aliases.get(header, header)] = index
    required_headers = {"item_name", "epc"}
    missing_headers = sorted(required_headers - set(headers))
    if missing_headers:
        return jsonify({
            "status": "error",
            "message": "Missing required columns: " + ", ".join(missing_headers),
        }), 400

    parsed_items = []
    failed_rows = []
    for row_number, row in enumerate(spreadsheet_rows[1:], start=2):
        if not any(str(value or "").strip() for value in row):
            continue

        def cell(column):
            index = headers.get(column)
            return row[index] if index is not None and index < len(row) else ""

        try:
            item_name = str(cell("item_name") or "").strip()
            epc = normalize_epc(cell("epc"))
            if not item_name or not epc:
                raise ValueError("item_name and epc are required")

            parsed_items.append({
                "item_name": item_name,
                "epc": epc,
                "barcode_number": str(cell("barcode_number") or "").strip(),
                "tag_status": str(cell("tag_status") or "active").strip(),
                "reusable": parse_spreadsheet_bool(cell("reusable"), "reusable"),
                "whitelisted": parse_spreadsheet_bool(
                    cell("whitelisted") or "false",
                    "whitelisted",
                ),
            })
        except (TypeError, ValueError) as error:
            failed_rows.append({"row": row_number, "message": str(error)})

    if not parsed_items:
        return jsonify({
            "status": "error",
            "message": "No valid item rows were found.",
            "failed_rows": failed_rows,
        }), 400

    with items_lock:
        items = load_items()
        created_count = 0
        updated_count = 0

        for imported_item in parsed_items:
            match_index = next(
                (index for index, existing in enumerate(items)
                 if normalize_epc(existing.get("epc")) == imported_item["epc"]),
                None,
            )
            if match_index is None:
                items.append(imported_item)
                created_count += 1
            else:
                items[match_index] = imported_item
                updated_count += 1

        if not save_items(items):
            return jsonify({"status": "error", "message": "Could not save imported items."}), 500

        rebuild_item_index(items)

    return jsonify({
        "status": "success" if not failed_rows else "partial",
        "created": created_count,
        "updated": updated_count,
        "failed_count": len(failed_rows),
        "failed_rows": failed_rows[:25],
    }), 200


@app.route(
    "/api/master/items",
    methods=["POST"]
)
def create_or_update_items():

    try:

        data = request.get_json()

        if data is None:

            return jsonify({
                "status": "error",
                "message": "JSON body is required"
            }), 400

        if isinstance(data, list):

            new_items = data

        elif isinstance(data, dict):

            if "items" in data:

                new_items = data["items"]

            else:

                new_items = [data]

        else:

            return jsonify({
                "status": "error",
                "message": "Invalid JSON format"
            }), 400

        with items_lock:

            items = load_items()

            added = 0
            updated = 0
            response_items = []

            for new_item in new_items:

                if not isinstance(
                    new_item,
                    dict
                ):
                    continue

                epc = normalize_epc(
                    new_item.get("epc")
                )
                item_name = str(new_item.get("item_name") or "").strip()
                if not epc or not item_name:
                    continue

                clean_item = {
                    "item_name": item_name,
                    "epc": epc,
                    "barcode_number": str(new_item.get("barcode_number") or "").strip(),
                    "tag_status": str(new_item.get("tag_status") or "active").strip(),
                    "reusable": bool(new_item.get("reusable", False)),
                    "whitelisted": bool(new_item.get("whitelisted", False)),
                }
                response_items.append(clean_item)

                found = False

                for index, existing_item in enumerate(
                    items
                ):

                    if (
                        normalize_epc(existing_item.get("epc")) == epc
                    ):

                        items[index] = clean_item

                        updated += 1

                        found = True

                        break

                if not found:

                    items.append(clean_item)

                    added += 1

            save_items(items)
            rebuild_item_index(items)

        return jsonify({
            "status": "success",
            "added": added,
            "updated": updated,
            "items": response_items
        }), 200

    except Exception as e:

        return jsonify({
            "status": "error",
            "message": str(e)
        }), 400


# ============================================================
# DELETE ITEMS
# ============================================================

@app.route(
    "/api/master/items",
    methods=["DELETE"]
)
def delete_items():

    try:

        data = request.get_json()

        if not data:

            return jsonify({
                "status": "error",
                "message": "JSON body is required"
            }), 400

        epcs = data.get(
            "epcs",
            []
        )

        if not isinstance(epcs, list):

            return jsonify({
                "status": "error",
                "message": "epcs must be a list"
            }), 400

        requested_epcs = {normalize_epc(epc) for epc in epcs if normalize_epc(epc)}

        with items_lock:

            items = load_items()

            original_count = len(items)

            items = [
                item
                for item in items
                if normalize_epc(item.get("epc")) not in requested_epcs
            ]

            deleted_count = (
                original_count - len(items)
            )

            save_items(items)
            rebuild_item_index(items)

        return jsonify({
            "status": "success",
            "deleted": deleted_count
        }), 200

    except Exception as e:

        return jsonify({
            "status": "error",
            "message": str(e)
        }), 400


# ============================================================
# POS TRANSACTION API
# ============================================================

@app.route(
    "/api/pos/transaction",
    methods=["POST"]
)
def pos_transaction():

    try:

        data = request.get_json()

        if not data:

            return jsonify({
                "status": "error",
                "message": "JSON body is required"
            }), 400

        epcs = data.get(
            "epcs",
            []
        )

        if not isinstance(epcs, list):

            return jsonify({
                "status": "error",
                "message": "epcs must be a list"
            }), 400

        requested_epcs = {normalize_epc(epc) for epc in epcs if normalize_epc(epc)}

        updated_items = []

        with items_lock:

            items = load_items()

            for item in items:

                if (
                    normalize_epc(item.get("epc")) in requested_epcs
                ):

                    # POS purchase means
                    # item is whitelisted.
                    item["whitelisted"] = True

                    updated_items.append(
                        item
                    )

            save_items(items)
            rebuild_item_index(items)

        return jsonify({
            "status": "success",
            "message": (
                "POS transaction processed"
            ),
            "updated_items":
                updated_items
        }), 200

    except Exception as e:

        return jsonify({
            "status": "error",
            "message": str(e)
        }), 400


# ============================================================
# RFID CHECK API
# ============================================================

@app.route(
    "/api/rfid/check",
    methods=["POST"]
)
def rfid_check():

    try:

        data = request.get_json()

        if not data:

            return jsonify({
                "status": "error",
                "message": "JSON body is required"
            }), 400

        epc = normalize_epc(
            data.get("epc")
        )

        if not epc:

            return jsonify({
                "status": "error",
                "message": "EPC is required"
            }), 400

        item = get_item_by_epc(epc)

        if item is None:

            return jsonify({
                "status": "success",
                "found": False,
                "epc": epc,
                "alarm": False
            }), 200

        alarm = should_trigger_alarm(
            item
        )

        return jsonify({
            "status": "success",
            "found": True,
            "epc": epc,
            "item": item,
            "alarm": alarm
        }), 200

    except Exception as e:

        return jsonify({
            "status": "error",
            "message": str(e)
        }), 400


# ============================================================
# FLASK SERVER THREAD
# ============================================================

class FlaskServerThread(threading.Thread):

    def __init__(self, app):

        super().__init__()

        self.server = make_server(
            PYTHON_HOST,
            PYTHON_PORT,
            app
        )

        self.ctx = app.app_context()

        self.ctx.push()

    def run(self):

        print(
            f"[SERVER] Listening on {PYTHON_HOST}:{PYTHON_PORT} | "
            f"reader endpoint: {middleware_addresses()['rfid_endpoint'] or 'unavailable'}"
        )

        self.server.serve_forever()

    def shutdown(self):

        self.server.shutdown()


# ============================================================
# SHUTDOWN
# ============================================================

def shutdown_application(
    signum=None,
    frame=None
):

    global server_thread
    global monitor_thread
    global no_tag_state
    global relay_state
    global relay_trigger_deadline
    global relay_suppressed_until_clear
    global identification_mode
    global identification_epc
    global identification_alarm
    global identification_waiting_for_removal

    print("\n[APP] Shutting down.")

    # Stop and wait for the presence monitor before changing outputs. The
    # monitor can otherwise restore GPO4 after the shutdown command turns it off.
    stop_presence_monitor()
    empty_items_monitor_stop.set()
    if empty_items_monitor_thread and empty_items_monitor_thread.is_alive():
        empty_items_monitor_thread.join(timeout=6)
    reader_connection_monitor_stop.set()
    if reader_connection_monitor_thread and reader_connection_monitor_thread.is_alive():
        reader_connection_monitor_thread.join(timeout=12)


    # Stop accepting API calls before setting the final hardware output state.
    if server_thread:
        server_thread.shutdown()

    # Reset mode state without calling helpers that restore GPO4 to idle ON.
    with identification_lock:
        identification_mode = False
        identification_epc = None
        identification_alarm = False
        identification_waiting_for_removal = False
    clear_tag_presence()
    print("[MODE] Normal mode restored.")

    # Only send final output commands if the UI has not already disconnected.
    # This avoids re-authenticating after Disconnect and prevents a GPO4 pulse.
    if reader_token:
        try:
            stop_reader(reader_token)
        except Exception as error:
            print(f"[SHUTDOWN] Could not stop reader inventory: {error}")

        try:
            with relay_lock:
                gpo1_off = set_gpo(RELAY_GPO, False)
                relay_state = False if gpo1_off else None
                relay_trigger_deadline = None
                relay_suppressed_until_clear = False

                gpo4_off = set_gpo(NO_TAG_GPO, False)
                no_tag_state = False if gpo4_off else None

            if gpo4_off:
                print("[GPO] GPO4 OFF")
            if not gpo1_off or not gpo4_off:
                print("[SHUTDOWN] Could not turn both GPO outputs off.")
        except Exception as error:
            no_tag_state = None
            print(f"[SHUTDOWN] Could not turn GPO outputs off: {error}")

    print("[APP] Stopped.")

    sys.exit(0)


# ============================================================
# MAIN
# ============================================================

def main():

    global server_thread
    global reader_token
    global empty_items_monitor_thread
    global reader_connection_monitor_thread

    has_saved_reader_credentials = load_saved_settings()
    with rfid_events_lock:
        rfid_events.clear()
        rfid_events.extend(load_history()[:rfid_events.maxlen])

    if ITEMS_EXCEL_PATH:
        try:
            with open(ITEMS_EXCEL_PATH, "rb") as spreadsheet:
                response = app.test_client().post(
                    "/api/master/items/import",
                    data={
                        "file": (
                            io.BytesIO(spreadsheet.read()),
                            ITEMS_EXCEL_PATH,
                        )
                    },
                    content_type="multipart/form-data",
                )
            result = response.get_json() or {}
            if response.status_code >= 400:
                print(f"[IMPORT] Failed: {result.get('message', 'Unknown error')}")
                sys.exit(1)
            print(
                "[IMPORT] Complete | "
                f"created={result.get('created', 0)} | "
                f"updated={result.get('updated', 0)} | "
                f"invalid={result.get('failed_count', 0)}"
            )
            for failure in result.get("failed_rows", []):
                print(f"[IMPORT] Row {failure['row']}: {failure['message']}")
        except OSError as error:
            print(f"[IMPORT] Could not open '{ITEMS_EXCEL_PATH}': {error}")
            sys.exit(1)

    items = load_items()
    # Migrate older item masters to the current EPC, barcode, and status schema.
    if any(
        isinstance(item, dict)
        and (
            "item_id" in item
            or "barcode_number" not in item
            or "tag_status" not in item
        )
        for item in items
    ):
        for item in items:
            if isinstance(item, dict):
                item.pop("item_id", None)
                item.setdefault("barcode_number", "")
                item.setdefault("tag_status", "active")
        save_items(items)
    rebuild_item_index(items)

    empty_items_monitor_stop.clear()
    empty_items_monitor_thread = threading.Thread(
        target=empty_items_notification_monitor,
        daemon=True,
    )
    empty_items_monitor_thread.start()

    reader_connection_monitor_stop.clear()
    reader_connection_monitor_thread = threading.Thread(
        target=reader_connection_monitor,
        daemon=True,
    )
    reader_connection_monitor_thread.start()

    print(
        f"[APP] Ready | items={len(items)} | "
        f"reader={READER_IP} | endpoint={middleware_addresses()['rfid_endpoint'] or 'unavailable'}"
    )

    signal.signal(
        signal.SIGINT,
        shutdown_application
    )

    server_thread = FlaskServerThread(
        app
    )

    if has_saved_reader_credentials:
        connect_reader()
    if reader_connect_error:
        print(reader_connect_error)

    server_thread.start()

    try:

        while True:

            time.sleep(1)

    except KeyboardInterrupt:

        shutdown_application()


# ============================================================
# RUN APPLICATION
# ============================================================

if __name__ == "__main__":
    main()

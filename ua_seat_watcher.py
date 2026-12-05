#!/usr/bin/env python3
"""
UA Seat Watcher
===============
Checks The University of Alabama's public class schedule (Banner "Browse Classes",
the same data you see as a guest at bannerssb.ua.edu) and notifies you when a seat
opens in a class you're watching.

No installs needed: uses only the Python standard library (Python 3.8+).

Quick start
-----------
1. Edit the SETTINGS block below (term + the classes you want).
2. See what's currently open, to confirm it's working:
       python3 ua_seat_watcher.py --status
3. Send yourself a test notification:
       python3 ua_seat_watcher.py --test-notify
4. Start watching (leave the window open):
       python3 ua_seat_watcher.py

Other commands:
       python3 ua_seat_watcher.py --terms   # list term names/codes UA currently offers
       python3 ua_seat_watcher.py --once    # check one time and exit (for cron / Task Scheduler)
"""

# ============================== SETTINGS ==============================

# The term, written the way Browse Classes shows it (e.g. "Spring 2027"),
# or a Banner term code (e.g. "202710"). Run with --terms to see the options.
TERM = "Spring 2027"

# The classes to watch.
#   - To watch particular sections, list their CRNs.
#   - To be alerted when ANY section of a course opens, leave "crns" empty.
COURSES = [
    {"subject": "BSC",   "number": "242", "crns": ["10130"]},
    {"subject": "MATH", "number": "125", "crns": ["10131"]},
]

# How often to check, in minutes. Please keep this at 2 or more - it's a
# shared university server, and seats rarely open and close within minutes.
CHECK_EVERY_MINUTES = 5

# --- Phone notifications (recommended, free, no account) ---
# 1. Install the "ntfy" app (iOS App Store / Google Play).
# 2. In the app, subscribe to a topic name that's hard to guess, e.g. "ua-seats-jdoe-48213".
# 3. Put the same topic name here.
NTFY_TOPIC = ""

# --- Desktop pop-up notifications on the computer running this script ---
DESKTOP_NOTIFICATIONS = True

# --- Email notifications (optional) ---
# For Gmail, create an "App Password" (Google Account > Security > App passwords)
# and use that instead of your normal password.
EMAIL_ENABLED = False
EMAIL_SMTP_HOST = "smtp.gmail.com"
EMAIL_SMTP_PORT = 587
EMAIL_USERNAME = "you@gmail.com"
EMAIL_APP_PASSWORD = ""
EMAIL_TO = "you@crimson.ua.edu"

# Also alert when a WAITLIST spot opens (for sections that are full but have a waitlist).
ALERT_ON_WAITLIST_SPOTS = False

# While a section stays open, remind again every N minutes (0 = alert only once per opening).
REMIND_EVERY_MINUTES = 0

# ======================================================================

import argparse
import http.cookiejar
import json
import os
import platform
import random
import smtplib
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

# When running on GitHub Actions, the ntfy topic comes from a private repository
# secret (so it isn't visible in a public repo), and there's no desktop to notify.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC") or NTFY_TOPIC
if os.environ.get("GITHUB_ACTIONS"):
    DESKTOP_NOTIFICATIONS = False

BASE_URL = os.environ.get(
    "UA_BANNER_BASE", "https://bannerssb.ua.edu/StudentRegistrationSsb/ssb"
)
REGISTER_URL = "https://bannerssb.ua.edu/StudentRegistrationSsb/ssb/registration"
STATE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "seat_watcher_state.json"
)
USER_AGENT = "Mozilla/5.0 (UA-Seat-Watcher; personal use)"


# ----------------------------- Banner client -----------------------------

class BannerError(Exception):
    pass


class Banner:
    """Minimal client for Banner 9 Student Registration 'Browse Classes'."""

    def __init__(self, base_url=BASE_URL):
        self.base = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )
        self.session_id = self._new_session_id()

    @staticmethod
    def _new_session_id():
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=5)) + str(
            int(time.time() * 1000)
        )

    def _request(self, path, params=None, data=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        is_post = data is not None
        req = urllib.request.Request(url, data=body, method="POST" if is_post else "GET")
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Accept", "application/json, text/javascript, */*; q=0.01")
        req.add_header("X-Requested-With", "XMLHttpRequest")
        if is_post:
            req.add_header("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
        try:
            with self.opener.open(req, timeout=30) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raise BannerError(f"UA server returned HTTP {e.code} for {path}") from e
        except urllib.error.URLError as e:
            raise BannerError(f"Could not reach UA's server ({e.reason})") from e

    def _json(self, path, params=None, data=None):
        text = self._request(path, params, data)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise BannerError(
                f"Unexpected (non-JSON) reply from {path}. UA may have changed its "
                f"system or be down for maintenance. First 200 chars: {text[:200]!r}"
            )

    def get_terms(self, max_terms=60):
        return self._json(
            "/classSearch/getTerms",
            {"searchTerm": "", "offset": 1, "max": max_terms},
        )

    def resolve_term(self, term_setting):
        terms = self.get_terms()
        wanted = str(term_setting).strip().lower()
        for t in terms:  # exact code or description
            if wanted in (t["code"].lower(), t["description"].lower()):
                return t
        for t in terms:  # partial description, e.g. "spring 2027" in "Spring 2027 (View Only)"
            if wanted in t["description"].lower():
                return t
        names = ", ".join(t["description"] for t in terms[:8])
        raise BannerError(f'Term "{term_setting}" not found. Available: {names} ...')

    def search(self, term_code, subject, number):
        # Start each search from a clean slate, then pick the term, then search.
        self._request("/classSearch/resetDataForm", data={})
        self._request(
            "/term/search",
            params={"mode": "search"},
            data={
                "term": term_code,
                "studyPath": "",
                "studyPathText": "",
                "startDatepicker": "",
                "endDatepicker": "",
                "uniqueSessionId": self.session_id,
            },
        )
        result = self._json(
            "/searchResults/searchResults",
            {
                "txt_subject": subject.upper(),
                "txt_courseNumber": number,
                "txt_term": term_code,
                "startDatepicker": "",
                "endDatepicker": "",
                "uniqueSessionId": self.session_id,
                "pageOffset": 0,
                "pageMaxSize": 500,
                "sortColumn": "subjectDescription",
                "sortDirection": "asc",
            },
        )
        if not result.get("success", True) and not result.get("data"):
            raise BannerError(f"Search for {subject} {number} was not accepted by the server.")
        return result.get("data") or []


# ------------------------------ Seat logic ------------------------------

def section_info(sec):
    instructors = ", ".join(
        f.get("displayName", "") for f in (sec.get("faculty") or []) if f.get("displayName")
    )
    return {
        "crn": str(sec.get("courseReferenceNumber", "")),
        "label": f'{sec.get("subject", "")} {sec.get("courseNumber", "")}-{sec.get("sequenceNumber", "")}',
        "title": sec.get("courseTitle", ""),
        "seats": int(sec.get("seatsAvailable") or 0),
        "enrolled": int(sec.get("enrollment") or 0),
        "capacity": int(sec.get("maximumEnrollment") or 0),
        "wait_avail": int(sec.get("waitAvailable") or 0),
        "wait_count": int(sec.get("waitCount") or 0),
        "wait_cap": int(sec.get("waitCapacity") or 0),
        "instructor": instructors or "TBA",
    }


def is_available(info):
    if info["seats"] > 0:
        return True
    return ALERT_ON_WAITLIST_SPOTS and info["wait_avail"] > 0


def check_all(banner, term_code):
    """Return a list of section-info dicts for everything being watched."""
    watched = []
    for course in COURSES:
        subject, number = course["subject"], str(course["number"])
        crns = {str(c) for c in course.get("crns", [])}
        sections = [section_info(s) for s in banner.search(term_code, subject, number)]
        if not sections:
            print(f"  ! No sections found for {subject} {number} in this term.")
        if crns:
            found = {s["crn"] for s in sections}
            for missing in sorted(crns - found):
                print(f"  ! CRN {missing} not found under {subject} {number}.")
            sections = [s for s in sections if s["crn"] in crns]
        watched.extend(sections)
        time.sleep(1)  # be gentle between searches
    return watched


def describe(info):
    line = (
        f'{info["label"]} (CRN {info["crn"]}) {info["title"]} - {info["instructor"]}: '
        f'{info["seats"]} seat(s) open, {info["enrolled"]}/{info["capacity"]} enrolled'
    )
    if info["wait_cap"]:
        line += f', waitlist {info["wait_count"]}/{info["wait_cap"]}'
    return line


# ---------------------------- Notifications -----------------------------

def notify(title, message):
    print(f"\a\n*** {title}: {message}\n")
    if NTFY_TOPIC:
        try:
            req = urllib.request.Request(
                f"https://ntfy.sh/{urllib.parse.quote(NTFY_TOPIC)}",
                data=message.encode("utf-8"),
                method="POST",
            )
            req.add_header("Title", title.encode("ascii", "ignore").decode())
            req.add_header("Priority", "high")
            req.add_header("Tags", "rotating_light,mortar_board")
            req.add_header("Click", REGISTER_URL)
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:
            print(f"  (phone notification failed: {e})")
    if DESKTOP_NOTIFICATIONS:
        try:
            desktop_notify(title, message)
        except Exception as e:
            print(f"  (desktop notification failed: {e})")
    if EMAIL_ENABLED:
        try:
            msg = EmailMessage()
            msg["Subject"] = title
            msg["From"] = EMAIL_USERNAME
            msg["To"] = EMAIL_TO
            msg.set_content(f"{message}\n\nRegister: {REGISTER_URL}")
            with smtplib.SMTP(EMAIL_SMTP_HOST, EMAIL_SMTP_PORT, timeout=30) as s:
                s.starttls()
                s.login(EMAIL_USERNAME, EMAIL_APP_PASSWORD)
                s.send_message(msg)
        except Exception as e:
            print(f"  (email failed: {e})")


def desktop_notify(title, message):
    system = platform.system()
    if system == "Darwin":
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{esc(message)}" with title "{esc(title)}" sound name "Glass"'],
            check=False,
        )
    elif system == "Windows":
        esc = lambda s: s.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$n = New-Object System.Windows.Forms.NotifyIcon;"
            "$n.Icon = [System.Drawing.SystemIcons]::Information;"
            "$n.Visible = $true;"
            f"$n.ShowBalloonTip(15000, '{esc(title)}', '{esc(message)}', 'Info');"
            "Start-Sleep -Seconds 16; $n.Dispose()"
        )
        subprocess.Popen(["powershell", "-NoProfile", "-Command", ps],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        subprocess.run(["notify-send", "-u", "critical", title, message], check=False)


# -------------------------------- State ---------------------------------

def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def process(watched, state, now=None):
    """Compare with last check; notify on newly opened sections. Returns updated state."""
    now = now or time.time()
    for info in watched:
        key = info["crn"]
        prev = state.get(key, {})
        available = is_available(info)
        if available:
            last_alert = prev.get("last_alert", 0)
            newly_open = not prev.get("available", False)
            remind_due = REMIND_EVERY_MINUTES > 0 and now - last_alert >= REMIND_EVERY_MINUTES * 60
            if newly_open or remind_due:
                what = (f'{info["seats"]} seat(s) open' if info["seats"] > 0
                        else f'{info["wait_avail"]} waitlist spot(s) open')
                notify(
                    f'Seat open: {info["label"]}',
                    f'{info["label"]} {info["title"]} (CRN {info["crn"]}, {info["instructor"]}): '
                    f'{what}. Register now in myBama.',
                )
                prev["last_alert"] = now
        prev["available"] = available
        state[key] = prev
    return state


# --------------------------------- Main ---------------------------------

def run_once(banner, term, quiet=False):
    watched = check_all(banner, term["code"])
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    open_now = [w for w in watched if is_available(w)]
    if not quiet:
        print(f"[{stamp}] Checked {len(watched)} section(s); {len(open_now)} with openings.")
    state = process(watched, load_state())
    save_state(state)
    return watched


def main():
    ap = argparse.ArgumentParser(description="Watch UA class sections for open seats.")
    ap.add_argument("--once", action="store_true", help="check once and exit (for schedulers)")
    ap.add_argument("--status", action="store_true", help="show current seats for watched classes and exit")
    ap.add_argument("--terms", action="store_true", help="list available terms and exit")
    ap.add_argument("--test-notify", action="store_true", help="send a test notification and exit")
    args = ap.parse_args()

    if args.test_notify:
        notify("UA Seat Watcher test", "If you can see this, notifications are working.")
        return

    banner = Banner()
    try:
        if args.terms:
            for t in banner.get_terms():
                print(f'{t["code"]}  {t["description"]}')
            return

        term = banner.resolve_term(TERM)
        print(f'Term: {term["description"]} ({term["code"]})')

        if args.status:
            for info in check_all(banner, term["code"]):
                flag = "OPEN  " if is_available(info) else "full  "
                print(flag + describe(info))
            return

        if args.once:
            run_once(banner, term)
            return
    except BannerError as e:
        print(f"Error: {e}")
        sys.exit(1)

    interval = max(2.0, float(CHECK_EVERY_MINUTES)) * 60
    print(f"Watching {len(COURSES)} course(s) every {interval / 60:g} min. Press Ctrl+C to stop.")
    failures = 0
    while True:
        try:
            run_once(banner, term)
            failures = 0
        except BannerError as e:
            failures += 1
            print(f"[{time.strftime('%H:%M:%S')}] Check failed: {e}")
            banner = Banner()  # fresh session next time
            if failures == 6:
                notify("UA Seat Watcher problem",
                       f"The last 6 checks failed. Latest error: {e}")
        except KeyboardInterrupt:
            raise
        except Exception as e:  # never let one odd reply kill the watcher
            failures += 1
            print(f"[{time.strftime('%H:%M:%S')}] Unexpected error: {e!r}")
            banner = Banner()
        sleep_for = interval * random.uniform(0.9, 1.1) * (2 if failures >= 3 else 1)
        time.sleep(sleep_for)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")

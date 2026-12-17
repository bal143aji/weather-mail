"""
Weather + news mail agent for GitHub Actions (no console menu).
Secrets (environment): GNEWS_API_KEY, GMAIL_ADDRESS,
GMAIL_APP_PASSWORD, RECEIVER_EMAIL
SEND_AT=HH:MM waits for that local time; empty sends immediately.
"""
import html
import os
import time
import unicodedata
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import requests

# ---------------- SETTINGS (edit these) ----------------
LATITUDE = 11.016800           # Coimbatore city
LONGITUDE = 76.955800
TIMEZONE = "Asia/Kolkata"
MAX_EARLY_MINUTES = 60         # a slot further ahead than this means a badly delayed run
PREPARE_SECONDS = 90           # fetch data this long before the send time
FORECAST_HOURS = 8
# -------------------------------------------------------

TZ = ZoneInfo(TIMEZONE)


def log(message):
    print(f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] {message}", flush=True)


def load_env():
    """Local runs read .env; GitHub Actions uses repository secrets."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def secret(name):
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} is missing. Add it to .env or repository secrets.")
    return value


def retry(action, attempts=3):
    for n in range(1, attempts + 1):
        try:
            return action()
        except (requests.RequestException, ValueError) as error:
            if n == attempts:
                raise
            log(f"Attempt {n} failed ({type(error).__name__}); retrying")
            time.sleep(3 * n)


def get_json(url, **kwargs):
    response = requests.get(url, timeout=20, **kwargs)
    response.raise_for_status()
    return response.json()


def place_name():
    """Reverse geocode with OpenStreetMap Nominatim (free, no key)."""
    try:
        data = get_json("https://nominatim.openstreetmap.org/reverse",
                        params={"lat": LATITUDE, "lon": LONGITUDE, "format": "jsonv2", "zoom": 17},
                        headers={"User-Agent": "personal-weather-agent/1.0"})
        return data["display_name"]
    except (requests.RequestException, ValueError, KeyError):
        return f"{LATITUDE:.5f}, {LONGITUDE:.5f}"


def fetch_weather(at):
    data = retry(lambda: get_json("https://api.open-meteo.com/v1/forecast", params={
        "latitude": LATITUDE, "longitude": LONGITUDE, "timezone": TIMEZONE, "forecast_days": 2,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,wind_speed_10m,wind_gusts_10m",
        "hourly": "temperature_2m,precipitation_probability,precipitation,wind_speed_10m,visibility,uv_index",
    }))
    start = at.strftime("%Y-%m-%dT%H:00")
    h = data["hourly"]
    hours = [{"time": t[11:], "temp_c": h["temperature_2m"][i],
              "rain_pct": h["precipitation_probability"][i], "rain_mm": h["precipitation"][i],
              "wind_kmh": h["wind_speed_10m"][i], "visibility_m": h["visibility"][i],
              "uv": h["uv_index"][i]}
             for i, t in enumerate(h["time"]) if t >= start][:FORECAST_HOURS]
    return {"current": data["current"], "hours": hours}


def top_news(**params):
    """Top 2 GNews headlines. A news failure never blocks the mail."""
    try:
        time.sleep(1.5)  # free plan allows 1 request per second
        data = get_json("https://gnews.io/api/v4/top-headlines",
                        params={"lang": "en", "max": 2, "apikey": secret("GNEWS_API_KEY"), **params})
        return data["articles"][:2]
    except (requests.RequestException, RuntimeError, ValueError, KeyError) as error:
        status = getattr(getattr(error, "response", None), "status_code", "")
        log(f"News failed: {type(error).__name__} {status}")
        return []


def news_table(title, articles):
    cell = 'style="border:1px solid #d9dde1;padding:8px 10px;text-align:left"'
    rows = "".join(
        f'<tr><td {cell}><a style="color:#4a6278" href="{html.escape(a["url"])}">{html.escape(clean(a["title"]))}</a></td>'
        f'<td {cell}>{html.escape(clean(a["source"]["name"]))}</td></tr>' for a in articles)
    if not rows:
        rows = f'<tr><td {cell}>News unavailable for this run.</td></tr>'
    return (f'<h3 style="font-size:15px;color:#3d4852;margin:20px 0 8px">{title}</h3>'
            f'<table style="border-collapse:collapse;width:100%;font-size:13px">{rows}</table>')


def clean(text):
    """Drop emojis and pictographs, keeping the degree sign."""
    return "".join(c for c in str(text) if c == "°" or unicodedata.category(c) not in ("So", "Cs", "Co")).strip()


def table(title, rows, header=None):
    cell = 'style="border:1px solid #d9dde1;padding:8px 10px;text-align:left;vertical-align:top"'
    out = f'<h3 style="font-size:15px;color:#3d4852;margin:20px 0 8px">{title}</h3>'
    out += '<table style="border-collapse:collapse;width:100%;font-size:13px">'
    if header:
        out += '<tr style="background:#eef0f2">' + "".join(f"<th {cell}>{h}</th>" for h in header) + "</tr>"
    for row in rows:
        out += "<tr>" + "".join(f"<td {cell}>{html.escape(str(v))}</td>" for v in row) + "</tr>"
    return out + "</table>"


def build_report(at):
    place, weather = place_name(), fetch_weather(at)
    world = top_news(category="world")
    india = top_news(category="nation", country="in")
    c = weather["current"]
    current_rows = [("Temperature", f"{c['temperature_2m']} °C (feels like {c['apparent_temperature']} °C)"),
                    ("Humidity", f"{c['relative_humidity_2m']} %"),
                    ("Precipitation", f"{c['precipitation']} mm"),
                    ("Wind / gusts", f"{c['wind_speed_10m']} / {c['wind_gusts_10m']} km/h")]
    hour_rows = [(h["time"], f"{h['temp_c']} °C", f"{h['rain_pct']} %", f"{h['rain_mm']} mm",
                  f"{h['wind_kmh']} km/h", h["uv"]) for h in weather["hours"]]
    subject = f"Weather and news briefing - {at:%a %d %b %Y, %H:%M}"
    page = ('<html><body style="font-family:Arial,sans-serif;color:#3d4852;background:#ffffff">'
            '<div style="max-width:640px;margin:auto">'
            f'<h2 style="font-size:18px;margin-bottom:4px">Weather and news briefing</h2>'
            f'<p style="font-size:12px;color:#6b7580">{html.escape(place)}<br>{at:%d %B %Y, %H:%M} {TIMEZONE}</p>'
            + table("Current conditions", current_rows)
            + table("Hourly outlook", hour_rows, ["Time", "Temp", "Rain chance", "Rain", "Wind", "UV"])
            + news_table("International news", world)
            + news_table("Indian news", india)
            + f'<p style="font-size:11px;color:#8a939c">Weather: Open-Meteo. Location: OpenStreetMap.</p></div></body></html>')
    text = "\n".join([subject, place, ""] + [f"{label}: {value}" for label, value in current_rows]
                     + [f"{a['title']} - {a['url']}" for a in world + india])
    return subject, text, page


def send_mail(report):
    subject, text, page = report
    message = EmailMessage()
    message["From"], message["To"] = secret("GMAIL_ADDRESS"), secret("RECEIVER_EMAIL")
    message["Subject"] = subject
    message.set_content(text)
    message.add_alternative(page, subtype="html")
    for n in range(1, 4):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
                server.login(secret("GMAIL_ADDRESS"), secret("GMAIL_APP_PASSWORD").replace(" ", ""))
                server.send_message(message)
            log("Mail sent")
            return
        except smtplib.SMTPAuthenticationError:
            raise RuntimeError("Gmail rejected the login. Use an App Password.")
        except (smtplib.SMTPException, OSError) as error:
            if n == 3:
                raise
            log(f"Send attempt {n} failed ({error}); retrying")
            time.sleep(5 * n)


def scheduled_time():
    now = datetime.now(TZ)
    value = os.environ.get("SEND_AT", "").strip()
    if not value:
        return now
    hour, minute = map(int, value.split(":"))
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def wait_until(target):
    while (left := (target - datetime.now(TZ)).total_seconds()) > 0:
        time.sleep(min(1, left - 1) if left > 1.5 else min(0.01, left))


def main():
    load_env()
    for name in ("GNEWS_API_KEY", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "RECEIVER_EMAIL"):
        secret(name)
    target = scheduled_time()
    early = (target - datetime.now(TZ)).total_seconds()
    if early > MAX_EARLY_MINUTES * 60:
        log("Run is too far from its slot (badly delayed); skipping")
        return
    wait_until(target - timedelta(seconds=PREPARE_SECONDS))
    report = build_report(max(target, datetime.now(TZ)))
    wait_until(target)
    log(f"Sending {(datetime.now(TZ) - target).total_seconds():.1f}s after the slot")
    send_mail(report)


if __name__ == "__main__":
    main()

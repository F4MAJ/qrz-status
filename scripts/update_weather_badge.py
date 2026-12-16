#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Génère le badge météo SVG pour la page QRZ F4MAJ.

Version V3 :
- source météo : Open-Meteo, position approximative Illzach / JN37QS
- affichage QRZ sans iframe ni widget externe
- "Mise à jour" = heure réelle de génération du badge par GitHub Actions
- "Mesure" = heure de la donnée météo renvoyée par Open-Meteo
- largeur SVG augmentée à 1200 px pour éviter les débordements à droite
- texte haut droit et ligne basse raccourcis pour éviter toute coupure
- sortie : docs/meteo-f4maj.svg
- en cas d’erreur de source, conserver le dernier badge sans modifier sa date

Version V4 (fiabilisation, 16/12/2026) :
- 3 tentatives réseau avec temporisation progressive (erreurs temporaires)
- heure de mesure convertie explicitement en Europe/Paris (été / hiver auto)
- rejet d'une mesure trop ancienne ou antérieure à celle déjà publiée
- en cas d'échec : ancien badge conservé intact ET code retour 1, pour que
  l'échec soit visible dans GitHub Actions (le workflow publie quand même
  les autres badges)
- journalisation lisible + annotations GitHub (::error::, ::warning::)
- mention explicite de la source Open-Meteo (pas la station WeatherCloud)
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


OUTPUT_FILE = Path("docs/meteo-f4maj.svg")

LATITUDE = 47.7813
LONGITUDE = 7.3469
TIMEZONE = "Europe/Paris"

WEATHERCLOUD_URL = "https://app.weathercloud.net/d8858120004#current"

SOURCE_NAME = "Open-Meteo (api.open-meteo.com/v1/forecast)"

# Tentatives réseau : 3 au total, attente 5 s puis 15 s entre elles.
FETCH_ATTEMPTS = 3
RETRY_DELAYS_SECONDS = (5, 15)
FETCH_TIMEOUT_SECONDS = 25

# Open-Meteo fournit une valeur "current" par pas de 15 min : une mesure
# normale a moins de 15-20 min. Au-delà de 2 h, la donnée est jugée obsolète.
MAX_MEASURE_AGE = timedelta(hours=2)
# Tolérance pour une heure de mesure légèrement dans le futur (arrondi).
MAX_MEASURE_FUTURE = timedelta(minutes=20)

PARIS = ZoneInfo(TIMEZONE)
DISPLAY_FORMAT = "%d/%m/%Y %H:%M"
MEASURE_IN_SVG = re.compile(r"Mesure : (\d{2}/\d{2}/\d{4} \d{2}:\d{2})")


class TemporaryFetchError(Exception):
    """Erreur réseau ou serveur qui mérite une nouvelle tentative."""


def log_error(message: str) -> None:
    print(f"::error title=Badge météo::{message}", flush=True)


def log_warning(message: str) -> None:
    print(f"::warning title=Badge météo::{message}", flush=True)


def write_summary(lines: list[str]) -> None:
    """Ajoute un résumé lisible dans la page de l'exécution GitHub Actions."""
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def weather_label(code: int | None) -> str:
    labels = {
        0: "Ciel clair",
        1: "Peu nuageux",
        2: "Partiellement nuageux",
        3: "Couvert",
        45: "Brouillard",
        48: "Brouillard givrant",
        51: "Bruine faible",
        53: "Bruine modérée",
        55: "Bruine forte",
        61: "Pluie faible",
        63: "Pluie modérée",
        65: "Pluie forte",
        71: "Neige faible",
        73: "Neige modérée",
        75: "Neige forte",
        80: "Averses faibles",
        81: "Averses modérées",
        82: "Averses fortes",
        95: "Orage",
        96: "Orage avec grêle",
        99: "Orage fort avec grêle",
    }
    return labels.get(code, "Conditions variables")


def svg_escape(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def fetch_weather() -> dict:
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "current": ",".join(
            [
                "temperature_2m",
                "relative_humidity_2m",
                "apparent_temperature",
                "weather_code",
                "pressure_msl",
                "wind_speed_10m",
                "wind_direction_10m",
                "precipitation",
            ]
        ),
        "timezone": TIMEZONE,
    }

    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "F4MAJ-QRZ-Weather-Badge/3.0",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
    )

    last_error: Exception | None = None
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        print(f"Weather fetch attempt {attempt}/{FETCH_ATTEMPTS}: {SOURCE_NAME}", flush=True)
        try:
            return fetch_once(request)
        except TemporaryFetchError as exc:
            last_error = exc
            print(f"Attempt {attempt} failed (temporary): {exc}", flush=True)
            if attempt < FETCH_ATTEMPTS:
                delay = RETRY_DELAYS_SECONDS[min(attempt - 1, len(RETRY_DELAYS_SECONDS) - 1)]
                print(f"Waiting {delay} s before next attempt", flush=True)
                time.sleep(delay)
    raise RuntimeError(f"Open-Meteo unreachable after {FETCH_ATTEMPTS} attempts: {last_error}")


def fetch_once(request: urllib.request.Request) -> dict:
    """Un appel HTTP. Les erreurs temporaires sont signalées pour réessai."""
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        # 429 (trop de requêtes) et 5xx : temporaires. 4xx autres : définitives.
        if exc.code == 429 or exc.code >= 500:
            raise TemporaryFetchError(f"HTTP {exc.code} {exc.reason}") from exc
        raise RuntimeError(f"HTTP {exc.code} {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        # DNS, SSL, délai dépassé, connexion coupée.
        raise TemporaryFetchError(f"{type(exc).__name__}: {exc}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TemporaryFetchError(f"Invalid JSON: {exc}") from exc


def safe_number(value: object, decimals: int = 1) -> str:
    try:
        return f"{float(value):.{decimals}f}"
    except (TypeError, ValueError):
        return "--"


def now_paris() -> datetime:
    return datetime.now(timezone.utc).astimezone(PARIS)


def generated_time(moment: datetime | None = None) -> str:
    """Heure de génération du badge, en heure française (été/hiver auto)."""
    return (moment or now_paris()).astimezone(PARIS).strftime(DISPLAY_FORMAT)


def measure_datetime(data: dict) -> datetime:
    """Heure de la mesure Open-Meteo, en datetime avec fuseau Europe/Paris.

    Open-Meteo renvoie une heure locale sans fuseau ("2026-12-16T08:45") et
    son décalage dans "utc_offset_seconds". On s'en sert pour obtenir une
    heure absolue, puis on la convertit en Europe/Paris.
    """
    current = data.get("current") or {}
    value = current.get("time")
    if not isinstance(value, str):
        raise ValueError("Missing weather measurement time")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        offset = data.get("utc_offset_seconds")
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise ValueError("Missing utc_offset_seconds for measurement time")
        dt = dt.replace(tzinfo=timezone(timedelta(seconds=int(offset))))
    return dt.astimezone(PARIS)


def weather_measure_time(data: dict) -> str:
    try:
        return measure_datetime(data).strftime(DISPLAY_FORMAT)
    except ValueError:
        return "--"


def published_measure(svg_text: str | None) -> datetime | None:
    """Heure de mesure du badge déjà publié (pour refuser un retour en arrière)."""
    if not svg_text:
        return None
    match = MEASURE_IN_SVG.search(svg_text)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), DISPLAY_FORMAT).replace(tzinfo=PARIS)
    except ValueError:
        return None


def check_freshness(measure: datetime, now: datetime, previous: datetime | None) -> timedelta:
    """Refuse une mesure trop ancienne, dans le futur ou plus ancienne que la publiée."""
    age = now - measure
    if age > MAX_MEASURE_AGE:
        raise ValueError(
            f"Stale weather measurement: {measure:%d/%m/%Y %H:%M} "
            f"is {int(age.total_seconds() // 60)} min old (max {int(MAX_MEASURE_AGE.total_seconds() // 60)} min)"
        )
    if -age > MAX_MEASURE_FUTURE:
        raise ValueError(f"Weather measurement in the future: {measure:%d/%m/%Y %H:%M}")
    if previous is not None and measure < previous:
        raise ValueError(
            f"Weather measurement {measure:%d/%m/%Y %H:%M} is older than "
            f"published one {previous:%d/%m/%Y %H:%M}"
        )
    return age


def build_svg(data: dict, generated: datetime | None = None) -> str:
    current = data.get("current", {})

    temperature = safe_number(current.get("temperature_2m"), 1)
    humidity = safe_number(current.get("relative_humidity_2m"), 0)
    apparent = safe_number(current.get("apparent_temperature"), 1)
    pressure = safe_number(current.get("pressure_msl"), 0)
    wind = safe_number(current.get("wind_speed_10m"), 0)
    wind_dir = safe_number(current.get("wind_direction_10m"), 0)
    precipitation = safe_number(current.get("precipitation"), 1)

    try:
        code_int = int(current.get("weather_code"))
    except (TypeError, ValueError):
        code_int = None

    condition = weather_label(code_int)

    badge_update_time = generated_time(generated)
    measure_time = weather_measure_time(data)

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="236" viewBox="0 0 1200 236" role="img" aria-label="Météo live au QRA F4MAJ">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#1e293b"/>
    </linearGradient>

    <linearGradient id="card" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#172033"/>
      <stop offset="100%" stop-color="#111827"/>
    </linearGradient>

    <filter id="shadow" x="-20%" y="-20%" width="140%" height="140%">
      <feDropShadow dx="0" dy="8" stdDeviation="6" flood-color="#000000" flood-opacity="0.35"/>
    </filter>
  </defs>

  <!-- Badge météo F4MAJ V3 / génération : {svg_escape(badge_update_time)} -->

  <rect x="1" y="1" width="1198" height="234" rx="22" fill="url(#bg)" stroke="#334155" stroke-width="2" filter="url(#shadow)"/>

  <text x="28" y="39" font-family="Arial, Helvetica, sans-serif" font-size="30" font-weight="800" fill="#ffffff">
    Météo live au QRA F4MAJ
  </text>

  <text x="28" y="70" font-family="Arial, Helvetica, sans-serif" font-size="18" font-weight="500" fill="#dbeafe">
    Illzach • JN37QS • aperçu météo automatique — {svg_escape(condition)}
  </text>

  <text x="848" y="39" font-family="Arial, Helvetica, sans-serif" font-size="16" font-weight="700" fill="#fbbf24">
    Station WeatherCloud F4MAJ
  </text>

  <text x="848" y="68" font-family="Arial, Helvetica, sans-serif" font-size="14" font-weight="500" fill="#bfdbfe">
    Données Open-Meteo, secteur QRA
  </text>

  <!-- Carte Température -->
  <rect x="28" y="96" width="201" height="96" rx="15" fill="url(#card)" stroke="#334155" stroke-width="1.5"/>
  <text x="51" y="125" font-family="Arial, Helvetica, sans-serif" font-size="18" font-weight="700" fill="#fbbf24">🌡️ Température</text>
  <text x="47" y="158" font-family="Arial, Helvetica, sans-serif" font-size="30" font-weight="800" fill="#ffffff">{temperature} °C</text>
  <text x="47" y="184" font-family="Arial, Helvetica, sans-serif" font-size="13" font-weight="500" fill="#bfdbfe">Ressenti : {apparent} °C</text>

  <!-- Carte Humidité -->
  <rect x="243" y="96" width="201" height="96" rx="15" fill="url(#card)" stroke="#334155" stroke-width="1.5"/>
  <text x="266" y="125" font-family="Arial, Helvetica, sans-serif" font-size="18" font-weight="700" fill="#fbbf24">💧 Humidité</text>
  <text x="261" y="158" font-family="Arial, Helvetica, sans-serif" font-size="30" font-weight="800" fill="#ffffff">{humidity} %</text>

  <!-- Carte Vent -->
  <rect x="458" y="96" width="201" height="96" rx="15" fill="url(#card)" stroke="#334155" stroke-width="1.5"/>
  <text x="481" y="125" font-family="Arial, Helvetica, sans-serif" font-size="18" font-weight="700" fill="#fbbf24">🌬️ Vent</text>
  <text x="476" y="158" font-family="Arial, Helvetica, sans-serif" font-size="30" font-weight="800" fill="#ffffff">{wind} km/h</text>
  <text x="476" y="184" font-family="Arial, Helvetica, sans-serif" font-size="13" font-weight="500" fill="#bfdbfe">Direction : {wind_dir}°</text>

  <!-- Carte Pression -->
  <rect x="673" y="96" width="201" height="96" rx="15" fill="url(#card)" stroke="#334155" stroke-width="1.5"/>
  <text x="696" y="125" font-family="Arial, Helvetica, sans-serif" font-size="18" font-weight="700" fill="#fbbf24">📊 Pression</text>
  <text x="690" y="158" font-family="Arial, Helvetica, sans-serif" font-size="30" font-weight="800" fill="#ffffff">{pressure} hPa</text>

  <!-- Carte Mise à jour -->
  <rect x="888" y="96" width="201" height="96" rx="15" fill="url(#card)" stroke="#334155" stroke-width="1.5"/>
  <text x="911" y="125" font-family="Arial, Helvetica, sans-serif" font-size="18" font-weight="700" fill="#fbbf24">🕘 Mise à jour</text>
  <text x="902" y="151" font-family="Arial, Helvetica, sans-serif" font-size="16" font-weight="800" fill="#ffffff">{svg_escape(badge_update_time)}</text>
  <text x="902" y="174" font-family="Arial, Helvetica, sans-serif" font-size="12" font-weight="500" fill="#bfdbfe">Mesure : {svg_escape(measure_time)}</text>
  <text x="902" y="188" font-family="Arial, Helvetica, sans-serif" font-size="12" font-weight="500" fill="#bfdbfe">Pluie : {precipitation} mm</text>

  <text x="28" y="222" font-family="Arial, Helvetica, sans-serif" font-size="13" font-weight="500" fill="#bfdbfe">
    Source : Open-Meteo (modèle, secteur Illzach), pas la station • QRZ sans iframe ni widget externe • station WeatherCloud F4MAJ
  </text>
</svg>
'''


def validate_weather(data: dict) -> None:
    """Do not replace a good badge with an empty or invalid source response."""
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("Invalid weather source response")
    current = data.get("current")
    if not isinstance(current, dict):
        raise ValueError("Missing current weather")
    measure_datetime(data)  # heure présente, lisible, fuseau connu
    for field in (
        "temperature_2m", "relative_humidity_2m", "apparent_temperature",
        "weather_code", "pressure_msl", "wind_speed_10m",
        "wind_direction_10m", "precipitation",
    ):
        value = current.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Missing or invalid weather field: {field}")
        if not math.isfinite(value):
            raise ValueError(f"Non-finite weather field: {field}")


def write_atomic(path: Path, content: str) -> None:
    """Écrit d'abord un fichier temporaire complet, puis le substitue."""
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=path.name + ".", suffix=".tmp", delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main() -> int:
    started = now_paris()
    print(f"Weather badge run started: {started:%d/%m/%Y %H:%M:%S %Z} (Europe/Paris)", flush=True)
    print(f"Source: {SOURCE_NAME} lat={LATITUDE} lon={LONGITUDE}", flush=True)

    old_content = OUTPUT_FILE.read_text(encoding="utf-8") if OUTPUT_FILE.is_file() else None
    previous = published_measure(old_content)
    print(f"Published measurement: {previous:%d/%m/%Y %H:%M}" if previous else "Published measurement: none", flush=True)

    try:
        data = fetch_weather()
        validate_weather(data)
        measure = measure_datetime(data)
        generated = now_paris()
        age = check_freshness(measure, generated, previous)
        svg = build_svg(data, generated)
        ET_check(svg)
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        log_error(f"Weather update failed: {reason}")
        if old_content is not None:
            print(f"Keeping existing weather badge unchanged: {OUTPUT_FILE}", flush=True)
            log_error("Badge météo NON actualisé : l'ancien badge reste publié tel quel.")
        else:
            print("No existing weather badge to keep; no error SVG written.", flush=True)
        write_summary([
            "### ❌ Badge météo non actualisé",
            f"- Raison : `{reason}`",
            f"- Ancien badge conservé : {'oui' if old_content is not None else 'aucun ancien badge'}",
            f"- Dernière mesure publiée : {previous:%d/%m/%Y %H:%M}" if previous else "- Dernière mesure publiée : inconnue",
        ])
        return 1

    age_min = int(age.total_seconds() // 60)
    print(f"Weather source time: {measure:%d/%m/%Y %H:%M %Z} (age {age_min} min)", flush=True)
    print(f"Badge generated time: {generated_time(generated)}", flush=True)
    if previous is not None and measure == previous:
        print("Same measurement as published one (source not refreshed yet); generation time updated.", flush=True)

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    if old_content == svg:
        print("No weather badge change.", flush=True)
    else:
        write_atomic(OUTPUT_FILE, svg)
        print(f"Weather badge updated: {OUTPUT_FILE}", flush=True)

    write_summary([
        "### ✅ Badge météo actualisé",
        f"- Source : {SOURCE_NAME}",
        f"- Mesure : {measure:%d/%m/%Y %H:%M} (âge {age_min} min)",
        f"- Génération : {generated_time(generated)} (heure française)",
    ])
    return 0


def ET_check(svg: str) -> None:
    """Vérifie que le SVG produit est un XML bien formé avant de l'écrire."""
    import xml.etree.ElementTree as ElementTree
    root = ElementTree.fromstring(svg.encode("utf-8"))
    if not root.tag.endswith("svg") or root.get("width") != "1200" or root.get("height") != "236":
        raise ValueError("Generated SVG has unexpected root or dimensions")


if __name__ == "__main__":
    raise SystemExit(main())


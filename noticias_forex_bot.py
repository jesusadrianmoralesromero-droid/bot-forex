#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bot de Telegram: Alertas de noticias Forex (ForexFactory JSON + fallback HTML)
Autor: ChatGPT (para Jesus Morales)
Descripción:
 - Envía todas las noches (7:00 PM California) la lista de noticias ROJAS y NARANJAS
   del día siguiente para las monedas: NZD, EUR, GBP, JPY, USD.
 - Envía alertas individuales 30 minutos antes de cada noticia (día en curso).
Requisitos:
 pip install requests beautifulsoup4 lxml python-telegram-bot==13.15 pytz schedule
Ejecución:
 python3 noticias_forex_bot.py
"""

import os
import time
import json
import math
import requests
import schedule
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from pytz import timezone, utc
from telegram import Bot

# =========================
# CONFIGURACIÓN
# =========================
TELEGRAM_TOKEN = "8468264656:AAFqjO1ei3542unZ_YAHcb6MGSheQRHVLOU"
CHAT_ID = 7704556522

# Zona horaria local del usuario (California)
LOCAL_TZ = timezone("America/Los_Angeles")

# Monedas a monitorear
WATCH_CURRENCIES = {"NZD", "EUR", "GBP", "JPY", "USD"}

# Impactos a monitorear
IMPACT_ALLOW = {"High", "Medium"}  # Alto (rojo), Medio (naranja)

# Minutos antes para alertar
ALERT_MINUTES_BEFORE = 30

# URL JSON de ForexFactory (esta semana) y fallback HTML por día
FF_JSON_URL = "https://cdn-nfs.faireconomy.media/ff_calendar_thisweek.json"
FF_HTML_URL = "https://www.forexfactory.com/calendar?day={date}"  # YYYY-MM-DD

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
                  "(KHTML, like Gecko) Version/18.6 Safari/605.1.15"
}

# =========================
# UTILIDADES
# =========================
def clean_text(s):
    return " ".join(s.split()) if s else ""

def pairs_affected(currency):
    """Sugerencia simple de pares afectados según la moneda."""
    mapping = {
        "USD": "EUR/USD, USD/JPY, GBP/USD, XAU/USD",
        "EUR": "EUR/USD, EUR/JPY, EUR/GBP",
        "GBP": "GBP/USD, EUR/GBP, GBP/JPY",
        "JPY": "USD/JPY, EUR/JPY, GBP/JPY",
        "NZD": "NZD/USD, NZD/JPY, EUR/NZD"
    }
    return mapping.get(currency, "Principales pares con " + currency)

def fmt_time(dt):
    return dt.strftime("%I:%M %p").lstrip("0")

def send_message(bot, text):
    bot.send_message(chat_id=CHAT_ID, text=text, parse_mode="HTML", disable_web_page_preview=True)

# =========================
# PARSEO DESDE JSON (preferido)
# =========================
def fetch_events_from_json(target_date):
    """
    Lee el feed JSON de ForexFactory con eventos de la semana y filtra por fecha.
    Devuelve lista de eventos con: time_local, time_utc, currency, impact, title, previous, forecast, actual
    """
    try:
        r = requests.get(FF_JSON_URL, headers=HEADERS, timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        return []

    events = []
    # El feed suele contener una lista de dicts con campos como:
    # 'title', 'country' o 'currency', 'impact', 'timestamp' (segundos), 'previous', 'forecast', 'actual'
    for ev in data:
        # Normalizar campos con múltiples nombres posibles
        currency = (ev.get("currency") or ev.get("country") or "").upper().strip()
        if not currency or len(currency) != 3:
            continue
        if currency not in WATCH_CURRENCIES:
            continue

        # Impact (puede venir como "High", "Medium", etc. o numérico)
        impact = ev.get("impact") or ev.get("impact_desc") or ""
        if isinstance(impact, (int, float)):
            # Mapear numérico a texto por si acaso
            # Suponemos: 1=low, 2=medium, 3=high (heurística)
            impact = {1: "Low", 2: "Medium", 3: "High"}.get(int(impact), "")
        impact = clean_text(str(impact))
        if "high" in impact.lower():
            impact = "High"
        elif "medium" in impact.lower():
            impact = "Medium"
        elif "low" in impact.lower():
            impact = "Low"
        else:
            impact = ""

        if impact not in IMPACT_ALLOW:
            continue

        title = clean_text(ev.get("title") or ev.get("event") or "")
        if not title:
            continue

        previous = clean_text(ev.get("previous") or ev.get("prev") or "")
        forecast = clean_text(ev.get("forecast") or ev.get("forc") or "")
        actual = clean_text(ev.get("actual") or "")

        # Timestamp (segundos desde epoch). Si no, intentar construir desde 'date' y 'time'
        ts = None
        if "timestamp" in ev and ev["timestamp"]:
            try:
                ts = int(ev["timestamp"])
            except Exception:
                ts = None

        if ts is None:
            # Intentar parsear date + time en UTC
            dt_str = ""
            if ev.get("date") and ev.get("time"):
                dt_str = f"{ev['date']} {ev['time']}"
                # Intentos de formato comunes
                for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p"):
                    try:
                        dt_naive = datetime.strptime(dt_str, fmt)
                        dt_utc = utc.localize(dt_naive)
                        ts = int(dt_utc.timestamp())
                        break
                    except Exception:
                        continue
        if ts is None:
            # No se pudo parsear
            continue

        dt_utc = datetime.fromtimestamp(ts, tz=utc)
        dt_local = dt_utc.astimezone(LOCAL_TZ)
        if dt_local.date() != target_date:
            continue

        events.append({
            "time_local": dt_local,
            "time_utc": dt_utc,
            "currency": currency,
            "impact": impact,
            "title": title,
            "previous": previous,
            "forecast": forecast,
            "actual": actual,
        })

    events.sort(key=lambda e: e["time_local"])
    return events

# =========================
# PARSEO FALLBACK HTML
# =========================
def parse_impact_html(td):
    title = ""
    span = td.find("span")
    if span and span.has_attr("title"):
        title = span["title"].strip()
    elif td.has_attr("title"):
        title = td["title"].strip()
    # Buscar por clase (algunas veces usan clases que contienen 'high'/'medium')
    cls = " ".join(td.get("class", [])).lower()
    if "high" in cls:
        return "High"
    if "medium" in cls:
        return "Medium"
    # Normalizar por title
    if "high" in title.lower():
        return "High"
    if "medium" in title.lower():
        return "Medium"
    return ""

def fetch_events_from_html(target_date):
    date_str = target_date.strftime("%Y-%m-%d")
    url = FF_HTML_URL.format(date=date_str)
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
    except Exception:
        return []

    soup = BeautifulSoup(r.text, "lxml")
    rows = soup.find_all("tr")
    events = []

    # Asumimos que las horas en HTML base están en UTC (antes de que JS las convierta).
    for tr in rows:
        tds = tr.find_all("td")
        if len(tds) < 6:
            continue

        time_td = tds[0]
        currency_td = tds[1]
        impact_td = tds[2]
        event_td = tds[3]

        currency = clean_text(currency_td.get_text())
        if not currency or len(currency) != 3:
            continue
        currency = currency.upper()
        if currency not in WATCH_CURRENCIES:
            continue

        impact = parse_impact_html(impact_td)
        if impact not in IMPACT_ALLOW:
            continue

        title = clean_text(event_td.get_text())
        if not title:
            continue

        # Actual/Forecast/Previous (heurística por posición)
        actual = clean_text(tds[-3].get_text()) if len(tds) >= 3 else ""
        forecast = clean_text(tds[-2].get_text()) if len(tds) >= 2 else ""
        previous = clean_text(tds[-1].get_text()) if len(tds) >= 1 else ""

        time_text = clean_text(time_td.get_text()).lower()
        if not time_text or "all day" in time_text:
            continue

        # Parse hora asumiendo UTC
        dt_utc = None
        for fmt in ("%Y-%m-%d %I:%M%p", "%Y-%m-%d %I%p"):
            try:
                dt_naive = datetime.strptime(f"{date_str} {time_text.replace(' ', '')}", fmt)
                dt_utc = utc.localize(dt_naive)
                break
            except Exception:
                continue
        if dt_utc is None:
            continue

        dt_local = dt_utc.astimezone(LOCAL_TZ)

        events.append({
            "time_local": dt_local,
            "time_utc": dt_utc,
            "currency": currency,
            "impact": impact,
            "title": title,
            "previous": previous,
            "forecast": forecast,
            "actual": actual,
        })

    events.sort(key=lambda e: e["time_local"])
    return events

def fetch_events_for_date(target_date_dt):
    """Intenta JSON y si falla recurre a HTML."""
    date_only = target_date_dt.date()
    evs = fetch_events_from_json(date_only)
    if not evs:
        evs = fetch_events_from_html(date_only)
    return evs

# =========================
# FORMATEO DE MENSAJES
# =========================
def make_nightly_summary(events, target_date):
    d = target_date.strftime("%m/%d/%Y")
    if not events:
        return f"📅 Noticias del día siguiente ({d})\nNinguna noticia relevante (alto o medio impacto) para NZD, EUR, GBP, JPY, USD."

    lines = [f"📅 <b>Noticias del día siguiente ({d})</b>"]
    for ev in events:
        lines.append(
            f"\n<b>{ev['currency']}</b> – {ev['title']}"
            f"\n🕒 {fmt_time(ev['time_local'])} (California)"
            f"\n📍 Impacto: {'Alto' if ev['impact']=='High' else 'Medio'}"
            f"\n📊 Forecast: {ev['forecast'] or '-'} | Previo: {ev['previous'] or '-'}"
        )
    return "\n".join(lines)

def make_pre_alert(ev):
    return (
        f"📢 <b>Noticia en {ALERT_MINUTES_BEFORE} min</b>\n"
        f"<b>{ev['currency']}</b> – {ev['title']}\n"
        f"🕒 Hora: {fmt_time(ev['time_local'])} (California)\n"
        f"📍 Impacto: {'Alto (rojo)' if ev['impact']=='High' else 'Medio (naranja)'}\n"
        f"📊 Forecast: {ev['forecast'] or '-'} | Previo: {ev['previous'] or '-'}\n"
        f"💱 Pares afectados: {pairs_affected(ev['currency'])}"
    )

# =========================
# LÓGICA PRINCIPAL
# =========================
bot = Bot(token=TELEGRAM_TOKEN)

# Memoria en proceso para evitar alertas duplicadas
_issued_alerts = set()  # claves: f"{date}-{currency}-{title}-{time_local:%H%M}-prealert"
_last_nightly_date = None

def job_nightly_summary():
    """Envía el resumen de noticias del día siguiente a las 7:00 PM California."""
    global _last_nightly_date
    now_local = datetime.now(LOCAL_TZ)
    target_date = (now_local + timedelta(days=1)).date()

    if _last_nightly_date == target_date:
        return

    events = fetch_events_for_date(datetime.combine(target_date, datetime.min.time()))
    msg = make_nightly_summary(events, datetime.combine(target_date, datetime.min.time()))
    send_message(bot, msg)
    _last_nightly_date = target_date

def job_pre_alerts():
    """Corre cada minuto: revisa las noticias del día y envía alerta 30 min antes."""
    now_local = datetime.now(LOCAL_TZ)
    target_date = now_local.date()

    events = fetch_events_for_date(datetime.combine(target_date, datetime.min.time()))
    if not events:
        return

    for ev in events:
        alert_time_local = ev["time_local"] - timedelta(minutes=ALERT_MINUTES_BEFORE)
        # Si está dentro del minuto actual, envía
        if alert_time_local <= now_local < alert_time_local + timedelta(minutes=1):
            key = f"{target_date}-{ev['currency']}-{ev['title']}-{ev['time_local'].strftime('%H%M')}-prealert"
            if key not in _issued_alerts:
                send_message(bot, make_pre_alert(ev))
                _issued_alerts.add(key)

def main():
    # Programación:
    schedule.every().day.at("19:00").do(job_nightly_summary)  # 7 PM
    schedule.every(1).minutes.do(job_pre_alerts)              # cada minuto

    send_message(bot, "🤖 Bot actualizado e iniciado. Resumen nocturno a las 7:00 PM y alertas 30 min antes de cada noticia (NZD, EUR, GBP, JPY, USD).")

    while True:
        try:
            schedule.run_pending()
        except Exception as e:
            try:
                send_message(bot, f"⚠️ Error en ejecución: {e}")
            except:
                pass
        time.sleep(1)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Сборка флоу Васи для n8n 2.47 (контракт n8n/01) -> n8n/exports/*.json. Запуск: python3 n8n/build_workflows.py

Флоу отдельные от остальных в n8n: имя «Vasya — …», id с префиксом vasya, webhook-пути vasya-*.
Credential в экспорте — только ссылка (id/имя Header Auth «Vasya — webhook token»), без значения токена.
Общие правила каждого флоу: Header Auth, проверка JSON/tool/аргументов в Code-узле, фиксированная
операция, ответ {request_id, ok, data, error} с HTTP-кодом, без stack trace; успешные выполнения
не сохраняются (в них были бы данные запроса).
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "exports"
CRED = {"httpHeaderAuth": {"id": "VasyaWebhookAuth", "name": "Vasya — webhook token"}}

# Общая часть Code-узла проверки: разбор контракта и функция ответа.
COMMON_JS = r"""
const req = $input.first().json.body;
const body = (req && typeof req === 'object' && !Array.isArray(req)) ? req : {};
const rid = (typeof body.request_id === 'string' && /^[A-Za-z0-9._:\/-]{1,64}$/.test(body.request_id))
  ? body.request_id : '';
function fail(status, code, message) {
  return [{ json: { valid: false, status,
    response: { request_id: rid, ok: false, data: null, error: { code, message } } } }];
}
function argsOf(allowed) {
  const a = body.arguments;
  if (a === undefined || a === null) return {};
  if (typeof a !== 'object' || Array.isArray(a)) return null;
  for (const k of Object.keys(a)) if (!allowed.includes(k)) return null;
  return a;
}
if (!rid) return fail(400, 'invalid_request', 'Нет корректного request_id');
"""

PING_JS = COMMON_JS + r"""
if (body.tool !== 'ping') return fail(400, 'invalid_tool', 'Неизвестный инструмент');
if (argsOf([]) === null) return fail(400, 'invalid_arguments', 'Параметры действия некорректны');
return [{ json: { valid: true, status: 200,
  response: { request_id: rid, ok: true, data: { pong: true, time: new Date().toISOString() }, error: null } } }];
"""

WEATHER_CHECK_JS = COMMON_JS + r"""
if (body.tool !== 'get_weather') return fail(400, 'invalid_tool', 'Неизвестный инструмент');
const a = argsOf(['day', 'latitude', 'longitude', 'place', 'timezone']);
if (a === null) return fail(400, 'invalid_arguments', 'Параметры действия некорректны');
const day = a.day === undefined ? 'today' : a.day;
const lat = a.latitude, lon = a.longitude;
const tz = a.timezone === undefined ? 'Europe/Moscow' : a.timezone;
const place = a.place === undefined ? '' : a.place;
if (!['today', 'tomorrow', 'week'].includes(day)
    || typeof lat !== 'number' || !(lat >= -90 && lat <= 90)
    || typeof lon !== 'number' || !(lon >= -180 && lon <= 180)
    || typeof tz !== 'string' || !/^[A-Za-z_]+\/[A-Za-z_]+$/.test(tz)
    || typeof place !== 'string' || place.length > 60)
  return fail(400, 'invalid_arguments', 'Параметры действия некорректны');
return [{ json: { valid: true, request_id: rid, day, latitude: lat, longitude: lon, timezone: tz, place } }];
"""

WEATHER_ANSWER_JS = r"""
// MET Norway locationforecast/2.0/compact: часовой ряд, затем 6-часовой. Время — UTC, сутки считаем в q.timezone.
const q = $('Проверка запроса').first().json;
const r = $input.first().json;
const SYMBOLS = {clearsky: 'ясно', fair: 'малооблачно', partlycloudy: 'переменная облачность',
  cloudy: 'пасмурно', fog: 'туман', lightrain: 'небольшой дождь', rain: 'дождь', heavyrain: 'сильный дождь',
  lightrainshowers: 'небольшой ливень', rainshowers: 'ливень', heavyrainshowers: 'сильный ливень',
  lightsleet: 'небольшой мокрый снег', sleet: 'мокрый снег', heavysleet: 'сильный мокрый снег',
  lightsleetshowers: 'небольшой мокрый снег', sleetshowers: 'мокрый снег', heavysleetshowers: 'сильный мокрый снег',
  lightsnow: 'небольшой снег', snow: 'снег', heavysnow: 'сильный снег',
  lightsnowshowers: 'небольшой снегопад', snowshowers: 'снегопад', heavysnowshowers: 'сильный снегопад'};
const describe = (code) => {
  if (typeof code !== 'string') return 'без описания';
  const base = code.replace(/_(day|night|polartwilight)$/, '');
  if (base.includes('thunder')) return 'гроза';
  return SYMBOLS[base] || 'без описания';
};
const err = (code, message, status) => [{ json: { status,
  response: { request_id: q.request_id, ok: false, data: null, error: { code, message } } } }];
const series = r && r.properties && Array.isArray(r.properties.timeseries) ? r.properties.timeseries : null;
if (r.error || !series || !series.length)
  return err('service_unavailable', 'Сервис погоды временно недоступен', 502);
const fmt = new Intl.DateTimeFormat('en-CA', { timeZone: q.timezone, year: 'numeric', month: '2-digit',
  day: '2-digit', hour: '2-digit', hourCycle: 'h23' });
const local = (iso) => {
  const p = Object.fromEntries(fmt.formatToParts(new Date(iso)).map((x) => [x.type, x.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, hour: Number(p.hour) };
};
const round = (v) => (typeof v === 'number' ? Math.round(v) : null);
const days = new Map();
for (let i = 0; i < series.length; i++) {
  const s = series[i], d = s.data || {}, t = d.instant && d.instant.details || {};
  const { date, hour } = local(s.time);
  if (!days.has(date)) days.set(date, { date, temps: [], precip: 0, symbol: null, dist: 99 });
  const day = days.get(date);
  if (typeof t.air_temperature === 'number') day.temps.push(t.air_temperature);
  const next = series[i + 1];
  const stepH = next ? (new Date(next.time) - new Date(s.time)) / 3600000 : 6;
  const block = stepH <= 1 ? d.next_1_hours : d.next_6_hours;
  if (block && block.details && typeof block.details.precipitation_amount === 'number')
    day.precip += block.details.precipitation_amount;
  const sym = (d.next_6_hours || d.next_1_hours || {}).summary;
  if (sym && Math.abs(hour - 12) < day.dist) { day.symbol = sym.symbol_code; day.dist = Math.abs(hour - 12); }
}
const summary = (day) => ({ date: day.date, t_min: round(Math.min(...day.temps)), t_max: round(Math.max(...day.temps)),
  precipitation_mm: Math.round(day.precip * 10) / 10, description: describe(day.symbol) });
const all = [...days.values()].filter((d) => d.temps.length);
const data = { place: q.place, timezone: q.timezone, source: 'MET Norway (api.met.no)' };
if (q.day === 'week') {
  data.days = all.slice(0, 7).map(summary);
} else {
  if (q.day === 'today') {
    const s = series[0], t = s.data.instant.details, n1 = s.data.next_1_hours || {};
    data.now = { time: s.time, temperature: round(t.air_temperature), wind_ms: round(t.wind_speed),
      humidity: round(t.relative_humidity), description: describe(n1.summary && n1.summary.symbol_code),
      precipitation_mm_next_hour: n1.details ? n1.details.precipitation_amount : null };
  }
  const day = all[q.day === 'today' ? 0 : 1];
  if (!day) return err('service_unavailable', 'Нет прогноза на этот день', 502);
  data.day = summary(day);
}
return [{ json: { status: 200, response: { request_id: q.request_id, ok: true, data, error: null } } }];
"""


def webhook(path: str, hook_id: str) -> dict:
    return {"parameters": {"httpMethod": "POST", "path": path, "authentication": "headerAuth",
                           "responseMode": "responseNode", "options": {}},
            "type": "n8n-nodes-base.webhook", "typeVersion": 2.2, "position": [0, 0],
            "id": f"{hook_id}-webhook", "name": "Webhook", "webhookId": hook_id, "credentials": CRED}


def code(name: str, js: str, x: int, y: int = 0) -> dict:
    return {"parameters": {"jsCode": js.strip()}, "type": "n8n-nodes-base.code", "typeVersion": 2,
            "position": [x, y], "id": f"{name}-id".replace(" ", "-"), "name": name}


def respond(x: int, y: int = 0) -> dict:
    return {"parameters": {"respondWith": "json", "responseBody": "={{ $json.response }}",
                           "options": {"responseCode": "={{ $json.status }}"}},
            "type": "n8n-nodes-base.respondToWebhook", "typeVersion": 1.5, "position": [x, y],
            "id": "respond-id", "name": "Ответ"}


def link(*names: str) -> dict:
    return {a: {"main": [[{"node": b, "type": "main", "index": 0}]]} for a, b in zip(names, names[1:])}


def workflow(wid: str, name: str, nodes: list[dict], connections: dict) -> dict:
    return {"id": wid, "name": name, "active": False, "nodes": nodes, "connections": connections,
            "settings": {"executionOrder": "v1", "saveDataSuccessExecution": "none",
                         "saveManualExecutions": False, "callerPolicy": "workflowsFromSameOwner"},
            "pinData": {}, "meta": {"vasya": True}}


def ping() -> dict:
    nodes = [webhook("vasya-ping", "9b0e2f4c-7a51-4d3e-9c1a-0f1a2b3c4d01"),
             code("Проверка и ответ", PING_JS, 220), respond(440)]
    return workflow("vasyaPingFlow001", "Vasya — ping (проверка контракта)", nodes,
                    link("Webhook", "Проверка и ответ", "Ответ"))


def weather() -> dict:
    check = code("Проверка запроса", WEATHER_CHECK_JS, 220)
    cond = {"parameters": {"conditions": {
                "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
                "conditions": [{"id": "valid-cond", "leftValue": "={{ $json.valid }}", "rightValue": True,
                                "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
                "combinator": "and"}, "options": {}},
            "type": "n8n-nodes-base.if", "typeVersion": 2.2, "position": [440, 0], "id": "if-id",
            "name": "Запрос верный?"}
    http = {"parameters": {
                # MET Norway: без ключа; условия — опознаваемый User-Agent и координаты ≤ 4 знаков
                "url": "https://api.met.no/weatherapi/locationforecast/2.0/compact", "sendQuery": True,
                "queryParameters": {"parameters": [
                    {"name": "lat", "value": "={{ Number($json.latitude.toFixed(4)) }}"},
                    {"name": "lon", "value": "={{ Number($json.longitude.toFixed(4)) }}"}]},
                "sendHeaders": True,
                "headerParameters": {"parameters": [
                    {"name": "User-Agent", "value": "vasya-home-robot/1.0 (personal non-commercial voice assistant)"}]},
                "options": {"timeout": 6000, "redirect": {"redirect": {"followRedirects": False}}}},
            "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [660, -100],
            "id": "http-id", "name": "MET Norway", "onError": "continueRegularOutput"}
    answer = code("Сборка ответа", WEATHER_ANSWER_JS, 880, -100)
    nodes = [webhook("vasya-weather", "4f8d1c2a-6b3e-4a9f-8e7d-0f1a2b3c4d02"), check, cond, http, answer,
             respond(1100)]
    conns = link("Webhook", "Проверка запроса", "Запрос верный?")
    conns["Запрос верный?"] = {"main": [[{"node": "MET Norway", "type": "main", "index": 0}],
                                        [{"node": "Ответ", "type": "main", "index": 0}]]}
    conns.update(link("MET Norway", "Сборка ответа", "Ответ"))
    return workflow("vasyaWeatherFl01", "Vasya — погода", nodes, conns)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for wf, fname in ((ping(), "vasya-ping.json"), (weather(), "vasya-weather.json")):
        (OUT / fname).write_text(json.dumps(wf, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(OUT / fname)


if __name__ == "__main__":
    main()

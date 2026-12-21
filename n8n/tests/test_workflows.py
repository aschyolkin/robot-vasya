"""Проверка экспорта флоу Васи (n8n/01): структура, auth, отсутствие секретов, логика Code-узлов.

Code-узлы исполняются в node.js с заглушками $input/$ (если node есть). Запуск из ~/robot:
    python3 -m unittest discover -s n8n/tests -t .
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

EXPORTS = Path(__file__).resolve().parents[1] / "exports"
NODE = shutil.which("node")

HARNESS = r"""
const [code, input, refs] = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const $input = { first: () => ({ json: input }) };
const $ = (name) => ({ first: () => ({ json: refs[name] }) });
const fn = new Function('$input', '$', code);
process.stdout.write(JSON.stringify(fn($input, $)));
"""


def load(name: str) -> dict:
    return json.loads((EXPORTS / name).read_text(encoding="utf-8"))


def node(wf: dict, name: str) -> dict:
    return next(n for n in wf["nodes"] if n["name"] == name)


def run_js(code: str, input_json: dict, refs: dict | None = None) -> dict:
    out = subprocess.run([NODE, "-e", HARNESS], input=json.dumps([code, input_json, refs or {}]),
                         capture_output=True, text=True, timeout=10, check=True)
    return json.loads(out.stdout)[0]["json"]


class ExportTest(unittest.TestCase):
    def test_structure_and_no_secrets(self) -> None:
        files = sorted(EXPORTS.glob("*.json"))
        self.assertEqual([f.name for f in files], ["vasya-ping.json", "vasya-weather.json"])
        for f in files:
            wf = json.loads(f.read_text(encoding="utf-8"))
            self.assertTrue(wf["name"].startswith("Vasya — "))
            self.assertTrue(wf["id"].startswith("vasya"))
            self.assertFalse(wf["active"])
            self.assertEqual(wf["settings"]["saveDataSuccessExecution"], "none")
            hook = node(wf, "Webhook")["parameters"]
            self.assertEqual(hook["authentication"], "headerAuth")      # webhook только с токеном
            self.assertEqual(hook["responseMode"], "responseNode")
            self.assertTrue(hook["path"].startswith("vasya-"))
            types = {n["type"] for n in wf["nodes"]}
            self.assertFalse(types & {"n8n-nodes-base.executeCommand", "n8n-nodes-base.ssh"})
            text = f.read_text(encoding="utf-8")
            for bad in ("Bearer", "sk-", "password", "\"data\": {"):
                self.assertNotIn(bad, text)
            for n in wf["nodes"]:          # credentials — только ссылки id/name
                for cred in n.get("credentials", {}).values():
                    self.assertEqual(set(cred), {"id", "name"})

    def test_weather_url_fixed(self) -> None:
        http = node(load("vasya-weather.json"), "MET Norway")["parameters"]
        self.assertEqual(http["url"], "https://api.met.no/weatherapi/locationforecast/2.0/compact")  # без выражений
        self.assertIn("User-Agent", json.dumps(http["headerParameters"]))
        self.assertFalse(http["options"]["redirect"]["redirect"]["followRedirects"])


@unittest.skipUnless(NODE, "node.js не найден — логика Code-узлов не проверена")
class CodeNodeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ping = node(load("vasya-ping.json"), "Проверка и ответ")["parameters"]["jsCode"]
        wf = load("vasya-weather.json")
        self.check = node(wf, "Проверка запроса")["parameters"]["jsCode"]
        self.answer = node(wf, "Сборка ответа")["parameters"]["jsCode"]

    def body(self, **kw) -> dict:
        return {"body": kw, "headers": {}}

    def test_ping(self) -> None:
        r = run_js(self.ping, self.body(request_id="r-1", tool="ping", arguments={}))
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["response"]["request_id"], "r-1")
        self.assertTrue(r["response"]["data"]["pong"])
        for body, code in ((dict(tool="ping"), "invalid_request"),
                           (dict(request_id="r-2", tool="rm -rf"), "invalid_tool"),
                           (dict(request_id="r-3", tool="ping", arguments={"url": "http://x"}),
                            "invalid_arguments"),
                           (dict(request_id="r 4", tool="ping"), "invalid_request")):
            r = run_js(self.ping, self.body(**body))
            self.assertEqual((r["status"], r["response"]["ok"], r["response"]["error"]["code"]),
                             (400, False, code))
        r = run_js(self.ping, {"body": "строка"})
        self.assertEqual(r["response"]["error"]["code"], "invalid_request")

    def test_weather_check(self) -> None:
        ok = dict(request_id="w-1", tool="get_weather",
                  arguments={"day": "week", "latitude": 55.75, "longitude": 37.62, "place": "Дом",
                             "timezone": "Europe/Moscow"})
        r = run_js(self.check, self.body(**ok))
        self.assertTrue(r["valid"])
        self.assertEqual((r["day"], r["latitude"]), ("week", 55.75))
        bad_args = [{"day": "yesterday"}, {"latitude": 91, "longitude": 0},
                    {"latitude": "55", "longitude": 37}, {"latitude": 1, "longitude": 1, "url": "http://evil"},
                    {"latitude": 1, "longitude": 1, "timezone": "../etc"}]
        for args in bad_args:
            r = run_js(self.check, self.body(request_id="w-2", tool="get_weather", arguments=args))
            self.assertFalse(r["valid"], args)
            self.assertEqual(r["response"]["error"]["code"], "invalid_arguments")
        r = run_js(self.check, self.body(request_id="w-3", tool="ping", arguments={}))
        self.assertEqual(r["response"]["error"]["code"], "invalid_tool")

    def test_weather_answer(self) -> None:
        q = {"request_id": "w-1", "day": "today", "place": "Дом", "timezone": "Europe/Moscow"}

        def entry(t, temp, n1=None, n6=None, sym="cloudy"):
            d = {"instant": {"details": {"air_temperature": temp, "wind_speed": 4.2, "relative_humidity": 80}}}
            if n1 is not None:
                d["next_1_hours"] = {"summary": {"symbol_code": sym}, "details": {"precipitation_amount": n1}}
            if n6 is not None:
                d["next_6_hours"] = {"summary": {"symbol_code": sym}, "details": {"precipitation_amount": n6}}
            return {"time": t, "data": d}
        api = {"properties": {"timeseries": [
            entry("2026-11-10T09:00:00Z", 3.6, n1=0.3, n6=0.9, sym="lightrain"),   # 12:00 МСК
            entry("2026-11-10T10:00:00Z", 4.4, n1=0.1, n6=0.5, sym="lightrain"),   # дальше шаг 6 ч
            entry("2026-11-10T16:00:00Z", 0.2, n6=1.0),                             # 19:00 МСК
            entry("2026-11-11T09:00:00Z", 2.1, n6=0.0),                             # завтра 12:00
            entry("2026-11-11T21:00:00Z", -1.6, n6=0.0, sym="clearsky_night"),      # 00:00 12-го
        ]}}
        r = run_js(self.answer, api, {"Проверка запроса": q})
        d = r["response"]["data"]
        self.assertEqual((r["status"], d["now"]["temperature"], d["now"]["description"]),
                         (200, 4, "небольшой дождь"))
        self.assertEqual(d["day"], {"date": "2026-11-10", "t_min": 0, "t_max": 4,
                                    "precipitation_mm": 1.8, "description": "небольшой дождь"})
        r = run_js(self.answer, api, {"Проверка запроса": dict(q, day="tomorrow")})
        self.assertNotIn("now", r["response"]["data"])
        self.assertEqual(r["response"]["data"]["day"]["description"], "пасмурно")
        r = run_js(self.answer, api, {"Проверка запроса": dict(q, day="week")})
        self.assertEqual([x["date"] for x in r["response"]["data"]["days"]],
                         ["2026-11-10", "2026-11-11", "2026-11-12"])
        self.assertEqual(r["response"]["data"]["days"][2]["description"], "ясно")
        r = run_js(self.answer, {"error": {"message": "timeout"}}, {"Проверка запроса": q})
        self.assertEqual((r["status"], r["response"]["error"]["code"]), (502, "service_unavailable"))

if __name__ == "__main__":
    unittest.main()

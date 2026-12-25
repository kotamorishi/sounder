"""HTTP サーバのテスト。実際にポートを開いて叩く。音は出さない。"""

import base64
import gzip
import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# 本物の Qwen3-TTS が動いていても触らない（誰も待ち受けていないポートへ向ける）
os.environ["SOUNDER_TTS_URL"] = "http://127.0.0.1:9"
os.environ["SOUNDER_AIVIS_URL"] = "http://127.0.0.1:9"
os.environ["SOUNDER_MANAGE_TTS"] = "0"
os.environ["SOUNDER_WEATHER_APP"] = "/nonexistent/SounderWeather"
os.environ["SOUNDER_AIRPLAY_PYTHON"] = "/nonexistent/python"

from sounder import server as server_mod  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FAKE_AFPLAY = "#!/bin/sh\nprintf 'afplay %s\\n' \"$*\" >> \"{log}\"\nexit 0\n"
FAKE_SAY = (
    "#!/bin/sh\n"
    "printf 'say %s\\n' \"$*\" >> \"{log}\"\n"
    "prev=\"\"\n"
    "for a in \"$@\"; do\n"
    "  if [ \"$prev\" = \"-o\" ]; then printf 'dummy' > \"$a\"; fi\n"
    "  prev=\"$a\"\n"
    "done\n"
    "if [ \"$1\" = \"-v\" ] && [ \"$2\" = \"?\" ]; then\n"
    "  printf 'Kyoko (Japanese (Japan)) ja_JP    # hi\\n'\n"
    "  printf 'Alex                en_US    # hello\\n'\n"
    "fi\n"
    "exit 0\n"
)


def make_app(home: Path, token=None, *, voice="Kyoko (Japanese (Japan))"):
    """内蔵サウンドは本物を symlink して使い回す（毎回合成すると遅いため）。"""
    (home / "sounds").mkdir(parents=True, exist_ok=True)
    (home / "data").mkdir(parents=True, exist_ok=True)
    os.symlink(ROOT / "sounds" / "builtin", home / "sounds" / "builtin")
    (home / "data" / "config.json").write_text(json.dumps({
        "version": 1, "settings": {"default_voice": voice}, "schedules": [],
    }), "utf-8")
    app = server_mod.App(home, token)
    calls = home / "calls.log"
    for name, body in (("afplay", FAKE_AFPLAY), ("say", FAKE_SAY)):
        path = home / name
        path.write_text(body.format(log=calls))
        path.chmod(0o755)
        setattr(app.player, name, str(path))
    return app, calls


class ServerCase(unittest.TestCase):
    """1 ケースごとにサーバを立てる（状態が混ざらないように）。"""

    token = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.app, self.calls = make_app(self.home, self.token)
        self.httpd = server_mod.make_server(self.app, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.thread.join(timeout=3)
        self.httpd.server_close()
        self.app.player.stop()
        self.tmp.cleanup()

    # --- HTTP の道具 ------------------------------------------------------

    def req(self, method, path, body=None, headers=None, raw=None):
        url = self.base + path
        data = raw if raw is not None else (
            json.dumps(body).encode() if body is not None else None)
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        if self.token:
            h.setdefault("X-Sounder-Token", self.token)
        r = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=10) as res:
                raw_body = res.read()
                return res.status, (json.loads(raw_body) if raw_body and
                                    "json" in res.headers.get("Content-Type", "") else raw_body), res
        except urllib.error.HTTPError as e:
            raw_body = e.read()
            try:
                return e.code, json.loads(raw_body), e
            except (json.JSONDecodeError, UnicodeDecodeError):
                return e.code, raw_body, e

    def ok(self, method, path, body=None, **kw):
        code, data, _res = self.req(method, path, body, **kw)
        self.assertIn(code, (200, 201), data)
        return data

    def err(self, method, path, body=None, expect=400, **kw):
        code, data, _res = self.req(method, path, body, **kw)
        self.assertEqual(code, expect, data)
        return data

    def wait_calls(self, n, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            if self.calls.exists() and len(self.calls.read_text().splitlines()) >= n:
                break
            time.sleep(0.02)
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def sample(self, **kw):
        base = {
            "name": "お出かけ", "kind": "weekly", "time": "08:15", "days": [0, 1, 2, 3, 4],
            "lead_times": [10], "action": {"type": "sound", "sound": "builtin:doorbell"},
            "lead_action": {"sound": "builtin:ding"},
        }
        base.update(kw)
        return base


class TestStatic(ServerCase):
    def test_serves_the_app(self):
        code, body, res = self.req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"sounder", body)
        self.assertTrue(res.headers["Content-Type"].startswith("text/html"))
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        self.assertEqual(res.headers["X-Content-Type-Options"], "nosniff")

    def test_serves_icons_and_manifest(self):
        for path, ctype in (("/icon-180.png", "image/png"),
                            ("/icon-512.png", "image/png"),
                            ("/manifest.webmanifest", "application/manifest+json")):
            code, body, res = self.req("GET", path)
            self.assertEqual(code, 200, path)
            self.assertEqual(res.headers["Content-Type"], ctype, path)
            self.assertTrue(body)

    def test_serves_css_and_js(self):
        for path, ctype in (("/style.css", "text/css"), ("/app.js", "javascript"),
                            ("/lib.js", "javascript")):
            code, _b, res = self.req("GET", path)
            self.assertEqual(code, 200, path)
            self.assertIn(ctype, res.headers["Content-Type"])

    def test_unknown_file_type_is_served_as_bytes(self):
        odd = self.app.web_dir / "_test_file.zzz"
        odd.write_bytes(b"\x00binary")
        try:
            code, body, res = self.req("GET", "/_test_file.zzz")
        finally:
            odd.unlink()
        self.assertEqual(code, 200)
        self.assertEqual(res.headers["Content-Type"], "application/octet-stream")
        self.assertEqual(body, b"\x00binary")

    def test_head_request(self):
        code, body, _res = self.req("HEAD", "/")
        self.assertEqual(code, 200)
        self.assertEqual(body, b"")

    def test_missing_page(self):
        self.err("GET", "/nope.html", expect=404)

    def test_directory_traversal_is_blocked(self):
        self.err("GET", "/%2e%2e/sounder/server.py", expect=403)

    def test_post_to_static_path_is_not_found(self):
        self.err("POST", "/index.html", {}, expect=404)

    def test_bundled_fonts_are_served_with_a_long_cache(self):
        for w in ("Light", "Regular", "Medium", "Bold"):
            code, body, res = self.req("GET", f"/fonts/MPLUSRounded1c-{w}.woff2")
            self.assertEqual(code, 200, w)
            self.assertEqual(res.headers["Content-Type"], "font/woff2")
            self.assertEqual(res.headers["Cache-Control"], "public, max-age=31536000, immutable")
            self.assertEqual(body[:4], b"wOF2")
            self.assertEqual(int(res.headers["Content-Length"]), len(body))

    def test_font_license_is_served(self):
        code, body, res = self.req("GET", "/fonts/OFL.txt")
        self.assertEqual(code, 200)
        self.assertTrue(res.headers["Content-Type"].startswith("text/plain"))
        self.assertIn(b"SIL Open Font License", body)

    def test_other_font_types_are_known(self):
        for suffix, ctype in ((".woff", "font/woff"), (".ttf", "font/ttf")):
            self.assertEqual(server_mod.EXTRA_TYPES[suffix], ctype)

    def test_only_fonts_get_the_long_cache(self):
        for path, cache in (("/", "no-store"), ("/icon-180.png", "no-store"),
                            ("/style.css", "private, no-cache"), ("/app.js", "private, no-cache"),
                            ("/lib.js", "private, no-cache"), ("/fonts/../style.css", "private, no-cache")):
            code, _b, res = self.req("GET", path)
            self.assertEqual(code, 200, path)
            self.assertEqual(res.headers["Cache-Control"], cache, path)

    def test_unchanged_files_are_not_sent_again(self):
        for path in ("/app.js", "/style.css", "/api/sounds"):
            _c, _b, res = self.req("GET", path)
            etag = res.headers["ETag"]
            code, body, again = self.req("GET", path, headers={"If-None-Match": etag})
            self.assertEqual((code, body, again.headers["ETag"]), (304, b"", etag), path)
            code, body, _r = self.req("GET", path, headers={"If-None-Match": 'W/"old"'})
            self.assertEqual(code, 200, path)
            self.assertTrue(body)

    def test_not_modified_keeps_the_connection_usable(self):
        conn = HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", "/app.js")
        r = conn.getresponse()
        r.read()
        conn.request("GET", "/app.js", headers={"If-None-Match": r.headers["ETag"]})
        r = conn.getresponse()
        self.assertEqual((r.status, r.read()), (304, b""))
        conn.request("GET", "/api/now")
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        self.assertIn("next_events", json.loads(r.read()))

    def test_large_text_is_compressed_when_accepted(self):
        for path in ("/", "/app.js", "/api/state"):
            _c, plain, res = self.req("GET", path)
            self.assertIsNone(res.headers["Content-Encoding"], path)
            r = urllib.request.Request(self.base + path, headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(r, timeout=10) as res:
                packed = res.read()
                self.assertEqual(res.headers["Content-Encoding"], "gzip", path)
                self.assertEqual(int(res.headers["Content-Length"]), len(packed))
            if path != "/api/state":   # state は時刻が入るので、中身は比べない
                self.assertEqual(gzip.decompress(packed), plain)
            else:
                self.assertIn("settings", json.loads(gzip.decompress(packed)))
        # 圧縮済みのフォントはそのまま送る
        _c, _b, res = self.req("GET", "/fonts/MPLUSRounded1c-Bold.woff2", headers={"Accept-Encoding": "gzip"})
        self.assertIsNone(res.headers["Content-Encoding"])

    def test_missing_font(self):
        self.err("GET", "/fonts/nope.woff2", expect=404)


class TestState(ServerCase):
    def test_state_has_everything_the_ui_needs(self):
        d = self.ok("GET", "/api/state")
        for key in ("now", "settings", "schedules", "voices",
                    "next_events", "log", "playing", "started_at", "builtin_labels"):
            self.assertIn(key, d)
        self.assertEqual(d["schedules"], [])
        self.assertNotIn("sounds", d)   # 大きいので /api/sounds で別に配る
        self.assertTrue(self.ok("GET", "/api/sounds")["sounds"]["builtin"])
        self.assertEqual([v["name"] for v in d["voices"]][0], "Kyoko (Japanese (Japan))")

    def test_now_is_small_and_live(self):
        d = self.ok("GET", "/api/now")
        self.assertEqual(sorted(d), ["log", "next_events", "now", "playing"])

    def test_log_endpoint_respects_limit(self):
        for i in range(5):
            self.app.log("info", f"m{i}")
        self.assertEqual(len(self.ok("GET", "/api/log?limit=2")["log"]), 2)
        self.assertGreaterEqual(len(self.ok("GET", "/api/log")["log"]), 5)

    def test_unknown_api(self):
        self.err("GET", "/api/nope", expect=404)
        self.err("POST", "/api/nope", {}, expect=404)


class TestSchedules(ServerCase):
    def test_create_read_update_delete(self):
        created = self.ok("POST", "/api/schedules", self.sample())["schedule"]
        sid = created["id"]
        self.assertEqual(created["summary"], "平日 08:15（10分前に予告）")
        self.assertTrue(created["next_at"])

        listed = self.ok("GET", "/api/schedules")["schedules"]
        self.assertEqual([s["id"] for s in listed], [sid])
        self.assertEqual(self.ok("GET", f"/api/schedules/{sid}")["schedule"]["name"], "お出かけ")

        updated = self.ok("PUT", f"/api/schedules/{sid}",
                          self.sample(name="名前を変えた", time="09:00"))["schedule"]
        self.assertEqual(updated["name"], "名前を変えた")
        self.assertEqual(updated["id"], sid)

        patched = self.ok("PATCH", f"/api/schedules/{sid}", {"enabled": False})["schedule"]
        self.assertFalse(patched["enabled"])
        self.assertIsNone(patched["next_at"])

        self.ok("DELETE", f"/api/schedules/{sid}")
        self.assertEqual(self.ok("GET", "/api/schedules")["schedules"], [])

    def test_monthly_and_yearly(self):
        m = self.ok("POST", "/api/schedules", self.sample(
            kind="monthly", day_of_month="last", days=None))["schedule"]
        self.assertEqual(m["summary"], "毎月末 08:15（10分前に予告）")
        y = self.ok("POST", "/api/schedules", self.sample(
            kind="yearly", month=1, day_of_month=1, days=None, lead_times=[]))["schedule"]
        self.assertEqual(y["summary"], "毎年1月1日 08:15")

    def test_missing_schedule(self):
        self.err("GET", "/api/schedules/nope", expect=404)
        self.err("PUT", "/api/schedules/nope", self.sample(), expect=404)
        self.err("PATCH", "/api/schedules/nope", {"enabled": False}, expect=404)
        self.err("DELETE", "/api/schedules/nope", expect=404)
        self.err("POST", "/api/schedules/nope/test", {}, expect=404)

    def test_validation_errors_come_back_as_messages(self):
        self.assertIn("時刻", self.err("POST", "/api/schedules", self.sample(time="99:99"))["error"])
        self.assertIn("名前", self.err("POST", "/api/schedules", self.sample(name=" "))["error"])
        self.assertIn("サウンド", self.err("POST", "/api/schedules",
                                       self.sample(action={"type": "sound", "sound": "builtin:nope"}))["error"])

    def test_bad_json_and_non_object(self):
        self.err("POST", "/api/schedules", raw=b"{not json")
        self.err("POST", "/api/schedules", raw=b"[1,2]")

    def test_empty_body_is_treated_as_empty_object(self):
        self.err("POST", "/api/schedules", raw=b"")

    def test_test_endpoint_plays_main_and_lead(self):
        sid = self.ok("POST", "/api/schedules", self.sample())["schedule"]["id"]
        self.ok("POST", f"/api/schedules/{sid}/test", {})
        self.assertIn("doorbell.wav", "\n".join(self.wait_calls(1)))
        self.calls.unlink()
        self.ok("POST", f"/api/schedules/{sid}/test", {"which": "lead"})
        self.assertIn("ding.wav", "\n".join(self.wait_calls(1)))

    def test_test_plays_a_calendar_item_from_the_banner(self):
        """次の予定の帯の再生ボタンは、カレンダー連携の予定（保存していない）も鳴らせる"""
        start = (datetime.now() + timedelta(hours=2)).astimezone().isoformat(timespec="seconds")
        (self.home / "data" / "calendar.json").write_text(json.dumps({
            "status": "authorized", "calendars": [{"id": "fam", "title": "Family"}],
            "events": [{"id": "e1", "calendar_id": "fam", "title": "NBS", "all_day": False,
                        "start": start, "end": start}]}))
        self.ok("PATCH", "/api/settings", {"calendar": {"enabled": True, "calendars": ["fam"],
                                                        "sound": "builtin:ding"}})
        nxt = self.ok("GET", "/api/state")["next_events"][0]
        self.assertEqual(nxt["name"], "NBS")
        self.ok("POST", f"/api/schedules/{nxt['schedule_id']}/test", {})
        # say -v ?（声の一覧）・say -o（読み上げを作る）・afplay（音）・afplay（読み上げ）
        calls = "\n".join(self.wait_calls(4))
        self.assertIn("ding.wav", calls)
        self.assertIn("NBS starts in 10 minutes.", calls)

    def test_speak_reports_when_it_has_really_played(self):
        r = self.ok("POST", "/api/speak", {"text": "ご飯ができました"})
        jid = r["job"]["id"]
        self.assertIn("system", r)
        end = time.time() + 5
        while time.time() < end:
            job = self.ok("GET", f"/api/jobs/{jid}")["job"]
            if job["state"] == "done":
                break
            time.sleep(0.05)
        self.assertEqual(job["state"], "done")
        self.assertEqual(self.ok("GET", "/api/jobs?kind=speak")["jobs"][0]["id"], jid)
        self.err("POST", "/api/speak", {"text": "  "})
        self.err("POST", "/api/speak", {"text": "あ" * 501})
        self.err("GET", "/api/jobs/nope", expect=404)

    def test_ai_keys_are_not_sent_to_the_browser(self):
        r = self.ok("PATCH", "/api/settings", {"ai": {"provider": "anthropic", "claude_api_key": "sk-ant-secret"}})
        self.assertNotIn("sk-ant-secret", json.dumps(r))
        self.assertTrue(r["settings"]["ai"]["claude_api_key_set"])
        state = self.ok("GET", "/api/state")
        self.assertNotIn("sk-ant-secret", json.dumps(state))

    def test_ai_schedule_draft_is_validated_not_saved(self):
        from sounder import ai as ai_mod
        from tests.test_claudetasks import FakeClaude, SCHEDULE, text_reply
        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeClaude)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        old = ai_mod.CLAUDE_URL
        ai_mod.CLAUDE_URL = f"http://127.0.0.1:{srv.server_address[1]}/v1"
        self.addCleanup(setattr, ai_mod, "CLAUDE_URL", old)
        self.err("POST", "/api/ai/schedule", {"text": "ゴミ出し"})          # Claude を選んでいない
        self.ok("PATCH", "/api/settings", {"ai": {"enabled": True, "provider": "anthropic",
                                                  "claude_api_key": "sk-ant-x"}})
        FakeClaude.replies = [text_reply(SCHEDULE)]
        draft = self.ok("POST", "/api/ai/schedule", {"text": "毎週火金の7時半にゴミ出し"})["draft"]
        self.assertEqual((draft["kind"], draft["days"]), ("weekly", [1, 4]))
        self.assertNotIn("id", draft)
        self.assertEqual(self.ok("GET", "/api/schedules")["schedules"], [])   # まだ保存しない
        FakeClaude.replies = [text_reply({**SCHEDULE, "time": "25:99"})]     # 決まりに合わない答えは弾く
        self.err("POST", "/api/ai/schedule", {"text": "x"})

    def test_ai_notice_apply(self):
        from sounder import daysoff
        self.addCleanup(daysoff.EXTRA_CLOSURES.clear)
        day = (date.today() + timedelta(days=10)).isoformat()
        r = self.ok("POST", "/api/ai/notice/apply", {"items": [
            {"title": "写真撮影", "date": day, "time": "", "remind_time": "07:15", "kind": "event", "note": "白いシャツ"},
            {"title": "臨時の休み", "date": day, "kind": "no_school"}]})
        self.assertEqual(len(r["added"]), 2)
        (s,) = self.ok("GET", "/api/schedules")["schedules"]
        self.assertEqual((s["kind"], s["date"], s["time"]), ("once", day, "07:15"))
        self.assertEqual(s["action"]["text"], "今日は写真撮影です。白いシャツ。")
        self.assertEqual(daysoff.reason("tdsb_elementary", date.fromisoformat(day)), "臨時休校（臨時の休み）")

    def test_test_falls_back_to_main_without_lead(self):
        sid = self.ok("POST", "/api/schedules",
                      self.sample(lead_times=[]))["schedule"]["id"]
        self.ok("POST", f"/api/schedules/{sid}/test", {"which": "lead"})
        self.assertIn("doorbell.wav", "\n".join(self.wait_calls(1)))

    def test_too_many_schedules(self):
        for i in range(200):
            self.app.store.add(self.sample(name=f"s{i}"))
        self.assertIn("200", self.err("POST", "/api/schedules", self.sample())["error"])


class TestCalendar(ServerCase):
    def test_returns_seven_days_with_events(self):
        self.ok("POST", "/api/schedules", self.sample(days=[0, 1, 2, 3, 4, 5, 6]))
        d = self.ok("GET", "/api/calendar?start=2026-09-21&days=7")
        self.assertEqual(d["start"], "2026-09-21")
        self.assertEqual(len(d["days"]), 7)
        first = d["days"][0]
        self.assertEqual(first["weekday"], 0)
        self.assertEqual([e["time"] for e in first["events"]], ["08:05", "08:15"])
        self.assertEqual(first["events"][0]["tag"], "lead")
        self.assertEqual(first["events"][0]["sound"], "builtin:ding")
        self.assertEqual(first["events"][1]["sound"], "builtin:doorbell")

    def test_defaults_to_today_and_clamps_days(self):
        d = self.ok("GET", "/api/calendar")
        self.assertEqual(d["start"], date.today().isoformat())
        self.assertEqual(len(d["days"]), 7)
        self.assertEqual(len(self.ok("GET", "/api/calendar?days=99")["days"]), 31)
        self.assertEqual(len(self.ok("GET", "/api/calendar?days=0")["days"]), 1)
        self.assertEqual(len(self.ok("GET", "/api/calendar?days=")["days"]), 7)

    def test_bad_start(self):
        self.assertIn("YYYY-MM-DD", self.err("GET", "/api/calendar?start=9/21")["error"])

    def test_reports_master_switch_and_past_results(self):
        now = datetime.now()
        s = self.ok("POST", "/api/schedules", self.sample(
            days=[0, 1, 2, 3, 4, 5, 6], lead_times=[], time=f"{now:%H:%M}"))["schedule"]
        self.app.log("fired", "お出かけ を再生しました", schedule_id=s["id"])  # いま鳴った
        self.ok("PUT", "/api/settings", {"master_enabled": False})
        d = self.ok("GET", f"/api/calendar?start={now:%Y-%m-%d}&days=1")
        self.assertIs(d["master_enabled"], False)
        self.assertIn("quiet_hours", d)
        ev = d["days"][0]["events"][0]
        self.assertTrue(ev["past"])
        self.assertEqual(ev["result"], "fired")

    def test_marks_quiet_and_disabled(self):
        self.ok("PUT", "/api/settings",
                {"quiet_hours": {"enabled": True, "start": "08:00", "end": "09:00"}})
        self.ok("POST", "/api/schedules", self.sample(enabled=False, lead_times=[]))
        d = self.ok("GET", "/api/calendar?start=2026-09-21&days=1")
        ev = d["days"][0]["events"][0]
        self.assertTrue(ev["quiet"])
        self.assertFalse(ev["enabled"])


class TestSkipAndMute(ServerCase):
    def test_skip_one_day_and_undo(self):
        s = self.ok("POST", "/api/schedules", self.sample(days=[0, 1, 2, 3, 4, 5, 6]))["schedule"]
        d = self.ok("POST", f"/api/schedules/{s['id']}/skip", {"date": "2026-09-22", "off": True})
        self.assertEqual(d["schedule"]["skip_dates"], ["2026-09-22"])
        cal = self.ok("GET", "/api/calendar?start=2026-09-21&days=2")["days"]
        self.assertEqual([e["skipped"] for e in cal[1]["events"]], [True, True])
        self.assertEqual([e["skipped"] for e in cal[0]["events"]], [False, False])
        d = self.ok("POST", f"/api/schedules/{s['id']}/skip", {"date": "2026-09-22", "off": False})
        self.assertEqual(d["schedule"]["skip_dates"], [])
        self.err("POST", f"/api/schedules/{s['id']}/skip", {"date": "x"})
        once = self.ok("POST", "/api/schedules", self.sample(kind="once", date="2026-09-22"))["schedule"]
        self.err("POST", f"/api/schedules/{once['id']}/skip", {"date": "2026-09-22"})

    def test_mute_calendar_event_and_series(self):
        ev = "abc|2999-01-01T10:00:00-05:00"
        d = self.ok("POST", "/api/calendar/mute", {"event": ev, "off": True})
        self.assertEqual(d["settings"]["calendar"]["muted"], [ev])
        d = self.ok("POST", "/api/calendar/mute", {"event": ev, "scope": "series", "off": True})
        self.assertEqual(d["settings"]["calendar"]["muted_series"], ["abc"])
        d = self.ok("POST", "/api/calendar/mute", {"event": ev, "off": False})
        self.assertEqual(d["settings"]["calendar"]["muted"], [])
        # 設定画面がほかの項目だけ保存しても消えない
        self.ok("PATCH", "/api/settings", {"calendar": {"lead": 5}})
        self.assertEqual(self.app.store.settings["calendar"]["muted_series"], ["abc"])
        self.err("POST", "/api/calendar/mute", {"event": ev, "scope": "all"})


class TestAirPlayRoute(ServerCase):
    def test_not_installed(self):
        self.assertEqual(self.ok("GET", "/api/airplay"), {"available": False, "devices": []})
        self.err("POST", "/api/preview", {"type": "sound", "sound": "builtin:ding", "outputs": [{"x": 1}]})


class TestPreviewAndStop(ServerCase):
    def test_preview_sound(self):
        self.ok("POST", "/api/preview", {"type": "sound", "sound": "builtin:ding", "volume": 0.3})
        self.assertIn("-v 0.300", "\n".join(self.wait_calls(1)))

    def test_preview_speak_and_both(self):
        self.ok("POST", "/api/preview", {"type": "speak", "text": "こんにちは"})
        self.assertIn("こんにちは", "\n".join(self.wait_calls(2)))
        self.calls.unlink()
        self.ok("POST", "/api/preview",
                {"type": "both", "sound": "builtin:ding", "text": "はい"})
        self.assertEqual(len(self.wait_calls(3)), 3)

    def test_preview_requires_its_inputs(self):
        self.assertIn("サウンド", self.err("POST", "/api/preview", {"type": "sound"})["error"])
        self.assertIn("文章", self.err("POST", "/api/preview", {"type": "speak", "text": " "})["error"])
        self.err("POST", "/api/preview", {"type": "sound", "sound": "builtin:nope"})

    def test_stop(self):
        self.ok("POST", "/api/stop")
        self.assertFalse(self.ok("GET", "/api/now")["playing"])


class TestSounds(ServerCase):
    def wav(self):
        return base64.b64encode(b"RIFF----WAVEfake").decode()

    def test_upload_list_and_delete(self):
        d = self.ok("POST", "/api/sounds", {"filename": "song.mp3", "data": self.wav()})
        self.assertEqual(d["sound"]["ref"], "user:song.mp3")
        self.assertIn("user:song.mp3", [s["ref"] for s in d["sounds"]["user"]])
        self.assertIn("user:song.mp3", [s["ref"] for s in self.ok("GET", "/api/sounds")["sounds"]["user"]])
        left = self.ok("DELETE", "/api/sounds/song.mp3")["sounds"]["user"]
        self.assertEqual(left, [])

    def test_upload_rejects_bad_input(self):
        self.assertIn("読めません", self.err("POST", "/api/sounds",
                                        {"filename": "a.mp3", "data": "!!!notbase64"})["error"])
        self.assertIn("空", self.err("POST", "/api/sounds", {"filename": "a.mp3", "data": ""})["error"])
        self.assertIn("拡張子", self.err("POST", "/api/sounds",
                                      {"filename": "a.txt", "data": self.wav()})["error"])

    def test_upload_too_large(self):
        """上限そのものを小さくして、巨大なファイルを送らずに分岐を確かめる。"""
        real = server_mod.MAX_UPLOAD_BYTES
        server_mod.MAX_UPLOAD_BYTES = 8
        try:
            msg = self.err("POST", "/api/sounds",
                           {"filename": "a.mp3", "data": self.wav()})["error"]
        finally:
            server_mod.MAX_UPLOAD_BYTES = real
        self.assertIn("以下のファイル", msg)

    def test_delete_missing(self):
        self.err("DELETE", "/api/sounds/nope.mp3")

    def test_uploaded_sound_can_be_used_by_a_schedule(self):
        self.ok("POST", "/api/sounds", {"filename": "song.mp3", "data": self.wav()})
        s = self.ok("POST", "/api/schedules",
                    self.sample(action={"type": "sound", "sound": "user:song.mp3"}))
        self.assertEqual(s["schedule"]["action"]["sound"], "user:song.mp3")


class TestSettings(ServerCase):
    def test_update_and_validate(self):
        d = self.ok("PUT", "/api/settings", {"default_volume": 0.25, "speak_rate": 200,
                                             "master_enabled": False, "default_voice": "Alex"})
        self.assertEqual(d["settings"]["default_volume"], 0.25)
        self.assertFalse(d["settings"]["master_enabled"])
        self.assertEqual(self.ok("PATCH", "/api/settings", {"master_enabled": True})
                         ["settings"]["master_enabled"], True)
        self.assertIn("音量", self.err("PUT", "/api/settings", {"default_volume": 9})["error"])
        self.assertIn("禁止時間の開始", self.err("PUT", "/api/settings",
                                       {"quiet_hours": {"start": "99:99"}})["error"])

    def test_settings_survive_a_restart(self):
        self.ok("PUT", "/api/settings", {"default_volume": 0.9})
        app2, _calls = None, None
        store = server_mod.Store(self.home / "data" / "config.json")
        self.assertEqual(store.settings["default_volume"], 0.9)


class TestSecurity(ServerCase):
    def test_cross_origin_writes_are_rejected(self):
        self.err("POST", "/api/schedules", self.sample(),
                 headers={"Origin": "http://evil.example"}, expect=403)
        self.err("DELETE", "/api/schedules/x",
                 headers={"Origin": "http://evil.example"}, expect=403)

    def test_same_origin_writes_pass(self):
        self.ok("POST", "/api/schedules", self.sample(),
                headers={"Origin": self.base})

    def test_malformed_origin_is_rejected(self):
        self.err("POST", "/api/schedules", self.sample(),
                 headers={"Origin": "http://[bad"}, expect=403)

    def test_reads_are_allowed_cross_origin(self):
        self.ok("GET", "/api/state", headers={"Origin": "http://evil.example"})

    def test_oversized_body_is_refused(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/sounds", body=b"{}",
                     headers={"Content-Type": "application/json",
                              "Content-Length": str(server_mod.MAX_BODY + 1)})
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()

    def test_bad_content_length_is_treated_as_empty(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/api/schedules")
        conn.putheader("Content-Length", "abc")
        conn.endheaders()
        res = conn.getresponse()
        self.assertEqual(res.status, 400)          # 空の本文として扱われ、種別が無いと言われる
        self.assertIn("繰り返し方", json.loads(res.read())["error"])
        conn.close()

    def test_internal_errors_become_500(self):
        def boom():
            raise RuntimeError("こわれた")
        self.app.player.library = boom
        code, data, _res = self.req("GET", "/api/sounds")
        self.assertEqual(code, 500)
        self.assertIn("こわれた", data["error"])
        self.assertTrue(any(e["level"] == "error" for e in self.app.log.recent()))


class TestToken(ServerCase):
    token = "himitsu"

    def test_requires_the_token(self):
        r = urllib.request.Request(self.base + "/api/state")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=10)
        self.assertEqual(cm.exception.code, 401)

    def test_header_query_and_cookie_all_work(self):
        self.ok("GET", "/api/state")  # X-Sounder-Token（req が付ける）
        code, _b, _r = self.req("GET", "/api/state?t=himitsu", headers={"X-Sounder-Token": ""})
        self.assertEqual(code, 200)
        code, _b, _r = self.req("GET", "/api/state",
                                headers={"X-Sounder-Token": "", "Cookie": "sounder_token=himitsu"})
        self.assertEqual(code, 200)

    def test_wrong_token_is_rejected(self):
        code, _b, _r = self.req("GET", "/api/state", headers={"X-Sounder-Token": "chigau"})
        self.assertEqual(code, 401)

    def test_page_without_a_token_shows_the_unlock_screen(self):
        r = urllib.request.Request(self.base + "/")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=10)
        self.assertEqual(cm.exception.code, 401)
        body = cm.exception.read().decode("utf-8")
        self.assertIn("合言葉", body)
        self.assertIn("text/html", cm.exception.headers["Content-Type"])

    def test_unlock_screen_can_load_fonts_and_icons(self):
        for path in ("/fonts/MPLUSRounded1c-Regular.woff2", "/icon-180.png",
                     "/manifest.webmanifest"):
            r = urllib.request.Request(self.base + path)
            with urllib.request.urlopen(r, timeout=10) as res:
                self.assertEqual(res.status, 200, path)

    def test_public_files_do_not_open_the_rest(self):
        for path in ("/fonts/../app.js", "/fonts/%2e%2e/index.html", "/app.js"):
            r = urllib.request.Request(self.base + path)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(r, timeout=10)
            self.assertEqual(cm.exception.code, 401, path)
            cm.exception.close()
        r = urllib.request.Request(self.base + "/fonts/x", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=10)
        self.assertEqual(cm.exception.code, 401)
        cm.exception.close()

    def test_writes_still_need_the_token(self):
        r = urllib.request.Request(self.base + "/api/schedules", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=10)
        self.assertEqual(cm.exception.code, 401)

    def test_falls_back_to_json_without_the_unlock_page(self):
        moved = self.home / "unlock.html.bak"
        page = self.app.web_dir / "unlock.html"
        real = page.read_bytes()
        moved.write_bytes(real)
        page.unlink()
        try:
            r = urllib.request.Request(self.base + "/")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(r, timeout=10)
            self.assertEqual(cm.exception.code, 401)
            self.assertIn("json", cm.exception.headers["Content-Type"])
        finally:
            page.write_bytes(real)

    def test_page_with_token_sets_a_cookie(self):
        code, _b, res = self.req("GET", "/?t=himitsu")
        self.assertEqual(code, 200)
        self.assertIn("sounder_token=himitsu", res.headers["Set-Cookie"])

    def test_page_with_wrong_token_sets_no_cookie(self):
        code, _b, res = self.req("GET", "/?t=chigau&", headers={"X-Sounder-Token": "himitsu"})
        self.assertEqual(code, 200)
        self.assertIsNone(res.headers.get("Set-Cookie"))


class TestHandlerUnits(unittest.TestCase):
    """ソケットを使わずにハンドラの細かい分岐を確かめる。"""

    def handler(self, headers=None, path="/"):
        h = object.__new__(server_mod.Handler)
        h.headers = headers or {}
        h.path = path
        h.command = "GET"
        h.requestline = "GET / HTTP/1.1"
        h.request_version = "HTTP/1.1"
        h.client_address = ("127.0.0.1", 1234)
        return h

    def test_cookie_parsing(self):
        h = self.handler({"Cookie": "a=1; sounder_token=abc%20d; b=2"})
        self.assertEqual(h._cookie("sounder_token"), "abc d")
        self.assertIsNone(h._cookie("nope"))
        self.assertIsNone(self.handler()._cookie("x"))

    def test_same_origin_checks(self):
        self.assertTrue(self.handler()._same_origin())
        self.assertTrue(self.handler({"Origin": "http://h:1", "Host": "h:1"})._same_origin())
        self.assertFalse(self.handler({"Origin": "http://other", "Host": "h:1"})._same_origin())

    def test_log_message_is_silent(self):
        self.assertIsNone(self.handler().log_message("%s", "x"))

    def test_broken_pipe_is_swallowed(self):
        """相手が先に切ったときに例外を外へ出さないこと。"""
        h = self.handler()
        h.app = type("Stub", (), {"token": None, "log": staticmethod(lambda *a, **k: None)})()

        def boom(_path, _query):
            raise BrokenPipeError()
        h._static = boom
        h._dispatch("GET")  # 例外が外に出なければ合格


class TestDefaultVoice(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_picks_kyoko_when_unset(self):
        app, _calls = make_app(Path(self.tmp.name) / "a", voice="")
        if not app.store.settings["default_voice"]:
            # say の無い環境（Linux など）では起動時に選べないので、偽の say で選び直させる
            app._pick_default_voice()
        self.assertEqual(app.store.settings["default_voice"], "Kyoko (Japanese (Japan))")

    def test_leaves_it_empty_when_no_japanese_voice_exists(self):
        home = Path(self.tmp.name) / "b"
        app, _calls = make_app(home, voice="")
        # 日本語の声が無い環境を作って選び直させる
        (home / "say").write_text("#!/bin/sh\nprintf 'Alex   en_US    # hi\\n'\n")
        (home / "say").chmod(0o755)
        app.store.update_settings({"default_voice": ""})
        app._pick_default_voice()
        self.assertEqual(app.store.settings["default_voice"], "")

    def test_keeps_an_existing_choice(self):
        app, _calls = make_app(Path(self.tmp.name) / "c", voice="Alex")
        self.assertEqual(app.store.settings["default_voice"], "Alex")


class TestServeAndMain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "sounds").mkdir()
        os.symlink(ROOT / "sounds" / "builtin", self.home / "sounds" / "builtin")

    def tearDown(self):
        self.tmp.cleanup()

    def test_serve_runs_until_a_signal(self):
        """SIGTERM を受けたら片付けて 0 で返ること。"""
        port = 8971
        done = {}

        def stopper():
            for _ in range(100):
                time.sleep(0.05)
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/now", timeout=1).read()
                    break
                except Exception:
                    continue
            os.kill(os.getpid(), signal.SIGTERM)

        old = signal.getsignal(signal.SIGTERM)
        threading.Thread(target=stopper, daemon=True).start()
        try:
            done["rc"] = server_mod.serve(self.home, "127.0.0.1", port, None)
        finally:
            signal.signal(signal.SIGTERM, old)
        self.assertEqual(done["rc"], 0)

    def test_serve_reports_a_busy_port(self):
        app, _calls = make_app(self.home / "a")
        httpd = server_mod.make_server(app, "127.0.0.1", 0)
        port = httpd.server_address[1]
        try:
            self.assertEqual(server_mod.serve(self.home / "b", "127.0.0.1", port, None), 1)
        finally:
            httpd.server_close()

    def test_main_parses_arguments(self):
        seen = {}

        def fake_serve(home, host, port, token):
            seen.update(home=home, host=host, port=port, token=token)
            return 0
        real, server_mod.serve = server_mod.serve, fake_serve
        try:
            self.assertEqual(server_mod.main(["--home", str(self.home), "--port", "9",
                                              "--host", "0.0.0.0"]), 0)
            self.assertEqual((seen["host"], seen["port"], seen["token"]), ("0.0.0.0", 9, None))
            server_mod.main(["--home", str(self.home), "--print-token"])
            self.assertTrue(seen["token"])
            server_mod.main(["--home", str(self.home), "--token", "abc", "--print-token"])
            self.assertEqual(seen["token"], "abc")
        finally:
            server_mod.serve = real

    def test_serve_with_a_token_shows_it_in_the_url(self):
        app, _calls = make_app(self.home / "t")
        httpd = server_mod.make_server(app, "127.0.0.1", 0)
        port = httpd.server_address[1]
        httpd.server_close()
        real = server_mod.ThreadingHTTPServer.serve_forever
        server_mod.ThreadingHTTPServer.serve_forever = lambda self, poll_interval=0.5: None
        home2 = self.home / "t2"
        (home2 / "sounds").mkdir(parents=True)
        os.symlink(ROOT / "sounds" / "builtin", home2 / "sounds" / "builtin")
        try:
            self.assertEqual(server_mod.serve(home2, "127.0.0.1", port, "aikotoba"), 0)
        finally:
            server_mod.ThreadingHTTPServer.serve_forever = real
        log = (home2 / "data" / "events.log").read_text("utf-8")
        self.assertIn("?t=aikotoba", log)

    def test_main_warns_when_exposed_without_a_token(self):
        """ローカル以外に公開するときは警告を出す（鳴らしっぱなし防止の注意喚起）。"""
        app, _calls = make_app(self.home / "c")
        httpd = server_mod.make_server(app, "127.0.0.1", 0)
        port = httpd.server_address[1]
        httpd.server_close()
        errs = []
        real_serve_forever = server_mod.ThreadingHTTPServer.serve_forever
        server_mod.ThreadingHTTPServer.serve_forever = lambda self, poll_interval=0.5: None
        real_stderr, sys.stderr = sys.stderr, type("W", (), {"write": errs.append, "flush": lambda s: None})()
        try:
            server_mod.serve(self.home / "d", "0.0.0.0", port, None)
        finally:
            server_mod.ThreadingHTTPServer.serve_forever = real_serve_forever
            sys.stderr = real_stderr
        self.assertTrue(any("警告" in e for e in errs))

    def test_entry_point_module(self):
        import runpy
        real, server_mod.main = server_mod.main, lambda: 7
        try:
            with self.assertRaises(SystemExit) as cm:
                runpy.run_module("sounder.__main__", run_name="__main__")
            self.assertEqual(cm.exception.code, 7)
        finally:
            server_mod.main = real


if __name__ == "__main__":
    unittest.main()

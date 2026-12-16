"""設定ファイル（JSON）の読み書きと検証。"""

from __future__ import annotations

import calendar
import json
import os
import re
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import ai as ai_mod
from . import calendarfeed, daysoff, outingtalk
from . import weather as weather_mod

TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
KINDS = ("weekly", "monthly", "yearly", "once", "interval")
# 旧名（v0.1 の設定ファイル）を読み込めるようにする
KIND_ALIASES = {"daily": "weekly"}
LAST_DAY = "last"  # 「毎月末」を表す day_of_month の値
ACTION_TYPES = ("sound", "speak", "both")

DEFAULT_SETTINGS: dict[str, Any] = {
    "default_volume": 0.6,
    "master_enabled": True,
    # 禁止時間：この範囲に入る通知はスキップする（深夜の誤作動対策）
    "quiet_hours": {"enabled": False, "start": "23:00", "end": "07:00"},
    "default_voice": "",
    "speak_rate": 180,
    # 機械学習の声（Qwen3-TTS・AivisSpeech）を、何分使われなかったら休ませるか（0 = 休ませない）
    "tts_idle_minutes": 30,
    # カレンダー連携（calendarfeed.DEFAULTS）。ここに無い項目は起動時に読み捨てられるので必ず並べる
    "calendar": dict(calendarfeed.DEFAULTS),
    # AI との連携（オプション。既定はオフ）
    "ai": json.loads(json.dumps(ai_mod.DEFAULTS)),
    # 天気を取る地点（天気の補助アプリ SounderWeather.app が読む）
    "weather": dict(weather_mod.DEFAULTS),
    # お出かけの読み上げ: AI で言い回しを変える・今日のフランス語（outingtalk.DEFAULTS）
    "outing": dict(outingtalk.DEFAULTS),
    # 時間帯で流す（毎日 start〜end のあいだ、サウンドを繰り返し流す）。予定・タイムラインには出さない
    "bgm": [],
}


class ValidationError(ValueError):
    """入力値が不正なときに投げる。HTTP 400 として返す。"""


def _req_str(d: dict, key: str, label: str, maxlen: int = 200) -> str:
    v = d.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ValidationError(f"{label}を入力してください")
    v = v.strip()
    if len(v) > maxlen:
        raise ValidationError(f"{label}が長すぎます（{maxlen}文字以内）")
    return v


def _time(v: Any, label: str) -> str:
    if not isinstance(v, str) or not TIME_RE.match(v):
        raise ValidationError(f"{label}は HH:MM 形式で指定してください")
    return v


def _volume(v: Any, fallback: float) -> float:
    if v is None or v == "":
        return fallback
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValidationError("音量は数値で指定してください")
    if not 0.0 <= f <= 2.0:
        raise ValidationError("音量は 0〜2 の範囲で指定してください")
    return round(f, 3)


def _int_in(v: Any, lo: int, hi: int, label: str, fallback: int | None = None) -> int:
    if v in (None, "") and fallback is not None:
        return fallback
    try:
        i = int(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{label}は整数で指定してください")
    if not lo <= i <= hi:
        raise ValidationError(f"{label}は {lo}〜{hi} の範囲で指定してください")
    return i


def _days(value: Any, *, required: bool) -> list[int]:
    """曜日の配列を検証する。required でなければ空なら毎日扱い。"""
    if not isinstance(value, list) or not value:
        if required:
            raise ValidationError("曜日を 1 つ以上選んでください")
        return [0, 1, 2, 3, 4, 5, 6]
    return sorted({_int_in(d, 0, 6, "曜日") for d in value})


def _day_of_month(value: Any) -> int | str:
    """1〜31、または「月末」を表す 'last'。"""
    if value == LAST_DAY:
        return LAST_DAY
    return _int_in(value, 1, 31, "日")


def _check_real_date(month: int, day: int) -> None:
    """2月30日のような存在しない日付を弾く（うるう年は許す）。"""
    if day > calendar.monthrange(2024, month)[1]:  # 2024 はうるう年
        raise ValidationError(f"{month}月{day}日は存在しません")


def _outputs(value: Any) -> list[dict[str, str]]:
    if not value:
        return []
    if not isinstance(value, list) or len(value) > 12:
        raise ValidationError("鳴らす場所の指定が不正です")
    out: dict[str, dict[str, str]] = {}
    for o in value:
        if not isinstance(o, dict) or not isinstance(o.get("id"), str) or not o["id"].strip():
            raise ValidationError("鳴らす場所の指定が不正です")
        oid = o["id"].strip()[:64]
        out[oid] = {"id": oid, "name": str(o.get("name") or "").strip()[:80],
                    "address": str(o.get("address") or "").strip()[:64]}
        # 場所ごとの音量（無ければ予定の音量）。AirPlay の機器はその機器の音量（0〜1 = 0〜100%）
        vol = _volume(o.get("volume"), None)
        if vol is not None:
            out[oid]["volume"] = min(vol, 1.0) if oid != "mac" else vol
    # この Mac だけ（音量の指定も無い）なら空（既定）と同じ
    return [] if list(out) == ["mac"] and "volume" not in out["mac"] else list(out.values())


def _ids(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 500 or not all(isinstance(x, str) for x in value):
        raise ValidationError(f"{label}の指定が不正です")
    return [x[:300] for x in dict.fromkeys(value)]


def validate_bgm(value: Any) -> list[dict[str, Any]]:
    """時間帯で流す（BGM）の一覧を検証する。[{"id", "name", "enabled", "start", "end", "sound", "volume", "outputs"}]"""
    if not isinstance(value, list) or len(value) > 50:
        raise ValidationError("時間帯で流す設定が不正です")
    out, seen = [], set()
    for raw in value:
        if not isinstance(raw, dict):
            raise ValidationError("時間帯で流す設定が不正です")
        bid = str(raw.get("id") or "").strip()[:32] or uuid.uuid4().hex[:12]
        if bid in seen:
            bid = uuid.uuid4().hex[:12]
        seen.add(bid)
        b = {
            "id": bid,
            "name": (raw.get("name") or "").strip()[:80] or "時間帯で流す",
            "enabled": bool(raw.get("enabled", True)),
            "start": _time(raw.get("start"), "流し始める時刻"),
            "end": _time(raw.get("end"), "止める時刻"),
            "sound": _req_str(raw, "sound", "流すサウンド", 300),
            "volume": _volume(raw.get("volume"), DEFAULT_SETTINGS["default_volume"]),
            "outputs": _outputs(raw.get("outputs")),
        }
        if b["start"] == b["end"]:
            raise ValidationError("止める時刻は、流し始める時刻と違う時刻にしてください")
        out.append(b)
    return out


def validate_schedule(raw: Any, *, keep_id: str | None = None) -> dict[str, Any]:
    """Web UI から来たスケジュールを検証して正規化する。"""
    if not isinstance(raw, dict):
        raise ValidationError("スケジュールの形式が不正です")

    kind = KIND_ALIASES.get(raw.get("kind"), raw.get("kind"))
    if kind not in KINDS:
        raise ValidationError("繰り返し方の指定が不正です")

    s: dict[str, Any] = {
        "id": keep_id or raw.get("id") or uuid.uuid4().hex[:12],
        "name": _req_str(raw, "name", "名前", 80),
        "enabled": bool(raw.get("enabled", True)),
        "kind": kind,
        "note": (raw.get("note") or "").strip()[:500],
    }

    if kind == "weekly":
        s["time"] = _time(raw.get("time"), "時刻")
        s["days"] = _days(raw.get("days"), required=True)
        # 何週ごとか（1 = 毎週、2 = 隔週）。2 以上なら week_of（鳴る週のどこかの日。月曜にそろえる）が要る
        s["every_weeks"] = _int_in(raw.get("every_weeks"), 1, 4, "何週ごと", 1)
        s["week_of"] = None
        if s["every_weeks"] > 1:
            w = raw.get("week_of")
            if not isinstance(w, str) or not DATE_RE.match(w):
                raise ValidationError("鳴る週の日付を YYYY-MM-DD 形式で指定してください")
            try:
                wd = date.fromisoformat(w)
            except ValueError:
                raise ValidationError("鳴る週の日付が存在しません")
            s["week_of"] = (wd - timedelta(days=wd.weekday())).isoformat()
    elif kind == "monthly":
        s["time"] = _time(raw.get("time"), "時刻")
        s["day_of_month"] = _day_of_month(raw.get("day_of_month"))
    elif kind == "yearly":
        s["time"] = _time(raw.get("time"), "時刻")
        s["month"] = _int_in(raw.get("month"), 1, 12, "月")
        s["day_of_month"] = _day_of_month(raw.get("day_of_month"))
        if s["day_of_month"] != LAST_DAY:
            _check_real_date(s["month"], s["day_of_month"])
    elif kind == "once":
        d = raw.get("date")
        if not isinstance(d, str) or not DATE_RE.match(d):
            raise ValidationError("日付は YYYY-MM-DD 形式で指定してください")
        try:
            date.fromisoformat(d)
        except ValueError:
            raise ValidationError("日付が存在しません")
        s["date"] = d
        s["time"] = _time(raw.get("time"), "時刻")
    else:  # interval
        s["every_minutes"] = _int_in(raw.get("every_minutes"), 1, 1440, "間隔（分）")
        win = raw.get("window") or {}
        start = _time(win.get("start", "09:00"), "開始時刻")
        end = _time(win.get("end", "21:00"), "終了時刻")
        s["window"] = {"start": start, "end": end}
        s["anchor"] = _time(raw.get("anchor", start), "基準時刻")
        s["days"] = _days(raw.get("days"), required=False)

    # お出かけ参考情報: 読み上げに、その時刻からの天気と服装を足す
    s["outing"] = bool(raw.get("outing", False))
    # 今日のことわざ: その回の最初のお知らせの最後に、ことわざを 1 つ読む（proverbs.py）
    s["proverb"] = bool(raw.get("proverb", False))

    # 鳴らす場所。空ならこの Mac。[{"id", "name", "address"}, ...]（id "mac" はこの Mac、ほかは AirPlay の機器）
    s["outputs"] = _outputs(raw.get("outputs", [raw["output"]] if raw.get("output") else []))

    # お休みの日（祝日・学校の休校日）は鳴らさない
    skip = raw.get("skip") or []
    if not isinstance(skip, list) or any(c not in daysoff.CALENDARS for c in skip):
        raise ValidationError("お休みの日の指定が不正です")
    s["skip"] = [c for c in daysoff.CALENDARS if c in skip] if kind != "once" else []

    # この日だけ鳴らさない（タイムラインで選んだ日。繰り返しの予定だけ）
    off = raw.get("skip_dates") or []
    if not isinstance(off, list) or len(off) > 400:
        raise ValidationError("鳴らさない日の指定が不正です")
    for d in off:
        if not isinstance(d, str) or not DATE_RE.match(d):
            raise ValidationError("鳴らさない日は YYYY-MM-DD 形式で指定してください")
    s["skip_dates"] = sorted(set(off)) if kind != "once" else []

    # 事前予告（お出かけ 10 分前など）
    leads = raw.get("lead_times") or []
    if not isinstance(leads, list):
        raise ValidationError("事前予告の形式が不正です")
    if len(leads) > 8:
        raise ValidationError("事前予告は 8 件までです")
    s["lead_times"] = sorted({_int_in(m, 1, 720, "事前予告（分）") for m in leads}, reverse=True)

    # 過ぎたお知らせ（学校の時間を 3 分過ぎても出ていないときなど）。一定間隔の予定では使わない
    lates = raw.get("late_times") or []
    if not isinstance(lates, list):
        raise ValidationError("過ぎたお知らせの形式が不正です")
    if len(lates) > 8:
        raise ValidationError("過ぎたお知らせは 8 件までです")
    s["late_times"] = (sorted({_int_in(m, 1, 120, "過ぎたお知らせ（分）") for m in lates})
                       if kind != "interval" else [])

    act = raw.get("action") or {}
    atype = act.get("type", "sound")
    if atype not in ACTION_TYPES:
        raise ValidationError("動作の種別が不正です")
    action: dict[str, Any] = {
        "type": atype,
        "volume": _volume(act.get("volume"), DEFAULT_SETTINGS["default_volume"]),
        "repeat": _int_in(act.get("repeat"), 1, 10, "繰り返し回数", 1),
    }
    if atype in ("sound", "both"):
        action["sound"] = _req_str(act, "sound", "サウンド", 300)
    if atype in ("speak", "both"):
        action["text"] = _req_str(act, "text", "読み上げる文章", 500)
        action["voice"] = (act.get("voice") or "").strip()[:80]
        action["rate"] = _int_in(act.get("rate"), 90, 400, "話す速さ", 180)
    s["action"] = action

    lead = raw.get("lead_action") or {}
    if s["lead_times"]:
        s["lead_action"] = {
            "type": "sound",
            "sound": (lead.get("sound") or "builtin:melody_notice").strip()[:300],
            "volume": _volume(lead.get("volume"), action["volume"]),
            "repeat": 1,
            "speak_remaining": bool(lead.get("speak_remaining", False)),
            "voice": (lead.get("voice") or "").strip()[:80],
        }
    else:
        s["lead_action"] = None

    # 終わりの時刻まで、サウンドを繰り返し流し続ける（例 22:00〜23:00）。間隔の予定では使えない
    until = raw.get("until") or None
    if until:
        if kind == "interval":
            raise ValidationError("一定間隔の予定には、終わりの時刻は付けられません")
        s["until"] = _time(until, "終わりの時刻")
        if s["until"] == s["time"]:
            raise ValidationError("終わりの時刻は、始まりの時刻と違う時刻にしてください")
        if action["type"] != "sound":
            raise ValidationError("終わりの時刻まで繰り返すときは、サウンドだけにしてください（読み上げはできません）")
        s["outing"] = False   # 天気の読み上げは付けない
        s["proverb"] = False
    else:
        s["until"] = None

    s["last_fired"] = raw.get("last_fired") if isinstance(raw.get("last_fired"), str) else None
    return s


def validate_settings(raw: Any, current: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationError("設定の形式が不正です")
    out = dict(current)
    if "default_volume" in raw:
        out["default_volume"] = _volume(raw["default_volume"], current["default_volume"])
    if "master_enabled" in raw:
        out["master_enabled"] = bool(raw["master_enabled"])
    if "default_voice" in raw:
        out["default_voice"] = (raw["default_voice"] or "").strip()[:80]
    if "speak_rate" in raw:
        out["speak_rate"] = _int_in(raw["speak_rate"], 90, 400, "話す速さ", current["speak_rate"])
    if "calendar" in raw:
        c = raw["calendar"] or {}
        if not isinstance(c, dict):
            raise ValidationError("カレンダー連携の設定が不正です")
        cur = {**calendarfeed.DEFAULTS, **(current.get("calendar") or {})}
        cals = c.get("calendars", cur["calendars"])
        if not isinstance(cals, list) or len(cals) > 100 or not all(isinstance(x, str) for x in cals):
            raise ValidationError("カレンダーの指定が不正です")
        lead = _int_in(c.get("lead", cur["lead"]), 0, 120, "何分前に読み上げるか")
        out["calendar"] = {
            "enabled": bool(c.get("enabled", cur["enabled"])),
            "calendars": [x[:200] for x in dict.fromkeys(cals)],
            "lead": lead,
            "sound": (c.get("sound", cur["sound"]) or "").strip()[:300],
            "voice": (c.get("voice", cur["voice"]) or "").strip()[:80],
            "voice_en": (c.get("voice_en", cur["voice_en"]) or "").strip()[:80],
            "muted": _ids(c.get("muted", cur["muted"]), "読み上げない予定"),
            "muted_series": _ids(c.get("muted_series", cur["muted_series"]), "読み上げない繰り返しの予定"),
        }
    if "ai" in raw:
        a = raw["ai"] or {}
        if not isinstance(a, dict):
            raise ValidationError("AI の設定が不正です")
        cur = ai_mod.settings_of(current)
        url = (a.get("url", cur["url"]) or "").strip()
        if not re.match(r"^https?://[^\s]+$", url) or len(url) > 300:
            raise ValidationError("AI サーバの URL は http:// か https:// で始めてください")
        cl = a.get("closure") or {}
        if not isinstance(cl, dict):
            raise ValidationError("休校の確認の設定が不正です")
        b = a.get("briefing") or {}
        if not isinstance(b, dict):
            raise ValidationError("朝のお知らせの設定が不正です")
        cb = cur["briefing"]
        provider = a.get("provider", cur.get("provider", "openai"))
        if provider not in ("openai", "anthropic"):
            raise ValidationError("AI の種類が不正です")
        out["ai"] = {
            "enabled": bool(a.get("enabled", cur["enabled"])),
            "provider": provider,
            "url": url,
            "model": (a.get("model", cur["model"]) or "").strip()[:200],
            # API キーは送られてきたときだけ書き換える（画面には中身を返さないので、省略 = そのまま）
            "api_key": (a["api_key"] if "api_key" in a else cur["api_key"] or "").strip()[:300],
            "claude_api_key": (a["claude_api_key"] if "claude_api_key" in a
                               else cur.get("claude_api_key") or "").strip()[:300],
            "claude_model": (a.get("claude_model", cur.get("claude_model")) or "").strip()[:100],
            "closure": {
                "enabled": bool(cl.get("enabled", cur["closure"]["enabled"])),
                "time": _time(cl.get("time", cur["closure"]["time"]), "休校を確かめる時刻"),
            },
            "briefing": {
                "enabled": bool(b.get("enabled", cb["enabled"])),
                "time": _time(b.get("time", cb["time"]), "朝のお知らせの時刻"),
                "holiday_time": (_time(b["holiday_time"], "休みの日の時刻") if b.get("holiday_time")
                                 else "" if "holiday_time" in b else cb.get("holiday_time", "")),
                "days": _days(b.get("days", cb["days"]), required=True),
                "sound": (b.get("sound", cb["sound"]) or "").strip()[:300],
                "voice": (b.get("voice", cb["voice"]) or "").strip()[:80],
            },
        }
    if "weather" in raw:
        w = raw["weather"] or {}
        if not isinstance(w, dict):
            raise ValidationError("天気の設定が不正です")
        lat, lon = w.get("lat"), w.get("lon")
        if lat is None or lon is None:
            lat = lon = None
        else:
            try:
                lat, lon = round(float(lat), 4), round(float(lon), 4)
            except (TypeError, ValueError):
                raise ValidationError("緯度・経度は数で指定してください")
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValidationError("緯度・経度の範囲が不正です")
        cur_w = {**weather_mod.DEFAULTS, **(current.get("weather") or {})}
        if "lat" not in w and "lon" not in w:   # 帰りの時刻だけ変えるときは、場所はそのまま
            lat, lon = cur_w["lat"], cur_w["lon"]
        pickup = w.get("pickup", cur_w["pickup"]) or ""
        if pickup:
            pickup = _time(pickup, "帰りの時刻")
        out["weather"] = {"name": (w.get("name", cur_w["name"]) or "").strip()[:80], "lat": lat, "lon": lon,
                          "pickup": pickup}
    if "outing" in raw:
        o = raw["outing"] or {}
        if not isinstance(o, dict):
            raise ValidationError("お出かけの読み上げの設定が不正です")
        cur = {**outingtalk.DEFAULTS, **(current.get("outing") or {})}
        out["outing"] = {
            "rephrase": bool(o.get("rephrase", cur["rephrase"])),
            "french": bool(o.get("french", cur["french"])),
            "french_voice": (o.get("french_voice", cur["french_voice"]) or "").strip()[:80],
            "english_voice": (o.get("english_voice", cur["english_voice"]) or "").strip()[:80],
        }
    if "bgm" in raw:
        out["bgm"] = validate_bgm(raw["bgm"] or [])
    if "tts_idle_minutes" in raw:
        out["tts_idle_minutes"] = _int_in(raw["tts_idle_minutes"], 0, 1440, "休ませるまでの時間",
                                          current["tts_idle_minutes"])
    if "quiet_hours" in raw:
        q = raw["quiet_hours"] or {}
        out["quiet_hours"] = {
            "enabled": bool(q.get("enabled", False)),
            "start": _time(q.get("start", current["quiet_hours"]["start"]), "禁止時間の開始"),
            "end": _time(q.get("end", current["quiet_hours"]["end"]), "禁止時間の終了"),
        }
    return out


class Store:
    """config.json を保持する。読み書きはロックで直列化し、原子的に保存する。"""

    def __init__(self, path: Path, sound_check=None) -> None:
        self.path = path
        # 保存前にサウンド参照を確かめるフック（Player.resolve を挿す）
        self.sound_check = sound_check
        self._lock = threading.RLock()
        self._data = self._load()

    def _check_sounds(self, s: dict[str, Any]) -> None:
        if not self.sound_check:
            return
        refs = [(s["action"].get("sound"), "サウンド")]
        if s.get("lead_action"):
            refs.append((s["lead_action"].get("sound"), "予告のサウンド"))
        for ref, label in refs:
            if not ref:
                continue
            try:
                self.sound_check(ref)
            except Exception as exc:
                raise ValidationError(f"{label}が見つかりません（{exc}）")

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "settings": dict(DEFAULT_SETTINGS), "schedules": []}
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            # 壊れた設定で起動不能になるより、退避して初期状態から始める
            backup = self.path.with_suffix(f".broken-{datetime.now():%Y%m%d%H%M%S}.json")
            try:
                self.path.rename(backup)
                print(f"[sounder] 設定を読めませんでした（{exc}）。{backup.name} に退避しました。")
            except OSError:
                pass
            return {"version": 1, "settings": dict(DEFAULT_SETTINGS), "schedules": []}
        settings = dict(DEFAULT_SETTINGS)
        loaded = data.get("settings")
        if isinstance(loaded, dict):
            for k, v in loaded.items():
                if k in settings:
                    settings[k] = v
        schedules = []
        for raw in data.get("schedules") or []:
            try:
                schedules.append(validate_schedule(raw, keep_id=raw.get("id")))
            except ValidationError as exc:
                print(f"[sounder] スケジュール {raw.get('name')!r} を読み飛ばしました: {exc}")
        return {"version": 1, "settings": settings, "schedules": schedules}

    # --- 読み取り ---------------------------------------------------------

    @property
    def settings(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data["settings"])

    def schedules(self) -> list[dict[str, Any]]:
        with self._lock:
            return json.loads(json.dumps(self._data["schedules"]))

    def get(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            for s in self._data["schedules"]:
                if s["id"] == sid:
                    return json.loads(json.dumps(s))
        return None

    # --- 書き込み ---------------------------------------------------------

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.path)

    def add(self, raw: Any) -> dict[str, Any]:
        s = validate_schedule(raw)
        self._check_sounds(s)
        with self._lock:
            if len(self._data["schedules"]) >= 200:
                raise ValidationError("スケジュールは 200 件までです")
            self._data["schedules"].append(s)
            self._save_locked()
        return s

    def replace(self, sid: str, raw: Any) -> dict[str, Any]:
        with self._lock:
            for i, old in enumerate(self._data["schedules"]):
                if old["id"] == sid:
                    if isinstance(raw, dict) and "skip_dates" not in raw:
                        raw = {**raw, "skip_dates": old.get("skip_dates") or []}   # 編集画面は送ってこない
                    s = validate_schedule(raw, keep_id=sid)
                    self._check_sounds(s)
                    s["last_fired"] = old.get("last_fired")
                    self._data["schedules"][i] = s
                    self._save_locked()
                    return s
        raise KeyError(sid)

    def patch(self, sid: str, changes: dict[str, Any]) -> dict[str, Any]:
        """enabled の切り替えなど部分更新。"""
        with self._lock:
            for i, old in enumerate(self._data["schedules"]):
                if old["id"] == sid:
                    merged = dict(old)
                    merged.update(changes)
                    s = validate_schedule(merged, keep_id=sid)
                    self._check_sounds(s)
                    s["last_fired"] = merged.get("last_fired") if isinstance(
                        merged.get("last_fired"), str) else old.get("last_fired")
                    self._data["schedules"][i] = s
                    self._save_locked()
                    return s
        raise KeyError(sid)

    def delete(self, sid: str) -> None:
        with self._lock:
            before = len(self._data["schedules"])
            self._data["schedules"] = [s for s in self._data["schedules"] if s["id"] != sid]
            if len(self._data["schedules"]) == before:
                raise KeyError(sid)
            self._save_locked()

    def mark_fired(self, sid: str, when: datetime) -> None:
        with self._lock:
            for s in self._data["schedules"]:
                if s["id"] == sid:
                    s["last_fired"] = when.isoformat(timespec="seconds")
                    self._save_locked()
                    return

    def update_settings(self, raw: Any) -> dict[str, Any]:
        with self._lock:
            settings = validate_settings(raw, self._data["settings"])
            if self.sound_check and isinstance(raw, dict) and "bgm" in raw:
                for b in settings["bgm"]:
                    try:
                        self.sound_check(b["sound"])
                    except Exception as exc:
                        raise ValidationError(f"「{b['name']}」のサウンドが見つかりません（{exc}）")
            self._data["settings"] = settings
            self._save_locked()
            return dict(self._data["settings"])

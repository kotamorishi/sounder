"""スケジュールの発火判定とバックグラウンドのティックループ。"""

from __future__ import annotations

import calendar
import threading
import time
from datetime import date, datetime, timedelta

from . import calendarfeed, daysoff, outingtalk, proverbs

DAY_LABELS = ["月", "火", "水", "木", "金", "土", "日"]
LAST_DAY = "last"
DAY_SKIPPED = "この日はオフ"

# スリープ復帰などで取りこぼした通知を、何秒前までなら鳴らすか
DEFAULT_GRACE = 120.0
# 読み上げを何秒前から作り始めるか（Qwen3-TTS は 1 文に数秒かかる）と、その見回り間隔
PREFETCH_AHEAD = 180.0
PREFETCH_EVERY = 30.0
# 「○分過ぎています」の前に鳴らす音（遅れているので少し急かす音）
LATE_SOUND = "builtin:alarm"
# 機械学習の声のエンジンを休ませるかどうかの見回り間隔
IDLE_CHECK_EVERY = 60.0


def late_text(name: str, minutes: int) -> str:
    """過ぎたお知らせの文。予定の名前が「〜の時間」で終わっていても「の時間の時間」にしない。"""
    name = name.strip()
    if name.endswith("の時間") and len(name) > 3:
        name = name[:-3].rstrip()
    return f"{name}の時間を、{minutes}分過ぎています。"


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _at(day: date, minutes: int) -> datetime:
    return datetime.combine(day, datetime.min.time()) + timedelta(minutes=minutes)


def _matches_day_of_month(want, day: date) -> bool:
    """day_of_month（1〜31 または 'last'）がその日に当たるか。

    31 日指定は 31 日がある月だけ鳴る。2 月も含めて毎月鳴らしたい場合は 'last'（月末）を使う。
    """
    if want == LAST_DAY:
        return day.day == calendar.monthrange(day.year, day.month)[1]
    return day.day == want


def on_week(sched: dict, day: date) -> bool:
    """隔週など（every_weeks が 2 以上）の毎週の予定で、その日が鳴る週か。week_of の週から数える。"""
    n = int(sched.get("every_weeks") or 1)
    if n <= 1 or not sched.get("week_of"):
        return True
    monday = day - timedelta(days=day.weekday())
    return ((monday - date.fromisoformat(sched["week_of"])).days // 7) % n == 0


def weeks_prefix(sched: dict) -> str:
    """「隔週」「3週ごと」（毎週なら空）。"""
    n = int(sched.get("every_weeks") or 1) if sched.get("kind") == "weekly" else 1
    return "" if n <= 1 else ("隔週" if n == 2 else f"{n}週ごと")


def day_occurrences(sched: dict, day: date, *, ignore_skip: bool = False
                    ) -> list[tuple[datetime, str, int]]:
    """その日が基準日となる発火時刻を (時刻, 種別, 予告分) で返す。

    種別は "main" か "lead"（予告）か "late"（過ぎたお知らせ。予告分の欄は何分後か）。
    予告は基準時刻より前なので前日に、過ぎたお知らせは翌日にまたがることもある。
    お休みの日（sched["skip"] の暦で休み）は何も返さない。予告も一緒に鳴らさない。
    """
    if not ignore_skip and (daysoff.off_reason(sched.get("skip"), day)
                            or day.isoformat() in (sched.get("skip_dates") or ())):
        return []
    kind = sched["kind"]
    mains: list[datetime] = []

    if kind == "weekly":
        if day.weekday() in sched["days"] and on_week(sched, day):
            mains.append(_at(day, _minutes(sched["time"])))
    elif kind == "monthly":
        if _matches_day_of_month(sched["day_of_month"], day):
            mains.append(_at(day, _minutes(sched["time"])))
    elif kind == "yearly":
        if day.month == sched["month"] and _matches_day_of_month(sched["day_of_month"], day):
            mains.append(_at(day, _minutes(sched["time"])))
    elif kind == "once":
        if sched["date"] == day.isoformat():
            mains.append(_at(day, _minutes(sched["time"])))
    elif kind == "interval":
        if day.weekday() in sched.get("days", list(range(7))):
            start = _minutes(sched["window"]["start"])
            end = _minutes(sched["window"]["end"])
            if end <= start:
                end += 1440  # 日付をまたぐ時間帯
            step = max(1, int(sched["every_minutes"]))
            t = _minutes(sched.get("anchor", sched["window"]["start"]))
            while t < start:
                t += step
            while t <= end:
                mains.append(_at(day, t))
                t += step

    out: list[tuple[datetime, str, int]] = []
    for m in mains:
        out.append((m, "main", 0))
        for lead in sched.get("lead_times") or []:
            out.append((m - timedelta(minutes=lead), "lead", lead))
        for late in sched.get("late_times") or []:
            out.append((m + timedelta(minutes=late), "late", late))
    return out


def event_label(name: str, tag: str, lead: int) -> str:
    """ログと再生の記録に出す名前。"""
    if tag == "lead":
        return f"{name}（{lead}分前の予告）"
    if tag == "late":
        return f"{name}（{lead}分過ぎたお知らせ）"
    return name


def loop_end(sched: dict, start: datetime) -> datetime | None:
    """「終わりの時刻まで繰り返す」予定の、その回の終わり。日付をまたぐ（23:00〜6:00 など）こともある。"""
    if not sched.get("until"):
        return None
    end = _at(start.date(), _minutes(sched["until"]))
    return end if end > start else end + timedelta(days=1)


def bgm_schedules(settings: dict) -> list[dict]:
    """設定の「時間帯で流す」を、毎日の「終わりの時刻まで繰り返す」予定の形にする。

    予定の一覧・タイムラインには出さず、_sync_loops だけが使う。
    """
    out = []
    for b in settings.get("bgm") or []:
        out.append({
            "id": f"bgm:{b['id']}", "name": b["name"], "enabled": bool(b.get("enabled", True)),
            "kind": "weekly", "days": list(range(7)), "time": b["start"], "until": b["end"],
            "action": {"type": "sound", "sound": b["sound"], "repeat": 1,
                       "volume": b.get("volume", settings.get("default_volume", 0.6))},
            "outputs": b.get("outputs") or [], "lead_times": [], "source": "bgm",
        })
    return out


def events_between(sched: dict, lo: datetime, hi: datetime) -> list[tuple[datetime, str, int]]:
    """lo < t <= hi に入る発火時刻を返す。"""
    found = []
    day = (lo - timedelta(days=1)).date()
    last = (hi + timedelta(days=1)).date()
    while day <= last:
        for when, tag, lead in day_occurrences(sched, day):
            if lo < when <= hi:
                found.append((when, tag, lead))
        day += timedelta(days=1)
    return sorted(found)


# 次回を探すときにどれだけ先まで見るか（種別ごと）
HORIZONS = {"weekly": 21, "interval": 21, "once": 400, "monthly": 70, "yearly": 400}


def next_events(schedules: list[dict], *, now: datetime | None = None,
                limit: int = 8, per_schedule: int = 3,
                settings: dict | None = None) -> list[dict]:
    """有効なスケジュールの次回発火予定を時刻順に返す。

    settings を渡すと、禁止時間に当たるものに quiet=True を付ける。
    """
    now = now or datetime.now()
    settings = settings or {}
    found: list[tuple[datetime, dict]] = []
    for s in schedules:
        if not s.get("enabled"):
            continue
        day = now.date()
        end = day + timedelta(days=HORIZONS.get(s["kind"], 21))
        picked = 0
        while day <= end and picked < per_schedule:
            for when, tag, lead in sorted(day_occurrences(s, day)):
                if when <= now:
                    continue
                found.append((when, {
                    "schedule_id": s["id"], "name": s["name"], "tag": tag,
                    "lead": lead, "at": when.isoformat(timespec="seconds"),
                    "quiet": in_quiet_hours(settings, when),
                }))
                picked += 1
                if picked >= per_schedule:
                    break
            day += timedelta(days=1)
    found.sort(key=lambda x: x[0])
    return [e for _w, e in found[:limit]]


def outcome(sched: dict, when: datetime, tag: str, lead: int,
            log_entries: list[dict]) -> str | None:
    """過ぎた発火がどうなったか（fired / skipped / missed）を実行ログから探す。

    Scheduler._fire が残すログ（予定 id・名前・時刻）と突き合わせる。見つからなければ None。
    """
    label = event_label(sched["name"], tag, lead)
    stamp = f"{when:%m/%d %H:%M}"
    for e in log_entries:
        level = e.get("level")
        if level not in ("fired", "skipped", "missed") or e.get("schedule_id") != sched["id"]:
            continue
        msg = e.get("message") or ""
        if not (msg.startswith(label + " を") or msg.startswith(label + ":")):
            continue
        if level == "missed":
            if stamp in msg:
                return level
            continue
        try:
            ts = datetime.fromisoformat(e["ts"])
        except (KeyError, TypeError, ValueError):
            continue
        # tick は 1 秒ごとなので、ログの時刻は発火時刻の直後（猶予内）になる
        if when - timedelta(seconds=5) <= ts <= when + timedelta(seconds=DEFAULT_GRACE + 5):
            return level
    return None


def calendar_days(schedules: list[dict], start: date, days: int,
                  *, settings: dict | None = None, now: datetime | None = None,
                  log_entries: list[dict] | None = None) -> list[dict]:
    """週カレンダー・タイムライン用。start から days 日分、各日の発火予定を時刻順に並べて返す。

    無効なスケジュールも enabled=False として含める（画面で薄く見せるため）。
    禁止時間に当たる予定には quiet=True を付ける。過ぎた予定には、実行ログ（log_entries）から
    分かった結果を result（fired / skipped / missed / None）として付ける。
    """
    now = now or datetime.now()
    settings = settings or {}
    log_entries = log_entries or []
    out = []
    for i in range(days):
        day = start + timedelta(days=i)
        events = []
        for s in schedules:
            # この日だけオフにした日は、祝日などと同じく「鳴らない」として薄く出す
            skipped = day.isoformat() in (s.get("skip_dates") or ())
            off = DAY_SKIPPED if skipped else daysoff.off_reason(s.get("skip"), day)
            for when, tag, lead in day_occurrences(s, day, ignore_skip=True):
                loop = loop_end(s, when) if tag == "main" else None
                events.append({
                    "schedule_id": s["id"],
                    "name": s["name"],
                    "at": when.isoformat(timespec="seconds"),
                    "time": when.strftime("%H:%M"),
                    "tag": tag,
                    "lead": lead,
                    "enabled": bool(s.get("enabled")),
                    "kind": s["kind"],
                    "action_type": {"lead": "sound", "late": "both"}.get(tag, s["action"]["type"]),
                    "sound": ((s.get("lead_action") or {}) if tag == "lead"
                              else {"sound": LATE_SOUND} if tag == "late"
                              else s["action"]).get("sound"),
                    "quiet": in_quiet_hours(settings, when),
                    "past": when <= now,
                    "result": outcome(s, when, tag, lead, log_entries) if when <= now else None,
                    "off": off,
                    "skipped": skipped,
                    "base_date": day.isoformat(),   # どの日の回か（0 時台の予定の予告は前日に鳴る）
                    "source": s.get("source"),
                    "event_id": s.get("event_id"),
                    "muted": s.get("muted"),
                    "recurring": s.get("recurring"),
                    "calendar": s.get("calendar"),
                    "starts": s.get("starts"),
                    "starts_at": s.get("starts_at") or (
                        when.isoformat(timespec="seconds") if loop and tag == "main" else None),
                    "ends_at": s.get("ends_at") or (
                        loop.isoformat(timespec="seconds") if loop and tag == "main" else None),
                    "loop": bool(loop),
                })
        events.sort(key=lambda e: e["at"])
        out.append({
            "date": day.isoformat(),
            "weekday": day.weekday(),
            "day": day.day,
            "month": day.month,
            "is_today": day == now.date(),
            "events": events,
            # その日の祝日・学校の休み（予定で使っている暦のぶんだけ）
            "notes": day_notes(schedules, day),
        })
    return out


def day_notes(schedules: list[dict], day: date) -> list[str]:
    """画面の日付の横に出す「サンクスギビング」「PA デー」など。祝日はいつでも出す。"""
    cals = ["on_holidays"] + [c for c in daysoff.CALENDARS
                              if any(c in (s.get("skip") or []) for s in schedules)]
    notes = []
    for cal in dict.fromkeys(cals):
        r = daysoff.reason(cal, day)
        if r and r != "週末" and r not in notes:
            notes.append(r)
    return notes


def in_quiet_hours(settings: dict, when: datetime) -> bool:
    q = settings.get("quiet_hours") or {}
    if not q.get("enabled"):
        return False
    start, end = _minutes(q["start"]), _minutes(q["end"])
    cur = when.hour * 60 + when.minute
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end  # 日付をまたぐ


def describe(sched: dict) -> str:
    """UI とログ用の 1 行説明。"""
    kind = sched["kind"]
    if kind == "weekly":
        base = f"{weeks_prefix(sched)}{describe_days(sched['days'])} {sched['time']}"
    elif kind == "monthly":
        base = f"{describe_day_of_month(sched['day_of_month'])} {sched['time']}"
    elif kind == "yearly":
        base = f"毎年{sched['month']}月{describe_day_of_month(sched['day_of_month'], bare=True)} {sched['time']}"
    elif kind == "once":
        base = f"{sched['date']} {sched['time']}"
    else:
        w = sched["window"]
        base = f"{describe_days(sched['days'])} {w['start']}〜{w['end']} の {sched['every_minutes']}分ごと"
    if sched.get("lead_times"):
        base += "（" + "・".join(f"{m}分前" for m in sched["lead_times"]) + "に予告）"
    if sched.get("late_times"):
        base += "（" + "・".join(f"{m}分後" for m in sched["late_times"]) + "に過ぎたお知らせ）"
    if sched.get("skip"):
        base += "（" + describe_skip(sched["skip"]) + "）"
    return base


def describe_skip(skip: list[str]) -> str:
    parts = []
    if "on_holidays" in skip:
        parts.append("祝日")
    if any(c.startswith("tdsb_") for c in skip):
        parts.append("休校日")
    return "・".join(parts) + "は休み"


def describe_days(days: list[int]) -> str:
    if days == [0, 1, 2, 3, 4, 5, 6]:
        return "毎日"
    if days == [0, 1, 2, 3, 4]:
        return "平日"
    if days == [5, 6]:
        return "週末"
    return "".join(DAY_LABELS[d] for d in days) + "曜"


def describe_day_of_month(day, *, bare: bool = False) -> str:
    if day == LAST_DAY:
        return "月末" if bare else "毎月末"
    return f"{day}日" if bare else f"毎月{day}日"


class Scheduler:
    """1 秒ごとに時計を見て、その間に来た発火時刻を鳴らす。"""

    def __init__(self, store, player, log, *, grace: float = DEFAULT_GRACE, feed=None,
                 extra_feeds=(), weather=None, talk=None, proverbs=None) -> None:
        self.store = store
        # 今日のことわざ（予定の proverb。proverbs.Proverbs）
        self.proverbs = proverbs
        # お出かけ参考情報（予定の outing）に使う天気（weather.Weather）と、言い回し・今日のフランス語（outingtalk.OutingTalk）
        self.weather = weather
        self.talk = talk
        # 保存していない予定の出どころ。カレンダー連携（calendarfeed.CalendarFeed）や AI の朝のお知らせ（ai.AI）。
        # どれも schedules(settings) で予定を返す。prepare(now, settings) があれば毎回呼ぶ
        self.feed = feed
        self.feeds = [f for f in (feed, *extra_feeds) if f]
        self.player = player
        self.log = log
        self.grace = grace
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_tick = datetime.now()
        self._fired: set[str] = set()
        self._prefetched: set[str] = set()
        self._next_prefetch = datetime.min
        self._next_idle_check = datetime.min
        self._cleaned_on: date | None = None     # 過ぎた 1 回だけの予定を最後に片付けた日

    def start(self) -> None:
        self._last_tick = datetime.now()
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(datetime.now())
            except Exception as exc:  # ループは絶対に止めない
                self.log("error", f"スケジューラでエラーが発生しました: {exc!r}")
            self._stop.wait(1.0)

    def all_schedules(self, settings: dict | None = None) -> list[dict]:
        """保存してある予定 ＋ カレンダー連携・AI などの予定。"""
        settings = settings or self.store.settings
        return self.store.schedules() + [s for f in self.feeds for s in f.schedules(settings)]

    def tick(self, now: datetime) -> None:
        lo, self._last_tick = self._last_tick, now
        if now < lo:  # 時計が巻き戻った（手動変更・夏時間）
            lo = now - timedelta(seconds=1)
        settings = self.store.settings
        for f in self.feeds:
            prepare = getattr(f, "prepare", None)
            if prepare:
                prepare(now, settings)
        for sched in self.all_schedules(settings):
            if not sched.get("enabled"):
                continue
            for when, tag, lead in events_between(sched, lo, now):
                key = f"{sched['id']}|{when.isoformat()}|{tag}{lead}"
                if key in self._fired:
                    continue
                self._fired.add(key)
                self._fire(sched, when, tag, lead, now, settings)
        self._sync_loops(now, settings)
        if len(self._fired) > 4000:
            self._fired = set(list(self._fired)[-1000:])
        if now >= self._next_prefetch:
            self._next_prefetch = now + timedelta(seconds=PREFETCH_EVERY)
            self._prefetch(now, settings)
        if self._cleaned_on != now.date():
            self._cleaned_on = now.date()
            self.clean_past_once(now.date())
        sleep_idle = getattr(self.player, "sleep_idle_engines", None)
        if sleep_idle and now >= self._next_idle_check:
            self._next_idle_check = now + timedelta(seconds=IDLE_CHECK_EVERY)
            sleep_idle(60.0 * settings.get("tts_idle_minutes", 30))

    def _sync_loops(self, now: datetime, settings: dict) -> None:
        """「終わりの時刻まで繰り返す」予定は、時間帯に入っている間ずっと鳴らしておく。

        1 回きりの発火ではなく「いま鳴っているべきか」で決めるので、途中で起動・復帰しても残りの時間を鳴らし、
        予定を消す・オフにする・全体オフ・禁止時間に入ると止まる（設定の「時間帯で流す」は禁止時間でも止めない）。停止ボタンで止めたら、その回はもう鳴らさない。
        """
        sync = getattr(self.player, "sync_loops", None)
        if sync is None:
            return
        desired, names = {}, {}
        if settings.get("master_enabled", True):
            for sched in self.all_schedules(settings) + bgm_schedules(settings):
                if not sched.get("until") or not sched.get("enabled"):
                    continue
                if sched.get("source") != "bgm" and in_quiet_hours(settings, now):
                    continue   # 「時間帯で流す」は禁止時間でも流す
                for day in (now.date() - timedelta(days=1), now.date()):
                    for when, tag, lead in day_occurrences(sched, day):
                        end = loop_end(sched, when) if tag == "main" else None
                        if end and when <= now < end:
                            action = self.action_for(sched, "main", 0, settings, when=when)
                            # 音や場所を変えたら、別の回として鳴らし直す
                            sig = "|".join([action.get("sound") or "", f"{action.get('volume')}",
                                            ",".join(o["id"] for o in action.get("outputs") or [])])
                            key = f"{sched['id']}|{when.isoformat()}|{sig}"
                            desired[key] = {"action": action,
                                            "settings": settings, "until": end, "label": sched["name"]}
                            names[key] = (sched, when, end)
        for key in sync(desired):
            sched, when, end = names[key]
            self.log("fired", f"{sched['name']} を再生しました（{end:%H:%M} まで繰り返し）", schedule_id=sched["id"])
            if not sched.get("source"):
                self.store.mark_fired(sched["id"], when)

    def clean_past_once(self, today: date) -> list[str]:
        """日付が昨日以前の「1回だけ」の予定を消す（1 日 1 回）。今日の分はタイムラインで結果を見られるよう残す。

        繰り返しの予定の「この日だけオフ」と、カレンダー連携の「この回は読み上げない」も、過ぎた日のものを捨てる。
        """
        removed = []
        self._prune_skips(today)
        for s in self.store.schedules():
            if s.get("kind") != "once" or (s.get("date") or "9999") >= today.isoformat():
                continue
            try:
                self.store.delete(s["id"])
            except KeyError:
                continue
            removed.append(s["name"])
            self.log("info", f"過ぎた1回だけの予定「{s['name']}」（{s['date']}）を削除しました")
        return removed

    def _prune_skips(self, today: date) -> None:
        for s in self.store.schedules():
            dates = s.get("skip_dates") or []
            keep = [d for d in dates if d >= today.isoformat()]
            if keep != dates:
                try:
                    self.store.patch(s["id"], {"skip_dates": keep})
                except (KeyError, ValueError):
                    pass
        cal = self.store.settings.get("calendar") or {}
        muted = cal.get("muted") or []
        keep = calendarfeed.prune_muted(muted, today)
        if keep != muted:
            self.store.update_settings({"calendar": {"muted": keep}})

    def _prefetch(self, now: datetime, settings: dict) -> None:
        """もうすぐ鳴る予定の読み上げを、再生層に先に作らせる。"""
        prefetch = getattr(self.player, "prefetch", None)
        if prefetch is None:
            return
        hi = now + timedelta(seconds=PREFETCH_AHEAD)
        for sched in self.all_schedules(settings):
            if not sched.get("enabled"):
                continue
            for when, tag, lead in events_between(sched, now, hi):
                key = f"{sched['id']}|{when.isoformat()}|{tag}{lead}"
                if key in self._prefetched:
                    continue
                self._prefetched.add(key)
                prefetch(self.action_for(sched, tag, lead, settings, when=when), settings=settings)
        if len(self._prefetched) > 4000:
            self._prefetched = set(list(self._prefetched)[-1000:])
        if self.talk and self.weather:
            # お出かけの最初のお知らせは、AI に言い回しを早めに作らせておく（action_for が作り始める）
            for sched in self.all_schedules(settings):
                if not sched.get("enabled") or not sched.get("outing"):
                    continue
                for when, tag, lead in events_between(sched, now, now + timedelta(seconds=outingtalk.AHEAD)):
                    if outingtalk.first_of_the_morning(sched, tag, lead):
                        self.action_for(sched, tag, lead, settings, when=when)
        if self.proverbs:
            # ことわざも、AI に使い方を早めに作らせておく（action_for がその回のことわざを決めて作り始める）
            for sched in self.all_schedules(settings):
                if not sched.get("enabled") or not sched.get("proverb"):
                    continue
                for when, tag, lead in events_between(sched, now, now + timedelta(seconds=proverbs.AHEAD)):
                    if outingtalk.first_of_the_morning(sched, tag, lead):
                        self.action_for(sched, tag, lead, settings, when=when)

    def _fire(self, sched: dict, when: datetime, tag: str, lead: int, now, settings) -> None:
        if tag == "main" and sched.get("until"):
            return   # 繰り返しの本番は _sync_loops が鳴らす（予告はふつうに鳴らす）
        name = sched["name"]
        label = event_label(name, tag, lead)
        if sched.get("source") == "calendar":
            label = f"カレンダー: {name}"
        behind = (now - when).total_seconds()

        if behind > self.grace:
            self.log("missed", f"{label}: {when:%m/%d %H:%M} の予定を過ぎていたため鳴らしませんでした"
                               f"（{int(behind // 60)}分遅れ）", schedule_id=sched["id"])
            return
        if not settings.get("master_enabled", True):
            self.log("skipped", f"{label}: 全体がオフのためスキップしました", schedule_id=sched["id"])
            return
        if in_quiet_hours(settings, when):
            self.log("skipped", f"{label}: 禁止時間のためスキップしました", schedule_id=sched["id"])
            return

        action = self.action_for(sched, tag, lead, settings, when=when)
        self.log("fired", f"{label} を再生しました", schedule_id=sched["id"])
        self.player.play(action, settings=settings, label=label, queue=True)
        if sched.get("source"):
            return  # 保存していない予定（カレンダー・AI）なので、前回の記録も単発のオフもない
        self.store.mark_fired(sched["id"], when)

        if sched["kind"] == "once" and tag == "main":
            try:
                self.store.patch(sched["id"], {**sched, "enabled": False})
                self.log("info", f"{name}: 単発の予定なのでオフにしました", schedule_id=sched["id"])
            except KeyError:
                pass

    def action_for(self, sched: dict, tag: str, lead: int, settings: dict,
                   when: datetime | None = None) -> dict:
        """鳴らす中身。when はその回の時刻（予告なら予告の時刻）。お出かけ参考情報もここで足す。"""
        if tag == "main":
            action = sched["action"]
        elif tag == "late":
            # 「学校の時間を、3分過ぎています。」声と音量は本番に合わせる
            main = sched["action"]
            action = {"type": "both", "sound": LATE_SOUND,
                      "text": late_text(sched["name"], lead),
                      "voice": main.get("voice") or settings.get("default_voice"),
                      "rate": main.get("rate") or settings.get("speak_rate", 180),
                      "volume": main.get("volume", settings.get("default_volume")), "repeat": 1}
        else:
            action = dict(sched.get("lead_action") or {"type": "sound", "sound": "builtin:melody_notice"})
            if action.pop("speak_remaining", False):
                text = f"{sched['name']}まで、あと{lead}分です。"
                action = {"type": "both", "sound": action.get("sound"), "text": text,
                          "voice": action.get("voice") or settings.get("default_voice"),
                          "rate": settings.get("speak_rate", 180),
                          "volume": action.get("volume", settings.get("default_volume")), "repeat": 1}
        if sched.get("outputs"):
            action = {**action, "outputs": sched["outputs"]}   # 鳴らす場所（AirPlay など）。予告も同じ場所で
        if sched.get("outing") and self.weather and tag != "late":
            # 出かける時刻（予告なら本番の時刻）からの天気と服装を、読み上げのあとに足す
            when = when or datetime.now()
            leave = when + timedelta(minutes=lead) if tag == "lead" else when
            full = outingtalk.first_of_the_morning(sched, tag, lead)
            extra = self.weather.outing(leave, settings=settings, full=full)
            then = []
            if extra and full and self.talk:
                extra, then = self.talk.get(settings, outingtalk.when_key(sched, leave), extra, leave.date(),
                                            action.get("voice") or settings.get("default_voice") or "")
            if extra:
                action = dict(action)
                if then:
                    action["then"] = then
                if action.get("type") in ("speak", "both") and (action.get("text") or "").strip():
                    action["text"] = action["text"].rstrip() + " " + extra
                else:
                    action.update(type="both" if action.get("sound") else "speak", text=extra,
                                  voice=action.get("voice") or settings.get("default_voice"),
                                  rate=action.get("rate") or settings.get("speak_rate", 180))
        if sched.get("proverb") and self.proverbs and tag != "late" \
                and outingtalk.first_of_the_morning(sched, tag, lead):
            # 今日のことわざを、その回の最初のお知らせのいちばん最後に読む（試聴では次のことわざを見るだけ）
            key = None
            if when:
                at = when + timedelta(minutes=lead) if tag == "lead" else when
                key = f"{sched.get('id')}|{at:%Y-%m-%d %H:%M}"
            voice = action.get("voice") or settings.get("default_voice") or ""
            parts = self.proverbs.get(settings, key, voice)
            action = dict(action)
            if action.get("type") in ("speak", "both") and (action.get("text") or "").strip():
                action["then"] = list(action.get("then") or []) + parts
            else:
                action.update(type="both" if action.get("sound") else "speak", text=parts[0]["text"],
                              then=parts[1:], voice=voice,
                              rate=action.get("rate") or settings.get("speak_rate", 180))
        return action

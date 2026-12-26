"""音の再生（afplay）と読み上げ（say / Qwen3-TTS / AivisSpeech）。すべてこの Mac の中だけで完結する。"""

from __future__ import annotations

import json
import os
import random
import select
import re
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timedelta
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

from . import neural, tones
from .speechcache import SpeechCache

SYSTEM_SOUND_DIRS = (
    Path("/System/Library/Sounds"),
    Path("/Library/Sounds"),
    Path.home() / "Library/Sounds",
)
AUDIO_EXT = {".wav", ".aiff", ".aif", ".mp3", ".m4a", ".aac", ".caf", ".flac", ".ogg", ".mp4"}
SAFE_NAME = re.compile(r"^[^/\\\x00]{1,120}$")
JOB_KEEP = 50
# 声の一覧に出す言語（ロケールの先頭）。ほかの言語の声は使わないので出さない
VOICE_LANGS = ("ja", "en")


# 鳴らす場所で「この Mac」を表す id
MAC = "mac"
# AirPlay の機器が鳴り始めるまでの遅れ（秒）。この Mac でも一緒に鳴らすときは、これだけ待ってから鳴らす
AIRPLAY_DELAY = 2.0
AIRPLAY_CONNECT_TIMEOUT = 20.0
LOOP_RETRY = 30.0   # 繰り返しの途中で機器が切れたら、何秒後につなぎ直すか
LOOP_DEVICE_RETRY = 300.0   # 時間帯の中で、見つからない機器を何秒ごとに探し直すか


def outputs_of(action: dict) -> list[dict]:
    """鳴らす場所の一覧。空ならこの Mac。古い形（output 1 つ）も読む。"""
    outs = action.get("outputs")
    if outs is None and action.get("output"):
        outs = [action["output"]]
    return [o for o in outs or [] if isinstance(o, dict) and o.get("id")]


def mac_volume(action: dict, volume: float) -> float:
    """この Mac で鳴らす音量。鳴らす場所の「この Mac」に音量があればそれ、無ければ予定の音量。"""
    for o in outputs_of(action):
        if o["id"] == MAC and o.get("volume") is not None:
            return float(o["volume"])
    return volume


def sound_seconds(path: str) -> float | None:
    """音声ファイルの長さ（秒）。分からなければ None。"""
    if path.lower().endswith(".wav"):
        try:
            with wave.open(path) as w:
                return w.getnframes() / w.getframerate()
        except (OSError, EOFError, wave.Error, ZeroDivisionError):
            return None
    try:
        out = subprocess.run(["afinfo", path], capture_output=True, text=True, timeout=5).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    m = re.search(r"estimated duration: ([\d.]+)", out)
    return float(m.group(1)) if m else None


def total_seconds(items: list[list[str]], repeat: int) -> float | None:
    """続けて鳴らすもの全部の長さ（秒）。1 つでも分からなければ None。"""
    each = [sound_seconds(argv[-1]) for argv in items]
    return None if None in each else round(sum(each) * repeat, 1)


class SoundNotFound(Exception):
    """指定されたサウンドが見つからない。"""


SAY_VOICES_TTL = 60   # say の声の一覧を、これより古ければ裏で取り直す（秒）


class Player:
    """再生を直列化し、停止できるようにする。

    afplay を subprocess で呼ぶ。1 つの再生ジョブが走っている間に新しい再生が
    来たら、古いジョブは止めて新しい方を鳴らす（鳴り続けて重なるのを防ぐ）。
    """

    def __init__(self, builtin_dir: Path, user_dir: Path, *, log=None,
                 tts: list | None = None, speech_cache: SpeechCache | None = None,
                 effects_dir: Path | None = None, airplay=None) -> None:
        self.builtin_dir = builtin_dir
        # 効果音ラボから取ってきた音（python3 -m sounder.effects）。sounds/effects/<分類>/
        self.effects_dir = effects_dir or builtin_dir.parent / "effects"
        self.user_dir = user_dir
        self._log = log or (lambda *a, **k: None)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._side: list[subprocess.Popen] = []   # 一緒に鳴っている AirPlay の補助プロセス
        # 「終わりの時刻まで繰り返す」予定の再生（キー → {"stop": Event, "procs": [...], "jid"}）。
        # ふつうの順番待ちとは別に鳴らす（1 時間鳴っていても、ほかの予定を待たせない）
        self._loops: dict[str, dict] = {}
        self._dismissed: set[str] = set()        # 停止ボタンで止めた繰り返し（その回はもう鳴らし直さない）
        self._job = 0
        # 同じ時刻に複数の予定が来ても打ち消し合わないよう、順番待ちに並べる
        self._queue: deque[tuple[dict, dict, str, str]] = deque()
        # 再生の記録（id → 状態）。「本当に鳴ったか」を画面から確かめるため。直近 JOB_KEEP 件だけ持つ
        self._jobs: OrderedDict[str, dict] = OrderedDict()
        self._draining = False
        self._tmpdir = Path(tempfile.mkdtemp(prefix="sounder-say-"))
        self.afplay = shutil.which("afplay")
        self.say = shutil.which("say")
        self._say_cache: tuple | None = None      # (say の場所, 取った時刻, 声の一覧)
        self._say_lock = threading.Lock()
        # 機械学習の読み上げエンジン（neural.NeuralTTS / neural.AivisTTS）
        self.tts = list(tts or [])
        # say で作った読み上げも取っておく（無ければ毎回作って消す）
        self.speech_cache = speech_cache
        # AirPlay（HomePod など）で鳴らす（airplay.AirPlay）。action["output"] があればこれで送る
        self.airplay = airplay

    # --- サウンドの解決 ---------------------------------------------------

    def resolve(self, ref: str) -> Path:
        """'builtin:ding' のような参照を実ファイルへ解決する。"""
        if not isinstance(ref, str) or not ref.strip():
            raise SoundNotFound("サウンドが指定されていません")
        ref = ref.strip()
        scheme, _, name = ref.partition(":")
        if not _:
            scheme, name = "builtin", ref

        if scheme == "builtin":
            path = self.builtin_dir / f"{name}.wav"
            if name not in tones.BUILTINS or not path.exists():
                raise SoundNotFound(f"内蔵サウンド {name!r} がありません")
            return path
        if scheme == "user":
            if not SAFE_NAME.match(name):
                raise SoundNotFound("ファイル名が不正です")
            path = (self.user_dir / name).resolve()
            if self.user_dir.resolve() not in path.parents or not path.is_file():
                raise SoundNotFound(f"アップロード済みの {name!r} がありません")
            return path
        if scheme == "system":
            if not SAFE_NAME.match(name):
                raise SoundNotFound("ファイル名が不正です")
            for d in SYSTEM_SOUND_DIRS:
                p = d / f"{name}.aiff"
                if p.is_file():
                    return p
            raise SoundNotFound(f"システムサウンド {name!r} がありません")
        if scheme == "effect":
            cat, _, fname = name.partition("/")
            if not (SAFE_NAME.match(cat) and SAFE_NAME.match(fname or "")):
                raise SoundNotFound("ファイル名が不正です")
            path = (self.effects_dir / cat / fname).resolve()
            if self.effects_dir.resolve() not in path.parents or not path.is_file():
                raise SoundNotFound(f"効果音 {name!r} がありません（python3 -m sounder.effects で取得）")
            return path
        if scheme == "random":
            # "random:button" は分類の全部から、"random:button/決定ボタンを押す" はその組から選ぶ
            cat, _, group = name.partition("/")
            pool = [self.effects_dir / c["category"] / f["file"]
                    for c in self._effect_categories() if c["category"] == cat
                    for f in c["files"] if not group or f["group"] == group]
            if not pool:
                raise SoundNotFound(f"ランダムに選べる効果音がありません: {name}")
            return random.choice(pool)
        if scheme == "file":
            path = Path(name).expanduser()
            if not path.is_absolute() or not path.is_file():
                raise SoundNotFound(f"ファイルが見つかりません: {name}")
            return path
        raise SoundNotFound(f"未知のサウンド指定です: {ref}")

    def _effect_categories(self) -> list[dict]:
        """取ってきた効果音を分類ごとに。ファイルが実際にあるものだけ。"""
        out = []
        if not self.effects_dir.is_dir():
            return out
        for manifest in sorted(self.effects_dir.glob("*/manifest.json")):
            try:
                m = json.loads(manifest.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            cat = manifest.parent.name
            files = []
            for f in m.get("files") or []:
                if SAFE_NAME.match(f.get("file") or "") and (manifest.parent / f["file"]).is_file():
                    title = f.get("title") or f["file"]
                    files.append({"file": f["file"], "title": title, "desc": f.get("desc") or "",
                                  "group": re.sub(r"\d+$", "", title).strip() or title})
            if files:
                out.append({"category": cat, "title": m.get("title") or cat, "files": files})
        return out

    def library(self) -> dict[str, list[dict]]:
        """Web UI に出すサウンド一覧。"""
        builtin = [
            {"ref": f"builtin:{k}", "label": label}
            for k, (label, _fn) in tones.BUILTINS.items()
            if (self.builtin_dir / f"{k}.wav").exists()
        ]
        system = []
        seen = set()
        for d in SYSTEM_SOUND_DIRS:
            if not d.is_dir():
                continue
            for p in sorted(d.glob("*.aiff")):
                if p.stem in seen:
                    continue
                seen.add(p.stem)
                system.append({"ref": f"system:{p.stem}", "label": p.stem})
        user = []
        if self.user_dir.is_dir():
            for p in sorted(self.user_dir.iterdir()):
                if p.is_file() and p.suffix.lower() in AUDIO_EXT:
                    user.append({
                        "ref": f"user:{p.name}",
                        "label": p.name,
                        "size": p.stat().st_size,
                    })
        effects, randoms = [], []
        for c in self._effect_categories():
            for f in c["files"]:
                effects.append({"ref": f"effect:{c['category']}/{f['file']}", "label": f["title"],
                                "sub": f["desc"], "category": c["title"]})
            randoms.append({"ref": f"random:{c['category']}", "category": c["title"],
                            "label": f"ランダム・{c['title']}（{len(c['files'])}種）"})
            groups: dict[str, int] = {}
            for f in c["files"]:
                groups[f["group"]] = groups.get(f["group"], 0) + 1
            for g, n in groups.items():
                if n >= 2:
                    randoms.append({"ref": f"random:{c['category']}/{g}", "category": c["title"],
                                    "label": f"ランダム・{g}（{n}種）"})
        return {"builtin": builtin, "system": system, "user": user,
                "effects": effects, "random": randoms}

    def voices(self) -> list[dict]:
        """読み上げに使える声（日本語と英語だけ）。機械学習の声（動いていれば）を先に、次に say の声。"""
        extra = [v for e in self.tts for v in e.voices()]
        return [v for v in extra + self._say_voices() if v["locale"].startswith(VOICE_LANGS)]

    def french_voices(self) -> list[dict]:
        """フランス語の say の声（「今日のフランス語」用。ふつうの声の一覧には出さない）。"""
        return [v for v in self._say_voices() if v["locale"].startswith("fr")]

    def sleep_idle_engines(self, idle_seconds: float) -> None:
        """しばらく使っていない機械学習のエンジンを止めて、メモリを空ける。"""
        for e in self.tts:
            e.sleep_if_idle(idle_seconds)

    def _engine_for(self, voice: str):
        return next((e for e in self.tts if e.handles(voice)), None)

    def _say_voices(self) -> list[dict]:
        """say の声の一覧。取るのに 0.4 秒ほどかかるので覚えておく。

        SAY_VOICES_TTL より古ければ、覚えている一覧をすぐ返して、裏で取り直す（画面を待たせない）。
        """
        def fresh(c):
            return time.monotonic() - c[1] < SAY_VOICES_TTL

        def usable(c):   # 古くても、声が入っていれば使える
            return bool(c) and c[0] == self.say and (bool(c[2]) or fresh(c))

        cached = self._say_cache
        if not usable(cached):
            with self._say_lock:   # 起動時の用意と重なったら、二重に取らずに待つ
                cached = self._say_cache
                if not usable(cached):
                    cached = self._say_cache = (self.say, time.monotonic(), self._list_say_voices())
        elif not fresh(cached) and self._say_lock.acquire(blocking=False):
            try:
                threading.Thread(target=self._refresh_say_voices, args=(cached,), daemon=True).start()
            except RuntimeError:   # スレッドを作れなかった。次に呼ばれたときに取り直す
                self._say_lock.release()
        return cached[2]

    def _refresh_say_voices(self, old: tuple) -> None:
        """裏で声の一覧を取り直す（_say_lock を持った状態で呼ばれ、終わったら放す）。"""
        try:
            # 取れなかったら前の一覧を使い続け、しばらくしてから試し直す
            self._say_cache = (old[0], time.monotonic(), self._list_say_voices() or old[2])
        finally:
            self._say_lock.release()

    def _list_say_voices(self) -> list[dict]:
        if not self.say:
            return []
        try:
            out = subprocess.run([self.say, "-v", "?"], capture_output=True,
                                 text=True, timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        voices, seen = [], set()
        for line in out.splitlines():
            # 例: "Kyoko (Japanese (Japan)) ja_JP    # こんにちは"
            # 名前に空白が入るものがあるので、ロケールと # を手がかりに切り出す
            m = re.match(r"^(.*?)\s+([a-z]{2,3}(?:[_-][A-Za-z]{2,4})?)\s*#", line)
            if not m:
                continue
            name = m.group(1).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            voices.append({"name": name, "locale": m.group(2)})
        voices.sort(key=lambda v: (not v["locale"].startswith("ja"), v["name"].lower()))
        return voices

    # --- 再生 -------------------------------------------------------------

    def _signal_group(self, proc: subprocess.Popen, sig: int) -> None:
        """プロセスグループごと止める。afplay が子を持つ場合も取り残さない。"""
        try:
            os.killpg(os.getpgid(proc.pid), sig)
        except OSError:
            try:
                proc.send_signal(sig)
            except OSError:
                pass

    def stop(self) -> None:
        """鳴っている音を止め、順番待ちも捨てる（画面の停止ボタン）。繰り返し中の予定も、その回は止める。"""
        self._cancel_queued()
        self._stop_current()
        with self._lock:
            keys = list(self._loops)
            self._dismissed.update(keys)
        for key in keys:
            self._stop_loop(key, "止めました（停止ボタン）")

    def _stop_current(self) -> None:
        """いま鳴っているものだけを止める（順番待ちはそのまま）。"""
        with self._lock:
            self._job += 1
            procs = [p for p in [self._proc, *self._side] if p]
            self._proc = None
            self._side = []
        for proc in procs:
            if proc.poll() is None:
                self._signal_group(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._signal_group(proc, signal.SIGKILL)

    def is_playing(self) -> bool:
        with self._lock:
            return bool(self._loops) or any(p.poll() is None for p in [self._proc, *self._side] if p)

    def _run(self, argv: list[str], job: int, timeout: float = 600.0) -> bool:
        """1 コマンドを実行する。途中で新しいジョブが来たら False を返す。"""
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, start_new_session=True)
        except OSError as exc:
            self._log("error", f"再生に失敗しました: {exc}")
            return False
        with self._lock:
            stale = job != self._job
            if not stale:
                self._proc = proc
        if stale:  # 待っている間に別の再生が始まっていた
            self._signal_group(proc, signal.SIGTERM)
            proc.communicate()
            return False
        try:
            _out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._signal_group(proc, signal.SIGKILL)
            proc.communicate()  # 後始末（パイプを閉じてゾンビを残さない）
            self._log("error", "再生が長すぎるため停止しました")
            return False
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
        self._last_rc = proc.returncode
        self._last_err = err.decode("utf-8", "replace").strip()[:200] if err else ""
        if proc.returncode not in (0, -15, 143) and err:
            self._log("error", f"再生エラー: {self._last_err}")
        return job == self._job

    def _say_to_file(self, text: str, voice: str, rate: int) -> Path | None:
        """say の出力を AIFF に落とす。音量を afplay 側で揃えるため。"""
        if not self.say:
            return None
        cached = None
        if self.speech_cache:
            cached = self.speech_cache.path(f"say:{voice}", rate, text)
            if self.speech_cache.get(cached):
                return cached
        out = self._tmpdir / f"say-{int(time.time()*1000)}-{threading.get_ident()}.wav"
        # WAVE + リトルエンディアン。AIFF はビッグエンディアンしか受け付けない
        argv = [self.say, "-o", str(out), "--file-format=WAVE", "--data-format=LEI16@22050"]
        if voice:
            argv += ["-v", voice]
        if rate:
            argv += ["-r", str(int(rate))]
        argv += ["--", text]
        try:
            r = subprocess.run(argv, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            self._log("error", f"読み上げの生成に失敗しました: {exc}")
            return None
        if r.returncode != 0 or not out.exists():
            msg = r.stderr.decode("utf-8", "replace").strip()[:200]
            self._log("error", f"読み上げの生成に失敗しました: {msg}")
            return None
        if cached:
            try:
                cached.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(out), cached)
                return self.speech_cache.adopt(cached)
            except OSError:
                pass
        return out

    # --- 再生の記録 ---------------------------------------------------------
    #
    # state: queued（順番待ち）→ preparing（読み上げを作っている）→ playing（鳴っている）
    #        → done（afplay が最後まで正常に終わった）/ stopped（止めた・次の再生に替わった）/ failed（理由つき）

    def job(self, jid: str) -> dict | None:
        with self._lock:
            j = self._jobs.get(jid)
            return dict(j) if j else None

    def jobs(self, kind: str | None = None, limit: int = 20) -> list[dict]:
        """新しい順。"""
        with self._lock:
            items = [dict(j) for j in reversed(self._jobs.values()) if not kind or j.get("kind") == kind]
        return items[:limit]

    def _mark(self, jid: str | None, **fields) -> None:
        if not jid:
            return
        with self._lock:
            j = self._jobs.get(jid)
            if j is None:
                return
            j.update(fields)
            j = dict(j)
        # 画面から読み上げたものは、結果を実行ログにも残す（あとから「鳴ったか」を確かめられるように）
        if j.get("kind") == "speak" and fields.get("state") in ("done", "failed", "stopped"):
            text = (j.get("text") or "")[:40]
            if j["state"] == "done":
                self._log("info", f"読み上げを再生しました（{j.get('seconds', 0)} 秒）：「{text}」")
            elif j["state"] == "failed":
                self._log("error", f"読み上げを再生できませんでした（{j.get('reason', '')}）：「{text}」")
            else:
                self._log("info", f"読み上げを止めました：「{text}」")
        # 予定で鳴らしたものも、最後まで鳴ったかを残す（「途中で切れた」と言われたときに確かめられるように）
        if j.get("kind") == "schedule" and fields.get("state") in ("done", "failed", "stopped"):
            label = j.get("label") or "予定"
            length = f"、音の長さ {j['length']} 秒" if j.get("length") else ""
            if j["state"] == "done":
                where = f"・{j['output']}" if j.get("output") else ""
                self._log("info", f"{label}: 最後まで鳴らしました（{j.get('seconds', 0)} 秒{length}{where}）"
                                  + (f"。{j['note']}" if j.get("note") else ""))
            elif j["state"] == "failed":
                self._log("error", f"{label}: 最後まで鳴らせませんでした（{j.get('reason', '')}{length}）")
            else:
                self._log("info", f"{label}: 途中で止めました（{j.get('reason', '')}{length}）")

    def system_volume(self) -> dict:
        """Mac 本体の出力の音量（0〜100）とミュート。分からなければ空。"""
        try:
            out = subprocess.run(["osascript", "-e", "get volume settings"], capture_output=True,
                                 text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
        m = re.search(r"output volume:(\d+|missing value).*output muted:(true|false)", out)
        if not m:
            return {}
        vol = int(m.group(1)) if m.group(1).isdigit() else None
        return {"volume": vol, "muted": m.group(2) == "true"}

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="milliseconds")

    def play(self, action: dict, *, settings: dict, label: str = "",
             queue: bool = False, kind: str = "") -> str:
        """action を非同期で再生する（呼び出し側はブロックしない）。再生の記録の id を返す。

        queue=True なら、鳴っているものの後ろに並べる（時刻が重なった予定用）。
        queue=False なら、鳴っているものを止めて今すぐ鳴らす（試聴用）。
        """
        if not queue:
            self._cancel_queued()
            self._stop_current()
        jid = uuid.uuid4().hex[:12]
        with self._lock:
            self._jobs[jid] = {"id": jid, "kind": kind or ("schedule" if queue else ""), "label": label, "state": "queued",
                               "text": action.get("text") if action.get("type") in ("speak", "both") else None,
                               "voice": action.get("voice") or settings.get("default_voice") or "",
                               "sound": action.get("sound") if action.get("type") in ("sound", "both") else None,
                               "created": self._now()}
            while len(self._jobs) > JOB_KEEP:
                self._jobs.popitem(last=False)
            self._queue.append((action, settings, label, jid))
            if self._draining:
                return jid
            self._draining = True
        threading.Thread(target=self._drain, name="player", daemon=True).start()
        return jid

    def _cancel_queued(self) -> None:
        with self._lock:
            dropped = [q[3] for q in self._queue]
            self._queue.clear()
        for jid in dropped:
            self._mark(jid, state="stopped", reason="順番待ちのまま取り消しました", finished=self._now())

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._draining = False
                    return
                action, settings, label, jid = self._queue.popleft()
            try:
                self.play_blocking(action, settings=settings, label=label, jid=jid)
            except Exception as exc:  # 1 件の失敗で順番待ちを止めない
                self._log("error", f"再生中にエラーが発生しました: {exc!r}")
                self._mark(jid, state="failed", reason=f"再生中にエラー: {exc!r}"[:200], finished=self._now())

    def play_blocking(self, action: dict, *, settings: dict, label: str = "",
                      jid: str | None = None) -> None:
        if not self.afplay:
            self._log("error", "afplay が見つかりません（macOS 以外では動きません）")
            self._mark(jid, state="failed", reason="afplay が見つかりません", finished=self._now())
            return
        self._stop_current()
        with self._lock:
            self._job += 1
            job = self._job

        atype = action.get("type", "sound")
        volume = action.get("volume", settings.get("default_volume", 0.6))
        local = mac_volume(action, volume)
        repeat = max(1, int(action.get("repeat", 1)))
        items: list[list[str]] = []

        problems: list[str] = []
        if atype in ("sound", "both"):
            try:
                path = self.resolve(action.get("sound", ""))
            except SoundNotFound as exc:
                self._log("error", f"{label}: {exc}")
                problems.append(str(exc))
                path = None
            if path:
                items.append([self.afplay, "-v", f"{local:.3f}", str(path)])

        if atype in ("speak", "both"):
            voice = action.get("voice") or settings.get("default_voice") or ""
            rate = action.get("rate") or settings.get("speak_rate") or 180
            self._mark(jid, state="preparing", voice_used=voice)
            # then: 続けて別の声で読む文（「今日のフランス語」の単語はフランス語の声で、など）
            parts = [(action["text"], voice)] + [(p.get("text") or "", p.get("voice") or voice)
                                                for p in action.get("then") or []]
            for text, v in parts:
                if not text.strip():
                    continue
                tmp = None
                if neural.is_neural(v):
                    engine = self._engine_for(v)
                    tmp = engine.render(text, v, rate) if engine else None
                    if tmp is None:
                        self._mark(jid, voice_used="say", fallback=True,
                                   note="選んだ声のエンジンが使えなかったので、標準の声で読みました")
                    v = ""  # 作れなかったら say のシステム既定の声で代わりに読む
                if tmp is None:
                    tmp = self._say_to_file(text, v, rate)
                    if tmp is None:
                        problems.append("読み上げの音声を作れませんでした")
                if tmp:
                    items.append([self.afplay, "-v", f"{local:.3f}", str(tmp)])

        if not items:
            self._mark(jid, state="failed", finished=self._now(),
                       reason="、".join(problems) or "鳴らすものがありません")
            return
        self._mark(jid, state="playing", started=self._now(), length=total_seconds(items, repeat))
        started = time.monotonic()
        outs = outputs_of(action)
        devices = [o for o in outs if o["id"] != MAC]
        mac = not outs or len(devices) < len(outs)     # この Mac でも鳴らすか（選んだときだけ）
        helper, used = None, []
        if devices:
            helper, used, failed = self._start_airplay(devices, volume, items, repeat, job, label)
            with self._lock:
                stale = job != self._job
            if stale and not helper:   # つないでいる間に止められた
                self._mark(jid, state="stopped", finished=self._now(),
                           reason="止めました（停止ボタンか、次の再生に替わりました）")
                return
            # つながらない機器があっても、選んでいない この Mac では鳴らさない
            if failed:
                self._mark(jid, missing=failed, note=f"「{'・'.join(failed)}」が見つからなかったので、そこでは鳴らしませんでした")
            if not helper and not mac:
                self._mark(jid, state="failed", finished=self._now(),
                           reason=f"「{'・'.join(failed)}」が見つからなかったので鳴らしませんでした")
                self._cleanup(items)
                return
            if helper and mac:
                time.sleep(AIRPLAY_DELAY)   # AirPlay は遅れて鳴り始めるので、この Mac もそれに合わせる
        result = self._play_local(items, repeat, job) if mac else None
        cut: list[str] = []       # 途中で切れて、つなぎ直しても最後まで鳴らせなかった機器
        if helper:
            stopped, cut = self._wait_airplay(helper, job, devices, used, label)
            if stopped and result is None:
                result = "stopped"
        if result == "stopped":
            self._mark(jid, state="stopped", finished=self._now(),
                       reason="止めました（停止ボタンか、次の再生に替わりました）")
            return
        if result and result.startswith("failed:"):
            self._mark(jid, state="failed", finished=self._now(), reason=result[7:])
            return
        if cut:
            note = f"「{'・'.join(cut)}」は途中で切れました"
            used = [n for n in used if n not in cut]
            if not used and not mac:
                self._mark(jid, state="failed", finished=self._now(), cut=cut, reason=note)
                self._cleanup(items)
                return
            before = (self.job(jid) or {}).get("note")
            self._mark(jid, cut=cut, note="。".join(x for x in (before, note) if x))
        length = (self.job(jid) or {}).get("length")
        if mac and not devices and length and time.monotonic() - started < length - 1:
            self._mark(jid, note="音の長さより早く終わったので、途中で切れたかもしれません")
        if mac:
            used.append("この Mac")
        self._mark(jid, state="done", finished=self._now(), seconds=round(time.monotonic() - started, 1),
                   **({"output": "・".join(used)} if devices else {}),
                   **({"reason": "、".join(problems)} if problems else {}))
        self._cleanup(items)

    def _play_local(self, items: list[list[str]], repeat: int, job: int) -> str | None:
        """この Mac（afplay）で鳴らす。最後まで鳴らせたら None、止められたら "stopped"、失敗は "failed:理由"。"""
        for r in range(repeat):
            if r:
                time.sleep(0.45)
                with self._lock:
                    if job != self._job:
                        return "stopped"
            for argv in items:
                if not self._run(argv, job):
                    return "stopped"
                if getattr(self, "_last_rc", 0) not in (0,):
                    return (f"failed:afplay が失敗しました（終了コード {self._last_rc}）"
                            + (f": {self._last_err}" if self._last_err else ""))
        return None

    def _start_airplay(self, devices: list[dict], volume: float, items: list[list[str]], repeat: int,
                       job: int, label: str):
        """AirPlay の機器へ送り始める。(補助プロセス or None, つながった機器名, つながらなかった機器名) を返す。

        補助スクリプトは、つなぎ終えたところで {"connected": [...], "failed": [...]} を 1 行出してから鳴らす。
        """
        names = {d["id"]: d.get("name") or d["id"] for d in devices}
        if not (self.airplay and self.airplay.available()):
            self._log("error", f"{label}: AirPlay の部品が無いので、AirPlay の機器では鳴らせません")
            return None, [], list(names.values())
        files = [argv[-1] for argv in items] * repeat
        try:
            proc = subprocess.Popen(self.airplay.argv(devices, volume, files), stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, start_new_session=True)
        except OSError as exc:
            self._log("error", f"{label}: AirPlay で鳴らせませんでした: {exc}")
            return None, [], list(names.values())
        with self._lock:
            if job != self._job:
                self._signal_group(proc, signal.SIGTERM)
                proc.communicate()
                return None, [], []
            self._side.append(proc)
        line = b""
        if select.select([proc.stdout], [], [], AIRPLAY_CONNECT_TIMEOUT)[0]:
            line = proc.stdout.readline()
        try:
            res = json.loads(line or b"{}")
        except ValueError:
            res = {}
        ok = [names.get(i, i) for i in res.get("connected") or []]
        failed = [n for i, n in names.items() if n not in ok]
        if failed:
            err = ""
            if not ok:   # どれにもつながらなかった。補助プロセスはもう終わる
                self._forget(proc)
                try:
                    _out, e = proc.communicate(timeout=5)
                    err = e.decode("utf-8", "replace").strip()[:200]
                except subprocess.TimeoutExpired:
                    self._signal_group(proc, signal.SIGKILL)
                    proc.communicate()
            self._log("error", f"{label}: AirPlay「{'・'.join(failed)}」で鳴らせませんでした"
                               + (f"（{err}）" if err else ""))
            if not ok:
                return None, [], failed
        return proc, ok, failed

    def _wait_airplay(self, proc: subprocess.Popen, job: int, devices: list[dict], used: list[str],
                      label: str) -> tuple[bool, list[str]]:
        """AirPlay の補助プロセスが終わるのを待つ。(途中で止められたか, 最後まで鳴らせなかった機器名) を返す。"""
        err = b""
        try:
            while True:
                with self._lock:
                    if job != self._job:
                        break
                try:
                    _out, err = proc.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            self._forget(proc)
        if proc.poll() is None:   # 止められた（停止ボタン・次の再生）
            self._signal_group(proc, signal.SIGTERM)
            proc.communicate()
            return True, []
        with self._lock:
            if job != self._job:
                return True, []
        lines = err.decode("utf-8", "replace").strip().splitlines()
        cut: list[str] = []
        if proc.returncode != 0:
            names = {d["id"]: d.get("name") or d["id"] for d in devices}
            cut = list(used)       # どの機器か分からなければ（補助プロセスごと落ちたなど）すべて
            if lines and lines[-1].startswith("RESULT "):
                try:
                    cut = [names.get(i, i) for i in json.loads(lines.pop()[7:])["cut"]]
                except (ValueError, KeyError, TypeError):
                    pass
        detail = " / ".join(x for x in lines if x.startswith(("送れません", "鳴り終わった", "つな")))[:300]
        if cut:
            self._log("error", f"{label}: AirPlay「{'・'.join(cut)}」が途中で切れました"
                               + (f"（{detail or ' / '.join(lines)[:300]}）" if lines else ""))
        elif detail:
            self._log("info", f"{label}: AirPlay の接続が切れましたが、続きまで鳴らしました（{detail}）")
        return False, cut

    # --- 終わりの時刻まで繰り返す ---------------------------------------------

    def sync_loops(self, desired: dict[str, dict]) -> list[str]:
        """いま鳴っているべき繰り返しを渡してもらい、足りないものを始め、要らなくなったものを止める。

        desired: キー → {"action", "settings", "until"(datetime), "label"}。始めたキーを返す。
        """
        with self._lock:
            running = set(self._loops)
            self._dismissed &= set(desired)       # 時間帯が終わったら、停止ボタンの記憶も消す
            todo = [k for k in desired
                    if k not in running and k not in self._dismissed]
        for key in running - set(desired):
            self._stop_loop(key, "予定の時間帯が終わったか、予定が変わりました", done=True)
        for key in todo:
            self._start_loop(key, desired[key])
        return todo

    def looping(self) -> list[str]:
        with self._lock:
            return list(self._loops)

    def _start_loop(self, key: str, spec: dict) -> None:
        action, label = spec["action"], spec.get("label", "")
        jid = uuid.uuid4().hex[:12]
        entry = {"stop": threading.Event(), "procs": [], "jid": jid}
        with self._lock:
            self._loops[key] = entry
            self._jobs[jid] = {"id": jid, "kind": "loop", "label": label, "state": "playing",
                               "sound": action.get("sound"), "text": None, "voice": "",
                               "until": spec["until"].isoformat(timespec="seconds"),
                               "created": self._now(), "started": self._now()}
            while len(self._jobs) > JOB_KEEP:
                self._jobs.popitem(last=False)
        threading.Thread(target=self._loop_body, args=(key, spec, entry), name="loop", daemon=True).start()

    def _stop_loop(self, key: str, reason: str, done: bool = False) -> None:
        with self._lock:
            entry = self._loops.pop(key, None)
        if not entry:
            return
        entry["stop"].set()
        for proc in list(entry["procs"]):
            if proc.poll() is None:
                self._signal_group(proc, signal.SIGTERM)
        self._mark(entry["jid"], state="done" if done else "stopped", reason=reason, finished=self._now())

    def _loop_body(self, key: str, spec: dict, entry: dict) -> None:
        """時間帯が終わるまで鳴らし続ける。選んだ場所だけで鳴らし、見つからない機器は時間内に探し直す。"""
        action, label, until = spec["action"], spec.get("label", ""), spec["until"]
        stop = entry["stop"]
        volume = action.get("volume", spec.get("settings", {}).get("default_volume", 0.6))
        local = mac_volume(action, volume)
        try:
            path = self.resolve(action.get("sound", ""))
        except SoundNotFound as exc:
            self._log("error", f"{label}: {exc}")
            with self._lock:
                self._loops.pop(key, None)
                self._dismissed.add(key)       # 毎秒やり直さない
            self._mark(entry["jid"], state="failed", reason=str(exc), finished=self._now())
            return
        outs = outputs_of(action)
        devices = [o for o in outs if o["id"] != MAC]
        mac = not outs or len(devices) < len(outs)     # この Mac は選んだときだけ鳴らす
        names = {d["id"]: d.get("name") or d["id"] for d in devices}
        missing = [d["id"] for d in devices]           # いま鳴っていない機器
        helpers: dict = {}                              # 補助プロセス → それで鳴らしている機器の id
        state = {"next_try": 0.0, "reported": False, "played": mac}

        def connect() -> None:
            """見つかっていない機器に（もう一度）つなぐ。"""
            state["next_try"] = time.monotonic() + LOOP_DEVICE_RETRY
            if not (self.airplay and self.airplay.available()):
                if not state["reported"]:
                    self._log("error", f"{label}: AirPlay の部品が無いので、AirPlay の機器では鳴らせません")
                    state["reported"] = True
                return
            argv = self.airplay.argv([d for d in devices if d["id"] in missing], volume, [str(path)])
            argv[argv.index("--"):argv.index("--")] = ["--until", f"{until.timestamp():.0f}"]
            try:
                proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        start_new_session=True)
            except OSError as exc:
                self._log("error", f"{label}: AirPlay で鳴らせませんでした: {exc}")
                return
            entry["procs"].append(proc)
            ok: list[str] = []
            if select.select([proc.stdout], [], [], AIRPLAY_CONNECT_TIMEOUT)[0]:
                try:
                    ok = [i for i in json.loads(proc.stdout.readline() or b"{}").get("connected") or []
                          if i in missing]
                except ValueError:
                    ok = []
            if ok:
                helpers[proc] = ok
                for i in ok:
                    missing.remove(i)
                state["played"] = True
                if state["reported"]:
                    self._log("info", f"{label}: AirPlay「{'・'.join(names[i] for i in ok)}」が見つかったので鳴らし始めました")
            else:
                self._signal_group(proc, signal.SIGTERM)
                proc.communicate()
                entry["procs"].remove(proc)
            if missing and not state["reported"]:
                self._log("error", f"{label}: AirPlay「{'・'.join(names[i] for i in missing)}」が見つからないので、"
                                   f"{LOOP_DEVICE_RETRY / 60:.0f} 分ごとに探し直します（見つかるまでそこでは鳴らしません）")
                state["reported"] = True

        def show() -> None:
            used = [names[i] for ids in helpers.values() for i in ids] + (["この Mac"] if mac else [])
            self._mark(entry["jid"], output="・".join(used),
                       missing=[names[i] for i in missing],
                       note=(f"「{'・'.join(names[i] for i in missing)}」が見つからないので探し直しています"
                             if missing else None))

        if devices:
            connect()
            if helpers and mac:
                stop.wait(AIRPLAY_DELAY)   # AirPlay は遅れて鳴り始めるので、この Mac もそれに合わせる
        show()
        local_thread = None
        if mac:
            local_thread = threading.Thread(target=self._loop_local, args=(path, local, until, entry, label),
                                            name="loop-mac", daemon=True)
            local_thread.start()
        while not stop.is_set() and datetime.now() < until - timedelta(seconds=0.2):
            changed = False
            for proc in [p for p in helpers if p.poll() is not None]:   # 途中で切れた機器（Wi-Fi が切れたなど）
                ids = helpers.pop(proc)
                _out, err = proc.communicate()
                entry["procs"].remove(proc)
                self._log("error", f"{label}: AirPlay「{'・'.join(names[i] for i in ids)}」が途中で切れました"
                                   + (f"（{err.decode('utf-8', 'replace').strip()[:200]}）" if err else ""))
                missing.extend(ids)
                state["next_try"] = time.monotonic() + LOOP_RETRY
                state["reported"] = True
                changed = True
            if missing and time.monotonic() >= state["next_try"]:
                connect()
                changed = True
            if changed:
                show()
            stop.wait(0.5)
        for proc in list(helpers):
            if proc.poll() is None:
                self._signal_group(proc, signal.SIGTERM)
            proc.communicate()
        if local_thread:
            local_thread.join()
        with self._lock:
            mine = self._loops.get(key) is entry
            if mine:
                del self._loops[key]
                self._dismissed.add(key)       # 時間帯の最後まで見届けた
        if mine:
            if state["played"]:
                self._mark(entry["jid"], state="done", finished=self._now())
            else:
                self._mark(entry["jid"], state="failed", finished=self._now(),
                           reason=f"「{'・'.join(names[i] for i in missing)}」が時間内に見つからなかったので鳴らしませんでした")

    def _loop_local(self, path: Path, volume: float, until: datetime, entry: dict, label: str) -> None:
        """この Mac（afplay）で until まで繰り返す。afplay は -t で長さを切れるので、鳴り終わるたびに先頭から。"""
        stop = entry["stop"]
        while not stop.is_set():
            left = (until - datetime.now()).total_seconds()
            if left <= 0.2:
                break
            try:
                proc = subprocess.Popen([self.afplay, "-v", f"{volume:.3f}", "-t", f"{left:.1f}", str(path)],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
            except OSError as exc:
                self._log("error", f"{label}: 再生に失敗しました: {exc}")
                break
            entry["procs"].append(proc)
            if stop.is_set():
                self._signal_group(proc, signal.SIGTERM)
            proc.wait()
            entry["procs"].remove(proc)
            if proc.returncode not in (0,) and not stop.is_set():
                stop.wait(1.0)        # すぐ失敗するときに空回りしない

    def _forget(self, proc: subprocess.Popen) -> None:
        with self._lock:
            if proc in self._side:
                self._side.remove(proc)

    def _cleanup(self, items: list[list[str]]) -> None:
        # say の一時ファイルを片付ける
        for argv in items:
            p = Path(argv[-1])
            if p.parent == self._tmpdir:
                try:
                    os.unlink(p)
                except OSError:
                    pass

    def prefetch(self, action: dict, *, settings: dict) -> None:
        """もうすぐ鳴る予定の読み上げを先に作っておく（機械学習の声は生成に数秒かかるため）。"""
        if action.get("type") not in ("speak", "both"):
            return
        voice = action.get("voice") or settings.get("default_voice") or ""
        rate = action.get("rate") or settings.get("speak_rate") or 180
        parts = [(action.get("text") or "", voice)] + [(p.get("text") or "", p.get("voice") or voice)
                                                     for p in action.get("then") or []]
        for text, v in parts:
            engine = self._engine_for(v)
            if engine and text.strip():
                threading.Thread(target=engine.render, args=(text, v, rate),
                                 name="tts-prefetch", daemon=True).start()

    # --- アップロード -----------------------------------------------------

    def save_upload(self, filename: str, data: bytes) -> dict:
        name = os.path.basename(filename or "").strip()
        if not name or not SAFE_NAME.match(name) or name.startswith("."):
            raise SoundNotFound("ファイル名が不正です")
        ext = Path(name).suffix.lower()
        if ext not in AUDIO_EXT:
            raise SoundNotFound(f"対応していない拡張子です（{', '.join(sorted(AUDIO_EXT))}）")
        self.user_dir.mkdir(parents=True, exist_ok=True)
        path = self.user_dir / name
        stem, i = Path(name).stem, 1
        while path.exists():
            path = self.user_dir / f"{stem}-{i}{ext}"
            i += 1
        path.write_bytes(data)
        return {"ref": f"user:{path.name}", "label": path.name, "size": len(data)}

    def delete_upload(self, name: str) -> None:
        if not SAFE_NAME.match(name or ""):
            raise SoundNotFound("ファイル名が不正です")
        path = (self.user_dir / name).resolve()
        if self.user_dir.resolve() not in path.parents or not path.is_file():
            raise SoundNotFound("ファイルが見つかりません")
        path.unlink()

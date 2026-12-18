from __future__ import annotations
import threading, queue, numpy as np
from zero.config import load_config
from zero.audio import Mic
from zero.wake import WakeListener, FrameBuffer
from zero.stt import Recorder, Transcriber
from zero.voice import Voice
from zero.memory import Store
from zero.brain import Brain
from zero.hud import Hud
from zero.confirm import is_affirmative, contains_phrase

# Hard exit phrases close the conversation window (whole-word match, so
# "nonstop" or "stopwatch" no longer count as "stop").
EXIT_PHRASES = ("stop", "go to sleep", "that's all", "don't interfere",
                "do not interfere", "leave me")


class Orchestrator:
    def __init__(self, demo: bool = False) -> None:
        self.cfg = load_config("config.toml")
        if demo:
            self.cfg.demo.enabled = True
        self.demo = self.cfg.demo.enabled
        self.hud = Hud(self.cfg.hud.ws_port, self.cfg.hud.http_port, demo=self.demo)
        self.hud.start()
        self.mic = Mic()
        self.wake = WakeListener(self.cfg.wake.model, self.cfg.wake.threshold)
        self.fb = FrameBuffer(1280)
        self.rec = Recorder(self.cfg.stt.min_silence_ms)
        self.stt = Transcriber(self.cfg.stt.model, self.cfg.stt.device, self.cfg.stt.compute_type,
                               self.cfg.stt.no_speech_max, self.cfg.stt.logprob_min)
        self.voice = Voice(self.cfg.voice.lang_code, self.cfg.voice.voice, self.cfg.voice.speed)
        self.store = Store()
        self._answer_q: queue.Queue[str] = queue.Queue()
        self.brain = Brain(self.cfg, self.store,
                           confirm_aloud=self._confirm_aloud,
                           on_text=lambda t: self.voice.speak(t))
        # Barge-in: a SECOND wake detector that runs while Zero is thinking/speaking,
        # so saying "zero" mid-reply cuts it off and re-arms listening.
        self.barge = WakeListener(self.cfg.wake.model, self.cfg.wake.threshold)
        self._interrupt = threading.Event()
        self._barge_stop = threading.Event()
        self._barge_thread = None

    def _log(self, role: str, text: str) -> None:
        if not self.demo:                   # demo: don't store other people's speech
            self.store.log_turn(role, text)

    def _state(self, status, activity=""):
        self.hud.push_state({"status": status, "activity": activity})

    # ~31 frames/sec (512 samples @ 16 kHz). Idle-frame budgets:
    _IDLE_FIRST = 330      # ~10.5 s to start speaking after wake
    _IDLE_FOLLOWUP = 200   # ~6.5 s to answer / continue without re-waking
    _IDLE_CONFIRM = 200    # ~6.5 s to say yes/no, else treated as "no"

    def _confirm_aloud(self, question: str) -> bool:
        self._state("speaking", question); self.voice.speak(question)
        text = self._listen_once(self._IDLE_CONFIRM)   # silence/timeout -> deny
        return is_affirmative(text)       # short, whole-word yes; any negation -> no

    def _listen_once(self, max_idle_frames: int = 0) -> str:
        """Capture one utterance. Flushes stale audio first so it hears *fresh*
        speech. If max_idle_frames>0, return '' when no speech starts in time."""
        self.rec.reset()
        self.mic.flush()
        idle = 0
        for chunk in self.mic.frames():
            utter = self.rec.feed(chunk)
            if utter is not None:
                return self.stt.transcribe(utter)
            if max_idle_frames:
                if self.rec._collecting:
                    idle = 0
                else:
                    idle += 1
                    if idle >= max_idle_frames:
                        return ""
        return ""

    def _start_barge_monitor(self) -> None:
        """Watch the mic for the wake word while Zero is busy (thinking/speaking).
        On a hit: cut playback, interrupt the brain so ask() returns, flag it.
        Sole mic consumer during this window (the run loop / _listen_once are not
        reading), so no frames are stolen."""
        self._interrupt.clear()
        self._barge_stop.clear()
        self.barge.reset()
        fb = FrameBuffer(1280)

        def _monitor():
            for chunk in self.mic.frames():
                if self._barge_stop.is_set():
                    return
                for frame in fb.push(chunk):
                    if self.barge.feed(frame):
                        self._interrupt.set()
                        self.voice.stop()       # cut speech immediately
                        self.brain.interrupt()  # end generation so ask() unblocks
                        return

        self._barge_thread = threading.Thread(target=_monitor, daemon=True)
        self._barge_thread.start()

    def _stop_barge_monitor(self) -> None:
        self._barge_stop.set()
        t = self._barge_thread
        if t is not None:
            t.join(timeout=1.5)
            self._barge_thread = None

    def run(self) -> None:
        self.mic.start(); self._state("idle")
        for chunk in self.mic.frames():
            for frame in self.fb.push(chunk):
                if self.wake.feed(frame):
                    self._handle_turn()

    def _handle_turn(self) -> None:
        """One wake opens a conversation: keep listening for follow-ups (no wake
        word) until Ahmad goes quiet, then return to wake-listening."""
        follow = False
        while True:
            self._state("listening")
            text = self._listen_once(self._IDLE_FOLLOWUP if follow else self._IDLE_FIRST)
            if not text:
                break
            # Hard exit phrases close the conversation window immediately — no brain
            # call, no reply, back to wake-listening. Added 2026-07-11 after Zero kept
            # interfering while Ahmad thought aloud ("stop... don't interfere me again").
            if contains_phrase(text, EXIT_PHRASES):
                self._log("user", text)
                break
            self._log("user", text)
            self._state("thinking", text)
            self._start_barge_monitor()     # listen for "zero" during thinking + speaking
            try:
                reply = self.brain.ask(text)
            except Exception:
                self._stop_barge_monitor()
                if not self._interrupt.is_set():
                    self.voice.speak("Apologies, Ahmad, I hit an error.")
                    break
                reply = ""
            else:
                self._stop_barge_monitor()
            if self._interrupt.is_set():
                # Ahmad said "zero" mid-reply → drop the rest, re-arm and listen now.
                self.voice.stop()
                self._state("listening")
                follow = False              # fresh window, as if just woken
                continue
            self._log("assistant", reply or "")
            if self.demo:
                break                       # demo: wake word required on every turn
            follow = True
        self.mic.flush()            # drop audio captured during the turn
        self._state("idle")

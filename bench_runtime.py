"""Join event updates and normal LCU polls without another thread, timer or HTTP loop."""
from dataclasses import replace
import time
import winsound

import requests

from bench_events import SESSION, Subscription
from bench_sniper import BenchConfig, BenchPolicy, Seat, allowed, hero_id
from lcu_client import flow_state, usable_id


def swap_bench(api, champion):
    """The only LCU write. Never accept a URL, path, redirect or untrusted origin."""
    if not isinstance(champion, str) or not hero_id(champion):
        raise ValueError("Invalid champion ID")
    if not api.session.auth or api.base != f"https://127.0.0.1:{int(api.port)}":
        raise ValueError("Expected authenticated local client")
    url = f"{api.base}{SESSION}/bench/swap/{champion}"
    response = api.session.post(url, verify=False, allow_redirects=False, timeout=(.4, 1))
    return response.status_code


class BenchRunner:
    def __init__(self, events, done):
        self.events = events
        self.done = done
        self.settings = (BenchConfig(), False)
        self.policy = BenchPolicy()
        self.paused_match = None
        self.draft_id = self.flow_id = self.match = ""
        self.stream = self.origin = self.last = None
        self.retry_after = 0.

    def configure(self, config, allow450):
        # Replace one immutable snapshot. Invalidate in-flight validation even on off/on.
        self.settings = (config, allow450)
        self.last = None

    def pause(self, match):
        self.paused_match = match

    def close(self):
        if self.stream is not None:
            self.stream.close()
        self.stream = self.origin = None

    def _subscribe(self, auth, match):
        if self.stream is None and time.monotonic() >= self.retry_after:
            try:
                self.stream = Subscription(*auth)
                self.origin = (auth, match)
            except (OSError, ValueError):
                self.retry_after = time.monotonic() + 10

    def _publish(self, seat):
        data = (self.policy.status, seat, self.stream is not None)
        if data != self.last:
            self.events.put(("bench", *data))
            self.last = data
        if self.policy.sound:
            self.policy.sound = False
            try:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except RuntimeError:
                pass

    def _observe(self, seat, settings):
        self.policy.observe(seat, settings[0], time.monotonic())
        if seat and seat.match == self.paused_match:
            self.policy.pause()
        self._publish(seat)

    def _seat(self, flow, draft, allow450, *, poll=False):
        seat = Seat.read(flow, draft, allow450)
        if not seat or not seat.match:
            return seat
        # Draft and gameflow IDs can disagree, arrive late or disappear temporarily.
        # Only an ordinary monitor poll may establish a new match.
        draft_id, flow_id = usable_id(draft.get("gameId")), flow.flow_game_id
        if draft_id and self.draft_id:
            same = draft_id == self.draft_id
        else:
            same = bool(flow_id and flow_id == self.flow_id)
        if not same and self.match and not poll:
            return None
        if not same:
            self.draft_id, self.flow_id, self.match = draft_id, flow_id, seat.match
        else:
            self.draft_id = draft_id or self.draft_id
            self.flow_id = flow_id or self.flow_id
        return replace(seat, match=self.match)

    def _commit(self, api, settings, original):
        # Recheck both endpoints after the delay. Never write from a cached or partial event.
        game = api.get("/lol-gameflow/v1/session")
        if not isinstance(game, dict):
            return None
        phase = game.get("phase") or api.get("/lol-gameflow/v1/gameflow-phase")
        flow = flow_state(phase, game)
        if not allowed(flow, settings[1]):
            return None
        seat = self._seat(flow, api.get(SESSION), settings[1])
        if not seat or seat.match != original.match or self.settings is not settings:
            return None
        self._observe(seat, settings)
        if self.done.is_set() or self.settings is not settings or seat.match == self.paused_match:
            return None
        key = self.policy.claim(time.monotonic())
        if key:
            try:
                code = swap_bench(api, key)
            except (requests.RequestException, OSError, ValueError):
                code = None  # A lost response may still have changed the client.
            self.policy.result(key, code)
            self._publish(seat)
        return seat

    def wait(self, monitor, interval):
        """Service the subscription during the monitor's existing inter-poll wait."""
        end = time.monotonic() + interval
        settings = self.settings
        config, allow450 = settings
        packet = monitor.bench_packet
        seat = None
        if config.enabled and packet and monitor.auth:
            flow, draft = packet
            seat = self._seat(flow, draft, allow450, poll=True)
        if not seat:
            self.close()
            self._observe(None, settings)
            self.done.wait(interval)
            return
        if self.origin != (monitor.auth, seat.match):
            self.close()
        self._observe(seat, settings)
        if self.policy.due is None:
            self._subscribe(monitor.auth, seat.match)
            self._publish(seat)
        while not self.done.is_set() and self.settings is settings:
            now = time.monotonic()
            if seat.match == self.paused_match and not self.policy.paused:
                self._observe(seat, settings)
            due = self.policy.due
            if due is not None and now >= due:
                seat = self._commit(monitor.api, settings, seat)
                if not seat:
                    self.policy.cancel()
                    break
                continue
            if now >= end:
                break
            timeout = min(.08, end - now, due - now if due else interval)
            if self.stream is None:
                self.done.wait(timeout)
                continue
            try:
                event = self.stream.receive(timeout)
            except (OSError, ValueError, RecursionError):
                self.close()
                self.retry_after = time.monotonic() + 10
                self._publish(seat)
                continue
            if event is not None and self.settings is settings:
                fresh = self._seat(flow, event, allow450)
                if not fresh or fresh.match != seat.match:
                    self.close()
                    self._observe(None, settings)
                    break
                seat = fresh
                self._observe(seat, settings)
        # Preserve the monitor's original cadence even on Delete, config changes or bad events.
        self.done.wait(max(0., end - time.monotonic()))

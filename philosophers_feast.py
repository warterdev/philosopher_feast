#!/usr/bin/env python3
import math
import sys
import time
import random
import threading
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from collections import deque

import pygame

# ----------------------------
# Game constants
# ----------------------------
N = 5  # philosophers
WINDOW_W, WINDOW_H = 1100, 800
CENTER = (WINDOW_W // 2, WINDOW_H // 2)
RADIUS = 260
PHIL_RADIUS = 55
FPS = 60

# Output panel
OUTPUT_PANEL_W = 200

THINK_TIME_RANGE = (1.2, 2.8)
EAT_TIME_RANGE = (1.2, 2.0)
STARVATION_TIMEOUT = 6.0  # seconds a philosopher can remain hungry before a penalty
DEADLOCK_STABLE_TIME = 2.0  # seconds the classical deadlock must persist for Game Over

# Colors
BG = (18, 18, 24)
WHITE = (245, 245, 245)
MUTED = (170, 170, 170)
THINKING_COLOR = (120, 175, 255)
HUNGRY_COLOR = (245, 200, 80)
EATING_COLOR = (90, 220, 120)
STARVE_COLOR = (235, 90, 90)
GRANTED_RING = (255, 255, 255)
CHOPSTICK_COLOR = (210, 210, 210)
CHOPSTICK_HELD_COLOR = (120, 255, 120)
WARNING_COLOR = (255, 170, 60)
PANEL_BG = (28, 28, 36)
PANEL_BORDER = (60, 60, 70)

STATE_EMOJI = {
    "THINKING": "🧠",
    "HUNGRY": "😋",
    "EATING": "🍜",
}

# ----------------------------
# Data models
# ----------------------------
class PState:
    THINKING = "THINKING"
    HUNGRY = "HUNGRY"
    EATING = "EATING"


def left_index(i: int) -> int:
    return i  # chopstick i is to the left of philosopher i


def right_index(i: int) -> int:
    return (i + 1) % N  # chopstick (i+1) to the right


@dataclass
class Philosopher:
    pid: int
    state: str = PState.THINKING
    granted: bool = False
    holds_left: bool = False
    holds_right: bool = False
    hungry_since: Optional[float] = None
    starvation_penalties: int = 0
    ate_this_level: bool = False

    # concurrency helpers
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def set_state(self, s: str):
        with self._lock:
            self.state = s
            if s == PState.HUNGRY:
                if self.hungry_since is None:
                    self.hungry_since = time.time()
            else:
                self.hungry_since = None

    def add_starvation_penalty(self):
        with self._lock:
            self.starvation_penalties += 1
            # reset hunger timer to avoid immediate repeated penalty
            self.hungry_since = time.time()

    def set_granted(self, g: bool):
        with self._lock:
            self.granted = g

    def snapshot(self):
        with self._lock:
            return (
                self.state,
                self.granted,
                self.holds_left,
                self.holds_right,
                self.hungry_since,
                self.starvation_penalties,
                self.ate_this_level,
            )


class GameState:
    def __init__(self):
        self.level = 1
        self.score = 0
        self.running = True
        self.game_over = False
        self.deadlock_warning_active = False
        self.deadlock_start_time: Optional[float] = None
        self.last_levelup_time: Optional[float] = None
        self.message: Optional[str] = None
        self.message_until: Optional[float] = None

        self.lock = threading.Lock()

        # Output/event log
        self.event_log = deque(maxlen=200)
        self.show_output_panel: bool = True
        self.prev_deadlock_warning: bool = False

        # Chopsticks
        self.chopsticks: List[threading.Lock] = [threading.Lock() for _ in range(N)]
        self.chopstick_owner: List[Optional[int]] = [None for _ in range(N)]

        # Philosophers and threads
        self.philosophers: List[Philosopher] = [Philosopher(pid=i) for i in range(N)]
        self.threads: List[threading.Thread] = []

    def set_message(self, msg: str, duration: float = 2.0):
        now = time.time()
        self.message = msg
        self.message_until = now + duration

    def log(self, text: str):
        ts = time.strftime("%H:%M:%S", time.localtime())
        with self.lock:
            self.event_log.append(f"[{ts}] {text}")

    def clear_message_if_needed(self):
        if self.message and self.message_until and time.time() > self.message_until:
            self.message = None
            self.message_until = None

    def reset_level(self):
        # Release any held chopsticks safely
        with self.lock:
            for i, p in enumerate(self.philosophers):
                # Try to release any held chopsticks
                if p.holds_left:
                    ci = left_index(i)
                    try:
                        self.chopsticks[ci].release()
                    except Exception:
                        pass
                    self.chopstick_owner[ci] = None
                if p.holds_right:
                    ci = right_index(i)
                    try:
                        self.chopsticks[ci].release()
                    except Exception:
                        pass
                    self.chopstick_owner[ci] = None
                p.holds_left = False
                p.holds_right = False
                p.set_state(PState.THINKING)
                p.set_granted(False)
                p.hungry_since = None
                p.ate_this_level = False
        self.deadlock_warning_active = False
        self.deadlock_start_time = None
        self.game_over = False
        self.last_levelup_time = None
        self.log("Level reset.")


# ----------------------------
# Philosopher thread logic
# ----------------------------

def philosopher_loop(gs: GameState, pid: int):
    p = gs.philosophers[pid]
    random.seed(time.time() + pid * 17)

    while gs.running:
        # THINKING
        think_scale = max(0.5, 1.0 - (gs.level - 1) * 0.05)
        think_time = random.uniform(*THINK_TIME_RANGE) * think_scale
        p.set_state(PState.THINKING)
        t0 = time.time()
        while gs.running and time.time() - t0 < think_time:
            time.sleep(0.05)

        # HUNGRY
        p.set_state(PState.HUNGRY)
        gs.log(f"P{pid+1} is hungry.")
        left_i = left_index(pid)
        right_i = right_index(pid)

        while gs.running and p.state == PState.HUNGRY:
            # Wait for permission from player
            state, granted, holds_left, holds_right, hungry_since, *_ = p.snapshot()
            if not granted:
                # If holding left due to prior grant but now revoked, drop it
                if holds_left and not holds_right:
                    with gs.lock:
                        try:
                            gs.chopsticks[left_i].release()
                        except Exception:
                            pass
                        gs.chopstick_owner[left_i] = None
                    with p._lock:
                        p.holds_left = False
                    gs.log(f"P{pid+1} dropped left chopstick (permission revoked).")
                # starvation check while waiting for grant
                if p.hungry_since and (time.time() - p.hungry_since) > STARVATION_TIMEOUT:
                    p.add_starvation_penalty()
                time.sleep(0.07)
                continue

            # Try to acquire left chopstick
            if not holds_left:
                acquired_left = gs.chopsticks[left_i].acquire(timeout=0.1)
                if acquired_left:
                    with gs.lock:
                        gs.chopstick_owner[left_i] = pid
                    with p._lock:
                        p.holds_left = True
                    gs.log(f"P{pid+1} picked LEFT chopstick {left_i}.")
                else:
                    # starvation check while waiting
                    if p.hungry_since and (time.time() - p.hungry_since) > STARVATION_TIMEOUT:
                        p.add_starvation_penalty()
                        gs.log(f"P{pid+1} starvation penalty: {p.starvation_penalties}.")
                    time.sleep(0.02)
                    continue

            # Try to acquire right chopstick
            if p.holds_left and not p.holds_right:
                acquired_right = gs.chopsticks[right_i].acquire(timeout=0.1)
                if acquired_right:
                    with gs.lock:
                        gs.chopstick_owner[right_i] = pid
                    with p._lock:
                        p.holds_right = True
                    gs.log(f"P{pid+1} picked RIGHT chopstick {right_i}.")
                else:
                    # grant can be revoked by player to break potential deadlock
                    if not p.granted:
                        # handled at loop top
                        pass
                    # starvation check while waiting
                    if p.hungry_since and (time.time() - p.hungry_since) > STARVATION_TIMEOUT:
                        p.add_starvation_penalty()
                        gs.log(f"P{pid+1} starvation penalty: {p.starvation_penalties}.")
                    time.sleep(0.02)
                    continue

            # If both held, EAT
            if p.holds_left and p.holds_right:
                p.set_state(PState.EATING)
                gs.log(f"P{pid+1} is eating.")
                eat_scale = max(0.6, 1.0 - (gs.level - 1) * 0.03)
                eat_time = random.uniform(*EAT_TIME_RANGE) * eat_scale
                t1 = time.time()
                while gs.running and time.time() - t1 < eat_time:
                    time.sleep(0.03)
                # release both chopsticks
                with gs.lock:
                    try:
                        gs.chopsticks[left_i].release()
                    except Exception:
                        pass
                    gs.chopstick_owner[left_i] = None
                    try:
                        gs.chopsticks[right_i].release()
                    except Exception:
                        pass
                    gs.chopstick_owner[right_i] = None
                with p._lock:
                    p.holds_left = False
                    p.holds_right = False
                    p.ate_this_level = True
                    p.granted = False
                gs.log(f"P{pid+1} finished eating.")
                # Back to next cycle
                break

        # loop continues


# ----------------------------
# Deadlock detection
# ----------------------------

def check_deadlock(gs: GameState) -> Tuple[bool, bool]:
    """Returns (warning, game_over) based on current holdings.

    - Warning if risky adjacency (two neighbors attempting/eating) OR classical pattern forming.
    - Game over if classical deadlock persists for DEADLOCK_STABLE_TIME.
    """
    # Adjacent eating warning (as per spec). This is theoretically impossible with correct locks,
    # but we'll show a warning if it were to occur.
    adjacent_eating_warning = False
    for i in range(N):
        ps = gs.philosophers[i].state
        pn = gs.philosophers[(i + 1) % N].state
        if ps == PState.EATING and pn == PState.EATING:
            adjacent_eating_warning = True
            break

    # Classical deadlock: everyone holds left and is waiting for right while hungry
    waiting_count = 0
    for i, p in enumerate(gs.philosophers):
        state, _, holds_left, holds_right, _, _, _ = p.snapshot()
        if state == PState.HUNGRY and holds_left and not holds_right:
            waiting_count += 1
    classical_deadlock_now = (waiting_count == N)

    # Early warning if 2+ adjacent neighbors are both hungry with left held
    classical_warning = False
    if not classical_deadlock_now:
        for i in range(N):
            p = gs.philosophers[i]
            q = gs.philosophers[(i + 1) % N]
            ps = p.snapshot()
            qs = q.snapshot()
            if (
                ps[0] == PState.HUNGRY and ps[2] and not ps[3] and
                qs[0] == PState.HUNGRY and qs[2] and not qs[3]
            ):
                classical_warning = True
                break

    now = time.time()
    game_over = False

    if classical_deadlock_now:
        if gs.deadlock_start_time is None:
            gs.deadlock_start_time = now
        elif (now - gs.deadlock_start_time) >= DEADLOCK_STABLE_TIME:
            game_over = True
    else:
        gs.deadlock_start_time = None

    warning = adjacent_eating_warning or classical_warning or classical_deadlock_now
    return warning, game_over


# ----------------------------
# UI helpers
# ----------------------------

def draw_text(surface, text, pos, font, color=WHITE, center=False):
    s = font.render(text, True, color)
    rect = s.get_rect()
    if center:
        rect.center = pos
    else:
        rect.topleft = pos
    surface.blit(s, rect)


def philosopher_position(i: int) -> Tuple[int, int]:
    angle = (2 * math.pi * i) / N - math.pi / 2
    x = CENTER[0] + int(RADIUS * math.cos(angle))
    y = CENTER[1] + int(RADIUS * math.sin(angle))
    return x, y


def draw_chopsticks(screen, gs: GameState):
    for i in range(N):
        a = pygame.Vector2(philosopher_position(i))
        b = pygame.Vector2(philosopher_position((i + 1) % N))
        mid = (a + b) / 2
        direction_to_center = (pygame.Vector2(CENTER) - mid).normalize()
        mid = mid + direction_to_center * 30
        owner = gs.chopstick_owner[i]
        color = CHOPSTICK_HELD_COLOR if owner in [i, (i + 1) % N] else CHOPSTICK_COLOR
        inner_point = mid + (pygame.Vector2(CENTER) - mid) * 0.2
        pygame.draw.line(screen, color, mid, inner_point, 6)



def draw_philosopher(screen, gs: GameState, i: int, fonts):
    p = gs.philosophers[i]
    (state, granted, holds_left, holds_right, hungry_since, starv_pen, ate_level) = p.snapshot()

    pos = philosopher_position(i)
    # Determine color by state
    color = THINKING_COLOR if state == PState.THINKING else HUNGRY_COLOR if state == PState.HUNGRY else EATING_COLOR

    # base circle
    pygame.draw.circle(screen, color, pos, PHIL_RADIUS)

    # granted ring
    if granted:
        pygame.draw.circle(screen, GRANTED_RING, pos, PHIL_RADIUS + 6, 3)

    # border if starving penalty exists
    if starv_pen > 0:
        pygame.draw.circle(screen, STARVE_COLOR, pos, PHIL_RADIUS + 12, 3)

    # emoji/state text
    emoji = STATE_EMOJI.get(state, "?")
    draw_text(screen, f"P{i+1}", (pos[0], pos[1] - 40), fonts["small"], MUTED, center=True)
    draw_text(screen, emoji, (pos[0], pos[1] - 6), fonts["emoji"], WHITE, center=True)

    # holdings indicators
    hold_text = ("L" if holds_left else "-") + "/" + ("R" if holds_right else "-")
    draw_text(screen, hold_text, (pos[0], pos[1] + 25), fonts["tiny"], WHITE, center=True)

    # penalties count
    if starv_pen:
        draw_text(screen, f"🔻{starv_pen}", (pos[0], pos[1] + 45), fonts["tiny"], STARVE_COLOR, center=True)


# ----------------------------
# Output panel drawing
# ----------------------------

def draw_output_panel(screen, gs: GameState, fonts):
    if not gs.show_output_panel:
        return
    x0 = WINDOW_W - OUTPUT_PANEL_W
    pygame.draw.rect(screen, PANEL_BG, pygame.Rect(x0, 0, OUTPUT_PANEL_W, WINDOW_H))
    pygame.draw.line(screen, PANEL_BORDER, (x0, 0), (x0, WINDOW_H), 2)

    draw_text(screen, "Output", (x0 + 12, 12), fonts["small"], WHITE)

    # Render recent log lines
    line_h = fonts["console"].get_height() + 2
    max_lines = (WINDOW_H - 40) // line_h
    with gs.lock:
        lines = list(gs.event_log)[-max_lines:]
    y = 40
    for ln in lines:
        draw_text(screen, ln, (x0 + 10, y), fonts["console"], WHITE)
        y += line_h


# ----------------------------
# Main game loop
# ----------------------------

def run_game():
    pygame.init()
    pygame.display.set_caption("Philosopher's Feast - Waiter AI")
    screen = pygame.display.set_mode((WINDOW_W, WINDOW_H))
    clock = pygame.time.Clock()

    fonts = {
        "title": pygame.font.SysFont(None, 42),
        "small": pygame.font.SysFont(None, 24),
        "tiny": pygame.font.SysFont(None, 20),
        "emoji": pygame.font.SysFont(None, 36),
        "hud": pygame.font.SysFont(None, 28),
        "console": pygame.font.SysFont("Menlo", 16) or pygame.font.SysFont(None, 16),
    }

    gs = GameState()

    # Launch philosopher threads
    for i in range(N):
        t = threading.Thread(target=philosopher_loop, args=(gs, i), daemon=True)
        gs.threads.append(t)
        t.start()

    def toggle_grant_at_pos(mx, my):
        for i in range(N):
            x, y = philosopher_position(i)
            if (mx - x) ** 2 + (my - y) ** 2 <= (PHIL_RADIUS + 10) ** 2:
                p = gs.philosophers[i]
                new_state = not p.granted
                p.set_granted(new_state)
                gs.log(f"Waiter: {'Granted' if new_state else 'Revoked'} P{i+1}.")
                break

    while gs.running:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                gs.running = False
            elif event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    gs.running = False
                elif event.key in (pygame.K_1, pygame.K_2, pygame.K_3, pygame.K_4, pygame.K_5):
                    idx = event.key - pygame.K_1
                    p = gs.philosophers[idx]
                    new_state = not p.granted
                    p.set_granted(new_state)
                    gs.log(f"Waiter: {'Granted' if new_state else 'Revoked'} P{idx+1}.")
                elif event.key == pygame.K_a:  # allow all
                    for p in gs.philosophers:
                        p.set_granted(True)
                    gs.log("Waiter: Granted ALL.")
                elif event.key == pygame.K_c:  # clear all
                    for p in gs.philosophers:
                        p.set_granted(False)
                    gs.log("Waiter: Revoked ALL.")
                elif event.key == pygame.K_o:  # toggle output panel
                    gs.show_output_panel = not gs.show_output_panel
                elif event.key == pygame.K_r:  # reset level
                    gs.reset_level()
                elif event.key == pygame.K_n and gs.game_over:
                    # new level after game over
                    gs.log("Retry level after Game Over.")
                    gs.reset_level()
            elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                mx, my = event.pos
                toggle_grant_at_pos(mx, my)

        # Update status
        gs.clear_message_if_needed()
        warning, deadlock_over = check_deadlock(gs)
        gs.deadlock_warning_active = warning
        if warning and not gs.prev_deadlock_warning and not gs.game_over:
            gs.log("Deadlock warning triggered.")
        if not warning and gs.prev_deadlock_warning:
            gs.log("Deadlock warning cleared.")
        gs.prev_deadlock_warning = warning

        if deadlock_over and not gs.game_over:
            gs.game_over = True
            gs.log("Deadlock GAME OVER.")
            gs.set_message("Game Over: Deadlock detected! Press N to retry this level.", 4.0)

        # Check level up
        if not gs.game_over:
            if all(p.ate_this_level for p in gs.philosophers):
                gs.level += 1
                gs.score += N
                for p in gs.philosophers:
                    p.ate_this_level = False
                gs.last_levelup_time = time.time()
                gs.set_message("Level Up! Increased difficulty.", 2.5)
                gs.log(f"Level up! Now at level {gs.level}.")

        # Draw
        screen.fill(BG)

        # Title and HUD
        draw_text(screen, "Philosopher's Feast", (20, 16), fonts["title"], WHITE)
        hud_line2 = (
            f"Level: {gs.level}   Score: {gs.score}   Controls: 1-5 Toggle | Click | A All | C Clear | O Output | R Reset | Esc Quit"
        )
        draw_text(screen, hud_line2, (20, 60), fonts["hud"], MUTED)

        # Warnings
        if gs.deadlock_warning_active and not gs.game_over:
            draw_text(screen, "⚠️ Deadlock Warning", (WINDOW_W - 320, 16), fonts["hud"], WARNING_COLOR)

        if gs.message:
            draw_text(screen, gs.message, (CENTER[0], 100), fonts["hud"], WHITE, center=True)

        # draw central table circle
        pygame.draw.circle(screen, (40, 40, 50), CENTER, RADIUS + 90, 2)

        # draw chopsticks and philosophers
        draw_chopsticks(screen, gs)
        for i in range(N):
            draw_philosopher(screen, gs, i, fonts)

        # Output panel
        draw_output_panel(screen, gs, fonts)

        # Footer legend
        draw_text(screen, "Legend: 🧠 Thinking  😋 Hungry  🍜 Eating  🔻 Starvation Penalty", (20, WINDOW_H - 36), fonts["small"], MUTED)
        draw_text(screen, "Waiter AI: Grant permission to safe, non-adjacent philosophers to avoid deadlock/starvation.", (20, WINDOW_H - 18), fonts["tiny"], MUTED)

        pygame.display.flip()
        clock.tick(FPS)

    # Shutdown
    gs.running = False
    # Give threads a moment to exit their loops
    time.sleep(0.2)
    pygame.quit()


if __name__ == "__main__":
    try:
        run_game()
    except KeyboardInterrupt:
        pass

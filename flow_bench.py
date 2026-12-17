"""Read-only Flow deck v2 bench test. No commander or arming interface."""

from collections import deque
import argparse
import subprocess
import shutil
import csv
import math
import queue
import threading
import time
from controller import WORK_DIR, battery_text

FIELDS = (
    "stateEstimate.x",
    "stateEstimate.y",
    "stateEstimate.yaw",
    "range.zrange",
    "motion.deltaX",
    "motion.deltaY",
    "pm.vbat",
    "stateEstimate.vx",
    "stateEstimate.vy",
    "motion.squal",
    "pm.batteryLevel",
    "motion.motion",
)
URI = "radio://0/80/2M/E7E7E7E7E7"
MINT, BLUE, GOLD = "#57e2be", "#82afff", "#ffcb78"
WHITE, DIM, PANEL = "#eff5fc", "#a2b4c9", "#182638"


def configure(log, toc):
    # 25 bytes with SQUAL and battery level. Keep positions full precision for subtraction.
    for name in FIELDS:
        if name == "motion.motion" and "motion" not in toc.get("motion", {}):
            continue
        if name == "motion.squal" and "squal" not in toc.get("motion", {}):
            continue
        if name == "pm.batteryLevel" and "batteryLevel" not in toc.get("pm", {}):
            continue
        if name in ("pm.vbat", "stateEstimate.yaw", "stateEstimate.vx", "stateEstimate.vy"):
            log.add_variable(name, "FP16")
        else:
            log.add_variable(name)


def diagnostics(history, now):
    if not history or now - history[-1][0] >= 0.5:
        return "—", "—", "No live data", DIM
    row = history[-1]
    recent = [r for r in history if r[0] > now - 2]
    flag = "Unavailable"
    if row[13] is not None:
        ratio = sum(r[13] == 0xB0 for r in recent) / len(recent)
        flag = f"0x{row[13]:02X}   ·   {ratio:.0%} B0"
    speed = math.hypot(row[9], row[10])
    if row[14]:
        status, color = f"Reset messages: {row[14]}", GOLD
    elif speed > 0.5:
        status, color = "High bench speed", GOLD
    else:
        status, color = "No resets seen", DIM
    return flag, f"{speed:.2f} m/s", status, color


def stream(uri, events, stop):
    try:
        import cflib.crtp
        from cflib.crazyflie import Crazyflie
        from cflib.crazyflie.syncCrazyflie import SyncCrazyflie
        from cflib.crazyflie.log import LogConfig

        cflib.crtp.init_drivers()
        drone = Crazyflie(rw_cache=str(WORK_DIR / "cache"))
        resets = 0

        def console(line):
            nonlocal resets
            resets += line.count("ESTKALMAN: State out of bounds, resetting")

        drone.console.receivedChar.add_callback(console)
        with SyncCrazyflie(uri, cf=drone) as link:
            link.wait_for_params()
            cf = link.cf
            if not int(cf.param.get_value("deck.bcFlow2")):
                raise RuntimeError("Flow deck v2 not detected")
            log = LogConfig("FlowBench", 50)
            configure(log, cf.log.toc.toc)
            cf.log.add_config(log)

            def receive(ts, data, config):
                events.put((time.monotonic(), ts, *(data.get(k) for k in FIELDS), resets))

            log.data_received_cb.add_callback(receive)
            log.error_cb.add_callback(lambda _, msg: events.put(str(msg)))
            log.start()
            stop.wait()
            log.stop()
    except Exception as exc:
        events.put(str(exc) or type(exc).__name__)


def relative(origin, row):
    # Rotate the estimator's world axes into the heading at the start cue.
    a = math.radians(origin[4])
    dx, dy = row[2] - origin[2], row[3] - origin[3]
    return (
        dx * math.cos(a) + dy * math.sin(a),
        dy * math.cos(a) - dx * math.sin(a),
        (row[4] - origin[4] + 180) % 360 - 180,
    )


def traces(origin, row):
    a = math.radians(origin[4])
    vx, vy = row[9:11]
    return (
        (row[6], row[7]),
        (row[11],),
        (vx * math.cos(a) + vy * math.sin(a), vy * math.cos(a) - vx * math.sin(a)),
        relative(origin, row)[:2],
    )


def phase(t):
    return "hold" if t < 0 else "move" if t < 10 else "settle" if t < 12 else "done"


def save(rows, cue, target, demo):
    WORK_DIR.mkdir(exist_ok=True)
    path = WORK_DIR / f"{'demo' if demo else 'flow'}-{time.time_ns()}.csv"
    with path.open("x", newline="") as f:
        out = csv.writer(f)
        out.writerow(
            ["cue_seconds", "phase", "target_m", "host_monotonic", "drone_ms", *FIELDS, "reset_messages_seen"]
        )
        for row in rows:
            t = row[0] - cue
            out.writerow([round(t, 4), phase(t), target, *row])
    return path.name


class Voice:
    def __init__(self):
        self.program = shutil.which("say")
        self.enabled = bool(self.program)
        self.process = None
        self.last = None

    def announce(self, key):
        if self.last == key:
            return
        self.last = key
        if self.process and self.process.poll() is None:
            self.process.terminate()
        if self.enabled and key:
            words = {
                "hold": "Hold still",
                "move": "Move forward",
                "settle": "Hold still",
                "done": "Done. Saved.",
                "cancel": "Canceled",
                "error": "Recording failed",
                "test": "Voice cues on",
            }
            try:
                self.process = subprocess.Popen([self.program, words[key]])
            except OSError:
                self.enabled = False
                self.program = None


def main():
    import pygame as pg

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default=URI)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument(
        "--target", type=float, default=1.8288, help="marked distance in meters"
    )
    args = parser.parse_args()
    if not 0 < args.target < 100:
        parser.error("Enter a positive distance below 100 m")
    pg.display.init()
    pg.font.init()
    screen = pg.display.set_mode((940, 748))
    pg.display.set_caption("Crazyflie  /  Flow Bench")
    fonts = {}

    def label(x, y, s, size=18, color=WHITE, bold=False):
        if (size, bold) not in fonts:
            fonts[size, bold] = pg.font.SysFont("Helvetica", size, bold=bold)
        screen.blit(fonts[size, bold].render(str(s), True, color), (x, y))

    def box(rect, color=PANEL):
        pg.draw.rect(screen, color, rect, border_radius=12)

    events, stop = queue.Queue(), threading.Event()
    worker = None
    if not args.demo:
        worker = threading.Thread(
            target=stream, args=(args.uri, events, stop), daemon=True
        )
        worker.start()
    clock = pg.time.Clock()
    button = pg.Rect(687, 664, 225, 54)
    history = deque(maxlen=241)
    latest = cue = None
    rows, points = [], []
    message = error = ""
    started = time.monotonic()
    active = False
    voice = Voice()
    while True:
        now = time.monotonic()
        if args.demo and (not latest or now - latest[0] >= 0.05):
            u = min(1, max(0, (now - cue) / 10)) if active else 0
            events.put(
                (
                    now,
                    int(now * 1000),
                    args.target * u,
                    0.03 * math.sin(6 * u),
                    2 * u,
                    308,
                    int(4 * math.sin(now * 6)),
                    int(9 * math.cos(now * 5)),
                    3.96,
                    args.target / 10 if 0 < u < 1 else 0,
                    0.018 * math.cos(6 * u) if 0 < u < 1 else 0,
                    int(58 + 9 * math.sin(now * 2)),
                    60,
                    0xB0 if 0 < u < 1 else 0x30,
                    0,
                )
            )
        while not events.empty():
            row = events.get()
            if isinstance(row, str):
                error = row
                continue
            if active and row[0] - latest[0] > 0.5:
                message, active = "Recording canceled · telemetry gap", False
            if latest and row[0] - latest[0] >= 0.5:
                history.clear()
            latest = row
            history.append(row)
            if active:
                rows.append(row)
                if row[0] >= cue:
                    if not points:
                        origin = row
                    points.append(relative(origin, row))
                if row[0] >= cue + 12:
                    active = False
                    try:
                        message = "Saved in work/  " + save(
                            rows, cue, args.target, args.demo
                        )
                    except OSError as exc:
                        message = "Save failed · " + str(exc)
        ready = latest is not None and now - latest[0] < 0.5 and not error
        if active and not ready:
            active, message = False, "Recording canceled · signal lost"
        for e in pg.event.get():
            if e.type == pg.QUIT or (e.type == pg.KEYDOWN and e.key == pg.K_ESCAPE):
                voice.announce(None)
                stop.set()
                if worker:
                    worker.join(1)
                pg.quit()
                return
            if (
                e.type == pg.KEYDOWN
                and e.key == pg.K_v
                and not active
                and voice.program
            ):
                voice.enabled = not voice.enabled
                voice.announce("test" if voice.enabled else None)
            if (e.type == pg.KEYDOWN and e.key == pg.K_SPACE) or (
                e.type == pg.MOUSEBUTTONDOWN
                and e.button == 1
                and button.collidepoint(e.pos)
            ):
                if active:
                    active, message, points = False, "Canceled", []
                elif ready:
                    active, cue, rows, points, message = True, now + 5, [], [], ""
        if active:
            voice.announce(
                "hold" if now < cue else "move" if now < cue + 10 else "settle"
            )
        elif voice.last in ("hold", "move", "settle"):
            voice.announce(
                "done"
                if message.startswith("Saved")
                else "error"
                if message.startswith("Save failed")
                else "cancel"
            )
        screen.fill("#0c1522")
        label(28, 21, "Flow Bench", 31, WHITE, True)
        label(250, 32, "CRAZYFLIE    /    READ ONLY", 15, DIM, True)
        label(
            510,
            32,
            ("V   VOICE ON" if voice.enabled else "V   VOICE OFF")
            if voice.program
            else "VISUAL ONLY",
            15,
            MINT if voice.enabled else DIM,
            True,
        )
        state = (
            "SIMULATED"
            if args.demo
            else "FLOW V2   •   LIVE"
            if ready
            else "OFFLINE"
            if latest or error
            else "CONNECTING"
        )
        label(707, 30, state, 17, MINT if ready and not args.demo else GOLD, True)
        box((28, 80, 884, 115))
        title, hint, color = (
            "Mark your start and finish",
            "Hold level above a textured floor. Keep the nose pointing along the route.",
            WHITE,
        )
        if not ready:
            title = "Waiting for telemetry" if not error else "Connection unavailable"
            hint = error or (
                "Check drone power and reopen this window."
                if latest or now - started > 20
                else args.uri
            )
        elif active:
            t = now - cue
            if t < 0:
                title, hint, color = (
                    f"Hold still    {math.ceil(-t)}",
                    "Recording baseline. Move only when the green cue appears.",
                    GOLD,
                )
            elif t < 10:
                title, hint, color = (
                    f"Move forward    {math.ceil(10 - t)} s",
                    "Move once to your finish mark. Hold there without turning back.",
                    MINT,
                )
            else:
                title, hint, color = (
                    f"Hold at finish    {max(0, math.ceil(12 - t))} s",
                    "Keep the same heading and height.",
                    GOLD,
                )
        elif points and message.startswith("Saved"):
            title = f"Forward estimate   {points[-1][0]:+.2f} m"
            hint = f"Marked distance {args.target:.2f} m    /    Difference {points[-1][0] - args.target:+.2f} m    /    Max turn {max(abs(p[2]) for p in points):.1f}°"
        label(50, 96, title, 32, color, True)
        label(51, 147, hint[:92], 18, DIM)
        if active:
            pg.draw.rect(
                screen, color, (40, 187, int(860 * min(1, (now - cue + 5) / 17)), 3)
            )
        for i, key in enumerate(["HEIGHT", "RAW FLOW X / Y", "YAW", "BATTERY"]):
            x = 28 + i * 224
            box((x, 210, 212, 60))
            label(x + 16, 215, key, 14, DIM, True)
            value = "—"
            if ready:
                value = [
                    f"{latest[5] / 10:.1f} cm",
                    f"{latest[6]:+} / {latest[7]:+}",
                    f"{latest[4]:.1f}°",
                    battery_text(latest[8], latest[12]),
                ][i]
            label(x + 16, 235, value, 21, WHITE, True)
        flag, speed, status, color = diagnostics(history if ready else [], now)
        label(29, 279, "Motion · 2 s", 15, DIM)
        label(129, 279, flag, 15, WHITE, True)
        label(331, 279, "XY speed", 15, DIM)
        label(414, 279, speed, 15, GOLD if ready and math.hypot(*latest[9:11]) > 0.5 else WHITE, True)
        label(565, 279, "Estimator", 15, DIM)
        label(650, 279, status, 15, color, True)
        # Live preview scrolls until the cue. Completed runs stay visible.
        fixed = bool(points)
        view = rows[-len(points) :] if fixed else list(history) if ready else []
        start = cue if fixed else now - 12
        data = [(min(1, max(0, (r[0] - start) / 12)), traces(view[0], r)) for r in view]
        label(
            29,
            310,
            "TEST   /   0 – 12 s" if fixed else "PREVIEW   /   LAST 12 s",
            14,
            DIM,
            True,
        )
        label(518, 310, "X  /  Forward", 14, MINT, True)
        label(672, 310, "Y  /  Left", 14, BLUE, True)
        label(794, 310, "SQUAL", 14, GOLD, True)
        for j, (name, minimum, unit) in enumerate(
            [
                ("Raw flow", 4, "counts"),
                ("Surface quality", 10, "SQUAL"),
                ("Estimated velocity", 0.1, "m/s"),
                ("Displacement", args.target, "m"),
            ]
        ):
            x, y = 28 + 448 * (j % 2), 337 + 157 * (j // 2)
            box((x, y, 436, 146))
            label(x + 15, y + 10, name, 17, WHITE, True)
            series = [v[j] for _, v in data]
            if not series or series[-1][0] is None:
                label(
                    x + 15,
                    y + 65,
                    "Unavailable on this firmware" if series else "Waiting for samples",
                    16,
                    DIM,
                )
                continue
            peak = max(minimum, max(abs(n) for pair in series for n in pair))
            fmt = ".0f" if j < 2 else ".2f"
            val = " / ".join(format(n, fmt) for n in series[-1]) + " " + unit
            label(
                x + 417 - fonts[15, True].size(val)[0],
                y + 12,
                val,
                15,
                GOLD if j == 1 else WHITE,
                True,
            )
            for i, v in enumerate((peak, peak / 2, 0) if j == 1 else (peak, 0, -peak)):
                yy = y + 49 + 40 * i
                pg.draw.line(screen, "#35495e", (x + 72, yy), (x + 419, yy))
                label(x + 10, yy - 8, format(v, ".2f" if j >= 2 else ".0f"), 14, DIM)
            for k, c in enumerate([GOLD] if j == 1 else [MINT, BLUE]):
                line = [
                    (
                        x + 72 + 347 * t,
                        y
                        + (129 if j == 1 else 89)
                        - (80 if j == 1 else 40) * v[j][k] / peak,
                    )
                    for t, v in data
                ]
                if len(line) > 1:
                    pg.draw.lines(screen, c, False, line, 2)
        label(
            29,
            668,
            message[:65]
            or f"Target   {args.target:.2f} m     /     5 s countdown     /     12 s test",
            17,
        )
        label(
            29,
            698,
            "Space   start / cancel        Esc   close        No motor commands",
            16,
            DIM,
        )
        box(button, GOLD if active else MINT if ready else PANEL)
        label(
            727,
            680,
            "Cancel test"
            if active
            else "Start recording"
            if ready
            else "Waiting for link",
            18,
            "#102030" if ready else DIM,
            True,
        )
        pg.display.flip()
        clock.tick(30)


if __name__ == "__main__":
    main()

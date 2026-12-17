# Crazyflie keyboard controller

I had a Crazyflie 2.1, a Crazyradio 2.0 and a Mac, but no gamepad. I wanted to see how far I could get with just the keyboard.

This Python app lets you practice the controls offline, check the drone’s attitude, and fly manually. The live view shows battery percentage and voltage, flight status and motor commands alongside your keyboard input.

> [!WARNING]
> **Experimental flight software.** Releasing Space, pressing Esc or switching windows requests an immediate motor cut. In the air, the drone can fall. A lost radio link can prevent the stop command from arriving. There is no automatic hover or landing. Start in practice mode and remove the propellers for bench checks.

![Practice window showing throttle, tilt and keyboard controls](docs/practice.png)

## Try it without a drone

The tested setup uses macOS, Python 3.14, [uv](https://docs.astral.sh/uv/), pygame-ce and Bitcraze’s [Crazyflie Python library](https://github.com/bitcraze/crazyflie-lib-python).

```sh
git clone https://github.com/johnmcdonnell/crazyflie-keyboard.git
cd crazyflie-keyboard
uv venv --python 3.14
uv pip install -r requirements.txt
.venv/bin/python controller.py
```

Practice mode shows what your keys would command. It never opens the radio or simulates the drone’s motion. Try pressing **Enter**, holding **Space** and tapping **↑**. Notice that releasing **↑** holds the throttle. Releasing **Space** resets it to zero.

After setup, double-click **Start Keyboard Controller.command** in Finder. Choose **P** for practice (the default) or **L** for live radio.

## Flow Bench · read-only hand test

After setup, close other radio clients and open **Flow Bench.command** or run
`.venv/bin/python flow_bench.py`. Use `--demo` for simulated data without a radio,
`--target 1.0` for a one-meter route, or `--uri` for a different radio address.

Remove propellers with power off before bench testing. Mark a six-foot route
(1.8288 m by default) over a well-lit textured surface. Wait for LIVE. With the
nose aligned to the route, press Space and hold still for five seconds. On
green, move once to the finish mark within ten seconds. Hold there until saved.
On macOS, listen for “Hold still”, “Move forward”, “Hold still” and “Done. Saved.” before returning. V toggles speech between runs. Check audio before moving.
Space cancels. Esc closes. A telemetry gap over half a second cancels the run.

The live diagnostic row shows the current motion byte and the fraction of
samples equal to 0xB0 over the last two seconds. A stationary sensor can
report 0x30. XY speed above 0.5 m/s is highlighted as a bench heuristic.
The reset counter counts Kalman out-of-bounds console messages received
since connection, including possible buffered messages. Neither indicator
certifies flight readiness. CSV files include motion.motion in decimal
(blank when unavailable) and reset_messages_seen.

Four synchronized plots show sampled sensor X/Y counts, surface quality
(`motion.squal`, raw units, unavailable on some firmware), estimated velocity
and displacement. The preview scrolls until the move cue. The plots freeze at
the finish while the top indicators remain live. Velocity and displacement
use the heading at the start of the plotted interval. Raw counts retain sensor
axes. CSV velocity (`stateEstimate.vx`, `stateEstimate.vy`, m/s) stays in the
estimator frame. Voltage, yaw and velocity use half precision to fit one log packet.

The displacement plot rotates onboard XY estimates into the initial heading. It shows
displacement, not distance traveled. Compare with the marked distance only
if you completed the route. Turning, estimation drift and hand carrying can
affect results. The 20 Hz CSV in `work/` includes host and drone timestamps,
baseline, sampled raw flow deltas (not cumulative distance), height in mm,
yaw in degrees, XY in meters and battery voltage. This window sends no motor,
arming or reset commands. It does not change the firmware's arming state.

## Controls

| Key | Action |
| --- | --- |
| Enter | Enable app output with all flight keys released |
| Hold Space | Allow output while held |
| ↑ / ↓ | Raise or lower throttle by 12 percentage points per second |
| W / S | Pitch forward or backward by 8° |
| A / D | Roll left or right by 8° |
| Q / E | Turn left or right at 60° per second |
| Release Space or press Esc | Cut motors and disable output |

Directions are relative to the drone. Start with its nose pointing away from you. Releasing the tilt keys commands level attitude, so the drone can keep drifting. Throttle is capped at 65% of the command range. That percentage does not measure lift. To land, lower throttle gradually and release Space after touchdown.

## Connect a Crazyflie

The hardware used here was a stock brushed Crazyflie 2.1 without decks and a Crazyradio 2.0. Close other radio clients first. Start with the drone still and level.

| Mode | Command |
| --- | --- |
| Read-only attitude check | `.venv/bin/python controller.py --monitor` |
| Live keyboard control | `.venv/bin/python controller.py --live` |

The default URI is `radio://0/80/2M/E7E7E7E7E7`. Use `--uri` to select a different address.

1. With the propellers removed, open **Check Attitude.command** or run the monitor command. Check for fresh telemetry, near-zero roll and pitch on a level surface, and zero motor commands. Close the monitor before opening live mode.
2. In live mode, check the battery and flight status. Test the controls with the props still off. The motor readouts show onboard drive commands, not measured RPM.
3. Before handling the drone, power it down. Use a clear area away from people for flight. Keep the controller window focused.

The app checks flight modes and supervisor flags. Enter enables output in the app. The stock firmware handles arming. Stale input (over 200 ms) or stale attitude telemetry (over one second) disables output. A sender timeout requires restarting the controller. Firmware link-loss behavior still applies.

### Battery alerts

Flow Bench and the controller show the firmware charge estimate (`pm.batteryLevel`) beside voltage when available. The estimate can rebound after landing. Older firmware falls back to voltage alone. Flow Bench saves the estimate in its CSV.

**Land on the first warning.** Amber appears after one continuous second at or below 3.2 V. Red appears immediately at or below 3.0 V. The highest alert stays visible through voltage rebound until the radio session ends. Reconnecting clears the alert history. The warnings are visual only and never change throttle.

<details>
<summary>See the critical warning with simulated telemetry</summary>

![Simulated critical battery warning showing LAND NOW](docs/battery-warning.png)

</details>

### After a fall

Disable output with Esc. Power down and inspect the drone before continuing. If the radio link dropped, **Reconnect** restores the session without requesting a reboot.

For a firmware lock, place the drone level and clear of obstructions. **Reset drone** requires disabled controls and fresh readings indicating that the drone is grounded, level and reporting zero motor drive. Select **Confirm reset** within eight seconds and stay clear of the props during startup. The app requests a firmware reboot and reconnects with output disabled. Verify fresh flight status afterward. If the drone remains locked, use its physical power button and reconnect.

## Testing and flight logs

John flew the keyboard controller on a real Crazyflie 2.1. The reset sequence was tested with a simulated radio. Battery alerts were checked against recorded flights. The automated tests run without a drone.

```sh
.venv/bin/python -m unittest discover -s tests
```

Radio sessions record telemetry and configuration locally in `work/flight-stream-*.jsonl`. On close the app also writes a recent snapshot to `work/keyboard-trace-*.json`. The four telemetry streams run at 20 Hz and are sampled separately. A recorded command confirms local submission only. The app does not measure height or position.

Git ignores `work/`. Review any log excerpts for device details before sharing them.

## Feedback and credits

Flying a Crazyflie without a gamepad? [Open an issue](https://github.com/johnmcdonnell/crazyflie-keyboard/issues) and tell me what worked, what surprised you, or how you handle throttle on a keyboard. For bug reports, include your OS, Crazyflie model, firmware version and whether you can reproduce it in practice mode.

John McDonnell designed and flight-tested the controller. OpenAI Codex wrote most of the implementation and automated tests and helped analyze flight logs. This is an independent community project.

[MIT License](LICENSE)

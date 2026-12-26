# Recording and interpreting Ability Hand traffic

See the [quick start](../README.md) for installation and examples.

## Device selection

Use `--port`, set `ABILITY_HAND_PORT`, or connect a single USB/ACM serial device. This selects what to log. Configure your controller independently. The model choices are `right_small` (default), `right_large`, `left_small` and `left_large`. The model sets the visualization and optional health association.

The GUI starts before your controller and waits for the first draw and a one-second window. With no GUI and no baseline the controller launches immediately.

## The one-second baseline

When enabled, a separate second of feedback is saved before launching the script,
with or without the GUI. When the Studio hub is running it subscribes to the
existing stream. For a free USB adapter paired with this model in Studio it
opens the port exclusively at 460800 baud, alternates read-only 0xA0 and 0xA1
requests, then closes it before starting the script. Start with an idle hand.
For a standalone setup, explicitly select the port and baud rate with `--port /dev/ttyUSB0 --baseline-baud 460800` if appropriate for your hand. Unrecognized ports without a running
hub get no automatic polls. Use `--no-baseline` to skip pre-script sampling.

* `baseline/` contains a separate raw log in the same format as
  the script data. Use the monotonic timestamps to align them. The Studio
  baseline stores frames reconstructed from the hub's decoded sample events.
* `session.json` records the window and source. The live viewer uses a temporary baseline file. Offline decoding recalculates all 30 means from the log.
  The readouts and log retain raw ADC counts. Raw value colors (gray to red), fingertip arrows and 3D arrows
  use `(ADC − mean) / (4096 − mean)`, clipped to 0–1 separately for each site.
  This is a display scale, not a force calibration. Zero codes stay in the raw
  data but are omitted from the mean as absent sites. No arrow is drawn at or
  below baseline, for a missing reference or stale reading, or for a change
  too small to display.

## Reading the live display

The strip beneath the sensors shows the six-bit torque limit mask. Bits
0–5 correspond to index, middle, ring, pinky, thumb flexion and thumb rotation.
A 1 means limited and a 0 means clear. A dash indicates unavailable or stale
status. The full original byte remains in the log (Ability Hand ICD §3.4.7,
Table 12).

The measured value stays centered. Parentheses on its right show **last sent
command − measured value** in the active row's units. The SDK encodes motor
torque commands as current, so the recorder shows both mA and estimated mN·m
for that packet. Dashed lines represent commands. Isolated feedback outliers
are labeled in the margins and excluded from axis scaling.

**STALL?** indicates a possible loaded position plateau. The display never
changes a command. It aligns each joint's latest 250 ms of encoder samples
with its sent positions. Two patterns are considered.

* A 5th–95th percentile span below 0.5°, more than 3° of error and more than
  40 mA toward the target.
* For a ramp with at least three changes in 650 ms, a span below 0.05°,
  more than 1.1° of error and more than 100 mA toward the target.

The error must keep its sign and the load and error thresholds must hold in
at least 80% of the samples. Gaps over 60 ms, fewer than six samples, stale
data, repeated payloads and non-position commands suppress detection. These
are experimental diagnostics. Contact, friction and limited travel can also
produce a warning. A clear motor-limit bit cannot rule out a plateau.

The GUI tails the recorder file on a separate reader thread and processes a
bounded amount of queued data per frame. The disk log is independent of
drawing. See `gui_stats.json` after closing for frame gaps, errors, and
suspected stall bitmask transitions in host monotonic nanoseconds. An exception
in the draw cycle is logged to `gui_errors.log` and the next frame is scheduled.

TX and RX are host-side command and decoded feedback rates. GUI fps measures
the display loop separately. It aims for 60 updates/s, depending on machine
load and window size. The 3D renderer also has its own frame budget. Changing
the display rate does not change serial scheduling.

## Reading a run

Capture retains `traffic.bin`, `session.json` and any measured `baseline/traffic.bin`,
Bluetooth events (`health.jsonl`) and GUI performance measurements (`gui_stats.json`,
plus timing if enabled). GUI timing contains no images. Observe saves no webcam
video, screenshots, plots or decoded tables during recording. A wrapped script
still controls its own files.

For offline tables, replace RUN with a session path and choose a new directory
outside the session. Add `--report` for a PDF. This operation has no device access.

```bash
ability-hand-observe --export RUN -o ./decoded
```

The export contains the following files and a separate baseline export when available.

| File | Contents |
| --- | --- |
| `tx.csv` | Every valid outbound frame including repeated writes, the command byte, wire bytes, unescaped bytes, and decoded six-axis position, velocity, current or duty when applicable |
| `rx.csv` | Every valid inbound frame, including replies outside the telemetry formats |
| `telemetry.csv.gz` | Each decoded reply with timestamps, joint counts and units, estimated motor torque, all eight status bits, touch channels, and available health data |
| `fsr_adc.csv.gz` | All 30 raw ADC codes for each mode 0 or 1 frame, including zero codes, grouped by finger in wire order |
| `session.json` | Timing, child exit code, counts, conversion factors and status histogram |
| `io.csv` | Readable copy of port opens, nonempty serial operations, short writes and write errors, including fragmented or malformed traffic |

TX timestamps mark the start of the write that completed a packet. RX timestamps
mark the return of the read that completed it. A batched read can give several
replies the same timestamp. `latest_tx_sequence` is the latest observed write
on the stream, and does not establish acknowledgement. Times use the host monotonic clock.
The six joints are index, middle, ring, pinky, thumb flexion and thumb rotation.

| Reply mode | Position | Current | Rotor speed | 30 touch channels |
| --- | --- | --- | --- | --- |
| 0 | Yes | Yes | — | Yes |
| 1 | Yes | — | Yes | Yes |
| 2 | Yes | Yes | Yes | — |

Unavailable values stay blank. Shaft speed uses the gear ratios in
`session.json`. When tachometer data is absent, a separate encoder estimate
uses a baseline of at least 20 ms. Motor torque is estimated from current.
Temperatures and battery come from Studio's configured Bluetooth device at
its own cadence. The export excludes snapshots predating capture, joins the
latest available sample for up to 15 seconds and records its age.

## Capture boundary

The child runs with its own script, arguments, interpreter and working directory.
A child-only Python startup hook observes `serial.Serial` on the selected path.
It calls each original operation once and appends a binary record. During script execution it sends no
additional serial commands, requests no extra replies and leaves the original
threading, reply modes and cleanup to the script. File writes still cost time.
Use a local disk with enough free space. The display reads the log separately.

The capture covers bytes accepted by pySerial and returned to the script.
It cannot see unread replies after close, prove physical execution or capture
native code that bypasses pySerial. Python processes that skip site startup or
ignore `PYTHONPATH` also bypass the hook. A run without captured frames produces
a diagnostic and raw files. Keep the terminal open until recording finishes.

The recorder uses 620.606079 counts/A, gear ratios of 649.8 for flexion and 162.45 for thumb rotation, and 0.00149 N·m/A for estimated motor torque. Check the current scale against your hardware. The raw counts remain available for recalculation. Motor torque does not directly measure fingertip force.

## Troubleshooting

- **No frames** — verify the interpreter, selected port and pySerial use. The controller must run under the wrapper. A custom `sitecustomize.py` can conflict with the hook.
- **Blank channels** — inspect `reply_mode` in the telemetry CSV. The recorder does not change the controller's requested feedback.
- **No temperature or battery** — these fields need an existing local Ability Hand Studio pairing for the selected adapter and model, BlueZ and system Python with D-Bus and GLib. This repo contains no pairing data. Use `--no-health` to skip the service.
- **Incomplete data** — check `session.json` and `capture.error` for invalid frames, write errors or unparsed bytes. A TX/RX count difference alone cannot measure wire loss.
- **Rendering problems** — try `ABILITY_HAND_FORCE_CPU_RENDERER=1` before the command. Check `gui_stats.json` and, if present, `gui_errors.log`.

## Native capture on Linux

In the source checkout with an editable install, build the optional C++17 extension for the same Python interpreter you run.

```bash
make -C hand_capture PYTHON="$(command -v python)"
python -m hand_capture.demo --gui
```

The child automatically loads the extension when available. It timestamps
and appends each header and byte buffer in one writev call. Python still runs
the experiment, UI and report generator. The original Python writer remains
available when the extension is absent. Check `capture_backend` in `session.json`.

# Macro Keypad 0.1.3 (Windows)

Standalone, JSON-programmable controller for the verified 1189:8840 three-layer,
12-button/two-encoder keypad. USBWatch 0.1.8 is bundled unchanged in vendor/
for generic capture, configuration and report decoding. No pip packages are
required. Python 3.10+ and Windows are required for live input and execution.
The Python-only DSL validator and tests can run elsewhere.

Tested on "Mini Macro Programmable Keyboard, One Handed Gaming Programmable
Custom Keyboards Multifunction 12 Keys 2 Knobs Compatible for Mac OS, Windows,
Vista, Macro Keyboard Suitable for Office Gaming Lab" available from
Amazon.co.uk: https://link.amazon/B0heCrkYb

## Upgrade from 0.1.2

Copy macro_keypad.py and keypad_actions.py into your existing installation.
Keep keypad.json, keypad-unique.json, and keypad-original-bindings.json.
No setup, firmware writes, or driver changes are required for this upgrade.

## Important: original key suppression

USBPcap observes traffic; it cannot prevent the native HID keyboard driver
from forwarding keys. Raw Input is also not global device-specific suppression.
This application offers two intentionally separate modes:

- `watch`: USBPcap **preview only**, no actions executed; original keys
  still reach Windows. Use a harmless foreground window such as Notepad.
- `run`: reads the keyboard interrupt-IN endpoint through Windows' **WinUSB
  function driver**, not USBPcap. The application's isolation checks require
  one matching vendor HID collection and no remaining normal HID collections
  for this model; the vendor and WinUSB interface must have the same actual
  composite-device parent devnode. It also checks the interface number,
  HID class, USB device descriptor and endpoint 0x82 on the opened device.
  Every run reads the actual 54 stored signatures and compares them against
  the supplied profile. Without `--execute` it previews only.

The program does not install or modify drivers. Do NOT replace a USB hub,
composite parent, main keyboard, or vendor programming interface. WinUSB is
already part of Windows; whether it can be assigned to the specific HID
function on this machine, and the actual interface number, must be verified
first. No unsigned drivers, signing-policy changes, or security bypasses
are required or suggested. Keep a separate keyboard/mouse available. A
driver replacement changes the OS binding persistently; restore the original
USB Input Device (HidUsb) driver for the exact function to return to ordinary
keypad use. Stopping this application alone does not restore the original
driver. The keypad may not emit Windows keyboard events while WinUSB is bound,
even if the app is not running.

Microsoft documentation:
https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/winusb-installation
https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/winusb-architecture

## Upgrade from 0.1.1 / recovery

Copy macro_keypad.py and the new keypad_bindings.py into the existing
installation; retain keypad.json and keypad-original-bindings.json.
Run `macro-keypad.cmd setup --apply`. The firmware returns knob records
in reverse three-slot groups; write addresses follow physical record
positions, not the returned labels. This version recognizes the exact
observed interrupted layer-2 encoder write using the original backup,
allows only that known mismatch, verifies each subsequent write, and
builds the profile from the corrected logical bindings. Restoring the
original action values does not necessarily restore the original encoder
label bytes: firmware writes can retain the physical write address as
a record label. Driver isolation is still a separate step.
The fix is tested in a simulated firmware model matching the supplied
readback; it has not yet been verified on the physical keypad.

## Step 1: set up the keypad (no driver changes yet)

The observed device has vendor interface MI_00 and normal HID interface MI_01.
The original HID driver still delivers keypad input to Windows until the
separate driver-binding step. Close any other keypad configuration applications.
Do not press keypad buttons, unplug, or run other setup processes during setup.

From the unpacked directory:

```powershell
.\macro-keypad.cmd setup
```

The default is a **read-only configuration preview** (the device receives
read requests, not programming writes). It discovers the exact keypad
automatically, checks its verified layout, reads all 72 stored binding
records, and presents the plan and paths. No USBPcap address is necessary.

After reviewing the output:

```powershell
.\macro-keypad.cmd setup --apply
```

Setup preserves signatures where possible, assigns distinct signatures to
the remaining layer/action combinations, backs up the original 72 logical
binding records (normalizing encoder labels) to `keypad-original-bindings.json` before the first programming
write, and verifies all 72 records after each changed slot. It exports
`keypad-unique.json` only from verified actual hardware bindings. If the
keypad already has unique signatures, it generates the profile without
reprogramming or creating an unnecessary backup. An existing setup backup
is never overwritten: if the current configuration matches either its
original or intended records, setup can resume the same transaction.
Unexpected changes, device identity mismatches, and conflicting profile
files are rejected. Keep the backup safe; it is not a firmware or lighting
backup. The optional `--backup FILE` selects a separate backup path;
`--config FILE` selects the DSL and its generated profile location.

To preview restoring the original configuration:

```powershell
.\macro-keypad.cmd restore
```

After reviewing it, `restore --apply` restores and verifies the original
logical binding payloads (encoder labels can differ after programming). If the setup modified nothing, it may have no backup to restore.
Restore does not undo the separate Windows driver binding, and retains the
backup and profile. A run refuses an out-of-date profile; rerun setup if
needed to resume controller use.

The A/X/Y experiment was confirmed on the physical device; broader F-key
and encoder programming should still be physically verified. This version
automates initialization in user mode; it does not change USBWatch or
install a kernel driver.

## Configure actions

Edit the supplied `keypad.json`. It has examples for all 54 controls. All
control names are those used during the USBWatch investigation. The three
layer objects are keyed by 1, 2, and 3. Changing the JSON changes host actions,
not USB configuration. A rule can be one action, an ordered array of actions,
or an object with separate press/release action sequences. Defaults are
optional and apply only when a particular event is not overridden on a layer.
Unknown fields, malformed actions, unknown controls, duplicate JSON object
keys and invalid values are rejected. Missing rules do nothing.

Minimal example:

```json
{
  "schema": "macro-keypad-v1",
  "name": "Macro Keypad",
  "profile": "keypad-unique.json",
  "defaults": {
    "upper.cw": {"type": "volume", "steps": 1},
    "upper.ccw": {"type": "volume", "steps": -1}
  },
  "layers": {
    "1": {
      "U1": {"type": "run", "argv": ["notepad.exe"]},
      "U2": {"type": "keys", "keys": "CTRL+SHIFT+S"},
      "U3": [
        {"type": "run", "argv": ["calc.exe"]},
        {"type": "wait", "ms": 500}
      ],
      "M1": {"type": "window", "direction": "next"},
      "lower.cw": {"type": "scroll", "axis": "vertical", "steps": -1}
    },
    "2": {
      "upper.cw": {"type": "brightness", "delta": 5},
      "upper.ccw": {"type": "brightness", "delta": -5},
      "lower.cw": {"type": "scroll", "axis": "horizontal", "steps": 1}
    },
    "3": {
      "L1": {
        "press": {"type": "keys", "keys": ["CTRL", "C"]},
        "release": {"type": "noop"}
      }
    }
  }
}
```

| Action | Parameters |
|---|---|
| run | argv array (program then arguments), optional cwd. Uses subprocess without a shell; use a trusted config. Prefer executable files. To run a script explicitly launch its interpreter. |
| brightness | delta (percentage points, -100..100), or set (5..100). display defaults to internal (WMI); foreground-ddc optionally uses DDC/CI on the foreground window's monitor, requiring advertised support and exactly one physical panel. The optional auto mode tries WMI first and falls back to foreground DDC only if discovery fails before a write. Clamp to 5–100%. |
| volume | steps (-20..20), or mute:true to toggle mute. Standard Windows multimedia keys; steps are not guaranteed percentages. |
| scroll | axis vertical/horizontal and signed wheel detents steps (-100..100). Positive = up/right, negative = down/left. |
| keys | chord string (CTRL+SHIFT+S) or list, with up to 6 keys. Modifiers are pressed first and released last. Standard named VK keys and F1–F24; keyboard layout and foreground app matter. |
| window | next / previous (Alt+Tab / Alt+Shift+Tab) / task-view (Win+Tab). This is standard Windows switching; repeated Alt+Tab can toggle the recent two windows rather than cycling a persistent list. |
| wait | ms (0..5000), for sequences |
| noop | no effect |

External DDC support is opt-in; monitor firmware varies, and Windows WMI
brightness applies only to a supported internal display. Actual API calls
are Windows-dependent. If using an external monitor, enable DDC/CI on that
monitor if supported and explicitly set the display field on the brightness
actions. For example:

```json
"upper.cw": {"type": "brightness", "delta": 5, "display": "foreground-ddc"},
"upper.ccw": {"type": "brightness", "delta": -5, "display": "foreground-ddc"},
"upper.press": {"type": "brightness", "set": 50, "display": "foreground-ddc"}
```

The optional display value "auto" tries WMI first; it falls back to the
foreground DDC monitor only if WMI discovery fails before a brightness
write. A write failure or timeout never triggers a second write. Validate
DDC support on the actual monitor before relying on it. The default remains
"internal". Use `macro-keypad.cmd test-action 2 upper.cw --execute` to
test one configured action independently of USB capture. PowerShell
diagnostics are now included in the error message. SendInput is subject to normal foreground and UIPI
restrictions; the app does not elevate, bypass them or target other sessions.
A key chord sends a complete press/release, not persistent held modifiers.
Actions from an untrusted JSON file can launch programs or control the
foreground application; review the file before executing.

## Preview

```powershell
.\macro-keypad.cmd validate --config keypad.json
.\macro-keypad.cmd test-action 2 upper.cw --config keypad.json
```

The first command validates the DSL and reports whether setup has generated
a unique profile. Use the generated actual profile for live preview.

```powershell
.\macro-keypad.cmd watch USBPcap1:6 --config keypad.json --duration 20 --log preview.jsonl
```

This requires USBPcap and its normal capture permissions. It logs decoded
logical actions and planned commands but executes none. Unknown/ambiguous
layer signatures are not used as triggers. Hold a button down to see a
press, release for the matching release. Rotation produces a short pulse.
No repeated trigger occurs merely from seeing the same held report.

## Exclusive execution (only after verified driver binding)

After the exact keyboard interface is verified and assigned WinUSB,
use `inspect` to confirm only the vendor HID collection is present and a
WinUSB function is listed. The observed keyboard interface MI_01 is the
default. Never assign WinUSB to MI_00 (the programming interface).

```powershell
.\macro-keypad.cmd inspect
.\macro-keypad.cmd run --config keypad.json --duration 20 --log exclusive-preview.jsonl
.\macro-keypad.cmd run --config keypad.json --execute
```

The first run uses direct WinUSB reads but does not execute DSL actions.
Verify in Notepad that no original keystrokes arrive while decoded events
are printed. Then enable execute; before either mode starts, the app compares
all 54 unique signatures in the profile to a fresh stored configuration
read through the remaining vendor HID interface. No USBPcap required for
exclusive execution. Windows produces only the configured synthetic
actions or process launches. This claim is conditional on actual successful
driver isolation and must be tested physically. One device is supported
at a time, and reconnecting requires restarting the program. WinUSB
timestamps are application receipt times, not bus timestamps. The event
rows use bus/device zero because there is no USBPcap capture address.

Actions run in a bounded worker queue, while input is read independently.
A burst of slow operations can fill the queue; execution then stops instead
of continuing a large backlog. Ordinary action errors (e.g. an unsupported
brightness API or missing executable) report an action-error JSON record
on stderr and abandon only that event's remaining action sequence; subsequent
events continue. Failed brightness targets have a 10-second retry cooldown.
Unexpected internal errors and queue overflow remain fatal. Ctrl+C drops
queued actions, though an action already in progress may finish. No automatic
reconnect or execution retry. Edit the file and restart to reload it.

To return to ordinary keypad use, restore the original stored mappings
with `restore` and `restore --apply`, if there is a setup backup, and
separately restore the keyboard function's original Windows HID driver.

## Validation

```powershell
python -m unittest discover -s tests -v
```

The test suite covers the JSON DSL, action dispatch and Win32 ABI structure
sizes, device-specific isolation guard, event decoding, unique profile checks,
and queue handling. Setup tests use a simulated device and cover preview,
backup creation, apply, idempotency, interrupted transaction recovery,
external-edit refusal and restoration. The Windows WinUSB path/action APIs and driver
transition have not yet been exercised on the physical keypad. No driver
installation is included in this distribution. Before attempting it, confirm
the exact hardware interface and that a recovery keyboard is available.

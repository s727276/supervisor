# iPhone Supervisor

A small Mac command line tool. It puts your own iPhone on iOS 27 into supervised mode over USB without erasing it. Then it enrolls the iPhone in your MDM server when your server is ready.

Personal use only. Use it on your own devices only.

The method comes from this tested public write-up: <https://attentionawareness.com/blog/supervise-iphone-ios-27-without-erasing>. It was tested on 2026-10-05 on an iPhone SE 2 on iOS 27.2.

## What it does

1. `prepare` makes a small backup that holds one file: `CloudConfigurationDetails.plist` in the domain `SysSharedContainerDomain-systemgroup.com.apple.configurationprofiles`. Then it restores that backup **without system files**:

   ```
   idevicebackup2 -u <UDID> restore --skip-apps --remove --reboot <backup folder>
   ```

   There is no `--system` flag on purpose. On iOS 27 a restore with system files loses data. With no system files, the iPhone restarts into the setup screens and keeps the data.

2. `supervise` pairs again with the iPhone while it is in setup. It sends `SetCloudConfiguration` to the lockdown service `com.apple.mobile.MCInstall` with the cloud configuration dictionary and `IsSupervised` true. It retries for a few minutes, because the service can fail for some seconds after the restart. Then it sends `GetCloudConfiguration` and checks that `IsSupervised` is true. Then you tap Continue on the iPhone, if the screen is still there.

3. `enroll` handles the MDM enrollment profile. Your MDM server URL is a flag and a saved setting, so you can fill it in later.

## Safety rules the tool follows

- Before any change it tells you to turn off Find My and make a full backup. It asks you to type `yes` to continue. `--yes` skips the question.
- It refuses to run when the iPhone is locked with its passcode, is not trusted, or is not on iOS 27.
- It never asks for or stores your Apple ID password. It never asks for your passcode on the Mac. You type both on the iPhone only.
- It never erases the iPhone. The restore command has no `--system` flag and the tool has no erase request.
- It prints plain lines only. Each line starts with `OK:`, `ERROR:`, `STEP`, `NEXT:`, `TODO:`, or `RESULT: SUCCESS` / `RESULT: FAILED` / `RESULT: REFUSED` / `RESULT: NOT READY` / `RESULT: ACTION NEEDED`. There is no colour and no spinner. VoiceOver reads each line on its own.
- Every line also goes to a plain text log in `~/Downloads/supervisor/`, for example `supervisor-20261231-101500.log`.

## Requirements

- A Mac with macOS 14 or later. Apple silicon is what the write-up used.
- A USB cable.
- An iPhone on iOS 27.x. iOS 28 and later are not supported. iOS 26 and earlier use a different method and are not supported by this tool.
- Python 3. On a Mac, run `python3 --version` to check. If it is missing, install Python 3 from <https://www.python.org/downloads/>.
- libimobiledevice for `idevicebackup2`:

  ```
  brew install libimobiledevice
  ```

- Internet access on the first run. The tool makes its own private Python environment at `~/Library/Application Support/iPhoneSupervisor/.venv` and installs `pymobiledevice3==11.85.0` there. It does not touch your system Python.

## Why two tools

- **libimobiledevice (`idevicebackup2`) for the restore.** The tested method uses this exact command. Other tools such as Cowabunga Lite and GoldenNugget use the same mobilebackup2 restore engine. This tool only adds `--skip-apps --remove --reboot` and never `--system`.
- **pymobiledevice3 in a private environment for the rest.** libimobiledevice has no command to send `SetCloudConfiguration` or `GetCloudConfiguration` to `com.apple.mobile.MCInstall`. pymobiledevice3 has a direct Python API for this service (`MobileConfigService`), for pairing, for device info, and for silent profile install. Pairing records are shared, so pairing with pymobiledevice3 is enough for `idevicebackup2`.

## Commands

Run all commands from the `supervisor` folder. Put your iPhone on the cable first.

```
cd supervisor

python3 supervisor.py check
python3 supervisor.py pair
python3 supervisor.py prepare
python3 supervisor.py supervise
python3 supervisor.py status
python3 supervisor.py enroll --server https://your-mdm-server.example/enroll
```

### `check`

Shows the connected iPhone, model, iOS version, trust state, lock state, and current supervision state. Changes nothing.

### `pair`

Pairs this Mac with the iPhone. Tap Trust and type your passcode on the iPhone. `prepare` and `supervise` also pair when they need to.

### `prepare`

Before you run it:

1. On the iPhone: Settings > your name > Find My > Find My iPhone > off.
2. Make a full backup with Finder or iCloud.
3. Keep the cable connected.

`prepare` makes the small backup, checks it, and restores it without system files. The iPhone restarts into the setup screens. It prints the steps for the iPhone, one at a time.

### `supervise`

Run this right away while the iPhone is in setup, and stop on the "Restore Completed" screen. Do not tap Continue yet.

`supervise` pairs again if needed (tap Trust and type your passcode on the iPhone), sends `SetCloudConfiguration`, and reads it back with `GetCloudConfiguration`. It retries for 180 seconds by default. Use `--timeout SECONDS` to change that.

After `RESULT: SUCCESS`:

- Tap Continue on the iPhone if the "Restore Completed" screen is still open. In some runs the screen never shows and the iPhone goes to the Home screen by itself. That is fine.
- Turn Find My back on.
- The iPhone may ask for your Apple Account password one time. Type it on the iPhone only.
- Your photos, apps, and data stay where they were. The write-up saw this on one iPhone SE 2 on iOS 27.2.

### `status`

Shows the supervision state, the installed configuration profiles, the saved MDM server URL, and whether the supervisor identity file exists. Changes nothing.

### `enroll`

```
python3 supervisor.py enroll --server https://your-mdm-server.example/enroll
python3 supervisor.py enroll --server https://your-mdm-server.example --file ~/Downloads/enrollment.mobileconfig
```

What it does:

1. Checks the URL starts with `https://` and saves it in `~/Library/Application Support/iPhoneSupervisor/settings.json`. The Apple ID password is never stored.
2. Gets the enrollment profile. It downloads it from the server URL, or reads the file from `--file`. The profile must be a real MDM enrollment profile: a configuration profile with a `com.apple.mdm` payload, including the `ServerURL`, `Topic`, and MDM client identity certificate that your MDM server provides.
3. Checks that it is an MDM profile, saves it to `~/Downloads/supervisor/mdm-enrollment.mobileconfig`, and installs it on the supervised iPhone without touching the screen. The install uses the supervisor identity from `supervise`.
4. If the install fails, it prints the exact error and the steps to install the saved profile by hand (AirDrop it to the iPhone, open it in Files, tap Install).

**TODO placeholder.** A working MDM enrollment profile cannot be written by hand. It needs the push topic and the client identity certificate from your MDM server. So when no URL is saved yet, or the server does not return a profile, `enroll` writes `~/Downloads/supervisor/mdm-enrollment-TODO.txt` with the exact remaining steps and prints "RESULT: NOT READY" or "RESULT: FAILED". Nothing is installed in that case.

## Files on your Mac

- `~/Downloads/supervisor/supervisor-<date>-<time>.log`: plain text log of every run.
- `~/Downloads/supervisor/backup-<date>-<time>/<UDID>/`: the small backup made by `prepare`.
- `~/Downloads/supervisor/mdm-enrollment.mobileconfig`: the enrollment profile from `enroll`.
- `~/Downloads/supervisor/mdm-enrollment-TODO.txt`: the placeholder with TODO steps.
- `~/Library/Application Support/iPhoneSupervisor/settings.json`: saved MDM server URL and organization name.
- `~/Library/Application Support/iPhoneSupervisor/supervisor-identity.pem`: the supervisor identity (private key and certificate). It is sent to the iPhone only as its public certificate in `SupervisorHostCertificates`. Keep it private.
- `~/Library/Application Support/iPhoneSupervisor/.venv`: the private Python environment with pymobiledevice3.

## What was tested here

This cloud machine is Linux and has no USB device, so the hardware steps were not run. The mock tests cover:

- Building `CloudConfigurationDetails.plist` and the cloud configuration dictionary.
- Building the iOS 27 small backup: `Status.plist` version 3.3, `Manifest.plist` version 10.0, `Manifest.db` rows, the NSKeyedArchiver file metadata, the payload path, and the backup checks.
- The MCInstall request format and reply parsing, including `ErrorChain` and error 14002.
- The retry loop: success, retries with backoff, pairing on `not_paired`, Trust timeout, Trust declined, locked iPhone, read-back check, already-present handling, and timeout.
- The command flows for `check`, `pair`, `prepare`, `supervise`, `status`, and `enroll`: safety question, refusals, exact error lines, plain output, log files, settings, and the TODO placeholder.
- The restore command flags, with a check that `--system` is absent.
- The helper error mapping and helper result handling.

Run the tests on the Mac too:

```
cd supervisor
python3 -m unittest discover -s tests -v
```

## What still needs the real hardware

These parts were written from the tested write-up and from the public pymobiledevice3 and GoldenNugget source, but they need Andrew's iPhone and Mac to prove:

- `idevicebackup2 restore --skip-apps --remove --reboot` on the iPhone with the generated iOS 27 backup (the write-up tested this method; the exact backup files here are built for iOS 27's backup format 3.3).
- Pairing before the restore and again in setup.
- `SetCloudConfiguration` with `IsSupervised` true and the generated supervisor certificate, and the `GetCloudConfiguration` read-back on iOS 27.2.
- The setup screen flow: "Press home to upgrade", passcode, Trust, "Restore Completed".
- Silent install of the MDM enrollment profile once the MDM server provides one.
- The one-time Apple Account password prompt after supervision.

Only iOS 27.x is accepted. The write-up tested one model (iPhone SE 2) on iOS 27.2, and other models and iOS 27.0 were not tested.

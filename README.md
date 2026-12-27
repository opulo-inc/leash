# Leash

Leash is a control API for the LumenPnP, written in Python. Use it to move the machine, run the pumps and lights, read the sensors, feed parts, and take pictures.

```python
from leash import Lumen

with Lumen() as lumen:
    lumen.home()
    lumen.goto(x=100, y=50)
    lumen.finishMoves()
    print(lumen.getPosition())
```

`with` connects to the machine, and switches the pumps off and disconnects at the end, even if your script stops with an error.

## Installing

Ideally in a virtual environment:

```bash
pip install git+https://github.com/opulo-inc/leash.git@v2.0.0
```

Then see what it finds:

```bash
python -m leash
```

This lists the motherboards and cameras that are plugged in.

On Linux:

- Install `v4l-utils` if you use the cameras. Leash needs it to set the exposure reliably.
- If the motherboard can't be opened because of permissions, run `sudo usermod -aG dialout $USER`, then log out and back in.

## Moving

Distances are in mm and speeds in mm per second.

```python
lumen.home()                        # or home("Z") for one axis
lumen.goto(x=10, y=10)              # any of x, y, z, a and b
lumen.goto(z=20, speed=50)
lumen.moveBy(x=-5)                  # from where it is now
lumen.safeZ()                       # both nozzles up

lumen.speed = 300                   # for moves that don't give a speed

lumen.finishMoves()                 # waits until the machine has stopped
lumen.sleep(2)                      # the same, and then 2 seconds more
lumen.idle()                        # pumps and lights off, nozzles up, head out of the way
```

X, Y and Z are in the machine's own coordinates, with 0 at the limit switches. Z 31.5 is where both nozzles are at the same height. Lower numbers bring one nozzle down, and higher numbers the other.

A move returns as soon as the machine has it in its queue. Call `finishMoves()` before anything that has to wait for the machine, like taking a picture.

## Pumps And Vacuum

```python
lumen.leftPump.on()                 # pump and valve
lumen.sleep(1)
print(lumen.leftPump.getPressure()) # raw reading, lower is more vacuum
print(lumen.leftPump.getTemperature())
lumen.leftPump.off()
```

`lumen.rightPump` works the same.

## Ring Lights

```python
lumen.topLight.on()                 # white
lumen.bottomLight.on((218, 165, 32), brightness=100)
lumen.lights.on("green")            # both
lumen.lights.off()
```

## Feeders

```python
feeder = lumen.photon.feeder(1)     # the feeder in slot 1
feeder.feed(4)                      # feeds 4 mm and waits until it is done
feeder.feed(-2)                     # backward

for feeder in lumen.photon.scan():
    print(feeder.address, feeder.uuid)
```

## Cameras

The LumenPnP's own cameras are part of `Lumen`. They stay closed until you connect them:

```python
lumen.topCamera.connect()
image = lumen.topCamera.getImage()  # an OpenCV image
```

You don't need a LumenPnP to use a camera. `Camera` opens any USB camera, by its name or by its path:

```python
from leash import Camera

camera = Camera("LumenPnP Top")
camera.connect()
image = camera.getImage()
camera.close()
```

### See What Is Plugged In

```bash
python -m leash
```

On Linux this prints something like:

```
Motherboards:
  /dev/ttyACM0

Cameras:
  LumenPnP Top
    path: /dev/v4l/by-id/usb-ZCGD_LumenPnP_Top_01-video-index0
    port: /dev/v4l/by-path/platform-xhci-usb-0:1.1:1.0-video-index0
  HD Webcam
    path: /dev/v4l/by-id/usb-Acme_HD_Webcam-video-index0
    port: /dev/v4l/by-path/platform-xhci-usb-0:1.2:1.0-video-index0
```

Copy the name, path or port from here. In a script, `listCameras()` gives you the same list:

```python
from leash import listCameras

for camera in listCameras():
    print(camera.name, camera.path, camera.port)
```

### By Name

This is the easiest way, and it works on every computer:

```python
Camera("LumenPnP Top")
Camera("webcam")                    # any part of the name, upper or lower case
```

The name has to fit exactly one camera. If it fits none or several, `connect()` raises an error that lists what it saw. Leash never just opens the first camera it finds.

`Camera()` without a name looks for "LumenPnP". That works when only one LumenPnP camera is plugged in. A machine has two, so give the full name there.

### By Path

Use a path when two cameras have the same name:

```python
Camera(path="/dev/v4l/by-id/usb-Acme_HD_Webcam-video-index0")
```

Which one to use depends on what should stay the same:

| Use | It means | Good for |
|---|---|---|
| `path`, in `/dev/v4l/by-id` | this camera, in any USB port | cameras that move around |
| `port`, in `/dev/v4l/by-path` | whatever camera is in this USB port | two identical cameras, or a jig where a broken camera gets swapped |
| `/dev/video0` | whichever camera Linux found first | a quick try, because the number can change after a restart |

Two identical cameras often have the same id, so only one of them shows up in `by-id`. Tell them apart by `port`, and keep each one in its own USB port.

On macOS, the path is a long number like `0x1420000bda5842`. It belongs to the camera and its USB port together, so it changes when you move the camera to another port.

You can give both a name and a path. Then both have to fit, which catches the wrong camera being plugged into a port:

```python
Camera("LumenPnP Top", path="/dev/v4l/by-path/platform-xhci-usb-0:1.1:1.0-video-index0")
```

### Pictures And Settings

```python
camera = Camera("LumenPnP Top", width=1280, height=720, exposure=50)
camera.connect()

image = camera.getImage()           # always taken after this call, never an old one
camera.setExposure(80)              # in steps of 0.1 ms, so this is 8 ms

camera.setControl("gain", 10)       # anything else the camera has, on Linux
print(camera.getControl("gain"))
```

The normal picture is 1920 by 1080, with an exposure of 100 (10 ms). Automatic exposure is off, so pictures stay the same from one to the next.

- **Linux:** install `v4l-utils`. Then `v4l2-ctl -d /dev/video0 --list-ctrls` shows every setting a camera has.
- **macOS:** the exposure and the other settings can't be changed.

The image is a normal OpenCV array: height by width by 3, with the colors in the order blue, green, red. Save one with `cv2.imwrite("picture.png", image)`.

### When It Doesn't Connect

| The error says | Do this |
|---|---|
| No camera called ... | Run `python -m leash` and compare the name. If the camera isn't in the list, check the cable, and that you didn't use a USB hub without power. |
| More than one camera is called ... | Use more of the name, or a path. |
| No camera at ... | It was unplugged or moved to another port. Run `python -m leash` for the new path. |
| ... was found but could not be opened | Close OpenPnP or whatever else is using it. On macOS, also allow the camera for your terminal under System Settings, Privacy and Security, Camera. |
| ... opened but sends no pictures | Unplug it and plug it back in. Two cameras on one USB hub can be too much. Try separate ports or a smaller picture. |

## Anything Else

`send()` takes any G-code, waits for the machine's answer, and returns the lines it printed:

```python
lumen.send("M906 B300")             # right nozzle motor current to 300 mA
print(lumen.send("M119"))
```

There are also `getEndstops()`, `getDrivers()`, `getFirmware()`, `getUUID()` and `setPin()` for checking a motherboard.

## Errors

Every call either works or raises a `LeashError` that says what went wrong:

```python
from leash import LeashError

try:
    feeder.feed(4)
except LeashError as error:
    print(error)
```

Leash logs what it does with Python's `logging`, under the name `leash`. To see every command:

```python
import logging
logging.basicConfig(level=logging.DEBUG)
```

## Coming From Version 1

Version 2 is a rewrite, and most names stayed. These changed:

| Version 1 | Version 2 |
|---|---|
| `connect()` returns `False` if it fails | `connect()` raises an error |
| `disconnect()` | `close()` |
| `setSpeed(f=36000)`, mm per minute | `lumen.speed = 600`, mm per second |
| `sm.send()` returns one line of text | `send()` returns a list of lines |
| `lightOn("TOP", r, g, b, a)` | `topLight.on((r, g, b), a)` |
| `lightOff("BOT")` | `bottomLight.off()` |
| `home(x=False, y=False)` | `home("Z")` |
| `Lumen(topCam=0)`, `topCam.capture()` | `topCamera.connect()`, `topCamera.getImage()` |
| `Camera(0)`, by number | `Camera("LumenPnP Top")`, by name or path |
| `photon.moveFeedForward(1, 40)` | `photon.feeder(1).feed(4)` |

To stay on the old version, install commit `ebd58c3`:

```bash
pip install git+https://github.com/opulo-inc/leash.git@ebd58c3
```

## Working On Leash

The tests run against a made-up motherboard, so you don't need a machine:

```bash
hatch run test
```

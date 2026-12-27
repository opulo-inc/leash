"""
A USB camera, on the LumenPnP or anywhere else.

    from leash import Camera

    camera = Camera("LumenPnP Top")     # any part of its USB name
    camera.connect()

    image = camera.getImage()           # always taken after this call
    camera.setExposure(50)
    camera.close()

Every call either works or raises a CameraError that says what went wrong.
"""

import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2

from .errors import LeashError
from .log import logToPython

# OpenCV keeps a few frames in a queue. Between reads the queue fills with frames
# from just after the previous read and then stops, so the next read returns an old
# frame, from before the tape moved. A queued frame comes back almost instantly.
# A frame that was captured after we asked makes grab() wait. getImage() throws
# frames away until one made it wait.
FRESH_FRAME_WAIT_SECONDS = 0.005
# The most frames thrown away for one image. It is more than the queue holds, so
# the frame we keep is new even if grab() never waited.
MAX_STALE_FRAMES = 6


class CameraError(LeashError):
    """Something went wrong with the camera."""


class Camera:

    def __init__(self, name=None, path=None, width=1920, height=1080, exposure=100, log=None):
        """
        `name` is any part of the camera's USB name, like "LumenPnP Top". Upper and
        lower case don't matter. Without a name or a path, it is "LumenPnP".

        `path` is where the camera is, as listCameras() shows it. Use it when two
        cameras have the same name. With both, the camera has to match both.

        `exposure` is in steps of 0.1 ms. macOS does not let us set it.

        `log` is called with a level and a message, like the one of Lumen.
        """
        self.path = str(path).strip() if path else None
        self.cameraName = name.strip() if name else (None if self.path else "LumenPnP")
        self._log = log or logToPython
        self.width, self.height, self.exposure = width, height, exposure
        self._capture = None
        self._device = None             # /dev/videoN, on Linux

    # ---- connecting ----

    def connect(self):
        """Finds the camera by name, opens it, and checks that it sends pictures."""
        if self.isConnected():
            return
        source, api, description = self._find()
        self._log("info", f"Opening camera {description}")

        self._device = source if api == cv2.CAP_V4L2 else None
        if self._device and shutil.which("v4l2-ctl"):
            # OpenCV doesn't set the format reliably, so set it before OpenCV opens the camera
            try:
                self._v4l2(f"--set-fmt-video=width={self.width},height={self.height},pixelformat=MJPG")
            except CameraError as error:
                self._log("warning", str(error))

        self._capture = cv2.VideoCapture(source, api)
        try:
            if not self._capture.isOpened():
                raise CameraError(f"Camera {description} was found but could not be opened. Is another program using it?")
            self._capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            if self._device:
                try:
                    self.setExposure(self.exposure)
                except CameraError as error:
                    self._log("warning", str(error))
            self._waitForFirstImage(description)
        except BaseException:
            self.close()
            raise

    def isConnected(self):
        return self._capture is not None

    def close(self):
        if self._capture is not None:
            self._capture.release()
        self._capture = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.close()

    def _waitForFirstImage(self, description):
        for _ in range(15):
            ok, image = self._capture.read()
            if ok:
                break
            time.sleep(0.1)
        else:
            raise CameraError(f"Camera {description} opened but sends no pictures")
        height, width = image.shape[:2]
        if (width, height) == (self.width, self.height):
            self._log("info", f"Camera is sending {width}x{height}")
        else:
            self._log("warning", f"Camera is sending {width}x{height}, not {self.width}x{self.height}")

    # ---- pictures ----

    def getImage(self):
        """Takes a picture now, and returns it as a numpy array (height, width, BGR)."""
        self._requireConnection()
        for _ in range(MAX_STALE_FRAMES):
            started = time.monotonic()
            if not self._capture.grab():
                raise CameraError("The camera stopped sending pictures")
            if time.monotonic() - started >= FRESH_FRAME_WAIT_SECONDS:
                break
        ok, image = self._capture.retrieve()
        if not ok:
            raise CameraError("The camera sent a picture that could not be read")
        return image

    # ---- settings ----

    def setExposure(self, exposure):
        """Turns automatic exposure off and sets it by hand, in steps of 0.1 ms."""
        self._requireConnection()
        if self._device is None:
            self._log("debug", "Exposure can't be set on this system")
            return
        if shutil.which("v4l2-ctl"):
            self.setControl("auto_exposure", 1)
            self.setControl("exposure_time_absolute", exposure)
        else:
            self._capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
            if not self._capture.set(cv2.CAP_PROP_EXPOSURE, exposure):
                raise CameraError(f"Could not set the camera's exposure to {exposure}. Install v4l-utils and try again")
        self.exposure = exposure

    def setControl(self, name, value):
        """
        Sets any other camera setting, like "gain" or "white_balance_automatic". Linux only.

        "v4l2-ctl -d /dev/video0 -l" lists what a camera has.
        """
        self._requireConnection()
        self._v4l2("-c", f"{name}={value}")

    def getControl(self, name):
        """Reads a camera setting. Linux only."""
        self._requireConnection()
        return int(self._v4l2("-C", name).rpartition(":")[2])

    def _v4l2(self, *arguments):
        if self._device is None:
            raise CameraError("Camera settings can only be changed on Linux")
        try:
            done = subprocess.run(
                ["v4l2-ctl", "-d", self._device, *arguments], capture_output=True, text=True, timeout=10
            )
        except FileNotFoundError:
            raise CameraError("v4l2-ctl is not installed. It is in the v4l-utils package") from None
        except subprocess.TimeoutExpired:
            raise CameraError(f"v4l2-ctl {' '.join(arguments)} did not finish") from None
        if done.returncode:
            raise CameraError(f"The camera refused {' '.join(arguments)}: {(done.stderr or done.stdout).strip()}")
        return done.stdout

    # ---- the details ----

    def _requireConnection(self):
        if not self.isConnected():
            raise CameraError("The camera is not connected. Call connect() first")

    def _find(self):
        """
        Picks the camera. Returns (what OpenCV opens, OpenCV's backend, a description).

        Raises an error unless exactly one camera fits. It never falls back to
        whatever camera happens to be first.
        """
        found = listCameras()
        seen = "; ".join(f"{camera.name} at {camera.path}" for camera in found) or "none"

        matches = found
        if self.path:
            matches = [camera for camera in matches if camera.isAt(self.path)]
            if not matches:
                raise CameraError(f"No camera at {self.path}. Cameras seen: {seen}")
        if self.cameraName:
            matches = [camera for camera in matches if camera.isCalled(self.cameraName)]
            if not matches:
                at = f" at {self.path}" if self.path else ""
                raise CameraError(f"No camera called {self.cameraName!r}{at}. Cameras seen: {seen}")
        if len(matches) > 1:
            places = "; ".join(f"{camera.name} at {camera.path}" for camera in matches)
            raise CameraError(
                f"More than one camera is called {self.cameraName!r}. Use more of the name, or a path: {places}"
            )
        camera = matches[0]
        api = cv2.CAP_AVFOUNDATION if sys.platform == "darwin" else cv2.CAP_V4L2
        return camera.source, api, f"{camera.name} at {camera.path}"


@dataclass
class CameraInfo:
    """
    One camera that is plugged in.

    `path` stays the same when you unplug the camera and plug it back in, so it
    is safe to write down. `port` belongs to the USB port, whichever camera is in
    it. macOS only knows a `path`, and it changes with the USB port.
    """

    name: str
    path: str
    port: str = None
    source: object = field(default=None, repr=False)    # what OpenCV opens
    _names: tuple = field(default=(), repr=False)       # everything it is called

    def isCalled(self, name):
        return any(name.casefold() in known.casefold() for known in (self.name, *self._names))

    def isAt(self, path):
        path = str(path).strip()
        if path in (self.path, self.port, self.source):
            return True
        # Any other link to the same device
        return isinstance(self.source, str) and str(Path(path).expanduser().resolve()) == self.source


def listCameras():
    """Every camera that is plugged in, as a list of CameraInfo."""
    if sys.platform == "darwin":
        return _macCameras()
    if sys.platform.startswith("linux"):
        return _linuxCameras()
    raise CameraError(f"Cameras are not supported on {sys.platform}")


def _linuxCameras(dev=Path("/dev"), system=Path("/sys/class/video4linux")):
    # One camera has several /dev/videoN. Index 0 is the picture, the others are only metadata.
    by_id = _links(dev / "v4l" / "by-id")
    by_port = _links(dev / "v4l" / "by-path")
    labels = {}
    for node in system.iterdir() if system.is_dir() else []:
        name, index = node / "name", node / "index"
        if not index.exists() or index.read_text().strip() == "0":
            labels[str(dev / node.name)] = name.read_text(errors="replace").strip() if name.exists() else node.name

    found = []
    for device in sorted({*by_id, *by_port, *labels}):
        link = by_id.get(device)
        # "usb-ZCGD_LumenPnP_Top_1234-video-index0" says "LumenPnP Top" with underscores
        id_name = Path(link).name.replace("_", " ") if link else ""
        found.append(
            CameraInfo(
                name=labels.get(device) or id_name or device,
                path=link or by_port.get(device) or device,
                port=by_port.get(device),
                source=device,
                _names=(id_name,),
            )
        )
    return found


def _links(folder):
    """Which device each lasting link in this folder points to, as {device: link}."""
    links = sorted(folder.iterdir()) if folder.is_dir() else []
    return {str(link.resolve()): str(link) for link in links if link.name.endswith("-video-index0")}


def _macCameras():
    """
    OpenCV on macOS opens a camera by its number in a list. It sorts video and muxed
    devices by their unique id. That id includes the USB port, so the order changes
    when a camera moves to another port. This list has to be made the same way, or
    the number opens a different camera.
    """
    try:
        import AVFoundation
    except ImportError:
        raise CameraError("pyobjc-framework-AVFoundation is needed to find the camera on macOS") from None
    kinds = (AVFoundation.AVMediaTypeVideo, AVFoundation.AVMediaTypeMuxed)
    devices = [d for kind in kinds for d in AVFoundation.AVCaptureDevice.devicesWithMediaType_(kind) or []]
    known = sorted(((str(d.localizedName()), str(d.uniqueID())) for d in devices), key=lambda c: c[1])
    return [CameraInfo(name=name, path=uid, source=number) for number, (name, uid) in enumerate(known)]

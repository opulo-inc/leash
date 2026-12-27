import cv2
import numpy as np
import pytest

from leash import Camera, CameraError, listCameras
from leash import camera as module


class Capture:
    """A camera whose first three frames are old ones, still waiting in the queue."""

    def __init__(self, *_):
        self.frame = 0

    def isOpened(self):
        return True

    def set(self, *_):
        return True

    def read(self):
        return True, np.zeros((1080, 1920, 3), np.uint8)

    def grab(self):
        self.frame += 1
        if self.frame > 3:
            module.time.sleep(0.01)
        return True

    def retrieve(self):
        return True, np.full((1080, 1920, 3), self.frame, np.uint8)

    def release(self):
        pass


@pytest.fixture
def cameras(monkeypatch, tmp_path):
    """Four cameras on Linux: a top and a bottom one, and two identical webcams."""
    dev, system = tmp_path / "dev", tmp_path / "system"
    plugged = [
        ("video0", "LumenPnP Top", "usb-ZCGD_LumenPnP_Top_01", "pci-usb-0:1.1"),
        ("video2", "LumenPnP Bottom", "usb-ZCGD_LumenPnP_Bottom_01", "pci-usb-0:1.2"),
        ("video4", "HD Webcam", "usb-Acme_HD_Webcam", "pci-usb-0:1.3"),
        # The same id as the other one, so it gets no link by id
        ("video6", "HD Webcam", None, "pci-usb-0:1.4"),
    ]
    (dev / "v4l" / "by-id").mkdir(parents=True)
    (dev / "v4l" / "by-path").mkdir()
    for device, name, by_id, by_port in plugged:
        metadata = f"video{int(device[5:]) + 1}"
        for index, node in enumerate((device, metadata)):
            (dev / node).touch()
            (system / node).mkdir(parents=True)
            (system / node / "name").write_text(name + "\n")
            (system / node / "index").write_text(f"{index}\n")
            if by_id:
                (dev / "v4l" / "by-id" / f"{by_id}-video-index{index}").symlink_to(dev / node)
            (dev / "v4l" / "by-path" / f"{by_port}-video-index{index}").symlink_to(dev / node)

    find = module._linuxCameras
    monkeypatch.setattr(module, "_linuxCameras", lambda: find(dev, system))
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.shutil, "which", lambda _: None)
    monkeypatch.setattr(cv2, "VideoCapture", Capture)
    return dev


def opened(camera):
    """The name of the device that connect() would open."""
    return camera._find()[0].rpartition("/")[2]


def test_list(cameras):
    found = listCameras()
    assert [camera.name for camera in found] == ["LumenPnP Top", "LumenPnP Bottom", "HD Webcam", "HD Webcam"]
    assert found[0].path.endswith("by-id/usb-ZCGD_LumenPnP_Top_01-video-index0")
    assert found[0].port.endswith("by-path/pci-usb-0:1.1-video-index0")
    assert found[3].path == found[3].port


def test_by_name(cameras):
    assert opened(Camera("LumenPnP Top")) == "video0"
    assert opened(Camera("bottom")) == "video2"
    # The maker is only in the id
    assert opened(Camera("ZCGD LumenPnP Top")) == "video0"


def test_by_path(cameras):
    for camera in listCameras():
        device = camera.source.rpartition("/")[2]
        assert opened(Camera(path=camera.path)) == device
        assert opened(Camera(path=camera.port)) == device
        assert opened(Camera(path=camera.source)) == device
        assert opened(Camera(camera.name, path=camera.port)) == device


def test_errors_say_what_is_there(cameras):
    with pytest.raises(CameraError, match="More than one camera is called 'LumenPnP'"):
        Camera().connect()
    with pytest.raises(CameraError, match="Use more of the name, or a path"):
        Camera("HD Webcam").connect()
    with pytest.raises(CameraError, match="No camera called 'Gopro'.*LumenPnP Top at"):
        Camera("Gopro").connect()
    with pytest.raises(CameraError, match="No camera at /dev/video99"):
        Camera(path="/dev/video99").connect()
    with pytest.raises(CameraError, match="No camera called 'Webcam' at"):
        Camera("Webcam", path=listCameras()[0].path).connect()


def test_image_is_never_an_old_one(cameras):
    with Camera("LumenPnP Top") as camera:
        assert camera.getImage()[0, 0, 0] == 4


def test_settings_without_v4l2_ctl(cameras):
    with Camera("LumenPnP Top") as camera:
        camera.setExposure(50)
        assert camera.exposure == 50


def test_not_connected():
    with pytest.raises(CameraError, match="not connected"):
        Camera().getImage()


def test_on_a_mac(monkeypatch):
    found = [module.CameraInfo("LumenPnP Top", "0x1100", source=0), module.CameraInfo("LumenPnP Top", "0x1200", source=1)]
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(module, "_macCameras", lambda: found)
    assert Camera(path="0x1200")._find()[0] == 1
    with pytest.raises(CameraError, match="0x1100"):
        Camera("LumenPnP Top")._find()

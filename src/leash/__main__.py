"""python -m leash shows which motherboards and cameras are plugged in."""

from .camera import listCameras
from .errors import LeashError
from .marlin import findBoards


def main():
    print("Motherboards:")
    for port in findBoards() or ["none"]:
        print(f"  {port}")

    print("\nCameras:")
    try:
        cameras = listCameras()
    except LeashError as error:
        print(f"  {error}")
        return
    for camera in cameras:
        print(f"  {camera.name}")
        print(f"    path: {camera.path}")
        if camera.port and camera.port != camera.path:
            print(f"    port: {camera.port}")
    if not cameras:
        print("  none")


if __name__ == "__main__":
    main()

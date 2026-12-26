<<<<<<< HEAD
import fcntl
import glob
import mmap
import os
import queue
import signal
import threading
import time
from datetime import datetime

import numpy as np
from gpiozero import Button
from PIL import Image, ImageDraw, ImageOps

from picamera2 import Picamera2
from libcamera import controls, Transform

# ------------------------------------------------------------------ settings
FB_DEV = "/dev/fb1"
FB_SYS = "/sys/class/graphics/fb1/"
TARGET_FPS = 30
PHOTO_DIR = "/home/camera/photos"

GPIO_SHUTTER = 26
GPIO_TOP = 13
GPIO_MIDDLE = 6
GPIO_BOTTOM = 5

# --------------------------------------------------------------- application
class State:
    video = False
    capture = False
    gallery = False

state = State()
stop_event = threading.Event()
nav_events = queue.SimpleQueue()  # +1 / -1 steps sent by the buttons in gallery mode


# ------------------------------------------------------------------- display
def sysfs(name):
    with open(FB_SYS + name) as f:
        return f.read().strip()


class Display:
    """Writes RGB frames straight into the framebuffer (RGB565 or XRGB8888)."""

    def __init__(self):
        self.w, self.h = (int(v) for v in sysfs("virtual_size").split(","))
        self.bpp = int(sysfs("bits_per_pixel"))
        stride = int(sysfs("stride"))
        self.fd = os.open(FB_DEV, os.O_RDWR)
        self.mm = mmap.mmap(self.fd, stride * self.h)
        if self.bpp == 16:
            raw = np.frombuffer(self.mm, np.uint16).reshape(self.h, stride // 2)
            self.buf = raw[:, :self.w]
        elif self.bpp == 32:
            raw = np.frombuffer(self.mm, np.uint8).reshape(self.h, stride // 4, 4)
            self.buf = raw[:, :self.w, :]
        else:
            raise RuntimeError(f"Unsupported framebuffer depth: {self.bpp} bpp")

    def show(self, rgb):
        if rgb.shape[:2] != (self.h, self.w):
            img = Image.fromarray(np.ascontiguousarray(rgb))
            rgb = np.asarray(img.resize((self.w, self.h)))
        if self.bpp == 16:
            r = rgb[..., 0].astype(np.uint16)
            g = rgb[..., 1].astype(np.uint16)
            b = rgb[..., 2].astype(np.uint16)
            self.buf[:] = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        else:  # XRGB8888 in little-endian memory order: B, G, R, X
            self.buf[..., 0] = rgb[..., 2]
            self.buf[..., 1] = rgb[..., 1]
            self.buf[..., 2] = rgb[..., 0]


class ConsoleGraphics:
    """Stops the text console drawing over the panel while the app runs."""

    KDSETMODE = 0x4B3A

    def __enter__(self):
        self.fd = None
        try:
            self.fd = os.open("/dev/tty1", os.O_RDWR)
            fcntl.ioctl(self.fd, self.KDSETMODE, 1)  # KD_GRAPHICS
        except OSError as e:
            print(f"Could not switch tty1 to graphics mode: {e}")
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            fcntl.ioctl(self.fd, self.KDSETMODE, 0)  # KD_TEXT
            os.close(self.fd)


# -------------------------------------------------------------------- camera
def yuv420_to_rgb(yuv, w, h):
    """Convert a Picamera2 YUV420 (I420) frame to an h x w x 3 RGB array.

    Layout: h rows of Y, then the U plane, then the V plane, in an array with
    h*3//2 rows. Rows may be padded beyond w, so the real row length is used.
    Pillow does the colour maths in C (full-range BT.601, as used by the "sYCC"
    colour space of the still configuration), which is far faster than numpy
    on a Zero.
    """
    rows, s = yuv.shape
    if rows != h * 3 // 2 or s < w:
        raise RuntimeError(f"Unexpected YUV420 array shape {yuv.shape} for {w}x{h}")
    y = np.ascontiguousarray(yuv[:h, :w])
    u = np.ascontiguousarray(yuv[h:h + h // 4].reshape(h // 2, s // 2)[:, :w // 2])
    v = np.ascontiguousarray(yuv[h + h // 4:h + h // 2].reshape(h // 2, s // 2)[:, :w // 2])
    smooth = Image.Resampling.BILINEAR
    cb = Image.fromarray(u).resize((w, h), smooth)
    cr = Image.fromarray(v).resize((w, h), smooth)
    ycc = Image.merge("YCbCr", (Image.fromarray(y), cb, cr))
    return np.asarray(ycc.convert("RGB"))

class PiCamera:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.cam = Picamera2() 

        # Controls must live in the configurations: anything set with
        # set_controls() after start() is dropped when the mode is switched.
        ctrl = {}
        try:
            xoff, yoff, pw, ph = self.cam.camera_properties["PixelArrayReadableArea"]
            aspect = w / h
            cw, ch = int(ph * aspect), ph
            ctrl["ScalerCrop"] = ((pw - cw) // 2 + xoff, (ph - ch) // 2 + yoff, cw, ch)
            print(f"Aspect {aspect} gives {cw}x{ch}, Sensor {pw}x{ph}, crop {ctrl['ScalerCrop']}")
        except Exception as e:
            print(f"ScalerCrop not applied ({e!r}); image may look stretched")

        ctrl["AfMode"] = controls.AfModeEnum.Continuous
        ctrl["AfSpeed"] = controls.AfSpeedEnum.Fast
        ctrl["AfRange"] = controls.AfRangeEnum.Normal
        # self.preview = self.cam.create_video_configuration(
        #     main={"size": (320, 240), "format": "RGB888"},
        #     controls=dict(ctrl, FrameRate=TARGET_FPS),
        #     buffer_count=3,
        #     sensor={"output_size": (2304, 1296)},
        #     transform=Transform(vflip=True, hflip=True)
        # )

        self.still = self.cam.create_still_configuration(
            main={"size": (1728, 1296), "format": "RGB888"},
            lores={"size": (w, h), "format": "YUV420"},
            raw=None,
            sensor={"output_size": (2304, 1296)},
            controls=dict(ctrl, FrameRate=TARGET_FPS),
            buffer_count=4,
            transform=Transform(vflip=True, hflip=True)
        )
        self.cam.configure(self.still)
        self.cam.start()
        
    def read(self):
        yuv = self.cam.capture_array("lores")
        return yuv420_to_rgb(yuv, self.w, self.h)

    def pause(self):
        """Stop streaming (used while the gallery is open to save CPU and power)."""
        self.cam.stop()

    def resume(self):
        self.cam.start()

    def capture(self):
        """Return the current photo-sized frame as an RGB array.

        The camera never stops, so this is a copy out of the running stream.
        """
        try:
            if int(self.cam.capture_metadata().get("AfState")) != int(controls.AfStateEnum.Focused):
                self.cam.autofocus_cycle()  # blocks until the lens has settled
            frame = self.cam.capture_array("main")  # "RGB888" is B,G,R in memory
        finally:
            self.cam.set_controls({"AfMode": controls.AfModeEnum.Continuous})

        return frame[..., ::-1].copy()  # RGB, contiguous, independent of camera buffers

    def close(self):
        self.cam.stop()
        self.cam.close()


# ------------------------------------------------------------------- helpers
def draw_text(rgb, lines=[]):
    img = Image.fromarray(np.ascontiguousarray(rgb))
    d = ImageDraw.Draw(img)
    y = 2
    for line in lines:
        d.text((3, y + 1), line, fill=(0, 0, 0))
        d.text((2, y), line, fill=(255, 255, 0))
        y += 12
    return np.asarray(img)


def save_photo(frame):
    os.makedirs(PHOTO_DIR, exist_ok=True)
    name = datetime.now().strftime("IMG_%Y%m%d_%H%M%S.jpg")
    path = os.path.join(PHOTO_DIR, name)
    # Write under a temporary name and rename when complete, so the gallery
    # (which only lists *.jpg) never sees a half-written photo.
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        Image.fromarray(frame).save(f, "JPEG", quality=95)
        f.flush()
        os.fsync(f.fileno())  # flush just this file, not the whole system
    os.replace(tmp, path)
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and gid:  # give the files back to the user who ran sudo
        os.chown(PHOTO_DIR, int(uid), int(gid))
        os.chown(path, int(uid), int(gid))
    return path


# ------------------------------------------------------------------- gallery
def load_for_display(path, w, h):
    """Load a photo fitted into a w x h frame (letterboxed if the shape differs)."""
    img = Image.open(path)
    img.draft("RGB", (w, h))  # JPEG decoder shrinks while decoding: much faster
    img = ImageOps.contain(img.convert("RGB"), (w, h))
    canvas = Image.new("RGB", (w, h))
    canvas.paste(img, ((w - img.width) // 2, (h - img.height) // 2))
    return np.asarray(canvas)


def run_gallery(disp):
    """Show saved photos until the shutter button (or quit) ends gallery mode."""
    while not nav_events.empty():  # discard presses left over from earlier
        nav_events.get_nowait()

    files = sorted(glob.glob(os.path.join(PHOTO_DIR, "*.jpg")))  # oldest -> newest
    blank = np.zeros((disp.h, disp.w, 3), np.uint8)
    idx = len(files) - 1  # start on the newest photo
    shown = None

    while state.gallery and not stop_event.is_set():
        if files: 
            if idx != shown:
                name = os.path.basename(files[idx])
                try:
                    frame = load_for_display(files[idx], disp.w, disp.h)
                except Exception as e:
                    print(f"Could not open {name}: {e!r}")
                    frame = blank
                disp.show(draw_text(frame))
                shown = idx

            try:  # sleep until a button is pressed (or re-check the flags 10x a second)
                step = nav_events.get(timeout=0.1)
            except queue.Empty:
                continue
        if files:
            idx = (idx + step) % len(files)  # wraps around at either end


# ------------------------------------------------------------------- buttons
def setup_buttons():
    # Camera mode:  top = open gallery, middle = toggle video, shutter = photo
    # Gallery mode: top = next photo,   middle = previous,    shutter = back to camera
    # Bottom quits in either mode.
    def top_pressed():
        if state.gallery:
            nav_events.put(-1)
        else:
            state.capture = False  # drop a shot that was just requested
            state.gallery = True   # the main loop opens the gallery

    def middle_pressed():
        if state.gallery:
            nav_events.put(+1)
        else:
            state.video = not state.video

    def shutter_pressed():
        if state.gallery:
            state.gallery = False  # the gallery loop ends and the camera resumes
        else:
            state.capture = True

    def quit_app():
        stop_event.set()

    buttons = [
        (GPIO_TOP, top_pressed),
        (GPIO_MIDDLE, middle_pressed),
        (GPIO_BOTTOM, quit_app),
        (GPIO_SHUTTER, shutter_pressed),
    ]

    out = []
    for pin, handler in buttons:
        b = Button(pin, pull_up=False, bounce_time=0.05)
        b.when_pressed = handler  # runs in a gpiozero thread
        out.append(b)
    return out  # keep references so the buttons aren't garbage-collected

# ---------------------------------------------------------------------- main
def main():
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    disp = Display()
    try:
        cam = PiCamera(disp.w, disp.h)
    except Exception as e:
        print(f"No camera available ({e!r})")
        return

    buttons = setup_buttons()
    message, message_until = "", 0.0

    print(f"Running on {disp.w}x{disp.h} ({disp.bpp} bpp). Ctrl+C to quit.")
    with ConsoleGraphics():
        try:
            while not stop_event.is_set():
                if state.gallery:
                    cam.pause()
                    run_gallery(disp)
                    if not stop_event.is_set():
                        cam.resume()
                    continue

                view = cam.read()  # a fresh frame every pass

                if state.capture:
                    state.capture = False
                    try:
                        save_photo(cam.capture())
                        message = "Captured"
                    except Exception as e:
                        print(f"Capture failed: {e!r}")
                        message = "Capture failed"
                    message_until = time.time() + 1.5
                    continue  # the preview restarted, so grab a new frame

                lines = []
                if time.time() < message_until:
                    lines.append(message)
                disp.show(draw_text(view, lines) if lines else view)

        finally:
            cam.close()
            for b in buttons:
                b.close()

if __name__ == "__main__":
    main()
=======
from picamera2 import Picamera2, Preview
from libcamera import controls
import time
import datetime
import subprocess
import os
import RPi.GPIO as GPIO
from PIL import Image, ImageTk
import tkinter as tk
RIGHT_BUTTON_PIN = 26
LEFT_BUTTON_PIN = 13
GPIO.setmode(GPIO.BCM)
GPIO.setup(RIGHT_BUTTON_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
GPIO.setup(LEFT_BUTTON_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)

mode = "camera"
counter = 0
png_files = []
directory = "/home/Hats/Pictures/"
gallery_feh_process = None

DEBOUNCE_TIME = 0.3  # seconds
last_right_press = 0
last_left_press = 0

def createTitle():
    current_time = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    title = directory + current_time
    return title

def displayImage(title):
    process = subprocess.Popen([
        "feh",
        "--fullscreen",
        "--hide-pointer",
        title
    ])

    return process

# Set the DISPLAY environment variable
os.environ["DISPLAY"] = ":0"
# Now continue with the rest of your script
print("DISPLAY set to", os.environ["DISPLAY"])
picam2 = Picamera2()
picam2.options["quality"] = 95
picam2.options["compress_level"] = 0
still_config = picam2.create_still_configuration(
    main={"size": (1500, 1000)},    # Final capture in 8:5
    lores={"size": (480, 320)},     # Preview matching display's 3:2 ratio
    display="lores"
#    controls={"FrameRate": 30
#        "AwbMode": controls.AwbModeEnum.Auto,  # Auto white balance
#        "AeMode": controls.AeModeEnum.Normal,  # Auto exposure
#        "FrameDurationLimits": (33333, 100000),  # Frame rate limits
#        "ExposureValue": 0,  # EV compensation (0 is normal, negative for darker, positive for brighter)
#        "Sharpness": 1.0,    # Sharpness enhancement (0.0-1.0)
#        "Saturation": 1.1,   # Slightly increased saturation (1.0 is normal)
#        "Contrast": 1.0,     # Normal contrast (adjust as needed)
#        "NoiseReductionMode": controls.draft.NoiseReductionModeEnum.HighQuality,
#}
)

picam2.configure(still_config)
picam2.set_controls({"ScalerCrop": (0, 0, 1600, 1000)})
picam2.set_controls({"AfMode": controls.AfModeEnum.Continuous})
picam2.configure(still_config)
picam2.start_preview(Preview.QT, x=-3, y=-2, width=483, height=322)
picam2.start()

#root = tk.Tk()

while True:
    current_time = time.time()
    if GPIO.input(RIGHT_BUTTON_PIN) == GPIO.LOW and (current_time - last_left_press) > DEBOUNCE_TIME:
        print("right button")
        last_right_press = current_time

        
        if gallery_feh_process:
            try:
                print("Terminating previous gallery feh process...")
                gallery_feh_process.terminate()
                gallery_feh_process.wait() # Wait for it to actually close
                gallery_feh_process = None
            except Exception as e:
                print(f"Error terminating previous feh: {e}")
                gallery_feh_process = None # Ensure it's reset even if termination failed

        if(mode == "gallery"):
            while(GPIO.input(RIGHT_BUTTON_PIN) == GPIO.LOW):
                test = "test"
            if(png_files):
                counter = counter - 1
                if(counter < 0):
                    counter = len(png_files) - 1

                gallery_feh_process = displayImage(directory + png_files[counter])
                print("showing image " + directory + png_files[counter])
        if(mode == "camera"):
            title = createTitle() + ".png"
            try:
                picam2.capture_file(title)
                # Force sync to ensure it's written to disk
                os.sync()
            except Exception as e:
                print(f"Error capturing image: {e}")

            time.sleep(0.5)
            picam2.stop_preview()
            #Display the captured image using feh for 2 seconds
            try:
                #Launch feh to display the image
                feh_process = displayImage(title)
                #Wait for 2seconds
                time.sleep(2)
                #Kill the feh process after 2 seconds
                feh_process.terminate()
                feh_process.wait()
            except Exception as e:
                print(f"Error displaying image with feh: {e}")
            # Restart the camera preview
            picam2.start_preview(Preview.QT, x=-3, y=-2, width=483, height=322)
    if GPIO.input(LEFT_BUTTON_PIN) == GPIO.LOW:
        last_left_press = current_time
        while(GPIO.input(LEFT_BUTTON_PIN) == GPIO.LOW):
             test = "test"

        print("left button")

        if gallery_feh_process:
            try:
                print("Terminating previous gallery feh process...")
                gallery_feh_process.terminate()
                gallery_feh_process.wait() # Wait for it to actually close
                gallery_feh_process = None
            except Exception as e:
                print(f"Error terminating previous feh: {e}")
                gallery_feh_process = None # Ensure it's reset even if termination failed

        if(mode == "camera"):

            picam2.stop_preview()
            png_files = []
            mode = "gallery"
            counter = 0
            for filename in os.listdir(directory):
                if filename.lower().endswith('.png'):
                    png_files.append(filename)
            
            if(png_files):
                png_files.sort()
                counter = (len(png_files) - 1)
                print("showing image " + directory + png_files[counter])
                gallery_feh_process = displayImage(directory + png_files[counter])

        else:
            mode = "camera"
            picam2.start_preview(Preview.QT, x=0, y=0, width=480, height=320)
        print("switched to mode " + mode)

#try:
#            subprocess.run(["sudo", "/usr/bin/mv", title, f"/boot/{current_time}.jpg"])
#            print(f"Image successfully moved to /boot/ as {current_time}.jpg")
#        except subprocess.CalledProcessError as e:
#            print(f"Failed to move file: {e}")

>>>>>>> 75a327f30b15c30f1d4473a772fe23d5cc4a8737

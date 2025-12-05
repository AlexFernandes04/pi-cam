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


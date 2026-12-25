"""Pass a portable PPM buffer to the active Tk interpreter, including on Conda."""

import tkinter as tk
from PIL import Image


def photo_image(image, master, background="#121e30"):
    if image.mode == "RGBA":
        rgb = Image.new("RGB", image.size, background)
        rgb.paste(image, mask=image.getchannel("A"))
    elif image.mode == "RGB":
        rgb = image
    else:
        rgb = image.convert("RGB")
    header = f"P6\n{rgb.width} {rgb.height}\n255\n".encode("ascii")
    return tk.PhotoImage(master=master, format="PPM", data=header + rgb.tobytes())

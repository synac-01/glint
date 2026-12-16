"""Builds glint.ico (gold G on black, Glint's brand colours). Run once; the .ico is shipped."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
FONT = HERE.parent / "app" / "static" / "fonts" / "poppins-latin-600-normal.woff2"
big = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
d = ImageDraw.Draw(big)
d.rounded_rectangle((8, 8, 248, 248), radius=48, fill="#1B1B1B")
try:
    f = ImageFont.truetype(str(FONT), 176)
except OSError:
    f = ImageFont.truetype("DejaVuSans-Bold.ttf", 170)
d.text((128, 136), "G", font=f, fill="#BF932A", anchor="mm")
d.rectangle((70, 206, 186, 214), fill="#E7C06B")
big.save(HERE / "glint.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
big.save(HERE / "glint_icon_preview.png")

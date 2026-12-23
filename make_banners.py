"""ব্যানার ছবি তৈরির স্ক্রিপ্ট: python make_banners.py  (Pillow লাগবে)"""
import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1280, 640
OUT = Path(__file__).parent / "banners"
OUT.mkdir(exist_ok=True)

FONTS = [
    "/usr/share/fonts/truetype/google-fonts/Poppins-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

# নাম: (টাইটেল, সাবটাইটেল, অ্যাকসেন্ট রং)
SPECS = {
    "home":      ("RB TEAM HOST",  "UPLOAD  •  RUN  •  24/7",      (46, 134, 255)),
    "bots":      ("YOUR BOTS",     "MANAGE  &  DEPLOY",            (0, 188, 170)),
    "control":   ("BOT CONTROL",   "START  •  STOP  •  LOGS",      (255, 140, 60)),
    "upload":    ("UPLOAD BOT",    "SEND YOUR .ZIP FILE",          (80, 200, 120)),
    "admin":     ("ADMIN PANEL",   "OWNER CONTROL CENTER",         (235, 70, 90)),
    "stats":     ("STATISTICS",    "LIVE OVERVIEW",                (150, 110, 255)),
    "users":     ("USERS",         "MEMBERS  &  ACCESS",           (40, 190, 230)),
    "mode":      ("ACCESS MODE",   "PUBLIC  •  PRIVATE",           (255, 190, 50)),
    "broadcast": ("BROADCAST",     "MESSAGE ALL USERS",            (255, 100, 170)),
    "confirm":   ("CONFIRM",       "THIS CANNOT BE UNDONE",        (235, 70, 70)),
    "profile":   ("PROFILE",       "YOUR ACCOUNT",                 (90, 170, 255)),
    "help":      ("HELP",          "HOW IT WORKS",                 (120, 200, 90)),
    "files":     ("FILE LIST",     "ALL HOSTED FILES",             (0, 200, 220)),
    "pending":   ("PENDING",       "WAITING FOR APPROVAL",         (255, 160, 40)),
    "owner":     ("OWNER",         "RB OWNER RABBI",               (255, 200, 60)),
}


def font(size):
    for p in FONTS:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def spaced_width(draw, text, f, sp):
    return sum(draw.textlength(c, font=f) for c in text) + sp * (len(text) - 1)


def draw_spaced(draw, text, f, cx, y, fill, sp):
    x = cx - spaced_width(draw, text, f, sp) / 2
    for c in text:
        draw.text((x, y), c, font=f, fill=fill)
        x += draw.textlength(c, font=f) + sp


def mix(a, b, t):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


def layer():
    return Image.new("RGBA", (W, H), (0, 0, 0, 0))


def gradient(size, c1, c2):
    g = Image.new("RGB", (256, 1))
    g.putdata([mix(c1, c2, i / 255) for i in range(256)])
    return g.resize(size).convert("RGBA")


def icon(d, name, cx, cy, c):
    """ছবির বাম পাশের আইকন (শুধু সাধারণ আকৃতি দিয়ে আঁকা)।"""
    w = 14
    def line(*p):
        d.line([(cx + x, cy + y) for x, y in zip(p[::2], p[1::2])], fill=c, width=w, joint="curve")
    def ring(x, y, r):
        d.ellipse((cx + x - r, cy + y - r, cx + x + r, cy + y + r), outline=c, width=w)
    def box(x1, y1, x2, y2, r=14):
        d.rounded_rectangle((cx + x1, cy + y1, cx + x2, cy + y2), radius=r, outline=c, width=w)
    if name == "upload":
        line(0, 45, 0, -65); line(-45, -20, 0, -68, 45, -20); line(-70, 40, -70, 75, 70, 75, 70, 40)
    elif name in ("bots", "home", "control"):
        box(-70, -40, 70, 65, 26); line(0, -40, 0, -72); ring(0, -80, 8); ring(-30, 5, 10); ring(30, 5, 10); line(-25, 40, 25, 40)
    elif name in ("users", "profile", "owner"):
        ring(0, -35, 38); d.arc((cx - 72, cy + 18, cx + 72, cy + 150), 180, 360, fill=c, width=w)
    elif name in ("files",):
        line(-75, -50, -20, -50, 0, -28, 75, -28); box(-75, -50, 75, 62); line(-40, 5, 40, 5); line(-40, 32, 15, 32)
    elif name == "pending":
        ring(0, 0, 72); line(0, -42, 0, 0, 32, 22)
    elif name == "stats":
        for x, h in ((-50, 50), (0, 100), (50, 140)):
            box(x - 17, 70 - h, x + 17, 70, 6)
    elif name in ("admin", "mode"):
        line(0, -78, 65, -50, 55, 30, 0, 78, -55, 30, -65, -50, 0, -78); line(-28, 0, -6, 22, 30, -20)
    elif name == "broadcast":
        line(-60, -15, 40, -60, 40, 60, -60, 15, -60, -15); line(-35, 25, -20, 72); line(65, -25, 75, 0, 65, 25)
    elif name == "confirm":
        line(0, -72, 80, 65, -80, 65, 0, -72); line(0, -20, 0, 18); ring(0, 42, 5)
    else:
        ring(0, 0, 74); d.text((cx, cy), "?", font=font(90), fill=c, anchor="mm")


def make(name, title, sub, acc):
    light = mix(acc, (255, 255, 255), 0.55)
    bg = gradient((H, W), (7, 9, 22), mix((7, 9, 22), acc, 0.30)).rotate(90, expand=True)

    glow = layer()
    g = ImageDraw.Draw(glow)
    g.ellipse((W - 520, -340, W + 220, 300), fill=acc + (130,))
    g.ellipse((-200, H - 260, 460, H + 260), fill=acc + (110,))
    bg = Image.alpha_composite(bg, glow.filter(ImageFilter.GaussianBlur(120)))

    deco = layer()
    o = ImageDraw.Draw(deco)
    horizon = H - 170
    for i in range(-20, 21):                       # পার্সপেক্টিভ গ্রিড
        o.line((W / 2 + i * 34, horizon, W / 2 + i * 150, H), fill=acc + (45,), width=2)
    y, step = horizon, 9
    while y < H:
        o.line((0, y, W, y), fill=acc + (45,), width=2)
        y += step
        step *= 1.35
    for i in range(70):                            # তারা
        x, yy, r = (i * 373) % W, (i * 211) % (horizon - 20), 1 + i % 3
        o.ellipse((x, yy, x + r, yy + r), fill=(255, 255, 255, 40 + i % 5 * 22))
    o.rounded_rectangle((44, 96, W - 44, H - 96), radius=44, fill=(255, 255, 255, 16), outline=acc + (150,), width=2)
    bg = Image.alpha_composite(bg, deco)

    cx, cy = 230, H // 2
    halo = layer()
    ImageDraw.Draw(halo).ellipse((cx - 140, cy - 140, cx + 140, cy + 140), outline=acc + (255,), width=18)
    bg = Image.alpha_composite(bg, halo.filter(ImageFilter.GaussianBlur(20)))
    front = layer()
    f = ImageDraw.Draw(front)
    f.ellipse((cx - 135, cy - 135, cx + 135, cy + 135), fill=(10, 14, 30, 235), outline=acc + (255,), width=5)
    for start in (20, 140, 260):
        f.arc((cx - 160, cy - 160, cx + 160, cy + 160), start, start + 70, fill=light + (200,), width=5)
    icon(f, name, cx, cy, light + (255,))

    tx, room = 430, W - 430 - 80
    size = 100
    while f.textlength(title, font=font(size)) > room and size > 40:
        size -= 2
    tf = font(size)
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).text((tx, cy - 20), title, font=tf, fill=255, anchor="lm")
    shadow = layer()
    shadow.paste(acc + (210,), (0, 0), mask)
    front = Image.alpha_composite(front, shadow.filter(ImageFilter.GaussianBlur(14)))
    front.paste(gradient((room, H), (255, 255, 255), light), (tx, 0), mask.crop((tx, 0, tx + room, H)))
    f = ImageDraw.Draw(front)
    f.rounded_rectangle((tx, cy + 45, tx + 150, cy + 53), radius=4, fill=acc + (255,))
    f.rounded_rectangle((tx + 164, cy + 45, tx + 184, cy + 53), radius=4, fill=light + (255,))
    ss = 34
    while f.textlength(sub, font=font(ss)) > room and ss > 20:
        ss -= 2
    f.text((tx, cy + 95), sub, font=font(ss), fill=(214, 222, 240, 255), anchor="lm")
    f.polygon([(56, 48), (68, 36), (80, 48), (68, 60)], fill=acc + (255,))
    f.text((94, 48), "RB TEAM HOST", font=font(28), fill=light + (255,), anchor="lm")
    f.text((W - 56, 48), "v2.0  •  24/7 ONLINE", font=font(24), fill=(170, 182, 210, 255), anchor="rm")
    f.text((W - 56, H - 48), "@RB_LEADER_RABBI", font=font(24), fill=(170, 182, 210, 255), anchor="rm")

    Image.alpha_composite(bg, front).convert("RGB").save(OUT / f"{name}.jpg", quality=92, optimize=True)


if __name__ == "__main__":
    for n, (t, s, a) in SPECS.items():
        make(n, t, s, a)
    print("done:", len(SPECS))

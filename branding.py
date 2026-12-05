"""Cores e ícone do Replicant (tema inspirado na interface YoRHa). O ícone é desenhado por código: não há imagens no repositório."""
from PIL import Image, ImageDraw

TAN = "#cdc8b0"        # fundo
TAN_LIGHT = "#dcd8c3"  # campos de texto
TAN_DEEP = "#b7b29a"   # linhas suaves / desativado
DARK = "#454138"       # texto, painéis e botões principais
DARK_SOFT = "#6b6757"  # texto secundário
ALERT = "#9a3f2b"      # erros


def draw_icon(size=256):
    s = 4                                   # desenha 4x maior e reduz (bordas suaves)
    n = size * s
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    dark, tan = (69, 65, 56, 255), (205, 200, 176, 255)
    d.rectangle([0, 0, n - 1, n - 1], fill=dark)
    m = n * 0.08
    d.rectangle([m, m, n - 1 - m, n - 1 - m], outline=tan, width=max(2, n // 40))
    c, r = n / 2, n * 0.27                  # losango vazado com um quadrado no centro
    d.polygon([(c, c - r), (c + r, c), (c, c + r), (c - r, c)], outline=tan, width=max(2, n // 32))
    q = n * 0.06
    d.rectangle([c - q, c - q, c + q, c + q], fill=tan)
    return im.resize((size, size), Image.LANCZOS)


def save_ico(path="replicant.ico"):
    draw_icon(256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

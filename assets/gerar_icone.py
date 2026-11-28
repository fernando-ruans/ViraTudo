"""Gera o ícone do ViraTudo (assets/icon.png e icon.ico).

Usa a logo oficial (ViraTudo.png na raiz) quando disponível; senão,
desenha o ícone padrão (retângulo gradiente + seta). Roda manualmente:

    python -m assets.gerar_icone

O logo original tem fundo branco e muita margem — em 16/32 px isso vira um
quadrado branco (atalho "em branco" no Windows). Aqui o fundo é recortado,
o desenho é ajustado ao quadrado e os tamanhos pequenos usam só o símbolo
(sem a palavra ViraTudo), que continua legível na barra de tarefas.
"""

from __future__ import annotations

import io
import struct
import sys
from collections import deque
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).parent
RAIZ = ASSETS.parent
LOGO = RAIZ / "ViraTudo.png"

TAMANHOS_ICO = [16, 24, 32, 40, 48, 64, 128, 256]
# Até este tamanho o ícone usa só o símbolo (a palavra fica ilegível).
TAMANHO_MAX_SIMBOLO = 48


def desenhar_icone(tamanho: int = 256) -> QPixmap:
    """Desenha o ícone: retângulo arredondado gradiente + seta de conversão."""
    pix = QPixmap(tamanho, tamanho)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Fundo: gradiente roxo -> azul
    fundo = QRectF(tamanho * 0.04, tamanho * 0.04,
                   tamanho * 0.92, tamanho * 0.92)
    from PySide6.QtGui import QLinearGradient
    g = QLinearGradient(fundo.topLeft(), fundo.bottomRight())
    g.setColorAt(0.0, QColor(88, 86, 214))    # roxo
    g.setColorAt(1.0, QColor(0, 110, 200))    # azul
    p.setBrush(g)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(fundo, tamanho * 0.22, tamanho * 0.22)

    # Seta de conversão (⟳) branca
    p.setPen(QColor(255, 255, 255))
    fonte = QFont("Segoe UI Symbol", int(tamanho * 0.42))
    p.setFont(fonte)
    p.drawText(fundo, Qt.AlignmentFlag.AlignCenter, "⇄")
    p.end()
    return pix


def _carregar_logo() -> QPixmap | None:
    """Carrega a logo oficial (ViraTudo.png) se existir; None caso contrário."""
    if not LOGO.exists():
        return None
    pix = QPixmap(str(LOGO))
    if pix.isNull():
        return None
    # Garante quadrado para o ICO (fundo transparente ao redor)
    lado = max(pix.width(), pix.height())
    if (pix.width(), pix.height()) != (lado, lado):
        canvas = QPixmap(lado, lado)
        canvas.fill(Qt.GlobalColor.transparent)
        p = QPainter(canvas)
        p.drawPixmap((lado - pix.width()) // 2, (lado - pix.height()) // 2,
                     pix)
        p.end()
        pix = canvas
    return pix


def _fundo_transparente(img):
    """Remove o fundo branco conectado às bordas (mantém brancos internos)."""
    from PIL import Image

    img = img.convert("RGBA")
    w, h = img.size
    px = img.load()
    visitado = bytearray(w * h)
    fila: deque[tuple[int, int]] = deque()

    def claro(x: int, y: int) -> bool:
        r, g, b, a = px[x, y]
        return a > 0 and r >= 244 and g >= 244 and b >= 244

    for x in range(w):
        for y in (0, h - 1):
            if not visitado[y * w + x] and claro(x, y):
                visitado[y * w + x] = 1
                fila.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            if not visitado[y * w + x] and claro(x, y):
                visitado[y * w + x] = 1
                fila.append((x, y))

    while fila:
        x, y = fila.popleft()
        px[x, y] = (255, 255, 255, 0)
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < w and 0 <= ny < h and not visitado[ny * w + nx] \
                    and claro(nx, ny):
                visitado[ny * w + nx] = 1
                fila.append((nx, ny))

    return img


def _recortar(img):
    """Recorta a margem vazia em volta do desenho."""
    caixa = img.getbbox()
    if caixa:
        img = img.crop(caixa)
    return img


def _dividir_simbolo(img):
    """Separa o símbolo da palavra quando há uma faixa vazia entre os dois."""
    w, h = img.size
    alfa = img.getchannel("A")
    linhas = [alfa.crop((0, y, w, y + 1)).getbbox() for y in range(h)]
    vazias = [i for i, b in enumerate(linhas) if not b]
    cortes: list[tuple[int, int]] = []
    inicio = None
    for i in range(h):
        if i in vazias and inicio is None:
            inicio = i
        elif i not in vazias and inicio is not None:
            cortes.append((inicio, i - 1))
            inicio = None
    # A maior faixa vazia entre 30% e 90% da altura marca a separação
    candidatas = [
        c for c in cortes
        if h * 0.30 <= c[0] and c[1] <= h * 0.90 and (c[1] - c[0]) >= 4
    ]
    if not candidatas:
        return img, img
    corte = max(candidatas, key=lambda c: c[1] - c[0])
    simbolo = img.crop((0, 0, w, corte[0]))
    completo = img
    caixa = simbolo.getbbox()
    if caixa:
        simbolo = simbolo.crop(caixa)
    return simbolo, completo


def _quadrado(img, lado: int):
    """Redimensiona mantendo proporção e centraliza com margem de 6%."""
    from PIL import Image

    margem = max(1, int(lado * 0.06))
    util = lado - margem * 2
    w, h = img.size
    escala = util / max(w, h)
    nova = (max(1, round(w * escala)), max(1, round(h * escala)))
    red = img.resize(nova, Image.LANCZOS)
    canvas = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    canvas.paste(red, ((lado - nova[0]) // 2, (lado - nova[1]) // 2), red)
    return canvas


def _salvar_ico(caminho, imagens: dict[int, object]) -> None:
    """Grava ICO multi-resolução com PNG por tamanho (conteúdo próprio)."""
    blobs = []
    for lado in sorted(imagens):
        buf = io.BytesIO()
        imagens[lado].save(buf, "PNG")
        blobs.append((lado, buf.getvalue()))

    header = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    diretorio = b""
    dados = b""
    for lado, blob in blobs:
        b = 0 if lado >= 256 else lado
        diretorio += struct.pack("<BBBBHHII", b, b, 0, 0, 1, 32,
                                 len(blob), offset)
        offset += len(blob)
        dados += blob
    with open(caminho, "wb") as fh:
        fh.write(header + diretorio + dados)


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    ASSETS.mkdir(exist_ok=True)

    logo = _carregar_logo()

    png_path = ASSETS / "icon.png"
    ico_path = ASSETS / "icon.ico"
    try:
        from PIL import Image

        tmp = ASSETS / "_tmp_logo.png"
        if logo is not None:
            logo.save(str(tmp), "PNG")
        else:
            desenhar_icone(256).save(str(tmp), "PNG")
        base = Image.open(tmp).convert("RGBA")
        tmp.unlink(missing_ok=True)

        base = _fundo_transparente(base)
        base = _recortar(base)
        simbolo, completo = _dividir_simbolo(base)

        _quadrado(completo, 256).save(png_path, "PNG")
        imagens = {
            lado: _quadrado(
                simbolo if lado <= TAMANHO_MAX_SIMBOLO else completo, lado)
            for lado in TAMANHOS_ICO
        }
        _salvar_ico(ico_path, imagens)
        print(f"PNG: {png_path}")
        print(f"ICO: {ico_path} (tamanhos {TAMANHOS_ICO}; "
              f"símbolo até {TAMANHO_MAX_SIMBOLO}px)")
    except Exception as e:  # noqa: BLE001 — fallback não deve quebrar o build
        print(f"ICO falhou (Pillow indisponível?): {e}")
        desenhar_icone(256).save(str(png_path), "PNG")
        icon = QIcon(desenhar_icone(256))
        if not icon.pixmap(256, 256).isNull():
            if not desenhar_icone(256).save(str(ico_path), "ICO"):
                print(f"ICO falhou, salvando PNG em {ico_path}.png")


if __name__ == "__main__":
    main()

import re
from pathlib import Path
import cv2
import numpy as np
from PIL import Image
import pytesseract

_PARA_LETRA = {"0": "O", "1": "I", "2": "Z", "4": "A", "5": "S", "6": "G", "7": "T", "8": "B"}
_PARA_NUMERO = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2", "A": "4", "S": "5", "G": "6", "T": "7", "B": "8"}


def preparar_variantes_ocr(img_pil: Image.Image, escala: float = 4.0) -> tuple[Image.Image, Image.Image]:
    rgb = np.array(img_pil.convert("RGB"))
    cinza = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    ampliada = cv2.resize(cinza, None, fx=escala, fy=escala, interpolation=cv2.INTER_LANCZOS4)
    suave = cv2.GaussianBlur(ampliada, (0, 0), 1.3)
    nitida = cv2.addWeighted(ampliada, 1.55, suave, -0.55, 0)

    cinza_borda = cv2.copyMakeBorder(nitida, 28, 28, 28, 28, cv2.BORDER_CONSTANT, value=255)

    inv = cv2.bitwise_not(nitida) if np.mean(nitida) < 127 else nitida
    _, binaria = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bin_borda = cv2.copyMakeBorder(binaria, 28, 28, 28, 28, cv2.BORDER_CONSTANT, value=255)

    return Image.fromarray(cinza_borda).convert("RGB"), Image.fromarray(bin_borda).convert("RGB")


def corrigir_placa_br(token: str) -> str:
    limpo = re.sub(r"[^A-Z0-9]", "", token.upper())
    if len(limpo) != 7:
        return token

    chars = list(limpo)
    for i in (0, 1, 2):
        chars[i] = _PARA_LETRA.get(chars[i], chars[i])
    chars[3] = _PARA_NUMERO.get(chars[3], chars[3])
    for i in (5, 6):
        chars[i] = _PARA_NUMERO.get(chars[i], chars[i])

    resultado = "".join(chars)
    if re.match(r"^[A-Z]{3}[0-9][A-Z0-9][0-9]{2}$", resultado):
        return resultado
    return token


def corrigir_placas_na_linha(linha: str) -> str:
    def _sub_placa(match: re.Match) -> str:
        bruto = match.group(0)
        corrigido = corrigir_placa_br(bruto)
        if corrigido != re.sub(r"[^A-Z0-9]", "", bruto.upper()):
            return f"{corrigido[:3]} {corrigido[3:]}" if " " in bruto else corrigido
        return bruto

    return re.sub(r"\b[A-Z0-9]{3}[\s\-]?[A-Z0-9]{4}\b", _sub_placa, linha.upper())


def extrair_linhas_ocr(
    img_pil: Image.Image,
    tipo_leitura: str = "padrao",
    pasta_base: str | Path = ".",
) -> list[str]:
    img_cinza, img_bin = preparar_variantes_ocr(img_pil, escala=4.0)

    whitelist = ""
    if tipo_leitura == "numero":
        whitelist = " -c tessedit_char_whitelist=0123456789.,-"
    elif tipo_leitura == "placa":
        whitelist = " -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"

    texto = ""
    for img_var in (img_cinza, img_bin):
        for psm in ("4", "6", "11"):
            try:
                cfg = f"--oem 3 --psm {psm}{whitelist}"
                texto = pytesseract.image_to_string(img_var, lang="por+eng", config=cfg)
                if texto and texto.strip():
                    break
            except Exception:
                continue
        if texto and texto.strip():
            break

    linhas_limpas: list[str] = []
    for raw in (texto or "").splitlines():
        item = raw.strip()
        if not item:
            continue
        if tipo_leitura == "numero":
            nums = re.findall(r"\d+(?:[.,]\d+)?", item)
            if nums:
                linhas_limpas.append(" ".join(nums))
        else:
            linhas_limpas.append(corrigir_placas_na_linha(item))

    return linhas_limpas
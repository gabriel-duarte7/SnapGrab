import base64
import csv
import ctypes
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pytesseract
import webview
from PIL import Image, ImageFilter, ImageGrab, ImageOps

try:
    import mss  # type: ignore
except Exception:
    mss = None  # type: ignore

try:
    import keyboard  # type: ignore
except Exception:
    keyboard = None  # type: ignore

try:
    import win32con  # type: ignore
    import win32gui  # type: ignore
    import win32process  # type: ignore
    import win32ui  # type: ignore
except Exception:
    win32con = None  # type: ignore
    win32gui = None  # type: ignore
    win32process = None  # type: ignore
    win32ui = None  # type: ignore

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "exttab_data"
PROJETOS_DIR = DATA_DIR / "projetos"
EXPORTS_DIR = DATA_DIR / "exports"
TOOLS_DIR = DATA_DIR / "tools"
TESS_LOCAL_DIR = TOOLS_DIR / "tesseract"
TESSDATA_LOCAL_DIR = TESS_LOCAL_DIR / "tessdata"
CONFIG_FILE = DATA_DIR / "config.json"

for _p in (DATA_DIR, PROJETOS_DIR, EXPORTS_DIR, TOOLS_DIR, TESSDATA_LOCAL_DIR):
    _p.mkdir(parents=True, exist_ok=True)


DEFAULT_CONFIG: Dict[str, Any] = {
    "ultimo_projeto": "Leitura 1",
    "export_csv_path": str(EXPORTS_DIR / "saida_exttab.csv"),
    "auto_export_csv": True,
    "csv_separador": ";",
    "incluir_cabecalho_csv": True,
    "intervalo_loop_ms": 1500,
    "tesseract_cmd": "",
    "ahk_exe": "",
}


def carregar_config() -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def salvar_config(cfg: Dict[str, Any]) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


CONFIG = carregar_config()


# ==============================================================================
# AUTO-DETECÇÃO E AUTO-INSTALAÇÃO PORTÁTIL DO TESSERACT OCR
# ==============================================================================
def encontrar_tesseract() -> Optional[str]:
    candidatos: List[Path] = []
    cfg_cmd = str(CONFIG.get("tesseract_cmd") or "").strip()
    if cfg_cmd:
        candidatos.append(Path(cfg_cmd))

    candidatos.extend(
        [
            TESS_LOCAL_DIR / "tesseract.exe",
            Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
            Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
            Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe")),
            Path(os.path.expandvars(r"%LOCALAPPDATA%\Tesseract-OCR\tesseract.exe")),
        ]
    )

    which_tess = shutil.which("tesseract")
    if which_tess:
        candidatos.append(Path(which_tess))

    for cand in candidatos:
        try:
            if cand and cand.is_file():
                pytesseract.pytesseract.tesseract_cmd = str(cand)
                return str(cand)
        except Exception:
            continue
    return None


def garantir_tessdata_portatil(tess_exe: str) -> None:
    exe_path = Path(tess_exe)
    tessdata_dir = exe_path.parent / "tessdata"
    if not tessdata_dir.exists():
        tessdata_dir = TESSDATA_LOCAL_DIR
        tessdata_dir.mkdir(parents=True, exist_ok=True)

    eng_file = tessdata_dir / "eng.traineddata"
    por_file = tessdata_dir / "por.traineddata"

    urls = {
        eng_file: "https://github.com/tesseract-ocr/tessdata_fast/raw/main/eng.traineddata",
        por_file: "https://github.com/tesseract-ocr/tessdata_fast/raw/main/por.traineddata",
    }
    for destino, url in urls.items():
        if not destino.exists() or destino.stat().st_size < 100_000:
            try:
                urllib.request.urlretrieve(url, str(destino))
            except Exception:
                pass


def instalar_tesseract_portatil_background(status_cb=None) -> Optional[str]:
    ja_existe = encontrar_tesseract()
    if ja_existe:
        garantir_tessdata_portatil(ja_existe)
        return ja_existe

    if status_cb:
        status_cb("Baixando motor OCR (Tesseract portátil) pela primeira vez...")

    try:
        api_url = "https://api.github.com/repos/UB-Mannheim/tesseract/releases/latest"
        req = urllib.request.Request(api_url, headers={"User-Agent": "ExtTab-OCR/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            release = json.loads(resp.read().decode("utf-8"))

        installer_url = ""
        for asset in release.get("assets", []):
            name = str(asset.get("name", "")).lower()
            if "w64-setup" in name and name.endswith(".exe"):
                installer_url = asset.get("browser_download_url", "")
                break

        if not installer_url:
            return None

        tmp_exe = TOOLS_DIR / "tesseract_setup.exe"
        urllib.request.urlretrieve(installer_url, str(tmp_exe))

        seven_zip_candidates = [
            Path(r"C:\Program Files\7-Zip\7z.exe"),
            Path(r"C:\Program Files (x86)\7-Zip\7z.exe"),
        ]
        seven_zip = next((p for p in seven_zip_candidates if p.is_file()), None)

        if seven_zip:
            subprocess.run(
                [str(seven_zip), "x", str(tmp_exe), f"-o{TESS_LOCAL_DIR}", "-y"],
                capture_output=True,
                timeout=60,
            )
        else:
            subprocess.run(
                [str(tmp_exe), "/S", f"/D={TESS_LOCAL_DIR}"],
                capture_output=True,
                timeout=90,
            )

        try:
            tmp_exe.unlink(missing_ok=True)
        except Exception:
            pass

        found = encontrar_tesseract()
        if found:
            CONFIG["tesseract_cmd"] = found
            salvar_config(CONFIG)
            garantir_tessdata_portatil(found)
            return found
    except Exception:
        pass
    return None


def _ocr_windows_nativo(pil_img: Image.Image) -> str:
    """Fallback nativo do Windows 10/11 (Windows.Media.Ocr) caso o Tesseract não esteja presente."""
    tmp_png = Path(tempfile.gettempdir()) / f"exttab_winocr_{os.getpid()}_{threading.get_ident()}.png"
    try:
        pil_img.save(str(tmp_png), format="PNG")
        ps_script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]

function Await($WinRtTask, $ResultType) {{
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    }})[0]
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}}

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{str(tmp_png)}')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ([Windows.Graphics.Imaging.SoftwareBitmapAsync]) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {{
    $lang = New-Object Windows.Globalization.Language('pt-BR')
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
}}
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $result.Lines) {{
    Write-Output $line.Text
}}
$stream.Dispose()
"""
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=15,
        )
        return (proc.stdout or "").strip()
    except Exception:
        return ""
    finally:
        try:
            tmp_png.unlink(missing_ok=True)
        except Exception:
            pass


# ==============================================================================
# UTILITÁRIOS DE JANELAS E CAPTURA DE TELA (INCLUINDO JANELAS EM SEGUNDO PLANO)
# ==============================================================================
def listar_janelas_abertas() -> List[Dict[str, Any]]:
    janelas: List[Dict[str, Any]] = []
    if not win32gui:
        return janelas

    meu_pid = os.getpid()

    def enum_cb(hwnd: int, _extra: Any) -> None:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            titulo = (win32gui.GetWindowText(hwnd) or "").strip()
            if not titulo or len(titulo) < 2:
                return
            if titulo.startswith("ExtTab"):
                return
            if win32process:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid == meu_pid:
                    return
            rect = win32gui.GetWindowRect(hwnd)
            w = rect[2] - rect[0]
            h = rect[3] - rect[1]
            if w < 80 or h < 60:
                return
            janelas.append(
                {
                    "hwnd": int(hwnd),
                    "titulo": titulo,
                    "rect": [int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])],
                }
            )
        except Exception:
            pass

    try:
        win32gui.EnumWindows(enum_cb, None)
    except Exception:
        pass

    janelas.sort(key=lambda j: j["titulo"].lower())
    return janelas


def encontrar_janela_por_titulo_ou_hwnd(hwnd: int = 0, titulo_parcial: str = "") -> int:
    if not win32gui:
        return 0
    if hwnd and win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd):
        return int(hwnd)
    alvo = (titulo_parcial or "").strip().lower()
    if not alvo:
        return 0

    encontrado = 0

    def enum_cb(h: int, _extra: Any) -> None:
        nonlocal encontrado
        if encontrado:
            return
        try:
            if not win32gui.IsWindowVisible(h):
                return
            t = (win32gui.GetWindowText(h) or "").strip().lower()
            if t and (alvo == t or alvo in t):
                encontrado = int(h)
        except Exception:
            pass

    try:
        win32gui.EnumWindows(enum_cb, None)
    except Exception:
        pass
    return encontrado


def focar_janela(hwnd: int = 0, titulo_parcial: str = "") -> bool:
    if not win32gui or not win32con:
        return False
    h = encontrar_janela_por_titulo_ou_hwnd(hwnd, titulo_parcial)
    if not h:
        return False
    try:
        if win32gui.IsIconic(h):
            win32gui.ShowWindow(h, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(h)
        return True
    except Exception:
        return False


def capturar_janela_printwindow(hwnd: int) -> Optional[Tuple[Image.Image, Tuple[int, int]]]:
    """Captura o conteúdo da janela mesmo parcialmente encoberta via PrintWindow."""
    if not (win32gui and win32ui and win32con and hwnd and win32gui.IsWindow(hwnd)):
        return None
    try:
        if win32gui.IsIconic(hwnd):
            return None
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = right - left
        height = bottom - top
        if width <= 10 or height <= 10:
            return None

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        save_bitmap = win32ui.CreateBitmap()
        save_bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(save_bitmap)

        res = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
        if res != 1:
            res = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)

        bmpinfo = save_bitmap.GetInfo()
        bmpstr = save_bitmap.GetBitmapBits(True)
        img = Image.frombuffer(
            "RGB",
            (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
            bmpstr,
            "raw",
            "BGRX",
            0,
            1,
        )

        win32gui.DeleteObject(save_bitmap.GetHandle())
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(hwnd, hwnd_dc)

        if res != 1:
            return None

        arr = np.asarray(img)
        if arr.size == 0 or np.mean(arr) < 1.5:
            return None

        return img, (left, top)
    except Exception:
        return None


def capturar_regiao_tela(
    x: int,
    y: int,
    w: int,
    h: int,
    hwnd: int = 0,
    janela_titulo: str = "",
    rel_x: Optional[int] = None,
    rel_y: Optional[int] = None,
) -> Optional[Image.Image]:
    w = max(4, int(w))
    h = max(4, int(h))

    alvo_hwnd = encontrar_janela_por_titulo_ou_hwnd(hwnd, janela_titulo)
    if alvo_hwnd:
        pw = capturar_janela_printwindow(alvo_hwnd)
        if pw is not None:
            win_img, (win_left, win_top) = pw
            if rel_x is not None and rel_y is not None:
                cx = int(rel_x)
                cy = int(rel_y)
            else:
                cx = int(x) - win_left
                cy = int(y) - win_top

            if 0 <= cx < win_img.width and 0 <= cy < win_img.height:
                cx2 = min(win_img.width, cx + w)
                cy2 = min(win_img.height, cy + h)
                if cx2 - cx >= 4 and cy2 - cy >= 4:
                    return win_img.crop((cx, cy, cx2, cy2))

    if mss is not None:
        try:
            with mss.mss() as sct:
                mon = {"left": int(x), "top": int(y), "width": w, "height": h}
                shot = sct.grab(mon)
                return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except Exception:
            pass

    try:
        return ImageGrab.grab(bbox=(int(x), int(y), int(x) + w, int(y) + h), all_screens=True).convert("RGB")
    except Exception:
        return None


def imagem_para_data_url(img: Image.Image, max_w: int = 460) -> str:
    copia = img.copy()
    if copia.width > max_w:
        ratio = max_w / float(copia.width)
        copia = copia.resize((max_w, max(1, int(copia.height * ratio))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    copia.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


# ==============================================================================
# MOTOR DE OCR LIMPO (SEM REMOÇÃO DE LINHAS OU DESTRUIÇÃO DE PIXELS)
# ==============================================================================
def preparar_imagem_ocr_limpa(pil_img: Image.Image) -> Image.Image:
    """
    Recebe o recorte original da tabela sem apagar linhas nem binarizar de forma destrutiva.
    Apenas converte para cinza, amplia em alta qualidade (LANCZOS), aplica nitidez leve
    e adiciona borda branca para o Tesseract reconhecer números isolados (1, 4, 21) e textos.
    """
    gray = ImageOps.grayscale(pil_img)

    w, h = gray.size
    fator = 4 if w < 90 else 3
    ampliada = gray.resize((max(1, w * fator), max(1, h * fator)), Image.Resampling.LANCZOS)
    nitida = ampliada.filter(ImageFilter.UnsharpMask(radius=1.2, percent=135, threshold=3))
    com_borda = ImageOps.expand(nitida, border=36, fill=255)
    return com_borda


def _config_tesseract_por_tipo(tipo_dado: str) -> Tuple[str, str]:
    tipo = (tipo_dado or "padrao").strip().lower()
    if tipo == "numerico":
        return (
            "eng",
            "--oem 3 --psm 6 -c preserve_interword_spaces=1 -c tessedit_char_whitelist=0123456789.,-",
        )
    if tipo == "data":
        return (
            "eng",
            "--oem 3 --psm 6 -c preserve_interword_spaces=1 -c tessedit_char_whitelist=0123456789/.-:",
        )
    return (
        "por+eng",
        "--oem 3 --psm 6 -c preserve_interword_spaces=1",
    )


def _limpar_linha_bruta(texto: str, tipo_dado: str) -> str:
    txt = re.sub(r"\s+", " ", (texto or "").strip())
    txt = txt.strip("|[]I¦ ")
    tipo = (tipo_dado or "padrao").strip().lower()

    if tipo == "numerico":
        txt = re.sub(r"[^0-9.,\-]", "", txt)
        if not re.search(r"\d", txt):
            return ""
        return txt

    if tipo == "data":
        txt = re.sub(r"[^0-9/.\-:]", "", txt)
        if not re.search(r"\d", txt):
            return ""
        return txt

    if tipo == "texto":
        txt = re.sub(r"^[^A-Za-zÀ-ÿ]+|[^A-Za-zÀ-ÿ0-9.\- ]+$", "", txt).strip()
        if not re.search(r"[A-Za-zÀ-ÿ]", txt):
            return ""
        return txt

    return txt


def _extrair_linhas_com_posicoes_tesseract(
    proc_img: Image.Image, lang: str, config: str, tipo_dado: str
) -> List[Tuple[float, str]]:
    dados = pytesseract.image_to_data(
        proc_img,
        lang=lang,
        config=config,
        output_type=pytesseract.Output.DICT,
    )
    n = len(dados.get("text", []))
    grupos: Dict[Tuple[int, int, int], List[Tuple[int, float, float, str]]] = {}

    for i in range(n):
        palavra = (dados["text"][i] or "").strip()
        if not palavra:
            continue
        conf_raw = str(dados["conf"][i])
        try:
            conf = float(conf_raw)
        except Exception:
            conf = -1.0
        if conf >= 0 and conf < 20:
            continue

        chave = (
            int(dados["block_num"][i]),
            int(dados["par_num"][i]),
            int(dados["line_num"][i]),
        )
        left = int(dados["left"][i])
        top = float(dados["top"][i])
        height = float(dados["height"][i])
        grupos.setdefault(chave, []).append((left, top, height, palavra))

    linhas_brutas: List[Tuple[float, float, str]] = []
    for _chave, itens in grupos.items():
        itens.sort(key=lambda t: t[0])
        y_centro = sum(t[1] + t[2] * 0.5 for t in itens) / len(itens)
        alt_media = sum(t[2] for t in itens) / len(itens)
        texto_unido = " ".join(t[3] for t in itens)
        limpo = _limpar_linha_bruta(texto_unido, tipo_dado)
        if limpo:
            linhas_brutas.append((y_centro, alt_media, limpo))

    linhas_brutas.sort(key=lambda r: r[0])

    mescladas: List[Tuple[float, float, str]] = []
    for y_c, h_m, txt in linhas_brutas:
        if mescladas and abs(y_c - mescladas[-1][0]) < max(10.0, min(h_m, mescladas[-1][1]) * 0.55):
            prev_y, prev_h, prev_txt = mescladas[-1]
            mescladas[-1] = ((prev_y + y_c) * 0.5, max(prev_h, h_m), f"{prev_txt} {txt}".strip())
        else:
            mescladas.append((y_c, h_m, txt))

    if len(mescladas) <= 1:
        return [(r[0], r[2]) for r in mescladas]

    diffs = [
        mescladas[i + 1][0] - mescladas[i][0]
        for i in range(len(mescladas) - 1)
        if (mescladas[i + 1][0] - mescladas[i][0]) > 8
    ]
    if not diffs:
        return [(r[0], r[2]) for r in mescladas]

    diffs_ord = sorted(diffs)
    passo_base = diffs_ord[0]
    if len(diffs_ord) >= 3:
        menores = [d for d in diffs_ord if d <= diffs_ord[0] * 1.45]
        if menores:
            passo_base = menores[len(menores) // 2]

    resultado: List[Tuple[float, str]] = [(mescladas[0][0], mescladas[0][2])]
    for i in range(len(mescladas) - 1):
        y_atual = mescladas[i][0]
        y_prox, _, txt_prox = mescladas[i + 1]
        gap = y_prox - y_atual
        if passo_base > 12 and gap > passo_base * 1.65:
            vazias = int(round(gap / passo_base)) - 1
            vazias = max(0, min(vazias, 15))
            for k in range(1, vazias + 1):
                resultado.append((y_atual + k * passo_base, ""))
        resultado.append((y_prox, txt_prox))

    return resultado


def executar_ocr_coluna(pil_img: Image.Image, tipo_dado: str = "padrao") -> List[str]:
    proc_img = preparar_imagem_ocr_limpa(pil_img)
    tess_exe = encontrar_tesseract()

    if tess_exe:
        lang, config = _config_tesseract_por_tipo(tipo_dado)
        try:
            linhas_pos = _extrair_linhas_com_posicoes_tesseract(proc_img, lang, config, tipo_dado)
            if linhas_pos:
                return [txt for _, txt in linhas_pos]
        except Exception:
            pass

        try:
            config_psm4 = config.replace("--psm 6", "--psm 4")
            linhas_pos = _extrair_linhas_com_posicoes_tesseract(proc_img, lang, config_psm4, tipo_dado)
            if linhas_pos:
                return [txt for _, txt in linhas_pos]
        except Exception:
            pass

        try:
            config_psm11 = config.replace("--psm 6", "--psm 11")
            bruto = pytesseract.image_to_string(proc_img, lang=lang, config=config_psm11)
            linhas = []
            for ln in bruto.splitlines():
                limpa = _limpar_linha_bruta(ln, tipo_dado)
                if limpa:
                    linhas.append(limpa)
            if linhas:
                return linhas
        except Exception:
            pass

    bruto_win = _ocr_windows_nativo(proc_img)
    saida: List[str] = []
    for ln in bruto_win.splitlines():
        limpa = _limpar_linha_bruta(ln, tipo_dado)
        if limpa:
            saida.append(limpa)
    return saida


# ==============================================================================
# MÁSCARA DE EXTRAÇÃO / EXCLUSÃO
# ==============================================================================
def _compilar_padrao_mascara(padrao: str) -> re.Pattern:
    partes: List[str] = []
    for ch in padrao:
        if ch == "@":
            partes.append(r"[A-Za-zÀ-ÿ0-9]")
        elif ch == "#":
            partes.append(r"[0-9]")
        elif ch == "$":
            partes.append(r"[A-Za-zÀ-ÿ]")
        elif ch == " ":
            partes.append(r"\s+")
        else:
            partes.append(re.escape(ch))
    return re.compile("".join(partes))


def aplicar_mascara_linha(texto: str, mascara: str, manter_sem_padrao: bool = True) -> Optional[str]:
    if texto == "":
        return ""
    m = (mascara or "").strip()
    if not m:
        return texto

    if "X" in m:
        idx_x = m.index("X")
        antes = m[:idx_x]
        depois = m[idx_x + 1 :]
        rx_antes = _compilar_padrao_mascara(antes) if antes else None
        rx_depois = _compilar_padrao_mascara(depois) if depois else None

        s = texto
        casou = False
        if rx_antes:
            match_a = rx_antes.search(s)
            if match_a:
                s = s[match_a.end() :]
                casou = True
        if rx_depois:
            match_d = rx_depois.search(s)
            if match_d:
                s = s[: match_d.start()]
                casou = True

        s = s.strip()
        if casou:
            return s
        return texto if manter_sem_padrao else None

    rx = _compilar_padrao_mascara(m)
    encontrado = rx.search(texto)
    if encontrado:
        return encontrado.group(0).strip()
    return texto if manter_sem_padrao else None


def processar_linhas_coluna(
    linhas_brutas: List[str],
    mascara: str = "",
    manter_sem_padrao: bool = True,
) -> List[str]:
    resultado: List[str] = []
    for ln in linhas_brutas:
        tratada = aplicar_mascara_linha(ln, mascara, manter_sem_padrao)
        if tratada is not None:
            resultado.append(tratada)
    while resultado and resultado[-1] == "":
        resultado.pop()
    return resultado


# ==============================================================================
# MODELOS DE DADOS (PROJETO, LEITURA E COLUNA)
# ==============================================================================
@dataclass
class ColunaConfig:
    id: str
    nome: str
    x: int
    y: int
    w: int
    h: int
    hwnd: int = 0
    janela_titulo: str = ""
    rel_x: Optional[int] = None
    rel_y: Optional[int] = None
    tipo_dado: str = "padrao"
    mascara: str = ""
    manter_sem_padrao: bool = True
    preview_data_url: str = ""
    valores: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "nome": self.nome,
            "x": self.x,
            "y": self.y,
            "w": self.w,
            "h": self.h,
            "hwnd": self.hwnd,
            "janela_titulo": self.janela_titulo,
            "rel_x": self.rel_x,
            "rel_y": self.rel_y,
            "tipo_dado": self.tipo_dado,
            "mascara": self.mascara,
            "manter_sem_padrao": self.manter_sem_padrao,
            "preview_data_url": self.preview_data_url,
            "valores": list(self.valores),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ColunaConfig":
        return cls(
            id=str(d.get("id") or f"col_{int(time.time() * 1000)}"),
            nome=str(d.get("nome") or "Coluna"),
            x=int(d.get("x", 0)),
            y=int(d.get("y", 0)),
            w=int(d.get("w", 50)),
            h=int(d.get("h", 50)),
            hwnd=int(d.get("hwnd", 0)),
            janela_titulo=str(d.get("janela_titulo") or ""),
            rel_x=int(d["rel_x"]) if d.get("rel_x") is not None else None,
            rel_y=int(d["rel_y"]) if d.get("rel_y") is not None else None,
            tipo_dado=str(d.get("tipo_dado") or "padrao"),
            mascara=str(d.get("mascara") or ""),
            manter_sem_padrao=bool(d.get("manter_sem_padrao", True)),
            preview_data_url=str(d.get("preview_data_url") or ""),
            valores=[str(v) for v in d.get("valores", [])],
        )


@dataclass
class LeituraTab:
    id: str
    nome: str
    tecla_inicio: str = "F2"
    tecla_fim: str = "F3"
    colunas: List[ColunaConfig] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "nome": self.nome,
            "tecla_inicio": self.tecla_inicio,
            "tecla_fim": self.tecla_fim,
            "colunas": [c.to_dict() for c in self.colunas],
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "LeituraTab":
        return cls(
            id=str(d.get("id") or "leitura_1"),
            nome=str(d.get("nome") or "Leitura 1"),
            tecla_inicio=str(d.get("tecla_inicio") or "F2"),
            tecla_fim=str(d.get("tecla_fim") or "F3"),
            colunas=[ColunaConfig.from_dict(c) for c in d.get("colunas", [])],
        )


# ==============================================================================
# INTEGRAÇÃO AUTOHOTKEY V2 (SELEÇÃO COM WINSPY + ENVIO DE SINAIS)
# ==============================================================================
def encontrar_ahk_v2() -> Optional[str]:
    candidatos: List[Path] = []
    cfg_ahk = str(CONFIG.get("ahk_exe") or "").strip()
    if cfg_ahk:
        candidatos.append(Path(cfg_ahk))

    candidatos.extend(
        [
            Path(r"C:\Program Files\AutoHotkey\v2\AutoHotkey64.exe"),
            Path(r"C:\Program Files\AutoHotkey\v2\AutoHotkey32.exe"),
            Path(r"C:\Program Files\AutoHotkey\AutoHotkey.exe"),
            Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\AutoHotkey\v2\AutoHotkey64.exe")),
            Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\AutoHotkey\AutoHotkey.exe")),
        ]
    )
    w = shutil.which("AutoHotkey64") or shutil.which("AutoHotkey")
    if w:
        candidatos.append(Path(w))

    for c in candidatos:
        try:
            if c and c.is_file():
                return str(c)
        except Exception:
            continue
    return None


def executar_seletor_winspy_ahk() -> Optional[Dict[str, Any]]:
    ahk_exe = encontrar_ahk_v2()
    if not ahk_exe:
        return None

    uid = f"{os.getpid()}_{int(time.time() * 1000)}"
    out_file = Path(tempfile.gettempdir()) / f"exttab_sel_{uid}.json"
    ahk_file = Path(tempfile.gettempdir()) / f"exttab_sel_{uid}.ahk"

    script = f"""#Requires AutoHotkey v2.0
#SingleInstance Force
CoordMode "Mouse", "Screen"
DllCall("SetThreadDpiAwarenessContext", "ptr", -3, "ptr")

outPath := "{str(out_file).replace(chr(92), chr(92)*2)}"

vx := SysGet(76)
vy := SysGet(77)
vw := SysGet(78)
vh := SysGet(79)

bg := Gui("+AlwaysOnTop -Caption +ToolWindow +E0x20")
bg.BackColor := "111111"
WinSetTransparent(75, bg.Hwnd)
bg.Show("x" vx " y" vy " w" vw " h" vh)

sel := Gui("+AlwaysOnTop -Caption +ToolWindow +Border")
sel.BackColor := "EA580C"
WinSetTransparent(85, sel.Hwnd)

tip := Gui("+AlwaysOnTop -Caption +ToolWindow")
tip.BackColor := "1F2937"
tip.SetFont("s10 Bold cFFFFFF", "Segoe UI")
lbl := tip.AddText("w440 Center", "Arraste sobre a coluna da tabela (ESC cancela)")
tip.Show("x" (vx + (vw // 2) - 220) " y" (vy + 18) " AutoSize NoActivate")

dragging := false
sx := 0
sy := 0

~*Esc::{{
    try FileDelete(outPath)
    ExitApp()
}}

~*LButton::{{
    global dragging, sx, sy
    MouseGetPos(&sx, &sy)
    dragging := true
    SetTimer(AtualizarRetangulo, 10)
}}

~*LButton Up::{{
    global dragging, sx, sy, bg, sel, tip, outPath
    if !dragging
        return
    dragging := false
    SetTimer(AtualizarRetangulo, 0)
    MouseGetPos(&ex, &ey)

    bg.Hide()
    sel.Hide()
    tip.Hide()
    Sleep(40)

    x1 := Min(sx, ex)
    y1 := Min(sy, ey)
    x2 := Max(sx, ex)
    y2 := Max(sy, ey)
    w := x2 - x1
    h := y2 - y1

    if (w < 6 || h < 6) {{
        ExitApp()
    }}

    cx := x1 + (w // 2)
    cy := y1 + (h // 2)
    pt := (cx & 0xFFFFFFFF) | ((cy & 0xFFFFFFFF) << 32)
    hwndUnder := DllCall("WindowFromPoint", "int64", pt, "ptr")
    rootHwnd := DllCall("GetAncestor", "ptr", hwndUnder, "uint", 2, "ptr")
    if !rootHwnd
        rootHwnd := hwndUnder

    winTitle := ""
    winX := 0
    winY := 0
    try {{
        winTitle := WinGetTitle("ahk_id " rootHwnd)
        WinGetPos(&winX, &winY, , , "ahk_id " rootHwnd)
    }}

    winTitleEsc := StrReplace(winTitle, "\\", "\\\\")
    winTitleEsc := StrReplace(winTitleEsc, '"', '\\"')

    json := "{{"
        . '"x":' x1 ','
        . '"y":' y1 ','
        . '"w":' w ','
        . '"h":' h ','
        . '"hwnd":' rootHwnd ','
        . '"janela_titulo":"' winTitleEsc '",'
        . '"rel_x":' (x1 - winX) ','
        . '"rel_y":' (y1 - winY)
        . "}}"

    FileAppend(json, outPath, "UTF-8-RAW")
    ExitApp()
}}

AtualizarRetangulo() {{
    global dragging, sx, sy, sel, lbl
    if !dragging
        return
    MouseGetPos(&mx, &my)
    x1 := Min(sx, mx)
    y1 := Min(sy, my)
    w := Max(2, Abs(mx - sx))
    h := Max(2, Abs(my - sy))
    sel.Show("x" x1 " y" y1 " w" w " h" h " NoActivate")
    lbl.Text := "Seleção: " w " x " h " px  (Solte para confirmar | ESC cancela)"
}}
"""
    try:
        ahk_file.write_text(script, encoding="utf-8")
        subprocess.run([ahk_exe, str(ahk_file)], timeout=120)
        if out_file.exists():
            raw = out_file.read_text(encoding="utf-8").strip()
            if raw:
                return json.loads(raw)
    except Exception:
        pass
    finally:
        try:
            ahk_file.unlink(missing_ok=True)
            out_file.unlink(missing_ok=True)
        except Exception:
            pass
    return None


def enviar_tecla_sinal(tecla: str) -> None:
    t = (tecla or "").strip()
    if not t or t.lower() in ("nenhum", "none", "nao"):
        return
    if keyboard:
        try:
            keyboard.send(t.lower())
            return
        except Exception:
            pass

    ahk_exe = encontrar_ahk_v2()
    if ahk_exe:
        try:
            cmd = f'#Requires AutoHotkey v2.0\nSend("{{{t}}}")\nExitApp()'
            tmp = Path(tempfile.gettempdir()) / f"exttab_sig_{os.getpid()}.ahk"
            tmp.write_text(cmd, encoding="utf-8")
            subprocess.run([ahk_exe, str(tmp)], timeout=5)
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


# ==============================================================================
# ESTADO GLOBAL DA APLICAÇÃO E ORQUESTRADOR DE LEITURA
# ==============================================================================
class RuntimeState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.window: Optional[webview.Window] = None
        self.projeto_nome: str = str(CONFIG.get("ultimo_projeto") or "Leitura 1")
        self.leituras: List[LeituraTab] = [LeituraTab(id="leitura_1", nome="Leitura 1")]
        self.leitura_ativa_id: str = "leitura_1"
        self.em_execucao: bool = False
        self.lendo_agora: bool = False
        self.status_texto: str = "Parado"
        self.ultimo_log: str = ""
        self._hotkeys_registradas: List[Any] = []

    def leitura_ativa(self) -> LeituraTab:
        with self.lock:
            for lt in self.leituras:
                if lt.id == self.leitura_ativa_id:
                    return lt
            if not self.leituras:
                self.leituras.append(LeituraTab(id="leitura_1", nome="Leitura 1"))
            self.leitura_ativa_id = self.leituras[0].id
            return self.leituras[0]

    def salvar_projeto_disco(self, nome_projeto: Optional[str] = None) -> str:
        with self.lock:
            if nome_projeto:
                self.projeto_nome = nome_projeto.strip() or self.projeto_nome
            seguro = re.sub(r'[\\/:*?"<>|]+', "_", self.projeto_nome).strip() or "Projeto_ExtTab"
            destino = PROJETOS_DIR / f"{seguro}.json"
            payload = {
                "projeto_nome": self.projeto_nome,
                "atualizado_em": datetime.now().isoformat(timespec="seconds"),
                "leitura_ativa_id": self.leitura_ativa_id,
                "leituras": [lt.to_dict() for lt in self.leituras],
            }
            destino.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            CONFIG["ultimo_projeto"] = self.projeto_nome
            salvar_config(CONFIG)
            return str(destino)

    def carregar_projeto_disco(self, nome_projeto: str) -> bool:
        seguro = re.sub(r'[\\/:*?"<>|]+', "_", (nome_projeto or "").strip())
        arq = PROJETOS_DIR / f"{seguro}.json"
        if not arq.exists():
            return False
        try:
            data = json.loads(arq.read_text(encoding="utf-8"))
            with self.lock:
                self.projeto_nome = str(data.get("projeto_nome") or seguro)
                self.leituras = [LeituraTab.from_dict(x) for x in data.get("leituras", [])]
                if not self.leituras:
                    self.leituras = [LeituraTab(id="leitura_1", nome="Leitura 1")]
                self.leitura_ativa_id = str(data.get("leitura_ativa_id") or self.leituras[0].id)
            CONFIG["ultimo_projeto"] = self.projeto_nome
            salvar_config(CONFIG)
            self.rebind_hotkeys()
            return True
        except Exception:
            return False

    def exportar_csv_leitura(self, lt: LeituraTab) -> str:
        sep = str(CONFIG.get("csv_separador") or ";")
        incluir_cab = bool(CONFIG.get("incluir_cabecalho_csv", True))
        caminho = Path(str(CONFIG.get("export_csv_path") or (EXPORTS_DIR / "saida_exttab.csv")))
        caminho.parent.mkdir(parents=True, exist_ok=True)

        max_linhas = max((len(c.valores) for c in lt.colunas), default=0)
        with caminho.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=sep)
            if incluir_cab and lt.colunas:
                writer.writerow([c.nome for c in lt.colunas])
            for row_idx in range(max_linhas):
                writer.writerow(
                    [c.valores[row_idx] if row_idx < len(c.valores) else "" for c in lt.colunas]
                )
        return str(caminho)

    def executar_leitura_tab(self, leitura_id: Optional[str] = None, enviar_sinal_final: bool = False) -> Dict[str, Any]:
        with self.lock:
            if self.lendo_agora:
                return {"ok": False, "erro": "Já existe uma leitura em andamento."}
            self.lendo_agora = True
            self.status_texto = "Lendo..."

        try:
            lt = self.leitura_ativa()
            if leitura_id:
                for item in self.leituras:
                    if item.id == leitura_id:
                        lt = item
                        break

            for col in lt.colunas:
                img = capturar_regiao_tela(
                    col.x,
                    col.y,
                    col.w,
                    col.h,
                    hwnd=col.hwnd,
                    janela_titulo=col.janela_titulo,
                    rel_x=col.rel_x,
                    rel_y=col.rel_y,
                )
                if img is None:
                    continue
                col.preview_data_url = imagem_para_data_url(img)
                brutas = executar_ocr_coluna(img, col.tipo_dado)
                col.valores = processar_linhas_coluna(brutas, col.mascara, col.manter_sem_padrao)

            if CONFIG.get("auto_export_csv", True) and lt.colunas:
                self.exportar_csv_leitura(lt)

            if enviar_sinal_final and lt.tecla_fim:
                enviar_tecla_sinal(lt.tecla_fim)

            with self.lock:
                self.status_texto = "Executando" if self.em_execucao else "Parado"
                self.ultimo_log = f"Leitura '{lt.nome}' concluída às {datetime.now().strftime('%H:%M:%S')}"

            if self.window:
                try:
                    self.window.evaluate_js("window.__exttabAtualizarUI && window.__exttabAtualizarUI()")
                except Exception:
                    pass

            return {"ok": True, "leitura": lt.to_dict()}
        except Exception as exc:
            return {"ok": False, "erro": str(exc)}
        finally:
            with self.lock:
                self.lendo_agora = False

    def rebind_hotkeys(self) -> None:
        if not keyboard:
            return
        with self.lock:
            for hk in self._hotkeys_registradas:
                try:
                    keyboard.remove_hotkey(hk)
                except Exception:
                    pass
            self._hotkeys_registradas.clear()

            for lt in self.leituras:
                tecla = (lt.tecla_inicio or "").strip().lower()
                if not tecla or tecla in ("nenhum", "none"):
                    continue
                lid = lt.id

                def _on_trigger(target_id: str = lid) -> None:
                    threading.Thread(
                        target=self.executar_leitura_tab,
                        args=(target_id, True),
                        daemon=True,
                    ).start()

                try:
                    h = keyboard.add_hotkey(tecla, _on_trigger, suppress=False)
                    self._hotkeys_registradas.append(h)
                except Exception:
                    pass


_RT = RuntimeState()


# ==============================================================================
# API EXPOSTA PARA A INTERFACE (PYWEBVIEW JS BRIDGE)
# ==============================================================================
class ExtTabApi:
    def obter_estado_inicial(self) -> Dict[str, Any]:
        tess = encontrar_tesseract()
        ahk = encontrar_ahk_v2()
        projetos = sorted(p.stem for p in PROJETOS_DIR.glob("*.json"))
        with _RT.lock:
            return {
                "projeto_nome": _RT.projeto_nome,
                "leituras": [lt.to_dict() for lt in _RT.leituras],
                "leitura_ativa_id": _RT.leitura_ativa_id,
                "em_execucao": _RT.em_execucao,
                "status_texto": _RT.status_texto,
                "ultimo_log": _RT.ultimo_log,
                "tesseract_ok": bool(tess),
                "tesseract_path": tess or "",
                "ahk_ok": bool(ahk),
                "ahk_path": ahk or "",
                "projetos_salvos": projetos,
                "config": dict(CONFIG),
                "janelas": listar_janelas_abertas(),
            }

    def listar_janelas(self) -> List[Dict[str, Any]]:
        return listar_janelas_abertas()

    def focar_janela_alvo(self, hwnd: int = 0, titulo: str = "") -> Dict[str, Any]:
        ok = focar_janela(int(hwnd or 0), str(titulo or ""))
        return {"ok": ok}

    def selecionar_com_ahk(
        self,
        nome_coluna: str = "",
        janela_hwnd: int = 0,
        janela_titulo: str = "",
        tipo_dado: str = "padrao",
        mascara: str = "",
        manter_sem_padrao: bool = True,
    ) -> Dict[str, Any]:
        janela_foi_minimizada = False
        try:
            if _RT.window:
                try:
                    _RT.window.minimize()
                    janela_foi_minimizada = True
                    time.sleep(0.22)
                except Exception:
                    pass

            sel = executar_seletor_winspy_ahk()
            if not sel:
                return {"ok": False, "cancelado": True, "erro": "Seleção cancelada ou AutoHotkey v2 não encontrado."}

            x = int(sel["x"])
            y = int(sel["y"])
            w = max(6, int(sel["w"]))
            h = max(6, int(sel["h"]))

            hwnd_final = int(janela_hwnd or 0) or int(sel.get("hwnd") or 0)
            titulo_final = (janela_titulo or "").strip() or str(sel.get("janela_titulo") or "").strip()
            rel_x = sel.get("rel_x")
            rel_y = sel.get("rel_y")

            img = capturar_regiao_tela(
                x,
                y,
                w,
                h,
                hwnd=hwnd_final,
                janela_titulo=titulo_final,
                rel_x=rel_x,
                rel_y=rel_y,
            )
            if img is None:
                return {"ok": False, "erro": "Não foi possível capturar a região selecionada."}

            lt = _RT.leitura_ativa()
            idx_num = len(lt.colunas) + 1
            nome_final = (nome_coluna or "").strip() or f"Coluna {idx_num}"

            brutas = executar_ocr_coluna(img, tipo_dado)
            valores = processar_linhas_coluna(brutas, mascara, manter_sem_padrao)

            col = ColunaConfig(
                id=f"col_{int(time.time() * 1000)}_{idx_num}",
                nome=nome_final,
                x=x,
                y=y,
                w=w,
                h=h,
                hwnd=hwnd_final,
                janela_titulo=titulo_final,
                rel_x=int(rel_x) if rel_x is not None else None,
                rel_y=int(rel_y) if rel_y is not None else None,
                tipo_dado=tipo_dado,
                mascara=mascara,
                manter_sem_padrao=bool(manter_sem_padrao),
                preview_data_url=imagem_para_data_url(img),
                valores=valores,
            )

            with _RT.lock:
                lt.colunas.append(col)

            return {"ok": True, "coluna": col.to_dict(), "leitura": lt.to_dict()}
        except Exception as exc:
            return {"ok": False, "erro": f"Falha ao processar captura WinSpy: {exc}"}
        finally:
            if janela_foi_minimizada and _RT.window:
                try:
                    _RT.window.restore()
                except Exception:
                    pass

    def atualizar_coluna(
        self,
        coluna_id: str,
        nome: Optional[str] = None,
        janela_hwnd: Optional[int] = None,
        janela_titulo: Optional[str] = None,
        tipo_dado: Optional[str] = None,
        mascara: Optional[str] = None,
        manter_sem_padrao: Optional[bool] = None,
        reler: bool = True,
    ) -> Dict[str, Any]:
        lt = _RT.leitura_ativa()
        alvo = next((c for c in lt.colunas if c.id == coluna_id), None)
        if not alvo:
            return {"ok": False, "erro": "Coluna não encontrada."}

        if nome is not None and nome.strip():
            alvo.nome = nome.strip()
        if janela_hwnd is not None:
            alvo.hwnd = int(janela_hwnd)
        if janela_titulo is not None:
            alvo.janela_titulo = janela_titulo.strip()
        if tipo_dado is not None:
            alvo.tipo_dado = tipo_dado
        if mascara is not None:
            alvo.mascara = mascara
        if manter_sem_padrao is not None:
            alvo.manter_sem_padrao = bool(manter_sem_padrao)

        if reler:
            img = capturar_regiao_tela(
                alvo.x,
                alvo.y,
                alvo.w,
                alvo.h,
                hwnd=alvo.hwnd,
                janela_titulo=alvo.janela_titulo,
                rel_x=alvo.rel_x,
                rel_y=alvo.rel_y,
            )
            if img is not None:
                alvo.preview_data_url = imagem_para_data_url(img)
                brutas = executar_ocr_coluna(img, alvo.tipo_dado)
                alvo.valores = processar_linhas_coluna(brutas, alvo.mascara, alvo.manter_sem_padrao)

        return {"ok": True, "leitura": lt.to_dict()}

    def remover_coluna(self, coluna_id: str) -> Dict[str, Any]:
        lt = _RT.leitura_ativa()
        with _RT.lock:
            lt.colunas = [c for c in lt.colunas if c.id != coluna_id]
        return {"ok": True, "leitura": lt.to_dict()}

    def limpar_todas_colunas(self) -> Dict[str, Any]:
        lt = _RT.leitura_ativa()
        with _RT.lock:
            lt.colunas.clear()
        return {"ok": True, "leitura": lt.to_dict()}

    def limpar_dados_extraidos(self) -> Dict[str, Any]:
        lt = _RT.leitura_ativa()
        with _RT.lock:
            for c in lt.colunas:
                c.valores.clear()
        return {"ok": True, "leitura": lt.to_dict()}

    def ler_agora(self) -> Dict[str, Any]:
        return _RT.executar_leitura_tab(enviar_sinal_final=False)

    def nova_leitura(self) -> Dict[str, Any]:
        with _RT.lock:
            num = len(_RT.leituras) + 1
            nova = LeituraTab(id=f"leitura_{int(time.time() * 1000)}_{num}", nome=f"Leitura {num}")
            _RT.leituras.append(nova)
            _RT.leitura_ativa_id = nova.id
        _RT.rebind_hotkeys()
        return self.obter_estado_inicial()

    def selecionar_leitura(self, leitura_id: str) -> Dict[str, Any]:
        with _RT.lock:
            _RT.leitura_ativa_id = leitura_id
        return self.obter_estado_inicial()

    def remover_leitura(self, leitura_id: str) -> Dict[str, Any]:
        with _RT.lock:
            if len(_RT.leituras) <= 1:
                return {"ok": False, "erro": "Mantenha ao menos uma leitura."}
            _RT.leituras = [lt for lt in _RT.leituras if lt.id != leitura_id]
            _RT.leitura_ativa_id = _RT.leituras[0].id
        _RT.rebind_hotkeys()
        return self.obter_estado_inicial()

    def atualizar_gatilhos_leitura(self, tecla_inicio: str, tecla_fim: str) -> Dict[str, Any]:
        lt = _RT.leitura_ativa()
        lt.tecla_inicio = (tecla_inicio or "F2").strip()
        lt.tecla_fim = (tecla_fim or "F3").strip()
        _RT.rebind_hotkeys()
        return {"ok": True, "leitura": lt.to_dict()}

    def salvar_projeto(self, nome: str = "") -> Dict[str, Any]:
        arq = _RT.salvar_projeto_disco(nome or _RT.projeto_nome)
        projetos = sorted(p.stem for p in PROJETOS_DIR.glob("*.json"))
        return {"ok": True, "arquivo": arq, "projetos_salvos": projetos}

    def carregar_projeto(self, nome: str) -> Dict[str, Any]:
        ok = _RT.carregar_projeto_disco(nome)
        if not ok:
            return {"ok": False, "erro": "Projeto não encontrado."}
        return {"ok": True, "estado": self.obter_estado_inicial()}

    def exportar_csv(self) -> Dict[str, Any]:
        lt = _RT.leitura_ativa()
        arq = _RT.exportar_csv_leitura(lt)
        return {"ok": True, "arquivo": arq}

    def gerar_script_ahk_integracao(self) -> Dict[str, Any]:
        lt = _RT.leitura_ativa()
        csv_path = str(CONFIG.get("export_csv_path") or (EXPORTS_DIR / "saida_exttab.csv"))
        t_ini = lt.tecla_inicio or "F2"
        t_fim = lt.tecla_fim or "F3"
        script = f"""; Script de integração gerado pelo ExtTab — {lt.nome}
#Requires AutoHotkey v2.0
#SingleInstance Force

; Pressione Ctrl+Alt+L para disparar a leitura do ExtTab ({t_ini}) e aguardar o sinal ({t_fim})
^!l::{{
    Send("{{{t_ini}}}")
    if KeyWait("{t_fim}", "D T10") {{
        Sleep(120)
        csvTexto := FileRead("{csv_path}", "UTF-8")
        MsgBox("Leitura concluída! Linhas lidas:`n`n" csvTexto)
    }} else {{
        MsgBox("Tempo esgotado aguardando sinal {t_fim} do ExtTab.")
    }}
}}
"""
        return {"ok": True, "script": script}


# ==============================================================================
# INTERFACE HTML/CSS/JS INTEGRADA (TEMA CLARO / LARANJA TERRACOTA EXTTAB)
# ==============================================================================
HTML_UI = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8" />
<title>ExtTab — Extrator de Tabelas</title>
<style>
  :root {
    --bg: #f6f4f1;
    --card: #ffffff;
    --card-soft: #faf8f5;
    --border: #e5dfd7;
    --accent: #e05a1b;
    --accent-hover: #c94d12;
    --accent-soft: #fff1ea;
    --text: #26221e;
    --muted: #6f6860;
    --radius: 12px;
  }
  * { box-sizing: border-box; font-family: "Segoe UI", system-ui, sans-serif; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    padding: 14px;
  }
  .topbar {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 12px 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 12px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo {
    width: 38px; height: 38px; border-radius: 10px;
    background: var(--accent); color: #fff;
    font-weight: 800; display: grid; place-items: center; font-size: 16px;
  }
  .brand h1 { margin: 0; font-size: 17px; }
  .brand p { margin: 2px 0 0; font-size: 12px; color: var(--muted); }
  .pill {
    padding: 6px 12px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--card-soft);
    font-size: 12px; font-weight: 600; color: var(--muted);
  }
  .tabs-bar {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 8px 12px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 12px;
  }
  .tabs-left, .tabs-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .tab-btn {
    border: 1px solid var(--border); background: var(--card-soft);
    padding: 6px 12px; border-radius: 8px; cursor: pointer;
    font-weight: 600; font-size: 12.5px; color: var(--text);
    display: inline-flex; align-items: center; gap: 6px;
  }
  .tab-btn.active {
    border-color: var(--accent); background: var(--accent-soft); color: var(--accent);
  }
  .btn {
    border: 1px solid var(--border); background: var(--card);
    padding: 7px 12px; border-radius: 8px; cursor: pointer;
    font-weight: 600; font-size: 12.5px; color: var(--text);
  }
  .btn:hover { background: #f2ede7; }
  .btn-primary {
    background: var(--accent); color: #fff; border-color: var(--accent);
    width: 100%; padding: 11px 14px; font-size: 13.5px;
  }
  .btn-primary:hover { background: var(--accent-hover); }
  .grid {
    display: grid;
    grid-template-columns: 350px 1fr;
    gap: 14px;
    align-items: start;
  }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 14px;
    margin-bottom: 12px;
  }
  .card-title {
    font-size: 12.5px; font-weight: 800; letter-spacing: 0.4px;
    color: var(--accent); text-transform: uppercase;
    margin: 0 0 12px; display: flex; justify-content: space-between; align-items: center;
  }
  label { display: block; font-size: 12px; font-weight: 600; margin: 10px 0 5px; }
  input[type="text"], select {
    width: 100%; padding: 8px 10px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--card-soft);
    font-size: 13px; color: var(--text);
  }
  .row-inline { display: flex; gap: 6px; align-items: center; }
  .hint-box {
    margin-top: 8px; padding: 8px 10px; border-radius: 8px;
    background: #f8f5f0; border: 1px dashed #d8cfc3;
    font-size: 11.5px; color: var(--muted); line-height: 1.45;
  }
  .badge-key {
    background: var(--accent-soft); color: var(--accent);
    padding: 1px 5px; border-radius: 4px; font-weight: 700;
  }
  .chk-row {
    display: flex; align-items: center; gap: 8px;
    margin: 10px 0 12px; font-size: 12.5px; font-weight: 600;
  }
  .cols-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
    gap: 12px;
  }
  .col-card {
    border: 1.5px solid var(--border);
    border-radius: 10px;
    padding: 11px;
    background: var(--card-soft);
    cursor: pointer;
  }
  .col-card.selected { border-color: var(--accent); background: #fff9f5; }
  .col-head {
    display: flex; justify-content: space-between; align-items: center; gap: 6px;
    margin-bottom: 8px;
  }
  .col-head strong { font-size: 13.5px; }
  .preview-box {
    background: #fff; border: 1px solid var(--border); border-radius: 8px;
    height: 115px; overflow: auto; display: flex; justify-content: center; align-items: flex-start;
    padding: 4px; margin: 8px 0;
  }
  .preview-box img { max-width: 100%; height: auto; display: block; }
  .table-wrap {
    overflow: auto; max-height: 360px;
    border: 1px solid var(--border); border-radius: 8px; background: #fff;
  }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td {
    padding: 7px 10px; border-bottom: 1px solid #eee8e0;
    border-right: 1px solid #f1ece5; text-align: left;
  }
  th { background: #f8e5da; color: #7a2e0b; font-weight: 700; position: sticky; top: 0; }
  .empty-state {
    padding: 26px; text-align: center; color: var(--muted);
    border: 1.5px dashed var(--border); border-radius: 10px; font-size: 13px;
  }
  .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .modal-bg {
    position: fixed; inset: 0; background: rgba(0,0,0,0.45);
    display: none; place-items: center; z-index: 99;
  }
  .modal {
    background: #fff; border-radius: 12px; padding: 16px;
    width: min(560px, 92vw); border: 1px solid var(--border);
  }
  textarea {
    width: 100%; height: 220px; font-family: Consolas, monospace;
    font-size: 12px; padding: 10px; border-radius: 8px; border: 1px solid var(--border);
  }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand">
      <div class="logo">ET</div>
      <div>
        <h1>ExtTab</h1>
        <p>Leitura rápida de tabelas na tela para CSV e integração com automações da rotina.</p>
      </div>
    </div>
    <div style="display:flex; gap:8px; align-items:center;">
      <span id="ocrBadge" class="pill">OCR: Verificando...</span>
      <span id="statusBadge" class="pill">● Parado</span>
    </div>
  </div>

  <div class="tabs-bar">
    <div class="tabs-left" id="tabsContainer"></div>
    <div class="tabs-right">
      <button class="btn" onclick="salvarProjeto()">Salvar Projeto</button>
      <button class="btn" id="btnProjetos" onclick="abrirProjetos()">Projetos Salvos (0)</button>
    </div>
  </div>

  <div class="grid">
    <div>
      <div class="card">
        <div class="card-title">
          <span>1. ADICIONAR COLUNA</span>
          <button class="btn" style="padding:4px 8px; font-size:11.5px;" onclick="atualizarJanelas()">Atualizar Janelas</button>
        </div>

        <label>Nome da coluna</label>
        <input type="text" id="colNome" placeholder="Ex: Conferência, Box, Placa..." />

        <label>Janela / Aplicativo alvo desta coluna</label>
        <div class="row-inline">
          <select id="colJanela"></select>
          <button class="btn" onclick="atualizarJanelas()" title="Recarregar janelas">↻</button>
          <button class="btn" onclick="focarJanelaSelecionada()">Focar</button>
        </div>

        <label>Tipo de dado da coluna</label>
        <select id="colTipo">
          <option value="padrao">Padrão (Texto e Números)</option>
          <option value="numerico">Numérico (dígitos e decimais)</option>
          <option value="texto">Texto (somente letras/palavras)</option>
          <option value="data">Data / Hora (dd/mm/aaaa)</option>
        </select>

        <label>Máscara de extração / exclusão (opcional)</label>
        <input type="text" id="colMascara" placeholder="Ex: @@@ @@@@ X" />
        <div class="hint-box">
          <span class="badge-key">@</span> letra/número •
          <span class="badge-key">#</span> número •
          <span class="badge-key">$</span> letra •
          <span class="badge-key">X</span> manter.<br/>
          Ex.: <span class="badge-key">@@@ @@@@ X</span> extrai apenas o destino após a placa.
        </div>

        <label class="chk-row">
          <input type="checkbox" id="colManterSemPadrao" checked />
          Manter linhas sem o padrão (ex: MARINGÁ)
        </label>

        <button class="btn btn-primary" onclick="marcarAreaWinSpy()">
          ⌖ Marcar Área com WinSpy (AHK)
        </button>
      </div>

      <div class="card">
        <div class="card-title"><span>2. GATILHO & AUTOMAÇÃO</span></div>
        <button class="btn" style="width:100%; margin-bottom:8px;" onclick="mostrarScriptAhk()">
          &lt;&gt; Gerar Script AHK v2
        </button>
        <div class="two-col">
          <div>
            <label>Tecla para iniciar</label>
            <select id="teclaInicio" onchange="salvarGatilhos()">
              <option value="F2">F2 (Global)</option>
              <option value="F4">F4 (Global)</option>
              <option value="F6">F6 (Global)</option>
              <option value="F8">F8 (Global)</option>
              <option value="F9">F9 (Global)</option>
            </select>
          </div>
          <div>
            <label>Sinal ao terminar</label>
            <select id="teclaFim" onchange="salvarGatilhos()">
              <option value="F3">Enviar F3</option>
              <option value="F5">Enviar F5</option>
              <option value="F7">Enviar F7</option>
              <option value="Nenhum">Nenhum</option>
            </select>
          </div>
        </div>
      </div>
    </div>

    <div>
      <div class="card">
        <div class="card-title">
          <span id="tituloColunas">COLUNAS CONFIGURADAS & PRÉVIA DO RECORTE (0)</span>
          <div style="display:flex; gap:6px;">
            <button class="btn" onclick="lerAgora()">Ler Todas Agora</button>
            <button class="btn" onclick="limparTodasColunas()">Limpar Todas</button>
          </div>
        </div>
        <div id="listaColunas"></div>
      </div>

      <div class="card">
        <div class="card-title">
          <span id="tituloTabela">DADOS EXTRAÍDOS — TABELA (0 LINHAS × 0 COLUNAS)</span>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button class="btn" onclick="exportarCsv()">Exportar CSV</button>
            <button class="btn" onclick="copiarColunaSelecionada()">Copiar Coluna</button>
            <button class="btn" onclick="copiarTabela()">Copiar Tabela</button>
            <button class="btn" onclick="limparDados()">Limpar Prévia</button>
          </div>
        </div>
        <div id="tabelaDados"></div>
      </div>
    </div>
  </div>

  <div class="modal-bg" id="modalBg" onclick="fecharModal(event)">
    <div class="modal" onclick="event.stopPropagation()">
      <div class="card-title">
        <span id="modalTitulo">Detalhes</span>
        <button class="btn" onclick="document.getElementById('modalBg').style.display='none'">Fechar</button>
      </div>
      <div id="modalCorpo"></div>
    </div>
  </div>

<script>
let ESTADO = null;
let COLUNA_SELECIONADA_ID = null;

async function carregarEstado() {
  ESTADO = await pywebview.api.obter_estado_inicial();
  renderizarTudo();
}

window.__exttabAtualizarUI = carregarEstado;

function getLeituraAtiva() {
  if (!ESTADO || !ESTADO.leituras) return null;
  return ESTADO.leituras.find(l => l.id === ESTADO.leitura_ativa_id) || ESTADO.leituras[0];
}

function renderizarTudo() {
  if (!ESTADO) return;
  const lt = getLeituraAtiva();

  const ocrBadge = document.getElementById("ocrBadge");
  ocrBadge.textContent = ESTADO.tesseract_ok ? "OCR: Tesseract Ativo" : "OCR: Windows Nativo";
  document.getElementById("statusBadge").textContent = "● " + (ESTADO.status_texto || "Parado");
  document.getElementById("btnProjetos").textContent = `Projetos Salvos (${(ESTADO.projetos_salvos || []).length})`;

  const tabsEl = document.getElementById("tabsContainer");
  tabsEl.innerHTML = "";
  (ESTADO.leituras || []).forEach(item => {
    const b = document.createElement("button");
    b.className = "tab-btn" + (item.id === ESTADO.leitura_ativa_id ? " active" : "");
    b.textContent = `${item.nome} [${item.tecla_inicio || "F2"}]`;
    b.onclick = async () => {
      ESTADO = await pywebview.api.selecionar_leitura(item.id);
      renderizarTudo();
    };
    tabsEl.appendChild(b);
  });
  const addBtn = document.createElement("button");
  addBtn.className = "btn";
  addBtn.textContent = "+ Nova Leitura";
  addBtn.onclick = async () => {
    ESTADO = await pywebview.api.nova_leitura();
    renderizarTudo();
  };
  tabsEl.appendChild(addBtn);

  const selJanela = document.getElementById("colJanela");
  const valAnterior = selJanela.value;
  selJanela.innerHTML = '<option value="0|">Detectar via WinSpy (Automático)</option>';
  (ESTADO.janelas || []).forEach(j => {
    const opt = document.createElement("option");
    opt.value = `${j.hwnd}|${j.titulo}`;
    opt.textContent = j.titulo;
    selJanela.appendChild(opt);
  });
  if (valAnterior) selJanela.value = valAnterior;

  if (!lt) return;
  document.getElementById("teclaInicio").value = lt.tecla_inicio || "F2";
  document.getElementById("teclaFim").value = lt.tecla_fim || "F3";

  const cols = lt.colunas || [];
  if (cols.length && !cols.some(c => c.id === COLUNA_SELECIONADA_ID)) {
    COLUNA_SELECIONADA_ID = cols[0].id;
  }
  document.getElementById("tituloColunas").textContent =
    `COLUNAS CONFIGURADAS & PRÉVIA DO RECORTE (${cols.length})`;

  const listaEl = document.getElementById("listaColunas");
  if (!cols.length) {
    listaEl.innerHTML = '<div class="empty-state">Nenhuma coluna marcada nesta leitura. Clique em "Marcar Área com WinSpy (AHK)" ao lado.</div>';
  } else {
    const grid = document.createElement("div");
    grid.className = "cols-grid";
    cols.forEach((c, idx) => {
      const card = document.createElement("div");
      card.className = "col-card" + (c.id === COLUNA_SELECIONADA_ID ? " selected" : "");
      card.onclick = () => { COLUNA_SELECIONADA_ID = c.id; renderizarTudo(); };

      card.innerHTML = `
        <div class="col-head">
          <strong>${idx + 1}. ${escapeHtml(c.nome)}</strong>
          <div style="display:flex; gap:4px;">
            <button class="btn" style="padding:3px 7px; font-size:11.5px;" onclick="event.stopPropagation(); relerColuna('${c.id}')">Ler Agora</button>
            <button class="btn" style="padding:3px 7px; font-size:11.5px;" onclick="event.stopPropagation(); removerColuna('${c.id}')">Remover</button>
          </div>
        </div>
        <div style="font-size:11.5px; color:var(--muted);">
          Janela: ${escapeHtml(c.janela_titulo || "Tela")} • ${c.w}×${c.h}px • <strong>${(c.valores || []).length} linha(s)</strong>
        </div>
        <div class="preview-box">
          ${c.preview_data_url ? `<img src="${c.preview_data_url}" />` : "Sem prévia"}
        </div>
        <div style="font-size:11.5px; color:var(--muted);">
          Tipo: <strong>${escapeHtml(c.tipo_dado)}</strong> ${c.mascara ? "• Máscara: <code>" + escapeHtml(c.mascara) + "</code>" : ""}
        </div>
      `;
      grid.appendChild(card);
    });
    listaEl.innerHTML = "";
    listaEl.appendChild(grid);
  }

  const maxLinhas = cols.reduce((m, c) => Math.max(m, (c.valores || []).length), 0);
  document.getElementById("tituloTabela").textContent =
    `DADOS EXTRAÍDOS — TABELA (${maxLinhas} LINHAS × ${cols.length} COLUNAS)`;

  const tabEl = document.getElementById("tabelaDados");
  if (!cols.length || maxLinhas === 0) {
    tabEl.innerHTML = '<div class="empty-state">Nenhuma linha extraída ainda.</div>';
  } else {
    let html = '<div class="table-wrap"><table><thead><tr><th style="width:44px;">#</th>';
    cols.forEach((c, idx) => {
      html += `<th>${idx + 1}. ${escapeHtml(c.nome)}</th>`;
    });
    html += "</tr></thead><tbody>";
    for (let r = 0; r < maxLinhas; r++) {
      html += `<tr><td style="color:var(--muted);">${r + 1}</td>`;
      cols.forEach(c => {
        const val = (c.valores && r < c.valores.length) ? c.valores[r] : "";
        html += `<td>${escapeHtml(val)}</td>`;
      });
      html += "</tr>";
    }
    html += "</tbody></table></div>";
    tabEl.innerHTML = html;
  }
}

async function marcarAreaWinSpy() {
  const nome = document.getElementById("colNome").value.trim();
  const janRaw = document.getElementById("colJanela").value || "0|";
  const sepIdx = janRaw.indexOf("|");
  const hwnd = parseInt(janRaw.slice(0, sepIdx) || "0", 10);
  const titulo = janRaw.slice(sepIdx + 1);
  const tipo = document.getElementById("colTipo").value;
  const mascara = document.getElementById("colMascara").value;
  const manter = document.getElementById("colManterSemPadrao").checked;

  const res = await pywebview.api.selecionar_com_ahk(nome, hwnd, titulo, tipo, mascara, manter);
  if (!res.ok) {
    if (!res.cancelado && res.erro) alert(res.erro);
    return;
  }
  document.getElementById("colNome").value = "";
  COLUNA_SELECIONADA_ID = res.coluna.id;
  await carregarEstado();
}

async function relerColuna(id) {
  await pywebview.api.atualizar_coluna(id, null, null, null, null, null, null, true);
  await carregarEstado();
}

async function removerColuna(id) {
  await pywebview.api.remover_coluna(id);
  await carregarEstado();
}

async function limparTodasColunas() {
  await pywebview.api.limpar_todas_colunas();
  await carregarEstado();
}

async function limparDados() {
  await pywebview.api.limpar_dados_extraidos();
  await carregarEstado();
}

async function lerAgora() {
  const res = await pywebview.api.ler_agora();
  if (!res.ok && res.erro) alert(res.erro);
  await carregarEstado();
}

async function atualizarJanelas() {
  ESTADO.janelas = await pywebview.api.listar_janelas();
  renderizarTudo();
}

async function focarJanelaSelecionada() {
  const janRaw = document.getElementById("colJanela").value || "0|";
  const sepIdx = janRaw.indexOf("|");
  const hwnd = parseInt(janRaw.slice(0, sepIdx) || "0", 10);
  const titulo = janRaw.slice(sepIdx + 1);
  await pywebview.api.focar_janela_alvo(hwnd, titulo);
}

async function salvarGatilhos() {
  const ini = document.getElementById("teclaInicio").value;
  const fim = document.getElementById("teclaFim").value;
  await pywebview.api.atualizar_gatilhos_leitura(ini, fim);
  await carregarEstado();
}

async function salvarProjeto() {
  const nome = prompt("Nome do projeto:", ESTADO.projeto_nome || "Leitura 1");
  if (!nome) return;
  const res = await pywebview.api.salvar_projeto(nome);
  if (res.ok) {
    alert("Projeto salvo em:\n" + res.arquivo);
    await carregarEstado();
  }
}

async function abrirProjetos() {
  const lista = ESTADO.projetos_salvos || [];
  document.getElementById("modalTitulo").textContent = "Projetos Salvos";
  const corpo = document.getElementById("modalCorpo");
  if (!lista.length) {
    corpo.innerHTML = "<p>Nenhum projeto salvo ainda.</p>";
  } else {
    corpo.innerHTML = lista.map(p =>
      `<div style="display:flex; justify-content:space-between; align-items:center; padding:8px 0; border-bottom:1px solid #eee;">
        <strong>${escapeHtml(p)}</strong>
        <button class="btn" onclick="carregarProjetoNome('${escapeHtml(p)}')">Abrir</button>
      </div>`
    ).join("");
  }
  document.getElementById("modalBg").style.display = "grid";
}

async function carregarProjetoNome(nome) {
  const res = await pywebview.api.carregar_projeto(nome);
  if (res.ok) {
    document.getElementById("modalBg").style.display = "none";
    await carregarEstado();
  }
}

async function exportarCsv() {
  const res = await pywebview.api.exportar_csv();
  if (res.ok) alert("CSV exportado para:\n" + res.arquivo);
}

async function mostrarScriptAhk() {
  const res = await pywebview.api.gerar_script_ahk_integracao();
  document.getElementById("modalTitulo").textContent = "Script AutoHotkey v2 de Integração";
  document.getElementById("modalCorpo").innerHTML = `<textarea readonly>${escapeHtml(res.script || "")}</textarea>`;
  document.getElementById("modalBg").style.display = "grid";
}

function copiarColunaSelecionada() {
  const lt = getLeituraAtiva();
  if (!lt) return;
  const col = (lt.colunas || []).find(c => c.id === COLUNA_SELECIONADA_ID) || (lt.colunas || [])[0];
  if (!col) return;
  navigator.clipboard.writeText((col.valores || []).join("\n"));
}

function copiarTabela() {
  const lt = getLeituraAtiva();
  if (!lt || !lt.colunas || !lt.colunas.length) return;
  const maxLinhas = lt.colunas.reduce((m, c) => Math.max(m, (c.valores || []).length), 0);
  const linhas = [];
  for (let r = 0; r < maxLinhas; r++) {
    linhas.push(lt.colunas.map(c => (c.valores && r < c.valores.length) ? c.valores[r] : "").join("\t"));
  }
  navigator.clipboard.writeText(linhas.join("\n"));
}

function fecharModal(ev) {
  if (ev.target.id === "modalBg") document.getElementById("modalBg").style.display = "none";
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

window.addEventListener("pywebviewready", carregarEstado);
</script>
</body>
</html>
"""


def iniciar_aplicacao() -> None:
    threading.Thread(target=instalar_tesseract_portatil_background, daemon=True).start()
    _RT.rebind_hotkeys()

    api = ExtTabApi()
    win = webview.create_window(
        title="ExtTab — Extrator de Tabelas",
        html=HTML_UI,
        js_api=api,
        width=1260,
        height=820,
        min_size=(960, 640),
    )
    _RT.window = win
    webview.start(debug=False)


if __name__ == "__main__":
    iniciar_aplicacao()
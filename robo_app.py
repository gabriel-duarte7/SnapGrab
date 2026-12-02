import base64
import csv
import ctypes
import ctypes.wintypes as wintypes
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from difflib import SequenceMatcher
from itertools import zip_longest
from pathlib import Path

# Ativa Per-Monitor DPI Awareness antes de criar janelas
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import cv2
import numpy as np
import pytesseract
import webview
from PIL import Image, ImageGrab

# ==============================================================================
# CAMINHOS E CONFIGURAÇÃO DO TESSERACT OCR + AUTOHOTKEY V2 / WINDOW SPY
# ==============================================================================

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

HTML_PATH = BASE_DIR / "index.html"
CONFIG_PATH = BASE_DIR / "exttab_config.json"
FALLBACK_CONFIG_DIR = Path(os.environ.get("LOCALAPPDATA", str(BASE_DIR))) / "ExtTab"
FALLBACK_CONFIG_PATH = FALLBACK_CONFIG_DIR / "exttab_config.json"
LEGACY_CONFIG_PATH = BASE_DIR / "config_robo.json"

ULTIMO_ERRO_OCR = ""
CURRENT_PID = os.getpid()


def _buscar_registro_installdir(subchaves: list[str]) -> str:
    roots = [winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER]
    for root in roots:
        for subkey in subchaves:
            try:
                with winreg.OpenKey(root, subkey) as k:
                    val, _ = winreg.QueryValueEx(k, "InstallDir")
                    if val:
                        return str(val)
            except Exception:
                continue
    return ""


def configurar_tesseract() -> str:
    reg_dir = _buscar_registro_installdir([
        r"SOFTWARE\Tesseract-OCR",
        r"SOFTWARE\WOW6432Node\Tesseract-OCR",
    ])
    candidatos = [
        shutil.which("tesseract"),
        str(Path(reg_dir) / "tesseract.exe") if reg_dir else "",
        str(BASE_DIR / "Tesseract-OCR" / "tesseract.exe"),
        str(BASE_DIR.parent / "Tesseract-OCR" / "tesseract.exe"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        r"C:\Tesseract-OCR\tesseract.exe",
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Tesseract-OCR" / "tesseract.exe"),
        str(Path(os.environ.get("USERPROFILE", "")) / "Tesseract-OCR" / "tesseract.exe"),
    ]

    for pasta in (BASE_DIR, Path(os.environ.get("LOCALAPPDATA", ""))):
        if pasta.exists():
            try:
                for p in pasta.glob("**/tesseract.exe"):
                    candidatos.append(str(p))
                    break
            except Exception:
                pass

    for caminho in candidatos:
        if caminho and Path(caminho).is_file():
            exe_path = Path(caminho).resolve()
            pytesseract.pytesseract.tesseract_cmd = str(exe_path)
            return str(exe_path)
    return ""


def configurar_autohotkey() -> tuple[str, str]:
    """Localiza o executável do AutoHotkey v2 e o WindowSpy.ahk."""
    reg_dir = _buscar_registro_installdir([
        r"SOFTWARE\AutoHotkey",
        r"SOFTWARE\WOW6432Node\AutoHotkey",
    ])
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    candidatos_exe = [
        shutil.which("AutoHotkey64"),
        shutil.which("AutoHotkey"),
        str(Path(reg_dir) / "v2" / "AutoHotkey64.exe") if reg_dir else "",
        str(Path(reg_dir) / "v2" / "AutoHotkey32.exe") if reg_dir else "",
        str(Path(reg_dir) / "AutoHotkey64.exe") if reg_dir else "",
        r"C:\Program Files\AutoHotkey\v2\AutoHotkey64.exe",
        r"C:\Program Files\AutoHotkey\v2\AutoHotkey32.exe",
        r"C:\Program Files\AutoHotkey\AutoHotkey64.exe",
        r"C:\Program Files\AutoHotkey\AutoHotkey.exe",
        str(local_app / "Programs" / "AutoHotkey" / "v2" / "AutoHotkey64.exe"),
        str(local_app / "Programs" / "AutoHotkey" / "AutoHotkey64.exe"),
        str(BASE_DIR / "AutoHotkey64.exe"),
    ]

    ahk_exe = ""
    for c in candidatos_exe:
        if c and Path(c).is_file():
            ahk_exe = str(Path(c).resolve())
            break

    candidatos_spy = [
        str(Path(ahk_exe).parent / "WindowSpy.ahk") if ahk_exe else "",
        str(Path(ahk_exe).parent.parent / "WindowSpy.ahk") if ahk_exe else "",
        str(Path(ahk_exe).parent.parent / "UX" / "WindowSpy.ahk") if ahk_exe else "",
        r"C:\Program Files\AutoHotkey\WindowSpy.ahk",
        r"C:\Program Files\AutoHotkey\UX\WindowSpy.ahk",
        str(local_app / "Programs" / "AutoHotkey" / "WindowSpy.ahk"),
        str(local_app / "Programs" / "AutoHotkey" / "UX" / "WindowSpy.ahk"),
    ]

    winspy_ahk = ""
    for s in candidatos_spy:
        if s and Path(s).is_file():
            winspy_ahk = str(Path(s).resolve())
            break

    return ahk_exe, winspy_ahk


TESS_CMD = configurar_tesseract()
AHK_EXE, WINSPY_AHK = configurar_autohotkey()


def obter_idioma_tesseract() -> str:
    if not TESS_CMD:
        return "eng"
    try:
        langs = set(pytesseract.get_languages(config=""))
        if "por" in langs and "eng" in langs:
            return "por+eng"
        if "por" in langs:
            return "por"
        if "eng" in langs:
            return "eng"
    except Exception:
        pass
    return "eng"


TESS_LANG = obter_idioma_tesseract()

# ==============================================================================
# WIN32 API (TIPADA PARA 64 BITS) — JANELAS, CLASSNN, CAPTURA E ROLAGEM
# ==============================================================================

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

SW_RESTORE = 9
PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_MOUSEWHEEL = 0x020A
WM_COMMAND = 0x0111

VK_PRIOR = 0x21   # PageUp
VK_NEXT = 0x22    # PageDown
VK_HOME = 0x24    # Home
VK_UP = 0x26      # Seta Cima
VK_DOWN = 0x28    # Seta Baixo
VK_ESCAPE = 0x1B

KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_WHEEL = 0x0800

AHK_CMD_PAUSE_V2 = 65403
AHK_CMD_PAUSE_V1 = 65306
MF_CHECKED = 0x0008

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL

user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
user32.EnumChildWindows.restype = wintypes.BOOL

user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL

user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL

user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL

user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int

user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int

user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int

user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL

user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.restype = wintypes.BOOL

user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.ClientToScreen.restype = wintypes.BOOL

user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND

user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL

user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.BringWindowToTop.restype = wintypes.BOOL

user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL

user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL

user32.GetWindowDC.argtypes = [wintypes.HWND]
user32.GetWindowDC.restype = wintypes.HDC

user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int

user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL

user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

user32.GetMenu.argtypes = [wintypes.HWND]
user32.GetMenu.restype = wintypes.HMENU

user32.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
user32.GetMenuState.restype = wintypes.UINT

user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT

user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC

gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL

gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP

gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ

gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL

gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
gdi32.BitBlt.restype = wintypes.BOOL

gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
]
gdi32.GetDIBits.restype = ctypes.c_int

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def _norm_hwnd(hwnd) -> int:
    if not hwnd:
        return 0
    return int(hwnd) & 0xFFFFFFFFFFFFFFFF


def obter_pid_janela(hwnd: int) -> int:
    h = _norm_hwnd(hwnd)
    if not h:
        return 0
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return int(pid.value)


def obter_titulo_janela(hwnd: int) -> str:
    h = _norm_hwnd(hwnd)
    if not h or not user32.IsWindow(h):
        return ""
    if obter_pid_janela(h) == CURRENT_PID:
        return ""
    length = user32.GetWindowTextLengthW(h)
    if length <= 0:
        return ""
    tam = min(512, length + 1)
    buf = ctypes.create_unicode_buffer(tam)
    user32.GetWindowTextW(h, buf, tam)
    return buf.value.strip()


def obter_classe_janela(hwnd: int) -> str:
    h = _norm_hwnd(hwnd)
    if not h or not user32.IsWindow(h):
        return ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, buf, 256)
    return buf.value.strip()


def obter_rect_janela(hwnd: int) -> tuple[int, int, int, int] | None:
    h = _norm_hwnd(hwnd)
    if not h or not user32.IsWindow(h):
        return None
    rect = RECT()
    if user32.GetWindowRect(h, ctypes.byref(rect)):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return None


def obter_rect_cliente_tela(hwnd: int) -> tuple[int, int, int, int] | None:
    """Retorna (left, top, right, bottom) da área Client da janela em coordenadas de tela."""
    h = _norm_hwnd(hwnd)
    if not h or not user32.IsWindow(h):
        return None
    rc = RECT()
    if not user32.GetClientRect(h, ctypes.byref(rc)):
        return None
    pt_tl = POINT(rc.left, rc.top)
    pt_br = POINT(rc.right, rc.bottom)
    if not user32.ClientToScreen(h, ctypes.byref(pt_tl)):
        return None
    if not user32.ClientToScreen(h, ctypes.byref(pt_br)):
        return None
    return (pt_tl.x, pt_tl.y, pt_br.x, pt_br.y)


def listar_janelas_abertas(ignorar_titulo: str = "ExtTab") -> list[dict]:
    vistas: dict[int, str] = {}
    ignorar_l = (ignorar_titulo or "").lower()
    ignorar_sistema = {
        "program manager",
        "settings",
        "configurações",
        "windows input experience",
        "experiência de entrada do windows",
        "microsoft text input application",
    }

    @WNDENUMPROC
    def enum_top_cb(hwnd, _lparam):
        h = _norm_hwnd(hwnd)
        if not h or h in vistas:
            return True
        if obter_pid_janela(h) == CURRENT_PID:
            return True
        if not user32.IsWindowVisible(h):
            return True
        titulo = obter_titulo_janela(h)
        if not titulo:
            return True
        t_low = titulo.lower()
        if t_low in ignorar_sistema or (ignorar_l and ignorar_l in t_low):
            return True
        rect = obter_rect_janela(h)
        if not rect or (rect[2] - rect[0]) < 30 or (rect[3] - rect[1]) < 30:
            return True
        vistas[h] = titulo
        return True

    user32.EnumWindows(enum_top_cb, 0)
    janelas = [{"hwnd": h, "titulo": t} for h, t in vistas.items()]
    janelas.sort(key=lambda x: x["titulo"].lower())
    return janelas


def resolver_hwnd(hwnd: int, titulo: str = "", ahk_class: str = "") -> int:
    """Valida o HWND salvo ou reencontra a janela pelo título/classe sem ativá-la."""
    h = _norm_hwnd(hwnd)
    if h and user32.IsWindow(h) and obter_pid_janela(h) != CURRENT_PID:
        return h
    titulo_limpo = (titulo or "").strip().lower()
    if not titulo_limpo:
        return 0

    for j in listar_janelas_abertas("ExtTab"):
        t = j["titulo"].lower()
        if t == titulo_limpo or titulo_limpo in t or t in titulo_limpo:
            if not ahk_class or obter_classe_janela(j["hwnd"]) == ahk_class:
                return j["hwnd"]

    for j in listar_janelas_abertas("ExtTab"):
        t = j["titulo"].lower()
        if t == titulo_limpo or titulo_limpo in t or t in titulo_limpo:
            return j["hwnd"]
    return 0


def resolver_controle_filho(hwnd: int, area: dict) -> int:
    """Resolve o HWND do controle filho (ClassNN) detectado pelo WinSpy para leitura/rolagem em 2º plano."""
    ctrl_hwnd = _norm_hwnd(area.get("ctrlHwnd"))
    if ctrl_hwnd and user32.IsWindow(ctrl_hwnd) and obter_pid_janela(ctrl_hwnd) != CURRENT_PID:
        return ctrl_hwnd

    h = _norm_hwnd(hwnd)
    if not h or not user32.IsWindow(h):
        return 0

    class_nn = (area.get("classNN") or "").strip()
    if class_nn:
        m = re.match(r"^(.+?)(\d+)$", class_nn)
        base_cls = m.group(1) if m else class_nn
        indice_alvo = int(m.group(2)) if m else 1
        encontrados: list[int] = []

        @WNDENUMPROC
        def enum_ctrl_cb(ch, _lparam):
            c = _norm_hwnd(ch)
            if c and obter_classe_janela(c) == base_cls:
                encontrados.append(c)
            return True

        try:
            user32.EnumChildWindows(h, enum_ctrl_cb, 0)
        except Exception:
            pass

        if 1 <= indice_alvo <= len(encontrados):
            return encontrados[indice_alvo - 1]
        if encontrados:
            return encontrados[0]

    abs_l, abs_t, abs_r, abs_b = calcular_bbox_area(h, area)
    cx = (abs_l + abs_r) // 2
    cy = (abs_t + abs_b) // 2
    melhor_ctrl = h
    menor_area = 10**15

    @WNDENUMPROC
    def enum_pt_cb(ch, _lparam):
        nonlocal melhor_ctrl, menor_area
        c = _norm_hwnd(ch)
        if not c or not user32.IsWindowVisible(c):
            return True
        rc = obter_rect_janela(c)
        if rc and rc[0] <= cx <= rc[2] and rc[1] <= cy <= rc[3]:
            a = (rc[2] - rc[0]) * (rc[3] - rc[1])
            if 0 < a < menor_area:
                menor_area = a
                melhor_ctrl = c
        return True

    try:
        user32.EnumChildWindows(h, enum_pt_cb, 0)
    except Exception:
        pass

    return melhor_ctrl


def listar_scripts_ahk_ativos() -> list[dict]:
    scripts = []

    @WNDENUMPROC
    def enum_cb(hwnd, _lparam):
        h = _norm_hwnd(hwnd)
        if not h or obter_pid_janela(h) == CURRENT_PID:
            return True
        classe = obter_classe_janela(h)
        titulo = obter_titulo_janela(h)
        if classe == "AutoHotkey" or (titulo and ".ahk" in titulo.lower()):
            nome_limpo = re.sub(r"\s*-\s*AutoHotkey.*$", "", titulo, flags=re.IGNORECASE).strip()
            scripts.append({
                "hwnd": h,
                "titulo": nome_limpo or titulo or f"AHK #{h}",
                "tituloCompleto": titulo,
            })
        return True

    user32.EnumWindows(enum_cb, 0)
    return scripts


def _script_ahk_esta_pausado(hwnd: int) -> bool:
    h = _norm_hwnd(hwnd)
    hmenu = user32.GetMenu(h)
    if not hmenu:
        return False
    for cmd in (AHK_CMD_PAUSE_V2, AHK_CMD_PAUSE_V1):
        state = user32.GetMenuState(hmenu, cmd, 0)
        if state != 0xFFFFFFFF and (state & MF_CHECKED):
            return True
    return False


def pausar_scripts_ahk(alvo: str) -> list[int]:
    if not alvo or alvo == "none":
        return []
    pausados = []
    for s in listar_scripts_ahk_ativos():
        hwnd = _norm_hwnd(s["hwnd"])
        if alvo != "todos" and alvo.lower() not in s["titulo"].lower() and alvo.lower() not in s["tituloCompleto"].lower():
            continue
        if not _script_ahk_esta_pausado(hwnd):
            user32.PostMessageW(hwnd, WM_COMMAND, AHK_CMD_PAUSE_V2, 0)
            pausados.append(hwnd)
    if pausados:
        time.sleep(0.12)
    return pausados


def despausar_scripts_ahk(hwnds: list[int]) -> None:
    for hwnd in hwnds:
        h = _norm_hwnd(hwnd)
        if h and user32.IsWindow(h) and _script_ahk_esta_pausado(h):
            user32.PostMessageW(h, WM_COMMAND, AHK_CMD_PAUSE_V2, 0)


def focar_janela(hwnd: int) -> bool:
    """Usado apenas quando o modo 'Alternar Foco' está selecionado ou ao clicar no botão 'Focar'."""
    h = _norm_hwnd(hwnd)
    if not h or not user32.IsWindow(h):
        return False
    if not user32.IsIconic(h) and _norm_hwnd(user32.GetForegroundWindow()) == h:
        return True

    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
        time.sleep(0.15)

    fg = _norm_hwnd(user32.GetForegroundWindow())
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(h, None)

    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        user32.BringWindowToTop(h)
        user32.SetForegroundWindow(h)
    finally:
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)

    time.sleep(0.16)
    return True


def calcular_bbox_area(hwnd: int, area: dict) -> tuple[int, int, int, int]:
    """Calcula coordenadas absolutas na tela priorizando Client (WinSpy), depois Window, depois Screen."""
    h = _norm_hwnd(hwnd)
    left = int(area.get("left", 0))
    top = int(area.get("top", 0))
    right = int(area.get("right", 0))
    bottom = int(area.get("bottom", 0))

    if h and user32.IsWindow(h) and not user32.IsIconic(h):
        if area.get("clientLeft") is not None:
            cli_rect = obter_rect_cliente_tela(h)
            if cli_rect:
                return (
                    cli_rect[0] + int(area["clientLeft"]),
                    cli_rect[1] + int(area["clientTop"]),
                    cli_rect[0] + int(area["clientRight"]),
                    cli_rect[1] + int(area["clientBottom"]),
                )

        if area.get("relLeft") is not None:
            win_rect = obter_rect_janela(h)
            if win_rect:
                return (
                    win_rect[0] + int(area["relLeft"]),
                    win_rect[1] + int(area["relTop"]),
                    win_rect[0] + int(area["relRight"]),
                    win_rect[1] + int(area["relBottom"]),
                )

    return (left, top, right, bottom)


def capturar_janela_segundo_plano(hwnd: int) -> Image.Image | None:
    """Captura uma janela ou controle (ClassNN) via PrintWindow sem roubar foco."""
    h_win = _norm_hwnd(hwnd)
    rect = obter_rect_janela(h_win)
    if not rect:
        return None
    w = rect[2] - rect[0]
    h = rect[3] - rect[1]
    if w <= 0 or h <= 0:
        return None

    hwnd_dc = user32.GetWindowDC(h_win)
    if not hwnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old_bmp = gdi32.SelectObject(mem_dc, bmp)

    try:
        for flag in (PW_RENDERFULLCONTENT, 0):
            ok = user32.PrintWindow(h_win, mem_dc, flag)
            if not ok:
                continue

            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0

            buf = ctypes.create_string_buffer(w * h * 4)
            gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
            img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")

            arr = np.array(img)
            if np.max(arr) > 0 and np.std(arr) >= 1.5:
                return img
        return None
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(h_win, hwnd_dc)


def capturar_dc_segundo_plano(hwnd: int, abs_l: int, abs_t: int, abs_r: int, abs_b: int) -> Image.Image | None:
    """Captura região via GetWindowDC + BitBlt sem ativar a janela."""
    h_win = _norm_hwnd(hwnd)
    rect = obter_rect_janela(h_win)
    if not rect:
        return None
    rl = max(0, abs_l - rect[0])
    rt = max(0, abs_t - rect[1])
    rr = min(rect[2] - rect[0], abs_r - rect[0])
    rb = min(rect[3] - rect[1], abs_b - rect[1])
    w = rr - rl
    h = rb - rt
    if w <= 0 or h <= 0:
        return None

    hwnd_dc = user32.GetWindowDC(h_win)
    if not hwnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old_bmp = gdi32.SelectObject(mem_dc, bmp)

    try:
        gdi32.BitBlt(mem_dc, 0, 0, w, h, hwnd_dc, rl, rt, SRCCOPY)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
        arr = np.array(img)
        if np.max(arr) > 0 and np.std(arr) >= 1.5:
            return img
        return None
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(h_win, hwnd_dc)


def capturar_regiao_area(area: dict, modo_captura: str = "segundo_plano") -> Image.Image | None:
    hwnd = resolver_hwnd(area.get("hwnd", 0), area.get("winTitulo", ""), area.get("ahkClass", ""))
    abs_l, abs_t, abs_r, abs_b = calcular_bbox_area(hwnd, area)

    if hwnd and user32.IsWindow(hwnd) and not user32.IsIconic(hwnd):
        if modo_captura == "foco":
            focar_janela(hwnd)
            if abs_r > abs_l and abs_b > abs_t:
                return ImageGrab.grab(bbox=(abs_l, abs_t, abs_r, abs_b), all_screens=True)

        win_rect = obter_rect_janela(hwnd)
        img_win = capturar_janela_segundo_plano(hwnd)
        if img_win is not None and win_rect:
            rl = max(0, abs_l - win_rect[0])
            rt = max(0, abs_t - win_rect[1])
            rr = min(img_win.width, abs_r - win_rect[0])
            rb = min(img_win.height, abs_b - win_rect[1])
            if rr > rl and rb > rt:
                rec = img_win.crop((rl, rt, rr, rb))
                if np.std(np.array(rec)) >= 1.5:
                    return rec

        ctrl_hwnd = resolver_controle_filho(hwnd, area)
        if ctrl_hwnd and ctrl_hwnd != hwnd:
            ctrl_rect = obter_rect_janela(ctrl_hwnd)
            img_ctrl = capturar_janela_segundo_plano(ctrl_hwnd)
            if img_ctrl is not None and ctrl_rect:
                rl = max(0, abs_l - ctrl_rect[0])
                rt = max(0, abs_t - ctrl_rect[1])
                rr = min(img_ctrl.width, abs_r - ctrl_rect[0])
                rb = min(img_ctrl.height, abs_b - ctrl_rect[1])
                if rr > rl and rb > rt:
                    rec = img_ctrl.crop((rl, rt, rr, rb))
                    if np.std(np.array(rec)) >= 1.5:
                        return rec

        if abs_r > abs_l and abs_b > abs_t:
            img_dc = capturar_dc_segundo_plano(ctrl_hwnd or hwnd, abs_l, abs_t, abs_r, abs_b)
            if img_dc is not None:
                return img_dc

    if abs_r > abs_l and abs_b > abs_t:
        return ImageGrab.grab(bbox=(abs_l, abs_t, abs_r, abs_b), all_screens=True)
    return None


def imagem_para_base64(img: Image.Image) -> str:
    """Preserva a altura completa da coluna para leitura nítida na prévia do cartão."""
    copia = img.copy()
    if copia.width > 460 or copia.height > 1500:
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        copia.thumbnail((460, 1500), resample)
    buf = io.BytesIO()
    copia.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _lparam_tecla(vk: int, key_up: bool = False) -> int:
    scan = user32.MapVirtualKeyW(vk, 0) & 0xFF
    lparam = 1 | (scan << 16)
    if vk in (VK_NEXT, VK_PRIOR, VK_HOME, VK_UP, VK_DOWN):
        lparam |= (1 << 24)
    if key_up:
        lparam |= (1 << 30) | (1 << 31)
    return lparam


def _enviar_tecla_vk(vk: int, ctrl: bool = False, alt: bool = False, shift: bool = False) -> None:
    if ctrl:
        user32.keybd_event(0x11, 0, 0, 0)
    if alt:
        user32.keybd_event(0x12, 0, 0, 0)
    if shift:
        user32.keybd_event(0x10, 0, 0, 0)

    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)

    if shift:
        user32.keybd_event(0x10, 0, KEYEVENTF_KEYUP, 0)
    if alt:
        user32.keybd_event(0x12, 0, KEYEVENTF_KEYUP, 0)
    if ctrl:
        user32.keybd_event(0x11, 0, KEYEVENTF_KEYUP, 0)


def disparar_atalho_teclado(tecla_str: str) -> None:
    if not tecla_str or tecla_str == "none":
        return
    partes = [p.strip().upper() for p in tecla_str.split("+")]
    ctrl = "CTRL" in partes
    alt = "ALT" in partes
    shift = "SHIFT" in partes
    principal = partes[-1]

    mapa_vks = {
        "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73,
        "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77,
        "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
        "ENTER": 0x0D, "TAB": 0x09, "SPACE": 0x20,
    }
    vk = mapa_vks.get(principal)
    if not vk and len(principal) == 1:
        vk = ord(principal)
    if vk:
        _enviar_tecla_vk(vk, ctrl=ctrl, alt=alt, shift=shift)


def rolar_tabela(area: dict, acao: str, modo_captura: str, direcao: str = "baixo") -> None:
    if acao == "none":
        return
    hwnd = resolver_hwnd(area.get("hwnd", 0), area.get("winTitulo", ""), area.get("ahkClass", ""))
    abs_l, abs_t, abs_r, abs_b = calcular_bbox_area(hwnd, area)
    cx = int((abs_l + abs_r) // 2)
    cy = int((abs_t + abs_b) // 2)

    if modo_captura == "foco":
        if hwnd:
            focar_janela(hwnd)
        if acao == "pagedown":
            _enviar_tecla_vk(VK_NEXT if direcao == "baixo" else VK_PRIOR)
        elif acao == "down":
            _enviar_tecla_vk(VK_DOWN if direcao == "baixo" else VK_HOME)
        elif acao == "scroll":
            user32.SetCursorPos(cx, cy)
            delta = -360 if direcao == "baixo" else 1800
            user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
        return

    alvo_ctrl = resolver_controle_filho(hwnd, area) if hwnd else 0
    destinos = []
    if alvo_ctrl and user32.IsWindow(alvo_ctrl):
        destinos.append(alvo_ctrl)
    if hwnd and user32.IsWindow(hwnd) and hwnd not in destinos:
        destinos.append(hwnd)

    for dest in destinos:
        if acao == "pagedown":
            vk = VK_NEXT if direcao == "baixo" else VK_PRIOR
            user32.PostMessageW(dest, WM_KEYDOWN, vk, _lparam_tecla(vk, False))
            user32.PostMessageW(dest, WM_KEYUP, vk, _lparam_tecla(vk, True))
        elif acao == "down":
            vk = VK_DOWN if direcao == "baixo" else VK_HOME
            user32.PostMessageW(dest, WM_KEYDOWN, vk, _lparam_tecla(vk, False))
            user32.PostMessageW(dest, WM_KEYUP, vk, _lparam_tecla(vk, True))
        elif acao == "scroll":
            delta = -360 if direcao == "baixo" else 1800
            wparam = (delta & 0xFFFF) << 16
            lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            user32.PostMessageW(dest, WM_MOUSEWHEEL, wparam, lparam)


# ==============================================================================
# SELEÇÃO DE ÁREA VIA WINDOW SPY DO AUTOHOTKEY V2 (SEM ROUBAR FOCO)
# ==============================================================================

def _selecionar_com_winspy_ahk() -> dict | None:
    """Executa script AHK v2 no estilo Window Spy (No-Activate) que detecta HWND, ClassNN e Client/Window/Screen."""
    if not AHK_EXE or not Path(AHK_EXE).is_file():
        return None

    tmp_ahk = None
    tmp_json = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf_out:
            tmp_json = tf_out.name
        with tempfile.NamedTemporaryFile(suffix=".ahk", mode="w", encoding="utf-8-sig", delete=False) as tf_script:
            tmp_ahk = tf_script.name
            script_code = r"""#Requires AutoHotkey v2.0
#SingleInstance Force
DllCall("SetThreadDpiAwarenessContext", "ptr", -4, "ptr")
CoordMode "Mouse", "Screen"

outFile := A_Args[1]
arrastando := false
x1 := 0, y1 := 0, x2 := 0, y2 := 0
selWinHwnd := 0, selCtrlHwnd := 0, selClassNN := "", selWinTitle := "", selAhkClass := ""

vLeft := SysGet(76)
vTop := SysGet(77)
vRight := vLeft + SysGet(78)
vBottom := vTop + SysGet(79)

hud := Gui("+AlwaysOnTop -Caption +ToolWindow +E0x08000000 +E0x20")
hud.BackColor := "1C1615"
hud.SetFont("s9 cFFFFFF", "Consolas")
txtHud := hud.Add("Text", "x10 y8 w375 h108", "WinSpy AHK: Passe o mouse e arraste sobre a coluna`nESC para cancelar")
WinSetTransparent(235, hud)

box := Gui("+AlwaysOnTop -Caption +ToolWindow +E0x08000000 +E0x20")
box.BackColor := "EA6320"
WinSetTransparent(85, box)

SetTimer(AtualizarWinSpy, 30)

AtualizarWinSpy() {
    global arrastando, x1, y1, x2, y2, hud, txtHud, box, vLeft, vTop, vRight, vBottom
    MouseGetPos(&mx, &my, &wHwnd, &cHwnd, 2)

    wTitle := ""
    wClass := ""
    cClass := ""
    wx := 0, wy := 0, cx := 0, cy := 0

    if (wHwnd) {
        try wTitle := WinGetTitle("ahk_id " wHwnd)
        try wClass := WinGetClass("ahk_id " wHwnd)
        try WinGetPos(&wx, &wy, , , "ahk_id " wHwnd)
        try WinGetClientPos(&cx, &cy, , , "ahk_id " wHwnd)
        if !IsSet(wx)
            wx := 0
        if !IsSet(wy)
            wy := 0
        if !IsSet(cx)
            cx := wx
        if !IsSet(cy)
            cy := wy
    }
    if (cHwnd && cHwnd != wHwnd) {
        try cClass := ControlGetClassNN(cHwnd)
    }

    if (StrLen(wTitle) > 38)
        wTitle := SubStr(wTitle, 1, 38) "..."

    if (arrastando) {
        x2 := mx
        y2 := my
        bx := Min(x1, x2)
        by := Min(y1, y2)
        bw := Max(2, Abs(x2 - x1))
        bh := Max(2, Abs(y2 - y1))
        box.Show("NA x" bx " y" by " w" bw " h" bh)
        info := "WinSpy AHK [Arrastando — solte para confirmar]`n"
              . "Janela: " wTitle " (" wClass ")`n"
              . "ClassNN: " (cClass != "" ? cClass : "Janela principal") " | HWND: " (cHwnd ? cHwnd : wHwnd) "`n"
              . "Client: " (bx - cx) ", " (by - cy) " | Screen: " bx ", " by "`n"
              . "Tamanho: " bw " x " bh " px"
    } else {
        info := "WinSpy AHK [Arraste na coluna | ESC cancela]`n"
              . "Janela: " wTitle " (" wClass ")`n"
              . "ClassNN: " (cClass != "" ? cClass : "Janela principal") " | HWND: " (cHwnd ? cHwnd : wHwnd) "`n"
              . "Screen: " mx ", " my " | Win: " (mx - wx) ", " (my - wy) "`n"
              . "Client: " (mx - cx) ", " (my - cy)
    }

    txtHud.Value := info
    hx := mx + 18
    hy := my + 18
    if (hx + 395 > vRight)
        hx := mx - 410
    if (hy + 125 > vBottom)
        hy := my - 135
    if (hx < vLeft)
        hx := vLeft + 8
    if (hy < vTop)
        hy := vTop + 8
    hud.Show("NA x" hx " y" hy " w395 h122")
}

*LButton:: {
    global arrastando, x1, y1, x2, y2, selWinHwnd, selCtrlHwnd, selClassNN, selWinTitle, selAhkClass
    MouseGetPos(&mx, &my, &wHwnd, &cHwnd, 2)
    arrastando := true
    x1 := mx
    y1 := my
    x2 := mx
    y2 := my
    selWinHwnd := wHwnd
    selCtrlHwnd := cHwnd
    selClassNN := ""
    selWinTitle := ""
    selAhkClass := ""
    if (wHwnd) {
        try selWinTitle := WinGetTitle("ahk_id " wHwnd)
        try selAhkClass := WinGetClass("ahk_id " wHwnd)
    }
    if (cHwnd && cHwnd != wHwnd) {
        try selClassNN := ControlGetClassNN(cHwnd)
    }
}

*LButton Up:: {
    global arrastando, x1, y1, x2, y2, selWinHwnd, selCtrlHwnd, selClassNN, selWinTitle, selAhkClass, outFile
    if (!arrastando)
        return
    arrastando := false
    MouseGetPos(&x2, &y2)
    SetTimer(AtualizarWinSpy, 0)

    bx1 := Min(x1, x2)
    by1 := Min(y1, y2)
    bx2 := Max(x1, x2)
    by2 := Max(y1, y2)

    wx := 0, wy := 0, cx := 0, cy := 0
    if (selWinHwnd) {
        try WinGetPos(&wx, &wy, , , "ahk_id " selWinHwnd)
        try WinGetClientPos(&cx, &cy, , , "ahk_id " selWinHwnd)
        if (selWinTitle = "")
            try selWinTitle := WinGetTitle("ahk_id " selWinHwnd)
        if (selAhkClass = "")
            try selAhkClass := WinGetClass("ahk_id " selWinHwnd)
    }

    EscJson(s) {
        s := StrReplace(s, "\", "\\")
        s := StrReplace(s, '"', '\"')
        s := StrReplace(s, "`r", "")
        s := StrReplace(s, "`n", " ")
        return s
    }

    json := '{'
          . '"ok":' ((bx2 - bx1 >= 4 && by2 - by1 >= 4) ? "true" : "false") ','
          . '"hwnd":' (selWinHwnd ? selWinHwnd : 0) ','
          . '"ctrlHwnd":' (selCtrlHwnd ? selCtrlHwnd : 0) ','
          . '"classNN":"' EscJson(selClassNN) '",'
          . '"ahkClass":"' EscJson(selAhkClass) '",'
          . '"winTitulo":"' EscJson(selWinTitle) '",'
          . '"left":' bx1 ','
          . '"top":' by1 ','
          . '"right":' bx2 ','
          . '"bottom":' by2 ','
          . '"relLeft":' (bx1 - wx) ','
          . '"relTop":' (by1 - wy) ','
          . '"relRight":' (bx2 - wx) ','
          . '"relBottom":' (by2 - wy) ','
          . '"clientLeft":' (bx1 - cx) ','
          . '"clientTop":' (by1 - cy) ','
          . '"clientRight":' (bx2 - cx) ','
          . '"clientBottom":' (by2 - cy)
          . '}'

    try FileDelete(outFile)
    FileAppend(json, outFile, "UTF-8-RAW")
    ExitApp()
}

*Esc:: {
    global outFile
    SetTimer(AtualizarWinSpy, 0)
    try FileDelete(outFile)
    FileAppend('{"ok":false}', outFile, "UTF-8-RAW")
    ExitApp()
}
"""
            tf_script.write(script_code)

        subprocess.run([AHK_EXE, tmp_ahk, tmp_json], timeout=120)
        if tmp_json and os.path.exists(tmp_json):
            raw = Path(tmp_json).read_text(encoding="utf-8-sig").strip()
            if raw:
                return json.loads(raw)
    except Exception:
        return None
    finally:
        for p in (tmp_ahk, tmp_json):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
    return None


# ==============================================================================
# MOTOR DE OCR LINHA A LINHA (LIMPEZA DE GRADE + RECORTE JUSTO POR LINHA)
# ==============================================================================

_PARA_LETRA = {"0": "O", "1": "I", "2": "Z", "4": "A", "5": "S", "6": "G", "7": "T", "8": "B"}
_PARA_NUMERO = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2", "A": "4", "S": "5", "G": "6", "T": "7", "B": "8"}


def _limpar_grade_coluna(img_pil: Image.Image) -> np.ndarray:
    """Remove fundo zebrado/cabeçalho e apaga completamente linhas horizontais e verticais da grade."""
    rgb = np.array(img_pil.convert("RGB"))
    cinza = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    h, w = cinza.shape

    norm = np.full((h, w), 255.0, dtype=np.float32)
    for y in range(h):
        linha = cinza[y]
        fundo = float(np.percentile(linha, 80))
        if fundo < 135.0:
            fundo_esc = float(np.percentile(linha, 20))
            diff = np.maximum(0.0, linha - fundo_esc)
            norm[y] = np.clip(255.0 - diff * 2.3, 0.0, 255.0)
        else:
            diff = np.maximum(0.0, fundo - linha)
            norm[y] = np.clip(255.0 - diff * 2.2, 0.0, 255.0)

    res = norm.astype(np.uint8)
    ink = (res < 190).astype(np.uint8) * 255

    # Remove linhas horizontais da grade (qualquer traço >= 35% da largura da coluna)
    min_w = max(12, int(w * 0.35))
    if w >= min_w:
        h_close = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 1)))
        h_lines = cv2.morphologyEx(h_close, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (min_w, 1)))
        h_lines = cv2.dilate(h_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3)), iterations=1)
        res[h_lines > 0] = 255

    # Remove linhas verticais da grade (qualquer traço >= 24px de altura)
    if h >= 24:
        v_close = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 5)))
        v_lines = cv2.morphologyEx(v_close, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 24)))
        v_lines = cv2.dilate(v_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)), iterations=1)
        res[v_lines > 0] = 255

    # Remove ruídos minúsculos (1 a 3 pixels) preservando acentos e pontos decimais
    _, bin_inv = cv2.threshold(res, 195, 255, cv2.THRESH_BINARY_INV)
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(bin_inv, connectivity=8)
    for lbl in range(1, num_labels):
        cw = stats[lbl, cv2.CC_STAT_WIDTH]
        ch = stats[lbl, cv2.CC_STAT_HEIGHT]
        area = stats[lbl, cv2.CC_STAT_AREA]
        if area <= 2 or (cw >= min_w and ch <= 3) or (ch >= 24 and cw <= 3):
            res[labels == lbl] = 255

    return res


def _preparar_coluna_para_ocr(img_pil: Image.Image, escala: float = 3.5) -> tuple[Image.Image, Image.Image]:
    limpa = _limpar_grade_coluna(img_pil)
    ampliada = cv2.resize(limpa, None, fx=escala, fy=escala, interpolation=cv2.INTER_CUBIC)
    suave = cv2.GaussianBlur(ampliada, (0, 0), 1.0)
    nitida = cv2.addWeighted(ampliada, 1.45, suave, -0.45, 0)

    _, binaria = cv2.threshold(nitida, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    cinza_borda = cv2.copyMakeBorder(nitida, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    bin_borda = cv2.copyMakeBorder(binaria, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    return Image.fromarray(cinza_borda).convert("RGB"), Image.fromarray(bin_borda).convert("RGB")


def _ocr_nativo_windows(img_pil: Image.Image) -> str:
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = tf.name
        img_pil.convert("RGBA").save(tmp_path, format="PNG")

        ps_script = f"""
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        Add-Type -AssemblyName System.Runtime.WindowsRuntime
        $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
        $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
        $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]
        $null = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics, ContentType = WindowsRuntime]
        $null = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Graphics, ContentType = WindowsRuntime]
        $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]

        Function Await($WinRtTask, $ResultType) {{
            $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
                $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
            }})[0]
            $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
            $netTask = $asTask.Invoke($null, @($WinRtTask))
            $netTask.Wait(-1) | Out-Null
            return $netTask.Result
        }}

        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{tmp_path.replace("'", "''")}')) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        if ($bitmap.BitmapPixelFormat -ne [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8) {{
            $bitmap = [Windows.Graphics.Imaging.SoftwareBitmap]::Convert(
                $bitmap,
                [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
                [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied
            )
        }}
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
        if ($null -eq $engine) {{
            $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
            if ($langs.Count -gt 0) {{
                $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langs[0])
            }}
        }}
        if ($null -ne $engine) {{
            $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            $ordenadas = $result.Lines | Sort-Object {{
                if ($_.Words.Count -gt 0) {{ $_.Words[0].BoundingRect.Y }} else {{ 0 }}
            }}
            foreach ($line in $ordenadas) {{
                Write-Output $line.Text
            }}
        }}
        """
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=14,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception:
        pass
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
    return ""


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


def extrair_linhas_ocr(img_pil: Image.Image, tipo_leitura: str = "padrao") -> list[str]:
    global ULTIMO_ERRO_OCR
    ULTIMO_ERRO_OCR = ""

    img_cinza, img_bin = _preparar_coluna_para_ocr(img_pil, escala=3.5)

    whitelist = ""
    if tipo_leitura == "numero":
        whitelist = " -c tessedit_char_whitelist=0123456789.,-"
    elif tipo_leitura == "placa":
        whitelist = " -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"

    flags = "--oem 3 -c textord_noise_rejwords=0 -c textord_noise_rejrows=0"
    texto_bruto = ""
    erro_tess = ""

    if TESS_CMD:
        for img_var in (img_cinza, img_bin):
            for psm in ("6", "4", "11"):
                try:
                    cfg = f"{flags} --psm {psm}{whitelist}"
                    out = pytesseract.image_to_string(img_var, lang=TESS_LANG, config=cfg)
                    erro_tess = ""
                    if out and out.strip():
                        linhas_cand = [l.strip() for l in out.splitlines() if l.strip()]
                        if tipo_leitura == "numero":
                            linhas_cand = [l for l in linhas_cand if re.search(r"\d", l)]
                        if linhas_cand:
                            texto_bruto = "\n".join(linhas_cand)
                            break
                except Exception as exc:
                    erro_tess = str(exc).splitlines()[0] if str(exc) else "Falha ao executar Tesseract"
            if texto_bruto:
                break

    if not texto_bruto:
        win_out = _ocr_nativo_windows(img_cinza)
        if win_out and win_out.strip():
            texto_bruto = win_out
            erro_tess = ""

    if erro_tess and not texto_bruto:
        ULTIMO_ERRO_OCR = f"Aviso OCR: {erro_tess}"

    linhas_limpas: list[str] = []
    for raw in (texto_bruto or "").splitlines():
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


# ==============================================================================
# MÁSCARAS DE EXTRAÇÃO / EXCLUSÃO DE TEXTO
# ==============================================================================

def _compilar_mascara_regex(mascara_raw: str) -> re.Pattern | None:
    if not mascara_raw or not mascara_raw.strip():
        return None
    padrao = mascara_raw.split(";", 1)[1].strip() if ";" in mascara_raw else mascara_raw.strip()
    if not padrao:
        return None

    partes_rx = []
    i = 0
    while i < len(padrao):
        ch = padrao[i]
        if ch in ("X", "x"):
            partes_rx.append("(.+?)")
            i += 1
        elif ch == "@":
            partes_rx.append("[A-Za-z0-9]")
            i += 1
        elif ch == "#":
            partes_rx.append("[0-9]")
            i += 1
        elif ch == "$":
            partes_rx.append("[A-Za-zÀ-ÿ]")
            i += 1
        elif ch.isspace():
            prev_ch = padrao[i - 1] if i > 0 else ""
            while i < len(padrao) and padrao[i].isspace():
                i += 1
            next_ch = padrao[i] if i < len(padrao) else ""
            if prev_ch in ("@", "#", "$") and next_ch in ("@", "#", "$"):
                partes_rx.append(r"[\s\-]+")
            else:
                partes_rx.append(r"\s+")
        else:
            partes_rx.append(re.escape(ch))
            i += 1

    try:
        return re.compile("^" + "".join(partes_rx) + "$", re.IGNORECASE)
    except re.error:
        return None


def aplicar_mascara_linhas(linhas: list[str], filtro: str, manter_sem_padrao: bool = True) -> list[str]:
    if not linhas:
        return []
    filtro_limpo = (filtro or "").strip()
    if not filtro_limpo:
        return [l.strip() for l in linhas if l.strip()]

    rx = _compilar_mascara_regex(filtro_limpo)
    resultado = []

    for linha in linhas:
        txt = linha.strip()
        if not txt:
            continue

        if rx is not None:
            m = rx.match(txt)
            if m:
                if m.lastindex:
                    extraido = " ".join(g.strip() for g in m.groups() if g and g.strip()).strip()
                    if extraido:
                        resultado.append(extraido)
                else:
                    resultado.append(txt)
            elif manter_sem_padrao:
                resultado.append(txt)
        else:
            if filtro_limpo.lower() in txt.lower():
                novo = re.sub(re.escape(filtro_limpo), "", txt, flags=re.IGNORECASE).strip()
                if novo:
                    resultado.append(novo)
            elif manter_sem_padrao:
                resultado.append(txt)

    return resultado


# ==============================================================================
# MESCLAGEM DE PÁGINAS E EXPORTAÇÃO CSV
# ==============================================================================

def _linhas_parecidas(l1: list[str], l2: list[str]) -> bool:
    if l1 == l2:
        return True
    if len(l1) != len(l2):
        return False
    for a, b in zip(l1, l2):
        if a == b:
            continue
        if SequenceMatcher(None, a, b).ratio() < 0.85:
            return False
    return True


def _mesclar_com_sobreposicao(acumulado: list[list[str]], pagina_nova: list[list[str]]) -> tuple[list[list[str]], bool]:
    if not pagina_nova:
        return acumulado, False
    if not acumulado:
        return list(pagina_nova), True

    max_k = min(len(acumulado), len(pagina_nova))
    melhor_k = 0
    for k in range(max_k, 0, -1):
        if all(_linhas_parecidas(a, b) for a, b in zip(acumulado[-k:], pagina_nova[:k])):
            melhor_k = k
            break

    novas = pagina_nova[melhor_k:]
    if not novas:
        return acumulado, False
    return acumulado + novas, True


def escrever_csv(caminho_csv: str, areas: list[dict], mapa_filtrado: dict[str, list[str]]) -> str | None:
    if not caminho_csv:
        caminho_csv = "dados_extraidos.csv"
    destino = Path(caminho_csv) if ":\\" in caminho_csv else (BASE_DIR / caminho_csv)

    cabecalhos = [a.get("nome") or f"Coluna {i + 1}" for i, a in enumerate(areas)]
    colunas_dados = [mapa_filtrado.get(str(i), []) for i in range(len(areas))]
    linhas_tabela = list(zip_longest(*colunas_dados, fillvalue="")) if colunas_dados else []

    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        with open(destino, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f, delimiter=";")
            if cabecalhos:
                writer.writerow(cabecalhos)
            for linha in linhas_tabela:
                writer.writerow(linha)
        return None
    except PermissionError:
        return f"Arquivo '{destino.name}' está aberto em outro programa (ex: Excel). Feche-o para gravar."
    except Exception as exc:
        return f"Erro ao gravar CSV: {exc}"


# ==============================================================================
# ESTADO INTERNO ISOLADO + API LIMPA PARA O PYWEBVIEW
# ==============================================================================

def _sanitizar_dados_para_disco(dados: dict) -> dict:
    copia = json.loads(json.dumps(dados))

    def limpar_tabs(lista_tabs: list[dict]) -> None:
        for t in lista_tabs:
            for a in t.get("areas") or []:
                a.pop("preview", None)

    if isinstance(copia.get("tabs"), list):
        limpar_tabs(copia["tabs"])

    if isinstance(copia.get("projetosSalvos"), list):
        for p in copia["projetosSalvos"]:
            tc = p.get("tabConfig")
            if isinstance(tc, dict) and isinstance(tc.get("areas"), list):
                for a in tc["areas"]:
                    a.pop("preview", None)

    return copia


class _RuntimeState:
    def __init__(self):
        self.window = None
        self.lock = threading.Lock()
        self.rodando = False
        self.stop_event = threading.Event()
        self.fase = "Parado"
        self.erro_csv = ""
        self.tab_em_execucao: str | None = None
        self.textos_por_coluna: dict[str, list[str]] = {}
        self.textos_brutos_por_coluna: dict[str, list[str]] = {}
        self.confirmar_saida_motivo: str | None = None
        self.forcar_fechamento = False
        self.state_cache: dict = {"tabs": [], "activeTabId": None, "projetosSalvos": []}


_RT = _RuntimeState()


class ExtTabAPI:
    """Classe exposta ao JS sem atributos complexos para evitar falhas de serialização no pywebview."""

    def _ler_arquivo_config(self) -> dict | None:
        for caminho in (CONFIG_PATH, FALLBACK_CONFIG_PATH, LEGACY_CONFIG_PATH):
            if caminho.exists():
                try:
                    dados = json.loads(caminho.read_text(encoding="utf-8"))
                    if isinstance(dados, dict):
                        return dados
                except Exception:
                    continue
        return None

    def carregar_config(self) -> dict:
        dados = self._ler_arquivo_config()
        if dados:
            _RT.state_cache = {
                "tabs": dados.get("tabs") or [],
                "activeTabId": dados.get("activeTabId"),
                "projetosSalvos": dados.get("projetosSalvos") or [],
            }
            return _RT.state_cache
        return {"tabs": [], "activeTabId": None, "projetosSalvos": []}

    def salvar_config(self, dados: dict) -> dict:
        if not isinstance(dados, dict):
            return {"ok": False, "erro": "Dados inválidos."}

        _RT.state_cache = dados
        limpo = _sanitizar_dados_para_disco({
            "tabs": dados.get("tabs") or [],
            "activeTabId": dados.get("activeTabId"),
            "projetosSalvos": dados.get("projetosSalvos") or [],
        })
        conteudo = json.dumps(limpo, ensure_ascii=False, indent=2)

        for destino in (CONFIG_PATH, FALLBACK_CONFIG_PATH):
            try:
                destino.parent.mkdir(parents=True, exist_ok=True)
                destino.write_text(conteudo, encoding="utf-8")
                return {"ok": True, "caminho": str(destino)}
            except Exception:
                continue

        return {"ok": False, "erro": f"Sem permissão de escrita em {CONFIG_PATH}."}

    def obter_caminho_base(self) -> str:
        return str(BASE_DIR)

    def listar_janelas(self) -> list[dict]:
        return listar_janelas_abertas("ExtTab")

    def listar_scripts_ahk(self) -> list[dict]:
        return listar_scripts_ahk_ativos()

    def focar_janela_teste(self, hwnd: int, titulo: str = "") -> bool:
        alvo = resolver_hwnd(int(hwnd or 0), titulo)
        return focar_janela(alvo)

    def abrir_window_spy(self) -> dict:
        """Abre o WindowSpy.ahk oficial do AutoHotkey se estiver instalado."""
        if not AHK_EXE:
            return {"ok": False, "erro": "AutoHotkey v2 não encontrado no sistema."}
        if not WINSPY_AHK or not Path(WINSPY_AHK).is_file():
            return {"ok": False, "erro": "Arquivo WindowSpy.ahk não encontrado na pasta do AutoHotkey."}
        try:
            subprocess.Popen([AHK_EXE, WINSPY_AHK])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "erro": f"Falha ao abrir Window Spy: {exc}"}

    def testar_leitura_coluna(self, area: dict, modo_captura: str = "segundo_plano") -> dict:
        try:
            img = capturar_regiao_area(area, modo_captura=modo_captura)
            if img is None:
                return {"ok": False, "erro": "Não foi possível capturar a região da coluna."}

            preview_b64 = imagem_para_base64(img)
            brutos = extrair_linhas_ocr(img, tipo_leitura=area.get("tipoLeitura", "padrao"))
            filtrados = aplicar_mascara_linhas(
                brutos,
                area.get("filtro", ""),
                area.get("manterSemPadrao", True) is not False,
            )
            if ULTIMO_ERRO_OCR:
                _RT.erro_csv = ULTIMO_ERRO_OCR

            return {
                "ok": True,
                "aviso": ULTIMO_ERRO_OCR,
                "preview": preview_b64,
                "textosBrutos": brutos,
                "textos": filtrados,
            }
        except Exception as exc:
            return {"ok": False, "erro": f"Erro ao ler coluna: {exc}"}

    def selecionar_com_ahk(
        self,
        hwnd: int = 0,
        titulo: str = "",
        filtro: str = "",
        manter_sem_padrao: bool = True,
        tipo_leitura: str = "padrao",
        modo_captura: str = "segundo_plano",
    ) -> dict:
        """Minimiza o ExtTab ou foca a janela escolhida na lista e ativa o seletor WinSpy AHK."""
        if not AHK_EXE or not Path(AHK_EXE).is_file():
            return {
                "ok": False,
                "erro": "AutoHotkey v2 não encontrado. Instale o AutoHotkey v2 para usar a seleção via WinSpy.",
            }

        janela_foi_minimizada = False
        try:
            hwnd_escolhido = int(hwnd or 0)
            if hwnd_escolhido:
                alvo_foco = resolver_hwnd(hwnd_escolhido, titulo)
                if alvo_foco:
                    focar_janela(alvo_foco)
            elif _RT.window:
                try:
                    _RT.window.minimize()
                    janela_foi_minimizada = True
                    time.sleep(0.18)
                except Exception:
                    pass

            sel = _selecionar_com_winspy_ahk()
            if not sel or not sel.get("ok"):
                return {"ok": False}

            alvo_hwnd = hwnd_escolhido or int(sel.get("hwnd") or 0)
            alvo_hwnd = resolver_hwnd(alvo_hwnd, titulo or sel.get("winTitulo", ""), sel.get("ahkClass", ""))
            alvo_titulo = obter_titulo_janela(alvo_hwnd) or sel.get("winTitulo") or titulo or "Janela vinculada"
            ahk_class = sel.get("ahkClass") or obter_classe_janela(alvo_hwnd)

            area_captura = {
                "hwnd": alvo_hwnd,
                "ctrlHwnd": int(sel.get("ctrlHwnd") or 0),
                "classNN": sel.get("classNN") or "",
                "ahkClass": ahk_class,
                "winTitulo": alvo_titulo,
                "left": int(sel["left"]),
                "top": int(sel["top"]),
                "right": int(sel["right"]),
                "bottom": int(sel["bottom"]),
                "relLeft": sel.get("relLeft"),
                "relTop": sel.get("relTop"),
                "relRight": sel.get("relRight"),
                "relBottom": sel.get("relBottom"),
                "clientLeft": sel.get("clientLeft"),
                "clientTop": sel.get("clientTop"),
                "clientRight": sel.get("clientRight"),
                "clientBottom": sel.get("clientBottom"),
            }

            recorte = capturar_regiao_area(area_captura, modo_captura=modo_captura)
            if recorte is None:
                recorte = ImageGrab.grab(
                    bbox=(area_captura["left"], area_captura["top"], area_captura["right"], area_captura["bottom"]),
                    all_screens=True,
                )

            preview_b64 = imagem_para_base64(recorte)
            brutos = extrair_linhas_ocr(recorte, tipo_leitura=tipo_leitura)
            filtrados = aplicar_mascara_linhas(brutos, filtro, manter_sem_padrao)

            if ULTIMO_ERRO_OCR:
                _RT.erro_csv = ULTIMO_ERRO_OCR

            return {
                "ok": True,
                "aviso": ULTIMO_ERRO_OCR,
                "hwnd": int(alvo_hwnd or 0),
                "ctrlHwnd": area_captura["ctrlHwnd"],
                "classNN": area_captura["classNN"],
                "ahkClass": ahk_class,
                "winTitulo": alvo_titulo,
                "left": area_captura["left"],
                "top": area_captura["top"],
                "right": area_captura["right"],
                "bottom": area_captura["bottom"],
                "relLeft": area_captura["relLeft"],
                "relTop": area_captura["relTop"],
                "relRight": area_captura["relRight"],
                "relBottom": area_captura["relBottom"],
                "clientLeft": area_captura["clientLeft"],
                "clientTop": area_captura["clientTop"],
                "clientRight": area_captura["clientRight"],
                "clientBottom": area_captura["clientBottom"],
                "preview": preview_b64,
                "textosBrutos": brutos,
                "textos": filtrados,
            }
        except Exception as exc:
            return {"ok": False, "erro": f"Falha ao processar captura WinSpy: {exc}"}
        finally:
            if janela_foi_minimizada and _RT.window:
                try:
                    _RT.window.restore()
                except Exception:
                    pass
            return {"ok": False, "erro": f"Falha ao processar captura WinSpy: {exc}"}

    def aplicar_filtro_preview(self, brutos: list[str], filtro: str, manter_sem_padrao: bool = True) -> list[str]:
        return aplicar_mascara_linhas(brutos or [], filtro, manter_sem_padrao)

    def sincronizar_csv_tab(
        self,
        tab_id: str,
        csv_nome: str,
        areas: list[dict],
        mapa_filtrado: dict[str, list[str]],
        mapa_bruto: dict[str, list[str]],
    ) -> dict:
        erro = escrever_csv(csv_nome, areas or [], mapa_filtrado or {})
        _RT.erro_csv = erro or ULTIMO_ERRO_OCR
        return {"ok": erro is None, "erro": erro}

    def limpar_dados_tab(self, tab_id: str, csv_nome: str, areas: list[dict]) -> dict:
        if _RT.tab_em_execucao == tab_id:
            _RT.textos_por_coluna = {}
            _RT.textos_brutos_por_coluna = {}
        erro = escrever_csv(csv_nome, areas or [], {})
        _RT.erro_csv = erro or ""
        return {"ok": erro is None, "erro": erro}

    def abrir_csv(self, csv_nome: str) -> dict:
        if not csv_nome:
            csv_nome = "dados_extraidos.csv"
        caminho = Path(csv_nome) if ":\\" in csv_nome else (BASE_DIR / csv_nome)
        if not caminho.exists():
            caminho.write_text("", encoding="utf-8-sig")
        try:
            os.startfile(str(caminho))
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "erro": f"Não foi possível abrir o CSV: {exc}"}

    def iniciar_loop(self, tab_id: str, tab_config: dict, full_state: dict | None = None) -> dict:
        if full_state:
            self.salvar_config(full_state)

        areas = tab_config.get("areas") or []
        if not areas:
            return {"ok": False, "erro": "Adicione pelo menos uma coluna antes de iniciar a leitura."}

        with _RT.lock:
            if _RT.rodando:
                return {"ok": False, "erro": "Já existe uma leitura em andamento."}
            _RT.rodando = True
            _RT.stop_event.clear()
            _RT.tab_em_execucao = tab_id
            _RT.fase = "Iniciando..."
            _RT.erro_csv = ""
            _RT.textos_por_coluna = {str(i): [] for i in range(len(areas))}
            _RT.textos_brutos_por_coluna = {str(i): [] for i in range(len(areas))}

        t = threading.Thread(target=_executar_worker_loop, args=(tab_id, tab_config), daemon=True)
        t.start()
        return {"ok": True}

    def parar_loop(self) -> bool:
        _RT.stop_event.set()
        _RT.fase = "Parando..."
        return True

    def obter_status(self, tab_id: str) -> dict:
        motivo = _RT.confirmar_saida_motivo
        _RT.confirmar_saida_motivo = None
        return {
            "rodando": _RT.rodando,
            "fase": _RT.fase,
            "erro_csv": _RT.erro_csv,
            "tab_em_execucao": _RT.tab_em_execucao,
            "textos_por_coluna": _RT.textos_por_coluna if _RT.tab_em_execucao == tab_id else None,
            "textos_brutos_por_coluna": _RT.textos_brutos_por_coluna if _RT.tab_em_execucao == tab_id else None,
            "confirmar_saida_motivo": motivo,
        }

    def confirmar_fechamento(self, projetos_salvos: list[dict]) -> bool:
        _RT.stop_event.set()
        self.salvar_config({
            "tabs": _RT.state_cache.get("tabs") or [],
            "activeTabId": _RT.state_cache.get("activeTabId"),
            "projetosSalvos": projetos_salvos or [],
        })
        _RT.forcar_fechamento = True
        if _RT.window:
            threading.Thread(target=_RT.window.destroy, daemon=True).start()
        return True


def _executar_worker_loop(tab_id: str, tab_config: dict) -> None:
    areas = tab_config.get("areas") or []
    csv_nome = tab_config.get("csv") or "dados_extraidos.csv"
    modo_captura = tab_config.get("modoCaptura") or "segundo_plano"
    modo_loop = tab_config.get("modoLoop") or "continuo"
    acao = tab_config.get("acao") or "pagedown"
    pausa = max(0.2, float(tab_config.get("pausa") or 1.5))
    espera_topo = max(0.5, float(tab_config.get("esperaTopo") or 2.0))
    minimizar = bool(tab_config.get("minimizar"))
    tecla_conclusao = tab_config.get("teclaConclusao") or "none"
    pausar_ahk_alvo = tab_config.get("pausarAhkAlvo") or "none"

    scripts_pausados = pausar_scripts_ahk(pausar_ahk_alvo)

    if minimizar and _RT.window:
        try:
            _RT.window.minimize()
        except Exception:
            pass

    try:
        while not _RT.stop_event.is_set():
            acumulado_bruto: list[list[str]] = []
            paginas_sem_novidade = 0

            while not _RT.stop_event.is_set():
                _RT.fase = f"Lendo página ({len(acumulado_bruto)} linhas)..."
                pagina_colunas_bruto: list[list[str]] = []

                for area in areas:
                    if _RT.stop_event.is_set():
                        break
                    img_col = capturar_regiao_area(area, modo_captura=modo_captura)
                    if img_col is None:
                        pagina_colunas_bruto.append([])
                        continue
                    linhas_col = extrair_linhas_ocr(
                        img_col,
                        tipo_leitura=area.get("tipoLeitura", "padrao"),
                    )
                    pagina_colunas_bruto.append(linhas_col)

                if _RT.stop_event.is_set():
                    break

                pagina_linhas = (
                    [list(r) for r in zip_longest(*pagina_colunas_bruto, fillvalue="")]
                    if pagina_colunas_bruto
                    else []
                )

                acumulado_bruto, houve_novas = _mesclar_com_sobreposicao(acumulado_bruto, pagina_linhas)

                mapa_bruto: dict[str, list[str]] = {}
                mapa_filtrado: dict[str, list[str]] = {}
                for idx_c, area in enumerate(areas):
                    col_b = [row[idx_c] for row in acumulado_bruto if idx_c < len(row) and row[idx_c].strip()]
                    mapa_bruto[str(idx_c)] = col_b
                    mapa_filtrado[str(idx_c)] = aplicar_mascara_linhas(
                        col_b,
                        area.get("filtro", ""),
                        area.get("manterSemPadrao", True) is not False,
                    )

                _RT.textos_brutos_por_coluna = mapa_bruto
                _RT.textos_por_coluna = mapa_filtrado

                erro = escrever_csv(csv_nome, areas, mapa_filtrado)
                _RT.erro_csv = erro or ULTIMO_ERRO_OCR

                if acao == "none":
                    break

                if not houve_novas:
                    paginas_sem_novidade += 1
                else:
                    paginas_sem_novidade = 0

                if paginas_sem_novidade >= 2:
                    break

                _RT.fase = "Rolando tabela..."
                rolar_tabela(areas[0], acao=acao, modo_captura=modo_captura, direcao="baixo")
                if _RT.stop_event.wait(pausa):
                    break

            if _RT.stop_event.is_set() or modo_loop == "unica":
                break

            _RT.fase = "Voltando ao topo..."
            for _ in range(12):
                if _RT.stop_event.is_set():
                    break
                rolar_tabela(areas[0], acao=acao, modo_captura=modo_captura, direcao="cima")
                time.sleep(0.08)

            _RT.fase = f"Aguardando no topo ({espera_topo:.1f}s)..."
            if _RT.stop_event.wait(espera_topo):
                break

    finally:
        despausar_scripts_ahk(scripts_pausados)

        if not _RT.stop_event.is_set() and tecla_conclusao != "none":
            time.sleep(0.1)
            disparar_atalho_teclado(tecla_conclusao)

        if minimizar and _RT.window:
            try:
                _RT.window.restore()
            except Exception:
                pass

        with _RT.lock:
            _RT.rodando = False
            _RT.fase = "Parado"


def _verificar_antes_de_fechar() -> bool:
    api = ExtTabAPI()
    api.salvar_config(_RT.state_cache)
    _RT.stop_event.set()
    return True


# ==============================================================================
# MONITOR GLOBAL DE TECLAS DE ATALHO (F2..F12 E ESC PARA PARAR)
# ==============================================================================

def iniciar_monitor_atalhos(api: ExtTabAPI) -> None:
    mapa_vk = {
        "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74,
        "F6": 0x75, "F7": 0x76, "F8": 0x77, "F9": 0x78,
        "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
    }

    def loop_teclas():
        ultimo_disparo = 0.0
        while True:
            time.sleep(0.06)
            agora = time.time()

            if _RT.rodando and (user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000):
                api.parar_loop()
                ultimo_disparo = agora
                continue

            if _RT.rodando or (agora - ultimo_disparo) < 0.6:
                continue

            tabs = _RT.state_cache.get("tabs") or []
            active_id = _RT.state_cache.get("activeTabId")
            ordenadas = sorted(tabs, key=lambda t: 0 if t.get("id") == active_id else 1)

            for tab in ordenadas:
                gatilho = (tab.get("teclaGatilho") or "none").strip()
                if gatilho == "none":
                    continue

                partes = [p.strip().upper() for p in gatilho.split("+")]
                req_ctrl = "CTRL" in partes
                req_shift = "SHIFT" in partes
                vk = mapa_vk.get(partes[-1])
                if not vk:
                    continue

                if user32.GetAsyncKeyState(vk) & 0x8000:
                    ctrl_ok = not req_ctrl or bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                    shift_ok = not req_shift or bool(user32.GetAsyncKeyState(0x10) & 0x8000)
                    if ctrl_ok and shift_ok:
                        ultimo_disparo = agora
                        api.iniciar_loop(tab["id"], tab)
                        break

    threading.Thread(target=loop_teclas, daemon=True).start()


# ==============================================================================
# PONTO DE ENTRADA DA APLICAÇÃO
# ==============================================================================

def main() -> None:
    if not HTML_PATH.exists():
        raise FileNotFoundError(f"Arquivo de interface não encontrado: {HTML_PATH}")

    api = ExtTabAPI()
    iniciar_monitor_atalhos(api)

    window = webview.create_window(
        title="ExtTab — Extrator de Tabelas",
        url=HTML_PATH.as_uri(),
        js_api=api,
        width=1280,
        height=820,
        min_size=(980, 660),
    )
    _RT.window = window
    window.events.closing += _verificar_antes_de_fechar
    webview.start(debug=False)


if __name__ == "__main__":
    main()
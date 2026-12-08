"""Runtime paths for development and PyInstaller frozen builds."""
import ctypes
from pathlib import Path
import os
import sys
import uuid


APP_NAME = 'BookTranslator'


def resource_root() -> Path:
    """Return directory containing bundled read-only assets (fonts, glossary, web)."""
    if getattr(sys, 'frozen', False):
        base = getattr(sys, '_MEIPASS', None)
        if base:
            return Path(base).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def windows_documents_dir() -> Path:
    """Return user's Documents folder on Windows (supports redirected Documents)."""
    if os.name == 'nt':
        try:
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ('Data1', wintypes.DWORD),
                    ('Data2', wintypes.WORD),
                    ('Data3', wintypes.WORD),
                    ('Data4', ctypes.c_ubyte * 8),
                ]

            # FOLDERID_Documents = {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
            raw = uuid.UUID('{FDD39AD0-238F-46AF-ADB4-6C85480369C7}').bytes_le
            fid = GUID.from_buffer_copy(raw)
            out = ctypes.c_wchar_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out))
            try:
                if hr == 0 and out.value:
                    return Path(out.value).resolve()
            finally:
                if out.value:
                    ctypes.windll.ole32.CoTaskMemFree(out)
        except Exception:
            pass
    return (Path.home() / 'Documents').resolve()


def default_data_dir() -> Path:
    """Return per-user writable data directory (%LOCALAPPDATA%\\BookTranslator on Windows)."""
    if os.name == 'nt':
        base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
        return (Path(base) / APP_NAME).resolve()
    return (Path.home() / '.local' / 'share' / APP_NAME.lower()).resolve()


def default_output_dir() -> Path:
    """Return per-user translated books directory (Documents\\BookTranslator)."""
    return (windows_documents_dir() / APP_NAME).resolve()

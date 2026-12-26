"""Who can change a file on Windows, read from its NTFS access list.

On POSIX, SPADRA refuses a communication policy that anyone but its owner could write (mode bits and owner). NTFS has no mode bits: the answer is in the file's security
descriptor. :func:`untrusted_writers` reads the descriptor in its text form (SDDL) and names every account that could change the file and is not trusted: trusted are the
account SPADRA runs as, SYSTEM, the Administrators group and Windows' own installer service. The reading of the text is separate from the Windows calls that produce it, so
it is tested on every platform.

The check is deliberately strict: a deny entry never excuses an allow entry, an unknown right or account counts as untrusted, and a file without an access list
(which Windows treats as open to everyone) is refused.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

__all__ = ["parse_writers", "untrusted_writers", "descriptor", "current_user_sid", "remedy"]

# Rights that let an account change the content, replace the file or give itself those rights: write data / add file, append / add folder, delete child, delete,
# change permissions, take ownership, generic write, generic all.
_CHANGES = 0x2 | 0x4 | 0x40 | 0x1_0000 | 0x4_0000 | 0x8_0000 | 0x4000_0000 | 0x1000_0000
_RIGHTS = {"GA": 0x1000_0000, "GR": 0x8000_0000, "GW": 0x4000_0000, "GX": 0x2000_0000, "RC": 0x2_0000, "SD": 0x1_0000, "WD": 0x4_0000, "WO": 0x8_0000,
           "FA": 0x1F_01FF, "FR": 0x12_0089, "FW": 0x12_0116, "FX": 0x12_00A0,
           "CC": 0x1, "DC": 0x2, "LC": 0x4, "SW": 0x8, "RP": 0x10, "WP": 0x20, "DT": 0x40, "LO": 0x80, "CR": 0x100}
_ALIASES = {"SY": "S-1-5-18", "BA": "S-1-5-32-544", "OW": "S-1-3-4", "CO": "S-1-3-0", "WD": "S-1-1-0", "AU": "S-1-5-11", "BU": "S-1-5-32-545", "IU": "S-1-5-4", "LA": "local administrator"}
_NAMES = {"S-1-1-0": "Everyone", "S-1-5-11": "Authenticated Users", "S-1-5-32-545": "Users", "S-1-5-4": "Interactive users"}
_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_TRUSTED = frozenset({"S-1-5-18", "S-1-5-32-544", "S-1-3-4", "S-1-3-0", _INSTALLER, _ALIASES["LA"]})       # owner rights and creator owner name the owner, who is checked by itself


def _sid(text: str) -> str:
    return _ALIASES.get(text, text)


def _mask(text: str) -> int:
    if not text:
        return 0
    if text[0].isdigit():
        return int(text, 0)
    if len(text) % 2:
        return _CHANGES                                                     # not a form this reads: assume the worst
    mask = 0
    for i in range(0, len(text), 2):
        mask |= _RIGHTS.get(text[i:i + 2], _CHANGES)
    return mask


def _access_list(sddl: str) -> tuple[str | None, list[str]]:
    """The flags and the entries of the ``D:`` part. Conditional entries nest parentheses and quote text, so this counts them; an entry that never closes is returned as an
    unreadable one rather than dropped."""
    start = sddl.find("D:")
    if start < 0:
        return None, []
    i = start + 2
    while i < len(sddl) and (sddl[i].isupper() or sddl[i] == "_"):
        i += 1
    flags, entries = sddl[start + 2:i], []
    while i < len(sddl) and sddl[i] == "(":
        depth, quoted, begin = 0, False, i + 1
        while i < len(sddl):
            c = sddl[i]
            if c == '"':
                quoted = not quoted
            elif not quoted:
                depth += (c == "(") - (c == ")")
                if depth == 0:
                    break
            i += 1
        else:
            return flags, [*entries, "unclosed"]
        entries.append(sddl[begin:i])
        i += 1
    if i < len(sddl) and not sddl.startswith("S:", i):                      # something this does not understand follows the entries
        entries.append("unreadable")
    return flags, entries


def parse_writers(sddl: str, user_sid: str) -> list[str]:
    """The accounts (SIDs, or a familiar name) in a security descriptor that could change the object and are neither ``user_sid`` nor trusted. Empty means nobody else can."""
    trusted = _TRUSTED | {user_sid}
    owner = re.match(r"O:(S-[\d-]+|[A-Z]{2})", sddl)
    out: list[str] = []
    if owner is None:
        out.append("an unknown owner")
    elif _sid(owner.group(1)) not in trusted:
        sid = _sid(owner.group(1))
        out.append(f"the owner {_NAMES.get(sid, sid)}")
    flags, entries = _access_list(sddl)
    if flags is None or "NO_ACCESS_CONTROL" in flags:
        return out + ["Everyone (there is no access list)"]
    for entry in entries:
        fields = entry.split(";", 6)
        if len(fields) < 6:
            out.append("an unreadable entry")
            continue
        kind, rights, sid = fields[0], fields[2], _sid(fields[5])
        if kind in ("D", "OD", "XD") or sid in trusted or not _mask(rights) & _CHANGES:
            continue
        name = _NAMES.get(sid, sid)
        if name not in out:
            out.append(name)
    return out


def remedy(path: Path | str) -> str:
    """The command that leaves the file to the current account, SYSTEM and Administrators."""
    return f'icacls "{path}" /inheritance:r /grant:r "%USERNAME%:F" "*S-1-5-18:F" "*S-1-5-32-544:F"'


# --------------------------------------------------------------------------------------------------------------------- Windows calls
def _api():
    import ctypes
    from ctypes import wintypes as W
    advapi, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
    kernel.GetCurrentProcess.restype = W.HANDLE
    kernel.CloseHandle.argtypes = [W.HANDLE]
    advapi.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE)]
    advapi.GetTokenInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetNamedSecurityInfoW.argtypes = [W.LPCWSTR, ctypes.c_int, W.DWORD, *[ctypes.c_void_p] * 4, ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetNamedSecurityInfoW.restype = W.DWORD
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [ctypes.c_void_p, W.DWORD, W.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(W.ULONG)]
    return ctypes, W, advapi, kernel


def current_user_sid() -> str:
    ctypes, W, advapi, kernel = _api()
    token = W.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):          # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = W.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))                              # TokenUser
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        text = ctypes.c_void_p()
        if not advapi.ConvertSidToStringSidW(ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(text.value)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


def descriptor(path: Path | str) -> str:
    """The owner and access list of a file or folder, as SDDL text."""
    ctypes, W, advapi, kernel = _api()
    wanted, raw = 0x1 | 0x4, ctypes.c_void_p()                                                         # OWNER | DACL
    error = advapi.GetNamedSecurityInfoW(str(path), 1, wanted, None, None, None, None, ctypes.byref(raw))
    if error:
        raise ctypes.WinError(error)
    try:
        text = ctypes.c_void_p()
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(raw, 1, wanted, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(text.value)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.LocalFree(raw)


def untrusted_writers(path: Path | str) -> list[str]:
    """On Windows, who besides the current account, SYSTEM and Administrators could change ``path``. Raises ``OSError`` when it cannot be established."""
    if os.name != "nt":
        raise OSError("NTFS access lists are read on Windows only")
    return parse_writers(descriptor(path), current_user_sid())

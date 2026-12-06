"""Private files used by the Windows CLI (NTFS discretionary access control)."""

from __future__ import annotations

import os
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

if sys.platform == "win32":
    import msvcrt

    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security

    def _user_sid() -> str:
        with closing(
            win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        ) as token:
            sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        return str(win32security.ConvertSidToStringSid(sid))

    def open_private(path: Path, *, disposition: int, readonly: bool = False) -> int:
        """Open the file itself, verifying its ACL and identity before use."""
        user = _user_sid()
        attrs = pywintypes.SECURITY_ATTRIBUTES()
        attrs.bInheritHandle = False
        attrs.SECURITY_DESCRIPTOR = (
            win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f"O:{user}D:P(A;;FA;;;{user})", 1
            )
        )
        access = win32con.GENERIC_READ
        if not readonly:
            access |= win32con.GENERIC_WRITE
        try:
            handle = win32file.CreateFile(
                str(path),
                access,
                win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                attrs,
                disposition,
                win32file.FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            try:
                info = win32file.GetFileInformationByHandle(handle)
                if (
                    info[0]
                    & (win32con.FILE_ATTRIBUTE_DIRECTORY | win32con.FILE_ATTRIBUTE_REPARSE_POINT)
                    or info[7] != 1
                ):
                    raise PermissionError("expected a regular file with one link")
                security = win32security.GetSecurityInfo(
                    handle,
                    win32security.SE_FILE_OBJECT,
                    win32security.OWNER_SECURITY_INFORMATION
                    | win32security.DACL_SECURITY_INFORMATION,
                )
                trusted = {user, "S-1-5-18", "S-1-5-32-544"}  # user, SYSTEM, local Administrators
                acl = security.GetSecurityDescriptorDacl()
                if (
                    win32security.ConvertSidToStringSid(security.GetSecurityDescriptorOwner())
                    not in trusted
                    or acl is None
                ):
                    raise PermissionError("expected a private file ACL")
                for index in range(acl.GetAceCount()):
                    ace = acl.GetAce(index)
                    if ace[0][0] == win32security.ACCESS_DENIED_ACE_TYPE:
                        continue
                    if (
                        ace[0][0] != win32security.ACCESS_ALLOWED_ACE_TYPE
                        or win32security.ConvertSidToStringSid(ace[-1]) not in trusted
                    ):
                        raise PermissionError("file grants access to other accounts")
                flags = os.O_BINARY | os.O_NOINHERIT | (os.O_RDONLY if readonly else os.O_RDWR)
                fd = msvcrt.open_osfhandle(int(handle), flags)
                handle.Detach()  # fd now owns the handle
                return fd
            finally:
                if handle:
                    handle.Close()
        except pywintypes.error as exc:
            raise OSError(exc.winerror, exc.strerror, str(path), exc.winerror) from exc

    def private_temporary(directory: Path) -> tuple[int, Path]:
        path = directory / f".insto-{uuid4().hex}.tmp"
        return open_private(path, disposition=win32con.CREATE_NEW), path

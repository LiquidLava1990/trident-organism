"""Windows process and security primitives through ctypes, for the membrane.

- register (or find) an AppContainer profile and start a process inside it
  with a chosen set of capabilities, inside the one shared job that limits
  everything the organism runs, and its whole tree in a kill-on-close job of
  its own (nested in the shared one) so only what one call launched is ended;
- grant, revoke and inspect the container's ACEs on files and folders, and lock a container's own profile folder
  and registry storage against it;
- read a process creation time (single-instance guard), the default
  gateway (a LAN address for the network probe) and this computer's IPv4
  addresses with their prefix lengths (Find Servers, core.model_hunt);
- open entries by raw \\\\?\\ path as themselves (a link is never followed), and
  reach every child relative to its folder's open handle: list, read streams,
  read and reset permissions, copy, rename and delete, so renaming or swapping a
  folder meanwhile cannot redirect anything (the body walk in snapshot.py);
- name the processes that hold files open (the Restart Manager);
- protect a small secret at rest for the current Windows user (DPAPI), for the dashboard's owner key.
"""

from __future__ import annotations

import collections
import contextlib
import ctypes
import functools
import ipaddress
import logging
import os
import secrets
import socket
import struct
import subprocess
import threading
import time
import weakref
import winreg
from collections.abc import Callable, Iterator, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

from core.errors import SandboxError

T = TypeVar("T")
log = logging.getLogger("organism.winproc")

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_userenv = ctypes.WinDLL("userenv", use_last_error=True)
_iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
_rstrtmgr = ctypes.WinDLL("rstrtmgr", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")
_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_ole32 = ctypes.WinDLL("ole32")

INTERNET_CLIENT_CAPABILITY = "S-1-15-3-1"
MODIFY_RIGHTS = 0x1301BF
READ_EXECUTE_RIGHTS = 0x1200A9

_ALREADY_EXISTS = 0x800700B7
_NOT_FOUND = 0x80070002
_SE_GROUP_ENABLED = 0x4
_CREATE_UNICODE_ENVIRONMENT = 0x400
_CREATE_NO_WINDOW = 0x08000000
_EXTENDED_STARTUPINFO_PRESENT = 0x80000
_STARTF_USESTDHANDLES = 0x100
_ATTRIBUTE_HANDLE_LIST = 0x20002
_ATTRIBUTE_SECURITY_CAPABILITIES = 0x20009
_ATTRIBUTE_JOB_LIST = 0x2000D
_JOB_EXTENDED_LIMIT_INFORMATION = 9
_JOB_ASSOCIATE_COMPLETION_PORT = 7
_JOB_LIMIT_ACTIVE_PROCESS = 0x8
_JOB_LIMIT_PRIORITY_CLASS = 0x20
_JOB_LIMIT_PROCESS_MEMORY = 0x100
_JOB_LIMIT_JOB_MEMORY = 0x200
_JOB_DIE_ON_UNHANDLED_EXCEPTION = 0x400
_JOB_KILL_ON_JOB_CLOSE = 0x2000
_BELOW_NORMAL_PRIORITY_CLASS = 0x4000
_IDLE_PRIORITY_CLASS = 0x40
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_MESSAGE_LIMITS = {3: "active process", 9: "per-process memory", 10: "job memory"}
_MEGABYTE = 1024 * 1024
_WAIT_TIMEOUT = 0x102
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_SE_FILE_OBJECT = 1
_SE_REGISTRY_KEY = 4
_DACL_SECURITY_INFORMATION = 0x4
_SET_ACCESS = 2
_REVOKE_ACCESS = 4
_SUB_CONTAINERS_AND_OBJECTS_INHERIT = 0x3
_TRUSTEE_IS_SID = 0
_ACL_SIZE_INFORMATION = 2
_ACCESS_ALLOWED_ACE_TYPE = 0x0
_ACCESS_DENIED_ACE_TYPE = 0x1
_DENY_ACCESS = 3
_INHERITED_ACE = 0x10
_GRANT_ACCESS = 1
_INHERIT_ONLY = 0x8
_NO_INHERITANCE = 0
DELETE_RIGHT = 0x10000
_FILE_WRITE_ATTRIBUTES = 0x100
_READ_CONTROL = 0x20000
_WRITE_DAC = 0x40000
_WRITE_OWNER = 0x80000
WRITE_DAC_RIGHT = _WRITE_DAC
_UNPROTECTED_DACL_SECURITY_INFORMATION = 0x20000000
_OWNER_SECURITY_INFORMATION = 0x1
_GROUP_SECURITY_INFORMATION = 0x2
_SE_DACL_PROTECTED = 0x1000
_SEF_INHERIT_WITHOUT_CHECKS = 0x1 | 0x8 | 0x10  # SEF_DACL_AUTO_INHERIT, AVOID_PRIVILEGE_CHECK, AVOID_OWNER_CHECK
_TOKEN_QUERY = 0x8
_TOKEN_USER_CLASS = 1
_ACL_REVISION = 2
_SHARE_ALL = 0x7
_RAW_PREFIX = "\\\\?\\"
_NT_PREFIX = "\\??\\"
_OBJ_CASE_INSENSITIVE = 0x40
_FILE_LIST_DIRECTORY = 0x1
_FILE_READ_DATA = 0x1
_FILE_READ_ATTRIBUTES = 0x80
_SYNCHRONIZE = 0x100000
_GENERIC_WRITE = 0x40000000
_FILE_OPEN, _FILE_CREATE, _FILE_OPEN_IF = 1, 2, 3
_FILE_DIRECTORY_FILE = 0x1
_FILE_SYNCHRONOUS_IO_NONALERT = 0x20
_FILE_NON_DIRECTORY_FILE = 0x40
_OPEN_FOR_BACKUP_INTENT = 0x4000
_OPEN_REPARSE_POINT = 0x200000
_FILE_BASIC_INFO_CLASS = 0
_FILE_STANDARD_INFO_CLASS = 1
_FILE_RENAME_INFORMATION_EX = 65
_RENAME_REPLACE_IF_EXISTS = 0x1
_RENAME_POSIX_IGNORE_READONLY = 0x2 | 0x40
_FILE_DISPOSITION_INFO_CLASS = 4
_FILE_STREAM_INFO_CLASS = 7
_FILE_ID_BOTH_DIRECTORY_INFO_CLASS = 10
_FILE_ID_BOTH_DIRECTORY_RESTART_CLASS = 11
_FILE_DISPOSITION_INFO_EX_CLASS = 21
_FILE_CASE_SENSITIVE_INFO_CLASS = 23
_CASE_SENSITIVE_FOLDER = 0x1
_DISPOSITION_DELETE_POSIX_IGNORE_READONLY = 0x1 | 0x2 | 0x10
_ATTRIBUTE_NORMAL = 0x80
_ATTRIBUTE_DIRECTORY = 0x10
_ATTRIBUTE_REPARSE_POINT = 0x400
_ERROR_FILE_NOT_FOUND = 2
_ERROR_NO_MORE_FILES = 18
_ERROR_HANDLE_EOF = 38
_ERROR_INSUFFICIENT_BUFFER = 122
_ERROR_MORE_DATA = 234
_ERROR_DIRECTORY = 267
_LISTING_BUFFER_BYTES = 64 * 1024
_STREAM_BUFFER_LIMIT = 4 * 1024 * 1024
_COPY_CHUNK_BYTES = 1024 * 1024
_FINAL_PATH_CHARACTERS = 32768
_HOLDER_SAMPLE = 64
_JOB_BASIC_ACCOUNTING_INFORMATION = 1
_QUIESCE_POLL_S = 0.02
TREE_END_WAIT_S = 10.0  # how long closing a run waits for its ended tree to be gone (Windows usually needs milliseconds)
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
# Where Windows keeps an AppContainer's own registry storage, under HKEY_CURRENT_USER, one key per container SID.
_CONTAINER_STORAGE_ROOT = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppContainer\Storage"
# Denied to a locked container in its profile folder and all it holds: write data or add a file, append or add a
# folder, write extended attributes or attributes, delete a child, delete, and change the permissions or the owner.
_LOCKED_FOLDER_RIGHTS = 0x2 | 0x4 | 0x10 | 0x100 | 0x40 | DELETE_RIGHT | _WRITE_DAC | _WRITE_OWNER
# Denied to a locked container on its storage key and all below it: set a value, create a subkey or a link, delete,
# and change the permissions or the owner.
_LOCKED_KEY_RIGHTS = 0x2 | 0x4 | 0x20 | DELETE_RIGHT | _WRITE_DAC | _WRITE_OWNER
# Read, write, execute and all, mapped to the file rights the way NTFS maps them when an entry inherits.
_FILE_GENERIC_RIGHTS = (0x120089, 0x120116, 0x1200A0, 0x1F01FF)
# A folder opened to walk it: list it, read its attributes and its permissions, synchronously.
FOLDER_ACCESS = _FILE_LIST_DIRECTORY | _FILE_READ_ATTRIBUTES | _READ_CONTROL | _SYNCHRONIZE
# Any entry opened to inspect it: its attributes, streams and permissions, nothing more.
ENTRY_ACCESS = _FILE_READ_ATTRIBUTES | _READ_CONTROL


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _SecurityCapabilities(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p), ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wintypes.DWORD), ("Reserved", wintypes.DWORD),
    ]


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit), ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _CompletionPortLink(ctypes.Structure):
    _fields_ = [("CompletionKey", ctypes.c_void_p), ("CompletionPort", wintypes.HANDLE)]


class _Trustee(ctypes.Structure):
    _fields_ = [
        ("pMultipleTrustee", ctypes.c_void_p), ("MultipleTrusteeOperation", ctypes.c_int),
        ("TrusteeForm", ctypes.c_int), ("TrusteeType", ctypes.c_int), ("ptstrName", ctypes.c_void_p),
    ]


class _ExplicitAccess(ctypes.Structure):
    _fields_ = [
        ("grfAccessPermissions", wintypes.DWORD), ("grfAccessMode", ctypes.c_int),
        ("grfInheritance", wintypes.DWORD), ("Trustee", _Trustee),
    ]


class _AclSizeInformation(ctypes.Structure):
    _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD), ("AclBytesFree", wintypes.DWORD)]


class _AceStart(ctypes.Structure):
    """ACE_HEADER plus the access mask; the SID follows at offset 8."""

    _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD), ("Mask", wintypes.DWORD)]


class _FileStandardInfo(ctypes.Structure):
    _fields_ = [("AllocationSize", ctypes.c_int64), ("EndOfFile", ctypes.c_int64), ("NumberOfLinks", wintypes.DWORD),
                ("DeletePending", ctypes.c_ubyte), ("Directory", ctypes.c_ubyte)]


class _RenameHeader(ctypes.Structure):
    """FILE_RENAME_INFORMATION_EX up to its name, which follows FileNameLength."""

    _fields_ = [("Flags", wintypes.DWORD), ("RootDirectory", wintypes.HANDLE), ("FileNameLength", wintypes.DWORD)]


class _GenericMapping(ctypes.Structure):
    _fields_ = [("GenericRead", wintypes.DWORD), ("GenericWrite", wintypes.DWORD), ("GenericExecute", wintypes.DWORD), ("GenericAll", wintypes.DWORD)]


class _BasicAccounting(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64), ("ThisPeriodTotalUserTime", ctypes.c_int64),
                ("ThisPeriodTotalKernelTime", ctypes.c_int64), ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]


class _RmUniqueProcess(ctypes.Structure):
    _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]


class _RmProcessInfo(ctypes.Structure):
    _fields_ = [("Process", _RmUniqueProcess), ("strAppName", ctypes.c_wchar * 256), ("strServiceShortName", ctypes.c_wchar * 64),
                ("ApplicationType", ctypes.c_int), ("AppStatus", ctypes.c_ulong), ("TSSessionId", wintypes.DWORD), ("bRestartable", wintypes.BOOL)]


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ulong), ("RootDirectory", wintypes.HANDLE), ("ObjectName", ctypes.POINTER(_UnicodeString)),
                ("Attributes", ctypes.c_ulong), ("SecurityDescriptor", ctypes.c_void_p), ("SecurityQualityOfService", ctypes.c_void_p)]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


class _FileBasicInfo(ctypes.Structure):
    _fields_ = [("CreationTime", ctypes.c_int64), ("LastAccessTime", ctypes.c_int64), ("LastWriteTime", ctypes.c_int64),
                ("ChangeTime", ctypes.c_int64), ("FileAttributes", wintypes.DWORD)]


class _IpForwardRow(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in (
        "dwForwardDest", "dwForwardMask", "dwForwardPolicy", "dwForwardNextHop", "dwForwardIfIndex",
        "dwForwardType", "dwForwardProto", "dwForwardAge", "dwForwardNextHopAS", "dwForwardMetric1",
        "dwForwardMetric2", "dwForwardMetric3", "dwForwardMetric4", "dwForwardMetric5")]


class _IpAddrRow(ctypes.Structure):
    """MIB_IPADDRROW: one IPv4 address of this computer, its interface and its mask."""

    _fields_ = [("dwAddr", wintypes.DWORD), ("dwIndex", wintypes.DWORD), ("dwMask", wintypes.DWORD),
                ("dwBCastAddr", wintypes.DWORD), ("dwReasmSize", wintypes.DWORD), ("unused1", ctypes.c_ushort),
                ("wType", ctypes.c_ushort)]


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


def _process_signatures() -> dict[tuple[ctypes.CDLL, str], tuple[list[object], object]]:
    """kernel32 and ntdll: jobs, processes and file handles."""
    handle, dword, boolean, pointer = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, ctypes.c_void_p
    out_pointer = ctypes.POINTER(pointer)
    return {
        (_kernel32, "CloseHandle"): ([handle], boolean),
        (_kernel32, "CreateJobObjectW"): ([pointer, wintypes.LPCWSTR], handle),
        (_kernel32, "SetInformationJobObject"): ([handle, ctypes.c_int, pointer, dword], boolean),
        (_kernel32, "QueryInformationJobObject"): ([handle, ctypes.c_int, pointer, dword, ctypes.POINTER(dword)], boolean),
        (_kernel32, "CreateIoCompletionPort"): ([handle, handle, ctypes.c_size_t, dword], handle),
        (_kernel32, "GetQueuedCompletionStatus"): ([handle, ctypes.POINTER(dword), ctypes.POINTER(ctypes.c_size_t), out_pointer, dword], boolean),
        (_kernel32, "TerminateJobObject"): ([handle, ctypes.c_uint], boolean),
        (_kernel32, "WaitForSingleObject"): ([handle, dword], dword),
        (_kernel32, "GetExitCodeProcess"): ([handle, ctypes.POINTER(dword)], boolean),
        (_kernel32, "OpenProcess"): ([dword, boolean, dword], handle),
        (_kernel32, "GetProcessTimes"): ([handle] + [ctypes.POINTER(ctypes.c_uint64)] * 4, boolean),
        (_kernel32, "InitializeProcThreadAttributeList"): ([pointer, dword, dword, ctypes.POINTER(ctypes.c_size_t)], boolean),
        (_kernel32, "UpdateProcThreadAttribute"): ([pointer, dword, ctypes.c_size_t, pointer, ctypes.c_size_t, pointer, pointer], boolean),
        (_kernel32, "DeleteProcThreadAttributeList"): ([pointer], None),
        (_kernel32, "LocalFree"): ([pointer], pointer),
        (_kernel32, "CreateProcessW"): ([wintypes.LPCWSTR, wintypes.LPWSTR, pointer, pointer, boolean, dword, pointer, wintypes.LPCWSTR, pointer, pointer], boolean),
        (_kernel32, "SetFileInformationByHandle"): ([handle, ctypes.c_int, pointer, dword], boolean),
        (_kernel32, "GetFileInformationByHandleEx"): ([handle, ctypes.c_int, pointer, dword], boolean),
        (_kernel32, "GetFinalPathNameByHandleW"): ([handle, wintypes.LPWSTR, dword, dword], dword),
        (_kernel32, "ReadFile"): ([handle, pointer, dword, ctypes.POINTER(dword), pointer], boolean),
        (_kernel32, "WriteFile"): ([handle, pointer, dword, ctypes.POINTER(dword), pointer], boolean),
        (_kernel32, "GetCurrentProcess"): ([], handle),
        (_ntdll, "NtCreateFile"): ([ctypes.POINTER(handle), dword, ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock), pointer,
                                    ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, pointer, ctypes.c_ulong], ctypes.c_long),
        (_ntdll, "RtlNtStatusToDosError"): ([ctypes.c_long], dword),
        (_ntdll, "NtSetInformationFile"): ([handle, ctypes.POINTER(_IoStatusBlock), pointer, ctypes.c_ulong, ctypes.c_int], ctypes.c_long),
    }


def _security_signatures() -> dict[tuple[ctypes.CDLL, str], tuple[list[object], object]]:
    """advapi32, rstrtmgr, userenv, iphlpapi and crypt32: permissions, holders, containers, routes and DPAPI."""
    handle, dword, boolean, pointer = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, ctypes.c_void_p
    out_pointer = ctypes.POINTER(pointer)
    blob = ctypes.POINTER(_DataBlob)
    return {
        (_crypt32, "CryptProtectData"): ([blob, wintypes.LPCWSTR, blob, pointer, pointer, dword, blob], boolean),
        (_crypt32, "CryptUnprotectData"): ([blob, pointer, blob, pointer, pointer, dword, blob], boolean),
        (_advapi32, "OpenProcessToken"): ([handle, dword, ctypes.POINTER(handle)], boolean),
        (_advapi32, "GetTokenInformation"): ([handle, ctypes.c_int, pointer, dword, ctypes.POINTER(dword)], boolean),
        (_advapi32, "GetKernelObjectSecurity"): ([handle, dword, pointer, dword, ctypes.POINTER(dword)], boolean),
        (_advapi32, "GetSecurityDescriptorOwner"): ([pointer, out_pointer, ctypes.POINTER(boolean)], boolean),
        (_advapi32, "GetSecurityDescriptorGroup"): ([pointer, out_pointer, ctypes.POINTER(boolean)], boolean),
        (_advapi32, "GetSecurityDescriptorDacl"): ([pointer, ctypes.POINTER(boolean), out_pointer, ctypes.POINTER(boolean)], boolean),
        (_advapi32, "GetSecurityDescriptorControl"): ([pointer, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(dword)], boolean),
        (_advapi32, "InitializeSecurityDescriptor"): ([pointer, dword], boolean),
        (_advapi32, "SetSecurityDescriptorOwner"): ([pointer, pointer, boolean], boolean),
        (_advapi32, "SetSecurityDescriptorGroup"): ([pointer, pointer, boolean], boolean),
        (_advapi32, "CreatePrivateObjectSecurityEx"): ([pointer, pointer, out_pointer, pointer, boolean, ctypes.c_ulong, handle, ctypes.POINTER(_GenericMapping)], boolean),
        (_advapi32, "DestroyPrivateObjectSecurity"): ([out_pointer], boolean),
        (_advapi32, "GetSecurityInfo"): ([handle, ctypes.c_int, dword, out_pointer, out_pointer, out_pointer, out_pointer, out_pointer], dword),
        (_rstrtmgr, "RmStartSession"): ([ctypes.POINTER(dword), dword, wintypes.LPWSTR], dword),
        (_rstrtmgr, "RmRegisterResources"): ([dword, ctypes.c_uint, ctypes.POINTER(wintypes.LPCWSTR), ctypes.c_uint, pointer, ctypes.c_uint, pointer], dword),
        (_rstrtmgr, "RmGetList"): ([dword, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint), pointer, ctypes.POINTER(dword)], dword),
        (_rstrtmgr, "RmEndSession"): ([dword], dword),
        (_advapi32, "ConvertStringSidToSidW"): ([wintypes.LPCWSTR, out_pointer], boolean),
        (_advapi32, "ConvertSidToStringSidW"): ([pointer, out_pointer], boolean),
        (_advapi32, "EqualSid"): ([pointer, pointer], boolean),
        (_advapi32, "FreeSid"): ([pointer], pointer),
        (_advapi32, "GetNamedSecurityInfoW"): ([wintypes.LPCWSTR, ctypes.c_int, dword, out_pointer, out_pointer, out_pointer, out_pointer, out_pointer], dword),
        (_advapi32, "SetNamedSecurityInfoW"): ([wintypes.LPWSTR, ctypes.c_int, dword, pointer, pointer, pointer, pointer], dword),
        (_advapi32, "SetEntriesInAclW"): ([ctypes.c_ulong, ctypes.POINTER(_ExplicitAccess), pointer, out_pointer], dword),
        (_advapi32, "GetAclInformation"): ([pointer, pointer, dword, ctypes.c_int], boolean),
        (_advapi32, "GetAce"): ([pointer, dword, out_pointer], boolean),
        (_advapi32, "InitializeAcl"): ([pointer, dword, dword], boolean),
        (_advapi32, "SetSecurityInfo"): ([handle, ctypes.c_int, dword, pointer, pointer, pointer, pointer], dword),
        (_userenv, "CreateAppContainerProfile"): ([wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, pointer, dword, out_pointer], ctypes.c_long),
        (_userenv, "DeleteAppContainerProfile"): ([wintypes.LPCWSTR], ctypes.c_long),
        (_userenv, "DeriveAppContainerSidFromAppContainerName"): ([wintypes.LPCWSTR, out_pointer], ctypes.c_long),
        (_userenv, "GetAppContainerFolderPath"): ([wintypes.LPCWSTR, out_pointer], ctypes.c_long),
        (_ole32, "CoTaskMemFree"): ([pointer], None),
        (_advapi32, "RegDeleteTreeW"): ([handle, wintypes.LPCWSTR], ctypes.c_long),
        (_iphlpapi, "GetBestRoute"): ([dword, dword, ctypes.POINTER(_IpForwardRow)], dword),
        (_iphlpapi, "GetIpAddrTable"): ([pointer, ctypes.POINTER(wintypes.ULONG), boolean], dword),
    }


def _declare() -> None:
    for (library, name), (argtypes, restype) in {**_process_signatures(), **_security_signatures()}.items():
        function = getattr(library, name)
        function.argtypes = argtypes
        function.restype = restype


_declare()

_SETUP_HINT = "Sandboxed execution stays disabled until this works: run setup again as the desktop user who owns the project folder."


def _check(succeeded: object, action: str) -> None:
    if not succeeded:
        code = ctypes.get_last_error()
        raise SandboxError(f"Windows call failed while trying to {action} (error {code}: {ctypes.FormatError(code)}). {_SETUP_HINT}")


def _check_status(code: int, action: str) -> None:
    if code != 0:
        raise SandboxError(f"Windows call failed while trying to {action} (error {code}: {ctypes.FormatError(code)}). {_SETUP_HINT}")


def _check_hresult(result: int, action: str) -> None:
    if result != 0:
        raise SandboxError(f"Windows call failed while trying to {action} (HRESULT {result & 0xFFFFFFFF:#010x}). {_SETUP_HINT}")


@contextlib.contextmanager
def _sid(text: str) -> Iterator[ctypes.c_void_p]:
    sid = ctypes.c_void_p()
    _check(_advapi32.ConvertStringSidToSidW(text, ctypes.byref(sid)), f"parse SID {text}")
    try:
        yield sid
    finally:
        _kernel32.LocalFree(sid)


def _sid_text(sid: int | None) -> str:
    text = ctypes.c_void_p()
    _check(_advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)), "format a SID")
    try:
        return ctypes.wstring_at(text.value)
    finally:
        _kernel32.LocalFree(text)


# --- AppContainer profiles ----------------------------------------------


def ensure_container_profile(name: str, description: str) -> str:
    """Register the AppContainer profile `name` for this user if needed; return its SID."""
    sid = ctypes.c_void_p()
    result = _userenv.CreateAppContainerProfile(name, name, description, None, 0, ctypes.byref(sid))
    if result & 0xFFFFFFFF == _ALREADY_EXISTS:
        result = _userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid))
    _check_hresult(result, f"register the AppContainer profile {name}")
    try:
        return _sid_text(sid.value)
    finally:
        _advapi32.FreeSid(sid)


def container_sid(name: str) -> str:
    """The SID of AppContainer `name`. Pure computation: registers nothing."""
    sid = ctypes.c_void_p()
    _check_hresult(_userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid)), f"derive the SID of {name}")
    try:
        return _sid_text(sid.value)
    finally:
        _advapi32.FreeSid(sid)


def delete_container_profile(name: str) -> None:
    """Remove the AppContainer profile `name` (its registry entry and its folder). Missing is fine."""
    result = _userenv.DeleteAppContainerProfile(name)
    if result & 0xFFFFFFFF not in (0, _NOT_FOUND):
        _check_hresult(result, f"delete the AppContainer profile {name}")


# --- file security -------------------------------------------------------


@dataclass(frozen=True)
class _OpenKey:
    """A registry key held open by winreg (the handle stays winreg's to close), named for messages."""

    handle: int
    name: str

    def __str__(self) -> str:
        return self.name


def _held(target: Path | RawHandle | _OpenKey) -> tuple[int, int] | None:
    """(handle, object type) of an open entry or key; None for a path, which is looked up by name."""
    if isinstance(target, RawHandle):
        return target.handle, _SE_FILE_OBJECT
    if isinstance(target, _OpenKey):
        return target.handle, _SE_REGISTRY_KEY
    return None


@contextlib.contextmanager
def _dacl(target: Path | RawHandle | _OpenKey) -> Iterator[ctypes.c_void_p]:
    """The DACL of a folder named by path, or of the entry or key an open handle holds (never looked up by name again)."""
    dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    if (held := _held(target)) is not None:
        status = _advapi32.GetSecurityInfo(held[0], held[1], _DACL_SECURITY_INFORMATION, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor))
    else:
        status = _advapi32.GetNamedSecurityInfoW(str(target), _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor))
    _check_status(status, f"read the permissions of {target}")
    try:
        yield dacl
    finally:
        _kernel32.LocalFree(descriptor)


def _set_dacl(target: Path | RawHandle | _OpenKey, acl: ctypes.c_void_p) -> int:
    if (held := _held(target)) is not None:
        return int(_advapi32.SetSecurityInfo(held[0], held[1], _DACL_SECURITY_INFORMATION, None, None, acl, None))
    return int(_advapi32.SetNamedSecurityInfoW(str(target), _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION, None, None, acl, None))


def _sid_aces(acl: ctypes.c_void_p, sid: ctypes.c_void_p, ace_type: int = _ACCESS_ALLOWED_ACE_TYPE) -> list[tuple[int, int]]:
    """(mask, flags) of every ACE of ace_type (allow by default) for sid."""
    if not acl:
        return []
    info = _AclSizeInformation()
    _check(_advapi32.GetAclInformation(acl, ctypes.byref(info), ctypes.sizeof(info), _ACL_SIZE_INFORMATION), "read an ACL")
    matches = []
    for index in range(info.AceCount):
        ace = ctypes.c_void_p()
        _check(_advapi32.GetAce(acl, index, ctypes.byref(ace)), "read an ACE")
        start = _AceStart.from_address(ace.value)
        if start.AceType == ace_type and _advapi32.EqualSid(ace.value + 8, sid):
            matches.append((int(start.Mask), int(start.AceFlags)))
    return matches


def _rewrite_dacl(target: Path | RawHandle | _OpenKey, entries: Sequence[_ExplicitAccess], action: str) -> None:
    array = (_ExplicitAccess * len(entries))(*entries)
    with _dacl(target) as old:
        new = ctypes.c_void_p()
        _check_status(_advapi32.SetEntriesInAclW(len(entries), array, old, ctypes.byref(new)), action)
        try:
            _check_status(_set_dacl(target, new), action)
        finally:
            _kernel32.LocalFree(new)


def set_sid_access(path: Path | RawHandle, sid_text: str, rights: int) -> None:
    """Replace sid's explicit ACEs on folder path (or the folder an open handle holds, written through that handle):
    rights without DELETE on the folder itself, and full rights inherited by everything in it (flows to existing
    children).

    So sid may change what the folder holds but can never delete or rename the folder. A deny-DELETE ACE does
    not do this: it was observed not to stop an AppContainer that holds an allow ACE with DELETE.
    """
    with _sid(sid_text) as sid:
        trustee = _Trustee(None, 0, _TRUSTEE_IS_SID, 0, sid)
        entries = (
            _ExplicitAccess(rights & ~DELETE_RIGHT, _SET_ACCESS, _NO_INHERITANCE, trustee),
            _ExplicitAccess(rights, _GRANT_ACCESS, _SUB_CONTAINERS_AND_OBJECTS_INHERIT | _INHERIT_ONLY, trustee),
        )
        _rewrite_dacl(path, entries, f"grant {sid_text} access to {path}")


def revoke_sid_access(path: Path, sid_text: str) -> None:
    """Remove sid's explicit ACEs on path, and what children inherited from them."""
    with _sid(sid_text) as sid:
        entry = _ExplicitAccess(0, _REVOKE_ACCESS, 0, _Trustee(None, 0, _TRUSTEE_IS_SID, 0, sid))
        _rewrite_dacl(path, (entry,), f"revoke {sid_text} access to {path}")


def sid_access(path: Path, sid_text: str) -> list[tuple[int, bool]]:
    """(rights, inherited) of each allow ACE for sid on path."""
    with _sid(sid_text) as sid, _dacl(path) as dacl:
        return [(mask, bool(flags & _INHERITED_ACE)) for mask, flags in _sid_aces(dacl, sid)]


def sid_folder_rights(path: Path | RawHandle, sid_text: str) -> tuple[int, int]:
    """(rights on the folder itself, rights inherited by what it holds) from sid's explicit allow ACEs on path
    (or on the folder an open handle holds)."""
    own = held = 0
    with _sid(sid_text) as sid, _dacl(path) as dacl:
        for mask, flags in _sid_aces(dacl, sid):
            if flags & _INHERITED_ACE:
                continue
            own |= 0 if flags & _INHERIT_ONLY else mask
            held |= mask if (flags & _SUB_CONTAINERS_AND_OBJECTS_INHERIT) == _SUB_CONTAINERS_AND_OBJECTS_INHERIT else 0
    return own, held


def _is_shut(target: Path | RawHandle | _OpenKey, sid_text: str, rights: int) -> bool:
    """Whether _shut holds on target: sid has no allow ACE there at all (explicit or inherited), and an explicit deny
    ACE covering rights that everything below inherits."""
    with _sid(sid_text) as sid, _dacl(target) as dacl:
        denied = any((mask & rights) == rights and not flags & _INHERITED_ACE
                     and (flags & _SUB_CONTAINERS_AND_OBJECTS_INHERIT) == _SUB_CONTAINERS_AND_OBJECTS_INHERIT
                     for mask, flags in _sid_aces(dacl, sid, _ACCESS_DENIED_ACE_TYPE))
        return denied and not _sid_aces(dacl, sid)


def _shut(target: Path | RawHandle | _OpenKey, sid_text: str, rights: int) -> None:
    """Remove every allow ACE for sid on target and add an explicit deny ACE for rights that everything below inherits.

    Both, because the deny alone does not hold: an AppContainer was measured writing its profile folder with the deny
    ACE in place beside the (critical) allow ACE Windows gives it there. Without the allow it is refused (error 5).
    """
    with _sid(sid_text) as sid:
        trustee = _Trustee(None, 0, _TRUSTEE_IS_SID, 0, sid)
        entries = (_ExplicitAccess(0, _REVOKE_ACCESS, _NO_INHERITANCE, trustee),
                   _ExplicitAccess(rights, _DENY_ACCESS, _SUB_CONTAINERS_AND_OBJECTS_INHERIT, trustee))
        _rewrite_dacl(target, entries, f"shut {sid_text} out of writing to {target}")


# --- an AppContainer's own storage ----------------------------------------


def container_folder(sid_text: str) -> Path:
    """The profile folder Windows gave the AppContainer sid (under %LOCALAPPDATA%\\Packages). Raises SandboxError."""
    text = ctypes.c_void_p()
    _check_hresult(_userenv.GetAppContainerFolderPath(sid_text, ctypes.byref(text)), f"find the profile folder of {sid_text}")
    try:
        return Path(ctypes.wstring_at(text.value))
    finally:
        _ole32.CoTaskMemFree(text)


def container_storage_key(sid_text: str) -> str:
    """The registry key, under HKEY_CURRENT_USER, that Windows keeps as the AppContainer sid's own storage."""
    return f"{_CONTAINER_STORAGE_ROOT}\\{sid_text}"


def lock_container_storage(sid_text: str) -> None:
    """Empty the AppContainer's profile folder and its storage key, then shut the container out of writing to either
    (_shut: its allow ACEs removed, an inheritable deny ACE added). The profile must exist. Raises SandboxError, or
    OSError when the folder or the key cannot be opened or emptied."""
    folder = container_folder(sid_text)
    with open_folder(_RAW_PREFIX + str(folder), access=FOLDER_ACCESS | _WRITE_DAC) as handle:
        empty_folder(handle)
        _shut(handle, sid_text, _LOCKED_FOLDER_RIGHTS)
    name = container_storage_key(sid_text)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, name, 0, winreg.KEY_ALL_ACCESS) as key:
        _check_status(_advapi32.RegDeleteTreeW(int(key), None), f"empty the registry key {name}")
        _shut(_OpenKey(int(key), name), sid_text, _LOCKED_KEY_RIGHTS)


def container_storage_locked(sid_text: str) -> bool:
    """Whether lock_container_storage holds on the folder and the key: each shut, the folder still empty and the key
    still without values and subkeys (anything there got past the lock). False when either is missing."""
    try:
        folder = container_folder(sid_text)
        if not _is_shut(folder, sid_text, _LOCKED_FOLDER_RIGHTS) or next(folder.iterdir(), None) is not None:
            return False
        name = container_storage_key(sid_text)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name, 0, winreg.KEY_READ) as key:
            subkeys, values, _ = winreg.QueryInfoKey(key)
            return subkeys == values == 0 and _is_shut(_OpenKey(int(key), name), sid_text, _LOCKED_KEY_RIGHTS)
    except (OSError, SandboxError):
        return False


# --- raw entries: exactly what NTFS stores, never following a link ---------


@dataclass(frozen=True)
class RawEntry:
    """One folder entry as the folder's handle lists it: the stored name, its 8.3 short name, attributes, size."""

    name: str
    short_name: str
    attributes: int
    size: int = 0

    @property
    def is_link(self) -> bool:
        """A junction, a symbolic link or any other reparse point."""
        return bool(self.attributes & _ATTRIBUTE_REPARSE_POINT)

    @property
    def is_folder(self) -> bool:
        return bool(self.attributes & _ATTRIBUTE_DIRECTORY)


@dataclass(frozen=True)
class EntryFacts:
    """What an open handle says about the entry it holds."""

    attributes: int
    links: int
    size: int = 0  # bytes of a file's content (end of file)

    @property
    def is_link(self) -> bool:
        return bool(self.attributes & _ATTRIBUTE_REPARSE_POINT)

    @property
    def is_folder(self) -> bool:
        return bool(self.attributes & _ATTRIBUTE_DIRECTORY)


class RawHandle:
    """One entry opened as itself (a link is never followed), with the raw path it was reached by, for messages."""

    def __init__(self, handle: int, raw: str) -> None:
        self.handle = handle
        self.raw = raw

    def close(self) -> None:
        if self.handle:
            _kernel32.CloseHandle(self.handle)
            self.handle = 0

    def __enter__(self) -> RawHandle:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def __str__(self) -> str:
        return self.raw


class NotAFolder(OSError):
    """A link, or an entry that is not a folder, where a plain folder was expected. is_link tells which."""

    is_link = False


class Remover(Protocol):
    """Deletes one entry: by raw path, or by the last component of raw inside the open folder parent."""

    def __call__(self, raw_path: str, parent: RawHandle | None = None, /) -> None: ...


def _last_error(action: str, path: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(0, f"cannot {action}: {ctypes.FormatError(code).strip()}", path, code)


def _nt_failure(status: int, action: str, path: str) -> OSError:
    code = _ntdll.RtlNtStatusToDosError(status)
    return OSError(0, f"cannot {action}: {ctypes.FormatError(code).strip()}", path, code)


def _child_name(raw: str) -> str:
    return raw.rsplit("\\", 1)[-1]


def open_raw(raw: str, access: int, *, parent: RawHandle | None = None, disposition: int = _FILE_OPEN, options: int = 0,
             action: str = "open") -> RawHandle:
    """A handle with exactly `access` on the entry at raw (a \\\\?\\ path), the entry itself and never a link's target.

    With parent, only raw's last component is looked up, inside the folder that handle holds open, so renaming or
    swapping any folder on the way cannot change what is opened. NtCreateFile, not CreateFileW: CreateFileW always
    asks for SYNCHRONIZE too, which an owner shut out by the entry's own DACL does not get. Raises OSError.
    """
    name = ctypes.create_unicode_buffer(_child_name(raw) if parent is not None else _NT_PREFIX + raw.removeprefix(_RAW_PREFIX))
    size = (len(name) - 1) * ctypes.sizeof(ctypes.c_wchar)
    text = _UnicodeString(size, size, ctypes.addressof(name))
    root = parent.handle if parent is not None else None
    attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), root, ctypes.pointer(text), _OBJ_CASE_INSENSITIVE, None, None)
    handle, status_block = wintypes.HANDLE(), _IoStatusBlock()
    status = _ntdll.NtCreateFile(ctypes.byref(handle), access, ctypes.byref(attributes), ctypes.byref(status_block), None, 0, _SHARE_ALL,
                                 disposition, options | _OPEN_FOR_BACKUP_INTENT | _OPEN_REPARSE_POINT, None, 0)
    if status != 0:
        raise _nt_failure(status, action, raw)
    return RawHandle(handle.value, raw)


def entry_facts(entry: RawHandle) -> EntryFacts:
    """Attributes, hard-link count and content size of the entry an open handle holds. Raises OSError."""
    basic, standard = _FileBasicInfo(), _FileStandardInfo()
    for information_class, record in ((_FILE_BASIC_INFO_CLASS, basic), (_FILE_STANDARD_INFO_CLASS, standard)):
        if not _kernel32.GetFileInformationByHandleEx(entry.handle, information_class, ctypes.byref(record), ctypes.sizeof(record)):
            raise _last_error("read the attributes of", entry.raw)
    return EntryFacts(int(basic.FileAttributes), int(standard.NumberOfLinks), int(standard.EndOfFile))


def open_folder(raw: str, *, parent: RawHandle | None = None, create: bool = False, access: int = FOLDER_ACCESS) -> RawHandle:
    """Open a folder as itself to list it, created when missing if create, and check through the handle that it is a
    plain folder. Raises NotAFolder for a link or a file, OSError when it cannot be opened."""
    options = _FILE_SYNCHRONOUS_IO_NONALERT | (_FILE_DIRECTORY_FILE if create else 0)
    entry = open_raw(raw, access | FOLDER_ACCESS, parent=parent, disposition=_FILE_OPEN_IF if create else _FILE_OPEN, options=options,
                     action="open the folder")
    try:
        facts = entry_facts(entry)
    except OSError:
        entry.close()
        raise
    if facts.is_link or not facts.is_folder:
        entry.close()
        error = NotAFolder(0, f"{'a link' if facts.is_link else 'a file'} where a plain folder was expected", raw, _ERROR_DIRECTORY)
        error.is_link = facts.is_link
        raise error
    return entry


def final_path(entry: RawHandle) -> str:
    """Where the entry an open handle holds is now, as a \\\\?\\ path. Raises OSError."""
    buffer = ctypes.create_unicode_buffer(_FINAL_PATH_CHARACTERS)
    if not _kernel32.GetFinalPathNameByHandleW(entry.handle, buffer, _FINAL_PATH_CHARACTERS, 0):
        raise _last_error("find where an open folder is", entry.raw)
    return buffer.value


def _directory_records(data: bytes) -> list[RawEntry]:
    """Parse FILE_ID_BOTH_DIR_INFO records: size at 40, attributes and name length at 56, short name at 68, name at 104."""
    entries, offset = [], 0
    while True:
        following, size = struct.unpack_from("<I", data, offset)[0], struct.unpack_from("<q", data, offset + 40)[0]
        attributes, name_length = struct.unpack_from("<II", data, offset + 56)
        short = data[offset + 70:offset + 70 + data[offset + 68]].decode("utf-16-le", "surrogatepass")
        name = data[offset + 104:offset + 104 + name_length].decode("utf-16-le", "surrogatepass")
        if name not in (".", ".."):
            entries.append(RawEntry(name, short, attributes, size))
        if not following:
            return entries
        offset += following


def _directory_batch(folder: RawHandle, information_class: int) -> list[RawEntry] | None:
    buffer = ctypes.create_string_buffer(_LISTING_BUFFER_BYTES)
    if not _kernel32.GetFileInformationByHandleEx(folder.handle, information_class, buffer, _LISTING_BUFFER_BYTES):
        if ctypes.get_last_error() in (_ERROR_NO_MORE_FILES, _ERROR_FILE_NOT_FOUND):
            return None
        raise _last_error("list the folder", folder.raw)
    return _directory_records(buffer.raw)


def iter_children(folder: RawHandle) -> Iterator[RawEntry]:
    """Every entry of an open folder but . and .., read through its handle one batch at a time. Raises OSError."""
    information_class = _FILE_ID_BOTH_DIRECTORY_RESTART_CLASS
    while (batch := _directory_batch(folder, information_class)) is not None:
        information_class = _FILE_ID_BOTH_DIRECTORY_INFO_CLASS
        yield from batch


def _stream_records(data: bytes) -> list[tuple[str, int]]:
    """Parse FILE_STREAM_INFO records: name length at 4, size at 8, name at 24."""
    streams, offset = [], 0
    while True:
        following, name_length, size = struct.unpack_from("<IIq", data, offset)
        name = data[offset + 24:offset + 24 + name_length].decode("utf-16-le", "surrogatepass")
        if name.endswith(":$DATA"):
            streams.append((name, size))
        if not following:
            return streams
        offset += following


def stream_sizes(entry: RawHandle) -> list[tuple[str, int]]:
    """(name, bytes) of every $DATA stream of an open entry: '::$DATA' is a file's content, ':x:$DATA' a named stream."""
    size = 4096
    while True:
        buffer = ctypes.create_string_buffer(size)
        if _kernel32.GetFileInformationByHandleEx(entry.handle, _FILE_STREAM_INFO_CLASS, buffer, size):
            return _stream_records(buffer.raw)
        code = ctypes.get_last_error()
        if code == _ERROR_HANDLE_EOF:
            return []
        if code not in (_ERROR_MORE_DATA, _ERROR_INSUFFICIENT_BUFFER) or size >= _STREAM_BUFFER_LIMIT:
            raise _last_error("list the data streams of", entry.raw)
        size *= 4


def stream_sizes_at(raw: str) -> list[tuple[str, int]]:
    """stream_sizes of the entry at a raw path (opened as itself)."""
    with open_raw(raw, _FILE_READ_ATTRIBUTES, action="open to list the data streams of") as entry:
        return stream_sizes(entry)


def is_case_sensitive(folder: RawHandle) -> bool:
    """True when an open folder is flagged case-sensitive (two names differing only in case may coexist in it)."""
    flags = wintypes.DWORD()
    if not _kernel32.GetFileInformationByHandleEx(folder.handle, _FILE_CASE_SENSITIVE_INFO_CLASS, ctypes.byref(flags), ctypes.sizeof(flags)):
        return False
    return bool(flags.value & _CASE_SENSITIVE_FOLDER)


def clear_case_sensitive(raw: str, parent: RawHandle) -> None:
    """Clear the case-sensitive flag of the folder raw names inside parent. Raises OSError, for example when two of its
    names differ only in case."""
    with open_raw(raw, _FILE_WRITE_ATTRIBUTES, parent=parent, options=_FILE_DIRECTORY_FILE, action="open to clear the case flag of") as folder:
        flags = wintypes.DWORD(0)
        if not _kernel32.SetFileInformationByHandle(folder.handle, _FILE_CASE_SENSITIVE_INFO_CLASS, ctypes.byref(flags), ctypes.sizeof(flags)):
            raise _last_error("clear the case-sensitive flag of", raw)


# --- permissions of open entries ---------------------------------------------


@functools.cache
def _process_token() -> int:
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise _last_error("open the core's own access token", "")
    return int(token.value)


@functools.cache
def current_user_sid() -> str:
    """The SID of the user the core runs as."""
    needed = wintypes.DWORD()
    _advapi32.GetTokenInformation(_process_token(), _TOKEN_USER_CLASS, None, 0, ctypes.byref(needed))
    buffer = ctypes.create_string_buffer(needed.value)
    if not _advapi32.GetTokenInformation(_process_token(), _TOKEN_USER_CLASS, buffer, needed.value, ctypes.byref(needed)):
        raise _last_error("read the core's own user", "")
    return _sid_text(ctypes.c_void_p.from_buffer(buffer).value)


def _ace_list(acl: int | None, where: str) -> list[bytes]:
    """The ACEs of an ACL as bytes, the INHERITED flag cleared: it records where an ACE came from, not what it grants,
    and a folder whose own DACL lacks the auto-inherit mark hands ACEs down without it."""
    info = _AclSizeInformation()
    if not _advapi32.GetAclInformation(acl, ctypes.byref(info), ctypes.sizeof(info), _ACL_SIZE_INFORMATION):
        raise _last_error("read the permission list of", where)
    aces = []
    for index in range(info.AceCount):
        ace = ctypes.c_void_p()
        if not _advapi32.GetAce(acl, index, ctypes.byref(ace)):
            raise _last_error("read a permission entry of", where)
        data = ctypes.string_at(ace.value, _AceStart.from_address(ace.value).AceSize)
        aces.append(bytes((data[0], data[1] & ~_INHERITED_ACE & 0xFF)) + data[2:])
    return aces


def _descriptor_aces(descriptor: int | None, where: str) -> list[bytes] | None:
    """The ACEs of a descriptor's DACL; None when it has no DACL at all (which grants everyone everything)."""
    present, dacl, defaulted = wintypes.BOOL(), ctypes.c_void_p(), wintypes.BOOL()
    if not _advapi32.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
        raise _last_error("read the DACL of", where)
    return _ace_list(dacl.value, where) if present.value and dacl.value else None


class Security:
    """The owner, group and DACL of the entry an open handle holds (a self-relative security descriptor)."""

    def __init__(self, data: ctypes.Array, where: str) -> None:
        self._data = data
        self._where = where

    @classmethod
    def of(cls, entry: RawHandle) -> Security:
        """Read through a handle opened with READ_CONTROL. Raises OSError."""
        information, needed = _OWNER_SECURITY_INFORMATION | _GROUP_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION, wintypes.DWORD()
        _advapi32.GetKernelObjectSecurity(entry.handle, information, None, 0, ctypes.byref(needed))
        data = ctypes.create_string_buffer(max(needed.value, 1))
        if not _advapi32.GetKernelObjectSecurity(entry.handle, information, data, needed.value, ctypes.byref(needed)):
            raise _last_error("read the permissions of", entry.raw)
        return cls(data, entry.raw)

    def _sid_pointer(self, getter: Callable[..., bool]) -> int | None:
        sid, defaulted = ctypes.c_void_p(), wintypes.BOOL()
        if not getter(self._data, ctypes.byref(sid), ctypes.byref(defaulted)):
            raise _last_error("read the owner of", self._where)
        return sid.value

    @property
    def owner(self) -> str:
        return _sid_text(self._sid_pointer(_advapi32.GetSecurityDescriptorOwner))

    @property
    def group(self) -> str:
        return _sid_text(self._sid_pointer(_advapi32.GetSecurityDescriptorGroup))

    @property
    def protected(self) -> bool:
        control, revision = wintypes.WORD(), wintypes.DWORD()
        if not _advapi32.GetSecurityDescriptorControl(self._data, ctypes.byref(control), ctypes.byref(revision)):
            raise _last_error("read the permission flags of", self._where)
        return bool(control.value & _SE_DACL_PROTECTED)

    def aces(self) -> list[bytes] | None:
        return _descriptor_aces(ctypes.addressof(self._data), self._where)

    def handed_down(self, child: Security, folder: bool) -> list[bytes]:
        """The ACEs this folder hands down to a new file (or folder) owned like child: what inheriting alone gives."""
        creator = ctypes.create_string_buffer(64)
        if not _advapi32.InitializeSecurityDescriptor(creator, 1):
            raise _last_error("build a security descriptor for", child._where)
        _advapi32.SetSecurityDescriptorOwner(creator, child._sid_pointer(_advapi32.GetSecurityDescriptorOwner), False)
        _advapi32.SetSecurityDescriptorGroup(creator, child._sid_pointer(_advapi32.GetSecurityDescriptorGroup), False)
        new, mapping = ctypes.c_void_p(), _GenericMapping(*_FILE_GENERIC_RIGHTS)
        # No token: owner and group come from child, and with a token Windows refuses folders carrying an OWNER RIGHTS ACE.
        if not _advapi32.CreatePrivateObjectSecurityEx(self._data, creator, ctypes.byref(new), None, folder, _SEF_INHERIT_WITHOUT_CHECKS,
                                                       None, ctypes.byref(mapping)):
            raise _last_error("work out the inherited permissions of", child._where)
        try:
            return _descriptor_aces(new.value, child._where) or []
        finally:
            _advapi32.DestroyPrivateObjectSecurity(ctypes.byref(new))


def reclaim(raw_path: str, parent: RawHandle | None = None) -> None:
    """Reset one entry's permissions to inherited only (the link itself, never its target): no explicit entry, no
    protection, exactly what its folder hands down, which also flows on into what a folder holds.

    Sandboxed code can create a file or folder whose own DACL shuts the core out or lets other containers in. The
    core's user owns it, and an owner may rewrite the DACL unless an OWNER RIGHTS entry took that away. Raises OSError.
    """
    with open_raw(raw_path, _WRITE_DAC | _READ_CONTROL, parent=parent, action="open to repair the permissions of") as entry:
        acl = ctypes.create_string_buffer(64)
        _check(_advapi32.InitializeAcl(acl, ctypes.sizeof(acl), _ACL_REVISION), "build an empty ACL")
        status = _advapi32.SetSecurityInfo(entry.handle, _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION | _UNPROTECTED_DACL_SECURITY_INFORMATION,
                                           None, None, acl, None)
        if status != 0:
            raise OSError(0, f"cannot repair the permissions: {ctypes.FormatError(status).strip()}", raw_path, status)


def reclaiming(action: Callable[[], T], raw: str, parent: RawHandle | None = None) -> T:
    """Run action on the entry at raw; when the entry's own permissions shut the core out, reset them once and retry."""
    try:
        return action()
    except PermissionError as denied:
        try:
            reclaim(raw, parent)
        except OSError:
            raise denied from None
        return action()


# --- changing entries through handles ------------------------------------------


def _clear_attributes(raw_path: str, parent: RawHandle | None) -> None:
    """Clear read-only, hidden and system through a separate open; what fails here the caller's delete reports."""
    try:
        with open_raw(raw_path, _FILE_WRITE_ATTRIBUTES, parent=parent, action="open to clear the attributes of") as entry:
            plain = _FileBasicInfo(0, 0, 0, 0, _ATTRIBUTE_NORMAL)
            _kernel32.SetFileInformationByHandle(entry.handle, _FILE_BASIC_INFO_CLASS, ctypes.byref(plain), ctypes.sizeof(plain))
    except OSError:
        return


def remove_raw(raw_path: str, parent: RawHandle | None = None) -> None:
    """Delete one file, empty folder, link (the link itself, never its target) or named stream by raw path, or with
    parent by raw's last component inside that open folder.

    Only DELETE is asked for: the folder's delete-child right is then enough even when the entry's own DACL shuts the
    core out. POSIX semantics take the name away at once and read-only is ignored; only where that is refused are the
    attributes cleared, through a separate open, and the classic delete used. Raises OSError when it cannot.
    """
    with open_raw(raw_path, DELETE_RIGHT, parent=parent, action="open for deletion") as entry:
        flags = wintypes.DWORD(_DISPOSITION_DELETE_POSIX_IGNORE_READONLY)
        if _kernel32.SetFileInformationByHandle(entry.handle, _FILE_DISPOSITION_INFO_EX_CLASS, ctypes.byref(flags), ctypes.sizeof(flags)):
            return
        _clear_attributes(raw_path, parent)
        delete = ctypes.c_ubyte(1)
        if not _kernel32.SetFileInformationByHandle(entry.handle, _FILE_DISPOSITION_INFO_CLASS, ctypes.byref(delete), ctypes.sizeof(delete)):
            raise _last_error("delete", raw_path)


def _rename(entry: RawHandle, target: str, root: RawHandle | None, replace: bool = False) -> None:
    """Give an entry opened with DELETE a new name: relative to root's folder, or a full raw path when root is None.

    NtSetInformationFile, not SetFileInformationByHandle, which refuses a relative name. POSIX semantics, so with replace
    the name is taken over at once even while the old entry is open."""
    name = (target if root is not None else _NT_PREFIX + target.removeprefix(_RAW_PREFIX)).encode("utf-16-le", "surrogatepass")
    offset = _RenameHeader.FileNameLength.offset + ctypes.sizeof(wintypes.DWORD)
    buffer = ctypes.create_string_buffer(max(offset + len(name) + 2, ctypes.sizeof(_RenameHeader)))
    header = _RenameHeader.from_buffer(buffer)
    header.Flags = _RENAME_POSIX_IGNORE_READONLY | (_RENAME_REPLACE_IF_EXISTS if replace else 0)
    header.RootDirectory, header.FileNameLength = (root.handle if root is not None else None), len(name)
    ctypes.memmove(ctypes.addressof(buffer) + offset, name, len(name))
    status = _ntdll.NtSetInformationFile(entry.handle, ctypes.byref(_IoStatusBlock()), buffer, len(buffer), _FILE_RENAME_INFORMATION_EX)
    if status != 0:
        raise _nt_failure(status, f"rename to {target}", entry.raw)


def rename_child(raw_source: str, raw_target: str) -> None:
    """Move the entry at raw_source (itself, a link as the link) to the new raw path raw_target.

    The source's folder is opened first and checked to be a plain folder, and the source opened inside it, so a
    swapped folder on the way cannot make it move something else. Raises OSError (NotAFolder for a swapped folder).
    """
    with open_folder(raw_source.rsplit("\\", 1)[0], access=FOLDER_ACCESS) as folder, \
            open_raw(raw_source, DELETE_RIGHT | _SYNCHRONIZE, parent=folder, action="open to move") as entry:
        _rename(entry, raw_target, None)


def move_into(raw_source: str, folder: RawHandle, name: str) -> None:
    """Move the entry at raw_source to name directly inside the folder an open handle holds (never replacing).

    The target is named relative to that handle, so no link on the way to it can redirect the move. Raises OSError
    (FileExistsError style collision when name is taken)."""
    with open_folder(raw_source.rsplit("\\", 1)[0], access=FOLDER_ACCESS) as parent, \
            open_raw(raw_source, DELETE_RIGHT | _SYNCHRONIZE, parent=parent, action="open to move") as entry:
        _rename(entry, name, folder)


def open_inside(root: RawHandle, names: Sequence[str], *, create: bool = False) -> RawHandle:
    """The folder reached from root through names, each opened as a plain folder relative to the one before it
    (made when missing if create). Returns root itself for no names. Raises NotAFolder when a component is a link
    or a file, OSError when one cannot be opened."""
    current, opened = root, []
    try:
        for name in names:
            current = open_folder(f"{current.raw}\\{name}", parent=current, create=create)
            opened.append(current)
    except OSError:
        for handle in opened:
            handle.close()
        raise
    for handle in opened[:-1]:
        handle.close()
    return current


def _copy_bytes(source: RawHandle, target: RawHandle, tick: Callable[[], None]) -> None:
    buffer, done = ctypes.create_string_buffer(_COPY_CHUNK_BYTES), wintypes.DWORD()
    while True:
        if not _kernel32.ReadFile(source.handle, buffer, _COPY_CHUNK_BYTES, ctypes.byref(done), None):
            raise _last_error("read", source.raw)
        if not done.value:
            return
        count = done.value
        if not _kernel32.WriteFile(target.handle, buffer, count, ctypes.byref(done), None) or done.value != count:
            raise _last_error("write", target.raw)
        tick()


_SEQUENTIAL_FILE = _FILE_NON_DIRECTORY_FILE | _FILE_SYNCHRONOUS_IO_NONALERT


def _discard(target: RawHandle) -> None:
    """Delete a file the core is writing through its open handle (a copy that failed part way)."""
    _kernel32.SetFileInformationByHandle(target.handle, _FILE_DISPOSITION_INFO_EX_CLASS,
                                         ctypes.byref(wintypes.DWORD(_DISPOSITION_DELETE_POSIX_IGNORE_READONLY)), 4)


def _create_file(raw: str, parent: RawHandle, action: str) -> RawHandle:
    """A new file at raw's last component inside the open folder parent, open to write; an existing name is never
    replaced. Raises OSError."""
    return open_raw(raw, _GENERIC_WRITE | DELETE_RIGHT | _SYNCHRONIZE, parent=parent, disposition=_FILE_CREATE,
                    options=_SEQUENTIAL_FILE, action=action)


def open_to_read(folder: RawHandle, name: str) -> RawHandle:
    """The file name inside the open folder, opened as itself (a link is opened as the link, never followed) to read
    its content and attributes. Raises OSError, also when name is a folder."""
    return open_raw(f"{folder.raw}\\{name}", _FILE_READ_DATA | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE, parent=folder,
                    options=_SEQUENTIAL_FILE, action="open to read")


def copy_into(source: RawHandle, folder: RawHandle, name: str, tick: Callable[[], None] | None = None) -> None:
    """Copy the content of an open file (open_to_read) to a new file name inside the open folder. An existing name is
    never replaced, and a copy that fails part way is deleted. Raises OSError."""
    with _create_file(f"{folder.raw}\\{name}", folder, "create a copy at") as target:
        try:
            _copy_bytes(source, target, tick or _no_tick)
        except OSError:
            _discard(target)
            raise


def read_content(entry: RawHandle, limit: int) -> bytes:
    """Up to limit bytes of an open file (open_to_read), from where its handle stands. Raises OSError."""
    buffer, done, parts, total = ctypes.create_string_buffer(_COPY_CHUNK_BYTES), wintypes.DWORD(), [], 0
    while total < limit:
        if not _kernel32.ReadFile(entry.handle, buffer, min(_COPY_CHUNK_BYTES, limit - total), ctypes.byref(done), None):
            raise _last_error("read", entry.raw)
        if not done.value:
            break
        parts.append(buffer.raw[:done.value])
        total += done.value
    return b"".join(parts)


def _write_all(target: RawHandle, data: bytes) -> None:
    done = wintypes.DWORD()
    for start in range(0, len(data), _COPY_CHUNK_BYTES):
        chunk = data[start:start + _COPY_CHUNK_BYTES]
        if not _kernel32.WriteFile(target.handle, chunk, len(chunk), ctypes.byref(done), None) or done.value != len(chunk):
            raise _last_error("write", target.raw)


def replace_content(folder: RawHandle, name: str, data: bytes) -> None:
    """Put data at name inside the open folder: written to a new file beside it, which then takes the name over in one
    rename, so a link that held the name is replaced as a link and never written through. A new file that fails part
    way is deleted and the name keeps what it held. Raises OSError (also when name is a folder)."""
    with _create_file(f"{folder.raw}\\{name}.organism-new-{secrets.token_hex(4)}", folder, "create a new file at") as target:
        try:
            _write_all(target, data)
            _rename(target, name, folder, replace=True)
        except OSError:
            _discard(target)
            raise


def private_copy(raw: str, parent: RawHandle, tick: Callable[[], None]) -> None:
    """Give a file that has more than one name (a hard link) a content of its own: its bytes are copied to a new file
    beside it, which then takes over the name in one rename. The other names keep the old file. Raises OSError, and
    then the name still holds the old file."""
    temporary = f"{raw}.organism-copy-{secrets.token_hex(4)}"
    with open_raw(raw, _FILE_READ_DATA | _SYNCHRONIZE, parent=parent, options=_SEQUENTIAL_FILE, action="open to copy") as source, \
            _create_file(temporary, parent, "create a private copy of") as target:
        try:
            _copy_bytes(source, target, tick)
            source.close()
            _rename(target, _child_name(raw), parent, replace=True)
        except OSError:
            _discard(target)
            raise


# --- pinned walks: every folder open while what it holds is handled ---------------


@dataclass
class Frame:
    """One folder of a pinned walk: open as itself, its entries read through that handle."""

    relative: str
    folder: RawHandle
    entries: Iterator[RawEntry]
    error: OSError | None = None

    @property
    def raw(self) -> str:
        return self.folder.raw

    def next_entry(self) -> RawEntry | None:
        """The next entry, or None at the end (a listing that broke off keeps its error)."""
        try:
            return next(self.entries, None)
        except OSError as error:
            self.error = error
            return None


def folder_frame(relative: str, folder: RawHandle) -> Frame:
    return Frame(relative, folder, iter_children(folder))


class PinnedWalk:
    """Depth first over open folders. A folder stays open while its entries are handled, and each child is opened
    relative to it, so renaming or swapping any name meanwhile cannot redirect the walk anywhere else.

    Iterating yields (frame, entry) for each entry, then (frame, None) once the frame is done; it has then left the
    walk, and the caller closes it (top is its parent)."""

    def __init__(self, root: Frame) -> None:
        self._stack = [root]

    def __iter__(self) -> Iterator[tuple[Frame, RawEntry | None]]:
        while self._stack:
            frame = self._stack[-1]
            entry = frame.next_entry()
            if entry is None:
                self._stack.pop()
            yield frame, entry

    @property
    def top(self) -> Frame | None:
        return self._stack[-1] if self._stack else None

    def enter(self, frame: Frame) -> None:
        self._stack.append(frame)

    def unwind(self, inside: Callable[[str], bool]) -> None:
        """Close and leave every open folder whose relative path satisfies inside (the deepest ones)."""
        while self._stack and inside(self._stack[-1].relative):
            self._stack.pop().folder.close()

    def close(self) -> None:
        while self._stack:
            self._stack.pop().folder.close()


def _no_tick() -> None:
    return None


def _open_or_remove(raw: str, parent: RawHandle | None, remover: Remover) -> RawHandle | None:
    """Open the folder at raw to empty it, or remove it at once and return None: a link or a file is removed as itself,
    and a folder the core may not even list can still go when it is empty (through its folder's delete-child right)."""
    try:
        return reclaiming(functools.partial(open_folder, raw, parent=parent), raw, parent)
    except NotAFolder:
        reclaiming(functools.partial(remover, raw, parent), raw, parent)
    except PermissionError as denied:
        try:
            remover(raw, parent)
        except OSError:
            raise denied from None
    return None


def _delete_child(walk: PinnedWalk, frame: Frame, entry: RawEntry, remover: Remover) -> None:
    child = f"{frame.raw}\\{entry.name}"
    if not entry.is_folder or entry.is_link:
        reclaiming(functools.partial(remover, child, frame.folder), child, frame.folder)
        return
    folder = _open_or_remove(child, frame.folder, remover)
    if folder is not None:
        walk.enter(folder_frame(entry.name, folder))


def empty_folder(folder: RawHandle, remover: Remover = remove_raw, keep: frozenset[str] = frozenset(),
                 tick: Callable[[], None] | None = None) -> None:
    """Delete everything the open folder holds, each entry reached relative to its handle; the folder itself stays.
    A plain folder whose name is exactly in keep stays too (a link, a file or another spelling of that name goes).
    tick() is called for every entry, so a folder of many empty files still beats. Raises OSError when something
    cannot be deleted."""
    pulse = tick or _no_tick
    for entry in list(iter_children(folder)):
        pulse()
        if entry.is_folder and not entry.is_link and entry.name in keep:
            continue
        delete_tree(f"{folder.raw}\\{entry.name}", parent=folder, remover=remover, tick=pulse)


def delete_tree(raw: str, *, parent: RawHandle | None = None, remover: Remover = remove_raw, tick: Callable[[], None] | None = None) -> None:
    """Delete a folder and everything in it (raw's last component inside the open folder parent, when given).

    Each folder is opened once as itself and checked through the handle; what it holds is deleted relative to that
    handle, so a folder renamed or swapped for a link meanwhile can never send a delete anywhere else, and links are
    removed as links. tick() is called for every entry. Raises OSError when something cannot be deleted.
    """
    pulse = tick or _no_tick
    root = _open_or_remove(raw, parent, remover)
    if root is None:
        return
    walk = PinnedWalk(folder_frame("", root))
    try:
        for frame, entry in walk:
            pulse()
            if entry is not None:
                _delete_child(walk, frame, entry, remover)
                continue
            frame.folder.close()
            if frame.error is not None:
                raise frame.error
            holder = walk.top.folder if walk.top is not None else parent
            reclaiming(functools.partial(remover, frame.raw, holder), frame.raw, holder)
    finally:
        walk.close()


# --- who holds a file open --------------------------------------------------


def _holder_list(session: int) -> list[str]:
    needed, count, reasons = ctypes.c_uint(), ctypes.c_uint(_HOLDER_SAMPLE), wintypes.DWORD()
    infos = (_RmProcessInfo * _HOLDER_SAMPLE)()
    if _rstrtmgr.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons)) not in (0, _ERROR_MORE_DATA):
        return []
    return [f"{info.strAppName or 'a process'} (pid {info.Process.dwProcessId})" for info in infos[:count.value]]


def file_holders(paths: Sequence[str]) -> list[str]:
    """'name (pid N)' for each process the Restart Manager sees holding one of paths open; empty when none or unknown."""
    plain = [path.removeprefix(_RAW_PREFIX) for path in paths if len(path.removeprefix(_RAW_PREFIX)) < 260]
    session, key = wintypes.DWORD(), ctypes.create_unicode_buffer(64)
    if not plain or _rstrtmgr.RmStartSession(ctypes.byref(session), 0, key) != 0:
        return []
    try:
        names = (wintypes.LPCWSTR * len(plain))(*plain)
        if _rstrtmgr.RmRegisterResources(session.value, len(plain), names, 0, None, 0, None) != 0:
            return []
        return list(dict.fromkeys(_holder_list(session.value)))
    finally:
        _rstrtmgr.RmEndSession(session.value)


# --- processes -----------------------------------------------------------


@dataclass(frozen=True)
class JobLimits:
    """Budgets for everything the organism runs: total memory, memory per process, processes at once."""

    job_limit_mb: int
    process_limit_mb: int
    max_processes: int


# The shared job holds the total memory and process-count limits; each run's own job (nested inside it)
# holds the per-process limit, so Windows reports a per-process hit to that run's port, and exists so a
# timeout ends exactly that run's tree.
_COMMON_FLAGS = _JOB_KILL_ON_JOB_CLOSE | _JOB_DIE_ON_UNHANDLED_EXCEPTION | _JOB_LIMIT_PRIORITY_CLASS
_RUN_FLAGS = _COMMON_FLAGS | _JOB_LIMIT_PROCESS_MEMORY
_SHARED_FLAGS = _COMMON_FLAGS | _JOB_LIMIT_ACTIVE_PROCESS | _JOB_LIMIT_JOB_MEMORY
_SHARED_MESSAGES = frozenset({"active process", "job memory"})
_ALONE_FLAGS = _SHARED_FLAGS | _JOB_LIMIT_PROCESS_MEMORY  # a job of its own: every limit, nested in nothing


def _limit_information(limits: JobLimits, flags: int, priority: int = _BELOW_NORMAL_PRIORITY_CLASS) -> _ExtendedLimit:
    information = _ExtendedLimit()
    basic = information.BasicLimitInformation
    basic.LimitFlags = flags
    basic.ActiveProcessLimit = limits.max_processes
    basic.PriorityClass = priority
    information.ProcessMemoryLimit = limits.process_limit_mb * _MEGABYTE
    information.JobMemoryLimit = limits.job_limit_mb * _MEGABYTE
    return information


def _set_limits(job: int, information: _ExtendedLimit) -> None:
    _check(_kernel32.SetInformationJobObject(job, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(information), ctypes.sizeof(information)), "set the job's limits")


def _limited_job(information: _ExtendedLimit) -> tuple[int, int]:
    """A kill-on-close job with the given limits, and the completion port that reports limit hits."""
    job = _kernel32.CreateJobObjectW(None, None)
    _check(job, "create a job object")
    port = _kernel32.CreateIoCompletionPort(_INVALID_HANDLE_VALUE, None, 0, 1)
    try:
        _check(port, "create the job's completion port")
        _set_limits(job, information)
        link = _CompletionPortLink(None, port)
        _check(_kernel32.SetInformationJobObject(job, _JOB_ASSOCIATE_COMPLETION_PORT, ctypes.byref(link), ctypes.sizeof(link)), "link the job to its completion port")
    except SandboxError:
        _close_handles(job, port)
        raise
    return job, port


def _job_active(job: int) -> int | None:
    """How many processes job holds now (nested jobs included), or None when Windows cannot say."""
    information = _BasicAccounting()
    if not _kernel32.QueryInformationJobObject(job, _JOB_BASIC_ACCOUNTING_INFORMATION, ctypes.byref(information),
                                               ctypes.sizeof(information), None):
        return None
    return int(information.ActiveProcesses)


def _end_job(job: int, exit_code: int, timeout_s: float) -> int | None:
    """Terminate every process in job, again until Windows reports none left or timeout_s passed; termination is
    asynchronous, so a process may hold its files a moment after the first call. Returns how many are still active
    (0 when all ended), or None when Windows cannot count them."""
    deadline = time.monotonic() + timeout_s
    while True:
        _kernel32.TerminateJobObject(job, exit_code)
        left = _job_active(job)
        if not left or time.monotonic() >= deadline:
            return left
        time.sleep(_QUIESCE_POLL_S)


def _close_handles(*handles: int) -> None:
    for handle in handles:
        if handle:
            _kernel32.CloseHandle(handle)


def _drain_port(port: int) -> list[str]:
    """Names of the limits reported on a job's completion port since the last drain, in order."""
    names: list[str] = []
    message, key, overlapped = wintypes.DWORD(), ctypes.c_size_t(), ctypes.c_void_p()
    while _kernel32.GetQueuedCompletionStatus(port, ctypes.byref(message), ctypes.byref(key), ctypes.byref(overlapped), 0):
        name = _MESSAGE_LIMITS.get(int(message.value))
        if name:
            names.append(name)
    return names


class SharedJob:
    """The one job object that holds everything the organism runs (DESIGN.md section 3, RAM).

    Total memory and the process count are limited here, across every concurrent run. Its limits can be
    changed while it lives. Closing it (or the core exiting) ends whatever still runs inside.

    With a parent it is a group inside that job instead: it holds no total of its own (the parent's total covers
    every group in it), and exists so end_all ends exactly the processes of this group.
    """

    _HISTORY = 64

    def __init__(self, limits: JobLimits, parent: SharedJob | None = None) -> None:
        self._flags = _SHARED_FLAGS if parent is None else _COMMON_FLAGS
        self._parent = parent
        self._job, self._port = _limited_job(_limit_information(limits, self._flags))
        self._limits = limits
        self._lock = threading.Lock()
        self._hits: collections.deque[tuple[int, str]] = collections.deque(maxlen=self._HISTORY)
        self._sequence = 0
        self._finalizer = weakref.finalize(self, _close_handles, self._job, self._port)

    @property
    def handle(self) -> int:
        return self._job

    def chain(self) -> list[int]:
        """This job's handle after every parent's, outermost first: the order a new process joins them in, so each
        job nests inside the one before it."""
        return [*(self._parent.chain() if self._parent is not None else []), self._job]

    def apply(self, limits: JobLimits) -> None:
        """Change the limits of the live job when they differ from the ones in force."""
        with self._lock:
            if limits != self._limits:
                _set_limits(self._job, _limit_information(limits, self._flags))
                self._limits = limits

    def mark(self) -> int:
        """A position in the limit-hit history; hits_since(mark) reports what happened after it."""
        with self._lock:
            self._collect()
            return self._sequence

    def hits_since(self, mark: int) -> list[str]:
        """Shared limits hit by any run since mark (every run in flight shares the blame for the total)."""
        with self._lock:
            self._collect()
            return list(dict.fromkeys(name for sequence, name in self._hits if sequence > mark))

    def _collect(self) -> None:
        for name in _drain_port(self._port):
            if name in _SHARED_MESSAGES:
                self._sequence += 1
                self._hits.append((self._sequence, name))

    def active_processes(self) -> int:
        """How many processes the job holds now, its nested run jobs included."""
        active = _job_active(self._job)
        _check(active is not None, "count the processes in the job")
        return int(active)  # type: ignore[arg-type]

    def end_all(self, exit_code: int, timeout_s: float) -> int:
        """Terminate every process in the job, nested jobs included, again until Windows reports none left or
        timeout_s passed. A process cannot ignore this. Returns how many are still active (0 when all ended)."""
        left = _end_job(self._job, exit_code, timeout_s)
        _check(left is not None, "count the processes in the job")
        return int(left)  # type: ignore[arg-type]

    def close(self) -> None:
        self._finalizer()


def _environment_block(env: dict[str, str]) -> ctypes.Array:
    pairs = sorted(env.items(), key=lambda item: item[0].upper())
    text = "".join(f"{key}={value}\0" for key, value in pairs) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


class _AttributeList:
    """A PROC_THREAD_ATTRIBUTE_LIST that keeps every value it points at alive."""

    def __init__(self, count: int) -> None:
        size = ctypes.c_size_t()
        _kernel32.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(size))
        self._buffer = ctypes.create_string_buffer(size.value)
        _check(_kernel32.InitializeProcThreadAttributeList(self._buffer, count, 0, ctypes.byref(size)), "build the process attribute list")
        self._values: list[object] = []

    def add(self, attribute: int, value: ctypes.Structure | ctypes.Array) -> None:
        self._values.append(value)
        _check(_kernel32.UpdateProcThreadAttribute(
            self._buffer, 0, attribute, ctypes.addressof(value), ctypes.sizeof(value), None, None), f"set process attribute {attribute:#x}")

    def keep(self, value: object) -> None:
        """Hold memory that an attribute value points into."""
        self._values.append(value)

    @property
    def pointer(self) -> int:
        return ctypes.addressof(self._buffer)

    def close(self) -> None:
        _kernel32.DeleteProcThreadAttributeList(self._buffer)


@dataclass(frozen=True)
class StdHandles:
    """OS handles (from msvcrt.get_osfhandle) the child uses as stdin, stdout and stderr."""

    stdin: int
    stdout: int
    stderr: int

    def all(self) -> list[int]:
        return sorted({self.stdin, self.stdout, self.stderr})


@dataclass(frozen=True)
class ContainerLaunch:
    """Everything needed to start one contained process."""

    argv: list[str]
    cwd: Path
    env: dict[str, str]
    std: StdHandles
    container_sid: str
    capability_sids: Sequence[str]
    limits: JobLimits


@dataclass(frozen=True)
class JobLaunch:
    """Everything needed to start one process of the core's own (no AppContainer) in a limited job of its own."""

    argv: list[str]
    cwd: Path
    env: dict[str, str]
    std: StdHandles
    limits: JobLimits


class ContainedProcess:
    """A running process tree in its own job, nested in the shared job. Closing it ends whatever is left of the tree."""

    def __init__(self, process: int, job: int, port: int, pid: int) -> None:
        self._process = process
        self._job = job
        self._port = port
        self.pid = pid

    def limits_hit(self) -> list[str]:
        """Names of this run's own job limits the tree ran into so far (drains the job's notifications)."""
        return list(dict.fromkeys(_drain_port(self._port)))

    def peak_memory_mb(self) -> float:
        """Peak committed memory of this run's whole tree, in megabytes."""
        information = _ExtendedLimit()
        if not _kernel32.QueryInformationJobObject(self._job, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(information), ctypes.sizeof(information), None):
            return 0.0
        return information.PeakJobMemoryUsed / _MEGABYTE

    def wait(self, timeout_s: float) -> int | None:
        """Exit code, or None when the timeout passed first."""
        milliseconds = max(0, min(int(timeout_s * 1000), 0xFFFFFFFE))
        if _kernel32.WaitForSingleObject(self._process, milliseconds) == _WAIT_TIMEOUT:
            return None
        code = wintypes.DWORD()
        _check(_kernel32.GetExitCodeProcess(self._process, ctypes.byref(code)), "read the exit code")
        return int(code.value)

    def kill_tree(self, exit_code: int) -> None:
        """Terminate every process in this job, which holds only what this call launched."""
        _kernel32.TerminateJobObject(self._job, exit_code)

    def close(self) -> None:
        """End the tree and wait (at most TREE_END_WAIT_S) until Windows reports none of it left, so no file it held is
        still open when this returns; then let go of it. A tree that outlasts the wait is logged, never raised."""
        left = _end_job(self._job, 1, TREE_END_WAIT_S)
        if left == 0:  # the job's count drops before Windows has closed the process's handles; its handle signals after
            _kernel32.WaitForSingleObject(self._process, int(TREE_END_WAIT_S * 1000))
        else:
            log.warning("run %d was ended but %s of its processes were still there after %.0f s; files they hold may stay "
                        "locked until Windows finishes ending them. Check Task Manager for that tree if this repeats",
                        self.pid, "an unknown number" if left is None else left, TREE_END_WAIT_S)
        _close_handles(self._process, self._job, self._port)


def _security_capabilities(container: ctypes.c_void_p, capabilities: list[ctypes.c_void_p], attributes: _AttributeList) -> _SecurityCapabilities:
    entries = (_SidAndAttributes * max(1, len(capabilities)))()
    for index, capability in enumerate(capabilities):
        entries[index] = _SidAndAttributes(capability, _SE_GROUP_ENABLED)
    attributes.keep(entries)
    return _SecurityCapabilities(container, ctypes.addressof(entries) if capabilities else None, len(capabilities), 0)


def _startup_info(std: StdHandles, attributes: _AttributeList) -> _StartupInfoEx:
    startup = _StartupInfoEx()
    startup.StartupInfo.cb = ctypes.sizeof(startup)
    startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
    startup.StartupInfo.hStdInput, startup.StartupInfo.hStdOutput, startup.StartupInfo.hStdError = std.stdin, std.stdout, std.stderr
    startup.lpAttributeList = attributes.pointer
    return startup


def _create(launch: ContainerLaunch | JobLaunch, jobs: Sequence[int], container: ctypes.c_void_p | None,
            capabilities: list[ctypes.c_void_p]) -> _ProcessInformation:
    """Start the process already inside `jobs`, in order: the shared job first, so the run's own job nests in it.
    In the AppContainer when container is given, else as the core's own user."""
    attributes = _AttributeList(3 if container is not None else 2)
    handles = launch.std.all()
    info = _ProcessInformation()
    flags = _CREATE_UNICODE_ENVIRONMENT | _CREATE_NO_WINDOW | _EXTENDED_STARTUPINFO_PRESENT
    command = ctypes.create_unicode_buffer(subprocess.list2cmdline(launch.argv))
    try:
        attributes.add(_ATTRIBUTE_HANDLE_LIST, (wintypes.HANDLE * len(handles))(*handles))
        attributes.add(_ATTRIBUTE_JOB_LIST, (wintypes.HANDLE * len(jobs))(*jobs))
        if container is not None:
            attributes.add(_ATTRIBUTE_SECURITY_CAPABILITIES, _security_capabilities(container, capabilities, attributes))
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        _check(_kernel32.CreateProcessW(
            launch.argv[0], command, None, None, True, flags, _environment_block(launch.env), str(launch.cwd),
            ctypes.byref(_startup_info(launch.std, attributes)), ctypes.byref(info)),
            f"start {launch.argv[0]}{' in its AppContainer' if container is not None else ''}")
    finally:
        attributes.close()
        for handle in handles:
            os.set_handle_inheritable(handle, False)
    return info


def spawn_in_container(launch: ContainerLaunch, shared: SharedJob) -> ContainedProcess:
    """Start launch.argv inside the AppContainer, in the shared job (and every parent it has) and a fresh
    kill-on-close job of its own.

    Fails closed with SandboxError.
    """
    job, port = _limited_job(_limit_information(launch.limits, _RUN_FLAGS))
    try:
        with contextlib.ExitStack() as stack:
            container = stack.enter_context(_sid(launch.container_sid))
            capabilities = [stack.enter_context(_sid(text)) for text in launch.capability_sids]
            info = _create(launch, (*shared.chain(), job), container, capabilities)
    except SandboxError:
        _close_handles(job, port)
        raise
    _kernel32.CloseHandle(info.hThread)
    return ContainedProcess(info.hProcess, job, port, int(info.dwProcessId))


def spawn_alone(launch: JobLaunch) -> ContainedProcess:
    """Start launch.argv as the core's own user, born inside a fresh kill-on-close job of its own that holds every
    limit of launch.limits (total and per-process memory, process count) at idle priority. Closing the returned
    process, or the core exiting, ends the whole tree. Fails closed with SandboxError."""
    job, port = _limited_job(_limit_information(launch.limits, _ALONE_FLAGS, _IDLE_PRIORITY_CLASS))
    try:
        info = _create(launch, (job,), None, [])
    except SandboxError:
        _close_handles(job, port)
        raise
    _kernel32.CloseHandle(info.hThread)
    return ContainedProcess(info.hProcess, job, port, int(info.dwProcessId))


def process_creation_time(pid: int) -> int | None:
    """Creation time as a FILETIME integer, or None when no such live process is visible."""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return None
        created, exited, kernel, user = (ctypes.c_uint64() for _ in range(4))
        if not _kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return int(created.value)
    finally:
        _kernel32.CloseHandle(handle)


def default_gateway() -> str | None:
    """IPv4 next hop toward the internet (a LAN address), or None when there is no route."""
    row = _IpForwardRow()
    destination = int.from_bytes(socket.inet_aton("1.1.1.1"), "little")
    if _iphlpapi.GetBestRoute(destination, 0, ctypes.byref(row)) != 0 or row.dwForwardNextHop == 0:
        return None
    return socket.inet_ntoa(int(row.dwForwardNextHop).to_bytes(4, "little"))


_ERROR_INSUFFICIENT_BUFFER = 122
_ADDRESS_GONE = 0x0008 | 0x0040  # MIB_IPADDR_DISCONNECTED, MIB_IPADDR_DELETED
_ADDRESS_TABLE_TRIES = 3  # the table can grow between asking its size and reading it


def _address_table() -> ctypes.Array[ctypes.c_char]:
    """The raw MIB_IPADDRTABLE, read into a buffer as large as it asks for. Raises OSError."""
    size = wintypes.ULONG(0)
    for _ in range(_ADDRESS_TABLE_TRIES):
        buffer = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(wintypes.DWORD)))
        size.value = len(buffer)
        code = _iphlpapi.GetIpAddrTable(buffer, ctypes.byref(size), False)
        if code == 0:
            return buffer
        if code != _ERROR_INSUFFICIENT_BUFFER:
            raise OSError(f"Windows could not list this computer's IPv4 addresses (GetIpAddrTable error {code}: "
                          f"{ctypes.FormatError(code)}). Check the network adapters in Windows settings.")
    raise OSError("this computer's IPv4 address table kept growing while it was read: try again in a moment.")


def ipv4_interfaces() -> list[ipaddress.IPv4Interface]:
    """Every IPv4 address this computer holds, with its prefix length (192.168.1.20/24), loopback included and
    disconnected or deleted ones left out. Raises OSError when Windows cannot list them."""
    buffer = _address_table()
    count = wintypes.DWORD.from_buffer(buffer).value
    rows = (_IpAddrRow * count).from_buffer(buffer, ctypes.sizeof(wintypes.DWORD))
    found = []
    for row in rows:
        if row.wType & _ADDRESS_GONE:
            continue
        address = socket.inet_ntoa(int(row.dwAddr).to_bytes(4, "little"))
        prefix = bin(int(row.dwMask)).count("1")
        found.append(ipaddress.IPv4Interface(f"{address}/{prefix}"))
    return found


# --- DPAPI: secrets at rest for the current user ----------------------------

def _dpapi(name: str, data: bytes) -> bytes:
    """CryptProtectData or CryptUnprotectData on data, for the current user, never prompting. Raises OSError."""
    source = ctypes.create_string_buffer(data, len(data) or 1)
    given, result = _DataBlob(len(data), ctypes.cast(source, ctypes.c_void_p)), _DataBlob()
    if not getattr(_crypt32, name)(ctypes.byref(given), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result)):
        code = ctypes.get_last_error()
        raise OSError(f"Windows DPAPI {name} failed (error {code}: {ctypes.FormatError(code)}). It works only for the Windows "
                      "user who protected the data, signed in on this computer: run as that user.")
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        _kernel32.LocalFree(result.pbData)


def protect_for_user(data: bytes) -> bytes:
    """data encrypted so only the current Windows user on this computer can read it back (DPAPI). Raises OSError."""
    return _dpapi("CryptProtectData", data)


def unprotect_for_user(blob: bytes) -> bytes:
    """The data protect_for_user encrypted. Raises OSError for a blob this user cannot open or that is damaged."""
    return _dpapi("CryptUnprotectData", blob)

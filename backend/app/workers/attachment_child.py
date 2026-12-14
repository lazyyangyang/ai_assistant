"""Bounded finalize subprocess. No database access or descendant processes."""
import ctypes
import json
import multiprocessing
import os
import threading
from pathlib import Path

from app.services.attachments.storage import AttachmentStorage, IntegrityError


def limit_memory(limit):
    if os.name != "nt":
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        return

    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION from winnt.h. HANDLE and SIZE_T
    # must stay pointer-sized on 64-bit Windows.
    from ctypes import wintypes as w
    size = ctypes.c_size_t

    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                    ("flags", w.DWORD), ("min_ws", size), ("max_ws", size),
                    ("active_processes", w.DWORD), ("affinity", size),
                    ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6),
                    ("process_memory", size), ("job_memory", size),
                    ("peak_process", size), ("peak_job", size)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    handle = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.basic.flags = 0x100 | 0x8  # PROCESS_MEMORY | ACTIVE_PROCESS
    limits.basic.active_processes = 1
    limits.process_memory = limit
    if not (handle and kernel.SetInformationJobObject(w.HANDLE(handle), 9, ctypes.byref(limits),
                                                       ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(w.HANDLE(handle), w.HANDLE(-1))):
        raise ctypes.WinError(ctypes.get_last_error())
    # Process-lifetime handle. Windows closes it when the child exits.


def guard(memory):
    parent = multiprocessing.parent_process()

    def stop_with_parent():
        parent.join()
        os._exit(4)

    threading.Thread(target=stop_with_parent, daemon=True).start()
    limit_memory(memory)


def parse(root, minimum_free, limits, attachment_id, token, extension):
    guard(limits.worker_memory_bytes)
    from app.services.attachments.parsers import ParseFailure, parse_document
    store = AttachmentStorage(Path(root), minimum_free)
    try:
        result = parse_document(store.original(attachment_id), extension, limits)
    except ParseFailure as exc:
        result = dict(status="failed", warnings=[str(exc)], coverage={}, segments=[])
    with store.staged_original(attachment_id, token).open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False)


def finalize(root, minimum_free, memory, attachment_id, token, count, size, sha256):
    try:
        guard(memory)
        store = AttachmentStorage(Path(root), minimum_free)
        if store.verify(attachment_id, None, size, sha256):
            raise SystemExit(10)  # Original published before an interrupted DB commit.
        store.prepare_original(attachment_id, token, count, size, sha256)
    except (IntegrityError, FileNotFoundError):
        raise SystemExit(2)
    except (OSError, MemoryError):
        raise SystemExit(3)

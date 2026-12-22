"""Travas de arquivo entre processos, em Linux e Windows (sem dependências).

Uma trava é exclusiva e não bloqueia: ``try_lock`` devolve ``None`` se outro processo (ou outro
arquivo aberto) já a segura. Some sozinha quando o processo termina.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import IO


def try_lock(path: Path) -> IO[str] | None:
    """Abre ``path`` e tenta a trava exclusiva. Devolve o arquivo aberto (mantenha-o aberto
    enquanto a trava vale) ou ``None`` se já está travado."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")  # noqa: SIM115 — fica aberto enquanto a trava vale
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    if sys.platform != "win32":  # no Windows o byte travado não pode ser reescrito
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
    return fh


def unlock(fh: IO[str] | None) -> None:
    if fh is None:
        return
    if sys.platform == "win32":
        import msvcrt

        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    fh.close()

"""Disposable, atomic NumPy cache; never pickle or load native FAISS binaries."""

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

import numpy as np

from app.retrieval.contracts import IntelligenceError

FORMAT = "stealler-semantic-v1"


def vector_digest(vectors: np.ndarray) -> str:
    return hashlib.sha256(vectors.tobytes(order="C")).hexdigest()


def save_cache(path: Path, manifest: dict, vectors: np.ndarray) -> None:
    manifest = {**manifest, "format": FORMAT, "vectors_sha256": vector_digest(vectors)}
    encoded = json.dumps(manifest, ensure_ascii=True, sort_keys=True).encode("utf-8")
    if len(encoded) > 16 * 1024 * 1024 or vectors.nbytes > 128 * 1024 * 1024:
        raise IntelligenceError("index_limit", "Derived index exceeds the cache size limit.")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".stealler-index-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            np.savez_compressed(stream, manifest=np.frombuffer(encoded, dtype=np.uint8), vectors=vectors)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        raise IntelligenceError("index_storage_error", "Could not atomically save the derived index.") from None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()  # Only this operation's exact temporary file.


def load_cache(path: Path) -> tuple[dict, np.ndarray] | None:
    if not path.exists():
        return None
    try:
        if path.stat().st_size > 150 * 1024 * 1024:
            raise ValueError
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) != 2 or {item.filename for item in entries} != {"manifest.npy", "vectors.npy"}:
                raise ValueError
            for item in entries:
                maximum = (16 if item.filename == "manifest.npy" else 128) * 1024 * 1024 + 4096
                if item.file_size > maximum:
                    raise ValueError
                # Check NPY header shapes before np.load can allocate an attacker-sized array.
                with archive.open(item) as member:
                    version = np.lib.format.read_magic(member)
                    if version == (1, 0):
                        shape, fortran, dtype = np.lib.format.read_array_header_1_0(member)
                    elif version == (2, 0):
                        shape, fortran, dtype = np.lib.format.read_array_header_2_0(member)
                    else:
                        raise ValueError
                    if dtype.hasobject or fortran or not shape or any(size < 0 for size in shape):
                        raise ValueError
                    if item.filename == "manifest.npy":
                        if len(shape) != 1 or dtype != np.uint8 or shape[0] > 16 * 1024 * 1024:
                            raise ValueError
                    elif (len(shape) != 2 or dtype != np.float32 or shape[0] > 100_000
                          or not 1 <= shape[1] <= 16384 or shape[0] * shape[1] * 4 > 128 * 1024 * 1024):
                        raise ValueError
                    if int(np.prod(shape, dtype=object)) * dtype.itemsize != item.file_size - member.tell():
                        raise ValueError
        with np.load(path, allow_pickle=False) as archive:
            encoded, vectors = archive["manifest"], archive["vectors"]
            if encoded.dtype != np.uint8 or encoded.ndim != 1 or vectors.dtype != np.float32 or vectors.ndim != 2:
                raise ValueError
            manifest = json.loads(encoded.tobytes().decode("utf-8"))
        if manifest.get("format") != FORMAT or manifest.get("vectors_sha256") != vector_digest(vectors):
            raise ValueError
        return manifest, vectors
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, EOFError):
        raise IntelligenceError("index_corrupt", "Derived index is invalid; rebuild it explicitly with --rebuild.") from None

# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""A batch's files as the AI sees them (ADR 0005, decisions 3, 4 and 6).

A batch is a key prefix in the bucket. Its files are the objects under it,
and a zip among them is opened in place: ``zipfile`` reads the central
directory through ``RangedObject`` (a few ranged GETs at the end of the
archive), and a member is read the same way, by range, one at a time. The
archive is never fetched or unpacked whole.

Using a file deletes it. A zip member cannot be deleted out of its archive,
so using one leaves an empty marker object instead; once every member is
used, the archive and its markers go. The bucket's lifecycle rule (one day)
removes whatever a batch leaves behind.

Everything here is synchronous (``zipfile`` is); the store runs it in a
thread.
"""

from __future__ import annotations

import mimetypes
import zipfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .object_storage import ObjectStorageError, RangedObject, S3Client
from .upload_tokens import USED_DIR, parse_file_key, used_marker
from .uploads import MAX_UPLOAD_BYTES, UploadRefused

_SKIPPED_MEMBERS = ("__MACOSX/",)
_SKIPPED_NAMES = (".DS_Store", "Thumbs.db", "desktop.ini")


@dataclass(frozen=True)
class BatchFile:
    """One file the AI can put into Odoo, by its ``name``."""

    name: str
    size: int
    mime_type: str
    key: str
    zip: Optional[str] = None  # the archive's name, for a member
    member: Optional[str] = None  # the path inside the archive
    used: bool = False
    members: Optional[int] = None  # for an archive: how many files it holds
    problem: Optional[str] = None
    object_size: int = 0  # for a member: the archive's size, to open it by range
    alias: Optional[str] = None  # the name that stays when a namesake is used

    @property
    def marker_ref(self) -> str:
        """What a used member is recorded under: the archive's key, not its
        shown name, which changes when a namesake comes or goes."""
        return f"{self.key}/{self.member}"

    def as_dict(self) -> Dict[str, object]:
        out: Dict[str, object] = {"name": self.name, "size": self.size, "type": self.mime_type}
        if self.zip:
            out["zip"] = self.zip
            out["used"] = self.used
        if self.members is not None:
            out["members"] = self.members
        if self.size > MAX_UPLOAD_BYTES and self.members is None:
            out["over_limit"] = True
        if self.problem:
            out["problem"] = self.problem
        return out


def _guess_type(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _is_zip(name: str) -> bool:
    return name.lower().endswith(".zip")


def _skip_member(info: zipfile.ZipInfo) -> bool:
    name = info.filename
    if info.is_dir() or name.startswith(_SKIPPED_MEMBERS):
        return True
    return name.rsplit("/", 1)[-1] in _SKIPPED_NAMES


def _open_zip(client: S3Client, key: str, size: int) -> zipfile.ZipFile:
    return zipfile.ZipFile(RangedObject(client, key, size))  # type: ignore[arg-type]


def list_batch(client: S3Client, prefix: str) -> Tuple[List[BatchFile], List[str]]:
    """(the batch's files, its used-marker keys), in upload order of the keys."""
    objects = client.list(prefix)
    markers = [o.key for o in objects if o.key.startswith(prefix + USED_DIR)]
    used = set(markers)
    files: List[BatchFile] = []
    keyed = [(o, parse_file_key(prefix, o.key)) for o in sorted(objects, key=lambda o: o.key)]
    keyed = [(o, p) for o, p in keyed if p is not None]
    counts: Dict[str, int] = {}
    for _, (_, name) in keyed:
        counts[name] = counts.get(name, 0) + 1
    for obj, (declared, own_name) in keyed:
        # Two files dropped with one name: each is shown by a name of its own
        # that it keeps, so using one never renames the other into its place.
        stem, dot, ext = own_name.rpartition(".")
        tag = obj.key[len(prefix) :].split(".", 1)[0][:6]
        alias = f"{stem} ({tag}).{ext}" if dot and stem else f"{own_name} ({tag})"
        name = alias if counts[own_name] > 1 else own_name
        if obj.size != declared:
            files.append(
                BatchFile(name, obj.size, _guess_type(name), obj.key, problem="incomplete")
            )
            continue
        if not _is_zip(name):
            files.append(BatchFile(name, obj.size, _guess_type(name), obj.key, alias=alias))
            continue
        try:
            with _open_zip(client, obj.key, obj.size) as archive:
                members = [i for i in archive.infolist() if not _skip_member(i)]
        except (zipfile.BadZipFile, ObjectStorageError, ValueError, EOFError):
            files.append(BatchFile(name, obj.size, "application/zip", obj.key, problem="not a zip"))
            continue
        files.append(BatchFile(name, obj.size, "application/zip", obj.key, members=len(members)))
        for info in members:
            full = f"{name}/{info.filename}"
            files.append(
                BatchFile(
                    full,
                    info.file_size,
                    _guess_type(info.filename),
                    obj.key,
                    zip=name,
                    member=info.filename,
                    used=used_marker(prefix, f"{obj.key}/{info.filename}") in used,
                    problem="encrypted" if info.flag_bits & 0x1 else None,
                    object_size=obj.size,
                    alias=f"{alias}/{info.filename}",
                )
            )
    return files, markers


def find(files: List[BatchFile], name: str) -> BatchFile:
    for f in files:
        if name in (f.name, f.alias):
            return f
    raise UploadRefused(
        f"No file named {name!r} in this batch. Call file_batch_list for the exact names."
    )


def read_file(client: S3Client, file: BatchFile) -> bytes:
    """The one file's bytes: the object, or one member read by range."""
    if file.problem:
        raise UploadRefused(f"{file.name} cannot be used: {file.problem}")
    if file.used:
        raise UploadRefused(f"{file.name} was put into Odoo already")
    if file.size > MAX_UPLOAD_BYTES:
        raise UploadRefused(
            f"{file.name} is {file.size} bytes; the most one file into Odoo can be is "
            f"{MAX_UPLOAD_BYTES} bytes"
        )
    if file.member is None:
        data = client.get_if_exists(file.key)
        if data is None:
            raise UploadRefused(f"{file.name} was put into Odoo already")
        return data
    with _open_zip(client, file.key, file.object_size) as archive:
        try:
            with archive.open(file.member) as member:
                data = member.read(MAX_UPLOAD_BYTES + 1)
        except RuntimeError as e:  # encrypted
            raise UploadRefused(f"{file.name} cannot be read: {e}") from e
        except (zipfile.BadZipFile, NotImplementedError) as e:  # CRC, compression
            raise UploadRefused(f"{file.name} cannot be read from the zip: {e}") from e
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadRefused(f"{file.name} is larger than its zip says")
    return data


def consume(client: S3Client, prefix: str, file: BatchFile) -> List[str]:
    """Take a used file out of the batch. Returns the object keys now gone."""
    if file.member is None:
        client.delete(file.key)
        return [file.key]
    client.put(used_marker(prefix, file.marker_ref), b"")
    files, markers = list_batch(client, prefix)
    mine = [f for f in files if f.key == file.key and f.member is not None]
    if not mine or not all(f.used for f in mine):
        return []
    marker_keys = {used_marker(prefix, f.marker_ref) for f in mine}
    for key in [file.key] + [m for m in markers if m in marker_keys]:
        client.delete(key)
    return [file.key]

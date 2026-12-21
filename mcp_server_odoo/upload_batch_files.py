# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""A batch's files as the AI sees them (ADR 0005, decisions 3, 4 and 6).

A batch is a key prefix in the bucket. Its files are the objects under it,
and a zip among them is opened in place by the shared library's
``zip_ranged``: the central directory is read by a few ranged GETs at the end
of the archive, and a member the same way, by range, one at a time. The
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
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from odoo_open_file_upload import Bucket, BucketError
from odoo_open_file_upload.zip_ranged import ZipReadError, list_members, open_in_bucket, read_member

from .upload_tokens import USED_DIR, parse_file_key, used_marker
from .uploads import MAX_UPLOAD_BYTES, UploadRefused

_WHY = {
    "encrypted": "it is encrypted",
    "no_member": "it is not in the zip",
    "too_large": "it is larger than its zip says",
    "unreadable": "it cannot be read from the zip",
}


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


def list_batch(bucket: Bucket, prefix: str) -> Tuple[List[BatchFile], List[str]]:
    """(the batch's files, its used-marker keys), in upload order of the keys.

    A bucket that does not answer raises ``BucketError``; a zip that is not
    one is listed with its problem.
    """
    objects = bucket.list_objects(prefix)
    markers = [key for key, _ in objects if key.startswith(prefix + USED_DIR)]
    used = set(markers)
    files: List[BatchFile] = []
    keyed = [(key, size, parse_file_key(prefix, key)) for key, size in sorted(objects)]
    keyed = [(key, size, p) for key, size, p in keyed if p is not None]
    counts: Dict[str, int] = {}
    for _, _, (_, name) in keyed:
        counts[name] = counts.get(name, 0) + 1
    for key, size, (fid, own_name) in keyed:
        # Two files dropped with one name: each is shown by a name of its own
        # that it keeps, so using one never renames the other into its place.
        stem, dot, ext = own_name.rpartition(".")
        tag = fid[:6]
        alias = f"{stem} ({tag}).{ext}" if dot and stem else f"{own_name} ({tag})"
        name = alias if counts[own_name] > 1 else own_name
        if not _is_zip(name):
            files.append(BatchFile(name, size, _guess_type(name), key, alias=alias))
            continue
        try:
            with open_in_bucket(bucket, key, size) as archive:
                members = list_members(archive)
        except ZipReadError:
            files.append(BatchFile(name, size, "application/zip", key, problem="not a zip"))
            continue
        files.append(BatchFile(name, size, "application/zip", key, members=len(members)))
        for member in members:
            files.append(
                BatchFile(
                    f"{name}/{member.name}",
                    member.size,
                    _guess_type(member.name),
                    key,
                    zip=name,
                    member=member.name,
                    used=used_marker(prefix, f"{key}/{member.name}") in used,
                    problem="encrypted" if member.encrypted else None,
                    object_size=size,
                    alias=f"{alias}/{member.name}",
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


def _whole(bucket: Bucket, key: str) -> Optional[bytes]:
    """The object, or None when it is gone (used already)."""
    try:
        return b"".join(bucket.open_stream(key))
    except BucketError as e:
        if e.reason == "not_found":
            return None
        raise


def read_file(bucket: Bucket, file: BatchFile) -> bytes:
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
        data = _whole(bucket, file.key)
        if data is None:
            raise UploadRefused(f"{file.name} was put into Odoo already")
        return data
    try:
        with open_in_bucket(bucket, file.key, file.object_size) as archive:
            return read_member(archive, file.member, max_bytes=MAX_UPLOAD_BYTES)
    except ZipReadError as e:
        why = _WHY.get(e.reason, "the zip cannot be read")
        raise UploadRefused(f"{file.name} cannot be used: {why}") from e


def consume(bucket: Bucket, prefix: str, file: BatchFile) -> List[str]:
    """Take a used file out of the batch. Returns the object keys now gone."""
    if file.member is None:
        bucket.delete(file.key)
        return [file.key]
    bucket.put(used_marker(prefix, file.marker_ref), b"")
    files, markers = list_batch(bucket, prefix)
    mine = [f for f in files if f.key == file.key and f.member is not None]
    if not mine or not all(f.used for f in mine):
        return []
    marker_keys = {used_marker(prefix, f.marker_ref) for f in mine}
    for key in [file.key] + [m for m in markers if m in marker_keys]:
        bucket.delete(key)
    return [file.key]

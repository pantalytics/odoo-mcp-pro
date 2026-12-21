# ADR 0005: Large uploads and batches go through object storage

- Status: Proposed. The Hetzner claims are measured (spike passed 2026-12-21).
- Date: 2026-12-21
- Deciders: Rutger
- Relationship: extends `uploads.py` (`file_upload`, the files extension's
  upload half). The in-memory store stays as the default.
- Scope: `uploads.py`, `upload_page.html`, `tools/upload.py`, `tools/binary.py`,
  `config.py`, and the `uploads.{UploadStore, upload_route}` seam the admin repo
  imports.

## Goal

A member can hand their AI many files, or one zip, of hundreds of megabytes, and
the AI puts each file where it belongs in Odoo: an attachment on a record, the
image of a product, a binary field. PDFs going into Odoo are part of this; PDFs
coming out of Odoo are not (the Print menu, a separate branch).

**Done when:** a 500 MB zip of 1,000 files, dropped on the upload page, lands as
1,000 attachments or product images, placed by the AI; a deploy during the upload
or between upload and use loses nothing; the MCP process never holds more than
one file in memory; the hosted server's uptime does not depend on upload traffic.

## Context

Today a file travels in one of two ways, both into this process's memory: the
client PUTs it to `/uploads/{token}` (files extension), or the member drops it
on `upload_page.html`. One file, at most 25 MB, held up to an hour. That has
three limits. Size and count: one file per call. Memory: 256 MB for everybody
at once, on the process that also answers every tool call. And a deploy or
restart drops whatever was uploaded and not yet used.

Nothing off the shelf does this. Odoo has no module that unpacks a zip into
attachments (OCA has only the reverse, `attachment_zipped_download`); one paid
module puts zipped product images on products by barcode. MCP servers that
handle big files hand the client a presigned URL and let it upload straight to
S3 (QuickS3's server works this way). Uppy (MIT) is the usual open-source
drop zone, and its S3 plugin uploads large files in parts, resumably, to
presigned part URLs.

## Decision

1. **Bytes go to an S3-compatible bucket, never through this process.** The
   server only signs: a presigned PUT for a single file, presigned part URLs for
   a multipart upload. Hosted: Hetzner Object Storage, one bucket per
   environment, private, CORS open to our own origin only. Self-hosted: any S3
   endpoint through `ODOO_MCP_UPLOAD_S3_*` settings; without them the in-memory
   store stays exactly as it is.
2. **The upload page becomes Uppy** with its S3 multipart plugin, vendored (no
   CDN), many files or a zip per batch. Our side is four signing calls under
   `/uploads/{token}/s3/` (create, sign part, complete, abort). The files
   extension path keeps its contract; its target is a presigned PUT.
3. **A batch is a list the AI works through.** A new `file_batch_list` returns
   the batch's files (name, size, type; a zip's members read from its central
   directory with ranged GETs, never unpacked whole). `file_upload` and
   `binary_field_set` take `{batch, name}` in place of a file object. The AI
   decides where each file goes, which also covers "image by file name": the AI
   is the matcher, so we ship no matching rules.
4. **One file at a time into Odoo.** Each call streams that one file out of the
   bucket (a zip member by range) and writes it with the member's own key.
   Odoo's own limits apply per file, never per batch.
5. **State lives in the token, not in the process.** A batch token is signed
   with the server's secret and names the owner, the key prefix and the expiry,
   so a restart or a blue-green swap loses nothing.
6. **Delete after use, and a lifecycle rule behind it.** The tool deletes what it
   used; a bucket rule expires everything after one day and aborts unfinished
   multipart uploads after one day. One day is the rule's smallest unit.
7. **No boto3.** Signing SigV4 is a few dozen lines of stdlib `hmac`; the
   package keeps httpx as its only HTTP dependency. The spike uses boto3 because
   it is a script, not the package.

## Limits

500 MB per batch, the per-file cap unchanged at first (25 MB, raised once Odoo's
side is measured), a cap per person on what is signed and not yet used. The
existing per-owner and global caps move from bytes held to bytes signed for.

## What has to be measured first

`scripts/spikes/object_storage_uploads/` checks each claim against a real
bucket and exits non-zero on the first that fails: presigned PUT from a plain
client, presigned multipart parts, byte-for-byte result, ranged GET (206),
expired link refused, CORS preflight for our origin, lifecycle rule stored.
Hetzner documents CORS, lifecycle rules and multipart in passing, but not
presigned PUT, part or object size limits, or a browser PUT (docs.hetzner.com,
read 2026-12-21). Against Hetzner (Falkenstein) every claim passed on 2026-12-21 (the
spike's README has the run). Locally the script passes against moto, which proves the
script, not Hetzner (moto does not check signatures, so its expiry check
fails there). It also notes Hetzner's temporary limits in Nuremberg: hosted
uses Falkenstein.

## Hosted (admin repo)

A bucket per environment, its keys in Bitwarden (`MCPPRO_UPLOAD_S3_*`, synced
like every other secret), passed through to the container. Nothing else: the
admin repo still only sets the store and mounts the route.

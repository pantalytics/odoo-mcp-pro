# ADR 0005: Large uploads and batches go through object storage

- Status: Accepted, built 2026-12-21 (see "What was built"). The Hetzner claims are
  measured (spike passed 2026-12-21); the package's own signer against Hetzner is
  the spike's claim 1b, still to run.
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

10 GiB per batch (500 MB until 2026-12-22), the per-file cap unchanged at first (25 MB, raised once Odoo's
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

## What was built

- `s3_sign.py`: SigV4 in stdlib `hmac`, query-string presigning (PUT, UploadPart,
  GET, the multipart calls) and header signing for the server's own calls,
  virtual-hosted. Checked against AWS's published SigV4 test suite and the two
  worked S3 examples in AWS's docs (`tests/test_s3_sign.py`); cross-checked
  against botocore's presigner on 60 random keys and queries, all equal.
- `object_storage.py`: the server's own calls (ranged GET, HEAD, PUT, DELETE,
  ListObjectsV2 with paging, create/list/complete/abort multipart) and
  `RangedObject`, the seekable file `zipfile` reads a zip's directory and one
  member through, by range. Run against moto's server: every call passes.
- `upload_tokens.py`: the signed tokens (decision 5) and `SignedBytes`, the
  caps on bytes signed for. The token key is derived from the bucket's secret
  key, the one secret every process of a deployment shares, so there is no new
  setting; rotating that key ends every open batch.
- `upload_s3.py`: `S3UploadStore`, the same `ask` / `ask_page` / `take` /
  `take_received` the in-memory store answers (the last two async), plus
  batches. `upload_store(public_url, settings)` picks the store: the bucket
  with `ODOO_MCP_UPLOAD_S3_*` (all five, or a startup error naming what is
  missing; it also needs `ODOO_MCP_PUBLIC_URL`), else memory exactly as before.
- `upload_s3_routes.py` + `upload_batch_page.html`: `uploads.upload_route(store)`
  serves the Uppy page and its signing calls for a bucket store, the old route
  for the memory store. Uppy 6 (`@uppy/core` 6.4.0, `@uppy/dashboard` 6.0.4,
  `@uppy/aws-s3` 6.4.0) is vendored in `static/uppy/`, built by
  `scripts/vendor_uppy.sh`, with Transloadit's LICENSE and the bundled
  packages' notices. Uppy 6 makes every bucket call from the browser on a URL
  we sign (`signRequest`), so the signing routes are `put`, `create`, `part`,
  `complete`, `abort`, `parts` and `delete`.
- `upload_batch_files.py` + `tools/upload_batch.py`: `file_batch_list`, and
  `batch_file={"batch", "name"}` on `file_upload` and `binary_field_set`.

Decisions taken while building:

- **Sizes are bound, not trusted.** A file's declared size is part of its key
  (`<id>.<size>/<name>`), every PUT and every part URL signs its own
  `content-length` (the page uses a fixed 8 MiB part, so each part's length is
  known), and a listing shows an object whose size differs from its key as
  `incomplete`. That keeps the caps on bytes signed for honest without state.
- **`batch_file` is its own argument**, not a second shape of `file`: `file`
  carries the files extension's `x-mcp-file` marker and a client fills it with
  its own file, so it cannot also mean "a file already in a batch".
- **A zip member is used once**, like a file: a used member leaves an empty
  marker object, and the archive goes when every member is used.
- **Two files with one name** each get a name with a tag of their own
  (`a (3f9c2e).pdf`), which keeps working after the other is used.
- **The page token is the batch id.** The page signs only into its batch's
  prefix; only the owner (the token names a hash of the subject) can list or
  use what lands there.
- **The way in is the caller's choice** (added on request): `file_upload` takes
  `via="direct"` (the file object the client passes, the files extension) or
  `via="page"` (a link for the user, one file, many or a zip). Unset, a file
  object means direct and no file means the page, which is what every client
  did before; the tool's description says both so the AI can offer the user
  the other one. Every existing way in works as it did: the extension's PUT
  target (now a presigned PUT when a bucket is configured), the curl link,
  and the page link with `upload_id` for one file.

Checked: unit tests against a fake bucket that verifies every signature
(`tests/helpers/fake_s3.py`), moto's server, and the page in Chromium through
Playwright with a local bucket (`scripts/e2e_upload_page/`): a PDF and a
21 MB zip in three parts arrive, a 26 MB video is refused in the page, the
zip's members list and read by range.

Not yet measured: the browser against Hetzner (CORS with the signed
`content-length`), and the spike's claim 1b.

## Update: the shared library (Unreleased)

The generic half moved to `odoo-open-file-upload` (MIT, public), which
odoo-open-migrate uses for its backup uploads too, so there is one copy:
SigV4 and the bucket client (`Bucket`, urllib, still no boto3), the upload
tokens, the page's signer (`Signer`, Uppy's six requests), the ranged zip
reader (`zip_ranged`), the drop zone (`upload.js` and Uppy 6.0.9, vendored
there) and the real-bucket spike (`scripts/spikes/object_storage_uploads/` in
that repository). Gone from here: `object_storage.py`, the signing in
`s3_sign.py` (only `S3Settings` stays, the admin imports it), the token
sealing in `upload_tokens.py`, `upload_s3_routes.py`'s own signing,
`static/uppy/`, `scripts/vendor_uppy.sh` and the spike.

What stays here is the MCP layer: `S3UploadStore`, batches as the AI works
through them (`file_batch_list`, `batch_file`, `via`, used markers, twins'
names), `SignedBytes` and the zip-only rule for files over 25 MB (in
`BatchSigner`, a subclass of the library's `Signer`), the page's text and
look, and the access-log redaction. The admin still calls the same three
functions.

Decisions that changed with it:

- **The token** is the library's `v1.<payload>.<signature>`, this package's
  fields (kind, call, files) in its signed `extra`. The secret is derived as
  before, under the same label; but a token from before the change does not
  verify, so a batch opened before the deploy shows "expired" and the user is
  given a new link. The access-log redaction matches the dots.
- **Sizes**: a key is `<id>/<name>`, no longer `<id>.<size>/<name>`. A single
  PUT still signs its `content-length`. A part URL no longer does; instead
  `complete` measures the parts (ListParts) and aborts an upload over the
  cap, and `SignedBytes` still counts what was signed for. `incomplete` is no
  longer a listing state: S3 shows an object only once its upload completed.
- **Signing routes** are the library's six (`put`, `create`, `part`, `list`,
  `complete`, `abort`); `parts` became `list`, and `delete` (a finished file
  removed on the page) is no longer signed. Refusals are reason words
  (`too_large`, `over_budget`, `expired`, ...), which the page turns into
  sentences.

## Update: the live test of 2026-12-22 (Unreleased)

A test on production found four things; what changed for each:

- **The bytes are checked before Odoo.** Every road into Odoo asks
  `tools/file_content.checked_mime_type`: a program (a real DOS/PE header,
  "MZ" with `PE\0\0` at the offset 0x3C names; `\x7fELF`; the Mach-O
  magics; `#!`) is refused as `executable_refused`, so text that merely
  starts with "MZ" passes. An Image field takes only an image (PNG, JPEG,
  GIF, WebP, SVG, BMP, ICO, TIFF), else `not_an_image`. An attachment is
  stored with the type its bytes have when that is a known one the declared
  type disagrees with; bytes that are a zip keep any declared type that can
  be a zip (`.docx`, `.xlsm`, `.vsdx`, `.kmz`, `.apk`, iWork), and only an
  empty, generic, PDF, text or media type is replaced. Refusals
  lead with the fixed word, `reason: sentence`.
- **Zip member names are cleaned in the listing.** `../`, a leading `/`, a
  drive letter and backslashes are taken out; such a member carries
  `unsafe_name: true` and is used by its cleaned name (the raw path stays the
  one read from the zip and the one its used marker is keyed on). Two members
  that clean to one name each keep a name of their own: a member whose raw
  path is already clean keeps the plain name whatever its place in the zip,
  and the climbing one gets a tagged name (flagged too).
  A zip inside a zip is `zip_inside: true` and not opened.
- **A second use says so, and reads nothing.** A files-extension state that
  was taken leaves an empty used marker (`_used/`, gone with the lifecycle
  rule), checked before any object is opened: a second PUT within the link's
  hour lands in the bucket but is never read. If the marker cannot be
  written the take is refused, so nothing is handed out unmarked. A whole batch
  file used leaves one per name it was shown by. A second call then answers
  `already_used`, and a file not there yet `not_arrived`. `UploadRefused`
  carries the word as `reason`. The memory store remembers used states until
  they would have expired.
- **The direct link's text.** A presigned PUT can be repeated while it is
  valid, and making it single-use needs a conditional PUT on the bucket
  (`If-None-Match`), which nobody here has measured against Hetzner. So the
  text changed instead: the link "works for an hour. Upload it once." A
  second PUT before the call replaces the object; with a digest announced a
  different file fails the digest check, and without one the last upload is
  what is written. After the call the used marker is checked before any
  object is read, so a later PUT is never taken.

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

This is the public, source-available MCP server. Hosted-service features (billing, team
management UI, admin dashboard, deploy infrastructure) live in the proprietary
`odoo-mcp-pro-admin` package and are not tracked here.

## [Unreleased]

### Changed
- `file_upload`'s upload link names the host to allow when the AI runs in a
  sandbox that blocks it (a cloud environment with restricted network).

## [4.15.0] - 2026-12-25

### Added
- `record_get(buttons=true)`: the buttons the form shows on this record now, each
  with the method it calls, and the server actions of the Action menu.
- `file_get(as_text=true)`: the text of a PDF or text file in Odoo, for example a
  vendor bill that came in by mail. From Odoo's own index, or with the optional
  extra `odoo-mcp-pro[pdf]` (pypdf).
- The delivery wizards take `send_sms`: on the first delivery Odoo also asks
  whether to text customers, and until that was answered nothing was validated.

### Changed
- `method_execute` says what the records show instead of "completed": the state
  before and after, or that nothing changed. After `action_post` it names the
  number, total, tax, lines without a tax, possible duplicates and, in another
  currency, the booked amount and a missing exchange rate.
- A wizard this server does not complete names the calls that finish it.
- `record_import` counts created and updated apart.
- `record_get` without `fields` puts state, partner, amounts and due dates first.
- `message_post` says so when nobody was notified.
- `payment_register`: the form shows "Another payment" when a payment is
  registered already.
- Skills: more Dutch questions find their text; `selling` names the invoice wizard
  instead of a private method; `support` names the models of the open apps.

### Fixed
- An invoice was paid twice by the same call: from Odoo 18 a payment waiting for
  the bank leaves the open amount as it was. Such a payment, or one of the same
  amount and day, is now named and refused; `paid_before` in the decision
  registers another one. "Left to pay" takes payments in process off.
- Applying a stock count twice set the stock to 0. The second time is refused.
- A stock count entered as a new record was added to the stock instead of
  replacing it: 70 counted where 48 was known gave 118. `record_create`,
  `records_create` and `record_import` now use Odoo's inventory mode, which puts
  the count on the line the product already has.
- A vendor bill Odoo sees as a duplicate of a posted one is not posted without
  `post_duplicate` in the decision. A second credit note needs
  `credit_notes_before`.
- `record_import` refuses rows that share an external id: the later row
  overwrote the earlier one.
- `record_update` and `records_update` said "Successfully updated" when Odoo kept
  the old value (#153). They now name the fields under `not_saved`.
- `create` and `write` on a model that names its argument differently failed over
  JSON/2 with "Missing a required argument: 'values'".
- `method_execute` with `create` and `vals_list`, as the skills write it, failed on
  Odoo 14 to 18 with "tuple index out of range".
- `action_post` on a vendor's third bill said "nothing was changed" while the bill
  was posted: Odoo opens a dialog afterwards.
- `method_execute` confirms a completed wizard by reading the records back
  (#183): it names the validated deliveries and their backorder, the cancelled
  order, the payment and the new credit note with their state. A wizard that
  returned without an error but changed nothing is now an error.
- Two calls at the same moment that apply one stock count: the second is refused.
- `payment_register` without an amount, called twice on an invoice with a payment
  plan, also paid the next instalment. A payment set to paid by hand is asked
  about too, and an equal instalment on top of one in process is accepted.
- The last instalment was still paid by that second call when the one before was
  booked at once (seen on Odoo 18).
- On Odoo 20 a confirmed payment without an amount, on top of one in process, could
  register a payment of 0.00, each time again. It now asks for the amount.
- `record_get(buttons=true)` listed the hidden buttons too on Odoo 14 to 16.
- Up to Odoo 16, cancelling a booked payment or invoice through `method_execute`
  left the two matched: the payment was cancelled and the invoice stayed paid. It
  is refused with the method to call first, `action_draft` or `button_draft`.

## [4.14.8] - 2026-12-24

### Security
- On Odoo 19 and later (JSON/2), the model and method of a call were put in
  the request path as they came. A method with a path in it could reach
  another model than the one whose access was checked, still within the rights
  of the API key's own user (reported by mail, 20-12-2026). Anything but a
  plain Odoo name is now refused before a request is made.

Reported by [Mohamed Aziz Akrout](https://github.com/0xhackroot).

## [4.14.7] - 2026-12-24

### Security
- The API key check of an XML-RPC sign-in (`/mcp/auth/validate`) no longer
  follows a redirect. It sent the API key along to wherever the redirect
  pointed, also on another host. Every version before this one is affected:
  update when your Odoo address redirects.
- New `dial_guard`, for a host that connects to Odoo addresses other people
  typed: the connection goes to the address that was checked, so a name that
  answers differently on a second lookup never gets one. Off by default,
  nothing changes for a self-hosted server.

## [4.14.6] - 2026-12-24

### Changed

- skill tools describe reference text; file_upload drops the local-file route; URL-fetching tools say so in their hints.

## [4.14.5] - 2026-12-24

### Changed

- The server instructions and tool texts state facts instead of telling the AI what to do.

## [4.14.4] - 2026-12-24

### Changed
- Tool descriptions say what a tool does without naming other tools.

## [4.14.3] - 2026-12-24

### Changed
- The Errors and Translations instructions and `skill_find` say what a
  result or a second tool shows, instead of telling the AI what to call.

## [4.14.2] - 2026-12-23

### Changed
- `binary_field_set` and `message_post` say what takes a local file or makes
  an attachment, instead of telling the AI what to do first.

## [4.14.1] - 2026-12-23

### Changed
- No tool text or server instruction tells the AI to call a tool first any
  more. `skill_find`, `skill_get` and `report_list` say when they are useful,
  and the instructions say what `record_search` with all fields shows instead
  of ordering it before every create.

## [4.14.0] - 2026-12-23

### Changed
- The tool list is about a third smaller. `tools/list` leaves out the
  `title` pydantic puts on every argument, the `null` choice of an optional
  argument (an optional file keeps it, as the files extension writes it), and
  `outputSchema`. Results are unchanged: the same JSON as text, and
  `structuredContent` where a tool had it. A client that still sends `null`
  for an optional argument is accepted. `mcp_server_odoo.tool_list` does it,
  also for a tool forwarded from another server (`slim_tool_json`).
- Shorter tool descriptions, same rules. The Claude directory takes a tool
  list of at most 250 KB.

## [4.13.5] - 2026-12-22

### Fixed
- A file going into Odoo (`file_upload` direct, by page or from a batch, and
  `binary_field_set`) is checked by its first bytes. A program (a real Windows
  PE header, Linux, macOS, or a `#!` script) is refused with
  `executable_refused`; an Image field takes only an image (PNG, JPEG, GIF,
  WebP, SVG, BMP, ICO, TIFF) and refuses anything else with `not_an_image`.
  When the bytes are a known type that differs from the declared one, the
  attachment is stored with the type of the bytes; a zip-based type (.docx,
  .xlsm, .vsdx, .apk and the like) keeps its own. A live test had put a Windows program
  named `.pdf` into Odoo as `application/pdf`.
- `file_batch_list` lists a zip member whose path points outside the zip
  (`../`, an absolute path, backslashes) under a cleaned name, with
  `unsafe_name: true`; that name is the one `file_upload` and
  `binary_field_set` take; a member that is clean in the zip keeps the plain
  name. A zip inside a zip is marked `zip_inside: true`.
- A direct upload that was used is never read again, even when the client
  sends to its link a second time within the hour.
- A second use of an upload says `already_used: This upload was already used.
  Ask for a new link.` A file that has not arrived yet says `not_arrived` and
  asks to wait. A batch file used before says it was put into Odoo already,
  not that there is no such file.
- Size refusals say "25 MB", not "26214400 bytes"; the exact bytes are in the
  error's details.
- The direct upload link no longer says it takes one upload: a bucket link can
  be sent to more than once while it is valid. It now says it works for an
  hour and to upload once.

## [4.13.4] - 2026-12-22

### Changed
- An upload batch (many files or one zip) takes up to 10 GiB, was 500 MB.
  One file into Odoo stays at most 25 MB. Uploads in the bucket still go
  after a day, and as soon as they are used.

## [4.13.3] - 2026-12-22

### Fixed
- `report_get` and `report_list` raised a refusal of their own (record not
  found, a report not in the Print menu, one that opens a form) with itself as
  its cause. Anything that follows the cause chain then never ends: on the
  hosted service that hung every tool call for five and a half hours on 2026-12-21. A new
  test runs every tool against a failing Odoo and checks each error chain ends.

## [4.13.2] - 2026-12-22

### Changed
- The upload pages (`/uploads/{token}`) carry the Pantalytics look on Uppy's own
  Dashboard: logo, Murecho font and accent colour, served inline so the page
  loads nothing from another host. The texts are down to the heading, the drop
  line and "When it says done, go back to the chat."

## [4.13.1] - 2026-12-22

### Security
- The bucket upload page (`GET /uploads/{token}`) wrote the token from the
  path into its HTML unescaped, and the page allows inline script, so a link
  with markup in the token ran script on the server's origin (reported by
  mail, 21-12-2026). A token with anything but its own characters (base64url
  and dots) now gets a 404, and the one place it enters the HTML is escaped.

## [4.13.0] - 2026-12-21

### Added
- `message_post` takes an optional `author_id`, to post as another partner (an AI assistant's own contact); Odoo's access rules decide (#258).
- The write tools take an optional `lang`, sent as the write's language context, so a translatable field is written in that language; an empty value means none (#259).
- `html_field_patch` changes part of an html field (a Knowledge article body, a task description) without sending all of it (#257): `append`, `replace_text` (an exact passage that must occur once, else the count is given) and `replace_section` (the content under a heading, up to the next heading of the same or a higher level; refused for none or several matches). The server reads, patches with the standard library and writes back within a moment; it checks `write_date` before the write and `write_uid` after it, and says so when another user wrote the record at the same moment (Odoo has no atomic compare-and-write over RPC, so this narrows the window rather than closing it).
- `record_update` and `records_update` say what the write changed (#256): `changes` lists, per record, each written field whose value moved, old and new (long values cut to 120 characters, html as "changed (N characters)", at most 50 entries). Not compared, and named as such: binary fields, link lists written with commands other than a full replace, computed fields written through an inverse (a password), and any write that runs in a company or language context. When nothing compared moved the message says so, which shows a write Odoo accepted but did not apply. One read before and one after, only the written fields. `method_execute` gets no such list: what a method touched cannot be found reliably.
- This repository is now a Claude plugin and a plugin marketplace (`.claude-plugin/`): the hosted connector plus the skills in `skills/`. Add the marketplace `pantalytics/odoo-mcp-pro` in Claude and install `mcp-pro`. The plugin's version follows the package's, checked in `tests/test_version_consistency.py`.
- `binary_field_set`'s answer carries the SHA-256 of the bytes it wrote (`sha256`, base64url, and in the message), as `file_upload`'s already does, so the caller can compare it with the file it meant (#238).

### Fixed
- The write tools take ISO 8601 dates and datetimes, as `record_get` hands them out, also inside one2many and many2many line commands; they are converted to Odoo's UTC format before the write. Production refused these 33 times in 14 days (#254).
- Reads no longer fail on a field name the model lacks: `record_search`, `record_get`, `record_export` and `record_aggregate` leave such names out and say so in `warnings`, with the existing "did you mean" hints. A domain with an unknown field still fails. Production saw about 8,300 such failures in 14 days (#204).
- Updating a properties field with only some properties keeps the others instead of clearing them; `records_update` refuses before writing when a record cannot be read, and names the records already written if a later write fails (#255).
- `record_create`, `records_create`, `record_update` and `records_update` on `ir.attachment` accept `datas` on an Odoo that only has `raw` (saas-19.3, Odoo 20, Odoo Online), and write it as `raw`, which takes the same base64 (#238). Production saw this refused as "Unknown field 'datas'" 388 times in 14 days.

## [4.12.2] - 2026-12-21

### Security
- `odoo-open-file-upload` 0.1.2 (`>=0.1.2,<0.2`): every upload into the bucket
  is private. The library signs `x-amz-acl: private` into each presigned PUT and
  multipart start, so a request that leaves it out or asks for `public-read` is
  refused. Before, a client could add `x-amz-acl: public-read` to a PUT and make
  its file readable by anyone.
- `file_upload`'s targets (the files extension) carry `x-amz-acl: private` next to
  `Content-Type`, and the curl a client without the extension runs sends every
  header of the target (`upload_headers` in the structured result).

## [4.12.1] - 2026-12-21

### Changed
- `odoo-open-file-upload` comes from PyPI (`>=0.1.1,<0.2`) instead of a git commit.
  0.1.1 binds every part URL to its size, so the bucket refuses a part of
  another size; the upload page sends the size `create` sealed.

### Removed
- `publish.yml`: this package is not on PyPI; the name `mcp-server-odoo`
  there belongs to the upstream author.

## [4.12.0] - 2026-12-21

### Changed
- Large uploads (ADR 0005) run on the shared `odoo-open-file-upload` library
  (MIT, also used by odoo-open-migrate): its SigV4 and bucket client, upload
  tokens, the upload page's signer, the ranged zip reader and the drop zone
  with Uppy 6.0.9 vendored. This package's own copies are gone (its Python is
  about 480 lines shorter, and the vendored Uppy, its build script and the
  spike went with them); the batches, `file_batch_list`, `batch_file`, `via` and the caps stay
  here. The settings, `upload_store`, `upload_route` and
  `s3_sign.S3Settings` are unchanged for whoever embeds the server.
- Upload links are the library's tokens. A batch opened before upgrading
  shows "expired" afterwards; the user asks for a new link.
- A multipart upload's size is measured when it completes (and aborted when
  over the cap) instead of every part URL signing its length. Refusals on the
  upload page are said in the page's own words.
- The access log redacts the whole upload token, dots included.

## [4.11.0] - 2026-12-21

### Added
- Large uploads and batches through object storage (ADR 0005). Set
  `ODOO_MCP_UPLOAD_S3_ENDPOINT`, `_REGION`, `_BUCKET`, `_ACCESS_KEY` and
  `_SECRET_KEY` (all five, or none) and files go from the browser straight
  into an S3-compatible bucket; the server only signs (SigV4 in the standard
  library, no boto3). The upload page becomes Uppy (vendored, no CDN) and
  takes many files or a zip, up to 500 MB per batch. `file_batch_list` lists
  them, a zip's members read from its directory by range; `file_upload` and
  `binary_field_set` take one per call as `batch_file`, and a used file leaves
  the bucket. State lives in signed tokens, so a restart loses nothing.
  Without the settings uploads stay in memory exactly as before.
- `file_upload` takes `via="direct"` or `via="page"`, so the AI or the user
  chooses between the client passing the file and a page to drop files on.
- `binary_field_set` takes `batch_file` in place of `source`.

## [4.10.0] - 2026-12-21

### Added
- `report_list` and `report_get`: Odoo's Print menu (gear icon) for a
  record, and any entry of it as a PDF download, also a report that was
  never printed before (a quotation, an invoice, a delivery slip, any model).
  Same names, same set and the user's own groups, as the web client builds
  it. Nothing is sent and nothing is posted; a report Odoo is set to keep
  (`attachment`) stores its PDF on the record, as Print does. Odoo 14 to 19,
  no module needed (ADR 0006).

### Changed
- `call_method` on both connection classes takes `model` and `method`
  positional-only, so an Odoo method with an argument called `model` gets it.

### Docs
- ADR 0005: large uploads and batches through object storage (proposed;
  its spike passed against Hetzner Object Storage).

## [4.9.0] - 2026-12-17

### Added
- `file_upload` without `file` gives the user a page to drop the file on:
  `GET /uploads/<token>` on this server, one file, one hour, up to 25 MB.
  This is the route for any chat whose model cannot pass a file on
  (claude.ai without a Connectors Directory listing, ChatGPT, others). The
  user drops the file, says it is done, and the AI calls again with the
  `upload_id`; the file lands on the record with the name and type the
  browser gave. No registration with any AI vendor is needed.
- One log line per upload: who (the subject), how many bytes, the SHA-256
  and the record. Never the content or the file name.

### Changed
- A `file_get` download link serves its file at most 10 times
  (`MAX_DOWNLOAD_GETS`), then answers 410. A HEAD costs nothing.

## [4.8.0] - 2026-12-17

### Added
- `file_upload` works for clients without the files extension too (Claude
  Code, Codex, Cursor, scripts): the agent describes the file on disk (name,
  type, size, and a SHA-256 if it can), gets an upload link with a ready
  `curl` command and an `upload_id`, PUTs the file, and calls again with the
  `upload_id`. The same checks run as for the extension (owner, call, size,
  digest, one use, an hour), and the bytes never pass through the model. The
  first step counts no usage.
- `file_upload`'s answer carries the SHA-256 of what was written, so the
  caller can compare it with the file it sent.

## [4.7.2] - 2026-12-17

### Fixed
- `file_get` and `file_upload` work on Odoo saas-19.3, Odoo 20 and later
  (Odoo Online today). There `ir.attachment` has no `datas` field anymore,
  only `raw`, and a binary field reads as `{content, size, filename}` instead
  of base64 text. The tools ask the Odoo which field it has and read both
  shapes. Measured on a real Odoo 20, 19 and 17.
- `binary_field_set` and the communications skill no longer send an agent to
  `ir.attachment` with `datas`; they point to `file_upload`.

## [4.7.1] - 2026-12-17

### Fixed
- `file_get` puts the download link in its text also when the client takes
  the file as a download target. A client may strip the target (claude.ai
  does for a connector that is not linked to a Connectors Directory listing),
  and the user then saw "Offering ... for download" and no file and no link.

## [4.7.0] - 2026-12-17

### Added
- `file_upload`: put a file the user gave the chat into Odoo, as an
  attachment on a record or into a binary/image field, without its bytes
  passing through the model (#155, #238). The `file` argument is marked
  `x-mcp-file`, so a client with the files extension describes the file and
  sends its bytes itself: the first call answers `input_required` with an
  upload target, the client PUTs the bytes to `/uploads/<token>`, and the
  retry checks size and SHA-256 before writing anything. A call that cannot
  run (no record, wrong field, no rights) asks for no upload. A client
  without upload is pointed to `binary_field_set` with a URL.
- The server advertises `{"upload": {}}` for the files extension where the
  upload route is mounted (`create_fastmcp_app(file_uploads=True)`; standalone
  with `ODOO_MCP_PUBLIC_URL` over HTTP).

## [4.6.0] - 2026-12-17

### Added
- `file_get`: hand the user a file stored in Odoo (an `ir.attachment`, or a
  binary/image field) without its bytes passing through the model (#238).
  It speaks MCP's files extension (`io.modelcontextprotocol/files`,
  2026-07-28): a client that declares `download` gets a download target
  (name, type, size, SHA-256, URL) and fetches the file itself. Other clients
  get the link as text. The server keeps the file in memory for an hour
  behind an unguessable `/downloads/<token>` URL (200, or 206 for a `Range`).
  Needs `ODOO_MCP_PUBLIC_URL` in HTTP mode; without it, and on stdio, the
  answer is the file's address in Odoo. Rendering a report that was never
  generated is not covered: Odoo has no public RPC method for it.
- The server advertises the files extension (download only) in its
  capabilities.

## [4.5.0] - 2026-12-17

Admin pins commit 3abba07 (#233) today, which is after 4.4.1; the next tag
covers it and everything below.

### Security
- `binary_field_set` connects to the address it checked. A name is resolved
  once, in a worker thread, and the request goes to that IP with the name in
  the Host header and as the TLS server name, so a resolver that answers
  differently on a second lookup (DNS rebinding) never gets one. A fetch has a
  total deadline (120 s), so a source that drips its answer cannot hold an
  upload slot.
- The `/web/version` probe in `detect_api_version` no longer follows a
  redirect blindly: only to the same host (http to https) or to a host the
  SSRF guard allows.

### Added
- `scripts/live_suite.sh <series>`: the whole test suite against a real Odoo
  in Docker (a fresh database with demo data and an API key), failing on any
  failure and on any skip that is not expected for that series. Green on
  Odoo 14.0, 15.0, 16.0, 17.0, 18.0, 19.0 and 20.0. On Odoo 20 it makes a key
  of scope `rpc`, the only kind Odoo 20 accepts for RPC. Not in CI; run it
  before a release.

### Changed
- `message_post`'s `subtype` is Odoo's own name for it, and Odoo 20 renamed
  both: 'Messages' and 'Notes' there, 'Discussions' and 'Note' on 14-19. The
  result schema says so.
- An argument a tool does not have is refused, not dropped: `id` for `ids`,
  `group_by` for `groupby`, `filters` for `domain`. The error names the
  argument it probably meant, and nothing is called. **Breaking** for a client
  that sends extra keys to a tool with arguments.
- `record_update`, `records_update`, `record_import` and `binary_field_set`
  are marked destructive (they overwrite stored values), so clients ask first.
- When neither version probe reaches Odoo the server stops with one sentence
  naming `ODOO_URL`, instead of guessing XML-RPC and advising a setting that
  does not exist. An `ODOO_URL` copied from the browser (ending in `/odoo` or
  `/web`) is refused with the address to use.
- The per-connection lock is keyed on `transport_owner` when a connection
  wrapper sets it (extension contract), so per-call proxies share one lock.
- `payment_register` refuses an amount above what is still open, unless the
  decision says `overpay: true` (the difference stays as credit). Odoo's own
  wizard decides what is open, in the payment's currency at the payment date,
  so a payment from a journal in another currency is compared in that
  currency. The answer names the currency.

### Fixed
- An expired or revoked API key on Odoo 19+ says so ("Make a new one in Odoo
  under Preferences > Account Security") instead of reading as missing rights
  for five minutes.
- `model_list` says what to do when Odoo refuses `ir.model` (#233).
- `binary_field_set` checks the record and field before downloading, and holds
  the shared upload slot only while the bytes are in memory.
- The payment form in the chat has a "Keep the extra as credit" box. A refused
  amount keeps the form open and says what to tick, instead of a card naming
  a field the form did not have.
- On Odoo 14-18 a wrong `ODOO_DB` says "Odoo has no database named 'x' at
  this address. Check ODOO_DB" instead of the general authentication text,
  and an empty one says "Set ODOO_DB" instead of pointing at a setup page the
  standalone server does not have.
- An Odoo that stops or restarts mid-session is said in one sentence ("Odoo
  at ... did not answer (the connection was refused); it may be stopped or
  restarting.") instead of curl's or the socket's error text. A refused write
  adds "Nothing was written."; a dropped one still says the outcome is
  unknown.
- `message_post` with `cc` on Odoo 14-18 is refused in one sentence before
  anything is posted. Odoo 14-16 dropped the cc without a word and the tool
  reported success; 17 and 18 answered with Odoo's own ValueError.
- `payment_register` says what is left to pay in the invoice's currency
  ("500.00 USD"), which differs from the payment's when the bank journal is
  in another currency.

## [4.4.1] - 2026-12-02

### Fixed
- A JSON/2 connection used from many threads no longer keeps one curl handle
  per thread. Each handle held TLS state and an idle socket and was freed only
  for the thread that closed the connection, so a server with a large thread
  pool grew until it ran out of memory. A connection now has one handle, and
  its requests run one at a time (#229).
- `record_create`, `record_update`, `records_create` and `records_update` refuse
  a value Odoo would drop while reporting success: a field that is computed and
  read-only (`readonly` and not `store`), or a field name the model does not
  have. Nothing is written, and the error names each field (#180).
- `fields_get` is cached as the full answer per model, and a call that asks for
  some `attributes` is cut from it instead of going back to Odoo every time
  (#144).

## [4.4.0] - 2026-11-18

### Security
- HTTP mode on a non-localhost address now needs `ODOO_MCP_ALLOWED_HOSTS`,
  the host names clients use to reach the server. Requests with another
  `Host`, or with a browser `Origin` from another site, are refused. Before,
  a web page opened anywhere inside the network could rebind its own name to
  the server and call every tool with the configured API key. **Breaking:**
  a server started with `--host 0.0.0.0` (or any non-localhost address)
  without the variable now stops with an error naming it. Localhost is
  unchanged.
- `binary_field_set` no longer fetches from the shared range 100.64.0.0/10
  (Alibaba Cloud's metadata service at 100.100.100.200, Tailscale) or from
  multicast addresses. Everything blocked before stays blocked.

Both reported by Arnaud (kwalitai).

## [4.3.0] - 2026-11-16

### Changed
- The `connector-pro-prepare` skill is replaced by `connector-pro`, which is a
  few lines long (#216). It checks that Connector Pro is installed in this
  Odoo, calls `connectors()` on `pan.connector.sync`, and then makes the calls
  the module hands back, starting with `status()`. What to call lives in the
  module now, so a change to Connector Pro no longer waits for a release here.
  `skill_find` picks it for a question about a sync, a connector, Shopify,
  Exact Online or Picqer, or orders that didn't come in.
  `skill_get("connector-pro-prepare")` now returns nothing.

## [4.2.0] - 2026-11-16

### Fixed
- On an Odoo with several companies, a record created for another company
  than the user's default stored its company-specific values on the default
  company and took defaults from every company. Measured on Odoo 18, 19 and
  20: a product for company B with a cost price kept that cost on company A,
  and got the sale taxes of both companies. `record_create` and
  `records_create` now run in the company the values name, the same as
  switching company in Odoo. `records_create` takes one company per call and
  says so when the rows mix companies. The create result shows the record's
  `company_id`.
- Updating a company-specific value (such as the cost price, also through
  `product.template` or a variant's related account) with `record_update` or
  `records_update` changed the default company's value, not the record's.
  Such an update now runs in the record's own company. It is refused for
  records of several companies, or of a company the user is not in. Any
  other update runs as before.
- A `company_id` that is not a company's id (a string, or the `[id, name]`
  pair a read returns) is refused with a clear message instead of creating
  the record in the default company.
- `server_info_get` listed at most 10 companies, and for a settings manager
  also companies they cannot create in. It now lists the user's own
  companies, all of them.

### Added
- Server instructions on working with several companies: searches cover every
  company the user may access, set `company_id` only on records that belong
  to one company, and how to read or set a company-specific value of another
  company with `method_execute`.
- `record_import` accepts `allowed_company_ids` in its context, to import
  into one company.

## [4.1.5] - 2026-11-10

### Fixed
- Microsoft Copilot Studio agents can filter again. `domain` on `record_search`,
  `record_aggregate` and `record_export` had no type in the tool schema, and
  Copilot Studio drops an input it cannot give one Power Fx type, so its agents
  searched without a filter (odoo-mcp-pro-admin#661). `domain` is now JSON text
  and `fields` an array of strings, without a null default. Every Odoo operator
  still works, and a client that sends a real list is still accepted.

## [4.1.4] - 2026-11-07

### Fixed
- `message_post` with `cc` reported a validation error although the mail went
  out (#205). Odoo 19 gives a cc address that is no contact a delivery row
  without a partner, and the result required one, so an AI that trusted the
  error could send the mail twice. That row now has `partner_id: null` and the
  address in `email`.

## [4.1.3] - 2026-10-28

### Fixed
- The tool names from before 4.0.0 (`search_records`, `execute_method`, ...)
  work again. A client that keeps the tool list it read when the connector was
  added, as ChatGPT does until the connector is refreshed, kept calling them
  and got "Unknown tool" every time. Each old name runs the tool that replaced
  it, and the result carries a one-line note with the new name. The tool list
  still shows only the new names.
- When Odoo refuses a search, read, aggregate or export over a field name it
  does not know, the error now names every unknown field in the call at once,
  with the closest real names ("did you mean product_uom_id?") and how to list
  the model's fields. Odoo itself stops at the first bad name, so a call with
  three guessed names took three failed calls to fix.
- `record_get` takes `fields` as a string too, like `record_search`: a JSON
  array, or names separated by commas. Both tools accept `"name, email"`.
- `record_aggregate` sorts by a bare field name when it names one groupby or
  aggregate (`amount_total desc` with `amount_total:sum`), and `count` means
  `__count`. Odoo refused those.
- `record_aggregate` and `record_export` treat a `limit` above the server's
  record limit as the limit, as `record_search` does, instead of failing.
- `record_export` exports `id` and `partner_id/id` as database ids. They used
  to be refused as external ids; `partner_id:id` still is.

## [4.1.2] - 2026-10-27

### Fixed
- A 403 that a firewall or proxy in front of Odoo sends (an nginx IP
  allow-list, a WAF) now reads "Blocked: a firewall or proxy in front of Odoo
  refused the request". It used to come back as an AccessError, and the
  permission check cached it for five minutes as "Operation not allowed", so
  the AI told people they lacked rights they actually had. Odoo's own 403
  still means no access.

## [4.1.1] - 2026-10-27

### Fixed
- `record_import` returns Odoo's own row errors when `load()` rolls the batch
  back. It used to fail with "object of type 'bool' has no len()", because
  Odoo answers `ids: False` then.

## [4.1.0] - 2026-10-23

### Added
- `record_export` tool: compact CSV export of many records through Odoo's own
  `export_data` (the Export dialog). The header comes once, relation paths such
  as `order_id/partner_id/city` work, and Odoo's export permission applies. A
  page holds up to the server's record limit, with `has_more` for paging.
  External id paths are refused, because Odoo creates missing external ids
  during export (#185).

## [4.0.0] - 2026-10-23

### Changed (breaking)
- Every tool is now named `<object>_<verb>`, the same scheme as the hosted
  service's own tools. AI clients read the tool list on connect, so they pick
  the new names up by themselves; a prompt, skill or script that names a tool
  needs the new name.

  | Was | Now |
  |---|---|
  | `search_records` | `record_search` |
  | `get_record` | `record_get` |
  | `aggregate_records` | `record_aggregate` |
  | `create_record` / `create_records` | `record_create` / `records_create` |
  | `update_record` / `update_records` | `record_update` / `records_update` |
  | `delete_record` / `delete_records` | `record_delete` / `records_delete` |
  | `import_records` | `record_import` |
  | `list_models` | `model_list` |
  | `list_resource_templates` | `resource_template_list` |
  | `server_info` | `server_info_get` |
  | `set_binary_field` | `binary_field_set` |
  | `post_message` | `message_post` |
  | `execute_method` | `method_execute` |
  | `register_payment` | `payment_register` |
  | `find_skill` / `get_skill` | `skill_find` / `skill_get` |

### Added
- `tests/test_tool_names.py` refuses a tool name that is not `<object>_<verb>`.

## [3.1.5] - 2026-10-23

### Fixed
- Parallel tool calls on Odoo 14-18 (XML-RPC) no longer fail with
  `Connection error: Operation failed: Request-sent` or the generic
  "An error occurred while processing your request". The pooled proxies share
  one HTTP connection, and the transport now lets one request use it at a
  time (#163).

## [3.1.4] - 2026-10-19

### Added
- `aggregate_records` tool: grouped totals computed by Odoo (`read_group` on
  Odoo 14-18, `formatted_read_group` on 19+). A report over thousands of lines
  now comes back as one compact row per group (no per-group domains), with
  `has_more` for paging. Limited to 3 groupby fields and the server's record
  limit per page.
- `odoo-consultant` skill: run an Odoo implementation (phases, SPoC,
  standard vs custom with a three-year ROI rule, scope and change management).
- `create_fastmcp_app(on_skill_call=...)`: an optional hook told which skill
  `find_skill` and `get_skill` served, so a host can count skill usage.

### Changed
- Errors from Odoo read the way Odoo says them, `<ExceptionClass>: <message>`
  (`ValidationError: ...`, `AccessError: ...`, `NotFound: ...`), on JSON/2 and
  XML-RPC alike, replacing our own prefixes ("Invalid request:", "Not found:",
  "Operation failed:", "Access denied:"). The class is on
  `OdooExecutionError.error_type`. ADR 0003 amended accordingly.

### Fixed
- Error messages keep what Odoo said. The sanitizer still strips paths, code
  line numbers and tracebacks, but no longer swaps Odoo's text for a generic
  sentence ("Validation error: Please check your input", "Operation failed: {}"),
  no longer cuts "line 3" out of "required on line 3", keeps short messages, and
  reduces an XML-RPC traceback to its final `ExceptionType: message`.
- A transport failure during a write (timeout, 502, dropped socket) says the
  outcome is unknown and to check the record, instead of "Connection error",
  which invited a second post or payment.
- `execute_method` says the method ran when Odoo could not encode its return
  value, instead of reporting a failure; refuses `ids` inside `kwargs`.
- Wizard decisions refuse unknown fields instead of dropping them (a dropped
  `amount_to_pay` paid the full residual and reported success).
- `import_records` returns Odoo's warnings (e.g. several matches for a value),
  keeps the field on each error, and says when Odoo rolled back the whole batch.
- `delete_records` and `delete_record` check the ids exist first; Odoo's unlink
  answers true for an id that is not there, and so does its read.
- A misspelled model on Odoo 14-18 is named as such, not reported as "Access
  denied". On Odoo 19+ a transport failure during the access check is no
  longer cached as "Access denied" for five minutes.
- `search_records` no longer wraps its own validation errors as "Search failed:
  Invalid search criteria format"; a limit over the cap gives the cap, not the
  default; Python-style domains parse as literals, so "O'Brien" and
  "True Value Inc" survive.
- `list_models` raises when the model list cannot be read, instead of returning
  an empty list.
- `execute_method` refuses a call that would run on no records: positional
  `args` (the SDK used to drop them silently, so the method ran on an empty
  recordset and `write` returned `true`) and `ids=[]`. The error says where the
  ids go.
- `import_records` and the server instructions now explain what `lang` does to a
  translatable field when English (en_US) is not active in Odoo: Odoo writes the
  value as the base text too, so every language without its own translation shows
  it. To set one language only, use `update_field_translations`.

### Security
- `set_binary_field` no longer fetches from private, loopback, link-local or
  reserved addresses (cloud metadata included), and checks every redirect hop
  instead of following it blindly. Before this, a caller could make the server
  read its own network and hand the bytes back as an attachment. Self-hosters
  with a file server on their LAN can opt out with
  `ODOO_MCP_ALLOW_PRIVATE_FETCH=true`. Reported by kta1kri.

## [3.1.3] - 2026-10-05

### Fixed
- `execute_method` no longer reports "nothing was changed" when a method
  returns an action after doing its work (a module upgrade's `act_url`, a
  `reload`, a window showing the result). Only a dialog wizard
  (`target: 'new'`) is still refused as unsupported; any other action comes
  back as `success: true` (#156).

## [3.1.2] - 2026-09-30

### Added
- Odoo 20 support, verified against a live 20.0 instance. Detection already
  routed 20 to JSON/2; from 20 on, API keys need scope `rpc` (the default).

### Fixed
- Access checks on JSON/2 now call `has_access` instead of
  `check_access_rights`. Odoo 20 removed `check_access_rights`, and the old
  call's "not found" made every model look fully accessible on 20.

## [3.1.1] - 2026-09-18

### Fixed
- Odoo application faults (an invalid field in a domain, a method or model that
  does not exist, a denied permission, a business-rule error) are no longer
  reported as connection failures. Both transports now raise the new
  `OdooExecutionError` when Odoo received the request and refused it, and keep
  `OdooConnectionError` for a real transport failure. The tools surface Odoo's
  own message instead of the misleading "Connection error" label, and the
  fault is no longer counted as an outage or retried. `OdooExecutionError`
  subclasses `OdooConnectionError`, so callers that catch the base class are
  unaffected.
- `post_message` no longer reports a failure when Odoo posted the message but
  could not encode `message_post`'s return value (XML-RPC "cannot marshal",
  JSON/2 "not JSON serializable"). The tool now finds the new message in the
  chatter by id and returns success; a retry after such a false failure sent
  the customer's email twice. When the message cannot be found it says so and
  warns against retrying instead of guessing.
- JSON/2 authentication names a non-ASCII API key or database name (usually a
  password pasted into the API key field) instead of leaking the HTTP client's
  `'latin-1' codec can't encode character` error.

## [3.1.0] - 2026-09-05

Interactive elements, per ADR 0004: the wizard question as a form. Both
additions degrade to exactly what 3.0.0 did for a client that cannot show one.

### Added
- `register_payment` tool, the first MCP App (extension
  `io.modelcontextprotocol/ui`): in a client that renders MCP Apps, Odoo's
  register-payment wizard appears as a form in the chat with journal, amount,
  date and memo, and submitting it registers the payment. Clients without
  Apps get the same tool as a plain `execute_method` call on
  `account.move.action_register_payment`, with the `followup` dict or the
  `input_required` form below.
- `execute_method` asks a wizard's question through MCP's own round trip when
  the client can show a form (protocol 2026-07-28, `input_required`): the user
  answers the backorder / register-payment / cancel / reversal form directly,
  and the retry completes the wizard. Declining it changes nothing and reports
  `result_kind: declined`. Older clients keep the `followup` dict and the
  explicit `decision` re-call, unchanged.

## [3.0.0] - 2026-09-05

Major because the `mcp` dependency moves from 1.x to 2.x: anything installed
next to `mcp<2` stops resolving, and `create_fastmcp_app` now returns the
SDK's `MCPServer` rather than `FastMCP`. Tool and resource behaviour is
unchanged.

### Changed
- Moved to the MCP Python SDK 2.x (`mcp>=2.1.1,<3`), which speaks the final
  2026-07-28 protocol: stateless requests with no handshake, and Multi
  Round-Trip Requests for mid-call questions. The 1.x line the server was
  pinned to now receives security fixes only. `create_fastmcp_app` keeps its
  name; the streamable-HTTP flags it used to set on the server now travel as
  `STREAMABLE_HTTP_OPTIONS` into `streamable_http_app()`.
- On SDK 2.x only a `ToolError` / `ResourceError` carries its message to the
  model, so every Odoo tool and resource handler is registered through a
  wrapper that re-raises our own exceptions (business rules, permissions,
  connection failures) as that kind. What the client reads is unchanged.

## [2.4.3] - 2026-08-10

### Fixed
- Resource reads (record, search, count, fields) now run in a worker thread
  like tool calls do, so a hanging customer Odoo can no longer stall other
  users for the duration of the RPC timeout while a resource is being read.

## [2.4.2] - 2026-08-10

### Fixed
- One user with an unreachable Odoo could briefly stall the whole server.
  Model access checks ran on the event loop and probed all four CRUD
  operations even when the first probe timed out (up to 2 minutes of
  freeze per check). Access checks now run in a worker thread like every
  other Odoo call, stop at the first timeout, and report "Odoo unreachable"
  instead of a misleading "operation not allowed".

## [2.4.1] - 2026-07-26

### Fixed
- `post_message` no longer raises a `TypeError` on every call. The probe that
  checks whether `mail.message` carries `x_microsoft_message_id` passed an
  `allfields` keyword that no connection implementation accepts, then caught
  the resulting `TypeError` and retried with the supported signature. The post
  itself still succeeded, so nobody noticed, but anything watching the
  connection recorded a failed Odoo call. The probe now uses the declared
  signature directly.

## [2.3.3] - 2026-07-11

### Fixed
- The reported server version (shown in the admin footer, the `server_info`
  tool, and `--version`) was stuck at 2.3.1 because `SERVER_VERSION` in
  `server.py` was a separate constant that lagged the package version. All
  version strings now read 2.3.3, and a test keeps `SERVER_VERSION`,
  `__version__`, and `pyproject.toml` in lockstep so they cannot drift again.

## [2.3.2] - 2026-07-11

### Changed
- Licensing now reflects the project's origins. odoo-mcp-pro is a fork of
  [mcp-server-odoo](https://github.com/ivnvxd/mcp-server-odoo) by Andrey Ivanov
  (MPL-2.0). The files derived from that project keep their Mozilla Public
  License 2.0, each with an `SPDX-License-Identifier: MPL-2.0` header, and the
  full text now ships as `LICENSE.MPL-2.0`. A new `NOTICE` file lists every
  MPL-covered file. The code Pantalytics added on top (for example
  `execute_method`, the merge wizards, bulk import, and `post_message`) stays
  under the Elastic License 2.0. No runtime behavior changes.

## [2.2.0] - 2026-06-18

### Added
- **`execute_method`** tool: call any standard public Odoo method (confirm a sales order, post an invoice, validate a delivery, register a payment, mark a CRM lead won/lost, ...), the same way Odoo's own external API does — no per-method allow-list. Methods that return a follow-up wizard are driven in a stateless two-step (the wizard's fields come back so the caller re-calls with `decision`; `decision={}` accepts Odoo's defaults), the shape the MCP 2026-07-28 spec standardizes as `InputRequiredResult`/`inputResponses`. Validated against live Odoo 17, 18 and 19 for the top business actions and their Odoo-standard undo: sales confirm/cancel, invoice post/reset-or-credit-note, register/cancel payment, purchase confirm/cancel, delivery validate/return. A method needing a wizard the server has not validated is refused clearly (nothing changed) rather than guess-completed.
- **`post_message`** tool: post chatter messages and notes via the API, equivalent to clicking "Send Message" / "Log Note" in the Odoo UI. Sends synchronously within the request (no email-queue cron wait); returns the `mail.message` id, per-recipient `mail.notification` rows, and — on Odoo with `pan_outlook_pro` — the Microsoft Graph `internetMessageId` for thread reconstruction.
- **`communications`** skill: how-to for chatter API (note vs message, attachments, followers, activities) plus vanilla-vs-`pan_outlook_pro` behavioral differences. Companion to `post_message`.
- **Le Chat (Mistral) connector support**: per-AI Zitadel app routing so Le Chat can sign in via OAuth. Le Chat is a confidential client, so `/register` returns `client_secret` for it.

### Fixed
- **XML-RPC void methods no longer report a false failure**: Odoo's XML-RPC endpoint marshals with `allow_none=False`, so a method that returns `None` (e.g. `account.move.button_draft`, `account.payment.action_cancel`) raised "cannot marshal None" *after* it had already run and committed — the caller saw a false error and could retry a financial action that in fact succeeded (double draft-reset / double cancel). Such a fault is now treated as the successful void return it is. Verified on Odoo 18 and 19.
- **Connection survives server deploys**: streamable-HTTP transport now runs in stateless mode (`stateless_http=True`, `json_response=True`). Previously the server kept session state in-memory per replica, so blue/green deploys dropped `Mcp-Session-Id` mappings and Claude/ChatGPT clients reported "connection lost". Stateless requests are independent, so any replica can serve any request and rolling deploys are invisible to clients. No server-initiated notifications were in use, so no feature loss.
- **XML-RPC username resolution**: `registry.get_connection` now reads `user_conn.odoo_login` (when set) and falls back to `user_conn.email`. Odoo authenticates against `res.users.login`, which can differ from the user's email (e.g. `login="admin"`); the previous behavior locked everyone to the sign-up email.
- **`server_info` observability**: `_current_sub` is now set before the registry/rate-limit calls in `_get_user_context`, so when those raise and a tool catches the exception (notably `server_info`), usage tracking still attributes the event to the correct user instead of silently no-op'ing as `"stdio"`.

## [2.1.2] - 2026-06-17

### Fixed
- **`server_info` reports why it is not connected**: when the Odoo connection cannot be established (for example an invalid API key or an unreachable server), `server_info` now returns the reason in a new `error` field instead of only `connected: false`. AI clients can relay it so the user knows what to fix. `error` is `null` when connected.

## [1.8.0] - 2026-06-11

### Changed
- **Open-core split completed**: multi-tenant support, OAuth/Zitadel token verification, Dynamic Client Registration, and the per-user `ConnectionRegistry` moved to the private `odoo-mcp-pro-admin` package, which now has its own entry point and imports this package as a normal dependency. `mcp_server_odoo/oauth.py` and `mcp_server_odoo/registry.py` are gone; the public package is single-tenant only (one Odoo instance from env vars).
- **BREAKING**: single-tenant HTTP transport no longer supports `OAUTH_ISSUER_URL`. The HTTP transport itself is unauthenticated (your Odoo API key still protects every Odoo call); if you expose it beyond localhost, put a reverse proxy with authentication in front.
- **Repo restructure**: `tools.py`, `odoo_connection.py`, and `resources.py` split into the `tools/`, `odoo_connection/`, and `resources/` packages; oversized modules and test files split alongside. A maximum of 500 lines per Python file is now enforced in CI (`scripts/check_max_lines.py`).

### Removed
- Dead `browse` resource code and stale top-level files (forum post draft, logo/grid test pages, stale TODO).

## [1.5.0] - 2026-04-28

### Added
- **`set_binary_field`** tool: upload images and binaries to record fields by URL (e.g. `image_1920`, attachments). URL-only — `data:` URIs are rejected.
- Warning when writing `image_1920` on `product.product` falls through to the template.

## [1.4.3] - 2026-04-23

### Added
- `find_skill` tool: keyword-based skill discovery in a single call (avoids the `list_skills` + `get_skill` round-trip).

## [1.4.2] - 2026-04-23

### Added
- `list_skills` and `get_skill` exposed as MCP tools (in addition to `skill://` resources) so models can discover them when the client UI does not surface resources.

## [1.4.1] - 2026-04-23

### Fixed
- `skills/` directory now shipped inside the wheel.

## [1.4.0] - 2026-04-23

### Added
- **Skills**: Odoo workflow guides exposed as MCP resources via `skill://` URIs. First batch covers common patterns (CRM imports, partner upsert, sales orders).
- **ChatGPT connector support**: Dynamic Client Registration so ChatGPT connectors can self-register the OAuth app.

## [1.3.1] - 2026-04-17

### Changed
- License switched to **Elastic License 2.0**; open-core overlay relationship documented in README and SETUP.md.
- Documentation rewritten for open-core scope (admin/deploy content moved to the proprietary overlay).

## [1.3.0] - 2026-04-16

### Added
- **`import_records`**: idempotent upsert via Odoo's native `load()` using external IDs — re-running the same input does not create duplicates.
- Odoo domain knowledge included in MCP server instructions so models make better routing decisions (CRM vs Sales vs Subscriptions, etc.).

### Changed
- **Open-core split**: admin panel, billing, team management, and deploy infrastructure moved to the proprietary `odoo-mcp-pro-admin` overlay. This package now provides only the MCP server.
- Removed silent database guessing — database must be explicitly configured.

## [1.2.1] - 2026-04-11

### Added
- Token introspection caching (60s) with retry — fewer round-trips to the identity provider.
- Auth error pages instead of silent redirect loops on login failures.
- CORS handler on the OAuth callback route (fixes preflight returning 405).

### Changed
- Hardcoded identity-provider fallbacks removed: required env vars must be set explicitly.

## [1.2.0] - 2026-04-05

### Added
- PostHog server-side analytics for `mcp_tool_called` events. Opt-in via `POSTHOG_API_KEY`; disabled when running self-hosted without the env var.

### Changed
- Setup instructions expanded with the full Claude connector flow (Connect button, sign-in popup, OAuth approval).

### Fixed
- URL normalization: trailing slashes and paths (`/web`, `/odoo`) stripped on save for consistent matching.

## [1.1.3] - 2026-04-01

### Added
- Optional **database name** field for self-hosted Odoo where listing is blocked.
- **Test Connection** button with stored debug info for support.
- Step-by-step setup verification with a specific error per check.

### Fixed
- 404 on `check_access_rights` treated as allowed (Odoo.sh compatibility).
- Allow updating URL or database without re-entering the API key.

## [1.1.2] - 2026-03-31

### Added
- `company_id` included in smart fields; companies returned in `server_info`.

### Fixed
- Use `check_access_rights` for XML-RPC access control — no Odoo MCP module installation required.
- Fall back to standard XML-RPC when the MCP module is not installed.
- Auto-detect Odoo.sh database name when DB listing is blocked.
- Use authenticated email as Odoo username for XML-RPC auth (Odoo 14–18).

## [1.1.1] - 2026-03-31

### Fixed
- Use standard Odoo XML-RPC endpoints instead of the `/mcp/` prefix (drop the dependency on a server-side Odoo MCP module).
- Lowercase email for XML-RPC username with exact-then-lowercase fallback (Odoo stores logins lowercase).

## [1.1.0] - 2026-03-31

### Added
- **Bulk operations**: `create_records`, `update_records`, `delete_records` — operate on many records in a single call.

## [1.0.0] - 2026-03-27

### Added
- **HTTP transport** with OAuth 2.1 token introspection (PKCE).
- **Connection registry**: maps authenticated users to Odoo connections (Postgres-backed, with an in-process TTL cache).
- **`server_info`** tool: exposes server version and git commit hash.
- **Protected Resource Metadata** (RFC 9728) discovery for OAuth resource servers.

### Changed
- Architecture: from single-tenant stdio to multi-user HTTP server.
- `list_models` fetches from `ir.model` in JSON/2 mode and skips per-model permission checks for performance.
- Logout clears the upstream identity-provider session and shows the account picker on next login.

### Removed
- YOLO mode in favor of Odoo native permissions as the single source of truth.

### Note
- Admin panel, SaaS billing, team management, and deploy infrastructure shipped together with this version were later split into the proprietary `odoo-mcp-pro-admin` overlay (April 2026, see 1.3.0). This OSS package now provides only the MCP server.

## [0.4.0] - 2026-02-22

### Added
- **Structured output**: All tools return typed Pydantic models with auto-generated JSON schemas for MCP clients (`SearchResult`, `RecordResult`, `ModelsResult`, `CreateResult`, `UpdateResult`, `DeleteResult`)
- **Tool annotations**: All tools declare `readOnlyHint`, `destructiveHint`, `idempotentHint`, and `openWorldHint` via MCP `ToolAnnotations`
- **Resource annotations**: All resources declare `audience` and `priority` via MCP `Annotations`
- **Human-readable titles**: All tools and resources include `title` for better display in MCP clients

### Changed
- **MCP SDK**: Upgraded from `>=1.9.4` to `>=1.26.0,<2`
- **`get_record` structured output**: Returns `RecordResult` with separate `record` and `metadata` fields instead of injecting `_metadata` into record data
- **Tooling**: Replace black/mypy with ruff format/ty for formatting and type checking

### Fixed
- **VertexAI compatibility**: Simplified `search_records` `domain`/`fields` type hints from `Union` to `Optional[Any]` to avoid `anyOf` JSON schemas rejected by VertexAI/Google ADK (#27)
- **Stale record data**: Removed record-level caching from `read()` to prevent returning stale field values (e.g. `active`) when records change in Odoo between calls (#28)
- **Tests**: Integration tests now use `ODOO_URL` for server detection, deduplicated server checks, fixed async test handling, updated assertions for structured output types, halved suite runtime

### Removed
- Legacy error type aliases (`ToolError`, `ResourceError`, `ResourceNotFoundError`, `ResourcePermissionError`) — use `ValidationError`, `NotFoundError`, `PermissionError` directly
- Unused `_setup_handlers()` method from `OdooMCPServer`

## [0.3.1] - 2026-02-21

### Fixed
- **Authentication bypass**: Add missing `@property` on `is_authenticated` — was always truthy as a method reference, bypassing auth guards

### Changed
- Update CI dependencies (black 26.1.0, GitHub Actions v6/v7)
- Server version test validates semver format instead of hardcoded value

## [0.3.0] - 2025-09-14

### Added
- **YOLO Mode**: Development mode for testing without MCP module installation
  - Read-Only: Safe demo mode with read-only access to all models
  - Full Access: Unrestricted access for development (never use in production)
  - Works with any standard Odoo instance via native XML-RPC endpoints

## [0.2.2] - 2025-08-04

### Added
- **Direct Record URLs**: Added `url` field to `create_record` and `update_record` responses for direct access to records in Odoo

### Changed
- **Minimal Response Fields**: Reduced `create_record` and `update_record` tool responses to return only essential fields (id, name, display_name) to minimize LLM context usage
- **Smart Field Optimization**: Implemented dynamic field importance scoring to reduce smart default fields to most essential across all models, with configurable limit via `ODOO_MCP_MAX_SMART_FIELDS`

## [0.2.1] - 2025-06-28

### Changed
- **Resource Templates**: Updated `list_resource_templates` tool to clarify that query parameters are not supported in FastMCP resources

## [0.2.0] - 2025-06-19

### Added
- **Write Operations**: Enabled full CRUD functionality with `create_record`, `update_record`, and `delete_record` tools (#5)

### Changed
- **Resource Simplification**: Removed query parameters from resource URIs due to FastMCP limitations - use tools for advanced queries (#4)

### Fixed
- **Domain Parameter Parsing**: Fixed `search_records` tool to accept both JSON strings and Python-style domain strings, supporting various format variations

## [0.1.2] - 2025-06-19

### Added
- **Resource Discovery**: Added `list_resource_templates` tool to provide resource URI template information
- **HTTP Transport**: Added streamable-http transport support for web and remote access

## [0.1.1] - 2025-06-16

### Fixed
- **HTTPS Connection**: Fixed SSL/TLS support by using `SafeTransport` for HTTPS URLs instead of regular `Transport`
- **Database Validation**: Skip database existence check when database is explicitly configured, as listing may be restricted for security

## [0.1.0] - 2025-06-08

### Added

#### Core Features
- **MCP Server**: Full Model Context Protocol implementation using FastMCP with stdio transport
- **Dual Authentication**: API key and username/password authentication
- **Resource System**: Complete `odoo://` URI schema with 5 operations (record, search, browse, count, fields)
- **Tools**: `search_records`, `get_record`, `list_models` with smart field selection
- **Auto-Discovery**: Automatic database detection and connection management

#### Data & Performance
- **LLM-Optimized Output**: Hierarchical text formatting for AI consumption
- **Connection Pooling**: Efficient connection reuse with health checks
- **Pagination**: Smart handling of large datasets
- **Caching**: Performance optimization for frequently accessed data
- **Error Handling**: Comprehensive error sanitization and user-friendly messages

#### Security & Access Control
- **Multi-layered Security**: Odoo permissions + MCP-specific access controls
- **Session Management**: Automatic credential injection and session handling
- **Audit Logging**: Complete operation logging for security

## Limitations
- **No Prompts**: Guided workflows not available
- **Alpha Status**: API may change before 1.0.0

**Note**: This alpha release provides production-ready data access for Odoo via AI assistants.

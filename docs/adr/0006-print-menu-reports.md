# ADR 0006: Odoo's Print menu over the API, through a throw-away mail template

- Status: Accepted (built on `claude/pdf-report-export`)
- Date: 2026-12-21
- Scope: `tools/reports.py`, `tools/print_menu.py`, `tools/report_render.py`,
  `call_method` in both connection classes.
- Numbering: 0005 is the object-storage upload ADR on its own branch.

## Context

The user asks for "the quotation as a PDF". In Odoo that is the gear menu on
the record: **Print > Quotation / Order**, or on a transfer **Print >
Delivery Slip**. Until now the AI could only hand over a PDF that already sat
on the record as an attachment (`file_get`). A quote that was never printed
had no route at all.

What we want: the AI sees the same Print menu the user sees (same names, same
set, the user's groups applied, any model) and gets one entry as a download
link, without side effects. Printing in the UI changes nothing on the record;
the only exception is a report configured to keep its PDF (`attachment` on
`ir.actions.report`), which stores the PDF on the record the first time.

It must work on vanilla Odoo 14 to 19, Community and Enterprise, Odoo Online
included, with the member's own API key. A route that needs our `pan_apps`
module would not reach Odoo Online.

## What was checked, and against what

Source: `github.com/odoo/odoo` branches 14.0, 15.0, 16.0, 17.0, 18.0, 19.0 and
master. Behaviour: official `odoo:<series>` Docker images 14.0 to 19.0 with
`sale_management, account, stock` and demo data, called over XML-RPC (14-18)
and JSON/2 (19) as an **admin** and as a **plain salesman** (Sales: own
documents, Inventory user, Billing), each with their own API key.

| Option | Verdict | Evidence |
|---|---|---|
| A public method on `ir.actions.report` that renders | None exists | Public methods per version: `report_action` (returns an action dict), `retrieve_attachment` (reads an already stored copy), `get_paperformat`, `barcode`, `get_valid_action_reports` (18+). Rendering is `_render_qweb_pdf` / `_render` everywhere: private, refused over RPC. |
| `/report/pdf/<report>/<ids>` with the API key | Does not work, any version | The route is `auth='user'` in 14-master. `_auth_method_user` only checks the session uid; the Bearer/API-key check exists from 18 but only for routes declared `auth='bearer'` (`ir_http.py`). Tried on 17: Basic and Bearer with a valid key both 303 to `/web/login`. |
| Log a web session in with the API key | Refused | `res.users._check_credentials` accepts an API key only when `interactive` is False; `/web/session/authenticate` is interactive. Tried on 17: `AccessDenied`. |
| Invoice-only routes (`invoice_pdf_report_id`, send & print wizards, `action_print_pdf`) | Rejected | One model each, and the send wizards mark the record sent / post in the chatter. |
| Portal URL with `access_token` (`get_portal_url(report_type='pdf')`) | Rejected | Only models with a portal page and only their main report; writes an `access_token` on the record when it has none. |
| **A throw-away `mail.template` holding the report** | **Chosen** | See below. |

## Decision

Two tools: `report_list(model, record_id)` and `report_get(model,
record_id, report_id)`. `report_get` uses the verb of `file_get`, which also hands out a download link
(chosen 21-12-2026 by the agent, at Rutger's request, over `report_print`: no new verb in the naming rule).

### The menu (`print_menu.py`)

Exactly what the web client asks:

- `ir.actions.actions.get_bindings(model)` (public, groups applied with
  `sudo` inside), `report` key, entries whose `binding_view_types` contains
  `form` when a record is given (the gear on a form), `list` otherwise.
- Odoo 18+: `ir.actions.report.get_valid_action_reports(ids, model,
  record_ids)` drops a report whose domain excludes the record (on 19 an
  "Original Bills" report disappears from a customer invoice).
- Odoo 14 and 15: `get_bindings` returns a `defaultdict`, which Odoo's
  XML-RPC marshaller refuses (`cannot marshal <class
  'collections.defaultdict'>`, seen on both; 16 wraps it in a `frozendict`).
  There the same set is read from `ir.actions.report` (`model`,
  `binding_model_id != False`, `binding_type = 'report'`) and the user's
  groups are applied here. Version is asked of the Odoo, so no call is made
  that is known to fault (a fault is an error log, an error log is an alert).
- A window action can sit in the Print menu too (stock's "Labels" on 18/19
  opens a wizard). It is listed with `printable: false`; printing it is
  refused with "open it in Odoo".

`ir.actions.report` is readable by a plain internal user on every version
tested, despite base's CSV granting it to `group_system` only; if a database
locks it down, the menu still lists the names and every entry is treated as
printable.

### Printing (`report_render.py`)

A `mail.template` with a report attached renders that report when its
attachments are computed. So: create a template whose only content is the
report (`model_id` comes from `default_get` with `default_model` in the
context, because a plain user cannot read `ir.model`), render, delete it.

- **Odoo 17+** (`report_template_ids` exists): create a `mail.compose.message`
  (`template_id`, `model`, `res_ids`, `composition_mode='comment'`). Its
  stored compute `_compute_attachment_ids` renders the report into an
  `ir.attachment` with `res_model='mail.compose.message', res_id=0`. We read
  it and delete it. Nothing is sent: sending is `action_send_mail`, which we
  never call. The composer is transient and cannot be deleted by a user
  ("no group allows this"); Odoo's vacuum removes it. The file name is
  Odoo's own `print_report_name` ("Order - S00024.pdf").
  Attachments a hook adds that belong to the record (account_edi's
  `_process_attachments_for_template_post`) are linked to the record and are
  left alone; only the loose ones are deleted.
- **Odoo 14-16** (`report_template` exists): `mail.template.generate_email(
  res_id, ['subject'])`, public, returns `attachments: [(name, base64)]` and
  creates nothing. (`fields=[]` crashes on a `KeyError` in 16, hence
  `subject`.) Its file name is `report.<technical name>.pdf`, so the file is
  named "<menu entry> - <record>.pdf".

Both end in `ir.actions.report._render_qweb_pdf`, the function the Print
route calls, so the PDF and its side effects are the Print menu's: a report
with `attachment` set stores the PDF on the record the first time and returns
that stored copy afterwards (seen: the 14-16 invoice report). The result says
so (`keeps_copy`).

Measured on every image, as both users: the record's `write_date`, its
chatter message count, its attachment count (except `keeps_copy` reports,
which store their PDF and, on 14, set it as the record's main attachment,
exactly as Print does),
the number of helper templates and of loose composer attachments are the
same before and after a print. A quotation stays a quotation, not "sent".

### Costs, stated

- **Odoo 14**: a plain user may create a `mail.template` but not delete one
  (`access_mail_template ... 1,1,1,0`; 15+ is `1,1,1,1`). There the helper is
  kept and reused, one per report, named "MCP print helper (temporary)", and
  the result says it stayed under Email Templates. An admin can delete them.
  Accepted (21-12-2026, the agent at Rutger's request): Odoo 14 is out of
  support, it is one reused record per report with a name that explains
  itself, and refusing plain users would take Print away on 14 altogether.
- The template exists for the length of one call, created in the user's name.
  It has no subject, body or recipients, so the
  "Restrict Template Rendering" setting does not apply to it
  (`_check_access_right_dynamic_template` only fires on dynamic content).
- Needs the `mail` module, which every app that has a Print menu depends on.
  Without it the tool says so.
- A report that fails in the UI fails here with Odoo's own message (seen:
  "Original Bills" on an invoice with no vendor bill attached).
- `call_method` in both connection classes now takes `model` and `method`
  positional-only, so an Odoo method with an argument of its own called
  `model` (`get_valid_action_reports`) still receives it. No caller passed
  them by keyword.

## Rejected: a method in `pan_apps`

A public `render_report(report, ids)` in our module would be one call and no
helper record, but it reaches only databases that installed the module, and
never Odoo Online. The template route works everywhere; revisit only if a
customer hits a case it cannot serve.

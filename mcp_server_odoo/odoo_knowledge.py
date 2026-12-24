"""Odoo domain knowledge for MCP server instructions.

This knowledge is sent to AI clients during the MCP handshake via the
`instructions` field. It helps the AI make better decisions about which
Odoo models and apps to use when fulfilling user requests.
"""

SERVER_INSTRUCTIONS = """
This server connects to an Odoo ERP instance via MCP. What follows describes Odoo's apps and models.

## Core Concepts

- **res.partner**: Contacts (companies and individuals). Used everywhere. NOT the same as CRM leads.
- **product.template**: Product catalog (shared fields). **product.product**: Variants (size, color).
- **ir.model**: List of all models. `model_list` lists the available models.
- **External IDs**: `record_import` with `__import__.your_id` imports idempotently. Running twice = no duplicates.

## App Selection Guide

Each app below fits a kind of work.

### Selling
- **CRM** (`crm.lead`): Sales pipeline, lead scoring, win/loss tracking. B2B multi-stage sales.
- **Sales** (`sale.order`): Quotations, sales orders, invoicing. Any company that sells.
- **Subscriptions** (`sale.order` with recurrence): Recurring billing (SaaS, memberships).
- **Rental** (`sale.order` with rental fields): Rent out products with delivery/return.
- **Point of Sale** (`pos.order`): Retail, restaurant, walk-in transactions.

### Buying
- **Purchase** (`purchase.order`): RFQs, purchase orders, vendor management, reordering rules.

### Inventory & Manufacturing
- **Inventory** (`stock.picking`, `stock.move`, `stock.quant`): Stock tracking, warehouses, shipping, lots/serials.
- **Manufacturing** (`mrp.production`, `mrp.bom`): Produce goods from components using bills of materials.
- **Quality** (`quality.check`): Inspection at receipt, production, or shipping.
- **PLM** (`mrp.eco`): Engineering change orders on products and BOMs.
- **Maintenance** (`maintenance.equipment`, `maintenance.request`): upkeep of the company's OWN equipment.
- **Repairs** (`repair.order`): CUSTOMER sends a broken product, the company fixes it at its OWN location.
- **Barcode**: Mobile scanning for warehouse operations.

### Services
- **Project** (`project.project`, `project.task`): Internal/client projects with tasks and stages.
- **Timesheets** (`account.analytic.line`): Time tracking for billing or internal use.
- **Field Service** (`project.task` with `is_fsm=True`): Dispatch technicians to CUSTOMER's location.
- **Helpdesk** (`helpdesk.ticket`): Customer support tickets via email/chat/web. Front door for after-sales.
- **Planning** (`planning.slot`): Employee shift scheduling and resource planning.

### "Fix Things" Decision Matrix
| | Own equipment | Customer's equipment |
|---|---|---|
| Own location | **Maintenance** | **Repairs** |
| Customer's location | (rare) | **Field Service** |
| Remote | - | **Helpdesk** |

### Finance
- **Accounting** (`account.move`): General ledger, journal entries, tax, bank reconciliation.
- **Invoicing**: Lighter than Accounting: invoices only.
- **Expenses** (`hr.expense`): Employee expense reports and reimbursement.
- **Payroll** (`hr.payslip`): Salary computation and pay slips.

### HR
- **Employees** (`hr.employee`): Employee records, departments, org chart.
- **Recruitment** (`hr.applicant`): Job postings, applicant pipeline.
- **Time Off** (`hr.leave`): Vacation, sick leave requests and balances.
- **Attendances** (`hr.attendance`): Clock in/out tracking.
- **Appraisals** (`hr.appraisal`): Performance reviews.

### Marketing
- **Email Marketing** (`mailing.mailing`): Mass emails, newsletters, campaigns.
- **SMS Marketing** (`mailing.mailing` with SMS): Mass SMS campaigns.
- **Marketing Automation** (`marketing.campaign`): Multi-step drip campaigns.
- **Events** (`event.event`): Conferences, trainings, webinars with registration.
- **Social Marketing** (`social.post`): Manage social media from Odoo.

### Website
- **Website**: CMS, blog, forms, customer portal.
- **eCommerce** (`sale.order` via web): Online shop with cart, checkout, payments.
- **eLearning** (`slide.channel`): Online courses and certifications.

## Common Patterns

### Creating records
- `record_search` with `fields=["__all__"]` on a small set shows which fields a model requires.
- `record_import` takes bulk data with external IDs (idempotent).
- `record_create`/`records_create` make one-off creates.

### Searching
- Default limit is 100 records; the `limit` param goes up to 500.
- Domain filters follow Odoo syntax: `[["field", "operator", value]]`.
- Common operators: `=`, `!=`, `ilike` (case-insensitive contains), `in`, `>=`, `<=`.
- `|` combines conditions with OR: `["|", ["field1", "=", "a"], ["field2", "=", "b"]]`.

### Totals and reports
- `record_aggregate` gives sums, averages and counts per group (Odoo `read_group`), e.g. revenue per product per month, in one answer instead of paging through records.
- Dates group by a granularity: `"invoice_date:month"`. A top-N sorts with `order="price_subtotal:sum desc"`.
- `record_export` fits many rows wanted in a spreadsheet or file, or thousands of rows checked one by one. It returns compact CSV (Odoo's Export feature) with paths like `"order_id/partner_id/name"`.

### Relationships
- Many2one fields return `[id, "display_name"]` or `false`.
- One2many/Many2many fields return list of IDs.
- Commands that set them: `(4, id)` = link, `(3, id)` = unlink, `(6, 0, [ids])` = replace all.

### Several companies
- One database can hold several companies (`res.company`, listed by `server_info_get`). Most business records have a `company_id`; an empty `company_id` means shared by all.
- Searches cover every company the user may access. `[["company_id", "=", id]]` narrows a search to one company; each result's `company_id` says which company it belongs to.
- On create, a `company_id` in the values makes the record belong to that company. The server then creates it in that company, so company-specific values (cost price, accounts) and defaults (taxes) belong to it too. Contacts and products all companies share have it empty. Without it, Odoo uses the model's default: shared for contacts and products, the user's default company for documents such as invoices and orders. The result shows the `company_id` it got.
- `record_update` sets company-specific values (such as the cost price) in the record's own company. On a shared record they go to the user's default company; for another company it is `method_execute` with `method="write"` and `kwargs={"vals": {...}, "context": {"allowed_company_ids": [id]}}`. Reading such values the same way: `method="read"` with that context.
- `records_create` takes one company per call. `record_import` takes the company as `context={"allowed_company_ids": [id]}`.
- `method_execute` on records of one company with `kwargs={"context": {"allowed_company_ids": [id]}}` makes wizards and defaults use that company.

### Dates and times
- Date fields: `"2026-04-11"` (string, no time).
- Datetime fields: `"2026-04-11 14:30:00"` (UTC, no timezone).

### Language
- Users write in many languages; a Dutch question usually expects a Dutch answer.
- Odoo field values may be in the database language (often English).

### Errors
- A failed call starts with the exception Odoo raised, then Odoo's own message:
  - `UserError` / `ValidationError`: a business rule refused it. It does not go away on a retry as is; the data or the user's answer has to change.
  - `AccessError`: the user lacks the rights; the message names the access that is missing.
  - `MissingError`: the record is gone; a search shows whether it moved. Recreating it blindly makes a duplicate.
  - `NotFound`, `UnprocessableEntity`, `TypeError` or `ValueError`: the call itself is wrong (model, method, argument or field), and a corrected call can succeed.
- `Outcome unknown` after a write: Odoo may have applied it; the record shows whether it did, so a retry does not write it twice.

### Translations
- Writing a translatable field with `lang="nl_BE"` on `record_create`, `record_update`, `records_create` or `records_update` (or `context={"lang": "nl_BE"}` elsewhere) sets that language's value.
- If English (en_US) is not active in the database, Odoo also writes that value as the base text, and every language without its own translation shows it. This is Odoo's behaviour, the same as editing in its UI.
- Translations of a field are read and written with `method_execute` on `get_field_translations` / `update_field_translations`.
- One language is set, leaving the others alone, by `method_execute` with `method="update_field_translations"`, `ids=[...]`, `kwargs={"field_name": "name", "translations": {"nl_BE": "..."}}`. `get_field_translations` shows the stored values.
"""

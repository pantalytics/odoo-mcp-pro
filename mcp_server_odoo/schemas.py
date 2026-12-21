# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025 Andrey Ivanov <ivnv.xd@gmail.com>
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
#
# Derived from mcp-server-odoo (https://github.com/ivnvxd/mcp-server-odoo).
# This file stays under the Mozilla Public License 2.0; see LICENSE.MPL-2.0.
"""Pydantic models for structured tool output.

These models define the response schemas for MCP tools, enabling
automatic JSON schema generation and output validation by MCP clients.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

# --- Search Records ---


class SearchResult(BaseModel):
    """Result of a record search operation."""

    records: List[Dict[str, Any]] = Field(description="List of matching records")
    total: int = Field(description="Total number of records matching the domain")
    limit: int = Field(description="Maximum records returned per page")
    offset: int = Field(description="Number of records skipped")
    model: str = Field(description="Odoo model name that was searched")
    has_more: bool = Field(default=False, description="More records match than were returned")
    next_offset: Optional[int] = Field(
        default=None, description="The offset that returns the next records"
    )
    message: Optional[str] = Field(
        default=None, description="Why fewer records came back than the limit allows"
    )
    warnings: Optional[List[str]] = Field(
        default=None,
        description="Fields left out because the model has no such field, with close real names",
    )


# --- Aggregate Records ---


class AggregateResult(BaseModel):
    """Result of a grouped aggregation."""

    model: str = Field(description="Odoo model name that was aggregated")
    groups: List[Dict[str, Any]] = Field(
        description=(
            "One row per group: each groupby spec, each aggregate spec and "
            "'__count' (records in the group)"
        )
    )
    limit: int = Field(description="Maximum groups returned per page")
    offset: int = Field(description="Number of groups skipped")
    has_more: bool = Field(description="True when more groups follow; raise offset to read them")
    warnings: Optional[List[str]] = Field(
        default=None,
        description="Fields left out because the model has no such field, with close real names",
    )


# --- Export Records ---


class ExportResult(BaseModel):
    """Result of a compact CSV export."""

    model: str = Field(description="Odoo model name that was exported")
    csv: str = Field(description="CSV text: a header line, then one line per row")
    records: int = Field(description="Records exported in this page")
    limit: int = Field(description="Maximum records per page")
    offset: int = Field(description="Number of records skipped")
    has_more: bool = Field(description="True when more records follow; raise offset to read them")
    message: Optional[str] = Field(
        default=None, description="Set when the page was cut short, with the offset to go on from"
    )
    warnings: Optional[List[str]] = Field(
        default=None,
        description="Fields left out because the model has no such field, with close real names",
    )


# --- Get Record ---


class FieldSelectionMetadata(BaseModel):
    """Metadata about which fields were returned and why."""

    fields_returned: int = Field(description="Number of fields in the response")
    field_selection_method: str = Field(
        description="How fields were selected (smart_defaults, explicit, all)"
    )
    total_fields_available: Optional[int] = Field(
        default=None, description="Total fields on the model"
    )
    note: Optional[str] = Field(
        default=None,
        description="Guidance on how to request more fields",
    )


class RecordResult(BaseModel):
    """Result of retrieving a single record by ID."""

    record: Dict[str, Any] = Field(description="Record data with requested fields")
    metadata: Optional[FieldSelectionMetadata] = Field(
        default=None,
        description="Field selection metadata (present when using smart defaults)",
    )
    warnings: Optional[List[str]] = Field(
        default=None,
        description="Fields left out because the model has no such field, with close real names",
    )


# --- List Models ---


class ModelOperations(BaseModel):
    """Allowed CRUD operations for a model."""

    read: bool = Field(description="Can read records")
    write: bool = Field(description="Can update records")
    create: bool = Field(description="Can create records")
    unlink: bool = Field(description="Can delete records")


class ModelInfo(BaseModel):
    """Information about an MCP-enabled Odoo model."""

    model: str = Field(description="Technical model name (e.g. 'res.partner')")
    name: str = Field(description="Human-readable model name")
    operations: Optional[ModelOperations] = Field(
        default=None, description="Allowed operations (standard mode only)"
    )


class ModelsResult(BaseModel):
    """Result of listing available models."""

    models: List[ModelInfo] = Field(description="List of available models")
    total: Optional[int] = Field(default=None, description="Total number of models")
    error: Optional[str] = Field(default=None, description="Error message if model listing failed")


# --- List Resource Templates ---


class ResourceTemplateParameter(BaseModel):
    """Parameter definition for a resource template."""

    model: str = Field(description="Odoo model name (e.g., res.partner)")
    record_id: Optional[str] = Field(default=None, description="Record ID (e.g., 10)")


class ResourceTemplateInfo(BaseModel):
    """Information about an available resource URI template."""

    uri_template: str = Field(description="URI template pattern")
    description: str = Field(description="What this resource provides")
    parameters: Dict[str, str] = Field(description="Template parameter descriptions")
    example: str = Field(description="Example URI")
    note: Optional[str] = Field(default=None, description="Additional usage notes")


class ResourceTemplatesResult(BaseModel):
    """Result of listing resource templates."""

    templates: List[ResourceTemplateInfo] = Field(description="Available resource templates")
    enabled_models: List[str] = Field(description="Sample of models usable with these templates")
    total_models: int = Field(description="Total number of enabled models")
    note: str = Field(description="Usage guidance for resources vs tools")


# --- Create Record ---


class CreateResult(BaseModel):
    """Result of creating a new record."""

    success: bool = Field(description="Whether the record was created successfully")
    record: Dict[str, Any] = Field(description="Essential fields of the created record")
    url: str = Field(description="Direct URL to the record in Odoo web interface")
    message: str = Field(description="Human-readable success message")


# --- Update Record ---


class UpdateResult(BaseModel):
    """Result of updating an existing record."""

    success: bool = Field(description="Whether the record was updated successfully")
    record: Dict[str, Any] = Field(description="Essential fields of the updated record")
    url: str = Field(description="Direct URL to the record in Odoo web interface")
    message: str = Field(description="Human-readable success message")
    changes: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Written fields whose value changed: id, field, old and new "
        "(long values cut, html as a summary). Empty when nothing changed",
    )
    changes_omitted: Optional[int] = Field(
        default=None, description="How many more changes there were than listed"
    )


# --- Delete Record ---


class DeleteResult(BaseModel):
    """Result of deleting a record."""

    success: bool = Field(description="Whether the record was deleted successfully")
    deleted_id: int = Field(description="ID of the deleted record")
    deleted_name: str = Field(description="Display name of the deleted record")
    message: str = Field(description="Human-readable success message")


# --- Post Message (chatter) ---


class PostMessageNotification(BaseModel):
    """One mail.notification row created by a chatter post."""

    partner_id: Optional[int] = Field(
        default=None,
        description=(
            "res.partner id of the recipient. None for a cc address that is no "
            "contact in Odoo: its row carries the address in `email` instead."
        ),
    )
    partner_name: str = Field(default="", description="Display name of the recipient")
    email: Optional[str] = Field(
        default=None,
        description="The address a cc recipient without a contact was mailed at (Odoo 19+)",
    )
    type: str = Field(description="notification_type — 'inbox' or 'email'")
    status: str = Field(description="notification_status — 'sent', 'exception', 'ready', etc.")
    failure_reason: Optional[str] = Field(
        default=None, description="Failure detail when status is 'exception'"
    )


class PostMessageResult(BaseModel):
    """Result of posting a chatter message via mail.thread.message_post."""

    success: bool = Field(description="Whether the post succeeded")
    message_id: int = Field(description="ID of the created mail.message")
    subtype: Optional[str] = Field(
        default=None,
        description=(
            "Odoo's name for the subtype: 'Discussions' (mt_comment) or 'Note' "
            "(mt_note) on Odoo 14-19, 'Messages' and 'Notes' on Odoo 20"
        ),
    )
    body_preview: Optional[str] = Field(
        default=None,
        description=(
            "First characters of the body as Odoo stored it. Check it: seeing "
            "'&lt;p&gt;' instead of '<p>' means the markup was escaped and the "
            "recipient got literal tags."
        ),
    )
    body_repaired: bool = Field(
        default=False,
        description=(
            "True when the body arrived HTML-escaped ('&lt;p&gt;') and was unescaped "
            "before posting. The message went out correctly; fix the caller so it "
            "passes real markup."
        ),
    )
    attachment_count: int = Field(
        default=0, description="Number of attachments linked to the message"
    )
    notifications: List[PostMessageNotification] = Field(
        default_factory=list,
        description="Per-recipient delivery rows. Empty for silent notes without explicit partner_ids.",
    )
    outlook_pro_message_id: Optional[str] = Field(
        default=None,
        description="x_microsoft_message_id when pan_outlook_pro is installed and the send went via Graph",
    )
    record_url: str = Field(description="Direct URL to the record in Odoo")
    degraded_details: List[str] = Field(
        default_factory=list,
        description=(
            "Detail sections that could not be read back after a successful post "
            "(e.g. 'message details', 'notification status'). The message itself "
            "was posted; only the follow-up enrichment failed."
        ),
    )
    message: str = Field(description="Human-readable summary")


# --- Execute Method ---


class ExecuteMethodResult(BaseModel):
    """Result of calling an arbitrary public ORM method via method_execute."""

    success: bool = Field(description="Whether the method call returned without error")
    model: str = Field(description="Odoo model the method was called on")
    method: str = Field(description="Method name that was called")
    result_kind: str = Field(
        description=(
            "Shape of the return value: 'value' (bool/number/string/None), "
            "'records' (list of record ids), 'action' (Odoo returned an action: "
            "with success False a wizard that still needs a follow-up decision, "
            "with success True the method already ran and the action is only "
            "what the Odoo UI would show next, e.g. a URL), 'completed' "
            "(a known wizard was driven to completion for you), 'declined' (the "
            "user declined or cancelled the wizard's form; nothing was changed and "
            "success is False), or 'unsupported' (the method needs a follow-up "
            "wizard this server has not validated; nothing was changed and "
            "success is False)"
        ),
    )
    result: Any = Field(
        default=None,
        description="Raw return value from the method, as Odoo sent it back",
    )
    action: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "The raw Odoo action dict when a method returned a wizard/window action. "
            "Present for result_kind 'action' and, for traceability, 'completed'."
        ),
    )
    followup: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Present when result_kind == 'action' for a KNOWN wizard that was not "
            "completed (no decision supplied and the client cannot be asked). "
            "Describes the decision fields so a caller or flow can re-call with "
            "decision={...}."
        ),
    )
    message: str = Field(description="Human-readable summary")


# --- Bulk Operations ---


class BulkCreateResult(BaseModel):
    """Result of bulk creating records."""

    success: bool = Field(description="Whether all records were created successfully")
    created_ids: List[int] = Field(description="IDs of the created records")
    count: int = Field(description="Number of records created")
    model: str = Field(description="Odoo model name")
    message: str = Field(description="Human-readable success message")


class BulkUpdateResult(BaseModel):
    """Result of bulk updating records."""

    success: bool = Field(description="Whether all records were updated successfully")
    updated_ids: List[int] = Field(description="IDs of the updated records")
    count: int = Field(description="Number of records updated")
    model: str = Field(description="Odoo model name")
    message: str = Field(description="Human-readable success message")
    changes: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Written fields whose value changed: id, field, old and new "
        "(long values cut, html as a summary). Empty when nothing changed",
    )
    changes_omitted: Optional[int] = Field(
        default=None, description="How many more changes there were than listed"
    )


class BulkDeleteResult(BaseModel):
    """Result of bulk deleting records."""

    success: bool = Field(description="Whether all records were deleted successfully")
    deleted_ids: List[int] = Field(description="IDs of the deleted records")
    count: int = Field(description="Number of records deleted")
    model: str = Field(description="Odoo model name")
    message: str = Field(description="Human-readable success message")


# --- Import (load) ---


class ImportResult(BaseModel):
    """Result of importing records via Odoo's load() method with external ID support."""

    success: bool = Field(description="Whether all records were imported successfully")
    imported: int = Field(description="Number of records imported (created or updated)")
    errors: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="List of errors with row index, message and field",
    )
    warnings: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Rows Odoo imported with a caveat, e.g. several matches for a value",
    )
    ids: List[int] = Field(
        default_factory=list,
        description="IDs of created/updated records",
    )
    model: str = Field(description="Odoo model name")
    message: str = Field(description="Human-readable summary message")


# --- Binary Field Upload ---


class BinaryFieldResult(BaseModel):
    """Result of writing a binary/image field on a record."""

    success: bool = Field(description="Whether the field was written successfully")
    model: str = Field(description="Odoo model name")
    record_id: int = Field(description="Record ID that was updated")
    field: str = Field(
        description="Binary field actually written (may differ from the requested field)"
    )
    size_bytes: int = Field(description="Size of the uploaded bytes (before base64 encoding)")
    sha256: Optional[str] = Field(
        default=None, description="SHA-256 of the bytes written, base64url without padding"
    )
    url: str = Field(description="Direct URL to the record in Odoo web interface")
    message: str = Field(description="Human-readable success or warning message")


# --- File download ---


class FileGetResult(BaseModel):
    """A file read from Odoo and offered to the client for download."""

    name: str = Field(description="File name")
    mime_type: str = Field(description="MIME type")
    size_bytes: int = Field(description="Size of the file in bytes")
    sha256: str = Field(description="SHA-256 of the file, base64url without padding")
    delivered: bool = Field(
        description="True when the client received the file as a download; "
        "False when only a link (or no file) came back"
    )
    download_url: Optional[str] = Field(
        default=None, description="Short-lived link to the file on this server, if any"
    )
    expires_at: Optional[str] = Field(
        default=None, description="When download_url stops working (ISO 8601, UTC)"
    )
    odoo_url: str = Field(description="The same file in Odoo, for a signed-in user")
    message: str = Field(description="What happened, in one sentence")


class PrintMenuEntry(BaseModel):
    """One line of Odoo's Print menu (gear icon) for a model."""

    report_id: int = Field(description="Pass this to report_get")
    name: str = Field(description="The name the Print menu shows")
    printable: bool = Field(
        description="False for an entry that opens a form in Odoo instead of printing"
    )
    keeps_copy: bool = Field(
        default=False,
        description="Odoo stores the printed PDF on the record the first time, and "
        "hands back that stored copy afterwards (as the Print menu does)",
    )


class ReportListResult(BaseModel):
    """The Print menu Odoo shows for a model or one record."""

    model: str = Field(description="Odoo model name")
    record_id: Optional[int] = Field(default=None, description="Record the menu is for")
    record_name: Optional[str] = Field(default=None, description="That record's display name")
    reports: List[PrintMenuEntry] = Field(description="The menu, in Odoo's order")
    message: str = Field(description="What happened, in one sentence")


# --- Server Info ---


class ServerInfoResult(BaseModel):
    """Server version and connection status."""

    version: str = Field(description="MCP server version")
    git_commit: str = Field(description="Git commit hash of the running build")
    api_version: str = Field(description="Odoo API version (json2 or xmlrpc)")
    odoo_url: str = Field(description="Connected Odoo instance URL")
    database: Optional[str] = Field(
        default=None,
        description="Active Odoo database name. None on JSON/2 single-tenant where the API key resolves it server-side.",
    )
    connected: bool = Field(description="Whether the server is connected to Odoo")
    error: Optional[str] = Field(
        default=None,
        description="Why the connection is not established, when connected is false (e.g. an invalid API key or an unreachable server). None when connected. Relay this to the user so they can fix it.",
    )
    runtime_id: str = Field(description="Server runtime identifier")
    companies: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The companies this user may access (id and name). Searches cover all of them; filter on company_id for one. On create, set company_id to choose the company.",
    )
    connections: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description=(
            "Connections this caller may target, each {id, url, db}. Pass the id "
            "as the `connection` argument on any tool to target that connection. "
            "Only present on hosted multi-tenant servers; absent (None) when "
            "self-hosting a single connection."
        ),
    )

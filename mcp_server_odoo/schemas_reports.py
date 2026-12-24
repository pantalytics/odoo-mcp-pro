"""Result models of the Print menu tools (report_list), kept apart from
schemas.py for the 500-line limit; schemas.py re-exports them."""

from typing import List, Optional

from pydantic import BaseModel, Field


class PrintMenuEntry(BaseModel):
    """One line of Odoo's Print menu (gear icon) for a model."""

    report_id: int = Field(description="Id of this Print menu entry")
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

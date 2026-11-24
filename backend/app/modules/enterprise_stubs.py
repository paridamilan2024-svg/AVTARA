"""Enterprise AI Module Stubs (Salesforce AI, SAP AI) ready for future implementation."""
from . import AvtaraModule, register_module

register_module(
    AvtaraModule(
        id="salesforce_ai",
        name="Salesforce AI",
        icon="☁️",
        href="/connectors",
        description="CRM leads, pipeline updates, and automatic meeting-to-Salesforce sync.",
        status="planned",
        tools=[
            "salesforce_search_leads",
            "salesforce_create_lead",
            "salesforce_log_meeting",
        ],
    )
)

register_module(
    AvtaraModule(
        id="sap_ai",
        name="SAP AI",
        icon="🏢",
        href="/connectors",
        description="ERP orders, invoices, and real-time inventory lookups.",
        status="planned",
        tools=[
            "sap_get_order",
            "sap_check_inventory",
            "sap_get_invoice",
        ],
    )
)

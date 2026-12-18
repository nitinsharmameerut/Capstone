"""Agentic transaction reconciliation system.

Ingests invoices, receipts, and bank statements (PDF / image / CSV),
performs a three-way match against purchase orders, flags mismatches,
duplicates and anomalies, explains exceptions in plain language, and
routes uncertain cases to a human approval queue.
"""

__version__ = "1.0.0"
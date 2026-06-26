"""Invoice extraction & validation core ("the heart").

Package layout:
    config          - env-driven settings
    schema          - Pydantic data contract (LLM output + decision + Odoo payload)
    ingest          - scan inbox, hash PDFs
    gemini_service  - concrete Gemini provider (PDF bytes -> JSON), transport retries
    llm_service     - provider-agnostic interface + repair/fallback orchestration
    suppliers       - Approved Supplier List load + fuzzy match
    validate        - pure-Python guard over the LLM output
    decide          - deterministic, ordered, first-match-wins decision engine
    ledger          - JSON duplicate-detection ledger
    report          - per-invoice JSON + run report
"""

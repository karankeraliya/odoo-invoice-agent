"""Odoo integration ("the tail").

Decoupled from the extraction core: reads the JSON payloads produced by the
agent and pushes them into Odoo over XML-RPC.

Package layout:
    odoo_writer     - XML-RPC client: connect, map payload -> account.move, post
"""

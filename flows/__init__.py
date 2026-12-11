"""Flows: one module per site / job, each exposing ``@task`` functions.

``python -m browser_engine tasks`` imports every module in this package (names
starting with ``_`` are skipped -- ``_template_flow.py`` is the skeleton to copy)
and lists the tasks it registers. See docs/WRITING_FLOWS.md.
"""

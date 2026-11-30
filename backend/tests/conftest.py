"""Shared pytest configuration.

The ``ci`` Hypothesis profile is registered unconditionally, so property tests that fetch it by
name behave the same wherever the suite runs and never depend on environment variables.
"""

from __future__ import annotations

from hypothesis import settings

settings.register_profile("ci", max_examples=100, deadline=None)

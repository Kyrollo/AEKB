"""Acquisition manifest, 7-field rights evaluator, and seed connectors."""

from aekb.acquisition.rights import RightsDecision, evaluate_item_rights
from aekb.acquisition.seed_connectors import (
    DiscoveredCandidate,
    PoliteHttpClient,
    discover_seed_source,
    load_seed_manifest,
    parse_html_book_links,
    parse_markdown_book_links,
)

__all__ = [
    "DiscoveredCandidate",
    "PoliteHttpClient",
    "RightsDecision",
    "discover_seed_source",
    "evaluate_item_rights",
    "load_seed_manifest",
    "parse_html_book_links",
    "parse_markdown_book_links",
]

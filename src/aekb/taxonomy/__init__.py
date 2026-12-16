"""Software-focused taxonomy and scope classifier."""

from aekb.taxonomy.software_taxonomy import (
    CATEGORIES,
    DIMENSIONS,
    TaxonomyCategory,
    classify_text_scope,
    map_categories,
)

__all__ = ["CATEGORIES", "DIMENSIONS", "TaxonomyCategory", "classify_text_scope", "map_categories"]

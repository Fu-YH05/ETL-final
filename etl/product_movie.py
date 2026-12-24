"""Shared product-to-movie upsert.

The same (product_id, movie_id) link can be produced by catalogue enrichment,
IMDb auto-linking and merge decisions. A later, weaker rule must not downgrade
an already stronger link. Merge confidence stays in merge_decision; this table
keeps the strongest product-specific evidence.
"""

PRODUCT_MOVIE_UPSERT = '''
    INSERT INTO product_movie(product_id, movie_id, relation_type, confidence, evidence, rule_version)
    VALUES (%s, %s, 'edition_of', %s, %s, %s)
    ON CONFLICT (product_id, movie_id) DO UPDATE SET
        confidence=excluded.confidence,
        evidence=excluded.evidence,
        rule_version=excluded.rule_version
    WHERE product_movie.confidence IS NULL
       OR excluded.confidence > product_movie.confidence
'''

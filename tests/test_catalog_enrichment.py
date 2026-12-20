from etl.enrich_catalog import decision, read_releases, title_parts
from etl.review_body_sentiment import label


def test_catalogue_title_only_does_not_confirm_a_film():
    title, key, years = title_parts('Cars (Mandarin Chinese Edition) [DVD]')
    row = dict(asin='TEST000001', title=title, key=key, years=years)
    work = dict(tconst='tt0317219', kind='movie', year=2006)
    assert decision(row, {key: {'tt0317219': work}}, {}, {}, 2006)[0] == 'pending'
    assert title_parts('Cars (2006) (Criterion Collection Edition) [DVD]')[1:] == ('cars', {2006})


def test_exact_franchise_identity_excludes_box_sets_and_other_products():
    releases = read_releases()
    works = {tconst: dict(tconst=tconst, kind='movie', year=int(row['us_wide_date'][:4]))
             for tconst, row in releases.items()}
    for text, expected in (
        ("Harry Potter and the Sorcerer's Stone [DVD]", 'movie'),
        ('Harry Potter and the Deathly Hallows, Part 2 (+ UltraViolet Digital Copy) [Blu-ray]', 'movie'),
        ('Harry Potter: Years 1-5', 'boxset'),
        ('Harry Potter and the Deathly Hallows Part 1 & Part 2 [DVD]', 'boxset'),
        ('Harry Potter and the Chamber of Secrets Original Soundtrack', 'non_movie'),
        ('Seekers Guide To Harry Potter', 'pending'),
    ):
        title, key, years = title_parts(text)
        row = dict(asin='TEST000001', title=title, key=key, years=years)
        assert decision(row, {}, works, releases, 2012)[0] == expected


def test_vader_score_boundaries():
    assert [label(score) for score in (-0.05, -0.0499, 0, 0.0499, 0.05)] == [
        'negative', 'neutral', 'neutral', 'neutral', 'positive']


def test_bulk_matching_requires_distinct_evidence_and_respects_review_dates():
    from etl.bulk_catalog import choose
    works = {i: dict(kind='movie', year=y, title='The Same Name') for i,y in [('old',1980),('new',2009)]}
    row = dict(key='the same name',title='The Same Name',years=[])
    ids = list(works)
    hits = {'old': {'nm1': [1,1], 'nm2': [1,1]}}
    assert choose(row, ids, works, 2010, hits)[0]=='old'
    assert choose(row, ids, works, 2010, dict(hits,new={'nm3':[1,9]})) is None
    assert choose(row, ids, works, 1970, hits) is None
    assert choose(dict(row,title='The Same Name Collection'), ids, works, 2010, hits) is None
    assert choose(row, ['old'], works, 2010, {})[2]<.95
    assert choose(row, ['old'], works, 2010, {'old':{'nm1':[1,1]}})[2]>=.95

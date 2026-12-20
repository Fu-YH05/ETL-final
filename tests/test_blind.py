import pytest
from warehouse import audit, blind


def test_conflicting_adjudications():
    values = [dict(adjudication=x, raw='movie') for x in ('movie', 'series')]
    assert audit.merged_labels({'4': values}) == ({}, ['4'])


def test_duplicate_ids(tmp_path):
    file = tmp_path / 'a.csv'
    audit.write_csv(file,['sample_id'],[dict(sample_id=1)]*2)
    with pytest.raises(ValueError):
        audit.load_labels([file],audit.CLASS_LABELS)


def test_reviewer_overlap(monkeypatch):
    def rows(path):
        return [dict(sample_id=str(i), product_id='p',title_raw='a',media_format='',
                     evidence='x',movie_title='b',review_text='text') for i in range(100)]
    monkeypatch.setattr(audit,'read_csv',rows)
    jobs = blind.assignments()
    for sheet in (0,1):
        sets = [{r[0] for r in sheets[sheet]} for sheets in jobs.values()]
        assert len(set.union(*sets)) == 100
        assert not set.intersection(*sets)
        assert [len(a & sets[i-1]) for i,a in enumerate(sets)] == [30]*3
    data={str(i):str(i%2) for i in range(30)}
    result=audit.pairwise_kappa([(p,data) for p in 'ABC'])
    assert len(result)==3 and all(r['kappa']==1 for r in result)

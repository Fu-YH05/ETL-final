import csv

from warehouse import audit


def write_csv(path, columns, rows):
    with open(path, 'w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def classification_key(path):
    rows = [
        dict(sample_id='1', group='S01', model_classification='movie', model_basis='b1',
             model_title_type='movie', model_movie_title='A', model_movie_year='2001',
             stratum_size='100', sample_size='2', weight='50.0'),
        dict(sample_id='2', group='S01', model_classification='movie', model_basis='b1',
             model_title_type='movie', model_movie_title='B', model_movie_year='2002',
             stratum_size='100', sample_size='2', weight='50.0'),
        dict(sample_id='3', group='S02', model_classification='series', model_basis='b2',
             model_title_type='tvSeries', model_movie_title='', model_movie_year='',
             stratum_size='50', sample_size='1', weight='50.0'),
        dict(sample_id='4', group='S03', model_classification='pending', model_basis='b3',
             model_title_type='', model_movie_title='', model_movie_year='',
             stratum_size='70', sample_size='1', weight='70.0'),
    ]
    write_csv(path, audit.CLASS_KEY_COLUMNS, rows)


def classification_labels(path, labels, adjudication=None):
    rows = []
    for sample_id, label in labels.items():
        rows.append(dict(sample_id=sample_id, product_id='P', title_raw='T',
                         media_format='', evidence='', human_label=label,
                         human_confidence='', notes='',
                         adjudication=(adjudication or {}).get(sample_id, ''), labeler=''))
    write_csv(path, audit.CLASS_COLUMNS, rows)


def test_wilson_bounds():
    low, high = audit.wilson(0, 10)
    assert low == 0 and 0 < high < 0.35
    low, high = audit.wilson(10, 10)
    assert high == 1 and 0.65 < low < 1


def test_cohen_kappa_extremes():
    assert audit.cohen_kappa(list('abab'), list('abab')) == 1
    value = audit.cohen_kappa(list('aabb'), list('abab'))
    assert value is not None and abs(value) < 1e-9


def test_prf_zero_f1_when_no_overlap():
    confusion = {('positive', 'negative'): 4, ('negative', 'positive'): 2}
    metric = audit.prf(confusion, 'positive')
    assert metric['precision'] == 0
    assert metric['recall'] == 0
    assert metric['f1'] == 0.0


def test_score_classification_excludes_unclear_and_separates_pending(tmp_path):
    key = tmp_path / 'key.csv'
    labels = tmp_path / 'labels.csv'
    classification_key(key)
    classification_labels(labels, {'1': 'movie', '2': 'unclear', '3': 'non_film',
                                   '4': 'movie'})

    result = audit.score_classification([str(labels)], str(key))

    assert result['decided'] == 3
    assert result['unclear'] == 1
    assert result['unclear_rate'] == 0.25
    assert result['movie_class_precision'] == 1.0
    # S02 是剧集层，参与漏判统计；S03 是待确认层，单独统计，不混入 excluded。
    assert result['excluded_population'] == 50
    assert result['excluded_movie_rate'] == 0.0
    assert result['pending_population'] == 70
    assert result['pending_movie_rate'] == 1.0
    assert result['estimated_missed_movies'] == 0.0
    assert result['estimated_recall'] == 1.0


def test_score_classification_invalid_label_is_not_counted(tmp_path):
    key = tmp_path / 'key.csv'
    labels = tmp_path / 'labels.csv'
    classification_key(key)
    classification_labels(labels, {'1': 'movie', '3': 'sitcom'})

    result = audit.score_classification([str(labels)], str(key))

    assert result['invalid_labels'] == ['sitcom']
    assert result['decided'] == 1
    assert result['movie_class_precision'] == 1.0


def test_kappa_uses_independent_labels_not_adjudication(tmp_path):
    key = tmp_path / 'key.csv'
    first = tmp_path / 'a.csv'
    second = tmp_path / 'b.csv'
    rows = []
    for sample_id in range(1, 13):
        rows.append(dict(sample_id=str(sample_id), group='S01',
                         model_classification='movie', model_basis='b1',
                         model_title_type='movie', model_movie_title='', model_movie_year='',
                         stratum_size='100', sample_size='12', weight='8.333333'))
    write_csv(key, audit.CLASS_KEY_COLUMNS, rows)
    classification_labels(first, {str(i): 'movie' for i in range(1, 13)})
    classification_labels(second, {str(i): 'non_film' for i in range(1, 13)},
                          {str(i): 'movie' for i in range(1, 13)})

    result = audit.score_classification([str(first), str(second)], str(key))

    assert result['movie_class_precision'] == 1.0
    assert result['kappa']['overlap'] == 12
    assert result['kappa']['kappa'] == 0.0
    assert result['kappa']['reliable'] is False


def test_kappa_skips_small_overlap(tmp_path):
    key = tmp_path / 'key.csv'
    first = tmp_path / 'a.csv'
    second = tmp_path / 'b.csv'
    classification_key(key)
    classification_labels(first, {'1': 'movie', '2': 'movie', '3': 'series'})
    classification_labels(second, {'1': 'movie', '2': 'movie', '3': 'series'})

    result = audit.score_classification([str(first), str(second)], str(key))

    assert result['kappa'] is None


def test_score_sentiment_weighted_and_sample_metrics(tmp_path):
    key = tmp_path / 'key.csv'
    labels = tmp_path / 'labels.csv'
    write_csv(key, audit.SENTIMENT_KEY_COLUMNS, [
        dict(sample_id='1', model_label='positive', compound='0.8', score_tenths='50',
             stratum_size='10', sample_size='2', weight='5.0'),
        dict(sample_id='2', model_label='positive', compound='0.3', score_tenths='40',
             stratum_size='10', sample_size='2', weight='5.0'),
        dict(sample_id='3', model_label='negative', compound='-0.6', score_tenths='20',
             stratum_size='10', sample_size='2', weight='5.0'),
        dict(sample_id='4', model_label='neutral', compound='0.0', score_tenths='30',
             stratum_size='4', sample_size='2', weight='2.0'),
    ])
    write_csv(labels, audit.SENTIMENT_COLUMNS, [
        dict(sample_id='1', review_id='r1', movie_title='', review_text='',
             human_label='positive', human_confidence='', notes='', adjudication='', labeler=''),
        dict(sample_id='2', review_id='r2', movie_title='', review_text='',
             human_label='negative', human_confidence='', notes='', adjudication='', labeler=''),
        dict(sample_id='3', review_id='r3', movie_title='', review_text='',
             human_label='negative', human_confidence='', notes='', adjudication='', labeler=''),
        dict(sample_id='4', review_id='r4', movie_title='', review_text='',
             human_label='neutral', human_confidence='', notes='', adjudication='', labeler=''),
    ])

    result = audit.score_sentiment([str(labels)], str(key))

    assert result['accuracy'] == 0.75
    assert result['all_positive_baseline'] == 0.25
    # 加权后负类样本占 5/17，正类占 10/17，中性 2/17。
    assert abs(result['weighted_accuracy'] - (5 + 5 + 2) / 17) < 1e-9
    assert abs(result['weighted_all_positive_baseline'] - 5 / 17) < 1e-9
    assert result['metrics']['positive']['recall'] == 1.0
    assert result['metrics']['negative']['precision'] == 1.0
    assert result['weighted_metrics']['positive']['precision'] == 0.5
# PostgreSQL 专项优化实验

- 快照：`wh_bulk_20261215_v2`
- 实验 Schema：`exp_pg`
- 轮数：5（每轮先预热）
- PostgreSQL：16.15

## PG-04 单列索引与复合索引

| 变体 | 中位数 ms | 均值 ms | 标准差 ms | 最小 | 最大 |
|---|---:|---:|---:|---:|---:|
| baseline | 81.088 | 85.77 | 28.862 | 57.315 | 140.67 |
| single_index | 2.037 | 1.742 | 0.652 | 0.875 | 2.624 |
| composite_index | 1.665 | 1.667 | 0.345 | 1.155 | 2.116 |

结果一致：`True`

### 执行计划

```text
--- composite_index ---
Aggregate  (cost=5412.00..5412.01 rows=1 width=8) (actual time=0.295..0.296 rows=1 loops=1)
  Buffers: shared hit=75
  ->  Bitmap Heap Scan on review  (cost=38.45..5406.63 rows=2149 width=0) (actual time=0.043..0.213 rows=2320 loops=1)
        Recheck Cond: ((movie_id = '5ab04412-3205-5d63-85ea-084c7f9e0ccb'::text) AND (score_tenths = 50))
        Heap Blocks: exact=70
        Buffers: shared hit=75
        ->  Bitmap Index Scan on idx_review_movie_score  (cost=0.00..37.91 rows=2149 width=0) (actual time=0.031..0.032 rows=2320 loops=1)
              Index Cond: ((movie_id = '5ab04412-3205-5d63-85ea-084c7f9e0ccb'::text) AND (score_tenths = 50))
              Buffers: shared hit=5
Planning Time: 0.049 ms
Execution Time: 0.308 ms

--- baseline ---
Finalize Aggregate  (cost=16026.30..16026.31 rows=1 width=8) (actual time=150.003..155.530 rows=1 loops=1)
  Buffers: shared hit=3840 read=7040
  ->  Gather  (cost=16026.09..16026.30 rows=2 width=8) (actual time=83.785..155.520 rows=3 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=3840 read=7040
        ->  Partial Aggregate  (cost=15026.09..15026.10 rows=1 width=8) (actual time=42.309..42.310 rows=1 loops=3)
              Buffers: shared hit=3840 read=7040
              ->  Parallel Seq Scan on review  (cost=0.00..15023.85 rows=895 width=0) (actual time=36.905..42.270 rows=773 loops=3)
                    Filter: ((movie_id = '5ab04412-3205-5d63-85ea-084c7f9e0ccb'::text) AND (score_tenths = 50))
                    Rows Removed by Filter: 220232
                    Buffers: shared hit=3840 read=7040
Planning:
  Buffers: shared hit=5
Planning Time: 0.290 ms
Execution Time: 155.568 ms

--- single_index ---
Aggregate  (cost=8308.07..8308.08 rows=1 width=8) (actual time=0.491..0.492 rows=1 loops=1)
  Buffers: shared hit=70 read=7
  ->  Bitmap Heap Scan on review  (cost=53.29..8302.70 rows=2149 width=0) (actual time=0.105..0.422 rows=2320 loops=1)
        Recheck Cond: (movie_id = '5ab04412-3205-5d63-85ea-084c7f9e0ccb'::text)
        Filter: (score_tenths = 50)
        Rows Removed by Filter: 1890
        Heap Blocks: exact=70
        Buffers: shared hit=70 read=7
        ->  Bitmap Index Scan on idx_review_movie  (cost=0.00..52.75 rows=4310 width=0) (actual time=0.095..0.095 rows=4210 loops=1)
              Index Cond: (movie_id = '5ab04412-3205-5d63-85ea-084c7f9e0ccb'::text)
              Buffers: shared read=7
Planning:
  Buffers: shared hit=15 read=1
Planning Time: 0.275 ms
Execution Time: 0.507 ms

```

## PG-01 选择性等值查询与 B-tree 索引

评分 10（约 5.8 万行）选择性较高，索引应明显占优。

| 变体 | 中位数 ms | 均值 ms | 标准差 ms | 最小 | 最大 |
|---|---:|---:|---:|---:|---:|
| baseline | 63.934 | 63.485 | 6.234 | 56.876 | 74.438 |
| btree | 28.104 | 49.437 | 43.924 | 24.476 | 137.219 |

结果一致：`True`

### 执行计划

```text
--- btree ---
Aggregate  (cost=12473.10..12473.11 rows=1 width=8) (actual time=29.892..29.893 rows=1 loops=1)
  Buffers: shared hit=9990
  ->  Bitmap Heap Scan on review  (cost=680.13..12320.94 rows=60865 width=0) (actual time=6.443..25.456 rows=58220 loops=1)
        Recheck Cond: (score_tenths = 10)
        Heap Blocks: exact=9938
        Buffers: shared hit=9990
        ->  Bitmap Index Scan on idx_review_score  (cost=0.00..664.91 rows=60865 width=0) (actual time=4.067..4.067 rows=58220 loops=1)
              Index Cond: (score_tenths = 10)
              Buffers: shared hit=52
Planning Time: 0.156 ms
Execution Time: 30.222 ms

--- baseline ---
Finalize Aggregate  (cost=15396.82..15396.83 rows=1 width=8) (actual time=60.610..66.418 rows=1 loops=1)
  Buffers: shared hit=10693 read=187
  ->  Gather  (cost=15396.61..15396.82 rows=2 width=8) (actual time=60.379..66.410 rows=3 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=10693 read=187
        ->  Partial Aggregate  (cost=14396.61..14396.62 rows=1 width=8) (actual time=25.646..25.647 rows=1 loops=3)
              Buffers: shared hit=10693 read=187
              ->  Parallel Seq Scan on review  (cost=0.00..14333.21 rows=25360 width=0) (actual time=0.010..24.555 rows=19407 loops=3)
                    Filter: (score_tenths = 10)
                    Rows Removed by Filter: 201599
                    Buffers: shared hit=10693 read=187
Planning:
  Buffers: shared hit=5
Planning Time: 0.607 ms
Execution Time: 66.455 ms

```

## PG-01B 高频等值查询与 B-tree 索引（对照）

评分 50 占 33 万行，索引不再占优，保留为负面对照。

| 变体 | 中位数 ms | 均值 ms | 标准差 ms | 最小 | 最大 |
|---|---:|---:|---:|---:|---:|
| baseline | 67.856 | 94.827 | 38.366 | 60.892 | 145.218 |
| btree | 59.261 | 57.676 | 3.813 | 50.493 | 61.55 |

结果一致：`True`

### 执行计划

```text
--- btree ---
Finalize Aggregate  (cost=15677.57..15677.58 rows=1 width=8) (actual time=50.229..55.231 rows=1 loops=1)
  Buffers: shared hit=10880
  ->  Gather  (cost=15677.36..15677.57 rows=2 width=8) (actual time=50.009..55.223 rows=3 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=10880
        ->  Partial Aggregate  (cost=14677.36..14677.37 rows=1 width=8) (actual time=27.225..27.226 rows=1 loops=3)
              Buffers: shared hit=10880
              ->  Parallel Seq Scan on review  (cost=0.00..14333.21 rows=137659 width=0) (actual time=0.009..22.450 rows=110089 loops=3)
                    Filter: (score_tenths = 50)
                    Rows Removed by Filter: 110916
                    Buffers: shared hit=10880
Planning Time: 0.096 ms
Execution Time: 55.262 ms

--- baseline ---
Finalize Aggregate  (cost=15677.57..15677.58 rows=1 width=8) (actual time=130.187..134.062 rows=1 loops=1)
  Buffers: shared hit=10880
  ->  Gather  (cost=15677.36..15677.57 rows=2 width=8) (actual time=65.038..134.051 rows=3 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=10880
        ->  Partial Aggregate  (cost=14677.36..14677.37 rows=1 width=8) (actual time=30.458..30.459 rows=1 loops=3)
              Buffers: shared hit=10880
              ->  Parallel Seq Scan on review  (cost=0.00..14333.21 rows=137659 width=0) (actual time=0.006..24.978 rows=110089 loops=3)
                    Filter: (score_tenths = 50)
                    Rows Removed by Filter: 110916
                    Buffers: shared hit=10880
Planning:
  Buffers: shared hit=5
Planning Time: 0.573 ms
Execution Time: 134.095 ms

```

## PG-02 实时聚合与预聚合

| 变体 | 中位数 ms | 均值 ms | 标准差 ms | 最小 | 最大 |
|---|---:|---:|---:|---:|---:|
| baseline | 104.523 | 112.265 | 18.197 | 100.808 | 148.548 |
| preaggregated | 1.152 | 1.222 | 0.164 | 1.086 | 1.543 |

结果一致：`True`

### 执行计划

```text
--- baseline ---
Finalize GroupAggregate  (cost=19165.91..20460.16 rows=4823 width=48) (actual time=102.080..107.697 rows=181 loops=1)
  Group Key: (date_trunc('month'::text, to_timestamp((review_time_unix)::double precision)))
  Buffers: shared hit=10896
  ->  Gather Merge  (cost=19165.91..20291.36 rows=9646 width=48) (actual time=102.069..107.477 rows=531 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=10896
        ->  Sort  (cost=18165.89..18177.95 rows=4823 width=48) (actual time=79.343..79.351 rows=177 loops=3)
              Sort Key: (date_trunc('month'::text, to_timestamp((review_time_unix)::double precision)))
              Sort Method: quicksort  Memory: 38kB
              Buffers: shared hit=10896
              Worker 0:  Sort Method: quicksort  Memory: 38kB
              Worker 1:  Sort Method: quicksort  Memory: 38kB
              ->  Partial HashAggregate  (cost=17786.42..17870.82 rows=4823 width=48) (actual time=79.262..79.295 rows=177 loops=3)
                    Group Key: date_trunc('month'::text, to_timestamp((review_time_unix)::double precision))
                    Batches: 1  Memory Usage: 241kB
                    Buffers: shared hit=10880
                    Worker 0:  Batches: 1  Memory Usage: 241kB
                    Worker 1:  Batches: 1  Memory Usage: 241kB
                    ->  Parallel Seq Scan on review  (cost=0.00..15714.49 rows=276257 width=12) (actual time=0.012..52.960 rows=221005 loops=3)
                          Buffers: shared hit=10880
Planning Time: 0.177 ms
Execution Time: 107.908 ms

--- preaggregated ---
Sort  (cost=10.60..11.05 rows=181 width=28) (actual time=0.046..0.052 rows=181 loops=1)
  Sort Key: month
  Sort Method: quicksort  Memory: 34kB
  Buffers: shared hit=2
  ->  Seq Scan on review_month  (cost=0.00..3.81 rows=181 width=28) (actual time=0.011..0.020 rows=181 loops=1)
        Buffers: shared hit=2
Planning Time: 0.053 ms
Execution Time: 0.066 ms

```

## PG-03 多表关联与反规范化

| 变体 | 中位数 ms | 均值 ms | 标准差 ms | 最小 | 最大 |
|---|---:|---:|---:|---:|---:|
| baseline | 72.578 | 73.627 | 4.593 | 68.375 | 82.217 |
| denormalized | 4.147 | 4.09 | 0.259 | 3.694 | 4.419 |

结果一致：`True`

### 执行计划

```text
--- baseline ---
Limit  (cost=20168.51..20168.56 rows=20 width=100) (actual time=78.760..83.554 rows=20 loops=1)
  Buffers: shared hit=12614
  ->  Sort  (cost=20168.51..20184.70 rows=6476 width=100) (actual time=78.759..83.552 rows=20 loops=1)
        Sort Key: (count(*)) DESC, m.movie_id
        Sort Method: top-N heapsort  Memory: 29kB
        Buffers: shared hit=12614
        ->  Finalize HashAggregate  (cost=19899.05..19996.19 rows=6476 width=100) (actual time=76.694..82.880 rows=3417 loops=1)
              Group Key: m.movie_id, m.title
              Batches: 1  Memory Usage: 1233kB
              Buffers: shared hit=12614
              ->  Gather  (cost=18409.57..19769.53 rows=12952 width=100) (actual time=74.658..80.100 rows=3878 loops=1)
                    Workers Planned: 2
                    Workers Launched: 2
                    Buffers: shared hit=12614
                    ->  Partial HashAggregate  (cost=17409.57..17474.33 rows=6476 width=100) (actual time=52.598..52.779 rows=1293 loops=3)
                          Group Key: m.movie_id, m.title
                          Batches: 1  Memory Usage: 465kB
                          Buffers: shared hit=12614
                          Worker 0:  Batches: 1  Memory Usage: 721kB
                          Worker 1:  Batches: 1  Memory Usage: 721kB
                          ->  Hash Join  (cost=1390.66..16739.35 rows=67022 width=64) (actual time=6.651..42.472 rows=66100 loops=3)
                                Hash Cond: (r.movie_id = m.movie_id)
                                Buffers: shared hit=12614
                                ->  Parallel Seq Scan on review r  (cost=0.00..13642.57 rows=276257 width=41) (actual time=0.004..13.748 rows=221005 loops=3)
                                      Buffers: shared hit=10880
                                ->  Hash  (cost=1344.99..1344.99 rows=3654 width=97) (actual time=6.472..6.474 rows=3417 loops=3)
                                      Buckets: 4096  Batches: 1  Memory Usage: 456kB
                                      Buffers: shared hit=1728
                                      ->  Hash Join  (cost=461.24..1344.99 rows=3654 width=97) (actual time=2.031..5.971 rows=3417 loops=3)
                                            Hash Cond: (g.movie_id = m.movie_id)
                                            Buffers: shared hit=1728
                                            ->  Seq Scan on genre g  (cost=0.00..815.34 rows=8500 width=44) (actual time=0.060..2.945 rows=8483 loops=3)
                                                  Filter: (genre = 'Drama'::text)
                                                  Rows Removed by Filter: 26024
                                                  Buffers: shared hit=1152
                                            ->  Hash  (cost=380.29..380.29 rows=6476 width=53) (actual time=1.945..1.945 rows=6476 loops=3)
                                                  Buckets: 8192  Batches: 1  Memory Usage: 605kB
                                                  Buffers: shared hit=576
                                                  ->  Seq Scan on movie m  (cost=0.00..380.29 rows=6476 width=53) (actual time=0.046..1.209 rows=6476 loops=3)
                                                        Filter: (release_year >= 2000)
                                                        Rows Removed by Filter: 8587
                                                        Buffers: shared hit=576
Planning:
  Buffers: shared hit=18
Planning Time: 0.337 ms
Execution Time: 84.038 ms

--- denormalized ---
Limit  (cost=1131.95..1132.00 rows=20 width=100) (actual time=5.607..5.610 rows=20 loops=1)
  Buffers: shared hit=512
  ->  Sort  (cost=1131.95..1140.74 rows=3516 width=100) (actual time=5.606..5.607 rows=20 loops=1)
        Sort Key: reviews DESC, movie_id
        Sort Method: top-N heapsort  Memory: 29kB
        Buffers: shared hit=512
        ->  Seq Scan on movie_genre_stats  (cost=0.00..1038.39 rows=3516 width=100) (actual time=0.012..4.946 rows=3417 loops=1)
              Filter: ((release_year >= 2000) AND (genre = 'Drama'::text))
              Rows Removed by Filter: 31090
              Buffers: shared hit=512
Planning Time: 0.063 ms
Execution Time: 5.625 ms

```

## 存储占用

| 对象 | 大小 |
|---|---|
| exp_pg.review | 103 MB |
| exp_pg.movie | 1544 kB |
| exp_pg.genre | 3080 kB |
| exp_pg.review_month | 24 kB |
| exp_pg.movie_genre_stats | 4104 kB |

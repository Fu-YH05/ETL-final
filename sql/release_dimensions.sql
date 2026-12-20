-- 上映时间维度与上映证据表。执行前 search_path 必须指向目标分析快照，
-- 且快照内已存在 movie（快照中 movie.movie_id 为 text，三表统一按 text 引用）。
-- 设计说明见 docs/电影上映日期来源调查.md 第十节。

CREATE TABLE dim_date (
    date_key         integer PRIMARY KEY,
    full_date        date NOT NULL UNIQUE,
    calendar_year    integer NOT NULL,
    calendar_month   integer NOT NULL,
    calendar_quarter integer NOT NULL,
    half_year        integer NOT NULL,
    day_of_month     integer NOT NULL,
    day_of_year      integer NOT NULL,
    iso_week         integer NOT NULL,
    iso_year         integer NOT NULL,
    iso_weekday      integer NOT NULL,
    weekday_name     text NOT NULL,
    is_weekend       boolean NOT NULL,
    is_leap_year     boolean NOT NULL,
    month_start      date NOT NULL,
    month_end        date NOT NULL,
    quarter_start    date NOT NULL,
    quarter_end      date NOT NULL,
    CHECK (calendar_month BETWEEN 1 AND 12),
    CHECK (calendar_quarter BETWEEN 1 AND 4),
    CHECK (half_year IN (1, 2)),
    CHECK (iso_weekday BETWEEN 1 AND 7),
    -- 日期键必须与年月日一致，避免维度表自身出现错位键。
    CHECK (date_key = calendar_year * 10000 + calendar_month * 100 + day_of_month),
    CHECK (extract(year FROM full_date) = calendar_year
           AND extract(month FROM full_date) = calendar_month
           AND extract(day FROM full_date) = day_of_month
           AND extract(doy FROM full_date) = day_of_year
           AND extract(isodow FROM full_date) = iso_weekday
           AND extract(quarter FROM full_date) = calendar_quarter),
    CHECK (month_start <= full_date AND full_date <= month_end
           AND extract(day FROM month_start) = 1
           AND month_end = (month_start + interval '1 month - 1 day')::date),
    CHECK (quarter_start <= full_date AND full_date <= quarter_end
           AND extract(month FROM quarter_start) IN (1, 4, 7, 10)
           AND extract(day FROM quarter_start) = 1
           AND quarter_end = (quarter_start + interval '3 months - 1 day')::date)
);

CREATE TABLE movie_release_event (
    release_event_id    text PRIMARY KEY,
    movie_id            text NOT NULL REFERENCES movie(movie_id),
    imdb_id             text NOT NULL,
    wikidata_qid        text NOT NULL,
    statement_id        text,
    date_precision      text NOT NULL,
    release_decade      integer,
    release_year        integer,
    release_month       integer,
    release_date        date,
    date_key            integer REFERENCES dim_date(date_key),
    location_entity     text,
    location_label      text,
    location_type       text,
    country_code        char(2),
    jurisdiction_entity text,
    release_type        text NOT NULL DEFAULT 'unknown',
    source_name         text NOT NULL,
    source_url          text NOT NULL,
    source_batch        integer NOT NULL,
    retrieved_at        timestamptz NOT NULL,
    confidence          numeric NOT NULL,
    rule_version        text NOT NULL,
    -- 选择表的复合外键以 (事件, 电影) 为参照，保证事件归属可校验。
    UNIQUE (release_event_id, movie_id),
    CHECK (date_precision IN ('day', 'month', 'year', 'decade')),
    CHECK (release_type IN ('premiere', 'festival', 'theatrical', 'digital', 'reissue', 'unknown')),
    CHECK (location_type IS NULL OR location_type IN
           ('country', 'city', 'region', 'historical_state', 'film_festival', 'other')),
    CHECK (confidence BETWEEN 0 AND 1),
    CHECK (release_month IS NULL OR release_month BETWEEN 1 AND 12),
    -- 年代只在 decade 精度出现，且必须是整十年份；非年代精度不得填写。
    CHECK (date_precision = 'decade' OR release_decade IS NULL),
    CHECK (release_decade IS NULL OR mod(release_decade, 10) = 0),
    -- 日期键只能由完整日期推出，拒绝"有键无日期"或"键与日期不一致"。
    CHECK (date_key IS NULL OR release_date IS NOT NULL),
    CHECK (date_key IS NULL OR date_key = CAST(to_char(release_date, 'YYYYMMDD') AS integer)),
    -- 精度与字段组合：日/月/年/年代四种精度各自只允许一套字段填写方式。
    CHECK (
        (date_precision = 'day'
            AND release_date IS NOT NULL AND date_key IS NOT NULL
            AND release_year IS NOT NULL AND release_month IS NOT NULL
            AND extract(year FROM release_date) = release_year
            AND extract(month FROM release_date) = release_month)
     OR (date_precision = 'month'
            AND release_date IS NULL AND date_key IS NULL
            AND release_year IS NOT NULL AND release_month IS NOT NULL)
     OR (date_precision = 'year'
            AND release_date IS NULL AND date_key IS NULL
            AND release_year IS NOT NULL AND release_month IS NULL)
     OR (date_precision = 'decade'
            AND release_date IS NULL AND date_key IS NULL
            AND release_year IS NULL AND release_month IS NULL AND release_decade IS NOT NULL)
    )
);

CREATE INDEX movie_release_event_movie_idx ON movie_release_event(movie_id);
CREATE INDEX movie_release_event_date_idx ON movie_release_event(date_key) WHERE date_key IS NOT NULL;
CREATE INDEX movie_release_event_year_idx ON movie_release_event(release_year) WHERE release_year IS NOT NULL;
CREATE INDEX movie_release_event_location_idx ON movie_release_event(location_entity)
    WHERE location_entity IS NOT NULL;

CREATE TABLE movie_release_selection (
    movie_id            text NOT NULL REFERENCES movie(movie_id),
    rule                text NOT NULL,
    release_event_id    text,
    selected_value      text,
    date_precision      text,
    is_primary          boolean NOT NULL,
    year_conflict_type  text NOT NULL,
    entity_match_status text NOT NULL,
    rule_version        text NOT NULL,
    PRIMARY KEY (movie_id, rule),
    FOREIGN KEY (release_event_id, movie_id) REFERENCES movie_release_event(release_event_id, movie_id),
    CHECK (rule IN ('verified_us_wide', 'us_release_day', 'earliest_known_day',
                    'month_only', 'year_only', 'decade_only', 'no_event')),
    CHECK (date_precision IS NULL OR date_precision IN ('day', 'month', 'year', 'decade')),
    CHECK (year_conflict_type IN ('no_conflict', 'selection_year_mismatch', 'all_event_year_mismatch')),
    CHECK (entity_match_status IN ('single_entity', 'multi_entity')),
    -- no_event 表示"无任何证据"，不得挂事件、不得有取值、不得当主口径。
    CHECK (rule <> 'no_event' OR (release_event_id IS NULL AND selected_value IS NULL
                                  AND date_precision IS NULL AND is_primary = false)),
    -- 除 no_event 与 verified_us_wide 外都必须挂事件；
    -- verified_us_wide 来自旧版 release_date_us_wide 断言，不属于 Wikidata 事件证据。
    CHECK (rule IN ('no_event', 'verified_us_wide') OR release_event_id IS NOT NULL),
    -- 口径与精度的对应关系必须双向成立。
    CHECK ((rule = 'month_only') = (date_precision = 'month')),
    CHECK ((rule = 'year_only') = (date_precision = 'year')),
    CHECK ((rule = 'decade_only') = (date_precision = 'decade')),
    CHECK (rule NOT IN ('verified_us_wide', 'us_release_day', 'earliest_known_day')
           OR date_precision = 'day')
);

-- 同一电影最多一个主口径；ETL 侧用 REL-06/REL-27 提前拦截，这里做数据库兜底。
CREATE UNIQUE INDEX uq_movie_primary_release ON movie_release_selection(movie_id) WHERE is_primary;
CREATE INDEX movie_release_selection_event_idx ON movie_release_selection(release_event_id)
    WHERE release_event_id IS NOT NULL;
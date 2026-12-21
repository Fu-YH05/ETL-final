"""网页证据的唯一口径：来源、Amazon 域名、URL 规范化与去重。

`PAGE_SQL` 产出的行就是分析快照 `page` 表的全部内容，ETL 血缘统计与分析快照
构建都只能用这一份定义，避免两边各写一套规则后数字对不上。

三类来源：
1. `crawl_manifest` 中成功采集且为真实抓取或官方存档镜像的 Amazon 商品页；
2. `source_record` 中 `reference_product_page` 记录的原始 URL；
3. `source_record` 中 `amazon_product_page_archive` 记录，其证据只保存了
   “观察到该 ASIN 的商品页”这件事，因此按 `https://www.amazon.com/dp/<ASIN>` 归一。

规范化：去掉查询串与片段、去掉结尾斜杠；同一商品的重复 URL 只保留一条。
"""
import re

NORMALIZE = "rtrim(split_part(split_part({url}, '?', 1), '#', 1), '/')"
AMAZON = "({url} LIKE 'https://www.amazon.com/%' OR {url} LIKE 'http://www.amazon.com/%')"
PAGE_SQL = f'''
SELECT DISTINCT product_id, page_url FROM (
    SELECT cm.asin::text AS product_id,
           {NORMALIZE.format(url="coalesce(nullif(cm.final_url, ''), cm.original_url)")} AS page_url
    FROM public.crawl_manifest cm
    WHERE cm.status = 'success' AND cm.crawl_mode IN ('live', 'authorized_snapshot')
      AND {AMAZON.format(url="coalesce(nullif(cm.final_url, ''), cm.original_url)")}
    UNION ALL
    SELECT a.entity_id AS product_id,
           {NORMALIZE.format(url="s.locator->>'original_url'")} AS page_url
    FROM public.source_record s JOIN public.field_assertion a USING (source_record_id)
    WHERE a.entity_type = 'product' AND s.source_type = 'reference_product_page'
      AND {AMAZON.format(url="s.locator->>'original_url'")}
    UNION ALL
    SELECT a.entity_id AS product_id,
           'https://www.amazon.com/dp/' || a.entity_id AS page_url
    FROM public.source_record s JOIN public.field_assertion a USING (source_record_id)
    WHERE a.entity_type = 'product' AND s.source_type = 'amazon_product_page_archive'
      AND s.locator->>'observed_amazon_url' IS NOT NULL
) evidence'''

AMAZON_URL = re.compile(r'^https?://www\.amazon\.com/')


def normalize(url):
    """与 `PAGE_SQL` 的规范化规则一致，供离线核对使用。"""
    return re.sub(r'[?#].*$', '', url).rstrip('/')


def is_amazon(url):
    return bool(AMAZON_URL.match(url))
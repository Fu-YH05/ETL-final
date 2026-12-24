const byId = (id) => document.getElementById(id);
const fmt = (value) => value === null || value === undefined ? '—' : String(value);

function element(tag, value = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  node.className = className;
  return node;
}

function table(headers, rows) {
  if (!rows.length) return element('p', '没有记录。', 'muted');
  const table = element('table');
  const head = table.createTHead().insertRow();
  headers.forEach((label) => {
    const th = element('th', label);
    th.scope = 'col';
    head.append(th);
  });
  const body = table.createTBody();
  rows.forEach((values) => {
    const row = body.insertRow();
    values.forEach((value) => row.append(element('td', fmt(value))));
  });
  return table;
}

function card(value, label) {
  const node = element('div', '', 'card');
  node.append(element('div', value, 'value'), element('div', label, 'label'));
  return node;
}

function movieCard(movie) {
  const node = element('div', '', 'movie-card');
  const title = element('h3', movie.title || '(无标题)');
  const status = element('span', movie.status || '', `pill ${movie.status || ''}`);
  title.append(' ', status);
  node.append(title);
  node.append(element('p',
    `movie_id: ${movie.movie_id} · 版本 ${movie.edition_count ?? (movie.editions || []).length} · 去重网页 ${movie.distinct_pages ?? 0} · 合并决策 ${(movie.merge_decisions || []).length}`,
    'muted'));
  if (movie.genres && movie.genres.length) node.append(element('p', `类型：${movie.genres.join(' / ')}`));
  if (movie.credits && movie.credits.length) {
    node.append(element('p', `演职员（前 30）：${movie.credits.map((c) => `${c.person_name}(${c.role})`).join(' / ')}`));
  }
  const editions = movie.editions || [];
  node.append(table(
    ['ASIN', '载体', '分类', '采集状态', '关联类型', '置信度', '规则', '网页数'],
    editions.map((e) => [
      e.product_id, e.media_format, e.classification, e.crawl_status,
      e.relation_type, e.confidence, e.rule_version, e.distinct_pages,
    ])
  ));
  return node;
}

function render(data) {
  byId('snapshot').textContent = `快照 bulk_release_v3`;
  const movies = data.movies || [];
  const summary = data.summary || {};
  const editions = summary.editions ?? movies.reduce((sum, m) => sum + ((m.editions || []).length), 0);
  const activeProducts = summary.active_products ?? 0;
  const pendingActiveProducts = summary.pending_active_products ?? 0;
  const needsReviewProducts = summary.needs_review_products ?? 0;
  const mergedProducts = summary.merged_products ?? 0;
  const pages = summary.movie_distinct_pages ?? 0;
  const merges = data.merge_decisions || [];
  byId('summary').replaceChildren(
    card(summary.active_movies ?? 0, '有效电影作品'),
    card(activeProducts, '已确认电影版本'),
    card(pendingActiveProducts, '已关联候选电影（商品待确认）'),
    card(needsReviewProducts, '待审核商品'),
    card(mergedProducts, '历史合并关联'),
    card(editions, '全部命中商品'),
    card(summary.query_distinct_pages ?? 0, '查询范围去重网页'),
    card(pages, '电影去重网页'),
    card(summary.merged_movies ?? 0, '历史合并实体'),
    card(summary.merge_decisions ?? merges.length, '合并决策'),
  );
  byId('summary-panel').hidden = false;
  const path = byId('path');
  path.replaceChildren();
  if (data.kind === 'asin' || data.kind === 'page_url' || data.kind === 'review_id') {
    const nodes = [];
    nodes.push(element('span', data.kind === 'asin' ? `ASIN ${data.value}` : data.kind === 'page_url' ? '网页证据' : '评论记录', 'node'));
    nodes.push(element('span', '→', 'arrow'));
    nodes.push(element('span', movies[0]?.title || '未匹配电影', 'node'));
    nodes.push(element('span', '→', 'arrow'));
    nodes.push(element('span', `${pages} 个去重网页`, 'node'));
    path.replaceChildren(...nodes);
  } else if (data.kind === 'movie_id') {
    path.replaceChildren(element('span', `movie_id ${data.value}`, 'node'), element('span', '→', 'arrow'), element('span', `${editions} 个版本 / ${pages} 个去重网页`, 'node'));
  } else {
    path.replaceChildren(element('span', `片名关键词：${data.value}`, 'node'), element('span', '→', 'arrow'), element('span', `${summary.active_movies ?? 0} 部有效作品 / ${activeProducts} 个已确认版本`, 'node'));
  }
  byId('note').textContent = '已确认电影版本同时要求 movie.status=active、商品分类=movie、relation_type=edition_of，并按唯一 ASIN 去重；pending+active 单独显示为已关联候选电影（商品待确认）。电影去重网页跨所有商品版本按规范化 URL 去重；查询范围去重网页只统计当前 ASIN、网页或评论所在范围。合并决策、置信度和规则来自 ETL 层。';

  byId('movies').replaceChildren(...(movies.length ? movies.map(movieCard) : [element('p', '没有匹配的电影。', 'muted')]));
  byId('movies-panel').hidden = movies.length === 0;

  const products = data.products || [];
  const productKeys = ['product_id', 'title_raw', 'media_format', 'classification', 'movie_id', 'canonical_title', 'relation_type', 'confidence', 'rule_version', 'crawl_status', 'external_id', 'score', 'decision_status'];
  const productHeaders = ['ASIN', '原始标题', '载体', '分类', 'movie_id', '电影', '关联类型', '置信度', '规则', '采集状态', 'IMDb 候选', '匹配分', '候选状态'];
  byId('products').replaceChildren(table(productHeaders, products.map((p) => productKeys.map((k) => p[k]))));
  byId('products-panel').hidden = products.length === 0;

  const pageRows = data.pages || [];
  byId('pages').replaceChildren(table(['ASIN', '网页 URL'], pageRows.map((p) => [p.product_id, p.page_url])));
  byId('pages-panel').hidden = pageRows.length === 0;

  const mergeKeys = ['decision', 'confidence', 'rule_version', 'decided_at', 'title_a', 'status_a', 'title_b', 'status_b', 'asin', 'shared_imdb_tconsts'];
  const mergeHeaders = ['决策', '置信度', '规则', '时间', '作品 A', '状态 A', '作品 B', '状态 B', 'ASIN', '共享 IMDb'];
  byId('merges').replaceChildren(table(mergeHeaders, merges.map((m) => mergeKeys.map((k) => m[k]))));
  byId('merges-panel').hidden = merges.length === 0;

  const review = data.review || null;
  const raw = data.raw_record || null;
  if (review || raw) {
    const rows = [];
    if (review) {
      rows.push(['分析快照 review', `review_id=${review.review_id}`, `movie_id=${review.movie_id}`, `product_id=${review.product_id}`, `评分=${review.score_tenths}`, `正文情感=${review.body_sentiment}`, review.summary || '']);
    }
    if (raw) {
      rows.push(['原始记录', `source_file_id=${raw.source_file_id}`, `record_no=${raw.record_no}`, `asin=${raw.asin}`, `reviewer=${raw.reviewer_id}`, `logical_review_id=${raw.logical_review_id}`, raw.summary || '']);
      rows.push(['原文片段', raw.review_text || '', '', '', '', '', '']);
    }
    byId('review').replaceChildren(table(['层', '记录', '定位', '商品', '身份', '映射', '摘要/正文'], rows));
    byId('review-panel').hidden = false;
  } else {
    byId('review-panel').hidden = true;
  }
  byId('status').textContent = '';
}

async function runQuery(kind, value) {
  byId('status').textContent = '正在查询血缘…';
  byId('status').classList.remove('error');
  try {
    const response = await fetch(`/api/lineage?kind=${encodeURIComponent(kind)}&value=${encodeURIComponent(value)}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    render(data);
  } catch (error) {
    byId('status').textContent = error.message;
    byId('status').classList.add('error');
  }
}

byId('lineage-form').addEventListener('submit', (event) => {
  event.preventDefault();
  runQuery(byId('kind').value, byId('value').value.trim());
});
document.querySelectorAll('.examples button').forEach((button) => {
  button.addEventListener('click', () => {
    byId('kind').value = button.dataset.kind;
    byId('value').value = button.dataset.value;
    runQuery(button.dataset.kind, button.dataset.value);
  });
});

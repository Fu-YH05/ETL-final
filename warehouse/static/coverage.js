const byId = (id) => document.getElementById(id);
const fmt = (value) => value === null || value === undefined ? '—' : Number(value).toLocaleString('zh-CN');

function element(tag, value = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  node.className = className;
  return node;
}

function table(headers, rows) {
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
    values.forEach((value) => row.append(element('td', value)));
  });
  return table;
}

function card(value, label, hint = '') {
  const node = element('div', '', 'card');
  node.append(element('div', value, 'value'), element('div', label, 'label'));
  if (hint) node.append(element('div', hint, 'hint'));
  return node;
}

function render(data) {
  byId('snapshot').textContent = `快照 ${data.snapshot.name}`;
  const t = data.totals;
  byId('cards').replaceChildren(
    card(fmt(t.products), '商品总数'),
    card(fmt(t.movie_products), '已确认电影商品', `${t.movie_product_share}% 的商品`),
    card(fmt(t.movie_valid_reviews), '电影有效评论', `${t.movie_valid_review_share}% 的有效评论`),
    card(fmt(t.pending_products), '待确认商品', `${t.pending_product_share}% 的商品`),
    card(fmt(t.pending_valid_reviews), '待确认有效评论', `${t.pending_valid_review_share}% 的有效评论`),
    card(data.sources.catalog_titles_available === false ? '不可用' : fmt(data.sources.catalog_titles),
         '外部目录候选标题 ASIN'),
  );
  const cacheWarning = data.cache && data.cache.persisted === false
    ? `缓存写入失败：${data.cache.write_error || '未知错误'}`
    : '';
  byId('notes').textContent = [data.notes.join(' '), cacheWarning].filter(Boolean).join(' ');

  byId('classification').replaceChildren(table(
    ['分类', '商品数', '原始评论', '有效评论'],
    data.classification.map((r) => [r.classification, fmt(r.products), fmt(r.raw_reviews), fmt(r.valid_reviews)])
  ));

  byId('top-pending').replaceChildren(table(
    ['Top-N', 'ASIN 数', '原始评论', '有效评论', '有候选标题 ASIN', '有标题评论', '无标题评论', '占待确认评论'],
    data.top_pending.map((r) => [
      `Top ${fmt(r.limit)}`, fmt(r.products), fmt(r.raw_reviews), fmt(r.valid_reviews),
      fmt(r.with_title_products), fmt(r.with_title_raw_reviews), fmt(r.no_title_raw_reviews),
      `${r.raw_share}%`,
    ])
  ));

  byId('layers').replaceChildren(table(
    ['层', '商品数', '原始评论', '有效评论'],
    data.pending_layers.map((r) => [r.layer, fmt(r.products), fmt(r.raw_reviews), fmt(r.valid_reviews)])
  ));

  const crawl = Object.entries(data.sources.crawl_manifest || {}).map(([k, v]) => `${k}: ${fmt(v)}`).join('；');
  const quality = data.snapshot.quality || {};
  byId('sources').replaceChildren(
    element('h3', '来源与快照'),
    element('p', `快照 token：${data.snapshot.token}`),
    element('p', `基础表行数：${Object.entries(data.sources.snapshot_rows || {}).map(([k, v]) => `${k}=${fmt(v)}`).join('，')}`),
    element('p', `商品采集状态：${crawl}`),
    element('p', `外部目录标题 ASIN：${fmt(data.sources.catalog_titles)}`),
  );
  const qg = data.quality_gate;
  let qgText = '暂无记录';
  if (qg && qg.source === 'live_read_only') {
    const failed = qg.failed ? `；失败：${qg.checks.filter((c) => !c.ok).map((c) => c.name).join('、')}` : '';
    const checked = qg.checked_at ? `；最近检查 ${qg.checked_at}` : '';
    const duration = qg.duration_ms ? `；耗时 ${(qg.duration_ms / 1000).toFixed(1)} 秒` : '';
    qgText = `正式库只读质量门（最近一次存储）：${qg.passed}/${qg.total} 通过${failed}${checked}${duration}`;
    if (qg.persisted === false) qgText += `；结果未持久化：${qg.write_error || '未知错误'}`;
  } else if (qg && qg.source === 'stale') {
    qgText = `质量门结果已过期：${qg.message}`;
  } else if (qg && qg.source === 'not_run') {
    qgText = qg.message;
  } else if (qg && qg.error) {
    qgText = `质量门不可用：${qg.error}`;
  }
  byId('quality').replaceChildren(
    element('h3', '快照质量指标'),
    element('p', `非法评分：${fmt(quality.invalid_review_scores)}`),
    element('p', `缺评论时间：${fmt(quality.reviews_without_time)}`),
    element('p', `缺上映年：${fmt(quality.movies_without_year)}`),
    element('p', `无评论电影：${fmt(quality.movies_without_reviews)}`),
    element('p', `未链接版本：${fmt(quality.editions_not_linked)}`),
    element('p', `非 Amazon 网页：${fmt(quality.pages_outside_amazon)}`),
    element('p', qgText),
  );

  if (!data.v4_candidate) {
    byId('v4').replaceChildren(element('p', '尚未构建 v4_candidate schema。'));
  } else {
    const v4 = data.v4_candidate.totals;
    const unique = Number(v4.high_confidence_products || 0) + Number(v4.candidate_products || 0);
    byId('v4').replaceChildren(
      element('p', `进入 V4 评估的商品：${fmt(v4.products)}，评估有效评论：${fmt(v4.valid_reviews)}`),
      element('p', `唯一标题候选：${fmt(unique)}（高置信度 ${fmt(v4.high_confidence_products)}，仅标题候选 ${fmt(v4.candidate_products)}）；多候选歧义：${fmt(v4.ambiguous_products)}；尚未匹配：${fmt(v4.unresolved_products)}`),
      element('p', `候选可覆盖有效评论：${fmt(Number(v4.high_confidence_valid_reviews || 0) + Number(v4.candidate_valid_reviews || 0))}；正式新增电影：尚未发布，当前没有新增 confirmed 商品`),
      table(
        ['分类', '实体匹配状态', '层级', '商品数', '有效评论'],
        data.v4_candidate.rows.map((r) => [r.classification, r.entity_match_status, r.tier, fmt(r.products), fmt(r.valid_reviews)])
      ),
    );
  }
}

async function load(refresh = false) {
  byId('cards').replaceChildren(element('p', '正在统计…'));
  try {
    const response = await fetch(`/api/coverage?refresh=${refresh ? 1 : 0}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    render(data);
  } catch (error) {
    byId('cards').replaceChildren(element('p', error.message, 'error'));
  }
}

byId('refresh').addEventListener('click', () => load(true));
load();

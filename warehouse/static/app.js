const byId = (id) => document.getElementById(id);
const engines = {postgres: 'PostgreSQL', spark: 'Spark SQL', neo4j: 'Neo4j'};
const profiles = {baseline: '基线', optimized: '优化'};
const columns = {
  movie_id: '电影 ID', title: '片名', product_id: 'ASIN', media_format: '载体', crawl_status: '采集状态',
  release_year: '上映年', publication_date: '商品发售日', publication_precision: '发售日精度',
  movie_count: '电影数', edition_count: '版本数',
  observed_pages: '有证据的网页数', extra_pages: '首个网页之外的网页数', genre: '类型', classification: '商品分类',
  review_count: '逻辑评论数', raw_review_count: '原始评论数', product_count: '商品数', positive_count: '高分评论数',
  avg_score_hundredths: '平均星级', person_id: '人物 ID', person_name: '人物姓名', directed: '执导数', acted: '参演数',
  starred: '主演数', person_a: '人物 A ID', name_a: '人物 A', person_b: '人物 B ID', name_b: '人物 B',
  person_c: '人物 C ID', name_c: '人物 C', named_products: '标题命中商品数', linked_editions: '已关联版本数',
};
let catalog = [];
let currentResults = [];

function element(tag, value = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  node.className = className;
  return node;
}

function changeQuery() {
  const query = catalog.find((item) => item.id === byId('query').value);
  byId('note').textContent = query.note;
  byId('parameters').replaceChildren(...query.fields.map((field) => {
    const label = element('label', field.label);
    const input = element('input');
    input.name = field.id;
    input.value = field.default ?? '';
    if (field.min !== null) {
      input.type = 'number';
      input.min = field.min;
      input.max = field.max;
      input.required = field.default !== null;
    } else {
      input.maxLength = 200;
    }
    label.append(input);
    return label;
  }));
}

function labelFor(result) {
  return [engines[result.engine], profiles[result.profile]].filter(Boolean).join(' · ');
}

function renderRows() {
  const result = currentResults[Number(byId('result-source').value)];
  if (!result.rows.length) {
    byId('rows').replaceChildren(element('p', '当前条件匹配 0 行。', 'muted'));
    return;
  }
  const keys = Object.keys(result.rows[0]);
  const table = element('table');
  const header = table.createTHead().insertRow();
  header.append(...keys.map((key) => {
    const title = element('th', columns[key] ?? key);
    title.scope = 'col';
    return title;
  }));
  const body = table.createTBody();
  for (const row of result.rows) {
    const record = body.insertRow();
    for (const key of keys) {
      let value = row[key] ?? '—';
      if (key === 'avg_score_hundredths' && row[key] !== null) value = (row[key] / 100).toFixed(2);
      if (key === 'publication_date' && row[key] !== null) {
        if (row.publication_precision === 'year') value = value.slice(0, 4);
        if (row.publication_precision === 'month') value = value.slice(0, 7);
      }
      record.append(element('td', value));
    }
  }
  byId('rows').replaceChildren(table);
}

function render(data) {
  currentResults = data.results.filter((result) => !result.error);
  const max = Math.max(1, ...currentResults.map((result) => result.median_ms));
  byId('chart').replaceChildren(...data.results.map((result) => {
    const row = element('div', '', 'bar-row');
    row.append(element('span', labelFor(result)));
    if (result.error) {
      row.append(element('span', result.error, 'error'));
    } else {
      const track = element('div', '', 'track');
      const bar = element('div', '', `bar ${result.profile}`);
      bar.style.width = `${100 * result.median_ms / max}%`;
      bar.title = `采样（毫秒） ${result.samples_ms.map((value) => value.toFixed(3)).join(' / ')}`;
      track.append(bar);
      row.append(track, element('span', `${result.median_ms.toFixed(3)} ms`, 'time'));
    }
    return row;
  }));
  const consistency = byId('consistency');
  consistency.textContent = data.consistent === false ? '查询结果不一致，请从下方切换引擎核对结果。'
    : data.complete ? '三种引擎均已完成，六组结果一致。' : '部分引擎未完成，完整比对尚不可用。';
  consistency.classList.toggle('error', data.consistent === false);
  byId('timing').hidden = false;
  byId('results').hidden = currentResults.length === 0;
  if (currentResults.length) {
    byId('result-source').replaceChildren(...currentResults.map((result, index) => {
      const option = element('option', `${labelFor(result)} · ${result.row_count} 行`);
      option.value = index;
      return option;
    }));
    renderRows();
  }
}

byId('query').addEventListener('change', changeQuery);
byId('result-source').addEventListener('change', renderRows);
byId('query-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const status = byId('status');
  status.textContent = '正在预热并执行计时查询…';
  status.classList.remove('error');
  byId('timing').hidden = true;
  byId('results').hidden = true;
  byId('run').disabled = true;
  const parameters = Object.fromEntries(new FormData(event.currentTarget));
  try {
    const response = await fetch('/api/run', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({query: byId('query').value, repeats: Number(byId('repeats').value), parameters}),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    render(data);
    status.textContent = '';
  } catch (error) {
    status.textContent = error.message;
    status.classList.add('error');
  } finally {
    byId('run').disabled = false;
  }
});

async function init() {
  try {
    const response = await fetch('/api/catalog');
    if (!response.ok) throw new Error('查询目录不可用');
    const data = await response.json();
    catalog = data.queries;
    byId('snapshot').textContent = `快照 ${data.snapshot}`;
    byId('query').replaceChildren(...catalog.map((query) => {
      const option = element('option', query.title);
      option.value = query.id;
      return option;
    }));
    changeQuery();
    byId('run').disabled = false;
  } catch (error) {
    byId('status').textContent = error.message;
  }
}

init();

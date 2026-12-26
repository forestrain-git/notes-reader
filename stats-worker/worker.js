// 阅读库访问统计 Worker
// POST /collect  —— 前端埋点上报（JSON: {vid, page}）
// GET  /stats    —— 统计面板（需 ?key=ADMIN_KEY）
// GET  /health   —— 健康检查

const ADMIN_KEY = 'REPLACE_ME_ADMIN_KEY';

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
  'Access-Control-Max-Age': '86400',
};

export default {
  async fetch(request, env, ctx) {
    try {
      return await handle(request, env, ctx);
    } catch (e) {
      return new Response('worker error: ' + String(e) + '\n' + ((e && e.stack) || ''), { status: 500 });
    }
  },
};

async function handle(request, env, ctx) {
  const url = new URL(request.url);

  if (url.pathname === '/health') {
    return json({ ok: true, ts: Date.now() });
  }

  if (url.pathname === '/collect') {
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: CORS });
    }
    if (request.method === 'POST') {
      return collect(request, env);
    }
  }

  if (url.pathname === '/stats') {
    const key = url.searchParams.get('key') || '';
    if (key !== ADMIN_KEY) {
      return new Response('unauthorized', { status: 401 });
    }
    return statsPage(env, url);
  }

  return new Response('not found', { status: 404 });
}

async function collect(request, env) {
  let body = {};
  try { body = await request.json(); } catch (e) { body = {}; }

  const vid = typeof body.vid === 'string' ? body.vid.slice(0, 64) : null;
  const page = typeof body.page === 'string' ? body.page.slice(0, 32) : 'index';
  const ref = typeof body.ref === 'string' ? body.ref.slice(0, 300) : '';
  const ua = (request.headers.get('user-agent') || '').slice(0, 300);
  const country = (request.cf && request.cf.country) || '';
  const city = (request.cf && request.cf.city) || '';
  const ts = Date.now();

  try {
    await env.DB.prepare(
      'INSERT INTO visits (ts, vid, page, country, city, ua, ref) VALUES (?, ?, ?, ?, ?, ?, ?)'
    ).bind(ts, vid, page, country, city, ua, ref).run();
  } catch (e) {
    return new Response('db error: ' + String(e), { status: 500, headers: CORS });
  }

  return new Response(null, { status: 204, headers: CORS });
}

async function statsPage(env, url) {
  const range = url.searchParams.get('range') || '7';
  const days = Math.max(1, Math.min(365, parseInt(range, 10) || 7));
  const since = Date.now() - days * 86400000;

  const total = await env.DB.prepare(
    'SELECT COUNT(*) AS n FROM visits WHERE ts >= ?'
  ).bind(since).first();

  const uv = await env.DB.prepare(
    'SELECT COUNT(DISTINCT ua) AS n FROM visits WHERE ts >= ?'
  ).bind(since).first();

  const byDay = await env.DB.prepare(
    `SELECT date(ts/1000, 'unixepoch', 'localtime') AS d, COUNT(*) AS n
     FROM visits WHERE ts >= ? GROUP BY d ORDER BY d`
  ).bind(since).all();

  const byVid = await env.DB.prepare(
    `SELECT vid, COUNT(*) AS n FROM visits
     WHERE ts >= ? AND vid IS NOT NULL AND vid != ''
     GROUP BY vid ORDER BY n DESC LIMIT 30`
  ).bind(since).all();

  const byCountry = await env.DB.prepare(
    `SELECT country, COUNT(*) AS n FROM visits
     WHERE ts >= ? AND country != '' GROUP BY country ORDER BY n DESC LIMIT 20`
  ).bind(since).all();

  const recent = await env.DB.prepare(
    `SELECT ts, vid, page, country, city, ref FROM visits
     ORDER BY ts DESC LIMIT 50`
  ).all();

  const html = renderHtml({
    days,
    total: (total && total.n) || 0,
    uv: (uv && uv.n) || 0,
    byDay: (byDay && byDay.results) || [],
    byVid: (byVid && byVid.results) || [],
    byCountry: (byCountry && byCountry.results) || [],
    recent: (recent && recent.results) || [],
    key: url.searchParams.get('key') || '',
  });
  return new Response(html, { headers: { 'Content-Type': 'text/html; charset=utf-8' } });
}

function json(obj) {
  return new Response(JSON.stringify(obj), {
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}

function esc(s) {
  return String(s === undefined || s === null ? '' : s).replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function renderHtml(d) {
  const dayRows = d.byDay.map(r => `<tr><td>${esc(r.d)}</td><td class="num">${r.n}</td></tr>`).join('');
  const vidRows = d.byVid.map(r => `<tr><td class="mono">${esc(r.vid)}</td><td class="num">${r.n}</td></tr>`).join('');
  const cRows = d.byCountry.map(r => `<tr><td>${esc(r.country)}</td><td class="num">${r.n}</td></tr>`).join('');
  const recRows = d.recent.map(r => {
    const t = new Date(r.ts).toLocaleString('zh-CN', { hour12: false });
    return `<tr><td class="mono">${esc(t)}</td><td class="mono">${esc(r.vid || '-')}</td><td>${esc(r.page)}</td><td>${esc(r.country)}</td><td>${esc(r.city)}</td><td class="ref">${esc(r.ref)}</td></tr>`;
  }).join('');

  const ranges = [1, 7, 30, 90].map(n =>
    `<a href="?key=${esc(d.key)}&range=${n}" class="${n === d.days ? 'on' : ''}">${n}天</a>`
  ).join('');

  return `<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>阅读库访问统计</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;background:#f6f2ea;color:#22262c;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;line-height:1.6}
  .wrap{max-width:1000px;margin:0 auto;padding:24px 18px 60px}
  h1{font-size:22px;margin:0 0 4px}
  .sub{color:#6c7078;font-size:13px;margin-bottom:20px}
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:24px}
  .card{background:#fffdf8;border:1px solid rgba(0,0,0,.09);border-radius:12px;padding:16px 18px}
  .card .k{font-size:12.5px;color:#6c7078}
  .card .v{font-size:30px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:16px}
  @media(max-width:720px){.grid{grid-template-columns:1fr}}
  .panel{background:#fffdf8;border:1px solid rgba(0,0,0,.09);border-radius:12px;padding:16px 18px}
  .panel h2{font-size:15px;margin:0 0 12px}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:6px 8px;border-bottom:1px solid rgba(0,0,0,.06)}
  th{color:#6c7078;font-weight:600;font-size:12px}
  td.num{text-align:right;font-variant-numeric:tabular-nums}
  .mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
  .ref{color:#6c7078;font-size:11.5px;max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .range{display:flex;gap:6px;margin-bottom:16px}
  .range a{font-size:12.5px;padding:5px 11px;border:1px solid rgba(0,0,0,.12);border-radius:7px;text-decoration:none;color:#22262c}
  .range a.on{background:#8c2d2d;color:#fff;border-color:#8c2d2d}
</style></head><body><div class="wrap">
<h1>阅读库访问统计</h1>
<div class="sub">近 ${d.days} 天 · 数据来自 Cloudflare D1</div>
<div class="range">${ranges}</div>
<div class="cards">
  <div class="card"><div class="k">总访问次数</div><div class="v">${d.total}</div></div>
  <div class="card"><div class="k">独立访客（按 UA）</div><div class="v">${d.uv}</div></div>
</div>
<div class="grid">
  <div class="panel"><h2>按天</h2>
    <table><thead><tr><th>日期</th><th class="num">次数</th></tr></thead><tbody>${dayRows || '<tr><td colspan="2">暂无</td></tr>'}</tbody></table>
  </div>
  <div class="panel"><h2>按国家/地区</h2>
    <table><thead><tr><th>地区</th><th class="num">次数</th></tr></thead><tbody>${cRows || '<tr><td colspan="2">暂无</td></tr>'}</tbody></table>
  </div>
</div>
<div class="panel" style="margin-bottom:16px"><h2>热门篇目 Top 30</h2>
  <table><thead><tr><th>视频 ID</th><th class="num">次数</th></tr></thead><tbody>${vidRows || '<tr><td colspan="2">暂无</td></tr>'}</tbody></table>
</div>
<div class="panel"><h2>最近 50 条</h2>
  <table><thead><tr><th>时间</th><th>篇目</th><th>页面</th><th>地区</th><th>城市</th><th>来源</th></tr></thead>
  <tbody>${recRows || '<tr><td colspan="6">暂无</td></tr>'}</tbody></table>
</div>
</div></body></html>`;
}

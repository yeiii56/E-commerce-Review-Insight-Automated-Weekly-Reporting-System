/* ==========================================================================
   CHM Review Insight Dashboard — front end (vanilla JS + ECharts)
   Works in two modes:
     API    — talks to dashboard/server.py  (full interactivity, live SQLite)
     STATIC — reads data/bundle.json produced by dashboard/build_static.py
              (pure static hosting: EdgeOne Pages / GitHub Pages / any server)
   ========================================================================== */
(function () {
  'use strict';

  var ALL = '__ALL__';
  var SENTIMENTS = [
    { key: 'positive', label: '正面', color: '#38a169' },
    { key: 'neutral', label: '中性', color: '#a0aec0' },
    { key: 'negative', label: '负面', color: '#c53030' }
  ];
  // 后端/静态包里的字段名是 pos_rate / neu_rate / neg_rate，不是 positive_rate……
  var SENTIMENT_RATE_KEYS = { positive: 'pos_rate', neutral: 'neu_rate', negative: 'neg_rate' };
  var COLOR_LOW = [116, 184, 144];   // light herbal green
  var COLOR_HIGH = [197, 48, 48];    // deep red

  var state = {
    mode: 'api',
    bundle: null,
    meta: null,
    product: ALL,
    windowKey: '90d',
    start: null,
    end: null,
    gran: 'week',
    trendMetric: 'neg_rate',
    selectedAspects: [],
    compareProducts: [],
    data: {},
    evidence: { filters: { aspect: '', sentiment: '', minSeverity: 1, q: '' }, items: [], total: 0, offset: 0, loading: false }
  };

  var charts = {};

  /* ------------------------------------------------------------ helpers */
  function $(sel) { return document.querySelector(sel); }
  function $$(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }
  function on(el, ev, fn) { if (el) el.addEventListener(ev, fn); }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function pct(v, digits) { return (v * 100).toFixed(digits == null ? 1 : digits) + '%'; }
  function num(v) { return (v == null ? 0 : v).toLocaleString('zh-CN'); }
  function rate(v) { return (v == null ? 0 : v).toFixed(2); }
  function points(v) { return (v >= 0 ? '+' : '') + (v * 100).toFixed(1) + 'pp'; }

  function deltaHtml(cur, prev, good) {
    if (prev == null || cur == null) return '<span class="kpi-delta flat">— 无环比基准</span>';
    var d = cur - prev;
    if (Math.abs(d) < 1e-6) return '<span class="kpi-delta flat">持平</span>';
    var up = d > 0;
    var cls = good === 'down' ? (up ? 'up-bad' : 'up-good') : good === 'up' ? (up ? 'up-good' : 'up-bad') : 'flat';
    return '<span class="kpi-delta ' + cls + '">' + (up ? '▲ ' : '▼ ') + points(d) + '</span>';
  }

  function toast(msg) {
    var el = $('#toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.classList.remove('show'); }, 2200);
  }

  function aspectMap() {
    var m = {};
    (state.meta && state.meta.aspects ? state.meta.aspects : []).forEach(function (a) { m[a.aspect_key] = a; });
    return m;
  }
  function labelOf(key, map) {
    map = map || aspectMap();
    return (map[key] && map[key].label_zh) || key;
  }
  function severityStars(n) {
    return '<span class="evi-stars">' + '★'.repeat(n) + '<span style="color:#d5ddd7">' + '★'.repeat(5 - n) + '</span></span>';
  }
  function mix(c1, c2, t) {
    return 'rgb(' + c1.map(function (v, i) { return Math.round(v + (c2[i] - v) * t); }).join(',') + ')';
  }
  function riskOf(negRate, severity, mentions) {
    var vol = Math.min(1, Math.log10(1 + Math.max(mentions || 0, 0)) / Math.log10(31));
    return 100 * Math.max(negRate || 0, 0) * ((severity || 0) / 5) * vol;
  }

  /* --------------------------------------------------------- data layer */
  function comboKey() { return [state.product, state.start || '', state.end || ''].join('|'); }

  function staticPayload(name) {
    var combos = (state.bundle && state.bundle.combos) || {};
    var key = comboKey();
    if (combos[key] && combos[key][name] != null) return combos[key][name];
    var sameProduct = Object.keys(combos).filter(function (k) { return k.split('|')[0] === state.product; });
    if (sameProduct.length && combos[sameProduct[0]][name] != null) return combos[sameProduct[0]][name];
    var first = Object.keys(combos)[0];
    return first ? combos[first][name] : null;
  }

  async function apiGet(name, params) {
    if (state.mode === 'static') {
      if (name === 'meta') return state.bundle.meta;
      return staticPayload(name);
    }
    var url = 'api/' + name;
    if (params) {
      var qs = Object.keys(params)
        .filter(function (k) { return params[k] !== undefined && params[k] !== null && params[k] !== ''; })
        .map(function (k) { return encodeURIComponent(k) + '=' + encodeURIComponent(params[k]); })
        .join('&');
      if (qs) url += '?' + qs;
    }
    var res = await fetch(url, { headers: { Accept: 'application/json' }, cache: 'no-store' });
    if (!res.ok) throw new Error(name + ' → HTTP ' + res.status);
    return res.json();
  }

  function baseParams(extra) {
    var p = { product: state.product, start: state.start || '', end: state.end || '' };
    return Object.assign(p, extra || {});
  }

  /* -------------------------------------------------------- echarts glue */
  var echartReady = ensureEcharts();

  function ensureEcharts() {
    if (window.echarts) return Promise.resolve(true);
    return new Promise(function (resolve) {
      var s = document.createElement('script');
      s.src = 'https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js';
      s.onload = function () { resolve(true); };
      s.onerror = function () { resolve(false); };
      document.head.appendChild(s);
    });
  }

  function chart(id) {
    if (!window.echarts) return null;
    if (!charts[id]) {
      var el = document.getElementById(id);
      if (!el) return null;
      charts[id] = window.echarts.init(el, null, { renderer: 'canvas' });
      charts[id].on('click', function (params) { handleChartClick(id, params); });
    }
    return charts[id];
  }

  function noChart(id, msg) {
    var el = document.getElementById(id);
    if (el) el.innerHTML = '<div class="empty-state">' + escapeHtml(msg) + '</div>';
  }

  function setChart(id, option) {
    var c = chart(id);
    if (!c) { noChart(id, '图表库未加载：请联网或将 echarts.min.js 放到 static/vendor/'); return; }
    c.setOption(option, true);
  }

  var BASE_GRID = { left: 12, right: 20, top: 26, bottom: 8, containLabel: true };
  var BASE_TOOLTIP = {
    backgroundColor: 'rgba(255,255,255,.97)', borderColor: '#d9e2dc', borderWidth: 1,
    textStyle: { color: '#22302a', fontSize: 12 }, extraCssText: 'box-shadow:0 6px 20px rgba(0,0,0,.10);border-radius:8px'
  };

  /* ------------------------------------------------------------- KPI  */
  function renderKpis() {
    var ov = state.data.overview || {};
    var cur = ov.current || {}, prev = ov.previous;
    var cards = [
      { label: '评论总量', value: num(cur.reviews), foot: '有效评论 ' + num(cur.informative), delta: deltaHtml(cur.reviews, prev && prev.reviews, 'up') },
      { label: '涉及商品', value: num(cur.products), foot: 'SKU 维度去重', delta: '<span class="kpi-delta flat">全部合并口径</span>' },
      { label: '平均星级', value: rate(cur.avg_rating), foot: '满分 5.0', delta: deltaHtml(cur.avg_rating, prev && prev.avg_rating, 'up') },
      { label: '评论差评率', value: pct(cur.neg_rate), foot: '差评 ' + num(cur.neg_reviews) + ' 条', delta: deltaHtml(cur.neg_rate, prev && prev.neg_rate, 'down') },
      { label: '方面提及数', value: num(cur.mentions), foot: '负面提及 ' + num(cur.neg_mentions) + ' 条', delta: deltaHtml(cur.mentions, prev && prev.mentions, null) },
      { label: '可处理行动项', value: num(cur.actionable), foot: '平均严重度 ' + rate(cur.avg_severity) + ' / 5', delta: '<span class="kpi-delta flat">占比 ' + pct((cur.actionable || 0) / (cur.mentions || 1)) + '</span>' }
    ];
    $('#kpi-grid').innerHTML = cards.map(function (c) {
      return '<div class="kpi"><div class="kpi-label">' + c.label + '</div>' +
        '<div class="kpi-value">' + c.value + '</div>' +
        '<div class="kpi-foot">' + c.delta + ' · ' + c.foot + '</div></div>';
    }).join('');
  }

  /* --------------------------------------------------- risk leaderboard */
  function renderRiskChart() {
    var items = (state.data.aspects || {}).items || [];
    if (!items.length) { noChart('chart-risk', '当前筛选条件下没有数据'); return; }
    var maxRisk = Math.max.apply(null, items.map(function (i) { return i.risk_score; }).concat([1]));
    var rows = items.slice().sort(function (a, b) { return a.risk_score - b.risk_score; }); // ascending -> top = highest (inverse axis)
    setChart('chart-risk', {
      tooltip: Object.assign({}, BASE_TOOLTIP, {
        formatter: function (p) {
          var d = rows[p.dataIndex];
          return '<b>' + labelOf(d.aspect) + '</b><br/>提及 ' + num(d.mention_count) +
            ' · 负面 ' + num(d.neg_count) + '<br/>差评率 ' + pct(d.neg_rate) +
            '<br/>平均严重度 ' + rate(d.avg_severity) + ' / 5<br/>风险分 <b>' + d.risk_score.toFixed(1) + '</b>' +
            '<br/><span style="color:#8b998f">点击查看原文证据</span>';
        }
      }),
      grid: Object.assign({}, BASE_GRID, { left: 8, right: 40 }),
      xAxis: { type: 'value', name: '风险分', nameTextStyle: { color: '#8b998f', fontSize: 11 }, splitLine: { lineStyle: { color: '#eef2ee' } }, axisLabel: { color: '#8b998f' } },
      yAxis: {
        type: 'category', inverse: true, data: rows.map(function (r) { return labelOf(r.aspect); }),
        axisTick: { show: false }, axisLine: { show: false }, axisLabel: { color: '#3d4d43', fontSize: 12 }
      },
      series: [{
        type: 'bar', barWidth: 14,
        data: rows.map(function (r) {
          return {
            value: r.risk_score,
            itemStyle: { color: mix(COLOR_LOW, COLOR_HIGH, Math.min(1, r.risk_score / maxRisk)), borderRadius: [0, 4, 4, 0] }
          };
        }),
        label: { show: true, position: 'right', fontSize: 11, color: '#5c6b60', formatter: '{c}' }
      }]
    });
  }

  /* --------------------------------------------------------- heatmap */
  function renderHeatmap() {
    var items = (state.data.aspects || {}).items || [];
    if (!items.length) { noChart('chart-heatmap', '当前筛选条件下没有数据'); return; }
    var rows = items.slice().sort(function (a, b) { return b.risk_score - a.risk_score; });
    var heatHost = document.getElementById('chart-heatmap');
    if (heatHost) {
      var heatHeight = Math.max(320, rows.length * 30 + 52);
      if (heatHost.style.height !== heatHeight + 'px') {
        heatHost.style.height = heatHeight + 'px';
        if (charts['chart-heatmap']) charts['chart-heatmap'].resize();
      }
    }
    var data = [];
    rows.forEach(function (r, yi) {
      SENTIMENTS.forEach(function (s, xi) {
        var rate = r[SENTIMENT_RATE_KEYS[s.key]];
        if (rate == null) rate = r[s.key + '_rate'] || 0;
        var count = s.key === 'positive' ? r.pos_count : s.key === 'neutral' ? r.neu_count : r.neg_count;
        data.push([xi, yi, +(Number(rate) * 100).toFixed(2), count, r.aspect]);
      });
    });
    setChart('chart-heatmap', {
      tooltip: Object.assign({}, BASE_TOOLTIP, {
        formatter: function (p) {
          var v = p.data;
          return '<b>' + labelOf(v[4]) + '</b> · ' + SENTIMENTS[v[0]].label + '<br/>' +
            num(v[3]) + ' 条（占该方面 ' + v[2].toFixed(1) + '%）';
        }
      }),
      grid: Object.assign({}, BASE_GRID, { left: 8, right: 24, bottom: 2 }),
      xAxis: {
        type: 'category', data: SENTIMENTS.map(function (s) { return s.label; }),
        splitArea: { show: true }, axisLabel: { color: '#3d4d43' }, axisTick: { show: false }
      },
      yAxis: { type: 'category', data: rows.map(function (r) { return labelOf(r.aspect); }), splitArea: { show: true }, axisLabel: { color: '#3d4d43', fontSize: 12 }, axisTick: { show: false } },
      visualMap: {
        dimension: 2, min: 0, max: 100, calculable: false, orient: 'vertical', right: 0, top: 'middle',
        itemWidth: 10, itemHeight: 90, textStyle: { color: '#8b998f', fontSize: 10 },
        inRange: { color: ['#f2f7f3', '#cfe4d6', '#76b48c', '#2f855a'] }
      },
      series: [{
        type: 'heatmap', data: data,
        label: {
          show: true, fontSize: 11,
          formatter: function (p) {
            var v = p.data[2];
            if (v < 1) return '';
            return (v >= 45 ? '{hi|' : '{lo|') + v.toFixed(0) + '%}';
          },
          rich: {
            hi: { color: '#ffffff', fontWeight: 600, fontSize: 11 },
            lo: { color: '#22302a', fontSize: 11 }
          }
        },
        itemStyle: { borderColor: '#fff', borderWidth: 1 },
        emphasis: { itemStyle: { shadowBlur: 6, shadowColor: 'rgba(0,0,0,.2)' } }
      }]
    });
  }

  /* ------------------------------------------------------------ trends */
  function metricValue(point, metric) {
    switch (metric) {
      case 'mentions': return point.mentions || 0;
      case 'avg_severity': return +(point.avg_severity || 0).toFixed(2);
      case 'risk_score': return +riskOf(point.neg_rate, point.avg_severity, point.mentions).toFixed(2);
      default: return +(point.neg_rate * 100).toFixed(2);
    }
  }

  function renderTrend() {
    var trend = state.data.trend || {};
    var buckets = trend.buckets || [];
    var series = trend.series || {};
    if (!buckets.length) { noChart('chart-trend', '当前筛选条件下没有趋势数据'); return; }
    var picked = state.selectedAspects.length ? state.selectedAspects : Object.keys(series).slice(0, 6);
    if (!picked.length) { noChart('chart-trend', '暂无可展示的方面'); return; }
    var colors = ['#2f855a', '#c53030', '#2b6cb0', '#b7791f', '#6b46c1', '#0f8096', '#975a16', '#9b2c2c', '#276749', '#4c51bf', '#2c7a7b', '#744210'];
    var isPct = state.trendMetric === 'neg_rate';
    setChart('chart-trend', {
      tooltip: Object.assign({}, BASE_TOOLTIP, { trigger: 'axis', axisPointer: { type: 'line', lineStyle: { color: '#b9c9be' } } }),
      grid: Object.assign({}, BASE_GRID, { bottom: 30 }),
      legend: { data: picked.map(function (a) { return labelOf(a); }), bottom: 0, itemWidth: 12, itemHeight: 8, textStyle: { color: '#5c6b60', fontSize: 11 } },
      xAxis: {
        type: 'category', data: buckets, boundaryGap: false,
        axisLabel: { color: '#8b998f', fontSize: 11, hideOverlap: true }, axisTick: { show: false }, axisLine: { lineStyle: { color: '#dfe6e1' } }
      },
      yAxis: {
        type: 'value',
        name: { neg_rate: '差评率 %', mentions: '提及数', risk_score: '风险分', avg_severity: '严重度 1-5' }[state.trendMetric],
        nameTextStyle: { color: '#8b998f', fontSize: 11, align: 'left' },
        splitLine: { lineStyle: { color: '#eef2ee' } }, axisLabel: { color: '#8b998f', fontSize: 11 },
        max: isPct ? function (v) { return Math.max(20, Math.ceil(v.max * 1.15)); } : null
      },
      dataZoom: [{ type: 'inside', throttle: 60 }],
      series: picked.map(function (aspect, idx) {
        var map = series[aspect] || {};
        return {
          name: labelOf(aspect), type: 'line', smooth: true, symbol: 'circle', symbolSize: 5,
          lineStyle: { width: 2 }, emphasis: { focus: 'series' },
          itemStyle: { color: colors[idx % colors.length] },
          data: buckets.map(function (b) { return map[b] ? metricValue(map[b], state.trendMetric) : null; })
        };
      })
    });
  }

  function renderVolume() {
    var rows = (state.data.volume || {}).rows || [];
    if (!rows.length) { noChart('chart-volume', '暂无数据'); return; }
    setChart('chart-volume', {
      tooltip: Object.assign({}, BASE_TOOLTIP, { trigger: 'axis' }),
      grid: Object.assign({}, BASE_GRID, { bottom: 30, right: 40 }),
      legend: { bottom: 0, itemWidth: 12, itemHeight: 8, textStyle: { color: '#5c6b60', fontSize: 11 } },
      xAxis: { type: 'category', data: rows.map(function (r) { return r.bucket; }), axisLabel: { color: '#8b998f', fontSize: 11, hideOverlap: true }, axisTick: { show: false }, axisLine: { lineStyle: { color: '#dfe6e1' } } },
      yAxis: [
        { type: 'value', name: '评论数', nameTextStyle: { color: '#8b998f', fontSize: 11, align: 'left' }, splitLine: { lineStyle: { color: '#eef2ee' } }, axisLabel: { color: '#8b998f', fontSize: 11 } },
        { type: 'value', name: '平均星级', min: 1, max: 5, splitLine: { show: false }, axisLabel: { color: '#b7791f', fontSize: 11 }, nameTextStyle: { color: '#b7791f', fontSize: 11, align: 'right' } }
      ],
      series: [
        { name: '评论数', type: 'bar', barWidth: '58%', data: rows.map(function (r) { return r.reviews; }), itemStyle: { color: '#a9cfb8', borderRadius: [3, 3, 0, 0] } },
        { name: '平均星级', type: 'line', yAxisIndex: 1, smooth: true, symbol: 'circle', symbolSize: 5, data: rows.map(function (r) { return r.avg_rating; }), itemStyle: { color: '#b7791f' }, lineStyle: { width: 2 } }
      ]
    });
  }

  function renderCompare() {
    var items = (state.data.compare || {}).items || [];
    if (!items.length) { noChart('chart-compare', '没有足够的环比数据'); return; }
    var rows = items.slice().sort(function (a, b) { return a.delta_neg_rate - b.delta_neg_rate; });
    setChart('chart-compare', {
      tooltip: Object.assign({}, BASE_TOOLTIP, {
        formatter: function (p) {
          var d = rows[p.dataIndex];
          return '<b>' + labelOf(d.aspect) + '</b><br/>本期差评率 ' + pct(d.neg_rate) +
            '<br/>上期差评率 ' + pct(d.prev_neg_rate) + '<br/>环比 <b>' + points(d.delta_neg_rate) + '</b>' +
            '<br/>提及 ' + num(d.mentions) + ' 条 · 风险分 ' + d.risk_score.toFixed(1);
        }
      }),
      grid: Object.assign({}, BASE_GRID, { left: 8, right: 30 }),
      xAxis: { type: 'value', axisLabel: { color: '#8b998f', formatter: '{value}pp' }, splitLine: { lineStyle: { color: '#eef2ee' } } },
      yAxis: { type: 'category', inverse: true, data: rows.map(function (r) { return r.label_zh; }), axisTick: { show: false }, axisLine: { show: false }, axisLabel: { color: '#3d4d43', fontSize: 12 } },
      series: [{
        type: 'bar', barWidth: 13,
        data: rows.map(function (r) {
          var v = +(r.delta_neg_rate * 100).toFixed(2);
          return { value: v, itemStyle: { color: v > 0 ? '#c53030' : '#38a169', borderRadius: [0, 4, 4, 0] } };
        }),
        label: { show: true, position: 'right', fontSize: 11, color: '#5c6b60', formatter: function (p) { return (p.value > 0 ? '+' : '') + p.value + 'pp'; } }
      }]
    });
  }

  /* --------------------------------------------------------- products */
  function renderScatter() {
    var items = (state.data.products || {}).items || [];
    if (!items.length) { noChart('chart-scatter', '暂无商品数据'); return; }
    var data = items.map(function (p) {
      return { value: [p.review_count, +(p.neg_rate * 100).toFixed(2), p.risk_score, p.avg_rating, p.product_id], name: p.product_id };
    });
    var maxRisk = Math.max.apply(null, items.map(function (p) { return p.risk_score; }).concat([1]));
    setChart('chart-scatter', {
      tooltip: Object.assign({}, BASE_TOOLTIP, {
        formatter: function (p) {
          var v = p.data.value;
          return '<b>SKU ' + v[4] + '</b><br/>评论数 ' + num(v[0]) + '<br/>差评率 ' + v[1].toFixed(1) + '%' +
            '<br/>平均星级 ' + rate(v[3]) + '<br/>风险分 <b>' + v[2].toFixed(1) + '</b>' +
            '<br/><span style="color:#8b998f">点击筛选该商品</span>';
        }
      }),
      grid: Object.assign({}, BASE_GRID, { bottom: 40, top: 30 }),
      xAxis: { type: 'log', name: '评论数（对数）', nameLocation: 'middle', nameGap: 24, nameTextStyle: { color: '#8b998f', fontSize: 11 }, splitLine: { lineStyle: { color: '#eef2ee' } }, axisLabel: { color: '#8b998f' } },
      yAxis: { type: 'value', name: '差评率 %', nameTextStyle: { color: '#8b998f', fontSize: 11, align: 'left' }, splitLine: { lineStyle: { color: '#eef2ee' } }, axisLabel: { color: '#8b998f' } },
      series: [{
        type: 'scatter',
        symbolSize: function (v) { return 8 + 22 * Math.sqrt(Math.max(v[2], 0) / maxRisk); },
        data: data,
        itemStyle: { color: 'rgba(47,133,90,.55)', borderColor: '#276749', borderWidth: 1 }
      }]
    });
  }

  async function loadProductAspects() {
    var ids = state.compareProducts;
    if (!ids.length) {
      if (charts['chart-compare-products']) charts['chart-compare-products'].clear();
      noChart('chart-compare-products', '请选择至少一个商品（上方表格点击行即可加入对比）');
      return;
    }
    var map = aspectMap();
    var buckets = [];
    await Promise.all(ids.map(async function (id) {
      var res;
      if (state.mode === 'static') {
        var hit = (state.bundle.combos || {})[[id, state.start || '', state.end || ''].join('|')];
        res = (hit && hit.aspects) || staticPayload('aspects');
      } else {
        res = await apiGet('aspects', { product: id, start: state.start, end: state.end });
      }
      var row = {};
      ((res && res.items) || []).forEach(function (i) { row[i.aspect] = i; });
      buckets.push({ product: id, row: row });
    }));
    var aspects = Object.keys(map);
    var maxNeg = 0;
    buckets.forEach(function (b) { aspects.forEach(function (a) { if (b.row[a]) maxNeg = Math.max(maxNeg, b.row[a].neg_rate); }); });
    var colors = ['#2f855a', '#c53030', '#2b6cb0', '#b7791f'];
    setChart('chart-compare-products', {
      tooltip: Object.assign({}, BASE_TOOLTIP, { trigger: 'axis', axisPointer: { type: 'shadow' } }),
      grid: Object.assign({}, BASE_GRID, { bottom: 30 }),
      legend: { bottom: 0, itemWidth: 12, itemHeight: 8, textStyle: { color: '#5c6b60', fontSize: 11 } },
      xAxis: { type: 'category', data: aspects.map(function (a) { return labelOf(a, map); }), axisLabel: { color: '#3d4d43', fontSize: 11, interval: 0, rotate: 28 }, axisTick: { show: false } },
      yAxis: { type: 'value', name: '差评率 %', max: Math.max(10, Math.ceil(maxNeg * 100 * 1.15)), nameTextStyle: { color: '#8b998f', fontSize: 11, align: 'left' }, splitLine: { lineStyle: { color: '#eef2ee' } }, axisLabel: { color: '#8b998f' } },
      series: buckets.map(function (b, idx) {
        return {
          name: b.product === ALL ? '全部商品' : 'SKU ' + b.product,
          type: 'bar', barGap: '8%', barMaxWidth: 16,
          itemStyle: { color: colors[idx % colors.length], borderRadius: [3, 3, 0, 0] },
          data: aspects.map(function (a) { return b.row[a] ? +(b.row[a].neg_rate * 100).toFixed(2) : 0; })
        };
      })
    });
  }

  function renderProductsTable() {
    var items = (state.data.products || {}).items || [];
    if (!items.length) { $('#table-products').innerHTML = '<tr><td class="empty-state">暂无数据</td></tr>'; return; }
    var head = '<thead><tr><th>商品 (SKU)</th><th class="num">评论数</th><th class="num">平均星级</th>' +
      '<th class="num">差评率</th><th class="bar-cell">差评率</th><th class="num">风险分</th><th>主要负面方面</th></tr></thead>';
    var body = items.map(function (p) {
      var neg = p.neg_rate || 0;
      var tags = (p.top_negative_aspects || []).map(function (a) {
        return '<span class="tag tag-neutral">' + escapeHtml(a.label_zh) + ' ' + a.neg_count + '</span>';
      }).join(' ');
      return '<tr data-product="' + escapeHtml(p.product_id) + '"' +
        (state.compareProducts.indexOf(p.product_id) >= 0 ? ' class="is-selected"' : '') + '>' +
        '<td>' + escapeHtml(p.product_id) + '</td>' +
        '<td class="num">' + num(p.review_count) + '</td>' +
        '<td class="num">' + rate(p.avg_rating) + '</td>' +
        '<td class="num">' + pct(neg) + '</td>' +
        '<td class="bar-cell"><div class="bar"><i style="width:' + Math.min(100, neg * 100).toFixed(1) + '%"></i></div></td>' +
        '<td class="num">' + p.risk_score.toFixed(1) + '</td>' +
        '<td>' + (tags || '<span class="hint">—</span>') + '</td></tr>';
    }).join('');
    $('#table-products').innerHTML = head + '<tbody>' + body + '</tbody>';
    $$('#table-products tbody tr').forEach(function (tr) {
      on(tr, 'click', function () {
        var id = tr.getAttribute('data-product');
        toggleCompare(id);
      });
    });
  }

  function toggleCompare(id) {
    var idx = state.compareProducts.indexOf(id);
    if (idx >= 0) state.compareProducts.splice(idx, 1);
    else {
      if (state.compareProducts.length >= 4) { toast('最多同时对比 4 个商品'); return; }
      state.compareProducts.push(id);
    }
    renderCompareChips();
    renderProductsTable();
    loadProductAspects();
  }

  function renderCompareChips() {
    var host = $('#chips-compare');
    if (!state.compareProducts.length) {
      host.innerHTML = '<span class="chip-note">尚未选择商品。在下方表格点击任意行即可加入对比。</span>';
      return;
    }
    host.innerHTML = state.compareProducts.map(function (id) {
      return '<button class="chip active" data-cp="' + escapeHtml(id) + '">SKU ' + escapeHtml(id) + ' ×</button>';
    }).join('') + '<span class="chip-note">点击移除</span>';
    $$('#chips-compare .chip').forEach(function (btn) {
      on(btn, 'click', function () { toggleCompare(btn.getAttribute('data-cp')); });
    });
  }

  /* ----------------------------------------------------------- alerts */
  function renderAlerts() {
    var items = (state.data.alerts || {}).items || [];
    var host = $('#alert-list');
    if (!items.length) {
      host.innerHTML = '<div class="alert-empty">当前窗口没有触发告警（条件：提及 ≥ 5 且 差评率 ≥ 25% 或 平均严重度 ≥ 3.5）。</div>';
      return;
    }
    var levelText = { critical: '严重', warning: '警告', spike: '突增' };
    host.innerHTML = items.map(function (a) {
      var quotes = (a.evidence || []).slice(0, 2).map(function (e) {
        return '<div class="alert-quote">「' + escapeHtml(e.evidence) + '」<span class="hint"> · ' + escapeHtml(e.review_date) + '</span></div>';
      }).join('');
      var metrics = '提及 ' + num(a.mentions) + ' · 差评率 ' + pct(a.neg_rate) +
        (a.avg_severity != null ? ' · 严重度 ' + rate(a.avg_severity) : '') +
        ' · 风险分 ' + (a.risk_score || 0).toFixed(1) +
        (a.delta_neg_rate != null ? ' · 环比 ' + points(a.delta_neg_rate) : '');
      return '<div class="alert alert-' + a.level + '">' +
        '<span class="alert-level">' + levelText[a.level] + '</span>' +
        '<div class="alert-body"><div class="alert-title">' + escapeHtml(a.label_zh) + ' · ' + escapeHtml(a.aspect) + '</div>' +
        '<div class="alert-metrics">' + metrics + '</div>' + quotes + '</div></div>';
    }).join('');
  }

  /* --------------------------------------------------------- evidence */
  function highlight(text, evidence) {
    var src = String(text || '');
    var ev = String(evidence || '').trim();
    if (!ev) return escapeHtml(src);
    var idx = src.indexOf(ev);
    if (idx < 0) return escapeHtml(src);
    return escapeHtml(src.slice(0, idx)) + '<mark>' + escapeHtml(src.slice(idx, idx + ev.length)) +
      '</mark>' + escapeHtml(src.slice(idx + ev.length));
  }

  function filterStaticEvidence() {
    var f = state.evidence.filters;
    var all = (staticPayload('evidence') || { items: [] }).items;
    var match = all.filter(function (it) {
      if (f.aspect && it.aspect !== f.aspect) return false;
      if (f.sentiment && it.sentiment !== f.sentiment) return false;
      if (f.minSeverity && it.severity < Number(f.minSeverity)) return false;
      if (f.q) {
        var q = f.q.toLowerCase();
        if (String(it.review_text || '').toLowerCase().indexOf(q) < 0 &&
            String(it.evidence || '').toLowerCase().indexOf(q) < 0) return false;
      }
      return true;
    });
    // 静态包按严重度取前 N 条证据，几乎全为负面。点击正面/中性格子时
    // 回退到该方面的全部内置证据，避免下钻后一片空白、看起来像没反应。
    if (!match.length && f.sentiment) {
      var fallback = all.filter(function (it) { return !f.aspect || it.aspect === f.aspect; });
      if (fallback.length) {
        state.evidence.fallbackSentiment = f.sentiment;
        return fallback;
      }
    }
    state.evidence.fallbackSentiment = null;
    return match;
  }

  async function loadEvidence(reset) {
    if (state.evidence.loading) return;
    state.evidence.loading = true;
    var f = state.evidence.filters;
    try {
      if (state.mode === 'static') {
        var items = filterStaticEvidence();
        state.evidence.total = items.length;
        state.evidence.items = items.slice(0, state.evidence.offset + 20);
      } else {
        var res = await apiGet('evidence', baseParams({
          aspect: f.aspect, sentiment: f.sentiment, min_severity: f.minSeverity, q: f.q,
          limit: 20, offset: state.evidence.offset
        }));
        state.evidence.total = res.total;
        state.evidence.items = reset ? res.items : state.evidence.items.concat(res.items);
      }
      renderEvidence(reset);
    } catch (err) {
      toast('证据加载失败：' + err.message);
    } finally {
      state.evidence.loading = false;
    }
  }

  function renderEvidence(reset) {
    var items = state.evidence.items;
    var host = $('#evidence-list');
    var fbNote = state.evidence.fallbackSentiment
      ? ' · 静态包未内置该情感证据，已显示该方面全部内置证据' : '';
    $('#ev-count').textContent = '共 ' + num(state.evidence.total) + ' 条 mention，已展示 ' + num(items.length) + ' 条' + fbNote;
    if (!items.length) { host.innerHTML = '<div class="empty-state">没有符合条件的记录，试试放宽筛选条件。</div>'; return; }
    var tagClass = { negative: 'tag-negative', positive: 'tag-positive', neutral: 'tag-neutral' };
    var cont = items.map(function (it) {
      return '<div class="evi">' +
        '<div class="evi-head">' +
        '<span class="tag tag-aspect">' + escapeHtml(it.label_zh || it.aspect) + '</span>' +
        '<span class="tag ' + tagClass[it.sentiment] + '">' + ({ negative: '负面', neutral: '中性', positive: '正面' }[it.sentiment] || it.sentiment) + '</span>' +
        '<span class="tag tag-quiet">严重度 ' + severityStars(it.severity) + ' ' + it.severity + '</span>' +
        (it.actionable ? '<span class="tag tag-action">可处理 action=' + it.actionable + '</span>' : '<span class="tag tag-quiet">不可处理</span>') +
        '<span class="evi-meta">SKU ' + escapeHtml(it.product_id) + ' · ' + escapeHtml(it.review_date) +
        ' · ' + it.rating + '★ · ' + escapeHtml(it.extractor) + '</span>' +
        '</div>' +
        '<div class="evi-text">' + highlight(it.review_text, it.evidence) + '</div>' +
        '</div>';
    }).join('');
    host.innerHTML = reset ? cont : host.innerHTML + cont;
    $('#ev-more').style.display = items.length >= state.evidence.total ? 'none' : '';
  }

  async function drillDown(aspect, sentiment) {
    state.evidence.filters.aspect = aspect || '';
    state.evidence.filters.sentiment = sentiment || '';
    state.evidence.offset = 0;
    $('#ev-aspect').value = aspect || '';
    $('#ev-sentiment').value = sentiment || '';
    switchTab('evidence');
    await loadEvidence(true);
    document.getElementById('panel-evidence').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function handleChartClick(id, params) {
    if (id === 'chart-risk') {
      var rows = ((state.data.aspects || {}).items || []).slice().sort(function (a, b) { return a.risk_score - b.risk_score; });
      var item = rows[params.dataIndex];
      if (item) drillDown(item.aspect, 'negative');
    } else if (id === 'chart-heatmap') {
      var v = params.data && params.data.value ? params.data.value : params.data;
      if (v && v.length >= 5 && v[4]) {
        var s = SENTIMENTS[Number(v[0])] || SENTIMENTS[0];
        toast('已下钻：' + labelOf(v[4]) + ' · ' + s.label);
        drillDown(v[4], s.key);
      }
    } else if (id === 'chart-scatter') {
      var pid = params.data && params.data.value[4];
      if (pid) { setProduct(pid); }
    } else if (id === 'chart-compare') {
      var items = (state.data.compare || {}).items || [];
      var row = items.slice().sort(function (a, b) { return a.delta_neg_rate - b.delta_neg_rate; })[params.dataIndex];
      if (row) drillDown(row.aspect, 'negative');
    }
  }

  /* ------------------------------------------------------ weekly report */
  function renderWeekly() {
    var r = state.data.weekly || {};
    var p = r.period || {};
    var kpis = (r.kpis && r.kpis.current) || {};
    var prev = (r.kpis && r.kpis.previous) || {};
    var map = aspectMap();
    var host = $('#weekly-report');
    if (!r.top_issues || !r.top_issues.length) {
      host.innerHTML = '<div class="empty-state">当前窗口没有足够数据生成周报。</div>';
      return;
    }
    var about = (state.meta && state.meta.about) || {};

    var issues = r.top_issues.map(function (i) {
      var quotes = (i.evidence || []).map(function (e) {
        return '<li>' + escapeHtml(e.evidence) + ' <span class="hint">（严重度 ' + e.severity + ' · SKU ' + escapeHtml(e.product_id) + ' · ' + escapeHtml(e.review_date) + '）</span></li>';
      }).join('') || '<li class="hint">本期无高严重度原文片段</li>';
      return '<div class="issue ' + i.priority + '">' +
        '<div class="issue-head"><span class="issue-rank">' + i.rank + '</span>' +
        '<span class="issue-title">' + escapeHtml(i.label_zh) + ' <span class="hint">' + escapeHtml(i.aspect) + '</span></span>' +
        '<span class="tag tag-action">优先级 ' + i.priority + '</span>' +
        '<span class="tag tag-quiet">责任方：' + escapeHtml(i.owner) + '</span></div>' +
        '<div class="issue-headline">' + escapeHtml(i.headline) + '</div>' +
        '<div class="issue-grid">' +
        '<div><span>提及量</span><b>' + num(i.mentions) + '</b></div>' +
        '<div><span>差评率</span><b>' + pct(i.neg_rate) + '</b></div>' +
        '<div><span>环比</span><b class="' + (i.delta_neg_rate > 0 ? 'trend-up' : 'trend-down') + '">' + points(i.delta_neg_rate) + '</b></div>' +
        '<div><span>风险分</span><b>' + i.risk_score.toFixed(1) + '</b></div>' +
        '</div>' +
        '<div><b>原文佐证（Top ' + (i.evidence || []).length + '）：</b><ul class="quotes">' + quotes + '</ul></div>' +
        '<div class="issue-action"><b>建议动作：</b>' + escapeHtml(i.action) + '</div>' +
        '</div>';
    }).join('');

    var improved = (r.improved || []).map(function (i) {
      return '<li>' + escapeHtml(i.label_zh) + '：差评率 ' + pct(i.neg_rate) +
        '，环比 <span class="trend-down">' + points(i.delta_neg_rate) + '</span></li>';
    }).join('');

    var watch = (r.watchlist || []).map(function (p2) {
      var top = (p2.top_negative_aspects || []).map(function (a) { return escapeHtml(a.label_zh) + '(' + a.neg_count + ')'; }).join('、');
      return '<tr><td>' + escapeHtml(p2.product_id) + '</td><td class="num">' + num(p2.review_count) + '</td>' +
        '<td class="num">' + rate(p2.avg_rating) + '</td><td class="num">' + pct(p2.neg_rate) + '</td>' +
        '<td class="num">' + p2.risk_score.toFixed(1) + '</td><td>' + (top || '—') + '</td></tr>';
    }).join('');

    var alerts = (r.alerts || []).map(function (a) {
      return '<li><b>' + escapeHtml(a.label_zh) + '</b>（' + a.level + '）：差评率 ' + pct(a.neg_rate) +
        (a.delta_neg_rate != null ? '，环比 ' + points(a.delta_neg_rate) : '') + '</li>';
    }).join('');

    host.innerHTML =
      '<h3>中药电商评论洞察 · 运营周报</h3>' +
      '<div class="report-sub">统计区间 <b>' + escapeHtml(p.start) + ' ~ ' + escapeHtml(p.end) + '</b>（' + p.days + ' 天，环比基准 ' +
      escapeHtml(p.prev_start) + ' ~ ' + escapeHtml(p.prev_end) + '） · 商品范围 <b>' +
      (p.product_id === ALL ? '全部商品' : 'SKU ' + escapeHtml(p.product_id)) + '</b> · 生成时间 ' + escapeHtml((state.meta || {}).generated_at || '') + '</div>' +
      '<div class="report-section-title">一、本期核心指标</div>' +
      '<div class="report-kpis">' +
      '<div class="report-kpi"><span>评论总量</span><b>' + num(kpis.reviews) + '</b></div>' +
      '<div class="report-kpi"><span>平均星级</span><b>' + rate(kpis.avg_rating) + '</b></div>' +
      '<div class="report-kpi"><span>差评率</span><b>' + pct(kpis.neg_rate) + '</b></div>' +
      '<div class="report-kpi"><span>可处理行动项</span><b>' + num(kpis.actionable) + '</b></div>' +
      '</div>' +
      '<div class="hint">对比上期：评论 ' + num(prev.reviews) + ' 条 · 差评率 ' + pct(prev.neg_rate) + ' · 提及 ' + num(prev.mentions) + ' 条</div>' +
      '<div class="report-section-title">二、本期三大问题与建议动作</div>' + issues +
      (improved ? '<div class="report-section-title">三、环比改善项</div><ul class="quotes">' + improved + '</ul>' : '') +
      (watch ? '<div class="report-section-title">四、重点观察商品</div><table class="data-table"><thead><tr><th>SKU</th><th class="num">评论数</th><th class="num">平均星级</th><th class="num">差评率</th><th class="num">风险分</th><th>主要负面方面</th></tr></thead><tbody>' + watch + '</tbody></table>' : '') +
      (alerts ? '<div class="report-section-title">五、自动告警</div><ul class="quotes">' + alerts + '</ul>' : '') +
      '<div class="report-footer-note">本报告由聚合层确定性生成（' + escapeHtml(r.generated_by || '') + '），所有数字均可由 ' +
      'aspect mention 抽取结果与 SQLite 仓库复算。数据来源：' + escapeHtml(about.dataset ? about.dataset.name + '（' + about.dataset.publisher + '，' + about.dataset.license + '）' : 'chm warehouse') +
      ' · ' + escapeHtml(about.course || '') + '</div>';
  }

  /* ------------------------------------------------------------ controls */
  function buildControls() {
    var meta = state.meta || {};
    var about = meta.about || {};
    $('#meta-dataset').textContent = (about.dataset ? about.dataset.name + ' · ' + about.dataset.license : 'chm warehouse');
    $('#meta-updated').textContent = '仓库更新 ' + (meta.generated_at || '—');
    $('#brand-sub').textContent = (about.subtitle || '') + ' · ' + (about.report || '');
    $('#footer-course').textContent = about.course || 'MIS2001';
    $('#footer-team').innerHTML = 'Team: ' + ((about.team || []).map(function (t) {
      return escapeHtml(t.name) + ' (' + escapeHtml(t.sid) + ') · ' + escapeHtml(t.role);
    }).join(' · '));

    // products
    var select = state.mode === 'static' && state.bundle.meta.staticProducts ? state.bundle.meta.staticProducts : (meta.products || []);
    $('#sel-product').innerHTML = '<option value="__ALL__">全部商品 (' + select.length + ' SKU)</option>' +
      select.map(function (p) { return '<option value="' + escapeHtml(p.product_id) + '">SKU ' + escapeHtml(p.product_id) + ' · ' + num(p.review_count) + ' 条</option>'; }).join('');

    // windows
    var windows = meta.windows || [];
    if (state.mode === 'static' && state.bundle.meta.staticWindows) {
      var allowed = state.bundle.meta.staticWindows;
      windows = windows.filter(function (w) { return allowed.indexOf(w.key) >= 0; });
    }
    $('#sel-window').innerHTML = windows.map(function (w) {
      return '<option value="' + w.key + '"' + (w.key === state.windowKey ? ' selected' : '') + '>' + w.label + '（' + w.start + ' ~ ' + w.end + '）</option>';
    }).join('');
    if (windows.length && !windows.some(function (w) { return w.key === state.windowKey; })) setWindow(windows[0].key);

    // aspect filter for evidence
    $('#ev-aspect').innerHTML = '<option value="">全部方面</option>' + (meta.aspects || []).map(function (a) {
      return '<option value="' + escapeHtml(a.aspect_key) + '">' + escapeHtml(a.label_zh) + ' / ' + escapeHtml(a.aspect_key) + '</option>';
    }).join('');

    // trend aspect chips
    var map = meta.aspects || [];
    $('#chips-aspect').innerHTML = map.map(function (a) {
      return '<button class="chip" data-aspect="' + escapeHtml(a.aspect_key) + '">' + escapeHtml(a.label_zh) + '</button>';
    }).join('') + '<button class="chip" data-aspect-clear>清空 / 恢复默认</button>';
    syncAspectChips();
    $$('#chips-aspect .chip').forEach(function (btn) {
      on(btn, 'click', function () {
        var key = btn.getAttribute('data-aspect');
        if (btn.hasAttribute('data-aspect-clear')) { state.selectedAspects = defaultAspects(); }
        else {
          var i = state.selectedAspects.indexOf(key);
          if (i >= 0) state.selectedAspects.splice(i, 1); else state.selectedAspects.push(key);
        }
        syncAspectChips();
        renderTrend();
      });
    });
  }

  function defaultAspects() {
    return ((state.data.aspects || {}).items || []).slice().sort(function (a, b) { return b.risk_score - a.risk_score; })
      .slice(0, 6).map(function (i) { return i.aspect; });
  }
  function syncAspectChips() {
    var sel = state.selectedAspects;
    $$('#chips-aspect .chip').forEach(function (btn) {
      var key = btn.getAttribute('data-aspect');
      if (!key) return;
      btn.classList.toggle('active', sel.indexOf(key) >= 0);
    });
  }

  function setWindow(key) {
    state.windowKey = key;
    var meta = state.meta || {};
    var w = (meta.windows || []).filter(function (x) { return x.key === key; })[0];
    if (w) { state.start = w.start; state.end = w.end; }
    $('#sel-window').value = key;
  }

  function setProduct(id) {
    state.product = id || ALL;
    $('#sel-product').value = state.product;
    toast('已切换商品：' + (state.product === ALL ? '全部商品' : 'SKU ' + state.product));
    reloadAll();
  }

  function switchTab(name) {
    $$('#tabs .tab').forEach(function (t) { t.classList.toggle('active', t.getAttribute('data-tab') === name); });
    $$('.panel').forEach(function (p) { p.classList.toggle('active', p.id === 'panel-' + name); });
    setTimeout(function () { Object.keys(charts).forEach(function (k) { charts[k].resize(); }); }, 40);
  }

  function updateScopeBadge() {
    $('#badge-scope').textContent = '范围：' + (state.product === ALL ? '全部商品' : 'SKU ' + state.product) +
      ' · ' + (state.start || '起始') + ' ~ ' + (state.end || '最新');
    $('#badge-mode').textContent = state.mode === 'static' ? '静态包模式' : 'API 实时模式';
  }

  /* ------------------------------------------------------------- reload */
  async function reloadAll() {
    updateScopeBadge();
    try {
      var [overview, aspects, trend, volume, compare, alerts, products, weekly] = await Promise.all([
        apiGet('overview', baseParams()),
        apiGet('aspects', baseParams()),
        apiGet('trend', baseParams({ gran: state.gran })),
        apiGet('volume', baseParams({ gran: state.gran })),
        apiGet('compare', baseParams({ days: 30 })),
        apiGet('alerts', baseParams({ days: 30 })),
        apiGet('products', baseParams({ limit: 200 })),
        apiGet('weekly', baseParams())
      ]);
      state.data = { overview: overview, aspects: aspects, trend: trend, volume: volume, compare: compare, alerts: alerts, products: products, weekly: weekly };
      if (!state.selectedAspects.length) state.selectedAspects = defaultAspects();
      syncAspectChips();
      renderKpis();
      renderRiskChart();
      renderHeatmap();
      renderTrend();
      renderVolume();
      renderCompare();
      renderAlerts();
      renderScatter();
      renderProductsTable();
      renderWeekly();
      state.evidence.offset = 0;
      await loadEvidence(true);
      if (state.compareProducts.length) await loadProductAspects();
      else renderCompareChips();
    } catch (err) {
      toast('数据加载失败：' + err.message);
      console.error(err);
    }
  }

  /* ---------------------------------------------------------------- boot */
  async function boot() {
    try {
      var res = await fetch('data/bundle.json', { cache: 'no-store' });
      if (res.ok) {
        state.bundle = await res.json();
        state.mode = 'static';
        state.meta = state.bundle.meta;
      }
    } catch (e) { /* no static bundle -> API mode */ }

    var ready = await echartReady;
    if (!ready && !window.echarts) toast('ECharts 未加载，图表区域将显示提示文本');

    if (state.mode === 'api') {
      try {
        state.meta = await apiGet('meta');
      } catch (err) {
        document.querySelector('main').innerHTML =
          '<div class="card"><div class="empty-state">无法连接后端 API：' + escapeHtml(err.message) +
          '<br/>请用 <code>python dashboard/server.py</code> 启动服务，或运行 ' +
          '<code>python dashboard/build_static.py</code> 生成静态包。</div></div>';
        return;
      }
    }

    buildControls();
    setWindow(state.windowKey);
    updateScopeBadge();

    on($('#btn-refresh'), 'click', function () { reloadAll(); });
    on($('#btn-print'), 'click', function () {
      document.body.classList.add('print-weekly');
      switchTab('weekly');
      setTimeout(function () {
        window.print();
        setTimeout(function () { document.body.classList.remove('print-weekly'); }, 500);
      }, 260);
    });
    on($('#sel-product'), 'change', function () { setProduct(this.value); });
    on($('#sel-window'), 'change', function () { setWindow(this.value); reloadAll(); });
    on($('#sel-gran'), 'change', async function () {
      state.gran = this.value;
      state.data.trend = await apiGet('trend', baseParams({ gran: state.gran }));
      state.data.volume = await apiGet('volume', baseParams({ gran: state.gran }));
      renderTrend(); renderVolume();
    });
    on($('#inp-start'), 'change', function () { if (this.value) { state.start = this.value; reloadAll(); } });
    on($('#inp-end'), 'change', function () { if (this.value) { state.end = this.value; reloadAll(); } });

    $$('#tabs .tab').forEach(function (t) {
      on(t, 'click', function () { switchTab(t.getAttribute('data-tab')); });
    });

    $$('#seg-metric .seg-btn').forEach(function (b) {
      on(b, 'click', function () {
        $$('#seg-metric .seg-btn').forEach(function (x) { x.classList.remove('active'); });
        b.classList.add('active');
        state.trendMetric = b.getAttribute('data-metric');
        renderTrend();
      });
    });

    on($('#ev-search'), 'click', function () { applyEvidenceFilters(); });
    on($('#ev-q'), 'keydown', function (e) { if (e.key === 'Enter') applyEvidenceFilters(); });
    ['#ev-aspect', '#ev-sentiment', '#ev-severity'].forEach(function (sel) {
      on($(sel), 'change', function () { applyEvidenceFilters(); });
    });
    on($('#ev-more'), 'click', function () {
      state.evidence.offset += 20;
      loadEvidence(false);
    });

    await reloadAll();

    window.addEventListener('resize', function () {
      clearTimeout(window.__resizeT);
      window.__resizeT = setTimeout(function () {
        Object.keys(charts).forEach(function (k) { charts[k].resize(); });
      }, 150);
    });
  }

  function applyEvidenceFilters() {
    state.evidence.filters.aspect = $('#ev-aspect').value || '';
    state.evidence.filters.sentiment = $('#ev-sentiment').value || '';
    state.evidence.filters.minSeverity = $('#ev-severity').value || 1;
    state.evidence.filters.q = $('#ev-q').value || '';
    state.evidence.offset = 0;
    loadEvidence(true);
  }

  document.addEventListener('DOMContentLoaded', boot);
})();

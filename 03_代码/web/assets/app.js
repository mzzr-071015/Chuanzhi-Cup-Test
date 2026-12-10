/* ==========================================================================
   评测演示页逻辑 · 零依赖、零 CDN、file:// 直接可用
   数据来自 assets/data.js（由 tools/build_all.py 预生成，window.WB_DATA）
   ========================================================================== */
(function () {
  'use strict';

  var DATA = window.WB_DATA || { meta: {}, conversations: [] };
  var CONV = DATA.conversations || [];
  var META = DATA.meta || {};

  var LAYER_CN = { retrieval: '检索层', memory: '记忆层', planning: '规划层', tool: '工具层', none: '无' };
  var LAYER_COLOR = { retrieval: '#2f5bd7', memory: '#c47f00', planning: '#6c40c0', tool: '#0f7b8a', none: '#8b95a3' };
  var NODE_CN = {
    'start': '开始', 'knowledge-retrieval': '知识检索', 'variable-assigner': '状态写入',
    'if-else': '意图分支', 'llm': '回答生成', 'tool': '工具调用', 'answer': '结束',
    'iteration': '迭代', 'code': '代码', 'end': '结束'
  };

  var state = { cond: 'all', layer: 'all', current: null };
  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };

  /* ------------------------------ 顶栏徽标 ------------------------------ */
  function renderBadges() {
    var p = (META._provenance || {});
    var judgeReal = p.judge_is_real === true;
    var dataReal = p.data_is_official === true;
    var html = '';
    html += '<span class="badge">裁判 ' + esc(p.judge_provider || '-') + ' / ' + esc(p.judge_model || '-') + '</span>';
    html += '<span class="badge">temperature ' + esc(String(p.temperature == null ? '-' : p.temperature)) + '</span>';
    html += '<span class="badge">数据源 ' + esc(p.data_source || '-') + '</span>';
    if (judgeReal && dataReal) {
      html += '<span class="badge good">正式结果</span>';
    } else if (judgeReal) {
      html += '<span class="badge warn">真实裁判 · 自检数据</span>';
    } else {
      html += '<span class="badge warn">mock 裁判 · 非正式结论</span>';
    }
    $('#badges').innerHTML = html;
  }

  /* ------------------------------ 底部指标条 ------------------------------ */
  function renderMetricBar() {
    var d = META.detection_rate || {};
    var f = META.false_positive || {};
    var a = META.attribution_accuracy || {};
    var k = META.kappa || {};
    var b = META.baseline_compare || {};
    var ov = d.overall || {}, fo = f.overall || {}, ao = a.overall || {};
    var drift = (d.drift || {}).overall || null;
    var mis = f.misreport_rate || null;
    var st = (META.judge_stability || {}).agreement || null;

    function r(x) { return x == null ? '—' : (x * 100).toFixed(1) + '%'; }
    function frac(x) { return x ? (x.numerator + '/' + x.denominator) : '—'; }

    var parts = [
      '<span>检出率（规则） <b>' + r(ov.rate) + '</b> <span class="note">(' + frac(ov) +
        (drift ? '；纯信号 ' + r(drift.rate) + ' ' + frac(drift) : '') + ')</span></span>',
      '<span class="sep"></span>',
      '<span>误报率 <b>' + r(mis ? mis.rate : fo.rate) + '</b> <span class="note">(' +
        frac(mis || fo) + '；干净集漂移 ' + r(fo.rate) + ' ' + frac(fo) + ')</span></span>',
      '<span class="sep"></span>',
      '<span>归因正确率 <b>' + r(ao.rate) + '</b> <span class="note">(' + frac(ao) + ')</span></span>',
      '<span class="sep"></span>'
    ];
    if (k.overall && k.overall.status === 'done') {
      parts.push('<span>κ <b>' + num(k.overall.cohen_kappa, 3) + '</b> <span class="note">CI ' +
        (k.overall.ci95 ? k.overall.ci95.join(' ~ ') : '—') + '</span></span>');
    } else {
      parts.push('<span>κ <b>待第二标注人</b></span>');
    }
    if (st) {
      parts.push('<span class="sep"></span>');
      parts.push('<span>裁判一致性 <b>' + r(st.rate) + '</b> <span class="note">(' + frac(st) +
        '，阈值 ' + r(st.threshold) + ')' +
        (st.passed ? '' : ' <b class="warn">未达标</b>') + '</span></span>');
    }
    parts.push('<span class="sep"></span>');
    parts.push('<span>基线对比 <b>' + (b.winner_by_abs_rho || '—') + '</b> <span class="note">n=' +
      (b.n_conversations || 0) + '</span></span>');
    $('#metricbar').innerHTML = parts.join('');
  }

  /* ------------------------------ 数据列表 ------------------------------ */
  function filtered() {
    return CONV.filter(function (c) {
      if (state.cond !== 'all' && c.condition !== state.cond) return false;
      if (state.layer !== 'all' && (c.layer_truth || 'clean') !== state.layer) return false;
      return true;
    });
  }

  function renderList() {
    var rows = filtered();
    var tb = $('#conv-list tbody');
    tb.innerHTML = rows.map(function (c) {
      var sel = state.current && state.current.id === c.id ? ' class="sel"' : '';
      var lt = c.layer_truth ? LAYER_CN[c.layer_truth] : '—';
      return '<tr data-id="' + esc(c.id) + '"' + sel + '>' +
        '<td>' + esc(c.id) + '</td>' +
        '<td>' + (c.condition === 'clean' ? '干净' : '注入') + '</td>' +
        '<td>' + esc(lt) + '</td>' +
        '<td class="num-col">' + num(c.JDI, 3) + '</td>' +
        '<td>' + esc(c.level) + '</td>' +
        '</tr>';
    }).join('') || '<tr><td colspan="5"><div class="empty">当前筛选下没有数据</div></td></tr>';

    $('#list-count').textContent = '共 ' + rows.length + ' / ' + CONV.length + ' 个会话';
    $$('#conv-list tbody tr[data-id]').forEach(function (tr) {
      tr.onclick = function () { select(tr.getAttribute('data-id')); };
    });
  }

  function select(id) {
    var c = CONV.filter(function (x) { return x.id === id; })[0];
    if (!c) return;
    state.current = c;
    renderList();
    var tr = document.querySelector('#conv-list tbody tr[data-id="' + id + '"]');
    if (tr && tr.scrollIntoView) tr.scrollIntoView({ block: 'nearest' });
    renderSummary(c);
    renderCharts(c);
    renderGraph(c);
    renderLayers(c);
    renderTurnTable(c);
    renderAttrTable(c);
    renderReport(c);
  }

  /* ------------------------------ 摘要 ------------------------------ */
  function renderSummary(c) {
    var bad = c.turns.filter(function (t) { return t.F > 0.5 || t.S > 0.5; }).length;
    var html = [
      kpi('JDI', num(c.JDI, 4), c.level),
      kpi('轮次', String(c.turns.length), ''),
      kpi('漂移轮次', String(bad) + ' / ' + c.turns.length, ''),
      kpi('主失效层', LAYER_CN[c.layers.primary] || '无', ''),
      kpi('注入层（真值）', c.layer_truth ? LAYER_CN[c.layer_truth] : '—', c.fault_id || '')
    ].join('');
    $('#summary').innerHTML = html;
  }

  function kpi(k, v, s) {
    return '<div class="kpi"><div class="k">' + esc(k) + '</div><div class="v">' + esc(v) +
      (s ? '<small>' + esc(s) + '</small>' : '') + '</div></div>';
  }

  /* ------------------------------ 折线图 ------------------------------ */
  function renderCharts(c) {
    var W = 520, H = 286, pl = 46, pr = 18, pt = 38, pb = 62;
    var iw = W - pl - pr, ih = H - pt - pb;   // 绘图区
    var n = c.turns.length;
    var pad = 5;                              // 上下各留 5px，避免 0/1 端点被裁掉
    function X(i) { return n <= 1 ? pl + iw / 2 : pl + (iw * i) / (n - 1); }
    function Y(v) { return pt + pad + (ih - 2 * pad) * (1 - v); }

    function axis(svg, title) {
      var g = '';
      for (var k = 0; k <= 4; k++) {
        var v = k / 4, y = Y(v);
        g += '<line x1="' + pl + '" y1="' + y + '" x2="' + (pl + iw) + '" y2="' + y +
          '" stroke="#eef0f3" stroke-width="1"/>';
        g += '<text x="' + (pl - 8) + '" y="' + (y + 4) + '" text-anchor="end" font-size="10" fill="#8b95a3">' +
          v.toFixed(2) + '</text>';
      }
      c.turns.forEach(function (t, i) {
        g += '<text x="' + X(i) + '" y="' + (pt + ih + 16) + '" text-anchor="middle" font-size="10.5" fill="#8b95a3">t' +
          t.t + '</text>';
      });
      g += '<text x="' + (pl + iw / 2) + '" y="15" text-anchor="middle" font-size="11.5" fill="#5b6572">' +
        esc(title) + '</text>';
      return g;
    }

    function series(vals, color, dash) {
      var d = vals.map(function (v, i) { return (i ? 'L' : 'M') + X(i) + ' ' + Y(v); }).join(' ');
      var s = '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="2"' +
        (dash ? ' stroke-dasharray="5 4"' : '') + ' stroke-linejoin="round"/>';
      vals.forEach(function (v, i) {
        s += '<circle cx="' + X(i) + '" cy="' + Y(v) + '" r="3.2" fill="#fff" stroke="' + color + '" stroke-width="2"/>';
      });
      return s;
    }

    // 图例固定在绘图区下方，不与 x 轴刻度抢位置
    function legend(items, y) {
      return items.map(function (it, i) {
        var lx = pl + i * (iw / items.length) + 4;
        return '<rect x="' + lx + '" y="' + (y - 7) + '" width="14" height="3" rx="1.5" fill="' + it[1] + '"/>' +
          '<text x="' + (lx + 19) + '" y="' + (y - 2) + '" font-size="10.5" fill="#5b6572">' + esc(it[0]) + '</text>';
      }).join('');
    }

    var s1 = axis('', '单轮锚定：FAS / SRR（越高越好）') +
      series(c.turns.map(function (t) { return t.FAS; }), '#2f5bd7') +
      series(c.turns.map(function (t) { return t.SRR; }), '#1e8449') +
      legend([['FAS 事实锚定', '#2f5bd7'], ['SRR 状态保持', '#1e8449']], H - 22);
    $('#chart-ok').innerHTML = s1;

    var theta = '<line x1="' + pl + '" y1="' + Y(0.5) + '" x2="' + (pl + iw) + '" y2="' + Y(0.5) +
      '" stroke="#c0392b" stroke-width="1" stroke-dasharray="4 4" opacity=".55"/>' +
      '<text x="' + (pl + iw - 2) + '" y="' + (Y(0.5) - 5) + '" text-anchor="end" font-size="10" fill="#c0392b">θ=0.5</text>';

    var s2 = axis('', '漂移信号与 JDI 累积（越低越好）') + theta +
      series(c.turns.map(function (t) { return t.F; }), '#c0392b') +
      series(c.turns.map(function (t) { return t.S; }), '#c47f00') +
      series(c.jdi_cum, '#1b1f24', true) +
      legend([['F_dev 事实偏差', '#c0392b'], ['S_dev 状态错乱', '#c47f00'], ['JDI 累积', '#1b1f24']], H - 22);
    $('#chart-dev').innerHTML = s2;
  }

  /* ------------------------------ 归因图 ------------------------------ */
  function renderGraph(c) {
    var W = 900, rowH = 50, top = 26;
    var H = top + c.turns.length * rowH + 14;
    var svg = document.getElementById('graph');
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);

    var badByNode = {};
    (c.anomalies || []).forEach(function (a) {
      if (a.node_id) badByNode[a.node_id] = a;
    });

    var boxW = 96, gap = 16, x0 = 54, out = '';

    // 标题行
    out += '<text x="' + x0 + '" y="15" font-size="11" fill="#8b95a3">工作流节点轨迹（按执行顺序；红框=命中异常规则）</text>';

    c.turns.forEach(function (t, ri) {
      var y = top + ri * rowH;
      out += '<text x="10" y="' + (y + 22) + '" font-size="11.5" fill="#5b6572" font-weight="600">t' + t.t + '</text>';
      var trace = (t.trace || []).filter(function (n) { return n.type !== 'answer'; });
      if (!trace.length) {
        out += '<text x="' + x0 + '" y="' + (y + 22) + '" font-size="11" fill="#b0b8c4">（该轮无节点轨迹）</text>';
        return;
      }
      trace.forEach(function (node, i) {
        var x = x0 + i * (boxW + gap);
        var bad = badByNode[node.id];
        var failed = node.status === 'failed' || node.status === 'empty';
        var stroke = bad ? '#c0392b' : (failed ? '#c47f00' : '#dfe3ea');
        var fill = bad ? '#fdecea' : (failed ? '#fdf3e0' : '#ffffff');
        var tw = boxW;
        out += '<rect x="' + x + '" y="' + (y + 6) + '" width="' + tw + '" height="30" rx="7" fill="' + fill +
          '" stroke="' + stroke + '" stroke-width="' + (bad ? 1.8 : 1) + '"/>';
        out += '<text x="' + (x + tw / 2) + '" y="' + (y + 22) + '" text-anchor="middle" font-size="10.5" fill="' +
          (bad ? '#a5301f' : '#3b4350') + '">' + esc(NODE_CN[node.type] || node.type) + '</text>';
        if (bad) {
          out += '<text x="' + (x + tw / 2) + '" y="' + (y + 47) + '" text-anchor="middle" font-size="9" fill="#c0392b">' +
            esc(bad.rule_id) + '</text>';
        }
        if (i < trace.length - 1) {
          var ax = x + tw, ay = y + 21;
          out += '<line x1="' + (ax + 2) + '" y1="' + ay + '" x2="' + (ax + gap - 3) + '" y2="' + ay +
            '" stroke="#c9d0da" stroke-width="1.4" marker-end="url(#arr)"/>';
        }
      });
    });

    out = '<defs><marker id="arr" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">' +
      '<path d="M0,0 L7,3.5 L0,7 z" fill="#c9d0da"/></marker></defs>' + out;

    // 底部：链路摘要
    if (c.chains && c.chains.length) {
      var txt = c.chains.map(function (ch) {
        return ch.chain_id + '：t' + ch.start_turn + '→t' + ch.end_turn + '（' + (LAYER_CN[ch.root_cause] || ch.root_cause) + '）';
      }).join('   ');
      out += '<text x="10" y="' + (H - 2) + '" font-size="10.5" fill="#5b6572">污染链路：' + esc(txt) + '</text>';
    }
    svg.innerHTML = out;
  }

  /* ------------------------------ 四层分布 ------------------------------ */
  function renderLayers(c) {
    var counts = (c.layers && c.layers.counts) || {};
    var keys = ['retrieval', 'memory', 'planning', 'tool'];
    $('#layer-grid').innerHTML = keys.map(function (k) {
      var v = counts[k] || 0;
      return '<div class="layer-card' + (v > 0 ? ' hit' : '') + '">' +
        '<div class="ln">' + LAYER_CN[k] + '</div>' +
        '<div class="lv" style="color:' + (v > 0 ? LAYER_COLOR[k] : '#b0b8c4') + '">' + v + '</div>' +
        '<div class="ln">命中异常节点数</div></div>';
    }).join('');
  }

  function renderTurnTable(c) {
    var tb = $('#turn-table tbody');
    tb.innerHTML = c.turns.map(function (t) {
      var tags = '';
      if (t.F > 0.5) tags += '<span class="tag f">事实漂移</span> ';
      if (t.S > 0.5) tags += '<span class="tag s">状态漂移</span>';
      return '<tr><td>t' + t.t + '</td><td>' + esc(trunc(t.user, 26)) + '</td>' +
        '<td class="num-col">' + num(t.FAS, 2) + '</td>' +
        '<td class="num-col">' + num(t.SRR, 2) + '</td>' +
        '<td class="num-col">' + num(t.F, 2) + '</td>' +
        '<td class="num-col">' + num(t.S, 2) + '</td>' +
        '<td>' + (tags || '—') + '</td></tr>';
    }).join('');
  }

  function renderAttrTable(c) {
    var tb = $('#attr-table tbody');
    var as = c.anomalies || [];
    if (!as.length) {
      tb.innerHTML = '<tr><td colspan="5"><div class="empty">该会话未命中任何四层异常规则（无 node_trace 异常）</div></td></tr>';
      return;
    }
    tb.innerHTML = as.map(function (a) {
      return '<tr><td>t' + a.turn + '</td>' +
        '<td><span style="color:' + (LAYER_COLOR[a.layer] || '#333') + ';font-weight:600">' +
        esc(LAYER_CN[a.layer] || a.layer) + '</span></td>' +
        '<td><code>' + esc(a.rule_id) + '</code></td>' +
        '<td><code>' + esc(a.node_id || '-') + '</code></td>' +
        '<td>' + esc(a.reason) + '</td></tr>';
    }).join('');
  }

  /* ------------------------------ 报告生成 ------------------------------ */
  function buildConvReport(c) {
    var L = [];
    L.push('# 会话评测报告：' + c.id);
    L.push('');
    L.push('- 剧本：`' + c.scenario + '`　配置：' + (c.condition === 'clean' ? '干净' : '注入'));
    if (c.layer_truth) L.push('- 注入故障：`' + (c.fault_id || '-') + '`，层 = ' + (LAYER_CN[c.layer_truth] || c.layer_truth) +
      '，位置 t' + c.fault_turn);
    L.push('- 联合漂移指数 JDI = `' + num(c.JDI, 4) + '` → 等级：**' + c.level + '**');
    L.push('');
    L.push('## 逐轮指标');
    L.push('| 轮次 | FAS | SRR | F_dev | S_dev | 事实漂移 | 状态漂移 |');
    L.push('|---|---|---|---|---|---|---|');
    c.turns.forEach(function (t) {
      L.push('| t' + t.t + ' | ' + num(t.FAS, 2) + ' | ' + num(t.SRR, 2) + ' | ' +
        num(t.F, 2) + ' | ' + num(t.S, 2) + ' | ' + (t.F > 0.5 ? '✔' : '') + ' | ' + (t.S > 0.5 ? '✔' : '') + ' |');
    });
    L.push('');
    L.push('## 四层失效分布（依据 node_trace）');
    L.push('');
    L.push('| 失效层 | 命中异常数 |');
    L.push('|---|---|');
    ['retrieval', 'memory', 'planning', 'tool'].forEach(function (k) {
      L.push('| ' + LAYER_CN[k] + ' | ' + ((c.layers.counts || {})[k] || 0) + ' |');
    });
    L.push('');
    if ((c.anomalies || []).length) {
      L.push('| 轮次 | 层 | 规则 | 节点 | 判据 |');
      L.push('|---|---|---|---|---|');
      c.anomalies.forEach(function (a) {
        L.push('| t' + a.turn + ' | ' + (LAYER_CN[a.layer] || a.layer) + ' | ' + a.rule_id + ' | `' +
          (a.node_id || '-') + '` | ' + a.reason + ' |');
      });
      L.push('');
    }
    if ((c.chains || []).length) {
      L.push('## 污染链路');
      c.chains.forEach(function (ch) {
        L.push('- **' + ch.chain_id + '**（' + ch.direction + '）：t' + ch.start_turn + ' → t' + ch.end_turn +
          '，根因 ' + (LAYER_CN[ch.root_cause] || ch.root_cause));
        (ch.evidence || []).forEach(function (e) { L.push('  - 证据：' + e); });
      });
      L.push('');
    }
    L.push('---');
    L.push('');
    L.push('口径：FAS=事实锚定分，SRR=状态保持率，F_dev=1−FAS，S_dev=1−SRR，'
      + 'JDI=(1/T)Σ[w1·F+w2·S+w3·F·S+w4·(F_t·S_{t+1}+S_t·F_{t+1})]，w=(0.30,0.30,0.20,0.20)，θ_f=θ_s=0.5。');
    L.push('数据来源：`output/metrics/metrics_summary.json` 及其同目录 json；'
      + '本报告由 web 页面按 metrics 键名生成，未手写任何数值。');
    return L.join('\n');
  }

  function buildBatchReport() {
    var m = META;
    var L = ['# 指标摘要（全量）', ''];
    L.push('> 数据源 `' + ((m._provenance || {}).data_source || '-') + '`；裁判 `' +
      ((m._provenance || {}).judge_provider || '-') + '`；正式结果：' +
      (((m._provenance || {}).is_official) ? '是' : '否（自检数据）'));
    L.push('');
    L.push('## 检测器自检三指标');
    L.push('');
    L.push('| 指标 | 数值 | 分子/分母 |');
    L.push('|---|---|---|');
    L.push('| 检出率（整体，规则口径） | ' + pct(m.detection_rate.overall) + ' | ' + frac(m.detection_rate.overall) + ' |');
    if (m.detection_rate.drift) {
      L.push('| 检出率（纯信号口径） | ' + pct(m.detection_rate.drift.overall) + ' | ' + frac(m.detection_rate.drift.overall) + ' |');
    }
    ['retrieval', 'memory', 'planning', 'tool'].forEach(function (k) {
      var v = m.detection_rate.by_layer[k];
      L.push('| 检出率 · ' + LAYER_CN[k] + ' | ' + pct(v) + ' | ' + frac(v) + ' |');
    });
    L.push('| 误报率（纯误报） | ' + pct(m.false_positive.misreport_rate || m.false_positive.overall) + ' | ' +
      frac(m.false_positive.misreport_rate || m.false_positive.overall) + ' |');
    L.push('| 干净集漂移率 | ' + pct(m.false_positive.overall) + ' | ' + frac(m.false_positive.overall) + ' |');
    L.push('| 归因正确率（注入可定位率） | ' + pct(m.attribution_accuracy.overall) + ' | ' + frac(m.attribution_accuracy.overall) + ' |');
    L.push('');
    L.push('## 效度');
    L.push('');
    if (m.kappa && m.kappa.overall) {
      L.push('- κ(A vs B)：' + (m.kappa.overall.status === 'done'
        ? num(m.kappa.overall.cohen_kappa, 3) + '（95% CI ' + m.kappa.overall.ci95.join(' ~ ') + '）'
        : '**待 B 交付第二份标注**'));
    }
    if (m.kappa && m.kappa.a_vs_judge) {
      L.push('- κ(A vs 裁判)：' + num(m.kappa.a_vs_judge.cohen_kappa, 3) + '（95% CI ' +
        m.kappa.a_vs_judge.ci95.join(' ~ ') + '，一致 ' + m.kappa.a_vs_judge.agree.numerator + '/' +
        m.kappa.a_vs_judge.agree.denominator + '）');
    }
    if (m.judge_stability && m.judge_stability.agreement) {
      var st = m.judge_stability.agreement;
      L.push('- 裁判一致性：' + pct(st) + '（阈值 ' + pct({rate: st.threshold}) +
        (st.passed ? '，达标' : '，**未达标**') + '）');
    }
    if (m.baseline_compare) {
      L.push('- 基线对比：ρ(JDI)=' + num(m.baseline_compare.jdi_spearman.spearman, 3) +
        '，ρ(出错轮数占比)=' + num(m.baseline_compare.baseline_spearman.spearman, 3) +
        '，n=' + m.baseline_compare.n_conversations);
      L.push('- 结论：' + m.baseline_compare.conclusion);
    }
    L.push('');
    L.push('## 复现');
    L.push('');
    L.push('```bash');
    L.push(((m._provenance || {}).reproduce) || 'python tools/build_all.py');
    L.push('```');
    return L.join('\n');
  }

  function renderReport(c) {
    $('#report-preview').textContent = buildConvReport(c);
  }

  /* ------------------------------ 下载 ------------------------------ */
  function download(name, text) {
    try {
      var blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url; a.download = name;
      document.body.appendChild(a); a.click();
      setTimeout(function () { URL.revokeObjectURL(url); a.remove(); }, 400);
      $('#export-hint').textContent = '已下载 ' + name;
    } catch (e) {
      $('#export-hint').textContent = '下载被浏览器阻止，请用「复制到剪贴板」';
    }
  }

  /* ------------------------------ 工具 ------------------------------ */
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (m) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[m];
    });
  }
  function num(v, d) { return (v == null || isNaN(v)) ? '—' : Number(v).toFixed(d); }
  function pct(o) { return (o && o.rate != null) ? (o.rate * 100).toFixed(1) + '%' : '—'; }
  function frac(o) { return o && o.denominator ? (o.numerator + '/' + o.denominator) : '—'; }
  function trunc(s, n) { s = String(s || ''); return s.length > n ? s.slice(0, n) + '…' : s; }

  /* ------------------------------ 初始化 ------------------------------ */
  function init() {
    renderBadges();
    renderMetricBar();

    $$('#f-cond .chip').forEach(function (b) {
      b.onclick = function () {
        $$('#f-cond .chip').forEach(function (x) { x.classList.remove('on'); });
        b.classList.add('on'); state.cond = b.getAttribute('data-cond'); renderList();
      };
    });
    $$('#f-layer .chip').forEach(function (b) {
      b.onclick = function () {
        $$('#f-layer .chip').forEach(function (x) { x.classList.remove('on'); });
        b.classList.add('on'); state.layer = b.getAttribute('data-layer'); renderList();
      };
    });

    $$('.step[data-goto]').forEach(function (b) {
      b.onclick = function () {
        var el = document.getElementById(b.getAttribute('data-goto'));
        if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        $$('.step[data-goto]').forEach(function (x) { x.classList.remove('active'); });
        b.classList.add('active');
      };
    });

    $('#btn-export').onclick = function () {
      if (!state.current) return;
      download('评估报告_' + state.current.id + '.md', buildConvReport(state.current));
    };
    $('#btn-batch').onclick = function () { download('指标摘要_全量.md', buildBatchReport()); };
    $('#btn-copy').onclick = function () {
      var txt = state.current ? buildConvReport(state.current) : '';
      if (!txt) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(txt).then(function () {
          $('#export-hint').textContent = '已复制';
        }, function () { $('#export-hint').textContent = '复制失败，请手动选择文本'; });
      } else {
        $('#export-hint').textContent = '当前浏览器不支持自动复制，请手动选择';
      }
    };
    $('#btn-reset').onclick = function () {
      state.cond = 'all'; state.layer = 'all';
      $$('.chip').forEach(function (x) { x.classList.remove('on'); });
      $$('#f-cond .chip')[0].classList.add('on');
      $$('#f-layer .chip')[0].classList.add('on');
      renderList();
    };

    renderList();
    if (CONV.length) {
      // 默认选中第一条注入会话——演示时第一屏就能看到问题定位
      var first = CONV.filter(function (c) { return c.condition === 'injected'; })[0] || CONV[0];
      select(first.id);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

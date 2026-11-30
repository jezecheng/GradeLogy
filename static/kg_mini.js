/**
 * 讲次页迷你知识图谱：显示本讲知识点标签对应的节点+一跳前置/相关节点，
 * 节点颜色反映本讲该知识点的错误率（绿=低，黄=中，红=高）。
 * 支持教师端（全班数据）和学生端（个人数据）两种视图。
 */
(function () {
  'use strict';

  var container = document.getElementById('kg-mini-container');
  var loading = document.getElementById('kg-mini-loading');
  var errorBox = document.getElementById('kg-mini-error');
  var emptyBox = document.getElementById('kg-mini-empty');
  var fullLink = document.getElementById('kg-mini-full-link');

  if (!container) return;
  var dataUrl = container.dataset.url;
  var fullUrl = container.dataset.fullUrl || '';
  if (!dataUrl) return;

  var RELATION_LABEL = { prerequisite: '前置', contains: '包含', related: '相关' };
  // 是否为学生视图（由 API 返回判断）
  var isStudentView = false;

  fetch(dataUrl, { headers: { Accept: 'application/json' } })
    .then(function (response) {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return response.json();
    })
    .then(render)
    .catch(function (err) {
      if (loading) loading.style.display = 'none';
      if (errorBox) {
        errorBox.textContent = '加载图谱失败：' + (err.message || '请刷新重试');
        errorBox.hidden = false;
      }
    });

  function render(data) {
    if (loading) loading.style.display = 'none';

    var stats = data.stats || {};
    // 判断是否为学生视图（API 返回 has_student_data 字段）
    isStudentView = 'has_student_data' in stats;

    // 课程未关联图谱 - 整个卡片应该被隐藏（通过模板判断）
    if (!stats.has_graph) {
      container.closest('.card').style.display = 'none';
      return;
    }

    // 本讲无标签或无匹配节点
    if (stats.no_tags || stats.no_matching_nodes || !data.nodes || !data.nodes.length) {
      if (emptyBox) {
        if (stats.no_tags) {
          emptyBox.textContent = isStudentView
            ? '本讲尚未设置知识点标签。'
            : '本讲尚未生成知识点标签，请先在「作业范围」生成标签。';
        } else {
          emptyBox.textContent = '本讲标签未能匹配到图谱节点。';
        }
        emptyBox.hidden = false;
      }
      return;
    }

    // 超出节点限制，显示"查看完整图谱"链接
    if (stats.truncated && fullLink && fullUrl) {
      fullLink.href = fullUrl;
      fullLink.hidden = false;
    }

    // 检查 ECharts 是否可用
    if (!window.echarts) {
      if (errorBox) {
        errorBox.textContent = '图表组件加载失败，请刷新页面重试';
        errorBox.hidden = false;
      }
      return;
    }

    renderChart(data.nodes, data.edges, stats);
  }

  function errorRateColor(rate) {
    // 绿=低(0-0.3), 黄=中(0.3-0.6), 红=高(0.6-1)
    if (rate == null) return '#94a3b8'; // 灰色：非本讲标签节点
    if (rate < 0.3) return '#22c55e';   // 绿色
    if (rate < 0.6) return '#eab308';   // 黄色
    return '#ef4444';                    // 红色
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function renderChart(nodes, edges, stats) {
    var chart = echarts.init(container, null, { renderer: 'canvas' });

    // 构建节点数据
    var nodeById = {};
    var graphNodes = nodes.map(function (node) {
      nodeById[node.id] = node;
      var isLecture = node.is_lecture_tag;
      var color = errorRateColor(node.error_rate);
      var size = isLecture ? 24 : 14;
      return {
        id: String(node.id),
        name: node.name,
        value: node.error_rate,
        symbolSize: size,
        category: node.category || '未分类',
        definition: node.definition || '',
        error_rate: node.error_rate,
        is_lecture_tag: isLecture,
        tag_name: node.tag_name || '',
        itemStyle: {
          color: color,
          borderColor: isLecture ? '#fff' : 'rgba(255,255,255,0.5)',
          borderWidth: isLecture ? 2 : 1,
          shadowColor: color,
          shadowBlur: isLecture ? 12 : 4
        },
        label: {
          show: isLecture,
          position: 'right',
          distance: 4,
          formatter: node.name,
          fontSize: 11,
          color: '#374151'
        }
      };
    });

    // 构建边数据
    var graphEdges = edges.map(function (edge) {
      var isPrereq = edge.relation === 'prerequisite';
      return {
        source: String(edge.source),
        target: String(edge.target),
        relation: edge.relation,
        lineStyle: {
          color: isPrereq ? '#38bdf8' : '#94a3b8',
          width: isPrereq ? 1.5 : 0.8,
          type: isPrereq ? 'solid' : 'dashed',
          opacity: 0.6,
          curveness: 0.15
        },
        symbol: isPrereq ? ['none', 'arrow'] : ['none', 'none'],
        symbolSize: 6
      };
    });

    var option = {
      backgroundColor: 'transparent',
      tooltip: {
        confine: true,
        backgroundColor: 'rgba(255,255,255,0.96)',
        borderColor: '#e5e7eb',
        textStyle: { color: '#374151', fontSize: 12 },
        formatter: function (params) {
          if (params.dataType !== 'node') return '';
          var d = params.data;
          var html = '<b>' + escapeHtml(d.name) + '</b>';
          if (d.is_lecture_tag && d.tag_name && d.tag_name !== d.name) {
            html += '<br><span style="color:#6b7280">标签：' + escapeHtml(d.tag_name) + '</span>';
          }
          if (d.error_rate != null) {
            var pct = Math.round(d.error_rate * 100);
            // 学生视图：显示"掌握情况"，教师视图：显示"错误率"
            if (isStudentView) {
              var label = pct < 30 ? '已掌握' : (pct < 60 ? '需巩固' : '薄弱');
              html += '<br>掌握情况：<b style="color:' + errorRateColor(d.error_rate) + '">'
                + label + '</b>';
            } else {
              var label = pct < 30 ? '良好' : (pct < 60 ? '需关注' : '薄弱');
              html += '<br>本讲错误率：<b style="color:' + errorRateColor(d.error_rate) + '">'
                + pct + '% (' + label + ')</b>';
            }
          } else {
            html += '<br><span style="color:#9ca3af">关联知识点</span>';
          }
          if (d.definition) {
            html += '<br><span style="color:#6b7280;font-size:11px">'
              + escapeHtml(d.definition.slice(0, 60)) + '</span>';
          }
          return html;
        }
      },
      legend: {
        show: false
      },
      series: [{
        type: 'graph',
        layout: 'force',
        roam: true,
        draggable: true,
        zoom: 1,
        scaleLimit: { min: 0.3, max: 4 },
        data: graphNodes,
        edges: graphEdges,
        force: {
          initLayout: 'circular',
          repulsion: 120,
          gravity: 0.08,
          edgeLength: [40, 100],
          friction: 0.3,
          layoutAnimation: true
        },
        labelLayout: { hideOverlap: true },
        emphasis: {
          focus: 'adjacency',
          scale: 1.2,
          label: { show: true },
          itemStyle: {
            borderColor: '#1f2937',
            borderWidth: 2,
            shadowBlur: 20
          },
          lineStyle: { opacity: 0.9, width: 2 }
        },
        blur: {
          itemStyle: { opacity: 0.15 },
          label: { opacity: 0.1 },
          lineStyle: { opacity: 0.08 }
        }
      }]
    };

    chart.setOption(option);

    // 自适应画布大小
    var resizeTimer = null;
    window.addEventListener('resize', function () {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () {
        chart.resize();
      }, 150);
    });

    // 折叠/展开时重新调整大小
    var details = container.closest('details');
    if (details) {
      details.addEventListener('toggle', function () {
        if (details.open) {
          setTimeout(function () { chart.resize(); }, 50);
        }
      });
    }

    // 布局稳定后自动适配视图
    setTimeout(function () {
      fitToView(chart);
    }, 800);
  }

  function fitToView(chart) {
    var series = chart.getModel().getSeriesByIndex(0);
    if (!series) return;
    var data = series.getData();
    var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (var i = 0; i < data.count(); i++) {
      var layout = data.getItemLayout(i);
      if (!layout || !isFinite(layout[0]) || !isFinite(layout[1])) continue;
      minX = Math.min(minX, layout[0]);
      minY = Math.min(minY, layout[1]);
      maxX = Math.max(maxX, layout[0]);
      maxY = Math.max(maxY, layout[1]);
    }
    if (!isFinite(minX) || !isFinite(maxX)) return;
    var width = Math.max(1, maxX - minX);
    var height = Math.max(1, maxY - minY);
    var zoom = Math.min(chart.getWidth() / width, chart.getHeight() / height) * 0.75;
    zoom = Math.min(Math.max(zoom, 0.5), 1.8);
    chart.setOption({
      series: [{
        center: [(minX + maxX) / 2, (minY + maxY) / 2],
        zoom: zoom
      }]
    });
  }
}());

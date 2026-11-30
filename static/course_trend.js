(function () {
  'use strict';

  var container = document.getElementById('course-trend-chart');
  if (!container) return;

  var url = container.dataset.url;
  var studentSelect = document.getElementById('course-overview-student');
  var trendIndicator = document.getElementById('course-trend-indicator');
  var noDataHint = document.getElementById('course-trend-nodata');

  var chart = null;
  var currentData = null;

  var TREND_LABEL = {
    up: { icon: '📈', text: '上升', color: '#22c55e' },
    down: { icon: '📉', text: '下降', color: '#ef4444' },
    flat: { icon: '➡️', text: '平稳', color: '#64748b' }
  };

  function initChart() {
    if (!window.echarts) {
      setTimeout(initChart, 100);
      return;
    }
    chart = echarts.init(container, null, { renderer: 'canvas' });
    window.addEventListener('resize', function () {
      if (chart) chart.resize();
    });
    fetchData();
  }

  function fetchData(studentId) {
    var fetchUrl = url;
    if (studentId) {
      fetchUrl += (url.indexOf('?') >= 0 ? '&' : '?') + 'student_id=' + encodeURIComponent(studentId);
    }
    fetch(fetchUrl, { headers: { Accept: 'application/json' } })
      .then(function (response) {
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.json();
      })
      .then(function (data) {
        currentData = data;
        renderChart(data, studentId);
        updateTrendIndicator(data.trend);
      })
      .catch(function () {
        showNoData();
      });
  }

  function renderChart(data, studentId) {
    if (!data.lectures || data.lectures.length === 0) {
      showNoData();
      return;
    }

    if (noDataHint) noDataHint.hidden = true;
    container.style.display = 'block';

    var series = [{
      name: '班级平均',
      type: 'line',
      data: data.class_avg.map(function (v) { return v != null ? Math.round(v * 100) : null; }),
      smooth: true,
      symbol: 'circle',
      symbolSize: 8,
      lineStyle: { width: 3, color: '#3b82f6' },
      itemStyle: { color: '#3b82f6', borderWidth: 2, borderColor: '#fff' },
      emphasis: { focus: 'series', scale: 1.2 },
      connectNulls: true
    }];

    if (studentId && data.student) {
      series.push({
        name: '该学生',
        type: 'line',
        data: data.student.map(function (v) { return v != null ? Math.round(v * 100) : null; }),
        smooth: true,
        symbol: 'diamond',
        symbolSize: 10,
        lineStyle: { width: 3, color: '#f97316' },
        itemStyle: { color: '#f97316', borderWidth: 2, borderColor: '#fff' },
        emphasis: { focus: 'series', scale: 1.2 },
        connectNulls: true
      });
    }

    var option = {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(15, 23, 42, 0.95)',
        borderColor: 'rgba(59, 130, 246, 0.3)',
        textStyle: { color: '#e2e8f0', fontSize: 12 },
        formatter: function (params) {
          var lecture = params[0].axisValue;
          var html = '<b>' + lecture + '</b>';
          params.forEach(function (item) {
            if (item.value != null) {
              html += '<br><span style="color:' + item.color + '">●</span> '
                + item.seriesName + '：' + item.value + '%';
            }
          });
          return html;
        }
      },
      legend: {
        show: series.length > 1,
        top: 0,
        textStyle: { color: '#94a3b8', fontSize: 12 },
        itemWidth: 16,
        itemHeight: 10
      },
      grid: {
        left: 50,
        right: 20,
        top: series.length > 1 ? 36 : 16,
        bottom: 36
      },
      xAxis: {
        type: 'category',
        data: data.lectures,
        axisLine: { lineStyle: { color: '#334155' } },
        axisLabel: {
          color: '#94a3b8',
          fontSize: 11,
          interval: 0,
          rotate: data.lectures.length > 6 ? 25 : 0,
          formatter: function (value) {
            return value.length > 8 ? value.slice(0, 7) + '…' : value;
          }
        },
        axisTick: { show: false }
      },
      yAxis: {
        type: 'value',
        name: '正确率',
        nameTextStyle: { color: '#64748b', fontSize: 11 },
        min: 0,
        max: 100,
        axisLine: { show: false },
        axisLabel: {
          color: '#94a3b8',
          fontSize: 11,
          formatter: '{value}%'
        },
        splitLine: { lineStyle: { color: 'rgba(51, 65, 85, 0.5)', type: 'dashed' } }
      },
      series: series
    };

    chart.setOption(option, true);
  }

  function updateTrendIndicator(trend) {
    if (!trendIndicator) return;
    var info = TREND_LABEL[trend] || TREND_LABEL.flat;
    trendIndicator.innerHTML = '<span style="color:' + info.color + '">'
      + info.icon + ' ' + info.text + '</span>';
    trendIndicator.hidden = false;
  }

  function showNoData() {
    if (noDataHint) noDataHint.hidden = false;
    container.style.display = 'none';
    if (trendIndicator) trendIndicator.hidden = true;
  }

  if (studentSelect) {
    studentSelect.addEventListener('change', function () {
      var studentId = studentSelect.value;
      fetchData(studentId || null);
    });
  }

  if (typeof window.echarts !== 'undefined') {
    initChart();
  } else {
    // 等待 ECharts 加载
    var checkInterval = setInterval(function () {
      if (typeof window.echarts !== 'undefined') {
        clearInterval(checkInterval);
        initChart();
      }
    }, 100);
  }
})();

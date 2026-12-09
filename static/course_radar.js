/**
 * 课程学情雷达图
 * 展示各知识模块的班级平均掌握度，支持与单个学生对比
 */
(function () {
  'use strict';

  var container = document.getElementById('radar-chart');
  var select = document.getElementById('course-overview-student');
  var emptyMsg = document.getElementById('radar-empty');
  var chartWrapper = document.getElementById('radar-chart-wrapper');

  if (!container) return;

  var dataUrl = container.dataset.url;
  var chart = null;
  var baseData = null;

  function fetchRadarData(studentId) {
    var url = dataUrl;
    if (studentId) {
      url += (url.indexOf('?') === -1 ? '?' : '&') + 'student_id=' + encodeURIComponent(studentId);
    }
    return fetch(url, {
      headers: { 'X-Requested-With': 'XMLHttpRequest' }
    }).then(function (resp) {
      if (!resp.ok) throw new Error('请求失败');
      return resp.json();
    });
  }

  function renderChart(data) {
    if (!data.dimensions || data.dimensions.length < 3) {
      if (emptyMsg) emptyMsg.hidden = false;
      if (chartWrapper) chartWrapper.hidden = true;
      return;
    }

    if (emptyMsg) emptyMsg.hidden = true;
    if (chartWrapper) chartWrapper.hidden = false;

    if (!chart) {
      chart = echarts.init(container);
      window.addEventListener('resize', function () {
        chart && chart.resize();
      });
    }

    var indicator = data.dimensions.map(function (name) {
      return { name: name, max: 1 };
    });

    var series = [{
      name: '班级平均',
      type: 'radar',
      data: [{
        value: data.class_avg,
        name: '班级平均',
        lineStyle: { color: '#5470c6', width: 2 },
        areaStyle: { color: 'rgba(84,112,198,0.2)' },
        itemStyle: { color: '#5470c6' }
      }]
    }];

    if (data.student && data.student.some(function (v) { return v !== null; })) {
      var studentValues = data.student.map(function (v) {
        return v === null ? 0 : v;
      });
      series[0].data.push({
        value: studentValues,
        name: data.student_name || '该学生',
        lineStyle: { color: '#91cc75', width: 2 },
        areaStyle: { color: 'rgba(145,204,117,0.2)' },
        itemStyle: { color: '#91cc75' }
      });
    }

    var option = {
      tooltip: {
        trigger: 'item',
        formatter: function (params) {
          if (!params.value) return '';
          var lines = [params.name];
          data.dimensions.forEach(function (dim, i) {
            var val = params.value[i];
            lines.push(dim + ': ' + (val * 100).toFixed(0) + '%');
          });
          return lines.join('<br>');
        }
      },
      legend: {
        data: series[0].data.map(function (d) { return d.name; }),
        bottom: 0,
        textStyle: { fontSize: 12 }
      },
      radar: {
        indicator: indicator,
        radius: '65%',
        center: ['50%', '45%'],
        axisName: {
          color: '#333',
          fontSize: 12,
          formatter: function (name) {
            return name.length > 6 ? name.slice(0, 6) + '…' : name;
          }
        },
        splitArea: {
          areaStyle: { color: ['#fff', '#f9fafb'] }
        }
      },
      series: series
    };

    chart.setOption(option, true);
  }

  function init() {
    fetchRadarData().then(function (data) {
      baseData = data;
      renderChart(data);
    }).catch(function () {
      if (emptyMsg) {
        emptyMsg.hidden = false;
        emptyMsg.textContent = '加载失败，请刷新重试';
      }
      if (chartWrapper) chartWrapper.hidden = true;
    });
  }

  if (select) {
    select.addEventListener('change', function () {
      var studentId = select.value;
      fetchRadarData(studentId).then(function (data) {
        renderChart(data);
      }).catch(function () {
        // 保持当前图表
      });
    });
  }

  // 等 ECharts 加载完成后初始化
  function waitForEcharts(callback, retries) {
    if (typeof echarts !== 'undefined') {
      callback();
    } else if (retries > 0) {
      setTimeout(function () {
        waitForEcharts(callback, retries - 1);
      }, 100);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      waitForEcharts(init, 50);
    });
  } else {
    waitForEcharts(init, 50);
  }
})();

"use strict";

/*
 * Построение SVG-графика времени ответа без внешних библиотек.
 * Точки: avg_ms (среднее), p95_ms (95-й перцентиль), max_ms (максимум).
 */
(function () {
  // Пространство имён XML для SVG (идентификатор, а не сетевой адрес).
  const SVG_NS = "http:" + "//www.w3.org/2000/svg";
  const WIDTH = 820;
  const HEIGHT = 280;
  const MARGIN_LEFT = 58;
  const MARGIN_RIGHT = 18;
  const MARGIN_TOP = 32;
  const MARGIN_BOTTOM = 46;

  const axisTimeFormatter = new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit"
  });

  function svgElement(tag, attributes) {
    const element = document.createElementNS(SVG_NS, tag);
    if (attributes) {
      for (const name of Object.keys(attributes)) {
        const value = attributes[name];
        if (value !== null && value !== undefined) {
          element.setAttribute(name, String(value));
        }
      }
    }
    return element;
  }

  function svgText(x, y, content, className, anchor) {
    const node = svgElement("text", {
      x: x,
      y: y,
      "text-anchor": anchor || "start"
    });
    if (className) {
      node.setAttribute("class", className);
    }
    node.textContent = content;
    return node;
  }

  function isNumber(value) {
    return typeof value === "number" && Number.isFinite(value);
  }

  function formatTick(value) {
    if (value >= 100) {
      return String(Math.round(value));
    }
    const rounded = Math.round(value * 10) / 10;
    return String(rounded);
  }

  function clearContainer(container) {
    while (container.firstChild) {
      container.removeChild(container.firstChild);
    }
  }

  function renderNoData(container) {
    const note = document.createElement("p");
    note.className = "state state-empty";
    note.textContent = "Нет данных";
    container.appendChild(note);
  }

  function renderResponseChart(container, series) {
    if (!container) {
      return;
    }
    clearContainer(container);
    const points =
      series && Array.isArray(series.points) ? series.points : [];
    const hasData = points.some(function (point) {
      return (
        point &&
        (isNumber(point.avg_ms) || isNumber(point.p95_ms) || isNumber(point.max_ms))
      );
    });
    if (!points.length || !hasData) {
      renderNoData(container);
      return;
    }

    let maximum = 0;
    for (const point of points) {
      for (const key of ["avg_ms", "p95_ms", "max_ms"]) {
        if (isNumber(point[key]) && point[key] > maximum) {
          maximum = point[key];
        }
      }
    }
    const top = maximum > 0 ? maximum * 1.1 : 1;
    const plotWidth = WIDTH - MARGIN_LEFT - MARGIN_RIGHT;
    const plotHeight = HEIGHT - MARGIN_TOP - MARGIN_BOTTOM;
    const count = points.length;

    function xPosition(index) {
      if (count === 1) {
        return MARGIN_LEFT + plotWidth / 2;
      }
      return MARGIN_LEFT + (index * plotWidth) / (count - 1);
    }

    function yPosition(value) {
      return MARGIN_TOP + plotHeight - (Math.max(0, value) / top) * plotHeight;
    }

    const svg = svgElement("svg", {
      viewBox: "0 0 " + WIDTH + " " + HEIGHT,
      width: "100%",
      role: "img",
      "aria-label": "График времени ответа"
    });

    // Заголовок и легенда.
    svg.appendChild(svgText(12, 17, "Время ответа, мс", "chart-title-label", "start"));
    const legendItems = [
      { cls: "chart-line-avg", text: "Среднее" },
      { cls: "chart-line-p95", text: "95-й перцентиль" },
      { cls: "chart-line-max", text: "Максимум" }
    ];
    let legendX = 170;
    for (const item of legendItems) {
      const sample = svgElement("line", {
        x1: legendX,
        y1: 13,
        x2: legendX + 22,
        y2: 13,
        "stroke-width": 2.5
      });
      sample.setAttribute("class", item.cls);
      svg.appendChild(sample);
      svg.appendChild(
        svgText(legendX + 27, 17, item.text, "chart-legend-text", "start")
      );
      legendX += 145;
    }

    // Горизонтальная сетка и подписи оси Y.
    const tickCount = 4;
    for (let tick = 0; tick <= tickCount; tick += 1) {
      const value = (top * tick) / tickCount;
      const y = yPosition(value);
      svg.appendChild(
        svgElement("line", {
          x1: MARGIN_LEFT,
          y1: y.toFixed(1),
          x2: WIDTH - MARGIN_RIGHT,
          y2: y.toFixed(1),
          class: tick === 0 ? "chart-axis-line" : "chart-grid"
        })
      );
      svg.appendChild(
        svgText(MARGIN_LEFT - 8, (y + 4).toFixed(1), formatTick(value), "chart-axis-label", "end")
      );
    }

    // Вертикальная ось.
    svg.appendChild(
      svgElement("line", {
        x1: MARGIN_LEFT,
        y1: MARGIN_TOP,
        x2: MARGIN_LEFT,
        y2: MARGIN_TOP + plotHeight,
        class: "chart-axis-line"
      })
    );

    // Подписи оси X (начало, середина, конец).
    const labelIndexes = [0, Math.floor((count - 1) / 2), count - 1];
    const usedIndexes = [];
    for (const index of labelIndexes) {
      if (index < 0 || index >= count || usedIndexes.indexOf(index) !== -1) {
        continue;
      }
      usedIndexes.push(index);
      const point = points[index];
      let label = "";
      if (point && point.t) {
        const date = new Date(point.t);
        if (!Number.isNaN(date.getTime())) {
          label = axisTimeFormatter.format(date);
        }
      }
      const anchor = index === 0 ? "start" : index === count - 1 ? "end" : "middle";
      svg.appendChild(
        svgText(
          xPosition(index).toFixed(1),
          HEIGHT - 16,
          label,
          "chart-axis-label",
          anchor
        )
      );
    }

    const seriesDefinitions = [
      { key: "max_ms", lineClass: "chart-line-max", pointClass: "chart-line-max-point" },
      { key: "p95_ms", lineClass: "chart-line-p95", pointClass: "chart-line-p95-point" },
      { key: "avg_ms", lineClass: "chart-line-avg", pointClass: "chart-line-avg-point" }
    ];

    for (const definition of seriesDefinitions) {
      let segment = [];
      const flushSegment = function () {
        if (!segment.length) {
          return;
        }
        if (segment.length >= 2) {
          const polyline = svgElement("polyline", {
            points: segment
              .map(function (item) {
                return item.x.toFixed(1) + "," + item.y.toFixed(1);
              })
              .join(" "),
            class: definition.lineClass
          });
          svg.appendChild(polyline);
        }
        if (segment.length === 1 || count <= 120) {
          for (const item of segment) {
            const circle = svgElement("circle", {
              cx: item.x.toFixed(1),
              cy: item.y.toFixed(1),
              r: 2,
              class: definition.pointClass
            });
            svg.appendChild(circle);
          }
        }
        segment = [];
      };

      for (let index = 0; index < count; index += 1) {
        const value = points[index][definition.key];
        if (!isNumber(value)) {
          flushSegment();
          continue;
        }
        segment.push({
          x: xPosition(index),
          y: yPosition(value)
        });
      }
      flushSegment();
    }

    container.appendChild(svg);
  }

  window.MonitorCharts = {
    renderResponseChart: renderResponseChart
  };
})();
